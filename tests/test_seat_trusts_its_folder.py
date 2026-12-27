"""A seat opens on its prompt: its harness's own seat preparation trusts the folder it runs in.

Offline: a temporary HOME and working directory, invented names, the plugins' real
`account_config` and `main`.
"""

import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit.harness import claude, codex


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
        self.codex_launch()                       # no ~/.codex yet: made, then written
        self.codex_launch()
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


    def test_opened_twice_at_once_neither_launch_undoes_the_other_s(self):
        def while_the_other_writes(path, held, launch, write):
            """`launch` begun once another has read `path`, and what that one then writes."""
            fcntl.flock(lock := os.open(held, os.O_RDONLY), fcntl.LOCK_EX)
            read = path.read_text()
            began = threading.Thread(target=launch)
            began.start()
            began.join(1)       # past its own write by now, or held
            write(read)
            os.close(lock)
            began.join()

        config = self.root / ".codex" / "config.toml"
        config.parent.mkdir()
        config.write_text('model = "gpt"\n')
        entry = f'\n[projects.{json.dumps(self.here, ensure_ascii=False)}]\ntrust_level = "trusted"\n'

        def append(_read):
            with config.open("a") as out:
                out.write(entry)
        while_the_other_writes(config, config, self.codex_launch, append)
        self.assertEqual(tomllib.loads(config.read_text())["projects"],
                         {self.here: {"trust_level": "trusted"}})

        settings = self.root / ".claude.json"
        settings.write_text('{"projects": {}}')
        while_the_other_writes(
            settings, self.root,
            lambda: subprocess.run([sys.executable, claude.__file__, "--", "true"], check=True),
            lambda read: settings.write_text(json.dumps(
                {"projects": {**json.loads(read)["projects"], "/invented/other": {}}})))
        self.assertEqual(json.loads(settings.read_text())["projects"].keys(),
                         {self.here, "/invented/other"})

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
