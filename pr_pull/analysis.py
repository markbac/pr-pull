"""Static analysis findings from the PR's pipeline runs: build warnings and report artifacts."""
import io
import json
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime

from .api import PostError
from .versions import safe_dest

# artifacts whose names match this are downloaded, unless --analysis-artifact says otherwise
DEFAULT_ARTIFACT_RE = r"(?i)analy|lint|sarif|static|cppcheck|tidy|misra|polyspace|codeql|scan|report"
MAX_ARTIFACT_BYTES = 100 << 20
MAX_MEMBER_BYTES = 50 << 20
MAX_MEMBERS = 5000
SEVERITIES = ("error", "warning", "note")

# file.c:12:5: warning: text [rule]   or   file.c(12,5): warning C4100: text
TEXT_RE = re.compile(
    r"^(?P<file>(?:[A-Za-z]:)?[^\s:()\"'<>|][^:()\"'<>|]*?\.[A-Za-z]\w{0,4})"
    r"(?:\((?P<l1>\d+)(?:,(?P<c1>\d+))?\)|:(?P<l2>\d+)(?::(?P<c2>\d+))?)\s*:\s*"
    r"(?P<sev>fatal error|error|warning|note|info|style|performance|portability)\b"
    r"(?:\[(?P<rule>[\w.\-]+)\])?[:\s]*(?P<msg>.+)$", re.I)
STAMP_RE = re.compile(r"^(?:\d{4}-\d\d-\d\dT[\d:.]+Z\s*)?(?:##\[\w+\]\s*)?")  # pipeline log prefixes
MARKUP_RE = re.compile(r"</?SRCREF[^>]*>")  # IAR cross-reference tags
RULE_RE = re.compile(r"\[([\w.\-]+)\]\s*$")


def _sev(text):
    text = (text or "").lower()
    if "error" in text:
        return "error"
    if text in ("note", "info", "information", "style", "performance", "portability", "none"):
        return "note"
    return "warning"


def finding(**kw):
    kw.setdefault("col", None)
    kw.setdefault("rule", "")
    kw.setdefault("tool", "")
    return kw


def parse_text(text, src, tool=""):
    """Compiler-style lines: gcc 'file:12:5: warning: msg [rule]', MSVC 'file(12,5): warning C4100: msg'
    and IAR 'file(12) : Warning[Pe177]: msg'. A pipeline timestamp prefix is ignored."""
    out = []
    for line in text.splitlines():
        m = TEXT_RE.match(STAMP_RE.sub("", line.strip(), count=1))
        if not m:
            continue
        msg = MARKUP_RE.sub("", m["msg"]).strip()
        rule = m["rule"] or (RULE_RE.search(msg).group(1) if RULE_RE.search(msg) else "")
        out.append(finding(raw=m["file"].strip(), line=int(m["l1"] or m["l2"]),
                           col=int(m["c1"] or m["c2"] or 0) or None, sev=_sev(m["sev"]),
                           rule=rule, msg=msg, src=src, tool=tool))
    return out


def _uri_path(uri):
    uri = urllib.parse.unquote(uri or "")
    return uri[8:] if uri.startswith("file:///") else uri


def parse_sarif(doc, src):
    out = []
    for run in doc.get("runs") or []:
        driver = ((run.get("tool") or {}).get("driver")) or {}
        for res in run.get("results") or []:
            phys = ((res.get("locations") or [{}])[0].get("physicalLocation")) or {}
            region = phys.get("region") or {}
            msg = (res.get("message") or {}).get("text") or ""
            out.append(finding(raw=_uri_path((phys.get("artifactLocation") or {}).get("uri")),
                               line=region.get("startLine"), col=region.get("startColumn"),
                               sev=_sev(res.get("level") or "warning"), rule=res.get("ruleId") or "",
                               msg=msg, src=src, tool=driver.get("name", "")))
    return out


def parse_cppcheck_xml(text, src):
    if "<!DOCTYPE" in text or "<!ENTITY" in text:  # no entity tricks
        return []
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []
    out = []
    for err in root.iter("error"):
        loc = err.find("location")
        if loc is None or not loc.get("file"):
            continue
        out.append(finding(raw=loc.get("file"), line=int(loc.get("line") or 0) or None,
                           col=int(loc.get("column") or 0) or None, sev=_sev(err.get("severity")),
                           rule=err.get("id", ""), msg=err.get("msg") or err.get("verbose", ""),
                           src=src, tool="cppcheck"))
    return out


CSTAT_SEV = {"high": "error", "medium": "warning", "low": "note"}


def parse_cstat_diff(doc, src):
    """IAR C-STAT diff report: new, changed and unchanged warnings against the baseline."""
    out = []
    for key, status in (("new_warnings", "new"), ("changed_warnings", "changed"),
                        ("unchanged_warnings", "unchanged")):
        for w in doc.get(key) or []:
            w = w.get("current", w)
            out.append(finding(raw=w.get("file_path") or "", line=w.get("line_number") or None,
                               sev=CSTAT_SEV.get(str(w.get("severity", "")).lower(), "warning"),
                               rule=w.get("rule_id") or "", msg=w.get("description") or "",
                               src=src, tool="C-STAT", status=status))
    return out


def parse_member(name, data, src):
    """Findings from one file in an artifact, or None if the format is not recognised."""
    lower = name.lower()
    text = data.decode("utf-8", "replace")
    if lower.endswith((".sarif", ".json")):
        try:
            doc = json.loads(text)
        except ValueError:
            return None
        if isinstance(doc, dict) and "new_warnings" in doc:
            return parse_cstat_diff(doc, src)
        return parse_sarif(doc, src) if isinstance(doc, dict) and "runs" in doc else None
    if lower.endswith(".xml"):
        found = parse_cppcheck_xml(text, src)
        return found or None
    if lower.endswith((".txt", ".log", ".out")):
        return parse_text(text, src)
    return None


def map_paths(findings, repo_paths):
    """Match build-agent paths to repo paths by the longest matching tail."""
    by_name = {}
    for p in repo_paths:
        by_name.setdefault(p.rsplit("/", 1)[-1].lower(), []).append(p)
    for f in findings:
        norm = (f.get("raw") or "").replace("\\", "/")
        best = None
        for p in by_name.get(norm.rsplit("/", 1)[-1].lower(), []):
            tail = p.lstrip("/").lower()
            low = norm.lower()
            if (low == tail or low.endswith("/" + tail)) and (best is None or len(p) > len(best)):
                best = p
        f["path"] = best
    return findings


def _ts(text):
    try:
        return datetime.strptime((text or "")[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def iteration_of(build, iterations):
    """The PR iteration a build ran for: by source commit, else by when it was queued."""
    sha = (build.get("triggerInfo") or {}).get("pr.sourceSha") or ""
    if sha:
        for it in iterations:
            if (it.get("sourceRefCommit") or {}).get("commitId", "").startswith(sha[:12]):
                return it["id"]
    queued, best = _ts(build.get("queueTime")), None
    for it in iterations:
        made = _ts(it.get("createdDate"))
        if queued and made and made <= queued:
            best = it["id"]
    return best


def find_builds(api, pr, pr_id, iterations, limit=20):
    params = {"branchName": f"refs/pull/{pr_id}/merge", "reasonFilter": "pullRequest",
              "queryOrder": "queueTimeDescending", "$top": limit}
    repo_id = (pr.get("repository") or {}).get("id")
    if repo_id:
        params.update(repositoryId=repo_id, repositoryType="TfsGit")
    found, seen = [], set()
    for b in api.json("build/builds", root=True, **params)["value"]:
        b["iter"] = iteration_of(b, iterations)
        key = ((b.get("definition") or {}).get("id"), b["iter"])
        if key not in seen:  # the newest run per pipeline and iteration
            seen.add(key)
            found.append(b)
    return found


def timeline_records(api, build_id):
    body = api.raw(f"build/builds/{build_id}/timeline", root=True, missing_ok=True)
    return (json.loads(body).get("records") or []) if body else []


def timeline_findings(api, build, step_re):
    out = []
    for rec in timeline_records(api, build["id"]):
        if step_re and not step_re.search(rec.get("name") or ""):
            continue
        for issue in rec.get("issues") or []:
            sev = _sev(issue.get("type"))
            data = {k.lower(): v for k, v in (issue.get("data") or {}).items()}
            msg = (issue.get("message") or "").strip()
            src = f"warning in {rec.get('name', 'build')}"
            path, line = data.get("sourcepath"), data.get("linenumber")
            if not path:
                parsed = parse_text(msg, src)
                if parsed:
                    out.append({**parsed[0], "sev": sev if issue.get("type") else parsed[0]["sev"]})
                    continue
            rule = data.get("code") or ""
            out.append(finding(raw=path or "", line=int(line) if str(line or "").isdigit() else None,
                               col=int(data["columnnumber"]) if str(data.get("columnnumber") or "").isdigit() else None,
                               sev=sev, rule=rule, msg=msg, src=src))
    return out


def artifact_findings(api, build, name_re, outdir):
    out, skipped = [], []
    arts = api.json(f"build/builds/{build['id']}/artifacts", root=True)["value"]
    for art in arts:
        if not name_re.search(art.get("name", "")):
            continue
        url = (art.get("resource") or {}).get("downloadUrl")
        if not url:
            continue
        try:
            blob = api.fetch_url(url, MAX_ARTIFACT_BYTES)
            zf = zipfile.ZipFile(io.BytesIO(blob))
        except (PostError, zipfile.BadZipFile) as e:
            print(f"  artifact {art['name']}: skipped ({e})", file=sys.stderr)
            continue
        for n, info in enumerate(zf.infolist()):
            if info.is_dir() or n >= MAX_MEMBERS or info.file_size > MAX_MEMBER_BYTES:
                continue
            data = zf.read(info)
            dest = safe_dest(outdir / f"build-{build['id']}" / art["name"], info.filename)
            if dest is not None:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            found = parse_member(info.filename, data, f"artifact {art['name']}/{info.filename}")
            if found is None:
                skipped.append(f"{art['name']}/{info.filename}")
            else:
                out += found
    if skipped:
        print(f"  build {build['id']}: {len(skipped)} artifact file(s) in formats I do not read "
              f"(kept on disk), e.g. {skipped[0]}", file=sys.stderr)
    return out


def collect(api, pr, pr_id, iterations, entries, opts, out):
    """Findings for every recent pipeline run of this PR, or None if they cannot be read."""
    api.soft_auth = True  # a missing Build scope must never prompt for or replace the PAT
    try:
        builds = find_builds(api, pr, pr_id, iterations)
        repo_paths = [c["item"]["path"] for c in entries]
        result = {"builds": [], "findings": []}
        for b in builds:
            cached = opts["cache"].get(b["id"])
            if cached is None:
                cached = (timeline_findings(api, b, opts["step"])
                          + artifact_findings(api, b, opts["artifact"], out / "analysis"))
                if b.get("status") == "completed":
                    opts["cache"][b["id"]] = cached
            seen = set()
            for f in map_paths([dict(x) for x in cached], repo_paths):
                key = (f["raw"], f["line"], f["rule"], f["msg"])
                if key not in seen:  # the same issue is often reported by the step and the report
                    seen.add(key)
                    result["findings"].append({**f, "build": b["id"], "iter": b["iter"]})
            result["builds"].append({
                "id": b["id"], "number": b.get("buildNumber", ""), "iter": b["iter"],
                "result": b.get("result") or b.get("status", ""),
                "pipeline": (b.get("definition") or {}).get("name", ""),
                "url": f"{api.root.rsplit('/_apis', 1)[0]}/_build/results?buildId={b['id']}"})
        (out / "analysis").mkdir(parents=True, exist_ok=True)
        (out / "analysis" / "findings.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"Static analysis: {len(result['findings'])} findings from {len(builds)} build(s)")
        return result
    except SystemExit as e:
        print(f"Static analysis skipped: {e} (the PAT needs Build (Read) scope)", file=sys.stderr)
        return None
    finally:
        api.soft_auth = False


def info(api, pr, pr_id, iterations):
    """Print what the PR's pipeline runs publish, to help choose --analysis-step/-artifact."""
    for b in find_builds(api, pr, pr_id, iterations):
        print(f"\nBuild {b['id']} {b.get('buildNumber', '')} "
              f"({(b.get('definition') or {}).get('name', '?')}): "
              f"{b.get('result') or b.get('status')}, iteration {b['iter']}")
        print("  Steps with warnings or errors:")
        shown = False
        for rec in timeline_records(api, b["id"]):
            issues = rec.get("issues") or []
            if issues:
                shown = True
                located = sum(1 for i in issues if (i.get("data") or {}).get("sourcepath")
                              or (i.get("data") or {}).get("sourcePath") or TEXT_RE.match(i.get("message") or ""))
                print(f"    {rec.get('name')} [{rec.get('type')}]: {len(issues)} issue(s), "
                      f"{located} with a file and line")
        if not shown:
            print("    none")
        print("  Artifacts:")
        arts = api.json(f"build/builds/{b['id']}/artifacts", root=True)["value"]
        for a in arts:
            print(f"    {a.get('name')} [{(a.get('resource') or {}).get('type', '?')}]")
        if not arts:
            print("    none")
    print("\nUse --analysis-step REGEX and --analysis-artifact REGEX to choose what to read.")
