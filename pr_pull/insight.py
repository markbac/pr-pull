"""Local checks run by pr_pull itself, plus churn, git history and complexity figures.

Everything here is original code using only the Python standard library. Built-in checks cover
C/C++, Python and Markdown; optional external tools (ruff, mypy, pyright, ty, pymarkdownlnt,
markdownlint-cli2, cppcheck, flawfinder and lizard) are only ever run as separate programs when
installed, never bundled."""
import ast
import difflib
import fnmatch
import json
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .analysis import finding, parse_cppcheck_xml
from .analysis_config import default_local_config
from .providers import as_provider
from .versions import safe_dest

MAX_LINES = 20000
MAX_LOCAL_FILE_BYTES = 512 * 1024
MAX_TOOL_OUTPUT_BYTES = 4 * 1024 * 1024
LOCAL_TOOL_TIMEOUT = 30
C_EXT = (".c", ".h", ".cc", ".cpp", ".hpp")
PY_EXT = (".py", ".pyi")
MD_EXT = (".md", ".mdx")
BANNED = re.compile(r"\b(strcpy|strcat|sprintf|vsprintf|gets|atoi|atol|atof|strtok)\s*\(")
TODO = re.compile(r"\b(TODO|FIXME|XXX|HACK)\b")
BARE_EXCEPT = re.compile(r"^\s*except\s*:")


def text_at(history, path, iteration):
    """Text of `path` at an iteration (0 = original), or None if absent or binary."""
    data = None
    for i, d in history.get(path, []):
        if i <= iteration:
            data = d
    if data is None or b"\0" in data:
        return None
    return data.decode("utf-8", "replace")


def _lines(text):
    if text is None:
        return []
    lines = text.replace("\r\n", "\n").split("\n")
    return lines[:-1] if lines and lines[-1] == "" else lines


def _norm(lines):
    return [" ".join(x.split()) for x in lines]


def _ops(a, b):
    if len(a) > MAX_LINES or len(b) > MAX_LINES:
        return []
    return difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()


def added_lines(old, new):
    """1-based numbers of lines in `new` that are not in `old`, ignoring whitespace."""
    a, b = _norm(_lines(old)), _norm(_lines(new))
    out = set()
    for tag, _i1, _i2, j1, j2 in _ops(a, b):
        if tag in ("insert", "replace"):
            out.update(range(j1 + 1, j2 + 1))
    return out


TOKEN = re.compile(r"/\*.*?\*/|//[^\n]*|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[A-Za-z_]\w*|\d[\w.]*"
                   r"|<<=|>>=|\.\.\.|->|\+\+|--|<<|>>|<=|>=|==|!=|&&|\|\||[-+*/%&|^]=|\S", re.S)


def _same_code(x, y):
    """True if two blocks have the same tokens, that is they only differ in layout."""
    p, q = TOKEN.findall("\n".join(x)), TOKEN.findall("\n".join(y))
    return bool(p) and p == q


def _reflowed(x, y):
    """Lines of x and y that are the same code laid out differently, as (lines in x, lines in y)."""
    if not x or not y or len(x) > 200 or len(y) > 200:
        return 0, 0
    p = q = dx = dy = 0
    while p < len(x) and q < len(y):
        hit = None
        for total in range(2, 17):
            for k in range(1, total):
                n = total - k
                if p + k <= len(x) and q + n <= len(y) and _same_code(x[p:p + k], y[q:q + n]):
                    hit = (k, n)
                    break
            if hit:
                break
        if hit:
            p, q, dx, dy = p + hit[0], q + hit[1], dx + hit[0], dy + hit[1]
        else:
            p, q = p + 1, q + 1
    return dx, dy


def _counts(old, new, norm, reflow=False):
    raw_a, raw_b = _lines(old), _lines(new)
    if norm:  # blank lines are whitespace too and take no part in the comparison
        raw_a, raw_b = [x for x in raw_a if x.strip()], [x for x in raw_b if x.strip()]
    a, b = (_norm(raw_a), _norm(raw_b)) if norm else (raw_a, raw_b)
    add = dele = 0
    for tag, i1, i2, j1, j2 in _ops(a, b):
        if tag == "equal":
            continue
        dele += i2 - i1
        add += j2 - j1
        if reflow and tag == "replace":
            dx, dy = _reflowed(raw_a[i1:i2], raw_b[j1:j2])
            dele -= dx
            add -= dy
    return add, dele


def churn(history, iterations):
    """Lines added and removed per file for each iteration against the previous one."""
    ids = [0] + [it["id"] for it in iterations]
    out = {}
    for path in history:
        rows, prev = [], None
        c_like = path.lower().endswith(C_EXT + (".java", ".js", ".ts", ".cs", ".go", ".rs"))
        for n, i in enumerate(ids):
            cur = text_at(history, path, i)
            if n:
                add, dele = _counts(prev, cur, True, c_like)
                radd, rdel = _counts(prev, cur, False)
                rows.append({"i": i, "add": add, "del": dele,
                             "ws": max(0, radd - add) + max(0, rdel - dele)})
            prev = cur
        base, last = text_at(history, path, 0), text_at(history, path, ids[-1])
        add, dele = _counts(base, last, True, c_like)
        rework = sum(r["add"] + r["del"] for r in rows[1:])
        out[path] = {"iters": rows, "add": add, "del": dele, "rework": rework}
    return out


# ---- complexity (approximate) ----

DECISION = re.compile(r"\b(?:if|for|while|case)\b|&&|\|\||\?")


def _c_functions(text):
    """(name, first line, line count, max nesting, decision points) for each C function."""
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    src = re.sub(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', '""', src)
    src = re.sub(r"//[^\n]*", "", src)
    out, depth, header, start, line, fn = [], 0, [], None, 1, None
    for ch in src:
        if ch == "\n":
            line += 1
        if depth == 0:
            if ch == "{":
                head = " ".join("".join(header[-600:]).split())
                m = re.search(r"(\w+) ?\([^()]*\)[\w ]*$", head)  # linear: no nested quantifiers
                is_fn = m and not re.match(r"(?:typedef|struct|union|enum)\b", head) \
                    and m.group(1) not in ("if", "while", "for", "switch")
                fn = {"name": m.group(1), "line": line, "body": [], "max": 1} if is_fn else None
                depth = 1
                header = []
            elif ch in ";}":
                header = []
            else:
                header.append(ch)
        else:
            if fn is not None:
                fn["body"].append(ch)
            if ch == "{":
                depth += 1
                if fn is not None:
                    fn["max"] = max(fn["max"], depth)
            elif ch == "}":
                depth -= 1
                if depth == 0 and fn is not None:
                    body = "".join(fn["body"])
                    out.append((fn["name"], fn["line"], line - fn["line"] + 1, fn["max"] - 1,
                                1 + len(DECISION.findall(body))))
                    fn = None
    return out


def _py_functions(text):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            cc, depth = 1, 0

            def walk(n, d):
                nonlocal cc, depth
                for c in ast.iter_child_nodes(n):
                    nest = isinstance(c, (ast.If, ast.For, ast.While, ast.Try, ast.With))
                    if isinstance(c, (ast.If, ast.For, ast.While, ast.ExceptHandler, ast.IfExp)):
                        cc += 1
                    if isinstance(c, ast.BoolOp):
                        cc += len(c.values) - 1
                    depth = max(depth, d + nest)
                    walk(c, d + nest)
            walk(node, 0)
            out.append((node.name, node.lineno, (node.end_lineno or node.lineno) - node.lineno + 1,
                        depth, cc))
    return out


def _functions(path, text):
    if text is None:
        return []
    low = path.lower()
    if low.endswith(C_EXT):
        return _c_functions(text.replace("\r\n", "\n"))
    if low.endswith(".py"):
        return _py_functions(text)
    return []


def complexity(history, latest):
    """Function counts and the most complex functions per file, latest against the original."""
    out = {}
    for path in history:
        try:
            now, base = _functions(path, text_at(history, path, latest)), \
                _functions(path, text_at(history, path, 0))
        except Exception as e:  # a parsing quirk must never stop the pull
            print(f"  complexity skipped for {path}: {e}", file=sys.stderr)
            continue
        if not now and not base:
            continue
        old = {f[0]: f for f in base}
        top = sorted(now, key=lambda f: -f[4])[:5]
        out[path] = {"functions": len(now), "was": len(base),
                     "maxLen": max((f[2] for f in now), default=0),
                     "maxCc": max((f[4] for f in now), default=0),
                     "top": [{"name": f[0], "line": f[1], "len": f[2], "depth": f[3], "cc": f[4],
                              "was": old[f[0]][4] if f[0] in old else None} for f in top]}
    return out


# ---- checks ----

def _builtin(path, text, added, iteration):
    low = path.lower()
    found = []

    def add(line, sev, rule, msg):
        found.append(finding(raw=path, path=path, line=line, sev=sev, rule=rule, msg=msg,
                             src="built-in checks", tool="pr_pull", build="local",
                             iter=iteration, local=True, status="new"))

    for n, line in enumerate(_lines(text), start=1):
        if n not in added:
            continue
        stripped = line.lstrip()
        if "\t" in line and not low.endswith((".mk", "makefile")):
            add(n, "note", "LOCAL-TAB", "Tab character")
        if line != line.rstrip():
            add(n, "note", "LOCAL-TRAILING-WS", "Trailing whitespace")
        if len(line.expandtabs(4)) > 120:
            add(n, "note", "LOCAL-LONG-LINE", "Line is longer than 120 characters")
        if TODO.search(line):
            add(n, "note", "LOCAL-TODO", "TODO/FIXME marker added")
        if low.endswith(C_EXT) and not stripped.startswith(("//", "/*", "*")):
            m = BANNED.search(line)
            if m:
                add(n, "warning", "LOCAL-BANNED-FUNC", f"{m.group(1)}() is unsafe or unchecked")
        if low.endswith(".py") and BARE_EXCEPT.match(line):
            add(n, "warning", "LOCAL-PY-BARE-EXCEPT", "Bare except hides errors")
    if low.endswith(".py"):
        try:
            ast.parse(text)
        except SyntaxError as e:
            add(e.lineno or 1, "error", "LOCAL-PY-SYNTAX", f"Syntax error: {e.msg}")
    return found


def local_findings(history, iterations):
    out = []
    for it in iterations:
        for path in history:
            text = text_at(history, path, it["id"])
            if text is None:
                continue
            added = added_lines(text_at(history, path, 0), text)
            out += _builtin(path, text, added, it["id"])
    return out


def cppcheck_findings(history, latest, *, ran_tools=None):
    """Run cppcheck, if installed, on the latest version of the changed C files."""
    exe = shutil.which("cppcheck")
    if not exe:
        print("  cppcheck not found on PATH, skipped", file=sys.stderr)
        return []
    found = []
    with tempfile.TemporaryDirectory() as tmp:
        root, rel = Path(tmp), []
        for path in history:
            text = text_at(history, path, latest)
            if text is None or not path.lower().endswith((".c", ".cc", ".cpp")):
                continue
            dest = root / path.lstrip("/")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(text.encode("utf-8"))
            rel.append(dest)
        if not rel:
            return []
        try:
            r = subprocess.run([exe, "--xml", "--xml-version=2", "-q",
                                "--enable=warning,style,portability", "--inline-suppr", *map(str, rel)],
                               capture_output=True, text=True, timeout=600, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            print(f"  cppcheck failed: {e}", file=sys.stderr)
            return []
        if ran_tools is not None:
            ran_tools.add("cppcheck")
        src = _tool_src("cppcheck", "cppcheck", [exe], cwd=root)
        for f in parse_cppcheck_xml(r.stderr, src):
            raw = Path(f["raw"])
            try:
                path = "/" + raw.relative_to(root).as_posix()
            except ValueError:
                continue
            if path not in history or not f["line"]:
                continue
            added = added_lines(text_at(history, path, 0), text_at(history, path, latest))
            f.update(path=path, build="local", iter=latest, local=True,
                     status="new" if f["line"] in added else "unchanged")
            found.append(f)
    return found


C_EXT = (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp")


def _find_tool(name):
    """The command for a pip-installed tool: on PATH, or run as a module with this Python."""
    exe = shutil.which(name)
    if exe:
        return [exe]
    import importlib.util
    return [sys.executable, "-m", name] if importlib.util.find_spec(name) else None


def _matches_ignore(repo_path, patterns):
    if not patterns:
        return False
    rel = repo_path.lstrip("/")
    name = posixpath.basename(rel)
    for pat in patterns:
        p = pat.lstrip("/")
        if fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(repo_path, pat) or fnmatch.fnmatch(name, pat):
            return True
        if p.startswith("**/") and fnmatch.fnmatch(rel, p[3:]):
            return True
        if "/**/" in p:
            head, tail = p.split("/**/", 1)
            if fnmatch.fnmatch(rel, f"{head}/{tail}") or fnmatch.fnmatch(rel, f"{head}/*/{tail}"):
                return True
    return False


def _stage(history, latest, exts, root, *, ignore_files=None, max_bytes=MAX_LOCAL_FILE_BYTES, tool_label=None):
    """Write the latest version of matching files under root. Returns {written path: repo path}."""
    staged = {}
    for path in sorted(history):
        text = text_at(history, path, latest)
        if text is None or not path.lower().endswith(exts):
            continue
        if _matches_ignore(path, ignore_files):
            continue
        raw = text.encode("utf-8")
        if max_bytes and len(raw) > max_bytes:
            who = tool_label or "local check"
            print(f"  {who}: skipped {path} ({len(raw) // 1024} KB exceeds {max_bytes // 1024} KB limit)",
                  file=sys.stderr)
            continue
        dest = safe_dest(root, path)
        if dest is None:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        staged[dest.as_posix()] = path
    return staged


def _run_tool(cmd, label, *, timeout=LOCAL_TOOL_TIMEOUT, cwd=None):
    """Run an external CLI tool with shell=False, timeout and capped output."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"  {label} failed: {e}", file=sys.stderr)
        return None
    stdout = (r.stdout or "")[:MAX_TOOL_OUTPUT_BYTES]
    stderr = (r.stderr or "")[:MAX_TOOL_OUTPUT_BYTES]
    return subprocess.CompletedProcess(r.args, r.returncode, stdout, stderr)


ANALYSER_SPECS = (
    ("ruff", ("ruff",), "MIT", "Python linter and formatter"),
    ("mypy", ("mypy",), "MIT", "Python static type checker"),
    ("pyright", ("pyright",), "MIT", "Python static type checker"),
    ("ty", ("ty",), "MIT", "Python static type checker"),
    ("pymarkdownlnt", ("pymarkdown", "pymarkdownlnt"), "MIT", "Markdown linter"),
    ("markdownlint-cli2", ("markdownlint-cli2",), "MIT", "Markdown linter"),
    ("cppcheck", ("cppcheck",), "GPL-3 (separate program)", "C/C++ static analyser"),
    ("flawfinder", ("flawfinder",), "GPL-2 (separate program)", "C/C++ security scanner"),
    ("lizard", ("lizard",), "MIT", "Cyclomatic complexity analyser"),
)
_VERSION_CACHE = {}
_VERSION_RE = re.compile(r"\b(\d+\.\d+(?:\.\d+)?(?:[-+.\w]*)?)\b")


def clear_version_cache():
    """Clear the cached external analyser versions (for tests)."""
    _VERSION_CACHE.clear()


def _find_analyser_cmd(name):
    for spec_name, aliases, _lic, _purpose in ANALYSER_SPECS:
        if spec_name == name:
            for alias in aliases:
                cmd = _find_tool(alias)
                if cmd:
                    return cmd
            return None
    return _find_tool(name)


def tool_version(name, cmd=None, *, cwd=None):
    """Return the version string for external analyser `name` (cached once per run), or 'unknown'."""
    if name in _VERSION_CACHE:
        return _VERSION_CACHE[name]
    run_cmd = cmd or _find_analyser_cmd(name)
    if not run_cmd:
        return "unknown"
    r = _run_tool([*run_cmd, "--version"], f"{name} --version", timeout=10, cwd=cwd)
    ver = "unknown"
    if r is not None and r.returncode == 0:
        first = next((ln.strip() for ln in (r.stdout + "\n" + r.stderr).splitlines() if ln.strip()), "")
        if first:
            m = _VERSION_RE.search(first)
            ver = m.group(1) if m else first[:60]
    _VERSION_CACHE[name] = ver
    return ver


def _tool_src(label, name, cmd=None, *, cwd=None):
    ver = tool_version(name, cmd, cwd=cwd)
    return f"{label} {ver} run by pr_pull" if ver and ver != "unknown" else f"{label} run by pr_pull"


def detect_analysers(ran_tools=None):
    """Detect optional external analysers, their versions and licences."""
    ran = set(ran_tools or ())
    out = []
    for name, _aliases, licence, purpose in ANALYSER_SPECS:
        cmd = _find_analyser_cmd(name)
        available = cmd is not None
        ver = tool_version(name, cmd) if available else None
        status = "ran" if name in ran else ("installed" if available else "not installed")
        out.append({
            "name": name,
            "available": available,
            "version": ver,
            "licence": licence,
            "purpose": purpose,
            "status": status,
        })
    return out


def _line_status(history, path, latest, line):
    """Return 'new' if the file is new or `line` is on an added/changed line, else 'unchanged'."""
    old = text_at(history, path, 0)
    if old is None:
        return "new"
    added = added_lines(old, text_at(history, path, latest))
    return "new" if line in added else "unchanged"


# ---- safe base-commit tool config helpers ----

def extract_toml_section(text, prefix):
    """Extract [prefix] and [prefix.*] tables from a TOML file (Python 3.9+ stdlib, no tomllib)."""
    out = []
    keep = False
    header_re = re.compile(r"^\s*\[+\s*([^\[\]]+?)\s*\]+\s*(?:#.*)?$")
    for raw in text.splitlines():
        m = header_re.match(raw)
        if m:
            tbl = m.group(1).strip().strip('"').strip("'")
            keep = tbl == prefix or tbl.startswith(prefix + ".")
        if keep:
            out.append(raw)
    return ("\n".join(out) + "\n") if out else None


def safe_mypy_config(pyproject_text):
    """Extract [tool.mypy] from pyproject.toml, refusing configs with `plugins =`."""
    section = extract_toml_section(pyproject_text, "tool.mypy")
    if not section:
        return None
    if re.search(r"^\s*plugins\s*=", section, re.M):
        print("  mypy: ignoring repo [tool.mypy] config because it specifies plugins", file=sys.stderr)
        return None
    return section


def _read_base_text(provider, path, base_commit):
    if provider is None or not base_commit:
        return None
    try:
        with provider.soft_auth():
            raw = provider.read_file(path, base_commit)
    except Exception:
        return None
    if raw is None or b"\0" in raw or len(raw) > MAX_LOCAL_FILE_BYTES:
        return None
    return raw.decode("utf-8", "replace")


def _base_ruff_config(provider, base_commit):
    for name in ("ruff.toml", ".ruff.toml"):
        txt = _read_base_text(provider, "/" + name, base_commit)
        if txt:
            return name, txt
    pyproj = _read_base_text(provider, "/pyproject.toml", base_commit)
    if pyproj:
        sec = extract_toml_section(pyproj, "tool.ruff")
        if sec:
            return "pyproject.toml", sec
    return None, None


def _base_mypy_config(provider, base_commit):
    pyproj = _read_base_text(provider, "/pyproject.toml", base_commit)
    return safe_mypy_config(pyproj) if pyproj else None


def _base_markdownlint_config(provider, base_commit):
    for name in (".markdownlint.json", ".markdownlintrc"):
        txt = _read_base_text(provider, "/" + name, base_commit)
        if not txt:
            continue
        try:
            doc = json.loads(txt)
        except ValueError:
            continue
        if isinstance(doc, dict):
            return name, json.dumps(doc)
    return None, None


# ---- Python checks: ruff (lint + format) and optional type checkers ----

def _ruff_sev_and_cat(code):
    code = (code or "").upper()
    if code.startswith("S"):
        return "error", "security"
    if code.startswith(("F", "B")):
        return "warning", "bug"
    if code.startswith("ANN"):
        return "note", "typing"
    if code.startswith("D"):
        return "note", "docs"
    return "note", "style"


def _parse_ruff_format_diff(diff_text, staged, root):
    """Extract (repo_path, line) pairs for each formatting hunk from `ruff format --check --diff`."""
    hits = []
    cur_path = None
    hunk_re = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
    for line in diff_text.splitlines():
        if line.startswith("--- "):
            raw_file = line[4:].split("\t", 1)[0].strip()
            if raw_file.startswith(("a/", "b/")):
                raw_file = raw_file[2:]
            cur_path = _repo_path(raw_file, staged, root)
        elif cur_path and line.startswith("@@ "):
            m = hunk_re.match(line)
            if m:
                ln = max(1, int(m.group(1)))
                hits.append((cur_path, ln))
    return hits


def _warn_tool_exit2(r, label):
    if r is not None and r.returncode == 2:
        detail = next((ln.strip() for ln in (r.stderr + "\n" + r.stdout).splitlines() if ln.strip()), "")
        print(f"  {label} failed (exit 2){': ' + detail if detail else ''}", file=sys.stderr)


def _write_base_cfg(root, filename, text):
    """Write a base-commit tool config using its exact filename inside a separate subfolder."""
    cfg_dir = root / "_base_cfg"
    cfg_dir.mkdir(exist_ok=True)
    cfg_file = cfg_dir / filename
    cfg_file.write_text(text, encoding="utf-8")
    return cfg_file


def ruff_findings(history, latest, ruff_cfg=None, *, repo_config=None, ran_tools=None):
    """Python lint & format suggestions from ruff (MIT, pip install ruff) if available."""
    cfg = ruff_cfg if ruff_cfg is not None else default_local_config()["python"]["ruff"]
    if not cfg.get("enabled", True):
        return []
    if not any(p.lower().endswith(PY_EXT) and text_at(history, p, latest) is not None for p in history):
        return []
    cmd = _find_tool("ruff")
    if not cmd:
        print("  ruff not found (pip install ruff), skipped", file=sys.stderr)
        return []

    found = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        staged = _stage(history, latest, PY_EXT, root, tool_label="ruff")
        if not staged:
            return []
        if ran_tools is not None:
            ran_tools.add("ruff")
        cfg_file = None
        cfg_args = []
        if repo_config and repo_config[0] and repo_config[1]:
            cfg_file = _write_base_cfg(root, repo_config[0], repo_config[1])
            cfg_args = ["--config", str(cfg_file)]
        else:
            sel = cfg.get("select") or []
            if sel:
                cfg_args += ["--select", ",".join(sel)]
            ign = cfg.get("ignore") or []
            if ign:
                cfg_args += ["--ignore", ",".join(ign)]
            if cfg.get("line_length"):
                cfg_args += ["--line-length", str(cfg["line_length"])]

        # 1. ruff check (read-only JSON)
        ruff_src = _tool_src("ruff", "ruff", cmd, cwd=root)
        r = _run_tool([*cmd, "check", "--output-format=json", "--no-fix", "--no-cache", *cfg_args, *staged],
                      "ruff check", cwd=root)
        _warn_tool_exit2(r, "ruff check")
        if r is not None and r.returncode != 2 and r.stdout.strip():
            try:
                items = json.loads(r.stdout)
            except ValueError:
                items = []
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    path = _repo_path(item.get("filename", ""), staged, root)
                    loc = item.get("location") or {}
                    line = loc.get("row")
                    if not path or not isinstance(line, int) or line < 1:
                        continue
                    code = item.get("code") or ""
                    msg = (item.get("message") or "").strip()
                    if not msg:
                        continue
                    sev, category = _ruff_sev_and_cat(code)
                    fix = item.get("fix") if isinstance(item.get("fix"), dict) else None
                    suggestion = (fix.get("message") or "").strip() if fix else ""
                    f = finding(
                        raw=path, path=path, line=line, col=loc.get("column"),
                        sev=sev, rule=code, msg=msg, category=category,
                        src=ruff_src, tool="ruff", build="local",
                        iter=latest, local=True, status=_line_status(history, path, latest, line),
                    )
                    if suggestion:
                        f["suggestion"] = suggestion
                    found.append(f)

        # 2. ruff format --check --diff (read-only)
        fmt_src = _tool_src("ruff format", "ruff", cmd, cwd=root)
        fmt_args = ["--config", str(cfg_file)] if cfg_file else (
            ["--line-length", str(cfg["line_length"])] if cfg.get("line_length") else []
        )
        rf = _run_tool([*cmd, "format", "--check", "--diff", "--no-cache", *fmt_args, *staged],
                       "ruff format", cwd=root)
        _warn_tool_exit2(rf, "ruff format")
        if rf is not None and rf.returncode == 1 and rf.stdout:
            seen_fmt = set()
            for path, line in _parse_ruff_format_diff(rf.stdout, staged, root):
                if (path, line) in seen_fmt:
                    continue
                seen_fmt.add((path, line))
                found.append(finding(
                    raw=path, path=path, line=line, sev="note",
                    rule="RUFF-FORMAT", category="style",
                    msg="File formatting differs from ruff format.",
                    suggestion="Run `ruff format` to match formatting conventions.",
                    src=fmt_src, tool="ruff-format", build="local",
                    iter=latest, local=True, status=_line_status(history, path, latest, line),
                ))
    return found


def _select_type_checker(choice):
    if choice == "none":
        return None, None
    order = ("mypy", "pyright", "ty") if choice == "auto" else (choice,)
    for name in order:
        cmd = _find_tool(name)
        if cmd:
            return name, cmd
    return None, None


def _parse_mypy_json(stdout, staged, root, history, latest, src="mypy run by pr_pull"):
    found = []
    for raw_line in stdout.splitlines():
        raw_line = raw_line.strip()
        if not raw_line.startswith("{"):
            continue
        try:
            item = json.loads(raw_line)
        except ValueError:
            continue
        path = _repo_path(item.get("file", ""), staged, root)
        line = item.get("line")
        if not path or not isinstance(line, int) or line < 1:
            continue
        sev_raw = (item.get("severity") or "error").lower()
        sev = "warning" if sev_raw == "error" else "note"
        found.append(finding(
            raw=path, path=path, line=line, col=item.get("column"),
            sev=sev, rule=item.get("code") or "mypy", category="typing",
            msg=(item.get("message") or "").strip(),
            src=src, tool="mypy", build="local",
            iter=latest, local=True, status=_line_status(history, path, latest, line),
        ))
    return found


def _parse_pyright_json(stdout, staged, root, history, latest, src="pyright run by pr_pull"):
    found = []
    try:
        doc = json.loads(stdout)
    except ValueError:
        return []
    for item in doc.get("generalDiagnostics") or []:
        path = _repo_path(item.get("file", ""), staged, root)
        start = ((item.get("range") or {}).get("start") or {})
        line = start.get("line")
        if not path or not isinstance(line, int):
            continue
        ln = line + 1  # pyright lines are 0-based
        sev_raw = (item.get("severity") or "error").lower()
        sev = "warning" if sev_raw == "error" else "note"
        found.append(finding(
            raw=path, path=path, line=ln, col=(start.get("character", 0) + 1),
            sev=sev, rule=item.get("rule") or "pyright", category="typing",
            msg=(item.get("message") or "").strip(),
            src=src, tool="pyright", build="local",
            iter=latest, local=True, status=_line_status(history, path, latest, ln),
        ))
    return found


def _parse_ty_concise(stdout, staged, root, history, latest, src="ty run by pr_pull"):
    found = []
    rx = re.compile(r"^(?P<file>.+?):(?P<line>\d+)(?::(?P<col>\d+))?:\s*(?P<sev>error|warning|info|note)\[(?P<rule>[^\]]+)\]\s*(?P<msg>.+)$", re.I)
    for raw_line in stdout.splitlines():
        m = rx.match(raw_line.strip())
        if not m:
            continue
        path = _repo_path(m.group("file"), staged, root)
        if not path:
            continue
        ln = int(m.group("line"))
        sev = "warning" if m.group("sev").lower() == "error" else "note"
        found.append(finding(
            raw=path, path=path, line=ln, col=int(m.group("col")) if m.group("col") else None,
            sev=sev, rule=m.group("rule"), category="typing",
            msg=m.group("msg").strip(),
            src=src, tool="ty", build="local",
            iter=latest, local=True, status=_line_status(history, path, latest, ln),
        ))
    return found


def type_checker_findings(history, latest, tc_cfg=None, *, mypy_config_text=None, ran_tools=None):
    """Optional Python static type checking (mypy, pyright or ty) on changed files."""
    cfg = tc_cfg if tc_cfg is not None else default_local_config()["python"]["type_checker"]
    if not cfg.get("enabled", True) or cfg.get("tool") == "none":
        return []
    if not any(p.lower().endswith(PY_EXT) and text_at(history, p, latest) is not None for p in history):
        return []
    name, cmd = _select_type_checker(cfg.get("tool", "auto"))
    if not cmd:
        if cfg.get("tool", "auto") != "auto":
            print(f"  {cfg['tool']} not found on PATH, skipped", file=sys.stderr)
        return []

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        staged = _stage(history, latest, PY_EXT, root, tool_label=name)
        if not staged:
            return []
        if ran_tools is not None:
            ran_tools.add(name)
        src = _tool_src(name, name, cmd, cwd=root)
        if name == "mypy":
            args = [*cmd, "--output=json", "--ignore-missing-imports",
                    "--follow-imports=silent", "--no-error-summary",
                    "--show-error-codes", "--no-incremental"]
            if mypy_config_text:
                cfg_file = _write_base_cfg(root, "pyproject.toml", mypy_config_text)
                args += ["--config-file", str(cfg_file)]
            else:
                empty_cfg = _write_base_cfg(root, "mypy.ini", "[mypy]\n")
                args += ["--config-file", str(empty_cfg)]
            r = _run_tool([*args, *staged], "mypy", cwd=root)
            _warn_tool_exit2(r, "mypy")
            return _parse_mypy_json(r.stdout, staged, root, history, latest, src=src) if (r and r.returncode != 2) else []
        if name == "pyright":
            r = _run_tool([*cmd, "--outputjson", *staged], "pyright", cwd=root)
            return _parse_pyright_json(r.stdout, staged, root, history, latest, src=src) if r else []
        if name == "ty":
            r = _run_tool([*cmd, "check", "--output-format=concise", *staged], "ty", cwd=root)
            return _parse_ty_concise(r.stdout, staged, root, history, latest, src=src) if r else []
    return []


# ---- Markdown checks: built-in stdlib validator + optional external linters ----

_MD_HEADING_RE = re.compile(r"^(#{1,6})(?:[ \t]+|$)(.*)$")
_MD_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
_MD_INLINE_CODE_RE = re.compile(r"(`+)([^`]|(?<!`)\1(?!`))*?\1")
_MD_LIST_RE = re.compile(r"^ {0,3}(?:[-*+]|\d+[.)])[ \t]+")
_MD_HTML_COMMENT_RE = re.compile(r"<!--.*?-->")
_MD_CHANGELOG_NAMES = frozenset({"changelog.md", "changes.md", "history.md", "releases.md"})


def _parse_md_link_target(raw_target):
    s = raw_target.strip()
    if not s:
        return None
    if s.startswith("<"):
        end = s.find(">")
        if end > 1:
            s = s[1:end].strip()
    else:
        # Strip optional link title: path "title" or path 'title'
        s = re.split(r'\s+(?=["\'])', s, maxsplit=1)[0].strip()
    if not s or s.startswith("#"):
        return None
    low = s.lower()
    if low.startswith(("http://", "https://", "mailto:", "tel:", "data:", "javascript:", "ftp://")):
        return None
    s = s.split("#", 1)[0].split("?", 1)[0].strip()
    return s or None


def markdown_builtin_findings(history, latest, md_cfg=None, *, out=None, provider=None, head_commit=""):
    """Built-in stdlib Markdown validation for changed .md/.mdx files."""
    cfg = md_cfg if md_cfg is not None else default_local_config()["markdown"]
    if not cfg.get("enabled", True) or not cfg.get("builtin", True):
        return []
    rules = cfg.get("rules") or {}
    ignore_files = cfg.get("ignore_files") or []
    found = []

    live_paths = {p for p in history if text_at(history, p, latest) is not None}
    # Also consider binary files present at latest iteration as valid link targets (e.g. PNG screenshots!)
    for p, vs in history.items():
        data = None
        for i, d in vs:
            if i <= latest:
                data = d
        if data is not None:
            live_paths.add(p)

    remote_cache = {}
    remote_reads = [0]

    def target_exists(repo_target):
        if repo_target in live_paths:
            return True
        prefix = repo_target.rstrip("/") + "/"
        if any(p.startswith(prefix) for p in live_paths):
            return True
        if out is not None:
            files_root = Path(out) / "files"
            dest = safe_dest(files_root, repo_target)
            if dest is not None and dest.exists():
                return True
        if provider is not None and head_commit and remote_reads[0] < 40:
            if repo_target not in remote_cache:
                remote_reads[0] += 1
                try:
                    with provider.soft_auth():
                        remote_cache[repo_target] = provider.read_file(repo_target, head_commit) is not None
                except Exception:
                    remote_cache[repo_target] = False
            return remote_cache[repo_target]
        return False

    for path in sorted(history):
        if not path.lower().endswith(MD_EXT):
            continue
        if _matches_ignore(path, ignore_files):
            continue
        text = text_at(history, path, latest)
        if text is None:
            continue
        if len(text.encode("utf-8")) > MAX_LOCAL_FILE_BYTES:
            print(f"  markdown: skipped {path} (exceeds {MAX_LOCAL_FILE_BYTES // 1024} KB limit)",
                  file=sys.stderr)
            continue

        norm_text = text.replace("\r\n", "\n")
        raw_lines = norm_text.split("\n")
        has_final_nl = norm_text.endswith("\n") or norm_text == ""
        check_lines = raw_lines[:-1] if (raw_lines and raw_lines[-1] == "") else raw_lines
        old_text = text_at(history, path, 0)
        added = None if old_text is None else added_lines(old_text, text)

        def emit(rule, line, sev, category, msg, suggestion=""):
            if not rules.get(rule, True):
                return
            status = "new" if (added is None or line in added) else "unchanged"
            f = finding(
                raw=path, path=path, line=line, sev=sev, rule=rule, msg=msg,
                category=category, src="markdown check run by pr_pull",
                tool="markdown", build="local", iter=latest, local=True, status=status,
            )
            if suggestion:
                f["suggestion"] = suggestion
            found.append(f)

        idx = 0
        n = len(check_lines)

        # MD-FRONTMATTER: YAML frontmatter starting on line 1
        if n > 0 and check_lines[0].strip() == "---":
            closed = False
            for j in range(1, n):
                if check_lines[j].strip() in ("---", "..."):
                    closed = True
                    idx = j + 1
                    break
            if not closed:
                emit("MD-FRONTMATTER", 1, "warning", "bug",
                     "YAML frontmatter opened at line 1 is not closed with '---'.",
                     "Add a closing `---` delimiter after the frontmatter fields.")
                idx = n  # do not misinterpret unclosed frontmatter as headings/fences

        in_fence = None  # (char, length, open_line)
        in_html_comment = False
        in_list = False
        h1_count = 0
        prev_h_level = 0
        is_changelog = posixpath.basename(path).lower() in _MD_CHANGELOG_NAMES
        file_dir = posixpath.dirname(path) or "/"
        snap_root = Path("/_pr_pull_snap_root")

        for i in range(idx, n):
            ln = i + 1
            raw_line = check_lines[i]

            # MD-WS: trailing whitespace (excluding exact 2-space Markdown hard line break)
            if in_fence is None and raw_line:
                stripped_ws = raw_line.rstrip(" \t")
                trail = raw_line[len(stripped_ws):]
                if trail and not (trail == "  " and stripped_ws):
                    emit("MD-WS", ln, "note", "style",
                         "Trailing whitespace on line.",
                         "Remove trailing spaces or tabs.")

            fm = _MD_FENCE_RE.match(raw_line)
            if fm:
                fence_seq, info = fm.group(1), fm.group(2).strip()
                fchar, flen = fence_seq[0], len(fence_seq)
                if in_fence is None:
                    in_fence = (fchar, flen, ln)
                    in_list = False
                    if not info:
                        emit("MD-FENCE", ln, "note", "style",
                             "Fenced code block is missing a language identifier.",
                             "Add a language tag after the opening fence (for example ```python or ```text).")
                elif fchar == in_fence[0] and flen >= in_fence[1] and not info:
                    in_fence = None
                continue

            if in_fence is not None:
                continue

            # Track HTML comments (single-line and multi-line) before heading/link checks.
            visible_line = raw_line
            if in_html_comment:
                end_pos = visible_line.find("-->")
                if end_pos < 0:
                    continue
                visible_line = visible_line[end_pos + 3:]
                in_html_comment = False
            visible_line = _MD_HTML_COMMENT_RE.sub("", visible_line)
            start_pos = visible_line.find("<!--")
            if start_pos >= 0:
                visible_line = visible_line[:start_pos]
                in_html_comment = True

            # Skip indented code blocks (4+ spaces or leading tab outside a list).
            is_indented_code = (raw_line.startswith(("    ", "\t")) and not in_list)
            if raw_line.strip() == "":
                in_list = False
            elif _MD_LIST_RE.match(raw_line):
                in_list = True
            elif not raw_line.startswith((" ", "\t")):
                in_list = False
            if is_indented_code:
                continue

            # Headings: MD-H1 and MD-HLEVEL
            hm = _MD_HEADING_RE.match(visible_line)
            if hm:
                level = len(hm.group(1))
                if level == 1:
                    h1_count += 1
                    if h1_count > 1 and not is_changelog:
                        emit("MD-H1", ln, "note", "style",
                             "Multiple top-level (#) headings in one file.",
                             "Use `##` for sub-sections so the document has a single top-level `#` heading.")
                if prev_h_level and level > prev_h_level + 1:
                    emit("MD-HLEVEL", ln, "note", "style",
                         f"Skipped heading level (H{prev_h_level} to H{level}).",
                         f"Use H{prev_h_level + 1} (`{'#' * (prev_h_level + 1)}`) instead of jumping to H{level}.")
                prev_h_level = level

            # MD-LINK: relative file and image links (ignoring inline code spans & HTML comments)
            scrubbed = _MD_INLINE_CODE_RE.sub(lambda m: " " * len(m.group(0)), visible_line)
            for lm in _MD_LINK_RE.finditer(scrubbed):
                target = _parse_md_link_target(lm.group(1))
                if not target:
                    continue
                if target.startswith("/"):
                    joined = target
                else:
                    joined = posixpath.join(file_dir, target)
                # Reject .. traversal outside the repository root using safe_dest()
                if safe_dest(snap_root, joined) is None:
                    emit("MD-LINK", ln, "warning", "docs",
                         f"Relative link '{target}' escapes the repository root.",
                         f"Fix the relative path `{target}` so it stays within the repository.")
                    continue
                # Directory links (ending in '/') cannot be checked with read_file(); accept after safe_dest.
                if target.endswith("/"):
                    continue
                norm_target = posixpath.normpath(joined)
                if not norm_target.startswith("/"):
                    norm_target = "/" + norm_target
                if not target_exists(norm_target):
                    emit("MD-LINK", ln, "warning", "docs",
                         f"Broken relative link '{target}' (not found at {norm_target}).",
                         f"Check the path `{target}` or add the missing target file.")

        if in_fence is not None:
            emit("MD-UNCLOSED", in_fence[2], "warning", "bug",
                 f"Fenced code block opened at line {in_fence[2]} is not closed before end of file.",
                 "Add a closing code fence before the end of the file.")

        if check_lines and not has_final_nl:
            emit("MD-WS", len(check_lines), "note", "style",
                 "File is missing a trailing newline.",
                 "Add a final newline at the end of the file.")

    return found


def _select_md_external(choice):
    if choice == "none":
        return None, None
    order = ("pymarkdownlnt", "markdownlint-cli2") if choice == "auto" else (choice,)
    for name in order:
        exe = "pymarkdown" if name == "pymarkdownlnt" else name
        cmd = _find_tool(exe)
        if not cmd and name == "pymarkdownlnt":
            cmd = _find_tool("pymarkdownlnt")
        if cmd:
            return name, cmd
    return None, None


def markdown_external_findings(history, latest, md_cfg=None, *, repo_config=None, ran_tools=None):
    """Optional external Markdown linters (pymarkdownlnt or markdownlint-cli2)."""
    cfg = md_cfg if md_cfg is not None else default_local_config()["markdown"]
    if not cfg.get("enabled", True) or cfg.get("external") == "none":
        return []
    if not any(p.lower().endswith(MD_EXT) and text_at(history, p, latest) is not None for p in history):
        return []
    name, cmd = _select_md_external(cfg.get("external", "auto"))
    if not cmd:
        if cfg.get("external", "auto") != "auto":
            print(f"  {cfg['external']} not found on PATH, skipped", file=sys.stderr)
        return []

    found = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        staged = _stage(history, latest, MD_EXT, root,
                        ignore_files=cfg.get("ignore_files"), tool_label=name)
        if not staged:
            return []
        cfg_file = None
        if repo_config and repo_config[0] and repo_config[1]:
            cfg_file = _write_base_cfg(root, repo_config[0], repo_config[1])

        if name == "pymarkdownlnt":
            args = [*cmd]
            if cfg_file:
                args += ["--config", str(cfg_file)]
            args += ["scan", *staged]
        else:
            args = [*cmd]
            if cfg_file:
                args += ["--config", str(cfg_file)]
            args += [*staged]

        r = _run_tool(args, name, cwd=root)
        if r is None:
            return []
        if ran_tools is not None:
            ran_tools.add(name)
        ext_src = _tool_src(name, name, cmd, cwd=root)
        rx = re.compile(r"^(?P<file>.+?):(?P<line>\d+)(?::(?P<col>\d+))?:?\s*(?P<rule>MD\d+(?:/[\w-]+)?):?\s*(?P<msg>.+)$")
        for raw_line in (r.stdout + "\n" + r.stderr).splitlines():
            m = rx.match(raw_line.strip())
            if not m:
                continue
            path = _repo_path(m.group("file"), staged, root)
            if not path:
                continue
            ln = int(m.group("line"))
            found.append(finding(
                raw=path, path=path, line=ln, col=int(m.group("col")) if m.group("col") else None,
                sev="note", rule=m.group("rule"), category="docs",
                msg=m.group("msg").strip(),
                src=ext_src, tool="markdownlint", build="local",
                iter=latest, local=True, status=_line_status(history, path, latest, ln),
            ))
    return found


def _safe_run(label, fn):
    try:
        return fn()
    except Exception as e:
        print(f"  {label} skipped: {e!r}", file=sys.stderr)
        return []


def _repo_path(reported, staged, root):
    """Map a path printed by a tool back to the repo path, however the tool spelled it."""
    p = Path(reported)
    for cand in (p.as_posix(), (root / p).as_posix(), p.resolve().as_posix() if p.is_absolute() else ""):
        if cand in staged:
            return staged[cand]
    return None


FLAW_SEV = {5: "error", 4: "error", 3: "warning"}


def flawfinder_findings(history, latest, *, ran_tools=None):
    """Risky C calls, from flawfinder (GPL, pip install flawfinder) if it is available."""
    cmd = _find_tool("flawfinder")
    if not cmd:
        print("  flawfinder not found (pip install flawfinder), skipped", file=sys.stderr)
        return []
    found = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        staged = _stage(history, latest, C_EXT, root)
        if not staged:
            return []
        try:
            r = subprocess.run([*cmd, "--csv", "--minlevel=2", "--quiet", *staged], capture_output=True,
                               text=True, timeout=600, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            print(f"  flawfinder failed: {e}", file=sys.stderr)
            return []
        if ran_tools is not None:
            ran_tools.add("flawfinder")
        import csv
        import io
        flaw_src = _tool_src("flawfinder", "flawfinder", cmd, cwd=root)
        for row in csv.DictReader(io.StringIO(r.stdout)):
            path = _repo_path(row.get("File", ""), staged, root)
            try:
                line, level = int(row["Line"]), int(row["Level"])
            except (KeyError, ValueError):
                continue
            if not path:
                continue
            added = added_lines(text_at(history, path, 0), text_at(history, path, latest))
            hint = (row.get("Suggestion") or "").strip()
            found.append(finding(raw=path, path=path, line=line, sev=FLAW_SEV.get(level, "note"),
                                 rule=(row.get("RuleId") or "") + (" " + row["CWEs"].split(",")[0] if row.get("CWEs") else ""),
                                 msg=(row.get("Warning") or row.get("Name", "")).strip() + (" " + hint if hint else ""),
                                 src=flaw_src, tool="flawfinder", build="local",
                                 iter=latest, local=True, status="new" if line in added else "unchanged"))
    return found


def lizard_findings(history, latest, ccn=15, nloc=150, params=8, *, ran_tools=None):
    """Functions that are too complex, long or wide, from lizard (MIT, pip install lizard)."""
    cmd = _find_tool("lizard")
    if not cmd:
        print("  lizard not found (pip install lizard), skipped", file=sys.stderr)
        return []
    found = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        staged = _stage(history, latest, C_EXT + (".py",), root)
        if not staged:
            return []
        try:
            r = subprocess.run([*cmd, "--csv", *staged], capture_output=True, text=True, timeout=600, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            print(f"  lizard failed: {e}", file=sys.stderr)
            return []
        if ran_tools is not None:
            ran_tools.add("lizard")
        import csv
        import io
        liz_src = _tool_src("lizard", "lizard", cmd, cwd=root)
        for row in csv.reader(io.StringIO(r.stdout)):
            if len(row) < 11:
                continue
            try:
                n, c, p, start, end = int(row[0]), int(row[1]), int(row[3]), int(row[9]), int(row[10])
            except ValueError:
                continue
            path = _repo_path(row[6], staged, root)
            if not path:
                continue
            problems = []
            if c >= ccn:
                problems.append(("lizard-ccn", "error" if c >= 2 * ccn else "warning", f"complexity {c} (limit {ccn})"))
            if n >= nloc:
                problems.append(("lizard-nloc", "warning", f"{n} lines of code (limit {nloc})"))
            if p >= params:
                problems.append(("lizard-params", "note", f"{p} parameters (limit {params})"))
            if not problems:
                continue
            added = added_lines(text_at(history, path, 0), text_at(history, path, latest))
            new = any(start <= x <= end for x in added)
            for rule, sev, why in problems:
                found.append(finding(raw=path, path=path, line=start, sev=sev, rule=rule, msg=f"{row[7]}(): {why}",
                                     src=liz_src, tool="lizard", build="local",
                                     iter=latest, local=True, status="new" if new else "unchanged"))
    return found


def git_history(provider, paths, branch, days=90, cap=40):
    """Commits and distinct authors per file on the target branch over the last `days`."""
    return as_provider(provider).file_history(paths, branch, days=days, cap=cap)


def stats(provider, pr, history, iterations):
    latest = iterations[-1]["id"]
    return {"churn": churn(history, iterations), "complexity": complexity(history, latest),
            "git": git_history(provider, history, pr["target"])}


def own_findings(history, iterations, *, local_cfg=None, provider=None,
                 base_commit="", head_commit="", out=None, ran_tools=None):
    latest = iterations[-1]["id"]
    cfg = local_cfg if local_cfg is not None else default_local_config()
    py_cfg = cfg.get("python") or {}
    md_cfg = cfg.get("markdown") or {}
    ruff_cfg = py_cfg.get("ruff") or {}
    tc_cfg = py_cfg.get("type_checker") or {}

    ruff_repo_cfg = (
        _base_ruff_config(provider, base_commit)
        if (ruff_cfg.get("enabled", True) and ruff_cfg.get("use_repo_config", True)
            and any(p.lower().endswith(PY_EXT) for p in history))
        else (None, None)
    )
    mypy_repo_cfg = (
        _base_mypy_config(provider, base_commit)
        if (tc_cfg.get("enabled", True) and tc_cfg.get("tool") in ("auto", "mypy")
            and any(p.lower().endswith(PY_EXT) for p in history))
        else None
    )
    md_repo_cfg = (
        _base_markdownlint_config(provider, base_commit)
        if (md_cfg.get("enabled", True) and md_cfg.get("external") != "none"
            and md_cfg.get("use_repo_config", True)
            and any(p.lower().endswith(MD_EXT) for p in history))
        else (None, None)
    )

    out_findings = []
    for label, fn in (
        ("local checks", lambda: local_findings(history, iterations)),
        ("markdown checks", lambda: markdown_builtin_findings(
            history, latest, md_cfg, out=out, provider=provider, head_commit=head_commit)),
        ("ruff", lambda: ruff_findings(history, latest, ruff_cfg, repo_config=ruff_repo_cfg, ran_tools=ran_tools)),
        ("type checker", lambda: type_checker_findings(
            history, latest, tc_cfg, mypy_config_text=mypy_repo_cfg, ran_tools=ran_tools)),
        ("markdownlint", lambda: markdown_external_findings(
            history, latest, md_cfg, repo_config=md_repo_cfg, ran_tools=ran_tools)),
        ("cppcheck", lambda: cppcheck_findings(history, latest, ran_tools=ran_tools)),
        ("flawfinder", lambda: flawfinder_findings(history, latest, ran_tools=ran_tools)),
        ("lizard", lambda: lizard_findings(history, latest, ran_tools=ran_tools)),
    ):
        out_findings.extend(_safe_run(label, fn))
    return out_findings


def with_local(analysis, local):
    """Pipeline findings plus this tool's own, deduplicating against CI on (path, line, rule)."""
    if not local:
        return analysis
    base = analysis or {"builds": [], "findings": []}
    ci_keys = {
        (f.get("path"), f.get("line"), (f.get("rule") or "").lower())
        for f in base["findings"]
        if f.get("rule")
    }
    extra = [
        f for f in local
        if not (f.get("rule") and (f.get("path"), f.get("line"), f["rule"].lower()) in ci_keys)
    ]
    return {**base, "findings": base["findings"] + extra}
