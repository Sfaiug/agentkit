"""The tick checks the live commit in a detached worktree. A check outlives a move,
up to its cap. With no published fallback, repeated reds still go to the seat to fix.
`ak update`'s harness upgrade is gated by tests/live.sh and reverts on its failure.

Offline throughout: origin is a throwaway bare repository, ~/agentkit is its clone under a
temporary HOME, install.sh and tests/live.sh are fakes committed there, the only processes
signalled are the ones these checks started, and the seat a failure is handed to is a fake.
The real ~/agentkit, its origin, its seats and its harnesses are never read or written here.
"""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
import fcntl
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, orch, update, versions, watch, worker

INSTALL = '#!/bin/sh\n[ "$1" != --prepare ] || exit 0\necho installed >>"$HOME/installs"\n'
LIVE = f"""#!/bin/sh
python3 -c 'import fcntl, sys; fcntl.flock(open(sys.argv[1]), fcntl.LOCK_SH)' "$HOME/tick"
echo "$(git rev-parse HEAD) ${{AGENTKIT_ACCEPTANCE_REQUIRED:-}} ${{{worker.RUN_MARKER}:-}} $(pwd)" \\
  >>"$HOME/lives"
echo "live: check 3 green"
[ ! -e "$HOME/red" ] || {{ echo "live: check 4 red"; exit 1; }}
"""
HOLD = """#!/bin/sh
echo "live: waiting"
sh -c 'until [ -e "$HOME/release" ]; do sleep 0.05; done' &
wait
"""
AWAY = """#!/bin/sh
python3 -c 'import os, sys; os.setsid(); os.execvp("sh", ["sh", *sys.argv[1:]])' \\
  -c 'touch "$HOME/away"; until [ -e "$HOME/release" ]; do sleep 0.05; done' >/dev/null 2>&1 &
until [ -e "$HOME/away" ]; do sleep 0.05; done
echo "live: check 3 green"
"""
CHAIN = """#!/bin/sh
python3 -c 'import os; print(os.getpgrp())' >"$HOME/group"
hop='sleep 0.05; sh -c "$0" "$0" &'
sh -c "$hop" "$hop" &
echo "live: check 3 green"
"""
# The install's bin/ak: it notes what it was handed, then is this checkout's own go-live there.
AK = f"""import json, os, sys
from pathlib import Path
home = Path.home()
check = max((home / ".agentkit/state/live-checks").glob("*-*/exit"), key=os.path.getmtime).parent
with open(home / "wakes", "a") as out:
    print(json.dumps([sys.argv[1:], (check / "output").exists(), (check / "tree").exists(),
                      os.getcwd() == str(home), *(os.path.samestat(os.fstat(stream), os.stat(
                          home / ".agentkit/tmp/watch.log")) for stream in (1, 2)),
                      sorted(set(os.environ) & {{
                          "AGENTKIT_RUN", "AGENTKIT_ACCEPTANCE_REQUIRED", "AGENTKIT_SMOKE_LIVE",
                          "AK_LIVE_FAILED", "AK_LIVE_FAILED_FINAL", "AK_LIVE_NO_MODEL_CALLS"}})]),
          file=out)
sys.path.insert(0, {str(REPO)!r})
from agentkit import config, orch, update, watch
config.REPO = home / "agentkit"
orch.user_manager, update.may_push = lambda: False, lambda: True
sys.exit(watch.main(sys.argv[2:]))
"""
WOKEN = [["watch", "--go-live"], True, False, True, True, True, []]


def git(where, *args):
    return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True,
                          text=True, timeout=60).stdout.strip()


class LiveInstall:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ak-go-live-checks-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(orch, "user_manager", return_value=False))
        # a host that may push checks main, whatever the runner's own gh would answer
        stack.enter_context(patch.object(update, "may_push", return_value=True))
        stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}))
        stack.enter_context(patch.object(config, "HOME", self.root / ".agentkit"))
        for name in ("RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, name, config.HOME / name.lower()))
        config.ensure_dirs()
        self.origin, self.seed, self.clone = (self.root / "origin.git", self.root / "seed",
                                              self.root / "agentkit")
        stack.enter_context(patch.object(config, "REPO", self.clone))
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)],
                       check=True, timeout=60)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.seed)],
                       check=True, capture_output=True, timeout=60)
        git(self.seed, "symbolic-ref", "HEAD", "refs/heads/main")
        (self.seed / "install.sh").write_text(INSTALL)
        (self.seed / "install.sh").chmod(0o755)
        self.first = self.merge("first")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.clone)],
                       check=True, capture_output=True, timeout=60)
        # Simulate a refused push unless the test enables it.
        git(self.clone, "remote", "set-url", "--push", "origin", str(self.root / "gone.git"))
        (self.seed / "tests").mkdir()
        (self.seed / "tests" / "live.sh").write_text(LIVE)
        self.handed, self.seat = [], True
        self.addCleanup(self.end_checks)

    def end_checks(self):
        """Whatever a check of this test's own still runs ends with it."""
        (self.root / "release").touch()
        for _, _, check in update.live_checks():
            worker.kill_marked(str(check), grace=2)

    def merge(self, text, live=None):
        if live is not None:
            (self.seed / "tests" / "live.sh").write_text(live)
        (self.seed / "notes").write_text(text + "\n")
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", text)
        git(self.seed, "push", "-q", "origin", "main")
        return git(self.seed, "rev-parse", "HEAD")

    def head(self):
        return git(self.clone, "rev-parse", "HEAD")

    def count(self, name):
        path = self.root / name
        return len(path.read_text().splitlines()) if path.exists() else 0

    def checks(self):
        return [(commit, check) for _, commit, check in update.live_checks()]

    def deliver(self, run_dir, run_state, key, line, log, typed=None, receipt=None, **_kw):
        """The seat a failure goes to: it takes the line while `self.seat` is up, and has it
        typed but not entered while it is False; there is none while it is None."""
        self.handed.append((key, line, typed))
        if self.seat:
            return "acme"
        if self.seat is False:
            receipt({"line": line, "seat": 1})
        return False

    def tick(self, now=None):
        """One tick's go_live: what it logged.  A LIVE check it starts waits for it to end, as
        a real tests/live.sh, minutes long, outlasts it.  A tick of the version it leaves live
        completes after it, making its move final."""
        said = []
        with open(self.root / "tick", "w") as lock, \
                patch.object(watch, "after_merge_deliver", side_effect=self.deliver):
            fcntl.flock(lock, fcntl.LOCK_EX)
            update.go_live(said.append, now=now)
        with patch.object(config, "BEGAN", os.stat(self.clone)):
            versions.final(time.time())
        return said

    def finish(self, commit):
        """The newest check of that commit, once it has written its exit code and nothing
        carries its marker."""
        check = [check for each, check in self.checks() if each == commit][-1]
        deadline = time.monotonic() + 60
        while (not (check / "exit").exists() or worker.marked_pids(str(check))) \
                and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue((check / "exit").exists(), list(check.iterdir()))
        self.assertEqual(worker.marked_pids(str(check)), [])
        return check

    def held(self, said="live: waiting"):
        """The one check, once its script said that: its directory."""
        check = self.checks()[0][1]
        output = check / "output.tmp"
        deadline = time.monotonic() + 60
        while not (output.exists() and said in output.read_text()) \
                and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(worker.marked_pids(str(check)))
        return check

    def cap(self, check):
        return int(check.name.rsplit("-", 1)[1]) + update.LIVE_CAP


class LiveChecks(LiveInstall, unittest.TestCase):
    def wakeable(self):
        """An install whose go-live can publish what passed."""
        git(self.clone, "remote", "set-url", "--push", "origin", str(self.origin))
        (self.seed / "bin").mkdir()
        (self.seed / "bin" / "ak").write_text(AK)

    def published(self):
        return git(self.origin, "for-each-ref", "--format=%(objectname)", "refs/heads/live")

    def wakes(self):
        path = self.root / "wakes"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def ran(self, text, live=LIVE, before="", after=""):
        """The check of a new main, run to its end and to that of the go-live it becomes, with
        `before` put before its runner's text and `after` behind its writing of `exit`: the
        commit and the check."""
        new, wrote = self.merge(text, live=live), 'os.replace("exit.tmp", "exit")\n'
        self.assertIn(wrote, update.LIVE_RUN)
        with patch.object(update, "LIVE_RUN",
                          before + update.LIVE_RUN.replace(wrote, wrote + after)), \
                patch.object(orch, "start_in_slice") as start:
            self.tick()
        cmd, _, env, output = start.call_args.args[:4]
        self.assertEqual(output, os.devnull)                      # no log can hold up its start
        subprocess.run(cmd, env=env, check=True, timeout=60)
        return new, next(check for commit, check in self.checks() if commit == new)

    @patch.object(update, "may_push", return_value=False)
    def test_a_local_branch_cannot_stand_in_for_a_missing_publication(self, _push):
        new = self.merge("second")
        git(self.clone, "fetch", "origin", "main:refs/heads/refs/remotes/origin/live")
        self.tick()
        self.assertEqual(self.checks(), [])

        git(self.origin, "update-ref", "refs/heads/live", new)
        self.tick()
        self.assertEqual((self.finish(new) / "exit").read_text(), "0\n")
        git(self.origin, "update-ref", "-d", "refs/heads/live")
        self.tick()
        self.assertEqual((self.head(), self.count("installs")), (self.first, 0))

    def test_the_check_runs_on_the_new_install(self):
        new = self.merge("second")
        self.assertEqual(self.tick(), [f"agentkit is live at {new[:12]}",
                                       f"checking agentkit at {new[:12]} with tests/live.sh"])
        self.assertEqual((self.head(), self.count("installs")), (new, 1))
        check = self.finish(new)
        self.assertEqual((check / "exit").read_text(), "0\n")
        self.assertIn("live: check 3 green", (check / "output").read_text())
        ran, required, marker, where = (self.root / "lives").read_text().split()
        self.assertEqual((ran, required, marker), (new, "1", str(check)))   # exactly it, gated
        self.assertEqual(Path(where), check / "tree")
        self.assertFalse(Path(where).exists())                    # the throwaway tree is gone
        self.assertNotIn(where, git(self.clone, "worktree", "list"))
        self.assertEqual(self.tick(), [])     # a refused push does not cost another check

    def test_a_pass_wakes_go_live_which_waits_for_what_the_check_left_running(self):
        self.wakeable()
        self.enterContext(patch.dict(os.environ, AGENTKIT_SMOKE_LIVE="1", AK_LIVE_FAILED_FINAL="x"))
        new, _ = self.ran("second")
        self.assertEqual((self.wakes(), self.published()), ([WOKEN], new))
        self.assertIn(f"origin's live is at {new[:12]}", watch.log_path().read_text())
        third, check = self.ran("third", AWAY)
        self.assertTrue(worker.marked_pids(str(check)))
        self.assertEqual((self.wakes(), self.published()), ([WOKEN] * 2, new))
        self.assertEqual(self.tick(), [])                         # as an ordinary tick finds it
        (self.root / "release").touch()
        self.finish(third)
        self.assertEqual(self.tick(), [f"origin's live is at {third[:12]}"])

    def test_only_a_clean_pass_within_its_cap_wakes_go_live(self):
        self.wakeable()
        kill = "import os\nkill = os.killpg\nos.killpg = lambda group, sig: kill(group, sig) if sig else "
        for case, live, before, after in (
                ("red", "exit 1\n", "", ""),
                ("stopped", LIVE, "", 'print(0, file=open("stopped", "w"))\n'),
                ("dated at its cap", LIVE, "", 'os.utime("exit", (int(cap), int(cap)))\n'),
                ("clock at its cap", LIVE, "", "time.time = lambda: float(cap)\n"),
                ("tree left", "git worktree lock .\n", "", ""),
                ("group still there", LIVE, kill + "None\n", ""),
                ("group refused", LIVE, kill + "os.listdir('/dev/null')\n", "")):
            with self.subTest(case), patch.object(worker, "MARK_KILL_GRACE", .2):
                _, check = self.ran(case, live, before, after)
                self.assertEqual((check / "exit").read_text(), "1\n" if case == "red" else "0\n")
                self.assertTrue((check / "output").exists())
                self.assertEqual((check / "tree").exists(), case == "tree left")
                self.assertEqual(self.wakes(), [])

    def test_a_pass_with_no_log_to_say_it_in_waits_for_the_tick(self):
        self.wakeable()
        log = watch.log_path()

        def full():
            os.mkfifo(log)
            reader = os.open(log, os.O_RDWR | os.O_NONBLOCK)
            self.addCleanup(os.close, reader)
            with self.assertRaises(BlockingIOError):
                while True:
                    os.write(reader, b"x" * 4096)

        for case, put in (("directory", log.mkdir), ("pipe nobody reads", lambda: os.mkfifo(log)),
                          ("full pipe", full), ("link", lambda: log.symlink_to(self.root / "elsewhere"))):
            with self.subTest(case):
                put()
                new, check = self.ran(case)
                self.assertEqual((check / "exit").read_text(), "0\n")
                self.assertEqual(self.wakes(), [])
                self.assertFalse((self.root / "elsewhere").exists())
                self.assertEqual(self.tick(), [f"origin's live is at {new[:12]}"])
                log.rmdir() if log.is_dir() else log.unlink()

    def test_a_broken_put_back_ref_still_blocks_a_passed_commit(self):
        new = self.merge("second")
        self.tick()
        self.finish(new)
        self.assertEqual(update.live_target(), new)
        ref = update.FAILED + new
        git(self.clone, "update-ref", ref, new)
        self.assertEqual(update.live_target(), "")
        for value in ("truncated", self.first, "ref: refs/heads/missing"):
            (versions.repository() / ref).write_text(value + "\n")
            self.assertEqual(update.live_target(), "")
            self.assertIsNone(update.owed_live(time.time()))
            with patch.object(versions, "switch") as switch, redirect_stdout(io.StringIO()):
                self.assertEqual(update.update_agentkit(pull=new), 1)
                self.assertNotEqual(update.update_agentkit(), 0)
            switch.assert_not_called()

    def test_a_broken_put_back_ref_keeps_a_blocked_successor_visible(self):
        (self.seed / "tests" / "live.sh").unlink()
        bad = self.merge("put back")
        fixed = self.merge("fixed")
        git(self.clone, "fetch", "origin", "main")
        ref = update.FAILED + bad
        git(self.clone, "update-ref", ref, bad)
        marker = self.clone / ".git" / ref
        marker.write_text("truncated\n")
        self.assertEqual(self.tick(), [f"WARN {update.FAILED_UNREADABLE}"])
        self.assertEqual(self.head(), self.first)
        self.assertEqual(update.owed_live(time.time())[0], fixed)
        marker.write_text(bad + "\n")
        self.tick()
        self.assertEqual(self.head(), fixed)

    def test_a_commit_without_the_script_moves_as_before(self):
        (self.seed / "tests" / "live.sh").unlink()
        plain = self.merge("second")
        (self.seed / "tests" / "live.sh").write_text(LIVE)
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", "third")
        real = update._git

        def racing(*args, **kw):
            said = real(*args, **kw)
            if args[:2] == ("cat-file", "-e"):                    # origin moves after the look
                git(self.seed, "push", "-q", "origin", "main")
            return said

        with patch.object(update, "_git", side_effect=racing):
            self.assertEqual(self.tick(), [f"agentkit is live at {plain[:12]}"])
        self.assertEqual((self.head(), self.count("lives"), self.checks()), (plain, 0, []))

    def test_a_dirty_checkout_does_not_check_uninstalled_code(self):
        (self.clone / "scratch").write_text("somebody's work\n")  # it may be clean by the move
        self.merge("second")
        self.tick()
        self.assertEqual(self.checks(), [])
        self.assertEqual(self.head(), self.first)

    def test_a_check_past_its_cap_is_ended_by_its_marker_and_counted_red(self):
        new = self.merge("second", live=HOLD)
        self.tick()
        check = self.held()
        self.assertEqual(self.tick(now=self.cap(check) - 1), [])  # still within its cap
        self.assertTrue(worker.marked_pids(str(check)))
        said = self.tick(now=self.cap(check))
        self.assertEqual(worker.marked_pids(str(check)), [])      # every process it started
        self.assertEqual(said, [
            f"WARN tests/live.sh failed at {new[:12]}:",
            "  [stopped before it finished]"])
        self.assertEqual(self.handed, [])                         # a first red waits for its retry
        self.assertFalse((check / "tree").exists())               # its runner outlived it
        retry = self.cap(check) + watch.RETRY_BACKOFF[0]          # from its cap
        self.assertEqual(self.tick(now=retry - 1), [])
        self.assertEqual(self.tick(now=retry), [f"checking agentkit at {new[:12]} with "
                                                "tests/live.sh"])
        self.assertEqual(self.head(), new)
        (self.root / "release").touch()
        self.finish(new)
        (self.seed / "tests" / "live.sh").unlink()
        plain = self.merge("third")
        self.assertEqual(self.tick(), [f"agentkit is live at {plain[:12]}"])
        self.assertEqual(self.tick(), [])
        self.assertNotIn(str(config.STATE / update.LIVE), git(self.clone, "worktree", "list"))

    def test_a_check_that_ends_past_its_cap_is_red_whatever_it_said(self):
        new = self.merge("second", live=HOLD)
        self.tick()
        check = self.held()
        (self.root / "release").touch()
        cap = self.cap(check)
        os.utime(self.finish(new) / "exit", (cap, cap))           # it said so only at its cap
        (self.root / "release").unlink()                        # the retry must wait too
        said = self.tick(now=cap + 1)                             # red from when it is seen
        self.assertEqual(said[-1], "  [stopped before it finished]")
        self.assertEqual(self.handed, [])                         # a first red waits for its retry
        self.assertEqual((self.head(), update.live_target()), (new, new))
        self.assertEqual(self.tick(now=cap + 1 + watch.RETRY_BACKOFF[0] - 1), [])
        self.assertEqual(self.tick(now=cap + 1 + watch.RETRY_BACKOFF[0]), [
            f"checking agentkit at {new[:12]} with tests/live.sh"])
        (self.root / "release").touch()
        self.finish(new)

    def test_a_check_whose_runner_died_is_red_and_tried_again_on_the_backoff(self):
        new = self.merge("second", live=HOLD)
        self.tick()
        check = self.held()
        with patch.object(signal, "SIGTERM", signal.SIGKILL):     # as a reboot would: no TERM
            worker.kill_marked(str(check), grace=2)
        seen = self.cap(check) - update.LIVE_CAP + 60
        said = self.tick(now=seen)
        self.assertEqual(said[1:2], ["  [stopped before it finished]"])
        self.assertEqual(self.tick(now=seen + watch.RETRY_BACKOFF[0] - 1), [])
        self.assertEqual(self.tick(now=seen + watch.RETRY_BACKOFF[0]), [
            f"checking agentkit at {new[:12]} with tests/live.sh"])

    def test_the_newest_red_is_handed_back_while_no_seat_took_an_older_one(self):
        (self.root / "red").touch()
        new = self.merge("second")
        self.tick()
        self.finish(new)
        self.seat = None                                          # no seat at all
        self.assertEqual(self.tick()[0], f"WARN tests/live.sh "
                                         f"failed at {new[:12]}:")
        third = self.merge("third")
        self.tick(now=time.time() + 60)                           # a tick later, as ticks are
        self.finish(third)
        self.seat = True
        said = self.tick()
        self.assertEqual((said[0], said[-1]), (
            f"WARN tests/live.sh failed at {third[:12]}:",
            f"handed agentkit's failed tests/live.sh at {third[:12]} back to fix"))
        self.assertIn(third[:12], self.handed[-1][1])
        self.assertEqual(self.tick(), [])                         # once

    def test_a_child_that_left_its_group_holds_it_to_its_cap_and_its_red_outlives_main(self):
        new = self.merge("second", live=AWAY)
        self.tick()
        check = self.checks()[0][1]
        deadline = time.monotonic() + 60
        while not (check / "exit").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(worker.marked_pids(str(check)))           # its script left a child
        third = self.merge("third", live=LIVE)
        self.assertEqual(self.tick(), [f"agentkit is live at {third[:12]}"])
        said = self.tick(now=self.cap(check))
        self.assertEqual(worker.marked_pids(str(check)), [])
        self.assertEqual(said, [                                  # the cap made it red
            f"WARN tests/live.sh failed at {new[:12]}:",
            "  [stopped before it finished]",
            f"checking agentkit at {third[:12]} with tests/live.sh"])

    def test_a_check_its_kill_could_not_end_runs_on_and_keeps_its_directory(self):
        self.merge("second", live=HOLD)
        self.tick()
        check = self.held()
        third = self.merge("third", live=LIVE)
        with patch.object(worker, "kill_marked", return_value=False):
            self.assertEqual(self.tick(now=self.cap(check)), [f"agentkit is live at {third[:12]}"])
        (self.seed / "tests" / "live.sh").unlink()
        plain = self.merge("fourth")
        self.assertEqual(self.tick(), [f"agentkit is live at {plain[:12]}"])
        with patch.object(worker, "kill_marked", return_value=False):
            self.assertEqual(self.tick(), [])
        self.assertTrue(check.is_dir())
        self.tick(now=self.cap(check) + 1)
        self.assertEqual(worker.marked_pids(str(check)), [])

    def test_with_no_proc_to_read_a_check_runs_until_its_cap_and_grace(self):
        new = self.merge("second", live=HOLD)
        self.tick()
        check = self.held()
        ended = self.cap(check) + worker.MARK_KILL_GRACE          # its runner has ended it
        with patch.object(update.host, "PROC", self.root / "no-proc"):
            self.assertEqual(self.tick(now=ended - 1), [])
            said = self.tick(now=ended)
        self.assertEqual(said[0], f"WARN tests/live.sh failed at "
                                  f"{new[:12]}:")

    def test_with_no_proc_a_check_past_its_cap_is_ended_by_its_own_runner(self):
        # Expire the real runner's wait only after its held script and the tick are observed.
        # A three-second real cap can run out before a loaded host reaches either assertion.
        # Pin its clock so the hook can reject a missing or incorrect remaining timeout.
        self.enterContext(patch.object(update, "LIVE_RUN", update.LIVE_RUN.replace(
            "try:\n    signal.signal(signal.SIGTERM", '''time.time = lambda: float(cap) - 1
wait = script.wait
def expired(timeout=None):
    assert timeout == 1, timeout
    script.wait = wait
    while not os.path.exists(os.path.join(os.environ["HOME"], "expire")):
        time.sleep(.01)
    return wait(0)
script.wait = expired
try:
    signal.signal(signal.SIGTERM''', 1)))
        self.enterContext(patch.object(worker, "MARK_KILL_GRACE", 1))
        new = self.merge("second", live=HOLD)
        self.tick()
        check = self.held()
        third = self.merge("third", live=LIVE)

        def tick(**kw):                                           # /proc hidden from the tick
            with patch.object(update.host, "PROC", self.root / "no-proc"), \
                    patch.object(worker, "marked_pids", return_value=[]):
                return self.tick(**kw)

        self.assertEqual(tick(now=self.cap(check)), [f"agentkit is live at {third[:12]}"])
        self.assertEqual([commit for commit, _ in self.checks()], [new])
        (self.root / "expire").touch()
        self.assertEqual((self.finish(new) / "exit").read_text(), "124\n")
        self.assertEqual(tick(now=self.cap(check) + worker.MARK_KILL_GRACE), [
            f"WARN tests/live.sh failed at {new[:12]}:",
            "  [stopped before it finished]",
            f"checking agentkit at {third[:12]} with tests/live.sh"])

    def test_children_its_script_left_forking_end_before_its_exit_code(self):
        self.merge("second", live=CHAIN)
        self.tick()
        check = self.checks()[0][1]
        deadline = time.monotonic() + 60
        while not (check / "exit").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual((check / "exit").read_text(), "0\n")
        group, running = (self.root / "group").read_text().strip(), []
        for stat in Path("/proc").glob("[0-9]*/stat"):
            try:
                state, _, pgid = stat.read_text().rsplit(")", 1)[1].split()[:3]
            except OSError:                                       # gone as it was read
                continue
            if pgid == group and state != "Z":
                running.append(stat.parent.name)
        self.assertEqual(running, [])

    def test_an_install_owed_is_retried_before_the_check(self):
        new = self.merge("second")
        (config.STATE / "agentkit-install-pending").touch()
        self.tick()
        self.assertEqual([commit for commit, _ in self.checks()], [new])
        self.assertEqual((self.head(), self.count("installs")), (new, 1))

    def test_a_red_whose_retry_passes_is_never_handed_back(self):
        # one provider blip in the gate's real model calls is not main broken
        (self.root / "red").touch()
        new = self.merge("second")
        self.tick()
        ended = time.time()
        os.utime(self.finish(new) / "exit", (ended, ended))
        self.assertEqual(self.tick(now=ended + 1), [
            f"WARN tests/live.sh failed at {new[:12]}:"])
        (self.root / "red").unlink()
        self.assertEqual(self.tick(now=ended + watch.RETRY_BACKOFF[0]), [
            f"checking agentkit at {new[:12]} with tests/live.sh"])
        self.finish(new)
        self.assertEqual(self.tick(now=ended + watch.RETRY_BACKOFF[0] + 1), [])
        self.assertEqual(self.handed, [])

    def test_a_red_check_is_handed_back_once_its_retry_is_red(self):
        (self.root / "red").touch()
        new = self.merge("second")
        self.tick()
        ended = time.time()
        os.utime(self.finish(new) / "exit", (ended, ended))      # when it ended, on this clock
        said = self.tick(now=ended + 1)
        self.assertEqual(said[0], f"WARN tests/live.sh failed at "
                                  f"{new[:12]}:")
        self.assertEqual(self.tick(now=ended + 2), [])            # a first red waits for its retry
        self.assertEqual(self.handed, [])
        self.assertEqual(len(self.checks()), 1)                   # not before its backoff
        self.assertEqual(self.tick(now=ended + watch.RETRY_BACKOFF[0]), [
            f"checking agentkit at {new[:12]} with tests/live.sh"])
        ended += watch.RETRY_BACKOFF[0] + 100
        os.utime(self.finish(new) / "exit", (ended, ended))
        self.seat = False                                         # no seat at its prompt yet
        said = self.tick(now=ended + 1)
        self.assertEqual(said[0], f"WARN tests/live.sh failed at "
                                  f"{new[:12]}:")
        self.seat = True
        self.assertEqual(self.tick(now=ended + 2),                # its composer mark comes back
                         [f"handed agentkit's failed tests/live.sh at {new[:12]} back to fix"])
        (_, first, _), (key, line, typed) = self.handed
        self.assertEqual((line, typed), (first, {"line": first, "seat": 1}))
        self.assertEqual(key, str(self.origin))                   # agentkit's own repository
        self.assertIn(new[:12], line)
        self.assertIn(f"Output: {config.tilde(self.checks()[-1][1] / 'output')}.", line)
        fix = dict(started_at=time.time(), launched_session="acme", run_id="fix",
                   repo=str(self.clone), state="running")
        self.assertTrue(update.first_place(fix))
        self.assertEqual(self.tick(now=ended + 3), [])            # once
        self.assertEqual(len(self.handed), 2)
        for tries, wait in enumerate(watch.RETRY_BACKOFF[1:] + (3600,), start=2):
            self.assertEqual(self.tick(now=ended + wait - 1), [])
            self.assertEqual(len(self.checks()), tries)
            self.tick(now=ended + wait)
            ended += wait + 100
            os.utime(self.finish(new) / "exit", (ended, ended))
            self.assertEqual(len(self.checks()), tries + 1)
        self.assertEqual(len(self.handed), 2)                     # a retry is not handed again
        self.assertEqual((self.head(), self.count("installs")), (new, 1))
        (self.root / "red").unlink()
        third = self.merge("third")                               # a new commit is tried at once
        self.assertEqual(self.tick(now=ended + 1), [
            f"agentkit is live at {third[:12]}", f"checking agentkit at {third[:12]} with tests/live.sh"])
        self.assertFalse(update.first_place(fix))
        self.finish(third)
        self.assertEqual(self.tick(), [])

    def upgrade(self, live_passes):
        """`update.upgrade` of one harness with tests/live.sh beside it: the exit code, what it
        said, and the gates it ran."""
        (self.clone / "tests").mkdir()
        (self.clone / "tests" / "live.sh").write_text("#!/bin/sh\n")
        harness = {"name": "acme", "version": ["acme", "--version"],
                   "upgrade": ["acme", "upgrade"], "revert": ["acme", "install", "{version}"],
                   "env": {}, "cannot": ""}
        installed, ran = ["1.0.0"], []

        def step(cmd, fh, env=None, timeout=None, **_kw):
            ran.append(cmd)
            if cmd[0] == "bash":
                self.assertEqual((env["AGENTKIT_ACCEPTANCE_REQUIRED"], timeout),
                                 ("1", update.LIVE_CAP))
                self.assertIn("AK_LIVE_FAILED", env)    # where it writes the checks it failed
                return live_passes
            installed[0] = "1.0.0" if cmd[-1] == "1.0.0" else "2.0.0"
            return True

        out = io.StringIO()
        with patch.object(update, "step", side_effect=step), \
                patch.object(update, "version", side_effect=lambda h: installed[0]), \
                patch.object(update, "fresh_unavailable", return_value="fixture"), \
                redirect_stdout(out), redirect_stderr(out):
            code = update.upgrade([harness], {"acme": "1.0.0"})
        return code, out.getvalue(), [cmd[-1] for cmd in ran if cmd[0] == "bash"]

    def test_a_harness_upgrade_runs_it_and_reverts_on_its_failure(self):
        code, said, gates = self.upgrade(live_passes=False)
        self.assertEqual(code, 1, said)
        self.assertEqual(gates, [str(self.clone / "tests" / "live.sh")])
        self.assertIn("update: live FAILED", said)
        self.assertIn("acme: reverted, back on 1.0.0", said)

    def test_a_harness_upgrade_that_passes_it_keeps_the_new_release(self):
        code, said, gates = self.upgrade(live_passes=True)
        self.assertEqual(code, 0, said)
        self.assertEqual(len(gates), 1)
        self.assertIn("acme 1.0.0->2.0.0, live passed", said)


if __name__ == "__main__":
    unittest.main()
