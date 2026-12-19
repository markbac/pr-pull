"""Tests for the common Provider interface, boundary enforcement and AdoProvider."""
import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

from pr_pull import analysis, post, pull, report, server, viewer
from pr_pull.providers import (
    AdoProvider,
    PostError,
    Provider,
    build,
    changed_file,
    comment,
    file_history,
    iteration,
    pull_request,
    reviewer,
    thread,
)

from .support import MockAdo, analysis_opts, make_api

ROOT = Path(__file__).resolve().parent.parent
ADO_MARKERS = re.compile(
    r"pullRequests/|build/builds|/_apis|/_git/|refs/pull/|refs/heads/|"
    r"\b(?:pullRequestId|sourceRefName|targetRefName|lastMergeSourceCommit|"
    r"createdBy|displayName|threadContext|pullRequestThreadContext|"
    r"changeTrackingId|sourceRefCommit|commonRefCommit|changeEntries|"
    r"changeType|buildNumber|triggerInfo|searchCriteria|versionDescriptor|"
    r"TfsGit|parentCommentId|commentType|rightFileStart|leftFileStart)\b"
)


class FakeProvider(Provider):
    """Minimal in-memory provider with zero ADO concepts, exercising the common model end-to-end."""

    name = "fake"
    repo_label = "acme/widget"
    valid_statuses = frozenset({"open", "resolved"})
    supports_tracking_id = False

    def __init__(self):
        self.pr_status = "open"
        self.files = {
            ("0" * 40, "/src/app.py"): b"def f():\n    return 1\n",
            ("1" * 40, "/src/app.py"): b"def f():\n    return 2\n",
            ("a" * 40, "/src/app.py"): b"def f():\n    return 0\n",
        }
        self.threads = [
            thread(
                id=11,
                status="open",
                path="/src/app.py",
                line=2,
                end_line=2,
                side="right",
                iter=1,
                comments=[comment(id=101, author="Alice", created="2026-12-01T10:00:00Z", text="Why 2?")],
            )
        ]
        self.posted = []

    def get_pr(self, pr_id):
        return pull_request(
            id=pr_id,
            title="Widget tweak",
            status=self.pr_status,
            author="Bob",
            created="2026-12-01T09:00:00Z",
            source="feat",
            target="main",
            merge_status="clean",
            description="Change return value",
            head_commit="1" * 40,
            reviewers=[reviewer(name="Alice", vote="approved", required=True)],
        )

    def list_iterations(self, pr_id):
        return [
            iteration(id=1, created="2026-12-01T09:30:00Z", description="initial",
                      base_commit="0" * 40, commit="1" * 40)
        ]

    def list_changes(self, pr_id, iteration_id, compare_to=None, *, warn_skipped=False):
        return [changed_file(path="/src/app.py", change="edit")]

    def read_file(self, path, commit):
        return self.files.get((commit, path))

    def list_threads(self, pr_id, latest_iter=0):
        return [dict(t, comments=[dict(c) for c in t["comments"]]) for t in self.threads]

    def post_comment(self, pr_id, draft):
        self.posted.append(("comment", pr_id, draft))

    def post_reply(self, pr_id, thread_obj, text):
        self.posted.append(("reply", pr_id, thread_obj["id"], text))
        for t in self.threads:
            if t["id"] == thread_obj["id"]:
                t["comments"].append(comment(id=102, author="Bob", created="2026-12-02T10:00:00Z", text=text))

    def set_thread_status(self, pr_id, thread_id, status):
        self.posted.append(("status", pr_id, thread_id, status))
        for t in self.threads:
            if t["id"] == thread_id:
                t["status"] = status

    def list_builds(self, pr_id, pr, iterations, limit=20):
        return [build(id=77, number="77", iter=1, status="completed", result="succeeded",
                      pipeline="CI", url="https://example.test/builds/77")]

    def build_findings(self, build_obj, opts, outdir):
        return [analysis.finding(raw="src/app.py", line=2, sev="warning", rule="W1",
                                 msg="Check value", src="CI", tool="linter")]

    def build_info(self, build_obj):
        return {
            "steps": [{"name": "Lint", "kind": "Job", "issues": 1, "located": 1}],
            "artifacts": [{"name": "lint-report", "kind": "zip"}],
        }

    def file_history(self, paths, branch, days=90, cap=40):
        return file_history(
            days=days,
            branch=branch,
            web="https://example.test/acme/widget",
            files={p: {"commits": 1, "authors": 1, "last": "2026-11-01",
                       "log": [{"id": "a" * 40, "a": "Bob", "d": "2026-11-01", "m": "init"}]}
                   for p in paths},
        )

    def default_write_provider(self):
        return self

    def with_write_token(self, token, *, remember=False, verify_pr_id=None):
        if token != "good":
            raise PostError("bad token")
        return self


class ProviderBoundary(unittest.TestCase):
    def test_no_ado_fields_or_urls_outside_ado_provider(self):
        pkg = ROOT / "pr_pull"
        hits = []
        for path in sorted(pkg.rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            if rel == "pr_pull/providers/ado.py":
                continue
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                m = ADO_MARKERS.search(line)
                if m:
                    hits.append(f"{rel}:{lineno}: {m.group(0)}")
        self.assertEqual(hits, [])


class GenericProviderFlow(unittest.TestCase):
    def test_pull_report_viewer_post_and_server_run_on_common_model_only(self):
        prov = FakeProvider()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "pr"
            bundle = pull.pull(prov, 42, out, True, analysis_opts())

            summary = (out / "summary.md").read_text(encoding="utf-8")
            self.assertIn("# Pull request 42: Widget tweak", summary)
            self.assertIn("- Alice (required): approved", summary)
            self.assertIn("`/src/app.py:2` warning [W1]: Check value", summary)

            data = viewer.build_data(bundle["pr"], bundle["iterations"], bundle["entries"],
                                     bundle["history"], bundle["views"], prov.repo_label,
                                     bundle["analysis"], bundle["stats"])
            self.assertEqual(data["pr"]["author"], "Bob")
            self.assertIn("function render()", viewer.render_page(data))

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                analysis.info(prov, bundle["pr"], 42, bundle["iterations"])
            self.assertIn("Lint [Job]: 1 issue(s), 1 with a file and line", buf.getvalue())
            self.assertIn("lint-report [zip]", buf.getvalue())

            threads = {t["id"]: t for t in bundle["threads"]}
            desc = post.describe_draft({"kind": "reply", "threadId": 11, "text": "Fixed", "status": "resolved"}, threads)
            self.assertIn("Reply to thread 11 on /src/app.py line 2 (started by Alice)", desc)

            state = server.State(prov, 42, out, bundle, analysis=analysis_opts())
            self.assertEqual(state.changes(), [])
            self.assertEqual(state.api_fileat({"path": "/src/app.py", "commit": "a" * 40})["text"],
                             "def f():\n    return 0\n")

            res = state.api_post({"drafts": [
                {"kind": "reply", "threadId": 11, "text": "Because", "status": "resolved"},
                {"kind": "new", "path": "/src/app.py", "line": 2, "iter": 1, "text": "Note"},
            ]})
            self.assertTrue(all(r["ok"] for r in res["results"]))
            self.assertEqual([p[0] for p in prov.posted], ["reply", "status", "comment"])

            prov.pr_status = "merged"
            self.assertEqual(state.changes(), ["PR is now merged"])


class AdoProviderTests(unittest.TestCase):
    def test_ado_provider_and_new_state_signature(self):
        mock = MockAdo().start()
        try:
            api, pr_id = make_api(mock)
            prov = AdoProvider(api)
            self.assertEqual(prov.repo_label, "Proj/Repo")
            pr = prov.get_pr(pr_id)
            self.assertEqual((pr["id"], pr["author"], pr["source"], pr["target"]),
                             (5, "Dev", "feature", "main"))
            self.assertEqual(pr["reviewers"],
                             [{"name": "Rev", "vote": "approved with suggestions", "required": True}])
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "pr"
                bundle = pull.pull(prov, pr_id, out, True, analysis_opts())
                prov.set_web_mode()
                state = server.State(prov, pr_id, out, bundle, analysis=analysis_opts())
                self.assertTrue(state.data()["live"]["hasWriteToken"])
                self.assertEqual(state.changes(), [])
        finally:
            mock.stop()

    def test_reply_uses_raw_root_comment_id_when_root_was_deleted_and_keeps_filtered_threads(self):
        mock = MockAdo().start()
        try:
            # Root comment (id 1) deleted, reply (id 2) still visible.
            mock.threads[0]["comments"][0]["isDeleted"] = True
            mock.threads[0]["comments"].append({
                "id": 2, "parentCommentId": 1, "author": {"displayName": "Dev"},
                "content": "Follow-up", "commentType": "text", "publishedDate": "2026-12-01T12:00:00Z",
            })
            api, pr_id = make_api(mock)
            prov = AdoProvider(api)
            threads = {t["id"]: t for t in prov.list_threads(pr_id, 2)}

            # Thread 7 keeps root_comment_id == 1 even though only comment 2 is visible.
            self.assertEqual([c["id"] for c in threads[7]["comments"]], [2])
            self.assertEqual(threads[7]["root_comment_id"], 1)
            post.post_draft(prov, pr_id, {"kind": "reply", "threadId": 7, "text": "Reply"}, threads)
            self.assertEqual(mock.log[-1], (
                "POST", "pullRequests/5/threads/7/comments",
                {"content": "Reply", "parentCommentId": 1, "commentType": 1},
            ))

            # Thread 8 (system-only) is hidden from viewer views, but still present for posting.
            self.assertEqual([v["id"] for v in report.thread_views(list(threads.values()))], [7])
            self.assertIn(8, threads)
            desc = post.describe_draft({"kind": "reply", "threadId": 8, "text": "", "status": "closed"}, threads)
            self.assertIn("Thread 8".lower(), desc.lower())
            post.post_draft(prov, pr_id, {"kind": "reply", "threadId": 8, "text": "", "status": "closed"}, threads)
            self.assertEqual(mock.log[-1], ("PATCH", "pullRequests/5/threads/8", {"status": "closed"}))
        finally:
            mock.stop()

    def test_pr_json_and_threads_json_preserve_raw_ado_payload(self):
        mock = MockAdo().start()
        try:
            api, pr_id = make_api(mock)
            prov = AdoProvider(api)
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "pr"
                bundle = pull.pull(prov, pr_id, out, True, analysis_opts())
                pr_json = json.loads((out / "pr.json").read_text(encoding="utf-8"))
                threads_json = json.loads((out / "threads.json").read_text(encoding="utf-8"))
                self.assertEqual(pr_json["pullRequestId"], 5)
                self.assertEqual(pr_json["createdBy"]["displayName"], "Dev")
                self.assertIn("lastMergeSourceCommit", pr_json)
                self.assertEqual([t["id"] for t in threads_json], [7, 8])
                self.assertEqual(threads_json[1]["comments"][0]["commentType"], "system")

                # Refresh also preserves raw JSON in pr.json and threads.json.
                state = server.State(prov, pr_id, out, bundle, analysis=analysis_opts())
                state.refresh()
                pr_json2 = json.loads((out / "pr.json").read_text(encoding="utf-8"))
                threads_json2 = json.loads((out / "threads.json").read_text(encoding="utf-8"))
                self.assertEqual(pr_json2["pullRequestId"], 5)
                self.assertEqual([t["id"] for t in threads_json2], [7, 8])
        finally:
            mock.stop()


if __name__ == "__main__":
    unittest.main()
