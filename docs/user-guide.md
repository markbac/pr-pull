# User Guide

`pr_pull` lets you review **Azure DevOps Server**, **GitHub (`github.com`)**, and **GitLab (`gitlab.com`)** pull and merge requests in a fast, local browser interface (or offline HTML file) with side-by-side diffs, inline comments, static analysis findings, review checklists, and safe draft posting.

## 1. Requirements and setup

- **Python 3.9 or newer** (standard library only, no `pip install` required).
- Built-in stdlib checks (C/Python line checks, Markdown validation, and `cstdcheck`) need no installs.
- Optional local analysers: `ruff`, `mypy`, `pyright`, `ty`, `pymarkdownlnt`, `markdownlint-cli2`, `lizard`, `flawfinder`, and `cppcheck` (detected automatically when installed on `PATH`).

### Clone the repository

```powershell
git clone https://github.com/markbac/pr-pull.git
cd pr-pull
```

> On Windows you can run `.\pr_pull.ps1 ...` (which also offers to install `lizard`, `flawfinder`, and `ruff` for your user on first run; set `PR_PULL_NO_INSTALL=1` to skip). On any platform you can run `python pr_pull.py ...` directly.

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

- **Header:** the pr_pull logo, PR/MR title, branch direction, status, active analysis filter dropdown, **Drafts** counter, (in `--serve` mode) **Watch server** and **Pull updates**, `?` in-app help, **Quit server** (in `--serve` mode), the ◐ **Appearance** button and the Neutralino mark, which shows the version. On a narrow screen, ☰ opens the file list.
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

The viewer follows your operating system's light or dark preference until you choose otherwise with the ◐ **Appearance** button, which also sets the colour scheme and spacing (remembered in that browser). Both palettes meet WCAG AA contrast requirements, use coloured edge bars alongside diff tints, and label severities with text badges (`HIGH`, `MEDIUM`, `LOW`).

![Dark mode side-by-side diff showing high-contrast syntax highlighting, inline finding, and comment thread](images/diff-dark.png)

### Static analysis findings

The **Analysis** tab combines CI pipeline results (build logs, SARIF, cppcheck XML, GCC/MSVC/IAR text, C-STAT diff reports, GitLab Code Quality, GitHub Check Run annotations) with local checks (`pr_pull` built-in C/Python/Markdown rules, built-in `cstdcheck`, and optional `ruff`, `mypy`/`pyright`/`ty`, `pymarkdownlnt`/`markdownlint-cli2`, `cppcheck`, `flawfinder`, and `lizard`):

- Filter by **Commit / Version / Iteration**, free-text search (file, rule ID, or message), **Only lines changed by this PR/MR**, and **Only files in this PR/MR**.
- When a report names standards or CWE ids, filter by either, and **Group by** file, standard or CWE.
- Adjust global **Placement** (`on changed lines`, `on all lines`, `nowhere`), **Severity**, **Category**, and **Status** (`New in this PR/MR`, `New and changed`, `Worsened`, `All findings`) from the **Analysis** menu in the header.
- In `--serve` mode, when `.c` or `.h` files are present, click **C standards** in the header or **Run C standards check** on the Analysis tab to trigger `cstdcheck` on demand.
- SARIF findings also show what the report says about the rule, when it says it: short description, standard, CWE ids, the function, a **Rule help** link, and any further locations.
- When a SARIF report compares with a baseline (`baselineState`), that decides what this PR/MR introduced, not the changed lines: `new` -> **new**, `updated` -> **worsened**, `unchanged` -> **unchanged**. **Only lines changed by this PR/MR** then reads **Only findings introduced by this PR/MR**. `absent` findings are listed per file under **Resolved by this PR/MR** and are not counted as findings. The overview, the review summary and `summary.md` give the three counts.
- Findings that include a recommended fix display a **Suggestion:** line directly inside the card.
- Click **Go to code** to jump straight to the highlighted line in the diff, or **Comment** to pre-fill a draft comment citing the rule, message, and any **Suggestion:** wording.

![Static analysis view showing severity badges, Run C standards check button, filters, suggestion line, and Go to code / Comment buttons](images/analysis-view.png)

### Rule-based suggested comments

The **Suggestions** tab offers offline, rule-based review prompts (nothing is sent to any external or AI service):

- **Added-line checks:** `TODO`/`FIXME` markers, hard-coded URLs or IP addresses, commented-out code, debug output (`printf`, `print`), and dynamic allocation (`malloc`/`calloc`/`realloc`) in C.
- **Report checks:** CodeLens metrics that got worse in a function this PR/MR changed.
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

### About view and in-app help

- **About** (at the bottom of the page list on the left): Shows the `pr_pull` version and date, Python runtime version, provider and repository, UTC snapshot pull time, active config sources (pipeline analysis, local checks, `cstdcheck`), every built-in and optional external analyser with its status (`ran`, `installed`, or `not installed`), detected version, and licence (noting that GPL tools run as separate programs only), plus links to this guide and the architecture doc.
- **In-app help (`?`):** Click `?` (or press `?`) to open a quick-reference panel covering keyboard shortcuts, every viewer page, diff and analysis filters, severity badges (`High`, `Medium`, `Low`) and finding statuses (`new`, `changed`, `unchanged`, `worsened`, `resolved`), drafting/posting flow, and Watch server. Press `Esc` or click `×` to close it.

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

- Top-level keys are `ado`, `gitlab`, `github`, plus optional `cstdcheck` and `local` sections.
- Set `"pipelines"` / `"workflows"` or `"steps"` / `"jobs"` to `null` for all, a list of regex patterns to filter, or `[]` to disable.
- Supported `parser` values: `"auto"`, `"sarif"`, `"cppcheck"`, `"text"`, `"cstat"`, `"codequality"`.
- **GitLab note:** Job logs read at most the last 4 MB (via HTTP `Range`) and only failed/warning jobs are downloaded by default unless `"jobs"` or `--analysis-step` is set. GitLab's `artifacts:reports:codequality` files are not exposed on the archive API unless also listed in `artifacts:paths` in `.gitlab-ci.yml`.

### Using CodeLens with pr_pull

[CodeLens](https://github.com/markbac/codelens) checks C, C++ and Python in the pipeline. `pr_pull` never runs it; it reads the SARIF file that CodeLens writes, as a build artifact. No `.pr_pull.json` is needed when the artifact is called `codelens-sarif` (on GitLab, when the job name contains `codelens`).

`codelens compare --sarif` compares with the target branch, so each finding is marked new, worsened, unchanged or resolved. This needs CodeLens 0.31.0 or later, and 0.32.0 for C++. CodeLens is not on PyPI, so the steps install a release tag from its repository.

**GitHub Actions**

```yaml
on: pull_request
jobs:
  codelens:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: { fetch-depth: 0 }
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: pip install "git+https://github.com/markbac/codelens@v0.32.0"
      - run: codelens compare --config config.yaml --base-ref origin/${{ github.base_ref }} --sarif codelens.sarif
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: codelens-sarif
          path: codelens.sarif
```

With the CodeLens action instead, pass `--sarif` yourself. The action runs `codelens analyze`, which marks findings only when `baseline` is set and never lists resolved ones. Its `upload-sarif` input is for GitHub code scanning, which `pr_pull` does not read.

```yaml
      - uses: markbac/codelens@v0.32.0
        with:
          baseline: baseline.json
          extra-args: "--sarif codelens.sarif"
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: codelens-sarif
          path: codelens.sarif
```

The action also writes check annotations. When the SARIF file has the same finding (file, line and rule), only the one from the file is shown.

**GitLab CI**

```yaml
codelens:
  image: python:3.12
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
  variables:
    GIT_DEPTH: "0"
  script:
    - pip install "git+https://github.com/markbac/codelens@v0.32.0"
    - git fetch origin "+refs/heads/$CI_MERGE_REQUEST_TARGET_BRANCH_NAME:refs/remotes/origin/$CI_MERGE_REQUEST_TARGET_BRANCH_NAME"
    - codelens compare --config config.yaml --base-ref "origin/$CI_MERGE_REQUEST_TARGET_BRANCH_NAME" --sarif codelens.sarif
  artifacts:
    when: always
    paths:
      - codelens.sarif
```

If you extend the CodeLens template (`ci/gitlab/codelens.gitlab-ci.yml`), list the SARIF file under `artifacts:paths` as above. The template on its own only publishes a Code Quality report, which GitLab does not offer for download.

**Azure DevOps**

```yaml
steps:
  - checkout: self
    fetchDepth: 0
  - bash: |
      pip install "git+https://github.com/markbac/codelens@v0.32.0"
      codelens compare --config config.yaml --base-ref "origin/${SYSTEM_PULLREQUEST_TARGETBRANCH#refs/heads/}" --sarif codelens.sarif
    displayName: CodeLens
  - task: PublishBuildArtifacts@1
    condition: always()
    inputs:
      pathToPublish: codelens.sarif
      artifactName: codelens-sarif
```

For other artifact names, add a rule to the provider's section of `.pr_pull.json`:

```json
{"github": {"artifacts": [{"name": "quality-.*", "parser": "sarif"}]}}
```

In the viewer:

- The Analysis page names the CodeLens version, languages and reference under the build. `--analysis-info` lists the same (it downloads the matching artifacts to do so).
- Findings can be filtered and grouped by standard and by CWE.
- **Where to look first** counts worsened findings and exceeded metric limits.
- **Suggestions** offers a comment for each metric that got worse in a function this PR/MR changed.
- **Risky areas** marks files with new findings in the 2024 CWE Top 25.

### `"local"` section reference

| Key | Default | Meaning |
| --- | --- | --- |
| `python.ruff.enabled` | `true` | Enable or disable `ruff check` and `ruff format --check --diff`. |
| `python.ruff.select` | `["E","W","F","I","UP","B","S","SIM"]` | Ruff rule groups used when no base-commit ruff config is active. |
| `python.ruff.ignore` | `["S101"]` | Ruff rules ignored by default (`S101` avoids flooding test `assert` statements as High). |
| `python.ruff.line_length` | `88` | Maximum line length passed to `ruff` when no base-commit ruff config is active. |
| `python.ruff.use_repo_config` | `true` | When `true`, base-commit `ruff.toml`, `.ruff.toml`, or `[tool.ruff]` from `pyproject.toml` is passed via `--config` and replaces `select`, `ignore`, and `line_length`. |
| `python.type_checker.enabled` | `true` | Enable or disable optional Python static type checking. |
| `python.type_checker.tool` | `"auto"` | `"auto"` (`mypy` -> `pyright` -> `ty`), `"mypy"`, `"pyright"`, `"ty"`, or `"none"`. |
| `markdown.enabled` | `true` | Master switch for all local Markdown checks. |
| `markdown.builtin` | `true` | Enable or disable the 7 built-in stdlib Markdown rules. |
| `markdown.external` | `"auto"` | `"auto"` (`pymarkdownlnt` -> `markdownlint-cli2`), `"pymarkdownlnt"`, `"markdownlint-cli2"`, or `"none"`. |
| `markdown.ignore_files` | `["CHANGELOG.md", "**/generated/**"]` | Glob patterns of Markdown files to skip. |
| `markdown.use_repo_config` | `true` | Read base-commit `.markdownlint.json` or `.markdownlintrc` (JSON only) for external Markdown linters. |
| `markdown.rules` | all `true` | Per-rule toggles for `MD-H1`, `MD-HLEVEL`, `MD-FENCE`, `MD-UNCLOSED`, `MD-WS`, `MD-FRONTMATTER`, and `MD-LINK`. |

### Reviewing Python

When a PR/MR touches `.py` or `.pyi` files, `pr_pull` combines built-in stdlib checks with optional installed tools:

1. **Built-in checks (no installs required):**
   - `LOCAL-PY-SYNTAX` (**High**): syntax error detected via `ast.parse` on a changed Python file.
   - `LOCAL-PY-BARE-EXCEPT` (**Medium**): bare `except:` on an added line.
   - Cross-language line checks on added lines (**Low**): `LOCAL-TAB`, `LOCAL-TRAILING-WS`, `LOCAL-LONG-LINE` (> 120 columns), and `LOCAL-TODO`.
2. **Built-in Python complexity:** Even without `lizard`, `pr_pull` parses Python functions with `ast` (`_py_functions`) to populate the file complexity pills, the **Where to look first** ranking, and the **Complex function** suggestion card (comparing against the original version).
3. **Severity and category mapping:**
   - `ruff`: `S*` -> **High** (`security`); `F*` and `B*` -> **Medium** (`bug`); `ANN*` -> **Low** (`typing`); `D*` -> **Low** (`docs`); everything else (`E`, `W`, `I`, `UP`, `SIM`, `C90`) -> **Low** (`style`). `S101` (`assert`) is ignored by default.
   - `ruff-format`: one **Low** (`style`) finding per reformatted diff hunk.
   - Type checkers (`mypy`, `pyright`, `ty`): errors show as **Medium** (`typing`), notes/warnings as **Low** (`typing`).
   - `lizard` (when installed): cyclomatic complexity >= 15 (**Medium**) or >= 30 (**High**), >= 150 lines of code (**Medium**), or >= 8 parameters (**Low**).
4. **How the type checker runs:** `tool: "auto"` tries `mypy`, then `pyright`, then `ty`. Only the changed files in the PR snapshot are checked (`mypy` runs with `--ignore-missing-imports --follow-imports=silent`), so errors that depend on unchanged files are not reported.
5. **Repository configuration (base commit only):**
   - `ruff` reads `ruff.toml`, `.ruff.toml`, or `[tool.ruff]` from `pyproject.toml` on the base commit; when found, it replaces `select`, `ignore`, and `line_length`.
   - `mypy` reads `[tool.mypy]` from base `pyproject.toml`, but ignores it if it specifies `plugins` (mypy plugins execute Python code).
   - `pyright` and `ty` do not read repository config and run with `cwd` set to the staged snapshot directory.
6. **Limits and failure handling:** Files over 512 KB are skipped with a note; each tool has a 30 s timeout and a 4 MB output cap; missing or failing tools are skipped with a one-line note (exit code 2 prints the tool's error line).
7. **Viewer suggestions and prompts:** When `ruff` returns a `fix.message`, the finding displays a **Suggestion:** line and **Comment** pre-fills it into the draft. The **Suggestions** tab also flags added `print(` calls as debug-output prompts.

### Reviewing C and C++

When a PR/MR touches `.c`, `.h`, `.cc`, `.cpp`, or `.hpp` files, `pr_pull` layers built-in checks, `cstdcheck`, optional external tools, and CI parsers:

1. **Built-in checks on added lines (no installs required):**
   - `LOCAL-BANNED-FUNC` (**Medium**): `strcpy`, `strcat`, `sprintf`, `vsprintf`, `gets`, `atoi`, `atol`, `atof`, `strtok`.
   - Cross-language checks (**Low**): `LOCAL-TAB` (Makefiles exempt), `LOCAL-TRAILING-WS`, `LOCAL-LONG-LINE` (> 120 columns), and `LOCAL-TODO`.
2. **Built-in C complexity:** When `lizard` is not installed, `pr_pull` computes an approximate decision-point complexity per function (`_c_functions`) and records the previous (`was`) complexity against the original base file so the **Complex function** suggestion highlights functions that got worse.
3. **`cppcheck` (optional, GPL-3):** Runs on `.c`, `.cc`, and `.cpp` files when `cppcheck` is on `PATH`, using `--enable=warning,style,portability --inline-suppr` (so inline `// cppcheck-suppress` comments are honoured). Severities map as: `error` -> **High**, `warning` -> **Medium**, and `style`/`performance`/`portability`/`information` -> **Low**.
4. **`flawfinder` (optional, GPL-2) and `lizard` (optional, MIT):** `flawfinder` flags risky C/C++ calls (`.c`, `.h`, `.cc`, `.cpp`, `.cxx`, `.hpp`) with CWE numbers (level 4 and 5 -> **High**, level 3 -> **Medium**, level 2 -> **Low**). `lizard` checks function complexity, length, and parameter count across C/C++ and Python files.
5. **Built-in C coding standards checker (`cstdcheck`, stdlib-only):**
   - **Activation and lookup order:** Checked in order: (1) `--cstdcheck-config FILE`, (2) `"cstdcheck"` key in `--analysis-config FILE`, (3) base commit `/.cstdcheck.yml` or `/.cstdcheck.yaml`, (4) base commit `/.pr_pull.json` `"cstdcheck"` key, (5) user settings `.cstdcheck.yml`/`.yaml`, (6) user settings `.pr_pull.json` `"cstdcheck"` key, (7) built-in defaults (only when `--cstdcheck` is passed or the UI **C standards** / **Run C standards check** button is clicked). Changes to `/.cstdcheck.yml` in the PR head are ignored with a warning.
   - **Config keys:** Top-level `exclude` (list of globs), `enabled` (boolean), and `rules` mapping rule IDs to either a boolean (`rule-id: false`) or `{enabled, severity, ...options}`. Generate a commented starter file with `python pr_pull.py --print-cstdcheck-config > .cstdcheck.yml`.
   - **Severity mapping:** `error` -> **High**, `warning` -> **Medium** (findings are review aids and never fail a pull).
   - **Inline waivers:** Add `/* cstd-allow: rule-id, justification */` on the same line or the previous line.
   - **Matching headers and limits:** For `non-static-function`, `pr_pull` fetches up to 40 matching sibling and locally `#include`d `.h` files from the PR commit. Files over 512 KB are skipped with a note.
   - **All 46 rule IDs by section:**
     - *File organisation:* `file-name`, `file-header`, `file-header-tags`, `group-close`, `section-order`, `function-order`, `include-guard`, `guard-name`, `system-include`
     - *Layout and formatting:* `tabs`, `line-length`, `indent`, `brace-style`, `brace-style-type`, `missing-braces`, `spacing`, `comment-blank-line`, `decl-blank-line`
     - *Statements and declarations:* `one-statement`, `one-declaration`, `init-separate`, `mixed-declarations`, `shadowing`, `switch-default`, `switch-fallthrough`, `switch-default-break`
     - *Comments and documentation:* `doc-comment`, `doc-tags`, `issue-link`
     - *Naming:* `name-macro`, `name-type`, `name-function`, `name-variable`
     - *Programming practices:* `define-type`, `bool-literal`, `union-use`, `goto-use`, `do-while`, `magic-number`, `file-scope-data`, `non-static-function`, `assign-condition`, `chained-assignment`, `embedded-assignment`, `parentheses`, `ternary-parentheses`, `multiple-returns`, `pointer-check`
6. **CI parser severity mapping:**
   - **C-STAT diff report (`cstat`):** `high` -> **High**, `medium` -> **Medium**, `low` -> **Low** (retaining `new` / `changed` / `unchanged` status).
   - **SARIF (`sarif`):** `error` -> **High**, `warning` -> **Medium**, `note` / `none` -> **Low**.
   - **Compiler/log text parser (`text`):** Accepts GCC (`file.c:12:5: warning: msg [rule]`), MSVC (`file.c(12,5): warning C4100: msg`), and IAR (`file.c(12) : Warning[Pe177]: msg`) lines. `fatal error` / `error` -> **High**, `warning` -> **Medium**, and `note` / `info` / `style` / `performance` / `portability` -> **Low**.
7. **Rule-based C suggestions:** The **Suggestions** tab also highlights dynamic allocation (`malloc`/`calloc`/`realloc`), debug output (`printf`/`puts`/`OutputDebugString`), formatting-only changes, complex functions, and changed public declarations in `.h`/`.hpp` headers.

### Optional local analysers and built-in Markdown checks

Install optional tools for additional local findings on the latest version of changed files:

```powershell
python pr_pull.py --install-tools    # installs lizard, flawfinder and ruff (--user)
```

- **Markdown:** Built-in stdlib checks (`MD-H1`, `MD-HLEVEL`, `MD-FENCE`, `MD-UNCLOSED`, `MD-WS`, `MD-FRONTMATTER`, `MD-LINK`) run automatically on `.md`/`.mdx` files with no installs, plus optional `pymarkdownlnt` or `markdownlint-cli2` (with base `.markdownlint.json` / `.markdownlintrc` support) when present on `PATH`.

## 7. Provider differences at a glance

| Feature | Azure DevOps Server | GitLab (`gitlab.com`) | GitHub (`github.com`) |
| --- | --- | --- | --- |
| Viewer wording | PR · Iteration · Reviewers | MR · Version · Approvals | PR · Iteration · Reviews |
| Thread statuses | 6 (`active`, `fixed`, `wontFix`, `closed`, `byDesign`, `pending`) | 2 (`resolved`, `unresolved`); plain notes are `comment` | 2 (`resolved`, `unresolved`); issue comments are `comment` |
| Force-push behaviour | Preserves iteration history | Preserves MR diff versions | Keeps the replaced pushes while GitHub still has their commits; drafts on them are refused with a clear error |
| Comments outside diff | Supported via line number | Maps context/added lines from diff or local fallback | Falls back to a file-level comment prefixed with `Line N:` |
| Separate write token | Optional (`ADO_PAT_WRITE` / `--set-write-pat`) | Same token as for reading; posting always asks for confirmation | Same token as for reading; posting always asks for confirmation |

### GitHub iterations

GitHub does not record pushes to a pull request, so `pr_pull` works them out. The Overview's **Found by** column and `summary.md` show how each iteration was found:

- **force-push:** a force-push event, which names the head before and after it.
- **CI run:** the head of a workflow run started by the `pull_request` event.
- **commit:** no push is known, so the commit is listed on its own.

Limits:

- A push without a `pull_request` run (workflow skipped, path filters, merge conflicts, or CI other than Actions) is joined to the next known push. After the last known push, its commits are listed one by one.
- Deleted workflow runs no longer count.
- Reading workflow runs needs a token with Actions read access. Without it only force-push events are used.
- GitHub deletes replaced commits in time. Such an iteration shows as "no longer available", and the next one is compared with the last one that is.
- After a force-push, only files that the pull request changes before or after it are compared, so a rebase does not add the target branch's other files.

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
| `?` | Show or hide the in-app help panel (shortcuts, pages, filters, statuses) |
| `Esc` | Close the in-app help panel |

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
| `--analysis-info` | Show active `.pr_pull.json` config, matching CI runs/artifacts, and local analysers, then exit |
| `--analysis-config FILE` | Use an explicit `.pr_pull.json` config file |
| `--analysis-step REGEX` | Filter CI steps/jobs by regex (overrides config file) |
| `--analysis-artifact REGEX` | Filter CI artifacts by regex (overrides config file) |
| `--cstdcheck` | Run the built-in C coding standards checker on `.c` and `.h` files (implies `--versions`) |
| `--cstdcheck-config FILE` | YAML (`.cstdcheck.yml`) or JSON config for `cstdcheck` (implies `--cstdcheck` and `--versions`) |
| `--print-cstdcheck-config` | Print the default commented `.cstdcheck.yml` configuration and exit |
| `-o DIR` / `--keep-history` | Custom output directory / timestamped snapshot subdirectory |
| `--api-version VER` | Azure DevOps REST API version (default `5.0`) |
| `--update` / `--no-update-check` | Fast-forward `git pull` update / skip startup version check |
| `--version` / `--tools` | Show `pr_pull` version (`--version --verbose` or `--tools` also lists Python and detected analysers) |
| `--help` | Show grouped options, usage examples, environment variables, config files, and doc links |
| `--install-tools` | Install optional `lizard`, `flawfinder` and `ruff` analysers (`pip install --user`) |

## 10. Troubleshooting

- **No static analysis shown:** Run `python pr_pull.py <PR> --analysis-info` to see which pipelines, jobs, and artifacts were discovered and whether your token has read access (ADO needs **Build (Read)**; GitLab needs `read_api`/`api`; GitHub needs Actions/Checks read access).
- **GitLab Code Quality report not downloaded:** Add the report filename under `artifacts:paths` in `.gitlab-ci.yml` in addition to `artifacts:reports:codequality`.
- **GitHub inline draft refused after force-push:** Click **Pull updates** (or re-run `pr_pull`) to load the rebased commits, then re-anchor the draft on the updated commit.
- **GitHub API rate limit hit:** Authenticate with `GITHUB_TOKEN` or `gh auth login` for higher limits; `pr_pull` prints the reset timestamp or `Retry-After` duration when throttled.
- **Updating `pr_pull`:** If installed via `git clone`, run `python pr_pull.py --update`.
