"""A run waiting for usage resumes on its role's continue-with marks.

The owner, 1 Dec 2026: "I want the following main models, but if out of usage, then continue
with the following model/s".  A seat builds with acme-one, reviews with beta-one, and continues
with beta-one building and acme-two reviewing.  With acme-one's window spent, a run of it parks
for a builder and the tick rebinds its builders to beta-one and resumes it there; a run of a seat
with no table, or whose continue-with builder is spent too, stays parked as before, a run of no
seat continues with [defaults.continue_with]'s, and a run whose reviewers follow its builders
keeps them, so it waits for acme-one.  With acme-one's window open a run builds on it, and with
beta-one refusing its review the tick rebinds its reviewers to acme-two, whatever became of its
builder.  A role continued goes back to the marks it left, before anything else, once one of them
can run (tests/test_key_a_parked_run_goes_back_to_its_main_marks.py).  A job's run the tick
leaves to its job (tests/test_key_a_job_s_run_continues_on_continue_with_marks.py); a role whose
seat has no record or whose own marks a launch is refused on, removed or gone, is never rebound.  A
`continue_with` naming a model twice is refused as `workers` naming one twice is.  Marks its seat
was given since come first of all and are its own from then on (the owner, 22 Dec 2026, of a seat
whose reviewer was out: "make it have the same models as the other sessions, so it can also
continue").  Black-box, spent windows staged as tests/test_key_exhausted_resume.py stages them.
"""

import json
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import boxable, Home
from fixtures.akseat import PLAN_LINE
from fixtures.gitrig import Rig
from test_key_exhausted_resume import (OFFLINE, SPENT, WAITING, WEEK, record, tick, wait_for,
                                       workspaces)
from test_key_fixer_continues import FIX, PROVEN

MODELS = {"acme-one": "claude", "acme-two": "claude", "beta-one": "codex"}
SEAT = {"orchestrator": "acme-one", "workers": ["acme-one"], "reviewers": ["beta-one"],
        "continue_with": {"workers": ["beta-one"], "reviewers": ["acme-two"]}}
BARE = {key: value for key, value in SEAT.items() if key != "continue_with"}
FOLLOW = {"orchestrator": "acme-one", "workers": ["acme-one"],
          "continue_with": {"workers": ["beta-one"]}}
TABLE = '[defaults.continue_with]\nworkers = ["beta-one"]\n'


def staged(case, used, **turns):
    """A Home whose acme models (claude) and beta-one (codex) have `used` of their week."""
    case.home = home = Home()
    case.addClassCleanup(home.close)
    home.env.update(OFFLINE)
    case.rig = Rig(home, "widgets")
    akconfig.write(home, MODELS, workers=["acme-one"], reviewers=["beta-one"], extra=TABLE)
    case.fakes = fakeadapter.install(home, **turns)
    for harness, share in used.items():
        week = {"name": "weekly", "used": share, "resets_at": int(time.time()) + 86400,
                "window_secs": WEEK}
        case.fakes[harness].answer("usage", json.dumps({"meters": [week], "error": None}))
    return home


def seat(case, name, held):
    # stopped, so a run's ending asks the owner rather than reopen it on a fake harness
    case.home.write(f".agentkit/state/seat-{name}.json", {"stopped_at": 1})
    case.home.write(f".agentkit/state/session-{name}.json",
                    {**held, "cwd": str(case.rig.path), "created": 1})
    case.home.write(f".agentkit/state/plan-{name}.md", PLAN_LINE + "\n")


def launch(case, title, name=None, held=SEAT):
    """The directory of a run of `title` launched from seat `name` holding `held`, or from none."""
    if name:
        seat(case, name, held)
    before = set(taskfile.runs(case.home))
    case.home.ak("run", str(taskfile.write(case.home, case.rig.path, title)), "--no-merge",
                 env={"AGENTKIT_SESSION": name} if name else {}, timeout=300)
    return (set(taskfile.runs(case.home)) - before).pop()


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class Builders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        staged(cls, {"claude": 100, "codex": 10}, claude="work", codex="work")
        cls.runs = [launch(cls, "Add retry file", "fix-api"),
                    launch(cls, "Add notes file", "fix-ui", BARE),
                    launch(cls, "Add todo file", "fix-db",
                           {**SEAT, "continue_with": {"workers": ["acme-two"]}}),
                    launch(cls, "Add more file"),
                    launch(cls, "Add docs file", "fix-docs", FOLLOW)]
        cls.parked = [record(run) for run in cls.runs]
        cls.out = tick(cls.home)
        for run in cls.runs[::3]:
            wait_for(lambda: record(run).get("state") not in WAITING, "ended the resumed run")
        cls.after = [record(run) for run in cls.runs]

    def test_with_acme_one_spent_each_parks_for_a_builder(self):
        self.assertEqual([state["state"] for state in self.parked], ["exhausted"] * 5)

    def test_the_tick_builds_it_on_its_seat_s_continue_with_marks(self):
        run, state = self.runs[0], self.after[0]
        why = "workers continue with beta-one: none of acme-one can run now"
        self.assertIn(f"resumed {run.name}: {why}", self.out.splitlines())
        self.assertEqual((state["state"], state["executor"]), ("pass", "beta-one"))
        self.assertEqual((state["workers"], state["reviewers"]), (["beta-one"], ["beta-one"]))
        self.assertIn(state["worktree"], workspaces(self.fakes["codex"]))
        self.assertIn(why, (run / "log.txt").read_text())

    def test_a_run_of_no_seat_continues_with_the_defaults_marks(self):
        state = self.after[3]
        self.assertEqual((state["state"], state["executor"]), ("pass", "beta-one"))
        self.assertEqual(state["workers"], ["beta-one"])

    def test_with_no_table_or_its_marks_spent_too_it_stays_parked(self):
        for run, state in zip(self.runs[1:3], self.after[1:3]):
            self.assertEqual((state["state"], state["workers"]), ("exhausted", ["acme-one"]))
            self.assertNotIn(f"resumed {run.name}", self.out)
            self.assertNotIn(state["worktree"], workspaces(self.fakes["codex"]))

    def test_reviewers_that_follow_its_builders_stay_acme_one_so_it_waits(self):
        run, state = self.runs[4], self.after[4]
        self.assertEqual((state["state"], state["workers"]), ("exhausted", ["acme-one"]))
        self.assertNotIn("reviewers", state)
        self.assertNotIn(f"resumed {run.name}", self.out)
        self.assertNotIn(state["worktree"], workspaces(self.fakes["codex"]))


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class Reviewers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        back = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 86400))
        staged(cls, {"claude": 10, "codex": 10}, claude="work",
               codex={"final": f"{SPENT} Try again at {back}.", "exit": 1})
        cls.directory = launch(cls, "Add retry file", "fix-api")
        cls.parked = record(cls.directory)
        cls.out = tick(cls.home)
        wait_for(lambda: record(cls.directory).get("state") not in WAITING,
                 "ended the resumed run")
        cls.state = record(cls.directory)

    def test_with_acme_one_s_usage_it_builds_on_it_never_on_beta_one(self):
        self.assertEqual((self.parked["state"], self.parked["executor"]),
                         ("exhausted", "acme-one"))
        self.assertEqual([each["role"] for each in self.fakes["codex"].runs()], ["reviewer"])
        self.assertEqual(self.state["workers"], ["acme-one"])

    def test_parked_for_a_reviewer_it_is_reviewed_by_the_seat_s_continue_with_reviewer(self):
        self.assertIn(f"resumed {self.directory.name}: reviewers continue with acme-two: none "
                      "of beta-one can run now", self.out.splitlines())
        self.assertEqual((self.state["state"], self.state["reviewers"]), ("pass", ["acme-two"]))
        self.assertEqual(self.state["review"]["reviewer"], "acme-two")


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class Replaced(unittest.TestCase):
    def test_its_seat_s_reviewer_replaced_while_it_waits_reviews_it_and_is_its_own(self):
        back = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 86400))
        staged(self, {"claude": 10, "codex": 10}, claude="work",
               codex={"final": f"{SPENT} Try again at {back}.", "exit": 1})
        run = launch(self, "Add retry file", "fix-api", BARE)
        seat(self, "fix-api", {**BARE, "reviewers": ["acme-two"]})
        self.assertIn(f"resumed {run.name}: reviewers are now acme-two, as its session is marked",
                      tick(self.home).splitlines())
        wait_for(lambda: record(run).get("state") not in WAITING, "ended the resumed run")
        state = record(run)
        self.assertEqual((state["state"], state["reviewers"], state["review"]["reviewer"]),
                         ("pass", ["acme-two"], "acme-two"))
        self.assertFalse(state["continued"])
        self.assertIn("reviewers are now acme-two, as its session is marked",
                      (run / "log.txt").read_text())

    def test_parked_for_review_it_takes_its_seat_s_new_builders_for_later_rounds(self):
        back = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 86400))
        staged(self, {"claude": 10, "codex": 10}, claude=["work", PROVEN, FIX, "pass"],
               codex={"final": f"{SPENT} Try again at {back}.", "exit": 1})
        run = launch(self, "Add retry file", "fix-api", BARE)
        seat(self, "fix-api", {**BARE, "workers": ["acme-two"], "reviewers": ["acme-two"]})
        self.assertIn(f"resumed {run.name}: workers are now acme-two, as its session is marked; "
                      "reviewers are now acme-two, as its session is marked",
                      tick(self.home).splitlines())
        wait_for(lambda: record(run).get("state") not in WAITING, "ended the resumed run")
        state = record(run)
        turns = [(each["role"], each["argv"][0]) for each in self.fakes["claude"].runs()]
        self.assertEqual((state["state"], state["workers"], state["reviewers"]),
                         ("pass", ["acme-two"], ["acme-two"]), turns)
        self.assertEqual(turns, [("executor", "acme-one"), ("reviewer", "acme-two"),
                                 ("fixer", "acme-two"), ("reviewer", "acme-two")])

    def test_parked_again_after_review_rebind_it_hands_over_to_its_new_builders(self):
        back = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 86400))
        staged(self, {"claude": 10, "codex": 10}, claude=["work", PROVEN, FIX, "pass"],
               codex={"final": f"{SPENT} Try again at {back}.", "exit": 1})
        run = launch(self, "Add retry file", "fix-api", SEAT)
        seat(self, "fix-api", {**SEAT, "workers": ["acme-two"]})
        said = []
        for _ in range(3):
            said += [line for line in tick(self.home).splitlines() if run.name in line]
            wait_for(lambda: record(run).get("state") not in ("queued", "running"), "stopped", 30)
            if record(run)["state"] == "pass":
                break
        state = record(run)
        turns = [(each["role"], each["argv"][0]) for each in self.fakes["claude"].runs()]
        self.assertEqual((state["state"], state["executor"], state["workers"]),
                         ("pass", "acme-two", ["acme-two"]), (said, turns))
        self.assertEqual(turns, [("executor", "acme-one"), ("reviewer", "acme-two"),
                                 ("fixer", "acme-two"), ("reviewer", "acme-two")])


class Staged(unittest.TestCase):
    """Runs of seat fix-api parked as tests/test_key_exhausted_resume.py's OwnPrParked parks its
    own, read by one dry tick: the acme models with room, beta-one spent, beta-two removed from
    the config, beta-gone of a provider gone.  The seat builds with beta-one and continues with
    it, then acme-one, and reviews and continues reviewing with acme-two; seat fix-ui is SEAT;
    [defaults] continues building with acme-one."""

    @classmethod
    def setUpClass(cls):
        home = staged(cls, {"claude": 10, "codex": 100}, claude="pass", codex="pass")
        akconfig.write(home, MODELS, workers=["acme-one"], reviewers=["beta-one"],
                       extra=TABLE.replace("beta-one", "acme-one") + '[models.beta-gone]\n'
                       'harness = "codex"\nprovider = "gone"\nmodel = "x"\neffort = "high"\n')
        seat(cls, "fix-api", {**SEAT, "workers": ["beta-one"], "reviewers": ["acme-two"],
                              "continue_with": {"workers": ["beta-one", "acme-one"],
                                                "reviewers": ["acme-two"]}})
        seat(cls, "fix-ui", SEAT)
        seat(cls, "fix-removed", {**SEAT, "workers": ["beta-two"]})
        seat(cls, "fix-rev-gone", {"orchestrator": "acme-one", "workers": ["acme-two"],
                                   "reviewers": ["beta-two"]})
        seat(cls, "fix-same-spare", {"orchestrator": "acme-one",
                                     "workers": ["acme-two", "beta-two"],
                                     "reviewers": ["acme-two"]})
        seat(cls, "fix-follow", {"orchestrator": "acme-one", "workers": ["acme-one"]})
        seat(cls, "fix-norev", {"orchestrator": "acme-one", "workers": ["acme-one"],
                                "reviewers": []})
        seat(cls, "fix-wide", {"orchestrator": "acme-one", "workers": ["acme-one", "beta-one"],
                               "reviewers": ["acme-two"]})
        ui = {"launched_session": "fix-ui"}
        built = {"executor": "acme-one", "workers": ["acme-one"], **ui}
        runs = {"continued": {"continued": {"workers": ["acme-one"]}}, "own": {},
                "both-continued": {"reviewers": ["beta-one"], "continued": {
                    "workers": ["acme-one"], "reviewers": ["acme-two"]}},
                "of-a-job": {"job_id": "w"}, "of-a-gone-seat": {"launched_session": "fix-gone"},
                "of-no-seat": {"launched_session": None},
                "beside-a-removed-spare": {"workers": ["beta-one", "beta-two"]},
                "beside-a-gone-mark": {"workers": ["beta-two", "beta-gone"], "executor": None},
                "reviewer-spent": {**built, "reviewers": ["beta-one"]},
                "built-by-a-removed-one": {"step": "reviewer", "executor": "beta-two",
                                           "workers": ["beta-two"], "reviewers": ["beta-one"],
                                           "review_pending": {"round": 1},
                                           "launched_session": "fix-removed"},
                "all-reviewers-gone": {"step": "reviewer", "executor": "acme-two",
                                       "workers": ["acme-two"], "reviewers": ["beta-two"],
                                       "review_pending": {"round": 1},
                                       "launched_session": "fix-rev-gone"},
                "same-removed-spare": {"executor": "acme-two",
                                       "workers": ["acme-two", "beta-two"],
                                       "reviewers": ["acme-two"],
                                       "launched_session": "fix-same-spare"},
                "builder-replaced": ui, "main-taken-off": {"continued": {"reviewers": ["beta-one"]}},
                "follow-replaced": {"launched_session": "fix-follow", "reviewers": None},
                "follow-review-replaced": {"step": "reviewer", "executor": "beta-one",
                                           "workers": ["beta-one"], "reviewers": None,
                                           "review_pending": {"round": 1},
                                           "launched_session": "fix-follow"},
                "reviewers-off-seat": {"launched_session": "fix-norev", "executor": "acme-one",
                                       "workers": ["acme-one"], "reviewers": ["beta-one"]},
                "review-with-spent-back": {"step": "reviewer", "executor": "beta-one",
                                           "workers": ["beta-one"], "reviewers": ["acme-two"],
                                           "continued": {"workers": ["beta-one"]},
                                           "review_pending": {"round": 1}},
                "saved-builder-kept": {"launched_session": "fix-wide", "executor": "acme-one",
                                       "workers": ["acme-one"], "reviewers": ["beta-one"]},
                "review-off-run": {"launched_session": "fix-wide", "reviewers": []},
                "review-rounds-zero": {"executor": "acme-one", "workers": ["acme-one"],
                                       "reviewers": ["beta-one"], "policy": {"review_rounds": 0}},
                "reviewer-removed": {**built, "reviewers": ["beta-two"],
                                     "review_pending": {"round": 1}}}
        for name, held in runs.items():
            data = {"run_id": f"20261201-0000-{name}", "state": "exhausted", "quota_dry": True,
                    "step": "executor", "executor": "beta-one", "worktree": str(home.path),
                    "workers": ["beta-one"], "reviewers": ["acme-two"],
                    "launched_session": "fix-api", **held}
            if data["reviewers"] is None:
                del data["reviewers"]
            home.write(f".agentkit/runs/20261201-0000-{name}/run.json", data)
        home.ak("usage")       # a dry tick reads the windows `ak usage` keeps
        cls.out = home.ak("watch", "--dry-run").out

    def test_a_role_continued_goes_back_to_the_marks_it_left_once_one_can_run(self):
        self.assertIn("would resume 20261201-0000-continued: workers go back to acme-one: one of "
                      "them can run again", self.out.splitlines())
        self.assertIn("would resume 20261201-0000-own: workers continue with acme-one: none of "
                      "beta-one can run now", self.out.splitlines())

    def test_its_seat_s_marks_since_come_first_where_one_can_run(self):
        lines = self.out.splitlines()
        self.assertIn("would resume 20261201-0000-builder-replaced: workers are now acme-one, as "
                      "its session is marked", lines)
        self.assertIn("would resume 20261201-0000-main-taken-off: workers continue with acme-one: "
                      "none of beta-one can run now; reviewers are now acme-two, as its session is "
                      "marked", lines)
        self.assertIn("would resume 20261201-0000-follow-replaced: workers are now acme-one, as "
                      "its session is marked; reviewers are now acme-one, as its session is "
                      "marked", lines)
        self.assertIn("would resume 20261201-0000-follow-review-replaced: workers are now "
                      "acme-one, as its session is marked; reviewers are now acme-one, as its "
                      "session is marked", lines)
        self.assertIn("would resume 20261201-0000-saved-builder-kept: workers are now acme-one, "
                      "beta-one, as its session is marked; reviewers are now acme-two, as its "
                      "session is marked", lines)
        self.assertIn("would resume 20261201-0000-review-off-run: workers are now acme-one, "
                      "beta-one, as its session is marked", lines)
        self.assertIn("would resume 20261201-0000-review-rounds-zero: anthropic window refilled",
                      lines)
        self.assertIn("would resume 20261201-0000-same-removed-spare: anthropic window refilled",
                      lines)
        self.assertIn("would resume 20261201-0000-of-no-seat: workers continue with acme-one: "
                      "none of beta-one can run now", lines)
        self.assertIn("would resume 20261201-0000-review-with-spent-back: reviewer acme-two "
                      "eligible again", lines)
        self.assertNotIn("20261201-0000-reviewers-off-seat", self.out)
        self.assertNotIn("20261201-0000-all-reviewers-gone", self.out)

    def test_both_roles_continued_go_back_together(self):
        self.assertIn("would resume 20261201-0000-both-continued: workers go back to acme-one: "
                      "one of them can run again; reviewers go back to acme-two: one of them can "
                      "run again", self.out.splitlines())

    def test_a_spent_builder_continues_beside_a_removed_spare(self):
        self.assertIn("would resume 20261201-0000-beside-a-removed-spare: workers continue with "
                      "acme-one: none of beta-one, beta-two can run now", self.out.splitlines())

    def test_a_spent_reviewer_continues_beside_a_builder_with_room_or_one_now_removed(self):
        for name in ("reviewer-spent", "built-by-a-removed-one"):
            self.assertIn(f"would resume 20261201-0000-{name}: reviewers continue with acme-two: "
                          "none of beta-one can run now", self.out.splitlines())

    def test_a_job_s_run_a_seat_with_no_record_s_and_one_a_launch_refuses_wait_as_on_main(self):
        for name in ("of-a-job", "of-a-gone-seat", "reviewer-removed", "beside-a-gone-mark"):
            self.assertNotIn(f"20261201-0000-{name}", self.out)  # nor a warning of it


class Refused(unittest.TestCase):
    def test_a_continue_with_naming_a_model_twice_is_refused_as_workers_naming_one_twice(self):
        with Home() as home:
            akconfig.write(home, MODELS, workers=["acme-one", "acme-one"])
            workers = home.ak("usage")
            akconfig.write(home, MODELS, extra=TABLE.replace('"]', '", "beta-one"]'))
            table = home.ak("usage")
        self.assertNotEqual(workers.code, 0, workers.out)
        self.assertEqual(table.code, workers.code, table.out + table.err)
        self.assertIn("continue_with", table.err)


if __name__ == "__main__":
    unittest.main()
