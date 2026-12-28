"""`ak models`'s unpriced-plan note names each plan as `Subscriptions` does:
the `plan_name` of the harness that signs the provider's logins in (`adapters/claude.toml`
`[plan_names]`), or `login-end`'s own word where there is none.

The owner, 10 Nov 2026: "Rename 20x max to ULTRA."  Black-box: `AK_BIN`'s
`ak models` via tests/test_key_models_own_tables.py's `used_home`.  Fails against `/bin/false`.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akscreen import ENV
from test_key_models_names_plans_without_a_price import PROVIDERS
from test_key_models_own_tables import MODELS, NOTE, WIDE, used_home


class ModelsNoteNamesAPlanAsSubscriptionsDoes(unittest.TestCase):
    def test_unpriced_note_names_max_20x_as_ultra(self):
        home = used_home("reviewer")
        self.addCleanup(home.close)
        manifest = Path(home.env["AGENTKIT_ADAPTER_DIR"]) / "claude.toml"
        # Drop the euro price of `max 20x`, keeping the shipped `[plan_names]`, so `ak models`
        # names it in its unpriced-plan note.
        before = manifest.read_text()
        after = before.replace('"max 20x" = 180\n', "")
        self.assertNotEqual(after, before)
        manifest.write_text(after)
        akconfig.write(home, MODELS, orchestrator="nova", workers=["bolt"], reviewers=["crux"],
                       settings={"money": {"currency": "EUR"}}, providers=PROVIDERS)
        done = home.ak("models", env={**ENV, "COLUMNS": str(WIDE)})
        self.assertEqual(done.code, 0, done.err)
        self.assertNotIn("20x", done.out)
        lines = done.out.splitlines()
        self.assertEqual(lines[lines.index(NOTE[0]) - 1:], [
            "", *NOTE,
            "no amount: no price in euros for Anthropic · ULTRA, OpenAI · pro (c, Subscriptions)"])


if __name__ == "__main__":
    unittest.main()
