"""A run continuing on its continue-with marks parks before each fix round; a tick takes it back.

Black-box: a run on beta-one continued off acme-one, or acme-two, parks as its first review fails,
off acme-two as round one is built too (test_key_a_run_parks_before_a_review_its_reviewers_left);
a tick has acme-one build round two, or acme-two review it, else beta-one fixes it on its session,
parking no second time.  A run with nothing continued never parks."""

import shlex
import shutil
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import boxable
from test_key_a_parked_run_goes_back_to_its_main_marks import left
from test_key_a_run_continues_with_its_continue_with_marks import (MODELS, TABLE, launch, seat,
                                                                   staged)
from test_key_exhausted_resume import SPENT, record, tick, wait_for
from test_key_fixer_continues import FIX, PROVEN

BETA = {"orchestrator": "acme-one", "workers": ["beta-one"], "reviewers": ["beta-one"]}


def signed_out(fake):
    """`fake`'s harness signed out, and the line a turn runs to sign it back in."""
    answers = fake.dir / f"{fake.harness}.answers"
    signed_in = answers.with_name(f"{fake.harness}.signed-in")
    shutil.copy(answers, signed_in)
    fake.answer("auth", "signed out", 1)
    new = f"{answers}.new"
    return f"{shlex.join(['cp', str(signed_in), new])} && {shlex.join(['mv', new, str(answers)])}"


def roles(fake):
    return [run["role"] for run in fake.runs()]


def verdicts(state):
    return [each["verdict"] for each in state["round_summaries"]]


class Round:
    """Seat fix-api's run on `held`, parked as beta-one refuses its first turn, `marks` continued,
    acme used `used`; read after `parks` ticks and one more, beta's turns after its refused one
    `turns(back)`, `back` signs acme in, the harnesses' after its first review `claude`, `codex`."""
    used, held, marks, claude, codex = 10, BETA, {"workers": ["acme-one"]}, "pass", (FIX, "pass")
    parks = 1

    @classmethod
    def turns(cls, back):
        return "work", {**PROVEN, "sh": back}, *cls.codex

    @classmethod
    def setUpClass(cls):
        staged(cls, {"claude": cls.used, "codex": 10}, claude="pass",
               codex={"final": f"{SPENT} Try again at {{in 3}}.", "exit": 1})
        akconfig.write(cls.home, {**MODELS, "beta-two": "codex"}, workers=["acme-one"],
                       reviewers=["beta-one"], extra=TABLE)
        cls.directory, moment = launch(cls, "Add retry file", "fix-api", cls.held), time.time() + 4
        left(cls.directory, **cls.marks)
        seat(cls, "fix-api", {**cls.held, **cls.marks})     # ak rebinds a run, never its seat
        wait_for(lambda: time.time() > moment, "reached the moment named", bound=60)
        back = signed_out(cls.fakes["claude"])
        cls.fakes["claude"].behave(cls.claude)
        cls.fakes["codex"].behave(*cls.turns(back))
        for _ in range(cls.parks):
            tick(cls.home)
        cls.waiting, cls.acme = record(cls.directory), roles(cls.fakes["claude"])
        cls.begun = (cls.directory / "round-2").exists()
        cls.out, cls.state = tick(cls.home), record(cls.directory)

    def parks_before_round_two(self, why):
        self.assertEqual((self.waiting["state"], self.waiting["executor"]),
                         ("exhausted", "beta-one"))
        self.assertEqual(verdicts(self.waiting), ["FAIL"])
        self.assertIn(why, self.waiting["error"])
        self.assertFalse(self.begun)
        self.assertEqual(self.acme, [])


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class Builders(Round, unittest.TestCase):
    claude, codex = FIX, ("pass",)

    def test_acme_one_back_the_run_parks_before_round_two(self):
        self.parks_before_round_two("workers wait to go back to acme-one")

    def test_after_a_tick_acme_one_builds_round_two(self):
        why = "workers go back to acme-one: one of them can run again"
        self.assertIn(f"resumed {self.directory.name}: {why}", self.out.splitlines())
        self.assertEqual((self.state["state"], self.state["executor"], self.state["workers"]),
                         ("pass", "acme-one", ["acme-one"]))
        self.assertFalse(self.state["continued"])
        self.assertEqual(verdicts(self.state), ["FAIL", "PASS"])
        self.assertEqual(roles(self.fakes["claude"]), ["fixer"])


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class Spent(Round, unittest.TestCase):
    used = 100

    def test_acme_one_spent_the_run_parks_before_round_two_all_the_same(self):
        self.parks_before_round_two("workers wait to go back to acme-one")

    def test_after_a_tick_beta_one_fixes_round_two_on_its_own_session_parking_no_more(self):
        self.assertEqual(self.out.count(f"resumed {self.directory.name}"), 1)
        self.assertEqual((self.state["state"], self.state["executor"], self.state["workers"]),
                         ("pass", "beta-one", ["beta-one"]))
        self.assertEqual(verdicts(self.state), ["FAIL", "PASS"])
        self.assertEqual(self.state["continued"], {"workers": ["acme-one"]})
        fixes = [run["argv"][5:] for run in self.fakes["codex"].runs() if run["role"] == "fixer"]
        self.assertEqual(fixes, [[self.waiting["exec_session"]]])
        self.assertEqual(roles(self.fakes["claude"]), [])


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class Reviewers(Round, unittest.TestCase):
    held, marks = {**BETA, "reviewers": ["beta-two"]}, {"reviewers": ["acme-two"]}
    parks = 2   # the first before round one's review, acme-two still signed out

    def test_acme_two_back_the_run_parks_before_round_two(self):
        self.parks_before_round_two("reviewers wait to go back to acme-two")

    def test_after_a_tick_acme_two_reviews_round_two_built_by_beta_one_on_its_session(self):
        why = "reviewers go back to acme-two: one of them can run again"
        self.assertIn(f"resumed {self.directory.name}: {why}", self.out.splitlines())
        self.assertEqual((self.state["state"], self.state["reviewers"],
                          self.state["review"]["reviewer"], self.state["executor"]),
                         ("pass", ["acme-two"], "acme-two", "beta-one"))
        self.assertFalse(self.state["continued"])
        codex = self.fakes["codex"].runs()
        self.assertEqual(roles(self.fakes["codex"]), ["executor", "executor", "reviewer", "fixer"])
        self.assertEqual(codex[-1]["argv"][5:], [self.waiting["exec_session"]])
        self.assertEqual(roles(self.fakes["claude"]), ["reviewer"])


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class Unmoved(Round, unittest.TestCase):
    marks = {}

    def test_with_nothing_continued_round_two_is_built_with_no_park(self):
        self.assertEqual([self.waiting["state"], *verdicts(self.waiting)], ["pass", "FAIL", "PASS"])
        self.assertNotIn("back_round", self.waiting)


if __name__ == "__main__":
    unittest.main()
