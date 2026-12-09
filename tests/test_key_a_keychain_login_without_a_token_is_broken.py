"""A Claude login the Keychain holds without handing over a token is broken, not missing.

`ak contract` skips a harness whose login this host lacks (`NOT CHECKED`) and fails one whose
saved login is broken (`FAIL`).  For Claude's Keychain entry it tells the two apart by what
`auth` reports: no entry is missing (`NOT CHECKED`), while an entry that names no access token
or whose password macOS refuses is broken (`FAIL`).

Black-box: the program `AK_BIN` names, in a Home of tests/fixtures/akbin.py with no worker
token, no credentials file, and a fake `security` first on PATH so Linux and macOS answer the
same without touching any real Keychain; fails against `/bin/false`.
"""

from pathlib import Path
import shlex
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home

NONE = "FAIL  3: no harness here is installed with its login; the check needs one"

NO_ENTRY = (
    "#!/bin/sh\n"
    "echo 'security: SecKeychainSearchCopyNext: The specified item could not be found in the keychain.' >&2\n"
    "exit 44\n"
)


def keychain(*, payload=None, refused=False):
    """A fake macOS `security` holding a `Claude Code-credentials` Keychain entry."""
    if refused:
        on_password = (
            "echo 'security: SecKeychainItemCopyContent: User interaction is not allowed.' >&2\n"
            "exit 36"
        )
    else:
        on_password = (
            'if [ "$password" = -g ]; then printf \'    "acct"<blob>="me"\\n\'; '
            f"printf 'password: \"%s\"\\n' {shlex.quote(payload)} >&2; "
            f"else printf '%s\\n' {shlex.quote(payload)}; fi\nexit 0"
        )
    return (
        "#!/bin/sh\n"
        '[ "${1:-}" = find-generic-password ] || exit 1\n'
        "shift\n"
        "service=\n"
        "password=\n"
        "while [ $# -gt 0 ]; do\n"
        '  case "$1" in\n'
        "    -s) [ $# -ge 2 ] || exit 1; service=$2; shift 2 ;;\n"
        "    -w|-g) password=$1; shift ;;\n"
        "    *) shift ;;\n"
        "  esac\n"
        "done\n"
        '[ "$service" = "Claude Code-credentials" ] || exit 44\n'
        'if [ -n "$password" ]; then\n'
        f"  {on_password}\n"
        "fi\n"
        'echo \'class: "genp"\'\n'
    )


class KeychainLoginWithoutToken(unittest.TestCase):
    def contract(self, security):
        with Home() as home:
            home.fake("security", security)
            done = home.ak("contract", "claude")
            self.assertEqual(done.code, 1, done.out + done.err)
            self.assertEqual(home.calls("claude"), [], done.out + done.err)
            return done.out.splitlines()

    def test_no_keychain_entry_is_not_checked(self):
        lines = self.contract(NO_ENTRY)
        self.assertEqual(len(lines), 3, lines)
        self.assertTrue(lines[0].startswith("NOT CHECKED  3 claude: "), lines[0])
        self.assertEqual(lines[1:], [NONE, "0 passed, 1 failed, 0 skipped"])

    def test_keychain_entry_without_access_token_fails(self):
        lines = self.contract(keychain(payload='{"claudeAiOauth":{}}'))
        self.assertEqual(len(lines), 3, lines)
        self.assertTrue(lines[0].startswith("FAIL  3 claude: "), lines[0])
        self.assertEqual(lines[1:], [NONE, "0 passed, 2 failed, 0 skipped"])

    def test_keychain_entry_with_refused_password_fails(self):
        lines = self.contract(keychain(refused=True))
        self.assertEqual(len(lines), 3, lines)
        self.assertTrue(lines[0].startswith("FAIL  3 claude: "), lines[0])
        self.assertEqual(lines[1:], [NONE, "0 passed, 2 failed, 0 skipped"])


if __name__ == "__main__":
    unittest.main()
