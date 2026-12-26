"""`Subscriptions` on `c`, as the owner chose on 26 Oct 2026: each subscription under its
company, drawn as the main screen draws its meter; the row the highlight is on opens a dim line
of its limits where it has any (tests/test_key_subscriptions_says_each_limit.py), then one line:
its login's email and plan as its harness names it (tests/test_key_plan_reads_ultra.py), or
when it ends while that is soon, then its acts, lit on `→ log in again` where its login ending
soon offers it, so Enter signs it in again, never removes; and what `+ add a subscription`
adds comes back lit, its line saying whose it is.
Black-box: `AK_BIN`'s menu in a terminal (tests/fixtures/akterm.py) over usage and logins in a
temporary HOME, harnesses faked (tests/fixtures/fakeadapter.py), NO_COLOR, so the lit act is
bracketed.  This test fails against `/bin/false`.
"""

import fcntl
import json
import re
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.measured import measured_menu

MAIN_KEYS = "  ↑↓←→ move   ⏎ open   n new   c config   esc leave"
PAGE_KEYS = "  ↑↓←→ move   ⏎ {}   esc back"     # Enter's word: the lit act's, or `open`
UNLIT = "  ↑↓←→ move   esc back"                 # no act lit
PAGE, ADD = "agentkit · config · subscriptions", "agentkit · config · add a subscription"


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def title(screen):
    return lines(screen)[0].rsplit(" ", 1)[0].strip()


def body(screen):     # the page between its rule and its key line
    shown = lines(screen)
    end = max(number for number, line in enumerate(shown) if line.startswith(PAGE_KEYS[:13]))
    return "\n".join(shown[2:end]).strip("\n").split("\n")


def meters(screen):
    """{label: what it has left}, as the screen draws them, each bar full from the left for that,
    to half a cell: the main screen's fill their cells and the page's are ten long."""
    found = re.findall(r"(Claude I+|ChatGPT)\s+([━╸─]+)  +(\d+)% left", screen)
    return {label: left for label, bar, left in found
            if re.fullmatch(r"━*╸?─*", bar)
            and 2 * bar.count("━") + bar.count("╸") == round(2 * len(bar) * int(left) / 100)}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class SubscriptionsPage(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        akconfig.write(self.home, {"fable": "claude", "astra": "codex"}, providers={
            "anthropic": {"mode": "subscription", "accounts": ["default", "two"]}})
        now = time.time()

        def used(percent, *meters):
            return {"meters": [{"name": "weekly", "used": percent, "window_secs": 604800},
                               *meters], "error": None}
        # Claude I's 5-hour window: the limit its lit row's line says
        window = {"name": "session", "used": 25, "window_secs": 18000, "resets_at": int(now + 3600)}
        self.home.write(".agentkit/state/usage.json", {"fetched_at": now, "providers": {
            "anthropic": {"accounts": {"default": used(16, window), "two": used(71)}},
            "openai": {**used(0), "resets": 1}}})
        def login(email, plan=None, ends=None):
            return {"email": email, "ends": ends, "plan": plan, "checked_at": now}
        ends = int(now + 2 * 86400)       # Claude II's, UTC as the menu reads it
        self.two = time.strftime("    login two@acme.test ends %a %d %b %H:%M (in 2 days)",
                                 time.gmtime(ends))
        self.home.write(".agentkit/state/logins.json", {
            "anthropic": {"default": login("owner@acme.test", "max 20x"),
                          "two": login("two@acme.test", ends=ends)},
            "openai": {"default": login("owner@acme.test", "plus")}})
        self.term = measured_menu(self, self.home, size=(100, 40), env={"NO_COLOR": "1"},
                                  ready=None)
        self.main = self.term.wait(lambda screen: MAIN_KEYS in lines(screen)
                                   and len(meters(screen)) == 3)
        self.term.keys("c")
        self.term.wait(lambda screen: "› Fable 5.1" in screen)
        self.term.keys("Down", "Down", "Down")        # past 6 Astra and `Models`
        self.term.wait("› Subscriptions")
        self.term.keys("Enter")
        self.page = self.term.wait(lambda shown: title(shown) == PAGE and "› Claude I " in shown
                                   and UNLIT in lines(shown))

    def test_each_subscription_sits_under_its_company_with_the_main_screen_s_meter(self):
        self.assertEqual(body(self.page), [
            "Anthropic",
            "› Claude I   ━━━━━━━━╸─  84% left",
            "    5h 75% left",
            "    owner@acme.test · ULTRA   − remove",
            "  Claude II  ━━━───────  29% left",
            "OpenAI",
            "  ChatGPT    ━━━━━━━━━━  100% left",
            "",
            "  + add a subscription"])
        self.assertEqual(meters(self.page), meters(self.main))
        self.assertEqual(len(meters(self.page)), 3)

    def test_the_pointed_row_s_line_shows_its_login_and_enter_signs_it_in_again(self):
        self.term.keys("Down")
        pointed = self.term.wait("› Claude II")
        self.assertEqual(body(pointed)[1:5], [
            "  Claude I   ━━━━━━━━╸─  84% left",
            "› Claude II  ━━━───────  29% left",
            self.two + "   [→ log in again]   − remove",
            "OpenAI"])
        self.term.keys("Down")
        chatgpt = body(self.term.wait(lambda shown: "› ChatGPT" in shown and " · plus " in shown
                                      and UNLIT in lines(shown)))
        self.assertIn("› ChatGPT    ━━━━━━━━━━  100% left · 1 reset in hand", chatgpt)
        self.assertIn("    owner@acme.test · plus   → spend a reset   − remove", chatgpt)
        # its row, gutters counted, too wide for the reset beside it: the reset goes under it,
        # never past the edge, where the terminal would wrap it and push every row below down
        self.term.resize(50, 40)
        narrow = body(self.term.wait(lambda shown: "› ChatGPT    ━━━━━━━━━━  100% left"
                                     in lines(shown)))
        self.assertEqual(narrow[4:7], ["› ChatGPT    ━━━━━━━━━━  100% left",
                                       "    owner@acme.test · plus · 1 reset in hand",
                                       "    → spend a reset   − remove"])
        self.term.resize(100, 40)
        self.term.wait(lambda shown: "100% left · 1 reset in hand" in shown)
        self.term.keys("Right")
        self.term.wait(lambda screen: "[→ spend a reset]" in screen
                       and PAGE_KEYS.format("spend a reset") in lines(screen))
        self.term.keys("Up")
        self.term.wait(self.two + "   [→ log in again]   − remove")
        self.term.keys("Enter")
        self.term.wait(lambda screen: title(screen) == PAGE and "› Claude II" in screen
                       and self.fakes["claude"].calls("login"))
        [call] = self.fakes["claude"].calls("login")
        self.assertEqual((call["argv"], call["env"].get("AGENTKIT_ACCOUNT")), (["again"], "two"))
        self.assertEqual(akconfig.read(self.home)["providers"]["anthropic"]["accounts"],
                         ["default", "two"])

    def test_a_subscription_just_added_comes_back_pointed_at_with_its_login(self):
        for account, owner in (("default", "owner"), ("two", "two"), (None, "new")):
            self.fakes["claude"].answer("login-end", json.dumps({"email": f"{owner}@acme.test"}),
                                        account=account)
        self.term.keys("Down", "Down", "Down")
        self.term.wait(PAGE_KEYS.format("open"))           # on `+ add a subscription`
        self.term.keys("Enter")
        offered = self.term.wait(lambda screen: title(screen) == ADD and "Claude III" in screen)
        rows = [line[2:] for line in lines(offered)[2:] if line[:2] in ("  ", "› ")]  # no heading
        self.term.keys(*["Down"] * rows.index("Claude III"), "Enter")
        added = self.term.wait(lambda screen: title(screen) == PAGE and "› Claude III" in screen)
        self.assertEqual(body(added)[3:], [
            "› Claude III  — no reading yet",
            "    no reading yet",
            "    new@acme.test   − remove",
            "OpenAI", "  ChatGPT     ━━━━━━━━━━  100% left", "",
            "  + add a subscription"])

    def test_the_row_a_removal_lights_opens_lit_as_any_row_opens(self):
        self.term.keys("Down", "Right")
        self.term.wait(lambda screen: self.two + "   → log in again   [− remove]" in lines(screen)
                       and PAGE_KEYS.format("remove") in lines(screen))
        self.term.keys("Enter")
        self.term.wait("Remove Claude II?")
        self.term.keys("Down", "Enter")                  # Keep is picked first
        left = self.term.wait(lambda screen: title(screen) == PAGE and "› ChatGPT" in screen)
        # nothing lit: not Claude II's `− remove`, nor a `log in again` its login far off lacks
        self.assertIn("    owner@acme.test · plus   → spend a reset   − remove", body(left))
        self.assertIn(UNLIT, lines(left))

    def test_a_reading_that_lands_shows_without_a_key(self):
        # the menu's opening probe written first, or it writes back the reading it took before
        usage = self.home.path / ".agentkit/state/usage.json"
        self.term.wait(lambda _: all("probed_at" in prov for prov in json.loads(
            usage.read_text())["providers"]["anthropic"]["accounts"].values()))
        # under ak's own lock, or a write of the menu's under way puts back what it read before
        with open(usage.with_name("usage.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.home.write(".agentkit/state/usage.json", {"fetched_at": time.time(), "providers": {
                "anthropic": {"accounts": {"default": {"meters": [{"name": "weekly", "used": 16,
                                                                    "window_secs": 604800}]},
                                           "two": {"meters": [{"name": "weekly", "used": 50,
                                                                "window_secs": 604800}]}}}}})
        self.term.wait("  Claude II  ━━━━━─────  50% left")


if __name__ == "__main__":
    unittest.main()
