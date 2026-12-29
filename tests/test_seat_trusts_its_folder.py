"""A seat opens on its prompt: its harness's own seat preparation trusts the folder it runs in.

Offline: a temporary HOME and working directory, invented names, the plugins' real
`account_config` and `main`.
"""

from contextlib import chdir
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, retention
from agentkit.harness import claude, codex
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

    def test_codex_reads_the_file_replaced_while_it_waited(self):
        path = self.root / ".codex/config.toml"
        path.parent.mkdir()

        def other():
            with chdir(self.root):
                codex.trust_here()

        servers = {"browser": {"url": "http://localhost:8931/mcp"}}
        with patch.object(config, "HOME", self.root / ".agentkit"):
            path.write_text(f'[projects."{config.WT}/gone"]\ntrust_level = "trusted"\n')
            self.launch_after(self.codex_launch, other, lambda: retention.prune_harness(path),
                              lambda: codex.register_mcp(servers))
        data = tomllib.loads(path.read_text())
        self.assertEqual(data["mcp_servers"], servers)
        self.assertEqual(data["projects"], {folder: {"trust_level": "trusted"}
                                            for folder in (self.here, str(self.root.resolve()))})

    def test_claude_keeps_both_folders_on_a_home_it_cannot_list(self):
        def other():
            with chdir(self.root):
                claude.account_config()

        self.root.chmod(0o300)
        self.addCleanup(self.root.chmod, 0o700)
        self.launch_after(claude.account_config, other)
        projects = json.loads((self.root / ".claude.json").read_text())["projects"]
        self.assertEqual(projects, {folder: {"hasTrustDialogAccepted": True}
                                    for folder in (self.here, str(self.root.resolve()))})

    def test_claude_never_writes_without_the_lock(self):
        path = self.root / ".claude.json"
        path.write_text("{}")
        with patch.object(fcntl, "flock", side_effect=OSError), self.assertRaises(OSError):
            claude.account_config()
        self.assertEqual(path.read_text(), "{}")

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


if __name__ == "__main__":
    unittest.main()
