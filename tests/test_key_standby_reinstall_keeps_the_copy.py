"""A reinstall as a client keeps a standby's copy of its home's runs, checkouts and work as it
was, whatever state its runs are in, and its summary names nothing left to do about it: install.sh
run with the home's name, or with none, as a move runs it.  A standby is what `ak standby HOME`
makes of HOME's client, though its first pass fails here, where no home answers.  A client that
is no standby loses those folders where runs at rest are all they hold; with a run not at rest, or
anything among the checkouts and work, perhaps the only copy, it keeps them and says so.
Black-box: install.sh of the checkout `AK_BIN` names runs from outside in a Home of
tests/fixtures/akbin.py, the host's tools the refusing fakes of tests/fixtures/installer.py.
"""

import contextlib
import os
from pathlib import Path
import shutil
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home

HOME = "acme-mini"
LOOP = ("runs", "wt", "work")
RUN_AT_REST = {".agentkit/runs/20261116-0900-fix-api/run.json":
               {"run_id": "fix-api", "state": "pass", "finished_at": 1789000000}}
AT_REST = {**RUN_AT_REST,
           ".agentkit/wt/20261116-0900-fix-api/main.py": "print('acme')\n",
           ".agentkit/work/acme/notes.md": "the home's work\n"}
OPEN = {".agentkit/runs/20261116-0910-add-docs/run.json":
        {"run_id": "add-docs", "state": "running"},
        ".agentkit/runs/20261116-0910-add-docs/round-1/events.jsonl": "{}\n"}


class AReinstall(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        installer.prepare(self.home)
        self.summary("--client", HOME)

    def summary(self, *args):
        """What install.sh run with `args` says from its summary on."""
        done = installer.run(self.home, *args)
        self.assertEqual(done.code, 0, done.out + done.err)
        return done.out[done.out.index("summary: "):]

    def holding(self, files):
        for name, data in files.items():
            self.home.write(name, data)
        return self.loop()

    def clear_loop(self):
        for top in LOOP:
            path = self.home.path / ".agentkit" / top
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)

    def loop(self):
        """Each folder and file under ak's runs, checkouts and work, with each file's text."""
        ak = self.home.path / ".agentkit"
        return {str(path.relative_to(ak)): path.read_text() if path.is_file() else None
                for top in LOOP if (ak / top).exists()
                for path in [ak / top, *(ak / top).rglob("*")]}

    def kept_by_a_standby(self, files):
        self.home.ak("standby", HOME)
        copy = self.holding(files)
        for args in (("--client", HOME), ()):
            with self.subTest(args=args):
                self.assertRegex(self.summary(*args),
                                 rf"^summary: client of {HOME}; nothing left to do")
                self.assertEqual(self.loop(), copy)

    def test_a_standby_keeps_a_copy_holding_a_run_not_at_rest(self):
        self.kept_by_a_standby({**AT_REST, **OPEN})

    def test_a_standby_keeps_a_copy_holding_only_runs_at_rest(self):
        self.kept_by_a_standby(AT_REST)

    def test_a_client_that_is_no_standby_loses_runs_at_rest(self):
        for name, empty in (("absent", ()), ("empty", ("wt", "work"))):
            with self.subTest(name):
                self.clear_loop()
                for top in empty:
                    (self.home.path / ".agentkit" / top).mkdir(exist_ok=True)
                self.holding(RUN_AT_REST)
                self.assertRegex(self.summary("--client", HOME),
                                 rf"^summary: client of {HOME}; nothing left to do")
                self.assertEqual(self.loop(), {})

    def test_a_client_that_is_no_standby_keeps_work_and_runs_not_at_rest_and_says_so(self):
        for name, files, word in (
            ("work", AT_REST, "work"),
            ("newline", {**RUN_AT_REST, ".agentkit/work/\n/notes.md": "only copy\n"}, "work"),
            ("runs", OPEN, "runs"),
            ("runs+work", {**AT_REST, **OPEN}, "runs"),
        ):
            with self.subTest(name):
                self.clear_loop()
                if name == "newline":
                    (self.home.path / ".agentkit/wt").mkdir()
                kept = self.holding(files)
                self.assertRegex(self.summary("--client", HOME), rf"could not do:\n.*\bkept\b.*\b{word}\b")
                self.assertEqual(self.loop(), kept)

    @unittest.skipIf(os.geteuid() == 0, "root reads a folder whatever its mode")
    def test_a_client_that_is_no_standby_keeps_work_it_cannot_read_and_says_so(self):
        kept = self.holding({**RUN_AT_REST, ".agentkit/wt/acme/main.py": "only copy\n"})
        wt = self.home.path / ".agentkit/wt"
        wt.chmod(0o000)
        try:
            summary = self.summary("--client", HOME)
            self.assertRegex(summary, r"could not do:\n.*\bkept\b.*\bwork\b")
            self.assertNotIn("empty both and install again", summary)
        finally:
            with contextlib.suppress(FileNotFoundError):
                wt.chmod(0o700)
        self.assertEqual(self.loop(), kept)

    def test_a_client_that_is_no_standby_refuses_symlinks_without_emptying_their_target(self):
        ak = self.home.path / ".agentkit"
        draft = self.home.write("code/acme/notes.md", "only copy\n")
        for link, other in (("wt", "work"), ("work", "wt")):
            with self.subTest(link):
                self.clear_loop()
                kept_runs = self.holding(RUN_AT_REST)
                (ak / link).symlink_to(draft.parent, target_is_directory=True)
                (ak / other).mkdir()
                summary = self.summary("--client", HOME)
                self.assertRegex(summary, r"could not do:\n.*\bkept\b.*\bsymlink\b")
                self.assertNotIn("empty both and install again", summary)
                self.assertTrue((ak / link).is_symlink())
                self.assertTrue((ak / other).is_dir())
                self.assertEqual(draft.read_text(), "only copy\n")
                self.assertTrue(kept_runs.items() <= self.loop().items())
                (ak / link).unlink()
                self.assertRegex(self.summary("--client", HOME),
                                 rf"^summary: client of {HOME}; nothing left to do")
                self.assertEqual(self.loop(), {})
                self.assertEqual(draft.read_text(), "only copy\n")


if __name__ == "__main__":
    unittest.main()
