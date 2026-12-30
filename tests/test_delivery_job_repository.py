"""A queued job keeps each step on the origin settings it was given."""

import os
import shutil
import subprocess
import unittest
from unittest.mock import patch

from test_delivery_job_destination import JobDestinationFixture
from agentkit import config, job, local_clone, record, run, staffing


class JobRepository(JobDestinationFixture):
    def assert_secret_absent(self, secret, exc=None):
        texts = [(self.directory / "job.json").read_text(), (self.directory / "log.txt").read_text(),
                 str(exc or "")]
        for step in job.read_job(self.directory)["tasks"]:
            texts.extend((step.get("findings") or "", step.get("verdict_line") or ""))
        for text in texts:
            self.assertNotIn(secret, text)

    def assert_blocked(self, secret=None):
        runs_before = record.run_dirs()
        with patch.object(run, "fetch_branches", side_effect=AssertionError("fetched")), \
                patch.object(staffing, "collect_usage", side_effect=AssertionError("picked models")):
            with self.assertRaises(job.RefusedTask) as raised:
                self.start()
            self.assertEqual(job.run_job_loop(self.cfg, self.directory, self.saved), 1)
        step, = job.read_job(self.directory)["tasks"]
        self.assertEqual(step["state"], "blocked")
        self.assertEqual(record.run_dirs(), runs_before)
        if secret is not None:
            self.assert_secret_absent(secret, raised.exception)

    def start_and_clear(self):
        run_dir, state = self.start()
        shutil.rmtree(run_dir)
        return state

    def clone_with_rules(self, name):
        repo = self.root / name
        self.git(self.root, "clone", "-q", self.repo, repo)
        self.git(repo, "update-ref", config.RULES_REF, "HEAD")
        return repo

    def test_no_origin_stays_usable_and_adding_origin_blocks(self):
        self.queue(self.repo)
        self.assertRegex(self.step["origin_digest"], r"^[0-9a-f]{64}$")
        self.assertEqual(self.start_and_clear()["repo"], str(self.repo))
        self.queue(self.repo)
        secret = "secret-token-added"
        self.git(self.repo, "remote", "add", "origin", f"https://user:{secret}@example.invalid/acme.git")
        self.assert_blocked(secret)

    def test_ordered_fetch_failure_keeps_inline_settings_out_of_the_error(self):
        private = "acme-unavailable-uploader"
        self.queue(self.other, ordered=True)
        with patch.dict(os.environ, GIT_CONFIG_PARAMETERS=f"'remote.origin.uploadpack={private}'"), \
                self.assertRaisesRegex(config.Error, "could not fetch origin") as raised:
            self.start()
        self.assert_secret_absent(private, raised.exception)
        self.assertEqual(record.run_dirs(), [])

    def test_fetch_push_and_runtime_rewrites_block_without_leaking_urls(self):
        secret = "secret-token-origin"
        self.git(self.repo, "remote", "add", "origin", f"https://user:{secret}@example.invalid/acme.git")
        self.git(self.repo, "remote", "set-url", "--push", "origin",
                 f"ssh://git@push-{secret}.example.invalid/acme.git")
        self.queue(self.repo)
        self.assert_secret_absent(secret)
        self.git(self.repo, "remote", "set-url", "--push", "origin",
                 f"ssh://git@other-{secret}.example.invalid/acme.git")
        self.assert_blocked(secret)
        self.queue(self.repo)
        base = f"https://user:{secret}@other.example.invalid/"
        self.git(self.repo, "remote", "set-url", "origin", f"{base}acme.git")
        self.assert_blocked(secret)
        self.git(self.repo, "config", "--unset-all", "remote.origin.pushurl")
        for label, extra in (
            ("insteadOf", {"GIT_CONFIG_COUNT": "1",
                           "GIT_CONFIG_KEY_0": "url.https://mirror.example.invalid/.insteadOf",
                           "GIT_CONFIG_VALUE_0": base}),
            ("pushInsteadOf", {"GIT_CONFIG_COUNT": "1",
                               "GIT_CONFIG_KEY_0": "url.ssh://push.example.invalid/.pushInsteadOf",
                               "GIT_CONFIG_VALUE_0": base}),
            ("parameters", {"GIT_CONFIG_PARAMETERS":
                            f"'url.https://param.example.invalid/.insteadOf={base}'"}),
        ):
            with self.subTest(rewrite=label):
                with patch.dict(os.environ, extra):
                    self.queue(self.repo)
                    self.assertEqual(self.start_and_clear()["repo"], str(self.repo))
                self.assert_blocked(secret)

    def test_ambiguous_newline_urls_and_raw_bytes_stay_distinct(self):
        one, two = f"{self.root / 'a'}\n{self.root / 'b'}", (str(self.root / "a"), str(self.root / "b"))
        for key, flag in (("remote.origin.url", ()), ("remote.origin.pushurl", ("--push",))):
            with self.subTest(key=key):
                repo = self.clone_with_rules(f"nl-{key.rsplit('.', 1)[-1]}")
                self.git(repo, "config", "--replace-all", key, one)
                cmd = ["git", "-C", str(repo), "remote", "get-url", *flag, "--all", "origin"]
                before = subprocess.run(cmd, check=True, capture_output=True).stdout
                self.queue(repo)
                self.git(repo, "config", "--unset-all", key)
                for url in two:
                    self.git(repo, "config", "--add", key, url)
                self.assertEqual(before, subprocess.run(cmd, check=True, capture_output=True).stdout)
                self.assert_blocked()
        cfg = self.repo / ".git" / "config"
        base_cfg = cfg.read_bytes()
        cfg.write_bytes(base_cfg + b'[remote "origin"]\n\turl = /tmp/caf\xe9\n')
        self.queue(self.repo)
        cfg.write_bytes(base_cfg + b'[remote "origin"]\n\turl = /tmp/caf\xe8\n')
        self.assert_blocked()

    def test_runtime_rewrites_shifting_newlines_between_urls_still_block(self):
        first, second, third = str(self.other), "../second", "../third"
        for key, push in (("remote.origin.url", False), ("remote.origin.pushurl", True)):
            with self.subTest(key=key):
                repo = self.clone_with_rules(f"rw-{key.rsplit('.', 1)[-1]}")
                self.git(repo, "remote", "remove", "origin")
                self.git(repo, "update-ref", config.RULES_REF, "HEAD")
                if push:
                    self.git(repo, "config", "remote.origin.url", first)
                self.git(repo, "config", "--add", key, "shortcut-one:\n" + second)
                self.git(repo, "config", "--add", key, "shortcut-two:\n" + third)
                before = {"GIT_CONFIG_COUNT": "2",
                          "GIT_CONFIG_KEY_0": f"url.{first}.insteadOf",
                          "GIT_CONFIG_KEY_1": f"url.{second}.insteadOf",
                          "GIT_CONFIG_VALUE_0": "shortcut-one:\n" + second,
                          "GIT_CONFIG_VALUE_1": "shortcut-two:"}
                after = {**before, "GIT_CONFIG_KEY_1": f"url.{third}.insteadOf",
                         "GIT_CONFIG_VALUE_0": "shortcut-one:",
                         "GIT_CONFIG_VALUE_1": "shortcut-two:\n" + third}
                flag = ("--push",) if push else ()
                cmd = ["git", "-C", str(repo), "remote", "get-url", *flag, "--all", "origin"]
                with patch.dict(os.environ, before):
                    self.queue(repo)
                    listed = subprocess.run(cmd, check=True, capture_output=True).stdout
                with patch.dict(os.environ, after):
                    self.assertEqual(listed, subprocess.run(cmd, check=True, capture_output=True).stdout)
                    self.assert_blocked()
        # A partial pushInsteadOf match drops unmatched fetch URLs, and a single multiline
        # push rewrite cannot masquerade as two push destinations.
        partial = self.clone_with_rules("rw-partial-push")
        self.git(partial, "remote", "remove", "origin")
        self.git(partial, "update-ref", config.RULES_REF, "HEAD")
        for url in (self.other, self.repo):
            self.git(partial, "config", "--add", "remote.origin.url", str(url))
        with patch.dict(os.environ, GIT_CONFIG_COUNT="1",
                        GIT_CONFIG_KEY_0=f"url.{self.repo}.pushInsteadOf",
                        GIT_CONFIG_VALUE_0=str(self.other)):
            self.queue(partial)
            self.assertEqual(self.start_and_clear()["repo"], str(partial))
        multi = self.clone_with_rules("rw-partial-multiline")
        self.git(multi, "remote", "remove", "origin")
        self.git(multi, "update-ref", config.RULES_REF, "HEAD")
        self.git(multi, "config", "--add", "remote.origin.url", "shortcut-one:")
        self.git(multi, "config", "--add", "remote.origin.url", "shortcut-two:\n" + second)
        before = {"GIT_CONFIG_COUNT": "2",
                  "GIT_CONFIG_KEY_0": f"url.{first}.pushInsteadOf", "GIT_CONFIG_VALUE_0": "shortcut-one:",
                  "GIT_CONFIG_KEY_1": f"url.{second}.pushInsteadOf",
                  "GIT_CONFIG_VALUE_1": "shortcut-two:\n" + second}
        after = {**before, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_VALUE_0": "shortcut-two:"}
        cmd = ["git", "-C", str(multi), "remote", "get-url", "--push", "--all", "origin"]
        with patch.dict(os.environ, before):
            self.queue(multi)
            listed = subprocess.run(cmd, check=True, capture_output=True).stdout
        with patch.dict(os.environ, after):
            self.assertEqual(listed, subprocess.run(cmd, check=True, capture_output=True).stdout)
            self.assert_blocked()
        # Non-UTF-8 rewrite keys stay visible in UTF-8 locales for both unchanged and moved push URLs.
        raw_first = os.fsencode(self.root / "caf") + b"\xe9"
        utf8_repo = self.clone_with_rules("rw-nonutf8")
        self.git(utf8_repo, "remote", "remove", "origin")
        self.git(utf8_repo, "update-ref", config.RULES_REF, "HEAD")
        subprocess.run(["git", "-C", str(utf8_repo), "config", "--add", "remote.origin.url", raw_first],
                       check=True)
        subprocess.run(["git", "-C", str(utf8_repo), "config", "--add", "remote.origin.url",
                        b"shortcut:\n../second"], check=True)
        subprocess.run(["git", "-C", str(utf8_repo), "config", b"url.../second.insteadOf",
                        b"shortcut:\n../second"], check=True)
        with patch.dict(os.environ, LC_ALL="C"):
            self.queue(utf8_repo)
        with patch.dict(os.environ, LC_ALL="C.UTF-8"):
            self.assertEqual(self.start_and_clear()["repo"], str(utf8_repo))
            self.queue(utf8_repo)
            with patch.dict(os.environ, GIT_CONFIG_COUNT="1",
                            GIT_CONFIG_KEY_0=os.fsdecode(b"url." + raw_first + b".pushInsteadOf"),
                            GIT_CONFIG_VALUE_0="shortcut:"):
                self.assert_blocked()

    def test_unchanged_origin_ignores_inactive_shadowed_reordered_or_reset_rewrites(self):
        # Explicit pushurl disables pushInsteadOf.
        dest = str(self.other)
        self.git(self.repo, "remote", "add", "origin", dest)
        self.git(self.repo, "remote", "set-url", "--push", "origin", dest)
        self.queue(self.repo)
        with patch.dict(os.environ, GIT_CONFIG_COUNT="1",
                        GIT_CONFIG_KEY_0=f"url.{self.root / 'unused'}.pushInsteadOf",
                        GIT_CONFIG_VALUE_0=dest):
            self.assertEqual(self.start_and_clear()["repo"], str(self.repo))
        # Longer prefix shadows shorter prefix.
        self.git(self.repo, "config", "--replace-all", "remote.origin.url", "shortcut:acme")
        self.git(self.repo, "config", "--unset-all", "remote.origin.pushurl")
        self.git(self.repo, "config", f"url.{self.other}.insteadOf", "shortcut:acme")
        self.queue(self.repo)
        with patch.dict(os.environ, GIT_CONFIG_COUNT="1",
                        GIT_CONFIG_KEY_0=f"url.{self.root / 'unused'}/.insteadOf",
                        GIT_CONFIG_VALUE_0="shortcut:"):
            self.assertEqual(self.start_and_clear()["repo"], str(self.repo))
        # Reordering two independent active rewrite rules keeps the same origin.
        self.git(self.repo, "config", "--replace-all", "remote.origin.url", "shortcut:fetch")
        self.git(self.repo, "config", "--replace-all", "remote.origin.pushurl", "shortcut:push")
        first = {"GIT_CONFIG_COUNT": "2",
                 "GIT_CONFIG_KEY_0": f"url.{self.repo}.insteadOf", "GIT_CONFIG_VALUE_0": "shortcut:fetch",
                 "GIT_CONFIG_KEY_1": f"url.{self.other}.insteadOf", "GIT_CONFIG_VALUE_1": "shortcut:push"}
        second = {"GIT_CONFIG_COUNT": "2",
                  "GIT_CONFIG_KEY_0": first["GIT_CONFIG_KEY_1"], "GIT_CONFIG_VALUE_0": first["GIT_CONFIG_VALUE_1"],
                  "GIT_CONFIG_KEY_1": first["GIT_CONFIG_KEY_0"], "GIT_CONFIG_VALUE_1": first["GIT_CONFIG_VALUE_0"]}
        with patch.dict(os.environ, first):
            self.queue(self.repo)
        with patch.dict(os.environ, second):
            self.assertEqual(self.start_and_clear()["repo"], str(self.repo))
        # Rules matching only URLs discarded by an empty reset do not change origin.
        for key in ("remote.origin.url", "remote.origin.pushurl"):
            with self.subTest(reset=key):
                repo = self.clone_with_rules(f"reset-{key.rsplit('.', 1)[-1]}")
                self.git(repo, "config", "--replace-all", "remote.origin.url", dest)
                self.git(repo, "config", "--add", key, "shortcut:stale")
                self.git(repo, "config", "--add", key, "")
                self.git(repo, "config", "--add", key, dest)
                self.queue(repo)
                with patch.dict(os.environ, GIT_CONFIG_COUNT="1",
                                GIT_CONFIG_KEY_0=f"url.{self.root / 'unused'}/.insteadOf",
                                GIT_CONFIG_VALUE_0="shortcut:"):
                    self.assertEqual(self.start_and_clear()["repo"], str(repo))

    def test_git_config_env_matches_fetch_via_base_env(self):
        self.git(self.repo, "remote", "add", "origin", str(self.other))
        override = self.root / "override.gitconfig"
        override.write_text('[remote "origin"]\n\turl = https://override.example.invalid/acme.git\n')
        with patch.dict(os.environ, GIT_CONFIG=str(override)):
            self.queue(self.repo)
        self.assertEqual(self.start_and_clear()["repo"], str(self.repo))
        with patch.dict(os.environ, GIT_CONFIG=str(override)):
            self.queue(self.repo)
            self.git(self.repo, "remote", "set-url", "origin", str(self.root / "moved"))
            self.assert_blocked()

    def test_moving_pushurl_above_url_works_while_reordering_within_a_list_blocks(self):
        cfg = self.repo / ".git" / "config"
        base_cfg = cfg.read_text()
        cfg.write_text(base_cfg + '[remote "origin"]\n\turl = /tmp/u1\n\turl = /tmp/u2\n'
                       '\tpushurl = /tmp/p1\n\tpushurl = /tmp/p2\n')
        self.queue(self.repo)
        cfg.write_text(base_cfg + '[remote "origin"]\n\tpushurl = /tmp/p1\n\turl = /tmp/u1\n'
                       '\tpushurl = /tmp/p2\n\turl = /tmp/u2\n')
        self.assertEqual(self.start_and_clear()["repo"], str(self.repo))
        self.queue(self.repo)
        cfg.write_text(base_cfg + '[remote "origin"]\n\turl = /tmp/u2\n\turl = /tmp/u1\n'
                       '\tpushurl = /tmp/p1\n\tpushurl = /tmp/p2\n')
        self.assert_blocked()

    def test_legacy_file_remotes_and_unreadable_legacy_files(self):
        for folder, initial, changed in (
            ("remotes", f"URL: {self.other}\n", f"URL: {self.root / 'moved'}\n"),
            ("branches", f"{self.other}#main\n", f"{self.root / 'moved'}#main\n"),
        ):
            with self.subTest(legacy=folder):
                repo = self.clone_with_rules(f"legacy-{folder}")
                self.git(repo, "remote", "remove", "origin")
                self.git(repo, "update-ref", config.RULES_REF, "HEAD")
                entry = repo / ".git" / folder / "origin"
                entry.parent.mkdir(exist_ok=True)
                entry.write_text(initial)
                self.queue(repo)
                self.assertEqual(self.start_and_clear()["repo"], str(repo))
                self.queue(repo)
                entry.write_text(changed)
                self.assert_blocked()
                entry.chmod(0)
                self.addCleanup(lambda p=entry: p.exists() and p.chmod(0o600))
                with self.assertRaises(config.Error):
                    self.queue(repo)
                entry.chmod(0o600)
                entry.unlink()
                self.queue(repo)
                entry.write_text(initial)
                entry.chmod(0)
                self.assert_blocked()
                entry.chmod(0o600)
                entry.unlink()
                # A dangling legacy symlink is a failed read, not absence.
                self.queue(repo)
                target = self.root / f"shared-{folder}"
                target.write_text(initial)
                entry.symlink_to(target)
                target.unlink()
                self.assert_blocked()
                entry.unlink()
        # An unreadable remotes/origin blocks even when Git falls back to branches/origin,
        # including after an empty remote.origin.url reset.
        for reset in (False, True):
            with self.subTest(reset=reset):
                fallback = self.clone_with_rules(f"legacy-fallback-{reset}")
                self.git(fallback, "remote", "remove", "origin")
                self.git(fallback, "update-ref", config.RULES_REF, "HEAD")
                if reset:
                    self.git(fallback, "config", "--add", "remote.origin.url", str(self.root / "old"))
                    self.git(fallback, "config", "--add", "remote.origin.url", "")
                (fallback / ".git" / "branches").mkdir(exist_ok=True)
                (fallback / ".git" / "branches" / "origin").write_text(f"{self.other}\n")
                self.queue(fallback)
                (fallback / ".git" / "remotes" / "origin").mkdir(parents=True)
                self.assert_blocked()
        # A readable remotes/origin is not blocked by an unused branches/origin directory,
        # while a NUL-truncated empty URL line still consults branches/origin.
        shadowed = self.clone_with_rules("legacy-shadowed")
        self.git(shadowed, "remote", "remove", "origin")
        self.git(shadowed, "update-ref", config.RULES_REF, "HEAD")
        (shadowed / ".git" / "remotes").mkdir(exist_ok=True)
        (shadowed / ".git" / "remotes" / "origin").write_text(f"URL: {self.other}\n")
        self.queue(shadowed)
        (shadowed / ".git" / "branches" / "origin").mkdir(parents=True)
        self.assertEqual(self.start_and_clear()["repo"], str(shadowed))
        nul_repo = self.clone_with_rules("legacy-nul")
        self.git(nul_repo, "remote", "remove", "origin")
        self.git(nul_repo, "update-ref", config.RULES_REF, "HEAD")
        (nul_repo / ".git" / "remotes").mkdir(exist_ok=True)
        (nul_repo / ".git" / "remotes" / "origin").write_bytes(b"URL: \0unfinished\n")
        self.queue(nul_repo)
        (nul_repo / ".git" / "branches" / "origin").mkdir(parents=True)
        self.assert_blocked()
        # VT and FF are valid legacy URL path bytes in Git, so branches/origin is not consulted.
        for byte in (b"\x0b", b"\x0c"):
            with self.subTest(ws_byte=byte):
                ws_repo = self.clone_with_rules(f"legacy-ws-{byte[0]:x}")
                self.git(ws_repo, "remote", "remove", "origin")
                self.git(ws_repo, "update-ref", config.RULES_REF, "HEAD")
                (ws_repo / ".git" / "remotes").mkdir(exist_ok=True)
                (ws_repo / ".git" / "remotes" / "origin").write_bytes(b"URL: " + byte + b"\n")
                self.queue(ws_repo)
                (ws_repo / ".git" / "branches" / "origin").mkdir(parents=True)
                self.assertEqual(self.start_and_clear()["repo"], str(ws_repo))
        entry = self.repo / ".git" / "remotes" / "origin"
        entry.mkdir(parents=True)
        before = len(os.listdir("/proc/self/fd"))
        with self.assertRaises(config.Error):
            self.queue(self.repo)
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)
        self.assertFalse((self.repo / ".git" / local_clone.MARK).exists())

    def test_failed_read_admission_races_and_old_receipts(self):
        secret = "secret-token-broken"
        self.queue(self.repo)
        with (self.repo / ".git" / "config").open("a") as fh:
            fh.write(f'[url "https://user:{secret}@example.invalid/"]\n\tinsteadOf\n')
        self.assert_blocked(secret)
        checkout = self.clone_with_rules("ordered")

        def retag(path):
            self.git(path, "remote", "set-url", "origin", str(self.other))
            return 0, ""

        for ordered in (True, False):
            with self.subTest(ordered=ordered):
                self.git(checkout, "remote", "set-url", "origin", str(self.repo))
                self.queue(checkout, ordered=ordered)
                with patch.object(run, "require_project_contract", side_effect=retag), \
                        patch.object(run, "fetch_branches", side_effect=AssertionError("fetched")), \
                        self.assertRaises(job.RefusedTask):
                    self.start()
        self.git(checkout, "remote", "set-url", "origin", str(self.repo))
        self.queue(checkout, ordered=True)
        with patch.object(run, "fetch_branches", side_effect=retag) as fetch, \
                self.assertRaises(job.RefusedTask):
            self.start()
        fetch.assert_called_once_with(checkout)
        self.assertEqual(record.run_dirs(), [])
        self.git(checkout, "remote", "set-url", "origin", str(self.repo))
        self.queue(checkout)
        del self.step["origin_digest"]
        self.git(checkout, "remote", "set-url", "origin", str(self.other))
        self.assertEqual(self.start_and_clear()["repo"], str(checkout))


if __name__ == "__main__":
    unittest.main(verbosity=2)
