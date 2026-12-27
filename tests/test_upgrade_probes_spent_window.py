"""An upgrade held for a spent window probes once past the reset before starting. Offline."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_update_waits_for_spent_seat_check import (  # noqa: E402
    HOUR, MANIFEST, RESET, T, UPGRADING, WaitsForSpentSeatCheck)
from agentkit import config, update, usage, worker  # noqa: E402

CHECK = '[check]\nmodel = "acme-mini"\neffort = "low"\n[stall]\nquotas = ["429", "free limit"]\n'
ISO_AT = 1_036_800.0    # 1970-01-13T00:00:00Z, past RESET + DRY_FOR


def waits_line(until, name="acme", newest="2.0.0"):
    return f"{name} 1.0.0 is behind {newest}: waits for its spent window until {usage._format_clock(until)}"


class UpgradeProbesSpentWindow(WaitsForSpentSeatCheck):
    def setUp(self):
        super().setUp()
        self.write(**{"adapters/acme.toml": MANIFEST.format("acme") + CHECK})
        self.turns = []
        self.answer = lambda *a, **kw: (0, "OK\n", "sid-1", False, False)
        patcher = patch.object(worker, "turn", side_effect=self._fake_turn)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _fake_turn(self, cfg, model_name, body, workspace, out_dir, **kw):
        entry = cfg["models"][model_name]
        self.turns.append({
            "model": entry["model"], "effort": entry["effort"], "provider": entry["provider"],
            "installed": (self.root / f"{entry['harness']}.installed").read_text().strip(),
            "env": dict(kw.get("env") or {}),
        })
        return self.answer(cfg, model_name, body, workspace, out_dir, **kw)

    def hold_acme(self, until=RESET):
        update._write_state(self.until, f"{until:.0f}")
        self.asked.write_text(json.dumps({
            "acme": {"asked": T, "found": "2.0.0", "tried": "2.0.0", "started": T},
            "beta": {"asked": T + 100 * HOUR, "found": "2.0.0"},
        }))

    def test_before_reset_asks_no_turn(self):
        self.hold_acme()
        self.assertEqual(self.tick(T + HOUR), [waits_line(RESET)])
        self.assertEqual(self.tick(T + 2 * HOUR), [])
        self.assertEqual(self.turns, [])
        self.assertFalse((self.root / "acme.calls").exists())

    def test_past_reset_refused_turn_extends_hold_without_upgrading(self):
        self.hold_acme()
        self.answer = lambda *a, **kw: (1, "Free usage limit reached (429)", "", False, False)
        first_back = RESET + usage.DRY_FOR
        self.assertEqual(self.tick(RESET), [waits_line(first_back)])
        self.assertEqual(len(self.turns), 1)
        self.assertEqual(
            (self.turns[0]["model"], self.turns[0]["effort"], self.turns[0]["installed"]),
            ("acme-mini", "low", "1.0.0"),
        )
        self.assertFalse((self.root / "acme.calls").exists())
        self.assertEqual(self.until.read_text(), f"{first_back:.0f}")
        # A refusal naming a later reset extends to that timestamp, said once until it passes.
        def dated(_cfg, _name, _body, _ws, out_dir, **_kw):
            (Path(out_dir) / "stderr.log").write_text("429; try again at 1970-01-13T00:00:00Z\n")
            return (1, "", "", False, False)

        self.answer = dated
        self.assertEqual(self.tick(first_back), [waits_line(ISO_AT)])
        self.assertEqual(self.until.read_text(), f"{ISO_AT:.0f}")
        self.assertEqual(self.tick(first_back + HOUR), [])
        self.assertEqual(len(self.turns), 2)
        self.assertFalse((self.root / "acme.calls").exists())

    def test_past_reset_answered_turn_starts_upgrade_once(self):
        self.hold_acme()
        self.write(spent="", until="", exit="0")
        self.assertEqual(self.tick(RESET), [UPGRADING.format("acme", "2.0.0")])
        self.assertEqual(len(self.turns), 1)
        self.assertEqual((self.root / "acme.calls").read_text(), "upgrade\n")
        self.assertEqual((self.root / "acme.installed").read_text(), "2.0.0\n")
        self.assertEqual(self.tick(RESET + HOUR)[0], "the background upgrade of acme:")
        self.assertEqual(len(self.turns), 1)

    def test_a_login_that_holds_it_past_the_reset_costs_an_hour_and_no_second_turn(self):
        self.hold_acme()
        self.write(spent="", until="", exit="0")
        with patch.object(update.lend, "first_lapse", return_value=(RESET + 120, "acme")) as login:
            with self.assertRaises(OSError):    # nor does a log that fails while it is held
                self.tick(RESET, log=Mock(side_effect=OSError))
            [said] = self.tick(RESET)
            self.assertTrue(said.startswith("acme's upgrade waits: acme's login lapses at "), said)
            self.assertFalse((self.root / "acme.calls").exists())
            login.return_value = (RESET + 10 * HOUR, "acme")
            self.assertEqual(self.tick(RESET + HOUR), [UPGRADING.format("acme", "2.0.0")])
        self.assertEqual((self.root / "acme.installed").read_text(), "2.0.0\n")
        self.assertEqual(len(self.turns), 1)

    def test_past_reset_other_turn_failures_start_upgrade(self):
        cases = (
            ("outage", lambda *a, **kw: (1, "500 Internal server error", "", False, False)),
            ("fault", lambda *a, **kw: (1, "", "", False, False)),
            ("timeout", lambda *a, **kw: (worker.TIMEOUT, "", "", True, False)),
            ("login_expired", lambda *a, **kw: (_ for _ in ()).throw(
                worker.LoginExpired("acme", "signed out"))),
        )
        for label, handler in cases:
            with self.subTest(label=label):
                self.turns.clear()
                (self.root / "acme.calls").unlink(missing_ok=True)
                update.said_path().unlink(missing_ok=True)
                self.write(**{"acme.installed": "1.0.0"}, spent="", until="", exit="0")
                self.hold_acme()
                self.answer = handler
                self.assertEqual(self.tick(RESET), [UPGRADING.format("acme", "2.0.0")])
                self.assertEqual(len(self.turns), 1)
                self.assertEqual((self.root / "acme.calls").read_text(), "upgrade\n")

    def test_harness_without_check_starts_without_turn(self):
        self.write(**{"adapters/acme.toml": MANIFEST.format("acme")}, spent="", until="", exit="0")
        self.hold_acme()
        self.assertEqual(self.tick(RESET), [UPGRADING.format("acme", "2.0.0")])
        self.assertEqual(self.turns, [])
        self.assertEqual((self.root / "acme.calls").read_text(), "upgrade\n")

    def test_manual_update_and_dirty_checkout_ask_no_turn(self):
        self.hold_acme()
        self.dirty = "dirty"
        self.assertTrue(self.tick(RESET)[0].endswith("not dirty: its gates test it"))
        self.assertEqual(self.turns, [])
        self.dirty = ""
        self.write(spent="", until="", exit="0")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(update.main([]), 0)
        self.assertEqual(self.turns, [])
        self.assertEqual((self.root / "acme.installed").read_text(), "2.0.0\n")

    def test_multi_provider_harness_probes_configured_model(self):
        self.write(**{"adapters/acme.toml": MANIFEST.format("acme") + CHECK + '[providers]\nlabel = "Acme"\n'})
        cfg = {
            "defaults": {"orchestrator": "acme-free", "workers": ["acme-free"]},
            "models": {
                "acme-free": {"harness": "acme", "model": "other/flash-free",
                              "effort": "high", "provider": "other"},
            },
            "providers": {"other": {}},
        }
        self.hold_acme()
        self.answer = lambda *a, **kw: (1, "Free usage limit reached (429)", "", False, False)
        with patch.object(config, "load", lambda: cfg):
            self.assertEqual(self.tick(RESET), [waits_line(RESET + usage.DRY_FOR)])
        self.assertEqual(
            (self.turns[0]["model"], self.turns[0]["effort"], self.turns[0]["provider"]),
            ("other/flash-free", "high", "other"),
        )


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(UpgradeProbesSpentWindow(n)
                              for n in loader.getTestCaseNames(UpgradeProbesSpentWindow)
                              if n in vars(UpgradeProbesSpentWindow))


if __name__ == "__main__":
    unittest.main()
