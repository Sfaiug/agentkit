"""On `c`, a harness drops its models open. On a seat, it stays a heading. Offline on a pty."""

import tomllib
import unittest
from unittest.mock import patch

from test_config_matrix import DOWN, ENTER, ESC, SPACE, UP, Screen, highlighted
from test_models_page import CHILD, ONE, TWO, models_page, opened
from agentkit import config, menu, terminal

SLOW = CHILD.replace("config.catalog = lambda harness, cfg=None: ",
                     "config.catalog = lambda harness, cfg=None: __import__('time').sleep(1) or "
                     "[dict(id='acme/flash', label='DeepSeek V4.1 Flash Free', efforts=['high'])]"
                     " * (harness == 'opencode') + ").replace(        # one login is called off
    'provider) or ""', 'provider) or ("" if provider == "acme" else menu._CANCELLED)')


def shown(lines):
    return [" ".join(line.split("│")[1].split()) for line in lines if line.count("│") == 2]


class DropsItsModels(unittest.TestCase):
    def test_kept_on_the_newest_others_off_and_space_takes_one_in_and_out_saved_at_once(self):
        text = TWO.replace('"opus"', '"flash"')        # Opus orchestrates nothing
        screen = Screen(self, child=SLOW, text=text, session=None)
        lines = screen.press(UP + ENTER, shown)
        lit = lambda lines: lines[lines.lit[0]].split("│")[1].split()
        self.assertEqual(lit(lines), ["■", "Opus", "5.5"])      # the first kept
        self.assertIn("Haiku 5.5", screen.text())       # as Claude Code last listed them
        line = lines[lines.index("Claude Code") + 1]        # as wide as the names' column
        self.assertEqual((line.index("┌"), line.index("□") - line.index("┐")), (0, 3))
        lines = screen.frame(lambda lines: "□ Haiku 5" in shown(lines))    # asked again
        self.assertEqual(shown(lines), ["■ Opus 5.5", "□ Sonnet 5.5", "□ Haiku 5"])
        lines = screen.press(DOWN + SPACE, lambda lines: "■ Sonnet 5.5" in shown(lines))
        self.assertEqual(screen.saved()["models"]["sonnet"], dict(
            harness="claude", model="claude-sonnet-5-5", effort="high", provider="acme"))
        screen.press(UP + SPACE, lambda lines: "□ Opus 5.5" in shown(lines))
        self.assertNotIn("opus", screen.saved()["models"])
        screen.press(b"\x1b[<35;40;1M" + SPACE, lambda lines: "■ Opus 5.5" in shown(lines))
        self.assertEqual(screen.saved()["models"]["opus"], tomllib.loads(text)["models"]["opus"])
        screen.press(DOWN + SPACE, lambda lines: "□ Sonnet 5.5" in shown(lines))
        self.assertEqual(screen.saved(), {**tomllib.loads(text), "removed_models": {
            "sonnet": ["acme", "claude", "claude-sonnet-5-5"]}})
        # its last out, its name goes with it: the light on the one there now, which Space leaves be
        lines = screen.press(UP + SPACE + SPACE, lambda lines: "OpenCode ›" in lines)
        self.assertFalse("Claude Code" in lines or shown(lines))
        lines = screen.press(ENTER, lambda lines: "Anthropic log in" in shown(lines))
        self.assertIn("␣ log in", screen.through(DOWN)[-1])
        self.assertEqual(lit(screen.through(SPACE)), ["Anthropic", "log", "in"])    # called off
        acme = next(n for n, line in enumerate(lines, 1) if "Acme log in" in line)
        lines = screen.click(6, acme, lambda lines: shown(lines)[-1] == "Anthropic log in")
        self.assertEqual(lit(lines), ["Anthropic", "log", "in"])        # Acme's line gone
        self.assertEqual(shown(lines)[:-1], [       # asked again: Acme's, of the same name
            "□ DeepSeek V4.1 Flash Free acme/flash",
            "■ DeepSeek V4.1 Flash Free opencode/deepseek-v4.1-flash-free"])
        screen.through(ESC)
        screen.leave()

    def test_the_last_model_stays_and_a_seat_s_page_keeps_the_names_as_headings(self):
        screen = Screen(self, child=SLOW, text=ONE, session=None)
        screen.press(UP + ENTER, lambda lines: "□ Haiku 5" in shown(lines))    # Opus lit
        screen.press(SPACE, lambda lines: "  the config needs one model" in lines)
        self.assertIn("opus", screen.saved()["models"])
        screen.through(ESC)
        screen.leave()
        seat = Screen(self)
        self.assertNotIn("Claude Code ›", seat.through(UP + UP))
        at = seat.frame().index("Claude Code")      # the pointer on it moves no light to Fable
        self.assertEqual(seat.press(f"\x1b[<35;3;{at + 1}M".encode())[at + 1][:3], "  F")
        seat.leave()

    def test_the_second_harness_of_one_name_drops_its_own_and_goes_with_its_last(self):
        child = CHILD.replace("# a login", "config.harness_name = lambda _: 'Acme'\n# a login")
        screen = Screen(self, child=child, text=TWO, session=None)
        acmes = lambda lines: [line for line in lines if line.startswith("Acme")]
        lines = screen.press(DOWN + ENTER, shown)
        self.assertEqual(shown(lines)[0], "■ DeepSeek V4.1 Flash Free")
        self.assertEqual(acmes(screen.through(ESC)), ["Acme", "Acme ›"])
        screen.press(ENTER + SPACE, lambda lines: acmes(lines) == ["Acme ›"] and not shown(lines))
        self.assertNotIn("opencode", screen.saved()["providers"])
        models_page(screen)
        self.assertEqual(opened(screen, DOWN + ENTER, "□ DeepSeek"), "□ DeepSeek V4.1 Flash Free")
        opened(screen, SPACE, "■ DeepSeek")
        self.assertEqual(screen.saved(), tomllib.loads(TWO))
        self.assertEqual(highlighted(screen.through(ESC)), "› Acme  DeepSeek V4.1 Flash Free")
        screen.through(ESC)
        screen.leave()

    def test_a_press_is_answered_off_the_list_as_drawn_whatever_is_listed_since(self):
        cfg = tomllib.loads(TWO)
        _, listed = menu.model_lists(cfg, None)
        rows = [dict(id=f"{provider}/flash", label="Flash 星", efforts=["high"])
                for provider in ("acme", "opencode", "other")]
        with patch.object(config, "catalog_held", side_effect=AssertionError), \
                patch.object(menu, "_saved", return_value=""), \
                patch.object(terminal, "layout_width", return_value=24), \
                patch.object(terminal, "utf8", return_value=False):
            held, press = listed("opencode", (rows, None))
            self.assertEqual([row[0][1] for row in held],
                             ["acme/flash", "opencode/flash", "opencode/deepseek-v4.1-flash-free"])
            self.assertEqual(press(held[0][0]), "OpenCode has not said which providers it has")
            providers = [("acme", "Acme", "payg", ""), ("opencode", "OpenCode", "free", "")]
            live, press = listed("opencode", (rows, providers))
            self.assertEqual([row[2] for row in live[:2]],
                             ["Flash.  acme/flash", "Fl.  opencode/flash"])
            self.assertEqual(press(live[0][0]), "")
            self.assertEqual(cfg["models"]["flash-2"]["mode"], "payg")


if __name__ == "__main__":
    unittest.main()
