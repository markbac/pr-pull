"""CodeLens-shaped SARIF for C, C++ and Python, and the C++ file it needs in the mock servers.

Shaped like the output of `codelens compare --sarif`: rule metadata, CWE tags, several locations
and every baselineState. The mocks serve it when they are made with codelens=True."""
import io
import json
import zipfile

CPP_BASE = b"int area(int w)\n{\n    return w;\n}\n"
CPP_HEAD = b"int area(int w)\n{\n    if (w > 9) { return 9; }\n    return w;\n}\n"
CPP_PATCH = "@@ -1,4 +1,5 @@\n int area(int w)\n {\n+    if (w > 9) { return 9; }\n     return w;\n }\n"


def _loc(uri, line, **kw):
    return {"physicalLocation": {"artifactLocation": {"uri": uri, "uriBaseId": "%SRCROOT%"},
                                 "region": {"startLine": line}}, **kw}


RULES = [
    {"id": "CODELENS-CYCLOMATIC_COMPLEXITY", "name": "CyclomaticComplexity",
     "shortDescription": {"text": "Cyclomatic complexity exceeds the threshold"},
     "properties": {"metric": "cyclomatic_complexity", "standard": "codelens-metrics",
                    "standardName": "CodeLens metric thresholds"}},
    {"id": "cert-c:ENV33-C", "helpUri": "https://example.test/cert/ENV33-C",
     "shortDescription": {"text": "Do not call system"},
     "properties": {"category": "rule", "standard": "cert-c", "standardName": "SEI CERT C Coding Standard",
                    "cwe": ["CWE-78"], "tags": ["external/cwe/cwe-78"]}},
    {"id": "pep8:E722", "helpUri": "https://example.test/pep8",
     "shortDescription": {"text": "Do not use bare except"},
     "properties": {"category": "recommendation", "standard": "pep8", "standardName": "PEP 8"}},
]
SARIF = {"version": "2.1.0", "runs": [{
    "tool": {"driver": {"name": "CodeLens", "version": "9.8.7", "rules": RULES}},
    "properties": {"codelens": {
        "functions": [{"name": "area", "file": "w.cpp", "line": 1, "loc": 5}],
        "comparison": {"kind": "revision", "reference": "origin/main", "languages": ["c", "python"],
                       "new": 2, "worsened": 1, "unchanged": 1, "resolved": 1}}},
    "results": [
        {"ruleId": "cert-c:ENV33-C", "ruleIndex": 1, "level": "error", "baselineState": "new",
         "message": {"text": "Do not call system (cert-c:ENV33-C)"},
         "locations": [_loc("a.c", 3), _loc("a.c", 2)],
         "relatedLocations": [_loc("w.cpp", 4, message={"text": "called from here"})]},
        {"ruleId": "pep8:E722", "ruleIndex": 2, "level": "warning", "baselineState": "new",
         "message": {"text": "Do not use bare except (pep8:E722)"}, "locations": [_loc("n.py", 4)]},
        {"ruleId": "CODELENS-CYCLOMATIC_COMPLEXITY", "ruleIndex": 0, "level": "warning", "baselineState": "updated",
         "message": {"text": "Metric breach: 'cyclomatic_complexity' value is 29 (threshold is 15)"},
         "locations": [_loc("w.cpp", 1)],
         "properties": {"metric": "cyclomatic_complexity", "value": 29, "threshold": 15, "function": "area"}},
        {"ruleId": "pep8:E722", "ruleIndex": 2, "level": "warning", "baselineState": "unchanged",
         "message": {"text": "an old finding"}, "locations": [_loc("n.py", 2)]},
        {"ruleId": "cert-c:ENV33-C", "ruleIndex": 1, "level": "error", "baselineState": "absent",
         "message": {"text": "a resolved finding"}, "locations": [_loc("a.c", 9)]},
    ]}]}


def artifact_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("codelens.sarif", json.dumps(SARIF))
    return buf.getvalue()
