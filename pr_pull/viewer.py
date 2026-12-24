"""review.html: an offline viewer, assembled from the files in viewer/ into one page."""
import json
import platform
from datetime import datetime, timezone
from pathlib import Path

from . import DOCS_BASE, __date__, __version__
from .insight import detect_analysers
from .providers.base import provider_meta

VIEWER_DIR = Path(__file__).with_name("viewer")


def _normalize_about(about, meta, repo_label, analysis):
    base = {
        "version": __version__,
        "date": __date__,
        "python": platform.python_version(),
        "pulled_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "provider": meta["label"],
        "provider_id": meta["name"],
        "repo": repo_label,
        "configs": {
            "analysis": "built-in defaults" if analysis else "not loaded",
            "local": "built-in defaults",
            "cstdcheck": "not enabled (opt-in with --cstdcheck or in viewer)",
        },
        "docs": {
            "user_guide": f"{DOCS_BASE}/user-guide.md",
            "architecture": f"{DOCS_BASE}/architecture.md",
        },
    }
    if isinstance(about, dict):
        merged = {**base, **about}
        if isinstance(about.get("configs"), dict):
            merged["configs"] = {**base["configs"], **about["configs"]}
        if isinstance(about.get("docs"), dict):
            merged["docs"] = {**base["docs"], **about["docs"]}
    else:
        merged = base
    if "analysers" not in merged or merged["analysers"] is None:
        merged["analysers"] = detect_analysers()
    return merged


def build_data(pr, iterations, files, history, views, repo_label, analysis=None, stats=None,
               provider="ado", about=None):
    """Everything the viewer page shows, as a JSON-able dict."""
    kinds = {c["path"]: c["change"] for c in files}
    tids = {c["path"]: c.get("tracking_id") for c in files}
    meta = provider_meta(provider)

    def text(data):
        return None if data is None else data.decode("utf-8", "replace")

    data = {
        "pr": {"id": pr["id"], "title": pr["title"], "status": pr["status"],
               "author": pr["author"], "created": pr["created"],
               "source": pr["source"], "target": pr["target"],
               "description": pr.get("description") or "", "repo": repo_label,
               "reviewers": [{"n": r["name"], "vote": r["vote"], "req": bool(r.get("required"))}
                             for r in pr.get("reviewers", [])]},
        "iterations": [{"id": it["id"], "date": (it.get("created") or "")[:16].replace("T", " "),
                        "commit": (it.get("commit") or "")[:8],
                        "sha": it.get("commit") or "",
                        "desc": (it.get("description") or "").strip(),
                        "found": it.get("found") or "", "missing": bool(it.get("missing"))} for it in iterations],
        "files": [{"path": path, "change": kinds.get(path, "edit"), "tid": tids.get(path),
                   "binary": any(d and b"\0" in d for _, d in vs),
                   "versions": [{"i": i, "t": None if (d and b"\0" in d) else text(d)}
                                for i, d in vs]} for path, vs in sorted(history.items())],
        "threads": views,
        "provider": meta,
        "tool": {"version": __version__, "date": __date__},
        "about": _normalize_about(about, meta, repo_label, analysis),
    }
    if analysis:
        data["analysis"] = analysis
    if stats:
        data["stats"] = stats
    return data


def _read(name):
    return (VIEWER_DIR / name).read_text(encoding="utf-8")


def render_page(data):
    """One self-contained HTML page: template, UI kit, stylesheet, data and the numbered scripts."""
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    js = "".join(_read(p.name) for p in sorted(VIEWER_DIR.glob("[0-9]*.js")))
    # Split on the markers instead of replacing them one by one, so that the data or the
    # scripts can never be mistaken for a marker.
    head, rest = _read("page.html").split("__CSS__", 1)
    mid, rest = rest.split("__DATA__", 1)
    mid2, tail = rest.split("__JS__", 1)
    # The head holds only the template, so its markers can be filled in directly: the shared
    # Neutralino UI kit (copied into viewer/nt/ by the kit's sync tool) and the version for About.
    head = (head.replace("__VERSION__", __version__).replace("__DATE__", __date__)
            .replace("__NTCSS__", _read("nt/nt.css"))
            .replace("__NTJS__", _read("nt/nt.js")))
    return head + _read("style.css") + mid + payload + mid2 + js + tail


def write_html(out, pr, iterations, files, history, views, repo_label, analysis=None, stats=None,
               provider="ado", about=None):
    """Self-contained offline review page: pick any two versions, diff, comments in place."""
    data = build_data(pr, iterations, files, history, views, repo_label, analysis, stats,
                      provider=provider, about=about)
    (out / "review.html").write_text(render_page(data), encoding="utf-8")
