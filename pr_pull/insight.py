"""Checks run by this tool itself, plus churn, git history and complexity figures.

Everything here is original code using only the standard library. cppcheck, flawfinder (GPL) and lizard (MIT) are only
ever run as a separate program if it is installed, never bundled."""
import ast
import json
import difflib
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .progress import track
from .analysis import finding, parse_cppcheck_xml

MAX_LINES = 20000
C_EXT = (".c", ".h", ".cc", ".cpp", ".hpp")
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


def cppcheck_findings(history, latest):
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
        for f in parse_cppcheck_xml(r.stderr, "cppcheck run by pr_pull"):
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


def _stage(history, latest, exts, root):
    """Write the latest version of matching files under root. Returns {written path: repo path}."""
    staged = {}
    for path in history:
        text = text_at(history, path, latest)
        if text is None or not path.lower().endswith(exts):
            continue
        dest = root / path.lstrip("/")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(text.encode("utf-8"))
        staged[dest.as_posix()] = path
    return staged


def _repo_path(reported, staged, root):
    """Map a path printed by a tool back to the repo path, however the tool spelled it."""
    p = Path(reported)
    for cand in (p.as_posix(), (root / p).as_posix(), p.resolve().as_posix() if p.is_absolute() else ""):
        if cand in staged:
            return staged[cand]
    return None


FLAW_SEV = {5: "error", 4: "error", 3: "warning"}


def flawfinder_findings(history, latest):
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
        import csv
        import io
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
                                 src="flawfinder run by pr_pull", tool="flawfinder", build="local",
                                 iter=latest, local=True, status="new" if line in added else "unchanged"))
    return found


def lizard_findings(history, latest, ccn=15, nloc=150, params=8):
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
        import csv
        import io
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
                                     src="lizard run by pr_pull", tool="lizard", build="local",
                                     iter=latest, local=True, status="new" if new else "unchanged"))
    return found


def git_history(api, paths, branch, days=90, cap=40):
    """Commits and distinct authors per file on the target branch over the last `days`."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT00:00:00Z")
    out = {}
    for path in track(sorted(paths)[:cap], "File history"):
        try:
            body = api.raw("commits", missing_ok=True, **{
                "searchCriteria.itemPath": path, "searchCriteria.itemVersion.version": branch,
                "searchCriteria.itemVersion.versionType": "branch",
                "searchCriteria.fromDate": since, "searchCriteria.$top": 200})
        except SystemExit as e:
            print(f"\n  git history unavailable ({e}), skipped", file=sys.stderr)
            return None
        try:
            commits = json.loads(body).get("value", []) if body else []  # 404: new file, no history
        except ValueError:
            commits = []
        out[path] = {"commits": len(commits),
                     "authors": len({(c.get("author") or {}).get("name") for c in commits}),
                     "last": ((commits[0].get("author") or {}).get("date", "")[:10]) if commits else "",
                     "log": [{"id": c["commitId"], "a": (c.get("author") or {}).get("name", ""),
                              "d": (c.get("author") or {}).get("date", "")[:10],
                              "m": (c.get("comment") or "").split("\n")[0][:160]}
                             for c in commits[:30] if c.get("commitId")]}
    web = api.root[:-len("/_apis")] + "/_git/" + api.base.rsplit("/", 1)[1]
    return {"days": days, "branch": branch, "web": web, "files": out}


def stats(api, pr, history, iterations):
    from .report import short_ref
    latest = iterations[-1]["id"]
    return {"churn": churn(history, iterations), "complexity": complexity(history, latest),
            "git": git_history(api, history, short_ref(pr["targetRefName"]))}


def own_findings(history, iterations):
    latest = iterations[-1]["id"]
    return (local_findings(history, iterations) + cppcheck_findings(history, latest)
            + flawfinder_findings(history, latest) + lizard_findings(history, latest))


def with_local(analysis, local):
    """Pipeline findings plus this tool's own, as a new dict (None if there are neither)."""
    if not local:
        return analysis
    base = analysis or {"builds": [], "findings": []}
    return {**base, "findings": base["findings"] + local}
