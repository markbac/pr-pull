"""Update check for a tool that was installed by cloning its git repository.

Nothing is changed unless you ask for it with --update, and nothing is stored: git uses your own
git credentials. A copy installed from a zip (no .git folder) simply skips all of this."""
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _git(*args, timeout=15):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True,
                          timeout=timeout, check=False)


def is_checkout():
    return (ROOT / ".git").exists()


def commits_behind():
    """Number of upstream commits not yet here, or None if it cannot be told."""
    if not is_checkout():
        return None
    try:
        if _git("fetch", "--quiet", timeout=8).returncode != 0:
            return None
        out = _git("rev-list", "--count", "HEAD..@{u}")
        return int(out.stdout.strip()) if out.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def notice():
    behind = commits_behind()
    if behind:
        return (f"A newer version is available ({behind} new commit{'s' if behind > 1 else ''}). "
                "Update with:  python pr_pull.py --update")
    return None


def update():
    """Fast-forward to the latest version. Returns (ok, message)."""
    if not is_checkout():
        return False, ("This copy was not installed with git, so it cannot update itself. "
                       "Clone the repository, or download the latest zip.")
    try:
        r = _git("pull", "--ff-only", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"git failed: {e}"
    text = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        return False, text + "\nThe update was not applied. Your local changes, if any, are untouched."
    return True, text


OPTIONAL_TOOLS = ("lizard", "flawfinder", "ruff")


def missing_tools():
    return [t for t in OPTIONAL_TOOLS if shutil.which(t) is None and importlib.util.find_spec(t) is None]


def install_tools():
    """pip install the optional analysers for the current user. Returns an exit code."""
    need = missing_tools()
    if not need:
        print(", ".join(OPTIONAL_TOOLS[:-1]) + " and " + OPTIONAL_TOOLS[-1] + " are already installed.")
        return 0
    print("Installing " + ", ".join(need) + " with pip (current user only) ...")
    try:
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--user", "--quiet", *need], check=False)
    except OSError as e:
        print(f"Could not run pip: {e}")
        return 1
    if r.returncode:
        print("The install did not work (offline, blocked by a proxy, or pip is missing). Continuing without them.")
    return r.returncode
