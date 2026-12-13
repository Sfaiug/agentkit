"""A whole number in one model's entry longer than Python writes in decimal
(sys.get_int_max_str_digits), which a run's receipt cannot hold (config.run_marks), keeps no
reader of efforts alone (config.run_efforts) from the others: a seat's opus turn is still
collected at its low effort (seat_tokens), and c still shows the seat's team (matrix.team_now).

The child holds Python's default limit, as ak does, in a throwaway Home.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import Home

REPO = Path(__file__).resolve().parents[1]
CHILD = r"""
import json
from agentkit import config, matrix, seat_tokens, week_meters
from agentkit.harness import claude
seat = {"orchestrator": "opus", "cwd": "/acme", "conversation": "acme",
        "efforts": {"opus": {"effort": "low"}}}
(config.STATE / "session-acme.json").write_text(json.dumps(seat))
log = claude.transcript_path(seat, "acme")
log.parent.mkdir(parents=True)
log.write_text(json.dumps({"type": "system", "subtype": "turn_duration", "uuid": "turn-1",
                           "timestamp": "2026-11-05T09:00:00Z", "durationMs": 1000}) + "\n")
cfg = config.load()
print(json.dumps({"missing": seat_tokens.read(0, 2_000_000_000)[1],
                  "turns": week_meters.seat_usage(cfg, 0, 2_000_000_000, {})[1],
                  "team": [list(team) for team in matrix.team_now(
                      cfg, {**seat, "workers": ["opus"]})["orchestrator"]]}))
"""


class SeatEffortsPastALongNumber(unittest.TestCase):
    def test_a_long_number_in_another_entry_leaves_a_seat_s_efforts_read(self):
        home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, {"opus": {"model": "acme-lead-1"}, "astra": {"extra": 10 ** 5000}})
        read = home.run(sys.executable, "-X", "int_max_str_digits=4300", "-c", CHILD, cwd=REPO)
        self.assertEqual(read.code, 0, read.err)
        self.assertEqual(json.loads(read.out), {
            "missing": [], "turns": [["opus", "low", "claude", "acme-lead-1", 1.0]],
            "team": [["claude", "acme-lead-1", None, "low"]]})


if __name__ == "__main__":
    unittest.main()
