"""`ak orch project` shows what is in flight on the checkout, whatever each seat is filed under.

A seat filed under another project that has a going run on this checkout is listed with what
that run changes and its plan lines written on this checkout, never its other lines; a run of a
seat filed here that works on another checkout changes nothing here; a going run launched from
no seat is listed by its id.  One look at ~/code files every seat and run.
Offline: invented checkouts, seat records, plans and runs under a temporary HOME.
"""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import Sandbox, parses
from agentkit import config, orch, parsed, plan, transitions
from agentkit import record as run_record

TASK = "---\nfiles: {}\n---\n# t\n"


class InFlightByRepo(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {config.SESSION_ENV: "fix-api"}))
        self.acme, self.bramble = config.CODE / "acme", config.CODE / "bramble"
        for checkout in (self.acme, self.bramble):
            (checkout / ".git").mkdir(parents=True)
        for seat, repo in (("fix-api", None), ("design", self.acme), ("growth", self.bramble)):
            config.save_session(self.cfg, seat, "fable", ["opus"],
                                {"cwd": str(config.CODE), "repo": str(repo) if repo else None})
        # a line names its checkout by path and root commit; these checkouts have no commits
        self.stack.enter_context(patch.object(plan, "place", side_effect=lambda seat, project: (
            Path(project.replace("~", str(Path.home()))) if "/" in project else None)))

    def add_run(self, name, seat, repo, files="", **state):
        directory = config.RUNS / name
        directory.mkdir(parents=True)
        if files:
            (directory / "task.md").write_text(TASK.format(files))
        run_record.save_state(directory, {"run_id": name, "launched_session": seat,
                                          "repo": str(repo), "state": "queued", **state})

    def project(self, checkout):
        with patch.dict(os.environ, {"COLUMNS": "80"}), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(orch.main(["project", checkout]), 0)
        return out.getvalue().splitlines()

    def line(self, what, checkout):
        return f"- [ ] {what} · check: `true` · {checkout} · written 2026-10-15 12:00\n"

    def test_shows_review_followups_before_the_first_edit(self):
        review = {"text": "src/widget.py:32 - wrong size - clips\nQuote:\nwidth = 1",
                  "place": "old.py:8", "check": "python3 tests/widget.py"}
        self.add_run("r1", "growth", self.acme, followup=review)
        self.add_run("r2", "growth", self.acme, followup={"text": "app/core.py:19 - missing width"})
        self.add_run("r3", "growth", self.acme, followup={"text": "app/core.py:19 - wrong width"})
        self.add_run("r4", None, self.acme, followup={"text": "a  b/c:d.py:7 - size\n$ test -f a"})
        self.assertEqual(self.project("acme"), [
            "filed fix-api under acme", "in flight on acme, plan around it:",
            "  growth", "    review follow-ups: app/core.py:19, src/widget.py:32",
            "  run r4", "    review follow-ups: a  b/c:d.py:7"])

    def test_only_going_review_sites_here_by_other_seats_are_shown(self):
        review = {"text": "app.py:3 - wrong size"}
        self.add_run("own", "fix-api", self.acme, followup=review)
        self.add_run("away", "design", self.bramble, followup=review)
        self.add_run("ended", "design", self.acme, followup=review, state="pass")
        self.add_run("smoke", "design", self.acme, followup=review,
                     task=str(config.TMP / "smoke-test" / "task.md"))
        self.add_run("repair", "design", self.acme, followup=review, repair={"command": "make"})
        self.add_run("split", "design", self.acme, followup=review, split_suite="make")
        self.add_run("tidy", "design", self.acme, followup=review, tidy_suite="make")
        for n, bad in enumerate([None, "bad", [], {"place": "old.py:1"}, {"text": []},
                                 {"text": ""}, {"text": "   "}, {"text": "a.py:1"},
                                 {"text": "a.py:0 - issue"}, {"text": "a.py:1 - "},
                                 {"text": "a.py:1 trailing prose"}, {"text": "issue - no site"},
                                 {"text": "no site\nQuote:\na.py:1 - quoted"},
                                 {"text": "/a.py:2 - absolute"}, {"text": "../a.py:2 - outside"},
                                 {"text": "a:5b.py:3 - ambiguous"}, {"text": "a\tb:4 - tab"},
                                 {"text": "a\x1b[31mb:4 - escape"}]):
            self.add_run(f"bad-{n}", "design", self.acme, followup=bad)
        self.assertEqual(self.project("acme"),
                         ["filed fix-api under acme", "nothing else in flight on acme"])

    def test_shows_a_flaky_test_repair_before_its_first_edit(self):
        repair = {"command": "tests/a.py", "flaky": 123.5}
        self.add_run("r1", "growth", self.acme, repair=repair)
        self.add_run("r2", None, self.acme, repair=dict(repair, flaky=True))
        self.assertEqual(self.project("acme"), [
            "filed fix-api under acme", "in flight on acme, plan around it:",
            "  growth", "    repairing flaky tests: tests/a.py",
            "  run r2", "    repairing flaky tests: tests/a.py"])
        for name in ("r1", "r2"):
            directory = config.RUNS / name
            run_record.save_state(directory, dict(run_record.read_state(directory), state="pass"))
        self.assertEqual(self.project("acme"),
                         ["filed fix-api under acme", "nothing else in flight on acme"])

    def test_only_flaky_repairs_here_by_other_seats_name_tests(self):
        repair = {"command": "tests/a.py", "flaky": 1}
        self.add_run("own", "fix-api", self.acme, repair=repair)
        self.add_run("away", "design", self.bramble, repair=repair)
        self.add_run("smoke", "design", self.acme, repair=repair,
                     task=str(config.TMP / "smoke-test" / "task.md"))
        self.add_run("ordinary", "design", self.acme, "util.py",
                     repair={"command": "python3 tests/a.py"})
        for n, bad in enumerate(["broken", {"flaky": 1}, dict(repair, command=[]),
                                 dict(repair, command=" "), dict(repair, command="a\nb"),
                                 dict(repair, flaky="1"), dict(repair, flaky=10**400),
                                 dict(repair, flaky=0), dict(repair, flaky=-1),
                                 dict(repair, revert=True)]):
            self.add_run(f"bad-{n}", "design", self.acme, repair=bad)
        self.assertEqual(self.project("acme"), [
            "filed fix-api under acme", "in flight on acme, plan around it:",
            "  design", "    changing: util.py"])

    def test_a_seat_filed_elsewhere_with_a_run_here_is_listed(self):
        config.plan_path("growth").write_text(self.line("removed model loads", self.acme)
                                              + self.line("growth page", self.bramble))
        self.add_run("r1", "growth", self.acme, "config.py")
        self.assertEqual(orch.in_flight("fix-api", self.acme),
                         [("growth", [self.line("removed model loads", self.acme)[6:].strip()],
                           {"config.py"}, set(), set())])

    def test_finished_runs_stay_compact_until_they_return(self):
        self.stack.enter_context(patch.dict(parsed._KEPT, clear=True))
        self.stack.enter_context(patch.object(parsed, "FRESH", 0))
        self.add_run("r1", "growth", self.acme, "config.py")
        directory = config.RUNS / "r1"
        state = run_record.read_state(directory)
        run_record.save_state(directory, dict(state, state="pass"))
        run_record.prewarm_unended()
        with parses() as read:
            self.assertEqual(orch.in_flight("fix-api", self.acme), [])
            self.assertEqual(read, [])
        run_record.save_state(directory, dict(state, state="error", error_retry_at=1))
        with patch.object(transitions, "tick_admission", return_value=False):
            self.assertEqual(orch.in_flight("fix-api", self.acme), [])
        with patch.object(transitions, "tick_admission", return_value=True):
            self.assertEqual(orch.in_flight("fix-api", self.acme),
                             [("growth", [], {"config.py"}, set(), set())])

    def test_a_run_on_another_checkout_changes_nothing_here(self):
        self.add_run("r1", "design", self.bramble, "landing.py")
        self.assertEqual(orch.in_flight("fix-api", self.acme), [])

    def test_a_run_launched_from_no_seat_is_listed_by_its_id(self):
        self.add_run("r1", None, self.acme, "app.py")
        self.assertEqual(self.project("acme"), [
            "filed fix-api under acme",
            "in flight on acme, plan around it:",
            "  run r1",
            "    changing: app.py",
        ])

    def test_one_look_at_the_checkouts_files_every_seat_and_run(self):
        # a look for each, asking git about every checkout there, took 18 s on a host with 50
        # seats and 5,000 runs
        for n in range(4):
            self.add_run(f"r{n}", "design", self.acme, f"f{n}.py")
        looks, listed = [], orch.listed
        with patch.object(orch, "listed", lambda: looks.append(1) or listed()):
            lines = self.project("acme")
        self.assertEqual(looks, [1])
        self.assertEqual(lines, [
            "filed fix-api under acme", "in flight on acme, plan around it:",
            "  design", "    changing: f0.py, f1.py, f2.py, f3.py"])

    def test_anonymous_run_keeps_a_similarly_named_seats_plan_separate(self):
        config.save_session(self.cfg, "run-r1", "fable", ["opus"],
                            {"cwd": str(config.CODE), "repo": str(self.acme)})
        line = self.line("seat only", self.acme)
        config.plan_path("run-r1").write_text(line)
        self.add_run("r1", None, self.acme, "app.py")
        self.assertEqual(orch.in_flight("fix-api", self.acme), [
            ("run r1", [], {"app.py"}, set(), set()),
            ("run-r1", [line[6:].strip()], set(), set(), set()),
        ])


if __name__ == "__main__":
    unittest.main(verbosity=2)
