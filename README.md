# pr_pull

Review pull and merge requests on **Azure DevOps Server**, **GitHub (`github.com`)** and **GitLab (`gitlab.com`)** locally. Standard library Python 3.9+, no installs.

**[User Guide (with screenshots)](docs/user-guide.md)** · **[Architecture](docs/architecture.md)**

![Side-by-side diff view in pr_pull showing word highlights, an inline static analysis finding, and an inline comment thread](docs/images/diff-view.png)

## Quick start

The provider is chosen automatically from the URL's host. `--add-repo` accepts Azure DevOps, GitHub and GitLab URLs (a PR/MR URL is trimmed back to the repository):

```powershell
.\pr_pull.ps1 --add-repo ado-repo "https://<server>/tfs/<collection>/<project>/_git/<repo>"
.\pr_pull.ps1 --add-repo gh-repo  "https://github.com/<owner>/<repo>"
.\pr_pull.ps1 --add-repo gl-repo  "https://gitlab.com/<group>/<project>"
```

**With the other dev tools:** [devtools-installer](https://github.com/markbac/devtools-installer) installs and updates pr-pull on a Windows dev PC, in WSL or in a Windows folder, together with groma, codelens, techwright and the rest.

### Authentication

- **Azure DevOps Server:** uses `ADO_PAT` if set, else the saved PAT (`.\pr_pull.ps1 --set-pat`), else prompts. Needs Code (Read), plus Code (Read & write) to post comments (optional separate `ADO_PAT_WRITE` / `--set-write-pat`) and Build (Read) for static analysis.
- **GitHub (`github.com`):** uses `GITHUB_TOKEN` if set, else `gh auth token`, else a saved token, else prompts.
- **GitLab (`gitlab.com`):** uses `GITLAB_TOKEN` if set, else `glab`, else a saved token, else prompts.

Environment variables always take priority over `gh` / `glab` so you can pass a read-only token for pulling. Nothing is saved to disk when an environment variable or CLI supplies the token.

There is no separate write token on GitHub or GitLab: the explicit confirmation step before posting (`--post` and in `--serve`) remains the guard against accidental comments.

## Provider notes

- **GitHub iterations:** an iteration is one push, also across a force-push. GitHub has no list of pushes, so they are worked out from force-push events and `pull_request` workflow runs. Where neither exists, each commit is an iteration. The Overview and `summary.md` show how each one was found.
- **GitLab versions:** iterations are the merge request's diff versions in chronological order. Approvals are shown in place of votes.

## Use

```powershell
.\pr_pull.ps1 12345 --serve     # local web UI: browse, comment, post, then quit
.\pr_pull.ps1 12345 --html      # offline review.html
.\pr_pull.ps1 --tools           # show pr_pull, Python and detected analyser versions
.\pr_pull.ps1 --help            # grouped options, examples, env vars and config files
```

## What it does

- **Side-by-side and unified diffs** across the original base and every iteration, version, or commit, with whitespace ignoring, C-like reformatting detection, syntax highlighting, and word highlights
- **Inline comments and safe posting:** view threads in place, draft replies, resolve/set status (matched to each provider), add new line/file/general comments, and post after explicit confirmation
- **Static analysis:** combines CI pipeline warnings, Check Run annotations, and artifacts (SARIF, cppcheck XML, GCC/MSVC/IAR text, C-STAT diff reports, GitLab Code Quality) with built-in C/Python/Markdown checks, built-in `cstdcheck`, and optional `ruff`, `mypy`/`pyright`/`ty`, `pymarkdownlnt`/`markdownlint-cli2`, `cppcheck`, `flawfinder`, and `lizard`. Findings that include a suggestion display a "Suggestion:" line and pre-fill it when you click **Comment**.
- **Review aids:** churn, complexity, target-branch file history, a "where to look first" ranking, an editable review checklist with automatic hints, rule-based suggested comments, full PR/MR search (`/`), Markdown summary export, an **About** view (tool/Python/analyser versions and config sources), and an in-app `?` help panel
- **Live updates (`--serve`):** watch for new pushes, comments, and reviews/approvals and pull updates in place without losing drafts or review progress
- **Accessible light & dark UI:** follows your system theme with WCAG AA contrast

See the **[User Guide](docs/user-guide.md)** for a full walkthrough with screenshots (including dark mode, static analysis, suggestions, search, and drafts), and **[Architecture](docs/architecture.md)** for system design, provider internals, and the security model.

## Settings and secrets

Nothing server-specific, no token and no repo is stored in this repository or in the code. Settings
live in `%APPDATA%\pr_pull\` on Windows (or `~/.config/pr_pull/` on macOS/Linux) as `tokens.json` and `repos.json`; an existing `ado_pr_pull` folder is copied across automatically on first run. Saved tokens are plain text protected
by your user profile permissions only, so use a short-lived, narrowly scoped token, or supply
`ADO_PAT` / `GITHUB_TOKEN` / `GITLAB_TOKEN` (or `gh` / `glab`) so nothing is saved.

## Layout

- `pr_pull.py`, `pr_pull.ps1`: launchers
- `pr_pull/`: the package (`providers/{base,ado,gitlab,github}`, `api`, `config`, `pull`, `versions`, `progress`, `analysis`, `analysis_config`, `cstdcheck`, `insight`, `report`, `post`, `server`, `viewer`, `update`)
- `pr_pull/viewer/`: page template, stylesheet and numbered JavaScript parts, assembled into one page
- `docs/`: [User Guide](docs/user-guide.md), [Architecture](docs/architecture.md), and screenshots (`docs/images/`)
- `tests/`: unit and end-to-end tests against fake Azure DevOps, GitHub and GitLab servers

## Tests

```powershell
python -m unittest discover -s tests -t .
```

Standard library only. The JavaScript syntax test runs if `node` is installed. A secrets scan fails if
a PAT-shaped string, a real server name or a saved settings file ends up in the tree.


## Staying up to date

- Start-up prints the version and date. If you installed by cloning the repository, it also does a quick `git fetch` and tells you when a newer version exists. Nothing is changed or stored.
- Update with `python pr_pull.py --update` (a fast-forward `git pull`, using your own git credentials).
- A copy from a zip cannot update itself. Clone the repository instead if you want this.
- `--no-update-check` skips the start-up check (it is also skipped quietly if git or the network is unavailable).

## Reformatting

The viewer has an "Ignore reformatting" box (on by default, C-like files). A block of changed lines whose tokens are identical, such as an initialiser split over several lines, is shown grey instead of as a change, and is left out of churn and "changed lines" for analysis. Changed comments and values are never hidden.

## Review checklist, search and summary

- The Overview has a review checklist (editable, with automatic hints), a risky-areas list (security, boot or linker, build or pipeline and config files, plus simple secret-like patterns in added lines), a "still to review" list and a notes box. Ticks and notes stay in your browser, per PR. "Save as my default" reuses your list for other PRs.
- Each file in the sidebar has a tick box, and a progress bar shows how much is reviewed.
- "Download summary (.md)" or "Copy summary" produces a markdown review summary: checklist, notes, risky areas, open threads, your drafts, new findings and a per-file table.
- Search (press `/`) looks through the PR's files (latest, original or both) and through comments and drafts. Plain text or regex. Click a result to jump to the line.
- "Word highlights" marks the changed words inside a changed line. It can be switched off from the Display bar.

## Look and feel

The viewer uses the Neutralino UI kit, the look shared by the author's other tools: the ◐ button chooses light or dark (or follows the system), colour scheme and spacing, remembered in that browser, and the mark in the top-right corner shows the version. On a narrow screen the file list opens from ☰. Text meets WCAG AA contrast (checked in both modes), severity is shown by a labelled badge as well as colour, and added or removed lines carry a coloured edge as well as a tint. The Compare and Display controls dim when no file is open because they only apply to a file's diff.

## Suggested comments

The Suggestions page lists rule-based prompts for the reviewer, each with ready-to-edit wording that you can add to your drafts, or dismiss. Nothing is sent anywhere and no AI service is used.

- On added lines: TODO or FIXME markers, hard-coded URLs and IP addresses, commented-out code, debug output (`printf`, `print`), and dynamic allocation in C.
- Per file: formatting-only changes, functions of complexity 15 or more that got worse, heavily reworked files, and changed declarations in headers.
- Per PR: comment threads whose lines have not changed since they were raised, no test files changed, and very large PRs.

Dismissals and added suggestions are remembered per PR in your browser. The rules are in `viewer/10d_suggest.js`.

## Optional analysers (run when installed)

Alongside the built-in checks, the tool runs these on the latest version of the changed files if it can find them. They are never bundled, and a missing one is skipped with a one-line note.

- `pip install lizard` (MIT): functions with complexity of 15 or more (30 or more is High), 150 or more lines of code, or 8 or more parameters, in C, C++ and Python. A function counts as new in this PR if any of its lines were added.
- `pip install flawfinder` (GPL-2): risky C and C++ calls such as `strcpy` and `sprintf`, with CWE numbers. Level 4 and 5 are High, level 3 is Medium, level 2 is Low.
- `pip install ruff` (MIT): Python linting (`E`, `W`, `F`, `I`, `UP`, `B`, `S`, `SIM`, with `S101` ignored by default) and formatting checks (`ruff-format`), read-only with safe base-commit `ruff.toml`, `.ruff.toml` or `pyproject.toml` `[tool.ruff]` support.
- `mypy` / `pyright` / `ty`: optional Python type checking when installed on `PATH` (changed files only; base `[tool.mypy]` tables with `plugins` are ignored).
- `cppcheck` (GPL-3): C and C++ static analysis on `.c`, `.cc` and `.cpp` files (`--enable=warning,style,portability --inline-suppr`) when installed on `PATH`.
- **Built-in checks (stdlib, always available):** Python syntax (`LOCAL-PY-SYNTAX`), bare `except:` (`LOCAL-PY-BARE-EXCEPT`) and AST complexity; C banned functions (`LOCAL-BANNED-FUNC`) and approximate complexity; cross-language tabs, trailing whitespace, long lines and TODO markers; and Markdown validation (`MD-H1`, `MD-HLEVEL`, `MD-FENCE`, `MD-UNCLOSED`, `MD-WS`, `MD-FRONTMATTER`, `MD-LINK`), plus optional `pymarkdownlnt` / `markdownlint-cli2`. Configure Python and Markdown local checks under the optional `"local"` section of `.pr_pull.json`.

`pr_pull.ps1` installs lizard, flawfinder and ruff for the current user the first time it runs (`pip install --user`), and carries on without them if that fails. Set `PR_PULL_NO_INSTALL=1` (or `ADO_PR_PULL_NO_INSTALL=1`) to stop it trying. From Python, `python pr_pull.py --install-tools` does the same.

Their findings appear on the Analysis page under their own tool names (with the detected tool version recorded in each finding source, `summary.md`, and exported summaries), with Category, Severity, "new in this PR" filters, and a "Suggestion:" line (pre-filled into drafts when you click **Comment**) where available. Run `python pr_pull.py --tools` (or `--version --verbose`) to see which analysers are installed, their versions, and their licences; `--analysis-info` also includes a **Local analysers** section with active config sources. See the [User Guide](docs/user-guide.md) for full Python, C/C++ and Markdown review coverage.

## Built-in C coding standards checker (`cstdcheck`)

`pr_pull` includes a zero-dependency C coding standards checker covering 46 configurable rules (file organisation, Doxygen headers/tags, layout, braces, naming, statements, switch fallthrough, pointer checks, and `/* cstd-allow: ... */` waivers).

- **Opt-in by config:** Runs automatically on `.c` and `.h` files whenever the repository's base/target commit (or your settings folder) has a `/.cstdcheck.yml` file or a `"cstdcheck"` section in `/.pr_pull.json`. Both YAML and JSON are parsed with the Python standard library only.
- **On-demand from CLI or UI:** Pass `--cstdcheck` (or `--cstdcheck-config FILE`), or click **C standards** / **Run C standards check** directly in the `--serve` web UI. Use `--print-cstdcheck-config > .cstdcheck.yml` to generate a fully commented starter config.
- **Accurate header checks:** When checking `.c` files for `non-static-function`, `pr_pull` automatically fetches matching sibling and locally `#include`d `.h` files from the PR commit even if those headers were not modified in the PR.

## Using CodeLens with pr_pull

[CodeLens](https://github.com/markbac/codelens) checks C, C++ and Python in your pipeline. Publish its SARIF file as an artifact named `codelens-sarif` and `pr_pull` shows each finding with its standard, CWE ids and whether it is new, worsened or resolved. The [user guide](docs/user-guide.md#using-codelens-with-pr_pull) has the pipeline steps for GitHub, GitLab and Azure DevOps.

## Static analysis config (`.pr_pull.json`)

When no config file exists, `pr_pull` reads warnings from every pipeline and step and downloads artifacts whose names match the built-in pattern (`analy|lint|sarif|static|cppcheck|tidy|misra|polyspace|codeql|scan|report`), detecting each file's format automatically.

To control which pipelines, steps and artifacts are read, add a `.pr_pull.json` file. It is looked up in this order:

1. `--analysis-config FILE` on the command line (invalid files fail immediately)
2. `/.pr_pull.json` at the root of the reviewed repository on the **base/target commit** (never the PR head, so a PR cannot disable its own checks; a note is shown if the PR modifies it)
3. `%APPDATA%\pr_pull\.pr_pull.json` (or `~/.config/pr_pull/.pr_pull.json`)
4. Built-in defaults (also used as a fallback with a warning if a repo or settings `.pr_pull.json` has an error)

`--analysis-step REGEX` and `--analysis-artifact REGEX` still work and override the corresponding settings from the file. Run `--analysis-info` to see the active config, where it was loaded from, and which pipelines and artifacts on the PR match.

On GitLab, job logs read at most the last 4 MB (via HTTP `Range`) and only failed/warning jobs have their logs downloaded by default (set `"jobs"` in `.pr_pull.json` or pass `--analysis-step` to read passing job logs). Standard `artifacts:reports:codequality` reports are not exposed on GitLab's archive API, so list the report file under `artifacts:paths` in `.gitlab-ci.yml` as well if you want `pr_pull` to download it.

Example `.pr_pull.json`:

```json
{
  "ado": {
    "pipelines": ["^CI$"],
    "steps": ["Static analysis", "Compile"],
    "artifacts": [
      {"name": "StaticAnalysisResults", "parser": "auto"},
      {"name": "cppcheck-.*", "parser": "cppcheck", "files": "\\.xml$"},
      {"name": "cstat-.*", "parser": "cstat"},
      {"name": "compiler-logs", "parser": "text"}
    ]
  },
  "gitlab": {
    "pipelines": null,
    "jobs": ["lint", "cppcheck"],
    "artifacts": [
      {"name": "codequality.*", "parser": "auto"}
    ]
  },
  "github": {
    "workflows": ["CI"],
    "jobs": ["build", "lint"],
    "artifacts": [
      {"name": "analysis-.*", "parser": "sarif"}
    ]
  },
  "local": {
    "python": {
      "ruff": {
        "enabled": true,
        "select": ["E", "W", "F", "I", "UP", "B", "S", "SIM"],
        "ignore": ["S101"],
        "line_length": 88,
        "use_repo_config": true
      },
      "type_checker": {
        "enabled": true,
        "tool": "auto"
      }
    },
    "markdown": {
      "enabled": true,
      "builtin": true,
      "external": "auto",
      "ignore_files": ["CHANGELOG.md", "**/generated/**"],
      "use_repo_config": true,
      "rules": {
        "MD-H1": true,
        "MD-HLEVEL": true,
        "MD-FENCE": true,
        "MD-UNCLOSED": true,
        "MD-WS": true,
        "MD-FRONTMATTER": true,
        "MD-LINK": true
      }
    }
  }
}
```

- Top-level keys are provider names (`ado`, `gitlab`, `github`) plus optional `cstdcheck` and `local` sections. Missing sections fall back to built-in defaults.
- `pipelines` (or `workflows` for GitHub) and `steps` (or `jobs`): `null` or omitted means all; a list of regular expressions keeps matching names; an empty list `[]` disables reading them.
- `artifacts`: `null` or omitted uses the built-in artifact pattern; `[]` skips artifact downloads; otherwise a list of objects with:
  - `name` (required): regular expression matching the artifact name
  - `parser` (optional, default `"auto"`): one of `"auto"`, `"sarif"`, `"cppcheck"`, `"text"`, `"cstat"`, `"codequality"`
  - `files` (optional): regular expression filtering file paths inside the artifact zip
- `local.python.ruff`: `enabled`, `select`, `ignore` (defaults to `["S101"]`), `line_length`, `use_repo_config` (when `true`, base-commit `ruff.toml`, `.ruff.toml` or `[tool.ruff]` in `pyproject.toml` replaces `select`/`ignore`/`line_length`).
- `local.python.type_checker`: `enabled`, `tool` (`"auto"` tries `mypy` -> `pyright` -> `ty`, or explicit `"mypy"`, `"pyright"`, `"ty"`, `"none"`). Base `[tool.mypy]` tables are used only when they do not specify `plugins`.
- `local.markdown`: `enabled`, `builtin`, `external` (`"auto"` tries `pymarkdownlnt` -> `markdownlint-cli2`, or explicit `"pymarkdownlnt"`, `"markdownlint-cli2"`, `"none"`), `ignore_files`, `use_repo_config` (reads base `.markdownlint.json` or `.markdownlintrc`), and per-rule booleans under `rules` (`MD-H1` through `MD-LINK`).

## Pulling updates while you review (`--serve`)

- **Watch server** (on by default, in the page header): once a minute, and when you return to the tab, the page asks your local server whether the PR/MR has moved on. If so, a banner says what is new (pushes, new comment threads, replies, thread status changes, a changed status, votes/approvals/reviews) with **Pull now** and **Dismiss**. It costs a few small requests to your hosting server per check. Untick it to stop.
- **Pull updates**: pulls everything now. New pushes trigger a full pull of the new versions, otherwise only comments, reviews/votes and builds are re-read. A message lists what came in, or says it was already up to date.
- Your drafts, reviewed ticks, checklist and notes are kept in your browser and survive a pull.
- Without `--serve` (the static `review.html`), run the same command again to update the folder and page.
