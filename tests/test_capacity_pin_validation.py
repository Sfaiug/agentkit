"""A returning resume pins its version only for a granted slot whose receipt still reads as one (offline)."""

import json, subprocess, unittest
from unittest.mock import patch

from test_capacity_pinned_return import PinnedReturn
from agentkit import config, record, run, watch

# what a write since admission may leave beside the slot's own fields, its worker started or not
BROKEN = {"null round history": lambda s: s.update(round_summaries=None), "unreadable rounds": lambda s: s.update(rounds="x"),
          "null rounds": lambda s: s.update(rounds=None), "scalar check history": lambda s: s.update(done_when_failure="x"),
          "flat check history of no rows": lambda s: s.update(done_when_failure=[None]),
          "flat check history of no command": lambda s: s.update(done_when_failure=[[None, "file missing"]]),
          "check history of no last line": lambda s: s.update(done_when_failure={"every": [["test -f done", {"line": "file missing"}]]}),
          "replaced pin": lambda s: s.update(ak_checkout=str(config.HOME / "other-ak")),
          "changed workspace kind": lambda s: s.update(scratch=False),
          "pending launch": lambda s: s.update(launch_pending=True),
          "float start ticks": lambda s: s["process_identity"].update(ticks=float(s["process_identity"]["ticks"])),
          "float pid": lambda s: s.update(pid=float(s["pid"])), "numeric wait flag": lambda s: s.update(slot_waiting=0)}
STARTED = {"dropped worktree": lambda s: s.update(worktree=None), "other worktree": lambda s: s.update(worktree=s["worktree"] + "-other")}


class PinValidation(PinnedReturn):
    def setUp(self):
        super().setUp()
        self.queued = json.loads(self.saved[0])

    def prepare(self, *missing, **fields):
        state = {k: v for k, v in self.queued.items() if k not in missing}
        self.saved = json.dumps({**state, **fields}).encode(), *self.saved[1:]

    def change(self, damage):
        if damage:
            with record.recovery_lock(self.target):     # a record block skips a value equal to its own
                damage(state := record.read_state(self.target))
                record.save_state(self.target, state)
        self.seen.append((self.path.read_bytes(), self.log_path.read_bytes()))

    def refused(self, damage=None):
        result = self.resume(granted=lambda: self.change(damage), failure=config.Error("cannot check out ak"))
        self.assertEqual((self.obtained, self.pins), ([], []))
        self.assertEqual(result, 1)
        self.untouched(*self.seen[0])

    def test_a_slot_broken_before_its_pin_is_left_as_found(self):
        for started, cases in ((True, {**BROKEN, **STARTED}), (False, BROKEN)):
            if not started:
                self.prepare("rounds", "round_summaries", worktree=None)
            for case, damage in cases.items():
                with self.subTest(started=started, case=case):
                    self.refused(damage)

    def test_an_old_omission_cannot_hide_a_new_one(self):
        optional = ("round_summaries", "base", "executor", "reviewer")
        fields = ("rounds", *optional)
        # A scratch resume needs rounds to reach admission. A first launch can lack them too.
        for worktree, omissions in ((self.queued["worktree"], optional), (None, fields)):
            for missing in (None, *omissions):
                self.prepare(missing, worktree=worktree)
                for lost in fields:
                    if lost == missing:
                        continue
                    with self.subTest(started=bool(worktree), missing=missing, lost=lost):
                        self.refused(lambda s: s.pop(lost))

    def test_a_scratch_grant_without_base_keeps_its_report_fields(self):
        self.prepare("base")
        for key in ("verdict", "findings"):
            with self.subTest(lost=key):
                self.refused(lambda s: s.pop(key))

    def test_a_project_grant_keeps_its_checkout(self):
        repo = self.queued["worktree"]
        subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
        self.prepare(scratch=False, repo=repo, branch="main", base="main", target="main", base_sha="a" * 40)
        for key in ("repo", "branch", "base", "base_sha", "target"):
            for value in (None, "other"):
                with self.subTest(key=key, value=value):
                    self.refused(lambda s: s.update({key: value}))
            with self.subTest(lost=key):
                self.refused(lambda s: s.pop(key))
        with self.assertRaisesRegex(config.Error, "cannot check out ak"):
            self.resume(failure=config.Error("cannot check out ak"))
        self.assertIn("cannot check out ak", (self.target / "result.md").read_text())

    def test_an_unstarted_grant_keeps_its_repository_or_pr(self):
        for key, original, other in (("repo", str(config.HOME / "acme"), str(config.HOME / "other")),
                                     ("review_pr", "https://github.com/acme/demo/pull/1", "https://github.com/acme/demo/pull/2")):
            with self.subTest(key=key), patch.object(run, "judge_queued", return_value=False):
                self.prepare(worktree=None, scratch=False, **{key: original})
                self.refused(lambda s: s.update({key: other}))

    def test_a_malformed_pin_is_refused_even_when_unchanged(self):
        for pin in (1234, ["acme"]):
            with self.subTest(pin=pin):
                self.prepare(ak_checkout=pin)
                self.refused()

    def test_an_unstarted_slot_needs_no_round_history(self):
        self.prepare("rounds", "round_summaries", worktree=None)
        self.assertEqual(self.resume(), 0)
        self.passed()
        self.enter.assert_called_once_with(config.REPO, granted=None)

    def test_an_unstarted_slot_is_pinned_through_notes_and_legacy_history(self):
        # a record from before each gate kept its own holds a flat history
        self.prepare("rounds", "round_summaries", worktree=None, done_when_failure=[["test -f done", "file missing"]])
        now = float(self.counted.split()[1])

        def notes():
            with record.record(self.target) as state:
                state["notes"] = ["Acme note"]
            watch.note_freeze(self.target, True, now)
            watch.note_freeze(self.target, False, now + 1)

        self.assertEqual(self.resume(granted=notes, obtaining=self.rival), 0)
        self.passed()
        self.assertEqual(self.pins[0]["notes"], ["Acme note"])
        self.assertEqual([(pin["ak_checkout"], pin["worktree"], pin["thawed_at"]) for pin in self.pins], [(str(config.REPO), None, now + 1)])


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(PinValidation(n) for n in loader.getTestCaseNames(PinValidation) if n in vars(PinValidation))


if __name__ == "__main__":
    unittest.main(verbosity=2)
