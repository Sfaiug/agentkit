"""A job whose launcher dies comes to one end: its task runs once, its seat hears so once, and
neither the seat's newer wait nor anything in the task's checkout is lost.

The faults of the audit of 13 Dec 2026, one after the other on one job.  Two resumes by hand have
each read the same dead launcher before either takes the job over.  The one that does runs the
task, which ends blocked, its work in its checkout alone, and dies with that on the receipt but
not the job's own ending.  By the next tick the seat waits on something else, and on something
else again as that tick types it the job's end.  The project's `cleanup:` line writes a file as
the checkout goes.
Black-box, on a real repository, runs and ticks: only those two resumes go through DRIVER, which
holds each between its read and its claim, and ends it at that save.
"""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import AK, REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig

JOB, SEAT = "20261213-1000-fix-api", {"AGENTKIT_SESSION": "acme"}
DRIVER = """
import os, runpy, sys, time
from pathlib import Path
ak, held = sys.argv[1], Path(sys.argv[2])
sys.path.insert(0, str(Path(ak).parents[1]))
from agentkit import box, job
check, save = box.check, job.save_job

def read():
    box.check = check
    (held / "read").touch()
    while not (held / "go").exists():
        time.sleep(.05)
    return check()

def saved(job_dir, receipt, *rest, **named):
    save(job_dir, receipt, *rest, **named)
    if not receipt.get("finished_at") and receipt["tasks"][0]["state"] in job.JOB_TERMINAL:
        os._exit(9)

box.check, job.save_job = read, saved
sys.argv = [ak, "run", "resume", sys.argv[3]]
runpy.run_path(ak, run_name="__main__")
"""
# tmux for ak: the first key with the job's end changes the seat's wait, its record kept before and after
TYPING = """#!/usr/bin/env python3
import os, shutil, subprocess, sys
if "send-keys" in sys.argv and {job!r} in " ".join(sys.argv) and not os.path.exists({kept!r}):
    shutil.copy({seat!r}, {kept!r})
    subprocess.run([*{wait!r}, "the notes"], check=True, env=dict(os.environ, AGENTKIT_SESSION="acme"))
    shutil.copy({seat!r}, {kept!r} + ".after")
os.execv({real!r}, ["tmux", *sys.argv[1:]])
"""


def until(reached, running=None, bound=300):
    deadline = time.monotonic() + bound
    while not reached():
        if running is not None and running.done():
            if reached():
                return
            raise AssertionError(f"resume ended early: {running.result()}")
        if time.monotonic() > deadline:
            raise AssertionError("the resumes did not get there")
        time.sleep(.05)


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class RecoveryThroughHandback(unittest.TestCase):
    def ak(self, *args, code=0):
        done = self.home.ak(*args, env=SEAT)
        self.assertEqual(done.code, code, done.out + done.err)

    def resume(self, name):
        """A resume of the job, held once it has read its receipt, until its `go` is there."""
        held = self.home.root / name
        held.mkdir()
        done = self.pool.submit(self.home.run, sys.executable, "-c", DRIVER, Path(AK).resolve(),
                                held, JOB, timeout=600)
        until((held / "read").exists, done)
        return held / "go", done

    def state(self, path):
        return json.loads((self.home.path / ".agentkit" / path).read_text())

    def test_a_dead_job_ends_once_and_loses_nothing(self):
        self.pool = self.enterContext(ThreadPoolExecutor(2))
        self.home = home = Home()
        self.addCleanup(home.close)
        home.env.update(AK_NOTIFY_SINK=None,
                        AK_HOST_READINGS=json.dumps({"cpus": 4, "load": 0, "free_mb": 16000}))
        akconfig.write(home, ["opus", "astra"], workers=["opus"], reviewers=["astra"])
        rig = Rig(home, "widgets", files={"AGENTS.md": (
            "---\ntests: true\nhealth: none\nusers: none\ncleanup: echo late > late.txt\n---\n")})
        GitHub(home).grant(rig.slug, "WRITE")
        builder = fakeadapter.install(home, codex="pass", claude={
            "write": {"retry.txt": "hello\n"}, "final": "Blocked.",
            "hand_in": [["blocked", "it needs a key"]]})["claude"]
        seat = Seat(home, "acme", cwd=rig.path, planned=("test -f never.txt",),
                    record={"workers": ["opus"], "reviewers": ["astra"]})
        home.write(f".agentkit/jobs/{JOB}/log.txt", "")
        home.write(f".agentkit/jobs/{JOB}/job.json", {
            "job_id": JOB, "seat": "acme", "started_at": time.time(), "finished_at": None,
            "parallel": None, "executor_history": [], "pid": 99999999, "cwd": str(rig.path),
            "opts": {"--exec": "opus", "--review": "astra", "--anyway": True},
            "tasks": [{"name": "a.md", "title": "A", "after": [], "state": "queued", "run_id": None,
                       "task_file": str(taskfile.write(home, rig.path, name="a"))}]})
        self.ak("wait", JOB)

        (first, dies), (second, refused) = self.resume("first"), self.resume("second")
        first.touch()
        until(lambda: builder.n, dies)
        second.touch()
        self.assertEqual((dies.result().code, refused.result().code), (9, 2),
                         (dies.result(), refused.result()))
        job = self.state(f"jobs/{JOB}/job.json")
        self.assertEqual((job["finished_at"], job["tasks"][0]["state"]), (None, "blocked"))

        self.ak("wait", "until", "2099-01-01", "the release")
        newer = self.state("state/seat-acme.json")["wait"]
        self.assertEqual((newer["kind"], newer["on"]), ("until", "the release"))
        real, kept = (home.bin / "tmux").rename(home.bin / "tmux-real"), home.root / "kept.json"
        home.fake("tmux", TYPING.format(job=JOB, kept=str(kept), real=str(real), wait=[
            AK, "wait", "until", "2099-01-02"], seat=str(home.path / ".agentkit/state/seat-acme.json")))
        ends = set()
        for _ in range(3):      # the first ends the job; no later one has news
            done = home.tick()
            self.assertEqual(done.code, 0, done.out + done.err)
            ends.add(self.state(f"jobs/{JOB}/job.json")["finished_at"])
        self.assertEqual((len(ends), None in ends), (1, False))
        self.assertEqual((home.path / f".agentkit/jobs/{JOB}/log.txt").read_text().count("Needs you"), 1)
        self.ak("run", "resume", JOB, code=1)       # it has ended, with a task undelivered
        run = taskfile.only_run(home)
        self.assertEqual(builder.n, 1)
        lines = [line for line in seat.lines() if JOB in line or run.name in line]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn(JOB, lines[0])
        self.assertEqual(json.loads(kept.read_text())["wait"], newer)
        newest = json.loads(Path(f"{kept}.after").read_text())["wait"]
        self.assertEqual(newest["on"], "the notes")
        self.assertEqual(self.state("state/seat-acme.json")["wait"], newest)

        self.ak("run", "clean", run.name)
        self.assertFalse((home.path / ".agentkit/wt" / run.name).exists())
        branch = self.state(f"runs/{run.name}/run.json")["branch"]
        self.assertEqual([rig.git("show", f"{branch}:{name}") for name in ("retry.txt", "late.txt")],
                         ["hello", "late"])


if __name__ == "__main__":
    unittest.main()
