"""A harness's name on `c` drops a list open that ticks the models its catalog offers in and out.

The owner (20 Oct 2026): "in the config instead of having add model and add provider, it should
instead be just provider options and settings and same for models, where models can be removed
and added".  `■` is a model the config runs, `□` one it does not; Space takes it in, at its
harness's effort as near as it has one, or out, the last model kept; one taken out comes back as
it was.  OpenCode lists the models it runs now, then the config's providers it has no login
for.  `c` runs on a pty (tests/test_config_matrix.py's Screen) in a temporary HOME, the catalogs
and OpenCode's providers faked.
"""

import tomllib
import unittest

from test_config_matrix import DOWN, ENTER, ESC, SPACE, UP, Screen, highlighted
from agentkit import menu

TO_MAX = ["low", "medium", "high", "xhigh", "max"]
CATALOGS = {"claude": [("claude-opus-5-5", "Opus 5.5", TO_MAX),
                       ("claude-sonnet-5-5", "Sonnet 5.5", TO_MAX[:3]),
                       ("claude-haiku-5", "Haiku 5", TO_MAX)],
            "opencode": [("anthropic/lyra-1", "Lyra 1", ["low", "high"]),
                         ("opencode/deepseek-v4.1-flash-free", "DeepSeek V4.1 Flash Free",
                          ["max"])]}
CHILD = r"""
import os, sys
sys.path.insert(0, os.environ["MATRIX_REPO"])
from contextlib import closing
from agentkit import config, menu, terminal, update, usage

config.catalog = lambda harness, cfg=None: [{"id": model, "label": label, "efforts": efforts}
                                  for model, label, efforts in %r.get(harness, [])]
# a login succeeds; Acme, logged in, lists no model
logged = set()
menu._adapter_verbs = lambda keyboard, harness, verbs, picked, provider=None, **_kw: (
    logged.add(provider) or "")
config.listed_providers = lambda harness: [("opencode", "OpenCode", "free", ""),
                                           ("anthropic", "Anthropic", "", ""),
                                           ("acme", "Acme", "payg" if "acme" in logged else "", "")]
update.version = lambda harness: ""
update.agentkit_version = lambda: "abc1234"
usage.collect = lambda cfg, **kwargs: usage.Readings({})
with closing(terminal.Keyboard()) as keyboard:
    menu.show_config(False, keyboard)
print("<left>", flush=True)
""" % (CATALOGS,)
TWO = """[defaults]
orchestrator = "opus"
workers = ["opus"]
[models]
opus = {harness = "claude", model = "claude-opus-5-5", effort = "xhigh", provider = "acme"}
[models.flash]
harness = "opencode"
model = "opencode/deepseek-v4.1-flash-free"
effort = "max"
provider = "opencode"
[providers]
anthropic = {mode = "subscription"}   # shipped to run on Claude Code, which runs acme here
acme = {mode = "subscription"}
opencode = {mode = "free", name = "OpenCode", colour = "#123456"}
"""
ONE = TWO.split("[models.flash]")[0] + '[providers]\nacme = {mode = "subscription"}\n'


def models_page(screen):
    """`c`, the highlight walked down onto `Models`, and Enter: the page it opens."""
    lines = screen.frame()
    for _ in range(20):
        if highlighted(lines).startswith("› Models"):
            return screen.press(ENTER,
                                lambda lines: lines[0].startswith("agentkit · config · models"))
        lines = screen.through(DOWN)        # not a late draw's screen, a row behind
    screen.case.fail(f"no `Models` row: {lines}")


def shown(lines):
    """What each line of the list open on `c` says."""
    return [" ".join(line.split("│")[1].split()) for line in lines if line.count("│") == 2]


def opened(screen, keys, label):
    """`keys` on `c`, then the line of `label` in the list open there."""
    lines = screen.press(keys, lambda lines: any(label in row for row in shown(lines)))
    return next(row for row in shown(lines) if label in row)


def lit(lines):
    return " ".join(lines[lines.lit[0]].split("│")[1].split())


class ModelsPage(unittest.TestCase):
    def test_a_harness_ticks_its_models_in_and_out(self):
        text = TWO.replace('"opus"', '"flash"')
        screen = Screen(self, child=CHILD, text=text, session=None)
        catalog = ["■ Opus 5.5", "□ Sonnet 5.5", "□ Haiku 5"]       # once its listing has landed
        lines = screen.press(UP + ENTER, lambda lines: shown(lines) == catalog)
        self.assertEqual(lit(lines), "■ Opus 5.5")
        # in: named from its label, at the effort of its harness's first model as near as it goes
        self.assertEqual(opened(screen, DOWN + SPACE, "■ Sonnet 5.5"), "■ Sonnet 5.5")
        self.assertEqual(screen.saved()["models"]["sonnet"],
                         {"harness": "claude", "model": "claude-sonnet-5-5", "effort": "high",
                          "provider": "acme"})
        # opus out and back: its entry as it was, under its own name
        self.assertEqual(opened(screen, UP + SPACE, "□ Opus 5.5"), "□ Opus 5.5")
        self.assertNotIn("opus", screen.saved()["models"])
        self.assertEqual(opened(screen, SPACE, "■ Opus 5.5"), "■ Opus 5.5")
        self.assertEqual(screen.saved()["models"]["opus"], {
            "harness": "claude", "model": "claude-opus-5-5", "effort": "xhigh", "provider": "acme"})
        self.assertEqual(opened(screen, DOWN + SPACE, "□ Sonnet 5.5"), "□ Sonnet 5.5")
        self.assertNotIn("sonnet", screen.saved()["models"])
        # with none left on Claude Code, one comes in under the provider shipped to run there
        self.assertEqual(opened(screen, UP + SPACE, "□ Opus 5.5"), "□ Opus 5.5")
        self.assertEqual(opened(screen, DOWN * 2 + SPACE, "■ Haiku 5"), "■ Haiku 5")
        self.assertEqual(screen.saved()["models"]["haiku"], {
            "harness": "claude", "model": "claude-haiku-5", "effort": "high",
            "provider": "anthropic"})
        self.assertEqual(opened(screen, SPACE, "□ Haiku 5"), "□ Haiku 5")
        self.assertEqual(opened(screen, UP * 2 + SPACE, "■ Opus 5.5"), "■ Opus 5.5")
        self.assertEqual(screen.saved(), {**tomllib.loads(text), "removed_models": {
            "sonnet": ["acme", "claude", "claude-sonnet-5-5"],
            "haiku": ["anthropic", "claude", "claude-haiku-5"]}})
        # After reopening `c`, the file remembers Opus's provider but no longer its effort.
        self.assertEqual(opened(screen, SPACE, "□ Opus 5.5"), "□ Opus 5.5")
        screen.through(ESC)
        screen.leave()
        screen = Screen(self, child=CHILD, text=screen.path.read_text(), session=None)
        screen.press(UP * 2 + ENTER, lambda lines: shown(lines) == ["□ Opus 5.5", *catalog[1:]])
        self.assertEqual(opened(screen, SPACE, "■ Opus 5.5"), "■ Opus 5.5")
        self.assertEqual(screen.saved()["models"]["opus"], {
            "harness": "claude", "model": "claude-opus-5-5", "effort": "high", "provider": "acme"})
        self.assertNotIn("opus", screen.saved().get("removed_models", {}))
        screen.through(ESC)
        screen.leave()

    def test_a_free_model_takes_its_provider_out_and_back(self):
        screen = Screen(self, child=CHILD, text=TWO, session=None)
        lines = screen.press(DOWN + ENTER, lambda lines: "Anthropic log in" in shown(lines))
        self.assertEqual(lit(lines), "■ DeepSeek V4.1 Flash Free")
        self.assertFalse(any("Lyra" in line for line in lines), lines)
        self.assertEqual(opened(screen, SPACE, "□ DeepSeek"), "□ DeepSeek V4.1 Flash Free")
        self.assertNotIn("opencode", screen.saved()["providers"])
        # listed still once its list is closed and opened again
        self.assertEqual(opened(screen, ESC + ENTER, "□ DeepSeek"), "□ DeepSeek V4.1 Flash Free")
        self.assertEqual(opened(screen, SPACE, "■ DeepSeek"), "■ DeepSeek V4.1 Flash Free")
        # Acme logged in lists nothing: its row goes, the highlight on the last left
        lines = screen.press(DOWN * 2 + SPACE, lambda lines: not any("Acme" in row
                                                                     for row in shown(lines)))
        self.assertEqual(lit(lines), "Anthropic log in")
        self.assertEqual(screen.saved(), tomllib.loads(TWO))
        screen.through(ESC)
        screen.leave()

    def test_the_last_model_stays(self):
        screen = Screen(self, child=CHILD, text=ONE, session=None)
        before = screen.path.read_bytes()
        lines = screen.press(UP + ENTER + SPACE,
                             lambda lines: any("the config needs one model" in line
                                               for line in lines))
        self.assertEqual(lit(lines), "■ Opus 5.5")
        self.assertEqual(screen.path.read_bytes(), before)
        screen.through(ESC)
        screen.leave()

    def test_what_a_press_says_takes_the_place_of_the_line_under_the_page(self):
        no_seat = CHILD.replace("with closing(", "menu.orch.listing = lambda **_kw: []\n"
                                "menu.orch.tmux_out = lambda *_a, **_kw: (0, '')\nwith closing(")
        # the harness's own listing landed, not the one held from before
        landed = lambda lines: any("□ Haiku 5 " in f"{line} " for line in lines)
        for page, keys, ready, own, press, said, child in (
                (Screen.frame, UP + ENTER, landed, "Version abc1234", SPACE,
                 "the config needs one model", CHILD),
                (models_page, ENTER, landed, menu.TICKS_NOTE, SPACE,
                 "the config needs one model", CHILD),
                (Screen.frame, UP, lambda lines: "Claude Code ›" in lines, "Version abc1234", b"a",
                 "no session to apply them to", no_seat)):
            with self.subTest(own=own, said=said):
                screen = Screen(self, child=child, text=ONE, session=None)
                page(screen)
                drawn = screen.press(keys, lambda lines: ready(lines) and f"  {own}" in lines)
                lines = screen.press(press, lambda lines: f"  {said}" in lines)
                # the header's clock aside
                self.assertEqual(lines[1:], [line.replace(own, said) for line in drawn[1:]])

    def test_a_refused_click_s_word_leaves_the_count_of_the_rows_below(self):
        models = [(name, name, ["high"]) for name in ("Nova", "Lyra", "Astra", "Vega")]
        longer = CHILD.replace(repr(CATALOGS), repr(
            {**CATALOGS, "claude": models + CATALOGS["claude"]}))
        audit = CHILD.replace("menu.show_config(False, keyboard)",
                              "keyboard.take() and menu.config_audit(config.load())")
        three = TWO + """[models.extra]
harness = "claude"
model = "claude-sonnet-5-5"
provider = "acme"
"""
        for page, keys, child, text, rows, cols, said in (
                (Screen.frame, UP + ENTER, longer, TWO, 16, 60, "mark another"),
                (models_page, ENTER, longer, TWO, 15, 70, "another first"),
                (Screen.frame, DOWN * 3 + ENTER, audit, three, 14, 72, "must name a")):
            with self.subTest(cols=cols):
                screen = Screen(self, child=child, text=text, session=None, rows=rows, cols=cols,
                                metered=False)
                page(screen)
                lines = screen.press(keys, lambda lines: "■ Opus 5.5" in str(lines)
                                     and "  ↓ 2 more" in lines)
                at = next(n for n, line in enumerate(lines, 1) if "■ Opus 5.5" in line)
                lines = screen.click(6, at, lambda lines: said in str(lines))
                self.assertIn("■ Opus 5.5", str(lines))
                self.assertIn("  ↓ 2 more", lines)

    def test_a_click_bringing_a_taller_line_back_leaves_the_count_of_the_rows_below(self):
        more = [(name, name, ["high"]) for name in ("Nova", "Lyra", "Astra", "Vega", "Orion")]
        longer = CHILD.replace(repr(CATALOGS), repr(
            {**CATALOGS, "claude": CATALOGS["claude"] + more}))
        token = longer.replace("# a login", '''from agentkit import watch
watch.token_standing = lambda: "claude worker token expires 2027-01-10 (in 9 days)"
# a login''')
        for page, keys, child, rows, back in ((models_page, ENTER, longer, 14, "the config."),
                                              (Screen.frame, UP + ENTER, token, 15, "token expires")):
            with self.subTest(back=back):
                screen = Screen(self, child=child, text=ONE, session=None, rows=rows, cols=60,
                                metered=False)
                page(screen)
                # the harness's own listing landed, not the one held from before
                screen.press(keys, lambda lines: "□ Sonnet 5.5" in str(lines))
                lines = screen.press(SPACE, lambda lines: "  the config needs one model" in lines
                                     and "  ↓ " in str(lines))
                at, line = [(n, line) for n, line in enumerate(lines, 1) if "□" in line][-1]
                name = line.partition("□ ")[2].split("  ")[0].split("│")[0].strip()
                lines = screen.click(6, at, lambda lines: back in str(lines))
                self.assertIn(f"■ {name}", str(lines))
                self.assertTrue(any(line.startswith("  ↓ ") for line in lines), lines)

    def test_a_press_or_a_hover_wrapping_the_keys_leaves_the_count_of_the_efforts_below(self):
        refused = CHILD.replace("# a login", '''def refused(*_a, **_kw):
    raise OSError("Read-only file system")
config.save = refused
# a login''')
        keeps = "  Keep an orchestrator selected."
        for child, before, clicks in ((refused, b"", "Read-only file system"),
                                      (CHILD, b"", "■ low, "), (CHILD, SPACE, "■ low, ")):
            for hover in (False, True):
                with self.subTest(before=before, clicks=clicks, hover=hover):
                    screen = Screen(self, child=child, text=ONE.replace("xhigh", "low"),
                                    session=None, rows=16, cols=45, metered=False)
                    screen.frame()
                    lines = screen.press(ENTER, lambda lines: "│ □ medium" in str(lines))
                    if before:
                        lines = screen.press(before, lambda lines: keeps in lines)
                    at = max(n for n, line in enumerate(lines, 1) if "│ □" in line)
                    if hover:
                        row = lines[at - 1]
                        lines = screen.press(f"\x1b[<35;21;{at}M".encode(),
                                             lambda lines: "  esc back" in lines)
                        self.assertEqual(lines[at - 1], row)      # still under the pointer
                        self.assertTrue(any(line.startswith("  ↓ ") for line in lines), lines)
                    lines = screen.click(21, at, lambda lines: clicks in str(lines))
                    self.assertIn("  esc back", lines)
                    self.assertTrue(any(line.startswith("  ↓ ") for line in lines), lines)


if __name__ == "__main__":
    unittest.main()
