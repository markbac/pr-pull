import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from pr_pull import pull, report, viewer
from pr_pull.providers.base import (
    build as make_build,
    changed_file,
    comment as make_comment,
    iteration as make_iter,
    provider_meta,
    pull_request,
    reviewer,
    thread as make_thread,
)

DATA = {"pr": {"id": 1, "title": "t", "status": "active", "author": "a", "created": "", "source": "s",
               "target": "m", "description": "", "repo": "P/R", "reviewers": []},
        "iterations": [], "files": [], "threads": []}


class Page(unittest.TestCase):
    def test_assembled_from_parts_with_no_markers_left(self):
        page = viewer.render_page(DATA)
        for marker in ("__CSS__", "__DATA__", "__JS__", "__NTCSS__", "__NTJS__", "__VERSION__", "__DATE__"):
            self.assertNotIn(marker, page)
        self.assertIn("<style>", page)
        self.assertIn("function render()", page)

    def test_about_shows_the_version_date_and_opens_help(self):
        from pr_pull import __date__
        page = viewer.render_page(DATA)
        self.assertRegex(__date__, r"^\d{4}-\d{2}-\d{2}$")
        self.assertIn(f'<meta name="nt-app-date" content="{__date__}">', page)
        self.assertIn('<meta name="nt-app-help" content="#help-btn">', page)
        self.assertIn('<template id="nt-about-more">', page)
        self.assertIn("id:'help-btn'", page)

    def test_data_that_looks_like_a_marker_or_a_closing_tag_is_harmless(self):
        data = json.loads(json.dumps(DATA))
        data["pr"]["description"] = "__JS__ </script><script>alert(1)</script> __CSS__"
        page = viewer.render_page(data)
        self.assertEqual(page.count("</script>"), 3)  # the UI kit in the head, the data block and the script block only
        blob = re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S).group(1)
        self.assertEqual(json.loads(blob)["pr"]["description"], data["pr"]["description"])

    def test_scripts_are_picked_up_in_numbered_order(self):
        names = [p.name for p in sorted(viewer.VIEWER_DIR.glob("[0-9]*.js"))]
        self.assertEqual(names, sorted(names))
        self.assertGreaterEqual(len(names), 8)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_javascript_parses(self):
        page = viewer.render_page(DATA)
        js = page.rsplit("<script>\n", 1)[1].split("</script></body>", 1)[0]  # the last script block: the viewer
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "viewer.js"
            path.write_text(js, encoding="utf-8")
            result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


def _sample_pr(status="active"):
    return pull_request(
        id=42, title="Fix parser", status=status, author="alice",
        created="2026-04-01T10:00:00Z", source="fix/parser", target="main",
        reviewers=[reviewer(name="bob", vote="approved")],
    )


def _sample_bundle(provider_name):
    status_map = {"ado": "active", "gitlab": "opened", "github": "open"}
    open_status = provider_meta(provider_name)["open_status"]
    pr = _sample_pr(status=status_map[provider_name])
    iters = [make_iter(id=1, created="2026-04-01T10:00:00Z", description="First", commit="abc123456789")]
    files = [changed_file(path="/src/a.c", change="edit")]
    history = {"/src/a.c": [(0, b"int x = 1;\n"), (1, b"int x = 2;\n")]}
    threads = [
        make_thread(id=10, status=open_status, path="/src/a.c", line=1, iter=1,
                    comments=[make_comment(id=1, author="bob", created="2026-04-01T11:00:00Z", text="Check x")]),
        make_thread(id=11, status="fixed" if provider_name == "ado" else "resolved", path="/src/a.c", line=1, iter=1,
                    comments=[make_comment(id=2, author="bob", created="2026-04-01T11:05:00Z", text="Done")]),
    ]
    if provider_name in ("github", "gitlab"):
        threads.append(make_thread(
            id="ic-99", status="comment", path="(general)", iter=0,
            comments=[make_comment(id=99, author="carol", created="2026-04-01T11:10:00Z", text="General note")],
        ))
    views = pull.thread_views(threads)
    return pr, iters, files, history, views


class ProviderWordingAndStatuses(unittest.TestCase):
    def test_build_data_embeds_provider_metadata(self):
        for name, expected_req, expected_iter, expected_statuses in (
            ("ado", "PR", "iteration", 6),
            ("gitlab", "MR", "version", 2),
            ("github", "PR", "commit", 2),
        ):
            pr, iters, files, history, threads = _sample_bundle(name)
            data = viewer.build_data(pr, iters, files, history, threads, "org/repo", provider=name)
            meta = data["provider"]
            self.assertEqual(meta["name"], name)
            self.assertEqual(meta["request"], expected_req)
            self.assertEqual(meta["iter"], expected_iter)
            self.assertEqual(len(meta["statuses"]), expected_statuses)

    def test_rendered_page_has_provider_specific_hints_and_no_ado_leaks(self):
        pr, iters, files, history, threads = _sample_bundle("ado")
        ado_page = viewer.render_page(viewer.build_data(pr, iters, files, history, threads, "org/repo", provider="ado"))
        self.assertIn("Code (Read & write)", ado_page)
        self.assertIn("Build (Read)", ado_page)

        for name, tok_scope, bld_scope in (
            ("gitlab", "api scope", "read_api"),
            ("github", "repo scope", "actions"),
        ):
            pr, iters, files, history, threads = _sample_bundle(name)
            data = viewer.build_data(pr, iters, files, history, threads, "org/repo", provider=name)
            page = viewer.render_page(data)
            self.assertIn(tok_scope, data["provider"]["token_hint"])
            self.assertIn(bld_scope, data["provider"]["build_hint"])
            self.assertNotIn("Build (Read)", page)
            self.assertNotIn("Code (Read & write)", page)
            self.assertNotIn("may show detached in ADO", page)
            blob = re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S).group(1)
            self.assertNotIn("Azure DevOps", blob)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_viewer_js_helpers_follow_provider(self):
        parts = "\n".join(
            (viewer.VIEWER_DIR / name).read_text("utf-8")
            for name in ("01_core.js", "02_drafts.js", "04_highlight.js", "05_diff.js", "06_comments.js", "10_review.js", "10b_checklist.js", "10d_suggest.js")
        )
        for name in ("ado", "gitlab", "github"):
            pr, iters, files, history, threads = _sample_bundle(name)
            data = viewer.build_data(pr, iters, files, history, threads, "org/repo", provider=name)
            harness = (
                "const dataJson = " + json.dumps(json.dumps(data)) + ";\n"
                "const document = { getElementById: () => ({ textContent: dataJson }) };\n"
                "const localStorage = { getItem: () => null, setItem: () => {} };\n"
                "const render = () => {};\n"
                + parts + "\n"
                "const g = { web: 'https://example.test/org/repo', branch: 'main' };\n"
                "console.log(JSON.stringify({\n"
                "  it0: itLabel(0),\n"
                "  it1: itLabel(1),\n"
                "  statuses: statusOpts(),\n"
                "  openIds: D.threads.filter(isOpenThread).map(t => t.id),\n"
                "  commitUrl: commitUrl(g, 'deadbeef'),\n"
                "  historyUrl: historyUrl(g, '/src/a.c'),\n"
                "  summary: summaryMd(),\n"
                "}));\n"
            )
            res = subprocess.run(["node", "-"], input=harness, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            out = json.loads(res.stdout)
            self.assertEqual(out["it0"], "Original (base)")
            self.assertEqual(out["openIds"], [10])
            if name == "ado":
                self.assertEqual(out["it1"], "Iteration 1")
                self.assertEqual(len(out["statuses"]), 7)
                self.assertEqual(out["statuses"][0], ["", "No status change"])
                self.assertEqual(out["commitUrl"], "https://example.test/org/repo/commit/deadbeef")
                self.assertIn("&_a=history", out["historyUrl"])
                self.assertIn("# Review summary: PR 42", out["summary"])
                self.assertIn("- Iterations: 1 (reviewing up to iteration 1)", out["summary"])
                self.assertIn("| Active |", out["summary"])
            elif name == "gitlab":
                self.assertEqual(out["it1"], "Version 1")
                self.assertEqual(out["statuses"], [["", "No status change"], ["resolved", "Resolved"], ["unresolved", "Unresolved"]])
                self.assertEqual(out["commitUrl"], "https://example.test/org/repo/-/commit/deadbeef")
                self.assertEqual(out["historyUrl"], "https://example.test/org/repo/-/commits/main/src/a.c")
                self.assertIn("# Review summary: MR 42", out["summary"])
                self.assertIn("- Versions: 1 (reviewing up to version 1)", out["summary"])
                self.assertIn("| Unresolved |", out["summary"])
                self.assertNotIn("iteration", out["summary"].lower())
            else:
                self.assertEqual(out["it1"], "Commit 1")
                self.assertEqual(out["statuses"], [["", "No status change"], ["resolved", "Resolved"], ["unresolved", "Unresolved"]])
                self.assertEqual(out["commitUrl"], "https://example.test/org/repo/commit/deadbeef")
                self.assertEqual(out["historyUrl"], "https://example.test/org/repo/commits/main/src/a.c")
                self.assertIn("# Review summary: PR 42", out["summary"])
                self.assertIn("- Commits: 1 (reviewing up to commit 1)", out["summary"])
                self.assertIn("| Unresolved |", out["summary"])
                self.assertNotIn("iteration", out["summary"].lower())

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_analysis_category_and_suggestion_prefill(self):
        parts = "\n".join(
            (viewer.VIEWER_DIR / name).read_text("utf-8")
            for name in ("01_core.js", "02_drafts.js", "05_diff.js", "07_analysis.js")
        )
        pr, iters, files, history, threads = _sample_bundle("github")
        data = viewer.build_data(pr, iters, files, history, threads, "org/repo", provider="github")
        harness = (
            "const dataJson = " + json.dumps(json.dumps(data)) + ";\n"
            "const document = { getElementById: () => ({ textContent: dataJson }) };\n"
            "const localStorage = { getItem: () => null, setItem: () => {} };\n"
            "const render = () => {};\n"
            + parts + "\n"
            "let captured = null;\n"
            "function editor(o) { captured = o; return o; }\n"
            "const f1 = { rule: 'B006', tool: 'ruff', category: 'bug', path: '/src/a.c', line: 1, iter: 1, msg: 'Mutable default', suggestion: 'Use None instead.' };\n"
            "const f2 = { rule: 'MISRA-1', tool: 'C-STAT', msg: 'm' };\n"
            "commentOnFinding(f1, { replaceChildren: () => {} });\n"
            "console.log(JSON.stringify({ c1: cat(f1), c2: cat(f2), prefill: captured.value }));\n"
        )
        res = subprocess.run(["node", "-"], input=harness, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertEqual(out["c1"], "bug")
        self.assertEqual(out["c2"], "MISRA")
        self.assertIn("[B006]", out["prefill"])
        self.assertIn("Suggestion: Use None instead.", out["prefill"])


class ReportWording(unittest.TestCase):
    def test_summary_markdown_wording_per_provider(self):
        for name, heading, rev_hdr, it_hdr, it_word in (
            ("ado", "# Pull request 42:", "## Reviewers", "## Iterations", "iteration 1"),
            ("gitlab", "# Merge request 42:", "## Approvals", "## Versions", "version 1"),
            ("github", "# Pull request 42:", "## Reviews", "## Commits", "commit 1"),
        ):
            pr, iters, files, _history, threads = _sample_bundle(name)
            analysis = {
                "builds": [make_build(id=7, number="7", iter=1, status="completed", result="succeeded", pipeline="ci")],
                "findings": [],
            }
            md = report.render(pr, files, threads, iters, analysis=analysis, provider=name)
            self.assertIn(heading, md)
            self.assertIn(rev_hdr, md)
            self.assertIn(it_hdr, md)
            self.assertIn(it_word, md)


def _hex_to_rgb(color):
    h = color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def _contrast_ratio(c1, c2):
    def lum(c):
        r, g, b = _hex_to_rgb(c)
        lin = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in (r, g, b)]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    l1, l2 = sorted((lum(c1), lum(c2)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


class StyleContrast(unittest.TestCase):
    def test_page_colours_come_from_the_ui_kit(self):
        # Text, background and accent colours are the Neutralino UI kit's, whose build refuses any
        # pair too faint to read (WCAG AA) in light and dark, so they are not checked again here.
        css = (viewer.VIEWER_DIR / "style.css").read_text("utf-8")
        tokens = dict(re.findall(r"--([a-z-]+):([^;}]+)", css.split("@media screen", 1)[0]))
        for key in ("bg", "fg", "mut", "bd", "hd", "acc", "acc-btn", "acc-bg", "on-acc"):
            self.assertTrue(tokens[key].startswith("var(--nt-"), f"--{key} is {tokens[key]}")
        self.assertNotIn("color:#fff", css.replace(" ", ""))  # text on the accent uses --on-acc
        self.assertNotIn("prefers-color-scheme", css)  # dark follows the kit's ◐ setting

    def test_dark_diff_and_syntax_colours_meet_wcag_aa(self):
        css = (viewer.VIEWER_DIR / "style.css").read_text("utf-8")
        dark = dict(re.findall(r"--([a-z-]+):(#[0-9a-fA-F]{3,6})", css.split('[data-theme="dark"]', 1)[1].split("}}", 1)[0]))
        light = dict(re.findall(r"--([a-z-]+):(#[0-9a-fA-F]{3,6})", css.split("@media screen", 1)[0]))
        # Code sits on the kit's surface colour, in whichever of its colour schemes is picked.
        kit = (viewer.VIEWER_DIR / "nt" / "nt.css").read_text("utf-8")
        kit_light, kit_dark = kit.split("@media print", 1)[0].split('[data-theme="dark"]', 1)  # print is always light
        surfaces = lambda block: set(re.findall(r"--nt-surface:\s*(#[0-9a-fA-F]{6})", block))
        for mode, tokens, pages in (("light", light, surfaces(kit_light)), ("dark", dark, surfaces(kit_dark))):
            self.assertTrue(pages)
            for page in pages:
                for key in ("tc", "ts", "tp", "tk", "tt", "tn", "tf"):
                    ratio = _contrast_ratio(tokens[key], page)
                    self.assertGreaterEqual(ratio, 4.5, f"{mode}: --{key} ({tokens[key]}) on {page} contrast {ratio:.2f} < 4.5")


if __name__ == "__main__":
    unittest.main()
