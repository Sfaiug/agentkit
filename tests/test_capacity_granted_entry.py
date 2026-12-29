"""A waiter entering its pinned version acts only on the very slot it was granted (offline)."""

from contextlib import ExitStack
import itertools, json, os, subprocess, unittest
from pathlib import Path
from unittest.mock import patch

from test_capacity_pinned_return import REPLACEMENTS, PinnedReturn
from test_capacity_resume_owner import REPO, Replaced
from agentkit import config, gate, record, run, versions, waiter, watch

ENTER = versions.enter      # the real one: PinnedReturn records the pin in its place
TAKEN = {"lost birth": lambda s: s.update(process_identity=None), "still waiting": lambda s: s.update(slot_waiting=True),
         "queued again": lambda s: s.update(state="queued", slot_waiting=True, resume_from="interrupted"),
         "interrupted": lambda s: s.update(state="interrupted"), "other checkout": lambda s: s.update(ak_checkout=str(config.HOME / "other-ak")),
         "unreadable receipt": None, "linked receipt": None,
         # what a started run's loop reads, gone or broken
         "rounds gone": lambda s: s.pop("rounds"), "round history gone": lambda s: s.pop("round_summaries"),
         "null round history": lambda s: s.update(round_summaries=None), "executor gone": lambda s: s.pop("executor"),
         "broken depth": lambda s: s.update(run_depth=["acme"]), "broken birth time": lambda s: s.update(started_at="invalid")}
# where the version entered may meet a change: right after each of these returns
WINDOWS = {"drive": (run, "started_on"), "admission": (gate, "wait_for_slot"), "requeue": (record, "save_state"), "config": (config, "load"),
           "unit": (run, "own_unit"), "won": (gate.handback, "redress_seat")}   # its slot won and saved


class GrantedEntry(PinnedReturn):
    def setUp(self):
        super().setUp()
        argv = [str(REPO / "bin" / "ak"), "run", "resume", *self.argv]
        self.enterContext(patch.object(run.sys, "argv", argv))
        self.enterContext(patch.object(run.sys, "orig_argv", [run.sys.executable, *argv]))
        self.inherited, self.installed, pin = [], config.HOME / "installed-ak", config.HOME / "pinned-ak"
        self.installed.symlink_to(REPO)
        pin.symlink_to(REPO)    # a pin reached through a link enters, and is recorded as, the checkout it names
        self.saved = json.dumps({**json.loads(self.saved[0]), "ak_checkout": str(pin)}).encode(), *self.saved[1:]

    def work(self, *args, **kwargs):
        self.inherited.append(versions.GRANTED_ENV in os.environ)
        return super().work(*args, **kwargs)

    def entered(self, entry=None, **at):
        """The waiter wins its slot on the installed ak and execs into the version pinned for it, where
        `entry` runs before that version reads the receipt and each of `at` once in its window: what
        that version's resume returns."""
        self.path.is_symlink() and self.path.unlink()     # a link a case left is no receipt of the next
        clean = not any(p.is_dir() for p in self.target.iterdir())
        cached = getattr(self, "_granted_cache", None)
        if clean and cached and cached[0] == self.saved:
            env, after = cached[1]
            for path, data in zip((self.path, self.log_path, self.queue), after):
                if not path.exists() or path.read_bytes() != data:
                    path.write_bytes(data)
            (self.target / "result.md").unlink(missing_ok=True)
            self.seen = []
        else:
            execs = []
            with patch.object(config, "REPO", self.installed), patch.object(versions, "enter", ENTER), self.assertRaises(Replaced), \
                    patch.object(os, "execv", side_effect=lambda *_a: (execs.append(dict(os.environ)), (_ for _ in ()).throw(Replaced()))[1]):
                self.resume()
            env = execs[0]
            if clean:
                self._granted_cache = self.saved, (env, (self.path.read_bytes(), self.log_path.read_bytes(), self.queue.read_bytes()))
        with patch.dict(os.environ, env, clear=True), patch.object(os, "execv", side_effect=AssertionError("followed a pin")), \
                patch.object(run.host, "process_cgroup", return_value=f"/agentkit.slice/agentkit-run-{self.target.name}.scope"), \
                patch.object(run.gc, "systemctl", return_value=subprocess.CompletedProcess([], 0)) as self.unit, ExitStack() as hooks:
            for window, change in at.items():
                obj, name, left = *WINDOWS[window], [change]
                hooks.enter_context(patch.object(obj, name, side_effect=lambda *a, real=getattr(obj, name), left=left, **kw: (real(*a, **kw), left and left.pop()())[0]))
            entry and entry()
            versions.dispatch(["run", "resume", *self.argv])
            return run.cmd_resume(self.argv)

    def take(self, case):
        if case not in TAKEN:
            return super().take(case)
        if case == "unreadable receipt":
            self.path.write_text("{bad")
        elif case == "linked receipt":  # swapped for a link to a copy of it
            self.path.rename(borrowed := self.target / "borrowed.json")
            self.path.symlink_to(borrowed)
        else:
            with record.record(self.target) as state:
                TAKEN[case](state)
        self.seen.append((self.path.read_bytes(), self.log_path.read_bytes()))

    def test_a_slot_taken_before_its_version_acts_is_left_as_found(self):
        for window in ("entry", "drive", "admission"):
            for case in (*REPLACEMENTS, *TAKEN):
                with self.subTest(window=window, case=case):
                    taken = lambda: self.take(case)
                    self.assertEqual(self.entered(taken) if window == "entry" else self.entered(**{window: taken}), 1)
                    self.untouched(*self.seen[0])
                    # its unit is touched only once its slot was confirmed there
                    self.assertEqual((self.pins, self.unit.called), ([], window == "admission"))
                    self.enter.assert_not_called()

    def test_a_successor_queued_as_admission_fails_is_left_as_found(self):
        lock = config.RUNS / ".slots.lock"
        broken = {"config": lambda: os.environ.update(AK_MIN_FREE_MB="many"), "lock": lambda: (lock.unlink(), lock.mkdir())}
        def failing(fault, owner):    # queued in its place, or left its own, as the config admission reads breaks or its lock
            with record.record(self.target) as state:
                owner and state.update(state="queued", slot_waiting=True, resume_from="interrupted", **owner)
            broken[fault]()
            self.seen.append((self.path.read_bytes(), self.log_path.read_bytes()))
        for fault, asks_again in itertools.product(broken, (False, True)):
            with self.subTest(fault=fault, asks_again=asks_again):
                self.assertEqual(self.entered(self.member if asks_again else None, unit=lambda: failing(fault, self.other_owner)), 1)
                lock.is_dir() and lock.rmdir()
                self.untouched(*self.seen[0])
        won = lambda case=None: (case and self.take(case), (_ for _ in ()).throw(OSError("acme seat")))
        self.assertEqual(self.entered(self.member, won=lambda: won("broken birth time")), 1)    # nor, its slot won, one broken since
        self.untouched(*self.seen[0])
        # its own slot's failure is its own, before it won its slot or after, asking again
        for asks_again, at in ((False, dict(unit=lambda: failing("lock", None))), (True, dict(won=won))):
            self.assertEqual(self.entered(self.member if asks_again else None, **at), 2)
            lock.is_dir() and lock.rmdir()
            self.assertEqual((record.read_state(self.target)["state"], (self.target / "result.md").exists()), ("error", True))

    def test_another_birth_of_its_pid_takes_up_nothing(self):
        def reborn():   # the word, receipt and pid agree, but this process was born after the slot was won
            birth = record.process_owner()["process_identity"]
            self.enterContext(patch.object(run.host, "process_identity", return_value={**birth, "ticks": birth["ticks"] + 1}))
            self.seen.append((self.path.read_bytes(), self.log_path.read_bytes()))
        self.assertEqual(self.entered(reborn), 1)
        self.untouched(*self.seen[0])

    def test_its_own_slot_carries_on_in_the_same_pid_through_notes(self):
        now = float(self.counted.split()[1])

        def notes():    # its history kept as a record from before each gate kept its own (`roundloop.same_failure`)
            with record.record(self.target) as state:
                state.update(done_when_failure=[["test -f done", "file missing"]], notes=["Acme note"])
            [watch.note_freeze(self.target, frozen, now + i) for i, frozen in enumerate((True, False))]
        # no other writer lands between its unit's lookup and its weight
        self.assertEqual(self.entered(notes, unit=self.rival), 0)
        self.passed()
        self.assertEqual(([pin["ak_checkout"] for pin in self.pins], self.pins[0]["notes"], self.inherited), ([str(REPO)], ["Acme note"], [False, False]))

    def test_a_scratch_slot_that_held_no_base_reaches_its_loop(self):
        # as tests/test_capacity_stdout.py's do: only what the slot held when it left is asked of it
        self.saved = json.dumps({k: v for k, v in json.loads(self.saved[0]).items() if k != "base"}).encode(), *self.saved[1:]
        with patch.object(run, "loop", side_effect=Replaced) as loop, self.assertRaises(Replaced):
            self.entered()
        loop.assert_called_once()

    def member(self):   # let in as a delivery of its finished work, it holds no PASS that stands
        with record.record(self.target) as state:
            state.update(verdict="PASS", waiting_on={"line": ".merge-acme.lock", "joined": 1.0})
            (Path(state["worktree"]) / "done").write_text("ok\n")

    def test_leaving_its_landing_line_it_asks_again_as_its_own_launch(self):
        member, now = self.member, float(self.counted.split()[1])
        notes = lambda: [watch.note_freeze(self.target, frozen, now + i) for i, frozen in enumerate((True, False))]
        self.assertEqual(self.entered(member, config=notes, requeue=notes), 0)     # a freeze and thaw as it asks again
        state = record.read_state(self.target)
        self.assertEqual((state["state"], state["verdict"], state["pid"], "waiting_on" in state, state["thawed_at"], self.roles),
                         ("pass", "PASS", os.getpid(), False, now + 1, ["reviewer-scratch"]))
        self.roles.clear(), self.stops.clear(), [spy.reset_mock() for spy in (*self.spies, self.kills)]

        def successor():   # interrupted under a dead pid: an unguarded first poll would take it up
            with record.record(self.target) as state:
                state.update(state="interrupted", slot_waiting=False, pid=self.other_pid + 1)
            self.seen.append((self.path.read_bytes(), self.log_path.read_bytes()))
        # or queued under this pid, of another birth, epoch or pin, or no receipt of its own
        for case in ("successor", "same pid, other start ticks", "other slot start", "other checkout", "linked receipt"):
            with self.subTest(case=case):
                self.assertEqual(self.entered(member, requeue=successor if case == "successor" else lambda: self.take(case)), 1)
                self.untouched(*self.seen[0])
        self.assertTrue(self.path.is_symlink())

    def test_failing_it_never_reports_on_a_receipt_queued_again(self):
        def broken(case=None):
            case and self.take(case)
            raise config.Error("invalid saved configuration")
        # its stderr is its log: it says nothing in a slot taken since
        self.assertEqual(self.entered(config=lambda: broken("queued again")), 1)
        self.untouched(*self.seen[0])
        with self.assertRaisesRegex(config.Error, "invalid saved configuration"):    # its own slot's error is its own
            self.entered(config=broken)
        # so is one its loop meets once it took its slot up, as drive recorded it
        with patch.object(run, "loop", side_effect=config.Error("acme gone")), self.assertRaisesRegex(config.Error, "acme gone"):
            self.entered()
        self.assertEqual((record.read_state(self.target)["state"], (self.target / "result.md").exists()), ("error", True))

    def test_a_word_left_by_another_process_version_or_waiter_enters_nothing(self):
        held = run.grant(json.loads(self.saved[0]))
        word = lambda pid=os.getpid(), path=str(config.REPO), slot=held: json.dumps([pid, path, slot])
        for case, raw, waiting in (("own", word(), ""), ("other pid", word(os.getpid() + 1), ""), ("other checkout", word(path=str(REPO.parent)), ""),
                                   ("back from a waiter", word(), "1 2"), ("malformed", "[1", ""), ("no slot", word(slot=["acme"]), "")):
            with self.subTest(case=case), patch.dict(os.environ, {versions.GRANTED_ENV: raw, waiter.SLOT_WAIT_ENV: waiting}):
                self.assertEqual(versions.granted(pop=True), held if case == "own" else None)
                self.assertNotIn(versions.GRANTED_ENV, os.environ)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(GrantedEntry(n) for n in loader.getTestCaseNames(GrantedEntry) if n in vars(GrantedEntry))


if __name__ == "__main__":
    unittest.main(verbosity=2)
