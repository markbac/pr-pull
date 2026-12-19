"""Post replies, comments and status changes drafted in review.html."""
import json
import os
import sys
from pathlib import Path

from .api import Api, PostError
from .config import load_pat, obtain_pat
from .report import thread_info


STATUSES = {"active", "fixed", "wontFix", "closed", "byDesign", "pending"}


def check_draft(d):
    """Return a problem description, or None if the draft is well formed."""
    if not isinstance(d, dict):
        return "not an object"
    text, kind = d.get("text"), d.get("kind")
    has_text = isinstance(text, str) and text.strip() != ""
    status = d.get("status") or None
    if status is not None and status not in STATUSES:
        return f"unknown status {status!r}"
    if kind == "reply":
        if type(d.get("threadId")) is not int:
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


def describe_draft(d, threads):
    text = (d.get("text") or "").strip()
    quoted = "\n".join("      > " + line for line in text.splitlines()) if text else ""
    if d["kind"] == "reply":
        t = threads[d["threadId"]]
        info = thread_info(t, 0)
        first = t["comments"][0]
        head = (f"Reply to thread {t['id']} on {info['path']}"
                + (f" line {info['line']}" if info["line"] else "")
                + f" (started by {first['author']['displayName']})")
        if d.get("status"):
            head += f", set status to {d['status']}"
        return head + ("\n" + quoted if quoted else "")
    if d.get("path"):
        line, end = d.get("line"), d.get("endLine")
        spot = "" if not line else (f" lines {line}-{end}" if end else f" line {line}")
        where = f"{d['path']}{spot or ' (whole file)'} (iteration {d['iter']})"
    else:
        where = "the PR (general)"
    warn = "" if d.get("tid") or not d.get("path") else "  [no tracking id: may show detached in ADO]"
    return f"New comment on {where}{warn}\n{quoted}"


def post_main(args, collection, project, repo, pr_id, host):
    """Post drafted replies, comments and status changes, after showing them and asking."""
    try:
        data = json.loads(Path(args.post).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        sys.exit(f"Cannot read {args.post}: {e}")
    items = data.get("drafts") if isinstance(data, dict) else None
    if not isinstance(items, list):
        sys.exit(f"{args.post} is not a drafts file exported from review.html.")
    if data.get("pr") != pr_id or data.get("repo") not in (None, f"{project}/{repo}"):
        sys.exit(f"{args.post} is for PR {data.get('pr')} in {data.get('repo')}, "
                 f"not PR {pr_id} in {project}/{repo}.")
    pending = [d for d in items if not (isinstance(d, dict) and d.get("posted"))]
    problems = [f"Draft {n}: {check_draft(d)}" for n, d in enumerate(pending, 1) if check_draft(d)]
    if problems:
        sys.exit("\n".join(problems))
    if not pending:
        print("Nothing left to post.")
        return
    if not sys.stdin.isatty():
        sys.exit("Posting needs an interactive terminal so you can confirm.")

    pat = None if args.set_write_pat else (
        os.environ.get("ADO_PAT_WRITE") or load_pat(host + "#write")
        or os.environ.get("ADO_PAT") or load_pat(host))  # separate write token, else the main one
    if pat:
        source = "environment" if os.environ.get("ADO_PAT_WRITE") or (
            os.environ.get("ADO_PAT") and not load_pat(host + "#write")) else "saved"
    else:
        pat, source = obtain_pat(host + "#write", "ADO_PAT_WRITE",
                                 f"Write token (Code, Read & write) for {host}", True)
    api = Api(collection, project, repo, pat, args.api_version, host + "#write", source,
              "ADO_PAT_WRITE")
    threads = {t["id"]: t for t in api.json(f"pullRequests/{pr_id}/threads")["value"]}
    missing = [d["threadId"] for d in pending if d["kind"] == "reply" and d["threadId"] not in threads]
    if missing:
        sys.exit(f"Thread(s) not found on this PR: {missing}")

    print(f"\nAbout to post to PR {pr_id} ({project}/{repo}), as the owner of the write token:\n")
    for n, d in enumerate(pending, 1):
        print(f"{n}. {describe_draft(d, threads)}\n")
    if input(f"Post these {len(pending)} item(s)? Type 'yes' to continue: ").strip().lower() != "yes":
        sys.exit("Cancelled. Nothing was posted.")

    failed = 0
    for n, d in enumerate(pending, 1):
        try:
            post_draft(api, pr_id, d, threads)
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


def post_draft(api, pr_id, d, threads):
    if d["kind"] == "reply":
        tid = d["threadId"]
        commented = bool((d.get("text") or "").strip())
        if commented:
            root = threads[tid]["comments"][0]["id"]
            api.send("POST", f"pullRequests/{pr_id}/threads/{tid}/comments",
                     {"content": d["text"], "parentCommentId": root, "commentType": 1})
        if d.get("status"):
            try:
                api.send("PATCH", f"pullRequests/{pr_id}/threads/{tid}", {"status": d["status"]})
            except PostError as e:
                if not commented:
                    raise
                # the comment is already up: flag it so a retry does not post it twice
                err = PostError(f"comment posted, but the status change failed: {e}")
                err.partial = True
                raise err from e
        return
    body = {"comments": [{"parentCommentId": 0, "content": d["text"], "commentType": 1}],
            "status": "active"}
    if d.get("path"):
        body["threadContext"] = {"filePath": d["path"]}  # whole file unless a line is given
        if d.get("line"):
            line = d["line"]
            last = d.get("endLine") or line
            offset = d.get("endOffset") if type(d.get("endOffset")) is int else 2
            body["threadContext"].update({
                "rightFileStart": {"line": line, "offset": 1},
                "rightFileEnd": {"line": last, "offset": max(offset, 2)}})
        ctx = {"iterationContext": {"firstComparingIteration": 1,
                                    "secondComparingIteration": d["iter"]}}
        if d.get("tid"):
            ctx["changeTrackingId"] = d["tid"]
        body["pullRequestThreadContext"] = ctx
    api.send("POST", f"pullRequests/{pr_id}/threads", body)
