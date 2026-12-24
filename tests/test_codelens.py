"""End to end: CodeLens SARIF as a build artifact on each provider, through to the review page."""
import contextlib
import io
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from pr_pull import analysis, server
from pr_pull.insight import with_local
from pr_pull.providers import as_provider
from pr_pull.pull import combined_local, pull
from pr_pull.viewer import write_html

from .mock_ado import MockAdo
from .mock_github import MockGitHub
from .mock_gitlab import MockGitLab
from .support import isolated_settings, make_api, run_viewer
from .test_github import make_github_provider
from .test_gitlab import make_gitlab_provider

RUN = "CodeLens 9.8.7 (c, python), compared with origin/main"


def make_ado_provider(mock):
    api, pr_id = make_api(mock)
    return as_provider(api, repo_label="Proj/Repo"), pr_id


class CodeLensOnEveryProvider:
    """The tests, run by one subclass per provider."""

    @classmethod
    def setUpClass(cls):
        cls.mock = cls.mock_class(codelens=True).start()
        cls.addClassCleanup(cls.mock.stop)
        cls.prov, cls.pr_id = cls.make_provider(cls.mock)
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.out = Path(tmp.name) / "pr"
        with isolated_settings():
            cls.opts = analysis.make_analysis_opts()
            cls.bundle = pull(cls.prov, cls.pr_id, cls.out, True, cls.opts)
        b = cls.bundle
        write_html(cls.out, b["pr"], b["iterations"], b["entries"], b["history"], b["views"], cls.prov.repo_label,
                   with_local(b["analysis"], combined_local(b)), b["stats"], provider=cls.prov.name, about=b["about"])
        page = (cls.out / "review.html").read_text("utf-8")
        cls.html_data = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S)[1])

    def codelens(self, key="findings"):
        return [f for f in self.bundle["analysis"][key] if f["tool"] == "CodeLens" and f["iter"] == 2]

    def test_pull_keeps_metadata_and_states_for_c_cpp_and_python(self):
        got = {(f["path"], f["line"], f["rule"]): f for f in self.codelens()}
        self.assertEqual({k: f.get("status") for k, f in got.items()}, {
            ("/a.c", 3, "cert-c:ENV33-C"): "new", ("/n.py", 4, "pep8:E722"): "new",
            ("/n.py", 2, "pep8:E722"): "unchanged", ("/w.cpp", 1, "CODELENS-CYCLOMATIC_COMPLEXITY"): "worsened"})
        self.assertEqual(len(self.codelens()), 4)  # and nothing twice
        cert = got["/a.c", 3, "cert-c:ENV33-C"]
        self.assertEqual((cert["standard"], cert["cwe"], cert["help"]),
                         ("SEI CERT C Coding Standard", ["CWE-78"], "https://example.test/cert/ENV33-C"))
        self.assertEqual([(p["path"], p["line"]) for p in cert["places"]], [("/a.c", 2), ("/w.cpp", 4)])
        self.assertEqual([(f["path"], f["msg"]) for f in self.codelens("resolved")], [("/a.c", "a resolved finding")])

    def test_summary_has_the_counts(self):
        self.assertIn("2 new, 1 worsened, 1 resolved.", (self.out / "summary.md").read_text("utf-8"))

    def test_the_run_is_named_with_its_build_and_in_analysis_info(self):
        self.assertEqual([b["codelens"] for b in self.bundle["analysis"]["builds"] if b.get("codelens")][0], [RUN])
        buf = io.StringIO()
        with isolated_settings(), contextlib.redirect_stdout(buf):
            analysis.info(self.prov, self.bundle["pr"], self.pr_id, self.bundle["iterations"])
        self.assertIn(RUN, buf.getvalue())

    def check_page(self, data):
        text, pep, diffs, suggested, risky = run_viewer(data, """[
            page().text(), (st.anf.std = 'PEP 8', page().text()),
            D.files.map((f, i) => [f.path, diffPage(i).text()]),
            sugAll().filter(s => s.kind === 'metric').map(s => [s.path, s.line]),
            riskyFiles().filter(r => /CWE-78/.test(r.why)).map(r => r.f.path)]""")
        for part in (RUN, "Do not call system", "SEI CERT C Coding Standard", "CWE-78", "called from here",
                     "(worsened)", "in area", "Resolved by this", "a resolved finding"):
            self.assertIn(part, text)
        self.assertNotIn("an old finding", text)
        self.assertIn("Do not use bare except", pep)
        self.assertNotIn("Do not call system", pep)
        diffs = dict(diffs)
        self.assertIn("CWE-78", diffs["/a.c"])
        self.assertIn("PEP 8", diffs["/n.py"])
        self.assertIn("(worsened)", diffs["/w.cpp"])  # its own line did not change
        self.assertEqual(suggested, [["/w.cpp", 3]])
        self.assertEqual(risky, ["/a.c"])

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_offline_page(self):
        self.check_page(self.html_data)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_served_page_also_after_a_refresh(self):
        with isolated_settings():
            state = server.State(self.prov, self.pr_id, self.out, self.bundle, analysis=self.opts)
            state.refresh()
        self.check_page(state.data())


class OnAzureDevOps(CodeLensOnEveryProvider, unittest.TestCase):
    mock_class, make_provider = MockAdo, staticmethod(make_ado_provider)


class OnGitHub(CodeLensOnEveryProvider, unittest.TestCase):
    mock_class, make_provider = MockGitHub, staticmethod(make_github_provider)

    def test_an_annotation_without_a_report_is_still_a_codelens_finding(self):
        with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
            opts = analysis.make_analysis_opts(artifact="nothing-matches")
            got = analysis.collect(self.prov, self.bundle["pr"], self.pr_id, self.bundle["iterations"],
                                   self.bundle["entries"], opts, Path(tmp))
        self.assertEqual(sorted(f["rule"] for f in got["findings"] if f["tool"] == "CodeLens"),
                         ["CODELENS-CYCLOMATIC_COMPLEXITY", "cert-c:ENV33-C"])


class OnGitLab(CodeLensOnEveryProvider, unittest.TestCase):
    mock_class, make_provider = MockGitLab, staticmethod(make_gitlab_provider)


if __name__ == "__main__":
    unittest.main()
