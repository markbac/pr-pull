import json
import tempfile
import unittest

from pr_pull import analysis as A
from pr_pull.api import parse_target
from pr_pull.versions import safe_dest
from pathlib import Path


CODELENS = {"runs": [{
    "tool": {"driver": {"name": "CodeLens", "rules": [
        {"id": "CODELENS-CYCLOMATIC_COMPLEXITY", "name": "CyclomaticComplexity",
         "shortDescription": {"text": "Cyclomatic complexity exceeds the threshold"},
         "properties": {"metric": "cyclomatic_complexity", "standard": "codelens-metrics",
                        "standardName": "CodeLens metric thresholds"}},
        {"id": "cert-c-2016:STR31-C", "helpUri": "https://example.test/cert/STR31-C",
         "shortDescription": {"text": "Guarantee that storage for strings has sufficient space"},
         "properties": {"category": "security", "standard": "cert-c-2016", "standardName": "SEI CERT C",
                        "cwe": ["CWE-120"], "tags": ["external/cwe/cwe-120", "external/cwe/cwe-119", "security"]}},
    ]}},
    "properties": {"codelens": {"functions": [{"name": "grow", "file": "src/a.c", "line": 2, "loc": 33}]}},
    "results": [
        {"ruleId": "CODELENS-CYCLOMATIC_COMPLEXITY", "ruleIndex": 0, "level": "warning",
         "message": {"text": "Metric breach: 'cyclomatic_complexity' value is 29 (threshold is 15)"},
         "locations": [{"physicalLocation": {"artifactLocation": {"uri": "src/a.c", "uriBaseId": "%SRCROOT%"},
                                             "region": {"startLine": 2}}}],
         "properties": {"metric": "cyclomatic_complexity", "value": 29, "threshold": 15, "function": "grow"},
         "baselineState": "updated"},
        {"ruleId": "cert-c-2016:STR31-C", "ruleIndex": 1, "level": "error", "message": {"text": "strcpy is unbounded"},
         "locations": [
             {"physicalLocation": {"artifactLocation": {"uri": "src/a.c"}, "region": {"startLine": 9}}},
             {"physicalLocation": {"artifactLocation": {"uri": "src/a.c"}, "region": {"startLine": 12}}}],
         "relatedLocations": [
             {"physicalLocation": {"artifactLocation": {"uri": "src/b.h"}, "region": {"startLine": 3}},
              "message": {"text": "buffer declared here"}}],
         "baselineState": "new"},
    ]}]}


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

    def test_sarif_without_rule_metadata_or_states_adds_nothing(self):
        sarif = {"runs": [{"tool": {"driver": {"name": "T"}}, "results": [
            {"ruleId": "R", "message": {"text": "bad"}, "locations": [
                {"physicalLocation": {"artifactLocation": {"uri": "a.c"}, "region": {"startLine": 4}}}]}]}]}
        self.assertEqual(A.parse_sarif(sarif, "s"), [
            {"raw": "a.c", "line": 4, "col": None, "sev": "warning", "rule": "R", "msg": "bad", "src": "s", "tool": "T"}])

    def test_sarif_keeps_rule_metadata(self):
        f = {x["rule"]: x for x in A.parse_sarif(CODELENS, "s")}
        cert = f["cert-c-2016:STR31-C"]
        self.assertEqual(cert["desc"], "Guarantee that storage for strings has sufficient space")
        self.assertEqual(cert["help"], "https://example.test/cert/STR31-C")
        self.assertEqual(cert["standard"], "SEI CERT C")
        self.assertEqual(cert["cwe"], ["CWE-120", "CWE-119"])  # from properties.cwe and the tags, once each
        self.assertEqual(cert["category"], "security")
        metric = f["CODELENS-CYCLOMATIC_COMPLEXITY"]
        self.assertEqual((metric["standard"], metric["func"]), ("CodeLens metric thresholds", "grow"))
        self.assertEqual((metric["metric"], metric["value"], metric["limit"]), ("cyclomatic_complexity", 29, 15))
        self.assertEqual(metric["end"], 34)  # line 2, 33 lines long
        self.assertNotIn("metric", cert)
        self.assertNotIn("cwe", metric)
        self.assertNotIn("help", metric)

    def test_sarif_keeps_further_and_related_locations(self):
        cert = next(x for x in A.parse_sarif(CODELENS, "s") if x["rule"].startswith("cert"))
        A.map_paths([cert], ["/src/a.c", "/src/b.h"])
        self.assertEqual(cert["places"], [
            {"raw": "src/a.c", "line": 12, "msg": "", "path": "/src/a.c"},
            {"raw": "src/b.h", "line": 3, "msg": "buffer declared here", "path": "/src/b.h"}])

    def test_sarif_finds_the_rule_by_id_when_the_index_is_missing_or_wrong(self):
        def desc(**result):
            run = {"tool": {"driver": {"name": "T", "rules": [
                {"id": "A", "shortDescription": {"text": "a"}}, {"id": "B", "shortDescription": {"text": "b"}}]}},
                "results": [result]}
            f = A.parse_sarif({"runs": [run]}, "s")[0]
            return f["rule"], f.get("desc")
        self.assertEqual(desc(ruleId="B"), ("B", "b"))
        self.assertEqual(desc(ruleId="B", ruleIndex=0), ("B", "b"))
        self.assertEqual(desc(ruleIndex=1), ("B", "b"))
        self.assertEqual(desc(ruleIndex=9), ("", None))
        self.assertEqual(desc(ruleId="C", ruleIndex=-1), ("C", None))

    def test_sarif_help_link_must_be_a_web_address(self):
        for uri, want in (("https://example.test/r", "https://example.test/r"), ("javascript:alert(1)", None),
                          ("data:text/html,x", None), (7, None)):
            run = {"tool": {"driver": {"name": "T", "rules": [{"id": "R", "helpUri": uri}]}},
                   "results": [{"ruleId": "R"}]}
            self.assertEqual(A.parse_sarif({"runs": [run]}, "s")[0].get("help"), want)

    def test_sarif_oddly_typed_metadata_is_ignored(self):
        rules = [None, {"id": "R", "shortDescription": "x", "properties": {"cwe": 79, "tags": "t", "standard": ["s"]}},
                 {"id": "S", "properties": []}]
        run = {"tool": {"driver": {"name": "T", "rules": rules}},
               "results": [{"ruleId": "R", "properties": None, "relatedLocations": [{}]}, {"ruleId": "S"}]}
        r, s = A.parse_sarif({"runs": [run]}, "s")
        self.assertEqual(r["cwe"], ["CWE-79"])
        self.assertFalse({"desc", "standard", "category", "places"} & set(r))
        self.assertNotIn("cwe", s)

    def test_sarif_baseline_states(self):
        def state(**result):
            f = A.parse_sarif({"runs": [{"results": [{"ruleId": "R", **result}]}]}, "s")[0]
            return f.get("status"), f.get("baseline")
        self.assertEqual(state(baselineState="new"), ("new", True))
        self.assertEqual(state(baselineState="updated"), ("worsened", True))
        self.assertEqual(state(baselineState="unchanged"), ("unchanged", True))
        self.assertEqual(state(baselineState="absent"), ("resolved", True))
        self.assertEqual(state(), (None, None))
        self.assertEqual(state(baselineState="other"), (None, None))

    def test_codelens_runs_are_described_from_the_saved_reports(self):
        def run(**kw):
            return json.dumps({"runs": [{"tool": {"driver": {"name": "CodeLens", "version": "1.2.3"}}, **kw}]})
        compared = {"codelens": {"comparison": {"languages": ["c", "python"], "reference": "origin/main"}}}
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in (("a/x.sarif", run(properties=compared)), ("b/same.json", run(properties=compared)),
                               ("c/plain.sarif", run()), ("d/other.sarif", '{"runs": [{"tool": {"driver": {"name": "T"}}}]}'),
                               ("e/broken.sarif", '{"runs" CodeLens'), ("f/list.json", '["runs", "CodeLens"]'),
                               ("g/odd.sarif", run(properties={"codelens": {"comparison": {"languages": 3, "reference": []}}}))):
                path = Path(tmp) / name
                path.parent.mkdir()
                path.write_text(text)
            self.assertEqual(A.codelens_runs(Path(tmp)),
                             ["CodeLens 1.2.3 (c, python), compared with origin/main", "CodeLens 1.2.3"])
        self.assertEqual(A.codelens_runs(Path(tmp)), [])  # nothing was downloaded

    def test_built_in_pattern_finds_the_documented_codelens_artifacts(self):
        for name in ("codelens-sarif", "codelens"):  # the artifact, and the job name on GitLab
            self.assertTrue(A.matching_artifact_rules(A.default_config("gitlab"), name), name)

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
