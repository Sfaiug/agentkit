"""Effort words line up across models. A step onto a model's highest effort lights it once.

Each screen is `menu.show_config` in a child on a pty of its own, through
tests/test_config_matrix.py's Screen: a temporary HOME whose config is the shipped default plus
a Haiku, the catalog faked (Haiku takes only `none`, Opus low to max), the seat `fix-api`.  The
cells a frame writes are read back from where it places the cursor.  Nothing here reads or
writes the owner's ~/.agentkit, and the only process signalled is the test's own child.
"""

import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch

from test_config_effort_words import ConfigBodyHelpers, EVERY, FIELD
from test_config_matrix import CHILD, DOWN, ESC, FULL, RIGHT, SPACE, UP, Screen, on_effort, row
from agentkit import config, menu, motion, terminal

PLACE = re.compile(r"\x1b\[(\d+);(\d+)H")      # where a frame writes a cell
LIT = "38;"     # a colour of its own: a dim cell's, or the light's on a letter
# The child's motion on the test's clock (tests/fixtures/clock.py), on at once to each frame due
CLOCKED = """
import select
from tests.fixtures.clock import Clock
from agentkit import menu, terminal
now, read_key = [1000.0], terminal.read_key
clock = Clock(lambda seconds: now.__setitem__(0, now[0] + seconds))
clock.monotonic = lambda: now[0]
menu.time = motion.time = clock
terminal.read_key = lambda timeout=None, wake=None: (
    clock.sleep(timeout) if timeout is not None and timeout <= motion.FRAME and not terminal._KEYED
    and not select.select([sys.stdin], [], [], 0)[0] else read_key(timeout, wake))
""" + CHILD


def shone(written):
    """Which letters of a word as written are in the light: those a colour of their own precedes."""
    return [n for n, codes in enumerate(re.findall(r"((?:\x1b\[[0-9;]*m)*)[^\x1b]", written))
            if LIT in codes]


def moved(screen, keys):
    """Keys, then every cell the frames after them wrote until the screen is still:
    [(row, column, what it shows, as written)]."""
    mark = len(screen.text())
    screen.press(keys)
    began, size, quiet = time.monotonic(), len(screen.text()), time.monotonic()
    while time.monotonic() - began < 1.0 or time.monotonic() - quiet < 0.3:
        time.sleep(0.02)
        if len(screen.text()) != size:
            size, quiet = len(screen.text()), time.monotonic()
    parts, cells = PLACE.split(screen.text()[mark:]), []
    for at, column, text in zip(parts[1::3], parts[2::3], parts[3::3]):
        text = text.split("\x1b[H")[0]            # a whole draw after it is no frame's
        cells.append((int(at), int(column), terminal.ANSI.sub("", text), text))
    return [cell for cell in cells if cell[1] > 1]      # column 1: a row a draw wrote


class EffortCells(unittest.TestCase):
    def test_a_model_with_one_effort_is_its_word_alone(self):
        screen = Screen(self, workers=["opus", "haiku"])
        lines = screen.frame()
        self.assertEqual(row(lines, "haiku")[1].split(), [*FULL["haiku"].split(), "○",
                                                          *("■", "xhigh") * 2])
        screen.press(DOWN * 2 + RIGHT * 2, lambda lines: on_effort(lines, "haiku"))
        screen.through(SPACE + UP)                      # onto none, its only effort
        cells = moved(screen, SPACE) + moved(screen, DOWN + SPACE) + moved(screen, ESC)
        lines = screen.through(b"")
        self.assertEqual(row(lines, "haiku")[1].split(),
                         ["›", *FULL["haiku"].split(), "○", "■", "none", "■", "xhigh"])
        self.assertEqual([cell for cell in cells if cell[0] == row(lines, "haiku")[0]], [])
        screen.leave()
        self.assertEqual(screen.record()["role_choices"]["executor"]["haiku"], ["none"])

    def test_the_highest_shimmers_once(self):
        screen = Screen(self, child=CLOCKED)
        lines = screen.press(DOWN + RIGHT, lambda lines: on_effort(lines, "opus"))
        number, line = row(lines, "opus")
        word = line.index("xhigh") + 1
        screen.through(SPACE + DOWN)                    # onto max in its list
        cells = moved(screen, SPACE)
        self.assertEqual({column for at, column, _, _ in cells if at == number}, {word})
        words = [cell for cell in cells if cell[1] == word]
        self.assertEqual({text for _, _, text, _ in words}, {"max"})
        lit = [shone(written) for *_, written in words if shone(written)]
        self.assertEqual(sorted(set().union(*lit)), [0, 1, 2], "each letter lit")
        self.assertEqual([on[0] for on in lit], sorted(on[0] for on in lit), "left to right")
        self.assertEqual(shone(words[-1][3]), [])
        # and once: drawn again, moving off it and back, it is still
        screen.through(ESC)
        for keys in (DOWN, UP):
            cells = moved(screen, keys)
            self.assertEqual([cell for cell in cells if cell[0] == number], [])
        screen.leave()
        self.assertEqual(screen.effort("opus"), "max")      # the last held, once it has closed

    def test_under_no_color_nothing_moves(self):
        screen = Screen(self, env={"NO_COLOR": "1"})
        lines = screen.frame()
        self.assertEqual(row(lines, "opus")[1].split()[-1], "xhigh")
        # with no colour to reverse, the effort is the highlighted row's cell with no mark bracketed
        screen.press(DOWN + RIGHT * 5, lambda lines: row(lines, "opus")[1].startswith("›")
                     and "[" not in row(lines, "opus")[1])
        self.assertEqual(moved(screen, SPACE + DOWN + SPACE) + moved(screen, ESC), [])
        self.assertEqual(row(screen.through(b""), "opus")[1].split()[-1], "max")
        screen.leave()

    def test_the_light_takes_450_ms(self):
        with patch.object(terminal, "colour_depth", return_value=24), \
                patch.object(terminal, "utf8", return_value=True):
            shimmer, until = motion.shimmering("max", 10.0)
            self.assertEqual(until, 10.45)
            # in at its first letter and out after its last, as many lit as it is on
            for t, lit in ((0, [0]), (0.1, [0, 1]), (0.3, [0, 1, 2]), (0.44, [2]), (0.45, [])):
                self.assertEqual(shone(shimmer(10.0 + t)), lit)
            # a combining mark on its letter's cell, lit with it
            mark = motion.shimmering("ma\u0301x", 10.0)[0]
            self.assertEqual([shone(mark(10.0 + t)) for t in (0.35, 0.42)], [[1, 2, 3], [3]])
            wide = motion.shimmering("最高努力", 10.0)[0]      # its last letter two cells wide
            self.assertEqual([shone(wide(10.0 + t)) for t in (0.44, 0.45)], [[3], []])

    def test_the_levels_follow_the_catalog_last_listed_whoever_asked(self):
        # a harness of the test's own, whose listing says its one model runs at no effort
        adapters = Path(tempfile.mkdtemp(prefix="effort-cells-"))
        self.addCleanup(shutil.rmtree, adapters)
        (adapters / "acme.sh").write_text("#!/usr/bin/env bash\n"
                                          "printf 'acme-fast\\tAcme Fast\\tnone\\n'\n")
        (adapters / "acme.sh").chmod(0o755)
        (adapters / "acme.toml").write_text('[effort]\nlevels = ["low", "medium", "high"]\n')
        entry = {"harness": "acme", "model": "acme-fast"}
        with patch.dict(os.environ, {config.ADAPTER_DIR_ENV: str(adapters)}), \
                patch.object(config, "STATE", adapters / "state"):    # not the owner's ~/.agentkit
            self.assertEqual(menu.effort_levels(entry, None), ["low", "medium", "high"])  # unlisted
            config.catalog("acme")                      # as a harness's list asks it
            self.assertEqual(menu.effort_levels(entry, None), ["none"])

    def test_a_wide_word_shimmers_whole_from_its_first_cell(self):
        with patch.object(terminal, "colour_depth", return_value=24):
            clock = motion.Clock()
            start = menu._effort_moves(["low", "最高"], "最高", None, False, 20)
            start(clock, 5, time.monotonic(), "low")
            frame = clock.frame()
        self.assertEqual(PLACE.findall(frame), [("5", "20")])     # its two cells written as one
        self.assertEqual(terminal.ANSI.sub("", frame), "最高")

    def test_unseen_retired_or_non_text_efforts_count_for_nothing_and_shown_retired_is_whole(self):
        cfg = {
            "defaults": {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["opus"]},
            "providers": {"anthropic": {"mode": "subscription"}},
            "models": {
                "opus": {"harness": "claude", "model": "claude-opus-5-5", "effort": "low",
                         "provider": "anthropic"},
                "haiku": {"harness": "claude", "model": "claude-haiku-4-5", "effort": "none",
                          "provider": "anthropic"},
            },
        }
        taken = {"claude-opus-5-5": ["low", "medium", "high", "xhigh", "max"],
                 "claude-haiku-4-5": ["none"]}
        clean = {"orchestrator": "haiku", "workers": [], "reviewers": []}
        unseen = {**clean, "efforts": {"opus": {"exec_effort": "very_retired_word",
                                                "review_effort": None}}}
        shown = {"orchestrator": "haiku", "workers": ["opus"], "reviewers": [],
                 "efforts": {"opus": {"exec_effort": "very_retired_word"}}}
        with patch.object(menu, "effort_levels", side_effect=lambda entry, _c: taken[entry["model"]]), \
                patch.object(terminal, "utf8", return_value=True):
            for room in (100, 50, 40):
                with patch.object(terminal, "layout_width", return_value=room):
                    a, _ = menu.config_body(cfg, selected=clean, rows=())
                    b, _ = menu.config_body(cfg, selected=unseen, rows=())
                    c, _ = menu.config_body(cfg, selected=shown, rows=())
                self.assertEqual(a, b)      # unseen retired word & non-text effort leave layout put
                drawn_c = "\n".join(terminal.ANSI.sub("", line) for line in c)
                self.assertIn("very_retired_word", drawn_c)  # shown retired word is drawn whole


class ModelTable(ConfigBodyHelpers):
    def test_efforts_and_counts_leave_all_columns_in_place(self):
        self.cfg["models"] = {k: self.cfg["models"][k] for k in ("opus", "astra")}
        record = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["astra"]}
        (heads, _), bare, _ = self.draw({**record, "workers": []}, 100, True)
        for words, text in ((["low"], "low"), (["medium"], "medium"), (EVERY, "low – max"),
                            (EVERY[:3], "low – high")):
            record[FIELD] = {"executor": {"opus": words}}
            (lines, _), rows, _ = self.draw(record, 100, True)
            self.assertEqual((lines[0], rows["astra"]), (heads[0], bare["astra"]))
            self.assertEqual([lines[0].index(head) for head in lines[0].split()], [23, 49, 75])
            self.assertEqual(rows["astra"][0][23:],
                             "○                         □                         ■ xhigh")
            self.assertEqual(rows["opus"][0][49:75].rstrip(), "■ " + text)
        for width, expected in ((51, "low – high"), (52, "3 efforts")):
            self.assertEqual(self.draw(record, width, True)[2]["opus", 4], expected)


if __name__ == "__main__":
    unittest.main()
