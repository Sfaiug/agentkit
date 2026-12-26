"""A proposed suite split runs the same named tests as the whole suite, once each: the split
run's check (`ak pieces`) passes a branch whose `tests:` line, run as pieces 1/3, 2/3 and 3/3,
names in `AK_RAN` just the tests the line run whole as one piece (`AK_SHARD=1/1`) names, each
once there and among the pieces, in any order and grouping, a share holding none, a name a line
as written whatever it holds short of a newline, ending in LF or CRLF, given AK_ONLY an absent
test named once or more.  It fails pieces omitting a test, a test named
twice, in two pieces where the totals agree, in one or by the whole run, naming the tests that
differ; and it fails a whole run that fails, names nothing or names its tests through a link.

Black-box: `AK_BIN` runs the check in invented project folders whose AGENTS.md declares a shell
suite, each share naming the tests its own file lists.
"""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home

# Share k/N names the tests file `k-N` lists; given AK_ONLY, the line runs those the three
# pieces' files hold and names the rest as not there.
SUITE = """if [ -n "${AK_ONLY:-}" ]; then
  cat 1-3 2-3 3-3 | grep -Fxf /dev/stdin "$AK_ONLY" >"$AK_RAN" || true
  cat 1-3 2-3 3-3 | grep -vFxf /dev/stdin "$AK_ONLY" >"$AK_NOT_THERE" || true
else cat "$(echo "$AK_SHARD" | tr / -)" >"$AK_RAN"; fi
"""
WHOLE = "login logout signup billing"
SPLIT = ("login", "logout", "signup billing")
# The same suite ending each name it reports in CRLF, and naming each absent test twice, by
# POSIX awk and sed alone: an in-place edit reads differently on macOS and would leave LF.
CRLF = """crlf() { awk '{ printf "%s\\r\\n", $0 }'; }\n""" + SUITE.replace(
    '>"$AK_RAN"', '| crlf >"$AK_RAN"').replace('>"$AK_NOT_THERE"',
                                              '| sed p | crlf >"$AK_NOT_THERE"')


class ASuiteSplitRunsTheWholeSuitesTestsOnceEach(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)

    def check(self, shares, whole=WHOLE, suite=SUITE):
        project = Path(tempfile.mkdtemp(prefix="acme-", dir=self.home.root))
        (project / "AGENTS.md").write_text("---\ntests: sh suite.sh # AK_SHARD\n---\n")
        (project / "suite.sh").write_text(suite)
        for name, tests in zip(("1-3", "2-3", "3-3", "1-1"), (*shares, whole)):
            (project / name).write_text("".join(f"{test}\n" for test in tests.split(" ")
                                                if test))
        return self.home.ak("pieces", cwd=project)

    def test_pieces_naming_the_whole_runs_tests_in_any_grouping_pass(self):
        for shares in (SPLIT, ("billing login", "signup", "logout"),
                       ("logout login", "", "billing signup")):
            done = self.check(shares)
            self.assertEqual(done.code, 0, (shares, done.err))

    def test_reports_ending_lines_in_crlf_or_naming_an_absent_test_twice_pass(self):
        done = self.check(SPLIT, suite=CRLF)
        self.assertEqual(done.code, 0, done.err)

    def test_pieces_omitting_a_test_fail_naming_it(self):
        done = self.check(("login", "logout", "signup"))
        self.assertNotEqual(done.code, 0)
        self.assertIn("billing", done.err)

    def test_a_test_named_twice_by_the_pieces_or_the_whole_run_fails(self):
        for shares, whole in ((("login logout", "logout", "signup"), WHOLE),
                              (("login logout logout", "", "signup"), "login logout signup"),
                              (("login logout", "logout", "signup billing"), "logout " + WHOLE),
                              (SPLIT, "logout " + WHOLE)):
            done = self.check(shares, whole)
            self.assertNotEqual(done.code, 0, shares)
            self.assertIn("logout", done.err, shares)

    def test_a_name_is_a_line_as_written_whatever_it_holds_short_of_a_newline(self):
        for address in ("address[city\u2028state]", "address[city\rstate]"):
            done = self.check(("smoke", "", address), f"{address} smoke")
            self.assertEqual(done.code, 0, (address, done.err))
            done = self.check(("smoke", "address[city", "state]"), f"smoke {address}")
            self.assertNotEqual(done.code, 0, address)

    def test_a_whole_run_failing_naming_nothing_or_naming_through_a_link_fails(self):
        whole = '[ "$AK_SHARD" != 1/1 ] || [ -n "${AK_ONLY:-}" ] || '
        for suite, named in ((SUITE + whole + "exit 1\n", WHOLE), (SUITE, ""),
                             (SUITE + whole + '{ rm "$AK_RAN"; ln -s "$PWD/1-1" "$AK_RAN"; }\n',
                              WHOLE)):
            self.assertNotEqual(self.check(SPLIT, named, suite).code, 0, (suite, named))


if __name__ == "__main__":
    unittest.main()
