"""A Discord secret typed and saved with Enter blinks its row where what it wrote differs from
the secret as the field opened on it (the owner, 28 Nov 2026: "Build it per screen"; "A press
that changes nothing blinks nothing").
Black-box: `AK_BIN` in tmux (tests/fixtures/akterm.py), the clock in AK_MOTION_CLOCK, reusing
tests/test_key_a_field_saved_blinks_its_row.py's helpers."""

from pathlib import Path
import sys
import unittest
from unittest.mock import ANY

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
    opened, at, shows, settled, blinks, unlit = (
        Saved.opened, Saved.at, Saved.shows, Saved.settled, Saved.blinks, Saved.unlit)

    def terminal(self):
        term = Terminal(self.home, size=(100, 30), env={
            "COLORTERM": "truecolor", "AK_MOTION_CLOCK": str(self.clock)})
        term.open("Notifications")
        term.wait("Paste its link")
        return term

    def test_each_saved_blinks_its_row(self):
        self.opened("config_notifications")
        lines = lambda rows: [plain(row).rstrip() for row in rows]
        anew = "Up", "Up", "Right", "Right", "Right", "Enter", "Enter"      # its steps, a field
        for keys, field, end, then in (
                (["Enter"], HOOK, "blinks", "link\n\n"), ([], "12a4", "Enter", "only digits"),
                (["Enter", "Enter"], USER, "blinks", "disabled"),
                (anew, HOOK, "over", "id …5432"), ([], USER, "blinks", "disabled"),
                ([*anew, "Enter"], "9", "Escape", "connect"), (["Enter"], "9", "Escape", "connect"),
                (["Enter"], "…a1B2c3", "Enter", "id …5678"), ([], "id …5678", "Enter", "disabled"),
                ([*anew, "Enter"], USER, "Enter", "disabled"),
                ([*anew, "Enter"], USER, "over", "disabled")):
            self.term.keys(*keys)
            self.term.type(field if field.isascii() else "")    # else what is saved, shown dim
            typed = f"     {field}"
            before = self.shows(lambda rows: {typed, "  ⏎ save   esc back"} <= {*lines(rows)})
            if end == "over":       # another program's write meanwhile is not the person's change
                self.home.write(".agentkit/secrets/discord_user_id", "987654321098765432")
            self.term.keys("Escape" if end == "Escape" else "Enter")
            if end == "blinks":
                self.blinks(before, lines(before).index(typed), range(100))
                self.at(self.now + 1)
            self.shows(lambda rows: then in "\n".join(lines(rows)) and typed not in lines(rows))
            self.unlit(ANY, field)      # ANY: tmux may be read part way through a draw
        self.assertIn(USER, (self.home.path / ".agentkit/secrets/discord_user_id").read_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
