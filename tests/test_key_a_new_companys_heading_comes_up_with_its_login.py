"""A new company's heading comes up with its first login on `Subscriptions`.

The owner, 24 Nov 2026: a removed row fades out and a new one comes up, on every list,
subscriptions among them.  Claude alone on the page, the first login of a company not on it
signed in through `+ add a subscription` -- ChatGPT, under OpenAI, and one OpenCode lists under
a name wider than the terminal, its heading cut to the page -- the motion clock held inside
`motion.FADE` of the page drawn back: the company's heading and the login's lines (its row and
what it opens) stand on their lines in the same characters as once the clock is past
`motion.FADE` and other colours, while every other row is, colours and all, as it is past it;
past `motion.FADE`, the page is the one Subscriptions opened afresh on that home shows.  A login
added under a company on the page leaves that heading as it is at rest throughout.

Black-box: the program `AK_BIN` names, on the home, fake adapters and helpers of
tests/test_key_a_login_just_added_comes_up.py, OpenCode's fake listing the wide company signed
in with one model, judged only at held moments of the clock.  Fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import fakeadapter
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import ATTRIBUTES, ink, plain
from test_key_a_login_just_added_comes_up import BACK, INSIDE, PAST, Page
from test_key_new_subscription_signs_in_afresh import PAGE, title

WIDE = ("Nuage Pro International Research and Cloud Model Subscription for Schools, Labs and "
        "Public Institutions")
WIDE_CUT = WIDE[:99] + "…"      # cut to the terminal's 100 cells
WIDE_LOGIN = "Nuage Pro…"       # its login's label, cut to the label's cells


def inks(line):
    """Each character a line (`looks`) shows, but spaces, in its colour, as the eye reads it:
    bold or a background lost alone is no colour of its own."""
    return [(char, ink(shown) - ATTRIBUTES) for char, shown in line if char != " "]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ANewCompanysHeadingComesUpWithItsLogin(Page, unittest.TestCase):
    def held(self, login):
        """The page drawn back on `login` just added at BACK, then at INSIDE and PAST: the three
        screens, and `login`'s lines."""
        at_back = self.shown()
        added = self.sub_lines(at_back, login)
        self.at(INSIDE)
        at_inside = self.wait_changed(at_back, added)
        self.at(PAST)
        return (at_back, at_inside, self.wait_changed(at_inside, added)), added

    def comes_up(self, heading, logins):
        """The second of `logins`, just added, comes up under `heading`, which comes up with it."""
        (at_back, at_inside, at_past), added = self.held(logins[1])
        self.assertEqual(plain(at_back[added[0] - 1]).rstrip(), heading)
        coming = [added[0] - 1, *added]
        for moment, screen in ((BACK, at_back), (INSIDE, at_inside)):
            for i in range(1, len(at_past)):    # rule through key line (header holds wall HH:MM)
                if i in coming:
                    self.assertEqual(plain(screen[i]), plain(at_past[i]), (moment, i))
                    for (char, now), (_, rest) in zip(inks(screen[i]), inks(at_past[i])):
                        self.assertNotEqual(now, rest, (moment, i, char))
                else:
                    self.assertEqual(screen[i], at_past[i], (moment, i))
        afresh = self.afresh_on_second(added[1:], logins=logins)
        self.assertEqual(at_past[1:], afresh[1:])

    def test_a_new_companys_heading_comes_up_with_its_login(self):
        self.open_page(models={"fable": "claude"})
        self.sign_in_second("ChatGPT")
        self.comes_up("OpenAI", ("Claude", "ChatGPT"))

    def test_a_new_company_wider_than_the_terminal_comes_up_cut(self):
        opencode = fakeadapter.install(self.home, opencode="pass")["opencode"]
        opencode.answer("providers", f"nuage\t{WIDE}\tsubscription")
        opencode.answer("models", "nuage/cirrus-1\tCirrus 1\tnone")
        self.open_page(models={"fable": "claude"})
        rows = self.add_list("another provider")
        self.term.keys(*["Down"] * rows.index("another provider"))
        self.term.wait("› another provider")
        self.term.keys("Enter")
        self.term.wait("›   Cirrus 1")
        self.term.keys("Enter")
        self.term.wait("›   none")
        self.at(BACK)
        self.term.keys("Enter")
        self.term.wait(lambda screen: title(screen) == PAGE and "− remove" in screen)
        self.comes_up(WIDE_CUT, ("Claude", WIDE_LOGIN))

    def test_a_login_added_under_a_company_on_the_page_leaves_its_heading_at_rest(self):
        self.open_page(models={"fable": "claude"})
        self.sign_in_second("Claude II")
        screens, _ = self.held("Claude II")
        heading = [plain(row).rstrip() for row in screens[0]].index("Anthropic")
        for moment, screen in zip((BACK, INSIDE), screens):
            self.assertEqual(screen[heading], screens[2][heading], moment)


if __name__ == "__main__":
    unittest.main(verbosity=2)
