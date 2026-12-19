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
