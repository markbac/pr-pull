"""GitHub iterations as pushes: CI runs, force-push events and the commit fallback."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock as um

from pr_pull import analysis
from pr_pull.providers import github as GH
from pr_pull.providers.base import PostError
from pr_pull.pull import pull
from pr_pull.viewer import build_data

from .mock_github import MockGitHub
from .support import isolated_settings
from .test_github import make_github_provider

BASE, MAIN2 = "b" * 40, "d" * 40
C1, C2, C3, C4 = (d * 40 for d in "1234")   # first history: push c1+c2, then push c3+c4
N1, N2, N3, N4 = (d * 40 for d in "5678")   # after the force-push: n1+n2, then push n3+n4


def commit(sha, day, msg):
    return {"sha": sha, "commit": {"message": msg, "committer": {"date": f"2026-12-{day:02d}T08:00:00Z"}}}


def run(sha, when, **extra):
    return {"id": int(when[8:10] + when[11:13]), "name": "CI", "head_sha": sha, "event": "pull_request",
            "head_branch": "feature", "head_repository": {"full_name": "acme/widget"},
            "created_at": when, "status": "completed", "conclusion": "success", **extra}


def changed(name, blob, status="modified"):
    return {"filename": name, "status": status, "sha": blob, "patch": "@@ -1,1 +1,2 @@\n x\n+y\n"}


class Pushes(unittest.TestCase):
    def setUp(self):
        self.mock = m = MockGitHub().start()
        self.addCleanup(m.stop)
        m.review_comments, m.issue_comments, m.gql_resolved = [], [], {}
        m.pr["head"] = {"ref": "feature", "sha": N4, "repo": {"full_name": "acme/widget"}}
        m.pr["base"]["sha"] = MAIN2
        m.commits = [commit(N1, 5, "n one"), commit(N2, 5, "n two"), commit(N3, 6, "n three"), commit(N4, 6, "n four")]
        m.pr_files = [changed("a.c", "a4"), changed("new.c", "w1", "added")]
        first = [commit(C1, 1, "c one"), commit(C2, 1, "c two")]
        m.compare = {
            f"{MAIN2}...{N4}": {"merge_base_commit": {"sha": MAIN2}, "files": m.pr_files},
            f"{MAIN2}...{N2}": {"files": [changed("a.c", "a3"), changed("new.c", "w1", "added")], "commits": m.commits[:2]},
            f"{MAIN2}...{C2}": {"files": [changed("a.c", "a1"), changed("gone.c", "g1", "added")], "commits": first},
            f"{MAIN2}...{C4}": {"files": [changed("a.c", "a2"), changed("gone.c", "g1", "added")],
                                "commits": [*first, commit(C3, 2, "c three"), commit(C4, 2, "c four")]},
        }
        m.files = {(MAIN2, "a.c"): b"0\n", (C2, "a.c"): b"1\n", (C4, "a.c"): b"2\n", (N2, "a.c"): b"3\n",
                   (N4, "a.c"): b"4\n", (C2, "gone.c"): b"g\n", (C4, "gone.c"): b"g\n",
                   (N2, "new.c"): b"w\n", (N4, "new.c"): b"w\n"}
        m.workflow_runs = [run(N4, "2026-12-06T09:00:00Z"), run(N2, "2026-12-05T09:00:05Z"),
                           run(C4, "2026-12-02T09:00:00Z"), run(C2, "2026-12-01T09:00:03Z")]
        m.force_pushes = [{"createdAt": "2026-12-05T09:00:00Z",
                           "beforeCommit": {"oid": C4, "committedDate": "2026-12-02T08:00:00Z"},
                           "afterCommit": {"oid": N2}}]
        self.prov, self.n = make_github_provider(m)

    def iterations(self):
        self.prov.get_pr(self.n)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            its = self.prov.list_iterations(self.n)
        self.err = err.getvalue()
        return its

    def found(self):
        return [(i["commit"], i["found"]) for i in self.iterations()]

    def pull(self, out):
        with isolated_settings(), contextlib.redirect_stderr(io.StringIO()):
            return pull(self.prov, self.n, Path(out), True, analysis.make_analysis_opts())

    def test_one_iteration_per_push_in_order(self):
        its = self.iterations()
        self.assertEqual([(i["id"], i["commit"], i["found"]) for i in its], [
            (1, C2, "CI run"), (2, C4, "CI run"), (3, N2, "force-push"), (4, N4, "CI run")])
        self.assertEqual([i["description"] for i in its],
                         ["c two (2 commits)", "c four (2 commits)", "n two (2 commits)", "n four (2 commits)"])
        self.assertEqual(its[2]["created"], "2026-12-05T09:00:00Z")

    def test_changes_are_against_the_previous_push_across_a_force_push(self):
        self.iterations()

        def paths(i, prev):
            return sorted(c["path"] for c in self.prov.list_changes(self.n, i, prev))
        self.assertEqual(paths(1, None), ["/a.c", "/gone.c"])
        self.assertEqual(paths(2, 1), ["/a.c"])                         # gone.c has the same content
        self.assertEqual(paths(3, 2), ["/a.c", "/gone.c", "/new.c"])    # gone.c was dropped
        self.assertEqual(paths(4, 3), ["/a.c"])

    def test_versions_and_patches_follow_the_pushes(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = self.pull(tmp)
            self.assertEqual([(i, d) for i, d in bundle["history"]["/a.c"]],
                             [(0, b"0\n"), (1, b"1\n"), (2, b"2\n"), (3, b"3\n"), (4, b"4\n")])
            self.assertEqual(bundle["history"]["/gone.c"], [(0, None), (1, b"g\n"), (3, None)])
            summary = (Path(tmp) / "summary.md").read_text(encoding="utf-8")
            self.assertIn("- 3: 2026-12-05T09:00:00Z `66666666` n two (2 commits) [force-push]", summary)
            data = build_data(bundle["pr"], bundle["iterations"], bundle["entries"], bundle["history"],
                              bundle["views"], "r", provider="github")
            self.assertEqual([i["found"] for i in data["iterations"]], ["CI run", "CI run", "force-push", "CI run"])

    def test_a_garbage_collected_head_is_shown_as_no_longer_available(self):
        del self.mock.compare[f"{MAIN2}...{C4}"]
        with tempfile.TemporaryDirectory() as tmp:
            bundle = self.pull(tmp)
            self.assertEqual([i["missing"] for i in bundle["iterations"]], [False, True, False, False])
            self.assertEqual([i for i, _ in bundle["history"]["/a.c"]], [0, 1, 3, 4])
            self.assertEqual(bundle["history"]["/gone.c"][-1], (3, None))
            self.assertIn("(no longer available on GitHub)", (Path(tmp) / "summary.md").read_text(encoding="utf-8"))

    def test_without_push_information_each_commit_is_an_iteration_and_it_says_so(self):
        self.mock.no_push_info = True
        self.assertEqual(self.found(), [(N1, "commit"), (N2, "commit"), (N3, "commit"), (N4, "commit")])
        self.assertIn("each commit is listed as an iteration", self.err)
        self.iterations()
        self.assertEqual(self.err, "")   # said once, not on every check for updates

    def test_force_push_events_alone_still_mark_pushes(self):
        self.mock.workflow_runs = []
        self.assertEqual(self.found(), [(C4, "force-push"), (N2, "force-push"), (N3, "commit"), (N4, "commit")])
        self.assertEqual(self.iterations()[0]["created"], "2026-12-02T08:00:00Z")

    def test_runs_that_are_not_pushes_to_this_pr_are_ignored(self):
        self.mock.force_pushes = []
        self.mock.pr["closed_at"] = "2026-12-07T00:00:00Z"
        self.mock.workflow_runs = [
            run(N4, "2026-12-06T09:00:00Z"), run(N4, "2026-12-06T12:00:00Z"),       # labelled or re-run
            run(N2, "2026-12-05T09:00:00Z"),
            run("e" * 40, "2026-11-01T09:00:00Z"),                                  # an earlier PR
            run("e" * 40, "2026-12-08T09:00:00Z"),                                  # a later PR
            run("e" * 40, "2026-12-05T10:00:00Z", head_repository={"full_name": "fork/widget"})]
        self.assertEqual(self.found(), [(N2, "CI run"), (N4, "CI run")])

    def test_force_push_back_to_an_earlier_head_ends_with_that_head(self):
        self.mock.pr["head"]["sha"] = N2
        self.mock.commits = self.mock.commits[:2]
        self.mock.compare[f"{MAIN2}...{N2}"]["merge_base_commit"] = {"sha": MAIN2}
        self.mock.workflow_runs = [run(N4, "2026-12-06T09:00:00Z"), run(N2, "2026-12-05T09:00:00Z")]
        self.mock.force_pushes = [{"createdAt": "2026-12-07T09:00:00Z", "beforeCommit": {"oid": N4},
                                   "afterCommit": {"oid": N2}}]
        self.assertEqual([c for c, _ in self.found()], [N4, N2])

    def test_a_pr_over_the_commit_limit_still_ends_at_its_head(self):
        self.mock.commits = self.mock.commits[:2]
        with um.patch.object(GH, "_COMMIT_API_LIMIT", 2):
            self.assertEqual(self.found()[-1], (N4, "CI run"))
            self.mock.workflow_runs, self.mock.force_pushes = [], []
            self.assertEqual(self.found(), [(N1, "commit"), (N2, "commit"), (N4, "commit")])

    def test_comments_map_to_the_push_that_brought_their_commit(self):
        def on(cid, sha):
            return {"id": cid, "path": "a.c", "line": 1, "side": "RIGHT", "original_commit_id": sha, "body": "x",
                    "user": {"login": "r"}, "created_at": "2026-12-06T10:00:00Z"}
        self.mock.review_comments = [on(1, C1), on(2, C4), on(3, N1), on(4, "f" * 40)]
        self.iterations()
        self.assertEqual({t["id"]: t["iter"] for t in self.prov.list_threads(self.n, 4)}, {1: 1, 2: 2, 3: 3, 4: 4})

    def test_a_draft_on_a_replaced_push_is_refused_and_one_on_an_earlier_push_is_sent(self):
        self.iterations()
        draft = {"kind": "new", "path": "/a.c", "line": 1, "text": "Hi"}
        with self.assertRaises(PostError) as ctx:
            self.prov.post_comment(self.n, {**draft, "commit": C4})
        self.assertIn("no longer in this PR", str(ctx.exception))
        self.prov.post_comment(self.n, {**draft, "commit": N2})
        self.assertEqual(self.mock.log[-1][2]["commit_id"], N2)

    def test_the_merge_base_follows_a_rebase(self):
        self.iterations()
        self.mock.pr["base"]["sha"] = BASE
        self.mock.compare[f"{BASE}...{N4}"] = {"merge_base_commit": {"sha": BASE}, "files": []}
        self.assertEqual(self.iterations()[0]["base_commit"], BASE)


if __name__ == "__main__":
    unittest.main()
