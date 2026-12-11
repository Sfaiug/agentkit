"""A Grok Build worker turn's tokens are kept by type.

Grok Build's stream closes on a `result` whose `usage` counts the turn's own input, cache write,
cache read and output, its cached input beside its input, and whose `modelUsage` repeats them
under a name of Grok's own (`<model>-build`).  The turn's `turn_usage` row in history.db holds
the `result`'s four counts under the model its entry launched it with; a `result` holding no
whole count, only tool metrics and a negative one, leaves no row.  Black-box: AK_BIN runs a
task through tests/fixtures/akbin.py on a fake harness configured as `grokbuild`, whose events
are in the shape `grok --output-format streaming-messages-json` writes them, and history.db is
read with sqlite3.
"""

import json
from pathlib import Path
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig

OWNERS = {"AK_NOTIFY_SINK": None}
TYPES = ("input", "cache_write", "cache_read", "output")
SESSION = "0b7e4c1a-acme-4f00-9a11-000000000001"
# the turn's input, cache write, cache read and output
COUNTS = (1_000_000, 200_000, 3_000_000, 100_000)


def usage(fresh, written, cached, output):
    return {"input_tokens": fresh, "output_tokens": output, "cache_read_input_tokens": cached,
            "cache_creation_input_tokens": written}


def events(counts):
    """A model call's message, then the turn's `result`, its `usage` counting `counts` beside
    its tool metrics, or a negative input where there are none, as
    tests/fixtures/grok-events.jsonl has them."""
    result = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 2,
              "result": "Done.", "session_id": SESSION,
              "usage": {"server_tool_use": {"web_search_requests": 0}, "input_tokens": -1}}
    if counts:
        result["usage"].update(usage(*counts))
        result["modelUsage"] = {"acme-4-build": dict(zip(
            ("inputTokens", "cacheCreationInputTokens", "cacheReadInputTokens", "outputTokens"),
            counts))}
    return "".join(json.dumps(event) + "\n" for event in (
        {"type": "system", "subtype": "init", "session_id": SESSION, "model": "acme-4-build"},
        {"type": "assistant", "session_id": SESSION, "message": {
            "id": "msg_0", "type": "message", "role": "assistant", "model": "acme-4-build",
            "content": [{"type": "text", "text": "Done."}], "stop_reason": "end_turn",
            "usage": usage(600_000, 200_000, 1_000_000, 60_000)}},
        result))


class Turn:
    """One worker turn whose `result` counts `COUNTS`."""
    COUNTS = COUNTS

    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        akconfig.write(cls.home, {"forge": {"harness": "grokbuild", "model": "acme-4",
                                            "provider": "acme"}, "opus": {}},
                       workers=["forge"], reviewers=["opus"],
                       providers={"acme": {"mode": "subscription", "accounts": ["second"]}})
        fakeadapter.install(cls.home, grokbuild={**fakeadapter.WORK, "session": SESSION,
                                                 "events": events(cls.COUNTS)}, claude="pass")
        task = taskfile.write(cls.home, Rig(cls.home, "widgets").path)
        cls.before = time.time()
        cls.done = cls.home.ak("run", str(task), "--no-merge", env=OWNERS, timeout=300)
        cls.after = time.time()
        cls.run_dir = taskfile.only_run(cls.home)
        connection = sqlite3.connect(cls.home.path / ".agentkit/history.db")
        connection.row_factory = sqlite3.Row
        try:
            cls.rows = [dict(row) for row in connection.execute("SELECT * FROM turn_usage")]
        finally:
            connection.close()


class AGrokBuildTurn(Turn, unittest.TestCase):
    def test_its_row_holds_its_results_counts_under_the_model_it_was_launched_with(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        [row] = self.rows
        self.assertEqual(Path(row["turn"]).parent.parent.resolve(), self.run_dir.resolve())
        self.assertLessEqual(self.before, row["began"])
        self.assertLessEqual(row["began"], row["at"])
        self.assertLessEqual(row["at"], self.after)
        self.assertEqual((row["run_id"], row["role"], row["account"], row["model"],
                          *(row[kind] for kind in TYPES)),
                         (self.run_dir.name, "executor", "second", "acme-4", *COUNTS))


class AResultCountingNoTokens(Turn, unittest.TestCase):
    COUNTS = None

    def test_leaves_no_row(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual(self.rows, [])


if __name__ == "__main__":
    unittest.main()
