"""GitHub (github.com) provider, REST + GraphQL client and URL helpers."""
import base64
import contextlib
from datetime import datetime, timedelta, timezone
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

from .. import analysis as _analysis
from ..analysis_config import matching_artifact_rules, matches_step
from ..config import load_pat, obtain_pat, save_pat
from ..progress import track
from .base import (
    AuthError,
    PostError,
    Provider,
    build as make_build,
    changed_file as make_changed_file,
    comment as make_comment,
    file_history as make_file_history,
    iteration as make_iteration,
    pull_request as make_pr,
    reviewer as make_reviewer,
    thread as make_thread,
)

STATUSES = frozenset({"resolved", "unresolved"})

_REVIEW_STATES = {
    "APPROVED": "approved",
    "CHANGES_REQUESTED": "changes requested",
    "COMMENTED": "commented",
    "DISMISSED": "dismissed",
}

_FILE_STATUS = {
    "added": "add",
    "removed": "delete",
    "renamed": "rename",
    "modified": "edit",
    "changed": "edit",
    "copied": "add",
}

_ANNOTATION_SEV = {
    "failure": "error",
    "warning": "warning",
    "notice": "note",
}

_PR_PATH_RE = re.compile(r"^/([^/]+)/([^/]+)/pull/(\d+)(?:/|$)")
_LINK_NEXT_RE = re.compile(r'<([^>]+)>;\s*rel="next"')
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_COMMIT_API_LIMIT = 250
_COMPARE_FILES_LIMIT = 300
_BUILD_COMMIT_LIMIT = 20
_RUNS_LIMIT = 1000

_FORCE_PUSHES_QUERY = """
query($owner: String!, $repo: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      timelineItems(first: 100, after: $cursor, itemTypes: [HEAD_REF_FORCE_PUSHED_EVENT]) {
        pageInfo { hasNextPage endCursor }
        nodes {
          ... on HeadRefForcePushedEvent {
            createdAt
            beforeCommit { oid committedDate }
            afterCommit { oid }
          }
        }
      }
    }
  }
}
"""

_THREADS_QUERY = """
query($owner: String!, $repo: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          isResolved
          isOutdated
          comments(first: 1) {
            nodes { databaseId }
          }
        }
      }
    }
  }
}
"""

_RESOLVE_MUTATION = """
mutation($id: ID!) {
  resolveReviewThread(input: {threadId: $id}) {
    thread { id isResolved }
  }
}
"""

_UNRESOLVE_MUTATION = """
mutation($id: ID!) {
  unresolveReviewThread(input: {threadId: $id}) {
    thread { id isResolved }
  }
}
"""


def is_github_url(url):
    """Return True if `url` points at github.com or uses a GitHub pull request path."""
    if not url or "://" not in url:
        return False
    u = urllib.parse.urlparse(url)
    host = (u.hostname or "").lower()
    return host == "github.com" or bool(_PR_PATH_RE.match(u.path))


def normalize_repo_url(url):
    """Trim a GitHub repository or PR URL back to https://github.com/<owner>/<repo>."""
    u = urllib.parse.urlparse(url)
    parts = [p for p in u.path.split("/") if p]
    if len(parts) < 2:
        sys.exit("That does not look like a GitHub repo URL (expected https://github.com/<owner>/<repo>).")
    owner, repo = parts[0], parts[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    return f"{u.scheme}://{u.netloc}/{owner}/{repo}"


def parse_target(arg, default_repo=None):
    """Return (origin, owner, repo, pr_number) from a GitHub PR URL or bare number."""
    if arg.isdigit():
        if not default_repo:
            sys.exit("A bare PR number needs a saved repo. Use a full PR URL, or save one with\n"
                     "  --add-repo NAME <repo or PR URL>")
        arg = f"{default_repo.rstrip('/')}/pull/{arg}"
    u = urllib.parse.urlparse(arg)
    m = _PR_PATH_RE.match(u.path)
    if not m:
        sys.exit("Could not parse that as a GitHub pull request URL or number.")
    owner = urllib.parse.unquote(m.group(1))
    repo = urllib.parse.unquote(m.group(2))
    pr_num = int(m.group(3))
    return f"{u.scheme}://{u.netloc}", owner, repo, pr_num


def _gh_token(host="github.com"):
    """Try reading a token from `gh auth token` if `gh` is installed. Returns token or None."""
    exe = shutil.which("gh")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "auth", "token", "--hostname", host],
                           capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode == 0:
        tok = (r.stdout or "").strip()
        if tok and "\n" not in tok:
            return tok
    return None


def _obtain_github_token(host, force_new=False):
    """Token from GITHUB_TOKEN, gh CLI, saved copy, or prompt. Returns (token, source)."""
    if force_new:
        return obtain_pat(host, "GITHUB_TOKEN", f"GitHub token for {host}", True)
    if os.environ.get("GITHUB_TOKEN"):
        return os.environ["GITHUB_TOKEN"], "environment"
    cli_tok = _gh_token(host)
    if cli_tok:
        return cli_tok, "cli"
    return obtain_pat(host, "GITHUB_TOKEN", f"GitHub token for {host}", False)


def _rate_limit_message(err):
    """Return a clear rate-limit message for HTTP 403/429 responses, or None."""
    hdrs = getattr(err, "headers", None)
    if not hdrs or err.code not in (403, 429):
        return None
    remaining = (hdrs.get("X-RateLimit-Remaining") or "").strip()
    retry_after = (hdrs.get("Retry-After") or "").strip()
    if err.code != 429 and remaining != "0" and not retry_after:
        return None
    if retry_after:
        return f"GitHub API rate limit exceeded (retry after {retry_after}s)."
    reset = (hdrs.get("X-RateLimit-Reset") or "").strip()
    if reset.isdigit():
        when = datetime.fromtimestamp(int(reset), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        return f"GitHub API rate limit exceeded (resets at {when})."
    return "GitHub API rate limit exceeded. Wait for reset or use an authenticated token."


def _diff_right_lines(patch):
    """Return the set of 1-based right-side (new file) line numbers present in a unified diff patch."""
    lines = set()
    new_ln = 0
    in_hunk = False
    for raw in (patch or "").splitlines():
        m = _HUNK_RE.match(raw)
        if m:
            new_ln = int(m.group(1))
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if raw.startswith("+"):
            lines.add(new_ln)
            new_ln += 1
        elif raw.startswith("-") or raw.startswith("\\"):
            continue
        else:
            lines.add(new_ln)
            new_ln += 1
    return lines


class _StripAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Strip Authorization header whenever redirected to a different host (e.g. artifact storage)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        orig_host = urllib.parse.urlparse(req.full_url).netloc
        dest_host = urllib.parse.urlparse(new_req.full_url).netloc
        if orig_host != dest_host:
            for h in list(new_req.headers):
                if h.lower() == "authorization":
                    del new_req.headers[h]
            for h in list(new_req.unredirected_hdrs):
                if h.lower() == "authorization":
                    del new_req.unredirected_hdrs[h]
        return new_req


class GitHubApi:
    """Low-level GitHub REST + GraphQL client (urllib only, with safe cross-host redirects)."""

    def __init__(self, origin, owner, repo, token, host, source="environment", env_var="GITHUB_TOKEN"):
        self.origin = origin.rstrip("/")
        self.owner = owner
        self.repo = repo
        u = urllib.parse.urlparse(self.origin)
        if (u.hostname or "").lower() == "github.com":
            self.api_root = "https://api.github.com"
        else:
            self.api_root = self.origin
        q = urllib.parse.quote
        self.base = f"{self.api_root}/repos/{q(owner, safe='')}/{q(repo, safe='')}"
        self.graphql_url = f"{self.api_root}/graphql"
        self.host = host
        self.source = source  # "environment", "cli", "saved", "prompt" or "web"
        self.env_var = env_var
        self._opener = urllib.request.build_opener(_StripAuthRedirectHandler())
        self.set_token(token)

    def set_token(self, token):
        self.token = token
        self.headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "pr_pull",
        }
        if token:
            self.headers["Authorization"] = f"Bearer {token}"

    soft_auth = False
    _unsaved = None

    def _commit_token(self):
        if self._unsaved:
            save_pat(self.host, self._unsaved)
            self._unsaved = None

    def reauth(self):
        if self.soft_auth:
            sys.exit("the server refused the token for this request")
        if self.source == "web":
            raise PostError("The token was rejected by the server (invalid or expired).")
        if self.source == "environment":
            sys.exit(f"The token in {self.env_var} was rejected (invalid or expired). Update or unset it.")
        if self.source == "cli":
            sys.exit("The token from gh was rejected (invalid or expired). Run `gh auth login`.")
        if not sys.stdin.isatty():
            sys.exit("Token rejected (invalid or expired). Run with --set-pat to replace it.")
        print("The GitHub token was rejected by the server (expired or revoked).")
        tok = getpass.getpass("New GitHub token: ").strip()
        if not tok:
            sys.exit("No token entered. The saved token was left unchanged.")
        self.set_token(tok)
        if self.source == "saved":
            self._unsaved = tok

    def _request_raw(self, url, *, missing_ok=False, max_bytes=None, extra_headers=None):
        hdrs_in = dict(self.headers)
        if extra_headers:
            hdrs_in.update(extra_headers)
        try:
            req = urllib.request.Request(url, headers=hdrs_in)
            with self._opener.open(req, timeout=60 if max_bytes is None else 120) as r:
                hdrs = r.headers
                if max_bytes is None:
                    return r.read(), hdrs
                chunks, total = [], 0
                while chunk := r.read(1 << 20):
                    total += len(chunk)
                    if total > max_bytes:
                        raise PostError(f"download is over {max_bytes >> 20} MB, skipped")
                    chunks.append(chunk)
                return b"".join(chunks), hdrs
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise AuthError from e
            if e.code == 404 and missing_ok:
                return None, {}
            rl = _rate_limit_message(e)
            if rl:
                if max_bytes is not None:
                    raise PostError(rl) from e
                sys.exit(rl)
            if max_bytes is not None:
                raise PostError(f"HTTP {e.code} {e.reason}") from e
            sys.exit(f"HTTP {e.code} {e.reason} for {url}")
        except urllib.error.URLError as e:
            if max_bytes is not None:
                raise PostError(f"could not reach server: {e.reason}") from e
            sys.exit(f"Could not reach server: {e.reason}")

    def _get_url(self, url, *, missing_ok=False, max_bytes=None, extra_headers=None):
        try:
            body, hdrs = self._request_raw(url, missing_ok=missing_ok, max_bytes=max_bytes,
                                           extra_headers=extra_headers)
        except AuthError:
            self.reauth()
            try:
                body, hdrs = self._request_raw(url, missing_ok=missing_ok, max_bytes=max_bytes,
                                               extra_headers=extra_headers)
            except AuthError:
                sys.exit("The new GitHub token was also rejected (nothing was saved).")
        self._commit_token()
        return body, hdrs

    def raw_with_headers(self, endpoint, /, *, missing_ok=False, max_bytes=None, extra_headers=None, **params):
        qs = urllib.parse.urlencode(params)
        url = f"{self.base}/{endpoint}" + (f"?{qs}" if qs else "")
        return self._get_url(url, missing_ok=missing_ok, max_bytes=max_bytes, extra_headers=extra_headers)

    def raw(self, endpoint, /, *, missing_ok=False, max_bytes=None, extra_headers=None, **params):
        body, _ = self.raw_with_headers(endpoint, missing_ok=missing_ok, max_bytes=max_bytes,
                                        extra_headers=extra_headers, **params)
        return body

    def fetch_url(self, url, max_bytes):
        """GET an absolute URL on this API host, stripping auth if redirected elsewhere."""
        if urllib.parse.urlparse(url).netloc != urllib.parse.urlparse(self.api_root).netloc:
            raise PostError("Refusing to send the token to a different host.")
        body, _ = self._get_url(url, max_bytes=max_bytes)
        return body

    def json(self, endpoint, /, *, missing_ok=False, **params):
        body = self.raw(endpoint, missing_ok=missing_ok, **params)
        if body is None:
            return None
        try:
            return json.loads(body)
        except ValueError:
            sys.exit("Response was not JSON. Check the GitHub URL.")

    def paginate(self, endpoint, /, *, items_key=None, max_items=None, **params):
        qs = urllib.parse.urlencode({**params, "per_page": 100})
        url = f"{self.base}/{endpoint}?{qs}"
        out = []
        api_host = urllib.parse.urlparse(self.api_root).netloc
        while url:
            body, hdrs = self._get_url(url)
            if body is None:
                return out
            try:
                data = json.loads(body)
            except ValueError:
                sys.exit("Response was not JSON. Check the GitHub URL.")
            chunk = data.get(items_key, []) if (items_key and isinstance(data, dict)) else data
            if not isinstance(chunk, list):
                return out
            out.extend(chunk)
            if max_items is not None and len(out) >= max_items:
                return out[:max_items]
            link = (hdrs.get("Link") or "") if hasattr(hdrs, "get") else ""
            m = _LINK_NEXT_RE.search(link)
            if not m:
                return out
            nxt = m.group(1)
            if urllib.parse.urlparse(nxt).netloc != api_host:
                return out
            url = nxt
        return out

    def send(self, method, endpoint, body):
        url = f"{self.base}/{endpoint}"
        return self._send_url(method, url, body)

    def graphql(self, query, variables):
        resp = self._send_url("POST", self.graphql_url, {"query": query, "variables": variables})
        if resp.get("errors"):
            msgs = "; ".join(e.get("message", str(e)) for e in resp["errors"])
            raise PostError(f"GitHub GraphQL error: {msgs}")
        return resp.get("data") or {}

    def _send_url(self, method, url, body):
        for attempt in (1, 2):
            req = urllib.request.Request(
                url, data=json.dumps(body).encode(), method=method,
                headers={**self.headers, "Content-Type": "application/json"})
            try:
                with self._opener.open(req, timeout=60) as r:
                    return json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                if e.code == 401:
                    if attempt == 2:
                        sys.exit("The new GitHub token was also rejected.")
                    self.reauth()
                    continue
                rl = _rate_limit_message(e)
                if rl:
                    raise PostError(rl) from e
                detail = e.read().decode("utf-8", "replace")[:300]
                raise PostError(f"HTTP {e.code} {e.reason}: {detail}") from e
            except urllib.error.URLError as e:
                raise PostError(f"Could not reach server: {e.reason}") from e


# ---- GitHub JSON -> common model adapters ----

def _login(u):
    if not isinstance(u, dict):
        return ""
    return u.get("login") or u.get("name") or ""


def _adapt_pr(raw, reviews=None):
    # Keep the latest decisive review state per user (approved / changes requested beats earlier commented).
    state_by_user = {}
    order = []
    for rev in reviews or []:
        who = _login(rev.get("user"))
        st = (rev.get("state") or "").upper()
        if not who or st == "PENDING":
            continue
        if who not in state_by_user:
            order.append(who)
        if st in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED") or who not in state_by_user:
            state_by_user[who] = _REVIEW_STATES.get(st, st.lower())
    reviewers = [make_reviewer(name=who, vote=state_by_user[who], required=False) for who in order]
    for req in raw.get("requested_reviewers") or []:
        who = _login(req)
        if who and who not in state_by_user:
            state_by_user[who] = "no vote"
            reviewers.append(make_reviewer(name=who, vote="no vote", required=False))

    status = "merged" if raw.get("merged") else (raw.get("state") or "unknown")
    if status == "open" and raw.get("draft"):
        status = "draft"
    return make_pr(
        id=raw["number"],
        title=raw.get("title", ""),
        status=status,
        author=_login(raw.get("user")),
        created=raw.get("created_at", ""),
        source=(raw.get("head") or {}).get("ref", ""),
        target=(raw.get("base") or {}).get("ref", ""),
        merge_status=raw.get("mergeable_state") or ("mergeable" if raw.get("mergeable") else "unknown"),
        description=raw.get("body") or "",
        head_commit=(raw.get("head") or {}).get("sha", ""),
        reviewers=reviewers,
    )


def _commit_info(c):
    """(first line of the message, commit date) of a commit as the REST API gives it."""
    info = c.get("commit") or {}
    author = info.get("committer") or info.get("author") or {}
    return ((info.get("message") or "").splitlines() or [""])[0], author.get("date", "")


def _same_content(a, b):
    """Whether two file entries leave the same content behind (a missing blob SHA counts as different)."""
    if not a:
        return False
    if a.get("status") == "removed" or b.get("status") == "removed":
        return a.get("status") == b.get("status")
    return bool(a.get("sha")) and a["sha"] == b.get("sha")


def _adapt_file(f):
    path = "/" + (f.get("filename") or "").lstrip("/")
    change = _FILE_STATUS.get(f.get("status", "modified"), "edit")
    prev = f.get("previous_filename")
    orig = ("/" + prev.lstrip("/")) if prev else None
    return make_changed_file(path=path, change=change, original_path=orig, tracking_id=None)


def _build_threads(review_comments, issue_comments, gql_by_root, commit_to_iter, latest_iter):
    # Group pull request review comments into threads using in_reply_to_id.
    grouped = {}
    order = []
    for c in review_comments:
        root_id = c.get("in_reply_to_id") or c["id"]
        if root_id not in grouped:
            grouped[root_id] = []
            order.append(root_id)
        grouped[root_id].append(c)

    threads = []
    for root_id in order:
        items = sorted(grouped[root_id], key=lambda x: (x.get("created_at", ""), x.get("id", 0)))
        first = items[0]
        comments = [
            make_comment(
                id=c["id"],
                author=_login(c.get("user")),
                created=c.get("created_at", ""),
                text=c.get("body") or "",
            )
            for c in items if c.get("body")
        ]
        raw_path = first.get("path") or ""
        path = ("/" + raw_path.lstrip("/")) if raw_path else "(general)"
        end_line = first.get("line") if first.get("line") is not None else first.get("original_line")
        start_line = first.get("start_line") if first.get("start_line") is not None else first.get("original_start_line")
        line = start_line if start_line is not None else end_line
        raw_side = (first.get("side") or "").upper()
        side = "left" if raw_side == "LEFT" else ("right" if raw_side == "RIGHT" or line is not None else None)
        commit_sha = first.get("original_commit_id") or first.get("commit_id") or ""
        it_id = commit_to_iter.get(commit_sha, latest_iter)
        gql = gql_by_root.get(root_id) or {}
        status = "resolved" if gql.get("resolved") else "unresolved"
        threads.append(make_thread(
            id=root_id,
            status=status,
            path=path,
            line=line,
            end_line=end_line,
            side=side,
            iter=it_id,
            comments=comments,
            root_comment_id=root_id,
            root_author=_login(first.get("user")),
        ))

    # General PR conversation comments (issues/{n}/comments).
    # GitHub issue comments cannot be resolved, so give them status "comment" rather than "unresolved".
    for ic in issue_comments:
        body = ic.get("body") or ""
        if not body:
            continue
        tid = f"issue-{ic['id']}"
        threads.append(make_thread(
            id=tid,
            status="comment",
            path="(general)",
            line=None,
            end_line=None,
            side=None,
            iter=latest_iter,
            comments=[make_comment(
                id=ic["id"],
                author=_login(ic.get("user")),
                created=ic.get("created_at", ""),
                text=body,
            )],
            root_comment_id=ic["id"],
            root_author=_login(ic.get("user")),
        ))
    return threads


class GitHubProvider(Provider):
    """GitHub (github.com) implementation of the common Provider interface."""

    name = "github"
    valid_statuses = STATUSES
    supports_tracking_id = False
    string_thread_ids = True

    def __init__(self, api, repo_label=None):
        self.api = api
        self.repo_label = repo_label if repo_label is not None else f"{api.owner}/{api.repo}"
        self._raw_pr = None
        self._raw_threads = None
        self._base_sha = ""
        self._head_sha = ""
        self._merge_base = ""
        self._commits = {}         # iter_id -> commit_sha
        self._commit_to_iter = {}  # commit_sha -> iter_id
        self._current = set()      # commit SHAs in the PR now (not lost to a force-push)
        self._missing = set()      # iter_ids whose head GitHub no longer has
        self._compares = {}        # (merge_base, commit_sha) -> compare response
        self._fallback_noted = False
        self._patches = {}         # commit_sha -> {rel_path: patch_text}
        self._gql_threads = {}     # root_comment_id -> {node_id, resolved, outdated}
        self._build_meta = {}      # build_id -> {"kind": "workflow"|"checks", ...}
        self._in_post_session = False

    @classmethod
    def open(cls, target, base_repo=None, *, api_version=None, force_new_pat=False, write=False):
        origin, owner, repo, pr_num = parse_target(target, base_repo)
        host = urllib.parse.urlparse(origin).netloc
        token, source = _obtain_github_token(host, force_new=force_new_pat)
        api = GitHubApi(origin, owner, repo, token, host, source=source)
        return cls(api, f"{owner}/{repo}"), pr_num

    @classmethod
    def target_info(cls, target, base_repo=None):
        _, owner, repo, pr_num = parse_target(target, base_repo)
        return pr_num, f"{owner}/{repo}"

    @classmethod
    def set_pat_for_repo(cls, base_repo, *, write=False):
        host = urllib.parse.urlparse(base_repo).netloc
        obtain_pat(host, "GITHUB_TOKEN", f"GitHub token for {host}", True)

    def get_pr(self, pr_id):
        raw = self.api.json(f"pulls/{pr_id}")
        self._raw_pr = raw
        was = self._base_sha, self._head_sha
        self._base_sha = (raw.get("base") or {}).get("sha") or ""
        self._head_sha = (raw.get("head") or {}).get("sha") or ""
        if was != (self._base_sha, self._head_sha):
            self._merge_base = ""
        reviews = []
        try:
            with self.soft_auth():
                reviews = self.api.paginate(f"pulls/{pr_id}/reviews")
        except SystemExit:
            reviews = []
        return _adapt_pr(raw, reviews)

    def _resolve_merge_base(self, pr_id):
        if self._merge_base:
            return self._merge_base
        if not (self._base_sha and self._head_sha):
            self.get_pr(pr_id)
        if self._base_sha and self._head_sha:
            comp = self.api.json(f"compare/{self._base_sha}...{self._head_sha}", missing_ok=True)
            if isinstance(comp, dict):
                mb = (comp.get("merge_base_commit") or {}).get("sha")
                if mb:
                    self._merge_base = mb
                    return mb
        self._merge_base = self._base_sha
        return self._merge_base

    def _force_pushes(self, pr_id):
        """The PR's force-push events, or None when they cannot be read."""
        out, cursor = [], None
        while True:
            try:
                data = self.api.graphql(_FORCE_PUSHES_QUERY, {
                    "owner": self.api.owner, "repo": self.api.repo, "number": pr_id, "cursor": cursor,
                })
            except (PostError, SystemExit):
                return None
            items = ((data.get("repository") or {}).get("pullRequest") or {}).get("timelineItems") or {}
            out += items.get("nodes") or []
            page = items.get("pageInfo") or {}
            if not page.get("hasNextPage") or not page.get("endCursor"):
                return out
            cursor = page["endCursor"]

    def _pull_request_runs(self):
        """Workflow runs this PR's pushes started, or None when they cannot be read."""
        pr = self._raw_pr or {}
        head = pr.get("head") or {}
        opened, closed = pr.get("created_at") or "", pr.get("closed_at") or ""
        try:
            with self.soft_auth():
                runs = self.api.paginate("actions/runs", items_key="workflow_runs", max_items=_RUNS_LIMIT,
                                         event="pull_request", branch=head.get("ref") or "", created=f">={opened}")
        except (AuthError, SystemExit):
            return None
        repo = (head.get("repo") or {}).get("full_name")
        # Another PR may have used the same branch name, from a fork or before or after this one.
        return [r for r in runs if (r.get("head_repository") or {}).get("full_name") == repo
                and r["created_at"] >= opened and (not closed or r["created_at"] <= closed)]

    def _pushed_heads(self, pr_id):
        """{head SHA: (time, how it was found)} for the pushes GitHub has a trace of, oldest first."""
        events, runs = self._force_pushes(pr_id), self._pull_request_runs()
        marks = [(r["created_at"], 2, r["head_sha"], "CI run", r["created_at"]) for r in runs or []]
        for e in events or []:
            before, after = e.get("beforeCommit") or {}, e.get("afterCommit") or {}
            marks.append((e["createdAt"], 0, before.get("oid"), "force-push", before.get("committedDate") or ""))
            marks.append((e["createdAt"], 1, after.get("oid"), "force-push", e["createdAt"]))
        heads = {}
        for _, _, sha, found, when in sorted(marks, key=lambda m: m[:2]):
            if sha:
                heads.setdefault(sha, (when, found))
        return heads

    def list_iterations(self, pr_id):
        """One iteration per pushed head. GitHub has no list of pushes, so they are pieced together from
        force-push events and CI runs; commits after the last known push are listed one by one."""
        if self._raw_pr is None:
            self.get_pr(pr_id)
        merge_base = self._resolve_merge_base(pr_id)
        raw_commits = self.api.paginate(f"pulls/{pr_id}/commits")
        if len(raw_commits) >= _COMMIT_API_LIMIT:
            print(f"  note: GitHub returned {len(raw_commits)} commits (the API limit); "
                  "later commits may not be listed as iterations", file=sys.stderr)
        current = {c["sha"]: c for c in raw_commits}
        order = list(current)
        head = self._head_sha if len(order) >= _COMMIT_API_LIMIT else (order or [""])[-1]
        heads = self._pushed_heads(pr_id)
        last_known = max((i for i, sha in enumerate(order) if sha in heads), default=-1)
        for sha in order[last_known + 1:]:
            heads[sha] = (_commit_info(current[sha])[1], "commit")
        if head:     # always last, also when a force-push went back to an earlier head
            heads[head] = heads.pop(head, ("", "commit"))
        if raw_commits and last_known < 0 and not self._fallback_noted:
            self._fallback_noted = True
            print("  note: no pushes found from CI runs or force-push events; "
                  "each commit is listed as an iteration", file=sys.stderr)

        self._commits, self._commit_to_iter, self._current, self._missing = {}, {}, {*order, head}, set()
        out = []
        for idx, (sha, (when, found)) in enumerate(heads.items(), start=1):
            if sha in current:
                commits = raw_commits[:order.index(sha) + 1]
            else:
                comp = self._compare_with_base(pr_id, sha)
                commits = (comp or {}).get("commits") or []
                if comp is None:
                    self._missing.add(idx)
            added = [c["sha"] for c in commits if c["sha"] not in self._commit_to_iter]
            self._commit_to_iter.update(dict.fromkeys([*added, sha], idx))
            self._commits[idx] = sha
            msg, committed = _commit_info(commits[-1]) if commits else ("", "")
            out.append(make_iteration(
                id=idx,
                created=when or committed,
                description=msg + (f" ({len(added)} commits)" if len(added) > 1 else ""),
                base_commit=merge_base,
                commit=sha,
                found=found,
                missing=idx in self._missing,
            ))
        return out

    def _compare_with_base(self, pr_id, sha):
        """GitHub's comparison of the merge base with a commit; None once the commit is gone."""
        key = (self._resolve_merge_base(pr_id), sha)
        if key not in self._compares:
            comp = self.api.json(f"compare/{key[0]}...{sha}", missing_ok=True)
            if comp is None:
                return None
            if len(comp.get("files") or []) >= _COMPARE_FILES_LIMIT:
                print(f"  note: GitHub compare returned {_COMPARE_FILES_LIMIT} files (the API limit); "
                      "changed files for this step may be incomplete", file=sys.stderr)
            self._compares[key] = comp
        return self._compares[key]

    def _files_at(self, pr_id, sha):
        """The files the PR changes when its head is at a commit."""
        if sha == self._commits[max(self._commits)]:
            # pulls/{n}/files is paginated up to 3,000 files; the compare API caps at 300.
            files = self.api.paginate(f"pulls/{pr_id}/files")
        else:
            files = (self._compare_with_base(pr_id, sha) or {}).get("files") or []
        self._record_patches(sha, files)
        return {f["filename"]: f for f in files if f.get("filename")}

    def _ensure_commits(self, pr_id):
        if not self._commits:
            self.list_iterations(pr_id)

    def _record_patches(self, commit_sha, files):
        self._patches[commit_sha] = {
            f["filename"]: f.get("patch") or "" for f in files if f.get("filename")
        }

    def list_changes(self, pr_id, iteration_id, compare_to=None, *, warn_skipped=False):
        self._ensure_commits(pr_id)
        cur = self._commits.get(iteration_id)
        if not cur or iteration_id in self._missing:
            return []
        now = self._files_at(pr_id, cur)
        while compare_to in self._missing:
            compare_to = compare_to - 1 or None
        if compare_to is None:
            return [_adapt_file(f) for f in now.values()]
        # After a force-push neither head contains the other, so compare what the PR changes at each.
        before = self._files_at(pr_id, self._commits[compare_to])
        changes = [_adapt_file(f) for name, f in now.items() if not _same_content(before.get(name), f)]
        # No longer changed by the PR: reading it at this head shows whether it still exists.
        return changes + [make_changed_file(path="/" + name, change="edit") for name in before if name not in now]

    def read_file(self, path, commit):
        rel = path.lstrip("/")
        if not rel or not commit:
            return None
        encoded = "/".join(urllib.parse.quote(seg, safe="") for seg in rel.split("/"))
        body = self.api.raw(
            f"contents/{encoded}",
            missing_ok=True,
            extra_headers={"Accept": "application/vnd.github.raw+json"},
            ref=commit,
        )
        if body is None:
            return None
        # Fallback if a server returned JSON with base64 content despite the raw Accept header.
        if body.startswith(b"{"):
            try:
                doc = json.loads(body)
                if isinstance(doc, dict) and doc.get("encoding") == "base64" and "content" in doc:
                    return base64.b64decode(doc["content"])
            except ValueError:
                pass
        return body

    def _fetch_gql_threads(self, pr_id):
        mapping = {}
        cursor = None
        while True:
            try:
                data = self.api.graphql(_THREADS_QUERY, {
                    "owner": self.api.owner, "repo": self.api.repo,
                    "number": pr_id, "cursor": cursor,
                })
            except (PostError, SystemExit):
                return mapping
            rt = (((data.get("repository") or {}).get("pullRequest") or {}).get("reviewThreads")) or {}
            for node in rt.get("nodes") or []:
                cnodes = ((node.get("comments") or {}).get("nodes")) or []
                if cnodes and cnodes[0].get("databaseId") is not None:
                    mapping[cnodes[0]["databaseId"]] = {
                        "node_id": node["id"],
                        "resolved": bool(node.get("isResolved")),
                        "outdated": bool(node.get("isOutdated")),
                    }
            pi = rt.get("pageInfo") or {}
            if not pi.get("hasNextPage") or not pi.get("endCursor"):
                break
            cursor = pi["endCursor"]
        return mapping

    def list_threads(self, pr_id, latest_iter=0):
        review_comments = self.api.paginate(f"pulls/{pr_id}/comments")
        issue_comments = self.api.paginate(f"issues/{pr_id}/comments")
        self._raw_threads = {"review_comments": review_comments, "issue_comments": issue_comments}
        self._gql_threads = self._fetch_gql_threads(pr_id)
        return _build_threads(review_comments, issue_comments, self._gql_threads,
                              self._commit_to_iter, latest_iter)

    def raw_pr(self, pr):
        return self._raw_pr if self._raw_pr is not None else pr

    def raw_threads(self, threads):
        return self._raw_threads if self._raw_threads is not None else threads

    @contextlib.contextmanager
    def post_session(self, pr_id):
        """Refresh the PR's commits once for a batch of drafts instead of per draft."""
        self.list_iterations(pr_id)
        self._in_post_session = True
        try:
            yield
        finally:
            self._in_post_session = False

    def _ensure_patches(self, pr_id, commit_sha):
        if commit_sha not in self._patches:
            self._files_at(pr_id, commit_sha)
        return self._patches.get(commit_sha) or {}

    def post_comment(self, pr_id, draft):
        if not draft.get("path"):
            self.api.send("POST", f"issues/{pr_id}/comments", {"body": draft["text"]})
            return
        # Refresh commits once per post session (or on standalone calls) so force-pushes are caught.
        if not self._in_post_session:
            self.list_iterations(pr_id)
        wanted_sha = draft.get("commit")
        if not wanted_sha:
            raise PostError(
                f"Draft on '{draft['path']}' has no commit SHA (saved by an older viewer); "
                "re-draft it after pulling so it cannot land on the wrong commit after a force-push."
            )
        if wanted_sha not in self._current:
            raise PostError(
                f"Commit {wanted_sha[:8]} is no longer in this PR (force-pushed or rebased); "
                "pull updates and re-draft."
            )
        sha = wanted_sha
        rel = draft["path"].lstrip("/")
        patches = self._ensure_patches(pr_id, sha)
        if rel not in patches:
            raise PostError(
                f"File '{draft['path']}' is not changed in this PR at commit {sha[:8]} "
                "(GitHub only allows review comments on files changed by the PR)."
            )
        body = {"body": draft["text"], "commit_id": sha, "path": rel}
        line = draft.get("line")
        end_line = draft.get("endLine")
        if line:
            patch = patches[rel]
            in_diff = True
            if patch:
                diff_lines = _diff_right_lines(patch)
                targets = (line, end_line) if (end_line and end_line > line) else (line,)
                in_diff = all(ln in diff_lines for ln in targets)
            if in_diff:
                body["side"] = "RIGHT"
                if end_line and end_line > line:
                    body["start_line"] = line
                    body["start_side"] = "RIGHT"
                    body["line"] = end_line
                else:
                    body["line"] = line
            else:
                # Line is outside the PR diff hunks: post as a file-level comment with line prefix.
                prefix = f"Lines {line}-{end_line}: " if (end_line and end_line > line) else f"Line {line}: "
                body["body"] = prefix + draft["text"]
                body["subject_type"] = "file"
        else:
            body["subject_type"] = "file"
        self.api.send("POST", f"pulls/{pr_id}/comments", body)

    def post_reply(self, pr_id, thread_obj, text):
        tid = thread_obj["id"]
        if isinstance(tid, str) and tid.startswith("issue-"):
            self.api.send("POST", f"issues/{pr_id}/comments", {"body": text})
            return
        root = thread_obj.get("root_comment_id") or tid
        self.api.send("POST", f"pulls/{pr_id}/comments/{root}/replies", {"body": text})

    def set_thread_status(self, pr_id, thread_id, status):
        if isinstance(thread_id, str) and thread_id.startswith("issue-"):
            raise PostError("General PR comments cannot be resolved or unresolved on GitHub.")
        gql = self._gql_threads.get(thread_id)
        if not gql:
            self._gql_threads = self._fetch_gql_threads(pr_id)
            gql = self._gql_threads.get(thread_id)
        if not gql or not gql.get("node_id"):
            raise PostError(f"Could not find GraphQL review thread id for thread {thread_id}.")
        mutation = _RESOLVE_MUTATION if status == "resolved" else _UNRESOLVE_MUTATION
        self.api.graphql(mutation, {"id": gql["node_id"]})

    def list_builds(self, pr_id, pr, iterations, limit=20):
        self._build_meta = {}
        found, seen = [], set()

        # 1. Actions workflow runs queried per commit SHA (newest commits first, capped at
        #    _BUILD_COMMIT_LIMIT so long PRs don't fire 100+ requests; any trigger event).
        recent = iterations[-_BUILD_COMMIT_LIMIT:]
        if len(iterations) > _BUILD_COMMIT_LIMIT:
            print(f"  note: checking workflow runs for the newest {_BUILD_COMMIT_LIMIT} of "
                  f"{len(iterations)} iterations", file=sys.stderr)
        for it in reversed(recent):
            sha = it.get("commit") or ""
            if not sha:
                continue
            runs = self.api.paginate("actions/runs", items_key="workflow_runs", max_items=50, head_sha=sha)
            for run in runs:
                wf_name = run.get("name") or f"workflow #{run['id']}"
                key = (wf_name, it["id"])
                if key in seen:
                    continue
                seen.add(key)
                done = run.get("status") == "completed"
                self._build_meta[run["id"]] = {"kind": "workflow", "head_sha": sha}
                found.append(make_build(
                    id=run["id"],
                    number=str(run.get("run_number") or run["id"]),
                    iter=it["id"],
                    status="completed" if done else (run.get("status") or ""),
                    result=run.get("conclusion") or run.get("status") or "",
                    pipeline=wf_name,
                    url=run.get("html_url") or f"{self.api.origin}/{self.api.owner}/{self.api.repo}/actions/runs/{run['id']}",
                ))
                if len(found) >= limit:
                    break
            if len(found) >= limit:
                break

        # 2. Standalone check runs (not covered by an Actions workflow job) on the latest commit.
        if iterations:
            latest = iterations[-1]
            sha = latest.get("commit") or ""
            if sha:
                check_runs = self.api.paginate(f"commits/{sha}/check-runs", items_key="check_runs")
                wf_job_ids = set()
                for b in found:
                    if b["iter"] == latest["id"] and self._build_meta.get(b["id"], {}).get("kind") == "workflow":
                        for j in self.api.paginate(f"actions/runs/{b['id']}/jobs", items_key="jobs"):
                            wf_job_ids.add(j["id"])
                standalone = [cr for cr in check_runs if cr["id"] not in wf_job_ids]
                if standalone:
                    cid = f"checks-{latest['id']}"
                    self._build_meta[cid] = {"kind": "checks", "check_runs": standalone}
                    done = all(cr.get("status") == "completed" for cr in standalone)
                    conclusions = [cr.get("conclusion") or cr.get("status") or "" for cr in standalone]
                    result = "failure" if "failure" in conclusions else (conclusions[0] if conclusions else "completed")
                    found.append(make_build(
                        id=cid,
                        number="",
                        iter=latest["id"],
                        status="completed" if done else "in_progress",
                        result=result,
                        pipeline="Checks",
                        url=standalone[0].get("html_url") or f"{self.api.origin}/{self.api.owner}/{self.api.repo}/pull/{pr_id}/checks",
                    ))
        return found

    def _annotations_for(self, check_run_id, job_name):
        anns = self.api.paginate(f"check-runs/{check_run_id}/annotations")
        out = []
        for a in anns:
            title = a.get("title") or ""
            codelens = _analysis.codelens_annotation(title)
            out.append(_analysis.finding(
                raw=a.get("path") or "",
                line=a.get("start_line") or None,
                col=a.get("start_column") or None,
                sev=_ANNOTATION_SEV.get((a.get("annotation_level") or "").lower(), "warning"),
                rule=codelens or title,
                msg=(a.get("message") or "").strip(),
                src=f"check {job_name}",
                tool="CodeLens" if codelens else job_name,
                **({"annotation": True} if codelens else {}),
            ))
        return out

    def build_findings(self, build_obj, opts, outdir):
        cfg = opts["config"] if "config" in opts else _analysis.resolve_config(opts, self)
        meta = self._build_meta.get(build_obj["id"], {"kind": "workflow"})
        out, skipped = [], []

        if meta["kind"] == "checks":
            if cfg.get("steps") != []:
                for cr in meta.get("check_runs") or []:
                    name = cr.get("name") or f"check-{cr['id']}"
                    if matches_step(cfg, name) and ((cr.get("output") or {}).get("annotations_count", 1) != 0):
                        out += self._annotations_for(cr["id"], name)
            return out

        # Workflow run: check-run annotations per job + Actions artifacts.
        run_id = build_obj["id"]
        if cfg.get("steps") != []:
            jobs = self.api.paginate(f"actions/runs/{run_id}/jobs", items_key="jobs")
            for job in jobs:
                jname = job.get("name") or f"job-{job['id']}"
                if matches_step(cfg, jname):
                    out += self._annotations_for(job["id"], jname)

        if cfg.get("artifacts"):
            arts = self.api.paginate(f"actions/runs/{run_id}/artifacts", items_key="artifacts")
            for art in arts:
                if art.get("expired"):
                    continue
                aname = art.get("name") or ""
                rules = matching_artifact_rules(cfg, aname)
                if not rules:
                    continue
                url = art.get("archive_download_url")
                if not url:
                    continue
                try:
                    blob = self.api.fetch_url(url, _analysis.MAX_ARTIFACT_BYTES)
                except PostError as e:
                    print(f"  artifact {aname}: skipped ({e})", file=sys.stderr)
                    continue
                found, art_skipped = _analysis.extract_zip_findings(
                    blob, run_id, f"artifact-{art['id']}", outdir, rules=rules)
                out += found
                skipped += art_skipped
            if skipped:
                print(f"  build {run_id}: {len(skipped)} artifact file(s) in formats I do not read "
                      f"(kept on disk), e.g. {skipped[0]}", file=sys.stderr)
        return out

    def build_info(self, build_obj):
        meta = self._build_meta.get(build_obj["id"], {"kind": "workflow"})
        steps, artifacts = [], []
        if meta["kind"] == "checks":
            for cr in meta.get("check_runs") or []:
                name = cr.get("name") or f"check-{cr['id']}"
                count = (cr.get("output") or {}).get("annotations_count")
                steps.append({
                    "name": name,
                    "kind": cr.get("conclusion") or cr.get("status") or "check",
                    "issues": count if count is not None else 0,
                    "located": count if count is not None else 0,
                })
            return {"steps_heading": "Checks", "steps": steps, "artifacts": artifacts}

        run_id = build_obj["id"]
        for job in self.api.paginate(f"actions/runs/{run_id}/jobs", items_key="jobs"):
            jname = job.get("name") or f"job-{job['id']}"
            anns = self.api.paginate(f"check-runs/{job['id']}/annotations")
            steps.append({
                "name": jname,
                "kind": job.get("conclusion") or job.get("status") or "job",
                "issues": len(anns),
                "located": sum(1 for a in anns if a.get("path") and a.get("start_line")),
            })
        for art in self.api.paginate(f"actions/runs/{run_id}/artifacts", items_key="artifacts"):
            if not art.get("expired"):
                artifacts.append({"name": art.get("name", ""), "kind": "actions artifact"})
        return {"steps_heading": "Jobs", "steps": steps, "artifacts": artifacts}

    def file_history(self, paths, branch, days=90, cap=40):
        since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT00:00:00Z")
        out = {}
        for path in track(sorted(paths)[:cap], "File history"):
            try:
                commits = self.api.json(
                    "commits", missing_ok=True,
                    sha=branch, path=path.lstrip("/"), since=since, per_page=100)
            except SystemExit as e:
                print(f"\n  git history unavailable ({e}), skipped", file=sys.stderr)
                return None
            if not isinstance(commits, list):
                commits = []
            authors = set()
            log = []
            for c in commits:
                ci = c.get("commit") or {}
                au = ci.get("author") or {}
                name = au.get("name") or _login(c.get("author"))
                if name:
                    authors.add(name)
                if len(log) < 30 and c.get("sha"):
                    log.append({
                        "id": c["sha"],
                        "a": name,
                        "d": (au.get("date") or "")[:10],
                        "m": (ci.get("message") or "").split("\n")[0][:160],
                    })
            last = log[0]["d"] if log else ""
            out[path] = {"commits": len(commits), "authors": len(authors), "last": last, "log": log}
        web = f"{self.api.origin}/{self.api.owner}/{self.api.repo}"
        return make_file_history(days=days, branch=branch, web=web, files=out)

    @contextlib.contextmanager
    def soft_auth(self):
        self.api.soft_auth = True
        try:
            yield
        finally:
            self.api.soft_auth = False

    def set_web_mode(self):
        self.api.source = "web"

    def _write_provider(self, token):
        write_api = GitHubApi(self.api.origin, self.api.owner, self.api.repo, token,
                              self.api.host, source="web")
        wp = GitHubProvider(write_api, self.repo_label)
        wp._base_sha = self._base_sha
        wp._head_sha = self._head_sha
        wp._merge_base = self._merge_base
        wp._commits = dict(self._commits)
        wp._commit_to_iter = dict(self._commit_to_iter)
        wp._patches = dict(self._patches)
        wp._gql_threads = dict(self._gql_threads)
        return wp

    def default_write_provider(self):
        return self._write_provider(self.api.token) if self.api.token else None

    def with_write_token(self, token, *, remember=False, verify_pr_id=None):
        wp = self._write_provider(token)
        if verify_pr_id is not None:
            wp.api.json(f"pulls/{verify_pr_id}")  # rejected -> PostError
        if remember:
            save_pat(self.api.host, token)
        return wp
