"""Common pull-request model and provider interface."""
from abc import ABC, abstractmethod
import contextlib


class AuthError(Exception):
    pass


class PostError(Exception):
    pass


# ---- common model constructors ----

def reviewer(*, name, vote, required=False):
    return {"name": name, "vote": vote, "required": bool(required)}


def pull_request(*, id, title, status, author, created, source, target,
                 merge_status="unknown", description="", head_commit="",
                 reviewers=None):
    return {
        "id": id,
        "title": title,
        "status": status,
        "author": author,
        "created": created,
        "source": source,
        "target": target,
        "merge_status": merge_status,
        "description": description or "",
        "head_commit": head_commit or "",
        "reviewers": list(reviewers or []),
    }


def iteration(*, id, created="", description="", base_commit="", commit="", found="", missing=False):
    """`found`: how a provider without a push list found this one; `missing`: its commit is gone."""
    return {
        "id": id,
        "created": created or "",
        "description": description or "",
        "base_commit": base_commit or "",
        "commit": commit or "",
        "found": found,
        "missing": missing,
    }


def changed_file(*, path, change, original_path=None, tracking_id=None):
    return {
        "path": path,
        "change": change,
        "original_path": original_path,
        "tracking_id": tracking_id,
    }


def comment(*, id, author, created, text):
    return {
        "id": id,
        "author": author,
        "created": created or "",
        "text": text,
    }


def thread(*, id, status, path="(general)", line=None, end_line=None,
           side=None, iter=0, comments=None, root_comment_id=None, root_author=""):
    return {
        "id": id,
        "status": status,
        "path": path or "(general)",
        "line": line,
        "end_line": end_line,
        "side": side,
        "iter": iter,
        "comments": list(comments or []),
        "root_comment_id": root_comment_id,
        "root_author": root_author or "",
    }


def build(*, id, number="", iter=None, status="", result="", pipeline="", url=""):
    return {
        "id": id,
        "number": number or "",
        "iter": iter,
        "status": status or "",
        "result": result or status or "",
        "pipeline": pipeline or "",
        "url": url or "",
    }


def file_history(*, days, branch, web, files):
    return {"days": days, "branch": branch, "web": web, "files": files}


PROVIDER_META = {
    "ado": {
        "name": "ado",
        "label": "Azure DevOps",
        "request": "PR",
        "request_full": "Pull request",
        "iter": "iteration",
        "iters": "iterations",
        "iter_short": "Iter",
        "reviewers_label": "Reviewers",
        "changes_label": "votes",
        "open_status": "active",
        "open_label": "active",
        "statuses": [
            ["fixed", "Resolved"],
            ["wontFix", "Won't fix"],
            ["closed", "Closed"],
            ["byDesign", "By design"],
            ["active", "Active"],
            ["pending", "Pending"],
        ],
        "separate_write_token": True,
        "history_url_style": "ado",
        "open_pr_states": ["active"],
        "token_hint": "Posting needs a token with Code (Read & write). It is sent only to your own ADO server, via this local page.",
        "build_hint": "No static analysis builds were found, or the PAT needs Build (Read)",
    },
    "gitlab": {
        "name": "gitlab",
        "label": "GitLab",
        "request": "MR",
        "request_full": "Merge request",
        "iter": "version",
        "iters": "versions",
        "iter_short": "Ver",
        "reviewers_label": "Approvals",
        "changes_label": "approvals",
        "open_status": "unresolved",
        "open_label": "unresolved",
        "statuses": [
            ["resolved", "Resolved"],
            ["unresolved", "Unresolved"],
        ],
        "separate_write_token": False,
        "history_url_style": "gitlab",
        "open_pr_states": ["opened"],
        "token_hint": "Posting needs a GitLab access token with api scope. It is sent only to your GitLab server, via this local page.",
        "build_hint": "No static analysis pipelines were found, or the token needs read_api or api scope",
    },
    "github": {
        "name": "github",
        "label": "GitHub",
        "request": "PR",
        "request_full": "Pull request",
        "iter": "iteration",
        "iters": "iterations",
        "iter_short": "Iter",
        "reviewers_label": "Reviews",
        "changes_label": "reviews",
        "open_status": "unresolved",
        "open_label": "unresolved",
        "statuses": [
            ["resolved", "Resolved"],
            ["unresolved", "Unresolved"],
        ],
        "separate_write_token": False,
        "history_url_style": "github",
        "open_pr_states": ["open", "draft"],
        "token_hint": "Posting needs a GitHub token with repo scope (or pull requests write). It is sent only to GitHub, via this local page.",
        "build_hint": "No static analysis workflow runs were found, or the token lacks actions or checks read access",
    },
}


def provider_meta(name="ado"):
    """Display wording, thread statuses and URL styles for a provider."""
    key = name if name in PROVIDER_META else "ado"
    base = PROVIDER_META[key]
    return {**base, "statuses": [list(pair) for pair in base["statuses"]],
            "open_pr_states": list(base["open_pr_states"])}


# ---- provider interface ----

class Provider(ABC):
    """Interface implemented by each hosting platform (ADO, GitLab, GitHub)."""

    name = ""
    repo_label = ""
    valid_statuses = frozenset()
    supports_tracking_id = False
    string_thread_ids = False

    @abstractmethod
    def get_pr(self, pr_id):
        """Return a common-model pull_request dict."""

    @abstractmethod
    def list_iterations(self, pr_id):
        """Return a list of common-model iteration dicts in order."""

    @abstractmethod
    def list_changes(self, pr_id, iteration_id, compare_to=None, *, warn_skipped=False):
        """Return a list of common-model changed_file dicts for an iteration."""

    @abstractmethod
    def read_file(self, path, commit):
        """Return raw bytes for `path` at `commit`, or None if absent."""

    @abstractmethod
    def list_threads(self, pr_id, latest_iter=0):
        """Return visible common-model thread dicts for the PR."""

    @abstractmethod
    def post_comment(self, pr_id, draft):
        """Post a new comment thread from a validated draft dict."""

    @abstractmethod
    def post_reply(self, pr_id, thread_obj, text):
        """Post a reply to an existing common-model thread dict."""

    @abstractmethod
    def set_thread_status(self, pr_id, thread_id, status):
        """Update the status of an existing thread."""

    @abstractmethod
    def list_builds(self, pr_id, pr, iterations, limit=20):
        """Return common-model build dicts for recent PR pipeline runs."""

    @abstractmethod
    def build_findings(self, build_obj, opts, outdir):
        """Return raw (unmapped) finding dicts for one build."""

    @abstractmethod
    def build_info(self, build_obj):
        """Return {'steps': [...], 'artifacts': [...]} describing what a build publishes."""

    @abstractmethod
    def file_history(self, paths, branch, days=90, cap=40):
        """Return a common-model file_history dict, or None if unavailable."""

    def raw_pr(self, pr):
        """Raw provider JSON for pr.json (defaults to the common model)."""
        return pr

    def raw_threads(self, threads):
        """Raw provider JSON for threads.json (defaults to the common model)."""
        return threads

    @contextlib.contextmanager
    def soft_auth(self):
        """While active, auth refusals must not prompt for or replace saved tokens."""
        yield

    @contextlib.contextmanager
    def post_session(self, pr_id):
        """Optional batch context around posting multiple drafts to avoid redundant lookups."""
        yield

    def set_web_mode(self):
        """Switch to non-interactive web mode so rejected tokens raise PostError."""

    def default_write_provider(self):
        """Return a write-capable Provider if a token is available, else None."""
        return None

    def with_write_token(self, token, *, remember=False, verify_pr_id=None):
        """Return a write-capable Provider using `token`, optionally verifying and saving it."""
        raise PostError("Setting a write token is not supported for this provider.")
