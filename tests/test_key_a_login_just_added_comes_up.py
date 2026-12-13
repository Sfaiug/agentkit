"""A login just added on `Subscriptions` comes up, while the rest of the page stands as it is.

The owner, 24 Nov 2026: a removed row fades out and a new one comes up, on every list,
subscriptions among them.  A second login signed in through `+ add a subscription`, the motion
clock held inside `motion.FADE` of the page drawn back: the new login's lines (its row and what
it opens) stand on their lines in the same characters as once the clock is past `motion.FADE`
and other colours, while every row of the logins that were there is, colours and all, as it is
past it; past `motion.FADE`, the page is the one Subscriptions opened afresh on that home shows,
the highlight on the new login.  An act that signs nothing in -- a login that fails or Esc from
the add list -- leaves every row at that moment as it is past it, and at 8 colours nothing moves.

Black-box: the program `AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py) on the
home, fake adapters and helpers of tests/test_key_new_subscription_signs_in_afresh.py, the motion
clock held through `AK_MOTION_CLOCK`, the screen read as tmux holds it with its colours
(tests/fixtures/aklooks.py), judged only at held moments of the clock.  Fails against `/bin/false`.
"""

import fcntl
import json
import re
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, clock
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import looks, plain
from fixtures.akterm import SERVER, Terminal
import test_key_a_meter_glides_on_subscriptions as glides
import test_key_new_subscription_signs_in_afresh as adding
from test_key_new_subscription_signs_in_afresh import (
    LIST_KEYS, MAIN_KEYS, PAGE, lines, row_at, title)

FADE = 0.15                     # motion.FADE
GLIDE = 0.7                     # motion.GLIDE
OPENED = 1000.0                 # Subscriptions opened, past its own fade
BACK = 1003.0                   # the page drawn back from an act
INSIDE = BACK + FADE / 2        # held inside motion.FADE
PAST = BACK + FADE + 0.05       # held past motion.FADE
MODELS = {"fable": "claude", "astra": "codex"}


def page_text(rows):
    """`rows` (`looks`) as plain text lines."""
    return "\n".join(plain(row).rstrip() for row in rows)


class Page:
    """`Subscriptions` on this home, a login signed in on it, the motion clock held."""
    setUp = adding.NewSubscriptionSignsInAfresh.setUp
    to = adding.NewSubscriptionSignsInAfresh.to
    pick = adding.NewSubscriptionSignsInAfresh.pick

    def at(self, seconds):
        glides.MeterGlidesOnSubscriptions.at(self, self.home, seconds)

    def shown(self):
        return looks(self.term.screen(colours=True))

    def open_page(self, env=None, models=MODELS):
        """`Subscriptions` up on `models`, the opening probe landed and its opening fade over."""
        clock.standing(self.home, "AK_MOTION_CLOCK", 0.0)
        akconfig.write(self.home, models)
        self.term = Terminal(self.home, size=(100, 40),
                             env={"COLORTERM": "truecolor", **(env or {})})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait(lambda screen: MAIN_KEYS in lines(screen))
        # wait for the opening probe so usage.json never shifts under a later read
        cache = self.home.path / ".agentkit/state/usage.json"
        self.term.wait(lambda _: cache.exists() and all(
            "probed_at" in (json.loads(cache.read_text()).get("providers") or {}).get(name, {})
            for name in akconfig.read(self.home)["providers"]))
        self.term.keys("c")
        self.term.wait("› Fable 5.1")
        self.to("Subscriptions")
        self.term.keys("Enter")
        self.term.wait("+ add a subscription")
        self.at(OPENED)
        self.term.wait(lambda screen: title(screen) == PAGE, bound=10)

    def add_list(self, row=None):
        """`+ add a subscription` (`adding`'s) at rest on the held clock: it comes up as a page
        does, and a key that changes nothing settles it."""
        self.to("+ add a subscription")
        self.term.keys("Enter")
        self.term.wait(lambda screen: LIST_KEYS in lines(screen))     # its first frame, faded
        self.term.keys("x")
        return adding.NewSubscriptionSignsInAfresh.listed(self, row)

    def sub_lines(self, rows, label):
        """Row indices of `label` and the indented lines it opens directly under it."""
        first = row_at(page_text(rows), label, "›")
        self.assertIsNotNone(first, page_text(rows))
        found = [first]
        while first + len(found) < len(rows) and plain(rows[first + len(found)]).startswith("    "):
            found.append(first + len(found))
        return found

    def wait_changed(self, before, indices, bound=10):
        """`shown()` once every line in `indices` differs from `before`."""
        def moved(_):
            now = self.shown()
            return all(now[i] != before[i] for i in indices)
        self.term.wait(moved, bound=bound)
        return self.shown()

    def sign_in_second(self, second="Claude II"):
        """Sign `second` in through `+ add a subscription` with the clock held at BACK."""
        rows = self.add_list(second)
        self.term.keys(*["Down"] * rows.index(second))
        self.term.wait(f"› {second}")
        self.at(BACK)
        self.term.keys("Enter")
        self.term.wait(lambda screen: title(screen) == PAGE
                       and row_at(screen, second, "›") is not None
                       and "− remove" in screen)

    def afresh_on_second(self, opened_lines, movable=True, since=PAST,
                         logins=("Claude I", "Claude II")):
        """Subscriptions opened afresh on the current home, highlight settled on the second of
        `logins`, the first two listed."""
        first, second = logins
        self.term.keys("Escape")
        self.term.wait("› Subscriptions")
        self.term.keys("Enter")
        self.term.wait("+ add a subscription")
        self.at(since + 2)
        self.term.wait(lambda screen: title(screen) == PAGE
                       and row_at(screen, first, "›") is not None, bound=10)
        self.term.keys("Down")
        self.term.wait(lambda screen: row_at(screen, second, "›") is not None
                       and "− remove" in screen)
        down = self.shown()
        self.at(since + 4)
        return self.wait_changed(down, opened_lines) if movable else self.shown()


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ALoginJustAddedComesUp(Page, unittest.TestCase):
    def test_a_login_just_added_comes_up_and_settles_to_a_page_opened_afresh(self):
        self.open_page()
        self.sign_in_second()
        at_back = self.shown()
        added = self.sub_lines(at_back, "Claude II")
        self.assertGreater(len(added), 1)       # its row and what it opens

        self.at(INSIDE)
        at_inside = self.wait_changed(at_back, added)
        self.at(PAST)
        at_past = self.wait_changed(at_inside, added)

        # inside FADE: the new login's lines keep their places and text, in other colours;
        # every other line of the page -- the logins that were there among them -- is as past it
        for moment, screen in ((BACK, at_back), (INSIDE, at_inside)):
            for i in added:
                self.assertEqual(plain(screen[i]), plain(at_past[i]), (moment, i))
                self.assertNotEqual(screen[i], at_past[i], (moment, i))
            for label in ("Claude I", "ChatGPT"):
                i = row_at(page_text(at_past), label, " ")
                self.assertIsNotNone(i, page_text(at_past))
                self.assertEqual(screen[i], at_past[i], (moment, label))
            for i in range(1, len(at_past)):    # rule through key line (header holds wall HH:MM)
                if i not in added:
                    self.assertEqual(screen[i], at_past[i], (moment, i))

        # past FADE: identical to Subscriptions opened afresh on that home, highlight on Claude II
        afresh = self.afresh_on_second(added[1:])
        self.assertEqual(at_past[1:], afresh[1:])

    def test_an_act_that_signs_nothing_in_leaves_every_row_at_rest(self):
        self.open_page()
        # leaving `+ add a subscription` with Esc
        self.add_list()
        self.at(BACK)
        self.term.keys("Escape")
        self.term.wait(lambda screen: title(screen) == PAGE
                       and row_at(screen, "+ add a subscription", "›") is not None)
        esc_back = self.shown()

        # a sign-in that fails adds nothing
        self.fakes["claude"].answer("login", "<refused>", 1)
        self.pick("Claude II")
        # the sign-in over: a key before is its own, gone with it
        self.term.wait(lambda screen: "<refused>" in screen and "esc back" in screen)
        self.at(BACK)
        self.term.keys("Enter")
        self.term.wait(lambda screen: title(screen) == PAGE and "is not added" in screen)
        fail_back = self.shown()

        self.at(PAST)
        self.term.keys("x")                     # clears the note and draws at PAST
        self.term.wait(lambda screen: title(screen) == PAGE and "is not added" not in screen)
        at_past = self.shown()

        for label in ("Claude", "ChatGPT"):
            i = row_at(page_text(at_past), label, " ")
            self.assertIsNotNone(i, page_text(at_past))
            self.assertEqual(esc_back[i], at_past[i], ("esc", label))
            self.assertEqual(fail_back[i], at_past[i], ("fail", label))
        # every row of the page above the note/keys is at rest on both
        end = row_at(page_text(at_past), "+ add a subscription", "›")
        self.assertIsNotNone(end, page_text(at_past))
        self.assertEqual(esc_back[1:end + 1], at_past[1:end + 1])
        self.assertEqual(fail_back[1:end + 1], at_past[1:end + 1])

    def test_a_meter_glide_during_fade_preserves_both_motions(self):
        self.open_page()
        self.sign_in_second()
        account = akconfig.read(self.home)["providers"]["anthropic"]["accounts"][-1]
        cache = self.home.path / ".agentkit/state/usage.json"

        def write_reading(left, openai_left=None):
            def rec(pct):
                return {"meters": [{"name": "weekly", "used": 100 - pct, "window_secs": 604800}],
                        "error": None, "probed_at": time.time()}
            with cache.with_suffix(".lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                data = json.loads(cache.read_text())
                anth = data["providers"]["anthropic"]
                anth.setdefault("accounts", {"default": dict(anth)})[account] = rec(left)
                if openai_left is not None:
                    data["providers"]["openai"] = rec(openai_left)
                part = cache.with_suffix(".new")
                part.write_text(json.dumps(data))
                part.replace(cache)

        meter = re.compile(r"› Claude II .*?(\d+)% left")
        self.at(INSIDE)
        write_reading(70)
        self.term.wait(lambda screen: (m := meter.search(screen)) and m[1] == "70", bound=10)
        at_70 = self.shown()
        added = self.sub_lines(at_70, "Claude II")
        row = added[0]

        # a fresh reading starts a glide on the same held instant; ChatGPT's unread->80% jump
        # proves the redraw landed at INSIDE without leaving the held moment
        write_reading(30, openai_left=80)
        self.term.wait(lambda screen: "80% left" in screen, bound=10)
        at_glide_start = self.shown()
        self.assertEqual(at_glide_start[row], at_70[row])

        # past FADE while still mid-GLIDE: fade has settled to resting colour, glide still moves
        self.at(PAST)
        self.term.wait(lambda screen: (m := meter.search(screen)) and 30 < int(m[1]) < 70, bound=10)
        at_mid_glide = self.shown()

        # past GLIDE: settled at 30% left, matching a page opened afresh
        settled = INSIDE + GLIDE + 0.05
        self.at(settled)
        self.term.wait(lambda screen: (m := meter.search(screen)) and m[1] == "30", bound=10)
        at_end = self.shown()

        label = plain(at_end[row]).index("Claude II")
        self.assertNotEqual(at_glide_start[row][label], at_end[row][label])
        self.assertEqual(at_mid_glide[row][label], at_end[row][label])
        afresh = self.afresh_on_second(added[1:], since=settled)
        self.assertEqual(at_end[1:], afresh[1:])

    def test_at_eight_colours_nothing_moves(self):
        self.open_page(env={"TERM": "xterm", "COLORTERM": ""})
        self.sign_in_second()
        at_back = self.shown()
        added = self.sub_lines(at_back, "Claude II")
        afresh = self.afresh_on_second(added[1:], movable=False)
        self.assertEqual(at_back[1:], afresh[1:])


if __name__ == "__main__":
    unittest.main(verbosity=2)
