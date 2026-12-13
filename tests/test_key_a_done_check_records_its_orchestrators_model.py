"""A done check keeps its orchestrator's harness and model id through to seat_usage."""

import json
import sys
import unittest
from pathlib import Path

from fixtures import akconfig
from fixtures.akbin import AK
import test_key_a_done_checks_result_is_kept as kept

CHECKS = """
import json, time
from agentkit import config, week_meters
_, _, checks = week_meters.seat_usage(config.load(), 0, time.time(), {})
print(json.dumps(checks))
"""


class ADoneCheckRecordsItsOrchestratorsModel(unittest.TestCase):
    setUp = kept.ADoneChecksResultIsKept.setUp
    check = kept.ADoneChecksResultIsKept.check
    rows = kept.ADoneChecksResultIsKept.rows

    def test_the_check_keeps_the_release_even_after_the_name_moves_on(self):
        # The checker's unrelated field is too large for JSON to write in decimal.
        akconfig.write(self.home, {"opus": {"model": "acme-lead-1"}, "astra": {"extra": 10 ** 5000}})
        done, _, _ = self.check(kept.ASKED[0])
        self.assertEqual(done.code, 1, done.out + done.err)
        row, = self.rows()
        self.assertEqual((row["orchestrator_harness"], row["orchestrator_model"]),
                         ("claude", "acme-lead-1"))

        akconfig.write(self.home, {"opus": {"model": "acme-lead-2"}, "astra": {}})
        read = self.home.run(sys.executable, "-c", CHECKS, cwd=Path(AK).resolve().parents[1])
        self.assertEqual(read.code, 0, read.err)
        self.assertEqual(json.loads(read.out), [["opus", "low", "claude", "acme-lead-1", 1]])


if __name__ == "__main__":
    unittest.main()
