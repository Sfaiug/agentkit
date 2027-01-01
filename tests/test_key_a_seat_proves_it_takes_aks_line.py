"""One probe proves on a seat that ak's longest line is sent and its turn reads as working.

Runs `tests/probe_seat.py` in an answer-key Home against fake seats, covering the happy path with
a second line typed on the working screen, broken composers (steps 2 and 4, no Enter), never
working (step 3), step 1/5 timeouts, a line put off at first, setup/adapter/send errors, and
shorter adapter cutoffs.
"""

import json
from pathlib import Path
import shlex
import sys
import threading
import time
import tomllib
import unittest

TESTS = Path(__file__).resolve().parent
REPO, PROBE = TESTS.parent, TESTS / "probe_seat.py"
PROMPT, WORKING = "claude-prompt-pane.txt", "claude-working-pane.txt"
BAR = "─" * 150
EMPTY = f"{BAR}\n> \n{BAR}"
SPINNER = "⠦ Generating...\n"
LOST = "lost working state while waiting for the draft to clear"
MISSING = "could not read the composer"

# Replay one frame per capture and report every offer, even one the seat would put off.
REPLAY = """
import json, os, sys
from types import SimpleNamespace
import probe_seat as probe

frames = iter(json.load(sys.stdin))
now = 0

def sleep(seconds):
    global now
    now += seconds

def capture(seat, **_kw):
    global pane
    pane = next(frames)
    if pane and os.environ.get("NO_COLOR"):
        pane = probe.watch.strip_sgr(pane)
    return pane

def offer(seat, line, log, **_kw):
    print(json.dumps([pane, line]))
    return True

probe.time = SimpleNamespace(monotonic=lambda: now, sleep=sleep)
probe.watch.pane_capture = capture
probe.watch.type_checked = offer
sys.exit(probe.main())
"""

sys.path.insert(0, str(TESTS))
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

    def assertReplay(self, done, ready, reason=None):
        self.assertEqual(done.code, 75 if reason else 0, done.err)
        offers = [json.loads(row) for row in done.out.splitlines()]
        self.assertEqual([pane for pane, line in offers], [EMPTY] if reason else [EMPTY, ready])
        self.assertProbeLine(offers[0][1], longest())
        if reason:
            self.assertEqual(done.err.splitlines()[0], f"step 4: {reason}")
            self.assertNotIn("type_checked", done.err)
        else:
            self.assertSecondLine(offers[1][1], longest())

    def test_codex_splash_shows_an_empty_composer_before_it_takes_keys(self):
        empty = f"{BAR}\n› Ask Codex to do anything\n{BAR}"
        splash = empty + "\n  ? for shortcuts"
        model = "  GPT-6 Astra xhigh · /tmp/acme"
        ready = f"{empty}\n{model}\n  ← for agents · ? for shortcuts"
        working = "• Working (0s • esc to interrupt)\n" + ready
        with Home() as home:
            Seat(home, model="astra")
            frames = [splash, model + "\n" + splash, ready, working, ready]
            done = home.run(sys.executable, "-c", REPLAY, "acme", "--wait", "1",
                            cwd=TESTS, input=json.dumps(frames))
            self.assertEqual(done.code, 0, done.err)
            offers = [json.loads(row) for row in done.out.splitlines()]
            self.assertEqual([frame for frame, _ in offers], [ready, working])
            self.assertProbeLine(offers[0][1], longest())
            self.assertSecondLine(offers[1][1], longest())
            done = home.run(sys.executable, "-c", REPLAY, "acme", "--wait", "0",
                            cwd=TESTS, input=json.dumps([splash]))
            self.assertEqual((done.code, done.out), (1, ""), done.err)
            self.assertIn("step 1:", done.err)

    def test_only_a_composer_that_clears_while_working_gets_the_second_line(self):
        ready = SPINNER + EMPTY
        bare = SPINNER + "esc to cancel"
        busy = ready.replace("> ", "> unsent text")
        with Home() as home:
            Seat(home, model="gemini")
            for name, frames, wait, reason in (
                    ("empty", [ready], 0, None),
                    ("clears", [busy, busy, ready], 1, None),
                    ("turn ended", [busy, EMPTY, ready], 1, LOST),
                    ("composer lost", [busy, bare, ready], 1, MISSING),
                    ("capture lost", [busy, None, ready], 1, LOST),
                    ("no composer", [bare, ready], 1, MISSING),
                    ("no wait", [busy, ready], 0, "draft did not clear"),
                    ("expired", [busy] * 8 + [ready], 1, "draft did not clear")):
                with self.subTest(name):
                    done = home.run(sys.executable, "-c", REPLAY, "acme", "--wait", str(wait),
                                    cwd=TESTS, input=json.dumps([EMPTY, *frames, EMPTY]))
                    self.assertReplay(done, ready, reason)

    def test_live_antigravity_mode_hint_during_the_first_turn(self):
        hint = "Auto mode: edits & safe commands auto-approved (shift+tab to cycle)"
        working = SPINNER + EMPTY.replace("> ", f"\x1b[94m>\x1b[39m \x1b[90m{hint}\x1b[39m")
        running = EMPTY.replace("> ", "> " + hint) + f"\n  ● [12:00:00] sleep 20 running\n{BAR}"
        frames = json.dumps([EMPTY, working, running, EMPTY])
        with Home() as home:
            Seat(home, model="gemini")
            live = home.write("live.sh", (TESTS / "live.sh").read_text())
            smoke = home.write("smoke.sh", shlex.join([sys.executable, "-c", REPLAY, "acme", "--wait", "1"]))
            for script, reason in ((live, None), (smoke, LOST)):
                with self.subTest(script.name):
                    done = home.run("bash", script, cwd=TESTS, input=frames, env={"NO_COLOR": "1"})
                    self.assertReplay(done, working, reason)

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

        with self.subTest("no composer to read while working"), Home() as home:
            seat = Seat(home, "acme", screen=PROMPT)
            bare = (TESTS / "fixtures" / WORKING).read_text(encoding="utf-8").replace("❯", " ")
            # Retrying for --wait would outlast drive_probe's own bound.
            done, _ = self.drive_probe(home, "acme", 120,
                                       lambda _t: (seat.wait_lines(1), seat.show(bare)))
            self.assertEqual((done.code, len(seat.lines())), (75, 1), done.out + done.err)
            self.assertIn(f"step 4: {MISSING}", done.err)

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
