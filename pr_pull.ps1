# Launcher for pr_pull (Azure DevOps Server, github.com, gitlab.com).
# Usage: .\pr_pull.ps1 <PR/MR URL or number> [options]
# Auth: ADO_PAT / --set-pat (ADO), GITHUB_TOKEN or `gh` (GitHub), GITLAB_TOKEN or `glab` (GitLab).
# On first run it installs the optional analysers (lizard, flawfinder, ruff) for the current user.
# Set PR_PULL_NO_INSTALL=1 (or ADO_PR_PULL_NO_INSTALL=1) to skip that.
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { $python = Get-Command py -ErrorAction SilentlyContinue }
if (-not $python) { Write-Error 'Python 3.9 or later was not found on PATH.'; exit 1 }

$script = Join-Path $PSScriptRoot 'pr_pull.py'
if (-not ($env:PR_PULL_NO_INSTALL -or $env:ADO_PR_PULL_NO_INSTALL)) {
    & $python.Source -c "import importlib.util as u,shutil,sys; sys.exit(0 if all(shutil.which(m) or u.find_spec(m) for m in ('lizard','flawfinder','ruff')) else 1)"
    if ($LASTEXITCODE -ne 0) {
        try { & $python.Source $script --install-tools } catch { Write-Warning "Optional analysers not installed: $_" }
    }
}

& $python.Source $script @args
exit $LASTEXITCODE
