"""Guards against shipping a token, a server name or a saved repo inside the tool itself."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = [p for p in ROOT.rglob("*")
           if p.is_file() and p.suffix in {".py", ".ps1", ".js", ".css", ".html", ".md", ".json", ".txt", ".cfg"}
           and ".git" not in p.parts and "__pycache__" not in p.parts]

# Hosts that may appear: the placeholder names used in docs and tests, plus localhost.
ALLOWED_HOSTS = ("127.0.0.1", "localhost", "example.test", "ado.example.test", "github.com",
                 "gitlab.com", "docs.microsoft.com", "www.w3.org", "<server>")


class NoSecretsOrServers(unittest.TestCase):
    def test_there_is_something_to_scan(self):
        self.assertGreater(len(SOURCES), 20)

    def test_no_pat_shaped_strings(self):
        # Azure DevOps PATs (52 chars [a-z2-7]), GitHub tokens (ghp_/gho_/ghu_/ghs_/ghr_/github_pat_),
        # and GitLab tokens (glpat-/gloas-/gldt-/glrt-/glcbt-).
        patterns = [
            ("ado-pat", re.compile(r"(?<![A-Za-z0-9])[a-z2-7]{52}(?![A-Za-z0-9])")),
            ("github-classic", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b")),
            ("github-fine-grained", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
            ("gitlab-token", re.compile(r"\bgl(?:pat|oas|dt|rt|cbt|ft|im|so)-[A-Za-z0-9_-]{20,}\b")),
        ]
        hits = []
        for p in SOURCES:
            text = p.read_text("utf-8", "replace")
            for kind, pat in patterns:
                if pat.search(text):
                    hits.append((p.relative_to(ROOT).as_posix(), kind))
        self.assertEqual(hits, [])

    def test_no_real_server_names(self):
        url = re.compile(r"https?://([A-Za-z0-9._<>-]+)")
        bad = []
        for p in SOURCES:
            for host in url.findall(p.read_text("utf-8", "replace")):
                if not host.endswith(ALLOWED_HOSTS):
                    bad.append((str(p.relative_to(ROOT)), host))
        self.assertEqual(bad, [])

    def test_no_company_specific_names(self):
        words = re.compile(r"metertechnology|NI_Prepayment|Gas%20EMEA|landis", re.I)
        hits = [str(p.relative_to(ROOT)) for p in SOURCES
                if p.name != "test_no_secrets.py" and words.search(p.read_text("utf-8", "replace"))]
        self.assertEqual(hits, [])

    def test_no_saved_settings_or_outputs_in_the_tree(self):
        names = {"tokens.json", "repos.json"}
        found = [str(p.relative_to(ROOT)) for p in ROOT.rglob("*") if p.name in names]
        found += [str(p.relative_to(ROOT)) for p in ROOT.glob("pr-*") if p.is_dir()]
        self.assertEqual(found, [])

    def test_gitignore_keeps_outputs_and_drafts_out(self):
        text = (ROOT / ".gitignore").read_text() if (ROOT / ".gitignore").exists() else ""
        for line in ("pr-*/", "drafts-*.json", "__pycache__/"):
            self.assertIn(line, text)

    def test_tokens_are_never_written_by_the_code_outside_the_settings_folder(self):
        # save_pat is the only writer, and it targets config_path().
        writers = [p.relative_to(ROOT).as_posix() for p in SOURCES
                   if p.suffix == ".py" and "tests" not in p.parts
                   and re.search(r"tokens\.json", p.read_text("utf-8"))]
        self.assertEqual(writers, ["pr_pull/config.py"])


if __name__ == "__main__":
    unittest.main()
