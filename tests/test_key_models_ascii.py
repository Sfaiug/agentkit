"""Where stdout takes ASCII alone, `ak models` prints in ASCII: `, ` sets apart the parts of a
usage cell, whose money takes its currency's ISO code, and the parts of the note under the tables.

Black-box: the program `AK_BIN` names, set up as tests/test_key_models_own_tables.py sets it
up, in the C locale with Python's UTF-8 mode and locale coercion off, and in a UTF-8 locale
whose stdout PYTHONIOENCODING makes ASCII, so a character outside ASCII stops it; judged by the
output and exit code.  Fails against /bin/false.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akscreen import ENV
from test_key_models_own_tables import MODELS, TAKEN_BACK, used_home

ASCII = [{"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"},
         {"LC_ALL": "C.UTF-8", "PYTHONIOENCODING": "ascii"}]


class ModelsAscii(unittest.TestCase):
    def models(self, home, columns, env):
        """`ak models`'s lines on `columns` cells in `env`, every one ASCII."""
        done = home.ak("models", env={**ENV, **env, "COLUMNS": str(columns)})
        self.assertEqual(done.code, 0, done.err)
        self.assertTrue(done.out.isascii(), done.out)
        return done.out.splitlines()

    def test_usage_takes_its_currency_s_code_and_a_comma_before_its_share(self):
        home = used_home()
        self.addCleanup(home.close)
        akconfig.write(home, MODELS, orchestrator="nova", workers=["bolt"], reviewers=["crux"],
                       settings={"money": {"currency": "EUR"}},
                       providers={"anthropic": {"mode": "subscription", "accounts": ["default"]},
                                  "openai": {"mode": "subscription",
                                             "accounts": ["default", "second"]}})
        for env in ASCII:
            with self.subTest(env):
                shown = self.models(home, 120, env)
                self.assertTrue(next(line for line in shown if line.startswith(
                    "* Acme Nova 7 Plus")).endswith("  EUR 0.15, 0.4%"), shown)
                self.assertEqual(shown[-5:], [
                    "answers in: half its turns take no longer, "
                    "missed asks: what you asked for that a finished job lacked, per check",
                    f"reviews and issues: per task, {TAKEN_BACK}",
                    "work: building and reviewing, wait: the task's own checks and waiting",
                    "work, wait and usage: per task that went live, "
                    "usage also as a share of one login's week on its plan",
                    "no amount: no price in euros for OpenAI - pro (c, Money)"])


if __name__ == "__main__":
    unittest.main()
