"""Fetch a pull request and write its files, versions, diffs and reports to disk."""
import json
import shutil
import sys

from .analysis import collect
from .insight import own_findings, stats, with_local
from .progress import track
from .report import render, thread_views
from .versions import changed_files, safe_dest, save_versions, source_version


def write_reports(out, bundle):
    (out / "pr.json").write_text(json.dumps(bundle["pr"], indent=2), encoding="utf-8")
    (out / "threads.json").write_text(json.dumps(bundle["threads"], indent=2), encoding="utf-8")
    (out / "summary.md").write_text(
        render(bundle["pr"], bundle["entries"], bundle["views"], bundle["iterations"],
               with_local(bundle.get("analysis"), bundle.get("local"))),
        encoding="utf-8")


def pull(api, pr_id, out, versions, analysis=None):
    """Fetch the PR into `out`. Returns the data the viewer and reports are built from.

    `analysis` is the options dict for static analysis findings, or None to skip them."""
    files_dir = out / "files"
    subdirs = ["files", "versions", "diffs"] + (["analysis"] if analysis and not analysis["cache"] else [])
    for sub in subdirs:  # mirror the current PR only
        shutil.rmtree(out / sub, ignore_errors=True)
    files_dir.mkdir(parents=True, exist_ok=True)

    pr = api.json(f"pullRequests/{pr_id}")
    iterations = api.json(f"pullRequests/{pr_id}/iterations")["value"]
    commit = pr["lastMergeSourceCommit"]["commitId"]
    entries = [c for c in changed_files(api, pr_id, iterations[-1]["id"])
               if c.get("item") and not c["item"].get("isFolder") and c["item"].get("path")]
    threads = api.json(f"pullRequests/{pr_id}/threads")["value"]

    saved = 0
    for c in track(entries, "Downloading files"):
        if "delete" in c["changeType"]:
            continue
        repo_path = c["item"]["path"]
        dest = safe_dest(files_dir, repo_path)
        if dest is None:
            print(f"Skipping suspicious path: {repo_path}", file=sys.stderr)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = source_version(api, repo_path, commit)
        if data is None:
            print(f"Not found at {commit[:8]}: {repo_path}", file=sys.stderr)
            continue
        dest.write_bytes(data)
        saved += 1

    bundle = {"pr": pr, "iterations": iterations, "entries": entries, "threads": threads,
              "views": thread_views(threads, iterations[-1]["id"]),
              "history": save_versions(api, pr_id, iterations, out) if versions else None}
    if bundle["history"]:
        try:
            bundle["local"] = own_findings(bundle["history"], iterations)
            bundle["stats"] = stats(api, pr, bundle["history"], iterations)
        except Exception as e:  # extras only: the PR itself is still shown
            print(f"  extra checks and statistics skipped: {e!r}", file=sys.stderr)
    if analysis is not None:
        bundle["analysis"] = collect(api, pr, pr_id, iterations, entries, analysis, out)
    write_reports(out, bundle)
    print(f"PR {pr_id}: saved {saved} files, {len(threads)} threads to {out}/")
    return bundle
