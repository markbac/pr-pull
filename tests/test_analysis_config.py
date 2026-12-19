"""Tests for static analysis config (.pr_pull.json): loading, validation, overrides, CLI and ADO integration."""
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock as um

from pr_pull import analysis, cli, config, pull
from pr_pull import analysis_config as AC
from pr_pull.providers import AdoProvider

from . import mock_ado
from .support import MockAdo, isolated_settings, make_api

ROOT = Path(__file__).resolve().parent.parent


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

    def test_readme_example_config_parses_cleanly(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        m = re.search(r"Example `\.pr_pull\.json`:\s*```json\s*(\{.*?\})\s*```", readme, re.S)
        self.assertIsNotNone(m, "README.md must contain a JSON example block for .pr_pull.json")
        sections = AC.parse_config_text(m.group(1), source="README.md")
        self.assertEqual(set(sections), {"ado", "gitlab", "github"})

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


class DiscoveryAndMigration(unittest.TestCase):
    class StubProvider:
        name = "ado"

        def __init__(self, by_commit=None):
            self._by_commit = dict(by_commit or {})

        def read_file(self, path, commit):
            if path == "/.pr_pull.json":
                return self._by_commit.get(commit)
            return None

    def test_explicit_beats_base_repo_beats_settings_beats_defaults(self):
        with isolated_settings() as tmp:
            settings_dir = tmp / "pr_pull"
            settings_dir.mkdir()
            (settings_dir / ".pr_pull.json").write_text(json.dumps({"ado": {"steps": ["FromSettings"]}}))

            base_bytes = json.dumps({"ado": {"steps": ["FromBase"]}}).encode("utf-8")
            head_bytes = json.dumps({"ado": {"steps": []}}).encode("utf-8")
            explicit = tmp / "custom.json"
            explicit.write_text(json.dumps({"ado": {"steps": ["FromCLI"]}}))

            prov = self.StubProvider({"base": base_bytes, "head": head_bytes})

            # 1. Explicit file wins over repo and settings.
            c1 = AC.discover_config(prov, "base", head_commit="head",
                                    config_path=explicit, settings_dir=settings_dir)
            self.assertTrue(AC.matches_step(c1, "FromCLI"))
            self.assertIn("custom.json", c1["source"])

            # 2. Base repo file wins over settings and ignores untrusted PR head changes (with warning).
            c2 = AC.discover_config(prov, "base", head_commit="head", settings_dir=settings_dir)
            self.assertTrue(AC.matches_step(c2, "FromBase"))
            self.assertIn("/.pr_pull.json in repo (base)", c2["source"])
            self.assertTrue(any("changes /.pr_pull.json" in w for w in c2.get("warnings", [])))

            # 3. Settings folder used when base repo has no .pr_pull.json (still warns if PR adds one).
            prov_head_only = self.StubProvider({"head": head_bytes})
            c3 = AC.discover_config(prov_head_only, "base", head_commit="head", settings_dir=settings_dir)
            self.assertTrue(AC.matches_step(c3, "FromSettings"))
            self.assertTrue(any("changes /.pr_pull.json" in w for w in c3.get("warnings", [])))

    def test_non_utf8_repo_config_raises_and_resolve_falls_back_softly(self):
        prov = self.StubProvider({"base": b"\xff\xfe\x00invalid"})
        with self.assertRaises(AC.AnalysisConfigError) as ctx:
            AC.discover_config(prov, "base")
        self.assertIn("not valid UTF-8", str(ctx.exception))

        opts = analysis.make_analysis_opts()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            cfg = analysis.resolve_config(opts, prov, {"head_commit": "head"}, [{"base_commit": "base"}])
        self.assertIn("not valid UTF-8", err.getvalue())
        self.assertIn("built-in defaults", cfg["source"])

    def test_pr_pull_json_migrated_from_ado_pr_pull_settings_folder(self):
        with isolated_settings() as tmp:
            old_dir = tmp / "ado_pr_pull"
            old_dir.mkdir()
            (old_dir / ".pr_pull.json").write_text(json.dumps({"ado": {"steps": ["Migrated"]}}))
            cfg = AC.discover_config(None)
            self.assertTrue(AC.matches_step(cfg, "Migrated"))
            self.assertTrue((tmp / "pr_pull" / ".pr_pull.json").is_file())

    def test_resolve_config_reresolves_and_clears_cache_when_commit_changes(self):
        prov = self.StubProvider({
            "base1": json.dumps({"ado": {"steps": ["StepA"]}}).encode("utf-8"),
            "base2": json.dumps({"ado": {"steps": ["StepB"]}}).encode("utf-8"),
        })
        opts = analysis.make_analysis_opts()
        cfg1 = analysis.resolve_config(opts, prov, {"head_commit": "h1"}, [{"base_commit": "base1"}])
        self.assertTrue(AC.matches_step(cfg1, "StepA"))
        opts["cache"][101] = [{"raw": "a.c", "line": 1, "rule": "", "msg": "cached"}]

        # Same commits keep cache intact.
        analysis.resolve_config(opts, prov, {"head_commit": "h1"}, [{"base_commit": "base1"}])
        self.assertIn(101, opts["cache"])

        # Changed base commit with different config re-resolves and clears findings cache.
        cfg2 = analysis.resolve_config(opts, prov, {"head_commit": "h2"}, [{"base_commit": "base2"}])
        self.assertTrue(AC.matches_step(cfg2, "StepB"))
        self.assertEqual(opts["cache"], {})


class ExplicitParsersAndZipFilter(unittest.TestCase):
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

    def test_extract_zip_findings_files_filter_mismatched_parser_and_path_traversal(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("sub/a.sarif", json.dumps(mock_ado.SARIF))
            z.writestr("sub/bad.sarif", b"not json at all")
            z.writestr("sub/ignore.xml", mock_ado.CPPCHECK)
            z.writestr("../../escape.txt", b"a.c:1:1: warning: nope\n")

        rules = AC.parse_config_text(json.dumps({
            "ado": {"artifacts": [{"name": "art", "parser": "sarif", "files": r"\.sarif$"}]}
        }))["ado"]["artifacts"]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "analysis"
            found, skipped = analysis.extract_zip_findings(
                buf.getvalue(), 7, "../../../../../tmp/pwn", root, rules=rules)
            # Only sub/a.sarif parsed; sub/ignore.xml excluded by `files` (not in skipped);
            # sub/bad.sarif matched `files` but failed SARIF parser -> lands in skipped.
            self.assertEqual([f["rule"] for f in found], ["R-1"])
            self.assertEqual(len(skipped), 1)
            self.assertIn("sub/bad.sarif", skipped[0])
            # Nothing written outside `root`.
            self.assertFalse((Path(tmp) / "escape.txt").exists())
            self.assertTrue(all(p.resolve().is_relative_to(root.resolve()) for p in root.rglob("*") if p.is_file()))


class AdoIntegrationWithConfig(unittest.TestCase):
    def test_ado_analysis_uses_base_repo_config_warns_on_pr_change_and_overrides(self):
        mock = MockAdo().start()
        try:
            api, pr_id = make_api(mock)
            prov = AdoProvider(api)
            pr = prov.get_pr(pr_id)
            iterations = prov.list_iterations(pr_id)
            entries = prov.list_changes(pr_id, iterations[-1]["id"])

            base_cfg = json.dumps({
                "ado": {
                    "pipelines": ["^CI$"],
                    "steps": [],
                    "artifacts": [{"name": "StaticAnalysisResults", "parser": "cstat"}],
                }
            }).encode("utf-8")
            # PR tries to silence all analysis; it must be ignored in favour of base_cfg.
            pr_cfg = json.dumps({"ado": {"pipelines": [], "steps": [], "artifacts": []}}).encode("utf-8")

            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                with um.patch.dict(mock_ado.FILES, {
                    (mock_ado.SHA["base"], "/.pr_pull.json"): base_cfg,
                    (mock_ado.SHA["c2"], "/.pr_pull.json"): pr_cfg,
                }):
                    opts = analysis.make_analysis_opts()
                    err = io.StringIO()
                    with contextlib.redirect_stderr(err):
                        res = analysis.collect(prov, pr, pr_id, iterations, entries, opts, Path(tmp))
                    self.assertEqual(len(res["builds"]), 2)
                    self.assertEqual({f["tool"] for f in res["findings"]}, {"C-STAT"})
                    self.assertIn("this PR changes /.pr_pull.json", err.getvalue())

                    # --analysis-info prints the active config, base source and PR-change warning.
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        analysis.info(prov, pr, pr_id, iterations, opts)
                    out = buf.getvalue()
                    self.assertIn("Source: /.pr_pull.json in repo (base)", out)
                    self.assertIn("this PR changes /.pr_pull.json", out)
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

    def test_empty_artifacts_and_empty_pipelines_lists_disable_them(self):
        mock = MockAdo().start()
        try:
            api, pr_id = make_api(mock)
            prov = AdoProvider(api)
            pr = prov.get_pr(pr_id)
            iterations = prov.list_iterations(pr_id)
            entries = prov.list_changes(pr_id, iterations[-1]["id"])

            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                # artifacts: [] skips downloads, keeps timeline warning only.
                cfg_no_art = Path(tmp) / "no_art.json"
                cfg_no_art.write_text(json.dumps({"ado": {"artifacts": []}}))
                res = analysis.collect(prov, pr, pr_id, iterations, entries,
                                       analysis.make_analysis_opts(config_path=cfg_no_art), Path(tmp))
                self.assertEqual(len(res["builds"]), 2)
                self.assertTrue(all("warning in" in f["src"] for f in res["findings"]))
                self.assertGreater(len(res["findings"]), 0)

                # pipelines: [] disables all builds.
                cfg_no_pipe = Path(tmp) / "no_pipe.json"
                cfg_no_pipe.write_text(json.dumps({"ado": {"pipelines": []}}))
                res2 = analysis.collect(prov, pr, pr_id, iterations, entries,
                                        analysis.make_analysis_opts(config_path=cfg_no_pipe), Path(tmp))
                self.assertEqual(res2["builds"], [])
                self.assertEqual(res2["findings"], [])
        finally:
            mock.stop()

    def test_bad_repo_config_falls_back_softly_and_pull_finishes(self):
        mock = MockAdo().start()
        try:
            api, pr_id = make_api(mock)
            prov = AdoProvider(api)

            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "pr"
                with um.patch.dict(mock_ado.FILES, {(mock_ado.SHA["base"], "/.pr_pull.json"): b"{bad"}):
                    err = io.StringIO()
                    with contextlib.redirect_stderr(err):
                        bundle = pull.pull(prov, pr_id, out, False, analysis.make_analysis_opts())
                    self.assertIn("invalid JSON", err.getvalue())
                    self.assertIn("Falling back to built-in analysis defaults", err.getvalue())
                    # Pull still wrote reports and ran default analysis.
                    self.assertTrue((out / "summary.md").exists())
                    self.assertTrue((out / "pr.json").exists())
                    self.assertIsNotNone(bundle["analysis"])
                    self.assertGreater(len(bundle["analysis"]["findings"]), 0)
        finally:
            mock.stop()


class CliWiring(unittest.TestCase):
    def test_bad_explicit_analysis_config_fails_early_via_cli(self):
        mock = MockAdo().start()
        try:
            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                bad = Path(tmp) / "bad.json"
                bad.write_text("{not valid json")
                os.environ["ADO_PAT"] = mock_ado.TOKEN
                try:
                    err = io.StringIO()
                    with um.patch.object(sys, "argv", [
                        "pr_pull.py", mock.pr_url, "--no-update-check", "--analysis-config", str(bad)
                    ]), contextlib.redirect_stderr(err):
                        with self.assertRaises(SystemExit) as ctx:
                            cli.main()
                    self.assertEqual(ctx.exception.code, 2)
                    self.assertIn("invalid JSON", err.getvalue())
                finally:
                    os.environ.pop("ADO_PAT", None)
        finally:
            mock.stop()

    def test_cli_analysis_info_works_even_with_no_analysis_and_default_artifact_none(self):
        mock = MockAdo().start()
        try:
            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                cfg_file = Path(tmp) / "cfg.json"
                cfg_file.write_text(json.dumps({
                    "ado": {"artifacts": [{"name": "StaticAnalysisResults", "parser": "sarif"}]}
                }))
                os.environ["ADO_PAT"] = mock_ado.TOKEN
                try:
                    out = io.StringIO()
                    with um.patch.object(sys, "argv", [
                        "pr_pull.py", mock.pr_url, "--no-update-check",
                        "--no-analysis", "--analysis-info", "--analysis-config", str(cfg_file)
                    ]), contextlib.redirect_stdout(out):
                        cli.main()
                    text = out.getvalue()
                    # --analysis-artifact defaulted to None, so cfg_file's parser: sarif was NOT overridden.
                    self.assertIn("StaticAnalysisResults [Container] -> parser: sarif", text)
                    self.assertNotIn("overridden by --analysis-artifact", text)
                finally:
                    os.environ.pop("ADO_PAT", None)
        finally:
            mock.stop()


class LocalAnalysisConfig(unittest.TestCase):
    def test_valid_local_section_and_defaults(self):
        raw = json.dumps({
            "github": {"workflows": ["CI"]},
            "local": {
                "python": {
                    "ruff": {"enabled": True, "select": ["E", "F", "B"], "ignore": ["E501"], "line_length": 100, "use_repo_config": False},
                    "type_checker": {"enabled": True, "tool": "mypy"},
                },
                "markdown": {
                    "enabled": True,
                    "builtin": True,
                    "external": "none",
                    "ignore_files": ["CHANGELOG.md"],
                    "rules": {"MD-H1": False, "MD-LINK": True},
                },
            },
        })
        sections = AC.parse_config_text(raw, source="cfg.json")
        self.assertEqual(set(sections), {"github"})
        local = AC.parse_local_config_text(raw, source="cfg.json")
        self.assertEqual(local["python"]["ruff"]["line_length"], 100)
        self.assertEqual(local["python"]["ruff"]["select"], ["E", "F", "B"])
        self.assertFalse(local["python"]["ruff"]["use_repo_config"])
        self.assertEqual(local["python"]["type_checker"]["tool"], "mypy")
        self.assertEqual(local["markdown"]["external"], "none")
        self.assertFalse(local["markdown"]["rules"]["MD-H1"])
        self.assertTrue(local["markdown"]["rules"]["MD-UNCLOSED"])  # unspecified rule keeps default
        self.assertIn("S101", AC.default_local_config()["python"]["ruff"]["ignore"])

    def test_invalid_local_section_errors(self):
        bad_cases = [
            ({"local": "bad"}, "local must be a JSON object"),
            ({"local": {"unknown": {}}}, "unknown field"),
            ({"local": {"python": {"ruff": {"line_length": 0}}}}, "positive integer"),
            ({"local": {"python": {"type_checker": {"tool": "pylint"}}}}, "must be one of"),
            ({"local": {"markdown": {"external": "remark"}}}, "must be one of"),
            ({"local": {"markdown": {"rules": {"MD-NOPE": True}}}}, "unknown rule"),
        ]
        for payload, needle in bad_cases:
            with self.assertRaises(AC.AnalysisConfigError) as ctx:
                AC.parse_config_text(json.dumps(payload), source="bad.json")
            self.assertIn(needle, str(ctx.exception))

        # Unknown top-level section lists local as allowed.
        with self.assertRaises(AC.AnalysisConfigError) as ctx:
            AC.parse_config_text(json.dumps({"bogus": {}}), source="bad.json")
        self.assertIn("local", str(ctx.exception))

    def test_discover_local_config_base_commit_precedence(self):
        class FakeProv:
            def __init__(self, files):
                self.files = files

            def read_file(self, path, commit):
                return self.files.get((commit, path))

        base_cfg = json.dumps({"local": {"python": {"ruff": {"line_length": 120}}}}).encode()
        head_cfg = json.dumps({"local": {"python": {"ruff": {"line_length": 40}}}}).encode()
        prov = FakeProv({("base", "/.pr_pull.json"): base_cfg, ("head", "/.pr_pull.json"): head_cfg})
        with isolated_settings():
            cfg = AC.discover_local_config(prov, "base", head_commit="head")
        self.assertEqual(cfg["python"]["ruff"]["line_length"], 120)
        self.assertIn("base", cfg["source"])


if __name__ == "__main__":
    unittest.main()
