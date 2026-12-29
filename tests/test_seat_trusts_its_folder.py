"""A seat opens on its prompt: its harness's own seat preparation trusts the folder it runs in.

Offline: a temporary HOME and working directory, invented names, the plugins' real
`account_config` and `main`.
"""

from contextlib import chdir, redirect_stderr
import fcntl
import io
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, retention
from agentkit.harness import antigravity, claude, codex
from tools import stage_login
from test_capacity_reserve_before_slots import nfs_flock


class SeatTrustsItsFolder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ak-seat-trust-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / "code" / "atoll ä"
        self.work.mkdir(parents=True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.work)
        stack = patch.dict(os.environ, {"HOME": str(self.root), "AGENTKIT_ACCOUNT": ""})
        stack.start()
        self.addCleanup(stack.stop)
        for key in ("CLAUDE_CONFIG_DIR", codex.RECEIPT_ENV, codex.CAPTURE_ENV):
            os.environ.pop(key, None)
        self.here = str(self.work.resolve())

    def codex_launch(self):
        seen = []
        with patch.object(codex.os, "execvp", lambda program, cmd: seen.append(cmd)):
            codex.main(["--", "codex", "--yolo"])
        self.assertEqual(seen, [["codex", "--yolo"]])

    def test_claude_usual_login_answers_trust_and_first_run(self):
        (self.root / ".claude.json").write_text(json.dumps(
            {"numStartups": 3, "projects": {"/invented/kept": {"allowedTools": ["Bash"]}}}))
        claude.account_config()
        data = json.loads((self.root / ".claude.json").read_text())
        self.assertIs(data["projects"][self.here]["hasTrustDialogAccepted"], True)
        self.assertEqual(data["projects"]["/invented/kept"], {"allowedTools": ["Bash"]})
        self.assertEqual((data["theme"], data["hasCompletedOnboarding"], data["numStartups"]),
                         ("dark", True, 3))

    def test_codex_trusts_the_folder_once_in_a_file_it_appends_to(self):
        config = self.root / ".codex" / "config.toml"
        self.launch_after(self.codex_launch, self.codex_launch)  # no ~/.codex yet
        self.assertEqual(tomllib.loads(config.read_text())["projects"],
                         {self.here: {"trust_level": "trusted"}})
        head = 'model = "gpt"   # the owner\'s\n'
        config.write_text(head)
        self.codex_launch()
        self.assertTrue(config.read_text().startswith(head))
        self.assertEqual(tomllib.loads(config.read_text())["projects"][self.here],
                         {"trust_level": "trusted"})

    def test_codex_leaves_a_folder_trusted_in_another_spelling_and_a_broken_file(self):
        config = self.root / ".codex" / "config.toml"
        config.parent.mkdir()
        for text in (f'[projects]\n{json.dumps(self.here, ensure_ascii=False)} = '
                     '{ trust_level = "trusted" }\n',
                     f'[projects."{self.here}"]\ntrust_level = "trusted"\n[unclosed\n'):
            with self.subTest(text=text):
                config.write_text(text)
                self.codex_launch()
                self.assertEqual(config.read_text(), text)


    def test_codex_leaves_a_file_an_appended_table_would_break(self):
        # Another folder's trust kept in an inline table, or `projects` that is no table at
        # all: a `[projects."<dir>"]` after one does not parse, after an array of tables it
        # lands in the last element and trusts nothing, so each file stays as it is.
        config = self.root / ".codex" / "config.toml"
        config.parent.mkdir()
        for text in ('projects = { "/invented/acme" = { trust_level = "trusted" } }\n',
                     'projects = "acme"\n', 'projects = 5\n', '[[projects]]\nname = "acme"\n'):
            with self.subTest(text=text):
                config.write_text(text)
                self.codex_launch()
                self.assertEqual(config.read_text(), text)

    def launch_after(self, launch, *writers):
        """Other writers finish as this launch asks for the same lock."""
        locks = []

        def acquire(fh, operation):
            if operation == fcntl.LOCK_EX:
                locks.append(os.fstat(fh.fileno()))
                if len(locks) == 1:
                    for write in writers:
                        write()
            return nfs_flock(fh, operation)

        with patch.object(fcntl, "flock", acquire):
            launch()
        self.assertEqual(len(locks), 1 + len(writers))
        self.assertTrue(all(os.path.samestat(locks[0], lock) for lock in locks))

    def test_opened_twice_at_once_neither_launch_undoes_the_other_s(self):
        def other(launch):
            with chdir(self.root):
                launch()

        path = self.root / ".codex/config.toml"
        path.parent.mkdir()
        servers = {"browser": {"url": "http://localhost:8931/mcp"}}
        with patch.object(config, "HOME", self.root / ".agentkit"):
            path.write_text(f'[projects."{config.WT}/gone"]\ntrust_level = "trusted"\n')
            self.launch_after(self.codex_launch, lambda: other(codex.trust_here),
                              lambda: retention.prune_harness(path),
                              lambda: codex.register_mcp(servers), codex.install_defaults)
        data = tomllib.loads(path.read_text())
        self.assertEqual(data["approval_policy"], "never")
        self.assertEqual(data["mcp_servers"], servers)
        folders = (self.here, str(self.root.resolve()))
        self.assertEqual(data["projects"], {folder: {"trust_level": "trusted"} for folder in folders})

        self.root.chmod(0o300)   # Claude can replace its file but cannot list HOME
        self.addCleanup(self.root.chmod, 0o700)
        self.launch_after(claude.account_config, lambda: other(claude.account_config))
        projects = json.loads((self.root / ".claude.json").read_text())["projects"]
        self.assertEqual(projects, {folder: {"hasTrustDialogAccepted": True} for folder in folders})

    def test_launches_need_only_their_own_config_and_ak_state_writable(self):
        state = self.root / ".agentkit/state"
        state.mkdir(parents=True)
        codex_file = self.root / ".codex/config.toml"
        named = self.root / ".claude-harbor/.claude.json"
        for path, text in ((codex_file, ""), (named, "{}")):
            path.parent.mkdir()
            path.write_text(text)
        for directory in (self.root, codex_file.parent):
            directory.chmod(0o555)
            self.addCleanup(directory.chmod, 0o700)
        for folder, mask in ((self.work, 0o200), (self.root, 0o022)):
            for script, account in ((REPO / "tools/codex-seat.py", ""), (claude.__file__, "harbor")):
                if folder == self.work:
                    state.chmod(0o600)   # another launch made state under umask 0177
                subprocess.run([sys.executable, script, "--", "true"], cwd=folder, check=True,
                               env=dict(os.environ, AGENTKIT_ACCOUNT=account), umask=mask)
            for lock in state.glob("*.lock"):
                self.assertTrue(os.access(lock, os.W_OK))
                if folder == self.work:
                    lock.chmod(0)   # another launch made the lock under umask 0777
        folders = {self.here, str(self.root.resolve())}
        self.assertEqual(tomllib.loads(codex_file.read_text())["projects"].keys(), folders)
        self.assertEqual(json.loads(named.read_text())["projects"].keys(), folders)

    def test_claude_never_writes_without_the_lock(self):
        path = self.root / ".claude.json"
        path.write_text("{}")
        with patch.object(fcntl, "flock", side_effect=OSError), self.assertRaises(OSError):
            claude.account_config()
        self.assertEqual(path.read_text(), "{}")

    def test_staged_claude_profile_commits_coordinate_with_claude_writers(self):
        cfg = self.root / ".claude.json"
        creds = self.root / ".claude/.credentials.json"
        src_a, src_b = self.root / "src-a.json", self.root / "src-b.json"
        src_a.write_text('{"tok": {"key": "fresh"}}')
        src_b.write_text('{"oauthAccount": {"displayName": "Harbor"}}')
        servers = {"browser": {"url": "http://localhost:8931/mcp"}}
        real_replace, real_flock = os.replace, fcntl.flock

        def run_racing(commit_fn, target, writer, *, expect_rc=0):
            waiting, errors, started = threading.Event(), [], []

            def track_flock(fd, op):
                try:
                    return real_flock(fd, op | fcntl.LOCK_NB)
                except BlockingIOError:
                    if op & fcntl.LOCK_NB:
                        raise
                    waiting.set()
                    return real_flock(fd, op)

            def on_replace(src, dst, *a, **kw):
                if Path(dst).resolve() == target.resolve() and not started:
                    t = threading.Thread(target=lambda: _run(writer))
                    started.append(t)
                    t.start()
                    self.assertTrue(waiting.wait(5))
                return real_replace(src, dst, *a, **kw)

            def _run(fn):
                try:
                    fn()
                except BaseException as exc:
                    errors.append(exc)

            with (patch.object(fcntl, "flock", track_flock),
                  patch.object(os, "replace", on_replace),
                  patch.object(stage_login, "_kc_lock_dir_path", lambda: str(self.root / "kc")),
                  redirect_stderr(io.StringIO())):
                rc = commit_fn()
            for t in started:
                t.join(5)
            self.assertEqual((rc, len(started), errors), (expect_rc, 1, []))

        # commit_pair racing with account_config (trust) and register_mcp on ~/.claude.json
        cfg.write_text('{"theme": "dark"}')
        run_racing(lambda: stage_login.commit_pair(str(src_a), str(creds), "tok.key",
                                                   str(src_b), str(cfg), "oauthAccount"),
                   cfg, claude.account_config)
        data = json.loads(cfg.read_text())
        self.assertEqual(data["oauthAccount"], {"displayName": "Harbor"})
        self.assertIs(data["projects"][self.here]["hasTrustDialogAccepted"], True)

        src_b.write_text('{"oauthAccount": {"displayName": "Cove"}}')
        run_racing(lambda: stage_login.commit_pair(str(src_a), str(creds), "tok.key",
                                                   str(src_b), str(cfg), "oauthAccount"),
                   cfg, lambda: claude.register_mcp(servers))
        data = json.loads(cfg.read_text())
        self.assertEqual(data["oauthAccount"], {"displayName": "Cove"})
        self.assertIn("browser", data["mcpServers"])

        # Named account (~/.claude-harbor/.claude.json) shares the same harness lock
        named = self.root / ".claude-harbor/.claude.json"
        named.parent.mkdir()
        named.write_text('{"theme": "dark"}')
        with patch.dict(os.environ, {"AGENTKIT_ACCOUNT": "harbor"}):
            run_racing(lambda: stage_login.commit_pair(str(src_a), str(named.parent / ".credentials.json"),
                                                       "tok.key", str(src_b), str(named), "oauthAccount"),
                       named, claude.account_config)
        named_data = json.loads(named.read_text())
        self.assertEqual(named_data["oauthAccount"], {"displayName": "Cove"})
        self.assertIs(named_data["projects"][self.here]["hasTrustDialogAccepted"], True)

        # commit_keychain racing with account_config
        cfg.write_text('{"theme": "dark"}')
        src_b.write_text('{"oauthAccount": {"displayName": "Pier"}}')
        with (patch.object(stage_login, "_kc_read",
                           side_effect=lambda svc, acct=None: (True, "me", src_a.read_bytes()) if svc == "stage" else (False, None, None)),
              patch.object(stage_login, "_kc_write")):
            run_racing(lambda: stage_login.commit_keychain("stage", "live", "me", str(creds.parent),
                                                           "tok.key", str(src_b), str(cfg), "oauthAccount"),
                       cfg, claude.account_config)
        data = json.loads(cfg.read_text())
        self.assertEqual(data["oauthAccount"], {"displayName": "Pier"})
        self.assertIs(data["projects"][self.here]["hasTrustDialogAccepted"], True)

        # Rollback holds the harness lock until target_b is restored; writer then sees restored cfg
        cfg.write_text('{"theme": "dark", "oauthAccount": {"displayName": "Old"}}')
        src_b.write_text('{"oauthAccount": {"displayName": "RolledBack"}}')
        with (patch.object(stage_login, "_kc_read", return_value=(True, "me", b"old-kc")),
              patch.object(stage_login, "_kc_delete", side_effect=OSError("denied")),
              patch.object(stage_login, "_kc_write")):
            run_racing(lambda: stage_login.commit_pair(str(src_a), str(creds), "tok.key",
                                                       str(src_b), str(cfg), "oauthAccount", "live", "me"),
                       cfg, claude.account_config, expect_rc=1)
        data = json.loads(cfg.read_text())
        self.assertEqual(data["oauthAccount"], {"displayName": "Old"})
        self.assertIs(data["projects"][self.here]["hasTrustDialogAccepted"], True)

        # Unsearchable state dir (0600 from umask 0177) is repaired; lock overlap is refused
        state = self.root / ".agentkit/state"
        state.chmod(0o600)
        self.addCleanup(state.chmod, 0o700)
        with redirect_stderr(io.StringIO()):
            self.assertEqual(stage_login.commit_pair(str(src_a), str(creds), "tok.key",
                                                     str(src_b), str(cfg), "oauthAccount"), 0)
            self.assertEqual(stage_login.commit_pair(str(src_a), str(config.harness_lock_path(cfg)),
                                                     "tok.key", str(src_b), str(cfg), "oauthAccount"), 1)

        # Symlinked ~/.claude.json replaced by a seat before the lock is acquired: retries on live target
        shared = self.root / "dotfiles.json"
        for kind in ("pair", "keychain"):
            cfg.unlink(missing_ok=True)
            shared.write_text('{"oauthAccount": {"displayName": "Old"}}')
            cfg.symlink_to(shared)
            src_b.write_text(json.dumps({"oauthAccount": {"displayName": f"Live-{kind}"}}))
            ran = []

            def replace_link_before_lock(fd, op):
                if not ran:
                    ran.append(1)
                    claude.account_config()
                return real_flock(fd, op)

            with (patch.object(fcntl, "flock", replace_link_before_lock),
                  patch.object(stage_login, "_kc_lock_dir_path", lambda: str(self.root / "kc")),
                  patch.object(stage_login, "_kc_read",
                               side_effect=lambda svc, acct=None: (True, "me", src_a.read_bytes()) if svc == "stage" else (False, None, None)),
                  patch.object(stage_login, "_kc_write")):
                rc = (stage_login.commit_pair(str(src_a), str(creds), "tok.key", str(src_b), str(cfg), "oauthAccount")
                      if kind == "pair" else
                      stage_login.commit_keychain("stage", "live", "me", str(creds.parent), "tok.key", str(src_b), str(cfg), "oauthAccount"))
            data = json.loads(cfg.read_text())
            self.assertEqual((rc, data["oauthAccount"]["displayName"], json.loads(shared.read_text())["oauthAccount"]["displayName"]),
                             (0, f"Live-{kind}", "Old"), kind)
            self.assertIs(data["projects"][self.here]["hasTrustDialogAccepted"], True)

        # External CLAUDE_CONFIG_DIR outside HOME reached through ~/.claude-quayside symlink
        ext_root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ak-ext-store-"))).resolve()
        store = ext_root / "quayside"
        store.mkdir()
        (self.root / ".claude-quayside").symlink_to(store, target_is_directory=True)
        ext_cfg = store / ".claude.json"
        ext_cfg.write_text('{"theme": "dark"}')
        src_b.write_text('{"oauthAccount": {"displayName": "Quayside"}}')
        with patch.dict(os.environ, {"AGENTKIT_ACCOUNT": "quayside"}):
            run_racing(lambda: stage_login.commit_pair(str(src_a), str(store / ".credentials.json"),
                                                       "tok.key", str(src_b), str(ext_cfg), "oauthAccount"),
                       ext_cfg, claude.account_config)
        ext_data = json.loads((self.root / ".claude-quayside/.claude.json").read_text())
        self.assertEqual(ext_data["oauthAccount"], {"displayName": "Quayside"})
        self.assertIs(ext_data["projects"][self.here]["hasTrustDialogAccepted"], True)

    def test_codex_opens_on_a_config_it_cannot_read_or_write(self):
        if os.geteuid() == 0:
            self.skipTest("root reads and writes a file whatever its mode")
        config = self.root / ".codex" / "config.toml"
        config.parent.mkdir()
        for mode in (0o444, 0o000):
            with self.subTest(mode=oct(mode)):
                config.write_text('model = "gpt"\n')
                config.chmod(mode)
                self.codex_launch()
                config.chmod(0o600)
                self.assertEqual(config.read_text(), 'model = "gpt"\n')
        config.write_bytes(b'model = "\xff"\n')            # no UTF-8
        self.codex_launch()
        self.assertEqual(config.read_bytes(), b'model = "\xff"\n')

    def test_codex_install_defaults_ignores_multiline_examples_and_verifies_the_rest(self):
        path = self.root / ".codex" / "config.toml"
        path.parent.mkdir()
        trust = '[projects."/srv/acme"]\ntrust_level = "trusted"\n'
        cases = (
            'developer_instructions = """\nKeep this TOML example:\n[profiles.acme]\n"""\n'
            'approval_policy = "on-request"\n' + trust,
            'developer_instructions = """\nKeep this TOML example:\n'
            'approval_policy = "on-request"\n"""\n' + trust,
            "developer_instructions = '''\n[profiles.acme]\n"
            "approval_policy = 'on-request'\n'''\n"
            'notes = [\n  "[profiles.acme]",\n  "approval_policy = \'on-request\'",\n]\n'
            '"approval_policy" = "ask\\"#first"   # keep me\n'
            'check_for_update_on_startup = 0\n' + trust,
            'approval_policy = """\non-request\n"""  # multiline\n'
            'model_reasoning_effort = "xhigh"',
            'developer_instructions = """\nKeep the project metrics.\n"""\n'
            'approval_policy = "on-request"\n' + trust +
            '[metrics]\nlast_latency_ms = nan\nsamples = [1.0, -nan, inf]\n',
        )
        for text in cases:
            with self.subTest(text=text):
                prior = tomllib.loads(text)
                path.write_text(text, encoding="utf-8")
                first = codex.install_defaults()
                written = path.read_text(encoding="utf-8")
                got = tomllib.loads(written)
                self.assertTrue(codex._same_toml(
                    got, {**prior, "approval_policy": "never",
                          "sandbox_mode": "danger-full-access",
                          "check_for_update_on_startup": False}))
                self.assertEqual((got["approval_policy"], got["sandbox_mode"]),
                                 ("never", "danger-full-access"))
                self.assertIs(got["check_for_update_on_startup"], False)
                if "metrics" in got:
                    self.assertTrue(math.isnan(got["metrics"]["last_latency_ms"]))
                    self.assertTrue(math.isnan(got["metrics"]["samples"][1]))
                if "# keep me" in text:
                    self.assertIn("# keep me", written)
                if "# multiline" in text:
                    self.assertIn("# multiline", written)
                self.assertNotIn("already ", first)
                self.assertIn("already ", codex.install_defaults())
                self.assertEqual(path.read_text(encoding="utf-8"), written)

    def test_codex_install_defaults_refuses_broken_or_conflicting_config_without_writing(self):
        path = self.root / ".codex" / "config.toml"
        path.parent.mkdir()
        for raw in (b'[unclosed\n', b'model = "\xff"\n',
                    b'[approval_policy]\nreject = true\n',
                    b'approval_policy.reject = true\n'):
            with self.subTest(raw=raw):
                path.write_bytes(raw)
                with self.assertRaises(config.Error):
                    codex.install_defaults()
                self.assertEqual(path.read_bytes(), raw)

    def test_first_launch_under_restrictive_umask_leaves_config_usable(self):
        cases = (
            (REPO / "tools/codex-seat.py", ".codex/config.toml", tomllib.loads,
             "trust_level", "trusted", "", 0o200, True),
            (REPO / "tools/codex-seat.py", ".codex/config.toml", tomllib.loads,
             "trust_level", "trusted", "", 0o177, False),
            (claude.__file__, ".claude.json", json.loads,
             "hasTrustDialogAccepted", True, "", 0o400, True),
            (claude.__file__, ".claude-harbor/.claude.json", json.loads,
             "hasTrustDialogAccepted", True, "harbor", 0o177, False),
        )
        for script, rel, parser, field, value, account, mask, existing_parent in cases:
            with self.subTest(rel=rel, mask=oct(mask)):
                with tempfile.TemporaryDirectory(prefix="ak-umask-") as tmp:
                    home = Path(tmp).resolve()
                    path = home / rel
                    if existing_parent and path.parent != home:
                        path.parent.mkdir()
                        path.parent.chmod(0o755)
                    folders = []
                    for name, umask in (("acme", mask), ("quay", 0o022)):
                        work = home / name
                        work.mkdir()
                        folders.append(str(work))
                        subprocess.run(
                            [sys.executable, script, "--", "true"], cwd=work, check=True,
                            env=dict(HOME=str(home), PATH=os.defpath, AGENTKIT_ACCOUNT=account),
                            umask=umask)
                    if path.parent != home:
                        expected_dir = 0o755 if existing_parent else 0o700
                        self.assertEqual(path.parent.stat().st_mode & 0o777, expected_dir)
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                    projects = parser(path.read_text())["projects"]
                    for folder in folders:
                        self.assertEqual(projects[folder][field], value)

    def test_replacing_or_pruning_preserves_mode_under_restrictive_umask(self):
        codex_dir = self.root / ".codex"
        codex_dir.mkdir()
        codex_dir.chmod(0o755)
        agy = antigravity.config_entries()["file"]
        agy.parent.mkdir(parents=True)
        stale = str(self.root / ".agentkit" / "wt" / "gone")
        cases = (
            (self.root / ".claude.json", json.dumps({"projects": {stale: {}}}), 0o600),
            (codex_dir / "config.toml", f'[projects."{stale}"]\ntrust_level = "trusted"\n', 0o2640),
        )
        with patch.object(config, "HOME", self.root / ".agentkit"):
            for path, text, mode in cases:
                with self.subTest(path=path.name, mode=oct(mode)):
                    path.write_text(text)
                    path.chmod(mode)
                    previous = os.umask(0o400)
                    try:
                        self.assertTrue(retention.prune_harness(path))
                    finally:
                        os.umask(previous)
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
            agy.write_text("{}")
            agy.chmod(0o2640)
            (self.root / ".claude.json").chmod(0o2640)
            previous = os.umask(0o400)
            try:
                claude.account_config()
                codex.install_defaults()
                antigravity.register_mcp({"acme": {"url": "http://localhost:8931/mcp"}})
            finally:
                os.umask(previous)
        for path in (self.root / ".claude.json", codex_dir / "config.toml", agy):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o2640)
        self.assertEqual(stat.S_IMODE(codex_dir.stat().st_mode), 0o755)

    def test_codex_trusts_through_symlink_to_missing_target(self):
        cfg = self.root / ".codex" / "config.toml"
        cfg.parent.mkdir()
        shared = self.root / "dotfiles" / "codex.toml"
        shared.parent.mkdir()
        cfg.symlink_to(shared)
        previous = os.umask(0o200)
        try:
            self.codex_launch()
        finally:
            os.umask(previous)
        self.assertTrue(cfg.is_symlink())
        self.assertEqual(stat.S_IMODE(shared.stat().st_mode), 0o600)
        self.assertEqual(tomllib.loads(shared.read_text())["projects"][self.here],
                         {"trust_level": "trusted"})

        # A writer publishing the target right before exclusive creation keeps its own mode.
        shared.unlink()
        incoming = shared.with_suffix(".new")
        incoming.write_text('model = "acme"\n')
        incoming.chmod(0o640)
        real_open = os.open

        def publish_before_create(target, flags, *args):
            if Path(target) == shared and flags & os.O_CREAT and incoming.exists():
                incoming.replace(shared)
            return real_open(target, flags, *args)

        with patch.object(codex.os, "open", publish_before_create):
            self.codex_launch()
        self.assertFalse(incoming.exists())
        self.assertEqual(stat.S_IMODE(shared.stat().st_mode), 0o640)
        data = tomllib.loads(shared.read_text())
        self.assertEqual(data["model"], "acme")
        self.assertEqual(data["projects"][self.here], {"trust_level": "trusted"})

        # A dangling directory link (ending in / or /.) must never create a regular file.
        for suffix in ("/", "/."):
            with self.subTest(suffix=suffix):
                cfg.unlink()
                dir_target = self.root / "dotfiles" / "codex-dir"
                cfg.symlink_to("../dotfiles/codex-dir" + suffix)
                self.codex_launch()
                self.assertFalse(dir_target.exists())

        # A concurrent rename can make Linux count links twice in one lookup.
        # Only shortcut ordinary opens of these exact links. An extra link
        # in the launch path would exceed Linux's limit even on an idle host.
        cfg.unlink()
        links = {}
        link = cfg
        for i in range(40):
            name = f"version-{i}"
            links[link] = name
            link.symlink_to(name)
            link = link.with_name(name)

        def open_chain(target, flags, *args):
            if not flags & (os.O_CREAT | os.O_NOFOLLOW) and Path(target) in links:
                target = link
            return real_open(target, flags, *args)

        with patch.object(codex.os, "open", open_chain):
            self.codex_launch()
        for path, name in links.items():
            self.assertEqual(os.readlink(path), name)
        self.assertTrue(stat.S_ISREG(link.lstat().st_mode))
        self.assertEqual(tomllib.loads(link.read_text())["projects"][self.here],
                         {"trust_level": "trusted"})


if __name__ == "__main__":
    unittest.main()
