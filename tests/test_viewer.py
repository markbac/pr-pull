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

from .support import run_viewer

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
            ("github", "PR", "iteration", 2),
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
                self.assertEqual(out["it1"], "Iteration 1")
                self.assertEqual(out["statuses"], [["", "No status change"], ["resolved", "Resolved"], ["unresolved", "Unresolved"]])
                self.assertEqual(out["commitUrl"], "https://example.test/org/repo/commit/deadbeef")
                self.assertEqual(out["historyUrl"], "https://example.test/org/repo/commits/main/src/a.c")
                self.assertIn("# Review summary: PR 42", out["summary"])
                self.assertIn("- Iterations: 1 (reviewing up to iteration 1)", out["summary"])
                self.assertIn("| Unresolved |", out["summary"])
                self.assertNotIn("Commits:", out["summary"])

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


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class FindingsInTheViewer(unittest.TestCase):
    """The Analysis page, the diff and the summary, run in Node with a stand-in for the page."""

    def run_js(self, findings, resolved=(), expr="{}", setup=""):
        pr, iters, files, history, threads = _sample_bundle("github")
        before = [f"int v{i};" for i in range(1, 13)]
        after = [*before[:1], "int changed;", *before[2:]]
        history = {"/src/a.c": [(0, "\n".join(before).encode()), (1, "\n".join(after).encode())]}
        common = {"path": "/src/a.c", "raw": "src/a.c", "sev": "warning", "tool": "T", "src": "s", "iter": 1, "build": 7}
        analysis = {
            "builds": [make_build(id=7, number="7", iter=1, status="completed", result="succeeded", pipeline="ci")],
            "findings": [{**common, **f} for f in findings], "resolved": [{**common, **f} for f in resolved]}
        data = viewer.build_data(pr, iters, files, history, [], "org/repo", analysis, provider="github")
        return run_viewer(data, expr, "st.anf.sev = 'all';\n" + setup)

    META = {"line": 2, "rule": "STR31-C", "msg": "strcpy is unbounded", "desc": "Guarantee enough space",
            "standard": "SEI CERT C", "cwe": ["CWE-120", "CWE-119"], "help": "https://example.test/STR31-C", "func": "cp",
            "places": [{"raw": "src/b.h", "path": None, "line": 3, "msg": "buffer declared here"}]}

    def test_cards_show_standard_cwe_help_and_further_places_on_both_pages(self):
        out = self.run_js([self.META], expr="[page(), diffPage()].map(n => ({text: n.text(), "
                                            "links: n.all('a').map(a => a.attrs)}))")
        for where in out:
            for part in ("Guarantee enough space", "SEI CERT C", "CWE-120", "CWE-119", "in cp",
                         "src/b.h:3", "buffer declared here", "Rule help"):
                self.assertIn(part, where["text"])
            link = next(a for a in where["links"] if a["href"] == "https://example.test/STR31-C")
            self.assertEqual((link["target"], link["rel"]), ("_blank", "noopener"))

    def test_card_without_metadata_has_no_empty_extras(self):
        out = self.run_js([{"line": 2, "rule": "R", "msg": "m"}], expr="page().text()")
        self.assertNotIn("Rule help", out)
        self.assertNotIn("undefined", out)

    def test_description_is_not_repeated_when_the_message_has_it(self):
        out = self.run_js([{"line": 2, "msg": "Do not call system (ENV33-C)", "desc": "Do not call system"}], expr="page().text()")
        self.assertEqual(out.count("Do not call system"), 1)

    def test_category_groups_by_standard_and_the_card_shows_the_level_in_it(self):
        misra = {"line": 2, "msg": "m", "rule": "misra-c-2012:15.1", "standard": "MISRA C:2012", "category": "required"}
        barr = {**misra, "rule": "barr-c-2018:6.1.e", "standard": "BARR-C:2018"}
        other = {"line": 2, "msg": "m", "rule": "X1", "category": "security"}
        out = self.run_js([misra, barr, other], expr="[D.analysis.findings.map(cat), page().text()]")
        self.assertEqual(out[0], ["MISRA", "BARR-C:2018", "security"])
        self.assertIn("MISRA C:2012 (required)", out[1])

    STATES = [{"line": 8, "msg": "is-new", "status": "new", "baseline": True},
              {"line": 9, "msg": "is-worse", "status": "worsened", "baseline": True},
              {"line": 2, "msg": "is-old", "status": "unchanged", "baseline": True},
              {"line": 2, "msg": "plain-changed-line"},
              {"line": 11, "msg": "plain-other-line"}]
    GONE = [{"line": 4, "msg": "was-here", "status": "resolved", "baseline": True, "func": "old_fn"}]

    def shown(self, text):
        return [f["msg"] for f in self.STATES + self.GONE if f["msg"] in text]

    def test_baseline_state_wins_over_the_changed_lines(self):
        out = self.run_js(self.STATES, self.GONE, "[page().text(), diffPage().text()]")
        want = ["is-new", "is-worse", "plain-changed-line"]
        self.assertEqual(self.shown(out[0]), [*want, "was-here"])
        self.assertEqual(self.shown(out[1]), want)  # a resolved finding has no line to show it at

    def test_status_filter_can_show_only_worsened(self):
        out = self.run_js(self.STATES, self.GONE, "{menu: SHOW(), worse: (st.show = 'worsened', diffPage().text()), "
                                                  "both: (st.show = 'changed', diffPage().text())}")
        self.assertIn(["worsened", "Worsened"], out["menu"])
        self.assertEqual(self.shown(out["worse"]), ["is-worse"])
        self.assertEqual(self.shown(out["both"]), ["is-new", "is-worse", "plain-changed-line"])

    def test_resolved_findings_are_listed_per_file_and_follow_the_text_filter(self):
        out = self.run_js(self.STATES, self.GONE, "[page().text(), (st.anf.text = 'nothing like it', page().text())]")
        self.assertIn("Resolved by this PR (1)", out[0])
        self.assertIn("in old_fn", out[0])
        self.assertNotIn("was-here", out[1])

    def test_counts_in_the_overview_and_the_review_summary(self):
        counts = "1 new, 1 worsened, 1 resolved"
        overview, summary = self.run_js(self.STATES, self.GONE, "[over(), summaryMd()]")
        self.assertIn(counts, overview)
        self.assertIn("- Compared with the baseline: " + counts, summary)

    def test_without_baseline_states_nothing_changes(self):
        plain = [f for f in self.STATES if not f.get("baseline")] + [
            {"line": 11, "msg": "cstat-new-elsewhere", "status": "new"}]
        out = self.run_js(plain, expr="[page().text(), diffPage().text(), over(), summaryMd()]")
        for text in out:
            self.assertNotIn("Resolved by", text)
            self.assertNotIn("baseline", text)
        for text in out[:2]:
            self.assertIn("plain-changed-line", text)
            self.assertNotIn("plain-other-line", text)
            self.assertNotIn("cstat-new-elsewhere", text)


    CERT = {"line": 2, "msg": "is-cert", "standard": "SEI CERT C", "cwe": ["CWE-78", "CWE-88"], "status": "new", "baseline": True}
    PEP = {"line": 8, "msg": "is-pep", "standard": "PEP 8", "status": "new", "baseline": True}
    METRIC = {"line": 1, "end": 4, "msg": "is-metric", "desc": "Cyclomatic complexity exceeds the threshold",
              "standard": "CodeLens metric thresholds", "metric": "cyclomatic_complexity", "value": 29, "limit": 15,
              "func": "grow", "status": "worsened", "baseline": True, "tool": "CodeLens"}

    def names(self, text):
        return [n for n in ("is-cert", "is-pep", "is-metric", "gone-cert", "gone-pep") if n in text]

    def test_filter_by_standard_and_by_cwe(self):
        gone = [{**self.CERT, "msg": "gone-cert", "status": "resolved"}, {**self.PEP, "msg": "gone-pep", "status": "resolved"}]
        out = self.run_js([self.CERT, self.PEP], gone, "[page().all('option').map(o => o.text()), "
                          "(st.anf.std = 'PEP 8', page().text()), (st.anf.std = 'all', st.anf.cwe = 'CWE-88', page().text()), "
                          "(st.anf.cwe = 'CWE-1', page().text())]")
        for option in ("All standards", "PEP 8", "SEI CERT C", "All CWEs", "CWE-78", "CWE-88"):
            self.assertIn(option, out[0])
        self.assertEqual(self.names(out[1]), ["is-pep", "gone-pep"])
        self.assertEqual(self.names(out[2]), ["is-cert", "gone-cert"])
        self.assertEqual(len(self.names(out[3])), 4)  # a filter for something that is gone after an update is dropped

    def test_group_by_standard_and_by_cwe(self):
        heads = "page().all('h4').map(h => h.text())"
        out = self.run_js([self.CERT, self.PEP], expr=f"[{heads}, (st.anf.group = 'standard', {heads}), page().text(), "
                                                      f"(st.anf.group = 'cwe', {heads})]")
        self.assertEqual(out[0], ["/src/a.c"])
        self.assertEqual(out[1], ["PEP 8", "SEI CERT C"])
        self.assertIn("/src/a.c, line 8", out[2])
        self.assertEqual(out[3], ["CWE-78", "CWE-88", "(no CWE)"])

    def test_no_standard_or_cwe_controls_without_that_metadata(self):
        out = self.run_js([{"line": 2, "msg": "m"}], expr="page().text()")
        for word in ("standards", "CWE", "Group by"):
            self.assertNotIn(word, out)

    def test_where_to_look_first_puts_worsened_and_metric_breaches_above_unchanged(self):
        old = {**self.CERT, "status": "unchanged", "path": "/src/old.c"}
        look = ("(() => { D.files.push({...D.files[0], path: '/src/old.c'}, {...D.files[0], path: '/src/new.c'}); "
                "const t = over(); return t.slice(t.indexOf('Where to look first')).split('/src/').slice(1, 3); })()")
        first, second = self.run_js([old, self.METRIC, {**self.PEP, "path": "/src/new.c"}], expr=look)
        self.assertTrue(first.startswith("a.c"), first)
        self.assertIn("1 worsened finding", first)
        self.assertIn("1 metric limit exceeded", first)
        self.assertTrue(second.startswith("new.c"), second)
        ranked = self.run_js([old], expr=look)
        self.assertNotIn("old.c", "".join(ranked))

    def suggestions(self, *findings, setup=""):
        return self.run_js(list(findings), expr="sugAll().filter(s => s.kind === 'metric')", setup=setup)

    def test_a_worsened_metric_in_a_changed_function_is_suggested_on_its_first_changed_line(self):
        got, = self.suggestions(self.METRIC)
        self.assertEqual((got["path"], got["line"]), ("/src/a.c", 2))
        self.assertIn("grow(): Cyclomatic complexity exceeds the threshold", got["text"])
        self.assertIn("29, the limit is 15", got["text"])
        ids = {s["id"] for s in self.suggestions(self.METRIC, {**self.METRIC, "metric": "cognitive_complexity"})}
        self.assertEqual(len(ids), 2)

    def test_other_metric_findings_are_not_suggested(self):
        self.assertEqual(self.suggestions(
            {**self.METRIC, "status": "unchanged"}, {**self.METRIC, "status": "new"},
            {**self.METRIC, "line": 6, "end": 9},              # the function did not change
            {**self.METRIC, "func": None}, self.CERT), [])     # a file metric, and not a metric

    def test_a_function_is_not_suggested_twice_for_its_complexity(self):
        stats = "D.stats = {complexity: {'/src/a.c': {top: [{name: 'grow', cc: 29, was: 21}, {name: 'other', cc: 20, was: 16}]}}};"
        kinds = "sugAll().filter(s => /complex/i.test(s.text)).map(s => [s.kind, s.text.split('(')[0]])"
        self.assertEqual(sorted(self.run_js([self.METRIC], expr=kinds, setup=stats)), [["complexity", "other"], ["metric", "grow"]])

    def test_risky_areas_mark_top_25_weaknesses(self):
        risky = "riskyFiles().map(r => r.why)"
        self.assertEqual(self.run_js([self.CERT], expr=risky), [["security weakness (CWE-78)"]])
        self.assertEqual(self.run_js([{**self.CERT, "status": "unchanged"}], expr=risky), [])
        self.assertEqual(self.run_js([{**self.CERT, "cwe": ["CWE-88"]}], expr=risky), [])

    def test_new_data_refreshes_suggestions_and_risky_areas(self):
        out = self.run_js([], expr="[before, sugAll().filter(s => s.kind === 'metric').length + riskyFiles().length]", setup="""
fillSelects = () => {}; render = () => {};
const before = sugAll().filter(s => s.kind === 'metric').length + riskyFiles().length;
setData({...D, analysis: {...D.analysis, findings: [%s]}});""" % json.dumps(
            {**self.METRIC, "cwe": ["CWE-78"], "path": "/src/a.c", "iter": 1, "sev": "warning"}))
        self.assertEqual(out, [0, 2])

    def test_codelens_runs_are_shown_with_the_build(self):
        out = self.run_js([], expr="page().text()",
                          setup="D.analysis.builds[0].codelens = ['CodeLens 9.8.7 (c), compared with origin/main'];")
        self.assertIn("CodeLens 9.8.7 (c), compared with origin/main", out)


class ReportWording(unittest.TestCase):
    def test_summary_markdown_wording_per_provider(self):
        for name, heading, rev_hdr, it_hdr, it_word in (
            ("ado", "# Pull request 42:", "## Reviewers", "## Iterations", "iteration 1"),
            ("gitlab", "# Merge request 42:", "## Approvals", "## Versions", "version 1"),
            ("github", "# Pull request 42:", "## Reviews", "## Iterations", "iteration 1"),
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

    def _findings_md(self, findings, resolved=()):
        pr, iters, files, _history, threads = _sample_bundle("github")
        builds = [make_build(id=i, number=str(i), iter=i, status="completed", result="succeeded", pipeline="ci")
                  for i in (1, 2)]
        return report.render(pr, files, threads, iters, provider="github",
                             analysis={"builds": builds, "findings": findings, "resolved": list(resolved)})

    def test_summary_counts_new_worsened_and_resolved_of_the_latest_build(self):
        def f(status, it=2, **kw):
            return {"path": "/src/a.c", "line": 1, "sev": "warning", "rule": "R", "msg": "m", "iter": it,
                    "status": status, "baseline": True, **kw}
        md = self._findings_md([f("new"), f("new"), f("worsened"), f("unchanged"), f("new", it=1),
                                f("new", baseline=False)], [f("resolved"), f("resolved", it=1)])
        self.assertIn("Compared with the baseline (iteration 2): 2 new, 1 worsened, 1 resolved.", md)
        self.assertIn("6 findings, 6 in files changed", md)  # resolved ones are not findings any more

    def test_summary_without_baseline_states_is_unchanged(self):
        md = self._findings_md([{"path": "/src/a.c", "line": 1, "sev": "warning", "rule": "R", "msg": "m",
                                 "iter": 2, "status": "new"}])
        self.assertNotIn("baseline", md)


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
