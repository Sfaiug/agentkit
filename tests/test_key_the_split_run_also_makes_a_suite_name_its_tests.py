"""The split run also makes a suite name its tests: the check its task hands out (`ak pieces`)
passes a branch whose `tests:` line, run as three pieces at once, names what each ran (`AK_RAN`),
run whole as one piece (`AK_SHARD=1/1`) names those too, given just a test a piece named
(`AK_ONLY`) passes and names just it, and given that test beside one none did runs just the first
and names the second as not there (`AK_NOT_THERE`), whichever piece holds its tests and however
it spells them; it fails one naming nothing, run whole naming nothing or failing, ignoring
AK_ONLY, failing on a selected test or naming it failed, ending off its runner on the combined
run, naming no test as not there or the one it ran too, as it fails one whose pieces can run only
one after another or whose piece fails.

Black-box: `AK_BIN` runs the check in a project folder whose AGENTS.md declares a shell suite,
so no suite has to run two minutes for a task to hand the check out.
"""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home

# Tests a, b, c and d, all in piece HOLDER of three and in a single piece, each piece running
# once all have started, or just those AK_ONLY lists; naming each it runs and each it lacks.
NAMING = """tests="a b c d"
if [ -n "${AK_ONLY:-}" ]; then tests=$(cat "$AK_ONLY")
elif [ -n "${AK_SHARD+x}" ]; then
  k=${AK_SHARD%/*} n=${AK_SHARD#*/}
  touch "started-$k"; tries=0
  while [ "$(ls started-* | wc -l)" -lt "$n" ]; do
    tries=$((tries + 1)); [ "$tries" -lt 300 ] || { echo "piece $k ran alone" >&2; exit 1; }
    sleep 0.1
  done
  case $k/$n in HOLDER/3|1/1) ;; *) tests= ;; esac
fi
for t in $tests; do
  case $t in
    a|b|c|d) echo "$t" >>"${AK_RAN:-/dev/null}" ;;
    *) echo "$t" >>"${AK_NOT_THERE:-/dev/null}" ;;
  esac
done
"""
# Piece 2/3 and the whole line run the two tests `names` prints, or just those AK_ONLY lists of
# them, each named as written, and names the rest as not there; no piece writes a file another
# reads.
VERBATIM = """names() { printf 'parses a space \\n  keeps its indent\\n'; }
if [ -n "${AK_ONLY:-}" ]; then
  names | grep -Fxf /dev/stdin "$AK_ONLY" >"$AK_RAN" || true
  names | grep -vFxf /dev/stdin "$AK_ONLY" >"$AK_NOT_THERE" || true
else case $AK_SHARD in 2/3|1/1|"") names >"$AK_RAN" ;; esac; fi
"""


class TheSplitRunAlsoMakesASuiteNameItsTests(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)

    def check(self, suite, holder=3):
        project = Path(tempfile.mkdtemp(prefix="acme-", dir=self.home.root))
        (project / "AGENTS.md").write_text("---\ntests: sh suite.sh # AK_SHARD\n---\n")
        (project / "suite.sh").write_text(suite.replace("HOLDER", str(holder)))
        return self.home.ak("pieces", cwd=project)

    def test_a_suite_naming_its_tests_passes_whichever_piece_holds_them(self):
        for holder in (1, 2, 3):
            done = self.check(NAMING, holder)
            self.assertEqual(done.code, 0, (holder, done.err))
        done = self.check(VERBATIM)
        self.assertEqual(done.code, 0, done.err)

    def test_a_suite_that_names_no_test_it_ran_fails(self):
        unnamed = NAMING.replace('"${AK_RAN:-/dev/null}"', "/dev/null")
        self.assertNotEqual(self.check(unnamed).code, 0)

    def test_a_suite_whose_whole_run_names_nothing_or_fails_fails(self):
        self.assertNotEqual(self.check(VERBATIM.replace("2/3|1/1", "2/3")).code, 0)
        self.assertNotEqual(self.check(NAMING.replace("HOLDER/3|1/1", "HOLDER/3")).code, 0)
        failing = '[ "$AK_SHARD" != 1/1 ] || [ -n "${AK_ONLY:-}" ] || exit 1\n'
        self.assertNotEqual(self.check(NAMING + failing).code, 0)

    def test_a_suite_running_everything_whatever_ak_only_lists_fails(self):
        self.assertNotEqual(self.check(NAMING.replace('[ -n "${AK_ONLY:-}" ]', "false")).code, 0)

    def test_a_suite_that_names_no_test_it_lacks_fails(self):
        unnamed = NAMING.replace('"${AK_NOT_THERE:-/dev/null}"', "/dev/null")
        self.assertNotEqual(self.check(unnamed).code, 0)
        # Missing-only names the absent test, but the mixed run drops AK_NOT_THERE.
        mixed_unnamed = NAMING + '[ -z "${AK_ONLY:-}" ] || [ ! -s "${AK_RAN:-/dev/null}" ] || ' \
                                 'rm -f "${AK_NOT_THERE:-}"\n'
        self.assertNotEqual(self.check(mixed_unnamed).code, 0)
        both = NAMING.replace('tests=$(cat "$AK_ONLY")',
                              'tests=$(cat "$AK_ONLY"); cp "$AK_ONLY" "$AK_NOT_THERE"')
        self.assertNotEqual(self.check(both).code, 0)

    def test_pieces_holding_one_file_or_a_failing_piece_fail(self):
        shared = NAMING.replace('touch "started-$k";', 'touch "started-$k"; mkdir held || exit 1;')
        self.assertNotEqual(self.check(shared).code, 0)
        self.assertNotEqual(self.check(NAMING + '[ "$AK_SHARD" != 2/3 ] || exit 1\n').code, 0)

    def test_a_selected_test_must_pass_and_report_no_failure(self):
        # An absent test may make the runner exit non-zero and name it in AK_FAILED, as long as
        # present tests pass and a non-zero mixed run attributes the failure to the absent test.
        absent_red = NAMING.replace(
            '*) echo "$t" >>"${AK_NOT_THERE:-/dev/null}" ;;',
            '*) echo "$t" >>"${AK_NOT_THERE:-/dev/null}"; '
            'echo "$t" >>"${AK_FAILED:-/dev/null}"; code=1 ;;') + 'exit "${code:-0}"\n'
        # Pytest-like: exits 5 when nothing runs, and 0 (or 1 naming the absent test) when mixed.
        pytest_like = (NAMING + '[ -z "${AK_ONLY:-}" ] || [ -s "${AK_RAN:-/dev/null}" ] || exit 5\n')
        strict = absent_red.replace('exit "${code:-0}"',
                                    '[ -z "${AK_ONLY:-}" ] || [ -s "${AK_RAN:-/dev/null}" ] || '
                                    'exit 5\nexit "${code:-0}"')
        for good in (absent_red, pytest_like, strict):
            with self.subTest(good=good):
                done = self.check(good)
                self.assertEqual(done.code, 0, done.err)
        mixed = '[ ! -s "${AK_RAN:-/dev/null}" ] || [ ! -s "${AK_NOT_THERE:-/dev/null}" ]'
        for bad in (
                # Fails under AK_ONLY without naming AK_FAILED (e.g. broken import setup).
                NAMING + '[ -z "${AK_ONLY:-}" ] || exit 1\n',
                # Single present test and single missing test each exit 0, but batch exits 1.
                NAMING + '[ -z "${AK_ONLY:-}" ] || [ "$(wc -l <"$AK_ONLY")" -lt 2 ] || exit 1\n',
                # Missing-only exits 1 naming AK_FAILED; mixed exits 1 with no AK_FAILED.
                NAMING + '[ ! -s "${AK_NOT_THERE:-/dev/null}" ] || '
                         '{ [ -s "${AK_RAN:-/dev/null}" ] || cp "$AK_NOT_THERE" "$AK_FAILED"; '
                         'exit 1; }\n',
                # Missing test exits 1, single test exits 0, multi-test present batch exits 1.
                absent_red.replace(
                    'exit "${code:-0}"',
                    '[ -z "${AK_ONLY:-}" ] || [ "$(wc -l <"$AK_ONLY")" -lt 2 ] || '
                    '[ -s "${AK_NOT_THERE:-/dev/null}" ] || code=1\nexit "${code:-0}"'),
                # Missing test exits 5, combined run exits 1 (unreported failure of present test).
                pytest_like + f'{mixed} || exit 1\n',
                # Names the selected test in AK_FAILED: on single, missing-only, and mixed runs.
                NAMING + '[ -z "${AK_ONLY:-}" ] || echo a >>"${AK_FAILED:-/dev/null}"\n',
                NAMING + '[ ! -s "${AK_NOT_THERE:-/dev/null}" ] || '
                         'echo a >>"${AK_FAILED:-/dev/null}"\n',
                NAMING + f'{mixed} || echo a >>"${{AK_FAILED:-/dev/null}}"\n',
                # Shell/signal ending on the missing-only and mixed runs (even with AK_FAILED).
                NAMING + '[ ! -s "${AK_NOT_THERE:-/dev/null}" ] || exit 127\n',
                NAMING + f'{mixed} || {{ cp "$AK_NOT_THERE" "$AK_FAILED"; exit 127; }}\n'):
            with self.subTest(bad=bad):
                self.assertNotEqual(self.check(bad).code, 0)

    def test_a_selected_run_reporting_a_flake_or_unreadable_report_fails(self):
        # Positive control: clean selected runs pass.
        self.assertEqual(self.check(NAMING).code, 0)
        one = '[ -n "${AK_ONLY:-}" ] && [ "$(wc -l <"$AK_ONLY")" -eq 1 ] && [ -s "${AK_RAN:-/dev/null}" ]'
        two = '[ -n "${AK_ONLY:-}" ] && [ "$(wc -l <"$AK_ONLY")" -eq 2 ] && [ ! -s "${AK_NOT_THERE:-/dev/null}" ]'
        missing = '[ -n "${AK_ONLY:-}" ] && [ ! -s "${AK_RAN:-/dev/null}" ] && [ -s "${AK_NOT_THERE:-/dev/null}" ]'
        both = '[ -n "${AK_ONLY:-}" ] && [ -s "${AK_RAN:-/dev/null}" ] && [ -s "${AK_NOT_THERE:-/dev/null}" ]'
        for trial, cond, action, tokens in (
                ("one", one, 'echo a >>"$AK_FLAKY"', ("one", "AK_FLAKY", "a")),
                ("two", two, 'echo b >>"$AK_FLAKY"', ("two", "AK_FLAKY", "b")),
                ("missing", missing, 'cat "$AK_NOT_THERE" >>"$AK_FLAKY"',
                 ("missing", "AK_FLAKY", "-not-there")),
                ("both-present", both, 'echo a >>"$AK_FLAKY"', ("both", "AK_FLAKY", "a")),
                ("both-absent", both, 'cat "$AK_NOT_THERE" >>"$AK_FLAKY"',
                 ("both", "AK_FLAKY", "-not-there")),
                ("one-link", one, 'ln -s /dev/null "$AK_FLAKY"', ("one", "AK_FLAKY")),
                ("both-dir", both, 'mkdir "$AK_FAILED"', ("both", "AK_FAILED"))):
            with self.subTest(trial=trial):
                done = self.check(NAMING + f'if {cond}; then {action}; fi\n')
                self.assertNotEqual(done.code, 0, trial)
                for token in tokens:
                    self.assertIn(token, done.err, (trial, done.err))


if __name__ == "__main__":
    unittest.main()
