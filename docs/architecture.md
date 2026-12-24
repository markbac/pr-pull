# Architecture

`pr_pull` is a local-first code review tool for **Azure DevOps Server**, **GitHub (`github.com`)**, and **GitLab (`gitlab.com`)**. It is built entirely on the **Python 3.9+ standard library** with zero third-party runtime or test dependencies.

## Design principles

1. **Provider-agnostic core:** Everything outside `pr_pull/providers/` (pulling, diffing, version snapshots, static analysis aggregation, complexity/churn insights, Markdown reporting, HTML viewer generation, and the local `--serve` web server) operates exclusively on a normalized common model defined in `pr_pull/providers/base.py`. An automated boundary test (`tests/test_providers.py`) fails if Azure DevOps-specific URL paths or payload fields leak outside `pr_pull/providers/ado.py`.
2. **Zero-install portability:** Only standard-library Python modules (`urllib.request`, `http.server`, `difflib`, `zipfile`, `xml.etree.ElementTree`, `json`, `pathlib`, etc.) are required. Built-in checks (`cstdcheck`, Markdown validation, C/Python line checks) need no installs; optional local analysers (`ruff`, `mypy`, `pyright`, `ty`, `pymarkdownlnt`, `markdownlint-cli2`, `lizard`, `flawfinder`, `cppcheck`) are invoked when present and skipped cleanly when absent.
3. **Single-file self-contained viewer:** The interactive web UI is authored as modular HTML, CSS, and numbered vanilla JavaScript files in `pr_pull/viewer/` and assembled at render time into one self-contained `review.html` (or served from memory under `--serve`).
4. **Local-first security:** Tokens never leave the user's machine except to the configured hosting server; redirected artifact downloads strip auth headers on cross-host redirects; the local server binds strictly to `127.0.0.1` with per-session token, `Host`, and `Origin` checks; repository config files (`.pr_pull.json`, `.cstdcheck.yml`, `pyproject.toml`, `ruff.toml`/`.ruff.toml`, `.markdownlint*`) are always read from the target/base commit, never from the PR head, and `[tool.mypy]` tables containing `plugins` are refused.

## High-level architecture

```mermaid
flowchart TB
    CLI["CLI & Launchers<br/>(pr_pull.py, pr_pull.ps1, cli.py)"]
    CFG["Settings & Tokens<br/>(config.py)"]
    REG["Provider Router<br/>(providers/__init__.py)"]

    subgraph Providers["Provider Implementations (providers/)"]
        ADO["AdoProvider<br/>(ado.py)"]
        GL["GitLabProvider<br/>(gitlab.py)"]
        GH["GitHubProvider<br/>(github.py)"]
    end

    MODEL["Common Model & Provider Metadata<br/>(providers/base.py)"]

    subgraph Core["Provider-Agnostic Core"]
        PULL["Snapshot Puller<br/>(pull.py, versions.py)"]
        AN["Static Analysis Collector<br/>(analysis.py, analysis_config.py)"]
        INS["Local Checks & Insights<br/>(insight.py)"]
        REP["Markdown Summary<br/>(report.py)"]
        POST["CLI Draft Poster<br/>(post.py)"]
    end

    subgraph UI["Presentation & Live Server"]
        VWR["Viewer Assembler<br/>(viewer.py + viewer/*.js,css,html)"]
        SRV["Local HTTP Server<br/>(server.py on 127.0.0.1)"]
    end

    DISK["Local Snapshot Folder<br/>(files/, versions/, diffs/, analysis/,<br/>summary.md, review.html)"]

    CLI --> CFG
    CLI --> REG
    REG --> ADO & GL & GH
    ADO & GL & GH --> MODEL

    MODEL --> PULL
    MODEL --> AN
    MODEL --> INS
    MODEL --> POST

    PULL --> DISK
    PULL --> AN
    PULL --> INS
    PULL --> REP --> DISK
    PULL --> VWR --> DISK
    VWR --> SRV
    SRV <--> MODEL
```

## Package and module map

### Entry points and configuration

| Path | Responsibility |
| --- | --- |
| `pr_pull.py`, `pr_pull.ps1` | Thin launchers (`pr_pull.ps1` also optionally installs `lizard`, `flawfinder` and `ruff` on first run unless `PR_PULL_NO_INSTALL=1`). |
| `pr_pull/__init__.py`, `__main__.py` | Package version/date and `python -m pr_pull` entry point. |
| `pr_pull/cli.py` | Argument parsing, repo/token subcommands, pull orchestration, `--html`, `--serve`, `--post`, `--analysis-info`, `--update`. |
| `pr_pull/config.py` | Manages `%APPDATA%\pr_pull\` (Windows) or `~/.config/pr_pull/` (`repos.json`, `tokens.json`, `.pr_pull.json`) and one-time migration from legacy `ado_pr_pull/`. |
| `pr_pull/update.py` | Non-destructive update check (`git fetch`), fast-forward `--update`, and `--install-tools` helper. |
| `pr_pull/progress.py` | Lightweight terminal progress indicator for downloads and history fetches. |

### Provider layer (`pr_pull/providers/`)

| Path | Responsibility |
| --- | --- |
| `pr_pull/providers/base.py` | Abstract `Provider` interface, common model constructors (`pull_request`, `iteration`, `changed_file`, `comment`, `thread`, `build`, `file_history`), `AuthError`/`PostError`, and `PROVIDER_META` display metadata. |
| `pr_pull/providers/__init__.py` | URL host detection (`provider_class_for`, `open_provider`, `target_info`, `normalize_repo_url`, `set_provider_pat`). |
| `pr_pull/providers/ado.py` | Azure DevOps Server REST API client and `AdoProvider` (iterations, change tracking IDs, 6 thread statuses, separate read/write PATs, timeline warnings & build artifacts). |
| `pr_pull/providers/gitlab.py` | GitLab REST API v4 client and `GitLabProvider` (MR diff versions, `straight=true` version compares, approvals, discussions & diff position mapping, pipelines/jobs/traces/artifacts, `glab` token fallback). |
| `pr_pull/providers/github.py` | GitHub REST + GraphQL client and `GitHubProvider` (pushes as iterations, pieced together from force-push events and workflow runs, paginated `pulls/{n}/files`, review threads + GraphQL resolve/unresolve, issue comments, Actions runs/artifacts + Check Run annotations, `gh` token fallback). |
| `pr_pull/api.py` | Backwards-compatible re-export shim for legacy Azure DevOps helper imports. |

### Core processing

| Path | Responsibility |
| --- | --- |
| `pr_pull/pull.py` | Orchestrates a PR/MR pull: fetches metadata, iterations, changes, and threads; saves latest files; triggers version snapshots, local insights, static analysis, and report writing. |
| `pr_pull/versions.py` | Saves `versions/base/`, `versions/iter-N/`, and unified diffs in `diffs/`, with `safe_dest()` path-traversal protection. |
| `pr_pull/analysis_config.py` | Schema validation and 4-tier discovery for `.pr_pull.json` across `ado`, `gitlab`, `github`, optional `cstdcheck` validation, and optional `local` schema (`discover_local_config`). |
| `pr_pull/analysis.py` | Collects CI builds/pipelines/workflows, parses findings (SARIF, cppcheck XML, GCC/IAR text, C-STAT diff report, GitLab Code Quality), names CodeLens runs, maps file paths back to PR files, deduplicates, and prints `--analysis-info`. |
| `pr_pull/cstdcheck.py` | Built-in, stdlib-only C coding standards checker (46 configurable rules), stdlib YAML subset parser for `.cstdcheck.yml`, `.pr_pull.json` `cstdcheck` support, and matching `.h` header fetcher for `non-static-function`. |
| `pr_pull/insight.py` | Computes whitespace- and reflow-aware churn, approximate cyclomatic complexity, target-branch git history, built-in local C/Python/Markdown checks, and optional `ruff`/`mypy`/`pyright`/`ty`/`pymarkdownlnt`/`markdownlint-cli2`/`cppcheck`/`flawfinder`/`lizard` findings with CI deduplication. |
| `pr_pull/report.py` | Converts threads to viewer-shaped views and renders `summary.md` using provider-specific terminology. |
| `pr_pull/post.py` | Validates draft files (`drafts-<id>.json`), formats confirmation summaries, and posts comments/replies/status updates via `provider.post_session()`. |

### Viewer and local server

| Path | Responsibility |
| --- | --- |
| `pr_pull/viewer.py` | Builds the JSON viewer payload (`build_data`), embeds `provider` metadata, safely escapes `</script>`, and assembles `review.html` from `pr_pull/viewer/`. |
| `pr_pull/server.py` | Threaded `127.0.0.1` HTTP server (`--serve`) providing the live viewer page and JSON API (`/api/changes`, `/api/refresh`, `/api/post`, `/api/fileat`, `/api/cstdcheck`, `/api/token`, `/api/quit`). |
| `pr_pull/viewer/page.html` | Minimal HTML shell with `__CSS__`, `__DATA__`, and `__JS__` assembly markers, plus `__NTCSS__`, `__NTJS__` and `__VERSION__` in the head for the UI kit. |
| `pr_pull/viewer/nt/` | The shared Neutralino UI kit (header, colours, light/dark, Appearance and About), copied in by the kit's `sync.py`; never edited here. Inlined into the page by `viewer.py`. |
| `pr_pull/viewer/style.css` | Page colours taken from the UI kit, pr_pull's own diff and syntax colours for light and the kit's dark mode (WCAG AA contrast tested), and layout styles. |
| `pr_pull/viewer/01_core.js` | Data loader, DOM helpers, provider metadata helpers (`prov()`, `itLabel()`, `isOpenThread()`, `commitUrl()`, `historyUrl()`), and state. |
| `pr_pull/viewer/02_drafts.js` | Browser `localStorage` draft store, commit SHA capture, draft cards, status dropdowns, and JSON export. |
| `pr_pull/viewer/03_live.js` | Live server RPC client, periodic watch polling + visibility-change check, update banner, token entry, and post confirmation UI. |
| `pr_pull/viewer/04_highlight.js` | Lightweight syntax highlighter for C/C++, Python, JS/TS, Rust, Go, Java, C#, shell, JSON, YAML, etc. |
| `pr_pull/viewer/05_diff.js` | Myers/LCS line diff, whitespace normalization, C-like token reflow detection, and intra-line word highlight ranges. |
| `pr_pull/viewer/06_comments.js` | Thread cards and inline reply editor (automatically hiding status controls on non-resolvable `comment` threads). |
| `pr_pull/viewer/07_analysis.js` | Static analysis filtering (severity, category, status, changed lines or baseline state, PR files), rule metadata on finding cards, and findings view with the resolved list. |
| `pr_pull/viewer/08_diffview.js` | Side-by-side and unified diff table renderer with inline comment threads, inline findings, and click-to-comment line numbers. |
| `pr_pull/viewer/09_overview.js` | Overview header, reviewers/approvals, PR description, iterations table, builds summary, and general threads. |
| `pr_pull/viewer/10_review.js` | Review progress ticks, file/change keyboard navigation, per-file git history + live diff-against-commit, "At a glance" cards, and "Where to look first" ranking. |
| `pr_pull/viewer/10b_checklist.js` | Editable review checklist with automatic hints, risky-areas detector, notes box, and Markdown review summary generator. |
| `pr_pull/viewer/10c_search.js` | Plain-text and regex search across latest code, original code, both, or comments and drafts. |
| `pr_pull/viewer/10d_suggest.js` | Offline rule-based review suggestion engine (line rules + structural rules) with per-PR dismissal persistence. |
| `pr_pull/viewer/11_render.js` | Top-level UI initialization, sidebar/toolbar rendering, keyboard shortcuts, and event wiring. |
| `pr_pull/viewer/12_layout.js` | Narrow screens: the file list slides over from the ☰ button. |

## Provider abstraction and comparison

When a user passes a URL (or a bare number resolved via a saved repo), `providers/__init__.py` inspects the URL host:

- `github.com` → `GitHubProvider`
- `gitlab.com` → `GitLabProvider`
- Any other host (e.g. on-premises `https://<server>/tfs/...`) → `AdoProvider`

Each provider implements the `Provider` ABC (`pr_pull/providers/base.py`) and translates native API responses into the common model. Display wording, thread statuses, open PR states, history URL patterns, and scope hints are defined centrally in `PROVIDER_META`:

| Concept | Azure DevOps Server | GitLab (`gitlab.com`) | GitHub (`github.com`) |
| --- | --- | --- | --- |
| Request term | PR (`Pull request`) | MR (`Merge request`) | PR (`Pull request`) |
| Iteration model | Push iterations (`iteration`) | MR diff versions (`version`), reversed to oldest-first | Pushes (`iteration`) from force-push events and `pull_request` workflow runs, else one per commit (API limit of 250) |
| Reviewer signal | Reviewers & votes | Approvals & reviewers | Reviews & requested reviewers |
| Open thread status | `active` (6 statuses supported) | `unresolved` (`resolved` / `unresolved`; non-resolvable notes are `comment`) | `unresolved` (`resolved` / `unresolved`; issue comments are `comment`) |
| Thread resolution API | `PATCH` thread status | `PUT` discussion `{resolved: bool}` | GraphQL `resolveReviewThread` / `unresolveReviewThread` |
| Inline positioning | Path + line/offset + `tracking_id` | Diff `position` (`base_sha`/`start_sha`/`head_sha`, `old_line`/`new_line`, `line_range`) | `commit_id` + `path` + `line`/`start_line` (`side: RIGHT`), with file-level fallback outside diff hunks |
| CI & static analysis | Build timeline warnings + zip artifacts | Pipelines → jobs (failed logs via `Range` tail + zip artifacts / Code Quality JSON) | Workflow runs (newest 20 iterations) → artifacts + Check Run annotations |
| Auth priority | `ADO_PAT` → saved PAT → prompt (optional separate `ADO_PAT_WRITE`) | `GITLAB_TOKEN` → `glab` CLI → saved token → prompt | `GITHUB_TOKEN` → `gh auth token` → saved token → prompt |

## Key data flows

### Pull and snapshot flow

```mermaid
sequenceDiagram
    participant CLI as cli.py
    participant Pull as pull.py
    participant Prov as Provider (ADO/GL/GH)
    participant Analysis as analysis.py
    participant Insight as insight.py / cstdcheck.py
    participant Viewer as viewer.py / server.py

    CLI->>Pull: pull(provider, pr_id, out, versions, analysis_opts, cstdcheck_opts)
    Pull->>Prov: get_pr, list_iterations, list_changes, list_threads
    Pull->>Prov: read_file (latest files -> files/)
    opt versions / --html / --serve / --cstdcheck
        Pull->>Prov: list_changes & read_file per iteration (versions/, diffs/)
        Pull->>Prov: discover_local_config (base /.pr_pull.json)
        Pull->>Insight: own_findings (base tool configs, ruff/mypy/pyright/ty, markdown, C checks) + stats
        Pull->>Insight: run_cstdcheck (base /.cstdcheck.yml or .pr_pull.json + matching .h fetch)
    end
    opt static analysis enabled
        Pull->>Analysis: collect(provider, pr, iterations, entries, opts)
        Analysis->>Prov: read base /.pr_pull.json, list_builds, build_findings
    end
    Pull->>Pull: write pr.json, threads.json, summary.md
    opt --html
        CLI->>Viewer: write_html -> review.html
    end
    opt --serve
        CLI->>Viewer: serve() on 127.0.0.1:<port>
    end
```

### Static analysis config resolution

`pr_pull/analysis_config.py` resolves configuration in strict precedence order:

1. Explicit `--analysis-config FILE` (syntax or schema errors fail immediately).
2. `/.pr_pull.json` from the **base/target commit** of the repository (never the PR head; if the PR modifies `/.pr_pull.json`, a warning is printed and the PR version is ignored).
3. User settings file (`%APPDATA%\pr_pull\.pr_pull.json` or `~/.config/pr_pull/.pr_pull.json`).
4. Built-in defaults (also used as a soft fallback with a warning if a repo or settings config file is malformed).

CLI flags `--analysis-step` and `--analysis-artifact` override the corresponding fields from the loaded config.

### Local `--serve` watch and refresh cycle

1. Every 60 seconds (and when the browser tab regains visibility), `03_live.js` sends `POST /api/changes` with header `X-Token`.
2. `server.py` compares current upstream iterations, threads, PR status, and reviewer votes against the in-memory bundle and returns short human-readable change phrases (e.g. `"1 new push (iteration 3)"`, `"2 new replies"`, `"MR is now merged"`).
3. When the user clicks **Pull now** or **Pull updates** (`POST /api/refresh`):
   - If the iteration signature `[(id, commit), ...]` changed, a full `pull()` runs to fetch new file versions and diffs.
   - Otherwise, only threads, PR metadata/votes, and builds are refreshed in place.
4. `server.py` returns the updated viewer JSON payload; the browser swaps `D` in place while preserving drafts, reviewed checkboxes, checklist ticks, notes, and dismissed suggestions in `localStorage`.

## Security model

| Boundary | Protection |
| --- | --- |
| **Local server access** | Binds only to `127.0.0.1`. Opening the page requires `?t=<random-token>` (otherwise returns `404`). All `/api/*` endpoints require `X-Token`. |
| **DNS rebinding & CSRF** | Every request validates the `Host` header against `127.0.0.1:<port>` / `localhost:<port>`, and `POST` requests with an `Origin` header must match the local server origin. |
| **Credential isolation** | Tokens from environment variables or `gh`/`glab` CLIs are never written to disk. Cross-host HTTP redirects (e.g. GitHub/GitLab artifact storage presigned URLs) use a custom `urllib.request.HTTPRedirectHandler` that strips `Authorization` and `PRIVATE-TOKEN` headers whenever the host changes. |
| **Untrusted repository/CI files** | `safe_dest()` rejects `..`, absolute paths, and escape attempts when writing PR files or extracting artifact zips. XML parsers reject DTD/entity declarations (`<!DOCTYPE` / `<!ENTITY`). Viewer JSON escapes `<`, `>`, `&` to prevent `</script>` breakout. |
| **Accidental posting** | Drafts are staged locally first. Posting via `--serve` or `--post` always displays a human-readable summary and requires explicit user confirmation. On GitHub, inline drafts record their commit SHA and refuse to post if a force-push removed that commit or if the file is not in the PR. |
| **Config tampering** | `/.pr_pull.json`, `/.cstdcheck.yml`/`.yaml`, `pyproject.toml` (`[tool.ruff]` and `[tool.mypy]`), `ruff.toml`/`.ruff.toml`, and `.markdownlint.json`/`.markdownlintrc` are always fetched from the base/target commit so a PR cannot silently disable or weaken its own checks. `[tool.mypy]` tables that specify `plugins` are refused because mypy plugins execute arbitrary Python code. |

## Testing architecture

Run the entire suite with the Python standard library only:

```powershell
python -m unittest discover -s tests -t .
```

| Test module | Coverage |
| --- | --- |
| `tests/mock_ado.py`, `mock_gitlab.py`, `mock_github.py` | Local `ThreadingHTTPServer` fakes implementing the exact REST/GraphQL endpoints used by each provider, including pagination (`Link` / `X-Next-Page`), GraphQL resolve/unresolve, and separate redirected artifact hosts that verify auth headers are never leaked. |
| `tests/test_pull_and_serve.py` | End-to-end ADO pull, static analysis, viewer, `--serve` security/watch/post, and missing Build (Read) handling. |
| `tests/test_gitlab.py` | End-to-end GitLab URL parsing, pull, approvals, discussions (including non-resolvable `individual_note`), `Range` trace tails, path traversal, collapsed diffs, `--html`, `--serve` watch/push/post, and `--post`. |
| `tests/test_github.py` | End-to-end GitHub URL parsing, pull, reviews, GraphQL thread resolve/unresolve, Check Run annotations, Actions artifacts, force-push safety, rate limits, build cap, `--html`, `--serve` watch/push/post, and `--post`. |
| `tests/test_github_pushes.py` | GitHub iterations as pushes: CI runs, force-push events, garbage-collected heads, the commit fallback, comment mapping and drafts on replaced pushes. |
| `tests/test_providers.py` | Common-model generic provider flow and static boundary check ensuring no ADO fields or URLs leak outside `ado.py`. |
| `tests/test_viewer.py` | Viewer assembly, `</script>` escaping, `node --check` syntax validation, Node-executed JS tests for ADO/GitLab/GitHub wording/statuses/URLs/summaries, and WCAG AA contrast validation for light and dark themes. |
| `tests/test_codelens.py`, `codelens_fixture.py` | End to end on all three providers: CodeLens SARIF for C, C++ and Python as an artifact, through pull, `summary.md`, `--analysis-info`, the offline page and `--serve`. |
| `tests/support.py` | Shared test helpers (isolated settings directories, temporary environment management, and running the viewer scripts in Node). |
| `tests/test_cstdcheck.py` | Unit and end-to-end tests for stdlib YAML parsing, all 46 `cstdcheck` rules, inline waivers, 512 KB cap, matching `.h` fetching, opt-in/opt-out discovery, base-commit security, CLI `--cstdcheck` flags, and `--serve` `/api/cstdcheck`. |
| `tests/test_analysis_config.py`, `test_parsing.py`, `test_insight.py`, `test_reflow_update.py` | `.pr_pull.json` provider/`local`/`cstdcheck` schema and precedence; SARIF/cppcheck/GCC/MSVC/IAR/C-STAT/Code Quality parsers; reflow detection, churn, complexity, suggestion rules; Python `ruff` (including a real-`ruff` test when installed), `mypy`, `pyright`, `ty`, and built-in/external Markdown validation tests. |
| `tests/test_auth.py`, `test_config.py`, `test_post.py` | Token lookup precedence, settings migration, and draft validation. |
| `tests/test_no_secrets.py` | Repository-wide guard failing if PAT-shaped strings, disallowed hostnames, saved settings files, or unauthorized `tokens.json` writers appear in the tree. |
