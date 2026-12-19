"""Unit and end-to-end tests for the GitLab provider against the fake GitLab server."""
import argparse
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock as um

from pr_pull import analysis, config, post, server
from pr_pull.insight import with_local
from pr_pull.providers import GitLabApi, GitLabProvider, normalize_repo_url, provider_class_for
from pr_pull.providers import gitlab as GL
from pr_pull.pull import pull
from pr_pull.viewer import build_data, render_page, write_html

from .mock_gitlab import MockGitLab, SHA, TOKEN
from .support import isolated_settings


def make_gitlab_provider(mock):
    origin, project, mr_iid = GL.parse_target(mock.mr_url)
    api = GitLabApi(origin, project, TOKEN, f"127.0.0.1:{mock.port}", source="environment")
    return GitLabProvider(api), mr_iid


class GitLabUrlParsing(unittest.TestCase):
    def test_parse_mr_url_with_nested_groups(self):
        url = "https://gitlab.com/acme/sub/widget/-/merge_requests/42/diffs"
        self.assertEqual(GL.parse_target(url), ("https://gitlab.com", "acme/sub/widget", 42))
        self.assertIs(provider_class_for(url), GitLabProvider)

    def test_saved_gitlab_repo_and_bare_number(self):
        with isolated_settings():
            config.add_repo("gl", "https://gitlab.com/acme/sub/widget/-/merge_requests/9")
            self.assertEqual(config.repo_url_for("gl"), "https://gitlab.com/acme/sub/widget")
            self.assertEqual(GL.parse_target("42", config.repo_url_for("gl")),
                             ("https://gitlab.com", "acme/sub/widget", 42))
            self.assertIs(provider_class_for("42", config.repo_url_for("gl")), GitLabProvider)

    def test_normalize_repo_url_strips_git_suffix(self):
        self.assertEqual(normalize_repo_url("https://gitlab.com/acme/widget.git"),
                         "https://gitlab.com/acme/widget")

    def test_invalid_urls_exit(self):
        with self.assertRaises(SystemExit):
            GL.parse_target("https://gitlab.com/acme/widget/issues/1")
        with self.assertRaises(SystemExit):
            GL.normalize_repo_url("https://gitlab.com/only-one-segment")


class GitLabPullAndAnalysis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockGitLab().start()
        cls.prov, cls.mr_iid = make_gitlab_provider(cls.mock)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name) / "pr"
        with isolated_settings():
            cls.bundle = pull(cls.prov, cls.mr_iid, cls.out, True, analysis.make_analysis_opts())

    @classmethod
    def tearDownClass(cls):
        cls.mock.stop()
        cls.tmp.cleanup()

    def test_files_versions_approvals_and_discussions(self):
        self.assertEqual(sorted(p.name for p in (self.out / "files").rglob("*") if p.is_file()),
                         ["a.c", "n.py"])
        self.assertTrue((self.out / "versions" / "base" / "a.c").exists())
        self.assertTrue((self.out / "versions" / "iter-1" / "a.c").exists())
        self.assertTrue((self.out / "versions" / "iter-2" / "a.c").exists())
        # Versions returned newest-first by GitLab must be ordered oldest-first as iter 1, 2.
        self.assertEqual([(i["id"], i["commit"]) for i in self.bundle["iterations"]],
                         [(1, SHA["c1"]), (2, SHA["c2"])])
        # Approvals appear as reviewers.
        self.assertEqual(self.bundle["pr"]["reviewers"], [
            {"name": "Rev", "vote": "approved", "required": False},
            {"name": "Other", "vote": "no vote", "required": False},
        ])
        # System discussion hidden from viewer views; diff discussion mapped to iter 1, line 2.
        self.assertEqual(len(self.bundle["views"]), 1)
        v = self.bundle["views"][0]
        self.assertEqual((v["id"], v["path"], v["line"], v["side"], v["iter"], v["status"]),
                         ("d1a2b3c4d5e6", "/a.c", 2, "right", 1, "unresolved"))

    def test_static_analysis_from_job_logs_artifacts_and_codequality(self):
        a = self.bundle["analysis"]
        tools = {f["tool"] for f in a["findings"]}
        self.assertIn("Code Quality", tools)
        self.assertIn("GLTool", tools)
        self.assertTrue(any("job static-analysis" in f["src"] for f in a["findings"]))
        mapped = {f["path"] for f in a["findings"] if f["path"]}
        self.assertEqual(mapped, {"/a.c", "/n.py"})
        self.assertEqual([b["iter"] for b in a["builds"]], [2, 1])

    def test_token_is_never_sent_to_redirected_artifact_host(self):
        self.assertGreaterEqual(len(self.mock.artifact_requests), 1)
        for hdrs in self.mock.artifact_requests:
            self.assertNotIn("authorization", hdrs)
            self.assertNotIn("private-token", hdrs)

    def test_file_history_and_html_and_raw_json(self):
        git = self.bundle["stats"]["git"]["files"]
        self.assertEqual(git["/a.c"]["commits"], 1)
        self.assertEqual(git["/n.py"]["commits"], 0)
        data = build_data(self.bundle["pr"], self.bundle["iterations"], self.bundle["entries"],
                          self.bundle["history"], self.bundle["views"], self.prov.repo_label,
                          with_local(self.bundle["analysis"], self.bundle["local"]), self.bundle["stats"])
        self.assertIn("function render()", render_page(data))
        write_html(self.out, self.bundle["pr"], self.bundle["iterations"], self.bundle["entries"],
                   self.bundle["history"], self.bundle["views"], self.prov.repo_label)
        self.assertTrue((self.out / "review.html").exists())
        # Raw pr.json and threads.json preserve GitLab payloads.
        raw_pr = json.loads((self.out / "pr.json").read_text(encoding="utf-8"))
        raw_threads = json.loads((self.out / "threads.json").read_text(encoding="utf-8"))
        self.assertEqual(raw_pr["iid"], 5)
        self.assertEqual(len(raw_threads), 2)

    def test_config_file_filters_gitlab_jobs_and_artifacts(self):
        cfg = json.dumps({
            "gitlab": {
                "jobs": [],
                "artifacts": [{"name": "static-analysis", "parser": "codequality"}],
            }
        }).encode("utf-8")
        with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
            with um.patch.dict(self.mock.files, {(SHA["c2"], ".pr_pull.json"): cfg}):
                res = analysis.collect(self.prov, self.bundle["pr"], self.mr_iid,
                                       self.bundle["iterations"], self.bundle["entries"],
                                       analysis.make_analysis_opts(), Path(tmp))
                self.assertEqual({f["tool"] for f in res["findings"]}, {"Code Quality"})


class GitLabServeAndPost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockGitLab().start()
        cls.prov, cls.mr_iid = make_gitlab_provider(cls.mock)
        cls.tmp = tempfile.TemporaryDirectory()
        out = Path(cls.tmp.name)
        with isolated_settings():
            bundle = pull(cls.prov, cls.mr_iid, out, True, analysis.make_analysis_opts())
        cls.prov.set_web_mode()
        cls.state = server.State(cls.prov, cls.mr_iid, out, bundle, analysis=analysis.make_analysis_opts())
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

    def test_serve_fileat_post_and_watch_changes(self):
        h = {"X-Token": self.state.token}
        code, body = self.request("/api/fileat", "POST", {"path": "/a.c", "commit": SHA["old"]}, h)
        self.assertEqual((code, json.loads(body)["text"]), (200, "int old;\n"))

        drafts = [
            {"kind": "reply", "threadId": "d1a2b3c4d5e6", "text": "Fixed", "status": "resolved"},
            {"kind": "new", "path": "/a.c", "line": 3, "iter": 2, "text": "Line note"},
            {"kind": "new", "path": None, "text": "General note"},
        ]
        code, body = self.request("/api/post", "POST", {"drafts": drafts}, h)
        self.assertEqual(code, 200, body)
        res = json.loads(body)["results"]
        self.assertTrue(all(r["ok"] for r in res), res)

        # Verify GitLab API calls: reply note, PUT resolved=True, positioned discussion with SHAs, general discussion.
        self.assertIn(("POST", "merge_requests/5/discussions/d1a2b3c4d5e6/notes", {"body": "Fixed"}), self.mock.log)
        self.assertIn(("PUT", "merge_requests/5/discussions/d1a2b3c4d5e6", {"resolved": True}), self.mock.log)
        pos_calls = [b for m, ep, b in self.mock.log if m == "POST" and ep == "merge_requests/5/discussions" and "position" in b]
        self.assertEqual(len(pos_calls), 1)
        self.assertEqual(pos_calls[0]["position"], {
            "position_type": "text",
            "base_sha": SHA["base"],
            "start_sha": SHA["base"],
            "head_sha": SHA["c2"],
            "old_path": "a.c",
            "new_path": "a.c",
            "new_line": 3,
        })

        # Simulate upstream change and verify /api/changes + /api/refresh detect it.
        self.assertEqual(self.state.changes(), [])
        self.mock.mr["state"] = "merged"
        code, body = self.request("/api/changes", "POST", {}, h)
        self.assertEqual(json.loads(body)["items"], ["PR is now merged"])
        code, body = self.request("/api/refresh", "POST", {}, h)
        self.assertEqual(json.loads(body)["live"]["pulled"], ["PR is now merged"])
        self.assertEqual(self.state.changes(), [])

    def test_cli_post_main_with_confirmation(self):
        mock = MockGitLab().start()
        try:
            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                os.environ["GITLAB_TOKEN"] = TOKEN
                try:
                    drafts_file = Path(tmp) / "drafts.json"
                    drafts_file.write_text(json.dumps({
                        "version": 1,
                        "pr": 5,
                        "repo": "acme/sub/widget",
                        "drafts": [
                            {"kind": "reply", "threadId": "d1a2b3c4d5e6", "text": "Done", "status": "resolved"},
                            {"kind": "new", "path": "/a.c", "line": 2, "iter": 2, "text": "Check"},
                        ],
                    }), encoding="utf-8")
                    args = argparse.Namespace(post=str(drafts_file), api_version="5.0", set_write_pat=False)
                    fake_stdin = io.StringIO()
                    fake_stdin.isatty = lambda: True
                    with um.patch("sys.stdin", fake_stdin), um.patch("builtins.input", return_value="yes"):
                        post.post_main(args, mock.mr_url)
                    saved = json.loads(drafts_file.read_text(encoding="utf-8"))
                    self.assertTrue(all(d.get("posted") for d in saved["drafts"]))
                    self.assertIn(("PUT", "merge_requests/5/discussions/d1a2b3c4d5e6", {"resolved": True}), mock.log)
                finally:
                    os.environ.pop("GITLAB_TOKEN", None)
        finally:
            mock.stop()


class GitLabTokenOrder(unittest.TestCase):
    def test_env_beats_glab_cli(self):
        with isolated_settings():
            os.environ["GITLAB_TOKEN"] = "env-tok"
            try:
                with um.patch.object(GL, "_glab_token", return_value="cli-tok"):
                    self.assertEqual(GL._obtain_gitlab_token("gitlab.com"), ("env-tok", "environment"))
            finally:
                os.environ.pop("GITLAB_TOKEN", None)

            with um.patch.object(GL, "_glab_token", return_value="cli-tok"):
                self.assertEqual(GL._obtain_gitlab_token("gitlab.com"), ("cli-tok", "cli"))
                self.assertFalse(config.config_path().exists())


if __name__ == "__main__":
    unittest.main()
