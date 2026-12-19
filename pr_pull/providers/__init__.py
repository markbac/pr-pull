"""Provider registry and common model exports."""
from .ado import AdoProvider, normalize_repo_url
from .base import (
    AuthError,
    PostError,
    Provider,
    build,
    changed_file,
    comment,
    file_history,
    iteration,
    pull_request,
    reviewer,
    thread,
)


def as_provider(obj, repo_label=None):
    """Return `obj` if it is already a Provider, else wrap a legacy ADO Api."""
    if isinstance(obj, Provider):
        return obj
    return AdoProvider(obj, repo_label=repo_label)


def open_provider(target, base_repo=None, *, api_version="5.0", force_new_pat=False, write=False):
    """Open the appropriate Provider for `target`. Returns (provider, pr_id)."""
    return AdoProvider.open(target, base_repo, api_version=api_version,
                            force_new_pat=force_new_pat, write=write)


def target_info(target, base_repo=None):
    """Parse `target` without authenticating. Returns (pr_id, repo_label)."""
    return AdoProvider.target_info(target, base_repo)


def set_provider_pat(base_repo, *, write=False):
    """Prompt for and save a PAT for `base_repo`."""
    return AdoProvider.set_pat_for_repo(base_repo, write=write)


__all__ = [
    "AdoProvider",
    "AuthError",
    "PostError",
    "Provider",
    "as_provider",
    "build",
    "changed_file",
    "comment",
    "file_history",
    "iteration",
    "normalize_repo_url",
    "open_provider",
    "pull_request",
    "reviewer",
    "set_provider_pat",
    "target_info",
    "thread",
]
