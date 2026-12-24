"""A small fake Azure DevOps Server for the tests. Only test data, no real hosts or tokens."""
import base64
import copy
import io
import json
import re
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import codelens_fixture

TOKEN = "test-token"
SHA = {"base": "b" * 40, "c1": "1" * 40, "c2": "2" * 40}
FILES = {
    (SHA["base"], "/a.c"): b"int x;\n",
    (SHA["c1"], "/a.c"): b"int x;\nint y;\n",
    (SHA["c1"], "/n.py"): b"print(1)\n",
    (SHA["c2"], "/a.c"): b"int x;\nint y;\nint z;\n",
    (SHA["c2"], "/n.py"): b"print(2)\ntry:\n    pass\nexcept:\n    pass\n",
    ("a" * 40, "/a.c"): b"int old;\n",
}
PR = {"pullRequestId": 5, "title": "Test PR", "status": "active", "createdBy": {"displayName": "Dev"},
      "creationDate": "2026-12-01T09:00:00Z", "sourceRefName": "refs/heads/feature",
      "targetRefName": "refs/heads/main", "mergeStatus": "succeeded", "description": "desc",
      "lastMergeSourceCommit": {"commitId": SHA["c2"]},
      "reviewers": [{"displayName": "Rev", "vote": 5, "isRequired": True}]}
ITERATIONS = [
    {"id": 1, "createdDate": "2026-12-01T10:00:00Z", "description": "first",
     "commonRefCommit": {"commitId": SHA["base"]}, "sourceRefCommit": {"commitId": SHA["c1"]}},
    {"id": 2, "createdDate": "2026-12-02T10:00:00Z", "description": "fixes",
     "commonRefCommit": {"commitId": SHA["base"]}, "sourceRefCommit": {"commitId": SHA["c2"]}}]
CHANGES = {(1, None): [("/a.c", "edit", 1), ("/n.py", "add", 2)],
           (2, "1"): [("/a.c", "edit", 1), ("/n.py", "edit", 2)],
           (2, None): [("/a.c", "edit", 1), ("/n.py", "add", 2)]}
THREADS = [
    {"id": 7, "status": "active",
     "threadContext": {"filePath": "/a.c", "rightFileStart": {"line": 2, "offset": 1},
                       "rightFileEnd": {"line": 2, "offset": 7}},
     "pullRequestThreadContext": {"changeTrackingId": 1, "iterationContext": {
         "firstComparingIteration": 1, "secondComparingIteration": 1}},
     "comments": [{"id": 1, "parentCommentId": 0, "author": {"displayName": "Rev"},
                   "content": "Why y?", "commentType": "text", "publishedDate": "2026-12-01T11:00:00Z"}]},
    {"id": 8, "status": "active", "comments": [
        {"id": 1, "author": {"displayName": "System"}, "content": "vote", "commentType": "system",
         "publishedDate": "2026-12-01T11:00:00Z"}]}]
SARIF = {"runs": [{"tool": {"driver": {"name": "SomeTool"}}, "results": [
    {"ruleId": "R-1", "level": "warning", "message": {"text": "Return value ignored"},
     "locations": [{"physicalLocation": {"artifactLocation": {"uri": "file:///work/s/a.c"},
                                         "region": {"startLine": 3, "startColumn": 1}}}]}]}]}
CPPCHECK = ('<results version="2"><errors><error id="nullPointer" severity="error" msg="Null pointer">'
            '<location file="D:\\agent\\s\\n.py" line="1" column="2"/></error></errors></results>')
CSTAT = {"new_warnings": [{"file_path": "a.c", "line_number": 3, "severity": "Medium",
                           "rule_id": "MISRAC2012-Rule-13.5", "description": "New one"}],
         "changed_warnings": [{"current": {"file_path": "a.c", "line_number": 2, "severity": "High",
                                           "rule_id": "MISRAC2012-Rule-9.1_d", "description": "Changed"}}],
         "unchanged_warnings": [{"file_path": "n.py", "line_number": 1, "severity": "Low",
                                 "rule_id": "MISRAC2012-Rule-1.1", "description": "Old"}]}
BUILDS = [{"id": 101, "buildNumber": "20261202.1", "status": "completed", "result": "succeeded",
           "definition": {"id": 4, "name": "CI"}, "queueTime": "2026-12-02T10:30:00.123Z",
           "triggerInfo": {"pr.sourceSha": SHA["c2"]}},
          {"id": 100, "buildNumber": "20261201.1", "status": "completed", "result": "partiallySucceeded",
           "definition": {"id": 4, "name": "CI"}, "queueTime": "2026-12-01T10:30:00Z", "triggerInfo": {}}]
TIMELINE = {101: [{"name": "Static analysis", "type": "Task", "issues": [
    {"type": "warning", "category": "General", "message": "a.c(2,5): warning C4100: unused variable y",
     "data": {"type": "warning"}}]}], 100: []}


def artifact_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("report/tool.sarif", json.dumps(SARIF))
        z.writestr("report/cppcheck.xml", CPPCHECK)
        z.writestr("report/notes.bin", b"\x00\x01")
        z.writestr("C-STAT-Analysis/cstat_diff_report.json", json.dumps(CSTAT))
    return buf.getvalue()


class MockAdo:
    """Start with .start(), stop with .stop(). `.log` records every POST and PATCH."""

    def __init__(self, token=TOKEN, builds_allowed=True, codelens=False):
        self.token, self.builds_allowed = token, builds_allowed
        self.threads = copy.deepcopy(THREADS)
        self.log = []
        self.extra_files, self.changes = {}, dict(CHANGES)
        if codelens:
            self.extra_files.update({(SHA["base"], "/w.cpp"): codelens_fixture.CPP_BASE,
                                     (SHA["c1"], "/w.cpp"): codelens_fixture.CPP_BASE,
                                     (SHA["c2"], "/w.cpp"): codelens_fixture.CPP_HEAD})
            self.changes.update({k: [*v, ("/w.cpp", "edit", 3)] for k, v in CHANGES.items() if k[0] == 2})
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code=200, body=b"", ctype="application/octet-stream"):
                if not isinstance(body, bytes):
                    body, ctype = json.dumps(body).encode(), "application/json"
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def authed(self, build=False):
                good = self.headers.get("Authorization") == "Basic " + base64.b64encode(
                    f":{mock.token}".encode()).decode()
                if not good or (build and not mock.builds_allowed):
                    self.reply(401)
                    return False
                return True

            def do_GET(self):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                if "/_apis/build/" in u.path or u.path.startswith("/_dl/"):
                    if not self.authed(build=True):
                        return
                    if u.path.endswith("/_apis/build/builds"):
                        return self.reply(body={"value": BUILDS})
                    m = re.search(r"/builds/(\d+)/timeline", u.path)
                    if m:
                        return self.reply(body={"records": TIMELINE.get(int(m.group(1)), [])})
                    if re.search(r"/builds/\d+/artifacts", u.path):
                        host = self.headers["Host"]
                        extra = [{"id": 3, "name": "codelens-sarif", "resource": {
                            "type": "Container", "downloadUrl": f"http://{host}/_dl/codelens"}}] if codelens else []
                        return self.reply(body={"value": extra + [
                            {"id": 1, "name": "StaticAnalysisResults", "resource": {
                                "type": "Container", "downloadUrl": f"http://{host}/_dl/1"}},
                            {"id": 2, "name": "firmware", "resource": {
                                "type": "Container", "downloadUrl": f"http://{host}/_dl/big"}}]})
                    return self.reply(body=codelens_fixture.artifact_zip() if u.path.endswith("/codelens") else artifact_zip())
                if not self.authed():
                    return
                ep = re.search(r"/_git/repositories/Repo/(.*)$|/repositories/Repo/(.*)$", u.path)
                ep = (ep.group(1) or ep.group(2)) if ep else ""
                if ep == "commits":
                    path = q["searchCriteria.itemPath"][0]
                    if path == "/n.py":  # a file the PR adds: unknown on the target branch
                        return self.reply(404)
                    return self.reply(body={"value": [
                        {"commitId": "a" * 40, "comment": "Old change\nmore",
                         "author": {"name": "A", "date": "2026-11-20T10:00:00Z"}}]})
                if ep == "pullRequests/5":
                    return self.reply(body=PR)
                if ep == "pullRequests/5/iterations":
                    return self.reply(body={"value": ITERATIONS})
                m = re.match(r"pullRequests/5/iterations/(\d+)/changes", ep)
                if m:
                    key = (int(m.group(1)), q.get("$compareTo", [None])[0])
                    return self.reply(body={"changeEntries": [
                        {"item": {"path": p}, "changeType": t, "changeTrackingId": i}
                        for p, t, i in mock.changes[key]] + [
                        {"item": {"gitObjectType": "commit", "objectId": "b" * 40}, "changeType": "edit"}],  # a submodule: no path
                        "nextSkip": 0})
                if ep == "pullRequests/5/threads":
                    return self.reply(body={"value": mock.threads})
                if ep == "items":
                    data = {**FILES, **mock.extra_files}.get((q["versionDescriptor.version"][0], q["path"][0]))
                    return self.reply(404) if data is None else self.reply(body=data)
                self.reply(404)

            def do_write(self):
                if not self.authed():
                    return
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                ep = urlparse(self.path).path.split("/Repo/")[1]
                mock.log.append((self.command, ep, body))
                m = re.match(r"pullRequests/5/threads/(\d+)(/comments)?$", ep)
                if m:
                    thread = next(t for t in mock.threads if t["id"] == int(m.group(1)))
                    if m.group(2):
                        thread["comments"].append({"id": len(thread["comments"]) + 1,
                                                   "author": {"displayName": "Me"},
                                                   "content": body["content"], "commentType": "text",
                                                   "publishedDate": "2026-12-02T12:00:00Z"})
                    else:
                        thread["status"] = body["status"]
                self.reply(body={"id": 99})

            do_POST = do_PATCH = do_write

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]

    @property
    def pr_url(self):
        return f"http://127.0.0.1:{self.port}/tfs/DefaultCollection/Proj/_git/Repo/pullrequest/5"

    def start(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
