"""GitLab (gitlab.com) provider, REST v4 client and URL helpers."""
import contextlib
from datetime import datetime, timedelta, timezone
import difflib
import getpass
import hashlib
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
MAX_TRACE_BYTES = 4 << 20  # cap GitLab job log downloads at 4 MB
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def is_gitlab_url(url):
    """Return True if `url` points at gitlab.com or uses a GitLab merge request path."""
    if not url or "://" not in url:
        return False
    u = urllib.parse.urlparse(url)
    host = (u.hostname or "").lower()
    return host == "gitlab.com" or "/-/merge_requests/" in u.path


def normalize_repo_url(url):
    """Trim a GitLab project or merge request URL back to https://gitlab.com/<group>/<project>."""
    u = urllib.parse.urlparse(url)
    path = u.path.rstrip("/")
    if "/-/" in path:
        path = path.split("/-/", 1)[0]
    if path.endswith(".git"):
        path = path[:-4]
    parts = [p for p in path.split("/") if p]
    if len(parts) < 2:
        sys.exit("That does not look like a GitLab repo URL (expected https://gitlab.com/<group>/<project>).")
    return f"{u.scheme}://{u.netloc}/" + "/".join(parts)


def parse_target(arg, default_repo=None):
    """Return (origin, project_path, mr_iid) from a GitLab MR URL or bare number."""
    if arg.isdigit():
        if not default_repo:
            sys.exit("A bare MR number needs a saved repo. Use a full MR URL, or save one with\n"
                     "  --add-repo NAME <repo or MR URL>")
        arg = f"{default_repo.rstrip('/')}/-/merge_requests/{arg}"
    u = urllib.parse.urlparse(arg)
    path = u.path.rstrip("/")
    if "/-/merge_requests/" not in path:
        sys.exit("Could not parse that as a GitLab merge request URL or number.")
    proj_part, rest = path.split("/-/merge_requests/", 1)
    proj_segments = [urllib.parse.unquote(p) for p in proj_part.split("/") if p]
    rest_segments = [p for p in rest.split("/") if p]
    if len(proj_segments) < 2 or not rest_segments or not rest_segments[0].isdigit():
        sys.exit("Could not parse that as a GitLab merge request URL or number.")
    origin = f"{u.scheme}://{u.netloc}"
    return origin, "/".join(proj_segments), int(rest_segments[0])


def _glab_token(host="gitlab.com"):
    """Try reading a token from the `glab` CLI if installed. Returns token or None."""
    exe = shutil.which("glab")
    if not exe:
        return None
    for cmd in ([exe, "config", "get", "token", "--host", host],
                [exe, "auth", "status", "--hostname", host, "-t"]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.returncode == 0:
            out = (r.stdout or "").strip()
            if cmd[1] == "config" and out and out.lower() != "null" and "\n" not in out:
                return out
            for line in (r.stdout + "\n" + r.stderr).splitlines():
                if "Token:" in line:
                    tok = line.split("Token:", 1)[1].strip()
                    if tok and not set(tok) <= {"*"}:
                        return tok
    return None


def _obtain_gitlab_token(host, force_new=False):
    """Token from GITLAB_TOKEN, glab CLI, saved copy, or prompt. Returns (token, source)."""
    if force_new:
        return obtain_pat(host, "GITLAB_TOKEN", f"GitLab token for {host}", True)
    if os.environ.get("GITLAB_TOKEN"):
        return os.environ["GITLAB_TOKEN"], "environment"
    cli_tok = _glab_token(host)
    if cli_tok:
        return cli_tok, "cli"
    return obtain_pat(host, "GITLAB_TOKEN", f"GitLab token for {host}", False)


class _StripAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Strip Authorization / PRIVATE-TOKEN headers when redirected to a different host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        orig_host = urllib.parse.urlparse(req.full_url).netloc
        dest_host = urllib.parse.urlparse(new_req.full_url).netloc
        if orig_host != dest_host:
            for h in list(new_req.headers):
                if h.lower() in ("authorization", "private-token"):
                    del new_req.headers[h]
            for h in list(new_req.unredirected_hdrs):
                if h.lower() in ("authorization", "private-token"):
                    del new_req.unredirected_hdrs[h]
        return new_req


class GitLabApi:
    """Low-level GitLab REST API v4 client (urllib only, with safe cross-host redirects)."""

    def __init__(self, origin, project_path, token, host, source="environment", env_var="GITLAB_TOKEN"):
        self.origin = origin.rstrip("/")
        self.project_path = project_path
        self.project_id = urllib.parse.quote(project_path, safe="")
        self.base = f"{self.origin}/api/v4/projects/{self.project_id}"
        self.host = host
        self.source = source  # "environment", "cli", "saved", "prompt" or "web"
        self.env_var = env_var
        self._opener = urllib.request.build_opener(_StripAuthRedirectHandler())
        self.set_token(token)

    def set_token(self, token):
        self.token = token
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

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
            sys.exit("The token from glab was rejected (invalid or expired). Run `glab auth login`.")
        if not sys.stdin.isatty():
            sys.exit("Token rejected (invalid or expired). Run with --set-pat to replace it.")
        print("The GitLab token was rejected by the server (expired or revoked).")
        tok = getpass.getpass("New GitLab token: ").strip()
        if not tok:
            sys.exit("No token entered. The saved token was left unchanged.")
        self.set_token(tok)
        if self.source == "saved":
            self._unsaved = tok

    def _request_raw(self, url, *, missing_ok=False, max_bytes=None, extra_headers=None):
        try:
            hdrs_in = dict(self.headers)
            if extra_headers:
                hdrs_in.update(extra_headers)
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
            if e.code == 416 and extra_headers and "Range" in extra_headers:
                return b"", {}
            if max_bytes is not None:
                raise PostError(f"HTTP {e.code} {e.reason}") from e
            sys.exit(f"HTTP {e.code} {e.reason} for {url}")
        except urllib.error.URLError as e:
            if max_bytes is not None:
                raise PostError(f"could not reach server: {e.reason}") from e
            sys.exit(f"Could not reach server: {e.reason}")

    def raw_with_headers(self, endpoint, /, *, missing_ok=False, max_bytes=None, extra_headers=None, **params):
        qs = urllib.parse.urlencode(params)
        url = f"{self.base}/{endpoint}" + (f"?{qs}" if qs else "")
        try:
            body, hdrs = self._request_raw(url, missing_ok=missing_ok, max_bytes=max_bytes,
                                           extra_headers=extra_headers)
        except AuthError:
            self.reauth()
            try:
                body, hdrs = self._request_raw(url, missing_ok=missing_ok, max_bytes=max_bytes,
                                               extra_headers=extra_headers)
            except AuthError:
                sys.exit("The new GitLab token was also rejected (nothing was saved).")
        self._commit_token()
        return body, hdrs

    def raw(self, endpoint, /, *, missing_ok=False, max_bytes=None, extra_headers=None, **params):
        body, _ = self.raw_with_headers(endpoint, missing_ok=missing_ok, max_bytes=max_bytes,
                                        extra_headers=extra_headers, **params)
        return body

    def json(self, endpoint, /, *, missing_ok=False, **params):
        body = self.raw(endpoint, missing_ok=missing_ok, **params)
        if body is None:
            return None
        try:
            return json.loads(body)
        except ValueError:
            sys.exit("Response was not JSON. Check the GitLab URL.")

    def paginate(self, endpoint, /, *, max_items=None, **params):
        out, page = [], 1
        while True:
            body, hdrs = self.raw_with_headers(endpoint, per_page=100, page=page, **params)
            if body is None:
                return out
            try:
                chunk = json.loads(body)
            except ValueError:
                sys.exit("Response was not JSON. Check the GitLab URL.")
            if not isinstance(chunk, list):
                return out
            out.extend(chunk)
            if max_items is not None and len(out) >= max_items:
                return out[:max_items]
            nxt = (hdrs.get("X-Next-Page") or "").strip() if hasattr(hdrs, "get") else ""
            if not nxt or not nxt.isdigit() or int(nxt) <= page:
                return out
            page = int(nxt)

    def send(self, method, endpoint, body):
        url = f"{self.base}/{endpoint}"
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
                        sys.exit("The new GitLab token was also rejected.")
                    self.reauth()
                    continue
                detail = e.read().decode("utf-8", "replace")[:300]
                raise PostError(f"HTTP {e.code} {e.reason}: {detail}") from e
            except urllib.error.URLError as e:
                raise PostError(f"Could not reach server: {e.reason}") from e


# ---- GitLab JSON -> common model adapters ----

def _user_name(u):
    if not isinstance(u, dict):
        return ""
    return u.get("name") or u.get("username") or ""


def _adapt_pr(raw, approvals=None):
    approved_names = []
    seen = set()
    for entry in (approvals or {}).get("approved_by") or []:
        name = _user_name(entry.get("user") if isinstance(entry, dict) else entry)
        if name and name not in seen:
            seen.add(name)
            approved_names.append(name)
    reviewers = [make_reviewer(name=n, vote="approved", required=False) for n in approved_names]
    for r in raw.get("reviewers") or []:
        name = _user_name(r)
        if name and name not in seen:
            seen.add(name)
            reviewers.append(make_reviewer(name=name, vote="no vote", required=False))

    diff_refs = raw.get("diff_refs") or {}
    return make_pr(
        id=raw["iid"],
        title=raw.get("title", ""),
        status=raw.get("state", "unknown"),
        author=_user_name(raw.get("author")),
        created=raw.get("created_at", ""),
        source=raw.get("source_branch", ""),
        target=raw.get("target_branch", ""),
        merge_status=raw.get("detailed_merge_status") or raw.get("merge_status") or "unknown",
        description=raw.get("description") or "",
        head_commit=raw.get("sha") or diff_refs.get("head_sha") or "",
        reviewers=reviewers,
    )


def _adapt_diff_entry(d):
    if d.get("new_file"):
        change = "add"
    elif d.get("deleted_file"):
        change = "delete"
    elif d.get("renamed_file"):
        change = "rename"
    else:
        change = "edit"
    new_path = d.get("new_path") or d.get("old_path") or ""
    old_path = d.get("old_path") or new_path
    path = "/" + new_path.lstrip("/")
    orig = ("/" + old_path.lstrip("/")) if d.get("renamed_file") and old_path else None
    return make_changed_file(path=path, change=change, original_path=orig, tracking_id=None)


def _adapt_discussion(raw, versions_by_head, latest_iter):
    raw_notes = raw.get("notes") or []
    first = raw_notes[0] if raw_notes else {}
    root_comment_id = first.get("id")
    root_author = _user_name(first.get("author"))
    comments = [
        make_comment(
            id=n.get("id"),
            author=_user_name(n.get("author")),
            created=n.get("created_at", ""),
            text=n.get("body", ""),
        )
        for n in raw_notes
        if not n.get("system") and n.get("body")
    ]
    pos = first.get("position") or {}
    raw_path = pos.get("new_path") or pos.get("old_path") or ""
    file_path = ("/" + raw_path.lstrip("/")) if raw_path else "(general)"

    new_line = pos.get("new_line")
    old_line = pos.get("old_line")
    lr = pos.get("line_range") or {}
    lr_start = lr.get("start") or {}
    lr_end = lr.get("end") or {}
    if new_line is not None:
        side = "right"
        line = lr_start.get("new_line") or new_line
        end_line = lr_end.get("new_line") or new_line
    elif old_line is not None:
        side = "left"
        line = lr_start.get("old_line") or old_line
        end_line = lr_end.get("old_line") or old_line
    else:
        side = line = end_line = None

    head_sha = pos.get("head_sha") or ""
    it_id = versions_by_head.get(head_sha, latest_iter)

    resolvable = [n for n in raw_notes if n.get("resolvable")]
    if resolvable:
        status = "resolved" if all(n.get("resolved") for n in resolvable) else "unresolved"
    else:
        status = "resolved" if first.get("resolved") else "unresolved"

    return make_thread(
        id=raw["id"],
        status=status,
        path=file_path,
        line=line,
        end_line=end_line,
        side=side,
        iter=it_id,
        comments=comments,
        root_comment_id=root_comment_id,
        root_author=root_author,
    )


def _diff_line_info(diff_text, target_line, *, new_file=False):
    """Map a 1-based new-file line number using a unified diff patch.

    Returns (kind, old_line, old_code) where:
      - kind is 'new' (added line; old_line is None) or 'ctx' (unchanged line; old_line is int)
      - old_code is the old-side line number used in GitLab's line_code hash
    """
    if new_file:
        return "new", None, 0
    if not diff_text:
        return "new", None, target_line
    delta = 0
    old_ln = new_ln = 0
    in_hunk = False
    for raw in diff_text.splitlines():
        m = _HUNK_RE.match(raw)
        if m:
            hunk_old, hunk_new = int(m.group(1)), int(m.group(2))
            if target_line < hunk_new:
                mapped = max(1, target_line - delta)
                return "ctx", mapped, mapped
            old_ln, new_ln = hunk_old, hunk_new
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if raw.startswith("+"):
            if new_ln == target_line:
                return "new", None, old_ln
            new_ln += 1
            delta += 1
        elif raw.startswith("-"):
            old_ln += 1
            delta -= 1
        elif raw.startswith("\\"):
            continue
        else:
            if new_ln == target_line:
                return "ctx", old_ln, old_ln
            old_ln += 1
            new_ln += 1
    mapped = max(1, target_line - delta)
    return "ctx", mapped, mapped


def _line_ref(file_hash, kind, old_ln, old_code, new_ln):
    return {
        "line_code": f"{file_hash}_{old_code}_{new_ln}",
        "type": "new" if kind == "new" else None,
        "old_line": old_ln,
        "new_line": new_ln,
    }


def _ts(text):
    try:
        return datetime.strptime((text or "")[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def _pipeline_iteration(raw_pipe, iterations):
    sha = raw_pipe.get("sha") or ""
    if sha:
        for it in iterations:
            if (it.get("commit") or "").startswith(sha[:12]):
                return it["id"]
    created, best = _ts(raw_pipe.get("created_at")), None
    for it in iterations:
        made = _ts(it.get("created"))
        if created and made and made <= created:
            best = it["id"]
    return best


class GitLabProvider(Provider):
    """GitLab (gitlab.com) implementation of the common Provider interface."""

    name = "gitlab"
    valid_statuses = STATUSES
    supports_tracking_id = False
    string_thread_ids = True

    def __init__(self, api, repo_label=None):
        self.api = api
        self.repo_label = repo_label if repo_label is not None else api.project_path
        self._raw_pr = None
        self._raw_threads = None
        self._versions = {}       # iter_id -> {version_id, base_sha, start_sha, head_sha}
        self._versions_by_head = {}  # head_sha -> iter_id
        self._version_diffs = {}  # iter_id -> raw GitLab diff dicts

    @classmethod
    def open(cls, target, base_repo=None, *, api_version=None, force_new_pat=False, write=False):
        origin, project_path, mr_iid = parse_target(target, base_repo)
        host = urllib.parse.urlparse(origin).netloc
        token, source = _obtain_gitlab_token(host, force_new=force_new_pat)
        api = GitLabApi(origin, project_path, token, host, source=source)
        return cls(api, project_path), mr_iid

    @classmethod
    def target_info(cls, target, base_repo=None):
        _, project_path, mr_iid = parse_target(target, base_repo)
        return mr_iid, project_path

    @classmethod
    def set_pat_for_repo(cls, base_repo, *, write=False):
        host = urllib.parse.urlparse(base_repo).netloc
        obtain_pat(host, "GITLAB_TOKEN", f"GitLab token for {host}", True)

    def get_pr(self, pr_id):
        raw = self.api.json(f"merge_requests/{pr_id}")
        self._raw_pr = raw
        approvals = None
        try:
            with self.soft_auth():
                approvals = self.api.json(f"merge_requests/{pr_id}/approvals", missing_ok=True)
        except SystemExit:
            approvals = None
        return _adapt_pr(raw, approvals)

    def list_iterations(self, pr_id):
        raw_versions = self.api.paginate(f"merge_requests/{pr_id}/versions")
        # GitLab returns newest-first; reverse so iteration 1 is the oldest diff version.
        ordered = list(reversed(raw_versions))
        self._versions = {}
        self._versions_by_head = {}
        self._version_diffs = {}
        out = []
        for idx, v in enumerate(ordered, start=1):
            base_sha = v.get("base_commit_sha") or v.get("start_commit_sha") or ""
            start_sha = v.get("start_commit_sha") or base_sha
            head_sha = v.get("head_commit_sha") or ""
            self._versions[idx] = {
                "version_id": v["id"],
                "base_sha": base_sha,
                "start_sha": start_sha,
                "head_sha": head_sha,
            }
            if head_sha:
                self._versions_by_head[head_sha] = idx
            out.append(make_iteration(
                id=idx,
                created=v.get("created_at", ""),
                description="",
                base_commit=base_sha,
                commit=head_sha,
            ))
        return out

    def _ensure_versions(self, pr_id):
        if not self._versions:
            self.list_iterations(pr_id)

    def _get_version_diffs(self, pr_id, iteration_id):
        if iteration_id not in self._version_diffs:
            cur = self._versions.get(iteration_id)
            if not cur:
                return []
            detail = self.api.json(f"merge_requests/{pr_id}/versions/{cur['version_id']}")
            self._version_diffs[iteration_id] = detail.get("diffs") or []
        return self._version_diffs[iteration_id]

    def list_changes(self, pr_id, iteration_id, compare_to=None, *, warn_skipped=False):
        self._ensure_versions(pr_id)
        cur = self._versions.get(iteration_id)
        if not cur:
            return []
        if compare_to is None:
            diffs = self._get_version_diffs(pr_id, iteration_id)
        else:
            prev = self._versions.get(compare_to)
            if not prev or prev["head_sha"] == cur["head_sha"]:
                return []
            # straight=true compares prev..cur directly (handles rebases and force-pushes).
            comp = self.api.json("repository/compare",
                                 **{"from": prev["head_sha"], "to": cur["head_sha"], "straight": "true"})
            diffs = comp.get("diffs") or []
        return [_adapt_diff_entry(d) for d in diffs if d.get("new_path") or d.get("old_path")]

    def read_file(self, path, commit):
        rel = path.lstrip("/")
        if not rel or not commit:
            return None
        encoded = urllib.parse.quote(rel, safe="")
        return self.api.raw(f"repository/files/{encoded}/raw", missing_ok=True, ref=commit)

    def list_threads(self, pr_id, latest_iter=0):
        raw = self.api.paginate(f"merge_requests/{pr_id}/discussions")
        self._raw_threads = raw
        return [_adapt_discussion(d, self._versions_by_head, latest_iter) for d in raw]

    def raw_pr(self, pr):
        return self._raw_pr if self._raw_pr is not None else pr

    def raw_threads(self, threads):
        return self._raw_threads if self._raw_threads is not None else threads

    def post_comment(self, pr_id, draft):
        body = {"body": draft["text"]}
        if draft.get("path"):
            it_id = draft.get("iter")
            ver = self._versions.get(it_id)
            if not ver:
                self.list_iterations(pr_id)
                ver = self._versions.get(it_id)
            if not ver and self._versions:
                it_id = max(self._versions)
                ver = self._versions[it_id]
            if not ver:
                raise PostError("Cannot determine MR diff version SHAs for line comment.")
            rel = draft["path"].lstrip("/")
            diffs = self._get_version_diffs(pr_id, it_id)
            entry = next((d for d in diffs if d.get("new_path") == rel or d.get("old_path") == rel), None)
            old_path = (entry.get("old_path") if entry else None) or rel
            pos = {
                "position_type": "text" if draft.get("line") else "file",
                "base_sha": ver["base_sha"],
                "start_sha": ver["start_sha"],
                "head_sha": ver["head_sha"],
                "old_path": old_path,
                "new_path": rel,
            }
            if draft.get("line"):
                line = draft["line"]
                end_line = draft.get("endLine")
                diff_text = (entry.get("diff") if entry else "") or ""
                is_new_file = bool(entry and entry.get("new_file"))
                if not is_new_file and not diff_text:
                    # Large or collapsed GitLab diff: rebuild unified diff locally so context lines map accurately.
                    old_b = self.read_file(old_path, ver["base_sha"])
                    new_b = self.read_file(rel, ver["head_sha"])
                    if old_b is not None and new_b is not None and b"\0" not in old_b and b"\0" not in new_b:
                        a = old_b.decode("utf-8", "replace").splitlines(keepends=True)
                        b = new_b.decode("utf-8", "replace").splitlines(keepends=True)
                        diff_text = "".join(difflib.unified_diff(a, b, old_path, rel))
                s_kind, s_old, s_code = _diff_line_info(diff_text, line, new_file=is_new_file)
                if end_line and end_line > line:
                    e_kind, e_old, e_code = _diff_line_info(diff_text, end_line, new_file=is_new_file)
                    pos["new_line"] = end_line
                    if e_old is not None:
                        pos["old_line"] = e_old
                    file_hash = hashlib.sha1(rel.encode("utf-8")).hexdigest()
                    pos["line_range"] = {
                        "start": _line_ref(file_hash, s_kind, s_old, s_code, line),
                        "end": _line_ref(file_hash, e_kind, e_old, e_code, end_line),
                    }
                else:
                    pos["new_line"] = line
                    if s_old is not None:
                        pos["old_line"] = s_old
            body["position"] = pos
        self.api.send("POST", f"merge_requests/{pr_id}/discussions", body)

    def post_reply(self, pr_id, thread_obj, text):
        self.api.send("POST", f"merge_requests/{pr_id}/discussions/{thread_obj['id']}/notes",
                      {"body": text})

    def set_thread_status(self, pr_id, thread_id, status):
        self.api.send("PUT", f"merge_requests/{pr_id}/discussions/{thread_id}",
                      {"resolved": status == "resolved"})

    def list_builds(self, pr_id, pr, iterations, limit=20):
        raw_pipes = self.api.paginate(f"merge_requests/{pr_id}/pipelines", max_items=limit)
        found, seen = [], set()
        for p in raw_pipes:
            it_id = _pipeline_iteration(p, iterations)
            pipe_name = p.get("name") or p.get("source") or f"pipeline #{p['id']}"
            key = (pipe_name, it_id)
            if key in seen:
                continue
            seen.add(key)
            raw_status = p.get("status", "")
            done = raw_status in ("success", "failed", "canceled", "skipped")
            found.append(make_build(
                id=p["id"],
                number=str(p.get("iid") or p["id"]),
                iter=it_id,
                status="completed" if done else raw_status,
                result=raw_status,
                pipeline=pipe_name,
                url=p.get("web_url") or f"{self.api.origin}/{self.api.project_path}/-/pipelines/{p['id']}",
            ))
        return found

    def _pipeline_jobs(self, pipeline_id):
        return self.api.paginate(f"pipelines/{pipeline_id}/jobs")

    def _read_trace(self, job_id, jname):
        try:
            body, hdrs = self.api.raw_with_headers(
                f"jobs/{job_id}/trace",
                missing_ok=True,
                max_bytes=MAX_TRACE_BYTES,
                extra_headers={"Range": f"bytes=-{MAX_TRACE_BYTES}"},
            )
            if body is None:
                return None
            # If the server returned a partial tail slice, drop the leading partial line.
            cr = (hdrs.get("Content-Range") or "") if hasattr(hdrs, "get") else ""
            if cr.startswith("bytes ") and not cr.startswith("bytes 0-"):
                nl = body.find(b"\n")
                if nl != -1:
                    body = body[nl + 1:]
            return body
        except PostError as e:
            print(f"  job {jname} log skipped ({e})", file=sys.stderr)
            return None

    def _should_read_job_log(self, cfg, job, jname):
        steps = cfg.get("steps")
        if steps == []:
            return False
        if steps is None:
            # By default only fetch logs for failed/warning jobs to avoid downloading huge passing logs.
            return job.get("status") in ("failed", "warning")
        return matches_step(cfg, jname)

    def build_findings(self, build_obj, opts, outdir):
        cfg = opts["config"] if "config" in opts else _analysis.resolve_config(opts, self)
        out, skipped = [], []
        jobs = self._pipeline_jobs(build_obj["id"])
        for job in jobs:
            jname = job.get("name") or f"job-{job['id']}"
            # 1. Job log warnings (capped at MAX_TRACE_BYTES; passing logs opt-in via jobs config)
            if self._should_read_job_log(cfg, job, jname):
                trace = self._read_trace(job["id"], jname)
                if trace:
                    out += _analysis.parse_text(trace.decode("utf-8", "replace"), f"job {jname}")
            # 2. Job artifacts archive (controlled by artifacts rules)
            if not cfg.get("artifacts"):
                continue
            art_file = job.get("artifacts_file")
            arts = job.get("artifacts") or []
            has_archive = bool(art_file) or any(a.get("file_type") == "archive" for a in arts)
            report_types = sorted({
                a.get("file_type") for a in arts
                if a.get("file_type") and a.get("file_type") not in ("archive", "metadata", "trace")
            })
            if not has_archive:
                if report_types:
                    print(f"  job {jname}: has report artifact(s) ({', '.join(report_types)}) "
                          "but no downloadable archive; add the report file to artifacts:paths "
                          "in .gitlab-ci.yml to read it", file=sys.stderr)
                continue
            art_names = [jname]
            if isinstance(art_file, dict) and art_file.get("filename"):
                art_names.append(art_file["filename"])
            for a in arts:
                if a.get("filename"):
                    art_names.append(a["filename"])
            rules = []
            for candidate in art_names:
                for r in matching_artifact_rules(cfg, candidate):
                    if r not in rules:
                        rules.append(r)
            if not rules:
                continue
            try:
                blob = self.api.raw(f"jobs/{job['id']}/artifacts", missing_ok=True,
                                    max_bytes=_analysis.MAX_ARTIFACT_BYTES)
            except PostError as e:
                print(f"  artifact {jname}: skipped ({e})", file=sys.stderr)
                continue
            if not blob:
                continue
            # Use job-{id} for disk storage so untrusted job names cannot create path segments.
            found, art_skipped = _analysis.extract_zip_findings(
                blob, build_obj["id"], f"job-{job['id']}", outdir, rules=rules)
            out += found
            skipped += art_skipped
        if skipped:
            print(f"  build {build_obj['id']}: {len(skipped)} artifact file(s) in formats I do not read "
                  f"(kept on disk), e.g. {skipped[0]}", file=sys.stderr)
        return out

    def build_info(self, build_obj):
        steps, artifacts = [], []
        for job in self._pipeline_jobs(build_obj["id"]):
            jname = job.get("name") or f"job-{job['id']}"
            status = job.get("status") or ""
            stage = job.get("stage") or "job"
            if status in ("failed", "warning"):
                trace = self._read_trace(job["id"], jname)
                parsed = _analysis.parse_text(trace.decode("utf-8", "replace"), f"job {jname}") if trace else []
                steps.append({
                    "name": jname,
                    "kind": f"{stage}, {status}",
                    "issues": len(parsed),
                    "located": sum(1 for f in parsed if f.get("raw") and f.get("line")),
                })
            else:
                steps.append({
                    "name": jname,
                    "kind": f"{stage}, {status or 'ok'}",
                    "issues": None,
                    "located": 0,
                    "note": "passing job log not fetched by default (set jobs in .pr_pull.json to read)",
                })
            art_file = job.get("artifacts_file")
            arts = job.get("artifacts") or []
            has_archive = bool(art_file) or any(a.get("file_type") == "archive" for a in arts)
            if has_archive:
                fname = art_file.get("filename") if isinstance(art_file, dict) else "artifacts.zip"
                artifacts.append({"name": jname, "kind": fname or "artifacts.zip"})
            else:
                report_types = sorted({
                    a.get("file_type") for a in arts
                    if a.get("file_type") and a.get("file_type") not in ("archive", "metadata", "trace")
                })
                if report_types:
                    artifacts.append({
                        "name": jname,
                        "kind": ", ".join(report_types) + " report",
                        "report_only": True,
                    })
        return {"steps_heading": "Jobs", "steps": steps, "artifacts": artifacts}

    def file_history(self, paths, branch, days=90, cap=40):
        since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT00:00:00Z")
        out = {}
        for path in track(sorted(paths)[:cap], "File history"):
            try:
                commits = self.api.json(
                    "repository/commits", missing_ok=True,
                    ref_name=branch, path=path.lstrip("/"), since=since, per_page=100)
            except SystemExit as e:
                print(f"\n  git history unavailable ({e}), skipped", file=sys.stderr)
                return None
            if not isinstance(commits, list):
                commits = []
            out[path] = {
                "commits": len(commits),
                "authors": len({c.get("author_name") for c in commits if c.get("author_name")}),
                "last": ((commits[0].get("authored_date") or commits[0].get("created_at") or "")[:10]) if commits else "",
                "log": [
                    {"id": c["id"], "a": c.get("author_name", ""),
                     "d": (c.get("authored_date") or c.get("created_at") or "")[:10],
                     "m": (c.get("title") or (c.get("message") or "").split("\n")[0])[:160]}
                    for c in commits[:30] if c.get("id")
                ],
            }
        web = f"{self.api.origin}/{self.api.project_path}"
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
        write_api = GitLabApi(self.api.origin, self.api.project_path, token,
                              self.api.host, source="web")
        wp = GitLabProvider(write_api, self.repo_label)
        wp._versions = dict(self._versions)
        wp._versions_by_head = dict(self._versions_by_head)
        wp._version_diffs = dict(self._version_diffs)
        return wp

    def default_write_provider(self):
        return self._write_provider(self.api.token) if self.api.token else None

    def with_write_token(self, token, *, remember=False, verify_pr_id=None):
        wp = self._write_provider(token)
        if verify_pr_id is not None:
            wp.list_threads(verify_pr_id)  # rejected -> PostError
        if remember:
            save_pat(self.api.host, token)
        return wp
