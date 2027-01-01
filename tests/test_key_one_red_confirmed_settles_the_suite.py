"""One helper red failing twice alone settles the suite; later reds keep their helper output.

Black-box: AK_BIN checks a Line whose four helper pieces name different failed tests. Named
reruns and the tip probe leave their test names in Git storage, and history records their outcomes.
A piece whose named test passed alone starts no whole go once another piece's red is confirmed.
"""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akline import Line, RUNNER
from test_key_history_db import read
from test_key_landing_and_health_leave_rows import started

SSH = f"""#!{sys.executable}
import shlex, sys
words = shlex.split(sys.argv[-1])
verb = words.index('mac.sh') + 1
if words[verb] == 'probe':
    print('cpus 4\\nload 0\\nroom_mb 65536')
elif words[verb] == 'prepare':
    sys.stdin.buffer.read()
elif words[verb] == 'run':
    print('HELPER RED ' + words[verb + 7])
    sys.exit(1)
elif words[verb] == 'failed' and words[-1] == 'failed':
    k = int(words[-2].rsplit('-', 2)[-2])
    print(chr(96 + k) + '.sh')
"""
NAMES = ['a.sh', 'b.sh', 'c.sh', 'd.sh']
RUNNER = ('if [ -n "${AK_ONLY:-}" ]; then\n'
          '  cat "$AK_ONLY" >>"$(git rev-parse --git-common-dir)/alone.log"\n'
          'fi\n' + RUNNER)


class OneRedConfirmedSettlesTheSuite(unittest.TestCase):
    def land(self, reds, whole_red=False, alone="", price=None):
        """`alone` is what a.sh runs too where it runs alone, `price` b.sh's seconds on record."""
        tests = {f't/{name}': ('test ! -f api.txt\n' if name in reds else 'true\n')
                 for name in NAMES}
        if whole_red:
            tests['t/a.sh'] = ('if [ -n "${AK_ONLY:-}" ]; then\n' + alone + ':\n'
                               'else test ! -f api.txt; fi\n')
        line = Line({**tests, 'suite.sh': RUNNER, 'b.sh': '',
                     'tools/helper/Containerfile': 'FROM acme/base\n'})
        self.addCleanup(line.close)
        akconfig.write(line.home, ['opus', 'astra'], settings={'suite_helper': 'acme-mac'})
        line.home.fake('ssh', SSH)
        started(line.home, 'fix-1')
        if price is not None:
            line.rig.git('config', 'ak.repository', '0123456789ab')
            line.home.write('.agentkit/state/test-times-0123456789ab.json', {'b.sh': price})
        line.member({'api.txt': 'x\n'})
        done = line.land()
        self.assertEqual(done.code, 0, done.out + done.err)
        return line, (line.rig.path / '.git/alone.log').read_text().splitlines()

    def pieces(self, line):
        return [run[1] for run in line.runs() if run[0] == 'piece']

    def parts(self, line):
        """How many confirmed tests the whole check kept to narrow by."""
        row, = read(line.home, "SELECT verification_alert FROM landing_decisions "
                               "WHERE decision='check'")
        return len(json.loads(row['verification_alert'])['labels'])

    def outcomes(self, line):
        rows = read(line.home, "SELECT test, flaky FROM test_reds WHERE kind='landing'")
        return sorted((row['test'], row['flaky']) for row in rows)

    def test_one_repeat_failure_leaves_every_other_helper_red_untouched(self):
        line, alone = self.land(NAMES)
        self.assertEqual(alone, ['a.sh'] * 3)  # stack confirmation, twice, then tip probe
        red = line.verdict(1)['fix']
        self.assertEqual((red['piece'], red['tests']), ('1/4', ['a.sh']))
        self.assertEqual(self.outcomes(line), [('a.sh', 0)])
        text = Path(red['log']).read_text()
        for k in (2, 3, 4):
            self.assertIn(f'--- AK_SHARD={k}/4 ---\n[exit 1]\nHELPER RED {k}/4', text)

    def test_flakes_advance_until_a_repeat_failure_and_blame_that_confirmed_piece(self):
        line, alone = self.land(NAMES[1:], whole_red=True)
        self.assertEqual(alone, ['a.sh', 'b.sh', 'b.sh', 'b.sh'])
        red = line.verdict(1)['fix']
        self.assertEqual((red['piece'], red['tests']), ('2/4', ['b.sh']))
        self.assertEqual(self.outcomes(line), [('a.sh', 1), ('b.sh', 0)])
        self.assertEqual((self.pieces(line), self.parts(line)), ([], 1))
        self.assertIn('FAIL b.sh', red['line'])
        text = Path(red['log']).read_text()
        self.assertIn('--- AK_SHARD=1/4 ---\n[exit 1]\nits failed tests passed run alone; its whole '
                      'replay was omitted: AK_SHARD=2/4 already fails the check, b.sh having failed '
                      'again alone\nwhat it printed: the failed output its flaky record below names\n',
                      text)
        record = text.partition('(AK_SHARD=1/4) failed on the suite helper')[2]
        self.assertIn('\nHELPER RED 1/4', record)
        kept = record.partition('failed output: ')[2].splitlines()[0]
        self.assertEqual(Path(kept).read_text(), 'HELPER RED 1/4\n')
        rows = read(line.home, "SELECT exit, narrow FROM checks WHERE kind='landing' "
                               "AND command LIKE 'AK_SHARD=1/4 %' ORDER BY rowid")
        self.assertEqual([(row['exit'], row['narrow']) for row in rows], [(1, 0), (0, 1)])

    def test_the_verdict_quotes_the_confirmed_piece_where_no_line_starts_with_fail(self):
        with patch.dict(globals(), RUNNER=RUNNER.replace('FAIL $t', 'test $t ... broken'),
                        SSH=SSH.replace("    sys.exit(1)\n",
                                        "    sys.exit(words[verb + 7] in ('1/4', '2/4'))\n")
                        .replace("    print(chr(96 + k)", "    k > 2 or print(chr(96 + k)")):
            line, _ = self.land(NAMES[1:2], whole_red=True)
        self.assertEqual(self.pieces(line), [])
        self.assertTrue(line.verdict(1)['fix']['line'].endswith('test b.sh ... broken'))

    def test_a_test_a_runner_saw_fail_then_pass_keeps_the_whole_go(self):
        for name in ('a.sh', 'b.sh'):
            with self.subTest(name):
                line, _ = self.land(NAMES[1:], whole_red=True, alone=f'echo {name} >>"$AK_FLAKY"\n')
                self.assertEqual(self.pieces(line), ['1/4'])
        flaked = SSH + "elif words[verb] == 'failed' and words[-1] == 'flaky':\n    print('b.sh')\n"
        with self.subTest('on the helper'), patch.dict(globals(), SSH=flaked):
            line, _ = self.land(NAMES[1:], whole_red=True)
            self.assertEqual(self.pieces(line), ['1/4'])

    def test_a_red_dearer_than_the_check_so_far_keeps_the_whole_go(self):
        line, _ = self.land(NAMES[1:], whole_red=True, price=99999)
        self.assertEqual((self.pieces(line), self.parts(line)), (['1/4'], 0))

    def test_a_price_published_after_the_decision_loses_no_part(self):
        # The check's own printed times join the record as it ends, as another check's may.
        line, _ = self.land(NAMES[1:], whole_red=True, alone='echo "PASS  b.sh (99999s)"\n')
        self.assertEqual((self.pieces(line), self.parts(line)), ([], 1))

    def test_a_named_go_that_reports_another_test_keeps_the_whole_go(self):
        line, _ = self.land(NAMES[1:], whole_red=True, alone='echo z.sh >>"$AK_RAN"\n')
        self.assertEqual(self.pieces(line), ['1/4'])

    def test_all_named_flakes_still_run_their_whole_pieces_and_can_land(self):
        line, alone = self.land([])
        self.assertEqual(alone, NAMES)
        self.assertIn('land', line.verdict(1))
        self.assertEqual(sorted(line.runs()), [('alone', '')] * 4
                         + [('piece', f'{k}/4', '') for k in (1, 2, 3, 4)])
        self.assertEqual(self.outcomes(line), [(name, 1) for name in NAMES])


if __name__ == '__main__':
    unittest.main()
