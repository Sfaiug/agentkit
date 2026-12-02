"""A review of a pull request that none of its own reviewers can staff is refused, never parked.

No refill staffs a reviewer that is off, barred, gone or cannot run here, nor a list of none, so
the run ends on the refusal a task's launch gives (`staffing.run_refusal`) instead of waiting
`exhausted` on usage.  Until 2 Dec 2026 only a barred reviewer was refused, and an off one parked a
run nothing resumed: the tick continues no role whose own marks are all off
(`watch._continue_with`).  The refusal judges the list the run's pick reads, never its seat's
marks as edited since: a reviewer of its own that is only spent waits as ever.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, on
another author's pull request: reviewed with `beta-one`, the one reviewer marked, off in
`models_off`, and [defaults]' continue-with reviewers naming the healthy `acme-one`; or a queued
review of it resumed from the `acme` seat, whose record was edited since.
"""

import json
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig


def pull_request(home, codex_used=10, **settings):
    """(rig, url): another author's pull request, `acme-one` the worker and `beta-one` the
    reviewer, `beta-one`'s week at `codex_used`% and `acme-one`'s at 10%."""
    home.env.update({"GIT_ALLOW_PROTOCOL": "file",
                     "https_proxy": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9"})
    rig = Rig(home, files={"AGENTS.md": "---\nhealth: none\nusers: none\n---\n"})
    github = GitHub(home)
    github.grant(rig.slug, "WRITE")
    rig.branch("add-widget", {"widget.txt": "ok\n"})
    url = github.open_pr(rig, "add-widget", author="other-dev")
    akconfig.write(home, {"acme-one": "claude", "beta-one": "codex"},
                   workers=["acme-one"], reviewers=["beta-one"], **settings)
    for harness, fake in fakeadapter.install(home, claude="dead", codex="dead").items():
        week = {"name": "weekly", "used": codex_used if harness == "codex" else 10,
                "resets_at": int(time.time()) + 86400, "window_secs": 604800}
        fake.answer("usage", json.dumps({"meters": [week], "error": None}))
    return rig, url


class ReviewersOfItsOwn(unittest.TestCase):
    def test_a_review_whose_only_reviewer_is_off_ends_refused(self):
        with Home() as home:
            rig, url = pull_request(home, settings={"models_off": ["beta-one"]},
                                    extra='[defaults.continue_with]\nreviewers = ["acme-one"]')
            launched = home.ak("run", "--review-pr", url, cwd=rig.path, timeout=30)
            self.assertNotEqual(launched.code, 0, launched)
            states = [json.loads((run / "run.json").read_text()) for run in taskfile.runs(home)]
            self.assertEqual([state["state"] for state in states], ["error"],
                             [(state["state"], state.get("error")) for state in states])
            self.assertIn("beta-one", states[0]["error"])

    def test_a_queued_review_judges_its_own_reviewers_not_its_seats_edited_since(self):
        # spent, its own waits whatever the seat holds now; none of its own, a healthy one there
        # staffs nothing
        for saved, used, seat, ending in ((["beta-one"], 100, ["beta-one", "beta-one"], "exhausted"),
                                          ([], 10, ["beta-one"], "error")):
            with self.subTest(saved=saved), Home() as home:
                rig, url = pull_request(home, codex_used=used)
                home.write(".agentkit/state/session-acme.json",
                           {"orchestrator": "acme-one", "workers": ["acme-one"],
                            "reviewers": seat})
                run = home.path / ".agentkit" / "runs" / "queued-review"
                run.mkdir(parents=True)
                (run / "log.txt").touch()
                (run / "run.json").write_text(json.dumps({
                    "run_id": run.name, "state": "queued", "slot_waiting": True, "verdict": None,
                    "launched_session": "acme", "workers": ["acme-one"], "reviewers": saved,
                    "review_pr": url, "own_pr": False, "policy": {"review_rounds": 3},
                    "launch_opts": {"--review-pr": url, "--no-merge": True}}))
                resumed = home.ak("run", "resume", run.name, cwd=rig.path, timeout=30,
                                  env={"AGENTKIT_SESSION": "acme"})
                state = json.loads((run / "run.json").read_text())
                self.assertNotEqual(resumed.code, 0, resumed)
                self.assertEqual(state["state"], ending, state.get("error"))
                self.assertEqual(bool(state.get("quota_dry")), ending == "exhausted", state)


if __name__ == "__main__":
    unittest.main()
