"""Lines ak typed that a harness drew late, joined in one composer, are still ak's and get sent.

On 22 Oct a seat drew a run's hand-back line only after the next line ak typed there: neither
mark's pass found its own line alone, so neither pressed Enter, and the row showed the joined
text as the owner's unsent words for 16 hours.  fixtures.seats' throwaway seat, its pane and
tmux faked: no tmux server or real harness.
"""

import io
from contextlib import redirect_stdout
import unittest
from unittest.mock import patch

from fixtures.seats import SEAT, Seats
from agentkit import config, job as jobs, watch

FIRST = "run 20261022-1750-acme-parser ended PASS, merged. Decide the next step."
SECOND = "run 20261022-1740-acme-docs ended PASS, merged; your wait is over."
OWNER = "and also look at the login page"


class HeldLineIsSent(Seats):
    def setUp(self):
        super().setUp()
        self.undrawn = []

    def tmux(self, *args, **kwargs):
        """The harness takes keys at once and draws them late, when `draw` says."""
        if args[0] == "send-keys" and "-l" in args:
            self.typed.append(args[-1])
            self.undrawn.append(args[-1])
            return 0, ""
        if args[0] == "send-keys":
            self.keys.append(args[-1])
        return super().tmux(*args, **kwargs)

    def draw(self, *texts):
        self.pane = self.base.replace(self.empty, "❯ " + "".join(texts) + "\n")
        self.undrawn.clear()

    def type(self, line, **kwargs):
        return watch.type_at_prompt(self.seat, line, lambda _: None, cfg=self.cfg, **kwargs)

    def unsent(self):
        found = watch.live_state(self.seat, "claude", pane=self.pane, cfg=self.cfg)
        return watch.unsent(SEAT, "claude", found, self.seat, self.cfg)

    def test_two_lines_drawn_joined_get_one_enter_and_both_read_delivered(self):
        self.keys, marks = [], []
        self.assertFalse(self.type(FIRST, receipt=marks.append))
        self.assertEqual(self.keys, [], "the first line's Enter waits: its composer reads empty")
        self.assertEqual(self.unsent(), "")
        self.assertFalse(self.type(SECOND, receipt=marks.append))
        self.assertEqual(self.typed, [FIRST, SECOND])
        self.assertEqual(self.keys, [])
        self.draw(*self.undrawn)
        self.assertEqual(watch.live_state(self.seat, "claude", pane=self.pane,
                                          cfg=self.cfg)["state"], "draft")
        self.assertEqual(self.unsent(), "")
        self.assertFalse(self.type(FIRST, typed=marks[0]))
        self.assertEqual(self.keys, ["Enter"])
        self.assertEqual(self.pane, self.base)
        self.assertEqual(self.unsent(), "")
        self.assertTrue(self.type(SECOND, typed=marks[1]))
        self.assertTrue(self.type(FIRST, typed=marks[0]))
        self.assertEqual(self.keys, ["Enter"])
        self.assertEqual(self.typed, [FIRST, SECOND])

    def test_owner_text_joined_to_aks_line_is_neither_sent_nor_hidden(self):
        for texts in ((FIRST, OWNER), (OWNER, FIRST), (FIRST, OWNER, SECOND)):
            with self.subTest(texts=[text[:12] for text in texts]):
                self.pane, self.keys, marks = self.base, [], []
                self.assertFalse(self.type(FIRST, receipt=marks.append))
                if SECOND in texts:
                    self.assertFalse(self.type(SECOND, receipt=marks.append))
                self.draw(*texts)
                for mark in marks:
                    self.assertFalse(self.type(mark["line"], typed=mark))
                self.assertEqual(self.keys, [])
                shown = self.unsent()
                self.assertTrue(shown and " ".join("".join(texts).split()).startswith(shown))

    def test_owner_text_above_a_cropped_composer_keeps_aks_lines_back(self):
        parts = [f"acme notice segment {at:02d}." for at in range(13)]
        first, second = "".join(parts[:6]), "".join(parts[6:])
        self.keys, marks = [], []
        for line in (first, second):
            self.assertFalse(self.type(line, receipt=marks.append))
        self.pane = self.base.replace(self.empty, "❯ " + OWNER + "\n" + "\n".join(parts) + "\n")
        self.assertFalse(self.type(first, typed=marks[0]))
        self.assertEqual(self.keys, [])

    def test_owner_drafts_ak_only_matches_in_part_still_show_unsent(self):
        for earlier, draft in ((watch.ACCOUNT_LINE, "Continue that turn and finish it;\n  do not "
                                                    "start over."),
                               ("acme result " * 90, "[Pasted text #2]")):
            with self.subTest(draft=draft[:12]):
                self.pane, self.keys = self.base, []
                self.assertFalse(self.type(earlier))
                self.draw(draft)
                self.assertEqual(self.unsent(), " ".join(draft.split()))

    def test_withdrawn_job(self):
        withdrawn = "job job-withdrawn: a.md: BLOCKED: fix needed. Result: x. Decide the next step."
        current = "job job-current: all 1 tasks finished. Result: y. Decide the next step."
        jobs_root = self.root / ".agentkit" / "jobs"
        jobs_root.mkdir(parents=True, exist_ok=True)
        with patch.object(config, "JOBS", jobs_root):
            withdrawn_dir = config.JOBS / "job-withdrawn"
            withdrawn_dir.mkdir()
            jobs.save_job(withdrawn_dir, {
                "job_id": "job-withdrawn", "seat": SEAT, "finished_at": 9990,
                "tasks": [{"name": "a.md", "state": "blocked", "run_id": "run-acme"}],
                "handback_pending": withdrawn,
            })
            self.keys = []
            with patch.object(jobs, "save_job", side_effect=OSError("disk full")):
                jobs.deliver_job_handbacks(lambda _: None)
            self.assertEqual(self.keys, [])
            self.assertEqual(self.undrawn, [withdrawn])
            self.assertNotIn("handback_typed", jobs.read_job(withdrawn_dir))

            jobs.answer_job_line({"run_id": "run-acme"})
            self.assertEqual(jobs.read_job(withdrawn_dir)["card_sent"]["kind"], "resumed")
            self.draw(*self.undrawn)
            draft = self.pane
            watch.finish_own_lines(self.cfg, lambda _: None)
            self.assertEqual(self.keys, [])
            self.assertEqual(self.pane, draft)

            # A withdrawn job receipt joined with a later line makes the whole group ineligible.
            self.pane = self.base
            self.assertFalse(self.type(SECOND))
            self.draw(withdrawn, *self.undrawn)
            joined = self.pane
            watch.finish_own_lines(self.cfg, lambda _: None)
            self.assertEqual(self.keys, [])
            self.assertEqual(self.pane, joined)

            # Control: a still-current delayed job line with its saved mark gets its Enter.
            self.pane, self.keys = self.base, []
            current_dir = config.JOBS / "job-current"
            current_dir.mkdir()
            jobs.save_job(current_dir, {
                "job_id": "job-current", "seat": SEAT, "finished_at": 9995,
                "tasks": [], "handback_pending": current,
            })
            jobs.deliver_job_handbacks(lambda _: None)
            self.assertEqual(self.keys, [])
            self.assertEqual(jobs.read_job(current_dir)["handback_typed"]["line"], current)
            self.draw(*self.undrawn)
            watch.finish_own_lines(self.cfg, lambda _: None)
            self.assertEqual(self.keys, ["Enter"])
            self.assertEqual(self.pane, self.base)

    def test_job_receipt_eligibility(self):
        jobs_root = self.root / ".agentkit" / "jobs"
        jobs_root.mkdir(parents=True, exist_ok=True)
        real_save = jobs.save_job

        def fail_typed(job_dir, job):
            if "handback_typed" in job:
                raise OSError("disk full")
            real_save(job_dir, job)

        with patch.object(config, "JOBS", jobs_root):
            # Launcher path tags its receipt and keeps the tag even when saving handback_typed fails.
            launch_dir = config.JOBS / "job-launch"
            launch_dir.mkdir()
            self.keys = []
            with patch.object(jobs, "save_job", side_effect=fail_typed), \
                    redirect_stdout(io.StringIO()):
                jobs.run_job_loop({}, launch_dir, {
                    "job_id": "job-launch", "seat": SEAT,
                    "tasks": [{"name": "a.md", "state": "blocked", "run_id": "run-launch",
                               "after": [], "verdict_line": "a.md: BLOCKED: needs input"}],
                })
            self.assertEqual(self.keys, [])
            self.assertEqual(len(self.undrawn), 1)
            jobs.answer_job_line({"run_id": "run-launch"})
            self.draw(*self.undrawn)
            draft = self.pane
            watch.finish_own_lines(self.cfg, lambda _: None)
            self.assertEqual(self.keys, [])
            self.assertEqual(self.pane, draft)

            # Removed, unreadable, replaced, unmarked, handed-back, and older-untagged fallback.
            for case in ("removed", "unreadable", "replaced", "unmarked",
                         "handed_back", "fallback_blocked"):
                with self.subTest(case=case):
                    case_jobs = self.root / ".agentkit" / f"jobs-{case}"
                    case_jobs.mkdir(parents=True, exist_ok=True)
                    with patch.object(config, "JOBS", case_jobs):
                        self.pane, self.keys = self.base, []
                        line = f"job job-{case}: all 1 tasks finished. Result: z. Decide the next step."
                        if case == "fallback_blocked":
                            self.assertFalse(self.type(line))
                            self.undrawn.clear()
                        job_dir = config.JOBS / f"job-{case}"
                        job_dir.mkdir()
                        record = {"job_id": f"job-{case}", "seat": SEAT, "finished_at": 9991,
                                  "tasks": [], "handback_pending": line}
                        jobs.save_job(job_dir, record)
                        if case == "unmarked":
                            with patch.object(jobs, "save_job", side_effect=OSError("disk full")):
                                jobs.deliver_job_handbacks(lambda _: None)
                        else:
                            jobs.deliver_job_handbacks(lambda _: None)
                        self.assertEqual(self.keys, [])
                        if case == "removed":
                            (job_dir / "job.json").unlink()
                        elif case == "unreadable":
                            (job_dir / "job.json").write_text("{corrupt")
                        elif case == "replaced":
                            jobs.save_job(job_dir, {**jobs.read_job(job_dir), "finished_at": 9999})
                        elif case == "handed_back":
                            jobs.save_job(job_dir, {"job_id": f"job-{case}", "seat": SEAT,
                                                    "finished_at": 9991, "tasks": [],
                                                    "card_sent": {"kind": "handback", "at": 9991}})
                        elif case == "fallback_blocked":
                            jobs.save_job(job_dir, {"job_id": f"job-{case}", "seat": SEAT,
                                                    "finished_at": 9991, "tasks": [],
                                                    "card_sent": {"kind": "resumed", "at": 9991}})
                        self.draw(*self.undrawn)
                        draft = self.pane
                        watch.finish_own_lines(self.cfg, lambda _: None)
                        if case == "handed_back":
                            self.assertEqual(self.keys, ["Enter"])
                            self.assertEqual(self.pane, self.base)
                        else:
                            self.assertEqual(self.keys, [])
                            self.assertEqual(self.pane, draft)

            # Untagged receipt remains eligible.
            self.pane, self.keys = self.base, []
            self.assertFalse(self.type(FIRST))
            self.draw(*self.undrawn)
            watch.finish_own_lines(self.cfg, lambda _: None)
            self.assertEqual(self.keys, ["Enter"])
            self.assertEqual(self.pane, self.base)


if __name__ == "__main__":
    unittest.main(verbosity=2)
