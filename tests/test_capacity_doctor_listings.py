"""One `ak doctor` invocation checks every model on a harness against one catalog lookup.

A slow listing finishing between models must neither wait again per model nor split identical
entries across old and new answers, while a later `doctor` invocation in the same process asks
afresh and sees the updated listing.  Deterministic and offline: no sleeps and no live adapters.
"""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import closed_runs, config, orch, watch


def _toml_value(value):
    return json.dumps(value)


class DoctorListings(Sandbox):
    def setUp(self):
        super().setUp()
        self.adapters = self.root / "adapters"
        self.adapters.mkdir()
        self.stack.enter_context(
            patch.dict(os.environ, {config.ADAPTER_DIR_ENV: str(self.adapters)}))
        self.stack.enter_context(patch.object(orch, "slice_line", return_value="slice test"))
        self.stack.enter_context(patch.object(watch, "tick_health",
                                              return_value=("lock free", False)))

    def manifest(self, harness, text):
        (self.adapters / f"{harness}.toml").write_text(text)

    def write_config(self, models, providers=("acme",)):
        blocks = [f"[providers.{name}]\n" for name in providers]
        for name, entry in models.items():
            lines = [f"[models.{name}]"]
            for key, value in entry.items():
                lines.append(f"{key} = {_toml_value(value)}")
            blocks.append("\n".join(lines) + "\n")
        (config.HOME / "config.toml").write_text("\n".join(blocks))

    def doctor(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(watch.doctor([]), 0)
        return out.getvalue().splitlines()

    def test_machine_listing_uses_the_config_from_before_the_receipt_scan(self):
        path = config.HOME / config.CONFIG_NAME
        path.write_text("[machines.acme]\n")
        pending = closed_runs.pending

        def edit_during_scan(*args, **kwargs):
            path.write_text("unfinished = [")
            return pending(*args, **kwargs)

        with patch.object(closed_runs, "pending", side_effect=edit_during_scan):
            self.assertIn("machine  acme: new · never answered", self.doctor())

    def test_identical_models_and_roles_share_one_lookup_and_next_doctor_rereads(self):
        self.manifest("acme", '[effort]\nlevels = ["low"]\n')
        self.write_config({
            "one": {"harness": "acme", "provider": "acme", "model": "acme-1", "effort": "high"},
            "two": {"harness": "acme", "provider": "acme", "model": "acme-1", "effort": "high"},
            "three": {"harness": "acme", "provider": "acme", "model": "acme-1", "effort": "high"},
            "four": {"harness": "acme", "provider": "acme", "model": "acme-1", "effort": "high",
                     "exec_effort": "low", "review_effort": "ultra"},
        })
        answers = [
            [{"id": "acme-1", "label": "Acme 1", "efforts": ["low", "medium"]}],
            [{"id": "acme-1", "label": "Acme 1", "efforts": ["low", "medium", "high"]}],
        ]
        calls = []

        def stub_catalog(harness, cfg=None):
            calls.append((harness, cfg))
            return answers[min(len(calls) - 1, len(answers) - 1)]

        with patch.object(config, "_ask", return_value=None), \
                patch.object(config, "catalog", side_effect=stub_catalog):
            first = self.doctor()
            self.assertEqual(first, [
                "slice test",
                "tick  lock free",
                "runs  0 started in the last day · 0 ended · 0 going · 0 endings owed",
                "gates  admission never held · suite turns never held · memory never held",
                "night review  disarmed · last two weeks no merges · no merges",
                "machine  this one: new · never answered",
                "effort  one: acme-1 takes low medium, not high",
                "effort  two: acme-1 takes low medium, not high",
                "effort  three: acme-1 takes low medium, not high",
                "effort  four: acme-1 takes low medium, not high",
                "review_effort  four: acme-1 takes low medium, not ultra",
            ])
            self.assertEqual([harness for harness, _ in calls], ["acme"])
            self.assertIsInstance(calls[0][1], dict)

            second = self.doctor()
            self.assertEqual([harness for harness, _ in calls], ["acme", "acme"])
            self.assertEqual(second[6:], [
                "review_effort  four: acme-1 takes low medium high, not ultra",
            ])

    def test_distinct_harnesses_each_ask_once_and_model_without_id_never_asks(self):
        self.manifest("alpha", '[effort]\nlevels = ["low"]\n')
        self.manifest("beta", '[effort]\nlevels = ["low"]\n')
        self.manifest("noid", '[effort]\nlevels = ["low"]\n')
        self.write_config({
            "a1": {"harness": "alpha", "provider": "acme", "model": "alpha-1", "effort": "high"},
            "b1": {"harness": "beta", "provider": "acme", "model": "beta-1", "effort": "high",
                   "review_effort": "max"},
            "bare": {"harness": "noid", "provider": "acme", "effort": "high"},
            "a2": {"harness": "alpha", "provider": "acme", "model": "alpha-2", "effort": "low",
                   "exec_effort": "xhigh", "review_effort": "medium"},
            "b2": {"harness": "beta", "provider": "acme", "model": "beta-1", "effort": "high"},
        })
        by_harness = {
            "alpha": [
                {"id": "alpha-1", "label": "Alpha 1", "efforts": ["low", "high"]},
                {"id": "alpha-2", "label": "Alpha 2", "efforts": ["low", "medium"]},
            ],
            "beta": [
                {"id": "beta-1", "label": "Beta 1", "efforts": ["low"]},
            ],
        }
        calls = []

        def stub_catalog(harness, cfg=None):
            calls.append(harness)
            if calls.count(harness) > 1:
                raise AssertionError(f"catalog asked twice for {harness}")
            return by_harness[harness]

        with patch.object(config, "_ask", return_value=None), \
                patch.object(config, "catalog", side_effect=stub_catalog):
            lines = self.doctor()

        self.assertEqual(calls, ["alpha", "beta"])
        self.assertEqual(lines[6:], [
            "exec_effort  a2: alpha-2 takes low medium, not xhigh",
            "effort  b1: beta-1 takes low, not high",
            "review_effort  b1: beta-1 takes low, not max",
            "effort  b2: beta-1 takes low, not high",
            "effort  bare: None takes low, not high",
        ])

    def test_every_harness_is_asked_before_one_is_waited_on(self):
        for harness in ("alpha", "beta", "gamma"):
            self.manifest(harness, '[effort]\nlevels = ["low"]\n')
        self.write_config({harness: {"harness": harness, "provider": "acme", "model": "acme-1",
                                     "effort": "low"} for harness in ("alpha", "beta", "gamma")})
        steps = []

        class Listing:
            def wait(self, timeout=None):
                if timeout > config.CATALOG_NOW:
                    steps.append("waited")

        with patch.object(config, "_ask",
                          side_effect=lambda harness, *_: steps.append(harness) or Listing()):
            self.doctor()
        self.assertEqual(sorted(steps[:3]), ["alpha", "beta", "gamma"])
        self.assertEqual(steps[3:], ["waited"] * 3)

    def test_empty_catalog_answer_is_cached_and_falls_back_to_manifest(self):
        self.manifest("acme", (
            '[effort]\nlevels = ["low", "medium"]\n'
            '\n[catalog."acme-2"]\nefforts = ["none"]\n'
        ))
        self.write_config({
            "one": {"harness": "acme", "provider": "acme", "model": "acme-1", "effort": "high"},
            "two": {"harness": "acme", "provider": "acme", "model": "acme-1", "effort": "high"},
            "three": {"harness": "acme", "provider": "acme", "model": "acme-2", "effort": "high"},
        })
        answers = [
            [],
            [{"id": "acme-1", "label": "Acme 1", "efforts": ["high"]}],
        ]
        calls = []

        def stub_catalog(harness, cfg=None):
            calls.append(harness)
            return answers[min(len(calls) - 1, len(answers) - 1)]

        with patch.object(config, "_ask", return_value=None), \
                patch.object(config, "catalog", side_effect=stub_catalog):
            first = self.doctor()
            self.assertEqual(first[6:], [
                "effort  one: acme-1 takes low medium, not high",
                "effort  two: acme-1 takes low medium, not high",
                "effort  three: acme-2 takes none, not high",
            ])
            self.assertEqual(calls, ["acme"])

            second = self.doctor()
            self.assertEqual(calls, ["acme", "acme"])
            self.assertEqual(second[6:], [
                "effort  three: acme-2 takes none, not high",
            ])

    def test_catalog_error_propagates_once_and_next_doctor_asks_again(self):
        self.manifest("acme", '[effort]\nlevels = ["low"]\n')
        self.write_config({
            "one": {"harness": "acme", "provider": "acme", "model": "acme-1", "effort": "high"},
            "two": {"harness": "acme", "provider": "acme", "model": "acme-1", "effort": "high"},
        })
        calls = []

        def stub_catalog(harness, cfg=None):
            calls.append(harness)
            if len(calls) == 1:
                raise config.Error("catalog unavailable")
            return [{"id": "acme-1", "label": "Acme 1", "efforts": ["high"]}]

        with patch.object(config, "_ask", return_value=None), \
                patch.object(config, "catalog", side_effect=stub_catalog):
            with redirect_stdout(io.StringIO()), self.assertRaisesRegex(
                    config.Error, "catalog unavailable"):
                watch.doctor([])
            self.assertEqual(calls, ["acme"])

            lines = self.doctor()
            self.assertEqual(calls, ["acme", "acme"])
            self.assertEqual(lines[6:], ["effort  every model takes the effort it is set to"])

    def test_slow_listing_waits_once_and_late_answer_is_seen_on_next_doctor(self):
        self.manifest("acme", '[effort]\nlevels = ["low"]\n')
        self.write_config({
            "one": {"harness": "acme", "provider": "acme", "model": "acme-1", "effort": "high"},
            "two": {"harness": "acme", "provider": "acme", "model": "acme-1", "effort": "high"},
            "three": {"harness": "acme", "provider": "acme", "model": "acme-1", "effort": "high"},
        })
        kept = config.STATE / "listings" / "acme" / f"{config.DEFAULT_ACCOUNT}.json"
        late = {"asks": 1, "asked": 1,
                "models": [{"id": "acme-1", "label": "Acme 1", "efforts": ["low", "high"]}]}
        waits = []
        done = [False]

        def write_late():
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept.write_text(json.dumps(late))
            done[0] = True

        class SlowListing:
            def wait(self, timeout=None):
                if timeout <= config.CATALOG_NOW:       # asked, and left to answer meanwhile
                    raise subprocess.TimeoutExpired("models", timeout)
                waits.append(timeout)
                if done[0]:
                    return 0
                if len(waits) == 1:
                    raise subprocess.TimeoutExpired("models", timeout)
                # A second wait inside the same diagnostic would observe the late answer mid-loop.
                write_late()
                return 0

        with patch.object(config, "_ask", return_value=SlowListing()) as ask:
            first = self.doctor()
            self.assertEqual(ask.call_count, 1)
            self.assertEqual(len(waits), 1)
            self.assertLessEqual(waits[0], config.CATALOG_WAIT)
            self.assertEqual(first[6:], [
                "effort  one: acme-1 takes low, not high",
                "effort  two: acme-1 takes low, not high",
                "effort  three: acme-1 takes low, not high",
            ])

            write_late()
            second = self.doctor()
            self.assertEqual(len(waits), 2)
            self.assertEqual(second[6:], ["effort  every model takes the effort it is set to"])

    def test_harness_selected_models_never_start_catalog_requests(self):
        self.manifest("acme-omitted", '[effort]\nlevels = ["low"]\n')
        self.manifest("acme-blank", '[effort]\nlevels = ["low"]\n')
        self.manifest("acme-auto", '[effort]\nlevels = ["low"]\n')
        self.manifest("acme-bad", '[effort]\nlevels = ["low"]\n')
        self.write_config({
            "omitted": {"harness": "acme-omitted", "provider": "acme", "effort": "low"},
            "blank": {"harness": "acme-blank", "provider": "acme", "model": "", "effort": "low"},
            "auto": {"harness": "acme-auto", "provider": "acme", "model": config.DEFAULT_MODEL,
                     "effort": "low"},
            "bad": {"harness": "acme-bad", "provider": "acme", "model": 42, "effort": "high",
                    "review_effort": "max"},
        })
        cfg = config.load()
        self.assertTrue(all(config.model_id(entry) is None for entry in cfg["models"].values()))
        for name in ("blank", "auto"):
            config.launch_model(cfg, name)
        with patch.object(config, "_ask", return_value=None) as ask:
            lines = self.doctor()
        self.assertEqual(ask.call_args_list, [])
        self.assertEqual(lines[6:], [
            "effort  bad: 42 takes low, not high",
            "review_effort  bad: 42 takes low, not max",
        ])

        self.write_config({
            "blank": {"harness": "acme-blank", "provider": "acme", "model": "", "effort": "high"},
            "auto": {"harness": "acme-auto", "provider": "acme", "model": config.DEFAULT_MODEL,
                     "effort": "low", "exec_effort": "xhigh"},
        })
        with patch.object(config, "_ask", return_value=None) as ask:
            lines = self.doctor()
        self.assertEqual(ask.call_args_list, [])
        self.assertEqual(lines[6:], [
            "effort  blank:  takes low, not high",
            "exec_effort  auto: default takes low, not xhigh",
        ])


if __name__ == "__main__":
    unittest.main()
