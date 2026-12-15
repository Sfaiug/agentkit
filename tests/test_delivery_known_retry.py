"""A target's named red, its repair under way, is excused only by a retry its runner ended: a
retry a signal cut off confirms nothing, so the bare tip answers again, wherever the stack
stands.  Cut off there too, nobody is blamed, the repair stands, nothing is kept and the next
pass checks again; run normally there, the cut is the change's, for its fixer.  A new test of
the member's that the tip names as not there stays the member's own red beside such a cut.
Offline: RedOnTheTip's fixture, a shell suite in two pieces whose named retries of test_tax.sh
are cut off while the host or the change breaks them.
"""

from contextlib import contextmanager
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_landing_red_on_the_tip_pauses as tip
from agentkit import gate, land

TAX, NEW = "test_tax.sh", "test_new.sh"
CUT = {"cut.txt": "the change breaks its runner\n"}
ABSENT = 'echo "$t" >> "${AK_NOT_THERE:-/dev/null}"; continue'     # names a test not there
# Piece 2/2 runs test_tax.sh, 1/2 every other test_*.sh, or those AK_ONLY lists, naming each it
# runs and each that fails, a test not there as MISSING says; a named retry of test_tax.sh is
# cut off (143) after naming it failed, where the host (../flake) or the change breaks it.
SUITE = ('if [ -n "$AK_ONLY" ]; then tests=$(cat "$AK_ONLY"); else case "$AK_SHARD" in '
         '2/*) tests=test_tax.sh;; *) tests=$(ls test_*.sh | grep -v test_tax.sh);; esac; fi; '
         'code=0; for t in $tests; do [ -f "$t" ] || { MISSING; }; '
         'echo "$t" >> "${AK_RAN:-/dev/null}"; '
         'bash "$t" || { echo "$t" >> "${AK_FAILED:-/dev/null}"; code=1; }; done; '
         'case "$AK_ONLY:$tests" in ?*:test_tax.sh) '
         'if [ -f ../flake ] || [ -f cut.txt ]; then exit 143; fi;; esac; exit $code')


class KnownRetry(unittest.TestCase):
    prepare = tip.RedOnTheTip.prepare
    member = tip.RedOnTheTip.member
    commit = tip.RedOnTheTip.commit
    advance = tip.RedOnTheTip.advance
    check = tip.RedOnTheTip.check
    wait = tip.RedOnTheTip.wait
    declare = tip.RedOnTheTip.declare
    flag = tip.RedOnTheTip.flag
    red = tip.RedOnTheTip.red

    def setUp(self):
        tip.RedOnTheTip.setUp(self)
        self.stack.enter_context(patch.object(gate, "derived_heavy_limit", return_value=2))

    def established(self, missing="continue"):
        """`first` in line, the target failing test_tax.sh: the runner working, its check and the
        tip repeat it by name, its repair starts and nobody is blamed; the target's red entry."""
        self.declare(SUITE.replace("MISSING", missing))
        first = self.member()
        self.advance(**{TAX: "exit 1\n"})
        land.check_line(self.turn)
        red = self.red()
        self.assertEqual((red["tests"], red["run"]), ([TAX], self.prepared[0][0].name))
        self.assertNotIn("fix", self.wait(first))
        return first, red

    @contextmanager
    def fresh(self, **case):
        """A subtest of `case`, the fixture set up afresh after it, failing or not."""
        with self.subTest(**case):
            try:
                yield
            finally:
                self.doCleanups()
                self.setUp()

    def unblamed(self, red, *members):
        """Nobody is blamed and the repair stands, the only one."""
        self.assertEqual(self.red(), red)
        for member in members:
            self.assertFalse({"fix", "land"} & self.wait(member).keys())
        self.assertEqual(len(self.prepared), 1)

    def cut_everywhere(self, red, *members):
        """The pass ends on the tip, cut off as `members` were: nobody blamed and nothing kept;
        once the host recovers, each lands over the red."""
        self.assertEqual([kw["checked"][2] for _, _, kw in self.checks[-2:]], ["landing", "tip"])
        self.unblamed(red, *members)
        self.assertEqual(land._trees(self.turn, "red_stacks")[1], {})
        self.flag().unlink()
        land.check_line(self.turn)
        self.assertEqual([self.wait(member)["over"] for member in members], [[TAX]] * len(members))

    def behind_a_prefix(self, shared=False, **files):
        """`later`, adding `files`, checked behind `first`, which landed over the red, while the
        host cuts off every named retry of test_tax.sh where `shared`."""
        first, red = self.established()
        land.check_line(self.turn)
        self.assertEqual(self.wait(first)["over"], [TAX])
        later = self.member("later", 2, **files)
        if shared:
            self.flag()
        land.check_line(self.turn)
        return first, later, red

    def test_behind_a_prefix_a_normal_repeat_is_excused(self):
        _, later, _ = self.behind_a_prefix()
        self.assertEqual(self.wait(later)["over"], [TAX])

    def test_behind_a_prefix_a_cut_in_the_change_alone_goes_to_its_fixer(self):
        first, later, red = self.behind_a_prefix(**CUT)
        self.assertEqual((self.wait(later)["fix"]["piece"], list(self.wait(later)["after"])),
                         ("2/2", [first.name]))
        self.assertNotIn("interrupted", self.wait(later)["fix"])
        self.assertEqual(self.red(), red)

    def test_behind_a_prefix_a_shared_cut_blames_nobody_until_it_recovers(self):
        _, later, red = self.behind_a_prefix(shared=True)
        self.cut_everywhere(red, later)

    def later_in_the_pass(self, breaks=False, **files):
        """`own`, its change cutting off its retries, first in line, answered by the tip and sent to
        its fixer; then, in the same pass, `first` and `later`, adding `files`, the host cutting
        off every named retry of test_tax.sh from then on where it `breaks`."""
        first, red = self.established()
        own = self.member("own", 0.5, **CUT)
        later = self.member("later", 2, **files)
        probe_tip = land._probe_tip

        def answered(*args, **kw):
            try:
                return probe_tip(*args, **kw)
            finally:
                if breaks:
                    self.flag()

        with patch.object(land, "_probe_tip", side_effect=answered):
            land.check_line(self.turn)
        self.assertEqual(self.wait(own)["fix"]["piece"], "2/2")
        return first, later, red

    def test_later_in_the_pass_a_normal_repeat_is_excused(self):
        first, later, _ = self.later_in_the_pass()
        self.assertEqual([self.wait(member)["over"] for member in (first, later)], [[TAX]] * 2)

    def test_later_in_the_pass_a_cut_in_the_change_alone_goes_to_its_fixer(self):
        first, later, red = self.later_in_the_pass(**CUT)
        self.assertEqual(self.wait(first)["over"], [TAX])
        self.assertEqual(list(self.wait(later)["after"]), [first.name])
        self.assertEqual(self.red(), red)

    def test_later_in_the_pass_a_shared_cut_blames_nobody_until_it_recovers(self):
        # later's own new test fails while the host is broken: no test of it is narrowed to
        first, later, red = self.later_in_the_pass(breaks=True, **{NEW: "test ! -f ../flake\n"})
        self.cut_everywhere(red, first, later)

    def new_test(self, missing, prefix=False, late=False):
        """`own`, failing its new test_new.sh in piece 1/2, first in line, or behind `first`
        landed over the red where `prefix`, while the host cuts off every named retry of
        test_tax.sh in 2/2, from the pass's start or, `late`, from the tip's first run of
        test_new.sh; run alone on the tip, test_new.sh is not there and its runner does as
        `missing` says."""
        first, red = self.established(missing)
        if prefix:
            land.check_line(self.turn)
        own = self.member("own", 2 if prefix else 0.5, **{NEW: "exit 1\n"})
        if not late:
            self.flag()
        check = land._check

        def asked(*args, **kw):
            if kw.get("kind") == "tip" and kw.get("only") == [NEW]:
                self.flag()
            return check(*args, **kw)

        with patch.object(land, "_check", side_effect=asked):
            land.check_line(self.turn)
        self.assertEqual(self.red(), red)
        self.assertEqual(self.wait(first).keys() & {"fix", "land"}, {"land"} if prefix else set())
        return own, red

    def test_a_new_test_the_tip_names_as_not_there_stays_the_members_own(self):
        for prefix in (False, True):
            with self.fresh(prefix=prefix):
                own, _ = self.new_test(ABSENT, prefix)
                fix = self.wait(own)["fix"]
                self.assertEqual((fix["piece"], fix["tests"], fix["excused"]), ("1/2", [NEW], [TAX]))
                self.assertNotIn("interrupted", fix)

    def test_a_new_test_the_tip_skips_unreported_or_cut_off_blames_nobody(self):
        for missing, prefix in (("continue", False), ("exit 143", False), ("continue", True),
                                ("exit 143", True)):
            with self.fresh(missing=missing, prefix=prefix):
                own, red = self.new_test(missing, prefix)
                self.unblamed(red, own)

    def test_a_tip_cut_off_after_an_ordinary_check_blames_nobody_and_keeps_nothing(self):
        for missing, prefix in (("continue", False), ("exit 143", False), ("continue", True),
                                ("exit 143", True)):
            with self.fresh(missing=missing, prefix=prefix):
                own, red = self.new_test(missing, prefix, late=True)
                self.unblamed(red, own)
                self.assertEqual(land._trees(self.turn, "red_stacks")[1], {})

    def test_any_piece_its_runner_did_not_end_confirming_nothing_is_a_cut(self):
        def red(codes, confirmed=None, over=(TAX,)):
            return land.red_part([SUITE], [1], {SUITE: codes}, {SUITE: confirmed or {}}, SUITE,
                                 False, [], over)
        cut = {"command": SUITE, "excused": [TAX], "interrupted": True}
        # stopped at the gate's limit (None), a confirmed new test beside it first, no part kept
        self.assertEqual(red({"1/2": 0, "2/2": None}), {**cut, "piece": ""})
        self.assertEqual(red({"1/2": 1, "2/2": None}, {"1/2": [NEW]}),
                         {**cut, "piece": "1/2", "tests": [NEW]})
        # with no named red of the target's, the ordinary ladder: the suite whole decides
        self.assertEqual(red({"1/2": 1, "2/2": None}, {"1/2": [NEW]}, ()),
                         {"command": SUITE, "piece": ""})
        self.assertEqual(red({"1/2": 0, "2/2": gate.OUT_OF_MEMORY}),
                         {"command": SUITE, "piece": "2/2", "short": True, "interrupted": True})
        # a repeat by name, a hang that named it included, is the target's own red
        for code in (1, None):
            self.assertEqual(red({"1/2": 0, "2/2": code}, {"2/2": [TAX]}), {"over": [TAX]})


if __name__ == "__main__":
    unittest.main(verbosity=2)
