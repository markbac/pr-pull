"""Comment threads and the summary.md report."""
import platform

from . import __date__, __version__
from .providers.base import provider_meta


def _analyser_summary(about):
    """Short comma-separated list of local analysers that actually ran, with versions."""
    if not isinstance(about, dict):
        return ""
    items = about.get("analysers") or []
    ran = [a for a in items if a.get("status") == "ran"]
    parts = []
    if about.get("cstdcheck_ran"):
        parts.append("cstdcheck (built-in)")
    for a in ran:
        ver = a.get("version") or "unknown"
        parts.append(f"{a['name']} {ver}")
    return ", ".join(parts)


def thread_views(threads):
    """Viewer-shaped thread summaries from common-model threads."""
    views = []
    for t in threads:
        comments = t.get("comments") or []
        if comments:
            views.append({
                "id": t["id"],
                "status": t["status"],
                "path": t["path"],
                "line": t["line"],
                "endLine": t["end_line"],
                "side": t["side"],
                "iter": t["iter"],
                "comments": [
                    {"a": c["author"], "d": c["created"][:16].replace("T", " "), "t": c["text"]}
                    for c in comments
                ],
            })
    return views


def render(pr, files, views, iterations, analysis=None, provider="ado", about=None):
    meta = provider_meta(provider)
    it_word = meta["iter"]
    iters_cap = meta["iters"].capitalize()
    ab = about if isinstance(about, dict) else {}
    tool_ver = ab.get("version") or __version__
    tool_date = ab.get("date") or __date__
    py_ver = ab.get("python") or platform.python_version()
    out = [f"# {meta['request_full']} {pr['id']}: {pr['title']}", ""]
    out += [
        f"- **Status:** {pr['status']}",
        f"- **Author:** {pr['author']}",
        f"- **Created:** {pr['created']}",
        f"- **Source:** {pr['source']}",
        f"- **Target:** {pr['target']}",
        f"- **Merge status:** {pr.get('merge_status', 'unknown')}",
        f"- **Produced by:** pr_pull {tool_ver} ({tool_date}), Python {py_ver}",
    ]
    if ab.get("pulled_at"):
        out.append(f"- **Pulled:** {ab['pulled_at']}")
    an_line = _analyser_summary(ab)
    if an_line:
        out.append(f"- **Local analysers:** {an_line}")
    out += [
        "",
        f"## {meta['reviewers_label']}",
        "",
    ]
    for r in pr.get("reviewers", []):
        req = " (required)" if r.get("required") else ""
        out.append(f"- {r['name']}{req}: {r['vote']}")
    out += ["", "## Description", "", pr.get("description") or "(none)", "",
            "## Changed files", ""]
    out += [f"- `{c['path']}` ({c['change']})" for c in files]
    out += ["", f"## {iters_cap}", ""]
    for it in iterations:
        commit = (it.get("commit") or "")[:8]
        out.append(f"- {it['id']}: {it.get('created', '')} `{commit}` "
                   f"{(it.get('description') or '').strip()}".rstrip()
                   + (f" [{it['found']}]" if it.get("found") else "")
                   + (" (no longer available on GitHub)" if it.get("missing") else ""))

    by_file = {}
    for t in views:
        by_file.setdefault(t["path"], []).append(t)
    out += ["", "## Comments", ""]
    if not by_file:
        out.append("No comments.")
    for path in sorted(by_file):
        out += [f"### {path}", ""]
        for t in by_file[path]:
            where = ""
            if t["line"]:
                where = f", line {t['line']}"
                if t["endLine"] and t["endLine"] != t["line"]:
                    where = f", lines {t['line']}-{t['endLine']}"
                if t["side"] == "left":
                    where += " (old side)"
            out += [f"#### Thread {t['id']}, {t['status']}, {it_word} {t['iter']}{where}", ""]
            for c in t["comments"]:
                out.append(f"**{c['a']}** ({c['d']}):")
                out.append("")
                out += [f"> {line}" for line in c["t"].splitlines()]
                out.append("")
    if analysis:
        out += ["", "## Static analysis", ""]
        for b in analysis["builds"]:
            out.append(f"- Build {b['number'] or b['id']} ({b['pipeline']}): {b['result']}, "
                       f"{it_word} {b['iter']}")
        out.append("")
        located = [f for f in analysis["findings"] if f["path"]]
        out.append(f"{len(analysis['findings'])} findings, {len(located)} in files changed by this {meta['request']}.")
        out.append("")
        latest = max((b["iter"] for b in analysis["builds"] if b["iter"] is not None), default=None)
        compared = [f["status"] for f in analysis["findings"] + analysis.get("resolved", [])
                    if f.get("baseline") and f["iter"] == latest]
        if compared:
            counts = ", ".join(f"{compared.count(s)} {s}" for s in ("new", "worsened", "resolved"))
            out += [f"Compared with the baseline ({it_word} {latest}): {counts}.", ""]
        for f in sorted(located, key=lambda x: (x["path"], x["line"] or 0))[:300]:
            rule = f" [{f['rule']}]" if f["rule"] else ""
            out.append(f"- `{f['path']}:{f['line'] or '?'}` {f['sev']}{rule}: {f['msg']} "
                       f"({it_word} {f['iter']})")
    return "\n".join(out) + "\n"
