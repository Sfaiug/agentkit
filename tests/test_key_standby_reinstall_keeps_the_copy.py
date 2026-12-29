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
from stat import S_IMODE
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home, boxable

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

    def test_a_client_update_leaves_kept_server_symlinks_alone_online_and_offline(self):
        ak = self.home.path / ".agentkit"
        client = str(self.home.path / ".local/bin/ak")
        for top in LOOP:
            with self.subTest(top):
                self.clear_loop()
                shared_root = self.home.path / f"shared-{top}"
                if top == "runs":
                    shared = self.home.write(
                        f"shared-{top}/fix-api/run.json",
                        {"run_id": "fix-api", "state": "pass", "finished_at": 1789000000},
                    ).parent.parent
                    self.home.write(".agentkit/work/acme/notes.md", "draft\n")
                else:
                    shared = self.home.write(f"shared-{top}/notes.md", "shared draft\n").parent
                shared.chmod(0o775)
                (ak / top).symlink_to(shared, target_is_directory=True)
                self.summary("--client", HOME)
                online = self.home.run(client, "update", "--dry-run")
                self.assertEqual(online.code, 0, online.out + online.err)
                self.assertEqual(S_IMODE(shared.stat().st_mode), 0o775)
                moved = self.home.path / f"moved-{top}"
                shared_root.rename(moved)
                offline = self.home.run(client, "update", "--dry-run")
                self.assertEqual(offline.code, 0, offline.out + offline.err)

    @unittest.skipIf(os.geteuid() == 0, "root reads a folder whatever its mode")
    def test_a_client_update_repairs_state_before_checking_role_and_respects_unreadable_server(self):
        ak = self.home.path / ".agentkit"
        client = str(self.home.path / ".local/bin/ak")
        state = ak / "state"
        server = state / "server"
        for top in LOOP:
            with self.subTest(top):
                self.clear_loop()
                if top == "runs":
                    shared = self.home.write(
                        f"shared-perm-{top}/fix-api/run.json",
                        {"run_id": "fix-api", "state": "pass", "finished_at": 1789000000},
                    ).parent.parent
                    self.home.write(".agentkit/work/acme/notes.md", "draft\n")
                else:
                    shared = self.home.write(
                        f"shared-perm-{top}/notes.md", "shared draft\n",
                    ).parent
                shared.chmod(0o775)
                (ak / top).symlink_to(shared, target_is_directory=True)
                self.summary("--client", HOME)
                state.chmod(0o600)
                try:
                    repaired = self.home.run(client, "update", "--dry-run")
                    self.assertEqual(repaired.code, 0, repaired.out + repaired.err)
                    self.assertEqual(S_IMODE(state.stat().st_mode), 0o700)
                    self.assertEqual(S_IMODE(shared.stat().st_mode), 0o775)
                finally:
                    state.chmod(0o700)
                server.chmod(0o000)
                try:
                    unreadable = self.home.run(client, "update", "--dry-run")
                    self.assertEqual(unreadable.code, 0, unreadable.out + unreadable.err)
                    self.assertEqual(S_IMODE(shared.stat().st_mode), 0o775)
                finally:
                    server.chmod(0o600)

    @unittest.skipIf(os.geteuid() == 0, "root reads a folder whatever its mode")
    def test_a_client_doctor_skips_a_kept_runs_archive_even_when_unreadable(self):
        ak = self.home.path / ".agentkit"
        client = str(self.home.path / ".local/bin/ak")
        self.clear_loop()
        self.home.ticked()
        shared = self.home.write(
            "shared-doctor/fix-api/run.json",
            {"run_id": "fix-api", "state": "pass", "finished_at": 1789000000},
        ).parent.parent
        self.home.write(".agentkit/work/acme/notes.md", "draft\n")
        (ak / "runs").symlink_to(shared, target_is_directory=True)
        self.summary("--client", HOME)
        for mode in (0o700, 0o000):
            with self.subTest(mode=oct(mode)):
                shared.chmod(mode)
                try:
                    done = self.home.run(client, "doctor")
                    self.assertEqual(done.code, 0, done.out + done.err)
                    self.assertNotIn("Traceback", done.err)
                    lines = done.out.splitlines()
                    self.assertIn(
                        "runs  0 started in the last day · 0 ended · 0 going · 0 endings owed",
                        lines,
                    )
                    self.assertTrue(any(line.startswith("gates  ") for line in lines), done.out)
                    self.assertTrue(lines[-1].startswith("effort  "), done.out)
                finally:
                    shared.chmod(0o700)

    @unittest.skipUnless(boxable(), "no bwrap able to bind-mount a folder here")
    def test_a_client_that_is_no_standby_refuses_mounted_folders_without_emptying_them(self):
        ak = self.home.path / ".agentkit"
        draft = self.home.write("code/acme/notes.md", "shared draft\n")
        empty_mount = self.home.path / "code/empty-mount"
        empty_mount.mkdir(parents=True)
        for top, other, source in (
            ("wt", "work", draft.parent),
            ("work", "wt", draft.parent),
            ("wt", "work", empty_mount),
        ):
            with self.subTest(top=top, source=source.name):
                self.clear_loop()
                kept_runs = self.holding(RUN_AT_REST)
                (ak / top).mkdir()
                (ak / other).mkdir()
                done = self.home.run(
                    "bwrap", "--dev-bind", "/", "/", "--bind", source, ak / top,
                    "--", "bash", installer.INSTALL, "--client", HOME,
                )
                self.assertEqual(done.code, 0, done.out + done.err)
                summary = done.out[done.out.index("summary: "):]
                self.assertRegex(summary, r"could not do:\n.*\bkept\b.*\bmount")
                self.assertNotIn("empty both and install again", summary)
                self.assertTrue(kept_runs.items() <= self.loop().items())
                self.assertEqual(draft.read_text(), "shared draft\n")
                # Detaching the mount lets cleanup finish with the mounted project intact.
                self.assertRegex(self.summary("--client", HOME),
                                 rf"^summary: client of {HOME}; nothing left to do")
                self.assertEqual(self.loop(), {})
                self.assertEqual(draft.read_text(), "shared draft\n")


if __name__ == "__main__":
    unittest.main()
