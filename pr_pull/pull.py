"""Fetch a pull request and write its files, versions, diffs and reports to disk."""
import json
import platform
import shutil
import sys
from datetime import datetime, timezone

from . import DOCS_BASE, __date__, __version__, cstdcheck
from .analysis import AnalysisConfigError, collect
from .analysis_config import default_local_config, discover_local_config
from .insight import detect_analysers, own_findings, stats, with_local
from .progress import track
from .providers import as_provider, provider_meta
from .report import render, thread_views
from .versions import safe_dest, save_versions


def cstdcheck_status_label(cstdcheck_state, *, ran_local=True):
    """Short status badge label for cstdcheck in the viewer About table."""
    if not ran_local:
        return "not run"
    cs = cstdcheck_state or {}
    if cs.get("ran"):
        return "ran"
    if cs.get("disabled"):
        return "disabled"
    if cs.get("error"):
        return "error"
    if cs and not cs.get("available", True):
        return "not applicable"
    return "not enabled"


def cstdcheck_config_label(cstdcheck_state):
    """Human-readable config source description for cstdcheck."""
    cs = cstdcheck_state or {}
    if cs.get("ran"):
        return cs.get("source") or "built-in defaults"
    if cs.get("disabled"):
        return f"disabled ({cs['disabled']})"
    if cs.get("error"):
        return f"error ({cs['error']})"
    if cs and not cs.get("available", True):
        return "not applicable (no C or header files)"
    return "not enabled (opt-in with --cstdcheck or in viewer)"


def build_about(provider, *, pulled_at=None, analysis_source=None, local_source=None,
                cstdcheck_state=None, ran_tools=None):
    """Assemble tool, environment, config-source and analyser version metadata for reports and viewer."""
    provider_id = getattr(provider, "name", "") or "ado"
    meta = provider_meta(provider_id)
    repo_label = getattr(provider, "repo_label", "") or ""
    ran_local = bool(local_source)
    return {
        "version": __version__,
        "date": __date__,
        "python": platform.python_version(),
        "pulled_at": pulled_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "provider": meta["label"],
        "provider_id": meta["name"],
        "repo": repo_label,
        "configs": {
            "analysis": analysis_source or "skipped (--no-analysis)",
            "local": local_source or "not run (pull with --versions, --html or --serve)",
            "cstdcheck": cstdcheck_config_label(cstdcheck_state) if ran_local else "not run",
        },
        "analysers": detect_analysers(ran_tools=ran_tools),
        "cstdcheck_ran": bool((cstdcheck_state or {}).get("ran")),
        "cstdcheck_status": cstdcheck_status_label(cstdcheck_state, ran_local=ran_local),
        "docs": {
            "user_guide": f"{DOCS_BASE}/user-guide.md",
            "architecture": f"{DOCS_BASE}/architecture.md",
        },
    }


def combined_local(bundle):
    """Merge standard local findings with any cstdcheck findings."""
    base = list(bundle.get("local") or [])
    cstd = (bundle.get("cstdcheck") or {}).get("findings") or []
    return base + list(cstd)


def run_cstdcheck(provider, pr, iterations, history, *, cstdcheck_opts=None, force=False):
    """Discover cstdcheck config and run when opted in or explicitly triggered.

    Returns {'available': bool, 'ran': bool, 'source': str | None, 'disabled': str | None,
             'findings': list, 'warnings': list, 'error': str | None}.
    """
    available = cstdcheck.has_c_files(history)
    state = {"available": available, "ran": False, "source": None, "disabled": None,
             "findings": [], "warnings": [], "error": None}
    if not available:
        return state
    opts = cstdcheck_opts or {}
    enabled = force or bool(opts.get("enabled"))
    base_commit = (iterations[0].get("base_commit") if iterations else "") or ""
    head_commit = pr.get("head_commit") or (iterations[-1].get("commit") if iterations else "") or ""
    config_path = opts.get("config_path")
    analysis_config_path = opts.get("analysis_config_path")
    try:
        cfg, source, warnings = cstdcheck.discover_config(
            provider, base_commit, head_commit=head_commit,
            config_path=config_path, analysis_config_path=analysis_config_path,
            enabled=enabled,
        )
    except cstdcheck.ConfigError as e:
        if config_path is not None:
            raise
        print(f"  cstdcheck config error ({e}); skipping cstdcheck", file=sys.stderr)
        state["warnings"].append(str(e))
        state["error"] = str(e)
        return state
    except Exception as e:  # extras only: never abort the PR pull on unexpected config/provider errors
        msg = f"cstdcheck skipped: {e!r}"
        print(f"  {msg}", file=sys.stderr)
        state["warnings"].append(msg)
        state["error"] = msg
        return state
    for w in warnings:
        print(f"  note: {w}", file=sys.stderr)
    state["warnings"] = list(warnings)
    if cfg is None:
        if source is not None:
            state["source"] = source
            state["disabled"] = source
        return state
    run_warnings = []
    try:
        findings = cstdcheck.run_on_history(
            history, iterations, cfg, provider=provider, head_commit=head_commit,
            source_label=f"cstdcheck ({source})", warnings=run_warnings,
        )
    except Exception as e:  # extras only: a parser bug must not abort the pull or refresh
        msg = f"cstdcheck skipped: {e!r}"
        print(f"  {msg}", file=sys.stderr)
        state["warnings"].append(msg)
        state["error"] = msg
        return state
    for w in run_warnings:
        print(f"  note: {w}", file=sys.stderr)
    state["warnings"].extend(run_warnings)
    state.update(ran=True, source=source, findings=findings)
    return state


def write_reports(out, bundle):
    (out / "pr.json").write_text(json.dumps(bundle.get("raw_pr", bundle["pr"]), indent=2), encoding="utf-8")
    (out / "threads.json").write_text(json.dumps(bundle.get("raw_threads", bundle["threads"]), indent=2), encoding="utf-8")
    (out / "summary.md").write_text(
        render(bundle["pr"], bundle["entries"], bundle["views"], bundle["iterations"],
               with_local(bundle.get("analysis"), combined_local(bundle)),
               provider=bundle.get("provider", "ado"), about=bundle.get("about")),
        encoding="utf-8")


def pull(provider, pr_id, out, versions, analysis=None, cstdcheck_opts=None):
    """Fetch the PR into `out`. Returns the data the viewer and reports are built from.

    `analysis` is the options dict for static analysis findings, or None to skip them."""
    provider = as_provider(provider)
    files_dir = out / "files"
    subdirs = ["files", "versions", "diffs"] + (["analysis"] if analysis and not analysis["cache"] else [])
    for sub in subdirs:  # mirror the current PR only
        shutil.rmtree(out / sub, ignore_errors=True)
    files_dir.mkdir(parents=True, exist_ok=True)

    pr = provider.get_pr(pr_id)
    iterations = provider.list_iterations(pr_id)
    commit = pr["head_commit"]
    entries = provider.list_changes(pr_id, iterations[-1]["id"])
    threads = provider.list_threads(pr_id, iterations[-1]["id"])

    saved = 0
    for c in track(entries, "Downloading files"):
        if "delete" in c["change"]:
            continue
        repo_path = c["path"]
        dest = safe_dest(files_dir, repo_path)
        if dest is None:
            print(f"Skipping suspicious path: {repo_path}", file=sys.stderr)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = provider.read_file(repo_path, commit)
        if data is None:
            print(f"Not found at {commit[:8]}: {repo_path}", file=sys.stderr)
            continue
        dest.write_bytes(data)
        saved += 1

    bundle = {"pr": pr, "iterations": iterations, "entries": entries, "threads": threads,
              "raw_pr": provider.raw_pr(pr), "raw_threads": provider.raw_threads(threads),
              "provider": provider.name or "ado",
              "views": thread_views(threads),
              "history": save_versions(provider, pr_id, iterations, out) if versions else None}
    ran_tools = set()
    local_source = None
    if bundle["history"]:
        base_commit = (iterations[0].get("base_commit") if iterations else "") or ""
        head_commit = pr.get("head_commit") or (iterations[-1].get("commit") if iterations else "") or ""
        cfg_path = (analysis.get("config_path") if isinstance(analysis, dict) else None) or (
            (analysis.get("config_spec") or {}).get("config_path") if isinstance(analysis, dict) else None
        ) or (
            cstdcheck_opts.get("analysis_config_path") if isinstance(cstdcheck_opts, dict) else None
        )
        try:
            local_cfg = discover_local_config(
                provider, base_commit, head_commit=head_commit, config_path=cfg_path,
            )
        except AnalysisConfigError as e:
            if cfg_path is not None:
                raise
            print(f"  local analysis config error ({e}); using built-in defaults", file=sys.stderr)
            local_cfg = default_local_config()
        local_source = local_cfg.get("source") or "built-in defaults"
        try:
            bundle["local"] = own_findings(
                bundle["history"], iterations, local_cfg=local_cfg, provider=provider,
                base_commit=base_commit, head_commit=head_commit, out=out, ran_tools=ran_tools,
            )
            bundle["stats"] = stats(provider, pr, bundle["history"], iterations)
        except Exception as e:  # extras only: the PR itself is still shown
            print(f"  extra checks and statistics skipped: {e!r}", file=sys.stderr)
        bundle["cstdcheck"] = run_cstdcheck(
            provider, pr, iterations, bundle["history"], cstdcheck_opts=cstdcheck_opts,
        )
    analysis_source = None
    if analysis is not None:
        bundle["analysis"] = collect(provider, pr, pr_id, iterations, entries, analysis, out)
        if isinstance(analysis, dict):
            analysis_source = (analysis.get("config") or {}).get("source") or "built-in defaults"
    bundle["about"] = build_about(
        provider,
        analysis_source=analysis_source,
        local_source=local_source,
        cstdcheck_state=bundle.get("cstdcheck"),
        ran_tools=ran_tools,
    )
    write_reports(out, bundle)
    print(f"PR {pr_id}: saved {saved} files, {len(threads)} threads to {out}/")
    return bundle
