"""A receipt keeps its launch limits and its spent reviews through damage to other fields."""

from itertools import product
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, gate, parsed, record, run, transitions, turns


class SavedPolicy(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(parsed, "FRESH", 0))
        self.host = config.HOME / config.CONFIG_NAME
        self.host.write_text("review_rounds = 0\nextra_rounds = 0\nrescope_findings = 0\n")
        self.defaults = config.host_policy({})

    def receipt(self, name, **fields):
        directory = config.RUNS / name
        directory.mkdir()
        path = directory / "run.json"
        data = json.dumps({"run_id": name, **fields}).encode()
        path.write_bytes(data)
        stamp = path.stat().st_mtime_ns
        self.addCleanup(lambda: self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns),
                                                 (data, stamp)))
        return directory

    def test_only_absent_null_and_empty_policies_inherit_the_first_host_limits(self):
        old = [self.receipt("absent"), self.receipt("null", policy=None), self.receipt("empty", policy={})]
        saved = self.receipt("saved", policy={"review_rounds": 2})
        for rounds in (1, 3, 7, 0, 5):
            self.host.write_text(f'review_rounds = {rounds}\nexecutor_lines = "no limit"\n'
                                 'orchestrator_lines = "no limit"\nextra_rounds = 0\nrescope_findings = 0\n')
            expected = dict(self.defaults, review_rounds=rounds, executor_lines="no limit",
                            orchestrator_lines="no limit")
            for shared in (False, True):
                for directory in old:
                    state = record.read_state(directory, shared=shared)
                    self.assertEqual(record.policy_of(state), expected)
                    self.assertFalse(record.review_off(state))
                self.assertEqual(record.policy_of(record.read_state(saved, shared=shared)),
                                 dict(self.defaults, review_rounds=2))

    def test_launch_numbers_round_trip_including_hex_and_unlimited_lines(self):
        huge = 1 << 20000
        for rounds, executor, orchestrator, extra in product(
                (0, 1, 3, 7, huge), (0, 120, huge, "no limit"), (1, 50, huge, "no limit"), (0, 2, huge)):
            policy = dict(review_rounds=rounds, executor_lines=executor, orchestrator_lines=orchestrator,
                          extra_rounds=extra, rescope_findings=huge)
            state = {"policy": policy.copy()}
            record.record_limits(state)
            self.assertEqual(record.policy_of(state), policy)
            self.assertEqual(record.review_off(state), rounds == 0)
        legacy = self.receipt("legacy", policy={"rounds": 2, "review_lines": hex(huge), "seat_lines": 0})
        self.assertEqual(record.kept_policy(record.read_state(legacy, shared=True)),
                         {"review_rounds": 2, "executor_lines": huge, "orchestrator_lines": 0})

    def test_readable_current_limits_win_and_legacy_limits_cover_damaged_ones(self):
        legacy = dict(rounds=1, review_lines="no limit", seat_lines=80, extra_rounds=0)
        current = dict(review_rounds=0, executor_lines="0x40", orchestrator_lines="no limit")
        damaged = dict(review_rounds=False, executor_lines="0x", orchestrator_lines=[])
        recovered = dict(review_rounds=1, executor_lines="no limit", orchestrator_lines=80, extra_rounds=0)
        mixed = {**damaged, **legacy, "review_lines": "0x80", "review_rounds": 0}
        for name, policy, expected in (("current", {**current, **legacy}, dict(current, extra_rounds=0)),
                                       ("legacy", {**legacy, **damaged}, recovered),
                                       ("mixed", mixed, dict(recovered, review_rounds=0, executor_lines="0x80"))):
            with self.subTest(name):
                directory = self.receipt(name, policy=policy)
                self.assertEqual(record.read_state(directory, shared=True)["policy"], expected)
                saved = self.ended(f"saved-{name}", policy=policy)
                self.assertEqual(json.loads((saved / "run.json").read_text())["policy"], expected)

    def test_compact_and_shared_reads_keep_holders_without_renaming_a_non_dictionary(self):
        repo = self.root / "acme"
        policies = [True, 7, ["rounds"], "rounds", False, 0, [], ""]
        holders = [self.receipt(str(n), state="running", repo=str(repo), branch=f"ak/task-{n}",
                                policy=value, reviewers=["astra"], **record.process_owner())
                   for n, value in enumerate(policies)]
        branches = {f"ak/task-{d.name}" for d in holders}
        with patch.object(config, "rename_policy", side_effect=AssertionError):
            self.assertEqual(record.branches(repo), branches)
            self.assertEqual([s["policy"] for s in gate._holders({})], policies)
            self.assertEqual(record.branches(repo), branches)
            for directory, policy in zip(holders, policies):
                state = record.read_state(directory)
                self.assertEqual(state["reviewers"], ["astra"])
                self.assertEqual(record.policy_of(state), self.defaults)
                record.record_limits(state)
                self.assertEqual(state["policy"], policy)

    def test_unreadable_values_drop_individually(self):
        good = dict(review_rounds=4, executor_lines="no limit", orchestrator_lines=0,
                    extra_rounds=1, rescope_findings=8)
        damaged = (True, False, -1, 1.5, 0.0, None, [], {}, "3", "0x", "0xzz", "")
        for key, bad, rounds in product(good, damaged, (0, 4)):
            with self.subTest(key=key, bad=bad, rounds=rounds):
                kept = dict(good, review_rounds=rounds)
                del kept[key]
                state = {"policy": {**kept, key: bad}}
                self.assertEqual(record.kept_policy(state), kept)
                self.assertEqual(record.policy_of(state), {**self.defaults, **kept})
                self.assertEqual(record.review_off(state), kept.get("review_rounds") == 0)
                self.assertTrue(record.review_off(dict(state, reviewers=[])))

    def test_failures_still_exhaust_the_change_even_on_a_host_with_review_off(self):
        cases = [(3, {"review_rounds": False}), (3, {"executor_lines": "0x"}),
                 (3, {"review_rounds": "no limit"}), (3, ["rounds"]),
                 (3, {"review_rounds": 3, "executor_lines": "0x", "extra_rounds": {}}),
                 (1, {"review_rounds": 1, "extra_rounds": 0}),
                 (1, {"rounds": 1, "review_rounds": False, "extra_rounds": 0})]
        for n, (budget, policy) in enumerate(cases):
            with self.subTest(policy=policy):
                url = f"https://github.com/acme/api/pull/{n + 1}"
                failure = {"round": 1, "verdict": "FAIL", "finding_count": 1}
                if budget == 3:
                    self.receipt(f"past-{n}", state="fail", pr=url, policy={"review_rounds": False},
                                 round_summaries=[failure, dict(failure, round=2)])
                here = self.receipt(f"here-{n}", state="running", review_pr=url, own_pr=True,
                                    own_pr_wait="head", reviewers=["astra"], policy=policy,
                                    round_summaries=[failure])
                state = record.read_state(here, shared=True)
                self.assertEqual(transitions.rounds_spent_elsewhere(pr=url), (budget, 2 if budget == 3 else 1))
                lp = SimpleNamespace(state=state, run_dir=here, rnd=1, rounds=budget, log=lambda _: None)
                if budget == 1:
                    self.assertFalse(transitions.round_allowed(lp))
                else:
                    with self.assertRaisesRegex(turns.Blocked, "3 review rounds spent"):
                        transitions.round_allowed(lp)
                left, why = run.own_pr_budget(url, here, own=1)
                self.assertEqual(left, 0)
                self.assertIn(f"{budget} review rounds spent", why)


if __name__ == "__main__":
    unittest.main()
