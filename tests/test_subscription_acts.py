"""A subscription's acts have one home: its line on `Subscriptions`, which Enter on its meter
over `c` opens on its row, as a click on one on the ak screen does (tests/test_login_click.py).
The line offers `→ log in again` while its login ends soon (here every one's does) and its harness
signs in afresh -- Antigravity's usual login cannot (`[auth] again = false`) -- `→ spend a reset`
while one is in hand, and `− remove`.  In-process, in a temporary HOME: the screens' key reader
faked and every list let go, so nothing is signed in, spent or removed but where a test says.
"""

from contextlib import redirect_stdout
import io
import json
import re
import time
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu, over, terminal, usage

WEEK = {"name": "weekly", "resets_at": 10000 + 3 * 86400, "window_secs": 604800, "used": 50}


class SubscriptionActs(Sandbox):
    def setUp(self):
        super().setUp()
        (config.STATE / "usage.json").write_text(json.dumps({"fetched_at": 10000, "providers": {
            **{provider: {"meters": [WEEK]} for provider in self.cfg["providers"]},
            "anthropic": {"meters": [WEEK], "resets": 1}}}))
        soon = {"default": {"ends": 10000 + 2 * 86400}}
        (config.STATE / "logins.json").write_text(json.dumps(
            {provider: soon for provider in self.cfg["providers"]}))
        self.rows = [label for _, label, _, _ in menu.usage_rows(self.cfg)]
        self.offered = []
        self.stack.enter_context(patch.object(terminal, "choose", side_effect=lambda choices, *_a,
                                              **_kw: self.offered.append(choices)))   # let go
        self.stack.enter_context(redirect_stdout(io.StringIO()))

    def keyed(self, screen, acts):
        """`screen` read with `acts`, (act, row) each, for its keys, as `c`'s key reader gives
        them; the lines it drew, each time it read one."""
        drawn, script = [], iter(acts)

        def matrix_key(_title, body, _places, _rows, here, top, *_args, **_kwargs):
            drawn.append([terminal.plain(line, spaced=True) for line in body])
            act, row = next(script)
            if row and row[0] == "usage":
                raise over.Pressed(row)         # Enter with the light on that meter
            return act, row or here, None, top
        with patch.object(menu, "matrix_key", side_effect=matrix_key):
            screen()
        return drawn

    def test_enter_on_a_meter_on_c_opens_its_row_on_subscriptions(self):
        drawn = self.keyed(lambda: menu.config_matrix(self.cfg, None),
                           [*(act for whose in map(menu.subscription, menu.usage_rows(self.cfg))
                              for act in [("enter", ("usage", whose)), ("back", None)]),
                            ("back", None)])
        # the row each page opened on, of the pages drawn
        self.assertEqual([re.split(r"\s{2,}", line[2:])[0] for lines in drawn
                          if "  + add a subscription" in lines
                          for line in lines if line.startswith("› ")], self.rows)
        self.assertEqual(self.offered, [])         # its row, no list of its own

    def test_a_reset_is_offered_only_while_a_model_is_on_to_use_it(self):
        def offered():
            claude = ("anthropic", "Claude", {"resets": 1}, None)
            return [act for act, _ in menu.subscription_acts(self.cfg, None, claude, None, None)]
        self.assertEqual(offered(), ["spend", "remove"])
        self.cfg["models"] = {name: entry for name, entry in self.cfg["models"].items()
                              if entry["provider"] != "anthropic"}
        self.assertEqual(offered(), ["remove"])

    def test_a_login_nobody_could_read_for_hours_holds_no_reset(self):
        for refused, said, held, offered in (
                (3600, "1 reset in hand", "1", ["spend", "remove"]),
                (usage.PROBE_TRUSTED_FOR + 1, "", "-", ["remove"])):
            since = time.time() - refused
            claude = {"meters": [WEEK], "resets": 1, "probe_error": "HTTP 429",
                      "stale_since": since, "resets_stale_since": since}
            with self.subTest(refused=refused):
                self.assertEqual(menu.in_hand(claude), said)
                self.assertEqual([act for act, _ in menu.subscription_acts(
                    self.cfg, None, ("anthropic", "Claude", claude, None), None, None)], offered)
                self.assertEqual(usage.rows(self.cfg, {"anthropic": claude})[0][
                    usage.HEADERS.index("resets held")], held)

    def test_enter_runs_the_act_drawn_while_its_reading_moves(self):
        # The owner moves onto `− remove` and a probe brings a reset in as Enter is pressed:
        # Enter asks, `yes` removes, nothing is spent; a reset gone as it asks leaves Esc the page's.
        self.cfg["providers"]["anthropic"]["accounts"] = ["default", "two"]     # so one may go
        config.save(self.cfg)
        reading, removed, spent = {}, [], []
        keys = iter(map(terminal.Key, ("right", *["enter", "left"] * 2, "enter", "esc")))

        def read(*_args, **_kwargs):
            key = next(keys)
            if key.name == "enter":
                reading["resets"] = 1 - len(removed)
            return key
        for name, fake in (("usage_rows", lambda _cfg, **_kw: [("anthropic", "Claude", dict(reading),
                                                                None)]),
                           ("login_notes", lambda _subs, *_a: [(None, None, None)]),
                           ("config_spend_reset", lambda *_a: spent.append("Claude")),
                           ("config_remove_provider", lambda *_a: removed.append("Claude"))):
            self.stack.enter_context(patch.object(menu, name, side_effect=fake))
        self.stack.enter_context(patch.object(terminal, "read_key", side_effect=read))
        self.stack.enter_context(patch.object(terminal, "frame", return_value={}))
        menu.config_subscriptions(self.cfg, None)
        self.assertEqual((spent, removed), ([], ["Claude"]))

    def test_a_yes_over_a_config_changed_since_spends_nothing(self):
        mine, spent = self.cfg["providers"]["anthropic"], []
        mine["accounts"] = ["default", "two"]
        config.save(self.cfg)

        def taken():        # another window takes the login out, then Enter on `yes`
            config.save({**self.cfg, "providers": {
                **self.cfg["providers"], "anthropic": {**mine, "accounts": ["two"]}}})
            return terminal.Key("enter")
        steps = iter([*(lambda key=key: terminal.Key(key) for key in ("right", "enter", "left")), taken])
        with patch.object(usage, "replenish", side_effect=lambda *_a, **_kw: spent.append(1)), \
                patch.object(terminal, "read_key", side_effect=lambda *_a, **_kw: next(steps)()), \
                patch.object(terminal, "frame", return_value={}):
            self.assertEqual(menu.config_subscriptions(self.cfg, None), menu.CHANGED)
        self.assertEqual(spent, [])

    def test_a_new_reading_ends_the_spend_question_and_drops_a_gone_reset(self):
        reading = {"resets": 4, "reset_kinds": [
            {"kind": "weekly", "left": 2, "usable": True},
            {"kind": "Fable", "left": 2, "usable": True}]}
        shown, kept = [], []

        def change(resets, *kinds):
            reading.update(resets=resets, reset_kinds=[*kinds])
            return None
        steps = iter([
            lambda: terminal.Key("right"),      # onto `reset weekly`
            lambda: terminal.Key("right"),      # onto `reset Fable`
            lambda: terminal.Key("enter"),      # asks: 1 of its 2 Fable resets
            lambda: change(3, {"kind": "weekly", "left": 2, "usable": True},
                           {"kind": "Fable", "left": 1, "usable": True}),
            lambda: terminal.Key("enter"),      # asks again: its last Fable reset
            lambda: change(2, {"kind": "weekly", "left": 2, "usable": True}),
            lambda: terminal.Key("esc"),
        ])

        def frame(_title, body, *_a, **_kw):
            shown.append("\n".join(terminal.plain(line, spaced=True) for line in body))
            kept.append(terminal._KEEP)
            return {}
        with patch.object(menu, "usage_rows", side_effect=lambda _cfg, **_kw: [
                ("anthropic", "Claude", dict(reading), None)]), \
                patch.object(menu, "login_notes", return_value=[(None, None, None)]), \
                patch.object(terminal, "colour_depth", return_value=0), \
                patch.object(terminal, "width", return_value=120), \
                patch.object(terminal, "frame", side_effect=frame), \
                patch.object(terminal, "read_key", side_effect=lambda *_a, **_kw: next(steps)()):
            menu.config_subscriptions(self.cfg, None)
        self.assertIn("spends 1 of its 2 Fable resets", shown[3])
        self.assertIn("reset weekly [reset Fable] remove", shown[4])
        self.assertIn("spends its last Fable reset", shown[5])
        self.assertIn("reset weekly  remove", shown[6])
        self.assertNotIn("reset Fable", shown[6])
        self.assertEqual(kept, [False, False, False, True, False, True, False])
        stale = time.time() - usage.PROBE_TRUSTED_FOR - 1
        for prov, act in (({"resets": 0}, ("spend", None)),
                          ({"resets": 2, "resets_stale_since": stale, "reset_kinds": [
                              {"kind": "Fable", "left": 2, "usable": True}]}, ("spend", "Fable")),
                          ({"resets": 2, "reset_kinds": [
                              {"kind": "Fable", "left": 2, "usable": False}]}, ("spend", "Fable"))):
            self.assertEqual(menu.what_goes(self.cfg, ("anthropic", "Claude", prov, None), act)[1],
                             ())

    def drive(self, *keys):
        """The page read with `keys`, then Esc, nothing spent: (signed in again, removed)."""
        signed, removed, keys = [], [], iter(map(terminal.Key, [*keys, "esc"]))

        def remove(cfg, picked):
            removed.append(picked[2])
            del cfg["providers"][picked[0]]
            return ""
        for name, fake in (("config_spend_reset", AssertionError),
                           ("sign_in", lambda _cfg, _kb, picked, **_kw: signed.append(picked[0]) or ""),
                           ("config_remove_provider", remove)):
            self.stack.enter_context(patch.object(menu, name, side_effect=fake))
        self.stack.enter_context(patch.object(terminal, "read_key",
                                              side_effect=lambda *_a, **_kw: next(keys)))
        self.stack.enter_context(patch.object(terminal, "frame", return_value={}))
        menu.config_subscriptions(self.cfg, None)
        return signed, removed

    def test_left_leads_back_to_the_login_itself_and_stays_there(self):
        self.assertEqual(self.drive("left", "left", "enter"), ([], []))
        self.assertEqual(self.drive("left", "left", "right", "enter"), (["anthropic"], []))

        def keys():
            yield "left", None
            width.return_value = 40     # losing the price column must not select sign in again
            for key in (None, "left", "right", "back"):
                yield key, None

        # reading the runs waits for the main screen's own read, 8 to 14 s on a busy host (1 Jan 2027)
        with patch.object(menu, "run_records", side_effect=AssertionError("read the runs")), \
                patch.object(terminal, "width", return_value=120) as width:
            frames = self.keyed(lambda: menu.config_subscriptions(self.cfg, None), keys())
        self.assertEqual(["[sign in]" in "\n".join(frame) for frame in frames],
                         [True, False, False, False, True])

    def test_enter_on_a_reset_in_hand_signs_in_again_never_spends_nor_removes(self):
        # The first act is lit as the line opens: the spend and the removal are a move away.
        self.assertEqual(self.drive("enter"), (["anthropic"], []))

    def test_the_last_row_removed_leaves_the_highlight_on_the_new_last(self):
        last = len(self.rows) - 1
        # Enter there opens `+ add a subscription`, which Esc leaves, no subscription's act run
        self.assertEqual(self.drive(*["down"] * last, "right", "right", "enter", "left", "enter",
                                    "down", "enter", "esc"), ([], [self.rows[last]]))

    def test_a_page_with_no_subscription_still_adds_one(self):
        added = []
        self.stack.enter_context(patch.object(menu, "usage_rows", return_value=[]))
        self.stack.enter_context(patch.object(menu, "_add_picked",
                                              side_effect=lambda *_a: added.append(1)))
        self.assertEqual(self.drive("enter", "enter", "esc"), ([], []))    # its first choice
        self.assertEqual(added, [1])

    def test_clicking_a_row_or_blank_space_keeps_the_reset_note_while_acts_and_keys_clear_it(self):
        note, spent, frames, real_frame = "Claude: no reset was spent", [], [], terminal.frame
        self.stack.enter_context(patch.object(terminal, "width", return_value=120))
        self.stack.enter_context(patch.object(terminal, "height", return_value=40))

        def frame(title, body, keys, *args, **kwargs):
            spots = real_frame(title, body, keys, *args, **kwargs)
            frames.append(([terminal.plain(line, spaced=True) for line in body], spots))
            return spots

        def spend(*_args):
            spent.append(1)
            return note if len(spent) == 1 else "Claude · 100% left"

        def act_first_col():
            _, spots = frames[-1]
            return next((row, first) for row, (what, cells, *_) in spots.items()
                        if what == ("sub", 1) for first, _last, cell, *_ in cells if cell == 1)

        steps = iter([
            *(lambda key=key: terminal.Key(key) for key in ("right", "enter", "left", "enter")),
            lambda: terminal.Key("point", col=3, row=act_first_col()[0]),
            lambda: terminal.Key("click", col=3, row=act_first_col()[0]),
            lambda: terminal.Key("click", col=1, row=1),
            lambda: terminal.Key("click", col=act_first_col()[1], row=act_first_col()[0]),
            *(lambda key=key: terminal.Key(key) for key in ("left", "enter", "left", "esc")),
        ])
        self.stack.enter_context(patch.object(menu, "config_spend_reset", side_effect=spend))
        self.stack.enter_context(patch.object(terminal, "frame", side_effect=frame))
        self.stack.enter_context(patch.object(terminal, "read_key",
                                              side_effect=lambda *_a, **_kw: next(steps)()))
        menu.config_subscriptions(self.cfg, None)
        shown = ["\n".join(body) for body, _ in frames]
        # after enter, point on the row, click on it, click on blank header: note stays visible
        for index in (4, 5, 6, 7):
            self.assertIn(note, shown[index], f"frame {index} lost the note")
        # clicking the act's first column asked, `yes` ran it, replacing the note; a key cleared it
        self.assertEqual(len(spent), 2)
        self.assertIn("Claude · 100% left", shown[10])
        self.assertNotIn("Claude · 100% left", shown[11])


if __name__ == "__main__":
    unittest.main()
