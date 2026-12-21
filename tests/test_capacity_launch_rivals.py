"""Duplicate launch checks read full histories only for active runs or a shared test.

Offline: a temporary HOME (`fixtures.sandbox`), throwaway git repositories, this process as a
live owner and a foreign identity on its pid as a dead one.  Reads are run.json opens (`parses`),
retention what `parsed` keeps whole; no wall-clock duration is asserted.
"""

import errno, json, os, shutil, subprocess, sys, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox, parses
from agentkit import config, parsed, record, run

DEAD = {"pid": os.getpid(), "process_identity": {"boot": "gone", "ticks": 0}}
NON_ACTIVE = (*record.ENDED, "waiting", "exhausted", "stalled", "waiting_login")


def full_matching(want, *, exclude=None):
    """Uncached reference scan of every readable record."""
    excluded = Path(exclude).name if exclude is not None else None
    for directory in record.run_dirs():
        if excluded is not None and directory.name == excluded:
            continue
        state = record.read_state(directory)
        if state is not None and want(state):
            yield directory, state


class LaunchRivals(Sandbox):
    def setUp(self):
        super().setUp()
        for ctx in (patch.dict(parsed._KEPT, clear=True), patch.object(parsed, "FRESH", 0),
                    patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1"})):
            self.stack.enter_context(ctx)
        self.repo, self.other = self.make_repo("acme"), self.make_repo("dial")
        self.repo_link = self.root / "acme-link"
        self.repo_link.symlink_to(self.repo)
        self.task = self.root / "task.md"
        self.task.write_text("# Target\n")
        self.task_link = self.root / "task-link.md"
        self.task_link.symlink_to(self.task)
        self.unrelated = self.root / "unrelated.md"

    def make_repo(self, name):
        path = self.root / name
        path.mkdir()
        subprocess.run(["git", "init", "-q", str(path)], check=True, timeout=60)
        return path

    def put(self, name, title, cmds, *, state="pass", repo=None, live=False, stub=False,
            same_mtime=False, **extra):
        """Write a run directory and atomically replace run.json, optionally preserving mtime."""
        directory = config.RUNS / name
        directory.mkdir(parents=True, exist_ok=True)
        task_repo = self.repo if repo is None else repo
        (directory / "task.md").write_text(
            f"---\nrepo: {task_repo}\n---\n# {title}\n\n## Done when\n```bash\n"
            + "\n".join(cmds) + "\n```\n")
        path = directory / "run.json"
        before = path.stat() if same_mtime and path.exists() else None
        body = {"run_id": name, "state": state, "started_at": 1000,
                **(record.process_owner() if live else DEAD), **extra}
        if not stub:
            body.setdefault("title", title)
            body.setdefault("repo", str(task_repo))
        tmp = path.with_name("next.json")
        tmp.write_text(json.dumps(body))
        tmp.replace(path)
        if before is not None:
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return directory

    def archive(self, size, bulk=2000, *, states=NON_ACTIVE):
        """Non-active histories carrying everything that would match were they active."""
        names = [f"20261101-{n:04}-old" for n in range(size)]
        for n, name in enumerate(names):
            self.put(name, f"Old work {n}", [f"python3 tests/test_archive_{n}.py"],
                     state=states[n % len(states)], live=True, launched_session="acme",
                     plan_line="ship widget", task_file=str(self.task), notes="x" * bulk)
        return names

    def whole_kept(self):
        return sorted(d.name for d in record.run_dirs()
                      if isinstance((parsed.kept(d / "run.json", record._state) or (0, 0))[1], dict))

    def check(self, title, cmds, *, task_path=None, exclude=None):
        """Run `already_under_way`, record opened run.json names, and match an uncached scan."""
        path = self.unrelated if task_path is None else task_path
        with parses() as opened:
            got = run.already_under_way(path, self.repo, title, cmds, exclude=exclude)
        with patch.object(record, "matching", full_matching):
            want = run.already_under_way(path, self.repo, title, cmds, exclude=exclude)
        self.assertEqual(got, want)
        return got, opened

    def test_ticking_a_plan_line_reopens_a_queued_repeat_but_not_its_settled_peers(self):
        from agentkit import plan, stop

        settled = self.archive(4, states=record.ENDED)
        record.prewarm_unended()
        again = next(iter(settled))
        repeat = self.put(again, "Retry", ["make test"], state="queued",
                          slot_waiting=True, followup={"check": "make test"})
        with patch.object(stop, "end") as end, parses() as opened:
            plan.retire(self.repo, {"what": "the fix", "check": "make test"}, "abc")
        self.assertEqual(set(opened), {again})
        self.assertEqual(end.call_count, 1)
        self.assertEqual(end.call_args.args, (repeat,))
        repeats = end.call_args.kwargs["only_if"]
        state = record.read_state(repeat)
        self.assertTrue(repeats(state))
        self.assertFalse(repeats(dict(state, slot_started_at=1)))

    def test_warm_plan_lines_and_repeated_checks_reopen_no_archived_histories(self):
        ended = self.archive(200, 4000, states=record.ENDED)
        non_active = [
            self.put(f"20261102-000{n}-{state}", f"Parked {state}",
                     [f"python3 tests/test_parked_{n}.py"], state=state, live=True,
                     notes="y" * 2000).name
            for n, state in enumerate(("waiting", "exhausted", "stalled", "waiting_login"), 1)]
        live = self.put("20261201-0001-live", "Active widget", ["python3 tests/test_widget.py"],
                        state="running", live=True, launched_session="acme",
                        plan_line="ship widget", started_at=2000).name
        stub = self.put("20261201-0002-stub", "Queued dial", ["python3 tests/test_dial.py"],
                        state="queued", live=True, stub=True, started_at=2100).name
        dead = self.put("20261201-0003-dead", "Dead widget", ["python3 tests/test_alpha.py"],
                        state="running", live=False).name
        tasks = [("Alpha work", ["python3 tests/test_alpha.py"]),
                 ("Beta work", ["python3 tests/test_beta.py"]),
                 ("Gamma work", ["python3 tests/test_gamma.py"])]

        # Cold call keeps only active records whole; ended and non-active stay compact.
        rivals, cold = self.check(*tasks[0])
        self.assertEqual((rivals, set(cold)), ([], set(ended + non_active + [live, stub, dead])))
        self.assertEqual(self.whole_kept(), sorted([live, stub, dead]))
        for name in ended + non_active:
            self.assertNotIn("notes", parsed.kept(config.RUNS / name / "run.json", record._named)[1])

        # Repeated independent checks reopen nothing.
        for title, cmds in tasks:
            self.assertEqual(self.check(title, cmds), ([], []))

        # Starting from plan-line prewarming (like CLI launching an ordered job): zero reopens.
        parsed._KEPT.clear()
        self.assertEqual(run.claimed_plan_lines("acme"), {"ship widget": live})
        for title, cmds in tasks:
            self.assertEqual(self.check(title, cmds), ([], []))
        for name in ended:
            self.assertIsNone(parsed.kept(config.RUNS / name / "run.json", record._state))

    def test_exact_exclude_never_touches_file_and_foreign_basename_never_hides_match(self):
        live = self.put("20261201-0001-live", "Active widget", ["python3 tests/test_target.py"],
                        state="running", live=True)
        other = self.put("20261201-0002-other", "Unrelated run", ["python3 tests/test_other.py"],
                         state="running", live=True)
        foreign, nested = self.root / "foreign" / live.name, config.RUNS / "nested" / live.name
        foreign.mkdir(parents=True)
        nested.mkdir(parents=True)
        stated, real_stat = [], os.stat

        def track_stat(path, *args, **kwargs):
            if Path(path).name == "run.json":
                stated.append(Path(path).parent.name)
            return real_stat(path, *args, **kwargs)

        with parses() as opened, patch.object(os, "stat", track_stat):
            rivals = run.already_under_way(self.task, self.repo, "New widget",
                                           ["python3 tests/test_target.py"], exclude=live)
        self.assertEqual(rivals, [])
        self.assertNotIn(live.name, opened)
        self.assertNotIn(live.name, stated)
        self.assertIn(other.name, opened)
        self.assertIsNone(parsed.kept(live / "run.json", record._state))
        self.assertIsNone(parsed.kept(live / "run.json", record._named))
        self.assertEqual(self.check("New widget", ["python3 tests/test_target.py"],
                                    task_path=self.task, exclude=str(live))[0], [])

        # Foreign, nested, relative, RUNS-root, or parent exclusions must not hide `live`.
        for decoy in (foreign, nested, Path(live.name), config.RUNS, config.RUNS / ".."):
            with self.subTest(decoy=decoy):
                got, _ = self.check("New widget", ["python3 tests/test_target.py"], exclude=decoy)
                self.assertEqual([r["id"] for r in got], [live.name])

    def test_decisions_unchanged_for_identity_repo_symlinks_task_source_and_queued(self):
        self.archive(12)
        sym_repo = self.put("20261201-0001-symrepo", "Symlink repo", ["python3 tests/test_sym.py"],
                            state="running", live=True, repo=self.repo_link, started_at=3000)
        queued = self.put("20261201-0002-queued", "Queued receipt", ["python3 tests/test_queued.py"],
                          state="queued", live=True, stub=True, started_at=3100, launched_session="acme")
        same_task = self.put("20261201-0003-sametask", "Same task source", ["python3 tests/test_other.py"],
                             state="running", live=True, task_file=str(self.task_link), started_at=3200)
        self.put("20261201-0004-otherrepo", "Other repo", ["python3 tests/test_sym.py"],
                 state="running", live=True, repo=self.other)
        self.put("20261201-0005-dead", "Dead owner", ["python3 tests/test_dead.py"],
                 state="running", live=False)
        self.put("20261201-0006-deadpid", "Dead pid", ["python3 tests/test_deadpid.py"],
                 state="running", live=False, pid=99999999)

        cmds = ["python3 tests/test_sym.py", "python3 tests/test_queued.py",
                "python3 tests/test_dead.py", "python3 tests/test_deadpid.py"]
        got, _ = self.check("Check target", cmds, task_path=self.task)
        self.assertEqual([r["id"] for r in got], [same_task.name, queued.name, sym_repo.name])
        self.assertEqual(got[0]["task_file"], str(self.task.resolve()))
        self.assertEqual((got[1]["title"], got[1]["seat"], got[1]["files"]),
                         ("Queued receipt", "acme", ["tests/test_queued.py"]))
        self.assertEqual(got[2]["files"], ["tests/test_sym.py"])

    def test_fresh_records_are_never_reused_without_freshness_check(self):
        ended = self.archive(3, 50, states=record.ENDED)
        live = self.put("20261201-0001-live", "Fresh live", ["python3 tests/test_other.py"],
                        state="running", live=True).name
        with patch.object(parsed, "FRESH", 10**18):
            for _ in range(2):
                rivals, opened = self.check("Alpha", ["python3 tests/test_alpha.py"])
                self.assertEqual((rivals, set(opened)), ([], set([*ended, live])))
                for name in [*ended, live]:
                    path = config.RUNS / name / "run.json"
                    self.assertIsNone(parsed.kept(path, record._state))
                    self.assertIsNone(parsed.kept(path, record._named))

    def test_state_transitions_with_same_mtime_missing_and_unreadable_recover(self):
        ended = self.archive(4, 100, states=record.ENDED)
        live = self.put("20261201-0001-live", "Live rival", ["python3 tests/test_target.py"],
                        state="running", live=True)
        ids = lambda: [r["id"] for r in self.check("Work", ["python3 tests/test_target.py"])[0]]
        self.assertEqual(ids(), [live.name])

        # Archived -> active and active -> ended with identical mtime.
        self.put(ended[0], "Revived run", ["python3 tests/test_target.py"],
                 state="queued", live=True, same_mtime=True, started_at=2500)
        self.assertEqual(ids(), [ended[0], live.name])
        self.put(live.name, "Live rival", ["python3 tests/test_target.py"],
                 state="pass", live=True, same_mtime=True, notes="big" * 500)
        self.assertEqual(ids(), [ended[0]])
        self.assertIsNone(parsed.kept(live / "run.json", record._state))
        self.assertNotIn("notes", parsed.kept(live / "run.json", record._named)[1])

        # Missing run.json and removed directory skip cleanly and recover when recreated.
        target_json = config.RUNS / ended[0] / "run.json"
        target_json.unlink()
        shutil.rmtree(config.RUNS / ended[1])
        self.assertEqual(ids(), [])
        self.put(ended[0], "Revived run", ["python3 tests/test_target.py"],
                 state="running", live=True, started_at=2500)
        self.assertEqual(ids(), [ended[0]])

        # Corrupt JSON and EIO skip cleanly and recover once readable again.
        target_json.write_text('{"state": "running", ')
        self.assertEqual(ids(), [])
        self.assertIsNone(parsed.kept(target_json, record._state))
        self.put(ended[0], "Revived run", ["python3 tests/test_target.py"],
                 state="running", live=True, same_mtime=True, started_at=2500)
        self.assertEqual(ids(), [ended[0]])

        real_open = Path.open
        fail_open = lambda p, *a, **k: (
            (_ for _ in ()).throw(OSError(errno.EIO, "eio")) if p == target_json else real_open(p, *a, **k))
        self.put(ended[0], "Revived run", ["python3 tests/test_target.py"],
                 state="running", live=True, started_at=2600)
        with patch.object(Path, "open", fail_open):
            self.assertEqual(ids(), [])
        self.assertEqual(ids(), [ended[0]])

    def test_completed_history_still_makes_a_general_check_without_holding_histories(self):
        past = [self.put(f"20261101-000{n}-past", title, ["python3 tests/test_shared.py"],
                         state="pass", notes="z" * 1000).name
                for n, title in enumerate(("Add export button", "Rename billing page",
                                           "Explain retry flag"), 1)]
        live = self.put("20261201-0001-live", "Invoices round to cents",
                        ["python3 tests/test_shared.py", "python3 tests/test_unique.py"],
                        state="running", live=True)

        # Three unrelated completed jobs sharing tests/test_shared.py make it a general check.
        self.assertEqual(self.check("Search ignores accents", ["python3 tests/test_shared.py"])[0], [])
        # The same file in only the two active tasks still catches the duplicate.
        rivals, _ = self.check("Search ignores accents",
                               ["python3 tests/test_shared.py", "python3 tests/test_unique.py"])
        self.assertEqual(([r["id"] for r in rivals], rivals[0]["files"]),
                         ([live.name], ["tests/test_unique.py"]))
        for name in past:
            self.assertIsNone(parsed.kept(config.RUNS / name / "run.json", record._state))


if __name__ == "__main__":
    unittest.main(verbosity=2)
