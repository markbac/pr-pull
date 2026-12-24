"""A small fake GitHub REST + GraphQL server (plus a separate redirected artifact host) for tests."""
import copy
import io
import json
import re
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import codelens_fixture

TOKEN = "gh-test-token"
OWNER = "acme"
REPO = "widget"
SHA = {"base": "b" * 40, "c1": "1" * 40, "c2": "2" * 40, "old": "a" * 40}

FILES = {
    (SHA["base"], "a.c"): b"int x;\n",
    (SHA["c1"], "a.c"): b"int x;\nint y;\n",
    (SHA["c1"], "n.py"): b"print(1)\n",
    (SHA["c2"], "a.c"): b"int x;\nint y;\nint z;\n",
    (SHA["c2"], "n.py"): b"print(2)\ntry:\n    pass\nexcept:\n    pass\n",
    (SHA["old"], "a.c"): b"int old;\n",
}

PR = {
    "number": 5,
    "title": "GitHub Test PR",
    "state": "open",
    "merged": False,
    "draft": False,
    "user": {"login": "dev"},
    "created_at": "2026-12-01T09:00:00Z",
    "head": {"ref": "feature", "sha": SHA["c2"]},
    "base": {"ref": "main", "sha": SHA["base"]},
    "mergeable": True,
    "mergeable_state": "clean",
    "body": "pr desc",
    "requested_reviewers": [{"login": "pending_rev"}],
}

REVIEWS = [
    {"id": 1, "user": {"login": "rev"}, "state": "COMMENTED"},
    {"id": 2, "user": {"login": "rev"}, "state": "APPROVED"},
    {"id": 3, "user": {"login": "strict"}, "state": "CHANGES_REQUESTED"},
]

COMMITS = [
    {"sha": SHA["c1"], "commit": {"message": "first commit\n\nbody",
                                  "committer": {"name": "Dev", "date": "2026-12-01T10:00:00Z"}}},
    {"sha": SHA["c2"], "commit": {"message": "second commit",
                                  "committer": {"name": "Dev", "date": "2026-12-02T10:00:00Z"}}},
]

A_PATCH = "@@ -1,1 +1,3 @@\n int x;\n+int y;\n+int z;\n"
N_PATCH = "@@ -0,0 +1,5 @@\n+print(2)\n+try:\n+    pass\n+except:\n+    pass\n"

PR_FILES = [
    {"filename": "a.c", "status": "modified", "patch": A_PATCH},
    {"filename": "n.py", "status": "added", "patch": N_PATCH},
]

COMPARE = {
    f"{SHA['base']}...{SHA['c2']}": {"merge_base_commit": {"sha": SHA["base"]}, "files": PR_FILES},
    f"{SHA['base']}...{SHA['c1']}": {"merge_base_commit": {"sha": SHA["base"]}, "files": [
        {"filename": "a.c", "status": "modified", "patch": "@@ -1,1 +1,2 @@\n int x;\n+int y;\n"},
        {"filename": "n.py", "status": "added", "patch": "@@ -0,0 +1,1 @@\n+print(1)\n"},
    ]},
}

REVIEW_COMMENTS = [
    {
        "id": 101,
        "path": "a.c",
        "line": 2,
        "original_line": 2,
        "side": "RIGHT",
        "commit_id": SHA["c1"],
        "original_commit_id": SHA["c1"],
        "user": {"login": "rev"},
        "body": "Why y?",
        "created_at": "2026-12-01T11:00:00Z",
    },
    {
        "id": 102,
        "in_reply_to_id": 101,
        "path": "a.c",
        "line": 2,
        "original_line": 2,
        "side": "RIGHT",
        "commit_id": SHA["c1"],
        "original_commit_id": SHA["c1"],
        "user": {"login": "dev"},
        "body": "Needed for z",
        "created_at": "2026-12-01T11:30:00Z",
    },
]

ISSUE_COMMENTS = [
    {
        "id": 201,
        "user": {"login": "rev"},
        "body": "Looks good overall",
        "created_at": "2026-12-01T12:00:00Z",
    }
]

WORKFLOW_RUNS = [
    {"id": 702, "run_number": 2, "name": "CI", "head_sha": SHA["c2"], "event": "pull_request",
     "status": "completed", "conclusion": "success",
     "html_url": "https://github.com/acme/widget/actions/runs/702"},
    {"id": 701, "run_number": 1, "name": "CI", "head_sha": SHA["c1"], "event": "push",
     "status": "completed", "conclusion": "failure",
     "html_url": "https://github.com/acme/widget/actions/runs/701"},
    {"id": 799, "run_number": 99, "name": "OtherRepoRun", "head_sha": "f" * 40, "event": "pull_request",
     "status": "completed", "conclusion": "success",
     "html_url": "https://github.com/acme/widget/actions/runs/799"},
]

RUN_JOBS = {
    702: [{"id": 8001, "name": "lint", "status": "completed", "conclusion": "success"}],
    701: [],
}

CHECK_RUNS = {
    SHA["c2"]: [
        {"id": 8001, "name": "lint", "status": "completed", "conclusion": "success",
         "output": {"annotations_count": 1}},
        {"id": 8099, "name": "external-scan", "status": "completed", "conclusion": "neutral",
         "output": {"annotations_count": 1},
         "html_url": "https://github.com/acme/widget/runs/8099"},
    ],
}

ANNOTATIONS = {
    8001: [{"path": "a.c", "start_line": 2, "start_column": 5, "annotation_level": "warning",
            "title": "Wunused", "message": "unused variable y"}],
    8099: [{"path": "n.py", "start_line": 2, "annotation_level": "failure",
            "title": "EXT-1", "message": "External linter finding"}],
}

SARIF = {"runs": [{"tool": {"driver": {"name": "GHTool"}}, "results": [
    {"ruleId": "GH-1", "level": "warning", "message": {"text": "Check return"},
     "locations": [{"physicalLocation": {"artifactLocation": {"uri": "file:///work/a.c"},
                                         "region": {"startLine": 3, "startColumn": 1}}}]}]}]}


def artifact_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("report/tool.sarif", json.dumps(SARIF))
        z.writestr("report/notes.bin", b"\x00\x01")
    return buf.getvalue()


class MockGitHub:
    """Fake GitHub REST + GraphQL server plus a separate host for redirected artifact downloads."""

    def __init__(self, token=TOKEN, owner=OWNER, repo=REPO, codelens=False):
        self.token = token
        self.owner = owner
        self.repo = repo
        self.pr = copy.deepcopy(PR)
        self.reviews = copy.deepcopy(REVIEWS)
        self.commits = copy.deepcopy(COMMITS)
        self.pr_files = copy.deepcopy(PR_FILES)
        self.compare = copy.deepcopy(COMPARE)
        self.review_comments = copy.deepcopy(REVIEW_COMMENTS)
        self.issue_comments = copy.deepcopy(ISSUE_COMMENTS)
        self.gql_resolved = {101: False}  # root_comment_id -> bool
        self.files = dict(FILES)
        self.workflow_runs = copy.deepcopy(WORKFLOW_RUNS)
        self.run_jobs = copy.deepcopy(RUN_JOBS)
        self.check_runs = copy.deepcopy(CHECK_RUNS)
        self.annotations = copy.deepcopy(ANNOTATIONS)
        self.force_pushes = []  # HeadRefForcePushedEvent nodes
        self.no_push_info = False  # no Actions and no GraphQL timeline access
        self.rate_limit = None  # optional (code, headers_dict) to simulate rate limiting
        self.runs_queries = []
        self.commits_requests = 0
        self.log = []
        self.gql_log = []
        if codelens:
            changed = {"filename": "w.cpp", "status": "modified", "patch": codelens_fixture.CPP_PATCH}
            self.pr_files = [*self.pr_files, changed]
            self.compare = {k: {**v, "files": [*v["files"], changed]} if k.endswith(SHA["c2"]) else v
                            for k, v in self.compare.items()}
            self.files.update({(SHA["base"], "w.cpp"): codelens_fixture.CPP_BASE,
                               (SHA["c1"], "w.cpp"): codelens_fixture.CPP_BASE,
                               (SHA["c2"], "w.cpp"): codelens_fixture.CPP_HEAD})
            # What `codelens analyze --github-annotations` leaves behind for two of the same findings.
            self.annotations[8001] += [
                {"path": "a.c", "start_line": 3, "annotation_level": "warning",
                 "title": "CodeLens Breach [cert-c:ENV33-C]", "message": "Do not call system"},
                {"path": "w.cpp", "start_line": 1, "annotation_level": "warning",
                 "title": "CodeLens Breach [cyclomatic_complexity]", "message": "cyclomatic_complexity is 29 (threshold 15)"}]
        self.artifact_requests = []
        mock = self

        class ArtifactHandler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                mock.artifact_requests.append({k.lower(): v for k, v in self.headers.items()})
                body = codelens_fixture.artifact_zip() if self.path.endswith("/303.zip") else artifact_zip()
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.artifact_server = ThreadingHTTPServer(("127.0.0.1", 0), ArtifactHandler)
        self.artifact_port = self.artifact_server.server_address[1]

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code=200, body=b"", ctype="application/octet-stream", extra_headers=None):
                if not isinstance(body, bytes):
                    body, ctype = json.dumps(body).encode(), "application/json"
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def authed(self):
                ok = self.headers.get("Authorization") == f"Bearer {mock.token}"
                if not ok:
                    self.reply(401, {"message": "Bad credentials"})
                    return False
                return True

            def _paged_list(self, items, q, endpoint):
                page = int(q.get("page", ["1"])[0])
                idx = page - 1
                chunk = items[idx:idx + 1]
                hdrs = {}
                if idx + 1 < len(items):
                    host = self.headers["Host"]
                    nxt = f"http://{host}/repos/{mock.owner}/{mock.repo}/{endpoint}?per_page=100&page={page + 1}"
                    hdrs["Link"] = f'<{nxt}>; rel="next"'
                return self.reply(body=chunk, extra_headers=hdrs)

            def _endpoint(self):
                u = urlparse(self.path)
                prefix = f"/repos/{mock.owner}/{mock.repo}/"
                if not u.path.startswith(prefix):
                    return None, {}
                return u.path[len(prefix):], parse_qs(u.query)

            def do_GET(self):
                if not self.authed():
                    return
                if mock.rate_limit is not None:
                    code, hdrs = mock.rate_limit
                    return self.reply(code, {"message": "API rate limit exceeded"}, extra_headers=hdrs)
                ep, q = self._endpoint()
                if ep is None:
                    return self.reply(404)

                if ep == "pulls/5":
                    return self.reply(body=mock.pr)
                if ep == "pulls/5/reviews":
                    return self.reply(body=mock.reviews)
                if ep == "pulls/5/commits":
                    if q.get("page", ["1"])[0] == "1":
                        mock.commits_requests += 1
                    return self._paged_list(mock.commits, q, ep)
                if ep == "pulls/5/files":
                    return self._paged_list(mock.pr_files, q, ep)
                if ep.startswith("compare/"):
                    # Like GitHub, only BASE...HEAD exists: two dots are a 404.
                    data = mock.compare.get(ep[len("compare/"):])
                    return self.reply(404) if data is None else self.reply(body=data)
                if ep.startswith("contents/"):
                    rel = unquote(ep[len("contents/"):])
                    ref = q.get("ref", [""])[0]
                    data = mock.files.get((ref, rel))
                    return self.reply(404) if data is None else self.reply(body=data)
                if ep == "pulls/5/comments":
                    return self._paged_list(mock.review_comments, q, ep)
                if ep == "issues/5/comments":
                    return self.reply(body=mock.issue_comments)
                if ep == "actions/runs":
                    head_sha = q.get("head_sha", [None])[0]
                    event = q.get("event", [None])[0]
                    branch = q.get("branch", [None])[0]
                    if branch is None:
                        mock.runs_queries.append({"head_sha": head_sha, "event": event})
                    elif mock.no_push_info:
                        return self.reply(403, {"message": "Resource not accessible"})
                    runs = [
                        r for r in mock.workflow_runs
                        if (head_sha is None or r.get("head_sha") == head_sha)
                        and (event is None or r.get("event") == event)
                        and (branch is None or r.get("head_branch") == branch)
                    ]
                    return self.reply(body={"workflow_runs": runs})
                m = re.match(r"actions/runs/(\d+)/jobs$", ep)
                if m:
                    return self.reply(body={"jobs": mock.run_jobs.get(int(m.group(1)), [])})
                m = re.match(r"actions/runs/(\d+)/artifacts$", ep)
                if m:
                    rid = int(m.group(1))
                    host = self.headers["Host"]
                    arts = []
                    if rid == 702:
                        arts = [
                            {"id": 301, "name": "analysis-sarif", "expired": False,
                             "archive_download_url": f"http://{host}/repos/{mock.owner}/{mock.repo}/actions/artifacts/301/zip"},
                            {"id": 302, "name": "firmware-bin", "expired": False,
                             "archive_download_url": f"http://{host}/repos/{mock.owner}/{mock.repo}/actions/artifacts/302/zip"},
                        ]
                        if codelens:
                            arts.append({"id": 303, "name": "codelens-sarif", "expired": False,
                                         "archive_download_url": f"http://{host}/repos/{mock.owner}/{mock.repo}/actions/artifacts/303/zip"})
                    return self.reply(body={"artifacts": arts})
                m = re.match(r"actions/artifacts/(\d+)/zip$", ep)
                if m:
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{mock.artifact_port}/dl/{m.group(1)}.zip")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                m = re.match(r"commits/([^/]+)/check-runs$", ep)
                if m:
                    return self.reply(body={"check_runs": mock.check_runs.get(m.group(1), [])})
                m = re.match(r"check-runs/(\d+)/annotations$", ep)
                if m:
                    return self.reply(body=mock.annotations.get(int(m.group(1)), []))
                if ep == "commits":
                    path = q.get("path", [""])[0]
                    if path == "n.py":
                        return self.reply(body=[])
                    return self.reply(body=[{
                        "sha": SHA["old"],
                        "author": {"login": "a"},
                        "commit": {"author": {"name": "A", "date": "2026-11-20T10:00:00Z"},
                                   "message": "Old change\nmore"},
                    }])
                self.reply(404)

            def do_POST(self):
                if not self.authed():
                    return
                u = urlparse(self.path)
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if u.path == "/graphql":
                    q = body.get("query") or ""
                    v = body.get("variables") or {}
                    mock.gql_log.append((q, v))
                    if "HEAD_REF_FORCE_PUSHED_EVENT" in q:
                        if mock.no_push_info:
                            return self.reply(body={"errors": [{"message": "not allowed"}]})
                        return self.reply(body={"data": {"repository": {"pullRequest": {"timelineItems": {
                            "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": mock.force_pushes}}}}})
                    if "reviewThreads(" in q:
                        nodes = [
                            {"id": f"PRRT_{root_id}", "isResolved": is_res, "isOutdated": False,
                             "comments": {"nodes": [{"databaseId": root_id}]}}
                            for root_id, is_res in mock.gql_resolved.items()
                        ]
                        return self.reply(body={"data": {"repository": {"pullRequest": {
                            "reviewThreads": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}
                        }}}})
                    if "unresolveReviewThread(" in q:
                        nid = v.get("id", "")
                        rid = int(nid.split("_", 1)[1])
                        mock.gql_resolved[rid] = False
                        return self.reply(body={"data": {"unresolveReviewThread": {
                            "thread": {"id": nid, "isResolved": False}
                        }}})
                    if "resolveReviewThread(" in q:
                        nid = v.get("id", "")
                        rid = int(nid.split("_", 1)[1])
                        mock.gql_resolved[rid] = True
                        return self.reply(body={"data": {"resolveReviewThread": {
                            "thread": {"id": nid, "isResolved": True}
                        }}})
                    return self.reply(400, {"errors": [{"message": "unknown query"}]})

                ep, _ = self._endpoint()
                mock.log.append((self.command, ep, body))
                if ep == "pulls/5/comments":
                    # Mirror GitHub's HTTP 422 when posting a line comment outside the diff hunks.
                    if body.get("line") is not None:
                        fentry = next((f for f in mock.pr_files if f["filename"] == body.get("path")), None)
                        if fentry and fentry.get("patch"):
                            from pr_pull.providers.github import _diff_right_lines
                            valid_lines = _diff_right_lines(fentry["patch"])
                            if body["line"] not in valid_lines:
                                return self.reply(422, {"message": "Validation Failed: line could not be resolved"})
                    cid = 400 + len(mock.review_comments)
                    rec = {
                        "id": cid, "path": body["path"],
                        "line": body.get("line"), "original_line": body.get("line"),
                        "start_line": body.get("start_line"), "original_start_line": body.get("start_line"),
                        "side": body.get("side", "RIGHT"),
                        "commit_id": body["commit_id"], "original_commit_id": body["commit_id"],
                        "user": {"login": "me"}, "body": body["body"],
                        "created_at": "2026-12-02T12:00:00Z",
                    }
                    mock.review_comments.append(rec)
                    mock.gql_resolved[cid] = False
                    return self.reply(201, rec)
                m = re.match(r"pulls/5/comments/(\d+)/replies$", ep or "")
                if m:
                    root_id = int(m.group(1))
                    cid = 500 + len(mock.review_comments)
                    rec = {
                        "id": cid, "in_reply_to_id": root_id, "path": "a.c", "line": 2,
                        "side": "RIGHT", "commit_id": SHA["c2"], "original_commit_id": SHA["c1"],
                        "user": {"login": "me"}, "body": body["body"],
                        "created_at": "2026-12-02T12:05:00Z",
                    }
                    mock.review_comments.append(rec)
                    return self.reply(201, rec)
                if ep == "issues/5/comments":
                    cid = 600 + len(mock.issue_comments)
                    rec = {"id": cid, "user": {"login": "me"}, "body": body["body"],
                           "created_at": "2026-12-02T12:10:00Z"}
                    mock.issue_comments.append(rec)
                    return self.reply(201, rec)
                self.reply(404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]

    @property
    def pr_url(self):
        return f"http://127.0.0.1:{self.port}/{self.owner}/{self.repo}/pull/5"

    def start(self):
        threading.Thread(target=self.artifact_server.serve_forever, daemon=True).start()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.artifact_server.shutdown()
        self.artifact_server.server_close()
