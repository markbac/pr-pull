import contextlib
import io
import json
import os
import stat
import unittest

from pr_pull import config

from .support import isolated_settings


class Settings(unittest.TestCase):
    def test_no_repo_is_built_in(self):
        with isolated_settings():
            self.assertIsNone(config.repo_url_for())
            self.assertEqual(config.load_repos(), {"default": None, "repos": {}})

    def test_add_repo_trims_a_pr_url_and_becomes_default(self):
        with isolated_settings():
            config.add_repo("r", "https://ado.example.test/tfs/C/P/_git/R/pullrequest/9")
            self.assertEqual(config.repo_url_for(), "https://ado.example.test/tfs/C/P/_git/R")
            self.assertEqual(config.repo_url_for("r"), "https://ado.example.test/tfs/C/P/_git/R")

    def test_unknown_repo_name_is_an_error(self):
        with isolated_settings():
            with self.assertRaises(SystemExit):
                config.repo_url_for("nope")

    def test_not_a_repo_url(self):
        with isolated_settings():
            with self.assertRaises(SystemExit):
                config.add_repo("x", "https://example.test/just/a/page")

    def test_pat_round_trip_lives_only_in_the_settings_folder(self):
        with isolated_settings() as tmp:
            config.save_pat("host.example.test", "secret-value")
            self.assertEqual(config.load_pat("host.example.test"), "secret-value")
            path = config.config_path()
            self.assertTrue(str(path).startswith(str(tmp)))
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_environment_variable_wins_and_nothing_is_saved(self):
        with isolated_settings():
            os.environ["ADO_PAT"] = "from-env"
            pat, source = config.obtain_pat("h", "ADO_PAT", "label")
            self.assertEqual((pat, source), ("from-env", "environment"))
            self.assertFalse(config.config_path().exists())

    def test_existing_ado_pr_pull_settings_are_copied_once(self):
        with isolated_settings() as tmp:
            old_dir = tmp / "ado_pr_pull"
            old_dir.mkdir()
            (old_dir / "tokens.json").write_text(json.dumps({"ado.example.test": "saved-pat"}))
            (old_dir / "repos.json").write_text(json.dumps({
                "default": "r",
                "repos": {"r": "https://ado.example.test/tfs/C/P/_git/R"},
            }))

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(config.load_pat("ado.example.test"), "saved-pat")
                self.assertEqual(config.repo_url_for(), "https://ado.example.test/tfs/C/P/_git/R")

            new_dir = tmp / "pr_pull"
            self.assertTrue((new_dir / "tokens.json").is_file())
            self.assertTrue((new_dir / "repos.json").is_file())
            self.assertEqual(buf.getvalue().count("Copied existing settings"), 1)
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE((new_dir / "tokens.json").stat().st_mode), 0o600)

    def test_new_settings_folder_takes_precedence_over_old(self):
        with isolated_settings() as tmp:
            old_dir = tmp / "ado_pr_pull"
            old_dir.mkdir()
            (old_dir / "tokens.json").write_text(json.dumps({"h": "old-pat"}))
            new_dir = tmp / "pr_pull"
            new_dir.mkdir()
            (new_dir / "tokens.json").write_text(json.dumps({"h": "new-pat"}))

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(config.load_pat("h"), "new-pat")
            self.assertEqual(buf.getvalue(), "")

    def test_empty_old_settings_folder_is_not_copied(self):
        with isolated_settings() as tmp:
            (tmp / "ado_pr_pull").mkdir()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertIsNone(config.load_pat("h"))
            self.assertFalse((tmp / "pr_pull").exists())
            self.assertEqual(buf.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
