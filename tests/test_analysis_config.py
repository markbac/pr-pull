"""Tests for static analysis config (.pr_pull.json): loading, validation, overrides and ADO integration."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock as um

from pr_pull import analysis
from pr_pull import analysis_config as AC
from pr_pull.providers import AdoProvider

from . import mock_ado
from .support import MockAdo, isolated_settings, make_api


class SchemaAndValidation(unittest.TestCase):
    def test_defaults_when_no_file_exists(self):
        with isolated_settings() as tmp:
            cfg = AC.discover_config(None, settings_dir=tmp / "pr_pull")
            self.assertEqual(cfg["provider"], "ado")
            self.assertIsNone(cfg["pipelines"])
            self.assertIsNone(cfg["steps"])
            self.assertEqual(len(cfg["artifacts"]), 1)
            self.assertEqual(cfg["artifacts"][0]["pattern"], AC.DEFAULT_ARTIFACT_RE)
            self.assertEqual(cfg["artifacts"][0]["parser"], "auto")
            self.assertIn("built-in defaults", cfg["source"])

    def test_valid_multi_provider_config(self):
        doc = {
            "ado": {
                "pipelines": ["^CI$"],
                "steps": ["Static analysis"],
                "artifacts": [
                    {"name": "StaticAnalysisResults", "parser": "sarif", "files": r"\.sarif$"},
                    {"name": "Logs", "parser": "text"},
                ],
            },
            "gitlab": {
                "pipelines": None,
                "jobs": ["lint"],
                "artifacts": [{"name": "gl-.*", "parser": "auto"}],
            },
            "github": {
                "workflows": ["CI"],
                "jobs": ["build"],
                "artifacts": [{"name": "cppcheck", "parser": "cppcheck"}],
            },
        }
        sections = AC.parse_config_text(json.dumps(doc), source="test.json")
        self.assertEqual(set(sections), {"ado", "gitlab", "github"})
        self.assertTrue(AC.matches_pipeline(sections["ado"], "CI"))
        self.assertFalse(AC.matches_pipeline(sections["ado"], "Nightly"))
        self.assertTrue(AC.matches_step(sections["ado"], "Static analysis"))
        self.assertFalse(AC.matches_step(sections["ado"], "Build"))
        self.assertTrue(AC.matches_pipeline(sections["github"], "CI"))
        self.assertTrue(AC.matches_step(sections["gitlab"], "lint"))
        rules = AC.matching_artifact_rules(sections["ado"], "StaticAnalysisResults")
        self.assertEqual(AC.parser_for_member(rules, "report/tool.sarif"), "sarif")
        self.assertIsNone(AC.parser_for_member(rules, "report/cppcheck.xml"))

    def test_missing_provider_section_uses_defaults(self):
        sections = AC.parse_config_text(json.dumps({"github": {"workflows": ["CI"]}}), source="cfg.json")
        cfg = AC.select_provider_config(sections, "ado", "cfg.json")
        self.assertIsNone(cfg["pipelines"])
        self.assertIsNone(cfg["steps"])
        self.assertEqual(cfg["artifacts"][0]["pattern"], AC.DEFAULT_ARTIFACT_RE)
        self.assertIn("no 'ado' section", cfg["source"])

    def test_cli_overrides_replace_steps_and_artifacts(self):
        sections = AC.parse_config_text(json.dumps({
            "ado": {"pipelines": ["^CI$"], "steps": ["Old"], "artifacts": [{"name": "OldArt", "parser": "sarif"}]}
        }), source="cfg.json")
        cfg = AC.apply_cli_overrides(sections["ado"], step="NewStep", artifact="NewArt")
        self.assertTrue(AC.matches_pipeline(cfg, "CI"))
        self.assertTrue(AC.matches_step(cfg, "NewStep"))
        self.assertFalse(AC.matches_step(cfg, "Old"))
        self.assertEqual(len(AC.matching_artifact_rules(cfg, "NewArt")), 1)
        self.assertEqual(len(AC.matching_artifact_rules(cfg, "OldArt")), 0)
        self.assertIn("--analysis-step", cfg["source"])
        self.assertIn("--analysis-artifact", cfg["source"])

    def test_bad_files_raise_clear_errors(self):
        bad_cases = [
            ("{not json", "invalid JSON"),
            ("[]", "top-level value must be a JSON object"),
            (json.dumps({"azdo": {}}), "unknown provider section"),
            (json.dumps({"ado": []}), "ado must be a JSON object"),
            (json.dumps({"ado": {"bogus": []}}), "unknown field"),
            (json.dumps({"github": {"pipelines": [], "workflows": []}}), "both 'pipelines' and 'workflows'"),
            (json.dumps({"ado": {"steps": [], "jobs": []}}), "both 'steps' and 'jobs'"),
            (json.dumps({"ado": {"pipelines": "CI"}}), "must be a list"),
            (json.dumps({"ado": {"pipelines": [""]}}), "non-empty regular expression"),
            (json.dumps({"ado": {"steps": ["[unclosed"]}}), "invalid regular expression"),
            (json.dumps({"ado": {"artifacts": "foo"}}), "must be a list of artifact objects"),
            (json.dumps({"ado": {"artifacts": ["foo"]}}), "must be a JSON object"),
            (json.dumps({"ado": {"artifacts": [{}]}}), "name is required"),
            (json.dumps({"ado": {"artifacts": [{"name": "x", "extra": 1}]}}), "unknown field"),
            (json.dumps({"ado": {"artifacts": [{"name": "x", "parser": "unknown"}]}}), "parser must be one of"),
            (json.dumps({"ado": {"artifacts": [{"name": "x", "files": "[bad"}]}}), "invalid regular expression"),
        ]
        for text, expected in bad_cases:
            with self.subTest(expected=expected):
                with self.assertRaises(AC.AnalysisConfigError) as ctx:
                    AC.parse_config_text(text, source="bad.json")
                self.assertIn(expected, str(ctx.exception))

    def test_missing_explicit_file_raises_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(AC.AnalysisConfigError) as ctx:
                AC.load_config_file(Path(tmp) / "does_not_exist.json")
            self.assertIn("Cannot read analysis config", str(ctx.exception))


class DiscoveryPrecedence(unittest.TestCase):
    class StubProvider:
        name = "ado"

        def __init__(self, repo_cfg=None):
            self._repo_cfg = repo_cfg

        def read_file(self, path, commit):
            if path == "/.pr_pull.json" and self._repo_cfg is not None:
                return self._repo_cfg
            return None

    def test_explicit_beats_repo_beats_settings_beats_defaults(self):
        with isolated_settings() as tmp:
            settings_dir = tmp / "pr_pull"
            settings_dir.mkdir()
            (settings_dir / ".pr_pull.json").write_text(json.dumps({"ado": {"steps": ["FromSettings"]}}))

            repo_bytes = json.dumps({"ado": {"steps": ["FromRepo"]}}).encode("utf-8")
            explicit = tmp / "custom.json"
            explicit.write_text(json.dumps({"ado": {"steps": ["FromCLI"]}}))

            # 1. Explicit file wins over repo and settings.
            c1 = AC.discover_config(self.StubProvider(repo_bytes), "a" * 40,
                                    config_path=explicit, settings_dir=settings_dir)
            self.assertTrue(AC.matches_step(c1, "FromCLI"))
            self.assertIn("custom.json", c1["source"])

            # 2. Repo file wins over settings folder.
            c2 = AC.discover_config(self.StubProvider(repo_bytes), "a" * 40, settings_dir=settings_dir)
            self.assertTrue(AC.matches_step(c2, "FromRepo"))
            self.assertEqual(c2["source"], "/.pr_pull.json in repo")

            # 3. Settings folder used when repo has no .pr_pull.json.
            c3 = AC.discover_config(self.StubProvider(None), "a" * 40, settings_dir=settings_dir)
            self.assertTrue(AC.matches_step(c3, "FromSettings"))
            self.assertIn(".pr_pull.json", c3["source"])


class ExplicitParsers(unittest.TestCase):
    def test_explicit_parsers_handle_nonstandard_extensions(self):
        sarif = json.dumps({"runs": [{"tool": {"driver": {"name": "T"}}, "results": [
            {"ruleId": "R", "level": "error", "message": {"text": "bad"}, "locations": [
                {"physicalLocation": {"artifactLocation": {"uri": "file:///w/a.c"},
                                      "region": {"startLine": 4}}}]}]}]}).encode()
        found = analysis.parse_member_with("sarif", "report.dat", sarif, "s")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["rule"], "R")

        txt = b"src/a.c:10:2: warning: unused [W1]\n"
        found = analysis.parse_member_with("text", "compiler.buildlog", txt, "s")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["line"], 10)
        self.assertIsNone(analysis.parse_member_with("text", "bin.dat", b"\x00\x01", "s"))

        empty_cpp = b'<results version="2"><errors/></results>'
        self.assertEqual(analysis.parse_member_with("cppcheck", "out.dat", empty_cpp, "s"), [])
        self.assertIsNone(analysis.parse_member_with("cppcheck", "other.xml", b"<other/>", "s"))


class AdoIntegrationWithConfig(unittest.TestCase):
    def test_ado_analysis_uses_repo_config_and_overrides(self):
        mock = MockAdo().start()
        try:
            api, pr_id = make_api(mock)
            prov = AdoProvider(api)
            pr = prov.get_pr(pr_id)
            iterations = prov.list_iterations(pr_id)
            entries = prov.list_changes(pr_id, iterations[-1]["id"])

            repo_cfg = json.dumps({
                "ado": {
                    "pipelines": ["^CI$"],
                    "steps": [],
                    "artifacts": [{"name": "StaticAnalysisResults", "parser": "cstat"}],
                }
            }).encode("utf-8")

            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                with um.patch.dict(mock_ado.FILES, {(mock_ado.SHA["c2"], "/.pr_pull.json"): repo_cfg}):
                    opts = analysis.make_analysis_opts()
                    res = analysis.collect(prov, pr, pr_id, iterations, entries, opts, Path(tmp))
                    self.assertEqual(len(res["builds"]), 2)
                    # steps=[] skipped the timeline warning; parser="cstat" read only C-STAT findings.
                    self.assertEqual({f["tool"] for f in res["findings"]}, {"C-STAT"})

                    # --analysis-info prints the active config and where it came from.
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        analysis.info(prov, pr, pr_id, iterations, opts)
                    out = buf.getvalue()
                    self.assertIn("Source: /.pr_pull.json in repo", out)
                    self.assertIn("Pipelines: ^CI$", out)
                    self.assertIn("Steps: none", out)
                    self.assertIn("StaticAnalysisResults [Container] -> parser: cstat", out)
                    self.assertIn("firmware [Container] [ignored]", out)

                    # CLI --analysis-step overrides steps=[] and restores the timeline warning.
                    opts_override = analysis.make_analysis_opts(step="Static analysis")
                    res2 = analysis.collect(prov, pr, pr_id, iterations, entries, opts_override, Path(tmp))
                    self.assertTrue(any("warning in Static analysis" in f["src"] for f in res2["findings"]))
                    self.assertIn("--analysis-step", opts_override["config"]["source"])
        finally:
            mock.stop()

    def test_pipeline_filter_excludes_non_matching_builds(self):
        mock = MockAdo().start()
        try:
            api, pr_id = make_api(mock)
            prov = AdoProvider(api)
            pr = prov.get_pr(pr_id)
            iterations = prov.list_iterations(pr_id)
            entries = prov.list_changes(pr_id, iterations[-1]["id"])

            with isolated_settings() as cfg_root, tempfile.TemporaryDirectory() as tmp:
                user_cfg = cfg_root / "pr_pull" / ".pr_pull.json"
                user_cfg.parent.mkdir(parents=True)
                user_cfg.write_text(json.dumps({"ado": {"pipelines": ["^Nightly$"]}}))

                opts = analysis.make_analysis_opts()
                res = analysis.collect(prov, pr, pr_id, iterations, entries, opts, Path(tmp))
                self.assertEqual(res["builds"], [])
                self.assertEqual(res["findings"], [])

                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    analysis.info(prov, pr, pr_id, iterations, opts)
                self.assertIn("[filtered out by config]", buf.getvalue())
        finally:
            mock.stop()

    def test_bad_repo_config_exits_with_config_error_not_auth_error(self):
        mock = MockAdo().start()
        try:
            api, pr_id = make_api(mock)
            prov = AdoProvider(api)
            pr = prov.get_pr(pr_id)
            iterations = prov.list_iterations(pr_id)
            entries = prov.list_changes(pr_id, iterations[-1]["id"])

            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                with um.patch.dict(mock_ado.FILES, {(mock_ado.SHA["c2"], "/.pr_pull.json"): b"{bad"}):
                    opts = analysis.make_analysis_opts()
                    with self.assertRaises(SystemExit) as ctx:
                        analysis.collect(prov, pr, pr_id, iterations, entries, opts, Path(tmp))
                    self.assertIn("/.pr_pull.json in repo: invalid JSON", str(ctx.exception))
        finally:
            mock.stop()


if __name__ == "__main__":
    unittest.main()
