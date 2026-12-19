"""Tests for provider URL detection, --add-repo across providers, and token resolution order."""
import os
import subprocess
import unittest
from unittest import mock as um

from pr_pull import config
from pr_pull.providers import AdoProvider, GitHubProvider, GitLabProvider, provider_class_for
from pr_pull.providers import github as GH
from pr_pull.providers import gitlab as GL

from .support import isolated_settings


class UrlDetectionAndAddRepo(unittest.TestCase):
    def test_provider_chosen_from_url_host(self):
        self.assertIs(provider_class_for("https://github.com/acme/widget/pull/1"), GitHubProvider)
        self.assertIs(provider_class_for("https://gitlab.com/acme/widget/-/merge_requests/1"), GitLabProvider)
        self.assertIs(provider_class_for("https://ado.example.test/tfs/C/P/_git/R/pullrequest/1"), AdoProvider)

    def test_add_repo_accepts_all_three_providers(self):
        with isolated_settings():
            config.add_repo("gh", "https://github.com/acme/widget/pull/12")
            config.add_repo("gl", "https://gitlab.com/acme/sub/widget/-/merge_requests/7")
            config.add_repo("ado", "https://ado.example.test/tfs/C/P/_git/R/pullrequest/9")
            self.assertEqual(config.repo_url_for("gh"), "https://github.com/acme/widget")
            self.assertEqual(config.repo_url_for("gl"), "https://gitlab.com/acme/sub/widget")
            self.assertEqual(config.repo_url_for("ado"), "https://ado.example.test/tfs/C/P/_git/R")
            self.assertIs(provider_class_for("5", config.repo_url_for("gh")), GitHubProvider)
            self.assertIs(provider_class_for("5", config.repo_url_for("gl")), GitLabProvider)
            self.assertIs(provider_class_for("5", config.repo_url_for("ado")), AdoProvider)


class GitHubTokenOrder(unittest.TestCase):
    def test_env_beats_gh_cli_beats_saved_and_cli_never_saves(self):
        with isolated_settings():
            config.save_pat("github.com", "saved-tok")

            # 1. GITHUB_TOKEN wins over gh CLI and saved token.
            os.environ["GITHUB_TOKEN"] = "env-tok"
            with um.patch.object(GH, "_gh_token", return_value="cli-tok"):
                self.assertEqual(GH._obtain_github_token("github.com"), ("env-tok", "environment"))
            os.environ.pop("GITHUB_TOKEN")

            # 2. gh CLI wins over saved token and does not overwrite or save anything.
            with um.patch.object(GH, "_gh_token", return_value="cli-tok"):
                self.assertEqual(GH._obtain_github_token("github.com"), ("cli-tok", "cli"))
            self.assertEqual(config.load_pat("github.com"), "saved-tok")

            # 3. Saved token used when neither env var nor gh CLI provides one.
            with um.patch.object(GH, "_gh_token", return_value=None):
                self.assertEqual(GH._obtain_github_token("github.com"), ("saved-tok", "saved"))

    def test_gh_cli_supplying_token_creates_no_tokens_file(self):
        with isolated_settings():
            fake = subprocess.CompletedProcess(["gh"], 0, stdout="cli-gh-token\n", stderr="")
            with um.patch.object(GH.shutil, "which", return_value="/usr/bin/gh"), \
                    um.patch.object(GH.subprocess, "run", return_value=fake):
                self.assertEqual(GH._obtain_github_token("github.com"), ("cli-gh-token", "cli"))
            self.assertFalse(config.config_path().exists())


class GitLabTokenOrderFull(unittest.TestCase):
    def test_env_beats_glab_cli_beats_saved_and_cli_never_saves(self):
        with isolated_settings():
            config.save_pat("gitlab.com", "saved-gl")

            # 1. GITLAB_TOKEN wins over glab CLI and saved token.
            os.environ["GITLAB_TOKEN"] = "env-gl"
            with um.patch.object(GL, "_glab_token", return_value="cli-gl"):
                self.assertEqual(GL._obtain_gitlab_token("gitlab.com"), ("env-gl", "environment"))
            os.environ.pop("GITLAB_TOKEN")

            # 2. glab CLI wins over saved token and never saves.
            with um.patch.object(GL, "_glab_token", return_value="cli-gl"):
                self.assertEqual(GL._obtain_gitlab_token("gitlab.com"), ("cli-gl", "cli"))
            self.assertEqual(config.load_pat("gitlab.com"), "saved-gl")

            # 3. Saved token used when neither env var nor glab provides one.
            with um.patch.object(GL, "_glab_token", return_value=None):
                self.assertEqual(GL._obtain_gitlab_token("gitlab.com"), ("saved-gl", "saved"))

    def test_glab_config_get_and_auth_status_fallback(self):
        with isolated_settings():
            # glab config get token succeeds
            ok_cfg = subprocess.CompletedProcess(["glab"], 0, stdout="tok-from-config\n", stderr="")
            with um.patch.object(GL.shutil, "which", return_value="/usr/bin/glab"), \
                    um.patch.object(GL.subprocess, "run", return_value=ok_cfg):
                self.assertEqual(GL._obtain_gitlab_token("gitlab.com"), ("tok-from-config", "cli"))
            self.assertFalse(config.config_path().exists())

            # glab config get fails -> falls back to glab auth status -t
            fail_cfg = subprocess.CompletedProcess(["glab"], 1, stdout="", stderr="err")
            ok_status = subprocess.CompletedProcess(
                ["glab"], 0, stdout="", stderr="  ✓ Logged in to gitlab.com\n  ✓ Token: tok-from-status\n")
            with um.patch.object(GL.shutil, "which", return_value="/usr/bin/glab"), \
                    um.patch.object(GL.subprocess, "run", side_effect=[fail_cfg, ok_status]):
                self.assertEqual(GL._obtain_gitlab_token("gitlab.com"), ("tok-from-status", "cli"))
            self.assertFalse(config.config_path().exists())


if __name__ == "__main__":
    unittest.main()
