"""A proposed suite split runs the same named tests as the whole suite, once each: the split
run's check (`ak pieces`) passes a branch whose `tests:` line, run as pieces 1/3, 2/3 and 3/3,
names in `AK_RAN` just the tests the line names with `AK_SHARD` unset and as one piece
(`AK_SHARD=1/1`), each once per whole run and once among the pieces. Order and grouping can
vary and a piece may be empty. A name is a line as written, ending in LF or CRLF. Given AK_ONLY,
the runner may name an absent test more than once. The check names missing or repeated tests
even when totals agree, and rejects either whole run failing or reporting no tests or a link.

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
elif [ -z "${AK_SHARD+x}" ]; then cat 1-1 >"$AK_RAN"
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

    def test_both_whole_runs_must_pass_and_name_the_same_tests_once(self):
        for action, reason in (
                ('echo expired >>"$AK_RAN"', "'expired' 0/1"),
                ('echo login >>"$AK_RAN"', "'login' 1/2"),
                ('echo login >"$AK_RAN"', "'billing' 1/0"),
                ('rm "$AK_RAN"', "AK_RAN"),
                ('rm "$AK_RAN"; ln -s "$PWD/1-1" "$AK_RAN"', "AK_RAN"),
                ("exit 7", "exit 7")):
            with self.subTest(action=action):
                rule = f'if [ -z "${{AK_SHARD+x}}" ]; then {action}; fi\n'
                done = self.check(SPLIT, suite=SUITE + rule)
                self.assertNotEqual(done.code, 0)
                self.assertIn("AK_SHARD unset", done.err)
                self.assertIn(reason, done.err)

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

    def test_a_piece_or_whole_reporting_failure_absence_or_flake_fails(self):
        # Positive control: every invocation gets distinct paths for all four report variables,
        # an empty share may omit AK_RAN, and empty regular optional reports stay clean.
        record = (
            'for v in "${AK_RAN:-}" "${AK_FAILED:-}" "${AK_NOT_THERE:-}" "${AK_FLAKY:-}"; do\n'
            '  [ -n "$v" ] || exit 9\n'
            'done\n'
            'printf "%s\\n" "$AK_RAN" "$AK_FAILED" "$AK_NOT_THERE" "$AK_FLAKY" '
            '>"paths-$(basename "$AK_RAN").log"\n'
            ': >>"$AK_FAILED"; : >>"$AK_FLAKY"\n'
            'if [ -z "${AK_ONLY:-}" ]; then : >>"$AK_NOT_THERE"; fi\n'
        )
        project = Path(tempfile.mkdtemp(prefix="acme-", dir=self.home.root))
        (project / "AGENTS.md").write_text("---\ntests: sh suite.sh # AK_SHARD\n---\n")
        (project / "suite.sh").write_text(
            SUITE.replace('else cat "$(echo "$AK_SHARD" | tr / -)" >"$AK_RAN"; fi',
                          'else f=$(echo "$AK_SHARD" | tr / -); [ ! -s "$f" ] || cat "$f" >"$AK_RAN"; fi')
            + record)
        for name, tests in zip(("1-3", "2-3", "3-3", "1-1"),
                               ("login logout", "", "signup billing", WHOLE)):
            (project / name).write_text("".join(f"{t}\n" for t in tests.split(" ") if t))
        done = self.home.ak("pieces", cwd=project)
        self.assertEqual(done.code, 0, done.err)
        paths = [line for log in project.glob("paths-*.log") for line in log.read_text().splitlines()]
        self.assertEqual(len(paths), 9 * 4)
        self.assertEqual(len(set(paths)), 9 * 4)

        empty_mid = ("login logout", "", "signup billing")
        for trial, shares in (("", SPLIT), ("1/1", SPLIT), ("1/3", SPLIT),
                              ("2/3", empty_mid), ("3/3", SPLIT)):
            for key in ("AK_FAILED", "AK_NOT_THERE", "AK_FLAKY"):
                with self.subTest(trial=trial, key=key):
                    rule = (f'if [ -z "${{AK_ONLY:-}}" ] && [ "$AK_SHARD" = "{trial}" ]; then '
                            f'printf "login\\r\\n" >>"${key}"; fi\n')
                    done = self.check(shares, suite=SUITE + rule)
                    self.assertNotEqual(done.code, 0, (trial, key))
                    for token in (trial or "AK_SHARD unset", key, "login"):
                        self.assertIn(token, done.err, (trial, key, done.err))

    def test_an_unreadable_or_non_regular_report_fails(self):
        empty_mid = ("login logout", "", "signup billing")
        cases = (
            ("1/3", "AK_FAILED", 'ln -s /dev/null "$AK_FAILED"', SPLIT),
            ("1/3", "AK_FLAKY", 'ln -s "$PWD/no-such-file" "$AK_FLAKY"', SPLIT),
            ("2/3", "AK_RAN", 'rm -f "$AK_RAN"; mkdir "$AK_RAN"', empty_mid),
            ("1/1", "AK_NOT_THERE", 'mkfifo "$AK_NOT_THERE"', SPLIT),
            ("1/1", "AK_FLAKY", ': >"$AK_FLAKY"; chmod 000 "$AK_FLAKY"', SPLIT),
        )
        for trial, key, spoil, shares in cases:
            with self.subTest(trial=trial, key=key):
                rule = f'if [ -z "${{AK_ONLY:-}}" ] && [ "$AK_SHARD" = "{trial}" ]; then {spoil}; fi\n'
                done = self.check(shares, suite=SUITE + rule)
                self.assertNotEqual(done.code, 0, (trial, key))
                for token in (trial, key):
                    self.assertIn(token, done.err, (trial, key, done.err))


if __name__ == "__main__":
    unittest.main()
