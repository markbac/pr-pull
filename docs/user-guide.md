# User Guide

`pr_pull` lets you review **Azure DevOps Server**, **GitHub (`github.com`)**, and **GitLab (`gitlab.com`)** pull and merge requests in a fast, local browser interface (or offline HTML file) with side-by-side diffs, inline comments, static analysis findings, review checklists, and safe draft posting.

## 1. Requirements and setup

- **Python 3.9 or newer** (standard library only, no `pip install` required).
- Optional local analysers: `lizard`, `flawfinder`, and `cppcheck` (detected automatically if installed).

### Clone the repository

```powershell
git clone https://github.com/markbac/pr-pull.git
cd pr-pull
```

> On Windows you can run `.\pr_pull.ps1 ...` (which also offers to install `lizard` and `flawfinder` for your user on first run; set `PR_PULL_NO_INSTALL=1` to skip). On any platform you can run `python pr_pull.py ...` directly.

### Save your repositories (optional)

You can always pass a full PR or MR URL directly; `pr_pull` automatically detects the provider from the URL's host. To use short PR/MR numbers instead, save one or more repositories with `--add-repo` (PR/MR URLs are automatically trimmed back to the repo):

```powershell
python pr_pull.py --add-repo ado-repo "https://<server>/tfs/<collection>/<project>/_git/<repo>"
python pr_pull.py --add-repo gh-repo  "https://github.com/<owner>/<repo>"
python pr_pull.py --add-repo gl-repo  "https://gitlab.com/<group>/<project>"
```

List saved repos or pick a non-default one with `--repo`:

```powershell
python pr_pull.py --list-repos
python pr_pull.py 42 --repo gh-repo --serve
```

## 2. Authentication

`pr_pull` never stores tokens inside the repository. Tokens supplied via environment variables or the `gh`/`glab` CLI are never saved to disk.

| Provider | Token lookup order | Required scopes |
| --- | --- | --- |
| **Azure DevOps Server** | `ADO_PAT` → saved PAT (`--set-pat`) → prompt. Optional separate write PAT via `ADO_PAT_WRITE` or `--set-write-pat`. | **Code (Read)** to pull, **Build (Read)** for CI static analysis, **Code (Read & write)** to post comments. |
| **GitHub (`github.com`)** | `GITHUB_TOKEN` → `gh auth token` → saved token (`--set-pat`) → prompt. | `repo` (or fine-grained Pull requests read/write, Contents read, Actions/Checks read). |
| **GitLab (`gitlab.com`)** | `GITLAB_TOKEN` → `glab` CLI token → saved token (`--set-pat`) → prompt. | `read_api` to pull; `api` to post comments and resolve discussions. |

To set or replace a saved token manually:

```powershell
python pr_pull.py --set-pat "https://github.com/<owner>/<repo>"
```

Saved settings live in `%APPDATA%\pr_pull\` on Windows (or `~/.config/pr_pull/` on macOS/Linux). If you previously used `ado_pr_pull`, existing settings are copied over automatically on first run.

## 3. Starting a review

### Interactive local server (`--serve`, recommended)

```powershell
python pr_pull.py "https://github.com/<owner>/<repo>/pull/42" --serve
```

This pulls the PR/MR into `pr-42/`, starts a local server on `127.0.0.1:8765`, and opens your browser. From the browser you can browse diffs, draft comments, watch for upstream updates, and post comments after confirming. Stop the server with **Quit server** in the top-right corner or `Ctrl+C` in the terminal.

### Offline single-file viewer (`--html`)

```powershell
python pr_pull.py "https://gitlab.com/<group>/<project>/-/merge_requests/42" --html
```

Writes `pr-42/review.html` and `pr-42/summary.md`. You can open `review.html` completely offline, draft comments in your browser, export `drafts-42.json`, and post them later with `--post`.

## 4. Walking through the viewer

### Overview and review checklist

The **Overview** page summarises the entire review before you dive into code:

- **Header:** PR/MR title, branch direction, status, active analysis filter dropdown, **Drafts** counter, and (in `--serve` mode) **Watch server**, **Pull updates**, `?` keyboard help, and **Quit server**.
- **At a glance:** Changed file count, whitespace-ignored line churn, PR/MR size rating, commit/version/iteration count, open vs. total comment threads, new static analysis findings, suggested comments, and review progress.
- **What changed & Review activity:** Breakdown by file extension, test-file check, thread counts, age while open, and comment counts by person.
- **Where to look first:** Automatic priority ranking combining new findings, high-severity issues, open threads, reworked lines, change size, function complexity, and target-branch commit churn.
- **Review checklist & notes (scroll down):** Editable checklist with automatic hints (tests, risky files, documentation, open threads), a **Risky areas** table, **Still to review** file links, a notes box, and **Download summary (.md)** / **Copy summary** buttons. Ticks and notes are saved per PR/MR in your browser; click **Save as my default** to reuse your customised checklist across reviews.

![Overview view showing at-a-glance cards, file breakdown, review activity, where to look first, and sidebar progress](images/overview.png)

### Side-by-side diff, inline comments, and findings

Click any file in the left sidebar (or press `j` / `k` to step through files) to open its diff:

- **Compare bar:** Choose any two points: **Original (base)**, intermediate commits/versions/iterations, **Whole PR/MR**, or **Latest commit/version/iteration**.
- **Display chips:**
  - **Side by side:** Toggle between two-column split view and single-column unified view.
  - **Ignore whitespace:** Hide spacing, blank-line, and line-ending noise.
  - **Ignore reformatting:** On C-like files, blocks whose code tokens are identical (such as a split struct initialiser) appear grey instead of red/green and are excluded from churn. Changed comments and values are never hidden.
  - **Word highlights:** Highlight the exact tokens that changed within a modified line.
  - **Whole file:** Expand unchanged context lines.
- **Inline context:** Existing comment threads and static analysis findings appear directly underneath the lines they reference. Click **Reply** on any thread to draft a reply and (for resolvable threads) set its status.
- **Adding new comments:** Click any line number on the right-hand side of the diff to comment on that line, or click **+ Comment** in the file toolbar for a line range or whole-file comment.
- **History tab:** Switch from **Diff** to **History** to inspect every iteration that touched the file, recent commits on the target branch, and (in `--serve` mode) **Diff against PR/MR** against any historical commit.
- **Review tracking:** Tick the checkbox next to a file in the sidebar (or press `r`) to mark it reviewed. If a later push changes a reviewed file, its icon switches to `↻` ("Changed since you reviewed it").

![Side-by-side diff view with syntax highlighting, word highlights, inline static analysis finding, and inline comment thread](images/diff-view.png)

#### Automatic light and dark themes

The viewer automatically follows your operating system's light or dark preference. Both palettes meet WCAG AA contrast requirements, use coloured edge bars alongside diff tints, and label severities with text badges (`HIGH`, `MEDIUM`, `LOW`).

![Dark mode side-by-side diff showing high-contrast syntax highlighting, inline finding, and comment thread](images/diff-dark.png)

### Static analysis findings

The **Analysis** tab combines CI pipeline results (build logs, SARIF, cppcheck XML, GCC/IAR text, C-STAT diff reports, GitLab Code Quality, GitHub Check Run annotations) with local checks (`pr_pull` built-in rules plus optional `cppcheck`, `flawfinder`, and `lizard`):

- Filter by **Commit / Version / Iteration**, free-text search (file, rule ID, or message), **Only lines changed by this PR/MR**, and **Only files in this PR/MR**.
- Adjust global **Placement** (`on changed lines`, `on all lines`, `nowhere`), **Severity**, **Category**, and **Status** (`New in this PR/MR`, `New and changed`, `All findings`) from the **Analysis** menu in the header.
- Click **Go to code** to jump straight to the highlighted line in the diff, or **Comment** to pre-fill a draft comment citing the rule and message.

![Static analysis view showing severity badges, filters, build links, and Go to code / Comment buttons](images/analysis-view.png)

### Rule-based suggested comments

The **Suggestions** tab offers offline, rule-based review prompts (nothing is sent to any external or AI service):

- **Added-line checks:** `TODO`/`FIXME` markers, hard-coded URLs or IP addresses, commented-out code, debug output (`printf`, `print`), and dynamic allocation (`malloc`/`calloc`/`realloc`) in C.
- **File checks:** Formatting-only changes, complex functions (cyclomatic complexity ≥ 15 that got worse), heavily reworked files, and changed public declarations in C/C++ headers.
- **PR/MR checks:** Open threads whose referenced lines have not changed since they were raised, code changes with no test files modified, and very large diffs (> 1,000 lines).

Edit the suggested wording directly in the card and click **Add to drafts**, jump to the code with **Go to code**, or click **Dismiss** (remembered per PR/MR in your browser).

![Suggested comments view showing rule-based review prompts with editable draft boxes](images/suggestions-view.png)

### Searching across the PR/MR

Press `/` (or click **Search** in the sidebar) to search across the PR/MR's files without leaving the viewer:

- Scope options: **Code, latest commit/version/iteration**, **Code, original**, **Code, both**, or **Comments and drafts**.
- Supports **Match case** and **Pattern (regex)**.
- Click any result to jump straight to that file and line (or thread/draft).

![Search view showing highlighted matches across files in the PR](images/search-view.png)

### Drafting and posting comments

All drafted comments and replies are stored in your browser's `localStorage` per PR/MR so they survive page reloads and live refreshes. Open the **Drafts** tab to review, edit, or remove items before posting:

![Drafts view showing queued reply and inline comment drafts with Review and post and export controls](images/drafts-view.png)

#### Option A: Post directly from `--serve`

1. Click **Review and post N to #ID**.
2. If a write token is not yet configured (for example on Azure DevOps when using a read-only PAT), the panel prompts for one and explains the exact permission needed.
3. Review the numbered confirmation summary and click **Post now**.
4. Successfully posted items are cleared from drafts and the page refreshes immediately with the new upstream threads. Any failed item stays in drafts with its error message so you can edit and retry.

#### Option B: Export and post from the CLI (`--post`)

From an offline `review.html` (or from `--serve`), click **Export drafts-&lt;id&gt;.json**, then run:

```powershell
python pr_pull.py 42 --post drafts-42.json
```

`pr_pull` validates every draft against the provider's rules, prints the full confirmation summary, and asks you to type `yes` before sending anything. Posted items are marked `"posted": true` inside the JSON file so re-running `--post` safely skips anything already sent.

## 5. Staying in sync while reviewing (`--serve`)

- **Watch server** (enabled by default in the header): Checks upstream once a minute and whenever you return to the browser tab. When new pushes, comment threads, replies, status changes, or votes/approvals appear, a banner lists what changed with **Pull now** and **Dismiss**.
- **Pull updates:** Immediately pulls upstream changes. New pushes trigger a full re-pull of updated files and diffs; otherwise only comments, reviews/votes, and builds are refreshed.
- Your drafts, reviewed checkboxes, checklist ticks, notes, and dismissed suggestions are preserved across pulls.

## 6. Configuring static analysis (`.pr_pull.json`)

Out of the box, `pr_pull` reads warnings from every pipeline and downloads artifacts matching common analysis names (`analy|lint|sarif|static|cppcheck|tidy|misra|polyspace|codeql|scan|report`).

To tailor which pipelines, jobs/steps, and artifacts are inspected, create a `.pr_pull.json` file. `pr_pull` looks for it in this order:

1. `--analysis-config FILE` on the command line (errors exit immediately).
2. `/.pr_pull.json` in the repository's **base/target commit** (never the PR head, so a PR cannot disable its own checks).
3. `%APPDATA%\pr_pull\.pr_pull.json` (or `~/.config/pr_pull/.pr_pull.json`).
4. Built-in defaults.

Inspect what `pr_pull` sees on a PR/MR without downloading everything:

```powershell
python pr_pull.py 42 --analysis-info
```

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
  }
}
```

- Set `"pipelines"` / `"workflows"` or `"steps"` / `"jobs"` to `null` for all, a list of regex patterns to filter, or `[]` to disable.
- Supported `parser` values: `"auto"`, `"sarif"`, `"cppcheck"`, `"text"`, `"cstat"`, `"codequality"`.
- **GitLab note:** Job logs read at most the last 4 MB (via HTTP `Range`) and only failed/warning jobs are downloaded by default unless `"jobs"` or `--analysis-step` is set. GitLab's `artifacts:reports:codequality` files are not exposed on the archive API unless also listed in `artifacts:paths` in `.gitlab-ci.yml`.

### Built-in C coding standards checker (`cstdcheck`)

`pr_pull` includes a zero-dependency C coding standards checker for `.c` and `.h` files with 46 configurable rules (file headers, Doxygen tags, include guards, layout, braces, naming, switch cases, pointer checks, and inline `/* cstd-allow: rule-id -- justification */` waivers):

- **Automatic (opt-in):** Runs automatically when `/.cstdcheck.yml` (or a `"cstdcheck"` section in `/.pr_pull.json`) is present on the repository's base/target commit, or in your user settings folder. Both YAML and JSON are parsed with the standard library only.
- **Trigger from the UI (`--serve`):** Whenever a PR/MR touches `.c` or `.h` files, click **C standards** in the header (or **Run C standards check** on the **Analysis** tab) to run or re-run it on demand.
- **Trigger from the CLI:** Pass `--cstdcheck` or `--cstdcheck-config FILE`, or generate a commented starter file with `python pr_pull.py --print-cstdcheck-config > .cstdcheck.yml`.
- **Header-aware checks:** For the `non-static-function` rule, `pr_pull` automatically fetches matching sibling `.h` files and locally `#include`d headers from the PR commit so functions declared in untouched headers are not falsely flagged.
- Findings on lines changed by the PR are tagged `new`; pre-existing violations on untouched lines are tagged `unchanged`.

### Optional local analysers and built-in Markdown checks

Install optional tools for additional local findings on the latest version of changed files:

```powershell
python pr_pull.py --install-tools    # installs lizard, flawfinder and ruff (--user)
```

- **Python:** `ruff` (lint + format checks, read-only), plus `mypy`, `pyright`, or `ty` automatically if installed on `PATH`, alongside `lizard`.
- **Markdown:** Built-in stdlib checks (`MD-H1`, `MD-HLEVEL`, `MD-FENCE`, `MD-UNCLOSED`, `MD-WS`, `MD-FRONTMATTER`, `MD-LINK`) run automatically on `.md`/`.mdx` files with no installs, plus optional `pymarkdownlnt` or `markdownlint-cli2` when present on `PATH`.
- **C/C++:** `flawfinder`, `lizard`, `cppcheck`, and the built-in `cstdcheck`.
- Tune Python and Markdown local rules under the optional `"local"` section of `.pr_pull.json` (read from the base/target commit; base `pyproject.toml` `[tool.ruff]` and plugin-free `[tool.mypy]` tables are supported automatically).

## 7. Provider differences at a glance

| Feature | Azure DevOps Server | GitLab (`gitlab.com`) | GitHub (`github.com`) |
| --- | --- | --- | --- |
| Viewer wording | PR · Iteration · Reviewers | MR · Version · Approvals | PR · Commit · Reviews |
| Thread statuses | 6 (`active`, `fixed`, `wontFix`, `closed`, `byDesign`, `pending`) | 2 (`resolved`, `unresolved`); plain notes are `comment` | 2 (`resolved`, `unresolved`); issue comments are `comment` |
| Force-push behaviour | Preserves iteration history | Preserves MR diff versions | Replaces commit list; drafts on dropped commits are refused with a clear error |
| Comments outside diff | Supported via line number | Maps context/added lines from diff or local fallback | Falls back to a file-level comment prefixed with `Line N:` |
| Separate write token | Optional (`ADO_PAT_WRITE` / `--set-write-pat`) | Same token as for reading; posting always asks for confirmation | Same token as for reading; posting always asks for confirmation |

## 8. Snapshot folder layout

Running `pr_pull` creates `pr-<id>/` (override with `-o DIR`, or add `--keep-history` to timestamp snapshots):

```text
pr-42/
├── files/           # Latest version of every changed file
├── versions/        # (--versions / --html / --serve) base/ and iter-1/, iter-2/, ...
├── diffs/           # (--versions / --html / --serve) unified diffs between steps
├── analysis/        # Downloaded CI static analysis artifacts and reports
├── pr.json          # Raw provider PR/MR JSON payload
├── threads.json     # Raw provider threads/discussions payload
├── summary.md       # Human-readable Markdown report of the PR/MR
└── review.html      # (--html) Self-contained offline viewer
```

## 9. Keyboard shortcuts and CLI reference

### Viewer keyboard shortcuts

| Key | Action |
| --- | --- |
| `j` / `k` | Next / previous file |
| `n` / `p` | Next / previous change in the current diff |
| `r` | Toggle current file as reviewed |
| `/` | Open Search and focus the search input |
| `?` | Show or hide the keyboard shortcuts panel |
| `Esc` | Close the keyboard shortcuts panel |

### Common CLI options

| Flag | Purpose |
| --- | --- |
| `--serve` | Pull and launch the local interactive viewer on `127.0.0.1` |
| `--port PORT` | Port for `--serve` (default `8765`; picks next free port if busy) |
| `--no-open` | Do not automatically open a browser tab with `--serve` |
| `--html` | Write self-contained `review.html` (implies `--versions`) |
| `--versions` | Save `versions/base/`, `versions/iter-N/`, and `diffs/` |
| `--post FILE` | Validate and post a `drafts-<id>.json` file after confirmation |
| `--add-repo NAME URL` | Save a repository shortcut and make it the default |
| `--repo NAME` | Use a specific saved repository with a bare PR/MR number |
| `--list-repos` | Show all saved repositories |
| `--set-pat` / `--set-write-pat` | Prompt for and save a token (or separate ADO write token) |
| `--no-analysis` | Skip CI static analysis collection |
| `--analysis-info` | Show active `.pr_pull.json` config and matching CI runs/artifacts, then exit |
| `--analysis-config FILE` | Use an explicit `.pr_pull.json` config file |
| `--analysis-step REGEX` | Filter CI steps/jobs by regex (overrides config file) |
| `--analysis-artifact REGEX` | Filter CI artifacts by regex (overrides config file) |
| `--cstdcheck` | Run the built-in C coding standards checker on `.c` and `.h` files |
| `--cstdcheck-config FILE` | YAML (`.cstdcheck.yml`) or JSON config for `cstdcheck` (implies `--cstdcheck`) |
| `--print-cstdcheck-config` | Print the default commented `.cstdcheck.yml` configuration and exit |
| `-o DIR` / `--keep-history` | Custom output directory / timestamped snapshot subdirectory |
| `--api-version VER` | Azure DevOps REST API version (default `5.0`) |
| `--update` / `--no-update-check` | Fast-forward `git pull` update / skip startup version check |
| `--install-tools` | Install optional `lizard` and `flawfinder` analysers (`pip install --user`) |

## 10. Troubleshooting

- **No static analysis shown:** Run `python pr_pull.py <PR> --analysis-info` to see which pipelines, jobs, and artifacts were discovered and whether your token has read access (ADO needs **Build (Read)**; GitLab needs `read_api`/`api`; GitHub needs Actions/Checks read access).
- **GitLab Code Quality report not downloaded:** Add the report filename under `artifacts:paths` in `.gitlab-ci.yml` in addition to `artifacts:reports:codequality`.
- **GitHub inline draft refused after force-push:** Click **Pull updates** (or re-run `pr_pull`) to load the rebased commits, then re-anchor the draft on the updated commit.
- **GitHub API rate limit hit:** Authenticate with `GITHUB_TOKEN` or `gh auth login` for higher limits; `pr_pull` prints the reset timestamp or `Retry-After` duration when throttled.
- **Updating `pr_pull`:** If installed via `git clone`, run `python pr_pull.py --update`.
