"""New seats' `c` ticks any number of orchestrators with ■ □ ▒, leaving the last and no seat."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_config_matrix import CHILD, DOWN, ESC, HAIKU, REPO, RIGHT, SPACE, UP, Screen, effort, row  # noqa: E402
from agentkit import orch, role_choices, terminal  # noqa: E402

SHIPPED = (REPO / "config.default.toml").read_text()
FAIL_SAVE = CHILD.replace("with closing(", "config.save = lambda *a, **k: (_ for _ in ()).throw("
                          "OSError('disk full'))\nwith closing(", 1)
WITH_SEAT = CHILD.replace("if session:", "config.save_session(config.load(), 'fix-api', 'opus', "
                          "['opus', 'astra'], {'cwd': '/', 'created': 0})\n"
                          "orch.listing = lambda **k: [{'name': 'fix-api'}]\n"
                          "orch.switch_lines = lambda *a, **k: []\nif session:", 1)
BORN = CHILD.replace("menu.show_config(False, keyboard, session)",
                     "keyboard.take() and menu.config_matrix(config.load(), keyboard, "
                     "None, dict(config.load()['defaults']), {}, born=True)", 1)


def orch_cell(lines, name):
    number, line = row(lines, name)
    folded = not any(c in line for c in "●○■□▒")
    col, glyph = next((i, c) for i, c in enumerate(lines[number] if folded else line, 1) if c in "●○■□▒")
    return col, number + folded, glyph


mark = lambda lines, name: orch_cell(lines, name)[2]
marked_orchs = lambda screen: role_choices.marked(
    cfg := screen.saved(), cfg["defaults"], "orchestrator")


class MarkDefaultOrchestrators(unittest.TestCase):
    def test_tick_reopen_untick_apply_grid_and_next_session_draw(self):
        text = SHIPPED.replace('model = "claude-opus-5-5"\neffort = "xhigh"',
                               'model = "claude-opus-5-5"\neffort = "high"')
        screen = Screen(self, session=None, text=text, child=WITH_SEAT)
        lines, seat = screen.frame(), screen.path.parent / "state" / "session-fix-api.json"
        seat_before = seat.read_bytes()
        self.assertEqual((mark(lines, "fable"), mark(lines, "opus")), ("□", "■"))
        lines = screen.press(SPACE, lambda ls: mark(ls, "fable") == "■")
        self.assertEqual((mark(lines, "opus"), effort(lines, "opus"), effort(lines, "fable"),
                          seat.read_bytes()), ("■", "high", "xhigh", seat_before))
        applied = screen.press(b"a", lambda ls: any("Choose sessions" in ln for ln in ls))
        self.assertEqual((mark(applied, "fable"), mark(applied, "opus")), ("■", "■"))
        screen.press(ESC, lambda ls: any("Your runs" in ln for ln in ls))
        # Apply offers the pair as ticked, and leaves a session that runs one of them alone.
        # `press`, not `through`: a slow save's wait answers the probe before the tick is drawn.
        screen.through(RIGHT + SPACE + DOWN)
        screen.press(SPACE, lambda ls: "xhigh, max" in row(ls, "fable")[1])
        screen.press(UP + SPACE, lambda ls: effort(ls, "fable") == "max")
        screen.through(ESC)
        asked = screen.press(b"a", lambda ls: any("Choose sessions" in ln for ln in ls))
        self.assertEqual((effort(asked, "fable"), "  Already up to date" in asked), ("max", True))
        screen.press(ESC, lambda ls: any("Your runs" in ln for ln in ls))
        saved_text = screen.path.read_text()
        screen.leave()

        reopened = Screen(self, session=None, text=saved_text)
        lines = reopened.frame()
        self.assertEqual((mark(lines, "fable"), mark(lines, "opus"), effort(lines, "opus")),
                         ("■", "■", "high"))
        # A session made after a second tick shows one ●, moves it, and draws its picked effort.
        seat_page = Screen(self, text=saved_text)
        on = lambda ls: [n for n in ("fable", "opus", "astra") if mark(ls, n) == "●"]
        self.assertEqual(on(seat_page.frame()), ["opus"])
        self.assertEqual(on(seat_page.press(SPACE, lambda ls: mark(ls, "fable") == "●")), ["fable"])
        self.assertEqual(on(seat_page.press(DOWN + SPACE, lambda ls: mark(ls, "opus") == "●")),
                         ["opus"])
        seat_page.press(RIGHT + SPACE + DOWN + SPACE + ESC, lambda ls: (
            effort(ls, "opus") == "xhigh" and "│" not in "".join(ls)))
        self.assertEqual(on(seat_page.press(DOWN + SPACE, lambda ls: mark(ls, "astra") == "●")),
                         ["astra"])
        seat_page.leave()
        self.assertEqual(seat_page.effort("opus"), "xhigh")
        lines = reopened.press(DOWN + SPACE, lambda ls: mark(ls, "opus") == "□")
        self.assertEqual(mark(lines, "fable"), "■")
        cfg, pools = reopened.saved(), []
        reopened.leave()
        drawn, _ = orch.choose(cfg, {}, pick=lambda pool: pools.append(list(pool)) or pool[0])
        self.assertEqual((pools, drawn, role_choices.marked(cfg, cfg["defaults"], "orchestrator")),
                         ([["fable"]], "fable", {"fable": ["max"]}))

    def test_two_efforts_kept_while_another_joins_and_leaves(self):
        text = SHIPPED + '\n[defaults.role_choices.orchestrator]\nopus = ["high", "xhigh"]\n'
        screen = Screen(self, session=None, text=text)
        self.assertIn("high, xhigh", row(screen.frame(), "opus")[1])
        for want in ("■", "□"):
            lines = screen.press(SPACE, lambda ls, w=want: mark(ls, "fable") == w)
            self.assertIn("high, xhigh", row(lines, "opus")[1])
        self.assertEqual(marked_orchs(screen), {"opus": ["high", "xhigh"]})
        screen.leave()

    def test_last_blocks_keys_and_click_and_w_moves_one_of_two_to_continue(self):
        screen = Screen(self, session=None, text=SHIPPED)
        lines = screen.through(DOWN)
        self.assertTrue("␣" not in lines[-1] and "w " not in lines[-1], lines[-1])
        before, (col, num, _) = screen.path.read_bytes(), orch_cell(lines, "opus")
        screen.through(SPACE + b"w")
        lines = screen.click(col, num)
        self.assertEqual((mark(lines, "opus"), screen.path.read_bytes()), ("■", before))

        lines = screen.press(UP + SPACE, lambda ls: mark(ls, "fable") == "■")
        self.assertIn("w ▒ continue with", lines[-1])
        lines = screen.press(b"w", lambda ls: mark(ls, "fable") == "▒")
        self.assertEqual((mark(lines, "opus"), screen.saved()["defaults"]["continue_with"]["orchestrator"]),
                         ("■", ["fable"]))
        screen.press(SPACE, lambda ls: mark(ls, "fable") == "■")
        self.assertEqual(set(marked_orchs(screen)), {"opus", "fable"})
        screen.leave()

    def test_failed_save_mouse_at_40_cols_and_single_pick_pages(self):
        screen = Screen(self, session=None, text=SHIPPED, child=FAIL_SAVE)
        screen.frame()
        before = screen.path.read_bytes()
        lines = screen.press(SPACE, lambda ls: any("config: disk full" in ln for ln in ls))
        self.assertEqual((mark(lines, "fable"), mark(lines, "opus"), screen.path.read_bytes()),
                         ("□", "■", before))
        screen.leave()

        narrow = Screen(self, session=None, text=SHIPPED, rows=40, cols=40)
        lines = narrow.frame()
        self.assertTrue(all(terminal.cells(ln) <= 40 for ln in lines), lines)
        col, num, _ = orch_cell(lines, "fable")
        lines = narrow.click(col, num, lambda ls: mark(ls, "fable") == "■")
        self.assertEqual((mark(lines, "opus"), set(marked_orchs(narrow))), ("■", {"opus", "fable"}))
        narrow.leave()

        # A model whose configured effort is not in its listing still ticks at that effort.
        unlisted = Screen(self, session=None, text=SHIPPED + HAIKU)
        unlisted.frame()
        lines = unlisted.press(DOWN * 2 + SPACE, lambda ls: mark(ls, "haiku") == "■")
        self.assertEqual(([ln for ln in lines if "config:" in ln], mark(lines, "haiku"),
                          effort(lines, "haiku"), unlisted.saved()["defaults"]["orchestrator"]),
                         ([], "■", "xhigh", "haiku"))
        unlisted.leave()

        for kwargs in ({"session": "fix-api"}, {"session": None, "child": BORN}):
            page = Screen(self, text=SHIPPED, **kwargs)
            lines = page.frame()
            self.assertEqual((mark(lines, "fable"), mark(lines, "opus")), ("○", "●"))
            self.assertEqual(mark(page.press(SPACE, lambda ls: mark(ls, "fable") == "●"), "opus"), "○")
            page.leave()


if __name__ == "__main__":
    unittest.main(verbosity=2)
