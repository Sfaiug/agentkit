"""One probe proves on a seat that ak's longest line is sent and its turn reads as working.

Runs `tests/probe_seat.py` in an answer-key Home against fake seats, covering the happy path with
a second line typed on the working screen, broken composers (steps 2 and 4, no Enter), never
working (step 3), step 1/5 timeouts, a line put off at first or in a turn, setup/adapter/send
errors, and shorter adapter cutoffs.
"""

import json
from pathlib import Path
import sys
import threading
import time
import tomllib
import unittest

TESTS = Path(__file__).resolve().parent
REPO, PROBE = TESTS.parent, TESTS / "probe_seat.py"
PROMPT, WORKING = "claude-prompt-pane.txt", "claude-working-pane.txt"

sys.path.insert(0, str(TESTS))
from fixtures import fakeadapter  # noqa: E402
from fixtures.akbin import REAL_TMUX, Home  # noqa: E402
from fixtures.akseat import Seat  # noqa: E402


def longest():
    """The longest line ak types, read from adapters/*.toml without importing agentkit."""
    folds = [tomllib.loads(path.read_text(encoding="utf-8")).get("screen", {}).get("folds_over")
             for path in (REPO / "adapters").glob("*.toml")]
    return min([fold for fold in folds if fold] or [8000])


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ASeatProvesItTakesAksLine(unittest.TestCase):
    def drive_probe(self, home, name, wait, drive):
        box = {}
        thread = threading.Thread(target=lambda: box.setdefault(
            "done", home.run(sys.executable, str(PROBE), name, "--wait", str(wait))))
        thread.start()
        try:
            extra = drive(thread)
            thread.join(30)
        finally:
            if thread.is_alive():
                home.close()
                thread.join(30)
        self.assertFalse(thread.is_alive(), "probe did not finish")
        return box["done"], extra

    def assertProbeLine(self, line, length):
        self.assertEqual(len(line), length)
        for token in ("sleep 20", "foreground", "OK"):
            self.assertIn(token, line)
        self.assertFalse("\n" in line or "\r" in line, repr(line))

    def assertSecondLine(self, line, length):
        self.assertEqual(len(line), length)
        self.assertIn("OK and nothing else", line)
        self.assertFalse("sleep" in line or "\n" in line or "\r" in line, repr(line))

    def test_a_second_line_is_typed_while_the_turn_runs(self):
        with self.subTest("seat takes both lines"), Home() as home:
            seat = Seat(home, "acme", screen=PROMPT)

            def drive(_thread):
                seat.wait_lines(1)
                before = seat.typed()
                seat.show(WORKING)
                lines = seat.wait_lines(2)
                both = seat.typed()
                seat.show(PROMPT)
                seat.wait_lines(3)
                seat.show("claude-2.1.341-question-pane.txt")
                seat.wait_lines(4)
                seat.show(PROMPT)
                return before, both, lines

            done, (before, both, lines) = self.drive_probe(home, "acme", 30, drive)
            self.assertEqual((done.code, len(lines)), (0, 2), done.out + done.err)
            self.assertProbeLine(lines[0], longest())
            self.assertSecondLine(lines[1], longest())
            self.assertEqual(before, lines[0] + "\r")
            self.assertEqual(both, before + lines[1] + "\r")

        with self.subTest("composer never shows the second line"), Home() as home:
            seat = Seat(home, "acme", screen=PROMPT)
            # `›` opens a composer row for watch, while akpane.py draws a draft only after `❯`.
            blind = (TESTS / "fixtures" / WORKING).read_text(encoding="utf-8").replace("❯", "›")
            done, _ = self.drive_probe(home, "acme", 30,
                                       lambda _t: (seat.wait_lines(1), seat.show(blind)))
            lines = seat.lines()
            self.assertEqual((done.code, len(lines)), (1, 1), done.out + done.err)
            self.assertIn("step 4:", done.err)
            self.assertIn("Baking…", done.err)
            self.assertProbeLine(lines[0], longest())
            self.assertSecondLine(seat.typed().removeprefix(lines[0] + "\r"), longest())

    def test_a_line_put_off_in_a_turn_is_tried_again_only_while_the_turn_runs(self):
        def frame(kind):      # room above for the probe's longest line, wrapped
            return "\n" * 20 + (TESTS / f"fixtures/muse-{kind}-pane.txt").read_text("utf-8")

        prompt, working = frame("prompt"), frame("working")
        bare, ended = working.replace("❯", " "), prompt.replace("❯", " ")      # no composer drawn
        torn = working.replace("interrupt)", "interrupt")       # a redraw no rule reads
        for case, frames, taken in (
                ("its composer is drawn", [working, torn, working], 2),
                ("it ends as the line is to go in", [working, prompt, working], 1),
                ("and with no composer drawn", [working, ended, working], 1),
                ("no one read shows it and its composer", [torn, torn, bare, prompt], 1)):
            with self.subTest(case), Home() as home:
                fakeadapter.install(home, muse="pass")
                seat = Seat(home, "acme", model="spark", screen=prompt)

                def drive(thread):
                    seat.wait_lines(1, bound=30)
                    # Each read waits until the next frame is drawn: one read a frame, and the last stays.
                    home.tmux("set-hook", "-g", "after-capture-pane",
                              "set-option -ga @reads . ; wait-for drawn")
                    # Enough bare ones for steps 2 and 3 and for step 4 to put its line off.
                    for read, shown in enumerate([bare] * 8 + frames):
                        while thread.is_alive() and len(
                                home.tmux("show-options", "-gqv", "@reads").out.strip()) <= read:
                            time.sleep(0.02)
                        seat.show(shown)
                        if read == 7 + len(frames):
                            home.tmux("set-hook", "-gu", "after-capture-pane")
                        home.tmux("wait-for", "-S", "drawn")
                    if taken == 2:
                        seat.wait_lines(2, bound=30)
                        seat.show(prompt)

                done, _ = self.drive_probe(home, "acme", 60, drive)
                self.assertEqual((done.code, len(seat.lines())), (2 - taken, taken),
                                 done.out + done.err)
                self.assertEqual(seat.typed(), "".join(line + "\r" for line in seat.lines()))
                self.assertEqual("step 4:" in done.err, taken == 1, done.err)

    def test_composer_never_reads_as_line_fails_step_2_without_enter(self):
        with Home() as home:
            # A composer mark absent from the screen keeps akpane.py from echoing the draft.
            seat = Seat(home, "acme", screen=PROMPT, composer="never-drawn")
            done = home.run(sys.executable, str(PROBE), "acme", "--wait", "1")
            self.assertEqual((done.code, seat.lines()), (1, []), done.out + done.err)
            self.assertIn("step 2:", done.err)
            self.assertIn("bypass permissions", done.err)
            self.assertProbeLine(seat.typed(), longest())

    def test_a_line_put_off_untyped_is_tried_again(self):
        # ak puts its lines off on a seat the owner paused, as in a start's first moments
        with Home() as home:
            seat = Seat(home, "acme", screen=PROMPT, composer="never-drawn")
            record = home.path / ".agentkit/state/session-acme.json"
            played = record.read_text()
            record.write_text(json.dumps({**json.loads(played), "seat_paused": True}))
            done, _ = self.drive_probe(home, "acme", 30, lambda _t: (time.sleep(3), record.write_text(played)))
            self.assertIn("step 2: type_checked returned False", done.err)
            self.assertProbeLine(seat.typed(), longest())

    def test_seat_never_reads_working_fails_step_3_even_with_zero_wait(self):
        with Home() as home:
            seat = Seat(home, "acme", screen=PROMPT)
            done = home.run(sys.executable, str(PROBE), "acme", "--wait", "0")
            self.assertEqual((done.code, len(seat.lines())), (1, 1), done.out + done.err)
            self.assertIn("step 3:", done.err)
            self.assertIn("bypass permissions", done.err)
            self.assertProbeLine(seat.lines()[0], longest())

    def test_seat_never_at_prompt_fails_step_1_and_never_returning_fails_step_5(self):
        with Home() as home:
            seat = Seat(home, "acme", screen=WORKING)
            done = home.run(sys.executable, str(PROBE), "acme", "--wait", "0")
            self.assertEqual((done.code, seat.typed()), (1, ""), done.out + done.err)
            self.assertIn("step 1:", done.err)
            self.assertIn("Baking…", done.err)
        with Home() as home:
            seat = Seat(home, "acme", screen=PROMPT)
            done, _ = self.drive_probe(home, "acme", 4, lambda _t: (seat.wait_lines(1), seat.show(WORKING)))
            self.assertEqual(done.code, 1, done.out + done.err)
            self.assertIn("step 5:", done.err)
            self.assertIn("Baking…", done.err)

    def test_setup_adapter_and_send_errors_report_step_and_screen_rows(self):
        cases = ((1, "config"), (2, "receipt"), (1, "claude.toml"), (2, "acme.toml"), (2, "short"))
        for step, kind in cases:
            with self.subTest(step=step, kind=kind), Home() as home:
                seat, env = Seat(home, "acme", screen=PROMPT), None
                if kind == "config":
                    home.write(".agentkit/config.toml", "[providers.\n")
                elif kind == "receipt":
                    (home.path / ".agentkit/state/input-acme.jsonl").mkdir()
                else:
                    adapters = home.root / "adapters"
                    adapters.mkdir()
                    body = ("[screen]\nfolds_over = 8\n" if kind == "short"
                            else '[[rule]]\nstate = "at_prompt"\nlines = "six"\n')
                    (adapters / ("acme.toml" if kind == "short" else kind)).write_text(body)
                    env = {"AGENTKIT_ADAPTER_DIR": str(adapters)}
                done = home.run(sys.executable, str(PROBE), "acme", "--wait", "1", env=env)
                self.assertEqual((done.code, seat.typed()), (1, ""), done.out + done.err)
                self.assertIn(f"step {step}:", done.err)
                self.assertIn("bypass permissions", done.err)

    def test_short_adapter_cutoff_keeps_both_instructions(self):
        with Home() as home:
            adapters = home.root / "adapters"
            adapters.mkdir()
            (adapters / "acme.toml").write_text("[screen]\nfolds_over = 40\n")
            seat = Seat(home, "acme", screen=PROMPT)
            done = home.run(sys.executable, str(PROBE), "acme", "--wait", "0",
                            env={"AGENTKIT_ADAPTER_DIR": str(adapters)})
            self.assertEqual((done.code, len(seat.lines())), (1, 1), done.out + done.err)
            self.assertIn("step 3:", done.err)
            self.assertProbeLine(seat.lines()[0], 40)


if __name__ == "__main__":
    unittest.main()
