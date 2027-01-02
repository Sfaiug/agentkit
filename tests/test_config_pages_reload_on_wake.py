"""A harness's list on `c`, and Weekly audit, Settings and Subscriptions, pages it opens, show
config.toml as another process saved it while they were open, on the draw the warm server's word
wakes (`menu._HubWake`); `c` back holds it too, so its next save keeps it.  What a page made of
the read before goes with it: an open list closes, a field's save is refused (`menu.Changed`) as
a save read after a draw over a file changed since is, and a harness's list keeps the new read's
rows and providers and forgets what it took out of the old.  A config handed to a page that no
screen holds is drawn as handed and left so.

Offline: a throwaway HOME, every screen's key read (`menu.matrix_key`) a script, the other
process's save made in one of them.
"""

from contextlib import redirect_stdout
import copy
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, menu, terminal, update, usage  # noqa: E402

# the model another process adds, as watch.follow_model adds one a seat picked
ADDED = {"harness": "claude", "model": "claude-acme-1", "effort": "high", "provider": "anthropic"}


def saved(change):
    """Another process's save: config.toml read, `change`d and saved."""
    cfg = config.load()
    change(cfg)
    config.save(cfg)


def key(act, here=None, first=lambda: None):
    """A read of a key: `first` done, then `act` on `here`, else where the highlight is."""
    return lambda at, _rows: (first(), (act, here or at))[1]


class Keyboard:
    def take(self):
        return True


class ReloadOnWake(Sandbox):
    def setUp(self):
        super().setUp()
        config.save(self.cfg)
        for target, name, value in ((update, "agentkit_version", lambda: "abc1234"),
                                    (config, "catalog", lambda *_a: []),
                                    (usage, "collect", lambda *_a, **_kw: usage.Readings({}))):
            self.stack.enter_context(patch.object(target, name, side_effect=value))
        self.first = menu.config_models(self.cfg)[0]

    def keyed(self, *reads, opens=None):
        """`c` opened over no seat, or what `opens` opens, each of `reads` answering a read of a
        key in turn, given the highlight and the rows; each read's (title, its lines and note as
        plain text, its rows, the highlight)."""
        drawn, reads = [], iter(reads)

        def matrix_key(title, body, _places, rows, here, top, note, *_a, **_kw):
            drawn.append((title, terminal.plain("\n".join([*body, str(note)])), rows, here))
            act, moved = next(reads)(here, rows)
            if act in menu.over.TABS:
                raise menu.over.Pressed(("tab", act))
            return act, moved, None, top
        with patch.object(menu, "matrix_key", matrix_key), redirect_stdout(io.StringIO()):
            (opens or (lambda: menu.show_config(False, Keyboard(), None)))()
        return drawn

    def woken(self, row, change):
        """`c`'s `row` or tab opened; on the page, the other save and the word; then back, Space on
        `c`'s first model's orchestrator mark.  The page's draw after the word."""
        config.save(self.cfg, {**self.cfg["defaults"], "role_choices": {}})  # reset defaults pool
        self.assertNotEqual(config.load()["defaults"]["orchestrator"], self.first)  # Space moves it
        opens, back = ("Settings", "Models") if row[1] == "Settings" else ("enter", "back")
        drawn = self.keyed(key(opens, row), key(None, first=change), key(back),
                           key("space", ("model", self.first)), key("back"))
        self.assertEqual(config.load()["defaults"]["orchestrator"], self.first)    # taken
        return drawn[2]

    def test_each_page_draws_the_file_saved_while_it_was_open_and_c_back_keeps_it(self):
        dropped = list(self.cfg["providers"])[-1]
        for row, change, shown, kept in (
                (("harness", "claude"),
                 lambda: config.add_model(config.load(), dict(ADDED), "Acme 1"),
                 lambda text, _: "Acme 1" in text,
                 lambda cfg: any(entry["model"] == ADDED["model"]
                                 for entry in cfg["models"].values())),
                # off `c`'s rows (AUDIT), its page kept
                (menu.AUDIT, lambda: saved(lambda cfg: cfg.update(audit={"workers": []})),
                 lambda text, _: "nobody" in text,
                 lambda cfg: cfg["audit"] == {"workers": []}),
                (("row", "Settings"), lambda: saved(lambda cfg: cfg.update(review_rounds=5)),
                 lambda text, _: "gets 5 reviews" in text,
                 lambda cfg: cfg["review_rounds"] == 5),
                (("row", "Subscriptions"), lambda: saved(
                    lambda cfg: config.remove_provider(cfg, dropped)),
                 lambda _, rows: len(rows) - 1 == len(menu.usage_rows(config.load())),
                 lambda cfg: dropped not in cfg["providers"])):
            with self.subTest(row[1]):
                title, text, rows, _ = self.woken(row, change)
                self.assertEqual(title, "config" + f" · {row[1].lower()}" * (row[0] == "row"))
                self.assertTrue(shown(text, rows), text)
                self.assertTrue(kept(config.load()))             # `c`'s save kept the edit

    def test_an_invalid_limit_closes_settings_on_the_next_press(self):
        path = config.HOME / config.CONFIG_NAME
        drawn = self.keyed(key("Settings"),
                           key(None, first=lambda: path.write_text("review_rounds = -1\n")),
                           key("space"), key("back"))
        self.assertIn(menu.CHANGED, drawn[-1][1])
        self.assertIn("review_rounds", drawn[-1][1])

    def test_settings_saves_nothing_over_a_file_changed_since_its_draw(self):
        row = ("row", "review_rounds", 1)
        drawn = self.keyed(
            key("Settings"), key("enter", row[:2]),
            key("space", row, first=lambda: config.add_model(config.load(), dict(ADDED), "Acme 1")),
            key("back"))
        self.assertIn(menu.CHANGED, drawn[-1][1])           # the page closed, `c` says why
        self.assertEqual(config.host_policy(config.load())["review_rounds"], 3)
        self.assertIn(ADDED["model"], [one["model"] for one in config.load()["models"].values()])

    def test_settings_keys_clicks_and_pointer_each_light_one_setting_or_row(self):
        pause, review, lines = (("row", name) for name in (
            menu.settings_page.PAUSE, "review_rounds", "executor_lines"))
        drawn = self.keyed(
            key("Settings"),
            key("enter", review),                       # Enter or a click on a setting: its row
            key(None, ("row", "extra_rounds")),         # the pointer passing another: as it was
            key("up", pause), key("enter", review), key("back"),        # off its first row, or Esc
            key(None, pause), key("down", (*pause, True)),
            key("enter", lines), key(None, (*lines, 400)),
            key(None, first=lambda: saved(lambda cfg: cfg.update(executor_lines=50))),  # row gone
            *[key("back")] * 3)
        self.assertEqual([here for title, _, _, here in drawn if title == "config · settings"], [
            lines, (*review, 3), (*review, 3), review, (*review, 3), review, pause, (*pause, False),
            (*lines, 300), (*lines, 400), (*lines, 50), lines])

    def test_a_list_open_across_the_draw_closes_and_opened_again_picks_from_the_read(self):
        drawn = self.keyed(key("enter", menu.AUDIT), key("enter", ("row", 1)),
                           key(None, first=lambda: saved(lambda cfg: cfg.update(
                               audit={"on": True}))),
                           key("enter"),
                           lambda here, _: ("space", (*here[:2], config.offered(
                               self.cfg).index(self.first))),
                           key("back"), key("back"), key("back"))
        _, _, rows, here = drawn[3]          # drawn after the word: no choice, its row lit
        self.assertEqual((here, [row for row in rows if len(row) == 3]), (("row", 1), []))
        self.assertEqual(config.load()["audit"], {"on": True, "orchestrator": self.first})

    def test_a_field_open_across_the_draw_saves_nothing(self):
        def typed(_lead, _hint, around, **_kw):     # the other save while it is typed in
            saved(lambda cfg: cfg.update(money={"currency": "EUR"}))
            around("19")
            return "19"
        with patch.object(terminal, "field", side_effect=typed), patch.object(
                menu, "login_notes", lambda subs, _now=None: [("", "", "acme")] * len(subs)):
            drawn = self.keyed(key("enter", ("row", "Subscriptions")), key("enter", ("sub", 1)),
                               key("back"))
        self.assertIn(menu.CHANGED, drawn[-1][1])           # the page closed, `c` says why
        self.assertEqual(config.load()["money"], {"currency": "EUR"})

    def test_subscriptions_keeps_its_highlight_on_a_login_the_read_moves(self):
        first, lit = menu.usage_rows(self.cfg)[:2]

        def more(cfg):              # another login listed above the lit one
            cfg["providers"][first[0]]["accounts"] = [config.DEFAULT_ACCOUNT, "acme-extra"]
        drawn = self.keyed(key("enter", ("row", "Subscriptions")),
                           key(None, ("sub", 2), first=lambda: saved(more)),
                           key("back"), key("back"))
        rows = menu.usage_rows(config.load())
        self.assertEqual(menu.subscription(rows[drawn[2][3][1] - 1]), menu.subscription(lit))

    def test_a_save_over_a_file_changed_since_the_draw_is_still_refused(self):
        drawn = self.keyed(key("enter", menu.AUDIT),
                           key("space", ("row", 0), first=lambda: saved(lambda cfg: cfg.update(
                               review_rounds=5))),
                           key("back"))
        self.assertIn(menu.CHANGED, drawn[-1][1])
        cfg = config.load()
        self.assertEqual((cfg["review_rounds"], cfg.get("audit")), (5, None))

    def test_c_takes_its_harnesses_and_providers_from_the_read(self):
        astra = dict(self.cfg["models"]["astra"], label="Acme external")
        table = self.cfg["providers"]["openai"]
        config.remove_provider(self.cfg, "openai")
        config.save(self.cfg, self.cfg["defaults"])

        def back(cfg):              # the other process puts Codex's provider and model back
            cfg["providers"]["openai"], cfg["models"]["astra"] = table, astra
        listed = [{"id": astra["model"], "label": "Astra", "efforts": [astra["effort"]]}]
        with patch.object(menu, "_offered", return_value=listed):
            drawn = self.keyed(key(None, first=lambda: saved(back)),
                               key("enter", ("harness", astra["harness"])),
                               key("space"), key("space"),            # out, and in as it was
                               key("back"), key("back"))
        self.assertIn(config.harness_name(astra["harness"]), drawn[1][1])
        # named as every screen names it (model_name), which says its label as it says any
        self.assertIn(config.model_name({"models": {"astra": astra}}, "astra"), drawn[1][1])
        self.assertEqual(config.load()["models"]["astra"]["provider"], "openai")

    def test_a_list_forgets_what_it_took_out_of_the_read_before(self):
        entry = self.cfg["models"][self.first]
        reused = dict(entry, model="claude-acme-2", label="Acme 2")
        listed = [{"id": entry["model"], "label": "Acme choice", "efforts": ["high"]}]
        with patch.object(menu, "_offered", return_value=listed):
            self.keyed(key("enter", ("harness", entry["harness"])),
                       key("space", ("listed", entry["model"])),      # the first model out
                       key(None, first=lambda: saved(            # its name reused meanwhile
                           lambda cfg: cfg["models"].update({self.first: reused}))),
                       key("space", ("listed", entry["model"])),      # it in again
                       key("back"), key("back"))
        cfg = config.load()
        self.assertEqual(cfg["models"][self.first]["model"], reused["model"])
        self.assertEqual(len(config.running(cfg, entry["harness"], entry["model"])), 1)

    def test_a_config_held_by_no_screen_is_drawn_as_handed_and_saved_as_ever(self):
        self.keyed(key("back"))                   # `c` closed: it holds nothing after
        handed = copy.deepcopy(self.cfg)
        handed["audit"] = {"workers": []}         # in memory only: the file names some
        was, left = copy.deepcopy(handed), []
        drawn = self.keyed(key(None, first=lambda: saved(lambda cfg: cfg.update(
                               review_rounds=5))),
                           key("space", ("row", 0), first=lambda: left.append(handed == was)),
                           key("back"), opens=lambda: menu.config_audit(handed))
        self.assertIn("nobody", drawn[1][1])
        self.assertEqual(left, [True])            # Space on `On` saved it, with the change
        self.assertEqual(config.load()["audit"], {
            "workers": [], "on": not config.audit(self.cfg)["on"]})


if __name__ == "__main__":
    unittest.main()
