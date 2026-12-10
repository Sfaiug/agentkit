"""An event record nested past what Python can decode or walk says nothing, and never stops the
refusal records after it from reaching `turns.harness_said`, on either of its paths."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import turns


def nested(key, depth):
    return f'{{"{key}":' + "[" * depth + "1" + "]" * depth + "}"


class OverNestedEventRecords(unittest.TestCase):
    def said(self, harness, refusal, failures_only=False):
        # past the walk's limit, then past 3.11's decoder too; both stay inside the read tail
        limit = sys.getrecursionlimit()
        lines = [nested(key, depth) for key in ("extra", "error")
                 for depth in (limit // 2 + 50, limit * 2)]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "events.jsonl").write_text("\n".join([*lines, refusal, ""]))
            return turns.harness_said(out, "", harness, failures_only=failures_only)

    def test_a_refusal_after_over_nested_records_is_still_said(self):
        refusal = json.dumps({"type": "error", "error": {"status": 429, "retryAfterMs": 7_200_000}})
        self.assertIn(refusal, self.said("acme", refusal).splitlines())

    def test_a_terminal_refusal_after_them_is_still_said_on_the_exit_zero_path(self):
        refusal = json.dumps({"type": "turn.failed", "error": {"message": "usage limit"}})
        self.assertIn(refusal, self.said("codex", refusal, failures_only=True).splitlines())


if __name__ == "__main__":
    unittest.main()
