"""Azure DevOps Server provider, REST client and URL helpers."""
import base64
import contextlib
from datetime import datetime, timedelta, timezone
import getpass
import json
import os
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

VOTES = {
    10: "approved",
    5: "approved with suggestions",
    0: "no vote",
    -5: "waiting for author",
    -10: "rejected",
}

STATUSES = frozenset({"active", "fixed", "wontFix", "closed", "byDesign", "pending"})


def short_ref(ref):
    return (ref or "").removeprefix("refs/heads/")


def normalize_repo_url(url):
    """Trim an Azure DevOps repo or PR URL back to .../_git/<repo>, or exit on error."""
    u = urllib.parse.urlparse(url)
    parts = [p for p in u.path.split("/") if p]
    if "_git" not in parts or parts.index("_git") + 1 >= len(parts):
        sys.exit("That does not look like a repo URL (expected .../_git/<repo>).")
    return f"{u.scheme}://{u.netloc}/" + "/".join(parts[:parts.index("_git") + 2])


def parse_target(arg, default_repo=None):
    """Return (collection_url, project, repo, pr_id) from a PR URL or number."""
    if arg.isdigit():
        if not default_repo:
            sys.exit("A bare PR number needs a saved repo. Use a full PR URL, or save one with\n"
                     "  --add-repo NAME <repo or PR URL>")
        arg = f"{default_repo}/pullrequest/{arg}"
    u = urllib.parse.urlparse(arg)
    parts = [urllib.parse.unquote(p) for p in u.path.split("/") if p]
    try:
        g = parts.index("_git")
        pr_id = int(parts[parts.index("pullrequest") + 1])
        repo = parts[g + 1]
        project = parts[g - 1]
    except (ValueError, IndexError):
        sys.exit("Could not parse that as a pull request URL or number.")
    prefix = "".join("/" + urllib.parse.quote(p) for p in parts[:g - 1])
    return f"{u.scheme}://{u.netloc}{prefix}", project, repo, pr_id


class Api:
    """Low-level Azure DevOps Server REST client."""

    def __init__(self, collection, project, repo, pat, version, host, source, env_var="ADO_PAT"):
        q = urllib.parse.quote
        self.collection = collection
        self.project = project
        self.repo = repo
        self.root = f"{collection}/{q(project)}/_apis"  # project-level APIs (builds)
        self.base = f"{self.root}/git/repositories/{q(repo)}"
        self.version = version
        self.host = host
        self.source = source  # "environment", "saved", "prompt" or "web"
        self.env_var = env_var
        self.set_pat(pat)

    def set_pat(self, pat):
        self.pat = pat
        token = base64.b64encode(f":{pat}".encode()).decode()
        self.headers = {"Authorization": f"Basic {token}"}

    soft_auth = False  # True for optional extras: a refusal must not prompt for or replace the PAT
    _unsaved = None

    def _commit_pat(self):
        """Save a replacement PAT only once the server has accepted it."""
        if self._unsaved:
            save_pat(self.host, self._unsaved)
            self._unsaved = None

    def reauth(self):
        if self.soft_auth:
            sys.exit("the server refused the saved token for this request")
        if self.source == "web":
            raise PostError("The token was rejected by the server (invalid or expired).")
        if self.source == "environment":
            sys.exit(f"The PAT in {self.env_var} was rejected (invalid or expired). "
                     "Update or unset it.")
        if not sys.stdin.isatty():
            sys.exit("PAT rejected (invalid or expired). Run with --set-pat to replace it.")
        print("The PAT was rejected by the server (expired or revoked).")
        pat = getpass.getpass("New personal access token: ").strip()
        if not pat:
            sys.exit("No token entered. The saved token was left unchanged.")
        self.set_pat(pat)
        if self.source == "saved":
            self._unsaved = pat

    def raw(self, endpoint, /, *, missing_ok=False, root=False, **params):
        """GET under the repository, or under the project's _apis when root=True."""
        try:
            return self._fetch(endpoint, params, missing_ok, root)
        except AuthError:
            self.reauth()
        try:
            body = self._fetch(endpoint, params, missing_ok, root)
        except AuthError:
            sys.exit("The new PAT was also rejected (nothing was saved). Check it has Code (Read) scope.")
        self._commit_pat()
        return body

    def _fetch(self, endpoint, params, missing_ok, root=False):
        params = {**params, "api-version": self.version}
        url = f"{self.root if root else self.base}/{endpoint}?{urllib.parse.urlencode(params)}"
        try:
            req = urllib.request.Request(url, headers=self.headers)
            with urllib.request.urlopen(req, timeout=60) as r:
                if r.status == 203:  # sign-in page returned instead of data
                    raise AuthError
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise AuthError from e
            if e.code == 404 and missing_ok:
                return None
            sys.exit(f"HTTP {e.code} {e.reason} for {url}")
        except urllib.error.URLError as e:
            sys.exit(f"Could not reach server: {e.reason}")

    def fetch_url(self, url, max_bytes):
        """GET an absolute URL on this same server, refusing to read more than max_bytes."""
        if urllib.parse.urlparse(url).netloc != urllib.parse.urlparse(self.base).netloc:
            raise PostError("Refusing to send the token to a different host.")
        for attempt in (1, 2):
            try:
                req = urllib.request.Request(url, headers=self.headers)
                with urllib.request.urlopen(req, timeout=120) as r:
                    if r.status == 203:
                        raise AuthError
                    chunks, total = [], 0
                    while chunk := r.read(1 << 20):
                        total += len(chunk)
                        if total > max_bytes:
                            raise PostError(f"download is over {max_bytes >> 20} MB, skipped")
                        chunks.append(chunk)
                    self._commit_pat()
                    return b"".join(chunks)
            except urllib.error.HTTPError as e:
                if e.code != 401:
                    raise PostError(f"HTTP {e.code} {e.reason}") from e
            except AuthError:
                pass
            except urllib.error.URLError as e:
                raise PostError(f"could not reach server: {e.reason}") from e
            if attempt == 2:
                sys.exit("The new PAT was also rejected.")
            self.reauth()

    def send(self, method, endpoint, body):
        """POST/PATCH JSON. Never retried after a server error, so nothing posts twice."""
        for attempt in (1, 2):
            try:
                return self._send(method, endpoint, body)
            except AuthError:
                if attempt == 2:
                    sys.exit("The new PAT was also rejected.")
                self.reauth()

    def _send(self, method, endpoint, body):
        url = f"{self.base}/{endpoint}?api-version={self.version}"
        req = urllib.request.Request(
            url, data=json.dumps(body).encode(), method=method,
            headers={**self.headers, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                if r.status == 203:
                    raise AuthError
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise AuthError from e
            hint = " (token needs Code (Read & write): run --set-write-pat)" if e.code == 403 else ""
            detail = e.read().decode("utf-8", "replace")[:300]
            raise PostError(f"HTTP {e.code} {e.reason}{hint}: {detail}") from e
        except urllib.error.URLError as e:
            raise PostError(f"Could not reach server: {e.reason}") from e

    def json(self, endpoint, /, **params):
        body = self.raw(endpoint, **params)
        try:
            return json.loads(body)
        except ValueError:
            sys.exit("Response was not JSON. Check the URL and API version.")


# ---- ADO JSON -> common model adapters ----

def _adapt_pr(raw):
    reviewers = [
        make_reviewer(
            name=r["displayName"],
            vote=VOTES.get(r.get("vote", 0), str(r.get("vote"))),
            required=bool(r.get("isRequired")),
        )
        for r in raw.get("reviewers", [])
    ]
    return make_pr(
        id=raw["pullRequestId"],
        title=raw["title"],
        status=raw["status"],
        author=raw["createdBy"]["displayName"],
        created=raw["creationDate"],
        source=short_ref(raw["sourceRefName"]),
        target=short_ref(raw["targetRefName"]),
        merge_status=raw.get("mergeStatus", "unknown"),
        description=raw.get("description") or "",
        head_commit=(raw.get("lastMergeSourceCommit") or {}).get("commitId", ""),
        reviewers=reviewers,
    )


def _adapt_iteration(raw):
    return make_iteration(
        id=raw["id"],
        created=raw.get("createdDate", ""),
        description=raw.get("description") or "",
        base_commit=(raw.get("commonRefCommit") or {}).get("commitId", ""),
        commit=(raw.get("sourceRefCommit") or {}).get("commitId", ""),
    )


def _adapt_thread(raw, latest_iter):
    raw_comments = raw.get("comments") or []
    first_raw = raw_comments[0] if raw_comments else {}
    root_comment_id = first_raw.get("id")
    root_author = (first_raw.get("author") or {}).get("displayName", "")
    comments = [
        make_comment(
            id=c.get("id"),
            author=c["author"]["displayName"],
            created=c.get("publishedDate", ""),
            text=c["content"],
        )
        for c in raw_comments
        if c.get("commentType") != "system" and not c.get("isDeleted") and c.get("content")
    ]
    ctx = raw.get("threadContext") or {}
    prc = raw.get("pullRequestThreadContext") or {}
    track_ctx = prc.get("trackingCriteria") or {}
    it = ((prc.get("iterationContext") or {}).get("secondComparingIteration")
          or track_ctx.get("secondComparingIteration") or latest_iter)
    right = track_ctx.get("origRightFileStart") or ctx.get("rightFileStart")
    right_end = track_ctx.get("origRightFileEnd") or ctx.get("rightFileEnd")
    left = track_ctx.get("origLeftFileStart") or ctx.get("leftFileStart")
    left_end = track_ctx.get("origLeftFileEnd") or ctx.get("leftFileEnd")
    start, end = (right, right_end) if right else (left, left_end)
    return make_thread(
        id=raw["id"],
        status=str(raw.get("status", "unknown")),
        path=ctx.get("filePath") or "(general)",
        line=(start or {}).get("line"),
        end_line=(end or {}).get("line"),
        side="right" if right else ("left" if left else None),
        iter=it,
        comments=comments,
        root_comment_id=root_comment_id,
        root_author=root_author,
    )


def _ts(text):
    try:
        return datetime.strptime((text or "")[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def _iteration_of(raw_build, iterations):
    """The PR iteration a build ran for: by source commit, else by when it was queued."""
    sha = (raw_build.get("triggerInfo") or {}).get("pr.sourceSha") or ""
    if sha:
        for it in iterations:
            commit = it.get("commit") if "commit" in it else (it.get("sourceRefCommit") or {}).get("commitId", "")
            if commit.startswith(sha[:12]):
                return it["id"]
    queued, best = _ts(raw_build.get("queueTime")), None
    for it in iterations:
        made = _ts(it.get("created") if "created" in it else it.get("createdDate"))
        if queued and made and made <= queued:
            best = it["id"]
    return best


class AdoProvider(Provider):
    """Azure DevOps Server implementation of the common Provider interface."""

    name = "ado"
    valid_statuses = STATUSES
    supports_tracking_id = True

    def __init__(self, api, repo_label=None):
        self.api = api
        if repo_label is not None:
            self.repo_label = repo_label
        elif getattr(api, "project", None) and getattr(api, "repo", None):
            self.repo_label = f"{api.project}/{api.repo}"
        else:
            self.repo_label = ""
        self._repo_id = None
        self._raw_pr = None
        self._raw_threads = None

    @classmethod
    def open(cls, target, base_repo=None, *, api_version="5.0", force_new_pat=False, write=False):
        collection, project, repo, pr_id = parse_target(target, base_repo)
        host = urllib.parse.urlparse(collection).netloc
        if write:
            pat = None if force_new_pat else (
                os.environ.get("ADO_PAT_WRITE") or load_pat(host + "#write")
                or os.environ.get("ADO_PAT") or load_pat(host))
            if pat:
                source = "environment" if os.environ.get("ADO_PAT_WRITE") or (
                    os.environ.get("ADO_PAT") and not load_pat(host + "#write")) else "saved"
            else:
                pat, source = obtain_pat(host + "#write", "ADO_PAT_WRITE",
                                         f"Write token (Code, Read & write) for {host}", True)
            api = Api(collection, project, repo, pat, api_version, host + "#write", source, "ADO_PAT_WRITE")
        else:
            pat, source = obtain_pat(host, "ADO_PAT", f"Personal access token for {host}", force_new_pat)
            api = Api(collection, project, repo, pat, api_version, host, source)
        return cls(api, f"{project}/{repo}"), pr_id

    @classmethod
    def target_info(cls, target, base_repo=None):
        """Parse target without prompting for credentials; returns (pr_id, repo_label)."""
        _, project, repo, pr_id = parse_target(target, base_repo)
        return pr_id, f"{project}/{repo}"

    @classmethod
    def set_pat_for_repo(cls, base_repo, *, write=False):
        host = urllib.parse.urlparse(base_repo).netloc
        if write:
            obtain_pat(host + "#write", "ADO_PAT_WRITE", f"Write token for {host}", True)
        else:
            obtain_pat(host, "ADO_PAT", f"Personal access token for {host}", True)

    def get_pr(self, pr_id):
        raw = self.api.json(f"pullRequests/{pr_id}")
        self._raw_pr = raw
        self._repo_id = (raw.get("repository") or {}).get("id")
        return _adapt_pr(raw)

    def list_iterations(self, pr_id):
        return [_adapt_iteration(it) for it in self.api.json(f"pullRequests/{pr_id}/iterations")["value"]]

    def list_changes(self, pr_id, iteration_id, compare_to=None, *, warn_skipped=False):
        entries, skip = [], 0
        extra = {"$compareTo": compare_to} if compare_to else {}
        while True:
            d = self.api.json(f"pullRequests/{pr_id}/iterations/{iteration_id}/changes",
                              **{"$top": 1000, "$skip": skip, **extra})
            entries += d.get("changeEntries", [])
            skip = d.get("nextSkip", 0)
            if not skip:
                break
        non_folders = [c for c in entries if c.get("item") and not c["item"].get("isFolder")]
        kept = [c for c in non_folders if c["item"].get("path")]
        if warn_skipped and len(kept) < len(non_folders):
            print("  note: skipped change entries that have no file path (for example a submodule)")
        return [
            make_changed_file(
                path=c["item"]["path"],
                change=c["changeType"],
                original_path=c.get("originalPath"),
                tracking_id=c.get("changeTrackingId"),
            )
            for c in kept
        ]

    def read_file(self, path, commit):
        return self.api.raw("items", path=path, download="true", missing_ok=True,
                            **{"$format": "octetstream",
                               "versionDescriptor.version": commit,
                               "versionDescriptor.versionType": "commit"})

    def list_threads(self, pr_id, latest_iter=0):
        raw = self.api.json(f"pullRequests/{pr_id}/threads")["value"]
        self._raw_threads = raw
        return [_adapt_thread(t, latest_iter) for t in raw]

    def raw_pr(self, pr):
        return self._raw_pr if self._raw_pr is not None else pr

    def raw_threads(self, threads):
        return self._raw_threads if self._raw_threads is not None else threads

    def post_comment(self, pr_id, draft):
        body = {"comments": [{"parentCommentId": 0, "content": draft["text"], "commentType": 1}],
                "status": "active"}
        if draft.get("path"):
            body["threadContext"] = {"filePath": draft["path"]}  # whole file unless a line is given
            if draft.get("line"):
                line = draft["line"]
                last = draft.get("endLine") or line
                offset = draft.get("endOffset") if type(draft.get("endOffset")) is int else 2
                body["threadContext"].update({
                    "rightFileStart": {"line": line, "offset": 1},
                    "rightFileEnd": {"line": last, "offset": max(offset, 2)},
                })
            ctx = {"iterationContext": {"firstComparingIteration": 1,
                                        "secondComparingIteration": draft["iter"]}}
            if draft.get("tid"):
                ctx["changeTrackingId"] = draft["tid"]
            body["pullRequestThreadContext"] = ctx
        self.api.send("POST", f"pullRequests/{pr_id}/threads", body)

    def post_reply(self, pr_id, thread_obj, text):
        root = thread_obj.get("root_comment_id")
        if root is None:
            comments = thread_obj.get("comments") or []
            root = comments[0]["id"] if comments else 0
        self.api.send("POST", f"pullRequests/{pr_id}/threads/{thread_obj['id']}/comments",
                      {"content": text, "parentCommentId": root, "commentType": 1})

    def set_thread_status(self, pr_id, thread_id, status):
        self.api.send("PATCH", f"pullRequests/{pr_id}/threads/{thread_id}", {"status": status})

    def _timeline_records(self, build_id):
        body = self.api.raw(f"build/builds/{build_id}/timeline", root=True, missing_ok=True)
        return (json.loads(body).get("records") or []) if body else []

    def _timeline_findings(self, build_id, cfg):
        if cfg.get("steps") == []:
            return []
        out = []
        for rec in self._timeline_records(build_id):
            if not matches_step(cfg, rec.get("name") or ""):
                continue
            for issue in rec.get("issues") or []:
                sev = _analysis._sev(issue.get("type"))
                data = {k.lower(): v for k, v in (issue.get("data") or {}).items()}
                msg = (issue.get("message") or "").strip()
                src = f"warning in {rec.get('name', 'build')}"
                path, line = data.get("sourcepath"), data.get("linenumber")
                if not path:
                    parsed = _analysis.parse_text(msg, src)
                    if parsed:
                        out.append({**parsed[0], "sev": sev if issue.get("type") else parsed[0]["sev"]})
                        continue
                rule = data.get("code") or ""
                out.append(_analysis.finding(
                    raw=path or "",
                    line=int(line) if str(line or "").isdigit() else None,
                    col=int(data["columnnumber"]) if str(data.get("columnnumber") or "").isdigit() else None,
                    sev=sev, rule=rule, msg=msg, src=src,
                ))
        return out

    def _artifact_findings(self, build_id, cfg, outdir):
        if not cfg.get("artifacts"):
            return []
        out, skipped = [], []
        arts = self.api.json(f"build/builds/{build_id}/artifacts", root=True)["value"]
        for art in arts:
            rules = matching_artifact_rules(cfg, art.get("name", ""))
            if not rules:
                continue
            url = (art.get("resource") or {}).get("downloadUrl")
            if not url:
                continue
            try:
                blob = self.api.fetch_url(url, _analysis.MAX_ARTIFACT_BYTES)
            except PostError as e:
                print(f"  artifact {art['name']}: skipped ({e})", file=sys.stderr)
                continue
            found, art_skipped = _analysis.extract_zip_findings(
                blob, build_id, art["name"], outdir, rules=rules)
            out += found
            skipped += art_skipped
        if skipped:
            print(f"  build {build_id}: {len(skipped)} artifact file(s) in formats I do not read "
                  f"(kept on disk), e.g. {skipped[0]}", file=sys.stderr)
        return out

    def list_builds(self, pr_id, pr, iterations, limit=20):
        params = {"branchName": f"refs/pull/{pr_id}/merge", "reasonFilter": "pullRequest",
                  "queryOrder": "queueTimeDescending", "$top": limit}
        repo_id = self._repo_id or ((pr or {}).get("repository") or {}).get("id")
        if repo_id:
            params.update(repositoryId=repo_id, repositoryType="TfsGit")
        found, seen = [], set()
        for raw in self.api.json("build/builds", root=True, **params)["value"]:
            it_id = _iteration_of(raw, iterations)
            key = ((raw.get("definition") or {}).get("id"), it_id)
            if key not in seen:  # the newest run per pipeline and iteration
                seen.add(key)
                found.append(make_build(
                    id=raw["id"],
                    number=raw.get("buildNumber", ""),
                    iter=it_id,
                    status=raw.get("status", ""),
                    result=raw.get("result") or raw.get("status", ""),
                    pipeline=(raw.get("definition") or {}).get("name", ""),
                    url=f"{self.api.root.rsplit('/_apis', 1)[0]}/_build/results?buildId={raw['id']}",
                ))
        return found

    def build_findings(self, build_obj, opts, outdir):
        cfg = opts["config"] if "config" in opts else _analysis.resolve_config(opts, self)
        return (self._timeline_findings(build_obj["id"], cfg)
                + self._artifact_findings(build_obj["id"], cfg, outdir))

    def build_info(self, build_obj):
        steps = []
        for rec in self._timeline_records(build_obj["id"]):
            issues = rec.get("issues") or []
            if issues:
                located = sum(
                    1 for i in issues
                    if (i.get("data") or {}).get("sourcepath")
                    or (i.get("data") or {}).get("sourcePath")
                    or _analysis.TEXT_RE.match(i.get("message") or "")
                )
                steps.append({
                    "name": rec.get("name"),
                    "kind": rec.get("type"),
                    "issues": len(issues),
                    "located": located,
                })
        arts = self.api.json(f"build/builds/{build_obj['id']}/artifacts", root=True)["value"]
        artifacts = [
            {"name": a.get("name"), "kind": (a.get("resource") or {}).get("type", "?")}
            for a in arts
        ]
        return {"steps": steps, "artifacts": artifacts}

    def file_history(self, paths, branch, days=90, cap=40):
        since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT00:00:00Z")
        out = {}
        for path in track(sorted(paths)[:cap], "File history"):
            try:
                body = self.api.raw("commits", missing_ok=True, **{
                    "searchCriteria.itemPath": path, "searchCriteria.itemVersion.version": branch,
                    "searchCriteria.itemVersion.versionType": "branch",
                    "searchCriteria.fromDate": since, "searchCriteria.$top": 200})
            except SystemExit as e:
                print(f"\n  git history unavailable ({e}), skipped", file=sys.stderr)
                return None
            try:
                commits = json.loads(body).get("value", []) if body else []  # 404: new file, no history
            except ValueError:
                commits = []
            out[path] = {
                "commits": len(commits),
                "authors": len({(c.get("author") or {}).get("name") for c in commits}),
                "last": ((commits[0].get("author") or {}).get("date", "")[:10]) if commits else "",
                "log": [
                    {"id": c["commitId"], "a": (c.get("author") or {}).get("name", ""),
                     "d": (c.get("author") or {}).get("date", "")[:10],
                     "m": (c.get("comment") or "").split("\n")[0][:160]}
                    for c in commits[:30] if c.get("commitId")
                ],
            }
        web = self.api.root[:-len("/_apis")] + "/_git/" + self.api.base.rsplit("/", 1)[1]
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

    def _write_provider(self, pat):
        write_api = Api(self.api.collection, self.api.project, self.api.repo, pat,
                        self.api.version, self.api.host + "#write", "web", "ADO_PAT_WRITE")
        return AdoProvider(write_api, self.repo_label)

    def default_write_provider(self):
        pat = (os.environ.get("ADO_PAT_WRITE") or load_pat(self.api.host + "#write")
               or self.api.pat)
        return self._write_provider(pat) if pat else None

    def with_write_token(self, token, *, remember=False, verify_pr_id=None):
        wp = self._write_provider(token)
        if verify_pr_id is not None:
            wp.list_threads(verify_pr_id)  # rejected -> PostError
        if remember:
            save_pat(self.api.host + "#write", token)
        return wp
