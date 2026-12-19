"""Shared helpers: an isolated settings folder and an Api pointed at the fake server."""
import contextlib
import os
import re
import tempfile
from pathlib import Path

from pr_pull.analysis import DEFAULT_ARTIFACT_RE
from pr_pull.api import Api, parse_target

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


__all__ = ["MockAdo", "isolated_settings", "make_api", "analysis_opts"]
