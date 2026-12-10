"""Headless NDJSON refusal events naming `retryAfterMs` park until their real reset moment.

Black-box through `AK_BIN` (tests/fixtures/akbin.py) on an injected clock with invented names
(`acme`, `alpha`) for `ak contract` and `ak run`, plus a child probe for `turns.try_again_at`.
"""

from datetime import datetime, timezone
import json, sys, unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home, REPO
from fixtures.gitrig import Rig

# 2023-11-14: years behind the host clock, so reading host time would discard `until <= now`.
NOW = 1_700_000_000.0
BASE_MS = 1_700_000_000_000
PROBE = (
    "import json, sys, types; sys.path.insert(0, sys.argv[1]); from agentkit import turns; "
    "turns.time = types.SimpleNamespace(time=lambda: float(sys.argv[2])); "
    "print(json.dumps([turns.try_again_at(*case) for case in json.loads(sys.argv[3])]))"
)
MANIFEST = ('\n[check]\nmodel = "acme/alpha"\neffort = "high"\n[usage]\nnone = true\n'
            '[stall]\nquotas = ["429", "acme.free-limit"]\nrefusals = ["503"]\n')


class HeadlessRetryAfterMs(unittest.TestCase):
    def ask(self, cases):
        with Home() as home:
            done = home.run(sys.executable, "-c", PROBE, str(REPO), str(NOW), json.dumps(cases))
        self.assertEqual(done.code, 0, done.out + done.err)
        return json.loads(done.out)

    def test_epoch_ms_anchors_and_relative_fallback(self):
        cases = [([json.dumps({"timestamp": BASE_MS + 50_250, "error": {"retryAfterMs": 10_500}})],
                  1_700_000_060.75),
                 ([json.dumps({"time": {"created": BASE_MS + 20_000}, "retryAfterMs": 180_000})],
                  1_700_000_200.0),
                 ([json.dumps({"type": "error", "error": {"retryAfterMs": 90_500}})], NOW + 90.5),
                 ([json.dumps({"timestamp": 1_700_000_000, "retryAfterMs": 45_000})], NOW + 45.0)]
        self.assertEqual(self.ask([args for args, _ in cases]), [want for _, want in cases])

    def test_text_precedence_and_impossible_date_fallback(self):
        iso, rel = "Try again at 2027-01-20T10:00:00Z", "Resets in 5m0s."
        iso_at = datetime(2027, 1, 20, 10, 0, tzinfo=timezone.utc).timestamp()
        named = "Try again at Jan 19th, 2027 11:39 PM"
        named_at = datetime(2027, 1, 19, 23, 39, tzinfo=timezone.utc).timestamp()
        js = json.dumps({"timestamp": BASE_MS, "retryAfterMs": 7_200_000})
        cases = [
            (["\n".join([js, rel, named, iso])], iso_at),
            (["\n".join([js, rel, named])], named_at),
            ([f"{js}\n{rel}"], NOW + 300.0),
            ([f"\x1b[32m{rel}\x1b[0m\n{js}"], NOW + 300.0),
            ([f"Resets in 0s.\n{rel}\n{js}"], NOW + 300.0),
            ([f"Try again at 2027-02-31T10:00:00Z\n{js}"], 1_700_007_200.0),
            ([f"Try again at Feb 31st, 2027 11:39 PM\n{js}"], 1_700_007_200.0),
        ]
        self.assertEqual(self.ask([args for args, _ in cases]), [want for _, want in cases])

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
        self.assertEqual(self.ask([["\n".join(bad)], ["\n".join([*bad, '{"retryAfterMs": 120000}'])]]),
                         [None, NOW + 120.0])

    def test_quota_event_beats_stale_503_and_stderr_word_reaches_both_callers(self):
        stale = json.dumps({"status": 503, "timestamp": BASE_MS + 90_000, "retryAfterMs": 5_000})
        for idx, (event, stderr, want) in enumerate((
                (json.dumps({"type": "error", "timestamp": BASE_MS + 10_000,
                             "error": {"type": "acme.free-limit", "status": 429,
                                       "retryAfterMs": 7_200_000}}), stale,
                 (BASE_MS + 7_210_000) / 1000.0),
                (json.dumps({"type": "error", "timestamp": BASE_MS + 20_000,
                             "error": {"code": "window_closed", "retryAfterMs": 5_400_000}}),
                 f"HTTP 429\n{stale}\n", (BASE_MS + 5_420_000) / 1000.0))):
            with self.subTest(case=idx), Home() as home:
                (clock := home.root / "clock").mkdir()
                (clock / "sitecustomize.py").write_text(f"import time\ntime.time = lambda: {NOW!r}\n")
                home.env["PYTHONPATH"] = str(clock)
                akconfig.write(home, {"alpha": {"harness": "acme", "provider": "acme",
                                                "model": "acme/alpha"}})
                fake = fakeadapter.install(home, acme={"events": event + "\n", "stderr": stderr,
                                                       "exit": 1})["acme"]
                fake.manifest.write_text(fake.manifest.read_text() + MANIFEST)
                fake.answer("usage", '{"provider":"acme","meters":[]}')
                home.fake("acme", "#!/bin/sh\nexit 0\n")
                snap, counts = home.root / "snap.json", home.root / "counts.txt"
                snap.write_text('{"providers":{}}')
                check = home.ak("contract", "acme", "--snapshot", str(snap), "--counts", str(counts))
                self.assertEqual(check.code, 0, check.out + check.err)
                self.assertEqual(json.loads(snap.read_text())["providers"]["acme"][
                    "exhausted_until"], want)
                parked = home.ak("run", str(taskfile.write(home, Rig(home).path)), "--no-merge")
                state = json.loads((taskfile.only_run(home) / "run.json").read_text())
                self.assertEqual((parked.code, state["state"], state.get("quota_dry")),
                                 (1, "exhausted", True), parked.out + parked.err)
                usage_path = home.path / ".agentkit/state/usage.json"
                self.assertEqual(json.loads(usage_path.read_text())["providers"]["acme"][
                    "exhausted_until"], want)


if __name__ == "__main__":
    unittest.main()
