"""The live contract's resume reads the filename bare, in backticks or as a Markdown link's text,
and its login question waits for a host too busy to answer a turn in time."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, contract, worker


class LoginTest(unittest.TestCase):
    def test_a_login_said_missing_after_a_turns_cap_is_still_missing(self):
        with tempfile.TemporaryDirectory(prefix="ak-test-contract-login-") as tmp:
            acme = Path(tmp, "acme.sh")
            Path(tmp, "acme.toml").write_text('[update]\nversion = ["sh"]\n')
            acme.write_text("#!/bin/sh\nsleep 1\necho 'acme: no login; run acme login' >&2\nexit 1\n")
            acme.chmod(0o755)
            with patch.dict(os.environ, {config.ADAPTER_DIR_ENV: tmp}), \
                    patch.object(worker, "AUTH_CAP", 0.1):
                self.assertEqual(contract.unavailable("acme", provider="acme"),
                                 ("acme: no login; run acme login", False))


class RecalledTest(unittest.TestCase):
    def test_names_the_file(self):
        for reply in ("hello-1.txt", "`hello-1.txt`", "[hello-1.txt](file:///x/hello-1.txt)",
                      "\n[hello-1.txt](file:///x/hello-1.txt)\n"):
            with self.subTest(reply=reply):
                self.assertTrue(contract.recalled(reply, "hello-1.txt"))

    def test_names_another_file_or_none(self):
        for reply in ("hello-2.txt", "", "  \n", "`hello-1.txt", "hello-1xtxt",
                      "[hello-2.txt](file:///x/hello-1.txt)", "hello-1.txt.bak"):
            with self.subTest(reply=reply):
                self.assertFalse(contract.recalled(reply, "hello-1.txt"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
