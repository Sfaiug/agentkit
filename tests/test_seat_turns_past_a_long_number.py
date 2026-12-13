"""A whole number in a model's entry longer than Python writes in decimal
(sys.get_int_max_str_digits), which a run's receipt cannot hold (config.run_marks), leaves a
seat's turn collected at its orchestrator's effort (config.run_efforts), and c showing the seat's
team (matrix.team_now): under the harness and model id opus names where the number is in
another entry or another key of opus's own (config.current_model), under none where it is
opus's model id, which names no model.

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
                  "effort": [team[-1] for team in matrix.team_now(
                      cfg, {**seat, "workers": ["opus"]})["orchestrator"]]}))
"""
LONG = 10 ** 5000


class SeatTurnsPastALongNumber(unittest.TestCase):
    def test_a_long_number_in_an_entry_leaves_a_seat_s_turn_collected(self):
        for opus, astra, release in (
                ({}, {"extra": LONG}, ["claude", "acme-lead-1"]),
                ({"extra": LONG}, {}, ["claude", "acme-lead-1"]),
                ({"model": LONG}, {}, [None, None])):
            with self.subTest(opus=list(opus), astra=list(astra)):
                home = Home()
                self.addCleanup(home.close)
                akconfig.write(home, {"opus": {"model": "acme-lead-1", **opus}, "astra": astra})
                read = home.run(sys.executable, "-X", "int_max_str_digits=4300", "-c", CHILD,
                                cwd=REPO)
                self.assertEqual(read.code, 0, read.err)
                self.assertEqual(json.loads(read.out), {
                    "missing": [], "turns": [["opus", "low", *release, 1.0]], "effort": ["low"]})


if __name__ == "__main__":
    unittest.main()
