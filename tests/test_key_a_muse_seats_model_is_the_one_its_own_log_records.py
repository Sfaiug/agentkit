"""A Muse seat's model is its session log's latest answer or /model change, not a hook's report.

Muse 1.4.28 starts a memory reminder child after a seat's answer, whose model call fires the
seat's PreLLMCall hook under the seat's own session id, as Spark at `high`: the hook keeps that
report, but the log holds only the seat's own answers.  Black-box: each call through
`adapters/muse.sh call` as Muse runs it, then a tick's `watch.follow_model`.
"""

import json
import sys
import time
import unittest
from pathlib import Path
from uuid import uuid4

from fixtures import akconfig
from fixtures.akbin import AK, Home
from test_key_model_followed_muse_at_once import RUN, SESSION, reconfigured
from test_key_model_followed_opencode_muse import muse_answer

ROOT = Path(AK).resolve().parents[1]
WONDER, SPARK = "muse-wonder-1.0", "muse-spark-1.3"
TICK = "from agentkit import config, watch; watch.follow_model(config.load(), 'acme')"


class MuseSeatsModelIsItsLogs(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, {"wonder": {"harness": "muse", "model": WONDER, "effort": "high"}})
        self.now = time.time()
        self.record = home.write(".agentkit/state/session-acme.json", {
            "orchestrator": "wonder", "efforts": {"wonder": {"effort": "high"}},
            "workers": ["wonder"], "conversation": SESSION, "id_source": "muse-hook",
            "launched": self.now - 600})
        self.log = home.write(f".local/share/muse/sessions/2026/12/12/{SESSION}/session.jsonl",
                              muse_answer(SESSION, RUN, self.now - 300, WONDER, "startup"))

    def call(self, model, effort):
        """That model call's PreLLMCall hook under the seat's session, as Muse runs it."""
        payload = {
            "attempt": 1, "cwd": str(self.home.path), "hook_event_name": "PreLLMCall",
            "message_count": 1, "messages": [{"role": "user", "content": "Sort the acme list."}],
            "model": model, "model_provider": "meta", "provider": "meta",
            "options": {"meta.max_output_tokens": 128000, "meta.reasoning.effort": effort},
            "permission_mode": "default", "request_id": str(uuid4()), "session_id": SESSION,
            "step": 1, "tool_count": 28}
        done = self.home.run("bash", ROOT / "adapters/muse.sh", "call", input=json.dumps(payload),
                             env={"AGENTKIT_SESSION": "acme"})
        self.assertEqual((done.code, done.out, done.err), (0, "", ""))

    def ticked(self):
        done = self.home.run(sys.executable, "-c", TICK, cwd=ROOT)
        self.assertEqual(done.code, 0, done.err)
        record = json.loads(self.record.read_text())
        effort = record["efforts"].get(record["orchestrator"])
        effort = effort or akconfig.read(self.home)["models"][record["orchestrator"]]
        return record["orchestrator"], effort["effort"]

    def test_a_reminder_childs_report_on_another_model_leaves_the_seat(self):
        self.call(WONDER, "high")
        self.call(SPARK, "high")
        self.assertEqual(self.ticked(), ("wonder", "high"))

    def test_a_later_model_change_in_its_log_moves_the_seat(self):
        self.call(SPARK, "medium")     # a report from before a relaunch into this session
        launched = time.time()
        self.record.write_text(json.dumps({**json.loads(self.record.read_text()),
                                           "launched": launched}))
        with self.log.open("a", encoding="utf-8") as log:
            log.write(reconfigured(launched + 0.001, SPARK))
        self.assertEqual(self.ticked(), ("spark", "high"))
        self.call(SPARK, "medium")     # a report on that model gives its effort
        self.assertEqual(self.ticked(), ("spark", "medium"))

    def test_a_seat_whose_log_holds_no_answer_takes_its_reports_model(self):
        self.log.write_text("")
        self.call(SPARK, "medium")
        self.assertEqual(self.ticked(), ("spark", "medium"))


if __name__ == "__main__":
    unittest.main()
