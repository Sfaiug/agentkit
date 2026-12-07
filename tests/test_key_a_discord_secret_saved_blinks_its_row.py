"""A Discord secret typed and saved with Enter blinks its row where what it wrote differs from
the secret as the field opened on it (the owner, 28 Nov 2026: "Build it per screen"; "A press
that changes nothing blinks nothing"): `c` → Discord's `Mention` and `Webhook`, each typed a new
value and Enter, that row on the accent as a Money field's is while the clock stands; past
motion.FADE, the page as opened afresh with the new value.  The same value typed again, Esc,
Enter with nothing typed, a user id with a letter in it, and the value the field opened on typed
over another program's write meanwhile blink nothing.
Black-box: `AK_BIN` in tmux (tests/fixtures/akterm.py), the clock in AK_MOTION_CLOCK, reusing
tests/test_key_a_field_saved_blinks_its_row.py's helpers."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
from fixtures.akterm import Terminal
import test_key_a_field_saved_blinks_its_row as field_saved

USER = "123456789012345678"
HOOK = "https://acme.example/api/webhooks/42/tokena1B2c3"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ADiscordSecretSavedBlinksItsRow(unittest.TestCase):
    Saved = field_saved.AFieldSavedBlinksItsRow
    opened, at, shows, settled, blinks, past = (
        Saved.opened, Saved.at, Saved.shows, Saved.settled, Saved.blinks, Saved.past)
    afresh, unlit, save_and_check = Saved.afresh, Saved.unlit, Saved.save_and_check

    def terminal(self):
        """`c` → Discord through `AK_BIN` on the held clock."""
        term = Terminal(self.home, size=(100, 30), env={
            "COLORTERM": "truecolor", "AK_MOTION_CLOCK": str(self.clock)})
        term.wait("esc leave")
        term.keys("c")
        term.wait("› Fable 5.1")
        term.keys(*["Down"] * 3)
        term.wait("› Discord")
        term.keys("Enter")
        term.wait("Webhook")
        return term

    def typed(self, *keys):
        """The field opened on the highlighted row, `keys` pressed: text typed, a key by name."""
        self.term.keys("Enter")
        self.term.wait("⏎ save")
        for key in keys:
            self.term.keys(key) if key in ("Enter", "Escape") else self.term.type(key)

    def kept(self, row, after, typed):
        """`typed` again, Esc and Enter with nothing typed each blink nothing on `row`."""
        for keys in ((typed, "Enter"), ("9", "Escape"), ("Enter",)):
            self.typed(*keys)
            self.unlit(after, row)

    def test_mention_saved_blinks_its_row(self):
        first = self.opened("config_discord")
        mention = next(n for n, row in enumerate(first) if "Mention" in plain(row))
        reach = lambda term: None       # the page opens on it
        after = self.save_and_check(mention, USER, "id …5678", reach)
        self.kept(mention, after, USER)

        # a user id with a letter in it is refused, and blinks nothing
        self.typed("12a4", "Enter")
        self.unlit(self.shows(lambda rows: any("only digits" in plain(line) for line in rows)),
                   mention)

        # another program's write while the field is open is not the person's change
        self.typed()
        self.home.write(".agentkit/secrets/discord_user_id", "987654321098765432\n")
        self.term.type(USER)
        self.term.keys("Enter")
        self.unlit(after, mention)

    def test_webhook_saved_blinks_its_row(self):
        first = self.opened("config_discord")
        webhook = next(n for n, row in enumerate(first) if "Webhook" in plain(row))

        def reach(term):
            term.keys("Down")
            term.wait("› Webhook")

        reach(self.term)
        self.settled()
        after = self.save_and_check(webhook, HOOK, "…a1B2c3", reach)
        self.kept(webhook, after, HOOK)


if __name__ == "__main__":
    unittest.main(verbosity=2)
