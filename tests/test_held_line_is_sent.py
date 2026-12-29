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
from textwrap import wrap
import time
import unittest
from unittest.mock import patch

from fixtures.seats import NOW, PANE, SEAT, Seats
from agentkit import config, handback, job as jobs, notify, orch, watch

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

    def test_a_line_is_finished_only_in_the_harness_it_was_typed_into(self):
        marks, tmux = [], orch.tmux_out
        running = lambda pid: patch.object(orch, "tmux_out", lambda *args, **kw: (
            (0, f"{PANE}\t{pid}") if args[-1].endswith("\t#{pane_pid}") else tmux(*args, **kw)))
        with running(41):
            self.assertFalse(self.type(FIRST, receipt=marks.append))
        with running(42):       # reopened in place, its composer empty
            self.assertTrue(handback.finish_typed(SEAT, marks[0], lambda _: None, self.cfg))
        for first in ((0, f"{PANE}\t41"), (124, "")):   # respawn after lookup, or lookup timeout
            reads = []
            with patch.object(orch, "tmux_out", lambda *args, f=first, r=reads, **kw: (
                    (r.append((0, f"{PANE}\t42") if r else f), r[-1])[1]
                    if args[-1].endswith("\t#{pane_pid}") else tmux(*args, **kw))):
                self.assertFalse(handback.finish_typed(SEAT, marks[0], lambda _: None, self.cfg))
        self.assertEqual((self.typed, self.keys), ([FIRST], []))
        self.draw(FIRST)
        with running(41):
            self.assertFalse(handback.finish_typed(SEAT, marks[0], lambda _: None, self.cfg))
        self.assertEqual((self.typed, self.keys), ([FIRST], ["Enter"]))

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

    def held_with_recovery(self, name, told=""):
        """A pending job's line, typed before the relaunch's mark was written (none is after it),
        then the marked recovery line, both undrawn."""
        self.enterContext(self.jobs_home(f"jobs-{name}"))
        self.pane, self.keys, self.typed, self.undrawn = self.base, [], [], []
        watch.seat_write(SEAT, midturn=None)
        job_dir = config.JOBS / f"job-{name}"
        job_dir.mkdir()
        line = f"job {job_dir.name}: all 1 tasks finished. {told}Decide the next step."
        jobs.save_job(job_dir, {"job_id": job_dir.name, "seat": SEAT, "finished_at": 9990,
                                "tasks": [], "handback_pending": line})
        jobs.deliver_job_handbacks(lambda _: None)
        watch.relaunched(SEAT, "claude", watch.MIDTURN_LINE, NOW, launched=False)
        self.recover()
        self.assertEqual((self.undrawn, self.keys), ([line, watch.MIDTURN_LINE], []))
        return line, list(self.undrawn)

    def recover(self):
        watch.continue_turns(self.cfg, lambda _: None)

    def mark(self):
        return watch.seat_read(SEAT).get("midturn")

    def finish(self, at=None, *texts, enter=None):
        """Run `finish_own_lines`, drawing `texts` just before its read `at` of the pane; the
        reads made before its first Enter."""
        reads, before = 0, None

        def read(*_args, **_kwargs):
            nonlocal reads
            reads += 1
            if reads == at:
                self.draw(*texts)
            return self.pane

        def tmux(*args, **kwargs):
            nonlocal before
            if args[-1] == "Enter" and before is None:
                before = reads
            sent = self.tmux(*args, **kwargs)
            if args[-1] == "Enter" and enter:
                enter()
            return sent

        with patch.object(watch, "pane_text", side_effect=read), \
                patch.object(orch, "tmux_out", side_effect=tmux):
            watch.finish_own_lines(self.cfg, lambda _: None)
        return before

    def test_job_harness_pane(self):
        """A job's result, a nudge, or the line that continues a cut turn, and its Enter go to the
        pane ak's launch made, whichever window the owner has selected by then: that one keeps its
        draft."""
        def server(*args, **_kw):
            pane = next((arg for arg in args if arg in panes), selected)
            if args[0] == "send-keys":
                sent.append((pane, args[-1]))
                panes[pane] = self.base         # a line just typed is not drawn yet
            said = {orch.PANE_OPTION: PANE, "#{session_name}": SEAT, "#{pane_id}\t#{pane_pid}": pane}
            return int(args[0] == "display-message" and args[-1] not in said), said.get(args[-1], "")

        self.enterContext(patch.object(orch, "tmux_out", side_effect=server))
        self.enterContext(patch.object(watch, "pane_text", side_effect=lambda session, *_a, **_kw:
                                       panes[session.get("pane") or selected]))
        for number, windows in enumerate([("%8", "%8"), (PANE, "%8"), ("%8", PANE)] * 2):
            with self.subTest(windows=windows, job=number < 3), \
                    self.jobs_home(f"jobs-{number}"), redirect_stdout(io.StringIO()):
                panes, sent, selected = {PANE: self.base, "%8": self.base}, [], windows[0]
                if number < 3:
                    (directory := config.JOBS / "job-acme").mkdir()
                    jobs.run_job_loop({}, directory, {"job_id": "job-acme", "seat": SEAT, "tasks": []})
                    line = jobs.read_job(directory)["handback_pending"]
                else:
                    watch.relaunched(SEAT, "claude", line := watch.MIDTURN_LINE, NOW, launched=False)
                    self.recover()
                selected = windows[1]
                panes = dict.fromkeys(panes, self.base.replace(self.empty, f"❯ {line}\n"))
                watch.finish_own_lines(self.cfg, lambda _: None)
                self.assertEqual((sent, panes[PANE]), ([(PANE, line), (PANE, "Enter")], self.base))
        sent.clear()
        panes, selected = {PANE: self.base, "%8": self.base}, "%8"
        watch.type_into(self.seat, FIRST, lambda _: None)       # as a nudge or a notice is typed
        self.assertEqual(sent, [(PANE, FIRST)])

    def test_recovery_joins_job(self):
        line, _ = self.held_with_recovery("alone")
        self.draw(line)
        last = self.finish()        # its last read before Enter is the last composer check
        self.assertGreater(last, 1)
        self.assertEqual(self.keys, ["Enter"])
        self.assertIsNotNone(self.mark(), "the job line alone went: the recovery is still owed")
        for at in range(1, last + 1):
            with self.subTest(at=at, last=last):
                line, texts = self.held_with_recovery(f"joined-{at}")
                self.draw(line)
                self.finish(at, *texts)
                if at == last:
                    self.assertEqual(self.keys, ["Enter"])
                self.finish()       # a group read changed under the lock waits for this pass
                self.recover()
                self.assertEqual((self.keys, self.pane), (["Enter"], self.base))
                self.assertIsNone(self.mark())
                self.assertEqual(self.typed, texts)

    def test_recovery_joins_a_move_before_the_retry_enter(self):
        for joins in (False, True):
            with self.subTest(joins=joins):
                self.held_with_recovery(f"retry-{joins}")
                self.type(move := "/model opus", switch=True)
                texts = list(self.undrawn)
                self.draw(move)
                # the first Enter is not taken: the retry goes on what its own check read
                shown = [lambda: self.draw(*(texts if joins else [move])), lambda: None]
                self.finish(enter=lambda: shown.pop(0)())
                self.assertEqual((self.keys, self.pane), (["Enter"] * 2, self.base))
                self.assertEqual(self.mark() is None, joins)

    def test_recovery_still_in_the_composer_after_the_joined_enter(self):
        """Not taken, it keeps its mark and goes with the next pass, whatever the owner did to the
        draft meanwhile; taken, a draft quoting it has nothing typed again, as its harness's hook
        stamped the prompt."""
        recovery, base = watch.MIDTURN_LINE, self.base
        line, _ = self.held_with_recovery("drafted")
        self.draw(line)
        last = self.finish()
        cropped = "".join(f"  {row}\n" for row in wrap(recovery, 35)) + "\n".join(
            base.splitlines()[-2:])
        for at, (echoed, taken, draft) in enumerate((
                (False, False, recovery),
                (False, False, f"Hold off on it. {recovery}"),
                (True, False, recovery),    # a taller pane shows an earlier delivery's echo
                (False, False, None),       # a shorter one shows only the draft's end
                (True, True, f'Why did the prompt say "{recovery}"?'),
                (True, True, f"{recovery}\n  What triggered it?"))):
            with self.subTest(echoed=echoed, taken=taken, draft=draft):
                self.base = base
                line, texts = self.held_with_recovery(f"drafted-{at}")
                mark = self.mark()
                self.draw(line)

                def since():
                    self.base = ("❯ " + "".join(texts) + "\n\n") * echoed + base
                    self.draw(draft or "")
                    self.pane = self.pane if draft else cropped
                    if taken:
                        config.stop_path(SEAT).write_text(json.dumps({"turn": NOW + 1}))

                self.finish(last, *texts, enter=since)
                self.assertEqual(self.keys, ["Enter"])
                if taken:
                    self.pane = self.base       # the owner clears their draft
                    self.recover()
                    config.stop_path(SEAT).unlink()
                    self.assertEqual((self.typed, self.keys), (texts, ["Enter"]))
                else:
                    self.assertEqual(self.mark(), mark)
                    self.draw(*texts)           # ... or puts the lines back as they were
                    notify.record(SEAT, "needs", "Which branch should fix-api land on?")
                    self.finish()
                    self.assertEqual(self.keys, ["Enter"] * 2)
                    notify.record(SEAT, "done", "It landed.")
                self.assertIsNone(self.mark())

    def test_recovery_mark_kept(self):
        line, _ = self.held_with_recovery("probe")
        self.draw(line)
        last = self.finish()

        with self.subTest("the recovery draws once the job's Enter went"):
            line, _ = self.held_with_recovery("after")
            mark = self.mark()
            self.draw(line)
            self.finish(enter=lambda: self.draw(watch.MIDTURN_LINE))
            self.assertEqual((self.keys, self.mark()), (["Enter"], mark))
            self.finish()
            self.assertEqual((self.keys, self.mark()), (["Enter"] * 2, None))

        with self.subTest("the job's own line quotes the recovery"):
            line, _ = self.held_with_recovery("quote", told=watch.MIDTURN_LINE + " ")
            mark = self.mark()
            self.draw(line)
            self.finish()
            self.assertEqual((self.keys, self.mark()), (["Enter"], mark))

        for at in (1, last):
            with self.subTest("the owner's words join", at=at):
                line, texts = self.held_with_recovery(f"owner-{at}")
                mark = self.mark()
                self.draw(line)
                self.finish(at, *texts, OWNER)
                self.assertEqual((self.keys, self.mark()), ([], mark))
                self.assertIn(OWNER, self.pane)

        with self.subTest("a newer mark is saved as the Enter goes"):
            line, texts = self.held_with_recovery("newer")
            newer = {**self.mark(), "at": NOW + 1}
            self.draw(line)
            self.finish(last, *texts, enter=lambda: watch.seat_write(SEAT, midturn=newer))
            self.assertEqual((self.keys, self.mark()), (["Enter"], newer))

        with self.subTest("a question to the owner holds the job line"):
            line, texts = self.held_with_recovery("question")
            mark = self.mark()
            self.draw(line)
            notify.record(SEAT, "needs", "Which branch should fix-api land on?")
            self.finish(last, *texts)
            self.assertEqual((self.keys, self.mark()), ([], mark))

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

    def test_unseen_job_result_waits_for_enter_before_confirming(self):
        """A job's result typed but not drawn stays pending while its seat has taken no prompt
        since: drawn late it gets its one Enter, withdrawn none, and lost it is typed again."""
        def prompted():
            config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": time.time(), "blocks": 0})

        for then in ("drawn", "resumed", "lost"):
            with self.subTest(then=then), self.jobs_home(f"jobs-{then}"), redirect_stdout(io.StringIO()):
                self.pane, self.keys, self.typed, self.undrawn = self.base, [], [], []
                prompted()
                config.update_session(SEAT, launched=time.time())   # reopened: a launch is no prompt
                (directory := config.JOBS / "job-acme").mkdir()
                jobs.run_job_loop({}, directory, {"job_id": "job-acme", "seat": SEAT, "tasks": [
                    {"name": "a.md", "state": "blocked", "run_id": "run-acme", "after": []}]})
                jobs.deliver_job_handbacks(lambda _: None)
                self.assertTrue(jobs.read_job(directory).get("handback_pending"))
                self.assertEqual((len(self.typed), self.keys), (1, []))
                if then == "resumed":
                    jobs.answer_job_line({"run_id": "run-acme"})
                elif then == "lost":
                    self.undrawn.clear()
                    with patch.object(watch.time, "time", lambda: time.time() + watch.UNSEEN_FOR):
                        jobs.deliver_job_handbacks(lambda _: None)
                    self.assertEqual(self.typed, self.typed[:1] * 2)
                self.draw(*self.undrawn)
                self.finish_held(sent=then != "resumed")
                prompted()
                jobs.deliver_job_handbacks(lambda _: None)
                self.assertEqual(jobs.read_job(directory)["card_sent"]["kind"],
                                 "resumed" if then == "resumed" else "handback")

    def test_a_line_ak_sent_is_delivered_where_no_prompt_is_stamped(self):
        """A seat moved to a harness that stamps no prompt keeps the last one's stamp: the line
        ak gave an Enter, whichever pass did, is delivered once its composer reads empty."""
        config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": 5.0, "blocks": 0})
        for held in (False, True):
            with self.subTest(held=held), patch.object(watch.time, "time", time.time):
                self.keys, self.typed, marks = [], [], []
                self.assertFalse(self.type(FIRST, receipt=marks.append))
                self.assertFalse(self.type(FIRST, typed=marks[0], receipt=marks.append))
                self.draw(*self.undrawn)
                if held:
                    self.finish_held(sent=True)
                else:
                    self.assertFalse(self.type(FIRST, typed=marks[0], receipt=marks.append))
                self.assertTrue(self.type(FIRST, typed=marks[0], receipt=marks.append))
                self.assertEqual((self.typed, self.keys), ([FIRST], ["Enter"]))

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
