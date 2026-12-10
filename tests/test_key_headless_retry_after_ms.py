"""Headless NDJSON refusal events naming `retryAfterMs` park until their real reset moment."""

from contextlib import ExitStack
from datetime import datetime, timezone
import json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, contract, turns, usage  # noqa: E402
from fixtures.clock import Clock

NOW = 1_800_000_000.0
ADAPTER = """import json, pathlib, sys
if sys.argv[1] in ("auth", "usage"):
    print('{"provider":"acme","meters":[]}' if sys.argv[1] == "usage" else "ok"); sys.exit(0)
row = json.loads(pathlib.Path(__file__).with_name("plan.json").read_text())
out = pathlib.Path(sys.argv[6])
for name in ("final.md", "stderr.log", "events.jsonl"):
    (out / name).write_text(row.get(name, ""))
(out / "session_id").write_text("s1")
sys.exit(row.get("code", 1))
"""


class HeadlessRetryAfterMs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-retry-ms-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, root / key.lower()))
        self.adapters = root / "adapters"
        self.adapters.mkdir()
        (self.adapters / "acme.toml").write_text(
            'name = "Acme"\n[stall]\nquotas = ["429", "acme.free-limit"]\nrefusals = ["503"]\n'
            f'[worker]\nstate = [{json.dumps(str(self.adapters))}]\n')
        script = self.adapters / "acme.sh"
        script.write_text(f"#!{sys.executable}\n{ADAPTER}")
        script.chmod(0o755)
        drop = {"AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG", "AGENTKIT_JOB_DIR",
                "AGENTKIT_RUN_DIR", "AGENTKIT_SESSION", "AGENTKIT_ACCOUNT"}
        env = {**{k: v for k, v in os.environ.items() if k not in drop}, "HOME": str(root),
               "AGENTKIT_ADAPTER_DIR": str(self.adapters), "AK_RUN_DEPTH": "0",
               "AK_MAX_RUNS": "0", "AGENTKIT_DISCORD_WEBHOOK": "off", "PYTHONDONTWRITEBYTECODE": "1"}
        self.stack.enter_context(patch.dict(os.environ, env, clear=True))
        config.ensure_dirs()
        self.cfg = {"defaults": {"orchestrator": "alpha", "workers": ["alpha"]},
                    "models": {"alpha": {"harness": "acme", "provider": "acme",
                                         "model": "acme/alpha", "effort": "high"}},
                    "providers": {"acme": {"mode": "subscription"}}}
        self.work = root / "workspace"
        self.work.mkdir()
        clock = Clock(MagicMock(side_effect=AssertionError("waited")))
        clock.time = lambda: NOW
        for module in (turns, contract, usage):
            self.stack.enter_context(patch.object(module, "time", clock))

    def test_epoch_ms_anchors_and_relative_fallback(self):
        for payload, want in (
                ({"timestamp": 1_800_000_050_250, "error": {"retryAfterMs": 10_500}}, 1_800_000_060.75),
                ({"time": {"created": 1_800_000_020_000}, "retryAfterMs": 180_000}, 1_800_000_200.0),
                ({"type": "error", "error": {"retryAfterMs": 90_500}}, NOW + 90.5),
                ({"timestamp": 1_800_000_000, "retryAfterMs": 45_000}, NOW + 45.0)):
            self.assertEqual(turns.try_again_at(json.dumps(payload)), want)

    def test_text_precedence_and_impossible_date_fallback(self):
        iso, rel = "Try again at 2027-01-20T10:00:00Z", "Resets in 5m0s."
        iso_at = datetime(2027, 1, 20, 10, 0, tzinfo=timezone.utc).timestamp()
        named = "Try again at Jan 19th, 2027 11:39 PM"
        named_at = time.mktime(time.strptime("2027-01-19 23:39", "%Y-%m-%d %H:%M"))
        js = json.dumps({"timestamp": 1_800_000_000_000, "retryAfterMs": 7_200_000})
        self.assertEqual(turns.try_again_at("\n".join([js, rel, named, iso])), iso_at)
        self.assertEqual(turns.try_again_at("\n".join([js, rel, named])), named_at)
        self.assertEqual(turns.try_again_at("\n".join([js, rel])), NOW + 300.0)
        for bad in ("Try again at 2027-02-31T10:00:00Z", "Try again at Feb 31st, 2027 11:39 PM"):
            self.assertEqual(turns.try_again_at(f"{bad}\n{js}"), 1_800_007_200.0)

    def test_quota_event_beats_stale_503_and_stderr_word_reaches_both_callers(self):
        stale = json.dumps({"status": 503, "timestamp": 1_800_000_090_000, "retryAfterMs": 5_000})
        for idx, (event, stderr, want) in enumerate((
                (json.dumps({"type": "error", "timestamp": 1_800_000_010_000,
                             "error": {"type": "acme.free-limit", "status": 429,
                                       "retryAfterMs": 7_200_000}}), stale, 1_800_007_210.0),
                (json.dumps({"type": "error", "timestamp": 1_800_000_020_000,
                             "error": {"code": "window_closed", "retryAfterMs": 5_400_000}}),
                 f"HTTP 429\n{stale}\n", 1_800_005_420.0))):
            (config.STATE / "usage.json").write_text('{"providers":{}}')
            (self.adapters / "plan.json").write_text(json.dumps(
                {"code": 1, "events.jsonl": event + "\n", "stderr.log": stderr}))
            out, snap = self.root / f"run-{idx}/round-1/executor", self.root / f"snap-{idx}.json"
            snap.write_text('{"providers":{}}')
            with self.assertRaises(turns.RanDry) as dry:
                turns.call_retrying(self.cfg, "alpha", "Do the task.", self.work, out,
                                    "executor", None, lambda _: None, limit=120)
            self.assertEqual(dry.exception.until, want)
            self.assertTrue(contract.refused(self.cfg, "alpha", 1, out, snap))
            self.assertEqual(json.loads(snap.read_text())["providers"]["acme"]["exhausted_until"], want)

    def test_malformed_and_invalid_json_lines_do_not_crash_or_hide_valid_line(self):
        bad = ['{"retryAfterMs": ' + "9" * 4301 + "}", '{"extra": ' + "9" * 4301 + ', "retryAfterMs": 1}',
               '{"retryAfterMs": ' + "9" * 400 + "}", '{"retryAfterMs": NaN}',
               '{"retryAfterMs": Infinity}', '{"retryAfterMs": -Infinity}',
               '{"extra": NaN, "retryAfterMs": 60000}', '{"retryAfterMs": 1e309}',
               '{"retryAfterMs": 1e30}', '{"a":' * 1500 + "1" + "}" * 1500,
               '{"retryAfterMs": true}', '{"retryAfterMs": false}', '{"retryAfterMs": 0}',
               '{"retryAfterMs": -5000}', '{"error": {"retryAfterMs": false}}',
               '{"error": {"retryAfterMs": 0}}', '{"error": {"retryAfterMs": -1}}',
               '{"retryAfterMs": "60000"}', '[{"retryAfterMs": 60000}]',
               '{"error": {"retryAfterMs": 60000', '{"items": [{"retryAfterMs": 60000}']
        self.assertIsNone(turns.try_again_at("\n".join(bad), "acme"))
        self.assertEqual(turns.try_again_at("\n".join([*bad, '{"retryAfterMs": 120000}']), "acme"),
                         NOW + 120.0)


if __name__ == "__main__":
    unittest.main()
