"""Static analysis findings from the PR's pipeline runs: build warnings and report artifacts."""
import io
import json
import re
import sys
import tempfile
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from .analysis_config import (
    AnalysisConfigError,
    CONFIG_FILENAME,
    DEFAULT_ARTIFACT_RE,
    apply_cli_overrides,
    default_config,
    discover_config,
    discover_local_config,
    format_config,
    matching_artifact_rules,
    matches_pipeline,
    parser_for_member,
)
from .versions import safe_dest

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


# How a SARIF result compares with the reference its tool was given, as a finding status.
BASELINE_STATUS = {"new": "new", "updated": "worsened", "unchanged": "unchanged", "absent": "resolved"}


def _dict(value):
    return value if isinstance(value, dict) else {}


def _text(value):
    return value if isinstance(value, str) else ""


def _location(loc):
    """(raw path, line, column) of a SARIF location."""
    phys = _dict(_dict(loc).get("physicalLocation"))
    region = _dict(phys.get("region"))
    return (_uri_path(_dict(phys.get("artifactLocation")).get("uri")),
            region.get("startLine"), region.get("startColumn"))


def _sarif_rule(rules, res):
    """The rule a result refers to: by index, unless the index and the rule id disagree."""
    rid, index = res.get("ruleId"), res.get("ruleIndex")
    if isinstance(index, int) and 0 <= index < len(rules) and rid in (None, "", rules[index].get("id")):
        return rules[index]
    return next((r for r in rules if rid and r.get("id") == rid), {})


def _cwe_ids(props):
    """CWE ids from `cwe` and from `external/cwe/...` tags, once each."""
    cwe, tags = props.get("cwe"), props.get("tags")
    found = [str(c) for c in (cwe if isinstance(cwe, list) else [cwe])]
    found += [t for t in (tags if isinstance(tags, list) else []) if _text(t).startswith("external/cwe/")]
    numbers = [m.group(1) for m in (re.search(r"(\d+)$", c) for c in found) if m]
    return list(dict.fromkeys(f"CWE-{int(n)}" for n in numbers))


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _sarif_extras(rule, res):
    """What a rule and a result say beyond the common fields. Only what is there, so that
    findings of tools without it look as they always did."""
    props, own = _dict(rule.get("properties")), _dict(res.get("properties"))
    url = _text(rule.get("helpUri"))
    status = BASELINE_STATUS.get(_text(res.get("baselineState")))
    places = []
    for loc in (res.get("locations") or [])[1:] + (res.get("relatedLocations") or []):
        raw, line, _ = _location(loc)
        if raw:
            places.append({"raw": raw, "line": line, "msg": _text(_dict(_dict(loc).get("message")).get("text"))})
    extras = {
        "desc": _text(_dict(rule.get("shortDescription")).get("text")),
        "help": url if url.lower().startswith(("https://", "http://")) else "",  # it becomes a link
        "standard": _text(props.get("standardName")) or _text(props.get("standard")),
        "cwe": _cwe_ids(props),
        "category": _text(own.get("category")) or _text(props.get("category")),
        "func": _text(own.get("function")),
        "metric": _text(own.get("metric")),
        "value": _number(own.get("value")),
        "limit": _number(own.get("threshold")),
        "places": places,
        "status": status,
        "baseline": bool(status),  # the status comes from a comparison, not from the changed lines
    }
    return {k: v for k, v in extras.items() if v or v == 0 and k in ("value", "limit")}


def _codelens(run):
    """What a CodeLens run says about itself, in the run's `properties`."""
    return _dict(_dict(_dict(run).get("properties")).get("codelens"))


def _function_ends(run):
    """{(file, first line): last line} of the functions a CodeLens run lists."""
    functions = _codelens(run).get("functions")
    return {(f.get("file"), f["line"]): f["line"] + f["loc"] - 1
            for f in map(_dict, functions if isinstance(functions, list) else [])
            if isinstance(f.get("line"), int) and isinstance(f.get("loc"), int)}


def codelens_runs(folder):
    """One line for each CodeLens run in the reports saved under `folder`: version, languages, reference."""
    out = []
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        data = path.read_bytes()
        if b'"CodeLens"' not in data or b'"runs"' not in data:
            continue
        try:
            doc = _dict(json.loads(data.decode("utf-8", "replace")))
        except ValueError:
            continue
        for run in map(_dict, doc.get("runs") or []):
            driver = _dict(_dict(run.get("tool")).get("driver"))
            if driver.get("name") != "CodeLens":
                continue
            comparison = _dict(_codelens(run).get("comparison"))
            languages, reference = comparison.get("languages"), _text(comparison.get("reference"))
            languages = ", ".join(map(str, languages)) if isinstance(languages, list) else ""
            out.append(f"CodeLens {_text(driver.get('version'))}".rstrip() + (f" ({languages})" if languages else "")
                       + (f", compared with {reference}" if reference else ""))
    return list(dict.fromkeys(out))


def parse_sarif(doc, src):
    out = []
    for run in doc.get("runs") or []:
        driver = ((run.get("tool") or {}).get("driver")) or {}
        rules = [_dict(r) for r in driver.get("rules") or []]
        ends = _function_ends(run)
        for res in run.get("results") or []:
            raw, line, col = _location((res.get("locations") or [{}])[0])
            rule = _sarif_rule(rules, res)
            msg = (res.get("message") or {}).get("text") or ""
            extras = _sarif_extras(rule, res)
            if extras.get("func") and (raw, line) in ends:
                extras["end"] = ends[raw, line]
            out.append(finding(raw=raw, line=line, col=col,
                               sev=_sev(res.get("level") or "warning"), rule=res.get("ruleId") or rule.get("id") or "",
                               msg=msg, src=src, tool=driver.get("name", ""), **extras))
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
CODEQUALITY_SEV = {"blocker": "error", "critical": "error", "major": "warning",
                   "minor": "note", "info": "note"}


def parse_codequality(doc, src):
    """GitLab Code Quality (Code Climate) JSON array."""
    out = []
    if not isinstance(doc, list):
        return out
    for item in doc:
        if not isinstance(item, dict):
            continue
        loc = item.get("location") or {}
        path = loc.get("path") or ""
        lines = loc.get("lines") or {}
        pos = (loc.get("positions") or {}).get("begin") or {}
        line = lines.get("begin") or pos.get("line")
        col = pos.get("column")
        if not path and not item.get("description"):
            continue
        out.append(finding(
            raw=path,
            line=int(line) if isinstance(line, int) or str(line or "").isdigit() else None,
            col=int(col) if isinstance(col, int) or str(col or "").isdigit() else None,
            sev=CODEQUALITY_SEV.get(str(item.get("severity", "")).lower(), "warning"),
            rule=item.get("check_name") or "",
            msg=item.get("description") or "",
            src=src,
            tool="Code Quality",
        ))
    return out


def _is_codequality(doc):
    return (isinstance(doc, list)
            and any(isinstance(x, dict) and "location" in x and "description" in x for x in doc))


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
        if _is_codequality(doc):
            return parse_codequality(doc, src)
        return parse_sarif(doc, src) if isinstance(doc, dict) and "runs" in doc else None
    if lower.endswith(".xml"):
        found = parse_cppcheck_xml(text, src)
        return found or None
    if lower.endswith((".txt", ".log", ".out")):
        return parse_text(text, src)
    return None


def parse_member_with(parser, name, data, src):
    """Parse one artifact member using a named parser ('auto', 'sarif', 'cppcheck', 'text', 'cstat')."""
    if parser == "auto":
        return parse_member(name, data, src)
    if b"\0" in data:
        return None
    text = data.decode("utf-8", "replace")
    if parser == "text":
        return parse_text(text, src)
    if parser == "sarif":
        try:
            doc = json.loads(text)
        except ValueError:
            return None
        return parse_sarif(doc, src) if isinstance(doc, dict) and "runs" in doc else None
    if parser == "cstat":
        try:
            doc = json.loads(text)
        except ValueError:
            return None
        if isinstance(doc, dict) and any(k in doc for k in ("new_warnings", "changed_warnings", "unchanged_warnings")):
            return parse_cstat_diff(doc, src)
        return None
    if parser == "codequality":
        try:
            doc = json.loads(text)
        except ValueError:
            return None
        if isinstance(doc, list) and (not doc or _is_codequality(doc)):
            return parse_codequality(doc, src)
        return None
    if parser == "cppcheck":
        if "<!DOCTYPE" in text or "<!ENTITY" in text:
            return None
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return None
        if root.tag != "results":
            return None
        return parse_cppcheck_xml(text, src)
    return None


def _safe_segment(value, fallback):
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("._")
    return cleaned or fallback


def _build_folder(build_id):
    return f"build-{_safe_segment(build_id, '0')}"


def extract_zip_findings(blob, build_id, artifact_name, outdir, rules=None):
    """Unpack a zip artifact, save its members under outdir, and parse any recognised reports."""
    out, skipped = [], []
    try:
        zf = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile as e:
        print(f"  artifact {artifact_name}: skipped ({e})", file=sys.stderr)
        return out, skipped
    build_seg = _build_folder(build_id)
    art_seg = _safe_segment(artifact_name, "artifact")
    outdir_resolved = outdir.resolve()
    for n, info in enumerate(zf.infolist()):
        if info.is_dir() or n >= MAX_MEMBERS or info.file_size > MAX_MEMBER_BYTES:
            continue
        data = zf.read(info)
        dest = safe_dest(outdir, f"{build_seg}/{art_seg}/{info.filename}")
        if dest is not None:
            try:
                dest.resolve().relative_to(outdir_resolved)
            except ValueError:
                dest = None
        if dest is not None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        src = f"artifact {artifact_name}/{info.filename}"
        if rules is None:
            found = parse_member(info.filename, data, src)
        else:
            parser = parser_for_member(rules, info.filename)
            if parser is None:
                continue
            found = parse_member_with(parser, info.filename, data, src)
        if found is None:
            skipped.append(f"{artifact_name}/{info.filename}")
        else:
            out += found
    return out, skipped


def map_paths(findings, repo_paths):
    """Match build-agent paths to repo paths by the longest matching tail."""
    by_name = {}
    for p in repo_paths:
        by_name.setdefault(p.rsplit("/", 1)[-1].lower(), []).append(p)
    places = [p for f in findings for p in f.get("places") or []]
    for f in [*findings, *places]:
        norm = (f.get("raw") or "").replace("\\", "/")
        best = None
        for p in by_name.get(norm.rsplit("/", 1)[-1].lower(), []):
            tail = p.lstrip("/").lower()
            low = norm.lower()
            if (low == tail or low.endswith("/" + tail)) and (best is None or len(p) > len(best)):
                best = p
        f["path"] = best
    return findings


def make_analysis_opts(*, config_path=None, step=None, artifact=None, settings_dir=None):
    """Build an options dict for `collect` / `info` that discovers .pr_pull.json with CLI overrides."""
    return {
        "config_spec": {
            "config_path": config_path,
            "step_override": step,
            "artifact_override": artifact,
            "settings_dir": settings_dir,
        },
        "cache": {},
    }


def _base_ref(pr, iterations):
    if iterations:
        return iterations[0].get("base_commit") or ""
    return ""


def resolve_config(opts, provider, pr=None, iterations=None):
    """Resolve the active analysis config dict for `provider` from `opts`.

    Errors in an explicit `--analysis-config` file raise AnalysisConfigError.
    Errors in a repo or settings-folder `.pr_pull.json` print a warning and fall back to defaults.
    """
    provider_name = getattr(provider, "name", "") or "ado"
    if opts is None:
        opts = make_analysis_opts()
    if "config_spec" in opts:
        if "config" in opts and pr is None and iterations is None:
            return opts["config"]
        base = _base_ref(pr, iterations)
        head = (pr or {}).get("head_commit") or ""
        ref_key = (base, head)
        spec = opts["config_spec"]
        if "config" not in opts or opts.get("_resolved_ref") != ref_key:
            try:
                new_cfg = discover_config(
                    provider, base,
                    head_commit=head,
                    config_path=spec.get("config_path"),
                    settings_dir=spec.get("settings_dir"),
                    step_override=spec.get("step_override"),
                    artifact_override=spec.get("artifact_override"),
                )
            except AnalysisConfigError as e:
                if spec.get("config_path") is not None:
                    raise
                print(f"Warning: {e} Falling back to built-in analysis defaults.", file=sys.stderr)
                fallback = default_config(
                    provider_name, source=f"built-in defaults (config error: {e})")
                new_cfg = apply_cli_overrides(
                    fallback, step=spec.get("step_override"), artifact=spec.get("artifact_override"))
            for note in new_cfg.get("warnings") or []:
                print(f"  note: {note}", file=sys.stderr)
            if "config" in opts and opts["config"] != new_cfg:
                opts.get("cache", {}).clear()
            opts["config"] = new_cfg
            opts["_resolved_ref"] = ref_key
        return opts["config"]
    if "config" in opts:
        return opts["config"]
    # Legacy opts dict: {"step": re.Pattern | None, "artifact": re.Pattern, "cache": {}}
    cfg = default_config(provider_name, source="built-in defaults")
    return apply_cli_overrides(cfg, step=opts.get("step"), artifact=opts.get("artifact"))


def codelens_annotation(title):
    """The rule id behind a check annotation written by `codelens --github-annotations`, or None."""
    m = re.match(r"CodeLens Breach \[(.+)\]$", title)
    if not m:
        return None
    return m[1] if ":" in m[1] else f"CODELENS-{m[1].upper()}"  # metrics have no standard in front


def _without_repeated_annotations(findings):
    """Drop CodeLens check annotations that a CodeLens report also has. They can come from another
    workflow run of the same commit, so this looks across builds."""
    def key(f):
        return f["iter"], f["path"] or f["raw"], f["line"], f["rule"]
    reported = {key(f) for f in findings if f["tool"] == "CodeLens" and not f.get("annotation")}
    return [f for f in findings if not (f.get("annotation") and key(f) in reported)]


def collect(provider, pr, pr_id, iterations, entries, opts, out):
    """Findings for every recent pipeline run of this PR, or None if they cannot be read."""
    from .providers import as_provider
    provider = as_provider(provider)
    try:
        cfg = resolve_config(opts, provider, pr, iterations)
    except AnalysisConfigError as e:
        sys.exit(str(e))
    try:
        with provider.soft_auth():
            all_builds = provider.list_builds(pr_id, pr, iterations)
            builds = [b for b in all_builds if matches_pipeline(cfg, b.get("pipeline", ""))]
            repo_paths = [c["path"] for c in entries]
            result = {"builds": [], "findings": [], "resolved": []}
            call_opts = {**opts, "config": cfg}
            for b in builds:
                cached = opts["cache"].get(b["id"])
                if cached is None:
                    cached = provider.build_findings(b, call_opts, out / "analysis")
                    if b.get("status") == "completed":
                        opts["cache"][b["id"]] = cached
                seen = {}
                for f in map_paths([dict(x) for x in cached], repo_paths):
                    into = "resolved" if f.get("status") == "resolved" else "findings"
                    key = (into, f["raw"], f["line"], f["rule"], f["msg"])
                    if key in seen:  # the same issue is often reported by the step and the report
                        for k, v in f.items():
                            seen[key].setdefault(k, v)
                    else:
                        seen[key] = {**f, "build": b["id"], "iter": b["iter"]}
                        result[into].append(seen[key])
                result["builds"].append({
                    "id": b["id"], "number": b["number"], "iter": b["iter"],
                    "result": b["result"], "pipeline": b["pipeline"], "url": b["url"],
                    "codelens": codelens_runs(out / "analysis" / _build_folder(b["id"])),
                })
            result["findings"] = _without_repeated_annotations(result["findings"])
        (out / "analysis").mkdir(parents=True, exist_ok=True)
        (out / "analysis" / "findings.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"Static analysis: {len(result['findings'])} findings from {len(builds)} build(s)")
        return result
    except SystemExit as e:
        print(f"Static analysis skipped: {e} (the PAT needs Build (Read) scope)", file=sys.stderr)
        return None


def format_local_analysers(local_source=None, cstdcheck_source=None, analysers=None):
    """Human-readable summary of local analysers and config sources, for --analysis-info."""
    if analysers is None:
        from .insight import detect_analysers
        analysers = detect_analysers()
    lines = ["Local analysers:"]
    if local_source is not None:
        lines.append(f"  Local config: {local_source}")
    if cstdcheck_source is not None:
        lines.append(f"  cstdcheck config: {cstdcheck_source}")
    lines.append("  Built-in: C/Python/Markdown checks, cstdcheck (opt-in)")
    lines.append("  Optional external tools:")
    for item in analysers:
        ver = item["version"] or "unknown" if item.get("available") else "not installed"
        lines.append(f"    - {item['name']}: {ver} [{item['licence']}] ({item['purpose']})")
    return "\n".join(lines)


def info(provider, pr, pr_id, iterations, opts=None):
    """Print the active analysis config, pipeline outputs, and local analysers."""
    from . import cstdcheck
    from .providers import as_provider
    provider = as_provider(provider)
    try:
        cfg = resolve_config(opts, provider, pr, iterations)
    except AnalysisConfigError as e:
        sys.exit(str(e))
    print(format_config(cfg))
    for b in provider.list_builds(pr_id, pr, iterations):
        skipped = "" if matches_pipeline(cfg, b.get("pipeline", "")) else " [filtered out by config]"
        print(f"\nBuild {b['id']} {b['number']} ({b['pipeline'] or '?'}): {b['result']}, "
              f"iteration {b['iter']}{skipped}")
        details = provider.build_info(b)
        heading = details.get("steps_heading") or "Steps with warnings or errors"
        print(f"  {heading}:")
        for step in details["steps"]:
            if step.get("issues") is None and step.get("note"):
                print(f"    {step['name']} [{step['kind']}]: {step['note']}")
            else:
                extra = f" ({step['note']})" if step.get("note") else ""
                print(f"    {step['name']} [{step['kind']}]: {step['issues']} issue(s), "
                      f"{step['located']} with a file and line{extra}")
        if not details["steps"]:
            print("    none")
        print("  Artifacts:")
        for a in details["artifacts"]:
            if a.get("report_only"):
                note = " [report only; add to artifacts:paths to download]"
            else:
                rules = matching_artifact_rules(cfg, a.get("name", ""))
                if rules:
                    parsers = ", ".join(dict.fromkeys(r["parser"] for r in rules))
                    note = f" -> parser: {parsers}"
                else:
                    note = " [ignored]"
            print(f"    {a['name']} [{a['kind']}]{note}")
        if not details["artifacts"]:
            print("    none")
        if not skipped:
            with provider.soft_auth(), tempfile.TemporaryDirectory() as tmp:
                provider.build_findings(b, {**(opts or {}), "config": cfg}, Path(tmp))
                runs = codelens_runs(Path(tmp))
            if runs:
                print("  CodeLens:")
                for run in runs:
                    print(f"    {run}")

    spec = (opts or {}).get("config_spec") or {}
    base = _base_ref(pr, iterations)
    head = (pr or {}).get("head_commit") or ""
    cfg_path = spec.get("config_path")
    settings_dir = spec.get("settings_dir")
    try:
        local_cfg = discover_local_config(
            provider, base, head_commit=head, config_path=cfg_path, settings_dir=settings_dir,
        )
        local_source = local_cfg.get("source") or "built-in defaults"
    except AnalysisConfigError as e:
        local_source = f"built-in defaults (config error: {e})"
    try:
        cstd_cfg, cstd_src, _ = cstdcheck.discover_config(
            provider, base, head_commit=head, analysis_config_path=cfg_path,
            settings_dir=settings_dir, enabled=False,
        )
        if cstd_cfg is not None:
            cstd_source = cstd_src or "built-in defaults"
        elif cstd_src is not None:
            cstd_source = f"disabled ({cstd_src})"
        else:
            cstd_source = "not configured (opt-in with --cstdcheck or in viewer)"
    except Exception as e:  # info only: never abort --analysis-info on unexpected config/provider errors
        cstd_source = f"config error ({e})"

    print()
    print(format_local_analysers(local_source=local_source, cstdcheck_source=cstd_source))
    print(f"\nConfigure in {CONFIG_FILENAME}, or override with --analysis-step / --analysis-artifact / --analysis-config.")
