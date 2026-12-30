"""After a merge, the tick follows live health and hands a break back to fix.

Offline: a temporary HOME, fake run records, a fake `gh` on PATH and fake seats.
"""

from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import parses
from agentkit import config, history, orch, parsed, record, watch

PR = "https://github.com/acme/widget/pull/7"
NOW = 2000000
SEAT = "fix-api"
CHECK = "health: probe"
URL = PR + "; down"

FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if args[:2] == ["pr", "view"]:
    url = args[2] if len(args) > 2 else ""
    try:
        mapping = json.loads(open(os.environ["AFTER_MERGE_PRS"]).read())
    except (OSError, ValueError, KeyError):
        mapping = {}
    oid = mapping.get(url)
    if not isinstance(oid, str) or not oid or oid == "__FAIL__":
        print("fake gh: pr view failed", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"mergeCommit": {"oid": oid}}))
    sys.exit(0)
print(f"fake gh: unexpected call: {args}", file=sys.stderr)
sys.exit(1)
"""


class AfterMerge(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-after-merge-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {"HOME": str(self.root)}))
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        self.cfg = config.load()
        config.ensure_dirs()
        bindir = self.root / "bin"
        bindir.mkdir()
        gh = bindir / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        self.health = {}
        self.stack.enter_context(patch.object(
            watch, "after_merge_health",
            lambda directory, st, key, sha, *_args, **_kw: self.health.get(sha)))
        self.prs_path = self.root / "prs.json"
        self.prs_path.write_text("{}")
        self.stack.enter_context(patch.dict(os.environ, {
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "AFTER_MERGE_PRS": str(self.prs_path)}))
        self.rows = []
        self.typed = []
        self.logs = []
        self.stack.enter_context(patch.object(orch, "sessions", lambda: list(self.rows)))
        self.stack.enter_context(patch.object(orch, "find", self.find))
        self.stack.enter_context(patch.object(watch, "type_at_prompt", self.send))

    def find(self, name):
        try:
            want = config.resolve_session(name)
        except config.Error:
            want = name
        return next((seat for seat in self.rows if seat["name"] == want), None)

    def send(self, session, text, log, cfg=None, typed=None, receipt=lambda mark: None):
        self.typed.append((session.get("name"), text))
        return True

    def live(self, name, created=100):
        return {"name": name, "created": created, "exited": False}

    def merged(self, name, sha=None, age=600, seat=SEAT, pr=PR, target="origin/main", **fields):
        directory = config.RUNS / name
        directory.mkdir()
        state = {"run_id": name, "title": f"Merge {name}", "state": "pass",
                 "verdict": "PASS", "merged": True, "pr": pr, "target": target,
                 "base": "origin/main", "launched_session": seat,
                 "started_at": NOW - age - 60, "finished_at": NOW - age}
        if sha is not None:
            state["merge_sha"] = sha
        record.save_state(directory, {**state, **fields})
        return directory

    def set_health(self, mapping):
        self.health = mapping

    def set_prs(self, mapping):
        self.prs_path.write_text(json.dumps(mapping))

    def follow(self, state=None):
        state = watch.load_state() if state is None else state
        watch.after_merge_checks(state, False, self.logs.append, now=NOW)
        return state

    def test_failed_health_hands_back_to_its_seat(self):
        sha = "a" * 40
        self.merged("run-old", sha)
        history.start_run("run-old", started_at=NOW - 660)
        self.set_health({sha: ("failed", CHECK, URL)})
        self.rows = [self.live(SEAT)]
        self.follow()
        self.assertEqual(self.typed, [(SEAT, (
            f"run run-old NOT LIVE (0 of 0): {CHECK} failed on main after this merge. {URL}. "
            "Fix the target. Next: launch the fix the result names. "
            f"Result: {config.tilde(config.RUNS / 'run-old/result.md')}"))])
        # what got past review and landing is on the change's row once it is told
        self.assertEqual(history.get("run-old")["broke_after_merge"], "health")

    def test_two_failing_commits_hand_back_only_the_first_once(self):
        old, new = "a" * 40, "b" * 40
        self.merged("run-old", old, age=1200)
        self.merged("run-new", new, age=600)
        self.set_health({old: ("failed", "health: old", URL + "/old"),
                         new: ("failed", "health: new", URL + "/new")})
        self.rows = [self.live(SEAT)]
        state = self.follow()
        self.assertEqual(len(self.typed), 1)
        seat, line = self.typed[0]
        self.assertEqual(seat, SEAT)
        self.assertIn("health: old", line)
        self.assertIn(URL + "/old", line)
        self.assertNotIn("health: new", line)
        self.follow(state)
        self.assertEqual(len(self.typed), 1)

    def test_passing_or_absent_health_sends_nothing(self):
        sha = "a" * 40
        self.merged("run-old", sha)
        self.rows = [self.live(SEAT)]
        self.set_health({sha: ("passed", None, None)})
        self.follow()
        self.set_health({sha: None})
        self.follow()
        self.assertEqual((self.typed, [line for line in self.logs if "handed" in line]),
                         ([], []))

    def test_only_the_first_failure_after_the_latest_pass_is_told(self):
        for number, verdict in enumerate(("failed", "passed", "failed", "failed")):
            sha = str(number) * 40
            self.merged(f"run-{number}", sha, age=2400 - number * 600)
            self.health[sha] = verdict, CHECK, URL
        self.rows = [self.live(SEAT)]
        self.follow()
        self.assertEqual(len(self.typed), 1)
        self.assertTrue(self.typed[0][1].startswith("run run-2 NOT LIVE"))

    def test_a_newer_pass_ends_the_break_without_a_notice(self):
        old, new = "a" * 40, "b" * 40
        self.merged("run-old", old, age=1200)
        self.merged("run-new", new, age=600)
        self.set_health({old: ("failed", CHECK, URL), new: ("passed", None, None)})
        self.rows = [self.live(SEAT)]
        self.assertEqual(self.follow()["after_merge"], {})
        self.assertEqual(self.typed, [])

    def test_composed_line_retries_with_its_mark_and_completes(self):
        sha = "a" * 40
        self.merged("run-old", sha)
        self.set_health({sha: ("failed", CHECK, URL)})
        self.rows = [self.live(SEAT, created=100)]
        calls, marks = [], []

        def flaky(session, text, log, cfg=None, typed=None, receipt=lambda mark: None):
            # A rename takes the state lock before the seat lock this send will take.
            with watch.state_lock_path().open("a") as lock:
                self.assertRaises(BlockingIOError, fcntl.flock, lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            calls.append((session.get("name"), text, typed))
            if typed is None:
                mark = {"line": text, "seat": session.get("created")}
                marks.append(mark)
                receipt(mark)
                pending = watch.load_state()["after_merge"][watch.after_merge_repo(PR)[3]]["pending"]
                self.assertEqual(pending["typed"], mark)  # before Enter
                return False
            self.typed.append((session.get("name"), text))
            return True

        with patch.object(watch, "type_at_prompt", flaky):
            state = self.follow()
            self.assertEqual(self.typed, [])
            self.follow(state)
        self.assertEqual(len(calls), 2)
        self.assertIsNone(calls[0][2])
        self.assertEqual(calls[1][2], marks[0])
        self.assertEqual(len(self.typed), 1)
        seat, line = self.typed[0]
        self.assertEqual(seat, SEAT)
        self.assertIn(CHECK, line)
        self.assertIn(URL, line)
        with patch.object(watch, "type_at_prompt", flaky):
            self.follow(state)
        self.assertEqual(len(self.typed), 1)

    def test_a_kept_break_says_it_waits_for_a_seat_at_its_prompt_while_nothing_is_typed(self):
        sha = "a" * 40
        self.merged("run-old", sha)
        self.set_health({sha: ("failed", CHECK, URL)})
        self.rows = [self.live(SEAT)]
        with patch.object(watch, "type_at_prompt", lambda *_a, **_kw: False):
            self.follow(self.follow())
        self.assertEqual([line for line in self.logs if "after-merge notice" in line], [
            "run run-old's after-merge notice waits for a live seat at its prompt"] * 2)

    def test_notified_break_is_not_handed_back_again_when_it_ages_out(self):
        old, new = "a" * 40, "b" * 40
        old_age = 3 * 3600 + 600
        self.merged("run-old", old, age=old_age)
        self.merged("run-new", new, age=600)
        self.set_health({new: ("failed", CHECK, URL + "/new")})
        self.rows = [self.live(SEAT)]
        key = watch.after_merge_repo(PR)[3]
        state = {"after_merge": {key: {"notified": old, "at": NOW - 1000,
                                       "run": "run-old", "check": CHECK,
                                       "finished": NOW - old_age}}}
        self.follow(state)
        self.assertEqual(self.typed, [])
        self.assertEqual(state["after_merge"][key]["notified"], old)

    def test_a_health_the_merge_recorded_and_no_probe_ran_is_let_go_past_the_window(self):
        directory = self.merged("run-late", age=watch.AFTER_MERGE_WINDOW + 60)
        record.save_state(directory, {**record.read_state(directory), "health": {"command": "true"}})
        self.set_prs({PR: "__FAIL__"})          # a merge commit gh can never name
        self.rows = [self.live(SEAT)]
        self.follow()
        self.assertEqual(self.typed, [])
        self.assertFalse(any("merge commit" in line for line in self.logs), self.logs)

    def test_unreadable_merge_commit_keeps_the_told_break(self):
        sha = "a" * 40
        self.merged("run-old")
        self.set_health({sha: ("failed", CHECK, URL)})
        self.rows = [self.live(SEAT)]
        key = watch.after_merge_repo(PR)[3]
        state = {"after_merge": {key: {"notified": sha, "at": NOW - 1000,
                                       "run": "run-old", "check": CHECK,
                                       "finished": NOW - 600}}}
        self.set_prs({PR: "__FAIL__"})
        self.follow(state)
        self.assertEqual(self.typed, [])
        self.assertEqual(state["after_merge"][key]["notified"], sha)
        self.set_prs({PR: sha})
        self.follow(state)
        self.assertEqual(self.typed, [])
        self.assertEqual(state["after_merge"][key]["notified"], sha)

    def test_the_merge_pass_keeps_one_read_of_unchanged_run_text_for_the_tick(self):
        sha = "a" * 40
        shared_repo = "/srv/acme/widget-shared-checkout"
        detail = {"steps": ["built the widget release pipeline"], "note": "verified live health probe output"}
        merged_dir = self.merged("run-merged", sha, repo=shared_repo, detail=detail,
                                 health={"command": "echo healthy"})
        other_dir = config.RUNS / "run-other"
        other_dir.mkdir()
        record.save_state(other_dir, {
            "run_id": "run-other", "title": "Other nonmerge", "state": "pass",
            "merged": False, "repo": shared_repo, "launched_session": SEAT, "detail": detail})
        for name, body in (("run-gone", None), ("run-bad", "{broken"), ("run-list", "[1, 2]")):
            d = config.RUNS / name
            d.mkdir()
            if body is not None:
                (d / "run.json").write_text(body)
        seen_titles = []

        def probe(directory, st, key, merge_sha, pr_url, now, dry_run, log, probes, records=None):
            # The text pool is released before health checks begin.
            self.assertIsNone(record._SHARED.get())
            self.assertEqual([d.name for d, _ in records],
                             ["run-bad", "run-gone", "run-list", "run-merged", "run-other"])
            seen_titles.append(st["title"])
            st["merge_sha"], st["probe_note"] = "f" * 40, "working copy only"
            st["health"]["output"] = "mutated nested health"
            st["detail"]["steps"].append("mutated nested step")
            census = dict(records)
            self.assertIs(census[directory], st)
            self.assertIs(census[other_dir], record.read_state(other_dir, shared=True))
            cached = record.read_state(directory, shared=True)
            self.assertIs(st["detail"]["steps"][0], cached["detail"]["steps"][0])
            return ("passed", None, None)

        with patch.dict(parsed._KEPT, clear=True), patch.object(parsed, "FRESH", 0), \
                patch.object(watch, "after_merge_health", probe):
            with parses() as opened:
                self.follow()
                merged_cached = record.read_state(merged_dir, shared=True)
                other_cached = record.read_state(other_dir, shared=True)
            self.assertEqual((opened.count("run-merged"), opened.count("run-other")), (1, 1))
            self.assertIs(merged_cached["repo"], other_cached["repo"])
            self.assertIs(merged_cached["detail"]["steps"][0], other_cached["detail"]["steps"][0])
            self.assertIs(merged_cached["detail"]["note"], other_cached["detail"]["note"])
            self.assertEqual((merged_cached["merge_sha"], merged_cached["health"],
                              merged_cached["detail"], "probe_note" in merged_cached),
                             (sha, {"command": "echo healthy"}, detail, False))
            self.assertIsNone(record._SHARED.get())

            # A replacement of a previously cached record is read fresh; an unchanged one stays cached.
            record.save_state(merged_dir, {**merged_cached, "title": "Updated merge"})
            with parses() as reread:
                self.follow()
                fresh_merged = record.read_state(merged_dir, shared=True)
                still_other = record.read_state(other_dir, shared=True)
            self.assertEqual((fresh_merged["title"], seen_titles, reread.count("run-merged")),
                             ("Updated merge", ["Merge run-merged", "Updated merge"], 1))
            self.assertNotIn("run-other", reread)
            self.assertIs(still_other, other_cached)

            record.save_state(other_dir, {**other_cached, "title": "Updated other"})
            with parses() as reread_other:
                fresh_other = record.read_state(other_dir, shared=True)
            self.assertEqual((fresh_other["title"], reread_other), ("Updated other", ["run-other"]))

    def late_merge(self, name, sha, **fields):
        live = NOW - watch.AFTER_MERGE_WINDOW - 30
        return self.merged(name, sha, age=watch.AFTER_MERGE_WINDOW + 150, repo=str(self.root),
                           live_at=live, live_notified=live, deployed="exit 0", **fields)

    def test_discovering_a_deployment_leaves_an_earlier_shared_read_alone(self):
        directory = self.late_merge("run-late", "c" * 40)
        original = record.read_state(directory)
        replacement = {**original, "detail": "new"}
        discover = watch.discover_deployments

        def replace_then_discover(*args):
            self.assertNotIn(directory.name, opened)
            record.save_state(directory, replacement)
            newer = record.read_state(directory, shared=True)
            discover(*args)
            self.assertEqual(newer, replacement)

        with patch.object(parsed, "FRESH", 0), patch.object(watch.time, "time", return_value=NOW), \
                patch.object(watch, "discover_deployments", replace_then_discover), \
                patch.object(watch, "health_command", return_value=(True, "")) as command:
            earlier = record.read_state(directory, shared=True)
            with parses() as opened:
                self.follow()
        command.assert_called_once()
        self.assertEqual(record.read_state(directory), {**replacement, "deployed_at": NOW,
                                                       "deployed_passed": True, "deployed_asked": NOW})
        self.assertEqual(earlier, original)

    def test_undone_and_deployment_updates_keep_cached_records_read_only(self):
        mark = {"by": "rev-1", "title": "Revert broken change", "commit": "b" * 40,
                "target": "main", "typed": None, "notified": None}
        undone_dir = self.merged("run-undone", "b" * 40, merged=False, undone=mark)
        dep_dir = self.late_merge("run-deployed", "c" * 40, detail={"steps": ["kept"]})
        self.merged("run-current", "d" * 40)
        self.rows = [self.live(SEAT)]
        seen = []

        def probe(directory, st, key, merge_sha, pr_url, now, dry_run, log, probes, records=None):
            seen.append(dict(records)[undone_dir]["undone"]["notified"])
            return ("passed", None, None)

        def deployed(directory, st, key, merge_sha, now, probes):
            seen.append(directory)
            st["deployed_at"] = now
            st["detail"]["steps"].append("mutated")
            return True

        with patch.object(parsed, "FRESH", 0), patch.object(watch, "after_merge_health", probe), \
                patch.object(watch, "after_merge_deployed", deployed):
            undone = record.read_state(undone_dir, shared=True)
            cached = record.read_state(dep_dir, shared=True)
            self.follow()
        self.assertEqual(seen, [NOW, dep_dir])
        self.assertEqual(record.read_state(undone_dir)["undone"]["notified"], NOW)
        self.assertIsNone(undone["undone"]["notified"])
        self.assertNotIn("deployed_at", cached)
        self.assertEqual(cached["detail"]["steps"], ["kept"])

    def test_deployment_checks_update_private_records_in_tuple_statuses(self):
        key, sha = watch.after_merge_repo(PR)[3], "c" * 40
        directory = self.late_merge("run-deployed", sha, health_failures=watch.REVERT_FAILURES)

        def statuses(st):
            return ((st["finished_at"], directory.name, directory, st, sha, PR, "failed", None, None),)

        discovery, revert = record.read_state(directory), record.read_state(directory)
        with patch.object(watch, "health_command", return_value=(True, "")) as command:
            projects = {key: statuses(discovery)}
            watch.discover_deployments(projects, {}, NOW, self.logs.append)
            watch.discover_deployments(projects, {}, NOW + 1, self.logs.append)
            probes = {watch._probe_key(key, revert, sha, "deployed"): (True, "")}
            self.assertIsNone(watch.after_merge_revert(
                statuses(revert), probes, key, NOW, False, self.logs.append))
        self.assertEqual((discovery["deployed_asked"], revert["deployed_asked"]), (NOW, NOW))
        command.assert_called_once()

    def test_a_revert_probe_updates_the_census_for_later_projects(self):
        red_dir = self.merged("run-c-red", "d" * 40, age=watch.AFTER_MERGE_WINDOW + 300,
                              pr="https://github.com/acme/first/pull/7", deployed_at=NOW - 600)
        late_dir = self.late_merge("run-d-late", "e" * 40, pr="https://github.com/acme/first/pull/8")
        other_dir = self.merged("run-e-other", "f" * 40, age=100, pr="https://github.com/acme/second/pull/9")
        census_seen = []

        def sync_probe(directory, st, k, msha, pr, now, dry, log, probes, records=None):
            if directory == red_dir:
                st["health_failures"] = watch.REVERT_FAILURES
                probes[watch._probe_key(k, st, msha, "deployed")] = (True, "")
                return ("pending", None, None)
            if directory == other_dir:
                census_seen.append(dict(records)[late_dir].get("deployed_passed"))
            return ("passed", None, None)

        with patch.dict(parsed._KEPT, clear=True), patch.object(parsed, "FRESH", 0), \
                patch.object(watch, "after_merge_health", sync_probe), \
                patch.object(watch, "health_command", return_value=(True, "")):
            late_cached = record.read_state(late_dir, shared=True)
            self.follow()
        self.assertEqual((census_seen, record.read_state(late_dir).get("deployed_passed"),
                          "deployed_passed" in late_cached), ([True], True, False))

    def test_a_deep_readable_receipt_does_not_hide_the_next_merge(self):
        def deep_leaf(value):
            depth, inner = 0, None
            while isinstance(value, list):
                depth, inner, value = depth + 1, value, value[0]
            return depth, inner, value

        first_dir = self.merged("run-a-deep", "a" * 40, age=1200)
        second_dir = self.merged("run-b-next", "b" * 40)
        base = json.dumps(record.read_state(first_dir))[:-1]

        def write_deep(depth):
            (first_dir / "run.json").write_text(base + ', "deep": ' + "[" * depth + "1" + "]" * depth + "}")

        edge_depth = sys.getrecursionlimit() - 1
        while edge_depth > 700:
            write_deep(edge_depth)
            if record.read_state(first_dir) is not None:
                break
            edge_depth -= 1

        for depth, cached_ok in ((550, True), (680, True), (edge_depth - 1, False)):
            with self.subTest(depth=depth):
                write_deep(depth)
                seen = []

                def probe(directory, st, *_args, **_kw):
                    seen.append(directory.name)
                    if directory == first_dir:
                        levels, inner, leaf = deep_leaf(st["deep"])
                        self.assertEqual((levels, leaf), (depth, 1))
                        inner.append(2)
                    return ("passed", None, None)

                with patch.dict(parsed._KEPT, clear=True), patch.object(parsed, "FRESH", 0), \
                        patch.object(watch, "after_merge_health", probe):
                    watch.after_merge_checks({}, True, self.logs.append, now=NOW)
                    self.assertEqual(seen, [first_dir.name, second_dir.name])
                    if cached_ok:
                        cached = record.read_state(first_dir, shared=True)
                        self.assertEqual(deep_leaf(cached["deep"]), (depth, [1], 1))
                        seen.clear()
                        with parses() as opened:
                            watch.after_merge_checks({}, True, self.logs.append, now=NOW)
                        self.assertEqual((seen, first_dir.name in opened, second_dir.name in opened,
                                          deep_leaf(cached["deep"])),
                                         ([first_dir.name, second_dir.name], False, False, (depth, [1], 1)))


if __name__ == "__main__":
    unittest.main()
