"""Saved settings: PATs (one per server) and named repos."""
import getpass
import json
import os
import sys
import urllib.parse
from pathlib import Path


_SETTINGS_FILES = ("tokens.json", "repos.json")


def _migrate_settings(old_dir, new_dir):
    files = [name for name in _SETTINGS_FILES if (old_dir / name).is_file()]
    if not files:
        return False
    try:
        new_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        for name in files:
            src, dst = old_dir / name, new_dir / name
            data = src.read_bytes()
            if name == "tokens.json":
                fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                os.chmod(dst, 0o600)
            else:
                dst.write_bytes(data)
    except OSError:
        return False
    print(f"Copied existing settings from {old_dir} to {new_dir}")
    return True


def config_dir():
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    new_dir = Path(base) / "pr_pull"
    old_dir = Path(base) / "ado_pr_pull"
    if not new_dir.exists() and old_dir.is_dir():
        if not _migrate_settings(old_dir, new_dir):
            if any((old_dir / name).is_file() for name in _SETTINGS_FILES):
                return old_dir
    return new_dir


def config_path():
    return config_dir() / "tokens.json"


def load_pat(host):
    try:
        return json.loads(config_path().read_text()).get(host)
    except (OSError, ValueError):
        return None


def save_pat(host, pat):
    path = config_path()
    try:
        tokens = json.loads(path.read_text())
    except (OSError, ValueError):
        tokens = {}
    tokens[host] = pat
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(tokens, f)
    os.chmod(path, 0o600)
    print(f"Saved PAT for {host} to {path}")


def repos_path():
    return config_path().with_name("repos.json")


def load_repos():
    try:
        cfg = json.loads(repos_path().read_text())
        return {"default": cfg.get("default"), "repos": dict(cfg.get("repos", {}))}
    except (OSError, ValueError, AttributeError):
        return {"default": None, "repos": {}}


def add_repo(name, url):
    """Save a repo URL (a PR URL is trimmed back to the repo) and make it the default."""
    u = urllib.parse.urlparse(url)
    parts = [p for p in u.path.split("/") if p]
    if "_git" not in parts or parts.index("_git") + 1 >= len(parts):
        sys.exit("That does not look like a repo URL (expected .../_git/<repo>).")
    repo_url = f"{u.scheme}://{u.netloc}/" + "/".join(parts[:parts.index("_git") + 2])
    cfg = load_repos()
    cfg["repos"][name] = repo_url
    cfg["default"] = name
    path = repos_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2))
    print(f"Saved repo '{name}' (now the default): {repo_url}")


def repo_url_for(name=None):
    cfg = load_repos()
    if name:
        if name not in cfg["repos"]:
            sys.exit(f"Unknown repo '{name}'. Saved: {', '.join(cfg['repos']) or 'none'}")
        return cfg["repos"][name]
    return cfg["repos"].get(cfg["default"])


def obtain_pat(key, env_var, label, force_new=False):
    """PAT from env var, saved copy or prompt. Returns (pat, source)."""
    if force_new:
        pat = getpass.getpass(f"{label}: ")
        save_pat(key, pat)
        return pat, "saved"
    if os.environ.get(env_var):
        return os.environ[env_var], "environment"
    if load_pat(key):
        return load_pat(key), "saved"
    pat, source = getpass.getpass(f"{label}: "), "prompt"
    if sys.stdin.isatty() and input("Save it for next time? [Y/n] ").strip().lower() in ("", "y", "yes"):
        save_pat(key, pat)
        source = "saved"
    return pat, source
