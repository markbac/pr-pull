import unittest
from pr_pull import insight, update

OLD = "static const T p =\n{\n    .a = {4,0},\n    .b = 1.2,\n    .c = 4\n};\nint x;\n"
NEW = "static const T p = {\n    .a = {4, 0},\n    .b = 1.2, .c = 4\n};\nint x;\n"


class Reflow(unittest.TestCase):
    def test_split_initialiser_is_not_churn(self):
        self.assertEqual(insight._counts(OLD, NEW, True, True), (0, 0))

    def test_without_flag_it_counts(self):
        self.assertNotEqual(insight._counts(OLD, NEW, True, False), (0, 0))

    def test_changed_value_still_counts(self):
        self.assertNotEqual(insight._counts(OLD, NEW.replace("= 4", "= 5"), True, True), (0, 0))

    def test_changed_comment_still_counts(self):
        self.assertNotEqual(insight._counts("a(1); // x\n", "a(1);\n// y\n", True, True), (0, 0))


class Update(unittest.TestCase):
    def test_zip_copy_skips_quietly(self):
        orig = update.is_checkout
        update.is_checkout = lambda: False
        try:
            self.assertIsNone(update.notice())
            self.assertFalse(update.update()[0])
        finally:
            update.is_checkout = orig


if __name__ == "__main__":
    unittest.main()


class MixedBlock(unittest.TestCase):
    def test_reflow_next_to_a_real_change(self):
        old = "int a = 4;\n" + OLD
        new = "int a = 5;\n" + NEW
        self.assertEqual(insight._counts(old, new, True, True), (1, 1))


class ViewerFeatures(unittest.TestCase):
    """Cheap guards that the new viewer parts exist and are wired in."""

    def test_parts_present(self):
        from pr_pull.viewer import render_page
        html = render_page({"pr": {"id": 1, "title": "t", "repo": "P/R"}, "iterations": [], "files": [], "threads": []})
        for name in ("checklistPanel", "summaryMd", "searchView", "wordRanges", "Word highlights"):
            self.assertIn(name, html)

    def test_no_em_dash_in_generated_summary_code(self):
        from pr_pull.viewer import VIEWER_DIR
        self.assertNotIn("—", (VIEWER_DIR / "10b_checklist.js").read_text("utf-8"))


class BlankLines(unittest.TestCase):
    def test_blank_only_changes_are_not_churn_when_ignoring_whitespace(self):
        old = "a();\n\n\n\nb();\n"
        new = "a();\nb();\n\nc();\n"
        self.assertEqual(insight._counts(old, new, True), (1, 0))
        self.assertEqual(insight._counts(old, new, False)[1], 3)

    def test_viewer_diff_drops_blank_only_changes(self):
        import json, shutil, subprocess
        from pr_pull.viewer import VIEWER_DIR
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        src = (VIEWER_DIR / "05_diff.js").read_text("utf-8")
        js = ("const el=()=>null;" + src + """
const lines=s=>s.split('\\n');
const show=(a,b,ws)=>diff(lines(a),lines(b),ws).filter(o=>o.t!==' ').map(o=>o.t+o.s.trim());
console.log(JSON.stringify([show('a\\n\\n\\n\\nb','a\\nb',true),show('a\\n\\n\\n\\nb','a\\nb',false),show('a\\nb','a\\n\\nb\\nc',true)]));""")
        out = subprocess.run([node, "-e", js], capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out), [[], ["-", "-", "-"], ["+c"]])


class SuggestionRules(unittest.TestCase):
    def test_line_rules(self):
        import json, shutil, subprocess
        from pr_pull.viewer import VIEWER_DIR
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        src = (VIEWER_DIR / "10d_suggest.js").read_text("utf-8")
        js = ("const KEY='k';const cLike=p=>/\\.(c|h)$/.test(p);" + src + """
const add=[[1,'int x = 1; // TODO tidy'],[2,'    printf("hi");'],[3,'// foo(a);'],[4,'p = malloc(4);'],[5,'url = "http://svc.example.test/x";'],[6,'/* printf("no") */'],[7,'int y;'],[8,'ip = "192.168.0.1";']].map(([n,s])=>({n,s}));
console.log(JSON.stringify([lineRules('a.c',add).map(s=>s.kind+':'+s.line),lineRules('a.py',[{n:1,s:'print(1)'}]).map(s=>s.kind),lineRules('a.txt',[{n:1,s:'printf(1)'}]).length]));""")
        out = subprocess.run([node, "-e", js], capture_output=True, text=True, check=True).stdout
        c, py, txt = json.loads(out)
        self.assertEqual(sorted(c), ["alloc:4", "commented:3", "debug:2", "hardcoded:5", "hardcoded:8", "todo:1"])
        self.assertEqual(py, ["debug"])
        self.assertEqual(txt, 0)


class InstallTools(unittest.TestCase):
    def test_nothing_to_do_when_both_are_present(self):
        import unittest.mock as m
        with m.patch.object(update, "missing_tools", return_value=[]), m.patch.object(update.subprocess, "run") as run:
            self.assertEqual(update.install_tools(), 0)
            run.assert_not_called()

    def test_failure_is_reported_not_raised(self):
        import unittest.mock as m
        with m.patch.object(update, "missing_tools", return_value=["lizard"]), \
                m.patch.object(update.subprocess, "run", return_value=m.Mock(returncode=1)):
            self.assertEqual(update.install_tools(), 1)

    def test_installs_only_what_is_missing_for_the_user(self):
        import unittest.mock as m
        with m.patch.object(update, "missing_tools", return_value=["flawfinder"]), \
                m.patch.object(update.subprocess, "run", return_value=m.Mock(returncode=0)) as run:
            update.install_tools()
            cmd = run.call_args[0][0]
            self.assertEqual(cmd[-1], "flawfinder")
            self.assertIn("--user", cmd)
