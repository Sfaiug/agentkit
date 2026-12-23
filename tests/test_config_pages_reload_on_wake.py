"""Models, Done check, Weekly audit, Limits and Money, the pages `c` opens, and Subscriptions show
config.toml as another process saved it while they were open, on the draw the warm server's word
wakes (`menu._HubWake`); `c` back holds it too, so its next save keeps it.  What a page made of
the read before goes with it: an open list closes, a field's save is refused (`menu.Changed`) as
a save read after a draw over a file changed since is, and Models keeps the new read's rows and
providers and forgets what it took out of the old.  A config handed to a page that no screen
holds is drawn as handed and left so.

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
            return act, moved, None, top
        with patch.object(menu, "matrix_key", matrix_key), redirect_stdout(io.StringIO()):
            (opens or (lambda: menu.show_config(False, Keyboard(), None)))()
        return drawn

    def woken(self, row, change):
        """Enter on `c`'s `row`; on the page, the other save and the word; then Esc, and Space on
        `c`'s first model's orchestrator mark.  The page's draw after the word."""
        config.save(self.cfg, {**self.cfg["defaults"], "role_choices": {}})  # reset defaults pool
        self.assertNotEqual(config.load()["defaults"]["orchestrator"], self.first)  # Space moves it
        drawn = self.keyed(key("enter", row), key(None, first=change), key("back"),
                           key("space", ("model", self.first)), key("back"))
        self.assertEqual(config.load()["defaults"]["orchestrator"], self.first)    # taken
        return drawn[2]

    def test_each_page_draws_the_file_saved_while_it_was_open_and_c_back_keeps_it(self):
        dropped = list(self.cfg["providers"])[-1]
        for row, change, shown, kept in (
                (("row", "Models"), lambda: config.add_model(config.load(), dict(ADDED), "Acme 1"),
                 lambda text, _: "Acme 1" in text,
                 lambda cfg: any(entry["model"] == ADDED["model"]
                                 for entry in cfg["models"].values())),
                (("row", "Done check"), lambda: saved(lambda cfg: cfg.update(
                    done_check={"model": self.first})),
                 lambda text, _: config.model_name(self.cfg, self.first) in text,
                 lambda cfg: cfg["done_check"] == {"model": self.first}),
                # off `c`'s rows (AUDIT), its page kept
                (menu.AUDIT, lambda: saved(lambda cfg: cfg.update(audit={"workers": []})),
                 lambda text, _: "nobody" in text,
                 lambda cfg: cfg["audit"] == {"workers": []}),
                (("row", "Limits"), lambda: saved(lambda cfg: cfg.update(review_rounds=5)),
                 lambda text, _: f"default {config.POLICY['review_rounds'][0]}" in text,
                 lambda cfg: cfg["review_rounds"] == 5),
                (("row", "Money"), lambda: saved(lambda cfg: cfg.update(
                    money={"currency": "EUR"})),
                 lambda text, _: menu.CURRENCY_NAMES["EUR"] in text,
                 lambda cfg: cfg["money"] == {"currency": "EUR"}),
                (("row", "Subscriptions"), lambda: saved(
                    lambda cfg: config.remove_provider(cfg, dropped)),
                 lambda _, rows: len(rows) - 1 == len(menu.usage_rows(config.load())),
                 lambda cfg: dropped not in cfg["providers"])):
            with self.subTest(row[1]):
                title, text, rows, _ = self.woken(row, change)
                self.assertEqual(title, f"config · {row[1].lower()}")
                self.assertTrue(shown(text, rows), text)
                self.assertTrue(kept(config.load()))             # `c`'s save kept the edit

    def test_a_list_open_across_the_draw_closes_and_opened_again_picks_from_the_read(self):
        drawn = self.keyed(key("enter", ("row", "Done check")), key("enter", ("row", 1)),
                           key(None, first=lambda: saved(lambda cfg: cfg.update(
                               done_check={"on": False}))),
                           key("enter"),
                           # on the first model: the seat's reviewer comes first
                           lambda here, _: ("space", (*here[:2], 1 + config.offered(
                               self.cfg).index(self.first))),
                           key("back"), key("back"), key("back"))
        _, _, rows, here = drawn[3]          # drawn after the word: no choice, its row lit
        self.assertEqual((here, [row for row in rows if len(row) == 3]), (("row", 1), []))
        self.assertEqual(config.load()["done_check"], {"on": False, "model": self.first})

    def test_a_field_open_across_the_draw_saves_nothing(self):
        def typed(_lead, _hint, around, **_kw):     # the other save while it is typed in
            saved(lambda cfg: cfg.update(money={"currency": "EUR"}))
            around("19")
            return "19"
        with patch.object(terminal, "field", side_effect=typed):
            drawn = self.keyed(key("enter", ("row", "Money")), key("enter", ("row", 1)),
                               key("back"))
        self.assertIn(menu.CHANGED, drawn[-1][1])           # the page closed, `c` says why
        self.assertEqual(config.load()["money"], {"currency": "EUR"})

    def test_a_field_whose_row_the_read_renames_stays_under_it_and_saves_nothing(self):
        self.cfg["providers"].update(
            acme={"name": "Acme Old", "mode": "subscription"},
            beta={"name": "Beta Old", "mode": "subscription"})
        config.save(self.cfg, self.cfg["defaults"])
        at = []

        def swap(cfg):              # its provider renamed, its old name now the next one's
            cfg["providers"]["acme"]["name"], cfg["providers"]["beta"]["name"] = "Acme New", \
                "Acme Old"

        def typed(_lead, _hint, around, **_kw):     # while it is typed in
            at.append(around("25"))
            saved(swap)
            at.append(around("25"))
            return "25"
        plans = {("acme", "max"): 0.75, ("beta", "max"): None}
        with patch.object(menu.matrix, "plans", return_value=plans), \
                patch.object(menu, "usage_rows", return_value=[]), \
                patch.object(terminal, "field", side_effect=typed):
            drawn = self.keyed(key("enter", ("row", "Money")), key("enter", ("row", 2)),
                               key("back"))
        self.assertEqual(at[0], at[1])                      # the field on its line still
        self.assertIn(menu.CHANGED, drawn[-1][1])
        cfg = config.load()
        self.assertEqual((cfg["providers"]["acme"]["name"], cfg.get("money")), ("Acme New", None))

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
        drawn = self.keyed(key("enter", ("row", "Done check")),
                           key("space", ("row", 0), first=lambda: saved(lambda cfg: cfg.update(
                               money={"currency": "EUR"}))),
                           key("back"))
        self.assertIn(menu.CHANGED, drawn[-1][1])
        cfg = config.load()
        self.assertEqual((cfg["money"], cfg.get("done_check")), ({"currency": "EUR"}, None))

    def test_models_takes_its_harnesses_and_providers_from_the_read(self):
        astra = dict(self.cfg["models"]["astra"], label="Acme external")
        table = self.cfg["providers"]["openai"]
        config.remove_provider(self.cfg, "openai")
        config.save(self.cfg, self.cfg["defaults"])

        def back(cfg):              # the other process puts Codex's provider and model back
            cfg["providers"]["openai"], cfg["models"]["astra"] = table, astra
        listed = [{"id": astra["model"], "label": "Astra", "efforts": [astra["effort"]]}]
        with patch.object(menu, "_offered", return_value=listed):
            drawn = self.keyed(key("enter", ("row", "Models")),
                               key(None, first=lambda: saved(back)),
                               lambda _, rows: ("enter", rows[-1]),    # Codex's, the last
                               key("space"), key("space"),            # out, and in as it was
                               key("back"), key("back"), key("back"))
        self.assertIn(config.harness_name(astra["harness"]), drawn[2][1])
        # named as every screen names it (model_name), which says its label as it says any
        self.assertIn(config.model_name({"models": {"astra": astra}}, "astra"), drawn[2][1])
        self.assertEqual(config.load()["models"]["astra"]["provider"], "openai")

    def test_models_forgets_what_it_took_out_of_the_read_before(self):
        entry = self.cfg["models"][self.first]
        reused = dict(entry, model="claude-acme-2", label="Acme 2")
        listed = [{"id": entry["model"], "label": "Acme choice", "efforts": ["high"]}]
        with patch.object(menu, "_offered", return_value=listed):
            self.keyed(key("enter", ("row", "Models")), key("enter", ("row", 0)),
                       key("space", ("row", 0, 0)),         # the first model out
                       key(None, first=lambda: saved(            # its name reused meanwhile
                           lambda cfg: cfg["models"].update({self.first: reused}))),
                       key("enter"), key("space", ("row", 0, 0)),     # it in again
                       key("back"), key("back"), key("back"))
        cfg = config.load()
        self.assertEqual(cfg["models"][self.first]["model"], reused["model"])
        self.assertEqual(len(config.running(cfg, entry["harness"], entry["model"])), 1)

    def test_a_config_held_by_no_screen_is_drawn_as_handed_and_saved_as_ever(self):
        self.keyed(key("back"))                   # `c` closed: it holds nothing after
        handed = copy.deepcopy(self.cfg)
        handed["money"] = {"currency": "EUR"}     # in memory only: the file says dollars
        was, left = copy.deepcopy(handed), []
        drawn = self.keyed(key(None, first=lambda: saved(lambda cfg: cfg.update(
                               review_rounds=5))),
                           key("space", ("row", 0), first=lambda: left.append(handed == was)),
                           key("back"), opens=lambda: menu.config_money(handed))
        self.assertIn(menu.CURRENCY_NAMES["EUR"], drawn[1][1])
        self.assertEqual(left, [True])
        codes = list(menu.money.TABLES)           # Space on `Currency`: the next, saved
        self.assertEqual(config.load()["money"]["currency"],
                         codes[(codes.index("EUR") + 1) % len(codes)])


if __name__ == "__main__":
    unittest.main()
