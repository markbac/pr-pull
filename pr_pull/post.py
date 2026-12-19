"""Post replies, comments and status changes drafted in review.html."""
import json
import sys
from pathlib import Path

from .providers import PostError, as_provider, open_provider, provider_class_for, provider_meta, target_info


STATUSES = {"active", "fixed", "wontFix", "closed", "byDesign", "pending"}


def check_draft(d, statuses=None, *, string_thread_ids=False):
    """Return a problem description, or None if the draft is well formed."""
    allowed = STATUSES if statuses is None else statuses
    if not isinstance(d, dict):
        return "not an object"
    text, kind = d.get("text"), d.get("kind")
    has_text = isinstance(text, str) and text.strip() != ""
    status = d.get("status") or None
    if status is not None and status not in allowed:
        return f"unknown status {status!r}"
    if kind == "reply":
        tid = d.get("threadId")
        if string_thread_ids:
            if not ((isinstance(tid, str) and tid.strip() != "") or type(tid) is int):
                return "reply needs a threadId"
        elif type(tid) is not int:
            return "reply needs a numeric threadId"
        if not has_text and not status:
            return "empty reply"
    elif kind == "new":
        if not has_text:
            return "empty comment"
        if d.get("path") is not None:
            if not isinstance(d["path"], str) or not d["path"].startswith("/"):
                return "bad file path"
            line, end = d.get("line"), d.get("endLine")
            if line is not None and (type(line) is not int or line < 1):
                return "bad line number"
            if end is not None and (line is None or type(end) is not int or end < line):
                return "bad end line"
            if type(d.get("iter")) is not int:
                return "bad iteration"
    else:
        return f"unknown kind {kind!r}"
    return None


def describe_draft(d, threads, *, supports_tracking_id=True, provider="ado"):
    meta = provider_meta(provider) if isinstance(provider, str) else provider
    text = (d.get("text") or "").strip()
    quoted = "\n".join("      > " + line for line in text.splitlines()) if text else ""
    if d["kind"] == "reply":
        t = threads[d["threadId"]]
        author = t["comments"][0]["author"] if t.get("comments") else (t.get("root_author") or "unknown")
        head = (f"Reply to thread {t['id']} on {t['path']}"
                + (f" line {t['line']}" if t["line"] else "")
                + f" (started by {author})")
        if d.get("status"):
            head += f", set status to {d['status']}"
        return head + ("\n" + quoted if quoted else "")
    if d.get("path"):
        line, end = d.get("line"), d.get("endLine")
        spot = "" if not line else (f" lines {line}-{end}" if end else f" line {line}")
        where = f"{d['path']}{spot or ' (whole file)'} ({meta['iter']} {d['iter']})"
    else:
        where = f"the {meta['request']} (general)"
    warn = "" if (not supports_tracking_id or d.get("tid") or not d.get("path")) else "  [no tracking id: comment may appear detached]"
    return f"New comment on {where}{warn}\n{quoted}"


def post_main(args, target, base_repo=None):
    """Post drafted replies, comments and status changes, after showing them and asking."""
    cls = provider_class_for(target, base_repo)
    pr_id, repo_label = target_info(target, base_repo)
    try:
        data = json.loads(Path(args.post).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        sys.exit(f"Cannot read {args.post}: {e}")
    items = data.get("drafts") if isinstance(data, dict) else None
    if not isinstance(items, list):
        sys.exit(f"{args.post} is not a drafts file exported from review.html.")
    if data.get("pr") != pr_id or data.get("repo") not in (None, repo_label):
        sys.exit(f"{args.post} is for PR {data.get('pr')} in {data.get('repo')}, "
                 f"not PR {pr_id} in {repo_label}.")
    pending = [d for d in items if not (isinstance(d, dict) and d.get("posted"))]
    statuses = cls.valid_statuses or None
    problems = [
        f"Draft {n}: {err}"
        for n, d in enumerate(pending, 1)
        if (err := check_draft(d, statuses=statuses, string_thread_ids=cls.string_thread_ids))
    ]
    if problems:
        sys.exit("\n".join(problems))
    if not pending:
        print("Nothing left to post.")
        return
    if not sys.stdin.isatty():
        sys.exit("Posting needs an interactive terminal so you can confirm.")

    provider, pr_id = open_provider(target, base_repo, api_version=args.api_version,
                                    force_new_pat=args.set_write_pat, write=True)
    threads = {t["id"]: t for t in provider.list_threads(pr_id, 0)}
    missing = [d["threadId"] for d in pending if d["kind"] == "reply" and d["threadId"] not in threads]
    if missing:
        sys.exit(f"Thread(s) not found on this PR: {missing}")

    print(f"\nAbout to post to {provider_meta(provider.name)['request']} {pr_id} ({provider.repo_label}), as the owner of the token:\n")
    for n, d in enumerate(pending, 1):
        print(f"{n}. {describe_draft(d, threads, supports_tracking_id=provider.supports_tracking_id, provider=provider.name)}\n")
    if input(f"Post these {len(pending)} item(s)? Type 'yes' to continue: ").strip().lower() != "yes":
        sys.exit("Cancelled. Nothing was posted.")

    failed = 0
    with provider.post_session(pr_id):
        for n, d in enumerate(pending, 1):
            try:
                post_draft(provider, pr_id, d, threads)
                d["posted"] = True
                Path(args.post).write_text(json.dumps(data, indent=2), encoding="utf-8")
                print(f"{n}. posted")
            except PostError as e:
                failed += 1
                print(f"{n}. FAILED: {e}", file=sys.stderr)
                if getattr(e, "partial", False):
                    d["text"] = ""  # the comment went up; only the status is left to retry
                    Path(args.post).write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"Done: {len(pending) - failed} posted, {failed} failed. "
          "Posted drafts are marked in the file and skipped if you run it again.")


def post_draft(provider, pr_id, d, threads):
    provider = as_provider(provider)
    if d["kind"] == "reply":
        tid = d["threadId"]
        commented = bool((d.get("text") or "").strip())
        if commented:
            provider.post_reply(pr_id, threads[tid], d["text"])
        if d.get("status"):
            try:
                provider.set_thread_status(pr_id, tid, d["status"])
            except PostError as e:
                if not commented:
                    raise
                # the comment is already up: flag it so a retry does not post it twice
                err = PostError(f"comment posted, but the status change failed: {e}")
                err.partial = True
                raise err from e
        return
    provider.post_comment(pr_id, d)
