"""A small fake GitLab server (plus a separate redirected artifact host) for tests."""
import copy
import io
import json
import re
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import codelens_fixture

TOKEN = "gl-test-token"
PROJECT = "acme/sub/widget"
PROJECT_ENC = "acme%2Fsub%2Fwidget"
SHA = {"base": "b" * 40, "c1": "1" * 40, "c2": "2" * 40, "old": "a" * 40}

FILES = {
    (SHA["base"], "a.c"): b"int x;\n",
    (SHA["c1"], "a.c"): b"int x;\nint y;\n",
    (SHA["c1"], "n.py"): b"print(1)\n",
    (SHA["c2"], "a.c"): b"int x;\nint y;\nint z;\n",
    (SHA["c2"], "n.py"): b"print(2)\ntry:\n    pass\nexcept:\n    pass\n",
    (SHA["old"], "a.c"): b"int old;\n",
}

MR = {
    "iid": 5,
    "title": "GitLab Test MR",
    "state": "opened",
    "author": {"name": "Dev", "username": "dev"},
    "created_at": "2026-12-01T09:00:00Z",
    "source_branch": "feature",
    "target_branch": "main",
    "merge_status": "can_be_merged",
    "detailed_merge_status": "mergeable",
    "description": "mr desc",
    "sha": SHA["c2"],
    "diff_refs": {"base_sha": SHA["base"], "start_sha": SHA["base"], "head_sha": SHA["c2"]},
    "reviewers": [{"name": "Rev", "username": "rev"}, {"name": "Other", "username": "other"}],
}

APPROVALS = {
    "approved": True,
    "approved_by": [{"user": {"name": "Rev", "username": "rev"}}],
}

# GitLab returns versions newest-first; page 1 has v20 (iter 2), page 2 has v10 (iter 1).
VERSIONS = [
    {"id": 20, "created_at": "2026-12-02T10:00:00Z",
     "base_commit_sha": SHA["base"], "start_commit_sha": SHA["base"], "head_commit_sha": SHA["c2"]},
    {"id": 10, "created_at": "2026-12-01T10:00:00Z",
     "base_commit_sha": SHA["base"], "start_commit_sha": SHA["base"], "head_commit_sha": SHA["c1"]},
]

VERSION_DIFFS = {
    10: [
        {"old_path": "a.c", "new_path": "a.c", "new_file": False, "deleted_file": False, "renamed_file": False,
         "diff": "@@ -1,1 +1,2 @@\n int x;\n+int y;\n"},
        {"old_path": "n.py", "new_path": "n.py", "new_file": True, "deleted_file": False, "renamed_file": False,
         "diff": "@@ -0,0 +1,1 @@\n+print(1)\n"},
    ],
    20: [
        {"old_path": "a.c", "new_path": "a.c", "new_file": False, "deleted_file": False, "renamed_file": False,
         "diff": "@@ -1,1 +1,3 @@\n int x;\n+int y;\n+int z;\n"},
        {"old_path": "n.py", "new_path": "n.py", "new_file": True, "deleted_file": False, "renamed_file": False,
         "diff": "@@ -0,0 +1,5 @@\n+print(2)\n+try:\n+    pass\n+except:\n+    pass\n"},
    ],
}

COMPARE_DIFFS = {
    (SHA["c1"], SHA["c2"]): [
        {"old_path": "a.c", "new_path": "a.c", "new_file": False, "deleted_file": False, "renamed_file": False},
        {"old_path": "n.py", "new_path": "n.py", "new_file": False, "deleted_file": False, "renamed_file": False},
    ],
}

DISCUSSIONS = [
    {
        "id": "d1a2b3c4d5e6",
        "individual_note": False,
        "notes": [{
            "id": 101,
            "system": False,
            "resolvable": True,
            "resolved": False,
            "author": {"name": "Rev", "username": "rev"},
            "body": "Why y?",
            "created_at": "2026-12-01T11:00:00Z",
            "position": {
                "position_type": "text",
                "base_sha": SHA["base"],
                "start_sha": SHA["base"],
                "head_sha": SHA["c1"],
                "old_path": "a.c",
                "new_path": "a.c",
                "new_line": 2,
            },
        }],
    },
    {
        "id": "note777",
        "individual_note": True,
        "notes": [{
            "id": 103,
            "system": False,
            "resolvable": False,
            "author": {"name": "Rev", "username": "rev"},
            "body": "General MR comment",
            "created_at": "2026-12-01T11:02:00Z",
        }],
    },
    {
        "id": "sys999",
        "individual_note": True,
        "notes": [{
            "id": 102,
            "system": True,
            "resolvable": False,
            "resolved": False,
            "author": {"name": "GitLab", "username": "ghost"},
            "body": "added 1 commit",
            "created_at": "2026-12-01T11:05:00Z",
        }],
    },
]

PIPELINES = [
    {"id": 502, "iid": 2, "sha": SHA["c2"], "status": "success", "source": "merge_request_event",
     "created_at": "2026-12-02T10:30:00Z"},
    {"id": 501, "iid": 1, "sha": SHA["c1"], "status": "failed", "source": "merge_request_event",
     "created_at": "2026-12-01T10:30:00Z"},
]

JOBS = {
    502: [
        {"id": 9001, "name": "static-analysis", "stage": "test", "status": "failed",
         "artifacts_file": {"filename": "artifacts.zip"},
         "artifacts": [{"file_type": "archive", "filename": "artifacts.zip"},
                       {"file_type": "codequality", "filename": "gl-code-quality-report.json"}]},
        {"id": 9002, "name": "package", "stage": "deploy", "status": "success",
         "artifacts_file": {"filename": "firmware.zip"},
         "artifacts": [{"file_type": "archive", "filename": "firmware.zip"}]},
        {"id": 9003, "name": "code-quality-only", "stage": "test", "status": "success",
         "artifacts_file": None,
         "artifacts": [{"file_type": "codequality", "filename": "gl-code-quality-report.json"}]},
    ],
    501: [],
}

TRACES = {
    9001: b"2026-12-02T10:31:00Z a.c:2:5: warning: unused variable y [Wunused]\n",
    9002: b"2026-12-02T10:32:00Z a.c:1:1: warning: passing job note [Wpass]\n",
    9003: b"Code quality report generated.\n",
}

CODEQUALITY = [
    {
        "description": "Avoid complex expression",
        "check_name": "complexity",
        "fingerprint": "fp-1",
        "severity": "major",
        "location": {"path": "a.c", "lines": {"begin": 3}},
    },
    {
        "description": "Critical issue",
        "check_name": "sec-1",
        "fingerprint": "fp-2",
        "severity": "critical",
        "location": {"path": "n.py", "positions": {"begin": {"line": 2, "column": 1}}},
    },
]

SARIF = {"runs": [{"tool": {"driver": {"name": "GLTool"}}, "results": [
    {"ruleId": "GL-1", "level": "warning", "message": {"text": "Check return"},
     "locations": [{"physicalLocation": {"artifactLocation": {"uri": "file:///builds/a.c"},
                                         "region": {"startLine": 3, "startColumn": 1}}}]}]}]}


def artifact_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("gl-code-quality-report.json", json.dumps(CODEQUALITY))
        z.writestr("report/tool.sarif", json.dumps(SARIF))
        z.writestr("report/notes.bin", b"\x00\x01")
    return buf.getvalue()


class MockGitLab:
    """Fake GitLab API v4 server plus a separate host for redirected artifact downloads."""

    def __init__(self, token=TOKEN, project=PROJECT, codelens=False):
        self.token = token
        self.project = project
        self.mr = copy.deepcopy(MR)
        self.approvals = copy.deepcopy(APPROVALS)
        self.versions = copy.deepcopy(VERSIONS)
        self.discussions = copy.deepcopy(DISCUSSIONS)
        self.files = dict(FILES)
        self.jobs = copy.deepcopy(JOBS)
        self.traces = dict(TRACES)
        self.version_diffs = copy.deepcopy(VERSION_DIFFS)
        self.compare_diffs = copy.deepcopy(COMPARE_DIFFS)
        self.log = []
        if codelens:
            names = {"old_path": "w.cpp", "new_path": "w.cpp", "new_file": False, "deleted_file": False, "renamed_file": False}
            self.version_diffs[20].append({**names, "diff": codelens_fixture.CPP_PATCH})
            self.compare_diffs[(SHA["c1"], SHA["c2"])].append(names)
            self.files.update({(SHA["base"], "w.cpp"): codelens_fixture.CPP_BASE,
                               (SHA["c1"], "w.cpp"): codelens_fixture.CPP_BASE,
                               (SHA["c2"], "w.cpp"): codelens_fixture.CPP_HEAD})
            self.jobs[502].append({"id": 9004, "name": "codelens", "stage": "test", "status": "success",
                                   "artifacts_file": {"filename": "artifacts.zip"},
                                   "artifacts": [{"file_type": "archive", "filename": "artifacts.zip"}]})
        self.compare_queries = []
        self.trace_requests = []
        self.support_range = True
        self.artifact_requests = []  # headers received by the redirected artifact host
        mock = self

        class ArtifactHandler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                mock.artifact_requests.append({k.lower(): v for k, v in self.headers.items()})
                body = codelens_fixture.artifact_zip() if self.path.endswith("/9004.zip") else artifact_zip()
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
                    self.reply(401, {"message": "401 Unauthorized"})
                    return False
                return True

            def _endpoint(self):
                u = urlparse(self.path)
                prefix = f"/api/v4/projects/{PROJECT_ENC}/"
                if not u.path.startswith(prefix):
                    return None, {}
                return u.path[len(prefix):], parse_qs(u.query)

            def do_GET(self):
                if not self.authed():
                    return
                ep, q = self._endpoint()
                if ep is None:
                    return self.reply(404)

                if ep == "merge_requests/5":
                    return self.reply(body=mock.mr)
                if ep == "merge_requests/5/approvals":
                    return self.reply(body=mock.approvals)
                if ep == "merge_requests/5/versions":
                    # Test X-Next-Page pagination by returning 1 version per page.
                    page = int(q.get("page", ["1"])[0])
                    idx = page - 1
                    chunk = mock.versions[idx:idx + 1]
                    nxt = str(page + 1) if idx + 1 < len(mock.versions) else ""
                    return self.reply(body=chunk, extra_headers={"X-Next-Page": nxt})
                m = re.match(r"merge_requests/5/versions/(\d+)$", ep)
                if m:
                    vid = int(m.group(1))
                    ver = next((v for v in mock.versions if v["id"] == vid), None)
                    if ver is None:
                        return self.reply(404)
                    return self.reply(body={**ver, "diffs": mock.version_diffs.get(vid, [])})
                if ep == "repository/compare":
                    frm = q.get("from", [""])[0]
                    to = q.get("to", [""])[0]
                    straight = q.get("straight", ["false"])[0]
                    mock.compare_queries.append({"from": frm, "to": to, "straight": straight})
                    if straight == "true":
                        diffs = mock.compare_diffs.get((frm, to), [])
                    else:
                        diffs = mock.compare_diffs.get((frm, to, "three-dot"), [])
                    return self.reply(body={"diffs": diffs})
                m = re.match(r"repository/files/(.+)/raw$", ep)
                if m:
                    rel = unquote(m.group(1))
                    ref = q.get("ref", [""])[0]
                    data = mock.files.get((ref, rel))
                    return self.reply(404) if data is None else self.reply(body=data)
                if ep == "merge_requests/5/discussions":
                    page = int(q.get("page", ["1"])[0])
                    idx = page - 1
                    chunk = mock.discussions[idx:idx + 1]
                    nxt = str(page + 1) if idx + 1 < len(mock.discussions) else ""
                    return self.reply(body=chunk, extra_headers={"X-Next-Page": nxt})
                if ep == "merge_requests/5/pipelines":
                    return self.reply(body=PIPELINES)
                m = re.match(r"pipelines/(\d+)/jobs$", ep)
                if m:
                    return self.reply(body=mock.jobs.get(int(m.group(1)), []))
                m = re.match(r"jobs/(\d+)/trace$", ep)
                if m:
                    jid = int(m.group(1))
                    mock.trace_requests.append(jid)
                    data = mock.traces.get(jid)
                    if data is None:
                        return self.reply(404)
                    rng = self.headers.get("Range") or ""
                    rm = re.match(r"bytes=-(\d+)$", rng)
                    if mock.support_range and rm and len(data) > int(rm.group(1)):
                        n = int(rm.group(1))
                        start = len(data) - n
                        return self.reply(
                            206, data[start:], ctype="text/plain",
                            extra_headers={"Content-Range": f"bytes {start}-{len(data) - 1}/{len(data)}"},
                        )
                    return self.reply(body=data, ctype="text/plain")
                m = re.match(r"jobs/(\d+)/artifacts$", ep)
                if m:
                    jid = int(m.group(1))
                    # Jobs without an archive (e.g. report-only 9003) return 404 on GitLab.
                    all_jobs = [j for js in mock.jobs.values() for j in js]
                    job = next((j for j in all_jobs if j["id"] == jid), None)
                    if not job or not job.get("artifacts_file"):
                        return self.reply(404)
                    # Redirect to the separate artifact host (different port = different netloc).
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{mock.artifact_port}/dl/{jid}.zip")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if ep == "repository/commits":
                    path = q.get("path", [""])[0]
                    if path == "n.py":
                        return self.reply(body=[])
                    return self.reply(body=[{
                        "id": SHA["old"],
                        "author_name": "A",
                        "authored_date": "2026-11-20T10:00:00Z",
                        "title": "Old change",
                        "message": "Old change\nmore",
                    }])
                self.reply(404)

            def do_write(self):
                if not self.authed():
                    return
                ep, _ = self._endpoint()
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                mock.log.append((self.command, ep, body))
                if self.command == "POST" and ep == "merge_requests/5/discussions":
                    pos = body.get("position") or {}
                    lr = pos.get("line_range") or {}
                    for end_key in ("start", "end"):
                        if end_key in lr:
                            lc = (lr[end_key] or {}).get("line_code") or ""
                            if not re.fullmatch(r"[0-9a-f]{40}_\d+_\d+", lc):
                                return self.reply(400, {"message": f"invalid line_code: {lc}"})
                    new_id = f"disc-{len(mock.discussions) + 1}"
                    note = {
                        "id": 500 + len(mock.discussions),
                        "system": False,
                        "resolvable": True,
                        "resolved": False,
                        "author": {"name": "Me", "username": "me"},
                        "body": body["body"],
                        "created_at": "2026-12-02T12:00:00Z",
                    }
                    if "position" in body:
                        note["position"] = body["position"]
                    mock.discussions.append({"id": new_id, "notes": [note]})
                    return self.reply(201, {"id": new_id, "notes": [note]})
                m = re.match(r"merge_requests/5/discussions/([^/]+)/notes$", ep or "")
                if self.command == "POST" and m:
                    disc = next(d for d in mock.discussions if d["id"] == m.group(1))
                    note = {
                        "id": 600 + len(disc["notes"]),
                        "system": False,
                        "resolvable": True,
                        "resolved": disc["notes"][0].get("resolved", False),
                        "author": {"name": "Me", "username": "me"},
                        "body": body["body"],
                        "created_at": "2026-12-02T12:05:00Z",
                    }
                    disc["notes"].append(note)
                    return self.reply(201, note)
                m = re.match(r"merge_requests/5/discussions/([^/]+)$", ep or "")
                if self.command == "PUT" and m:
                    disc = next(d for d in mock.discussions if d["id"] == m.group(1))
                    for n in disc["notes"]:
                        if n.get("resolvable"):
                            n["resolved"] = bool(body.get("resolved"))
                    return self.reply(200, disc)
                self.reply(404)

            do_POST = do_PUT = do_write

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]

    @property
    def mr_url(self):
        return f"http://127.0.0.1:{self.port}/{self.project}/-/merge_requests/5"

    def start(self):
        threading.Thread(target=self.artifact_server.serve_forever, daemon=True).start()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.artifact_server.shutdown()
        self.artifact_server.server_close()
