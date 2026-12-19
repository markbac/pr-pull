"""Changed files, their versions per iteration, and diffs between them."""
import difflib

from .progress import track


def changed_files(api, pr_id, iteration, compare_to=None):
    """Files changed in an iteration: against the base, or against another iteration."""
    entries, skip = [], 0
    extra = {"$compareTo": compare_to} if compare_to else {}
    while True:
        d = api.json(f"pullRequests/{pr_id}/iterations/{iteration}/changes",
                     **{"$top": 1000, "$skip": skip, **extra})
        entries += d.get("changeEntries", [])
        skip = d.get("nextSkip", 0)
        if not skip:
            return entries


def safe_dest(root, repo_path):
    """Map a repo path under root, refusing anything that escapes it."""
    parts = [p for p in repo_path.split("/") if p]
    if not parts or ".." in parts:
        return None
    return root.joinpath(*parts)


def source_version(api, repo_path, commit):
    """File contents at a commit, or None if the file does not exist there."""
    return api.raw("items", path=repo_path, download="true", missing_ok=True,
                   **{"$format": "octetstream",
                      "versionDescriptor.version": commit,
                      "versionDescriptor.versionType": "commit"})


def diff_text(path, old, new):
    if (old and b"\0" in old) or (new and b"\0" in new):
        return [f"Binary file differs: {path}\n"] if old != new else []
    name = path.lstrip("/")
    a = (old or b"").decode("utf-8", "replace").splitlines(keepends=True)
    b = (new or b"").decode("utf-8", "replace").splitlines(keepends=True)
    lines = difflib.unified_diff(a, b, f"a/{name}" if old is not None else "/dev/null",
                                 f"b/{name}" if new is not None else "/dev/null")
    return [l if l.endswith("\n") else l + "\n" for l in lines]


def write_text(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.writelines(lines)


def save_versions(api, pr_id, iterations, out):
    """Write the original and each iteration's changed files, plus diffs between steps."""
    versions, diffs = out / "versions", out / "diffs"
    base_commit = iterations[0]["commonRefCommit"]["commitId"]
    per_iter = []
    for i, it in track(list(enumerate(iterations)), "Listing changes"):
        entries = changed_files(api, pr_id, it["id"], iterations[i - 1]["id"] if i else None)
        kept = [c for c in entries if c.get("item") and not c["item"].get("isFolder") and c["item"].get("path")]
        if len(kept) < len([c for c in entries if c.get("item") and not c["item"].get("isFolder")]):
            print("  note: skipped change entries that have no file path (for example a submodule)")
        per_iter.append(kept)

    original = {}
    for entries in per_iter:
        for c in entries:
            original.setdefault(c["item"]["path"], c.get("originalPath") or c["item"]["path"])

    def store(label, repo_path, data):
        dest = safe_dest(versions / label, repo_path)
        if dest is not None and data is not None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)

    base, last, history = {}, {}, {}
    for path, orig in track(sorted(original.items()), "Original versions"):
        base[path] = last[path] = source_version(api, orig, base_commit)
        store("base", path, base[path])
        history[path] = [(0, base[path])]

    prev = "base"
    for n, (it, entries) in track(list(enumerate(zip(iterations, per_iter), start=1)), "Iteration versions"):
        label, patch = f"iter-{it['id']}", []
        for c in entries:
            path = c["item"]["path"]
            new = None if "delete" in c["changeType"] else source_version(
                api, path, it["sourceRefCommit"]["commitId"])
            store(label, path, new)
            patch += diff_text(path, last.get(path), new)
            last[path] = new
            history[path].append((it["id"], new))
        write_text(diffs / f"{n:02d}-{prev}-to-{label}.patch", patch)
        prev = label

    total = []
    for path in sorted(base):
        total += diff_text(path, base[path], last[path])
    write_text(diffs / "base-to-latest.patch", total)
    return history
