"""`ak standby ALIAS` copies, with ak's folder, every run in ak's runs, each folder there on the
home or here, whatever its record says or whether it has one, open or ended, within one pass of
each change, but its scratch, a folder named `tmp…` or `.box-…` at any depth, and a `.git`
folder; a `.git` file crosses.  What the home removed of a run goes from the copy, and so does a
run the home removed or only the copy holds; what the home deleted as passes met a file
vanishing, rsync's exit 24, goes with the next.  A link here where a run's folder was goes,
whatever it points at, and that stays as it was.  A file beside the runs, a lock, queue or wait
of each machine's own, neither crosses nor goes; what a landing line knows does both.  Runs whose
names together pass what one command may be given cross too.  A run or checkout in which nothing
changed since the last good pass, under 20 minutes ago on this boot, is left here as it is.  A pass
from a home whose runs' folder is a link fails, saying so, before it copies anything.  Black-box,
through tests/fixtures/twohomes.py.
"""

import contextlib
import os
from pathlib import Path
import shutil
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import SYSTEM, boxable
from fixtures.twohomes import Machines
from test_key_standby_watches_its_homes_lease import now

RUNS = ".agentkit/runs/"
REAL = shutil.which("rsync", path=os.pathsep.join(SYSTEM))    # past any fake of it
# open on the home: running, with no record yet, and with one that cannot be read, an ended one
# after a BOM, which ak's reader of records refuses as JSON's of bytes would not
OPEN = (f"{RUNS}20261116-0900-fix-api/", f"{RUNS}20261116-0910-add-docs/",
        f"{RUNS}20261116-0920-fix-cli/")
RECORDS = ({"run_id": "fix-api", "state": "running"}, None, '﻿{"state": "pass"}')
# and one that ended on the home before the copy's first pass
ENDED = f"{RUNS}20261020-0900-old-fix/"
# in the first of them and the ended one, which cross but their scratch and the clone's git data
FILES = ("round-1/executor/events.jsonl", "round-1/review-checkout/main.py",
         "round-1/review-checkout/.git/HEAD", ".git")
SCRATCH = ("tmpk2j4w8x1/prompt.md", ".box-q7m2/note", "round-1/executor/.box-r3n8/token",
           "round-1/review-checkout/tmpa9/prompt.md")
STAMP = ".agentkit/tmp/standby/copied"      # the stamp of the last pass that ended well
OWN = "personal/acme-run/"      # this machine's own, outside ak's folder


def run(machine, folder):
    """Each file and folder of the run in `folder` on `machine`, by its path in it, with each
    file's bytes."""
    return {path[len(folder):]: data for path, data in machine.tree().items()
            if path.startswith(folder)}


def crossing(files):
    """`files` of a run but its scratch and each `.git` folder: what a pass copies of it."""
    def crosses(path, data):
        parts = Path(path).parts
        return not (any(part.startswith(("tmp", ".box-")) for part in parts)
                    or ".git" in parts[:-1] or (parts[-1] == ".git" and data is None))
    return {path: data for path, data in files.items() if crosses(path, data)}


@unittest.skipUnless(boxable(), "no bwrap able to build a machine here")
class APassCopiesEveryRun(unittest.TestCase):
    def setUp(self):
        machines = Machines("acme-mini", "acme-vm")
        self.addCleanup(machines.close)
        self.home, self.here = home, here = machines
        here.client_of(home)
        for folder, record in (*zip(OPEN, RECORDS),
                               (ENDED, {"run_id": "old-fix", "state": "pass", "merged": True})):
            home.write(f"{folder}notes.md", f"the home's {folder}")
            if record is not None:
                home.write(f"{folder}run.json", record)
        for folder in (OPEN[0], ENDED):
            for path in (*FILES, *SCRATCH):
                home.write(f"{folder}{path}", f"the home's {path}")

    def standby(self):
        done = self.here.ak("standby", self.home.name)
        self.assertEqual(done.code, 0, done.out + done.err)

    def assertCopied(self, folder):
        self.assertEqual(run(self.here, folder), crossing(run(self.home, folder)))

    def test_every_runs_folder_crosses_within_one_pass_of_each_change_but_scratch_and_git(self):
        home, here = self.home, self.here
        self.standby()
        for folder in (*OPEN, ENDED):
            self.assertCopied(folder)
        for folder in (OPEN[0], ENDED):
            copy = run(here, folder)
            self.assertTrue(copy[".git"])
            self.assertTrue(copy["round-1/review-checkout/main.py"])
            for path in (*SCRATCH, "round-1/review-checkout/.git/HEAD"):
                self.assertNotIn(path, copy)
                self.assertTrue(run(home, folder)[path])
        # in an open run and in one ended on both machines alike
        for folder in (OPEN[0], ENDED):
            home.write(f"{folder}round-1/executor/events.jsonl", "a later event")
            home.write(f"{folder}round-2/plan.md", "made")
            (home.path / folder / "notes.md").unlink()
        home.write(f"{OPEN[1]}run.json", {"run_id": "add-docs", "state": "queued"})
        self.standby()
        for folder in (*OPEN, ENDED):
            self.assertCopied(folder)

    def test_only_runs_and_checkouts_unchanged_since_the_last_good_pass_stay_out(self):
        home, here = self.home, self.here
        name = "acme-[*]\\\n\udcff"
        seat, other = f".agentkit/wt/{name}/", f"{RUNS}.merge-{name}.green/"
        folders = [OPEN[0], other, seat]
        source = home.write(f"{seat}src/main.py", "print('acme')\n")
        notes = home.write(f"{other}deep/in/notes", "old")

        def left_out(at, code=0):
            """Which folders keep a file only this copy holds, in a pass at `at`."""
            here.env["AK_NOW"] = at
            for folder in folders:
                here.write(f"{folder}only-here", "")
            done = here.ak("standby", home.name)
            self.assertEqual(done.code, code, done.out + done.err)
            return [folder for folder in folders if (here.path / folder / "only-here").exists()]

        self.assertEqual(left_out(now(0)), [])
        for path in (*SCRATCH, FILES[2]):
            home.write(f"{OPEN[0]}{path}", "changed")
        self.assertEqual(left_out(now(3)), folders)
        home.write(f"{OPEN[0]}{FILES[0]}", "a later event")
        source.chmod(0o700)
        self.assertEqual(left_out(now(6)), [other])
        self.assertEqual((here.path / seat / "src/main.py").stat().st_mode, source.stat().st_mode)
        notes = notes.rename(notes.with_name("renamed"))
        os.utime(source, (1, 1))
        self.assertEqual(left_out(now(7)), [OPEN[0]])
        self.assertCopied(other)
        self.assertEqual((here.path / seat / "src/main.py").stat().st_mtime, 1)
        notes.unlink()
        source.write_text("print('changed')\n")
        failing = here.fake("rsync", '#!/bin/sh\ncase "$*" in *"+ /history.db"*) exit 23;; esac\n'
                                     f'exec {REAL} "$@"\n')
        left_out(now(9), code=1)
        failing.unlink()
        self.assertEqual(left_out(now(12)), [OPEN[0]])
        self.assertEqual(run(here, seat), run(home, seat))
        self.assertCopied(other)
        self.assertEqual(left_out(now(32)), [])
        self.assertEqual(left_out(now(33, "acme-vm-boot-2")), [])

    def test_marks_cut_short_damaged_or_of_another_home_leave_nothing_out(self):
        here = self.here
        stamp = here.path / STAMP
        home = self.home.name.encode()
        marks = stamp.with_name("marks")
        self.standby()
        for file, damage in ((marks, lambda data: data[:-1]),
                             (marks, lambda data: data.replace(b"fix-cli", b"fix-app")),
                             (stamp, lambda data: data.replace(home, b"acme-mac"))):
            held = file.read_bytes()
            file.write_bytes(damage(held))
            self.assertNotEqual(file.read_bytes(), held)
            only = here.write(f"{ENDED}only-here", "")
            self.standby()
            self.assertFalse(only.exists())

    def test_the_ask_leaves_rsync_to_report_a_failed_pass(self):
        home, here = self.home, self.here
        seat = ".agentkit/wt/acme-seat/"
        home.write(f"{seat}main.py", "x")
        # Too long to stat by its full path on the home, so left out of the checkout.
        deep = home.path / seat / (("d" * 199 + "/") * 19)
        deep.mkdir(parents=True)
        with contextlib.chdir(deep):
            Path("f" * 255).touch()
        self.standby()
        self.assertTrue((here.path / seat / "main.py").is_file())
        # A login greeting before the answer breaks rsync and starts the count towards a page.
        ssh = here.bin / "ssh"
        ssh.write_text(ssh.read_text().replace("#!/bin/sh\n", "#!/bin/sh\necho Welcome\n", 1))
        done = here.ak("standby", home.name)
        self.assertEqual(done.code, 1)
        self.assertIn(f"the pass from {home.name} failed: rsync exited 2\n", done.err)
        self.assertTrue((here.path / STAMP).with_name("failing").is_file())

    @unittest.skipIf(os.geteuid() == 0, "root reads a file whatever its mode")
    def test_an_unreadable_file_in_a_run_still_fails_rsync(self):
        self.standby()
        locked = self.home.write(f"{ENDED}locked", "new")
        locked.chmod(0)
        done = self.here.ak("standby", self.home.name)
        self.assertEqual(done.code, 1)
        self.assertIn(f"the pass from {self.home.name} failed: rsync exited 23", done.err)

    def test_a_run_ended_on_the_home_crosses_with_its_record_and_each_change_after(self):
        home, here = self.home, self.here
        folder = OPEN[0]
        self.standby()
        home.write(f"{folder}run.json", {"run_id": "fix-api", "state": "pass"})
        home.write(f"{folder}round-1/verdict.md", "passed")
        self.standby()
        self.assertCopied(folder)
        home.write(f"{folder}run.json", {"run_id": "fix-api", "state": "pass", "merged": True})
        home.write(f"{folder}round-1/verdict.md", "passed, and merged")
        home.write(f"{folder}after.md", "made after its end")
        self.standby()
        self.assertCopied(folder)

    def test_what_the_home_deleted_as_passes_met_a_file_vanishing_goes_with_the_next(self):
        home, here = self.home, self.here
        folders = (OPEN[0], ENDED)
        self.standby()
        home.write(f"{OPEN[0]}run.json", {"run_id": "fix-api", "state": "pass"})
        # rsync's own word for a file gone between its listing and its sending, which it leaves
        # here: as the files the home deletes after each such pass were during it
        vanishing = here.fake("rsync", f'#!/bin/sh\n{REAL} "$@" || exit\n'
                              'case "$*" in *"+ /history.db"*) exit 0;; esac; exit 24\n')
        self.standby()
        for folder in folders:
            (home.path / folder / "notes.md").unlink()
        self.standby()
        for folder in folders:
            self.assertCopied(folder)
            (home.path / folder / FILES[0]).unlink()
        vanishing.unlink()
        self.standby()
        for folder in folders:
            self.assertCopied(folder)

    def test_a_run_the_home_removed_or_only_the_copy_holds_goes_from_the_copy(self):
        home, here = self.home, self.here
        only = (f"{RUNS}20261010-0900-own-fix/", f"{RUNS}20261010-0930-own-docs/")
        for folder, state in zip(only, ("running", "stopped")):
            here.write(f"{folder}run.json", {"run_id": folder, "state": state})
            for path in FILES[:-1] + SCRATCH:
                here.write(f"{folder}{path}", "this machine's")
        seat = ".agentkit/work/acme-seat/"
        home.write(f"{seat}notes", "home")
        self.standby()
        for folder in only:
            self.assertFalse(os.path.lexists(here.path / folder))
        self.assertCopied(OPEN[1])
        self.assertCopied(ENDED)
        for folder in (OPEN[0], seat):
            shutil.rmtree(here.path / folder)
        shutil.rmtree(home.path / OPEN[1])
        shutil.rmtree(home.path / ENDED)
        self.standby()
        for folder in (OPEN[0], seat):
            self.assertCopied(folder)
        for folder in (OPEN[1], ENDED):
            self.assertFalse(os.path.lexists(here.path / folder))

    def test_a_link_here_where_a_runs_folder_was_goes_and_what_it_points_at_stays(self):
        home, here = self.home, self.here
        here.write(f"{OWN}run.json", {"run_id": "acme", "state": "running"})
        here.write(f"{OWN}notes.md", "this machine's own")
        own = run(here, OWN)
        self.standby()
        # at a run the home lacks, to a folder, and at each it has, to a folder, a file or nothing
        gone = f"{RUNS}20261010-0900-own-fix"
        (here.path / gone).symlink_to(f"{here.env['HOME']}/{OWN}")    # as it names it
        for folder in (OPEN[0], ENDED):
            for to in (OWN, f"{OWN}notes.md", f"{OWN}missing"):
                with self.subTest(folder=folder, to=to):
                    shutil.rmtree(here.path / folder)
                    (here.path / folder.rstrip("/")).symlink_to(f"{here.env['HOME']}/{to}")
                    self.standby()
                    self.assertEqual(run(here, OWN), own)
                    self.assertCopied(folder)
                    self.assertFalse((here.path / folder.rstrip("/")).is_symlink())
        self.assertFalse(os.path.lexists(here.path / gone))

    def test_a_file_beside_the_runs_stays_each_machines_own(self):
        home, here = self.home, self.here
        # a slot's lock and queue here, the queue on the home too, and a landing's wait there alone
        here.write(f"{RUNS}.slots.lock", "")
        here.write(f"{RUNS}.slots.queue", {"queue": ["fix-cli"], "running": 1})
        home.write(f"{RUNS}.slots.queue", {"queue": [], "running": 0})
        home.write(f"{RUNS}.landing-wait-1-2-3", {"run_id": "fix-api"})

        def own():
            """Each file beside the runs here, by its name, with its bytes and its inode, which a
            lock held on it needs to stay."""
            return {path.name: (path.read_bytes(), path.stat().st_ino)
                    for path in (here.path / RUNS).iterdir() if path.is_file()}
        before = own()
        self.standby()
        self.assertEqual(own(), before)
        for folder in (*OPEN, ENDED):
            self.assertCopied(folder)

    def test_what_a_landing_line_knows_is_the_homes(self):
        home, here = self.home, self.here
        line, settled, own = (f"{RUNS}.merge-{name}" for name in ("1a", "2b", "3c"))
        for name in ("behind", "green", "flakes"):
            home.write(f"{line}.{name}", f"the home's {name}")
            here.write(f"{settled}.{name}", "settled on the home since")
        for name in ("lock", "behind.lock", "log", "passes"):
            here.write(f"{own}.{name}", "this machine's own")
        self.standby()
        self.assertEqual({path: data for path, data in here.tree().items()
                          if path.startswith(f"{RUNS}.merge-")},
                         {**{f"{line}.{name}": f"the home's {name}".encode()
                             for name in ("behind", "green", "flakes")},
                          **{f"{own}.{name}": b"this machine's own"
                             for name in ("lock", "behind.lock", "log", "passes")}})

    def test_runs_whose_names_together_pass_what_one_command_may_be_given_cross(self):
        home, here = self.home, self.here
        # as long as a folder's name may be, as few as pass the limit
        names = [f"20261117-{n:06d}-".ljust(255, "x")
                 for n in range(os.sysconf("SC_ARG_MAX") // 255 + 1)]
        for name in names:
            (home.path / RUNS / name).mkdir()
        self.standby()
        self.assertEqual((here.path / STAMP).read_text().splitlines()[1], home.name)
        for name in (names[0], names[-1]):
            self.assertTrue((here.path / RUNS / name).is_dir())

    def test_a_pass_from_a_home_whose_runs_folder_is_a_link_fails_and_copies_nothing(self):
        home, here = self.home, self.here
        self.standby()
        # the home's runs moved to a folder of its own, linked by the path it has on both machines
        (home.path / OWN).parent.mkdir()
        (home.path / RUNS).rename(home.path / OWN)
        (home.path / RUNS).symlink_to(f"{home.env['HOME']}/{OWN}")
        home.write(f"{OWN}20261116-0900-fix-api/notes.md", "the home's, changed")
        here.write(f"{OWN}20261116-0900-fix-api/run.json", {"run_id": "acme", "state": "running"})
        here.write(f"{OWN}20261116-0900-fix-api/notes.md", "this machine's own")
        before, stamp = here.copy(), (here.path / STAMP).read_bytes()
        done = here.ak("standby", home.name)
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertIn(f"the pass from {home.name} failed: ~/{RUNS.rstrip('/')} is a link", done.err)
        self.assertEqual((here.path / STAMP).read_bytes(), stamp)
        self.assertEqual(here.copy(), before)
        self.assertFalse((here.path / RUNS).is_symlink())
        self.assertTrue((here.path / RUNS).is_dir())


if __name__ == "__main__":
    unittest.main()
