"""Muse 1.4.28 reports the reminder observer's call under the main session's id."""

import json
import sys
import unittest
from pathlib import Path
from uuid import uuid4

from fixtures import akconfig
from fixtures.akbin import AK, Home
from test_key_model_followed_muse_at_once import SESSION, reconfigured

ROOT = Path(AK).resolve().parents[1]
WONDER, SPARK = "muse-wonder-1.0", "muse-spark-1.3"
OBSERVER_OPTIONS = {f"{provider}.reasoning.effort": "minimal"
                    for provider in ("anthropic", "openai", "local", "openrouter")}
LOOK = """import json, sys
from agentkit import config, watch
from agentkit.harness import muse
watch.follow_model(config.load(), "acme")
print(json.dumps(muse.called(sys.argv[1])))
"""


class MuseReminderCalls(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, {"wonder": {"harness": "muse", "model": WONDER, "effort": "high"}})
        self.record = home.write(".agentkit/state/session-acme.json", {
            "orchestrator": "wonder", "efforts": {"wonder": {"effort": "high"}},
            "workers": ["wonder"], "conversation": SESSION, "id_source": "muse-hook"})
        self.log = home.write(f".local/share/muse/sessions/2026/12/12/{SESSION}/session.jsonl", "")

    def call(self, model=WONDER, effort="high", tools=28, options=None):
        payload = {
            "attempt": 1, "cwd": str(self.home.path), "hook_event_name": "PreLLMCall",
            "message_count": 1, "messages": [{"role": "system", "content": "Sort the acme list."}],
            "model": model, "model_provider": "meta", "provider": "meta",
            "options": {**({"meta.max_output_tokens": 128000} if options is None else options),
                        "meta.reasoning.effort": effort},
            "permission_mode": "default", "request_id": str(uuid4()), "session_id": SESSION,
            "step": 1, "tool_count": tools}
        done = self.home.run("bash", ROOT / "adapters/muse.sh", "call", input=json.dumps(payload),
                             env={"AGENTKIT_SESSION": "acme"})
        self.assertEqual((done.code, done.out, done.err), (0, "", ""))

    def observer(self):
        self.call(SPARK, "minimal", 1, OBSERVER_OPTIONS)

    def look(self, seat, effort):
        done = self.home.run(sys.executable, "-c", LOOK, SESSION, cwd=ROOT)
        self.assertEqual(done.code, 0, done.err)
        record = json.loads(self.record.read_text())
        self.assertEqual(record["orchestrator"], seat)
        models = akconfig.read(self.home)["models"]
        self.assertEqual(set(models), {"wonder", seat})
        self.assertEqual(record["efforts"].get(seat, models[seat])["effort"], effort)
        return json.loads(done.out)

    def test_reminder_after_main_call_preserves_the_report(self):
        self.call()
        report = self.look("wonder", "high")
        self.assertEqual(report[:2], [WONDER, "high"])
        self.observer()
        self.assertEqual(self.look("wonder", "high"), report)

    def test_reminder_before_main_call_leaves_the_report_empty(self):
        self.observer()
        self.assertIsNone(self.look("wonder", "high"))
        self.call()
        self.assertEqual(self.look("wonder", "high")[:2], [WONDER, "high"])

    def test_main_call_follows_the_owners_model_change(self):
        self.log.write_text(reconfigured(1000, SPARK))
        self.call(SPARK, "medium")
        self.assertEqual(self.look("spark", "medium")[:2], [SPARK, "medium"])

    def test_single_tool_main_call_on_spark_at_minimal_still_counts(self):
        self.call(SPARK, "minimal", 1)
        self.assertEqual(self.look("spark", "minimal")[:2], [SPARK, "minimal"])


if __name__ == "__main__":
    unittest.main()
