"""On `c`, a harness drops its models open, and its name stays when its last model goes, on every
visit while its login is there. On a seat, it stays a heading. Offline on a pty."""

from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from test_a_long_models_list_says_what_it_hides import hidden
from test_config_matrix import DOWN, ENTER, ESC, SPACE, UP, Screen, highlighted
from test_models_page import CHILD, ONE, TWO, shown
from agentkit import config, menu, terminal

SLOW = CHILD.replace("config.catalog = lambda harness, cfg=None: ",
                     "config.catalog = lambda harness, cfg=None: __import__('time').sleep(1) or "
                     "[dict(id='acme/flash', label='DeepSeek V4.1 Flash Free', efforts=['high'])]"
                     " * (harness == 'opencode') + ").replace(        # one login is called off
    'provider) or ""', 'provider) or ("" if provider == "acme" else menu._CANCELLED)')
OLDER = TWO.replace("[models.flash]", "".join(
    f'{name} = {{harness = "claude", model = "claude-opus-5-{n}", provider = "acme"}}\n'
    for name, n in (("a", 4), ("b", 3))) + "[models.flash]")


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
        screen.press(UP + SPACE, lambda lines: "□ Opus 5.5" in shown(lines))
        self.assertIn("Claude Code ›", screen.through(ESC))        # none kept: its name stays
        lines = screen.press(DOWN + ENTER, lambda lines: "Anthropic log in" in shown(lines))
        self.assertIn("␣ log in", screen.through(DOWN)[-1])
        self.assertEqual(lit(screen.through(SPACE)), ["Anthropic", "log", "in"])    # called off
        acme = next(n for n, line in enumerate(lines, 1) if "Acme log in" in line)
        lines = screen.click(6, acme, lambda lines: shown(lines)[-1] == "Anthropic log in")
        self.assertEqual(lit(lines), ["Anthropic", "log", "in"])        # Acme's line gone
        self.assertEqual(shown(lines)[:-1], [       # asked again: Acme's, of the same name
            "□ DeepSeek V4.1 Flash Free acme/flash",
            "■ DeepSeek V4.1 Flash Free opencode/deepseek-v4.1-flash-free"])
        screen.press(UP + SPACE, lambda lines: "  the config needs one model" in lines)
        self.assertIn("flash", screen.saved()["models"])
        screen.through(ESC)
        screen.leave()

    def test_a_model_has_one_name_in_the_list_and_on_its_row(self):
        """Its row's where the config runs it, and its harness's where its id names none."""
        screen = Screen(self, text=TWO, session=None, child=CHILD.replace(
            "('claude-opus-5-5', 'Opus 5.5'",
            "('default', 'Its own model', ['high']), ('claude-opus-5-5', 'Opus'"))
        lines = screen.press(UP + ENTER, lambda lines: "□ Its own model" in shown(lines))
        self.assertEqual(shown(lines)[:2], ["□ Its own model", "■ Opus 5.5"])
        screen.press(UP + SPACE, lambda lines: "■ Its own model" in shown(lines))
        self.assertTrue(any(line.startswith("  Its own model  ") for line in screen.through(ESC)))
        screen.leave()
        kept = {"own": {"model": "default", "label": "Its own model"}}      # by an older ak
        self.assertEqual(config.model_name({"models": kept}, "own"), "own")
        cfg, data = config.shipped(), (config.catalog_table("codex"), None)
        cfg["models"] |= {n: dict(harness="codex", provider="openai", model="default", effort=e)
                          for n, e in (("quick", "low"), ("deep", "high"))}
        rows, press = (listed := menu.model_lists(cfg, None)[0])("codex", data)
        self.assertEqual([t for k, _, t, on in rows if k == ("listed", "default") and on], ["quick, deep"])
        with patch.object(menu, "_saved", return_value=""):
            self.assertEqual(press(("listed", "default")), "")
        self.assertEqual([t for k, _, t, on in listed("codex", data)[0] if k[1] == "default" and not on],
                         ["Codex's own model"])
        ids = ["acme-cloud-router-us/anthropic/claude-sonnet-4-5-20250929",
               "acme-cloud-router-eu/anthropic/claude-sonnet-4-5-20250929",
               "acme-cloud-router-eu/anthropic/claude-sonnet-4-5-20251121", "beta/claude-sonnet-4-5"]
        cfg["models"] |= {f"m{i}": dict(harness="opencode", model=k, provider="anthropic", effort="high")
                          for i, k in enumerate(ids[:3])}
        got = ([dict(id=k, label=f"S {i}" if i < 3 else "Sonnet 4.5", efforts=["high"]) for i, k in enumerate(ids)],
               [(k.split("/")[0], k.split("/")[0], "payg", "") for k in ids])
        with patch.object(terminal, "layout_width", return_value=32):
            self.assertEqual([t for k, _, t, _ in menu.model_lists(cfg, None)[0]("opencode", got)[0] if k[1] in ids],
                             ["Sonnet 4.5  us 20250929", "Sonnet 4.5  eu 20250929",
                              "Sonnet 4.5  eu 20251121", "Sonnet 4.5  beta"])
        self.assertEqual(list(menu._list_tags(
            [f"{p}/claude-sonnet-4-5" for p in ("acme-cloud-router", "acme-cloud-router-eu", "eu")],
            14, str).values()), ["acme-cloud-ro…", "acme-cloud-…eu", "eu"])

    def test_a_seat_s_page_keeps_the_names_as_headings(self):
        seat = Screen(self)
        self.assertNotIn("Claude Code ›", seat.through(UP + UP))
        at = seat.frame().index("Claude Code")      # the pointer on it moves no light to Fable
        self.assertEqual(seat.press(f"\x1b[<35;3;{at + 1}M".encode())[at + 1][:3], "  F")
        seat.leave()

    def test_the_second_harness_of_one_name_drops_its_own_and_stays_with_none(self):
        child = CHILD.replace("# a login", "config.harness_name = lambda _: 'Acme'\n# a login")
        screen = Screen(self, child=child, text=TWO, session=None)
        acmes = lambda lines: [line for line in lines if line.startswith("Acme")]
        self.assertEqual(shown(screen.press(DOWN + ENTER, shown))[0], "■ DeepSeek V4.1 Flash Free")
        self.assertEqual(acmes(screen.through(ESC)), ["Acme", "Acme ›"])
        screen.press(ENTER + SPACE, lambda lines: "□ DeepSeek V4.1 Flash Free" in shown(lines))
        self.assertEqual(acmes(screen.through(ESC)), ["Acme", "Acme ›"])
        self.assertNotIn("opencode", screen.saved()["providers"])
        screen.press(ENTER + SPACE, lambda lines: "■ DeepSeek V4.1 Flash Free" in shown(lines))
        self.assertEqual(screen.saved(), tomllib.loads(TWO))
        screen.through(ESC)
        screen.leave()

    def test_a_double_click_takes_out_one_of_two_older_releases(self):
        """On its line, where the other comes up, or on `␣ on or off`, which the other is lit for."""
        clock = Path(self.enterContext(tempfile.TemporaryDirectory())) / "clock"
        clock.write_text("1000")        # held: no time passes between the two presses
        dated = OLDER.replace("claude-opus-5-3", "claude-opus-5-4-20260115")     # both one label
        for text, rows, on in ((OLDER, 30, "■ Opus 5.4"), (dated, 30, "■ Opus 5.4"),
                               (OLDER, 20, "␣ on or off"),          # so few that the key line stays
                               (dated, 20, "␣ on or off")):
            screen = Screen(self, child=CHILD, session=None, rows=rows, text=text,
                            env={"AK_MOTION_CLOCK": str(clock)})
            lines = screen.press(UP + ENTER, shown)
            while "■ Opus 5.4" not in lines[lines.lit[0]]:
                lines = screen.through(DOWN)
            row = next(number for number, line in enumerate(lines, 1) if on in line)
            for _ in range(2):
                screen.click(lines[row - 1].index(on) + 1, row)
            screen.through(b"")         # the second click done with too, before the save is read
            self.assertEqual([*screen.saved()["models"]], ["opus", "b", "flash"])

    def test_a_list_the_screen_cuts_counts_its_own_models(self):
        full = lambda lines: "□ Haiku 5" in shown(lines)
        every = shown(Screen(self, child=CHILD, session=None, text=OLDER).press(UP + ENTER, full))
        for rows in 15, 11:
            screen = Screen(self, child=CHILD, session=None, rows=rows, text=OLDER)
            screen.press(UP + ENTER, shown)
            for name in every:
                lines = screen.frame(lambda lines: name in lines[lines.lit[0]]      # asked again
                                     and len(shown(lines)) + sum(hidden(lines)) == len(every))
                first, *others = map(every.index, shown(lines))
                self.assertLess(len(others) + 1, len(every))
                self.assertEqual(hidden(lines), (first, len(every) - first - len(others) - 1), lines)
                screen.through(DOWN)

    def test_an_open_list_alone_is_counted_down_to_its_last_model(self):
        every = ["■ Opus 5.5", "□ Sonnet 5.5", "□ Haiku 5", "■ Opus 5.4", "■ Opus 5.3"]
        screen = Screen(self, child=CHILD, session=None, rows=18, text=OLDER)
        screen.press(UP + ENTER, shown)
        for name in every:
            lines = screen.frame(lambda lines: name in lines[lines.lit[0]]
                                 and {*shown(lines)} <= {*every})      # asked again
            first, *others = map(every.index, shown(lines))
            self.assertEqual(hidden(lines), (first, len(every) - first - len(others) - 1), lines)
            screen.through(DOWN)

    def test_a_click_refused_leaves_the_count_of_the_models_below(self):
        """On the only orchestrator marked: why not takes lines, and the row the count's line."""
        every = ["□ Opus 5.5", "■ Sonnet 5.5", "□ Haiku 5", "■ Opus 5.4", "■ Opus 5.3"]
        child = CHILD.replace("# a login", "config.catalog_held = lambda *a, **_kw: config.catalog(*a)\n"
                                           "# a login")     # whole as it comes up
        at = lambda name, lines: next(row for row, line in enumerate(lines, 1) if name in line)
        for rows, cols in ((15, 100), (17, 40)):
            screen = Screen(self, child=child, session=None, rows=rows, cols=cols,
                            text=OLDER.replace("claude-opus-5-5", "claude-sonnet-5-5"))
            row = at("■ Sonnet", screen.click(4, at("Claude Code", screen.frame()), shown))
            lines = screen.click(8, row, lambda lines: "is the only orch" in " ".join(lines))
            first, *others = map(every.index, shown(lines))
            self.assertEqual(hidden(lines), (first, len(every) - first - len(others) - 1), lines)
            self.assertIn("■ Sonnet", lines[row - 1])      # where it was clicked

    def test_the_model_after_one_held_at_the_top_shows_and_not_the_harness_over_it(self):
        """As a click that saves gives back the lines a failed save's words took, under the pointer."""
        child = CHILD.replace("# a login", """def once(*_a, save=config.save, **_kw):
    config.save = save
    raise OSError("cannot save config\\nresource temporarily unavailable")
config.save, config.catalog_held = once, lambda *a, **_kw: config.catalog(*a)
# a login""")
        screen = Screen(self, child=child, session=None, rows=10, cols=100, text=TWO)
        screen.press(UP + ENTER + DOWN + SPACE, lambda lines: "cannot save" in " ".join(lines))
        lines = screen.click(6, 3, lambda lines: "■ Sonnet 5.5" in shown(lines))
        self.assertEqual((shown(lines), hidden(lines)), (["■ Sonnet 5.5", "□ Haiku 5"], (1, 0)))

    def test_a_model_listed_since_is_counted_with_the_pointer_on_the_last_one_shown(self):
        child = CHILD.replace("# a login", """catalog, asked = config.catalog, os.path.expanduser("~/asked")
config.catalog_held = lambda *a, **_kw: catalog(*a)[:2]
def late(*a):
    while not os.path.exists(asked):
        __import__("time").sleep(.02)
    return catalog(*a)
config.catalog = late
# a login""")
        screen = Screen(self, child=child, session=None, rows=15, text=TWO)
        lines = screen.press(UP + ENTER, shown)
        row = max(number for number, line in enumerate(lines, 1) if "│" in line)
        screen.press(f"\x1b[<35;6;{row}M".encode())
        (screen.path.parent.parent / "asked").touch()
        lines = screen.frame(lambda lines: len(shown(lines)) + sum(hidden(lines)) == 3)
        self.assertEqual(lines.lit[0], row - 1)     # and stays under the pointer

    def test_a_press_is_answered_off_the_list_as_drawn_whatever_is_listed_since(self):
        cfg = tomllib.loads(TWO)
        listed, stand = menu.model_lists(cfg, None)
        rows = [dict(id=f"{provider}/flash", label="Flash 星", efforts=["high"])
                for provider in ("acme", "opencode", "openai")]
        with patch.object(config, "catalog_held", side_effect=AssertionError), \
                patch.object(menu, "_saved", return_value=""), \
                patch.object(terminal, "layout_width", return_value=24), \
                patch.object(terminal, "utf8", return_value=False):
            held, press = listed("opencode", (rows, None))
            self.assertEqual([row[0][1] for row in held],
                             ["acme/flash", "opencode/flash", "opencode/deepseek-v4.1-flash-free"])
            self.assertEqual(press(held[0][0]), "OpenCode has not said which providers it has")
            providers = [("acme", "Acme", "payg", ""), ("openai", "OpenAI", "payg", "")]
            live, press = listed("opencode", (rows, providers))
            self.assertEqual([row[2] for row in live[:2]],
                             ["Flash.  acme/flash", "Flas.  openai/flash"])
            self.assertEqual(press(live[1][0]), "")
            self.assertEqual(cfg["models"]["flash-2"]["mode"], "payg")
            self.assertIn("codex", stand())


def names(lines):
    return [line.rstrip(" ›") for line in lines if line.startswith(("Claude", "Codex", "OpenC"))]


class EmptiedHarness(unittest.TestCase):
    def test_it_keeps_its_place_and_its_models_come_back_to_it_on_this_visit_and_the_next(self):
        # Claude Code by a login that no shipped model names
        text = TWO.replace("anthropic = ", "#").replace('"opus"', '"flash"')
        both = ["Claude Code", "OpenCode"]
        screen = Screen(self, child=CHILD, text=text, session=None)
        for mark, left in (("□", ["flash"]), ("■", ["opus", "flash"]), ("□", ["flash"])):
            screen.press((UP + ENTER) * (not shown(screen.frame())) + SPACE,
                         lambda lines: f"{mark} Opus 5.5" in shown(lines))
            self.assertEqual(list(screen.saved()["models"]), left)
        self.assertEqual(names(screen.through(ESC)), both)
        screen.leave()
        screen = Screen(self, child=CHILD, text=screen.path.read_text(), session=None)
        self.assertEqual(names(screen.frame()), both)
        screen.press(UP * 2 + ENTER, lambda lines: "□ Haiku 5" in shown(lines))
        screen.press(SPACE, lambda lines: "■ Opus 5.5" in shown(lines))
        self.assertEqual([(name, entry["provider"]) for name, entry in screen.saved()[
            "models"].items()], [("opus", "acme"), ("flash", "opencode")])
        screen.through(ESC)
        screen.leave()

    def test_opencode_stays_though_its_free_login_goes_with_its_last_model(self):
        free = lambda mark: lambda lines: f"{mark} DeepSeek V4.1 Flash Free" in shown(lines)
        screen = Screen(self, child=CHILD, text=TWO, session=None)
        screen.press(DOWN + ENTER + SPACE, free("□"))
        screen.press(SPACE, free("■"))
        self.assertEqual(screen.saved(), tomllib.loads(TWO))        # its login's name and all
        screen.press(SPACE, free("□"))
        screen.through(ESC)
        screen.leave()
        self.assertNotIn("opencode", screen.saved()["providers"])
        screen = Screen(self, child=CHILD, text=screen.path.read_text(), session=None)
        self.assertEqual(names(screen.frame()), ["Claude Code", "OpenCode"])
        # what pays for it is known once its logins are listed
        screen.press(DOWN + ENTER, lambda lines: free("□")(lines) and "Acme log in" in shown(lines))
        screen.press(SPACE, free("■"))
        self.assertEqual(screen.saved()["providers"]["opencode"]["mode"], "free")
        screen.through(ESC)
        screen.leave()

    def test_another_s_free_login_stays_this_visit_and_comes_back_with_its_model(self):
        free = lambda mark: lambda lines: f"{mark} DeepSeek V4.1 Flash Free" in shown(lines)
        text = TWO.replace('provider = "opencode"', 'provider = "zen"').replace(
            'opencode = {mode', 'zen = {mode')
        screen = Screen(self, child=CHILD, text=text, session=None)
        screen.press(DOWN + ENTER + SPACE, free("□"))
        self.assertNotIn("zen", screen.saved()["providers"])
        self.assertEqual(names(screen.through(ESC)), ["Claude Code", "OpenCode"])
        screen.press(ENTER + SPACE, free("■"))
        self.assertEqual(screen.saved(), tomllib.loads(text))
        screen.through(ESC)
        screen.leave()

    def test_one_with_no_login_holds_no_place_and_opencode_s_own_is_listed_before_it_answers(self):
        cfg, free = tomllib.loads(TWO), "opencode/deepseek-v4.1-flash-free"
        opus, flash = cfg["models"].values()
        cfg["models"] = {"old": {**opus, "provider": "lost"}, "flash": flash, "opus": opus}
        cfg["defaults"] = {"orchestrator": "flash", "workers": ["flash"]}
        listed, stand = menu.model_lists(cfg, None)
        stood = stand()
        with patch.object(menu, "_saved", return_value=""):
            for models in ["old", "flash"], ["old", "flash", "opus"]:
                self.assertEqual(listed("claude", ([], None))[1](("listed", opus["model"])), "")
                self.assertEqual((list(cfg["models"]), list(stood := stand(stood))),
                                 (models, ["opencode", "claude"]))
        del cfg["models"]["flash"], cfg["providers"]["opencode"]        # on an earlier visit
        listed = menu.model_lists(cfg, None)[0]
        rows = [dict(id=free, label="Flash", efforts=["max"])]
        self.assertEqual([row[0][1] for row in listed("opencode", (rows, None))[0]], [free])

    def test_its_name_stays_as_a_model_comes_in_by_add_a_subscription(self):
        def to(row):
            while row not in highlighted(screen.frame()):
                screen.through(DOWN)
        opus = next(line for line in TWO.splitlines(True) if line.startswith("opus"))
        text = TWO.replace(opus, "").replace("[providers]", "[models.opus]\n" + opus[8:-2].replace(
            ", ", "\n") + "\n[providers]")
        child = CHILD.replace("# a login", "config.harness_present = lambda _: True\n# a login")
        screen = Screen(self, child=child, text=text, session=None)
        screen.press(UP + ENTER, lambda lines: "■ DeepSeek V4.1 Flash Free" in shown(lines))
        screen.press(SPACE, lambda lines: "□ DeepSeek V4.1 Flash Free" in shown(lines))
        self.assertEqual(names(screen.through(ESC)), ["OpenCode", "Claude Code"])
        for row, opens in (("Subscriptions", "subscriptions"), ("+ add", "add a subscription")):
            to(row)
            screen.press(ENTER, lambda lines: opens in lines[0])
        to("another provider")
        for lit in "DeepSeek", "max":
            screen.press(ENTER, lambda lines: lit in highlighted(lines))
        screen.press(ENTER, lambda lines: lines[0].startswith("agentkit · config · subscriptions"))
        lines = screen.press(ESC, lambda lines: lines[0].startswith("agentkit · config  "))
        self.assertEqual(names(lines), ["OpenCode", "Claude Code"])
        self.assertEqual(list(screen.saved()["models"]), ["flash", "opus"])
        screen.leave()

    def test_one_that_lists_nothing_says_so_once_it_has_answered_and_takes_no_press(self):
        text = ONE + 'openai = {mode = "subscription"}\n'      # on Codex, which lists none
        child = SLOW.replace("# a login", "config.catalog_held = lambda *_, **_kw: []\n# a login")
        screen = Screen(self, child=child, text=text, session=None)
        screen.press(DOWN + ENTER, lambda lines: "none listed" in shown(lines))
        self.assertIn("reading its models", screen.text())      # until it had answered
        self.assertEqual(screen.through(SPACE)[-1], "  ↑↓ move   ⏎ close the list   esc back")
        screen.through(ESC)
        screen.leave()

    def test_a_listing_that_fails_says_why_and_a_harness_gone_elsewhere_closes_its_list(self):
        child = CHILD.replace("# a login", "def fail(*_, **_kw): raise config.Error('no network')\n"
                              "config.catalog = fail\nkey = menu.matrix_key\n"
                              # `c` is at rest where no work it waits on is over as it waits
                              "menu.matrix_key = lambda title, *a, going=None, **k: key(title + ("
                              "' over' if going and not going() else ' at rest'), *a, going=going, "
                              "**k)\n# a login")
        screen = Screen(self, child=child, text=TWO.replace('"opus"', '"flash"'), session=None)
        lines = screen.press(UP + ENTER, lambda lines: "  config: no network" in lines
                             and "at rest" in lines[0])
        self.assertIn("■ Opus 5.5", shown(lines))
        screen.path.write_text(screen.path.read_text().replace("opus = {", "#").replace(
            "anthropic = {", "#").replace("acme = {", "#"))
        screen.frame(lambda lines: "OpenCode ›" in lines and not shown(lines))
        screen.leave()

    def test_they_stand_in_the_models_order_one_with_none_behind_those_it_stood_behind(self):
        cfg = tomllib.loads(TWO.replace("[providers]", "[providers]\nopenai = {}"))
        order = lambda *stood: list(config.model_harnesses(cfg, *stood))
        self.assertEqual(order(), ["claude", "codex", "opencode"])      # as the shipped default's
        drawn = [terminal.plain(line) for line in menu.config_body(cfg)[0]]     # with no keyboard
        self.assertEqual(names(drawn), ["Claude Code", "Codex", "OpenCode"])
        self.assertEqual(order(["codex", "claude"]), ["codex", "claude", "opencode"])
        cfg["models"] = dict(reversed(cfg["models"].items()))
        self.assertEqual(order(), ["opencode", "claude", "codex"])      # whatever the logins' order
        # remembered as an older ak did; one whose login is gone, not its own, stands no more
        cfg = {"defaults": {"removed_choices": {"flash": ["opencode", "opencode", "x"],
                                                "old": ["xai", "grokbuild", "y"]}},
               "models": {}, "providers": {"acme": {}},
               "removed_models": {"o": ["acme", "claude", "z"]}}
        self.assertEqual(order(), ["claude", "opencode"])


if __name__ == "__main__":
    unittest.main()
