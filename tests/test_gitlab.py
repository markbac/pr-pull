"""Unit and end-to-end tests for the GitLab provider against the fake GitLab server."""
import argparse
import contextlib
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
        cls.stderr = io.StringIO()
        with isolated_settings(), contextlib.redirect_stderr(cls.stderr):
            cls.bundle = pull(cls.prov, cls.mr_iid, cls.out, True, analysis.make_analysis_opts())
        cls.initial_traces = list(cls.mock.trace_requests)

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
        # repository/compare must pass straight=true for direct version-to-version diffing.
        self.assertTrue(any(q["straight"] == "true" for q in self.mock.compare_queries))
        # Approvals appear as reviewers.
        self.assertEqual(self.bundle["pr"]["reviewers"], [
            {"name": "Rev", "vote": "approved", "required": False},
            {"name": "Other", "vote": "no vote", "required": False},
        ])
        # System discussion hidden from viewer views; diff discussion mapped to iter 1, line 2,
        # and non-resolvable individual_note discussion gets status "comment" (not "unresolved").
        self.assertEqual(len(self.bundle["views"]), 2)
        by_id = {v["id"]: v for v in self.bundle["views"]}
        v = by_id["d1a2b3c4d5e6"]
        self.assertEqual((v["id"], v["path"], v["line"], v["side"], v["iter"], v["status"]),
                         ("d1a2b3c4d5e6", "/a.c", 2, "right", 1, "unresolved"))
        n = by_id["note777"]
        self.assertEqual((n["path"], n["status"]), ("(general)", "comment"))

    def test_static_analysis_logs_opt_in_codequality_and_report_only_note(self):
        a = self.bundle["analysis"]
        tools = {f["tool"] for f in a["findings"]}
        self.assertIn("Code Quality", tools)
        self.assertIn("GLTool", tools)
        # Failed job 9001 log was read by default; passing job 9002 log was NOT downloaded by default.
        self.assertIn(9001, self.initial_traces)
        self.assertNotIn(9002, self.initial_traces)
        self.assertTrue(any("job static-analysis" in f["src"] for f in a["findings"]))
        self.assertFalse(any("job package" in f["src"] for f in a["findings"]))
        # Report-only job 9003 produced a clear stderr hint about artifacts:paths.
        self.assertIn("code-quality-only", self.stderr.getvalue())
        self.assertIn("artifacts:paths", self.stderr.getvalue())
        mapped = {f["path"] for f in a["findings"] if f["path"]}
        self.assertEqual(mapped, {"/a.c", "/n.py"})
        self.assertEqual([b["iter"] for b in a["builds"]], [2, 1])

        # --analysis-info uses the 'Jobs:' heading and reports report-only jobs cleanly.
        buf = io.StringIO()
        with isolated_settings(), contextlib.redirect_stdout(buf):
            analysis.info(self.prov, self.bundle["pr"], self.mr_iid, self.bundle["iterations"])
        info_out = buf.getvalue()
        self.assertIn("  Jobs:", info_out)
        self.assertNotIn("Steps with warnings or errors:", info_out)
        self.assertIn("package [deploy, success]: passing job log not fetched by default", info_out)
        self.assertIn("[report only; add to artifacts:paths to download]", info_out)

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
                          with_local(self.bundle["analysis"], self.bundle["local"]), self.bundle["stats"],
                          provider=self.prov.name)
        self.assertIn("function render()", render_page(data))
        self.assertEqual(data["provider"]["name"], "gitlab")
        self.assertEqual(data["provider"]["request"], "MR")
        self.assertEqual(data["provider"]["iter"], "version")
        write_html(self.out, self.bundle["pr"], self.bundle["iterations"], self.bundle["entries"],
                   self.bundle["history"], self.bundle["views"], self.prov.repo_label,
                   provider=self.prov.name)
        html_text = (self.out / "review.html").read_text(encoding="utf-8")
        self.assertIn('"name": "gitlab"', html_text)
        summary_md = (self.out / "summary.md").read_text(encoding="utf-8")
        self.assertIn("# Merge request 5:", summary_md)
        self.assertIn("## Approvals", summary_md)
        self.assertIn("## Versions", summary_md)
        self.assertIn("version 1", summary_md)
        raw_pr = json.loads((self.out / "pr.json").read_text(encoding="utf-8"))
        raw_threads = json.loads((self.out / "threads.json").read_text(encoding="utf-8"))
        self.assertEqual(raw_pr["iid"], 5)
        self.assertEqual(len(raw_threads), 3)

    def test_config_file_in_base_commit_enables_passing_job_logs_and_filters_artifacts(self):
        cfg = json.dumps({
            "gitlab": {
                "jobs": ["package"],
                "artifacts": [{"name": "static-analysis", "parser": "codequality"}],
            }
        }).encode("utf-8")
        with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
            with um.patch.dict(self.mock.files, {(SHA["base"], ".pr_pull.json"): cfg}):
                res = analysis.collect(self.prov, self.bundle["pr"], self.mr_iid,
                                       self.bundle["iterations"], self.bundle["entries"],
                                       analysis.make_analysis_opts(), Path(tmp))
                # Explicit jobs=["package"] read passing job 9002's log + codequality artifact.
                self.assertTrue(any("job package" in f["src"] for f in res["findings"]))
                self.assertIn("Code Quality", {f["tool"] for f in res["findings"]})
                self.assertNotIn("GLTool", {f["tool"] for f in res["findings"]})


class GitLabEdgeCasesAndSecurity(unittest.TestCase):
    def test_malicious_job_name_cannot_write_outside_analysis_dir(self):
        mock = MockGitLab().start()
        try:
            mock.jobs[502] = [{
                "id": 9999,
                "name": "../../../../../tmp/pwn-static-analysis",
                "stage": "test",
                "status": "success",
                "artifacts_file": {"filename": "artifacts.zip"},
                "artifacts": [{"file_type": "archive", "filename": "artifacts.zip"}],
            }]
            prov, mr_iid = make_gitlab_provider(mock)
            pr = prov.get_pr(mr_iid)
            iterations = prov.list_iterations(mr_iid)
            entries = prov.list_changes(mr_iid, iterations[-1]["id"])
            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "pr"
                analysis.collect(prov, pr, mr_iid, iterations, entries, analysis.make_analysis_opts(), out)
                adir = out / "analysis"
                written = [p for p in adir.rglob("*") if p.is_file()]
                self.assertTrue(any("job-9999" in str(p) for p in written))
                self.assertTrue(all(p.resolve().is_relative_to(adir.resolve()) for p in written))
        finally:
            mock.stop()

    def test_oversized_job_trace_reads_tail_via_range_and_skips_when_unsupported(self):
        mock = MockGitLab().start()
        try:
            # 1. With Range support, reads the tail where the compiler error lives.
            mock.traces[9001] = (b"noise line\n" * 100) + b"a.c:3:1: error: tail failure [Etail]\n"
            prov, mr_iid = make_gitlab_provider(mock)
            pr = prov.get_pr(mr_iid)
            iterations = prov.list_iterations(mr_iid)
            entries = prov.list_changes(mr_iid, iterations[-1]["id"])
            with isolated_settings(), tempfile.TemporaryDirectory() as tmp, \
                    um.patch.object(GL, "MAX_TRACE_BYTES", 256):
                res = analysis.collect(prov, pr, mr_iid, iterations, entries,
                                       analysis.make_analysis_opts(), Path(tmp))
            self.assertTrue(any(f["rule"] == "Etail" for f in res["findings"]))

            # 2. If server ignores Range and streams more than MAX_TRACE_BYTES, skips cleanly.
            mock.support_range = False
            err = io.StringIO()
            with isolated_settings(), tempfile.TemporaryDirectory() as tmp, \
                    um.patch.object(GL, "MAX_TRACE_BYTES", 256), \
                    contextlib.redirect_stderr(err):
                res2 = analysis.collect(prov, pr, mr_iid, iterations, entries,
                                        analysis.make_analysis_opts(), Path(tmp))
            self.assertIn("log skipped", err.getvalue())
            self.assertIsNotNone(res2)
        finally:
            mock.stop()

    def test_collapsed_empty_diff_falls_back_to_local_diff_for_context_lines(self):
        mock = MockGitLab().start()
        try:
            mock.files[(SHA["base"], "big.c")] = b"line1\nline2\nline3\n"
            mock.files[(SHA["c2"], "big.c")] = b"line1\nadded\nline2\nline3\n"
            mock.version_diffs[20].append({
                "old_path": "big.c", "new_path": "big.c",
                "new_file": False, "deleted_file": False, "renamed_file": False,
                "diff": "",  # collapsed / too large in GitLab API
            })
            prov, mr_iid = make_gitlab_provider(mock)
            prov.list_iterations(mr_iid)
            # Line 4 ("line3") is an unchanged context line -> old_line must be 3.
            prov.post_comment(mr_iid, {"kind": "new", "path": "/big.c", "line": 4, "iter": 2, "text": "ctx on big"})
            pos = mock.log[-1][2]["position"]
            self.assertEqual((pos["old_line"], pos["new_line"]), (3, 4))
        finally:
            mock.stop()

    def test_force_push_rebase_uses_straight_compare(self):
        mock = MockGitLab().start()
        try:
            # Non-ancestor previous head: three-dot compare would miss reverted.c, straight=true returns it.
            mock.compare_diffs[(SHA["c1"], SHA["c2"])] = [
                {"old_path": "reverted.c", "new_path": "reverted.c",
                 "new_file": False, "deleted_file": False, "renamed_file": False}
            ]
            mock.compare_diffs[(SHA["c1"], SHA["c2"], "three-dot")] = []
            prov, mr_iid = make_gitlab_provider(mock)
            prov.list_iterations(mr_iid)
            changes = prov.list_changes(mr_iid, 2, compare_to=1)
            self.assertEqual([c["path"] for c in changes], ["/reverted.c"])
            self.assertEqual(mock.compare_queries[-1]["straight"], "true")
        finally:
            mock.stop()

    def test_line_comment_positions_cover_context_renamed_and_multiline(self):
        mock = MockGitLab().start()
        try:
            mock.version_diffs[20].append({
                "old_path": "old_name.c",
                "new_path": "new_name.c",
                "new_file": False,
                "deleted_file": False,
                "renamed_file": True,
                "diff": "@@ -1,3 +1,4 @@\n line1\n+added2\n line3\n line4\n",
            })
            prov, mr_iid = make_gitlab_provider(mock)
            prov.list_iterations(mr_iid)

            # 1. Context (unchanged) line on renamed file -> old_path != new_path AND both old_line & new_line.
            prov.post_comment(mr_iid, {"kind": "new", "path": "/new_name.c", "line": 3, "iter": 2, "text": "ctx"})
            pos_ctx = mock.log[-1][2]["position"]
            self.assertEqual(pos_ctx["old_path"], "old_name.c")
            self.assertEqual(pos_ctx["new_path"], "new_name.c")
            self.assertEqual(pos_ctx["new_line"], 3)
            self.assertEqual(pos_ctx["old_line"], 2)

            # 2. Added line -> new_line only (no old_line).
            prov.post_comment(mr_iid, {"kind": "new", "path": "/new_name.c", "line": 2, "iter": 2, "text": "added"})
            pos_add = mock.log[-1][2]["position"]
            self.assertEqual(pos_add["new_line"], 2)
            self.assertNotIn("old_line", pos_add)

            # 3. Multi-line range (line 2..3) -> line_range with start (added) and end (context).
            prov.post_comment(mr_iid, {"kind": "new", "path": "/new_name.c", "line": 2, "endLine": 3, "iter": 2, "text": "range"})
            pos_rng = mock.log[-1][2]["position"]
            self.assertEqual(pos_rng["new_line"], 3)
            self.assertEqual(pos_rng["old_line"], 2)
            self.assertIn("line_range", pos_rng)
            self.assertEqual(pos_rng["line_range"]["start"]["new_line"], 2)
            self.assertEqual(pos_rng["line_range"]["start"]["type"], "new")
            self.assertEqual(pos_rng["line_range"]["end"]["new_line"], 3)
            self.assertEqual(pos_rng["line_range"]["end"]["old_line"], 2)
        finally:
            mock.stop()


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

    def test_serve_page_requires_token_and_embeds_gitlab_provider(self):
        code, _ = self.request("/")
        self.assertEqual(code, 404)
        code, body = self.request(f"/?t={self.state.token}")
        self.assertEqual(code, 200)
        html_text = body.decode("utf-8")
        self.assertIn('"name": "gitlab"', html_text)
        self.assertIn('"request": "MR"', html_text)
        self.assertIn('"iter": "version"', html_text)
        self.assertIn('"statuses": [["resolved", "Resolved"], ["unresolved", "Unresolved"]]', html_text)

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

        self.assertEqual(self.state.changes(), [])
        self.mock.mr["state"] = "merged"
        code, body = self.request("/api/changes", "POST", {}, h)
        self.assertEqual(json.loads(body)["items"], ["MR is now merged"])
        code, body = self.request("/api/refresh", "POST", {}, h)
        self.assertEqual(json.loads(body)["live"]["pulled"], ["MR is now merged"])
        self.assertEqual(self.state.changes(), [])

    def test_serve_watch_detects_new_push_and_pulls_updated_files(self):
        mock = MockGitLab().start()
        httpd = None
        try:
            prov, mr_iid = make_gitlab_provider(mock)
            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                bundle = pull(prov, mr_iid, out, True, None)
                prov.set_web_mode()
                state = server.State(prov, mr_iid, out, bundle, analysis=None)
                httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(state))
                port = httpd.server_address[1]
                threading.Thread(target=httpd.serve_forever, daemon=True).start()

                def call(path, method="POST", body=None):
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}{path}", method=method,
                        data=None if body is None else json.dumps(body).encode(),
                        headers={"Host": f"127.0.0.1:{port}", "X-Token": state.token},
                    )
                    with urllib.request.urlopen(req) as r:
                        return r.status, json.loads(r.read())

                sha3 = "3" * 40
                mock.versions.insert(0, {
                    "id": 30, "created_at": "2026-12-03T10:00:00Z",
                    "base_commit_sha": SHA["base"], "start_commit_sha": SHA["base"], "head_commit_sha": sha3,
                })
                mock.mr["sha"] = sha3
                mock.mr["diff_refs"]["head_sha"] = sha3
                mock.files[(sha3, "a.c")] = b"int x;\nint y;\nint z;\nint w;\n"
                mock.files[(sha3, "n.py")] = mock.files[(SHA["c2"], "n.py")]
                mock.version_diffs[30] = [
                    {"old_path": "a.c", "new_path": "a.c", "new_file": False, "deleted_file": False,
                     "renamed_file": False, "diff": "@@ -1,1 +1,4 @@\n int x;\n+int y;\n+int z;\n+int w;\n"},
                    mock.version_diffs[20][1],
                ]
                mock.compare_diffs[(SHA["c2"], sha3)] = [
                    {"old_path": "a.c", "new_path": "a.c", "new_file": False, "deleted_file": False, "renamed_file": False},
                ]

                code, chg = call("/api/changes", "POST", {})
                self.assertEqual((code, chg["items"]), (200, ["1 new push (version 3)"]))

                code, ref = call("/api/refresh", "POST", {})
                self.assertEqual(code, 200)
                self.assertEqual(ref["live"]["pulled"], ["1 new push (version 3)"])
                self.assertEqual(len(ref["iterations"]), 3)
                self.assertEqual(ref["iterations"][-1]["sha"], sha3)
                self.assertIn("int w;", (out / "files" / "a.c").read_text(encoding="utf-8"))
                self.assertEqual(state.changes(), [])
        finally:
            if httpd is not None:
                httpd.shutdown()
                httpd.server_close()
            mock.stop()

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
