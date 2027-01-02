"""A disputed finding gets a different reviewer when the run has one."""

import json
from pathlib import Path
import unittest

from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig


MODELS = {"writer": "claude", "colleague": "claude", "first": "codex",
          "unnamed": {"harness": "codex", "model": "default"},
          "alias": {"harness": "codex", "model": "first", "effort": "low"},
          "paid": {"harness": "muse", "mode": "payg"},
          "second": "muse", "third": "codex"}
FIX = {**fakeadapter.DISPUTE, "write": {"extra.txt": "fixed\n"}, "commit": "Fix another file"}


class DisputeChoice(unittest.TestCase):
    def deliver(self, reviewers, *, pin=None, second="concede", rebind=None):
        home = Home()
        self.addCleanup(home.close)
        rig = Rig(home, "widgets")
        workers = ["writer", "second"]
        akconfig.write(home, MODELS, workers=workers, reviewers=reviewers)
        adapters = fakeadapter.install(home, claude=["work", FIX], codex=["fail", "concede"],
                                       muse=second)
        task = taskfile.write(home, rig.path, goal="Keep retry.txt.",
                              front={"rounds": 1 if rebind else 2})
        flags = ["--review", pin] if pin else []
        done = home.ak("run", str(task), "--no-merge", *flags, timeout=300)
        if rebind:
            self.assertEqual(done.code, 1, done.out + done.err)
            akconfig.write(home, {**MODELS, **rebind}, workers=workers, reviewers=reviewers)
            done = home.ak("run", "resume", taskfile.only_run(home).name, "--rounds", "2", timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        state = json.loads((taskfile.only_run(home) / "run.json").read_text())
        self.assertEqual([row["verdict"] for row in state["round_summaries"]], ["FAIL", "PASS"])
        self.assertEqual([call["role"] for call in adapters["claude"].runs()], ["executor", "fixer"])
        self.assertIn("not a defect", state["disputes"][0])
        self.assertEqual(state["reviewer"], state["review"]["reviewer"])
        return state["reviewer"], adapters["codex"].runs(), adapters["muse"].runs()

    def test_an_alias_of_the_first_reviewer_gives_way_to_a_fresh_review_of_the_whole_change(self):
        reviewer, first, second = self.deliver(["first", "alias", "second"])
        self.assertEqual(reviewer, "second")
        self.assertEqual([call["argv"][0] for call in first], ["first"])
        call, = second
        self.assertEqual(call["argv"][5:], [])
        prompt = Path(call["argv"][3]).read_text()
        for text in ("Keep retry.txt.", "## Diff", "+hello", "## Fix delta", "+fixed",
                     "## Disputes", "fixture defect", "not a defect", "$ true", "[exit 0]"):
            self.assertIn(text, prompt)

    def test_no_alternative_after_writer_lab_and_usage_exclusions(self):
        reviewer, first, second = self.deliver(["first", "alias", "writer", "colleague", "paid"])
        self.assertEqual(reviewer, "first")
        self.assertEqual(second, [])
        self.assertEqual(first[1]["argv"][5:], ["sid-codex-1"])

    def test_a_harness_default_leaves_the_previous_model_unknown(self):
        reviewer, first, second = self.deliver(["unnamed", "second"])
        self.assertEqual(reviewer, "unnamed")
        self.assertEqual([call["argv"][0] for call in first], ["default", "default"])
        self.assertEqual(second, [])

    def test_a_different_model_now_under_the_old_name_keeps_the_ordinary_assignment(self):
        reviewer, first, second = self.deliver(
            ["first", "second"], rebind={"first": {"harness": "codex", "model": "other"}})
        self.assertEqual(reviewer, "first")
        self.assertEqual([call["argv"][0] for call in first], ["first", "other"])
        self.assertEqual(second, [])

    def test_the_previous_model_is_still_the_same_under_the_alias_on_resume(self):
        # The old name now points to a payg model outside the draw, leaving its alias first.
        reviewer, first, second = self.deliver(["first", "alias", "second"],
                                               rebind={"first": MODELS["paid"]})
        self.assertEqual(reviewer, "second")
        self.assertEqual([call["argv"][0] for call in first + second], ["first", "second"])

    def test_an_explicit_reviewer_outside_the_ordinary_draw_stays(self):
        reviewer, first, second = self.deliver(None, pin="first")
        self.assertEqual(reviewer, "first")
        self.assertEqual(second, [])
        self.assertEqual(first[1]["argv"][5:], ["sid-codex-1"])

    def test_an_explicit_run_keeps_its_ordinary_pick_even_after_the_pin_failed(self):
        reviewer, first, second = self.deliver(["second", "first", "third"], pin="second", second="dead")
        self.assertEqual(reviewer, "first")
        self.assertEqual([call["argv"][0] for call in second], ["second"])
        self.assertEqual([call["argv"][0] for call in first], ["first", "first"])
        self.assertEqual(first[1]["argv"][5:], ["sid-codex-1"])

    def test_the_fallback_can_return_to_the_first_reviewer_even_with_a_third_ready(self):
        reviewer, first, second = self.deliver(["first", "second", "third"], second="dead")
        self.assertEqual(reviewer, "first")
        self.assertEqual([call["argv"][0] for call in second], ["second"])
        self.assertEqual([call["argv"][0] for call in first], ["first", "first"])
        self.assertEqual(first[1]["argv"][5:], [])

    def test_who_builds_a_retry_is_heard_by_another_reviewer_shown_what_was_first_proven(self):
        home = Home()
        self.addCleanup(home.close)
        rig = Rig(home, "widgets")
        akconfig.write(home, MODELS, workers=["writer"], reviewers=["first", "second"])
        adapters = fakeadapter.install(home, claude=["work", FIX], codex=["fail", "concede"], muse="concede")
        sent_back = None
        for title, code in ("Keep it", 1), ("Keep it again", 0):
            task = taskfile.write(home, rig.path, title, goal="Keep retry.txt.", front={
                "rounds": 1, **({"from": sent_back["branch"]} if sent_back else {})})
            done = home.ak("run", str(task), "--no-merge", timeout=300)
            self.assertEqual(done.code, code, done.out + done.err)
            sent_back = sent_back or json.loads((taskfile.only_run(home) / "run.json").read_text())
        self.assertEqual([call["argv"][0] for call in adapters["codex"].runs()], ["first"])
        call, = adapters["muse"].runs()
        shown = Path(call["argv"][3]).read_text().split("## What earlier reviews proved with a disputed finding's command")[1]
        self.assertRegex(shown, rf"fixture defect.*\n.*\n  Commit {sent_back['reviewed_sha']}:\n  \[exit 1\]\n  \n  Base ")


if __name__ == "__main__":
    unittest.main()
