"""What an act on `Subscriptions` does (its table: tests/test_subscription_rows_keep_their_size.py).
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
PAGE_KEYS = "  ↑↓←→ move   ⏎ {}   + add   esc back"     # Enter's word: the lit act's
PRICE = PAGE_KEYS.format("change the price")    # a row whose plan is known opens lit on it
PAGE, ADD = "agentkit · config · subscriptions", "agentkit · config · add a subscription"


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def title(screen):
    return lines(screen)[0].rsplit(" ", 1)[0].strip()


def body(screen):     # the page between the tabs and its key line
    shown = lines(screen)
    first = shown.index("  [Models]  Machines   Settings") + 1
    end = max(number for number, line in enumerate(shown) if line.startswith(PAGE_KEYS[:13]))
    return "\n".join(shown[first:end]).strip("\n").split("\n")


def meters(screen):
    """{label: what it has left}, as the screen draws them, each bar full from the left for that,
    to half a cell."""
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
            "openai": {**used(0), "resets": 1, "plan": "plus"}}})     # changed since it signed in
        def login(email, plan=None, ends=None):
            return {"email": email, "ends": ends, "plan": plan, "checked_at": now}
        ends = int(now + 2 * 86400)       # Claude II's, UTC as the menu reads it
        self.two = time.strftime("  login two@acme.test ends %a %d %b %H:%M (in 2 days)",
                                 time.gmtime(ends))
        self.home.write(".agentkit/state/logins.json", {
            "anthropic": {"default": login("owner@acme.test", "max 20x"),
                          "two": login("two@acme.test", ends=ends)},
            "openai": {"default": login("owner@acme.test", "pro")}})
        self.term = measured_menu(self, self.home, size=(100, 40), env={"NO_COLOR": "1"},
                                  ready=None)
        self.main = self.term.wait(lambda screen: MAIN_KEYS in lines(screen)
                                   and len(meters(screen)) == 3)
        self.term.keys("c")
        self.term.wait(lambda screen: "› Fable 5.1" in screen)
        self.term.keys(*["Down"] * 4)   # past Codex, 6 Astra and Your runs
        self.term.wait("› Subscriptions")
        self.term.keys("Enter")
        self.page = self.term.wait(lambda shown: title(shown) == PAGE and "› Claude I " in shown
                                   and PRICE in lines(shown))

    def cursor(self):
        return self.term._ask("display-message", "-p", "-t", self.term.pane,
                              "#{cursor_x} #{cursor_y}").strip()

    def test_the_pointed_row_s_line_shows_its_login_and_enter_signs_it_in_again(self):
        self.term.keys("Down")
        self.term.wait(lambda screen: "[sign in] remove" in screen and self.two in lines(screen))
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
        self.term.add("Claude")
        added = self.term.wait(lambda screen: title(screen) == PAGE and "› Claude III" in screen
                               and "esc back" in screen)
        self.assertIn("  new@acme.test", body(added))

    def test_add_stays_under_the_pointer_as_it_leaves_a_price(self):
        at = f"{PRICE.index('+ add') + 1};{lines(self.page).index(PRICE) + 1}"
        self.term.type(f"\x1b[<35;{at}M")
        self.term.wait(lambda screen: "  Claude I " in screen and PRICE in lines(screen))
        self.term.type(f"\x1b[<0;{at}M\x1b[<0;{at}m")
        self.term.wait("› Add  [Claude]")

    def test_the_row_a_removal_lights_opens_lit_as_any_row_opens(self):
        self.term.keys("Down", "Right")
        self.term.wait(lambda screen: " sign in [remove]" in screen
                       and PAGE_KEYS.format("remove") in lines(screen))
        self.term.keys("Enter")
        self.term.wait("remove it?  yes [no]")
        self.term.keys("Left", "Enter")
        left = self.term.wait(lambda screen: title(screen) == PAGE and "› ChatGPT" in screen)
        self.assertIn(PRICE, lines(left))

    def test_a_price_is_changed_on_its_row_and_an_enter_too_many_changes_nothing(self):
        yours, under = {"USD": {"anthropic": {"max 20x": 150.5}}}, {
            "  owner@acme.test · 5h 75% left", "  + add a subscription"}    # stay as it is typed
        for keys, typing, price, total, paid in (    # with ChatGPT's 20, without Claude II's
                ("Enter", 29, "[200]", "220", None), ("Enter", None, "[200]", "220", None),
                ("Enter 1 5 0 . 5", 29, "[150.5]", "220", None),        # typed over it
                ("Enter", None, "[150.50]", "170.50", yours),
                ("Enter" + " BSpace" * 6, 26, "200 ", "170.50", yours),    # emptied: the list
                ("Enter", None, "[200]", "220", None)):         # price, not lit, then its own
            self.term.keys(*keys.split())
            self.term.wait(lambda screen: {
                "  ⏎ save   esc back" if typing else PRICE, *under,
                f"› Claude I   ULTRA  {price:>10}".rstrip(), f"{'at least ' + total:>29}"} <= {
                    *lines(screen), *(line[:30].rstrip() for line in lines(screen))}
                and (not typing or self.cursor() == f"{typing} 8"))
            self.assertEqual(akconfig.read(self.home).get("money", {}).get("paid"), paid)
        self.term.keys("Escape")                    # the same sum on the row that opens the page
        self.term.wait(lambda screen: re.search(
            r"› Subscriptions +3 logins  at least \$220 a month\n", screen))

    def test_a_price_is_typed_on_as_the_screen_narrows(self):
        self.term.keys("Enter", "1", "5")
        self.term.wait("[15]")
        self.term.resize(45, 30)
        self.term.keys("0")
        self.term.wait(lambda screen: lines(screen)[9:12] == [
            "› Claude I   ULTRA       [150] –",
            "  Claude II  –              –  –",
            "  ChatGPT    plus          20  –"] and self.cursor() == "29 9")
        self.term.keys("Enter")         # saved, its column goes, and with it what Enter acts on
        self.term.wait(lambda screen: "⏎" not in screen and "esc back" in screen)
        self.term.resize(160, 40)
        self.term.wait(lambda screen: PRICE in lines(screen) and "[150]" in screen)

    def test_a_click_on_a_price_lights_its_row_and_the_next_opens_it(self):
        at = body(self.page)[0].index("$ a month")        # its cell's first, the blank before it
        row = next(n for n, line in enumerate(lines(self.page), 1) if " plus " in line)
        press, release = (f"\x1b[<0;{at};{row}{end}" for end in "Mm")
        self.term.type(press + release)
        self.term.wait(lambda screen: "› ChatGPT " in screen and "[20]" in screen)
        self.term.type(press + release)
        self.term.wait("⏎ save")
        self.term.keys("Escape", "Right")
        self.term.wait("[reset]")
        self.term.type(press)                 # pressed in dollars, another window sets euros
        path = self.home.path / ".agentkit/config.toml"
        path.write_text(f'{path.read_text()}\n[money]\ncurrency = "EUR"\n')
        self.term.wait("€ a month")
        self.term.type(release)
        self.term.keys("Right")
        self.term.wait("[remove]")
        self.term.keys("Up")
        self.term.wait("› Claude II ")
        self.term.type(f"\x1b[<35;97;{row}M")     # a word come up under the pointer is lit
        self.term.wait(lambda screen: lines(screen)[row - 1].endswith("reset [remove]"))
        self.term.keys("Up")
        self.term.wait("› Claude II ")
        self.term.type(f"\x1b[<35;80;{row}M")     # one a resize moves under it is not
        self.term.wait(lambda screen: "[?]" in lines(screen)[row - 1])
        self.term.resize(90, 40)
        self.term.wait(lambda screen: re.fullmatch(
            r"(?=.{89}$).*\[\?\].* reset  remove", lines(screen)[row - 1]))

    def test_a_currency_typed_with_a_price_becomes_the_one_of_every_price(self):
        for typed, says in ("180€", ""), ("$", "a price is a number like 180 or 180.50"):
            self.term.keys("Enter", *["BSpace"] * 3, *typed, "Enter")
            self.term.wait(lambda screen: "plan   € a month" in screen and says in screen
                           and "ULTRA       [180]" in screen and PRICE in lines(screen))
            self.assertEqual(akconfig.read(self.home)["money"], {
                "currency": "EUR", "paid": {"EUR": {"anthropic": {"max 20x": 180}}}})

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
        self.term.wait(lambda screen: meters(screen).get("Claude II") == "50")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class UsedBefore(unittest.TestCase):
    setUp = SubscriptionsPage.setUp

    def test_what_the_four_weeks_before_took_stands_last_and_goes_first(self):
        def table(screen):
            return [line.removesuffix("remove").rstrip() for line in body(screen)[:4]]
        before, took = table(self.page), (
            "% used before", " 94  301    –   88", "  –    –    –    –", "  –    3   90    0")
        weeks = [94.4, 301, None, 88]       # over 100: renewed early, and used again
        for width, read in ((120, weeks), (120, ["94", *weeks[1:]]), (120, weeks),
                            (120, weeks[1:]), (120, weeks), (76, weeks), (77, weeks)):
            shown = [f"{row:<41}{used}" for row, used in zip(before, took)]
            self.home.write(".agentkit/state/your-runs.json", {"before": {"anthropic": {
                "default": read}, "openai": {"default": [None, 3, 90, 0]}}})
            self.term.resize(width, 40)
            self.term.wait(lambda screen: "a month" in screen and table(screen) == (
                shown if width > 76 and read == weeks else before))
        self.term.keys("Enter", "1", "5")
        self.term.wait("[15]")
        self.term.resize(70, 40)               # while a price is typed too
        self.term.wait(lambda screen: "[15] " in screen and "% used" not in screen
                       and any(line.endswith(" new week") for line in lines(screen)))
        self.term.resize(45, 40)
        self.term.wait("› Claude I   ULTRA        [15] –\n")


if __name__ == "__main__":
    unittest.main()
