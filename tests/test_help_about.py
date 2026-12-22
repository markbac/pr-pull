import contextlib
import io
import json
import platform
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pr_pull import __date__, __version__, analysis, cli, insight, pull, report, viewer
from pr_pull.providers.base import (
    Provider,
    changed_file,
    iteration as make_iter,
    pull_request,
)


class FakeInfoProvider(Provider):
    name = "github"
    repo_label = "owner/repo"

    def list_builds(self, pr_id, pr, iterations):
        return []

    def read_file(self, path, commit):
        return None

    def get_pr(self, pr_id):
        raise NotImplementedError

    def list_iterations(self, pr_id):
        raise NotImplementedError

    def list_changes(self, pr_id, iteration_id):
        raise NotImplementedError

    def list_threads(self, pr_id, iteration_id):
        raise NotImplementedError

    def file_history(self, paths, branch, days=90, cap=40):
        raise NotImplementedError

    def build_findings(self, build, opts, outdir):
        return []

    def build_info(self, build):
        return {"steps": [], "artifacts": []}

    def post_reply(self, pr_id, thread_id, text, *, status=None, threads=None):
        raise NotImplementedError

    def post_comment(self, pr_id, draft):
        raise NotImplementedError

    def set_thread_status(self, pr_id, thread_id, status, *, threads=None):
        raise NotImplementedError

    def with_write_token(self, token, *, remember=False, verify_pr_id=None):
        raise NotImplementedError


class CliHelpAndVersionTests(unittest.TestCase):
    def test_help_has_groups_epilog_env_vars_configs_and_docs(self):
        help_text = cli.build_parser().format_help()
        for group in (
            "Repos and tokens:",
            "Pull:",
            "Viewer and server:",
            "Static analysis:",
            "Local checks:",
            "Posting:",
            "Maintenance:",
        ):
            self.assertIn(group, help_text)
        for item in (
            "Examples:",
            "ADO_PAT",
            "ADO_PAT_WRITE",
            "GITHUB_TOKEN",
            "GITLAB_TOKEN",
            "PR_PULL_NO_INSTALL",
            ".pr_pull.json",
            ".cstdcheck.yml",
            "docs/user-guide.md",
            "docs/architecture.md",
        ):
            self.assertIn(item, help_text)

    def test_version_plain_and_verbose_and_tools(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["--version"])
        self.assertEqual(buf.getvalue().strip(), f"pr_pull {__version__} ({__date__})")

        fake_analysers = [
            {"name": "ruff", "available": True, "version": "0.16.9", "licence": "MIT",
             "purpose": "Python linter and formatter", "status": "installed"},
            {"name": "cppcheck", "available": False, "version": None,
             "licence": "GPL-3 (separate program)", "purpose": "C/C++ static analyser",
             "status": "not installed"},
        ]
        for argv in (["--version", "--verbose"], ["--tools"]):
            buf = io.StringIO()
            with mock.patch.object(cli, "detect_analysers", return_value=fake_analysers), \
                 contextlib.redirect_stdout(buf):
                cli.main(argv)
            out = buf.getvalue()
            self.assertIn(f"pr_pull {__version__} ({__date__})", out)
            self.assertIn(f"Python {platform.python_version()}", out)
            self.assertIn("ruff: 0.16.9 [MIT]", out)
            self.assertIn("cppcheck: not installed [GPL-3 (separate program)]", out)


class AnalyserVersionCaptureTests(unittest.TestCase):
    def setUp(self):
        insight.clear_version_cache()

    def tearDown(self):
        insight.clear_version_cache()

    def test_tool_version_parses_and_caches_once(self):
        cp = subprocess.CompletedProcess(["ruff", "--version"], 0, "ruff 0.16.9\n", "")
        with mock.patch.object(insight, "_run_tool", return_value=cp) as run_mock:
            v1 = insight.tool_version("ruff", ["ruff"])
            v2 = insight.tool_version("ruff", ["ruff"])
        self.assertEqual(v1, "0.16.9")
        self.assertEqual(v2, "0.16.9")
        self.assertEqual(run_mock.call_count, 1)

    def test_tool_version_falls_back_to_unknown_on_failure(self):
        cp = subprocess.CompletedProcess(["mypy", "--version"], 1, "", "boom")
        with mock.patch.object(insight, "_run_tool", return_value=cp):
            self.assertEqual(insight.tool_version("mypy", ["mypy"]), "unknown")
        insight.clear_version_cache()
        with mock.patch.object(insight, "_run_tool", return_value=None):
            self.assertEqual(insight.tool_version("mypy", ["mypy"]), "unknown")

    def test_detect_analysers_reports_ran_installed_and_missing(self):
        def fake_find(name):
            return [name] if name in ("ruff", "mypy") else None

        def fake_ver(name, cmd=None):
            return {"ruff": "0.16.9", "mypy": "1.12.0"}.get(name, "unknown")

        with mock.patch.object(insight, "_find_analyser_cmd", side_effect=fake_find), \
             mock.patch.object(insight, "tool_version", side_effect=fake_ver):
            items = {x["name"]: x for x in insight.detect_analysers(ran_tools={"ruff"})}

        self.assertEqual(items["ruff"]["status"], "ran")
        self.assertEqual(items["ruff"]["version"], "0.16.9")
        self.assertEqual(items["mypy"]["status"], "installed")
        self.assertEqual(items["mypy"]["version"], "1.12.0")
        self.assertEqual(items["cppcheck"]["status"], "not installed")
        self.assertIsNone(items["cppcheck"]["version"])
        self.assertIn("GPL", items["cppcheck"]["licence"])

    def test_ruff_findings_records_version_in_src_and_ran_tools(self):
        history = {"/app.py": [(0, b""), (1, b"import os\n")]}
        fake_json = json.dumps([{
            "code": "F401",
            "message": "`os` imported but unused",
            "filename": "",  # patched below
            "location": {"row": 1, "column": 8},
        }])

        def fake_run(cmd, label, **kw):
            if label == "ruff --version":
                return subprocess.CompletedProcess(cmd, 0, "ruff 0.16.9\n", "")
            if label == "ruff check":
                staged_file = cmd[-1]
                payload = json.loads(fake_json)
                payload[0]["filename"] = staged_file
                return subprocess.CompletedProcess(cmd, 1, json.dumps(payload), "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        ran = set()
        with mock.patch.object(insight, "_find_tool", return_value=["ruff"]), \
             mock.patch.object(insight, "_run_tool", side_effect=fake_run):
            findings = insight.ruff_findings(history, 1, ran_tools=ran)

        self.assertEqual(ran, {"ruff"})
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["src"], "ruff 0.16.9 run by pr_pull")


class AboutAndSummaryTests(unittest.TestCase):
    def _sample(self):
        pr = pull_request(
            id=7, title="Add about view", status="open", author="alice",
            created="2026-12-19T10:00:00Z", source="feat/about", target="main",
        )
        iters = [make_iter(id=1, created="2026-12-19T10:00:00Z", commit="111122223333")]
        files = [changed_file(path="/app.py", change="edit")]
        history = {"/app.py": [(0, b"x = 1\n"), (1, b"x = 2\n")]}
        about = {
            "version": __version__,
            "date": __date__,
            "python": "3.12.5",
            "pulled_at": "2026-12-19 12:34 UTC",
            "provider": "GitHub",
            "provider_id": "github",
            "repo": "owner/repo",
            "configs": {
                "analysis": "/.pr_pull.json in repo (base)",
                "local": "/.pr_pull.json in repo (base)",
                "cstdcheck": "not enabled (opt-in with --cstdcheck or in viewer)",
            },
            "analysers": [
                {"name": "ruff", "available": True, "version": "0.16.9", "licence": "MIT",
                 "purpose": "Python linter and formatter", "status": "ran"},
                {"name": "cppcheck", "available": False, "version": None,
                 "licence": "GPL-3 (separate program)", "purpose": "C/C++ static analyser",
                 "status": "not installed"},
            ],
            "cstdcheck_ran": False,
        }
        return pr, iters, files, history, about

    def test_build_data_embeds_about_versions_and_configs(self):
        pr, iters, files, history, about = self._sample()
        data = viewer.build_data(pr, iters, files, history, [], "owner/repo",
                                 provider="github", about=about)
        ab = data["about"]
        self.assertEqual(ab["version"], __version__)
        self.assertEqual(ab["date"], __date__)
        self.assertEqual(ab["python"], "3.12.5")
        self.assertEqual(ab["provider"], "GitHub")
        self.assertEqual(ab["repo"], "owner/repo")
        self.assertEqual(ab["pulled_at"], "2026-12-19 12:34 UTC")
        self.assertEqual(ab["configs"]["analysis"], "/.pr_pull.json in repo (base)")
        self.assertEqual(ab["configs"]["local"], "/.pr_pull.json in repo (base)")
        self.assertEqual(ab["analysers"][0]["name"], "ruff")
        self.assertEqual(ab["analysers"][0]["version"], "0.16.9")
        self.assertIn("docs/user-guide.md", ab["docs"]["user_guide"])

        page = viewer.render_page(data)
        self.assertIn("function aboutView(m)", page)
        self.assertIn("Viewer help", page)
        self.assertIn("id=\"help-about\"", page)

    def test_summary_md_includes_version_python_and_only_ran_analysers(self):
        pr, iters, files, _history, about = self._sample()
        about["analysers"].append(
            {"name": "mypy", "available": True, "version": "1.12.0", "licence": "MIT",
             "purpose": "Python static type checker", "status": "installed"}
        )
        md = report.render(pr, files, [], iters, provider="github", about=about)
        self.assertIn(f"- **Produced by:** pr_pull {__version__} ({__date__}), Python 3.12.5", md)
        self.assertIn("- **Pulled:** 2026-12-19 12:34 UTC", md)
        self.assertIn("- **Local analysers:** ruff 0.16.9", md)
        self.assertNotIn("mypy 1.12.0", md)

        # When nothing ran, installed tools must not be reported as having analysed the PR.
        about_none = {**about, "analysers": [
            {"name": "mypy", "available": True, "version": "1.12.0", "licence": "MIT",
             "purpose": "Python static type checker", "status": "installed"},
        ]}
        md_none = report.render(pr, files, [], iters, provider="github", about=about_none)
        self.assertNotIn("Local analysers:", md_none)
        self.assertNotIn("mypy 1.12.0", md_none)

    def test_build_about_cstdcheck_statuses(self):
        prov = FakeInfoProvider()
        with mock.patch.object(pull, "detect_analysers", return_value=[]):
            ab_not_run = pull.build_about(prov, local_source=None)
            self.assertEqual(ab_not_run["cstdcheck_status"], "not run")
            self.assertEqual(ab_not_run["configs"]["cstdcheck"], "not run")

            ab_na = pull.build_about(prov, local_source="built-in defaults",
                                     cstdcheck_state={"available": False, "ran": False})
            self.assertEqual(ab_na["cstdcheck_status"], "not applicable")
            self.assertIn("not applicable", ab_na["configs"]["cstdcheck"])

            ab_dis = pull.build_about(prov, local_source="built-in defaults",
                                      cstdcheck_state={"available": True, "ran": False, "disabled": "/.cstdcheck.yml"})
            self.assertEqual(ab_dis["cstdcheck_status"], "disabled")

            ab_ran = pull.build_about(prov, local_source="built-in defaults",
                                      cstdcheck_state={"available": True, "ran": True, "source": "/.cstdcheck.yml"})
            self.assertEqual(ab_ran["cstdcheck_status"], "ran")
            self.assertTrue(ab_ran["cstdcheck_ran"])

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_viewer_summary_md_and_about_view_execute_cleanly(self):
        pr, iters, files, history, about = self._sample()
        about["cstdcheck_status"] = "not applicable"
        about["analysers"].append(
            {"name": "mypy", "available": True, "version": "1.12.0", "licence": "MIT",
             "purpose": "Python static type checker", "status": "installed"}
        )
        data = viewer.build_data(pr, iters, files, history, [], "owner/repo",
                                 provider="github", about=about)
        js_parts = []
        for p in sorted(viewer.VIEWER_DIR.glob("[0-9]*.js")):
            if p.name in ("11_render.js", "12_layout.js"):  # these start the page, so need a real browser
                continue
            js_parts.append(p.read_text(encoding="utf-8"))
        harness = f"""
const DATA = {json.dumps(data)};
function makeNode(tag) {{
  return {{
    tag, attrs: {{}}, kids: [], className: '',
    setAttribute(k, v) {{ this.attrs[k] = v; }},
    append(...xs) {{ this.kids.push(...xs); }},
    text() {{ return this.kids.map(k => (k && typeof k.text === 'function') ? k.text() : String(k ?? '')).join(''); }},
  }};
}}
global.document = {{
  getElementById: () => ({{ textContent: JSON.stringify(DATA) }}),
  createElement: (tag) => makeNode(tag),
  querySelector: () => null,
}};
global.localStorage = {{ getItem: () => null, setItem() {{}} }};
{"".join(js_parts)}
const root = makeNode('section');
aboutView(root);
console.log(JSON.stringify({{ summary: summaryMd(), aboutText: root.text() }}));
"""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "run.js"
            p.write_text(harness, encoding="utf-8")
            r = subprocess.run(["node", str(p)], check=False, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertIn(f"- Produced by pr_pull {__version__} ({__date__}), Python 3.12.5", out["summary"])
        self.assertIn("- Local analysers: ruff 0.16.9", out["summary"])
        self.assertNotIn("mypy 1.12.0", out["summary"])
        self.assertNotIn("\u2014", out["summary"])
        self.assertIn("About pr_pull", out["aboutText"])
        self.assertIn("not applicable", out["aboutText"])
        self.assertIn("ruff", out["aboutText"])
        self.assertIn("0.16.9", out["aboutText"])
        self.assertIn("GPL-3 (separate program)", out["aboutText"])

    def test_analysis_info_includes_local_analysers_section(self):
        pr, iters, _files, _history, _about = self._sample()
        fake_analysers = [
            {"name": "ruff", "available": True, "version": "0.16.9", "licence": "MIT",
             "purpose": "Python linter and formatter", "status": "installed"},
            {"name": "flawfinder", "available": False, "version": None,
             "licence": "GPL-2 (separate program)", "purpose": "C/C++ security scanner",
             "status": "not installed"},
        ]
        buf = io.StringIO()
        with mock.patch.object(insight, "detect_analysers", return_value=fake_analysers), \
             contextlib.redirect_stdout(buf):
            analysis.info(FakeInfoProvider(), pr, 7, iters, analysis.make_analysis_opts())
        out = buf.getvalue()
        self.assertIn("Local analysers:", out)
        self.assertIn("Local config:", out)
        self.assertIn("cstdcheck config:", out)
        self.assertIn("ruff: 0.16.9 [MIT]", out)
        self.assertIn("flawfinder: not installed [GPL-2 (separate program)]", out)


if __name__ == "__main__":
    unittest.main()
