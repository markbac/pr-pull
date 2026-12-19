"""Fetch a pull request and write its files, versions, diffs and reports to disk."""
import json
import shutil
import sys

from .analysis import collect
from .insight import own_findings, stats, with_local
from .progress import track
from .providers import as_provider
from .report import render, thread_views
from .versions import safe_dest, save_versions


def write_reports(out, bundle):
    (out / "pr.json").write_text(json.dumps(bundle.get("raw_pr", bundle["pr"]), indent=2), encoding="utf-8")
    (out / "threads.json").write_text(json.dumps(bundle.get("raw_threads", bundle["threads"]), indent=2), encoding="utf-8")
    (out / "summary.md").write_text(
        render(bundle["pr"], bundle["entries"], bundle["views"], bundle["iterations"],
               with_local(bundle.get("analysis"), bundle.get("local")),
               provider=bundle.get("provider", "ado")),
        encoding="utf-8")


def pull(provider, pr_id, out, versions, analysis=None):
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
    if bundle["history"]:
        try:
            bundle["local"] = own_findings(bundle["history"], iterations)
            bundle["stats"] = stats(provider, pr, bundle["history"], iterations)
        except Exception as e:  # extras only: the PR itself is still shown
            print(f"  extra checks and statistics skipped: {e!r}", file=sys.stderr)
    if analysis is not None:
        bundle["analysis"] = collect(provider, pr, pr_id, iterations, entries, analysis, out)
    write_reports(out, bundle)
    print(f"PR {pr_id}: saved {saved} files, {len(threads)} threads to {out}/")
    return bundle
