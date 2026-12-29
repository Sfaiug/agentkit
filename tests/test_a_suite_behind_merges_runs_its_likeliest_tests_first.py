"""A suite behind merges runs its likeliest tests first, then the whole suite on the same tip.

Offline: real Git, shell suites and history.db in an acme sandbox, with fake wakes and launches.
"""

from contextlib import ExitStack
import shlex
import unittest
from unittest.mock import patch

import test_a_merge_without_the_whole_suite_is_proven_behind_it as behind_test
import test_lander as fixture
from test_landing_red_on_the_tip_pauses import NAMING
from agentkit import config, gate, history, land, record, round_tests, run, suite_times

SUITE = NAMING.replace('[ -f "$t" ] || continue',
                       '[ -f "$t" ] || { echo "$t" >> "${AK_NOT_THERE:-/dev/null}"; continue; }')
TIMES = {"test_sums.sh": 5.0, "test_tax.sh": 5.0, "test_ship.sh": 6.0, "test_pad.sh": 64.0}
WAIT = 'i=0; while [ ! -f {p} ] && [ "$i" -lt 100 ]; do sleep 0.05; i=$((i+1)); done'


class SuiteBehindRunsLikeliestFirst(fixture.LanderFixture, unittest.TestCase):
    setUp = behind_test.ProvenBehind.setUp
    prepare = behind_test.ProvenBehind.prepare
    member = behind_test.ProvenBehind.member
    delivering = behind_test.ProvenBehind.delivering
    merge = behind_test.ProvenBehind.merge
    owed = behind_test.ProvenBehind.owed

    def seed_suite(self, suite=SUITE, times=TIMES, **extra):
        files = {
            "AGENTS.md": f"---\ntests: {suite}\n---\n",
            "sums.py": "add_sums = 1\n", "tax.py": "calc_tax = 1\n", "ship.py": "ship_box = 1\n",
            "test_sums.sh": "# add_sums\ngrep -q 'add_sums = [12]' sums.py\n",
            "test_tax.sh": "# calc_tax\ngrep -q 'calc_tax = [12]' tax.py\n",
            "test_ship.sh": "# ship_box\ngrep -q 'ship_box = [12]' ship.py\n",
            "test_pad.sh": "# pad_only\ntrue\n",
            **extra,
        }
        for name, text in files.items():
            (self.repo / name).write_text(text)
        self.commit("seed suite")
        run.git(self.repo, "push", "origin", "main")
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        if times:
            log = self.root / "times.log"
            log.write_text("".join(f"PASS  {name} ({sec}s)\n" for name, sec in times.items()))
            suite_times.keep(self.repo, log)

    def test_likeliest_tests_for_all_owed_merges_run_side_by_side_within_an_eighth(self):
        sync = self.root / "sync"
        sync.mkdir()
        q = shlex.quote(str(sync))
        self.seed_suite(**{
            "sync.sh": f': >{q}/"$1"\n{WAIT.format(p=f"{q}/$2")}\n[ -f {q}/"$2" ]\n',
            "test_sums.sh": "# add_sums\nsh sync.sh sums tax\n",
            "test_tax.sh": "# calc_tax\nsh sync.sh tax sums\n",
            "test_ship.sh": "# ship_box\nsh sync.sh ship ship\n",
        })
        self.merge("fix-a", **{"sums.py": "add_sums = 2\n"})
        self.merge("fix-b", **{"tax.py": "calc_tax = 2\n"})
        self.merge("fix-c", **{"ship.py": "ship_box = 2\n"})
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        before_whole, real = [], self.gate_run

        def spy(*args, **kw):
            if kw.get("only") is None:
                before_whole.append((self.owed(), land.passed(self.turn, tree)))
                (sync / "sums").touch()
                (sync / "tax").touch()
            return real(*args, **kw)

        with (patch.object(gate, "places", return_value=2),
              patch.object(gate, "_piece_fits", return_value=True),
              patch.object(gate, "derived_heavy_limit", return_value=2),
              patch.object(self, "gate_run", spy)):
            land.check_line(self.turn)
        first_step = [kw["only"] for _, _, kw in self.checks if kw.get("only")]
        whole_step = [cmds for cmds, _, kw in self.checks if kw.get("only") is None]
        self.assertEqual(sorted(first_step), [["test_sums.sh"], ["test_tax.sh"]])
        self.assertEqual(whole_step, [[SUITE]])
        self.assertEqual(before_whole, [(["fix-a", "fix-b", "fix-c"], None)])
        self.assertEqual(self.owed(), [])
        self.assertIsNotNone(land.passed(self.turn, tree))

    def test_red_in_first_step_repairs_and_blames_at_once_while_whole_suite_still_runs(self):
        self.seed_suite()
        self.merge("fix-a", **{"sums.py": "add_sums = 0\n"})
        self.merge("fix-b", **{"tax.py": "calc_tax = 2\n"})
        self.merge("fix-c", **{"ship.py": "ship_box = 0\n"})
        tip, tree = self.base, run.git(self.repo, "rev-parse", "HEAD^{tree}")
        at_whole, real = [], self.gate_run
        with patch.object(land, "_blame_tip") as walk:
            def spy(*args, **kw):
                if kw.get("only") is None:
                    at_whole.append((len(self.prepared), land.red_tests(self.turn, tree),
                                     walk.call_count, self.owed()))
                return real(*args, **kw)
            with (patch.object(gate, "derived_heavy_limit", return_value=2),
                  patch.object(self, "gate_run", spy)):
                land.check_line(self.turn)
        self.assertEqual(at_whole, [(1, ["test_sums.sh"], 1, ["fix-a", "fix-b", "fix-c"])])
        self.assertEqual([call.args[3:7] for call in walk.call_args_list],
                         [(tip, SUITE, "1/1", ["test_sums.sh"]),
                          (tip, SUITE, "2/2", ["test_ship.sh"])])
        self.assertEqual((len(self.prepared), land.red_tests(self.turn, tree), self.owed()),
                         (1, ["test_ship.sh", "test_sums.sh"], ["fix-a", "fix-b", "fix-c"]))

    def test_sole_first_step_red_blames_its_merge_once_and_runs_whole_suite(self):
        self.seed_suite()
        self.merge("fix-a", **{"sums.py": "add_sums = 0\n"})
        first_bad = self.base
        history.start_run("fix-a", repo=self.repo.name)
        history.update_run("fix-a", merge_sha=first_bad)
        self.merge("fix-b", **{"tax.py": "calc_tax = 2\n"})
        blamed, real_blame = [], history.blame_merge
        with (patch.object(gate, "derived_heavy_limit", return_value=2),
              patch.object(history, "blame_merge",
                           side_effect=lambda sha, *a, **k: blamed.append(sha) or real_blame(sha, *a, **k))):
            land.check_line(self.turn)
        self.assertEqual((blamed, len(self.prepared), self.owed()),
                         ([first_bad], 1, ["fix-a", "fix-b"]))
        self.assertEqual(sum(1 for _, _, kw in self.checks if kw.get("only") is None), 1)

    def test_green_first_step_clears_nothing_when_whole_suite_fails(self):
        self.seed_suite()
        self.merge("fix-a", **{"sums.py": "add_sums = 2\n"})
        self.merge("fix-b", **{"tax.py": "calc_tax = 2\n"})
        self.merge("fix-c", **{"ship.py": "ship_box = 0\n"})
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        self.assertEqual([kw["only"] for _, _, kw in self.checks if kw.get("only")][:1],
                         [["test_sums.sh", "test_tax.sh"]])
        self.assertEqual((land.passed(self.turn, tree), land.red_tests(self.turn, tree), self.owed()),
                         (None, ["test_ship.sh"], ["fix-a", "fix-b", "fix-c"]))

    def test_a_suite_run_whole_keeps_the_names_it_failed(self):
        every = ('code=0; for t in test_*.sh; do bash "$t" || { echo "$t" >> "${AK_FAILED:-/dev/null}"; '
                 'code=1; }; done; exit $code\n')
        self.seed_suite("bash all.sh", times=None, **{"all.sh": every})
        self.merge("fix-a", **{"ship.py": "ship_box = 0\n"})
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        self.assertIsNone(land.failed_tests(self.turn, tree))
        for first_step in (False, True):    # alone, then after a first step red in another test
            def likely(*args):
                land._red_tip(*args[:8], "", "red", None, args[-1], ["test_tax.sh"])
                return True, ()
            with (patch.object(round_tests, "behind", return_value=["test_tax.sh"] if first_step else []),
                  patch.object(land, "_check_likely", likely),
                  patch.object(gate, "derived_heavy_limit", return_value=2)):
                land.check_line(self.turn)
            self.assertEqual((land.red_tests(self.turn, tree), land.failed_tests(self.turn, tree)),
                             ([], ["test_ship.sh", "test_tax.sh"] if first_step else ["test_ship.sh"]))
            land.note(self.turn, [tree], "fix-a")

    def test_a_split_suite_keeps_the_names_every_piece_failed(self):
        self.seed_suite(times=None)
        self.merge("fix-a", **{"ship.py": "ship_box = 0\n"})
        self.merge("fix-b", **{"sums.py": "add_sums = 0\n"})
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        self.assertEqual(land.failed_tests(self.turn, tree), ["test_ship.sh", "test_sums.sh"])

        land.note(self.turn, [tree], "fix-a")     # then probed whole for a waiting member
        directory = config.RUNS / "fix-a"
        state = {**record.read_state(directory), "waiting_on": {"line": self.turn.name, "joined": 1.0}}
        repo, upstream, tip, _ = land._fetch_target(state, merged=True)
        with ExitStack() as opened, patch.object(gate, "derived_heavy_limit", return_value=2):
            scratch, _ = land._scratch(repo, tip, opened)
            land._probe_tip(self.turn, directory, state, scratch, tip, upstream, tree, SUITE, "",
                            lambda _: None, set())
        self.assertEqual(land.failed_tests(self.turn, tree), ["test_ship.sh", "test_sums.sh"])

    def test_a_red_ends_once_the_line_passes_the_same_tree_whole(self):
        service = self.root / "service"     # what the change's test needs of the host
        self.seed_suite(times=None, **{
            "test_ship.sh": f"# ship_box\ngrep -q 'ship_box = 1' ship.py || [ -f '{service}' ]\n"})
        change = {"ship.py": "ship_box = 2\n", "fix-a.txt": "fix-a\n"}
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            self.merge("fix-a", **change)
            land.check_line(self.turn)
            tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
            self.assertEqual(land.failed_tests(self.turn, tree), ["test_ship.sh"])
            run.git(self.repo, "revert", "--no-edit", "HEAD")
            run.git(self.repo, "push", "origin", "main")
            self.base = run.git(self.repo, "rev-parse", "HEAD")
            land.check_line(self.turn)
            service.touch()
            self.member("fix-b", **{"work.txt": "work\n", **change})
            land.check_line(self.turn)
        self.assertEqual(run.git(self.repo, "rev-parse", "ak/fix-b^{tree}"), tree)
        self.assertEqual(land.passed(self.turn, tree)["tested"], tree)
        self.assertIsNone(land.failed_tests(self.turn, tree))

    def test_unreported_project_and_waiting_member_keep_one_step(self):
        self.seed_suite()
        self.merge("fix-a", **{"sums.py": "add_sums = 2\n"})
        with (patch.object(suite_times, "unreported", return_value=True),
              patch.object(gate, "derived_heavy_limit", return_value=2)):
            land.check_line(self.turn)
        self.assertEqual([(cmds, kw.get("only")) for cmds, _, kw in self.checks], [([SUITE], None)])
        self.assertEqual(self.owed(), [])
        self.checks.clear()
        self.member("waiting-a", **{"waiting.txt": "w\n"})
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        self.assertEqual([kw.get("only") for _, _, kw in self.checks], [None])

    def test_edited_tests_share_the_eighth_budget_and_oversized_ones_are_left_out(self):
        self.seed_suite()
        self.merge("fix-a", **{"test_pad.sh": "# pad_only\ntrue # edited\n"})
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        self.assertEqual([kw.get("only") for _, _, kw in self.checks], [None])
        self.checks.clear()
        self.merge("fix-b", **{"test_sums.sh": "# add_sums\ntrue\n",
                               "test_tax.sh": "# calc_tax\ntrue\n",
                               "ship.py": "ship_box = 2\n"})
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        first = [name for _, _, kw in self.checks for name in kw.get("only") or ()]
        self.assertEqual(first, ["test_sums.sh", "test_tax.sh"])
        self.assertLessEqual(sum(TIMES[name] for name in first), sum(TIMES.values()) / 8)

    def test_unconfirmed_red_in_first_step_climbs_ladder_once_and_runs_whole_suite(self):
        self.seed_suite(suite=': "$AK_SHARD"; exit 1')
        self.merge("fix-a", **{"sums.py": "add_sums = 2\n"})
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        self.assertEqual([kw.get("only") for _, _, kw in self.checks], [["test_sums.sh"], None])
        self.assertEqual((land._red(self.turn, tree)[1]["probes"], self.prepared, self.owed()),
                         (1, [], ["fix-a"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
