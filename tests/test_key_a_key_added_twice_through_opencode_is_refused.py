"""Enter the same key twice on Subscriptions, then another, through the real OpenCode adapter."""

import json
import unittest

from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, Home
from test_key_a_named_opencode_login_is_kept_in_its_own_database import FAKE_OPENCODE
from test_key_adding_a_subscription_takes_the_newest_release import add_rows, open_add
from test_key_new_subscription_signs_in_afresh import PAGE, row_at, title


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class DuplicateOpenCodeKey(unittest.TestCase):
    def test_only_a_different_key_adds_a_second_subscription(self):
        home = self.enterContext(Home())
        # The fake exports each stored credential id as key_<id>.
        prompt = 'input("API key? ").removeprefix("key_")'
        home.fake("opencode", FAKE_OPENCODE.replace('f"cred_{t}"', prompt))
        data = home.path / ".local/share/opencode"
        config = akconfig.write(home, ["fable"])
        term, screen = open_add(self, home)

        def databases():
            return {p.name: json.loads(p.read_text()) for p in data.iterdir()}

        def enter_key(key):
            term.wait("API key?")
            term.keys(key, "Enter")

        def add_second(key):
            term.keys("Enter")
            term.wait("  MiMo II")
            term.keys("Down", "Enter")
            enter_key(key)

        term.keys(*["Down"] * add_rows(screen).index("another provider"), "Enter")
        term.wait("API key")
        term.keys("/mimo", "Enter")
        enter_key("key_mine")
        term.wait("⏎ open")
        term.keys("Enter")
        term.wait("  effort")
        term.keys("Enter")
        term.wait(lambda s: title(s) == PAGE and row_at(s, "MiMo", "›") is not None)
        before = config.read_bytes()
        original = {"opencode.db": {"mimo": ["mine"]}}
        self.assertEqual(databases(), original)

        term.keys("Down")
        for key in ("key_mine", "key_mine "):
            add_second(key)
            shown = term.wait(lambda s: title(s) == PAGE or "already added" in s and "esc back" in s)
            self.assertIn("key …mine is already added as MiMo", shown.splitlines())
            term.keys("Enter")
            shown = term.wait(lambda s: title(s) == PAGE and "› + add a subscription" in s)
            self.assertIsNotNone(row_at(shown, "MiMo"))
            self.assertIsNone(row_at(shown, "MiMo II"))
            self.assertEqual(config.read_bytes(), before)
            self.assertEqual(databases(), original)

        add_second("key_other")
        term.wait(lambda s: title(s) == PAGE and row_at(s, "MiMo II") is not None)
        first, second = akconfig.read(home)["providers"]["mimo"]["accounts"]
        self.assertEqual(first, "default")
        self.assertNotIn(second, ("", first))
        self.assertEqual(databases(), {**original, f"opencode-{second}.db": {"mimo": ["other"]}})


if __name__ == "__main__":
    unittest.main()
