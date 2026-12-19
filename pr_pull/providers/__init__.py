"""Provider registry and common model exports."""
from .ado import AdoProvider, normalize_repo_url as _ado_normalize_repo_url
from .base import (
    AuthError,
    PROVIDER_META,
    PostError,
    Provider,
    build,
    changed_file,
    comment,
    file_history,
    iteration,
    provider_meta,
    pull_request,
    reviewer,
    thread,
)
from .github import (
    GitHubApi,
    GitHubProvider,
    is_github_url,
    normalize_repo_url as _github_normalize_repo_url,
)
from .gitlab import (
    GitLabApi,
    GitLabProvider,
    is_gitlab_url,
    normalize_repo_url as _gitlab_normalize_repo_url,
)


def provider_class_for(target, base_repo=None):
    """Return the Provider class matching `target` (or `base_repo` when `target` is a bare number)."""
    url = base_repo if (target or "").isdigit() else target
    if is_github_url(url):
        return GitHubProvider
    if is_gitlab_url(url):
        return GitLabProvider
    return AdoProvider


def normalize_repo_url(url):
    """Normalize a repository or PR/MR URL for whichever provider handles it."""
    if is_github_url(url):
        return _github_normalize_repo_url(url)
    if is_gitlab_url(url):
        return _gitlab_normalize_repo_url(url)
    return _ado_normalize_repo_url(url)


def as_provider(obj, repo_label=None):
    """Return `obj` if it is already a Provider, else wrap a low-level provider Api."""
    if isinstance(obj, Provider):
        return obj
    if isinstance(obj, GitHubApi):
        return GitHubProvider(obj, repo_label=repo_label)
    if isinstance(obj, GitLabApi):
        return GitLabProvider(obj, repo_label=repo_label)
    return AdoProvider(obj, repo_label=repo_label)


def open_provider(target, base_repo=None, *, api_version="5.0", force_new_pat=False, write=False):
    """Open the appropriate Provider for `target`. Returns (provider, pr_id)."""
    cls = provider_class_for(target, base_repo)
    return cls.open(target, base_repo, api_version=api_version,
                    force_new_pat=force_new_pat, write=write)


def target_info(target, base_repo=None):
    """Parse `target` without authenticating. Returns (pr_id, repo_label)."""
    cls = provider_class_for(target, base_repo)
    return cls.target_info(target, base_repo)


def set_provider_pat(base_repo, *, write=False):
    """Prompt for and save a token for `base_repo`."""
    if is_github_url(base_repo):
        cls = GitHubProvider
    elif is_gitlab_url(base_repo):
        cls = GitLabProvider
    else:
        cls = AdoProvider
    return cls.set_pat_for_repo(base_repo, write=write)


__all__ = [
    "AdoProvider",
    "AuthError",
    "GitHubApi",
    "GitHubProvider",
    "GitLabApi",
    "GitLabProvider",
    "PROVIDER_META",
    "PostError",
    "Provider",
    "as_provider",
    "build",
    "changed_file",
    "comment",
    "file_history",
    "is_github_url",
    "is_gitlab_url",
    "iteration",
    "normalize_repo_url",
    "open_provider",
    "provider_class_for",
    "provider_meta",
    "pull_request",
    "reviewer",
    "set_provider_pat",
    "target_info",
    "thread",
]
