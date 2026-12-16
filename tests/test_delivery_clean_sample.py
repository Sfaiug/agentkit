"""A clean local full-landing split exposes one unambiguous set of first-attempt timings."""

from collections import Counter
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import account_home
from agentkit import config, gate, gitcall, helper, record, suite_times, worker

ROOM = {"cpus": 4, "load": 0, "free_mb": 820, "slice_cpu_quota": 4, "slice_cpu_used": 0,
        "slice_memory_high_mb": 820, "slice_memory_used_mb": 0}
SHA, SUITE = "a" * 40, 'echo "$AK_SHARD"'


def _sharded(body):
    return f'case "$AK_SHARD" in\n{body}\nesac'


def _fake_boxed(respond):
    calls = Counter()

    def boxed(cmd, limit, *, env, output, flaky=None, **_kw):
        shard = env.get("AK_SHARD", "")
        calls[shard] += 1
        reply = respond(cmd[-1], shard, calls[shard]) if callable(respond) else respond.get(shard, b"")
        code, payload, flaked = reply if isinstance(reply, tuple) else (0, reply, ())
        if payload:
            output.write(payload)
        if flaked and flaky is not None:
            flaky.extend(flaked)
        return code, "", False

    return calls, patch.object(worker, "boxed", side_effect=boxed)


class DeliveryCleanSample(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix=".ak-test-clean-sample-", dir=REPO)))
        self.enterContext(account_home(self.root))
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.enterContext(patch.object(config, name, self.root / name.lower()))
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AK_HOST_READINGS": json.dumps(ROOM),
            "AK_CGROUP_FILE": str(self.root / "no-cgroup"),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        config.ensure_dirs()
        for target, attr, kw in (
            (gitcall, "dirty_paths", {"return_value": []}),
            (gitcall, "repository_ids", {"return_value": ("", "acme")}),
            (worker, "kill_marked", {}), (gate, "_running_commands", {"return_value": ["fixture"]}),
            (worker, "ACTIVITY_POLL", {"new": 0.01}),
        ):
            self.enterContext(patch.object(target, attr, **kw))
        self.run_dir = config.RUNS / "fixture"
        self.run_dir.mkdir()
        record.save_state(self.run_dir, {"run_id": "fixture", "state": "running",
                                         "repo": str(self.root), "round_summaries": []})

    def landing(self, cmds, **kw):
        kw = {"run_dir": self.run_dir, "heavy": True, "blamed": True,
              "checked": (self.run_dir, None, "landing", SHA), **kw}
        return gate.run_done_when(cmds, self.root, self.run_dir / "gate.log", set(), **kw)

    def spy_boxed(self):
        calls, real = Counter(), worker.boxed
        return calls, patch.object(worker, "boxed", side_effect=lambda a, l, *, env, **kw: (
            calls.update([env.get("AK_SHARD", "")]) or real(a, l, env=env, **kw)))

    def watch_inv(self):
        return patch.object(suite_times, "inventory", wraps=suite_times.inventory)

    def test_real_two_piece_shared_label_empty_piece_and_omit(self):
        cmd = _sharded('1/2) printf "PASS  tests/slow.py (120.1s)\\nPASS  shared (2.0s)\\n" ;;\n'
                       '2/2) printf "PASS  shared (3.9s)\\n" ;;')
        calls, spy = self.spy_boxed()
        samples = {"stale": "old"}
        with spy:
            ok, text = self.landing([cmd], clean_timings=samples)
        self.assertTrue(ok, text)
        self.assertEqual(calls, {"1/2": 1, "2/2": 1})
        self.assertEqual(samples, {cmd: ({"tests/slow.py": 120.1}, {"shared": (2, 5.9)}, 126.0, 2)})
        _, fake = _fake_boxed({"1/2": b"PASS  tests/a.py (1.5s)\n", "2/2": b""})
        with fake:
            self.assertTrue(self.landing([SUITE], clean_timings=samples)[0])
            self.assertEqual(samples, {SUITE: ({"tests/a.py": 1.5}, {}, 1.5, 2)})
        with fake, self.watch_inv() as inv:
            self.assertTrue(self.landing([SUITE])[0])
            inv.assert_not_called()

    def test_two_commands_prices_separate_flake_and_failed_list(self):
        old, new, flk = 'echo old "$AK_SHARD"', 'echo new "$AK_SHARD"', 'echo f "$AK_SHARD"'
        table = {
            (old, "1/2"): b"PASS  o1 (100.0s)\n", (old, "2/2"): b"PASS  o2 (80.0s)\n",
            (new, "1/2"): b"PASS  n1 (12.0s)\n", (new, "2/2"): b"PASS  n2 (10.0s)\n",
            (flk, "1/2"): (0, b"PASS  f1 (3.0s)\n", ("flaky_one",)),
            (flk, "2/2"): b"PASS  f2 (4.0s)\n", ("exit 1", ""): (1, b"", ()),
        }
        _, fake = _fake_boxed(lambda body, shard, _n: table[(body, shard)])
        samples, flaky = {}, []
        with fake:
            self.assertTrue(self.landing([old, new], clean_timings=samples)[0])
            self.assertEqual(samples, {old: ({"o1": 100.0, "o2": 80.0}, {}, 180.0, 2),
                                       new: ({"n1": 12.0, "n2": 10.0}, {}, 22.0, 2)})
            self.assertTrue(self.landing([flk, new], flaky=flaky, clean_timings=samples)[0])
            self.assertEqual((flaky, samples), (["flaky_one"],
                                                {new: ({"n1": 12.0, "n2": 10.0}, {}, 22.0, 2)}))
            samples = {"stale": "old"}
            self.assertFalse(self.landing([new, "exit 1"], clean_timings=samples)[0])
            self.assertEqual(samples, {})

    def test_unsolicited_failed_names_and_worker_names_semantics(self):
        cmd = _sharded('1/2) echo ghost >"$AK_FAILED"; printf "PASS  a (1.0s)\\n" ;;\n'
                       '2/2) printf "PASS  b (2.0s)\\n" ;;')
        calls, spy = self.spy_boxed()
        samples = {"stale": "old"}
        with spy, self.watch_inv() as inv:
            self.assertTrue(self.landing([cmd], clean_timings=samples)[0])
            inv.assert_not_called()
        self.assertEqual((calls, samples), ({"1/2": 1, "2/2": 1}, {}))
        link = _sharded('1/2) ln -sf /etc/hosts "$AK_FAILED"; printf " \\n" >"$AK_FLAKY"; '
                        'printf "PASS  a (1.0s)\\n" ;;\n2/2) printf "PASS  b (2.0s)\\n" ;;')
        self.assertTrue(self.landing([link], clean_timings=samples)[0])
        self.assertEqual(samples, {link: ({"a": 1.0, "b": 2.0}, {}, 3.0, 2)})

    def test_huge_price_failure_replay_and_busy_retry(self):
        for code, out in ((1, b"PASS  huge.py (9999.0s)\n"), (gate.SUITE_BUSY, b"")):
            calls, fake = _fake_boxed(
                lambda _b, s, n, c=code, p=out: (c, p, ()) if s == "1/2" and n == 1
                else f"PASS  ok_{s[0]} (1.0s)\n".encode())
            samples = {"stale": "old"}
            with fake, patch.object(gate, "busy_turn", return_value=0.0), self.watch_inv() as inv:
                self.assertTrue(self.landing([SUITE], clean_timings=samples)[0])
                inv.assert_not_called()
            self.assertEqual((calls, samples), ({"1/2": 2, "2/2": 1}, {}))

    def test_helper_command_and_lost_helper_piece_are_excluded(self):
        away = helper.Away("acme-box", "k1", "acme", "img", 2, 2, 410, 1, "", "main", "")
        for lost in (False, True):
            remote, samples = Counter(), {"stale": "old"}

            def limited(argv, limit, *, env, output, **_kw):
                shard = env["AK_SHARD"]
                remote[shard] += 1
                if lost and shard == "1/2":
                    return helper.LOST, "", False
                output.write(f"PASS  r_{shard[0]} (1.0s)\n".encode())
                return 0, "", False

            local, fake = _fake_boxed(lambda _b, s, _n: f"PASS  l_{s[0]} (1.0s)\n".encode())
            with (patch.object(gate, "_home_tests", return_value=False),
                  patch.object(helper, "start", return_value=(away, None)),
                  patch.object(helper, "finish"), patch.object(helper, "failed", return_value=[]),
                  patch.object(helper, "piece", side_effect=lambda t, s, c: ["fake", s]),
                  patch.object(worker, "limited", side_effect=limited), fake, self.watch_inv() as inv):
                self.assertTrue(self.landing([SUITE], clean_timings=samples)[0])
                inv.assert_not_called()
            self.assertEqual((samples, local), ({}, {"1/2": 1} if lost else {}))
            self.assertGreaterEqual(sum(remote.values()), 2)

    def test_repeated_command_and_ineligible_gates_skip_inventory(self):
        _, fake = _fake_boxed(lambda _b, s, _n: f"PASS  t_{s[0]} (1.0s)\n".encode())
        with fake, self.watch_inv() as inv:
            for cmds, kw in (([SUITE, SUITE], {}), ([SUITE], {"checked": None}),
                             ([SUITE], {"checked": (self.run_dir, None, "tip", SHA)}),
                             ([SUITE], {"blamed": False}),
                             ([SUITE], {"chosen": True, "only": ["a"]}),
                             ([SUITE], {"shard": "1/2"}), ([SUITE], {"only": ["a"]}),
                             ([SUITE], {"known": ("a",)})):
                samples = {"stale": "old"}
                self.landing(cmds, clean_timings=samples, **kw)
                self.assertEqual(samples, {})
            with (patch.object(gate, "places", return_value=0),
                  patch.object(gate, "derived_heavy_limit", return_value=1)):
                samples = {"stale": "old"}
                self.assertTrue(self.landing([SUITE], clean_timings=samples)[0])
                self.assertEqual(samples, {})
            samples = {}
            code, _, killed = gate._run_suite(
                SUITE, 30, cwd=self.root, activity=self.run_dir / "direct.log", output=BytesIO(),
                project="acme", times="", run_dir=self.run_dir, blamed=True,
                checked=(self.run_dir, None, "landing", SHA), confirmed={}, flaky=None,
                clean_timings=samples)
            self.assertEqual((code, killed, samples), (0, False, {}))
            inv.assert_not_called()

    def test_unavailable_evidence_and_stop_during_optional_read(self):
        _, bad = _fake_boxed({"1/2": b"PASS  cut (1.0s)", "2/2": b"PASS  b (2.0s)\n"})
        _, good = _fake_boxed({"1/2": b"PASS  a (1.0s)\n", "2/2": b"PASS  b (2.0s)\n"})
        samples = {"stale": "old"}
        with bad:
            self.assertTrue(self.landing([SUITE], clean_timings=samples)[0])
        with good, patch.object(suite_times, "inventory", side_effect=OSError("disk")):
            self.assertTrue(self.landing([SUITE], clean_timings=samples)[0])
        self.assertEqual(samples, {})
        real_inv = suite_times.inventory

        def stop_during_read(paths):
            with record.record(self.run_dir) as state:
                state["state"] = "stopped"
            return real_inv(paths)

        samples = {"stale": "old"}
        with (good, patch.object(suite_times, "inventory", side_effect=stop_during_read),
              self.assertRaises(record.StopRequested)):
            self.landing([SUITE], clean_timings=samples)
        self.assertEqual(samples, {})

    def test_clock_advancing_in_optional_read_keeps_ceiling_took_and_suite_cost(self):
        now, real_time, real_inv = [100.0], gate.time, suite_times.inventory
        clock = type("Clock", (), {
            "monotonic": staticmethod(lambda: now[0]),
            "__getattr__": staticmethod(lambda name: getattr(real_time, name))})()
        _, fake = _fake_boxed(lambda _b, s, _n: (
            (now.__setitem__(0, now[0] + 1.0) if s == "1/2" else None)
            or (f"PASS  t_{s[0]} (2.5s)\n".encode() if s else b"")))
        took, samples = {}, {}
        with (patch.object(gate, "time", clock), fake,
              patch.object(suite_times, "inventory",
                           side_effect=lambda p: (now.__setitem__(0, now[0] + 60.0),
                                                  real_inv(p))[1])):
            ok, text = self.landing([SUITE, "echo after"], limit=10, took=took,
                                    clean_timings=samples)
        self.assertTrue(ok, text)
        self.assertIn("$ echo after\n[exit 0]", text)
        self.assertAlmostEqual(took[SUITE][0], 1.0)
        cost = gate.read_suite_cost(gate.suite_cost(SUITE, self.root, self.run_dir)[0])
        self.assertAlmostEqual(cost["wall_seconds"], 1.0)
        self.assertEqual(samples, {SUITE: ({"t_1": 2.5, "t_2": 2.5}, {}, 5.0, 2)})


if __name__ == "__main__":
    unittest.main()
