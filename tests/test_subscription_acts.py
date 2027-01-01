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

        def keys():
            receipt.write_text(json.dumps(wait))
            yield "enter", None
            receipt.write_text(json.dumps({**wait, "login_back_at": time.time()}))
            yield "enter", None
            yield "back", None

        class Read(menu.Fetch):       # answered before the draw that asks, as a quick disk does
            def start(self):
                super().start()
                self.join()
        with patch.object(menu, "_adapter_verbs", return_value=menu._CANCELLED) as run, \
                patch.object(menu, "Fetch", Read):
            frames = self.keyed(lambda: menu.config_subscriptions(self.cfg, None, whose), keys())
        self.assertEqual(["physical security key" in "\n".join(frame) for frame in frames],
                         [False, True, False])
        for frame in frames:
            self.assertIn("[sign in]", "\n".join(frame))
        run.assert_not_called()

    def test_the_page_is_drawn_while_the_runs_are_being_read_and_says_what_they_say_after(self):
        wait = {"state": "waiting_login", "waiting_for": "codex", "login_wait": {
            "provider": "openai", "account": "default", "after": time.time_ns()}}

        def login(days, plan="pro"):
            (config.STATE / "logins.json").write_text(json.dumps({"openai": {"default": {
                "plan": plan, "checked_at": 10000, "ends": 10000 + days * 86400}}}))
        # A request lights sign-in once, where nothing is lit; one that may have stood as the line
        # opened, over what the page lit itself too, but over no pick by hand.  An act gone lights
        # nothing in its place.
        for days, stands, steps, lit in (
                (60, True, [None, "read"], ["200", "200", "sign in"]),
                (60, True, [None, "right", "read"], ["200", "200", "remove", "remove"]),
                (60, True, [None, "left", "read", "end", "read", "ask", "read"],
                 ["200", "200", None, None, None, None, None, "sign in"]),
                (60, True, [None, "right", "left", "unplan", "read"],
                 ["200", "200", "remove", "200", None, None]),
                (60, True, [None, "read", "left", "unplan", "read"],
                 ["200", "200", "sign in", "200", None, None]),
                (2, True, [None, "renew", "read"], ["sign in", "sign in", None, "sign in"]),
                (60, False, [None, "read", "ask", "read"], ["200", "200", "200", "200", "200"]),
                # first read for the line before, as the request was made or ended
                (60, False, [None, "up", "ask", "down", "read", None, "read"],
                 ["200", "200", None, None, "200", "200", "200", "sign in"]),
                (60, True, [None, "up", "down", "read", "end", "read"],
                 ["200", "200", None, "200", "sign in", "sign in", None])):
            runs = [(config.RUNS / "fix-api", wait)] * stands
            flying, full = [], [RuntimeError("can't start new thread")]

            class Read(menu.Fetch):       # of the runs as it is asked, in once a step says `read`
                def start(self):
                    if full:              # no thread to be had for the first draw
                        raise full.pop()
                    super().start()
                    super().join()
                    flying.append(self)

                def is_alive(self):
                    return self in flying

            def run_records(**_kw):
                self.assertIsNot(threading.current_thread(), threading.main_thread(),
                                 "the page waited for the runs")
                return list(runs)

            def keys():
                for step in steps:
                    if step in ("renew", "unplan"):
                        login(60, "pro" if step == "renew" else None)
                    elif step == "ask":
                        runs.append((config.RUNS / "fix-api", wait))
                    elif step == "end":
                        runs.clear()
                    elif step == "read":
                        flying.clear()
                    yield (step if step in ("left", "right") else None,
                           {"up": ("sub", 1), "down": ("sub", 2)}.get(step))
                yield "back", None
            login(days)
            with self.subTest(steps=steps), patch.object(menu, "run_records", run_records), \
                    patch.object(menu, "Fetch", Read), \
                    patch.object(terminal, "width", return_value=120):
                frames = ["\n".join(frame) for frame in self.keyed(
                    lambda: menu.config_subscriptions(
                        self.cfg, None, ("openai", config.DEFAULT_ACCOUNT)), keys())]
                self.assertEqual([re.findall(r"\[(.+?)\]", frame) for frame in frames],
                                 [[act] if act else [] for act in lit])
                asked = ["physical security key" in frame for frame in frames]
                self.assertEqual((asked[:2], asked[-1]), ([False, False], bool(runs)))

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
        with patch.object(menu, "key_harness", return_value="claude"):
            frames = self.keyed(lambda: menu.config_subscriptions(self.cfg, None),
                                [(key, None) for key in ("left", None, "left", "right", "back")])
        self.assertEqual(["[sign in]" in "\n".join(frame) for frame in frames],
                         [True, False, False, False, True])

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
