import json
import time
import unittest

from pr_pull import insight as I


def hist(**versions):
    """hist(a=[(0, b'..'), (1, b'..')]) -> history keyed by '/a'."""
    return {"/" + k: v for k, v in versions.items()}


class Lines(unittest.TestCase):
    def test_added_lines_ignore_whitespace(self):
        self.assertEqual(I.added_lines("a\nb\n", "a\n  b  \nc\n"), {3})

    def test_trailing_newline_is_not_a_line(self):
        self.assertEqual(I._lines("a\nb\n"), ["a", "b"])


class Churn(unittest.TestCase):
    def test_counts_and_whitespace_only(self):
        h = hist(a=[(0, b"x\ny\n"), (1, b"x\ny\nz\n"), (2, b"x\n  y\nz\n")])
        c = I.churn(h, [{"id": 1}, {"id": 2}])["/a"]
        self.assertEqual((c["iters"][0]["add"], c["iters"][0]["del"]), (1, 0))
        self.assertEqual((c["iters"][1]["add"], c["iters"][1]["del"]), (0, 0))
        self.assertGreater(c["iters"][1]["ws"], 0)
        self.assertEqual((c["add"], c["del"]), (1, 0))


class Complexity(unittest.TestCase):
    C = "int f(int a)\n{\n if (a && a > 1) { for (;;) { a++; } }\n return a;\n}\n"

    def test_c_function(self):
        f = I._c_functions(self.C)
        self.assertEqual(f[0][0], "f")
        self.assertGreaterEqual(f[0][4], 4)

    def test_python_function(self):
        f = I._py_functions("def g(x):\n    if x and x > 1:\n        return 1\n    return 0\n")
        self.assertEqual((f[0][0], f[0][4]), ("g", 3))

    def test_long_macro_lines_do_not_hang(self):
        """Regression: a nested-quantifier regex once ran for minutes on real firmware headers."""
        src = ("#define M " + "A B C D E F G H I J K L M N O P " * 40 + "\n" + self.C) * 100
        start = time.time()
        found = I._c_functions(src)
        self.assertLess(time.time() - start, 5)
        self.assertEqual(len(found), 100)

    def test_broken_input_does_not_raise(self):
        self.assertEqual(I._py_functions("def (:"), [])
        I._c_functions("}}}{{{ ((( ")


class LocalChecks(unittest.TestCase):
    def rules(self, path, new):
        found = I.local_findings({path: [(0, b""), (1, new.encode())]}, [{"id": 1}])
        return {f["rule"] for f in found}

    def test_c_checks(self):
        self.assertEqual(self.rules("/a.c", "\tstrcpy(a, b); // TODO later   \n"),
                         {"LOCAL-TAB", "LOCAL-BANNED-FUNC", "LOCAL-TODO", "LOCAL-TRAILING-WS"})

    def test_only_added_lines_are_checked(self):
        h = {"/a.c": [(0, b"strcpy(a,b);\n"), (1, b"strcpy(a,b);\nint ok;\n")]}
        self.assertEqual(I.local_findings(h, [{"id": 1}]), [])

    def test_commented_code_is_ignored(self):
        self.assertNotIn("LOCAL-BANNED-FUNC", self.rules("/a.c", "// strcpy(a,b);\n"))

    def test_python_checks(self):
        self.assertIn("LOCAL-PY-BARE-EXCEPT", self.rules("/a.py", "try:\n    pass\nexcept:\n    pass\n"))
        self.assertIn("LOCAL-PY-SYNTAX", self.rules("/a.py", "def (:\n"))

    def test_findings_are_flagged_local_and_new(self):
        f = I.local_findings({"/a.c": [(0, b""), (1, b"\tx;\n")]}, [{"id": 1}])[0]
        self.assertTrue(f["local"])
        self.assertEqual((f["status"], f["path"], f["iter"]), ("new", "/a.c", 1))


class GitHistory(unittest.TestCase):
    class FakeApi:
        root = "http://ado.example.test/tfs/C/P/_apis"
        base = root + "/git/repositories/R"

        def raw(self, endpoint, /, **params):
            if params["searchCriteria.itemPath"] == "/new.c":
                return None  # 404: the file is new in the PR
            return json.dumps({"value": [{"commitId": "a" * 40, "comment": "msg\nmore",
                                          "author": {"name": "X", "date": "2026-11-01T00:00:00Z"}}]}).encode()

    def test_missing_file_does_not_abort_the_rest(self):
        g = I.git_history(self.FakeApi(), ["/old.c", "/new.c", "/z.c"], "main")
        self.assertEqual({k: v["commits"] for k, v in g["files"].items()},
                         {"/new.c": 0, "/old.c": 1, "/z.c": 1})
        self.assertEqual(g["files"]["/old.c"]["log"][0]["m"], "msg")
        self.assertEqual(g["web"], "http://ado.example.test/tfs/C/P/_git/R")


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(I._find_tool("flawfinder"), "flawfinder not installed")
class Flawfinder(unittest.TestCase):
    OLD = b"int f(char *a) {\n    return 0;\n}\n"
    NEW = b"#include <string.h>\nint f(char *a) {\n    char b[8];\n    strcpy(b, a);\n    return 0;\n}\n"

    def test_new_risky_call_is_reported_as_new(self):
        out = I.flawfinder_findings({"/src/a.c": [(0, self.OLD), (1, self.NEW)]}, 1)
        hit = [f for f in out if f["line"] == 4]
        self.assertEqual(len(hit), 1)
        self.assertEqual((hit[0]["path"], hit[0]["tool"], hit[0]["status"], hit[0]["sev"]), ("/src/a.c", "flawfinder", "new", "error"))

    def test_python_files_are_ignored(self):
        self.assertEqual(I.flawfinder_findings({"/a.py": [(0, b"x = 1\n")]}, 0), [])


@unittest.skipUnless(I._find_tool("lizard"), "lizard not installed")
class Lizard(unittest.TestCase):
    def test_complex_function_is_flagged_and_marked_new_when_touched(self):
        body = "".join(f"    if (a == {i}) {{ return {i}; }}\n" for i in range(20))
        old = f"int f(int a) {{\n{body}    return 0;\n}}\n".encode()
        new = old.replace(b"return 0;\n}", b"a++;\n    return 0;\n}")
        out = I.lizard_findings({"/src/a.c": [(0, old), (1, new)]}, 1)
        self.assertEqual([(f["rule"], f["status"], f["path"], f["line"]) for f in out], [("lizard-ccn", "new", "/src/a.c", 1)])

    def test_simple_function_is_quiet(self):
        self.assertEqual(I.lizard_findings({"/a.c": [(0, b"int f(void) { return 1; }\n")]}, 0), [])

    def test_python_complexity_is_checked(self):
        src = "def f(a):\n" + "".join(f"    if a == {i}:\n        return {i}\n" for i in range(16)) + "    return 0\n"
        out = I.lizard_findings({"/a.py": [(0, src.encode())]}, 0)
        self.assertEqual([f["rule"] for f in out], ["lizard-ccn"])


class MissingTools(unittest.TestCase):
    def test_absent_tool_is_skipped_quietly(self):
        import unittest.mock as m
        with m.patch.object(I, "_find_tool", return_value=None):
            self.assertEqual(I.flawfinder_findings({"/a.c": [(0, b"x")]}, 0), [])
            self.assertEqual(I.lizard_findings({"/a.c": [(0, b"x")]}, 0), [])
            self.assertEqual(I.ruff_findings({"/a.py": [(0, b"x = 1\n")]}, 0), [])
            self.assertEqual(I.type_checker_findings({"/a.py": [(0, b"x = 1\n")]}, 0), [])
            self.assertEqual(I.markdown_external_findings({"/a.md": [(0, b"# Hi\n")]}, 0), [])


class PythonQualityChecks(unittest.TestCase):
    def test_ruff_check_json_and_format_diff_mapping(self):
        import json
        import subprocess
        import unittest.mock as m

        old = b"def f():\n    return 1\n"
        new = b"def f(a=[]):\n    eval('1')\n    return a\n"
        history = {"/src/app.py": [(0, old), (1, new)]}

        def fake_run(cmd, label, **kw):
            staged_file = cmd[-1]
            if label == "ruff check":
                self.assertIn("--no-fix", cmd)
                payload = [
                    {
                        "filename": staged_file,
                        "code": "B006",
                        "message": "Do not use mutable data structures for argument defaults",
                        "location": {"row": 1, "column": 9},
                        "fix": {"message": "Replace with None; initialize within function"},
                    },
                    {
                        "filename": staged_file,
                        "code": "S307",
                        "message": "Use of possibly insecure function - consider using `ast.literal_eval`",
                        "location": {"row": 2, "column": 5},
                    },
                    {
                        "filename": staged_file,
                        "code": "E501",
                        "message": "Line too long",
                        "location": {"row": 3, "column": 1},
                    },
                ]
                return subprocess.CompletedProcess(cmd, 1, json.dumps(payload), "")
            if label == "ruff format":
                diff = f"--- {staged_file}\n+++ {staged_file}\n@@ -1,2 +1,2 @@\n-def f(a=[]):\n+def f(a=None):\n"
                return subprocess.CompletedProcess(cmd, 1, diff, "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with m.patch.object(I, "_find_tool", return_value=["ruff"]), \
                m.patch.object(I, "_run_tool", side_effect=fake_run):
            findings = I.ruff_findings(history, 1)

        by_rule = {f["rule"]: f for f in findings}
        self.assertEqual(set(by_rule), {"B006", "S307", "E501", "RUFF-FORMAT"})
        self.assertEqual((by_rule["B006"]["sev"], by_rule["B006"]["category"], by_rule["B006"]["status"]),
                         ("warning", "bug", "new"))
        self.assertIn("Replace with None", by_rule["B006"]["suggestion"])
        self.assertEqual((by_rule["S307"]["sev"], by_rule["S307"]["category"], by_rule["S307"]["tool"]),
                         ("error", "security", "ruff"))
        self.assertEqual((by_rule["E501"]["sev"], by_rule["E501"]["category"]), ("note", "style"))
        self.assertEqual((by_rule["RUFF-FORMAT"]["tool"], by_rule["RUFF-FORMAT"]["sev"]),
                         ("ruff-format", "note"))

    def test_ruff_uses_exact_pyproject_filename_and_warns_on_exit_2(self):
        import contextlib
        import io
        import subprocess
        import unittest.mock as m
        from pathlib import Path

        seen = []

        def fake_run(cmd, label, **kw):
            seen.append((label, cmd, kw.get("cwd")))
            return subprocess.CompletedProcess(cmd, 2, "", "ruff config error")

        err = io.StringIO()
        with m.patch.object(I, "_find_tool", return_value=["ruff"]), \
                m.patch.object(I, "_run_tool", side_effect=fake_run), \
                contextlib.redirect_stderr(err):
            res = I.ruff_findings(
                {"/a.py": [(1, b"x = 1\n")]}, 1,
                repo_config=("pyproject.toml", "[tool.ruff]\nline-length = 100\n"),
            )
        self.assertEqual(res, [])
        cfg_idx = seen[0][1].index("--config") + 1
        cfg_path = Path(seen[0][1][cfg_idx])
        self.assertEqual(cfg_path.name, "pyproject.toml")
        self.assertEqual(cfg_path.parent.name, "_base_cfg")
        self.assertIn("ruff check failed (exit 2): ruff config error", err.getvalue())

    @unittest.skipUnless(I._find_tool("ruff"), "ruff not installed")
    def test_real_ruff_with_pyproject_repo_config_and_s101_default_ignore(self):
        history = {"/tests/test_sample.py": [(1, b"import os\ndef f(a=[]):\n    assert a == []\n")]}
        # With pyproject.toml repo config, ruff must parse [tool.ruff] cleanly and find F401/B006.
        with_repo = I.ruff_findings(
            history, 1,
            repo_config=("pyproject.toml", "[tool.ruff]\nline-length = 100\n[tool.ruff.lint]\nselect = ['F', 'B']\n"),
        )
        rules = {f["rule"] for f in with_repo}
        self.assertIn("F401", rules)
        self.assertIn("B006", rules)

        # With default config (ignore=['S101']), assert does NOT produce S101.
        default_res = I.ruff_findings(history, 1)
        self.assertNotIn("S101", {f["rule"] for f in default_res})

    def test_pyright_and_ty_run_in_staging_root_and_mypy_warns_on_exit_2(self):
        import contextlib
        import io
        import subprocess
        import unittest.mock as m
        from pathlib import Path

        cwds = []

        def fake_run(cmd, label, **kw):
            cwds.append((label, kw.get("cwd")))
            if label == "mypy":
                return subprocess.CompletedProcess(cmd, 2, "", "mypy: error: unrecognized arguments: --output=json")
            return subprocess.CompletedProcess(cmd, 0, "{}", "")

        history = {"/a.py": [(1, b"x = 1\n")]}
        for tool in ("pyright", "ty"):
            with m.patch.object(I, "_select_type_checker", return_value=(tool, [tool])), \
                    m.patch.object(I, "_run_tool", side_effect=fake_run):
                I.type_checker_findings(history, 1, {"enabled": True, "tool": tool})
        for label, cwd in cwds:
            self.assertIsNotNone(cwd, label)
            self.assertNotEqual(Path(cwd).resolve(), Path.cwd().resolve())

        err = io.StringIO()
        with m.patch.object(I, "_select_type_checker", return_value=("mypy", ["mypy"])), \
                m.patch.object(I, "_run_tool", side_effect=fake_run), \
                contextlib.redirect_stderr(err):
            res = I.type_checker_findings(history, 1, {"enabled": True, "tool": "mypy"})
        self.assertEqual(res, [])
        self.assertIn("mypy failed (exit 2): mypy: error: unrecognized arguments", err.getvalue())

    def test_mypy_json_parsing_and_plugin_config_rejection(self):
        import json
        import subprocess
        import unittest.mock as m

        pyproj_with_plugins = (
            "[project]\nname = 'demo'\n\n"
            "[tool.ruff]\nline-length = 100\n\n"
            "[tool.mypy]\nplugins = ['evil_plugin']\nstrict = true\n"
        )
        self.assertIn("line-length = 100", I.extract_toml_section(pyproj_with_plugins, "tool.ruff"))
        self.assertNotIn("evil_plugin", I.extract_toml_section(pyproj_with_plugins, "tool.ruff"))
        self.assertIsNone(I.safe_mypy_config(pyproj_with_plugins))

        pyproj_safe = "[tool.mypy]\nstrict = true\n"
        self.assertIn("strict = true", I.safe_mypy_config(pyproj_safe))

        history = {"/src/typed.py": [(1, b"x: int = 'bad'\n")]}

        def fake_run(cmd, label, **kw):
            if "--version" in cmd:
                return subprocess.CompletedProcess(cmd, 0, "mypy 1.12.0\n", "")
            self.assertIn("--ignore-missing-imports", cmd)
            self.assertIn("--follow-imports=silent", cmd)
            staged_file = cmd[-1]
            lines = "\n".join([
                json.dumps({"file": staged_file, "line": 1, "column": 10, "severity": "error",
                            "code": "assignment", "message": "Incompatible types in assignment"}),
                json.dumps({"file": staged_file, "line": 1, "column": 1, "severity": "note",
                            "code": "note", "message": "See docs"}),
            ])
            return subprocess.CompletedProcess(cmd, 1, lines, "")

        with m.patch.object(I, "_select_type_checker", return_value=("mypy", ["mypy"])), \
                m.patch.object(I, "_run_tool", side_effect=fake_run):
            findings = I.type_checker_findings(history, 1, mypy_config_text=I.safe_mypy_config(pyproj_safe))

        self.assertEqual([(f["tool"], f["sev"], f["category"], f["rule"]) for f in findings], [
            ("mypy", "warning", "typing", "assignment"),
            ("mypy", "note", "typing", "note"),
        ])

    def test_with_local_deduplicates_against_ci_findings(self):
        ci = {
            "builds": [{"id": 1}],
            "findings": [{"path": "/a.py", "line": 4, "rule": "B006", "tool": "CI-ruff", "sev": "warning", "msg": "ci"}],
        }
        local = [
            {"path": "/a.py", "line": 4, "rule": "b006", "tool": "ruff", "sev": "warning", "msg": "local dup"},
            {"path": "/a.py", "line": 8, "rule": "S307", "tool": "ruff", "sev": "error", "msg": "local unique"},
        ]
        merged = I.with_local(ci, local)
        self.assertEqual(len(merged["findings"]), 2)
        self.assertEqual(merged["findings"][0]["tool"], "CI-ruff")
        self.assertEqual(merged["findings"][1]["rule"], "S307")

    def test_failing_tool_is_isolated_in_own_findings(self):
        import unittest.mock as m
        history = {"/doc.md": [(1, b"# One\n# Two\n")]}
        iters = [{"id": 1}]
        with m.patch.object(I, "ruff_findings", side_effect=RuntimeError("boom")), \
                m.patch.object(I, "_find_tool", return_value=None):
            findings = I.own_findings(history, iters)
        self.assertTrue(any(f["rule"] == "MD-H1" for f in findings))


class MarkdownValidation(unittest.TestCase):
    def test_all_builtin_markdown_rules_and_exemptions(self):
        bad_md = (
            "# Title\n"
            "### Skipped H2\n"
            "Line with trailing spaces   \n"
            "Hard break line  \n"
            "```\n"
            "# Not a heading inside fence\n"
            "[not a link](missing_inside_code.md)\n"
            "```\n"
            "# Second H1\n"
            "See [good](exists.md) and [broken](nope.md) and [escape](../../etc/passwd) and `inline [x](fake.md)`.\n"
            "```python\n"
            "x = 1"  # unclosed fence AND missing final newline
        )
        history = {
            "/docs/guide.md": [(1, bad_md.encode())],
            "/docs/exists.md": [(1, b"# Existing\n")],
            "/CHANGELOG.md": [(1, b"# v2\n\n# v1\n")],
        }
        findings = I.markdown_builtin_findings(history, 1)
        rules_on_guide = [f["rule"] for f in findings if f["path"] == "/docs/guide.md"]

        self.assertIn("MD-HLEVEL", rules_on_guide)
        self.assertIn("MD-H1", rules_on_guide)
        self.assertIn("MD-FENCE", rules_on_guide)
        self.assertIn("MD-UNCLOSED", rules_on_guide)
        self.assertIn("MD-WS", rules_on_guide)

        # Exactly 2 MD-LINK findings: broken nope.md and escaping ../../etc/passwd
        # (exists.md, code-fenced link, and inline-code link are NOT flagged).
        link_msgs = [f["msg"] for f in findings if f["path"] == "/docs/guide.md" and f["rule"] == "MD-LINK"]
        self.assertEqual(len(link_msgs), 2)
        self.assertTrue(any("nope.md" in m for m in link_msgs))
        self.assertTrue(any("escapes" in m for m in link_msgs))

        # 2-space hard break on line 4 is NOT flagged as MD-WS; line 3 (3 spaces) IS flagged.
        ws_lines = [f["line"] for f in findings if f["path"] == "/docs/guide.md" and f["rule"] == "MD-WS"]
        self.assertIn(3, ws_lines)
        self.assertNotIn(4, ws_lines)

        # CHANGELOG.md is ignored by default ignore_files.
        self.assertFalse(any(f["path"] == "/CHANGELOG.md" for f in findings))

    def test_unclosed_frontmatter_rule(self):
        history = {"/docs/post.md": [(1, b"---\ntitle: Unclosed\nbody: text\n")]}
        findings = I.markdown_builtin_findings(history, 1)
        self.assertEqual([f["rule"] for f in findings], ["MD-FRONTMATTER"])
        self.assertEqual(findings[0]["sev"], "warning")
        self.assertEqual(findings[0]["category"], "bug")

    def test_markdown_links_skip_indented_code_html_comments_and_directory_links(self):
        md = (
            "# Guide\n"
            "\n"
            "    [indented code](nope.md)\n"
            "\n"
            "<!-- [single line html comment](gone.md) -->\n"
            "<!--\n"
            "[multi line html comment](gone2.md)\n"
            "-->\n"
            "See [docs dir](docs/) and [bad escape](../../etc/).\n"
        )
        history = {"/docs/guide.md": [(1, md.encode())]}
        findings = I.markdown_builtin_findings(history, 1)
        links = [f["msg"] for f in findings if f["rule"] == "MD-LINK"]
        self.assertEqual(len(links), 1)
        self.assertIn("escapes", links[0])

    def test_external_markdown_linter_parsing(self):
        import subprocess
        import unittest.mock as m

        history = {"/docs/a.md": [(1, b"# Title\n")]}

        def fake_run(cmd, label, **kw):
            staged_file = cmd[-1]
            out = f"{staged_file}:1:1: MD041: First line in file should be a top level heading\n"
            return subprocess.CompletedProcess(cmd, 1, out, "")

        with m.patch.object(I, "_select_md_external", return_value=("pymarkdownlnt", ["pymarkdown"])), \
                m.patch.object(I, "_run_tool", side_effect=fake_run):
            findings = I.markdown_external_findings(history, 1)

        self.assertEqual(len(findings), 1)
        self.assertEqual((findings[0]["tool"], findings[0]["rule"], findings[0]["category"]),
                         ("markdownlint", "MD041", "docs"))
