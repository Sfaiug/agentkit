"""A red piece's named tests run alone on the target's tip by a runner that did not end them,
the shell or a signal ending it (`gate.ran_to_end`), repeat nothing, whatever it named: no
repair starts at once, the piece runs there, and the line waits on the retry ladder, as for a
runner dead by a signal.

Offline: test_landing_red_on_the_tip_pauses's line, its fixtures borrowed through its class.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_landing_red_on_the_tip_pauses as tip


class ANamedTipAttemptItsRunnerDidNotEndRepeatsNothing(unittest.TestCase):
    # that test's line, through its class: its tests are not this file's
    (setUp, prepare, member, assert_parked, commit, advance, check, wait, declare, clock, red,
     probes, ladder) = (vars(tip.RedOnTheTip)[name] for name in (
        "setUp", "prepare", "member", "assert_parked", "commit", "advance", "check", "wait",
        "declare", "clock", "red", "probes", "ladder"))

    def test_the_failed_tests_ended_as_sigterm_ends_them_on_the_tip_wait_on_the_ladder(self):
        # run alone on the tip (no work.txt), each is named as run and as failed before its shell
        # exits as SIGTERM's does
        self.ladder(tip.NAMING.replace(
            "exit $code", '[ -z "$AK_ONLY" ] || [ -f work.txt ] || exit 143; exit $code'))


if __name__ == "__main__":
    unittest.main()
