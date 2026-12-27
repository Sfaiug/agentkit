"""A subscription's acts have one home: its line on `Subscriptions`, which Enter on its meter
over `c` opens on its row, as a click on one on the ak screen does (tests/test_login_click.py).
The line offers `→ log in again` while its login ends soon (here every one's does) and its harness
signs in afresh -- Antigravity's usual login cannot (`[auth] again = false`) -- `→ spend a reset`
while one is in hand, and `− remove`.  In-process, in a temporary HOME: the screens' key reader
faked and every list let go, so nothing is signed in, spent or removed but where a test says.
"""

from contextlib import nullcontext, redirect_stdout
import io
import json
import re
import threading
import time
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu, terminal, usage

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
        # Enter removes, and spends nothing.
        reading, removed, spent = {}, [], []
        keys = iter([terminal.Key("right"), terminal.Key("enter"), terminal.Key("esc")])

        def read(*_args, **_kwargs):
            key = next(keys)
            if key.name == "enter":
                reading["resets"] = 1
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

    def test_enter_cannot_start_a_login_when_a_key_wait_arrived_or_ended_since_the_draw(self):
        receipt = config.RUNS / "fix-api" / "run.json"
        receipt.parent.mkdir()
        wait = {"state": "waiting_login", "waiting_for": "relay", "login_wait": {
            "provider": "openai", "account": "default", "after": time.time_ns()}}
        whose = "openai", config.DEFAULT_ACCOUNT
        reading, pressed, save = threading.Event(), threading.Event(), menu._RunRecords.save

        def late(*args, **kwargs):     # the first draw's read, still going as Enter is pressed
            reading.set()
            pressed.wait(10)
            return save(*args, **kwargs)

        def keys():
            self.assertTrue(reading.wait(10))
            receipt.write_text(json.dumps(wait))
            pressed.set()
            yield "enter", None
            receipt.write_text(json.dumps({**wait, "login_back_at": time.time()}))
            yield "enter", None
            yield "back", None

        with patch.object(menu, "_adapter_verbs", return_value=menu._CANCELLED) as run, \
                patch.object(menu._RunRecords, "save", late):
            frames = self.keyed(lambda: menu.config_subscriptions(self.cfg, None, whose), keys())
        self.assertEqual(["physical security key" in "\n".join(frame) for frame in frames],
                         [False, True, False])
        for frame in frames:
            self.assertIn("[sign in]", "\n".join(frame))
        run.assert_not_called()

    def test_a_key_wait_that_arrived_during_a_sign_in_is_on_the_next_draw(self):
        receipt = config.RUNS / "fix-api" / "run.json"
        receipt.parent.mkdir()
        wait = {"state": "waiting_login", "waiting_for": "relay", "login_wait": {
            "provider": "openai", "account": "default", "after": time.time_ns()}}
        signed, drawn, save = threading.Event(), threading.Event(), menu._RunRecords.save
        self.addCleanup(drawn.set)

        def login(*_args, **_kwargs):
            receipt.write_text(json.dumps(wait))
            signed.set()
            return ""

        def late(*args, **kwargs):     # a read beside the page lands only after that draw
            if signed.is_set() and threading.current_thread() is not threading.main_thread():
                drawn.wait(10)
            return save(*args, **kwargs)

        def keys():
            yield "enter", None
            drawn.set()
            yield "back", None
        with patch.object(menu, "_adapter_verbs", side_effect=login), patch.object(
                menu, "_renewed"), patch.object(menu._RunRecords, "save", late):
            frames = self.keyed(lambda: menu.config_subscriptions(
                self.cfg, None, ("openai", config.DEFAULT_ACCOUNT)), keys())
        self.assertEqual(["physical security key" in "\n".join(frame) for frame in frames],
                         [False, True])

    def test_the_page_is_drawn_before_the_runs_are_read_and_says_their_wait_once_they_are(self):
        # Opened as `ak` starts, it took 4 to 6 s over 9,000 runs (26 Dec 2026).
        wait = {"state": "waiting_login", "waiting_for": "relay", "login_wait": {
            "provider": "openai", "account": "default", "after": time.time_ns()}}
        full = patch.object(menu.Fetch, "start", side_effect=RuntimeError("can't start new thread"))
        for limit in (nullcontext(), full):      # full: at the process limit
            drawn, said = threading.Event(), []

            def matrix_key(_title, body, _places, _rows, here, top, *_args, **_kwargs):
                said.append("physical security key" in "\n".join(map(terminal.plain, body)))
                drawn.set()
                return "back" if said[-1] else None, here, None, top
            with self.subTest(limit=limit), limit, patch.object(
                    menu, "matrix_key", side_effect=matrix_key), patch.object(
                    menu, "run_records",
                    side_effect=lambda **_kw: (drawn.wait(10), [(None, wait)])[1]):
                menu.config_subscriptions(self.cfg, None, ("openai", config.DEFAULT_ACCOUNT))
                self.assertEqual((said[0], said[-1]), (False, True))

    def test_enter_with_no_thread_to_be_had_signs_in_nowhere_and_says_so(self):
        said, acts = [], iter(["enter", "back"])

        def matrix_key(_title, _body, _places, _rows, here, top, note, *_args, **_kwargs):
            said.append(note)
            return next(acts), here, None, top
        with patch.object(menu.Fetch, "start", side_effect=RuntimeError("can't start new thread")), \
                patch.object(menu, "matrix_key", side_effect=matrix_key), \
                patch.object(menu, "_adapter_verbs") as run:
            menu.config_subscriptions(self.cfg, None, ("openai", config.DEFAULT_ACCOUNT))
        self.assertEqual(said, ["", "no process is free to sign in with; try again in a moment"])
        run.assert_not_called()

    def test_esc_leaves_a_sign_in_pressed_while_the_runs_are_read(self):
        # Esc is read at once, or queued behind a pointer's move as the read lands.
        for typed in (["esc"], ["point", "esc"]):
            landed, keys = threading.Event(), iter(typed)
            self.addCleanup(landed.set)

            def moving(*_args, going, **_kwargs):
                key = terminal.Key(next(keys))
                if key.name == "point":
                    terminal._NEXT = terminal.Key(next(keys))
                    landed.set()
                    while going():
                        time.sleep(0.001)
                return key
            with self.subTest(typed=typed), patch.object(
                    menu, "run_records", side_effect=lambda **_kw: (landed.wait(10), [])[1]), \
                    patch.object(menu, "_adapter_verbs") as run, patch.object(
                    terminal, "taken", return_value=True), patch.object(
                    terminal, "frame", return_value={}), patch.object(
                    terminal, "_NEXT", None), patch.object(menu, "moving", side_effect=moving):
                self.keyed(lambda: menu.config_subscriptions(
                    self.cfg, None, ("openai", config.DEFAULT_ACCOUNT)),
                    [("enter", None), ("back", None)])
                self.assertEqual(list(keys), [])
                run.assert_not_called()
                landed.set()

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

    def test_enter_on_a_reset_in_hand_signs_in_again_never_spends_nor_removes(self):
        # The first act is lit as the line opens: the spend and the removal are a move away.
        self.assertEqual(self.drive("enter"), (["anthropic"], []))

    def test_the_last_row_removed_leaves_the_highlight_on_the_new_last(self):
        last = len(self.rows) - 1
        # Enter there opens `+ add a subscription`, which Esc leaves, no subscription's act run
        self.assertEqual(self.drive(*["down"] * last, "right", "right", "enter", "down",
                                    "enter", "esc"), ([], [self.rows[last]]))

    def test_a_page_with_no_subscription_still_adds_one(self):
        added = []
        self.stack.enter_context(patch.object(menu, "usage_rows", return_value=[]))
        self.stack.enter_context(patch.object(menu, "config_add_provider",
                                              side_effect=lambda *_a: added.append(1)))
        self.assertEqual(self.drive("enter"), ([], []))
        self.assertEqual(added, [1])

    def test_clicking_a_meter_or_blank_space_keeps_the_reset_note_while_acts_and_keys_clear_it(self):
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

        def meter_cell():
            body, _ = frames[-1]
            row = next(i for i, line in enumerate(body)
                       if line[2:].startswith("Claude ") and "%" in line)
            return row + 3, re.search("[━╸─=-]", body[row]).start() + 1

        def act_first_col():
            _, spots = frames[-1]
            return next((row, first) for row, (what, cells, *_) in spots.items()
                        if what == ("sub", 1) for first, _last, cell, *_ in cells if cell == 1)

        steps = iter([
            lambda: terminal.Key("right"),
            lambda: terminal.Key("enter"),
            lambda: terminal.Key("point", col=meter_cell()[1], row=meter_cell()[0]),
            lambda: terminal.Key("click", col=meter_cell()[1], row=meter_cell()[0]),
            lambda: terminal.Key("click", col=1, row=1),
            lambda: terminal.Key("click", col=act_first_col()[1], row=act_first_col()[0]),
            lambda: terminal.Key("left"),
            lambda: terminal.Key("esc"),
        ])
        self.stack.enter_context(patch.object(menu, "config_spend_reset", side_effect=spend))
        self.stack.enter_context(patch.object(terminal, "frame", side_effect=frame))
        self.stack.enter_context(patch.object(terminal, "read_key",
                                              side_effect=lambda *_a, **_kw: next(steps)()))
        menu.config_subscriptions(self.cfg, None)
        shown = ["\n".join(body) for body, _ in frames]
        # after enter, point on meter, click on meter, click on blank header: note stays visible
        for index in (2, 3, 4, 5):
            self.assertIn(note, shown[index], f"frame {index} lost the note")
        # clicking the act's first column (act == 0) ran it and replaced the note; a key cleared it
        self.assertEqual(len(spent), 2)
        self.assertIn("Claude · 100% left", shown[6])
        self.assertNotIn("Claude · 100% left", shown[7])


if __name__ == "__main__":
    unittest.main()
