import json
import unittest

from pr_pull import analysis as A
from pr_pull.api import parse_target
from pr_pull.versions import safe_dest
from pathlib import Path


class ParseTarget(unittest.TestCase):
    URL = "https://ado.example.test/tfs/Coll/Some%20Project/_git/Repo/pullrequest/42"

    def test_full_url(self):
        self.assertEqual(parse_target(self.URL),
                         ("https://ado.example.test/tfs/Coll", "Some Project", "Repo", 42))

    def test_bare_number_needs_a_saved_repo(self):
        with self.assertRaises(SystemExit):
            parse_target("42")

    def test_bare_number_with_repo(self):
        got = parse_target("42", "https://ado.example.test/tfs/Coll/Proj/_git/Repo")
        self.assertEqual(got, ("https://ado.example.test/tfs/Coll", "Proj", "Repo", 42))

    def test_rubbish(self):
        with self.assertRaises(SystemExit):
            parse_target("https://example.test/nothing")


class SafeDest(unittest.TestCase):
    def test_stays_inside(self):
        base = Path("/tmp/base")
        self.assertIsNotNone(safe_dest(base, "/App/Src/a.c"))

    def test_rejects_traversal(self):
        self.assertIsNone(safe_dest(Path("/tmp/base"), "/../../etc/passwd"))


class Parsers(unittest.TestCase):
    def test_gcc_style_text(self):
        f = A.parse_text("src/a.c:12:5: warning: unused variable [misra-1]\n", "log")
        self.assertEqual((f[0]["raw"], f[0]["line"], f[0]["col"], f[0]["sev"], f[0]["rule"]),
                         ("src/a.c", 12, 5, "warning", "misra-1"))

    def test_iar_style_text(self):
        f = A.parse_text(r"C:\agent\s\App\x.c(362) : Warning[Pe177]: declared but never referenced", "log")
        self.assertEqual((f[0]["line"], f[0]["sev"]), (362, "warning"))

    def test_pipeline_log_with_timestamps_and_iar_markup(self):
        log = ("2026-11-30T12:07:01.3371645Z Analysing DEBUG build warnings and errors...\n"
               "2026-11-30T12:07:01.3372013Z C:\\agent\\_work\\1\\s\\App\\est.c(362) : "
               "Warning[Pe177]: function \"f\" was declared but never referenced\n"
               "2026-11-30T12:07:01.3400626Z C:\\agent\\s\\App\\AESDriver.h(32) : Warning[Pa181]: "
               "redefinition (defined <SRCREF line=120 file=\"x.h\">at line 120</SRCREF>)\n"
               "2026-11-30T12:07:01.3441663Z ##[warning]Total number of warnings: 65\n")
        found = A.parse_text(log, "log")
        self.assertEqual([(f["line"], f["rule"]) for f in found], [(362, "Pe177"), (32, "Pa181")])
        self.assertNotIn("SRCREF", found[1]["msg"])

    def test_text_without_a_severity_or_file_is_not_a_finding(self):
        self.assertEqual(A.parse_text("2026-11-30T12:07:00Z ##[section]Starting: x\nTask : Python script\n", "log"), [])

    def test_sarif(self):
        sarif = {"runs": [{"tool": {"driver": {"name": "T"}}, "results": [
            {"ruleId": "R", "level": "error", "message": {"text": "bad"}, "locations": [
                {"physicalLocation": {"artifactLocation": {"uri": "file:///w/a.c"},
                                      "region": {"startLine": 4}}}]}]}]}
        f = A.parse_sarif(sarif, "s")
        self.assertEqual((f[0]["line"], f[0]["sev"], f[0]["rule"], f[0]["tool"]), (4, "error", "R", "T"))

    def test_cppcheck_xml(self):
        xml = '<results><errors><error id="x" severity="style" msg="m"><location file="a.c" line="3"/></error></errors></results>'
        f = A.parse_cppcheck_xml(xml, "s")
        self.assertEqual((f[0]["line"], f[0]["sev"]), (3, "note"))

    def test_xml_entities_are_refused(self):
        evil = '<!DOCTYPE r [<!ENTITY a "x">]><results><errors/></results>'
        self.assertEqual(A.parse_cppcheck_xml(evil, "s"), [])

    def test_cstat_diff_report(self):
        doc = {"new_warnings": [{"file_path": "a.c", "line_number": 1, "severity": "High",
                                 "rule_id": "MISRAC2012-Rule-1.1", "description": "d"}],
               "changed_warnings": [{"current": {"file_path": "b.c", "line_number": 2,
                                                 "severity": "Medium", "rule_id": "R", "description": "d"}}],
               "unchanged_warnings": [{"file_path": "c.c", "line_number": 3, "severity": "Low",
                                       "rule_id": "R", "description": "d"}]}
        f = A.parse_member("x/cstat_diff_report.json", json.dumps(doc).encode(), "s")
        self.assertEqual([(x["status"], x["sev"]) for x in f],
                         [("new", "error"), ("changed", "warning"), ("unchanged", "note")])

    def test_unknown_json_is_not_recognised(self):
        self.assertIsNone(A.parse_member("metrics.json", b'{"metrics": {}}', "s"))

    def test_path_mapping_is_case_insensitive_and_prefers_longest_tail(self):
        found = [{"raw": "app/src/optocomms/ProdConfig.c"}, {"raw": "C:/agent/s/unknown.c"}]
        A.map_paths(found, ["/App/Src/OptoComms/ProdConfig.c", "/Other/ProdConfig.c"])
        self.assertEqual(found[0]["path"], "/App/Src/OptoComms/ProdConfig.c")
        self.assertIsNone(found[1]["path"])


if __name__ == "__main__":
    unittest.main()
