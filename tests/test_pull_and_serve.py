import contextlib
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from pr_pull import server
from pr_pull.analysis import collect, finding
from pr_pull.api import parse_target
from pr_pull.insight import with_local
from pr_pull.pull import pull
from pr_pull.viewer import build_data, render_page, write_html

from .support import MockAdo, analysis_opts, make_api


class PullAgainstFakeServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockAdo().start()
        cls.api, cls.pr_id = make_api(cls.mock)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name) / "pr"
        cls.opts = analysis_opts()
        cls.bundle = pull(cls.api, cls.pr_id, cls.out, True, cls.opts)

    @classmethod
    def tearDownClass(cls):
        cls.mock.stop()
        cls.tmp.cleanup()

    def test_files_versions_and_threads_are_saved(self):
        self.assertEqual(sorted(p.name for p in (self.out / "files").rglob("*") if p.is_file()),
                         ["a.c", "n.py"])
        self.assertTrue((self.out / "versions" / "base" / "a.c").exists())
        self.assertTrue((self.out / "versions" / "iter-2" / "a.c").exists())
        self.assertEqual(len(self.bundle["views"]), 1)  # system comments are hidden

    def test_static_analysis_from_timeline_and_artifacts(self):
        a = self.bundle["analysis"]
        tools = {f["tool"] for f in a["findings"]}
        self.assertIn("C-STAT", tools)
        self.assertIn("SomeTool", tools)
        self.assertIn("cppcheck", tools)
        self.assertEqual([b["iter"] for b in a["builds"]], [2, 1])
        mapped = {f["path"] for f in a["findings"] if f["path"]}
        self.assertEqual(mapped, {"/a.c", "/n.py"})

    def test_cstat_status_is_kept(self):
        statuses = {f["status"] for f in self.bundle["analysis"]["findings"] if f.get("status")}
        self.assertEqual(statuses, {"new", "changed", "unchanged"})

    def test_own_checks_run_and_a_new_file_has_no_git_history(self):
        self.assertTrue(any(f["rule"] == "LOCAL-PY-BARE-EXCEPT" for f in self.bundle["local"]))
        git = self.bundle["stats"]["git"]["files"]
        self.assertEqual(git["/n.py"]["commits"], 0)  # 404 for a file new in the PR
        self.assertEqual(git["/a.c"]["commits"], 1)

    def test_viewer_data_and_page(self):
        data = build_data(self.bundle["pr"], self.bundle["iterations"], self.bundle["entries"],
                          self.bundle["history"], self.bundle["views"], "Proj/Repo",
                          with_local(self.bundle["analysis"], self.bundle["local"]), self.bundle["stats"])
        self.assertEqual(data["pr"]["reviewers"], [{"n": "Rev", "vote": "approved with suggestions", "req": True}])
        self.assertIn("churn", data["stats"])
        self.assertIn("function render()", render_page(data))
        write_html(self.out, self.bundle["pr"], self.bundle["iterations"], self.bundle["entries"],
                   self.bundle["history"], self.bundle["views"], "Proj/Repo")
        self.assertTrue((self.out / "review.html").exists())


class BaselineStates(unittest.TestCase):
    def collect(self, *found):
        class Provider:
            name = "ado"
            soft_auth = staticmethod(contextlib.nullcontext)
            list_builds = staticmethod(lambda *a: [{"id": 1, "number": "1", "iter": 1, "status": "completed",
                                                    "result": "succeeded", "pipeline": "CI", "url": ""}])
            build_findings = staticmethod(lambda *a: list(found))
        with tempfile.TemporaryDirectory() as tmp, mock.patch("pr_pull.providers.as_provider", lambda p: p):
            return collect(Provider(), {}, 5, [], [{"path": "/a.c"}], analysis_opts(), Path(tmp))

    def test_resolved_findings_are_kept_apart_from_the_live_ones(self):
        same = {"raw": "a.c", "line": 3, "rule": "R", "msg": "m", "src": "s"}
        got = self.collect(finding(**same, status="resolved", baseline=True), finding(**same, status="new", baseline=True))
        self.assertEqual([f["status"] for f in got["findings"]], ["new"])
        self.assertEqual([(f["path"], f["status"], f["iter"]) for f in got["resolved"]], [("/a.c", "resolved", 1)])
        local = {**same, "path": "/a.c", "line": 4, "rule": "r"}
        self.assertEqual(with_local(got, [local])["resolved"], got["resolved"])

    def test_the_same_issue_from_a_log_and_a_report_keeps_what_the_report_adds(self):
        same = {"raw": "a.c", "line": 3, "rule": "R", "msg": "m"}
        got = self.collect(finding(**same, src="log"), finding(**same, src="sarif", status="worsened", baseline=True))
        self.assertEqual([(f["src"], f.get("status")) for f in got["findings"]], [("log", "worsened")])


class MissingBuildScope(unittest.TestCase):
    def test_a_refusal_skips_analysis_and_never_prompts_or_replaces_the_pat(self):
        mock = MockAdo(builds_allowed=False).start()
        try:
            api, pr_id = make_api(mock, source="saved")  # "saved" would normally prompt on a 401
            pr = api.json(f"pullRequests/{pr_id}")
            iterations = api.json(f"pullRequests/{pr_id}/iterations")["value"]
            with tempfile.TemporaryDirectory() as tmp:
                self.assertIsNone(collect(api, pr, pr_id, iterations, [], analysis_opts(), Path(tmp)))
            self.assertFalse(api.soft_auth)
        finally:
            mock.stop()


class LocalServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockAdo().start()
        api, pr_id = make_api(cls.mock)
        collection, project, repo, _ = parse_target(cls.mock.pr_url)
        cls.tmp = tempfile.TemporaryDirectory()
        out = Path(cls.tmp.name)
        bundle = pull(api, pr_id, out, True, analysis_opts())
        api.source = "web"
        cls.state = server.State(api, collection, project, repo, pr_id, "5.0", api.host, out, bundle,
                                 analysis_opts())
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(cls.state))
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.mock.stop()
        cls.tmp.cleanup()

    def request(self, path, method="GET", body=None, headers=None):
        h = {"Host": f"127.0.0.1:{self.port}", **(headers or {})}
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method,
                                     data=None if body is None else json.dumps(body).encode(), headers=h)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_page_needs_the_secret_token(self):
        self.assertEqual(self.request("/")[0], 404)
        self.assertEqual(self.request("/?t=wrong")[0], 404)
        code, body = self.request(f"/?t={self.state.token}")
        self.assertEqual(code, 200)
        self.assertIn(b"function render()", body)

    def test_other_host_names_are_refused_against_dns_rebinding(self):
        code, _ = self.request(f"/?t={self.state.token}", headers={"Host": "evil.example.test"})
        self.assertEqual(code, 404)

    def test_post_needs_the_token_header_and_a_local_origin(self):
        self.assertNotEqual(self.request("/api/refresh", "POST", {})[0], 200)
        code, _ = self.request("/api/refresh", "POST", {},
                               {"X-Token": self.state.token, "Origin": "http://evil.example.test"})
        self.assertNotEqual(code, 200)
        code, _ = self.request("/api/refresh", "POST", {}, {"X-Token": self.state.token})
        self.assertEqual(code, 200)

    def test_file_at_commit_only_for_files_in_the_pr(self):
        h = {"X-Token": self.state.token}
        code, body = self.request("/api/fileat", "POST", {"path": "/a.c", "commit": "a" * 40}, h)
        self.assertEqual((code, json.loads(body)["text"]), (200, "int old;\n"))
        self.assertEqual(self.request("/api/fileat", "POST", {"path": "/etc/passwd", "commit": "a" * 40}, h)[0], 400)
        self.assertEqual(self.request("/api/fileat", "POST", {"path": "/a.c", "commit": "../x"}, h)[0], 400)

    def test_posting_a_reply_and_a_new_comment(self):
        h = {"X-Token": self.state.token}
        drafts = [{"kind": "reply", "threadId": 7, "text": "Because", "status": "fixed"},
                  {"kind": "new", "path": "/a.c", "line": 2, "iter": 2, "tid": 1, "text": "Line comment"}]
        code, body = self.request("/api/post", "POST", {"drafts": drafts, "confirm": True}, h)
        self.assertEqual(code, 200, body)
        methods = [(m, ep.split("/")[-1]) for m, ep, _ in self.mock.log]
        self.assertIn(("POST", "comments"), methods)
        self.assertIn(("PATCH", "7"), methods)
        self.assertIn(("POST", "threads"), methods)


    def test_changes_are_described_and_pulled(self):
        self.state.refresh()
        self.assertEqual(self.state.changes(), [])
        self.mock.threads[0]["comments"].append({"id": 2, "parentCommentId": 1, "author": {"displayName": "Dev"},
                                                 "content": "Because", "commentType": "text",
                                                 "publishedDate": "2026-12-03T10:00:00Z"})
        self.mock.threads[0]["status"] = "fixed"
        self.mock.threads.append({"id": 9, "status": "active", "comments": [
            {"id": 1, "author": {"displayName": "Rev"}, "content": "New one", "commentType": "text",
             "publishedDate": "2026-12-03T11:00:00Z"}]})
        h = {"X-Token": self.state.token}
        code, body = self.request("/api/changes", "POST", {}, h)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["items"],
                         ["1 new comment thread", "1 new reply", "1 thread status change"])
        code, body = self.request("/api/refresh", "POST", {}, h)
        self.assertEqual(json.loads(body)["live"]["pulled"],
                         ["1 new comment thread", "1 new reply", "1 thread status change"])
        self.assertEqual(self.state.changes(), [])

    def test_changes_needs_the_token(self):
        self.assertNotEqual(self.request("/api/changes", "POST", {})[0], 200)


if __name__ == "__main__":
    unittest.main()

