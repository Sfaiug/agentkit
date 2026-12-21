"""Lines ak typed that a harness drew late, joined in one composer, are still ak's and get sent.

On 22 Oct a seat drew a run's hand-back line only after the next line ak typed there: neither
mark's pass found its own line alone, so neither pressed Enter, and the row showed the joined
text as the owner's unsent words for 16 hours.  fixtures.seats' throwaway seat, its pane and
tmux faked: no tmux server or real harness.
"""

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from fixtures.seats import SEAT, Seats
from agentkit import config, job as jobs, orch, watch

FIRST = "run 20261022-1750-acme-parser ended PASS, merged. Decide the next step."
SECOND = "run 20261022-1740-acme-docs ended PASS, merged; your wait is over."
OWNER = "and also look at the login page"


def fail_publication(*, times=None, seen=None, on_fail=None):
    replace = Path.replace
    count = 0

    def publish(path, target):
        nonlocal count
        if path.name == "job.tmp":
            try:
                marked = "handback_typed" in json.loads(path.read_text())
            except (OSError, ValueError):
                marked = True
            if marked:
                count += 1
                if seen is not None:
                    seen.append((path, target))
                if times is None or count <= times:
                    if on_fail is not None:
                        on_fail(path, target)
                    raise OSError("cannot publish job receipt")
        return replace(path, target)

    return patch.object(Path, "replace", publish)


class HeldLineIsSent(Seats):
    def setUp(self):
        super().setUp()
        self.keys, self.undrawn = [], []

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
        marks = []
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
        marks = []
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

    def finish_held(self, *, sent):
        """Run `finish_own_lines` and verify both literal and non-literal keys plus the draft."""
        draft, before = self.pane, list(self.typed)
        watch.finish_own_lines(self.cfg, lambda _: None)
        self.assertEqual((self.keys, self.undrawn, self.typed, self.pane),
                         (["Enter"] if sent else [], [], before, self.base if sent else draft))

    def jobs_home(self, name="jobs"):
        root = self.root / ".agentkit" / name
        root.mkdir(parents=True, exist_ok=True)
        return patch.object(config, "JOBS", root)

    def test_prepare_job_mark(self):
        self.enterContext(self.jobs_home())
        directory = config.JOBS / "job-acme"
        directory.mkdir()
        tmp = directory / "job.tmp"
        write = Path.write_text
        attempts = []

        def full(path, text, *args, **kwargs):
            if path == tmp and "handback_typed" in (job := json.loads(text)):
                attempts.append(job)
                path = Path("/dev/full")
            return write(path, text, *args, **kwargs)

        def tick():
            jobs.deliver_job_handbacks(lambda _: None)

        with patch.object(Path, "write_text", full), redirect_stdout(io.StringIO()):
            jobs.run_job_loop({}, directory, {"job_id": directory.name, "seat": SEAT, "tasks": []})
            pending = jobs.read_job(directory)
            line = pending["handback_pending"]
            self.assertNotIn("handback_typed", pending)
            tick()
        mark = {"line": line, "seat": self.seat["created"]}
        self.assertEqual(attempts, [dict(pending, handback_typed=mark)] * 2)
        self.assertEqual(jobs.read_job(directory), pending)
        self.assertEqual((self.typed, self.keys, self.receipts()), ([], [], []))

        drafted = []

        def draw_on_stage(path, text, *args, **kwargs):
            written = write(path, text, *args, **kwargs)
            if path == tmp and "handback_typed" in json.loads(text):
                drafted.append(True)
                self.draw(OWNER)
            return written

        (directory / "job.json").unlink()
        with patch.object(Path, "write_text", draw_on_stage), redirect_stdout(io.StringIO()):
            jobs.run_job_loop({}, directory, {"job_id": directory.name, "seat": SEAT, "tasks": []})
            pending = jobs.read_job(directory)
            self.assertEqual(pending["handback_pending"], line)
            self.assertNotIn("handback_typed", pending)
            self.assertNotIn("card_sent", pending)
            self.assertEqual(drafted, [True])
            self.assertFalse(tmp.exists())
            self.assertIn(OWNER, self.pane)
            self.pane = self.base
            tick()
        self.assertEqual(drafted, [True, True])
        self.assertFalse(tmp.exists())
        self.assertIn(OWNER, self.pane)
        self.assertEqual(jobs.read_job(directory), pending)
        self.assertEqual((self.typed, self.keys, self.receipts()), ([], [], []))
        self.pane = self.base
        staged = dict(pending, handback_typed=mark)

        refused = []

        def reject(*args, **kwargs):
            if args[0] == "send-keys" and "-l" in args:
                self.assertEqual(jobs.read_job(directory), pending)
                self.assertEqual(json.loads(tmp.read_text()), staged)
                refused.append(args[-1])
                return 1, "refused"
            return self.tmux(*args, **kwargs)

        with patch.object(orch, "tmux_out", side_effect=reject):
            tick()
        self.assertEqual(refused, [line])
        self.assertFalse(tmp.exists())
        self.assertEqual(jobs.read_job(directory), pending)
        self.assertEqual((self.typed, self.keys, self.receipts()), ([], [], []))

        tick()
        self.assertEqual(jobs.read_job(directory), staged)
        self.draw(*self.undrawn)
        tick()    # Enter the newly drawn line
        tick()    # confirm it left
        tick()    # nothing more owed
        self.assertEqual((self.typed, self.keys), ([line], ["Enter"]))
        self.assertEqual([row["text"] for row in self.receipts()], [line])
        done = jobs.read_job(directory)
        self.assertEqual(done["card_sent"]["kind"], "handback")
        self.assertFalse(set(jobs.LINE_STRUCK) & set(done))

    def test_withdrawn_job(self):
        withdrawn = "job job-withdrawn: a.md: BLOCKED: fix needed. Result: x. Decide the next step."
        current = "job job-current: all 1 tasks finished. Result: y. Decide the next step."
        with self.jobs_home():
            withdrawn_dir = config.JOBS / "job-withdrawn"
            withdrawn_dir.mkdir()
            jobs.save_job(withdrawn_dir, {
                "job_id": "job-withdrawn", "seat": SEAT, "finished_at": 9990,
                "tasks": [{"name": "a.md", "state": "blocked", "run_id": "run-acme"}],
                "handback_pending": withdrawn,
            })
            with fail_publication():
                jobs.deliver_job_handbacks(lambda _: None)
            self.assertEqual(self.keys, [])
            self.assertEqual(self.undrawn, [withdrawn])
            self.assertNotIn("handback_typed", jobs.read_job(withdrawn_dir))

            jobs.answer_job_line({"run_id": "run-acme"})
            self.assertEqual(jobs.read_job(withdrawn_dir)["card_sent"]["kind"], "resumed")
            self.draw(*self.undrawn)
            self.finish_held(sent=False)

            # A withdrawn job receipt joined with a later line makes the whole group ineligible.
            self.pane = self.base
            self.assertFalse(self.type(SECOND))
            self.draw(withdrawn, *self.undrawn)
            self.finish_held(sent=False)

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
            self.finish_held(sent=True)

    def test_resume_withdraws_late_handback(self):
        """A tick reads a typed job line's undrawn composer as the line taken and marks it handed
        back: its Enter is withdrawn once each run its line tells of resumes, either side of that
        mark, and no sooner."""
        for early, late in (((), ()), ((), ("a.md",)), ((), ("a.md", "b.md")),
                            (("a.md",), ("b.md",))):
            job_id = f"job-late{len(early)}{len(late)}"
            with self.subTest(early=early, late=late), self.jobs_home(f"jobs-{job_id}"):
                self.pane, self.keys = self.base, []
                line = f"job {job_id}: a.md, b.md: BLOCKED. Result: x. Decide the next step."
                job_dir = config.JOBS / job_id
                job_dir.mkdir()
                jobs.save_job(job_dir, {
                    "job_id": job_id, "seat": SEAT, "finished_at": 9990, "handback_pending": line,
                    "tasks": [{"name": name, "state": "blocked", "run_id": f"{job_id}-{name}"}
                              for name in ("a.md", "b.md")],
                })
                jobs.deliver_job_handbacks(lambda _: None)
                for name in early:
                    jobs.answer_job_line({"run_id": f"{job_id}-{name}"})
                jobs.deliver_job_handbacks(lambda _: None)
                self.assertEqual(jobs.read_job(job_dir)["card_sent"]["kind"], "handback")
                self.assertEqual((self.keys, self.undrawn), ([], [line]))
                for name in late:
                    jobs.answer_job_line({"run_id": f"{job_id}-{name}"})
                self.draw(*self.undrawn)
                self.finish_held(sent=len(early + late) < 2)

    def test_job_receipt_eligibility(self):
        with self.jobs_home():
            # Launcher path tags its receipt and keeps the tag even when saving handback_typed fails.
            launch_dir = config.JOBS / "job-launch"
            launch_dir.mkdir()
            with fail_publication(), redirect_stdout(io.StringIO()):
                jobs.run_job_loop({}, launch_dir, {
                    "job_id": "job-launch", "seat": SEAT,
                    "tasks": [{"name": "a.md", "state": "blocked", "run_id": "run-launch",
                               "after": [], "verdict_line": "a.md: BLOCKED: needs input"}],
                })
            self.assertEqual(self.keys, [])
            self.assertEqual(len(self.undrawn), 1)
            self.assertEqual(self.receipts()[-1]["job"]["id"], launch_dir.name)
            self.assertNotIn("handback_typed", jobs.read_job(launch_dir))
            jobs.answer_job_line({"run_id": "run-launch"})
            self.draw(*self.undrawn)
            self.finish_held(sent=False)

            # Removed, unreadable, replaced, unmarked, handed-back, and older-untagged fallback.
            for case in ("removed", "unreadable", "replaced", "unmarked",
                         "handed_back", "fallback_blocked"):
                with self.subTest(case=case):
                    with self.jobs_home(f"jobs-{case}"):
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
                            with fail_publication():
                                jobs.deliver_job_handbacks(lambda _: None)
                            self.assertEqual(self.undrawn, [line])
                            self.assertEqual(jobs.read_job(job_dir), record)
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
                        self.finish_held(sent=case == "handed_back")

            # Untagged receipt remains eligible.
            self.pane, self.keys = self.base, []
            self.assertFalse(self.type(FIRST))
            self.draw(*self.undrawn)
            self.finish_held(sent=True)

    def test_retry_mark_rename(self):
        for via in ("tick", "launcher"):
            with self.subTest(via=via), self.jobs_home(f"jobs-retry-{via}"):
                self.pane, self.typed, self.keys, self.undrawn = self.base, [], [], []
                job_dir = config.JOBS / f"job-retry-{via}"
                job_dir.mkdir()
                line = f"job {job_dir.name}: all 1 tasks finished. Result: x. Decide the next step."
                seen = []
                with fail_publication(times=1, seen=seen):
                    if via == "tick":
                        jobs.save_job(job_dir, {
                            "job_id": job_dir.name, "seat": SEAT, "finished_at": 9990,
                            "tasks": [], "handback_pending": line,
                        })
                        jobs.deliver_job_handbacks(lambda _: None)
                    else:
                        with redirect_stdout(io.StringIO()):
                            jobs.run_job_loop({}, job_dir, {
                                "job_id": job_dir.name, "seat": SEAT, "tasks": [],
                            })
                        line = jobs.read_job(job_dir)["handback_pending"]
                self.assertEqual(len(seen), 2)
                self.assertEqual((self.typed, self.undrawn, self.keys), ([line], [line], []))
                self.assertFalse((job_dir / "job.tmp").exists())
                self.assertEqual(jobs.read_job(job_dir)["handback_typed"],
                                 {"line": line, "seat": self.seat["created"]})
                self.draw(*self.undrawn)
                self.finish_held(sent=True)
                jobs.deliver_job_handbacks(lambda _: None)
                self.assertEqual((self.typed, self.keys), ([line], ["Enter"]))
                done = jobs.read_job(job_dir)
                self.assertEqual(done["card_sent"]["kind"], "handback")
                self.assertFalse(set(jobs.LINE_STRUCK) & set(done))

        for case in ("permanent", "removed", "changed", "staged_removed", "staged_changed"):
            with self.subTest(case=case), self.jobs_home(f"jobs-retry-{case}"):
                self.pane, self.typed, self.keys, self.undrawn = self.base, [], [], []
                job_dir = config.JOBS / f"job-retry-{case}"
                job_dir.mkdir()
                line = f"job {job_dir.name}: all 1 tasks finished. Result: y. Decide the next step."
                initial = {
                    "job_id": job_dir.name, "seat": SEAT, "finished_at": 9991,
                    "tasks": [], "handback_pending": line,
                }
                changed = {
                    "job_id": job_dir.name, "seat": SEAT, "finished_at": 9991,
                    "tasks": [], "card_sent": {"kind": "resumed", "at": 9991},
                }
                jobs.save_job(job_dir, initial)
                seen = []

                def mutate(tmp, target):
                    if case == "removed":
                        target.unlink()
                    elif case == "changed":
                        target.write_text(json.dumps(changed))
                    elif case == "staged_removed":
                        tmp.unlink()
                    elif case == "staged_changed":
                        tmp.write_text(json.dumps({**initial, "handback_typed": {
                            "line": "other", "seat": 99}}))

                with fail_publication(times=None if case == "permanent" else 1,
                                      seen=seen, on_fail=mutate):
                    jobs.deliver_job_handbacks(lambda _: None)
                self.assertEqual(len(seen), 2 if case == "permanent" else 1)
                self.assertEqual((self.typed, self.undrawn, self.keys), ([line], [line], []))
                self.assertFalse((job_dir / "job.tmp").exists())
                if case == "removed":
                    self.assertFalse((job_dir / "job.json").exists())
                elif case == "changed":
                    self.assertEqual(jobs.read_job(job_dir), changed)
                else:
                    self.assertEqual(jobs.read_job(job_dir), initial)
                self.draw(*self.undrawn)
                self.finish_held(sent=False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
