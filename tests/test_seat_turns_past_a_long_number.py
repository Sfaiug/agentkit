"""A whole number in a model's entry longer than Python writes in decimal
(sys.get_int_max_str_digits) is kept in hex in what a run's receipt records (config.run_marks),
so every reader of it reads on: a seat's opus turn is collected at its low effort under the
harness and model id opus names, whether the number is in another entry or opus's own, and c
shows the seat's team (matrix.team_now).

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
                      cfg, {**seat, "workers": ["opus"]})["orchestrator"]],
                  "receipt": config.run_marks(cfg, seat)["models"]}))
"""


class SeatTurnsPastALongNumber(unittest.TestCase):
    def test_a_long_number_in_any_entry_leaves_a_seat_s_turn_whole(self):
        for holder in ("astra", "opus"):
            with self.subTest(holder=holder):
                home = Home()
                self.addCleanup(home.close)
                entries = {"opus": {"model": "acme-lead-1"}, "astra": {}}
                entries[holder]["extra"] = 10 ** 5000
                akconfig.write(home, entries)
                read = home.run(sys.executable, "-X", "int_max_str_digits=4300", "-c", CHILD,
                                cwd=REPO)
                self.assertEqual(read.code, 0, read.err)
                done = json.loads(read.out)
                self.assertEqual(done.pop("receipt")[holder]["extra"], hex(10 ** 5000))
                self.assertEqual(done, {
                    "missing": [], "turns": [["opus", "low", "claude", "acme-lead-1", 1.0]],
                    "team": [["claude", "acme-lead-1", None, "low"]]})


if __name__ == "__main__":
    unittest.main()
