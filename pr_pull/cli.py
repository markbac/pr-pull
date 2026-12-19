"""Pull a pull or merge request (Azure DevOps Server, github.com, gitlab.com): details, changed files and comments.

Usage:
    python pr_pull.py <PR/MR URL or number> [-o OUTDIR] [--keep-history] [--api-version 5.0]
    python pr_pull.py --set-pat        # first-time setup, or replace the saved token
    python pr_pull.py --add-repo NAME <repo or PR/MR URL>   # save a repo, make it the default
    python pr_pull.py 123 --repo NAME  # bare number against a saved repo
    python pr_pull.py --list-repos
    python pr_pull.py 123 --analysis      # include static analysis findings from the pipeline
    python pr_pull.py 123 --analysis-info # show active analysis config and pipeline outputs, then exit
    python pr_pull.py 123 --cstdcheck     # run built-in C coding standards checks (implies --versions)
    python pr_pull.py 123 --cstdcheck-config FILE  # custom .cstdcheck.yml or JSON config
    python pr_pull.py --print-cstdcheck-config     # print the default commented .cstdcheck.yml
    python pr_pull.py 123 --serve         # local web UI: browse, comment, post, then quit
    python pr_pull.py 123 --versions   # also the original, each iteration, and diffs
    python pr_pull.py 123 --html       # as --versions, plus review.html viewer
    python pr_pull.py 123 --post drafts.json   # post replies/comments drafted in the viewer

A full PR/MR URL always works for any repo (provider is chosen from the URL host). A bare
number uses the default saved repo (save one with --add-repo).
Authentication:
  - Azure DevOps Server: ADO_PAT env var, else saved PAT (--set-pat), else prompt.
    Optional separate write token via ADO_PAT_WRITE or --set-write-pat.
  - GitHub (github.com): GITHUB_TOKEN env var, else `gh auth token`, else saved token, else prompt.
  - GitLab (gitlab.com): GITLAB_TOKEN env var, else `glab`, else saved token, else prompt.
  Nothing is saved when an environment variable or CLI supplies the token. Standard library only.
"""
import argparse
import platform
import re
from datetime import datetime
from pathlib import Path

from . import __date__, __version__, cstdcheck, update
from .analysis import AnalysisConfigError, info, make_analysis_opts
from .analysis_config import load_config_file
from .config import add_repo, load_repos, repo_url_for
from .insight import detect_analysers, with_local
from .post import post_main
from .providers import open_provider, set_provider_pat
from .pull import combined_local, pull
from .server import serve
from .viewer import write_html

DOCS_BASE = "https://github.com/markbac/pr-pull/blob/main/docs"

HELP_EPILOG = f"""Examples:
  python pr_pull.py <PR/MR URL> --serve            Pull and open the local web reviewer
  python pr_pull.py <PR/MR URL> --html             Pull and write offline review.html
  python pr_pull.py --add-repo NAME <repo URL>     Save a repo shortcut and make it default
  python pr_pull.py 123 --repo NAME --serve        Review a bare PR/MR number on a saved repo
  python pr_pull.py 123 --analysis-info            Inspect active analysis config and pipeline outputs
  python pr_pull.py 123 --cstdcheck --serve        Run built-in C coding standards checks
  python pr_pull.py 123 --post drafts.json         Post exported review drafts upstream
  python pr_pull.py --tools                        Show pr_pull, Python and detected analyser versions

Environment variables:
  ADO_PAT             Azure DevOps read token (fallback: saved token via --set-pat)
  ADO_PAT_WRITE       Optional separate Azure DevOps write token for posting comments
  GITHUB_TOKEN        GitHub token (fallback: gh auth token, then saved token)
  GITLAB_TOKEN        GitLab token (fallback: glab, then saved token)
  PR_PULL_NO_INSTALL  Set to 1 to suppress the optional-tools install prompt on first run

Configuration files:
  .pr_pull.json       Pipeline static analysis and local Python/Markdown/cstdcheck settings
                      (repo base commit, user settings folder, or --analysis-config)
  .cstdcheck.yml      C coding standards rules (repo base commit, user settings folder,
                      or --cstdcheck-config; run --print-cstdcheck-config for a template)

Documentation:
  User guide:         docs/user-guide.md   ({DOCS_BASE}/user-guide.md)
  Architecture:       docs/architecture.md ({DOCS_BASE}/architecture.md)
"""


def format_tools_report(analysers=None):
    """Return a multi-line summary of pr_pull, Python, built-in checks and optional analysers."""
    items = detect_analysers() if analysers is None else analysers
    lines = [
        f"pr_pull {__version__} ({__date__})",
        f"Python {platform.python_version()}",
        "",
        "Built-in analysers:",
        "  - Built-in checks: C, Python, Markdown and general review rules (included)",
        "  - cstdcheck: C coding standards checker, opt-in (included)",
        "",
        "Optional external analysers (invoked as separate programs only):",
    ]
    for item in items:
        ver = item["version"] or "unknown" if item.get("available") else "not installed"
        lines.append(f"  - {item['name']}: {ver} [{item['licence']}] - {item['purpose']}")
    return "\n".join(lines)


def build_parser():
    ap = argparse.ArgumentParser(
        prog="pr_pull",
        description=__doc__.splitlines()[0],
        epilog=HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("pr", nargs="?", help="pull/merge request URL, or a bare number for a saved repo")

    g_repos = ap.add_argument_group("Repos and tokens")
    g_repos.add_argument("--add-repo", nargs=2, metavar=("NAME", "URL"),
                         help="save a repo under a short name and make it the default")
    g_repos.add_argument("--repo", metavar="NAME",
                         help="saved repo to use when giving a bare PR/MR number")
    g_repos.add_argument("--list-repos", action="store_true", help="show saved repos")
    g_repos.add_argument("--set-pat", action="store_true",
                         help="enter and save a token (first-time setup or replacement)")
    g_repos.add_argument("--set-write-pat", action="store_true",
                         help="enter and save the Azure DevOps write PAT used by --post "
                              "(GitHub and GitLab reuse the main token with confirmation)")
    g_repos.add_argument("--api-version", default="5.0",
                         help="Azure DevOps API version: 5.0/5.1 for Server 2019, 6.0 for 2020, 7.0 for 2022+")

    g_pull = ap.add_argument_group("Pull")
    g_pull.add_argument("-o", "--out", help="output directory (default pr-<id>)")
    g_pull.add_argument("--versions", action="store_true",
                        help="also save the original files, each iteration's changed files, "
                             "and diffs between steps (more API calls)")
    g_pull.add_argument("--keep-history", action="store_true",
                        help="write each run to <outdir>/<timestamp>/ instead of "
                             "replacing the previous snapshot")

    g_view = ap.add_argument_group("Viewer and server")
    g_view.add_argument("--html", action="store_true",
                        help="also write review.html, an offline viewer for diffs between "
                             "versions with comments in place (implies --versions)")
    g_view.add_argument("--serve", action="store_true",
                        help="start a local web page (127.0.0.1) to browse the PR, draft comments "
                             "and post them upstream; stop with Ctrl+C or Quit in the page")
    g_view.add_argument("--port", type=int, default=8765,
                        help="port for --serve (default 8765, next free one if busy)")
    g_view.add_argument("--no-open", action="store_true",
                        help="with --serve, do not open the browser automatically")

    g_an = ap.add_argument_group("Static analysis")
    g_an.add_argument("--analysis", action="store_true",
                      help="read static analysis findings from the PR's pipeline runs (build "
                           "warnings and report artifacts); now the default, needs Build (Read)")
    g_an.add_argument("--no-analysis", action="store_true",
                      help="skip static analysis findings")
    g_an.add_argument("--analysis-config", metavar="FILE",
                      help="JSON config file for static analysis (default: .pr_pull.json in repo "
                           "or settings folder)")
    g_an.add_argument("--analysis-step", metavar="REGEX",
                      help="only build warnings from pipeline steps whose name matches "
                           "(overrides config file)")
    g_an.add_argument("--analysis-artifact", metavar="REGEX", default=None,
                      help="download build artifacts whose name matches (overrides config file; "
                           "default: analysis/lint/sarif/cppcheck/misra... names)")
    g_an.add_argument("--analysis-info", action="store_true",
                      help="show the active analysis config, pipeline outputs and local analysers, "
                           "then exit")

    g_local = ap.add_argument_group("Local checks")
    g_local.add_argument("--cstdcheck", action="store_true",
                         help="run the built-in C coding standards checker on .c and .h files "
                              "(implies --versions; also runs automatically when configured in "
                              ".cstdcheck.yml or .pr_pull.json)")
    g_local.add_argument("--cstdcheck-config", metavar="FILE",
                         help="YAML (.cstdcheck.yml) or JSON config file for cstdcheck "
                              "(implies --cstdcheck and --versions)")
    g_local.add_argument("--print-cstdcheck-config", action="store_true",
                         help="print the default commented .cstdcheck.yml configuration and exit")

    g_post = ap.add_argument_group("Posting")
    g_post.add_argument("--post", metavar="FILE",
                        help="post the replies, comments and status changes in a drafts file "
                             "exported from review.html (asks for confirmation first)")

    g_maint = ap.add_argument_group("Maintenance")
    g_maint.add_argument("--version", action="store_true",
                         help="show pr_pull version and date (combine with --verbose for Python and analyser versions)")
    g_maint.add_argument("-v", "--verbose", action="store_true",
                         help="with --version, also show Python and detected external analyser versions")
    g_maint.add_argument("--tools", action="store_true",
                         help="show pr_pull version, Python version and detected optional analysers, then exit")
    g_maint.add_argument("--install-tools", action="store_true",
                         help="pip install the optional analysers (lizard, flawfinder, ruff) for the current user")
    g_maint.add_argument("--update", action="store_true",
                         help="update this tool with git pull (only if it was installed by cloning)")
    g_maint.add_argument("--no-update-check", action="store_true",
                         help="do not look for a newer version at start up")
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)

    if args.version:
        if args.verbose:
            print(format_tools_report())
        else:
            print(f"pr_pull {__version__} ({__date__})")
        return
    if args.tools:
        print(format_tools_report())
        return
    if args.print_cstdcheck_config:
        print(cstdcheck.format_default_config(), end="")
        return
    if args.install_tools:
        raise SystemExit(update.install_tools())
    if args.add_repo:
        add_repo(*args.add_repo)
    if args.list_repos:
        cfg = load_repos()
        for name, url in cfg["repos"].items():
            print(f"{'*' if name == cfg['default'] else ' '} {name}: {url}")
        if not cfg["repos"]:
            print("No saved repos. Add one with --add-repo NAME <repo or PR URL>.")
        return

    base = repo_url_for(args.repo)
    if not args.pr:
        if not base:
            if args.set_pat or args.set_write_pat:
                ap.error("no repo saved to take the server from: give a PR or repo URL as well, "
                         "or use --add-repo NAME <URL> first")
            ap.error("give a pull request URL or number, or save a repo with --add-repo NAME <URL>")
        if args.set_pat:
            set_provider_pat(base, write=False)
        if args.set_write_pat:
            set_provider_pat(base, write=True)
        if not (args.set_pat or args.set_write_pat or args.add_repo):
            ap.error("give a pull request URL or number, or use --set-pat")
        return

    print(f"pr_pull {__version__} ({__date__})")
    if args.update:
        ok, message = update.update()
        print(message)
        raise SystemExit(0 if ok else 1)
    if not args.no_update_check and (note := update.notice()):
        print(note)
    if args.post:
        post_main(args, args.pr, base)
        return
    provider, pr_id = open_provider(args.pr, base, api_version=args.api_version,
                                    force_new_pat=args.set_pat)

    step_re = artifact_re = None
    if not args.no_analysis or args.analysis_info:
        try:
            if args.analysis_config:
                load_config_file(args.analysis_config)
            step_re = re.compile(args.analysis_step) if args.analysis_step else None
            artifact_re = re.compile(args.analysis_artifact) if args.analysis_artifact else None
        except (AnalysisConfigError, re.error) as e:
            ap.error(str(e))

    analysis = None if args.no_analysis else make_analysis_opts(
        config_path=args.analysis_config, step=step_re, artifact=artifact_re)

    if args.analysis_info:
        info_opts = analysis or make_analysis_opts(
            config_path=args.analysis_config, step=step_re, artifact=artifact_re)
        info(provider, provider.get_pr(pr_id), pr_id, provider.list_iterations(pr_id), info_opts)
        return

    if args.cstdcheck_config:
        try:
            cstdcheck.load_config_file(args.cstdcheck_config)
        except cstdcheck.ConfigError as e:
            ap.error(str(e))
    cstdcheck_opts = {
        "enabled": bool(args.cstdcheck or args.cstdcheck_config),
        "config_path": args.cstdcheck_config,
        "analysis_config_path": args.analysis_config,
    }

    out = Path(args.out or f"pr-{pr_id}")
    if args.keep_history:
        out = out / datetime.now().strftime("%Y%m%d-%H%M%S")
    bundle = pull(provider, pr_id, out,
                  args.versions or args.html or args.serve or cstdcheck_opts["enabled"],
                  analysis, cstdcheck_opts=cstdcheck_opts)
    if args.html:
        write_html(out, bundle["pr"], bundle["iterations"], bundle["entries"],
                   bundle["history"], bundle["views"], provider.repo_label,
                   with_local(bundle.get("analysis"), combined_local(bundle)), bundle.get("stats"),
                   provider=provider.name or "ado", about=bundle.get("about"))
    if args.serve:
        serve(provider, pr_id, out, bundle, args.port, not args.no_open, analysis,
              cstdcheck_opts=cstdcheck_opts)
