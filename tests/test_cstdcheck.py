"""Tests for the built-in cstdcheck C coding standards integration."""
import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock as um

from pr_pull import analysis_config, cli, cstdcheck, pull as pull_mod, server
from pr_pull.providers.base import iteration as make_iter, pull_request

from .mock_github import MockGitHub, SHA
from .support import isolated_settings
from .test_github import make_github_provider


class YamlAndConfig(unittest.TestCase):
    def test_default_yaml_round_trips_without_pyyaml(self):
        yml = cstdcheck.format_default_config()
        cfg = cstdcheck.parse_config_text(yml, source="default.yml")
        self.assertEqual(cfg.exclude, [])
        for rid, (sev, opts) in cstdcheck.DEFAULTS.items():
            self.assertTrue(cfg.on(rid), rid)
            self.assertEqual(cfg.sev(rid), sev, rid)
            for k, v in opts.items():
                self.assertEqual(cfg.opt(rid, k), v, f"{rid}.{k}")

    def test_custom_yaml_features_and_validation(self):
        yml = """\
# comment line
exclude:
  - 'third_party/*'
  - "*_gen.c"
rules:
  tabs: false
  line-length:
    severity: error
    max: 100
  brace-style:
    style: kr
  magic-number:
    allowed: [0, 1, 2, 16]
  file-header-tags:
    tags: ['@file', '@brief'] # inline comment
"""
        cfg = cstdcheck.parse_config_text(yml, source="custom.yml")
        self.assertEqual(cfg.exclude, ["third_party/*", "*_gen.c"])
        self.assertFalse(cfg.on("tabs"))
        self.assertEqual(cfg.sev("line-length"), "error")
        self.assertEqual(cfg.opt("line-length", "max"), 100)
        self.assertEqual(cfg.opt("brace-style", "style"), "kr")
        self.assertEqual(cfg.opt("magic-number", "allowed"), [0, 1, 2, 16])
        self.assertEqual(cfg.opt("file-header-tags", "tags"), ["@file", "@brief"])

        for bad in (
            "rules:\n  unknown-rule: false\n",
            "rules:\n  brace-style:\n    style: bogus\n",
            "rules:\n  tabs:\n    severity: fatal\n",
            "rules:\n\ttabs: false\n",
        ):
            with self.assertRaises(cstdcheck.ConfigError):
                cstdcheck.parse_config_text(bad, source="bad.yml")

    def test_pr_pull_json_accepts_and_validates_cstdcheck_section(self):
        valid = json.dumps({
            "github": {"workflows": ["CI"]},
            "cstdcheck": {
                "exclude": ["gen/*"],
                "rules": {"tabs": False, "line-length": {"max": 100}},
            },
        })
        sections = analysis_config.parse_config_text(valid, source="test.json")
        self.assertIn("github", sections)

        invalid = json.dumps({"cstdcheck": {"rules": {"no-such-rule": False}}})
        with self.assertRaises(analysis_config.AnalysisConfigError):
            analysis_config.parse_config_text(invalid, source="bad.json")

        # Unknown top-level section error mentions cstdcheck alongside providers.
        with self.assertRaises(analysis_config.AnalysisConfigError) as ctx:
            analysis_config.parse_config_text(json.dumps({"bogus": {}}), source="bad.json")
        self.assertIn("cstdcheck", str(ctx.exception))


class RuleEngineAndDiffStatus(unittest.TestCase):
    def test_rules_waivers_exclusions_and_new_vs_unchanged_status(self):
        old_c = (
            "int LegacyBad(int x)\n"
            "{\n"
            "    if (x == 1) return 42;\n"
            "    return 0;\n"
            "}\n"
        )
        new_c = (
            "int LegacyBad(int x)\n"
            "{\n"
            "    if (x == 1) return 42;\n"
            "    goto done; /* cstd-allow: goto-use, cleanup */\n"
            "    x = 0;\n"
            "    goto again;\n"
            "done:\n"
            "    return 0;\n"
            "}\n"
        )
        history = {
            "/src/app.c": [(0, old_c.encode()), (1, new_c.encode())],
            "/third_party/lib.c": [(1, b"\tint x = 99;\n")],
        }
        iters = [make_iter(id=1, commit="1" * 40)]
        cfg = cstdcheck.Config({"exclude": ["third_party/*"]})
        findings = cstdcheck.run_on_history(history, iters, cfg)

        # Excluded third_party file produces no findings.
        self.assertFalse(any("third_party" in f["path"] for f in findings))

        # Waived goto on line 4 is suppressed; unwaived goto on line 6 is flagged as 'new'.
        gotos = [f for f in findings if f["rule"] == "goto-use"]
        self.assertEqual([(g["line"], g["status"]) for g in gotos], [(6, "new")])

        # Pre-existing missing-braces on untouched line 3 is marked 'unchanged'.
        braces = [f for f in findings if f["rule"] == "missing-braces" and f["line"] == 3]
        self.assertEqual(len(braces), 1)
        self.assertEqual(braces[0]["status"], "unchanged")
        self.assertEqual(braces[0]["tool"], "cstdcheck")

    def test_oversized_c_file_is_skipped_with_warning(self):
        big_c = "int x;\n" * 100
        small_c = "int y;\n"
        history = {
            "/src/generated.c": [(1, big_c.encode())],
            "/src/small.c": [(1, small_c.encode())],
        }
        iters = [make_iter(id=1, commit="1" * 40)]
        cfg = cstdcheck.Config()
        warnings = []
        with um.patch.object(cstdcheck, "MAX_FILE_BYTES", 100):
            findings = cstdcheck.run_on_history(history, iters, cfg, warnings=warnings)
        self.assertFalse(any(f["path"] == "/src/generated.c" for f in findings))
        self.assertTrue(any(f["path"] == "/src/small.c" for f in findings))
        self.assertTrue(any("/src/generated.c" in w and "exceeds" in w for w in warnings))


class MatchingHeaderFetch(unittest.TestCase):
    def test_fetches_matching_and_included_headers_for_non_static_function(self):
        c_code = (
            '#include "mod.h"\n'
            '#include "extra_api.h"\n'
            "\n"
            "int Mod_Exported(void)\n"
            "{\n"
            "    return 0;\n"
            "}\n"
            "\n"
            "int Extra_Exported(void)\n"
            "{\n"
            "    return 0;\n"
            "}\n"
            "\n"
            "int Mod_ForgotStatic(void)\n"
            "{\n"
            "    return 0;\n"
            "}\n"
        )
        mod_h = "int Mod_Exported(void);\n"
        extra_h = "int Extra_Exported(void);\n"

        class FakeProv:
            def __init__(self):
                self.reads = []
                self.files = {
                    ("/src/mod.h", "c" * 40): mod_h.encode(),
                    ("/include/extra_api.h", "c" * 40): extra_h.encode(),
                }

            def read_file(self, path, commit):
                self.reads.append((path, commit))
                return self.files.get((path, commit))

            @contextlib.contextmanager
            def soft_auth(self):
                yield

        prov = FakeProv()
        history = {"/src/mod.c": [(1, c_code.encode())]}
        iters = [make_iter(id=1, commit="c" * 40)]
        cfg = cstdcheck.Config({
            "rules": {rid: (rid == "non-static-function") for rid in cstdcheck.DEFAULTS}
        })
        findings = cstdcheck.run_on_history(history, iters, cfg, provider=prov, head_commit="c" * 40)

        self.assertEqual([f["rule"] for f in findings], ["non-static-function"])
        self.assertIn("Mod_ForgotStatic", findings[0]["msg"])
        self.assertIn(("/src/mod.h", "c" * 40), prov.reads)
        self.assertIn(("/include/extra_api.h", "c" * 40), prov.reads)


class DiscoveryAndServeTrigger(unittest.TestCase):
    def test_opt_in_by_default_and_auto_runs_with_base_yaml_or_pr_pull_json(self):
        mock = MockGitHub().start()
        try:
            prov, pr_num = make_github_provider(mock)
            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                # 1. No config and no --cstdcheck -> available, but does NOT run.
                b1 = pull_mod.pull(prov, pr_num, Path(tmp) / "p1", True, None)
                self.assertTrue(b1["cstdcheck"]["available"])
                self.assertFalse(b1["cstdcheck"]["ran"])
                self.assertEqual(b1["cstdcheck"]["findings"], [])

                # 2. Opt-in via /.cstdcheck.yml on base commit; PR head attempt to disable is ignored.
                base_yml = b"rules:\n  file-header: true\n"
                head_yml = b"rules:\n  file-header: false\n"
                err = io.StringIO()
                with um.patch.dict(mock.files, {
                    (SHA["base"], ".cstdcheck.yml"): base_yml,
                    (SHA["c2"], ".cstdcheck.yml"): head_yml,
                }), contextlib.redirect_stderr(err):
                    b2 = pull_mod.pull(prov, pr_num, Path(tmp) / "p2", True, None)
                self.assertTrue(b2["cstdcheck"]["ran"])
                self.assertIn("/.cstdcheck.yml in repo (base)", b2["cstdcheck"]["source"])
                self.assertTrue(any(f["rule"] == "file-header" for f in b2["cstdcheck"]["findings"]))
                self.assertIn("ignoring the PR version", err.getvalue())

                # 3. Opt-in via "cstdcheck" section in /.pr_pull.json on base commit.
                base_json = json.dumps({"cstdcheck": {"rules": {"file-header": True}}}).encode()
                with um.patch.dict(mock.files, {(SHA["base"], ".pr_pull.json"): base_json}):
                    b3 = pull_mod.pull(prov, pr_num, Path(tmp) / "p3", True, None)
                self.assertTrue(b3["cstdcheck"]["ran"])
                self.assertIn("/.pr_pull.json in repo (base)", b3["cstdcheck"]["source"])
                self.assertTrue(any(f["tool"] == "cstdcheck" for f in b3["cstdcheck"]["findings"]))
        finally:
            mock.stop()

    def test_serve_ui_trigger_runs_cstdcheck_and_is_idempotent(self):
        mock = MockGitHub().start()
        httpd = None
        try:
            prov, pr_num = make_github_provider(mock)
            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                bundle = pull_mod.pull(prov, pr_num, out, True, None)
                prov.set_web_mode()
                state = server.State(prov, pr_num, out, bundle, analysis=None)
                httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(state))
                port = httpd.server_address[1]
                threading.Thread(target=httpd.serve_forever, daemon=True).start()

                def req(path, method="POST", headers=None):
                    r = urllib.request.Request(
                        f"http://127.0.0.1:{port}{path}", method=method,
                        data=b"{}" if method == "POST" else None,
                        headers={"Host": f"127.0.0.1:{port}", **(headers or {})},
                    )
                    try:
                        with urllib.request.urlopen(r) as resp:
                            return resp.status, resp.read()
                    except urllib.error.HTTPError as e:
                        return e.code, e.read()

                # Initial state: available=True, ran=False, no cstdcheck findings yet.
                initial = state.data()
                self.assertTrue(initial["live"]["cstdcheck"]["available"])
                self.assertFalse(initial["live"]["cstdcheck"]["ran"])

                # Missing X-Token is rejected.
                code, _ = req("/api/cstdcheck")
                self.assertEqual(code, 403)

                # Trigger from UI via POST /api/cstdcheck.
                code, body = req("/api/cstdcheck", headers={"X-Token": state.token})
                self.assertEqual(code, 200, body)
                data = json.loads(body)
                self.assertTrue(data["live"]["cstdcheck"]["ran"])
                self.assertEqual(data["live"]["cstdcheck"]["source"], "built-in defaults")
                cstd_findings = [f for f in data["analysis"]["findings"] if f["tool"] == "cstdcheck"]
                self.assertGreater(len(cstd_findings), 0)
                self.assertIn("[file-header]", (out / "summary.md").read_text(encoding="utf-8"))

                # Re-running does not duplicate findings.
                code2, body2 = req("/api/cstdcheck", headers={"X-Token": state.token})
                self.assertEqual(code2, 200)
                data2 = json.loads(body2)
                cstd_findings2 = [f for f in data2["analysis"]["findings"] if f["tool"] == "cstdcheck"]
                self.assertEqual(len(cstd_findings2), len(cstd_findings))

                # Unexpected checker exception returns a clean 400 error rather than crashing.
                with um.patch.object(cstdcheck, "check_source", side_effect=RuntimeError("boom")):
                    code3, body3 = req("/api/cstdcheck", headers={"X-Token": state.token})
                self.assertEqual(code3, 400)
                self.assertIn("cstdcheck skipped", json.loads(body3)["error"])
        finally:
            if httpd is not None:
                httpd.shutdown()
                httpd.server_close()
            mock.stop()

    def test_repo_opt_out_sets_disabled_and_checker_exception_never_aborts_pull(self):
        mock = MockGitHub().start()
        try:
            prov, pr_num = make_github_provider(mock)
            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                # 1. Repo disables cstdcheck via /.pr_pull.json -> live.cstdcheck.disabled is set.
                out1 = Path(tmp) / "p1"
                opt_out = json.dumps({"cstdcheck": False}).encode()
                with um.patch.dict(mock.files, {(SHA["base"], ".pr_pull.json"): opt_out}):
                    b1 = pull_mod.pull(prov, pr_num, out1, True, None, cstdcheck_opts={"enabled": True})
                self.assertFalse(b1["cstdcheck"]["ran"])
                self.assertIn("/.pr_pull.json", b1["cstdcheck"]["disabled"])
                st = server.State(prov, pr_num, out1, b1, analysis=None)
                self.assertIn("/.pr_pull.json", st.data()["live"]["cstdcheck"]["disabled"])

                # 2. Checker exception during pull does NOT abort report generation.
                out2 = Path(tmp) / "p2"
                err = io.StringIO()
                with um.patch.object(cstdcheck, "check_source", side_effect=RuntimeError("parser boom")), \
                        contextlib.redirect_stderr(err):
                    b2 = pull_mod.pull(prov, pr_num, out2, True, None, cstdcheck_opts={"enabled": True})
                self.assertFalse(b2["cstdcheck"]["ran"])
                self.assertIn("cstdcheck skipped", err.getvalue())
                self.assertTrue((out2 / "summary.md").exists())
                self.assertTrue((out2 / "pr.json").exists())
        finally:
            mock.stop()


class CliFlags(unittest.TestCase):
    def test_print_cstdcheck_config_outputs_valid_yaml(self):
        buf = io.StringIO()
        with um.patch.object(sys, "argv", ["pr_pull", "--print-cstdcheck-config"]), \
                contextlib.redirect_stdout(buf):
            cli.main()
        cfg = cstdcheck.parse_config_text(buf.getvalue(), source="stdout")
        self.assertEqual(cfg.opt("indent", "width"), 4)

    def test_bad_cstdcheck_config_exits_early(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.yml"
            bad.write_text("rules:\n  not-a-rule: false\n", encoding="utf-8")
            with um.patch.object(sys, "argv", ["pr_pull", "https://github.com/acme/widget/pull/5",
                                              "--cstdcheck-config", str(bad)]), \
                    um.patch.object(cli, "open_provider", return_value=(um.Mock(), 5)), \
                    um.patch.object(cli.update, "notice", return_value=None), \
                    contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    cli.main()
                self.assertEqual(ctx.exception.code, 2)

    def test_cli_cstdcheck_implies_versions_without_explicit_flag(self):
        mock = MockGitHub().start()
        try:
            prov, pr_num = make_github_provider(mock)
            with isolated_settings(), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "out"
                with um.patch.object(sys, "argv", [
                    "pr_pull", mock.pr_url, "--cstdcheck", "--no-analysis", "--no-update-check", "-o", str(out)
                ]), um.patch.object(cli, "open_provider", return_value=(prov, pr_num)), \
                        contextlib.redirect_stdout(io.StringIO()), \
                        contextlib.redirect_stderr(io.StringIO()):
                    cli.main()
                summary = (out / "summary.md").read_text(encoding="utf-8")
                self.assertIn("[file-header]", summary)
                self.assertTrue((out / "versions" / "base" / "a.c").exists())
        finally:
            mock.stop()


if __name__ == "__main__":
    unittest.main()
