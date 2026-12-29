"""`Models` on `c` is a row per harness, each ticking the models its catalog offers in and out.

The owner (20 Oct 2026): "in the config instead of having add model and add provider, it should
instead be just provider options and settings and same for models, where models can be removed
and added".  `■` is a model the config runs, `□` one it does not; Space takes it in, at its
harness's effort as near as it has one, or out, the last model kept; one taken out comes back as
it was.  OpenCode lists the models it runs now, then the config's providers it has no login
for.  `c` runs on a pty (tests/test_config_matrix.py's Screen) in a temporary HOME, the catalogs
and OpenCode's providers faked.
"""

from pathlib import Path
import tempfile
import tomllib
import unittest

from test_config_matrix import DOWN, ENTER, ESC, SPACE, UP, Screen, highlighted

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


def opened(screen, keys, label):
    """`keys` on the Models page, then the line of `label` in the list it opened."""
    lines = screen.press(keys, lambda lines: any(label in line for line in lines))
    return next(line.strip(" ›") for line in lines if label in line)


class ModelsPage(unittest.TestCase):
    def test_a_harness_ticks_its_models_in_and_out(self):
        text = TWO.replace('"opus"', '"flash"')
        screen = Screen(self, child=CHILD, text=text, session=None)
        lines = models_page(screen)
        self.assertEqual([line[2:].split("  ")[0] for line in lines[2:4]],
                         ["Claude Code", "OpenCode"])
        self.assertIn("Opus 5.5", lines[2])
        self.assertEqual(opened(screen, ENTER, "Sonnet 5.5"), "□ Sonnet 5.5")
        self.assertEqual(highlighted(screen.frame()).split(), ["›", "■", "Opus", "5.5"])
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
        screen.press(ESC + ESC, lambda lines: lines[0].startswith("agentkit · config  "))
        screen.leave()
        screen = Screen(self, child=CHILD, text=screen.path.read_text(), session=None)
        models_page(screen)
        self.assertEqual(opened(screen, ENTER + SPACE, "■ Opus 5.5"), "■ Opus 5.5")
        self.assertEqual(screen.saved()["models"]["opus"], {
            "harness": "claude", "model": "claude-opus-5-5", "effort": "high", "provider": "acme"})
        self.assertNotIn("opus", screen.saved().get("removed_models", {}))
        screen.press(ESC + ESC, lambda lines: lines[0].startswith("agentkit · config  "))
        screen.leave()

    def test_a_free_model_takes_its_provider_out_and_back(self):
        screen = Screen(self, child=CHILD, text=TWO, session=None)
        models_page(screen)
        lines = screen.press(DOWN + ENTER, lambda lines: any("■ DeepSeek" in line
                                                             for line in lines))
        self.assertFalse(any("Lyra" in line for line in lines), lines)
        self.assertTrue(any("Anthropic log in" in line for line in lines), lines)
        self.assertEqual(opened(screen, SPACE, "□ DeepSeek"), "□ DeepSeek V4.1 Flash Free")
        self.assertNotIn("opencode", screen.saved()["providers"])
        # listed still once its list is closed and opened again
        self.assertEqual(opened(screen, ESC + ENTER, "□ DeepSeek"), "□ DeepSeek V4.1 Flash Free")
        self.assertEqual(opened(screen, SPACE, "■ DeepSeek"), "■ DeepSeek V4.1 Flash Free")
        # Acme logged in lists nothing: its row goes, the highlight on the last left
        lines = screen.press(DOWN * 2 + ENTER, lambda lines: not any("Acme" in line
                                                                     for line in lines))
        self.assertEqual(highlighted(lines).split(), ["›", "Anthropic", "log", "in"])
        self.assertEqual(screen.saved(), tomllib.loads(TWO))
        screen.press(ESC + ESC, lambda lines: lines[0].startswith("agentkit · config  "))
        screen.leave()

    def test_a_double_click_takes_out_one_of_two_older_releases_of_one_label(self):
        """On its line, where the other comes up, or on `␣ mark`, which the other is lit for."""
        clock = Path(self.enterContext(tempfile.TemporaryDirectory())) / "clock"
        clock.write_text("1000")        # held: no time passes between the two presses
        older = "".join(f'{name} = {{harness = "claude", model = "claude-opus-5-4{dated}", '
                        'provider = "acme"}\n' for name, dated in (("a", ""), ("b", "-20260115")))
        for rows, on in (30, "■ Opus 5.4"), (10, "␣ mark"):     # so few that the key line stays
            screen = Screen(self, child=CHILD, session=None, rows=rows, text=TWO.replace(
                "[models.flash]", older + "[models.flash]"), env={"AK_MOTION_CLOCK": str(clock)})
            models_page(screen)
            screen.press(ENTER, lambda lines: "␣ mark" in lines[-1])
            lines = [screen.through(DOWN) for _ in range(3)][-1]
            row = next(number for number, line in enumerate(lines, 1) if on in line)
            for _ in range(2):
                again = screen.click(lines[row - 1].index(on) + 1, row)
                self.assertIn(on, again[row - 1])
            self.assertEqual(len(screen.saved()["models"]), 3)

    def test_the_last_model_stays(self):
        screen = Screen(self, child=CHILD, text=ONE, session=None)
        models_page(screen)
        before = screen.path.read_bytes()
        lines = screen.press(ENTER + SPACE,
                             lambda lines: any("the config needs one model" in line
                                               for line in lines))
        self.assertEqual(highlighted(lines).split(), ["›", "■", "Opus", "5.5"])
        self.assertEqual(screen.path.read_bytes(), before)
        screen.press(ESC + ESC, lambda lines: lines[0].startswith("agentkit · config  "))
        screen.leave()


if __name__ == "__main__":
    unittest.main()
