"""Comment threads and the summary.md report."""


VOTES = {10: "approved", 5: "approved with suggestions", 0: "no vote",
         -5: "waiting for author", -10: "rejected"}


def short_ref(ref):
    return ref.removeprefix("refs/heads/")


def thread_info(t, latest):
    """Where a thread sits: file, line(s), side and the iteration it was made against."""
    ctx = t.get("threadContext") or {}
    prc = t.get("pullRequestThreadContext") or {}
    track = prc.get("trackingCriteria") or {}
    iteration = ((prc.get("iterationContext") or {}).get("secondComparingIteration")
                 or track.get("secondComparingIteration") or latest)
    right = track.get("origRightFileStart") or ctx.get("rightFileStart")
    right_end = track.get("origRightFileEnd") or ctx.get("rightFileEnd")
    left = track.get("origLeftFileStart") or ctx.get("leftFileStart")
    left_end = track.get("origLeftFileEnd") or ctx.get("leftFileEnd")
    start, end = (right, right_end) if right else (left, left_end)
    return {"path": ctx.get("filePath") or "(general)",
            "line": (start or {}).get("line"), "endLine": (end or {}).get("line"),
            "side": "right" if right else ("left" if left else None),
            "iter": iteration}


def thread_views(threads, latest):
    """Visible (non-system, non-deleted) threads with their position and comments."""
    views = []
    for t in threads:
        comments = [c for c in t.get("comments", [])
                    if c.get("commentType") != "system"
                    and not c.get("isDeleted") and c.get("content")]
        if comments:
            views.append({"id": t["id"], "status": str(t.get("status", "unknown")),
                          **thread_info(t, latest),
                          "comments": [{"a": c["author"]["displayName"],
                                        "d": c.get("publishedDate", "")[:16].replace("T", " "),
                                        "t": c["content"]} for c in comments]})
    return views


def render(pr, files, views, iterations, analysis=None):
    out = [f"# Pull request {pr['pullRequestId']}: {pr['title']}", ""]
    out += [
        f"- **Status:** {pr['status']}",
        f"- **Author:** {pr['createdBy']['displayName']}",
        f"- **Created:** {pr['creationDate']}",
        f"- **Source:** {short_ref(pr['sourceRefName'])}",
        f"- **Target:** {short_ref(pr['targetRefName'])}",
        f"- **Merge status:** {pr.get('mergeStatus', 'unknown')}",
        "",
        "## Reviewers",
        "",
    ]
    for r in pr.get("reviewers", []):
        req = " (required)" if r.get("isRequired") else ""
        out.append(f"- {r['displayName']}{req}: {VOTES.get(r.get('vote', 0), r.get('vote'))}")
    out += ["", "## Description", "", pr.get("description") or "(none)", "",
            "## Changed files", ""]
    out += [f"- `{c['item']['path']}` ({c['changeType']})" for c in files]
    out += ["", "## Iterations", ""]
    for it in iterations:
        commit = (it.get("sourceRefCommit") or {}).get("commitId", "")[:8]
        out.append(f"- {it['id']}: {it.get('createdDate', '')} `{commit}` "
                   f"{(it.get('description') or '').strip()}".rstrip())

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
            out += [f"#### Thread {t['id']}, {t['status']}, iteration {t['iter']}{where}", ""]
            for c in t["comments"]:
                out.append(f"**{c['a']}** ({c['d']}):")
                out.append("")
                out += [f"> {line}" for line in c["t"].splitlines()]
                out.append("")
    if analysis:
        out += ["", "## Static analysis", ""]
        for b in analysis["builds"]:
            out.append(f"- Build {b['number'] or b['id']} ({b['pipeline']}): {b['result']}, "
                       f"iteration {b['iter']}")
        out.append("")
        located = [f for f in analysis["findings"] if f["path"]]
        out.append(f"{len(analysis['findings'])} findings, {len(located)} in files changed by this PR.")
        out.append("")
        for f in sorted(located, key=lambda x: (x["path"], x["line"] or 0))[:300]:
            rule = f" [{f['rule']}]" if f["rule"] else ""
            out.append(f"- `{f['path']}:{f['line'] or '?'}` {f['sev']}{rule}: {f['msg']} "
                       f"(iteration {f['iter']})")
    return "\n".join(out) + "\n"
