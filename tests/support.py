"""Shared helpers: an isolated settings folder and an Api pointed at the fake server."""
import contextlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from pr_pull.analysis import DEFAULT_ARTIFACT_RE
from pr_pull.api import Api, parse_target
from pr_pull.viewer import VIEWER_DIR

from .mock_ado import MockAdo, TOKEN


@contextlib.contextmanager
def isolated_settings():
    """Point the settings folder at a temporary directory so tests never touch real ones."""
    with tempfile.TemporaryDirectory() as tmp:
        old = {k: os.environ.get(k) for k in ("APPDATA", "ADO_PAT", "ADO_PAT_WRITE", "GITHUB_TOKEN", "GITLAB_TOKEN")}
        os.environ["APPDATA"] = tmp
        for k in ("ADO_PAT", "ADO_PAT_WRITE", "GITHUB_TOKEN", "GITLAB_TOKEN"):
            os.environ.pop(k, None)
        try:
            yield Path(tmp)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def make_api(mock, source="environment", token=TOKEN):
    collection, project, repo, pr_id = parse_target(mock.pr_url)
    host = f"127.0.0.1:{mock.port}"
    return Api(collection, project, repo, token, "5.0", host, source), pr_id


def analysis_opts():
    return {"step": None, "artifact": re.compile(DEFAULT_ARTIFACT_RE), "cache": {}}


def run_viewer(data, expr, setup=""):
    """Evaluate a JavaScript expression in Node with the viewer loaded and a stand-in for the page.

    page() is the Analysis page, diffPage(i) the diff of file i and over() the text of the overview."""
    js = "".join(p.read_text("utf-8") for p in sorted(VIEWER_DIR.glob("[0-9]*.js"))
                 if p.name not in ("11_render.js", "12_layout.js"))  # these start the page
    harness = """
const makeNode = tag => ({tag, attrs: {}, kids: [], className: '', style: {},
  setAttribute(k, v) { this.attrs[k] = v; }, append(...xs) { this.kids.push(...xs); },
  replaceChildren(...xs) { this.kids = xs; },
  text() { return this.kids.map(k => k && k.text ? k.text() : String(k ?? '')).join(''); },
  all(t) { return this.kids.flatMap(k => k && k.all ? [...(k.tag === t ? [k] : []), ...k.all(t)] : []); }});
global.document = {getElementById: () => ({textContent: JSON.stringify(DATA)}), createElement: makeNode,
  querySelector: () => null};
global.localStorage = {getItem: () => null, setItem() {}};
""" + js + """
prepAnalysis();
const page = () => { const m = makeNode('section'); analysisView(m); return m; };
const diffPage = (i = 0) => { const f = D.files[i]; return diffView(f, contentAt(f, 0), contentAt(f, latestId())); };
const over = () => { const m = makeNode('section'); overview(m); return m.text(); };
""" + setup + "\nconsole.log(JSON.stringify(" + expr + "));"
    r = subprocess.run(["node", "-"], input="const DATA = " + json.dumps(data) + ";\n" + harness,
                       capture_output=True, text=True)
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


__all__ = ["MockAdo", "isolated_settings", "make_api", "analysis_opts", "run_viewer"]
