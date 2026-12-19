"""Unit and end-to-end tests for the GitHub provider against the fake GitHub server."""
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
from pr_pull.providers import GitHubApi, GitHubProvider, normalize_repo_url, provider_class_for
from pr_pull.providers import github as GH
from pr_pull.pull import pull
from pr_pull.viewer import build_data, render_page, write_html

from .mock_github import MockGitHub, SHA, TOKEN
from .support import isolated_settings


def make_github_provider(mock):
    origin, owner, repo, pr_num = GH.parse_target(mock.pr_url)
    api = GitHubApi(origin, owner, repo, TOKEN, f"127.0.0.1:{mock.port}", source="environment")
    return GitHubProvider(api), pr_num


class GitHubUrlParsing(unittest.TestCase):
    def test_parse_pr_url_and_routing(self):
        url = "https://github.com/acme/widget/pull/42/files"
        self.assertEqual(GH.parse_target(url), ("https://github.com", "acme", "widget", 42))
        self.assertIs(provider_class_for(url), GitHubProvider)

    def test_saved_github_repo_and_bare_number(self):
        with isolated_settings():
            config.add_repo("gh", "https://github.com/acme/widget/pull/9")
            self.assertEqual(config.repo_url_for("gh"), "https://github.com/acme/widget")
            self.assertEqual(GH.parse_target("42", config.repo_url_for("gh")),
                             ("https://github.com", "acme", "widget", 42))
            self.assertIs(provider_class_for("42", config.repo_url_for("gh")), GitHubProvider)

    def test_normalize_repo_url_strips_git_suffix(self):
        self.assertEqual(normalize_repo_url("https://github.com/acme/widget.git"),
                         "https://github.com/acme/widget")

    def test_invalid_urls_exit(self):
        with self.assertRaises(SystemExit):
            GH.parse_target("https://github.com/acme/widget/issues/1")
        with self.assertRaises(SystemExit):
            GH.normalize_repo_url("https://github.com/only-owner")


class GitHubPullAndAnalysis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockGitHub().start()
        cls.prov, cls.pr_num = make_github_provider(cls.mock)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name) / "pr"
        with isolated_settings():
            cls.bundle = pull(cls.prov, cls.pr_num, cls.out, True, analysis.make_analysis_opts())

    @classmethod
    def tearDownClass(cls):
        cls.mock.stop()
        cls.tmp.cleanup()

    def test_commits_as_iterations_reviews_and_grouped_threads(self):
        self.assertEqual(sorted(p.name for p in (self.out / "files").rglob("*") if p.is_file()),
                         ["a.c", "n.py"])
        self.assertTrue((self.out / "versions" / "base" / "a.c").exists())
        self.assertTrue((self.out / "versions" / "iter-1" / "a.c").exists())
        self.assertTrue((self.out / "versions" / "iter-2" / "a.c").exists())
        self.assertEqual([(i["id"], i["commit"], i["description"]) for i in self.bundle["iterations"]],
                         [(1, SHA["c1"], "first commit"), (2, SHA["c2"], "second commit")])
        # Review states in place of votes (rev's APPROVED wins over earlier COMMENTED).
        self.assertEqual(self.bundle["pr"]["reviewers"], [
            {"name": "rev", "vote": "approved", "required": False},
            {"name": "strict", "vote": "changes requested", "required": False},
            {"name": "pending_rev", "vote": "no vote", "required": False},
        ])
        # Two threads: 1 grouped review thread (2 comments) + 1 general PR issue comment.
        self.assertEqual(len(self.bundle["views"]), 2)
        by_id = {v["id"]: v for v in self.bundle["views"]}
        t101 = by_id[101]
        self.assertEqual((t101["path"], t101["line"], t101["side"], t101["iter"], t101["status"]),
                         ("/a.c", 2, "right", 1, "unresolved"))
        self.assertEqual(len(t101["comments"]), 2)
        # General PR conversation comments have status "comment" (not permanently "unresolved").
        self.assertEqual((by_id["issue-201"]["path"], by_id["issue-201"]["status"]), ("(general)", "comment"))

    def test_check_runs_annotations_and_actions_artifacts(self):
        a = self.bundle["analysis"]
        tools = {f["tool"] for f in a["findings"]}
        self.assertIn("lint", tools)           # Actions job check-run annotation
        self.assertIn("external-scan", tools)  # standalone check-run annotation
        self.assertIn("GHTool", tools)         # Actions SARIF artifact
        mapped = {f["path"] for f in a["findings"] if f["path"]}
        self.assertEqual(mapped, {"/a.c", "/n.py"})
        # Workflow runs queried by head_sha without event filter, picking up both pull_request & push runs
        # while ignoring unrelated runs on other commits.
        self.assertTrue(all(q["head_sha"] is not None and q["event"] is None for q in self.mock.runs_queries))
        build_ids = {b["id"] for b in a["builds"]}
        self.assertIn(702, build_ids)   # pull_request run
        self.assertIn(701, build_ids)   # push-triggered run
        self.assertNotIn(799, build_ids)  # unrelated repo run

    def test_token_is_never_sent_to_redirected_artifact_host(self):
        self.assertGreaterEqual(len(self.mock.artifact_requests), 1)
        for hdrs in self.mock.artifact_requests:
            self.assertNotIn("authorization", hdrs)

    def test_file_history_html_info_and_raw_json(self):
        git = self.bundle["stats"]["git"]["files"]
        self.assertEqual(git["/a.c"]["commits"], 1)
        self.assertEqual(git["/n.py"]["commits"], 0)
        data = build_data(self.bundle["pr"], self.bundle["iterations"], self.bundle["entries"],
                          self.bundle["history"], self.bundle["views"], self.prov.repo_label,
                          with_local(self.bundle["analysis"], self.bundle["local"]), self.bundle["stats"],
                          provider=self.prov.name)
        self.assertIn("function render()", render_page(data))
        self.assertEqual(data["provider"]["name"], "github")
        self.assertEqual(data["provider"]["iter"], "commit")
        self.assertEqual([it["sha"] for it in data["iterations"]], [SHA["c1"], SHA["c2"]])
        write_html(self.out, self.bundle["pr"], self.bundle["iterations"], self.bundle["entries"],
                   self.bundle["history"], self.bundle["views"], self.prov.repo_label,
                   provider=self.prov.name)
        html_text = (self.out / "review.html").read_text(encoding="utf-8")
        self.assertIn('"name": "github"', html_text)
        summary_md = (self.out / "summary.md").read_text(encoding="utf-8")
        self.assertIn("# Pull request 5:", summary_md)
        self.assertIn("## Reviews", summary_md)
        self.assertIn("## Commits", summary_md)
        self.assertIn("commit 1", summary_md)
        raw_pr = json.loads((self.out / "pr.json").read_text(encoding="utf-8"))
        self.assertEqual(raw_pr["number"], 5)

        buf = io.StringIO()
        with isolated_settings(), contextlib.redirect_stdout(buf):
            analysis.info(self.prov, self.bundle["pr"], self.pr_num, self.bundle["iterations"])
        info_out = buf.getvalue()
        self.assertIn("Workflows: all", info_out)
        self.assertIn("analysis-sarif [actions artifact] -> parser: auto", info_out)
        self.assertIn("firmware-bin [actions artifact] [ignored]", info_out)

    def test_github_config_file_filters_workflows_jobs_and_artifacts(self):
        cfg = json.dumps({
            "github": {
                "workflows": ["^CI$"],
                "jobs": [],
                "artifacts": [{"name": "analysis-sarif", "parser": "sarif"}],
            }
        }).encode("utf-8")
        with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
            with um.patch.dict(self.mock.files, {(SHA["base"], ".pr_pull.json"): cfg}):
                res = analysis.collect(self.prov, self.bundle["pr"], self.pr_num,
                                       self.bundle["iterations"], self.bundle["entries"],
                                       analysis.make_analysis_opts(), Path(tmp))
                self.assertEqual({f["tool"] for f in res["findings"]}, {"GHTool"})


class GitHubEdgeCases(unittest.TestCase):
    def test_force_push_and_older_draft_without_commit_sha_are_refused(self):
        mock = MockGitHub().start()
        try:
            prov, pr_num = make_github_provider(mock)
            prov.list_iterations(pr_num)

            # 1. Older saved draft with no commit SHA is refused cleanly.
            old_draft = {"kind": "new", "path": "/a.c", "line": 2, "iter": 2, "text": "Old"}
            with self.assertRaises(GH.PostError) as ctx_old:
                prov.post_comment(pr_num, old_draft)
            self.assertIn("no commit SHA", str(ctx_old.exception))
            self.assertEqual(mock.log, [])

            # 2. Draft captured SHA["c2"] before a force-push replaced the commit list.
            draft = {"kind": "new", "path": "/a.c", "line": 2, "iter": 2, "commit": SHA["c2"], "text": "Wait"}
            new_sha = "9" * 40
            mock.commits = [
                {"sha": new_sha, "commit": {"message": "rebased", "committer": {"name": "Dev", "date": "2026-12-03T10:00:00Z"}}}
            ]
            with self.assertRaises(GH.PostError) as ctx:
                prov.post_comment(pr_num, draft)
            self.assertIn("no longer in this PR", str(ctx.exception))
            self.assertEqual(mock.log, [])
        finally:
            mock.stop()

    def test_draft_on_untouched_file_gives_clear_error(self):
        mock = MockGitHub().start()
        try:
            prov, pr_num = make_github_provider(mock)
            prov.get_pr(pr_num)
            prov.list_iterations(pr_num)
            with self.assertRaises(GH.PostError) as ctx:
                prov.post_comment(pr_num, {
                    "kind": "new", "path": "/untouched.c", "line": 1, "iter": 2,
                    "commit": SHA["c2"], "text": "Note",
                })
            self.assertIn("not changed in this PR", str(ctx.exception))
            self.assertEqual(mock.log, [])
        finally:
            mock.stop()

    def test_build_lookup_caps_at_newest_20_commits(self):
        mock = MockGitHub().start()
        try:
            prov, pr_num = make_github_provider(mock)
            pr = prov.get_pr(pr_num)
            many = [{"id": i, "commit": f"{i:040x}"} for i in range(1, 26)]
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                prov.list_builds(pr_num, pr, many)
            self.assertEqual(len(mock.runs_queries), 20)
            self.assertEqual(mock.runs_queries[0]["head_sha"], f"{25:040x}")
            self.assertEqual(mock.runs_queries[-1]["head_sha"], f"{6:040x}")
            self.assertIn("newest 20 of 25 commits", err.getvalue())
        finally:
            mock.stop()

    def test_line_outside_diff_falls_back_to_file_comment_with_line_prefix(self):
        mock = MockGitHub().start()
        try:
            prov, pr_num = make_github_provider(mock)
            prov.get_pr(pr_num)
            prov.list_iterations(pr_num)
            # a.c diff only covers lines 1..3; line 50 is outside the diff hunks.
            prov.post_comment(pr_num, {
                "kind": "new", "path": "/a.c", "line": 50, "iter": 2, "commit": SHA["c2"], "text": "Out of diff"
            })
            self.assertEqual(mock.log[-1], ("POST", "pulls/5/comments", {
                "body": "Line 50: Out of diff",
                "commit_id": SHA["c2"],
                "path": "a.c",
                "subject_type": "file",
            }))

            # Multi-line range extending outside diff also falls back cleanly.
            prov.post_comment(pr_num, {
                "kind": "new", "path": "/a.c", "line": 2, "endLine": 50, "iter": 2, "commit": SHA["c2"], "text": "Wide"
            })
            self.assertEqual(mock.log[-1][2]["body"], "Lines 2-50: Wide")
            self.assertEqual(mock.log[-1][2]["subject_type"], "file")
        finally:
            mock.stop()

    def test_large_pr_limits_warn_and_head_uses_pulls_files(self):
        mock = MockGitHub().start()
        try:
            prov, pr_num = make_github_provider(mock)
            prov.get_pr(pr_num)
            err = io.StringIO()
            with um.patch.object(GH, "_COMMIT_API_LIMIT", 2), \
                    um.patch.object(GH, "_COMPARE_FILES_LIMIT", 2), \
                    contextlib.redirect_stderr(err):
                prov.list_iterations(pr_num)
                # Intermediate step uses compare API and triggers the 300-file warning when at limit.
                prov.list_changes(pr_num, 2, compare_to=1)
                # Head commit base-to-latest uses pulls/5/files (paginated up to 3,000 files).
                head_files = prov.list_changes(pr_num, 2)
            self.assertIn("2 commits (the API limit)", err.getvalue())
            self.assertIn("2 files (the API limit)", err.getvalue())
            self.assertEqual([f["path"] for f in head_files], ["/a.c", "/n.py"])
        finally:
            mock.stop()

    def test_rate_limit_403_and_429_produce_clear_messages(self):
        mock = MockGitHub().start()
        try:
            prov, pr_num = make_github_provider(mock)
            mock.rate_limit = (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1797681600"})
            with self.assertRaises(SystemExit) as ctx:
                prov.get_pr(pr_num)
            self.assertIn("GitHub API rate limit exceeded", str(ctx.exception))
            self.assertIn("resets at", str(ctx.exception))

            mock.rate_limit = (429, {"Retry-After": "45"})
            with self.assertRaises(SystemExit) as ctx2:
                prov.get_pr(pr_num)
            self.assertIn("retry after 45s", str(ctx2.exception))
        finally:
            mock.stop()

    def test_viewer_add_draft_attaches_commit_sha(self):
        import shutil, subprocess
        from pr_pull.viewer import VIEWER_DIR
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        src = (VIEWER_DIR / "02_drafts.js").read_text("utf-8")
        js = (
            "const D={pr:{repo:'acme/widget',id:5},iterations:[{id:1,sha:'" + SHA["c1"] + "'},{id:2,sha:'" + SHA["c2"] + "'}]};"
            "const localStorage={getItem:()=>null,setItem:()=>{}};const render=()=>{};const el=()=>null;const itLabel=i=>'iter '+i;"
            + src
            + "\naddDraft({kind:'new',path:'/a.c',line:2,iter:2,text:'hi'});"
            + "console.log(JSON.stringify(drafts[0]));"
        )
        out = subprocess.run([node, "-e", js], capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out)["commit"], SHA["c2"])


class GitHubServeAndPost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockGitHub().start()
        cls.prov, cls.pr_num = make_github_provider(cls.mock)
        cls.tmp = tempfile.TemporaryDirectory()
        out = Path(cls.tmp.name)
        with isolated_settings():
            bundle = pull(cls.prov, cls.pr_num, out, True, analysis.make_analysis_opts())
        cls.prov.set_web_mode()
        cls.state = server.State(cls.prov, cls.pr_num, out, bundle, analysis=analysis.make_analysis_opts())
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

    def test_serve_page_requires_token_and_embeds_github_provider(self):
        code, _ = self.request("/")
        self.assertEqual(code, 404)
        code, body = self.request(f"/?t={self.state.token}")
        self.assertEqual(code, 200)
        html_text = body.decode("utf-8")
        self.assertIn('"name": "github"', html_text)
        self.assertIn('"iter": "commit"', html_text)
        self.assertIn('"statuses": [["resolved", "Resolved"], ["unresolved", "Unresolved"]]', html_text)

    def test_serve_fileat_post_graphql_resolve_and_watch_changes(self):
        h = {"X-Token": self.state.token}
        code, body = self.request("/api/fileat", "POST", {"path": "/a.c", "commit": SHA["old"]}, h)
        self.assertEqual((code, json.loads(body)["text"]), (200, "int old;\n"))

        drafts = [
            {"kind": "reply", "threadId": 101, "text": "Fixed it", "status": "resolved"},
            {"kind": "new", "path": "/a.c", "line": 2, "endLine": 3, "iter": 2, "commit": SHA["c2"], "text": "Range note"},
            {"kind": "new", "path": "/a.c", "line": 1, "iter": 2, "commit": SHA["c2"], "text": "Second inline note"},
            {"kind": "new", "path": None, "text": "General PR note"},
        ]
        before_commits = self.mock.commits_requests
        code, body = self.request("/api/post", "POST", {"drafts": drafts}, h)
        self.assertEqual(code, 200, body)
        res = json.loads(body)["results"]
        self.assertTrue(all(r["ok"] for r in res), res)
        # Multiple inline drafts in one batch refresh the PR commit list only once (plus 1 in refresh()).
        self.assertEqual(self.mock.commits_requests - before_commits, 2)

        # Reply via REST, resolve via GraphQL, multi-line comment via REST, general comment via issues API.
        self.assertIn(("POST", "pulls/5/comments/101/replies", {"body": "Fixed it"}), self.mock.log)
        self.assertTrue(any("resolveReviewThread" in q and v.get("id") == "PRRT_101"
                            for q, v in self.mock.gql_log))
        self.assertTrue(self.mock.gql_resolved[101])
        self.assertIn(("POST", "pulls/5/comments", {
            "body": "Range note", "commit_id": SHA["c2"], "path": "a.c",
            "side": "RIGHT", "start_line": 2, "start_side": "RIGHT", "line": 3,
        }), self.mock.log)
        self.assertIn(("POST", "issues/5/comments", {"body": "General PR note"}), self.mock.log)

        # Unresolve via GraphQL also works.
        code, body = self.request("/api/post", "POST", {
            "drafts": [{"kind": "reply", "threadId": 101, "text": "", "status": "unresolved"}]
        }, h)
        self.assertEqual(code, 200, body)
        self.assertFalse(self.mock.gql_resolved[101])

        # Watch server detects upstream changes and pulls them.
        self.assertEqual(self.state.changes(), [])
        self.mock.pr["merged"] = True
        code, body = self.request("/api/changes", "POST", {}, h)
        self.assertEqual(json.loads(body)["items"], ["PR is now merged"])
        code, body = self.request("/api/refresh", "POST", {}, h)
        self.assertEqual(json.loads(body)["live"]["pulled"], ["PR is now merged"])
        self.assertEqual(self.state.changes(), [])

    def test_serve_watch_detects_new_push_and_pulls_updated_files(self):
        mock = MockGitHub().start()
        httpd = None
        try:
            prov, pr_num = make_github_provider(mock)
            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                bundle = pull(prov, pr_num, out, True, None)
                prov.set_web_mode()
                state = server.State(prov, pr_num, out, bundle, analysis=None)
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
                mock.commits.append({
                    "sha": sha3,
                    "commit": {"message": "third commit",
                               "committer": {"name": "Dev", "date": "2026-12-03T10:00:00Z"}},
                })
                mock.pr["head"]["sha"] = sha3
                mock.files[(sha3, "a.c")] = b"int x;\nint y;\nint z;\nint w;\n"
                mock.files[(sha3, "n.py")] = mock.files[(SHA["c2"], "n.py")]
                mock.compare[f"{SHA['c2']}..{sha3}"] = {
                    "merge_base_commit": {"sha": SHA["c2"]},
                    "files": [{"filename": "a.c", "status": "modified", "patch": "@@ -1,3 +1,4 @@\n int x;\n int y;\n int z;\n+int w;\n"}],
                }
                mock.compare[f"{SHA['base']}..{sha3}"] = {
                    "merge_base_commit": {"sha": SHA["base"]},
                    "files": mock.pr_files,
                }

                code, chg = call("/api/changes", "POST", {})
                self.assertEqual((code, chg["items"]), (200, ["1 new push (commit 3)"]))

                code, ref = call("/api/refresh", "POST", {})
                self.assertEqual(code, 200)
                self.assertEqual(ref["live"]["pulled"], ["1 new push (commit 3)"])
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
        mock = MockGitHub().start()
        try:
            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                os.environ["GITHUB_TOKEN"] = TOKEN
                try:
                    drafts_file = Path(tmp) / "drafts.json"
                    drafts_file.write_text(json.dumps({
                        "version": 1,
                        "pr": 5,
                        "repo": "acme/widget",
                        "drafts": [
                            {"kind": "reply", "threadId": 101, "text": "Done", "status": "resolved"},
                            {"kind": "new", "path": "/a.c", "line": 3, "iter": 2, "commit": SHA["c2"], "text": "Check"},
                            {"kind": "new", "path": "/a.c", "line": 1, "iter": 2, "commit": SHA["c2"], "text": "Check 2"},
                        ],
                    }), encoding="utf-8")
                    args = argparse.Namespace(post=str(drafts_file), api_version="5.0", set_write_pat=False)
                    fake_stdin = io.StringIO()
                    fake_stdin.isatty = lambda: True
                    with um.patch("sys.stdin", fake_stdin), um.patch("builtins.input", return_value="yes"):
                        post.post_main(args, mock.mr_url if hasattr(mock, "mr_url") else mock.pr_url)
                    saved = json.loads(drafts_file.read_text(encoding="utf-8"))
                    self.assertTrue(all(d.get("posted") for d in saved["drafts"]))
                    self.assertTrue(mock.gql_resolved[101])
                    # Two inline drafts in one post_main call fetched commits only once.
                    self.assertEqual(mock.commits_requests, 1)
                finally:
                    os.environ.pop("GITHUB_TOKEN", None)
        finally:
            mock.stop()


if __name__ == "__main__":
    unittest.main()
