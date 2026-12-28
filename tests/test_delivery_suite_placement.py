"""A late helper earns its first piece before the places already pulling can clear the queue.
Hold local turns at a known share until the real helper dispatch declines or runs the
waiting pieces. The fake ssh records whether the helper got as far as preparing the tree.
"""

from contextlib import closing, ExitStack
import io
import sqlite3
import subprocess
import threading
import unittest
from unittest.mock import patch

import test_suite_helper as fixture
from agentkit import config, gate, gitcall, helper, history, worker

MAC = "acme-mac"
SUITE = fixture.SUITE


class SuitePlacement(unittest.TestCase):
    def setUp(self):
        fixture.SuiteHelper.setUp(self)
        # 20 seconds in halves is 10 seconds in the four pieces this suite will run.
        self.observed(history.machine_name(), 20, split=2)

    def observed(self, place, seconds, prepare=None, *, split=8, runs=3, repo=None):
        _, project = gitcall.repository_ids(repo or self.repo)
        history.start_run(place, repo=repo or self.repo)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.executemany(
                "INSERT INTO checks (run_id, tree, kind, command, place, requested_at, "
                "started_at, finished_at, exit, rerun, narrow, prepare_seconds, repository_id, split_id) "
                "VALUES (?, ?, 'landing', ?, ?, 1, 1000, ?, 0, 0, 0, ?, ?, ?)",
                [(place, str(tree), f"AK_SHARD={k}/{split} {SUITE}", place, 1000 + seconds,
                  prepare if k == 1 else None, project, f"{place}-{tree}")
                 for tree in range(runs) for k in range(1, split + 1)])
        history.finish_run(place, final_state="pass")

    def turn(self, *_args, wait=True, **_kw):
        if wait:
            self.turns.append(True)
            files = ExitStack()
            slots = [files.enter_context((self.root / f"slot-{i}").open("a"))
                     for i in range(self.slots)]
            return gate._GateHold(files, slots, pieces=2)

    def dispatch(self, waiting=1, slots=1):
        self.slots = slots
        ready, release = threading.Event(), threading.Event()
        here, there, offered = [], [], []
        send = helper.start

        def start(*args, **kwargs):
            if not self.turns or offered:
                return None, "busy"
            ready.wait(10)
            offered.append(True)
            away, why = send(*args, **kwargs)
            if not away:
                release.set()
            return away, why

        def local(*_args, env, **_kw):
            here.append(env["AK_SHARD"])
            if len(here) == 4 - waiting:
                ready.set()
            if len(here) > 4 - waiting - slots:
                self.assertTrue(release.wait(10))
            return 0, "", False

        def remote(*_args, env, **_kw):
            there.append(env["AK_SHARD"])
            if len(there) == waiting:
                release.set()
            return 0, "", False

        with patch.object(gate, "GATE_POLL", 0.01), patch.object(helper, "start", start), \
                patch.object(worker, "boxed", local), patch.object(worker, "limited", remote), \
                gate.gate_turn(None, self.root / "live.log", None, SUITE, self.repo):
            code, text, killed = gate.run_suite(SUITE, 30, cwd=self.repo,
                                                activity=self.root / "live.log", output=io.BytesIO())
            if there:    # the next command in this turn can still use the joined helper
                self.assertNotIn("finish", (self.fake / "calls").read_text().split())
        self.assertEqual((code, killed, offered), (0, False, [True]), text)
        self.assertEqual(sorted(here + there), [f"{k}/4" for k in range(1, 5)])
        calls = (self.fake / "calls").read_text().split()
        self.assertEqual((calls.count("prepare"), calls.count("finish")), (1, 1) if there else (0, 0))
        return len(there)

    def test_a_faster_piece_can_take_the_tail_even_after_preparation(self):
        self.observed(MAC, 3, 3)    # 6 + 3 seconds
        self.assertEqual(self.dispatch(), 1)

    def test_preparing_would_put_the_first_piece_past_the_tail(self):
        self.observed(MAC, 4, 3)    # 8 + 3 seconds
        self.assertEqual(self.dispatch(), 0)
        self.assertEqual((self.fake / "calls").read_text().split(), ["probe"])

    def test_a_slower_machine_can_still_shorten_a_long_queue(self):
        self.observed(MAC, 9, 3)    # 18 + 3 seconds against three pieces of 10
        self.assertEqual(self.dispatch(waiting=3), 3)

    def test_two_places_drain_two_waiting_pieces_together(self):
        self.observed(MAC, 4, 3)
        self.assertEqual(self.dispatch(waiting=2, slots=2), 0)

    def test_a_slow_machine_leaves_the_offer_to_the_next_that_takes_tests(self):
        (config.HOME / config.CONFIG_NAME).write_text(
            '[machines.acme-mac]\n[machines.acme-turn]\nwork = ["turns"]\n[machines.acme-linux]\n')
        self.observed(MAC, 30, 60)
        self.observed("acme-linux", 3, 3)
        with patch.object(helper, "_known", wraps=helper._known) as sent:
            self.assertEqual(self.dispatch(), 1)
        self.assertEqual([call.args[0] for call in sent.call_args_list], ["acme-linux"])

    def test_with_home_tests_off_a_fallback_turn_here_never_refuses_a_helper(self):
        (config.HOME / config.CONFIG_NAME).write_text('work = ["turns"]\nsuite_helper = "acme-mac"\n')
        self.observed(MAC, 30, 60)
        self.assertEqual(self.dispatch(), 1)

    def test_an_unknown_helper_still_joins(self):
        self.assertEqual(self.dispatch(), 1)

    def test_another_repository_of_the_same_name_cannot_turn_a_helper_away(self):
        other = self.root / "other" / self.repo.name
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        self.observed(MAC, 30, 60, repo=other)
        self.assertEqual(self.dispatch(), 1)

    def test_sibling_git_directories_keep_separate_timings(self):
        other = self.root / "other"
        for checkout in (self.repo, other):
            subprocess.run(["git", "init", "-q", "--separate-git-dir",
                            self.root / f"{checkout.name}.git", checkout], check=True)
        self.observed(history.machine_name(), 20, split=2)
        self.observed(MAC, 30, 60, repo=other)
        self.assertEqual(self.dispatch(), 1)

    def test_separate_git_directory_preserves_the_helper_memory_key(self):
        # A Git directory under the same parent has always used the same VM memory floor.
        key = gitcall.repository_id(self.repo)
        (config.STATE / f"helper-memory-{key}").write_text("8192\n")
        subprocess.run([*self.git, "init", "-q", "--separate-git-dir", self.repo / "acme.git"],
                       check=True)
        clone = self.root / "check"
        gitcall.clone_borrowing(self.repo, clone)
        for checkout in (self.repo, clone):
            self.assertEqual(helper._least(gitcall.repository_id(checkout)), 8192)
        self.observed(history.machine_name(), 20, split=2, repo=clone)
        self.observed(MAC, 30, 60, repo=clone)
        self.assertEqual(self.dispatch(), 0)

    def test_a_retry_on_the_same_commit_cannot_complete_an_interrupted_split(self):
        self.observed(MAC, 30, 60)
        # The last share is the only one the second attempt ran for the first time.
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("UPDATE checks SET split_id=split_id||'-again' WHERE place=? "
                       "AND command LIKE 'AK_SHARD=8/8 %'", (MAC,))
        self.assertEqual(self.dispatch(), 1)

    def test_the_remaining_vm_cannot_drain_a_piece_its_helper_lost(self):
        queue = gate._Pieces(range(2))
        queue.there = 2
        there = helper.Away(MAC, "first", *[None] * 9)
        offer = "acme-linux", {MAC: 10, "acme-linux": 15}, {"acme-linux": 5}
        index, turn, _ = queue.next(lambda: False, there)
        self.assertFalse(queue.useful(*offer))
        queue.next(lambda: False, there)
        queue.done(index, helper.LOST, turn, there)
        self.assertTrue(queue.useful(*offer))
        self.assertFalse(queue.useful(MAC, {}, {}))

    def test_home_can_take_the_lost_piece_while_the_remaining_vm_takes_the_next(self):
        queue = gate._Pieces(range(4))
        queue.there = 2
        there = helper.Away(MAC, "first", *[None] * 9)
        index, turn, _ = queue.next(lambda: False, there)
        queue.next(lambda: False, there)
        queue.next(lambda: False, None)
        queue.done(index, helper.LOST, turn, there)
        home, extra = history.machine_name(), "acme-linux"
        times = {home: 12, MAC: 11, extra: 15}
        self.assertFalse(queue.useful(extra, times, {extra: 7}))
        unknown = {home: 12, extra: 15}
        self.assertTrue(queue.useful(extra, unknown, {extra: 7}))
        # Even with time for two pieces, the VM cannot cover the one only home can take.
        times[home], times[MAC] = 24, 10
        self.assertTrue(queue.useful(extra, times, {extra: 7}))
        self.assertEqual(queue.waiting, [0, 3])
        queue.done(1, False, True, there)
        queue.next(lambda: False, there)
        # With only the lost piece waiting, the VM's missing time no longer matters.
        self.assertFalse(queue.useful(extra, unknown, {extra: 7}))

    def test_one_preparation_does_not_count_once_per_piece(self):
        self.observed(MAC, 30, 60, runs=1)
        self.assertEqual(self.dispatch(), 1)

    def test_only_complete_green_first_passes_of_this_suite_and_project_count(self):
        self.observed(MAC, 30, 60, runs=7)
        with closing(sqlite3.connect(history.path())) as db, db:
            for tree, change in enumerate(("exit=1", "finished_at=NULL", "narrow=1", "rerun=1",
                                            "command=command||' other'",
                                            "command=replace(command, '1/8 ', '9/8 ')")):
                db.execute(f"UPDATE checks SET {change} WHERE tree=? AND place=?", (tree, MAC))
            db.execute("DELETE FROM checks WHERE place=? AND tree='6' AND prepare_seconds IS NOT NULL",
                       (MAC,))
            db.execute("UPDATE runs SET final_state='stopped' WHERE run_id=?", (history.machine_name(),))
        self.assertEqual(history.suite_pace(gitcall.repository_id(self.repo), SUITE, 4), ({}, {}))

    def test_a_helper_alone_records_one_preparation_apart_from_wait_and_execution(self):
        self.observed(MAC, 30, 60)
        history.start_run("fix-api", repo=self.repo)
        log = self.root / "live.log"
        with patch.object(helper, "room", return_value=((1, 2, 820, 1), "")), \
                patch.object(helper, "time", **{"monotonic.side_effect": (100, 103)}), \
                patch.object(history, "time") as clock, \
                patch.object(worker, "limited", return_value=(0, "", False)), \
                gate.gate_turn(None, log, None, SUITE, self.repo):
            clock.time.side_effect = (200, 205, 205, 210, 210, 215, 215, 220)
            for _ in range(2):
                code, text, killed = gate.run_suite(
                    SUITE, 30, cwd=self.repo, activity=log, output=io.BytesIO(),
                    checked=(config.RUNS / "fix-api", None, "landing", "tree"), asked=1)
                self.assertEqual((code, killed, self.turns), (0, False, []), text)
        with closing(sqlite3.connect(history.path())) as db:
            rows = db.execute(
                "SELECT place, prepare_seconds, finished_at-started_at FROM checks "
                "WHERE run_id='fix-api' ORDER BY rowid").fetchall()
            splits = db.execute("SELECT COUNT(DISTINCT split_id), COUNT(*) FROM checks "
                                "WHERE run_id='fix-api' AND repository_id=?",
                                (gitcall.repository_id(self.repo),)).fetchone()
        self.assertEqual(splits, (2, 4))
        self.assertEqual(rows, [(MAC, 3, 5)] + [(MAC, None, 5)] * 3)

    def test_a_red_piece_keeps_its_cost_and_a_lost_piece_gets_only_the_retry_cost(self):
        history.start_run("fix-api", repo=self.repo)
        first = helper.Away(MAC, "first", "acme", "img", 1, 2, 820, 1, "", "main", "")
        second = first._replace(alias="acme-linux", key="second")
        parcels = iter((first, second))

        def start(*_args, trees, useful=None, **_kw):
            tree = next(parcels)
            self.assertTrue(not useful or useful(tree.alias))
            trees[tree.alias] = tree
            return tree, ""

        results = [(1, "", False), (helper.LOST, "", False), (0, "", False)]
        replies = {"first": {"1/2": (1.5, 77), "2/2": (99, 99)},
                   "second": {"1/2": (99, 99), "2/2": (2.5, 80)}}

        def turn(*_args, elsewhere=None, **_kw):
            if elsewhere:
                elsewhere()    # the other machine takes the lost piece

        with patch.object(gate, "_acquire_gate_turn", turn), \
                patch.object(helper, "_takers", return_value=[MAC, second.alias]), \
                patch.object(helper, "start", start), \
                patch.object(helper, "finish", side_effect=lambda tree, **_kw: replies[tree.key]), \
                patch.object(worker, "limited", side_effect=results), \
                patch.object(worker, "boxed", return_value=(0, "", False)):
            code, text, killed = gate.run_suite(
                SUITE, 30, cwd=self.repo, activity=self.root / "live.log", output=io.BytesIO(),
                checked=(config.RUNS / "fix-api", None, "landing", "tree"))
        self.assertEqual((code, killed), (0, False), text)
        with closing(sqlite3.connect(history.path())) as db:
            rows = db.execute("SELECT place, exit, helper_cpu_seconds, helper_peak_mb FROM checks "
                              "WHERE run_id='fix-api' ORDER BY rowid").fetchall()
        self.assertEqual(rows, [(MAC, 1, 1.5, 77), (MAC, helper.LOST, None, None),
                                (second.alias, 0, 2.5, 80), (history.machine_name(), 0, None, None)])

    def test_each_shard_s_receipt_must_match_its_own_vm_on_a_shared_tree(self):
        history.start_run("fix-api", repo=self.repo)
        log, large = self.root / "live.log", SUITE + " # large"
        gate.write_suite_cost(gate.suite_cost(large, self.repo, None)[0], {"cpus": 4, "mem_mb": 1600})
        # 2/2 claims the later command's limit.
        reply = (f"finish) echo 1-2 1500000 1 {3200 << 20}; echo 2-2 9900000 1 {820 << 20}; "
                 f"echo 1-6 2500000 1 {820 << 20} ;;")
        (self.fake / "ssh").write_text(fixture.FAKE_SSH.replace("esac", reply + "\nesac"))
        with patch.object(worker, "limited", return_value=(0, "", False)), \
                gate.gate_turn(None, log, None, large, self.repo):
            for command in (large, SUITE):
                code, text, killed = gate.run_suite(
                    command, 30, cwd=self.repo, activity=log, output=io.BytesIO(),
                    checked=(config.RUNS / "fix-api", None, "landing", "tree"))
                self.assertEqual((code, killed), (0, False), text)
        with closing(sqlite3.connect(history.path())) as db:
            rows = db.execute("SELECT command, helper_cpu_seconds FROM checks WHERE "
                              "run_id='fix-api' AND helper_cpu_seconds IS NOT NULL").fetchall()
        self.assertCountEqual(rows, [(f"AK_SHARD=1/2 {large}", 1.5), (f"AK_SHARD=1/6 {SUITE}", 2.5)])

    def test_even_an_unrecorded_command_makes_a_reused_shard_ambiguous(self):
        history.start_run("fix-api", repo=self.repo)
        log = self.root / "live.log"
        checked = config.RUNS / "fix-api", None, "landing", "tree"

        def run(command, check):
            code, text, killed = gate.run_suite(command, 30, cwd=self.repo, activity=log,
                                                output=io.BytesIO(), checked=check)
            self.assertEqual((code, killed), (0, False), text)

        with patch.object(helper, "room", return_value=((1, 2, 820, 1), "")), \
                patch.object(worker, "limited", return_value=(0, "", False)), \
                patch.object(helper, "finish", return_value={"1/2": (3.125, 77), "2/2": (5.625, 80)}):
            with gate.gate_turn(None, log, None, SUITE, self.repo):
                run(SUITE, checked)
                run(SUITE + " # other", None)
            run(SUITE, checked)    # same commit and helper, fresh parcel
        with closing(sqlite3.connect(history.path())) as db:
            rows = db.execute("SELECT helper_cpu_seconds, helper_peak_mb FROM checks "
                              "WHERE run_id='fix-api' ORDER BY rowid").fetchall()
        self.assertEqual(rows, [(None, None), (None, None), (3.125, 77), (5.625, 80)])


if __name__ == "__main__":
    unittest.main()
