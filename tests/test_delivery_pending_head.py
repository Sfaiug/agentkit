"""An unconfirmed delivery cannot earn live proof, handback, or rollback from another PR revision.

Offline: `HealthAfterMerge` with temporary Git, history, fake seats, and `fixtures.clock.Clock`.
"""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from fixtures.clock import Clock
from test_health_after_merge import NOW, PR, HealthAfterMerge
from agentkit import history, record, watch

FULL_FIELDS = ("pr", "view", PR, "--json", "mergeCommit,state,headRefOid,baseRefName")
LEGACY_FIELDS = ("pr", "view", PR, "--json", "mergeCommit")


class PendingHead(HealthAfterMerge):
    def setUp(self):
        super().setUp()
        self.views = []

    def github(self, cwd, *args, **_kw):
        if args[:2] == ("pr", "view"):
            return self.views.pop(0) if self.views else (None, "no view queued")
        return super().github(cwd, *args, **_kw)

    def pending(self, health="exit 0", deployed="exit 0", delivery=True, target="origin/main",
                name="run-a", age=600, pr=PR, recorded=False):
        """A merged receipt without `merge_sha`, recording `delivery_sha` unless legacy."""
        sha = self.declare(health, deployed)
        directory = self.merged(sha, name=name, age=age)
        with record.record(directory) as current:
            current.pop("merge_sha")
            current.update(pr=pr, target=target,
                           **(watch.merge_record(self.repo, sha) if recorded else {}))
            if delivery:
                current["delivery_sha"] = sha
        return directory, sha

    def match(self, oid, head, base="main", state="MERGED"):
        return {"mergeCommit": {"oid": oid}, "state": state,
                "headRefOid": head, "baseRefName": base}, ""

    def assert_unconfirmed(self, directory):
        st, row = record.read_state(directory), history.get(directory.name)
        for key in ("merge_sha", "live_at", "deployed_at", "deployed_passed", "health_failures"):
            self.assertNotIn(key, st)
        self.assertEqual((row["merge_sha"], row["live_at"], row["broke_after_merge"]), (None, None, ""))

    def test_after_merge_sha_reads_matching_unconfirmed_legacy_and_confirmed(self):
        delivery, merged, other = "a" * 40, "b" * 40, "c" * 40
        state = {"pr": PR, "delivery_sha": delivery, "target": "origin/main"}
        good = self.match(merged, delivery)[0]
        self.views = [(good, "")]
        self.assertEqual(watch.after_merge_sha(PR, state, self.logs.append), merged)
        self.assertEqual(self.api.call_args.args[1:], FULL_FIELDS)

        bad = [
            ("changed head", self.match(merged, other)),
            ("wrong target", self.match(merged, delivery, base="release")),
            ("open", self.match(merged, delivery, state="OPEN")),
            ("closed", self.match(merged, delivery, state="CLOSED")),
            ("null commit", ({**good, "mergeCommit": None}, "")),
            ("empty commit", self.match("   ", delivery)),
            ("symbolic ref", self.match("HEAD", delivery)),
            ("abbreviated oid", self.match(merged[:12], delivery)),
            ("null oid", self.match("0" * 40, delivery)),
            *((f"missing {field}", ({k: v for k, v in good.items() if k != field}, ""))
              for field in ("state", "headRefOid", "baseRefName", "mergeCommit")),
            ("gh error", (None, "GitHub unavailable")),
            ("non-dict", (["bad"], "")),
            ("bad commit shape", ({**good, "mergeCommit": merged}, "")),
            ("non-str oid", ({**good, "mergeCommit": {"oid": 7}}, "")),
        ]
        for label, reply in bad:
            with self.subTest(label=label):
                self.api.reset_mock()
                self.views = [reply]
                self.assertIsNone(watch.after_merge_sha(PR, state, self.logs.append))
                self.assertEqual(self.api.call_count, 1)
                self.assertEqual(self.api.call_args.args[1:], FULL_FIELDS)

        for target in ("release", "@"):
            scoped = {**state, "target": f"origin/{target}"}
            self.views = [self.match(merged, delivery, base="main"), self.match(merged, delivery, base=target)]
            self.assertIsNone(watch.after_merge_sha(PR, scoped, self.logs.append))
            self.assertEqual(watch.after_merge_sha(PR, scoped, self.logs.append), merged)

        self.api.reset_mock()
        self.views = [({"mergeCommit": {"oid": merged}}, "")]
        self.assertEqual(watch.after_merge_sha(PR, {"pr": PR}, self.logs.append), merged)
        self.assertEqual(self.api.call_args.args[1:], LEGACY_FIELDS)

        self.api.reset_mock()
        confirmed = {**state, "merge_sha": merged}
        self.assertEqual(watch.after_merge_sha(PR, confirmed, self.logs.append), merged)
        self.api.assert_not_called()

    def test_tick_withholds_unconfirmed_revisions_until_exact_match(self):
        directory, delivery = self.pending()
        other_merge, real_merge = "1" * 40, "2" * 40
        self.views = [
            self.match(other_merge, "9" * 40),
            self.match(other_merge, delivery, base="release"),
            ({"mergeCommit": {"oid": other_merge}, "state": "MERGED",
              "headRefOid": delivery}, ""),
            self.match(other_merge, delivery, state="OPEN"),
            self.match("HEAD", delivery),
            self.match(real_merge[:12], delivery),
            self.match("0" * 40, delivery),
            self.match(real_merge, delivery),
        ]
        for offset in (0, 60, 120, 180, 240, 300, 360):
            self.tick(NOW + offset)
            self.probes.assert_not_called()
            self.assert_unconfirmed(directory)
            self.assertEqual(self.lines, [])
            self.launch.assert_not_called()
        self.assertEqual([call.args[1:] for call in self.api.call_args_list], [FULL_FIELDS] * 7)

        self.tick(NOW + 420)
        st = record.read_state(directory)
        row = history.get(directory.name)
        self.assertEqual((st["merge_sha"], st["live_at"], st["deployed_at"], st["deployed_passed"]),
                         (real_merge, NOW + 420, NOW + 420, True))
        self.assertEqual((row["merge_sha"], row["live_at"]), (real_merge, NOW + 420))
        self.assertEqual([call.args[1:3] for call in self.probes.call_args_list],
                         [(real_merge, "exit 0"), (real_merge, "exit 0")])
        self.assertEqual(self.api.call_count, 8)

        self.tick(NOW + 480)
        self.assertEqual(self.api.call_count, 8)   # confirmed merge_sha needs no extra remote call

    def test_dry_run_respects_pending_and_matching_deliveries(self):
        directory, delivery = self.pending(deployed=None)
        before = record.read_state(directory)
        self.views = [self.match("1" * 40, "9" * 40), self.match("2" * 40, delivery)]
        for offset, expected_log in ((0, False), (60, True)):
            self.tick(NOW + offset, dry_run=True)
            self.probes.assert_not_called()
            self.assertEqual(record.read_state(directory), before)
            self.assert_unconfirmed(directory)
            self.assertEqual(any("would check" in line for line in self.logs), expected_log)

    def test_unconfirmed_revision_earns_no_handback_or_rollback(self):
        directory, delivery = self.pending(health="exit 1", deployed="exit 0", recorded=True)
        (self.repo / "other.txt").write_text("other revision\n")
        self.git("add", "other.txt")
        other_merge = self.declare("exit 1", "exit 0")
        self.views = [self.match(other_merge, "9" * 40)] * 2 + [self.match(other_merge, delivery, base="release")] * 2
        for offset in (0, 151, 302, watch.AFTER_MERGE_WINDOW + 1):
            self.tick(NOW + offset)
        self.probes.assert_not_called()
        self.launch.assert_not_called()
        self.assertEqual((self.lines, self.state["after_merge"]), ([], {}))
        self.assert_unconfirmed(directory)

    def test_unconfirmed_newer_release_does_not_suppress_confirmed_main_handback(self):
        for with_commit in (True, False):
            with self.subTest(with_commit=with_commit):
                self.setUp()
                self.merged(self.declare("exit 1"), age=watch.AFTER_MERGE_WINDOW - 1)
                pending, head = self.pending(health="echo health unavailable; exit 1", deployed="exit 1",
                                             name="run-b", age=watch.AFTER_MERGE_WINDOW - 2, pr=PR[:-1] + "8", recorded=True)
                self.git("commit", "--allow-empty", "-qm", "Merge to release")
                reply = (self.match(self.git("rev-parse", "HEAD"), head, base="release") if with_commit
                         else ({"state": "MERGED", "headRefOid": head, "baseRefName": "release", "mergeCommit": None}, ""))
                self.views = [reply] * 5
                for elapsed in (0, 1, 2, 60, watch.AFTER_MERGE_WINDOW + 5):
                    self.tick(NOW + elapsed)
                self.assertEqual((len(self.lines), history.get("run-a")["broke_after_merge"]), (1, "health"))
                self.assertIn(PR, self.lines[0][1])
                self.assert_unconfirmed(pending)

    def test_late_confirmation_opens_deployment_window(self):
        directory, head = self.pending(age=watch.AFTER_MERGE_WINDOW - 1, recorded=True)
        self.git("commit", "--allow-empty", "-qm", "Merge queued delivery")
        merged = self.git("rev-parse", "HEAD")
        self.views = [({"state": "OPEN", "headRefOid": head, "baseRefName": "main",
                        "mergeCommit": None}, ""), self.match(merged, head)]
        for offset in (0, 60, 120):
            self.tick(NOW + offset)
            if offset == 0:
                self.probes.assert_not_called()
        st, row = record.read_state(directory), history.get(directory.name)
        self.assertEqual((self.api.call_count, st["merge_sha"], st["deployed_at"], st["live_at"],
                          row["merge_sha"], row["live_at"]),
                         (2, merged, NOW + 60, NOW + 120, merged, NOW + 120))

    def test_unreadable_or_malformed_lookup_waits_and_keeps_active_episode(self):
        faults = (
            ("timeout", lambda _oid, _head: (None, "gh timed out")),
            ("abbreviated head", lambda oid, head: self.match(oid, head[:12])),
            ("invalid base", lambda oid, head: self.match(oid, head, base="main ")),
        )
        for label, bad in faults:
            for newer_health, notified_first in (("exit 0", False), ("echo outage; exit 1", True)):
                with self.subTest(label=label, notified_first=notified_first):
                    self.setUp()
                    old = self.merged(self.declare("echo older; exit 1"), age=watch.AFTER_MERGE_WINDOW - 1)
                    self.tick(NOW)
                    if notified_first:
                        self.tick(NOW + 1)
                    new, head = self.pending(health=newer_health, deployed=None, name="run-b",
                                             age=-2 if notified_first else 0, pr=PR[:-1] + "8", recorded=True)
                    self.git("commit", "--allow-empty", "-qm", "Merge queued delivery")
                    merged = self.git("rev-parse", "HEAD")
                    self.views = [bad(merged, head), self.match(merged, head)]
                    t = NOW + (2 if notified_first else 1)
                    self.tick(t)
                    self.assertIsNone(record.read_state(new).get("merge_sha"))
                    self.tick(t + 60)
                    if notified_first:
                        self.tick(t + watch.AFTER_MERGE_WINDOW)
                        self.assertEqual((len(self.lines), history.get(new.name)["broke_after_merge"]), (1, ""))
                    else:
                        self.assertEqual(record.read_state(new)["live_at"], t + 60)
                        self.assertEqual((self.lines, history.get(old.name)["broke_after_merge"]), ([], ""))

    def test_follower_shared_read_waits_for_exact_match_before_probing(self):
        directory, delivery = self.pending(health="exit 0", deployed=None)
        with record.record(directory) as current:
            current.update(health={"command": "exit 0"}, finished_at=NOW)
        real_merge, slept = "2" * 40, []
        self.views = [self.match("1" * 40, "9" * 40), self.match(real_merge, delivery)]
        clock = Clock(lambda seconds: (slept.append(seconds), setattr(self, "now", self.now + seconds)))
        clock.time = lambda: self.now
        with patch.object(watch, "time", clock):
            self.assertEqual(watch.follow_live(directory), 0)
        self.assertEqual(slept, [watch.LIVE_INTERVAL])
        self.assertEqual([call.args[1:] for call in self.api.call_args_list], [FULL_FIELDS] * 2)
        self.assertEqual((self.probes.call_count, self.probes.call_args.args[1]), (1, real_merge))
        st, row = record.read_state(directory), history.get(directory.name)
        self.assertEqual((st["merge_sha"], st["live_at"], row["merge_sha"], row["live_at"]),
                         (real_merge, NOW + watch.LIVE_INTERVAL) * 2)

    def test_legacy_receipt_without_delivery_sha_retains_old_lookup(self):
        directory, sha = self.pending(health="exit 0", deployed=None, delivery=False)
        self.views = [({"mergeCommit": {"oid": sha}}, "")]
        self.tick()
        st = record.read_state(directory)
        self.assertEqual((self.api.call_args.args[1:], self.probes.call_count,
                          st["merge_sha"], st["live_at"], history.get(directory.name)["live_at"]),
                         (LEGACY_FIELDS, 1, sha, NOW, NOW))


def load_tests(loader, tests, pattern):
    """Only this file's own cases: `HealthAfterMerge`'s run from their own file."""
    return unittest.TestSuite(PendingHead(name) for name in loader.getTestCaseNames(PendingHead)
                              if name in vars(PendingHead))


if __name__ == "__main__":
    unittest.main()
