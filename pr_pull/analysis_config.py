"""Static analysis configuration file (.pr_pull.json): schema validation, loading and overrides."""
import json
import re
from pathlib import Path

CONFIG_FILENAME = ".pr_pull.json"

# Artifacts whose names match this are downloaded when no config or CLI override says otherwise.
DEFAULT_ARTIFACT_RE = r"(?i)analy|lint|sarif|static|cppcheck|tidy|misra|polyspace|codeql|scan|report"

PROVIDERS = ("ado", "gitlab", "github")
OPTIONAL_SECTIONS = ("cstdcheck",)
PARSERS = ("auto", "sarif", "cppcheck", "text", "cstat", "codequality")

_ALLOWED_SECTION_KEYS = {
    "ado": frozenset({"pipelines", "steps", "jobs", "artifacts"}),
    "gitlab": frozenset({"pipelines", "steps", "jobs", "artifacts"}),
    "github": frozenset({"pipelines", "workflows", "steps", "jobs", "artifacts"}),
}
_ALLOWED_ARTIFACT_KEYS = frozenset({"name", "parser", "files"})


class AnalysisConfigError(ValueError):
    """Raised when a static analysis config file cannot be read or fails validation."""


def _compile_regex(pattern, where, source):
    if not isinstance(pattern, str) or not pattern:
        raise AnalysisConfigError(f"{source}: {where} must be a non-empty regular expression string.")
    try:
        return re.compile(pattern)
    except re.error as e:
        raise AnalysisConfigError(f"{source}: {where} has invalid regular expression {pattern!r}: {e}") from e


def _parse_regex_list(value, where, source):
    if value is None:
        return None
    if not isinstance(value, list):
        raise AnalysisConfigError(f"{source}: {where} must be a list of regular expression strings or null.")
    out = []
    for i, item in enumerate(value):
        rx = _compile_regex(item, f"{where}[{i}]", source)
        out.append((item, rx))
    return out


def _default_artifacts():
    return [{
        "pattern": DEFAULT_ARTIFACT_RE,
        "regex": re.compile(DEFAULT_ARTIFACT_RE),
        "parser": "auto",
        "files_pattern": None,
        "files_regex": None,
    }]


def _parse_artifacts(value, where, source):
    if value is None:
        return _default_artifacts()
    if not isinstance(value, list):
        raise AnalysisConfigError(f"{source}: {where} must be a list of artifact objects or null.")
    out = []
    for i, item in enumerate(value):
        loc = f"{where}[{i}]"
        if not isinstance(item, dict):
            raise AnalysisConfigError(f"{source}: {loc} must be a JSON object.")
        unknown = sorted(set(item) - _ALLOWED_ARTIFACT_KEYS)
        if unknown:
            raise AnalysisConfigError(
                f"{source}: {loc} has unknown field(s) {', '.join(unknown)} "
                f"(allowed: {', '.join(sorted(_ALLOWED_ARTIFACT_KEYS))})."
            )
        if "name" not in item:
            raise AnalysisConfigError(f"{source}: {loc}.name is required.")
        name_rx = _compile_regex(item["name"], f"{loc}.name", source)
        parser = item.get("parser", "auto")
        if not isinstance(parser, str) or parser not in PARSERS:
            raise AnalysisConfigError(
                f"{source}: {loc}.parser must be one of {', '.join(PARSERS)} (got {parser!r})."
            )
        files_pat = item.get("files")
        files_rx = None
        if files_pat is not None:
            files_rx = _compile_regex(files_pat, f"{loc}.files", source)
        out.append({
            "pattern": item["name"],
            "regex": name_rx,
            "parser": parser,
            "files_pattern": files_pat,
            "files_regex": files_rx,
        })
    return out


def _parse_provider_section(provider, raw, source):
    if not isinstance(raw, dict):
        raise AnalysisConfigError(f"{source}: {provider} must be a JSON object.")
    allowed = _ALLOWED_SECTION_KEYS[provider]
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise AnalysisConfigError(
            f"{source}: {provider} has unknown field(s) {', '.join(unknown)} "
            f"(allowed: {', '.join(sorted(allowed))})."
        )
    if "pipelines" in raw and "workflows" in raw:
        raise AnalysisConfigError(f"{source}: {provider} cannot specify both 'pipelines' and 'workflows'.")
    if "steps" in raw and "jobs" in raw:
        raise AnalysisConfigError(f"{source}: {provider} cannot specify both 'steps' and 'jobs'.")

    pipe_key = "workflows" if "workflows" in raw else "pipelines"
    step_key = "jobs" if "jobs" in raw else "steps"
    return {
        "provider": provider,
        "source": source,
        "pipelines": _parse_regex_list(raw.get(pipe_key), f"{provider}.{pipe_key}", source),
        "steps": _parse_regex_list(raw.get(step_key), f"{provider}.{step_key}", source),
        "artifacts": _parse_artifacts(raw.get("artifacts"), f"{provider}.artifacts", source),
    }


def default_config(provider="ado", source="built-in defaults (no .pr_pull.json found)"):
    """Default analysis config reproducing the built-in behaviour."""
    return {
        "provider": provider,
        "source": source,
        "pipelines": None,
        "steps": None,
        "artifacts": _default_artifacts(),
    }


def _parse_cstdcheck_section(raw, source):
    if raw is None or isinstance(raw, bool):
        return raw
    if not isinstance(raw, dict):
        raise AnalysisConfigError(f"{source}: cstdcheck must be a JSON object, boolean or null.")
    from .cstdcheck import Config as CstdConfig, ConfigError as CstdConfigError
    try:
        CstdConfig(raw)
    except CstdConfigError as e:
        raise AnalysisConfigError(f"{source}: cstdcheck: {e}.") from e
    return raw


def parse_config_text(text, source="<config>"):
    """Parse and validate a .pr_pull.json document. Returns {provider_name: config_dict}."""
    try:
        doc = json.loads(text)
    except ValueError as e:
        raise AnalysisConfigError(f"{source}: invalid JSON ({e}).") from e
    if not isinstance(doc, dict):
        raise AnalysisConfigError(f"{source}: top-level value must be a JSON object.")
    allowed_top = set(PROVIDERS) | set(OPTIONAL_SECTIONS)
    unknown = sorted(set(doc) - allowed_top)
    if unknown:
        raise AnalysisConfigError(
            f"{source}: unknown provider section(s) {', '.join(unknown)} "
            f"(allowed: {', '.join(PROVIDERS + OPTIONAL_SECTIONS)})."
        )
    out = {}
    for name, raw in doc.items():
        if name == "cstdcheck":
            _parse_cstdcheck_section(raw, source)
        else:
            out[name] = _parse_provider_section(name, raw, source)
    return out


def load_config_file(path):
    """Read and validate a local JSON analysis config file."""
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        raise AnalysisConfigError(f"Cannot read analysis config {p}: {e}.") from e
    return parse_config_text(text, source=str(p))


def select_provider_config(sections, provider, source):
    """Return the validated config for `provider` from parsed sections, or defaults if absent."""
    if provider in sections:
        return sections[provider]
    return default_config(provider, source=f"{source} (no '{provider}' section; using built-in defaults)")


def apply_cli_overrides(cfg, *, step=None, artifact=None):
    """Return a copy of `cfg` with any CLI --analysis-step / --analysis-artifact overrides applied."""
    out = dict(cfg)
    notes = []
    if step is not None:
        rx = step if isinstance(step, re.Pattern) else _compile_regex(step, "--analysis-step", "CLI")
        out["steps"] = [(rx.pattern, rx)]
        notes.append("--analysis-step")
    if artifact is not None:
        rx = artifact if isinstance(artifact, re.Pattern) else _compile_regex(artifact, "--analysis-artifact", "CLI")
        out["artifacts"] = [{
            "pattern": rx.pattern,
            "regex": rx,
            "parser": "auto",
            "files_pattern": None,
            "files_regex": None,
        }]
        notes.append("--analysis-artifact")
    if notes:
        out["source"] = f"{cfg['source']} (overridden by {', '.join(notes)})"
    return out


def discover_config(provider, base_commit="", *, head_commit="", config_path=None,
                    settings_dir=None, step_override=None, artifact_override=None):
    """Locate, load, validate and apply CLI overrides to the static analysis config.

    Search order:
      1. Explicit `config_path` (--analysis-config). Errors here raise AnalysisConfigError.
      2. `/.pr_pull.json` in the reviewed repository at `base_commit` (never the untrusted PR head).
         If `head_commit` differs from `base_commit`, a warning is recorded on the config.
      3. `.pr_pull.json` in the user settings folder (%APPDATA%\\pr_pull\\ or ~/.config/pr_pull/).
      4. Built-in defaults.
    """
    provider_name = getattr(provider, "name", "") or "ado"
    warnings = []
    if config_path is not None:
        sections = load_config_file(config_path)
        cfg = select_provider_config(sections, provider_name, str(Path(config_path)))
    else:
        cfg = None
        base_raw = None
        if provider is not None and base_commit:
            base_raw = provider.read_file("/" + CONFIG_FILENAME, base_commit)
            if base_raw is not None:
                source = f"/{CONFIG_FILENAME} in repo (base)"
                try:
                    text = base_raw.decode("utf-8")
                except UnicodeDecodeError as e:
                    raise AnalysisConfigError(f"{source}: file is not valid UTF-8 ({e}).") from e
                sections = parse_config_text(text, source=source)
                cfg = select_provider_config(sections, provider_name, source)
        if provider is not None and head_commit and head_commit != base_commit:
            head_raw = provider.read_file("/" + CONFIG_FILENAME, head_commit)
            if head_raw != base_raw:
                warnings.append(
                    f"this PR changes /{CONFIG_FILENAME}; ignoring the PR version and using the base/target version"
                )
        if cfg is None:
            if settings_dir is None:
                from .config import config_dir
                settings_dir = config_dir()
            user_file = Path(settings_dir) / CONFIG_FILENAME
            if user_file.is_file():
                sections = load_config_file(user_file)
                cfg = select_provider_config(sections, provider_name, str(user_file))
            else:
                cfg = default_config(provider_name)
    out = apply_cli_overrides(cfg, step=step_override, artifact=artifact_override)
    if warnings:
        out["warnings"] = warnings
        out["source"] = f"{out['source']} ({'; '.join(warnings)})"
    return out


# ---- matching helpers ----

def matches_pipeline(cfg, name):
    pipes = cfg.get("pipelines")
    if pipes is None:
        return True
    return any(rx.search(name or "") for _, rx in pipes)


def matches_step(cfg, name):
    steps = cfg.get("steps")
    if steps is None:
        return True
    return any(rx.search(name or "") for _, rx in steps)


def matching_artifact_rules(cfg, artifact_name):
    return [rule for rule in cfg.get("artifacts", []) if rule["regex"].search(artifact_name or "")]


def parser_for_member(rules, member_name):
    """Return parser name for the first rule matching `member_name`, or None if excluded."""
    for rule in rules:
        frx = rule.get("files_regex")
        if frx is None or frx.search(member_name):
            return rule["parser"]
    return None


def format_config(cfg):
    """Human-readable summary of the active analysis config, for --analysis-info."""
    def fmt_list(items):
        if items is None:
            return "all"
        if not items:
            return "none"
        return ", ".join(pat for pat, _ in items)

    pipe_label = "Workflows" if cfg.get("provider") == "github" else "Pipelines"
    step_label = "Steps" if cfg.get("provider") == "ado" else "Jobs"
    steps_val = fmt_list(cfg.get("steps"))
    if cfg.get("provider") == "gitlab" and cfg.get("steps") is None:
        steps_val = "failed/warning jobs only (set jobs in .pr_pull.json or --analysis-step for passing jobs)"
    lines = [
        f"Analysis config (provider: {cfg.get('provider', 'unknown')})",
        f"  Source: {cfg.get('source', 'unknown')}",
        f"  {pipe_label}: {fmt_list(cfg.get('pipelines'))}",
        f"  {step_label}: {steps_val}",
    ]
    arts = cfg.get("artifacts") or []
    if not arts:
        lines.append("  Artifacts: none")
    else:
        lines.append("  Artifacts:")
        for rule in arts:
            extra = f", files: {rule['files_pattern']}" if rule.get("files_pattern") else ""
            lines.append(f"    - {rule['pattern']} (parser: {rule['parser']}{extra})")
    return "\n".join(lines)
