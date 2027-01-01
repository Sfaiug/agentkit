"""A closed seat counts only the hand-backs still waiting for it, whoever closed it.

`handback_pending` outlives delivery, so a closed seat's row counts with `handback.waits`: an
ending already handed back (`handed_back` at or after `finished_at`) is no longer waiting,
whatever flag it kept.  Offline: a temporary HOME, no tmux.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, handback, job as jobs, orch, watch  # noqa: E402

SEAT = "acme-api"
CLOSED = "session closed by the owner: reopen it from past sessions"


def ended(name, **marks):
    return (config.RUNS / name, {"state": "pass", "verdict": "PASS", "launched_session": SEAT,
                                 "finished_at": 9000, "handback_pending": "fix-api: PASS",
                                 **marks})


class ClosedSeatCountsWaitingHandbacks(Sandbox):
    def reason(self, records, closes=orch.mark_owner_closed):
        closes(SEAT)
        found = watch.session_state(SEAT, now=10000, session={"name": SEAT, "exited": True},
                                    number=3, records=records, live={}, harness=None,
                                    auth_out={}, gh_out={}, token_out=None, previous={})
        return found["word"], found["reason"]

    def setUp(self):
        super().setUp()
        self.heard = [ended(f"fix-api-{n}", handed_back=9100, reported=True) for n in range(3)]

    def test_handed_back_endings_are_not_waiting(self):
        self.assertEqual(self.reason(self.heard), ("idle", CLOSED))

    def test_one_still_waiting_is_counted_alone(self):
        waiting = ended("fix-api-3", handed_back=False, reported=False)
        queued = ended("fix-api-4", handed_back=False, reported=False,
                       handback_typed={"message_id": "offer"})
        self.assertTrue(handback.waits(waiting[1]))
        self.assertTrue(watch.unheard([queued]))
        self.assertEqual(self.reason(self.heard + [waiting, queued]),
                         ("idle", f"{CLOSED} · 2 hand-backs waiting"))
        self.assertEqual(self.reason([waiting]), ("idle", f"{CLOSED} · 1 hand-back waiting"))

    def test_one_that_closed_on_its_own_counts_them_as_well(self):
        waiting = ended("fix-api-3", handed_back=False, reported=False)
        for records, count in (self.heard, ""), ([*self.heard, waiting], " · 1 hand-back waiting"):
            self.assertEqual(self.reason(records, closes=lambda _seat: None)[1],
                             f"session closed: press 3 to reopen{count}")

    def test_a_job_s_result_waits_too_and_its_open_wait_leaves_it_closed(self):
        (config.JOBS / "ship").mkdir(parents=True)
        jobs.save_job(config.JOBS / "ship", {"job_id": "ship", "seat": SEAT, "tasks": [],
                                             "handback_pending": "job ship: done"})
        watch.seat_write(SEAT, wait={"kind": "until", "on": "the review", "until": "2099-01-01",
                                     "at": 9000})
        self.assertEqual(self.reason(self.heard), ("idle", f"{CLOSED} · 1 hand-back waiting"))
        # A merged run awaiting its live check also leaves an owner-closed seat idle with its
        # waiting hand-backs visible, while a pane that died on its own still waits on the check.
        live = ended("fix-api-live", merged=True, repo=str(config.CODE / "acme"),
                     finished_at=9950, handed_back=9960, reported=True,
                     health={"command": "true"})
        self.assertEqual(self.reason([*self.heard, live]),
                         ("idle", f"{CLOSED} · 1 hand-back waiting"))
        watch.seat_write(SEAT, closed_by_owner=None, stopped_at=None, wait=None)
        dead = watch.session_state(SEAT, now=10000, session={"name": SEAT, "exited": True},
                                   number=3, records=[*self.heard, live], live={}, harness=None,
                                   auth_out={}, gh_out={}, token_out=None, previous={})
        self.assertEqual(dead["word"], "working")
        self.assertIn("waiting on the live check", dead["reason"])


if __name__ == "__main__":
    unittest.main()
