"""Merged changes become live on the project's probe; deadline failures use the same break.

Offline: temporary HOME and repositories, fake seats, and an injected timeout.
"""

from contextlib import ExitStack, closing
import base64
import json
import os
from pathlib import Path
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gitcall, handback, history, orch, record, run, watch
from fixtures.clock import Clock

NOW = 2000000
PR = "https://github.com/acme/widget/pull/7"
SEAT = "fix-api"


class HealthAfterMerge(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-health-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        env = {key: value for key, value in os.environ.items()
               if key not in ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG")}
        env.update(HOME=str(self.root), AK_RUN_DEPTH="0", AK_MAX_RUNS="0")
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, name, self.root / name.lower()))
        config.ensure_dirs()
        self.repo = self.root / "widget"
        self.repo.mkdir()
        self.git("init", "-q")
        self.rows = [{"name": SEAT, "created": 100, "exited": False}]
        self.lines = []
        self.logs = []
        self.remote = {}
        self.api = stack.enter_context(patch.object(watch, "gh_json", side_effect=self.github))
        stack.enter_context(patch.object(watch, "start_live_probe"))
        stack.enter_context(patch.object(orch, "sessions", lambda: list(self.rows)))
        stack.enter_context(patch.object(orch, "find", lambda name: next(
            (seat for seat in self.rows if seat["name"] == name), None)))
        stack.enter_context(patch.object(watch, "type_at_prompt", self.send))
        self.probes = stack.enter_context(patch.object(
            watch, "health_command", wraps=watch.health_command))
        self.launch = stack.enter_context(patch.object(handback, "start_followups", return_value="revert"))
        self.now = NOW
        clock = Clock(lambda _seconds: None)
        clock.time = lambda: self.now
        stack.enter_context(patch.object(watch, "time", clock))
        self.state = {}

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                               *args], cwd=self.repo, capture_output=True, text=True,
                              check=True, timeout=10).stdout.strip()

    def declare(self, command, deployed=None):
        line = f"health: {command}\n" if command is not None else ""
        if deployed:
            line += f"deployed: {deployed}\n"
        (self.repo / "AGENTS.md").write_text(f"---\n{line}---\n# Widget\n")
        self.git("add", "AGENTS.md")
        self.git("commit", "-qm", "Declare live probe")
        return self.git("rev-parse", "HEAD")

    def remote_merge(self, command, deployed=None):
        self.declare(None)
        self.git("branch", "-M", "main")
        origin = self.root / "origin.git"
        hub = self.root / "hub"
        self.git("clone", "-q", "--bare", str(self.repo), str(origin))
        self.git("remote", "add", "origin", str(origin))
        self.git("clone", "-q", str(origin), str(hub))
        front = f"deployed: {deployed}\n" if deployed else ""
        (hub / "AGENTS.md").write_text(f"---\nhealth: {command}\n{front}---\n")
        self.git("-C", str(hub), "add", "AGENTS.md")
        self.git("-C", str(hub), "commit", "-qm", "Merge pull request #7")
        self.git("-C", str(origin), "fetch", "-q", str(hub), "HEAD:refs/heads/main")
        sha = self.git("-C", str(hub), "rev-parse", "HEAD")
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("cat-file", "-e", f"{sha}^{{commit}}")
        self.remote[sha] = {"encoding": "base64", "content": base64.b64encode(
            (hub / "AGENTS.md").read_bytes()).decode()}
        return sha

    def github(self, cwd, *args, **_kw):
        if args[:2] == ("pr", "view"):
            return {"mergeCommit": {"oid": next(iter(self.remote))}}, ""
        endpoint = next((arg for arg in args if "/contents/AGENTS.md?ref=" in arg), "")
        return self.remote.get(endpoint.partition("?ref=")[2]), "AGENTS.md unavailable"

    def merged(self, sha, name="run-a", age=600, seat=SEAT):
        """A merge its seat has heard: a tick hands an ending back before it follows the merge."""
        directory = config.RUNS / name
        directory.mkdir()
        record.save_state(directory, {
            "run_id": name, "state": "pass", "verdict": "PASS", "merged": True,
            "pr": PR, "merge_sha": sha, "target": "origin/main", "launched_session": seat,
            "repo": str(self.repo), "worktree": str(self.root / "dropped-worktree"),
            "finished_at": NOW - age, "handed_back": NOW - age, "reported": True})
        history.start_run(name, repo=self.repo, started_at=NOW - age - 60)
        history.finish_run(name, final_state="pass", finished_at=NOW - age)
        return directory

    def send(self, seat, line, log, **_kw):
        self.lines.append((seat["name"], line))
        return True

    def tick(self, now=NOW, dry_run=False):
        self.now = now
        watch.after_merge_checks(self.state, dry_run, self.logs.append, now=now)

    def test_revert_check_preserves_nearby_newer_target_edits(self):
        text = [f"line-{n}\n" for n in range(30)]
        path = self.repo / "api.txt"
        path.write_text("".join(text))
        self.git("add", ".")
        self.declare(None)
        text[15] = "broken release\n"
        path.write_text("".join(text))
        self.git("add", ".")
        sha = self.declare("exit 1", "exit 0")
        self.merged(sha)
        text[12] = "newer unrelated change\n"
        path.write_text("".join(text))
        self.git("commit", "-qam", "Newer target edit")
        for elapsed in (0, 151, 302):
            self.tick(NOW + elapsed)
        check = self.launch.call_args.kwargs["repair"]["check"]
        self.assertNotEqual(subprocess.run(["bash", "-c", check], cwd=self.repo, timeout=10).returncode, 0)
        self.git("revert", "--no-edit", sha)
        text[15] = "line-15\n"
        self.assertEqual(path.read_text(), "".join(text))
        self.assertEqual(subprocess.run(["bash", "-c", check], cwd=self.repo, timeout=10).returncode, 0)

    def test_a_healthy_deployed_release_awaiting_its_notice_never_expires_as_failed(self):
        directory = self.merged(self.declare("exit 0", "exit 0"))
        with record.record(directory) as current:
            current["health"] = {"command": "exit 0", "output": "starting up"}
        with patch.object(watch, "live_passed", return_value=("passed", None, None)):
            for elapsed in (0, 60):
                self.tick(NOW + elapsed)
                self.assertEqual(record.read_state(directory)["health"], {"command": "exit 0"})
            self.assertNotIn("live_notified", record.read_state(directory))
            self.tick(NOW + watch.AFTER_MERGE_WINDOW + 1)
        self.assertEqual(self.lines, [])
        self.assertEqual(record.read_state(directory)["health_failures"], 0)
        self.launch.assert_not_called()

    def test_a_late_deployment_keeps_its_full_grace_period(self):
        self.declare(None)
        directory = self.merged(self.declare("exit 1", "exit 0"), age=watch.AFTER_MERGE_WINDOW - 90)
        for elapsed in (0, 30, 60, 301):
            self.tick(NOW + elapsed)
        self.assertEqual(record.read_state(directory)["health_failures"], 3)
        self.launch.assert_called_once()

    def test_handback_and_follower_during_the_last_merge_lookups_preserve_rollback(self):
        self.declare(None)
        sha = self.declare("exit 1", "exit 0")
        directory = self.merged(sha, age=watch.AFTER_MERGE_WINDOW - 1)
        with record.record(directory) as st:
            del st["merge_sha"], st["handed_back"], st["reported"]
            st["health"] = {"command": "exit 1"}
        discover = watch.merge_record

        def pr(*_args, **_kw):
            self.assertTrue(handback.mark_delivery(directory, st, handed_back=NOW))
            with record.record(directory) as current:
                current["merge_sha"] = sha
                current["health"]["output"] = "starting"
            return {"mergeCommit": {"oid": sha}}, ""

        def declaration(*args, **kw):
            self.assertTrue(handback.mark_delivery(directory, st, reported=True))
            with record.record(directory) as current:
                current["health"]["output"] = "still starting"
            return discover(*args, **kw)

        def probe(_repo, _sha, command, *, attempt, **_kw):
            self.assertEqual(attempt["health"]["output"], "still starting")
            self.assertEqual(record.read_state(directory)["health"], attempt["health"])
            return command == "exit 0", "unhealthy"

        self.api.side_effect = pr
        with patch.object(watch, "merge_record", declaration), patch.object(watch, "health_command", probe):
            self.tick()
        current = record.read_state(directory)
        self.assertEqual((current["handed_back"], current["reported"]), (NOW, True))
        for elapsed in (151, 302):
            self.tick(NOW + elapsed)
        self.assertEqual(record.read_state(directory)["health_failures"], 3)
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.kwargs["repair"]["revert"], sha)

    def test_a_deployment_probe_leaves_a_resumed_attempt_untouched(self):
        sha = self.declare("exit 1", "exit 0")
        for age in (60, watch.AFTER_MERGE_WINDOW + 60):
            with self.subTest(age=age):
                directory = self.merged(sha, name=f"run-{age}", age=age)
                with record.record(directory) as current:
                    current.update(health={"command": "exit 1", "output": "starting"}, deployed="exit 0")
                resumed = {}

                def probe(_repo, _sha, command, **_kw):
                    if command == "exit 1":
                        return False, "starting"
                    with record.record(directory) as current:
                        current.update(pid=4242, merged=False, health_failures=0)
                        current.pop("health")
                        resumed.update(current)
                    return True, ""

                self.probes.side_effect = probe
                self.tick()
                self.assertEqual(record.read_state(directory), resumed)

    def test_a_recorded_live_pass_does_not_hide_a_later_failed_probe_at_expiry(self):
        directory = self.merged(self.declare("exit 0", "exit 0"))
        self.tick()
        with record.record(directory) as current:
            current["health"] = {"command": "exit 1", "output": "broken after going live"}
        self.tick(NOW + watch.AFTER_MERGE_WINDOW + 1)
        self.assertEqual(len(self.lines), 1)
        self.assertIn("broken after going live", self.lines[0][1])

    def test_an_eligible_remote_release_is_fetched_without_moving_the_checkout(self):
        sha = self.remote_merge("exit 1", deployed="exit 0")
        self.merged(sha)
        head = self.git("rev-parse", "HEAD")
        for elapsed in (0, 151, 302):
            self.tick(NOW + elapsed)
        self.assertEqual(self.launch.call_args.kwargs["repair"]["revert"], sha)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.git("cat-file", "-e", sha)

    def test_deployed_health_keeps_probing_without_github_after_first_pass(self):
        command = 'test -e "$HOME/healthy"'
        healthy = self.root / "healthy"
        healthy.touch()
        sha = self.remote_merge(command, deployed="exit 0")
        head = self.git("rev-parse", "HEAD")
        directory = self.merged(sha)
        self.tick()
        self.assertEqual(record.read_state(directory)["live_at"], NOW)
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("cat-file", "-e", f"{sha}^{{commit}}")
        self.remote.clear()
        healthy.unlink()
        for elapsed in (151, 302, 453):
            self.tick(NOW + elapsed)
        calls = [call for call in self.probes.call_args_list if call.args[2] == command]
        self.assertEqual(len(calls), 4)
        self.api.assert_called_once()
        self.assertEqual(record.read_state(directory)["health_failures"], 3)
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.kwargs["repair"]["sha"], sha)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("-C", str(self.root / "origin.git"), "rev-parse", "HEAD"), sha)

    def test_a_stopped_origin_does_not_hold_other_repositories_back(self):
        remote = self.merged(self.remote_merge("exit 1", deployed="exit 0"))
        local_sha = self.declare("exit 1", "exit 0")
        second = self.root / "second"
        self.git("clone", "-q", str(self.repo), str(second))
        local = self.merged(local_sha, name="run-z")
        with record.record(local) as current:
            current["repo"] = str(second)
            current["pr"] = "https://github.com/acme/z/pull/7"
        for directory in (remote, local):
            with record.record(directory) as current:
                current.update(health_failures=2, deployed_at=NOW - 1000)
        with patch.object(gitcall, "fetch", side_effect=gitcall.Stopped("origin requires login")):
            self.tick()
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.kwargs["repair"]["sha"], local_sha)

    def test_failed_release_fetch_keeps_the_inline_mirror_out_of_the_revert_warning(self):
        directory = self.merged(self.remote_merge("exit 1", deployed="exit 0"))
        with record.record(directory) as current:
            current.update(health_failures=2, deployed_at=NOW - 1000)
        self.git("remote", "remove", "origin")
        mirror = self.root / "private-mirror"
        with patch.dict(os.environ, GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_COUNT="1",
                        GIT_CONFIG_KEY_0=f"url.{mirror}/.insteadOf", GIT_CONFIG_VALUE_0="https://github.com/"), \
                patch.object(gitcall, "fetch", wraps=gitcall.fetch) as fetch:
            self.tick()
        self.assertEqual([call.args[-2] for call in fetch.call_args_list],
                         ["origin", "https://github.com/acme/widget.git"])
        self.launch.assert_not_called()
        logs = "\n".join(self.logs)
        self.assertIn("release for a revert", logs)
        self.assertNotIn(str(mirror), logs)

    def test_a_shallow_release_fetches_the_parent_needed_for_its_revert(self):
        self.declare(None)
        sha = self.declare("exit 1", "exit 0")
        shallow = self.root / "shallow"
        self.git("clone", "-q", "--depth=1", self.repo.as_uri(), str(shallow))
        self.assertNotEqual(gitcall.git_out(shallow, "cat-file", "-e", sha + "^")[0], 0)
        directory = self.merged(sha)
        with record.record(directory) as current:
            current["repo"] = str(shallow)
        for elapsed in (0, 151, 302):
            self.tick(NOW + elapsed)
        self.launch.assert_called_once()
        self.assertEqual(gitcall.git_out(shallow, "cat-file", "-e", sha + "^")[0], 0)

    def test_an_expired_notice_uses_the_projects_current_rollback_result(self):
        command = f'test -e "{self.root}/released"'
        released = self.root / "released"
        released.touch()
        directory = self.merged(self.declare("exit 1", command), age=watch.AFTER_MERGE_WINDOW - 120)
        self.tick()
        self.tick(NOW + 30)
        released.unlink()
        self.tick(NOW + watch.AFTER_MERGE_WINDOW + 1)
        self.assertFalse(record.read_state(directory)["deployed_passed"])
        self.assertEqual(len(self.lines), 1)
        self.assertIn("the live product does not run this merge yet", self.lines[0][1])
        self.launch.assert_not_called()

    def test_an_unrecovered_revert_is_not_announced_again_after_health_expires(self):
        command = f'test -e "{self.root}/healthy"'
        healthy = self.root / "healthy"
        healthy.touch()
        self.declare(None)
        self.merged(self.declare(command, "exit 0"))
        self.tick()
        healthy.unlink()
        for elapsed in (151, 302, 453, watch.AFTER_MERGE_WINDOW + 1,
                        watch.AFTER_MERGE_WINDOW + 2, watch.AFTER_MERGE_WINDOW + 3):
            self.tick(NOW + elapsed)
        self.assertEqual(len(self.lines), 1)
        self.assertIn("revert run revert", self.lines[0][1])

    def test_a_newer_deployed_release_without_health_blocks_an_older_revert(self):
        self.declare(None)
        self.merged(self.declare("exit 1", "exit 0"))
        newer = self.merged(self.declare(None, "exit 0"), name="run-b", age=500)
        for elapsed in (0, 151, 302):
            self.tick(NOW + elapsed)
        self.assertTrue(record.read_state(newer)["deployed_passed"])
        self.launch.assert_not_called()

    def slow(self, answer):
        """Each probe takes 8 seconds and passes as `answer(sha, command)` says."""
        def probe(_repo, sha, command, **_kw):
            self.now += 8
            return answer(sha, command), ""

        watch.time.monotonic = lambda: self.now
        self.probes.side_effect = probe

    def test_a_silent_site_is_asked_about_no_release_past_its_window(self):
        """Older than one seen deployed, all 1,950 merges on record were asked, for 4.4 hours."""
        self.declare(None)
        gone = NOW - watch.AFTER_MERGE_WINDOW - 60
        for n, recorded in enumerate(({}, {"health_failures": watch.REVERT_FAILURES}, {"deployed_at": gone}), 1):
            sha = self.declare(None, f"exit {n}")
            with record.record(self.merged(sha, f"run-{n}", NOW - gone + 60 - n)) as current:
                current.update(deployed=f"exit {n}", health={}, **recorded)
        newest = self.declare("exit 1", "exit 4")
        self.merged(newest, "run-4")
        self.tick()
        self.assertEqual([call.args[1:3] for call in self.probes.call_args_list],
                         [(newest, "exit 1"), (newest, "exit 4")])

    def test_waiting_merges_of_slow_projects_take_turns_to_be_asked(self):
        self.declare(None)
        shas = {}
        for project in ("gadget", "widget"):
            for n in range(3):
                sha = self.declare(None, f"{project} {n}")
                shas[sha] = f"{project} {n}"
                with record.record(self.merged(sha, f"{project}-{n}", watch.AFTER_MERGE_WINDOW + 90 - n)) as current:
                    current.update(pr=PR.replace("widget", project), deployed=shas[sha], health={})
        self.slow(lambda *_: False)
        asked = []
        for minute in range(8):
            self.probes.reset_mock()
            self.tick(NOW + 60 * minute)
            asked.append([shas[call.args[1]] for call in self.probes.call_args_list])
        self.assertEqual(asked, [["gadget 2"], ["widget 2"], ["gadget 1"], ["widget 1"],
                                 ["gadget 0"], ["widget 0"], ["gadget 2"], ["widget 2"]])

    def test_a_healthy_release_is_not_undone_for_an_older_one_after_silence(self):
        """`deployed:` passes for each older merge too; the older one kept its failures."""
        self.declare(None)
        for n, failures in enumerate((watch.REVERT_FAILURES, 0)):
            sha = self.declare(f"health {n}", "deployed")
            with record.record(self.merged(sha, f"run-{n}", 90000 - n)) as current:
                current.update(deployed="deployed", health={"command": f"health {n}"}, health_failures=failures,
                               **dict.fromkeys(("deployed_at", "live_at", "live_notified"), NOW - 80000))
        for minute in range(4):
            self.slow(lambda *_: minute > 0)
            self.tick(NOW + 60 * minute)
        self.launch.assert_not_called()

    def test_a_slow_live_release_below_waiting_merges_is_reached_and_reverted(self):
        self.declare(None)
        sha = self.declare("health", "deployed")
        directory = self.merged(sha)
        for n in range(5):
            self.merged(self.declare(f"health {n}", f"deployed {n}"), f"run-b{n}", 500 - n)
        self.probes.side_effect = lambda _repo, at, command, **_kw: ("health" in command or live and at == sha, "")
        live = False
        self.tick()
        live = True
        self.tick(NOW + 7200)
        self.slow(lambda at, command: "deployed" in command and at == sha)
        for minute in range(8):
            self.tick(NOW + watch.AFTER_MERGE_WINDOW + 60 + 60 * minute)
        self.assertEqual(record.read_state(directory)["health_failures"], 3)
        self.assertEqual(self.launch.call_args_list[0].kwargs["repair"]["sha"], sha)

    def test_a_release_deployed_after_its_window_is_followed_and_reverted(self):
        up, released = self.root / "up", self.root / "released"
        up.touch()
        self.declare(None)
        self.merged(self.declare(f'test -e "{up}"', f'test -e "{released}"'))
        self.tick()
        released.touch()
        late = NOW + watch.AFTER_MERGE_WINDOW + 600
        self.tick(late)
        up.unlink()
        for elapsed in (60, 220, 380):
            self.tick(late + elapsed)
        self.launch.assert_called_once()

    def test_a_newer_healthy_merge_not_deployed_leaves_the_live_release_to_be_reverted(self):
        up, released = self.root / "up", self.root / "released"
        up.touch()
        self.declare(None)
        sha = self.declare(f'test -e "{up}"', f'test -e "{released}"')
        self.merged(sha)
        self.merged(self.declare(f'test -e "{up}"', "exit 1"), name="run-b", age=60)
        self.tick()
        released.touch()
        self.tick(NOW + 7200)
        up.unlink()
        for elapsed in (60, 220, 380):
            self.tick(NOW + watch.AFTER_MERGE_WINDOW + elapsed)
        self.assertEqual([call.kwargs["repair"]["sha"] for call in self.launch.call_args_list], [sha])

    def test_slow_probes_cannot_shorten_the_five_minutes_after_deployment_passes(self):
        self.declare(None)
        directory = self.merged(self.declare("exit 1", "exit 0"))

        def probe(_repo, _sha, command, **_kw):
            if command == "exit 1" and self.now == NOW:
                self.now += 30
            return command == "exit 0", ""

        self.probes.side_effect = probe
        for elapsed in (0, 150, 300):
            self.tick(NOW + elapsed)
        self.assertEqual(record.read_state(directory)["deployed_at"], NOW + 30)
        self.launch.assert_not_called()
        self.tick(NOW + 330)
        self.launch.assert_called_once()

    def test_first_pass_uses_merge_declaration_original_checkout_and_sha(self):
        sha = self.declare("printf '%s\\n%s\\n' \"$PWD\" \"$AK_MERGE_SHA\" > live-proof")
        directory = self.merged(sha)
        (self.repo / "AGENTS.md").write_text("---\nhealth: exit 99\n---\n")
        self.tick()
        self.assertEqual((self.repo / "live-proof").read_text().splitlines(),
                         [str(self.repo), sha])
        st = record.read_state(directory)
        self.assertEqual((st["live_at"], st["finished_at"]), (NOW, NOW - 600))
        self.assertEqual(history.get("run-a")["live_at"], NOW)
        self.assertEqual(self.lines, [])        # the seat owes nothing: recorded, never typed
        self.tick(now=NOW + 60)
        self.assertEqual((self.probes.call_count, len(self.lines)), (1, 0))
        self.assertEqual(record.read_state(directory)["live_at"], NOW)

    def notified(self, when, **extra):
        config.notify_path(SEAT).write_text(json.dumps(
            {"session": SEAT, "kind": "needs", "text": "Ship the parser today?", "time": when,
             **extra}) + "\n")

    def test_notified_passes_skip_delivery_work_only_after_history_has_their_exact_proof(self):
        first = self.merged(self.declare("exit 0"))
        second = self.merged(self.declare("true"), "run-b")
        monitored = self.declare("true", deployed="exit 0")
        with patch.object(history, "time", watch.time):
            self.tick()
        before = [record.read_state(d) for d in (first, second)]
        self.assertTrue(all(st.get("live_notified") and "health" not in st for st in before))
        self.probes.reset_mock()
        self.api.reset_mock()
        with patch.object(history, "_write", wraps=history._write) as writes, \
                patch.object(handback, "delivery_lock", wraps=handback.delivery_lock) as locks, \
                patch.object(history, "_connect", wraps=history._connect) as opens:
            self.tick(NOW + 1)
            self.assertEqual((writes.call_count, locks.call_count, opens.call_count), (0, 0, 1))
        self.assertEqual([record.read_state(d) for d in (first, second)], before)

        # Lost or earlier stored live_at still repairs history; default run_evidence keeps MAX semantics.
        history.done("seat:acme", NOW, NOW - 800, [second.name])
        for stored in (None, NOW - 30, NOW - 0.001):
            history.update_run(second.name, live_at=stored)
            if stored is not None:
                self.assertEqual(history.run_evidence([second.name], now=NOW + 2)[0][second.name][1], NOW)
                self.assertEqual(history.run_evidence([second.name], now=NOW + 2, exact_live=True)[0], {})
            self.tick(NOW + 2, dry_run=True)
            self.assertEqual(history.get(second.name)["live_at"], stored)
            with patch.object(history, "update_run", wraps=history.update_run) as saves:
                self.tick(NOW + 2)
                self.assertEqual({call.args[0] for call in saves.call_args_list}, {second.name})
            self.assertEqual(history.get(second.name)["live_at"], NOW)
        receipt, = history.delivery_receipts(NOW, NOW)
        self.assertEqual(receipt["live_at"], NOW)
        self.probes.assert_not_called()
        self.api.assert_not_called()

        self.merged(monitored, "run-c")
        with patch.object(history, "time", watch.time):
            self.tick(NOW + 3)
            self.probes.reset_mock()
            self.tick(NOW + 4)
        self.assertCountEqual([call.args[1:3] for call in self.probes.call_args_list],
                              [(monitored, "true"), (monitored, "exit 0")])

    def test_active_merge_with_stale_id_passes_without_touching_expired_proof(self):
        old_sha = self.declare("true")
        old = self.merged(old_sha, "old", age=watch.AFTER_MERGE_WINDOW - 60)
        with patch.object(history, "time", watch.time):
            self.tick()
            new = self.merged(self.declare("exit 0"), "new", age=0)
            with record.record(new) as st:
                st["run_id"] = old.name
            self.tick(NOW + 120)
        active = record.read_state(new)
        self.assertEqual(active["live_at"], NOW + 120)
        self.assertTrue(active["live_notified"])
        proofs, _ = history.run_evidence([old.name, new.name], now=NOW + 120, exact_live=True)
        self.assertEqual(proofs, {old.name: (old_sha, NOW)})

    def test_misplaced_pass_with_same_finish_time_proves_neither_delivery(self):
        original = self.merged(self.declare("exit 1"))
        with patch.object(history, "finish_run"):
            other = self.merged(self.declare("exit 0"), "run-b")
        with record.record(other) as st:
            st["pr"] = PR.replace("/pull/7", "/pull/8")
        (other / "run.json").replace(original / "run.json")
        with patch.object(history, "time", watch.time):
            self.tick()
            watch.transitions.history_agree()
            self.tick(NOW + 1)
        self.assertEqual(record.read_state(original)["live_at"], NOW)
        for directory in (original, other):
            row = history.get(directory.name)
            self.assertEqual((row["merge_sha"], row["live_at"]), (None, None))
        self.assertEqual(history.run_evidence([original.name, other.name], now=NOW + 2)[0], {})

    def test_misplaced_fork_at_same_sha_cannot_supply_a_lost_check(self):
        sha = self.declare("test -f up", deployed="true")
        original = self.merged(sha)
        (self.repo / "up").touch()
        with patch.object(history, "time", watch.time):
            with patch.object(history, "_changed", return_value=None):
                self.tick()
            self.assertEqual(history.get(original.name)["live_at"], NOW)
            (self.repo / "up").unlink()
            fork = self.root / "fork"
            self.git("clone", "-q", str(self.repo), str(fork))
            (fork / "up").touch()
            other = self.merged(sha, "run-b")
            with record.record(other) as st:
                st.update(repo=str(fork), pr="https://github.com/acme/fork/pull/8")
            (other / "run.json").replace(original / "run.json")
            self.tick(NOW + 90)
        state = record.read_state(original)
        self.assertEqual((state["live_at"], state["deployed_at"]), (NOW + 90, NOW + 90))
        self.assertEqual(history.run_evidence([original.name, other.name], now=NOW + 91)[0], {})
        for directory in (original, other):
            for kind in ("health", "deployed"):
                self.assertFalse(history.check_passed(directory, kind, sha))

    def legacy(self, sha, **fields):
        directory = self.merged(sha)
        with record.record(directory) as st:
            del st["run_id"]
            st.update(fields)
        return directory

    def test_legacy_merge_with_conflicting_history_still_follows_the_release(self):
        sha = self.declare("true", "true")
        directory = self.legacy(sha)
        pending = record.read_state(directory)
        facts = dict(repo=self.repo, finished_at=pending["finished_at"], merge_sha=None, live_at=None)
        for conflict in (dict(repo="fork"), dict(finished_at=NOW - 601), dict(merge_sha="a" * 40),
                         dict(live_at=NOW - 1)):
            with self.subTest(conflict=conflict):
                record.save_state(directory, pending)
                history.update_run(directory.name, **(facts | conflict))
                before = history.get(directory.name)
                self.tick()
                state = record.read_state(directory)
                self.assertEqual((state["live_at"], state["live_notified"]), (NOW, NOW))
                self.assertEqual(history.get(directory.name), before)
                for kind in ("health", "deployed"):
                    self.assertFalse(history.check_passed(directory, kind, sha))

    def test_legacy_merge_fills_missing_history_despite_an_unreadable_verdict(self):
        sha = self.declare("true", "true")
        directory = self.legacy(sha, live_at=None)
        with closing(history._connect()) as db, db:
            db.execute("UPDATE runs SET verdict=CAST(x'ff' AS TEXT)")
        with patch.object(history, "time", watch.time):
            self.tick()
            self.tick(NOW + 90)
        proof, _ = history.run_evidence([directory.name], now=NOW + 91)
        self.assertEqual(proof, {directory.name: (sha, NOW)})
        self.assertTrue(history.check_passed(directory, "deployed", sha))

    def test_legacy_receipt_needs_agreement_before_and_after_the_probe(self):
        sha = self.declare("true", "true")
        directory = self.legacy(sha, run_id=None)
        history.update_run(directory.name, live_at=NOW - 1)
        reap = watch.box.reaped

        def change(*args):
            result = reap(*args)
            kind = self.probes.call_args.kwargs["checked"][2]
            history.update_run(directory.name, live_at=None if kind == "health" else NOW - 1)
            return result

        with patch.object(watch.box, "reaped", change):
            self.tick()
        self.assertEqual(record.read_state(directory)["live_at"], NOW)
        self.assertEqual(history.get(directory.name)["live_at"], NOW - 1)
        for kind in ("health", "deployed"):
            self.assertFalse(history.check_passed(directory, kind, sha))

    def test_expired_legacy_merge_cannot_publish_a_transient_live_time(self):
        sha = self.declare("true", "true")
        directory = self.legacy(sha, health={"command": "true", "output": "starting"}, deployed="true")
        history.update_run(directory.name, merge_sha=sha, live_at=NOW - 50)
        passed = watch.live_passed

        def deploy(*_args):
            with record.record(directory) as current:
                current.update(live_at=NOW - 5, health={"command": "true"}, deployed_at=self.now)
            return True

        def restore(*args):
            with record.record(directory) as current:
                current["live_at"] = NOW - 50
            return passed(*args)

        with patch.object(watch, "after_merge_deployed", deploy), patch.object(watch, "live_passed", restore):
            self.tick(NOW + watch.AFTER_MERGE_WINDOW)
        self.assertEqual(record.read_state(directory)["live_at"], NOW - 50)
        self.assertEqual(history.get(directory.name)["live_at"], NOW - 50)

    def test_legacy_lookup_cannot_fill_a_replacement_at_the_same_path(self):
        sha = self.declare("true")
        directory = self.legacy(None)
        original = record.read_state(directory)
        for path in (directory, self.repo):
            with self.subTest(path=path):
                def replace(*_args, **_kw):
                    path.rename(self.root / "saved")
                    path.mkdir()
                    if path == directory:
                        record.save_state(directory, original)
                    return sha

                with patch.object(watch, "after_merge_sha", replace):
                    self.tick()
                current = record.read_state(directory)
                path.rename(self.root / f"replaced-{path.name}")
                (self.root / "saved").rename(path)
                self.assertEqual(current, original)
                self.assertIsNone(history.get(directory.name)["merge_sha"])

    def test_merge_lookups_leave_a_restored_run_untouched(self):
        bad = self.declare("exit 1")
        directory = self.merged(bad)
        original = record.read_state(directory)
        good = self.declare("exit 0")
        misplaced = dict(original, run_id="run-b", pr=PR.replace("/pull/7", "/pull/8"), pid=2099)
        original.update(pid=1987, health={"command": "exit 1"}, deployed=None)

        for lookup, sha, result in (("gh_json", None, ({"mergeCommit": {"oid": good}}, "")),
                                    ("merge_record", good, watch.merge_record(self.repo, good))):
            with self.subTest(lookup=lookup):
                record.save_state(directory, dict(misplaced, merge_sha=sha))

                def restore(*_args, **_kw):
                    record.save_state(directory, original)
                    return result

                with patch.object(watch, lookup, side_effect=restore):
                    self.tick()
                self.assertEqual(record.read_state(directory), original)
                self.probes.assert_not_called()
        self.tick(NOW + 1)
        self.assertEqual(self.probes.call_args.args[1:3], (bad, "exit 1"))
        self.assertIsNone(history.get(directory.name)["live_at"])

    def test_a_fork_probing_the_same_commit_cannot_mark_the_restored_run_live(self):
        command = "test -f up"
        sha = self.declare(command, command)
        directory = self.merged(sha)
        original = dict(record.read_state(directory), health={"command": command}, deployed=command)
        fork = self.root / "fork"
        self.git("clone", "-q", str(self.repo), str(fork))
        (fork / "up").touch()
        for during in ("declaration", "health", "deployed"):
            with self.subTest(during=during):
                other = dict(original, run_id="run-b", repo=str(fork), pr="https://github.com/acme/fork/pull/8")
                if during == "declaration":
                    del other["deployed"]
                record.save_state(directory, other)

                def restore(*args, **kw):
                    if during == "declaration":
                        record.save_state(directory, original)
                        return {}
                    if kw["checked"][2] == during:
                        record.save_state(directory, original)
                    return self.probes(*args, **kw)

                name = "merge_record" if during == "declaration" else "health_command"
                with patch.object(watch, name, restore):
                    self.tick()
                self.assertEqual(record.read_state(directory), original)
                self.assertIsNone(history.get(directory.name)["live_at"])
                self.assertEqual(self.lines, [])

    def test_legacy_probe_checks_its_attempt_after_opening_the_scope(self):
        sha = self.declare("touch ran")
        directory = self.merged(sha)
        with record.record(directory) as st:
            del st["run_id"]
        scope = watch._probe_scope

        def replace(*args):
            with record.record(directory) as current:
                current["finished_at"] += 1
            return scope(*args)

        with patch.object(watch, "_probe_scope", replace):
            self.tick()
        self.assertFalse((self.repo / "ran").exists())
        with closing(history._connect(readonly=True)) as db:
            self.assertEqual(db.execute("SELECT exit FROM checks").fetchall(), [])

    def test_legacy_probe_needs_the_same_directory_and_keeps_a_known_live_time(self):
        sha = self.declare("true")
        directory = self.merged(sha)
        checked = directory, None, "health", sha
        with record.record(directory) as st:
            del st["run_id"]
            st["live_at"] = NOW - 10
        reap = watch.box.reaped

        for change in ("directory", "lost", "changed", "checkout"):
            with self.subTest(change=change):
                record.save_state(directory, st)

                def replace(*args):
                    result = reap(*args)
                    current = st.copy()
                    if change == "directory":
                        directory.rename(self.root / "backup")
                        directory.mkdir()
                    elif change == "checkout":
                        self.repo.rename(self.root / "old")
                        self.repo.mkdir()
                    elif change == "lost":
                        del current["live_at"]
                    else:
                        current["live_at"] = NOW
                    record.save_state(directory, current)
                    return result

                with patch.object(watch.box, "reaped", replace):
                    self.assertIsNone(self.probes(self.repo, sha, "true", checked, attempt=st))
        with closing(history._connect(readonly=True)) as db:
            self.assertEqual(db.execute("SELECT exit FROM checks").fetchall(), [])

    def test_first_live_pass_during_a_legacy_probe_needs_no_history(self):
        sha = self.declare("echo up")
        directory = self.merged(sha)
        with record.record(directory) as st:
            del st["run_id"]
        reap = watch.box.reaped

        def pass_first(*args):
            with record.record(directory) as current:
                current["live_at"] = NOW
            return reap(*args)

        with patch.object(watch.box, "reaped", pass_first), \
                patch.object(history, "_connect", side_effect=OSError):
            self.assertEqual(self.probes(self.repo, sha, "echo up", (directory, None, "health", sha),
                                         attempt=st), (True, "up"))

    def test_first_live_time_while_waiting_to_publish_keeps_a_late_failure(self):
        directory = self.legacy(self.declare("false", "true"))
        write = history._write

        def publish(fn, *args, **kw):
            if self.probes.call_count == 1 and self.now == NOW:
                # Another follower's first pass, even if its own check receipt was lost.
                self.now += 60
                with record.record(directory) as current:
                    current["live_at"] = NOW + 1
                history.update_run(directory.name, live_at=NOW + 1)
            return write(fn, *args, **kw)

        with patch.object(history, "time", watch.time), patch.object(history, "_write", publish):
            self.tick()
        self.assertEqual(record.read_state(directory)["health_failures"], 1)
        with closing(history._connect(readonly=True)) as db:
            rows = db.execute("SELECT exit, finished_at FROM checks WHERE kind='health'").fetchall()
            self.assertEqual(rows, [(1, NOW + 60)])

    def test_legacy_probe_lost_at_publication_is_neither_credited_nor_cached(self):
        sha = self.declare("touch healthy", "touch deployed")
        directory = self.merged(sha)
        with record.record(directory) as st:
            st.update(run_id="", health={"command": "touch healthy"}, deployed="touch deployed")
        original = record.read_state(directory)
        write = history._write
        probes = {}

        def follow():
            return watch.after_merge_health(directory, original.copy(), "acme", sha, PR,
                                            NOW, False, self.logs.append, probes)

        for kind, marker in (("health", "healthy"), ("deployed", "deployed")):
            with self.subTest(kind=kind):
                def publish(fn, *args, **kw):
                    if not (self.repo / marker).exists():
                        return write(fn, *args, **kw)

                    def replace(db):
                        record.save_state(directory, dict(original, finished_at=NOW - 1))
                        try:
                            return fn(db)
                        finally:
                            record.save_state(directory, original)

                    return write(replace, *args, **kw)

                with patch.object(history, "_write", publish):
                    result = follow()
                self.assertTrue((self.repo / marker).exists())
                self.assertEqual(result, ("unknown", None, None))
                self.assertEqual(record.read_state(directory), original)
                self.assertFalse(history.check_passed(directory, kind, sha))
                self.assertIsNone(history.get(directory.name)["live_at"])
                (self.repo / marker).unlink()

        self.assertEqual(follow(), ("passed", None, None))
        self.assertEqual(record.read_state(directory)["deployed_at"], NOW)
        self.assertEqual(history.get(directory.name)["live_at"], NOW)
        for kind in ("health", "deployed"):
            self.assertTrue(history.check_passed(directory, kind, sha))

    def test_lookup_and_probe_results_belong_to_the_delivery_under_the_write_lock(self):
        bad = self.declare("exit 1")
        directory = self.merged(bad)
        original = record.read_state(directory)
        good = self.declare("exit 0")
        lock = record._write_lock

        def restore(path):
            if backup.exists():
                self.assertEqual(path, directory)
                directory.rename(self.root / f"misplaced-{lookup}")
                backup.rename(directory)
            return lock(path)

        for lookup, changes in (
                ("pr", dict(run_id="run-b", merge_sha=None)),
                ("declaration", dict(run_id="run-b", merge_sha=good)),
                ("health", dict(target="origin/staging", health={"command": "exit 0"}, deployed=None)),
                ("deployed", dict(run_id="run-b", health={"command": "exit 0"}, deployed="exit 0"))):
            with self.subTest(lookup=lookup):
                backup = self.root / f"backup-{lookup}"
                record.save_state(directory, original)
                directory.rename(backup)
                directory.mkdir()
                record.save_state(directory, {**original, **changes})
                with patch.object(record, "_write_lock", side_effect=restore), \
                        patch.object(watch, "gh_json", return_value=({"mergeCommit": {"oid": good}}, "")):
                    self.tick()
                self.assertEqual(record.read_state(directory), original)
                self.assertIsNone(history.get(directory.name)["live_at"])

    def test_live_notice_marks_belong_to_the_delivery_under_the_write_lock(self):
        sha = self.declare("true")
        directory = self.merged(sha)
        original = record.read_state(directory)
        lock = record._write_lock

        for case in ("notified", "typed", "routine", "missing"):
            with self.subTest(case=case):
                self.lines.clear()
                self.logs.clear()
                plan = config.plan_path(SEAT)
                if case in ("notified", "typed", "missing"):
                    plan.write_text("- [ ] the parser parses\n")
                else:
                    plan.unlink(missing_ok=True)
                backup = self.root / f"backup-{case}"
                record.save_state(directory, original)
                directory.rename(backup)
                directory.mkdir()
                record.save_state(directory, {**original, "run_id": "run-b",
                                              "pr": PR.replace("/pull/7", "/pull/8"),
                                              "health": {"command": "true"}, "deployed": None})
                receipts = []

                def restore(path):
                    if backup.exists() and (record.read_state(path) or {}).get("live_at"):
                        if case == "missing":
                            (path / "run.json").unlink()
                            backup.rename(self.root / f"unused-{case}")
                        else:
                            path.rename(self.root / f"misplaced-{case}")
                            backup.rename(path)
                    return lock(path)

                def compose(seat, line, log, typed=None, receipt=lambda mark: None, **_kw):
                    if case == "typed" and typed is None:
                        receipts.append(receipt({"line": line, "seat": seat["created"]}))
                        return False
                    return self.send(seat, line, log)

                with patch.object(record, "_write_lock", side_effect=restore), \
                        patch.object(watch, "type_at_prompt", compose):
                    self.tick()
                if case == "missing":
                    self.assertFalse((directory / "run.json").exists())
                    continue
                self.assertEqual(record.read_state(directory), original)
                if case == "typed":
                    self.assertEqual(receipts, [False])
                if case == "routine":
                    self.assertFalse(any("Recorded, not typed" in line for line in self.logs))
                self.lines.clear()
                self.tick(NOW + 1)
                passed = record.read_state(directory)
                self.assertEqual((passed["live_at"], passed["live_notified"]), (NOW + 1, NOW + 1))
                if case == "routine":
                    self.assertEqual(passed.get("live_note"), handback.ROUTINE_NOTE)
                    self.assertEqual(self.lines, [])
                else:
                    self.assertEqual(len(self.lines), 1)
                    self.assertIn(PR, self.lines[0][1])

    def test_numeric_id_is_neither_a_matching_text_id_nor_a_missing_legacy_id(self):
        sha = self.declare("true")
        numeric = self.merged(sha, "0")
        legacy = self.merged(sha, "legacy")
        with record.record(numeric) as st:
            st["run_id"] = 0
        with record.record(legacy) as st:
            del st["run_id"]
        self.tick()
        for directory, expected in ((numeric, (None, None)), (legacy, (sha, NOW))):
            row = history.get(directory.name)
            self.assertEqual((row["merge_sha"], row["live_at"]), expected)

    def test_colliding_run_ids_preserve_each_delivery_proof(self):
        with self.subTest("earlier run claims later run's id"):
            first = self.merged(self.declare("exit 0 # earlier"), "run-a", age=700)
            second = self.merged(self.declare("true"), "run-b", age=600)
            with patch.object(history, "time", watch.time):
                self.tick()
            expected = (record.read_state(second)["merge_sha"], NOW)
            with record.record(first) as st:
                st["run_id"] = second.name
            self.tick(NOW + 1)
            self.assertEqual(history.run_evidence([second.name], now=NOW + 2)[0].get(second.name), expected)

        with self.subTest("copied record keeps both rows' proofs"):
            self.doCleanups()
            self.setUp()
            with patch.object(history, "time", watch.time):
                first = self.merged(self.declare("exit 0"))
                self.tick()
                second = self.merged(self.declare("true"), "run-b", age=300)
                self.tick(NOW + 30)
            before = history.run_evidence([first.name, second.name], now=NOW + 60)[0]
            self.assertEqual(len(before), 2)
            (first / "run.json").write_bytes((second / "run.json").read_bytes())
            self.tick(NOW + 60)
            self.assertEqual(history.run_evidence([first.name, second.name], now=NOW + 60)[0], before)

        for label, during, target_name, claimed_value in (
            ("mid-tick restore during deployed probe", True, "run-main", "run-main"),
            ("numeric json run_id matching text key", False, "202612300717", 202612300717),
            ("mid-tick numeric run_id during deployed probe", True, "202612300717", 202612300717),
        ):
            with self.subTest(label):
                self.doCleanups()
                self.setUp()
                old = self.merged(self.declare("true", "true" if during else None), "restored", age=800)
                with patch.object(history, "time", watch.time):
                    self.tick()
                    new = self.merged(self.declare("exit 0"), target_name, age=400)
                    self.tick(NOW + 60)
                history.done("seat:acme", NOW + 60, NOW - 500, [target_name])
                expected = (record.read_state(new)["merge_sha"], NOW + 60)

                def restore(*_args, **_kw):
                    with record.record(old) as st:
                        st["run_id"] = claimed_value
                    return True, ""

                if during:
                    self.probes.side_effect = restore
                else:
                    restore()
                self.tick(NOW + 90)
                receipt, = history.delivery_receipts(NOW + 60, NOW + 60)
                self.assertEqual((history.get(target_name)["merge_sha"], receipt["live_at"]), expected)
                self.assertEqual(history.run_evidence([target_name], now=NOW + 90)[0][target_name], expected)

    def test_mismatched_deployed_record_preserves_rollback_monitoring(self):
        up = self.root / "up"
        up.touch()
        self.declare(None)
        first = self.merged(self.declare("exit 0"))
        sha = self.declare(f'test -e "{up}"', "exit 0")
        second = self.merged(sha, "run-b")
        with record.record(second) as st:
            st["pr"] = PR.replace("/pull/7", "/pull/8")
        with patch.object(history, "time", watch.time):
            self.tick()
            with record.record(second) as st:
                st["run_id"] = first.name
            up.unlink()
            for elapsed in (1, 152, 303):
                self.tick(NOW + elapsed)
        self.assertTrue(self.launch.called)
        self.assertEqual(self.launch.call_args.kwargs["repair"]["revert"], sha)

    def test_expired_pass_restores_missing_live_at_once_from_its_own_proof(self):
        directory = self.merged(self.declare("exit 0"))
        write = history.update_run

        def lose(*args, **kwargs):
            if "live_at" not in kwargs:
                return write(*args, **kwargs)

        with patch.object(history, "time", watch.time), \
                patch.object(history, "update_run", side_effect=lose):
            self.tick()
        state = record.read_state(directory)
        self.assertEqual(state["live_at"], NOW)
        self.assertTrue(state.get("live_notified"))
        self.assertIsNone(history.get(directory.name)["live_at"])
        self.probes.reset_mock()
        self.api.reset_mock()
        expired = NOW + watch.AFTER_MERGE_WINDOW + 10

        self.tick(expired - 9, dry_run=True)
        self.assertIsNone(history.get(directory.name)["live_at"])

        connect = history._connect

        def offline(*args, **kwargs):
            if kwargs.get("readonly"):
                raise OSError("history offline")
            return connect(*args, **kwargs)

        with patch.object(history, "_connect", side_effect=offline), \
                patch.object(history, "_write", wraps=history._write) as writes:
            self.tick(expired)
            self.assertEqual(writes.call_count, 0)
        self.assertIsNone(history.get(directory.name)["live_at"])

        with patch.object(history, "_write", wraps=history._write) as writes, \
                patch.object(history, "_connect", wraps=history._connect) as opens:
            self.tick(expired)
            self.assertEqual(writes.call_count, 1)
            self.assertEqual(sum(bool(call.kwargs.get("readonly")) for call in opens.call_args_list), 1)
        self.assertEqual(history.get(directory.name)["live_at"], NOW)

        with patch.object(history, "_write", wraps=history._write) as writes, \
                patch.object(history, "_connect", wraps=history._connect) as opens:
            self.tick(expired + 10)
            self.assertEqual((writes.call_count, opens.call_count), (0, 1))

        history.update_run(directory.name, live_at=NOW + 1)
        with patch.object(history, "_write", wraps=history._write) as writes:
            self.tick(expired + 20)
            self.assertEqual(writes.call_count, 0)
        self.assertEqual(history.get(directory.name)["live_at"], NOW + 1)
        self.assertEqual((self.probes.call_count, self.api.call_count, self.lines), (0, 0, []))
        self.assertEqual(record.read_state(directory), state)

        # Exact uppercase Git ID restores too when receipt, history row and check agree,
        # and a stopped unmerged rival leaves the in-window settled shortcut free of writes.
        upper = self.declare("true").upper()
        second = self.merged(upper, "run-upper")
        with patch.object(history, "time", watch.time):
            self.tick()
        rival = config.RUNS / "rival"
        rival.mkdir()
        record.save_state(rival, {"run_id": second.name, "state": "stopped"})
        with patch.object(history, "_write", wraps=history._write) as writes, \
                patch.object(handback, "delivery_lock", wraps=handback.delivery_lock) as locks:
            self.tick(NOW + 60)
            self.tick(NOW + 120)
            self.assertEqual((writes.call_count, locks.call_count), (0, 0))
        shutil.rmtree(rival)
        history.update_run(second.name, live_at=None)
        self.tick(expired)
        self.assertEqual(history.get(second.name)["live_at"], NOW)

    def test_expired_pass_restore_refuses_mismatched_unproven_ambiguous_or_changed_rows(self):
        good = self.declare("exit 0")
        directory = self.merged(good)
        write = history.update_run

        def lose(*args, **kwargs):
            if "live_at" not in kwargs:
                return write(*args, **kwargs)

        with patch.object(history, "time", watch.time), \
                patch.object(history, "update_run", side_effect=lose):
            self.tick()
        state = record.read_state(directory)
        state["project"] = state["repo"]
        expired = NOW + watch.AFTER_MERGE_WINDOW + 10
        self.probes.reset_mock()
        self.api.reset_mock()

        swaps = [
            ("merge_sha", "3" * 40), ("merge_sha", "0" * 40), ("merge_sha", good.upper()),
            ("run_id", "other-task"), ("finished_at", state["finished_at"] - 1),
            ("project", "/elsewhere/else"), ("state", "fail"), ("merged", 1),
            ("repo", f"/home/acme/.agentkit/tmp/{Path(state['repo']).name}"),    # a test's throwaway
            ("started_at", NOW + 60), ("started_at", None), ("started_at", True),
            ("live_at", state["finished_at"] - 1), ("live_at", expired + 20), ("live_at", True),
        ]
        for key, bad in swaps:
            record.save_state(directory, {**state, key: bad})
            with patch.object(history, "_write", wraps=history._write) as writes:
                self.tick(expired)
                self.assertEqual(writes.call_count, 0, (key, bad))
            self.assertIsNone(history.get(directory.name)["live_at"], (key, bad))
        record.save_state(directory, state)

        # Another directory claiming this run_id makes identity ambiguous.
        rival = config.RUNS / "rival"
        rival.mkdir()
        record.save_state(rival, {"run_id": directory.name, "state": "stopped"})
        with patch.object(history, "_write", wraps=history._write) as writes:
            self.tick(expired)
            self.assertEqual(writes.call_count, 0)
        self.assertIsNone(history.get(directory.name)["live_at"])
        shutil.rmtree(rival)

        # Broken health-check proof (including a probe finishing after saved live_at) leaves history alone.
        for field, broken in (
            ("run_id", "other-task"), ("tree", "e" * 40), ("kind", "chosen"),
            ("exit", 1), ("started_at", state["finished_at"] - 1), ("finished_at", NOW + 1),
        ):
            with closing(history._connect()) as db, db:
                row, prior = db.execute(
                    f"SELECT rowid, {field} FROM checks WHERE run_id=? AND kind='health'",
                    (directory.name,)).fetchone()
                db.execute(f"UPDATE checks SET {field}=? WHERE rowid=?", (broken, row))
            with patch.object(history, "_write", wraps=history._write) as writes:
                self.tick(expired)
                self.assertEqual(writes.call_count, 0, (field, broken))
            self.assertIsNone(history.get(directory.name)["live_at"], (field, broken))
            with closing(history._connect()) as db, db:
                db.execute(f"UPDATE checks SET {field}=? WHERE rowid=?", (prior, row))

        # A row changed between the read and conditional UPDATE cannot inherit the proof.
        real_write = history._write
        for mutation, expected in (
            (("UPDATE runs SET live_at=? WHERE run_id=?", (NOW + 5, directory.name)), NOW + 5),
            (("UPDATE runs SET final_state='running' WHERE run_id=?", (directory.name,)), None),
            (("UPDATE runs SET started_at=? WHERE run_id=?", (state["finished_at"] + 1, directory.name)), None),
        ):
            def race(fn, log=None, check=None, sql=mutation):
                with closing(history._connect()) as db, db:
                    db.execute(*sql)
                return real_write(fn, log, check)

            with patch.object(history, "_write", side_effect=race):
                self.tick(expired)
            self.assertEqual(history.get(directory.name)["live_at"], expected, mutation)
            with closing(history._connect()) as db, db:
                db.execute("UPDATE runs SET live_at=NULL, final_state='pass', started_at=? WHERE run_id=?",
                           (NOW - 660, directory.name))

        self.tick(expired)
        self.assertEqual(history.get(directory.name)["live_at"], NOW)
        self.assertEqual((self.probes.call_count, self.api.call_count, self.lines), (0, 0, []))
        self.assertEqual(record.read_state(directory), state)

    def test_a_live_change_is_recorded_on_the_run_and_the_seat_is_never_told(self):
        """Whatever the seat's last notice: a change being live is nothing of its to decide."""
        for when, extra in ((NOW - 300, {}), (NOW - 900, {}), (NOW - 300, {"seen": True})):
            with self.subTest(when=when, **extra):
                self.setUp()
                directory = self.merged(self.declare("exit 0"))
                self.notified(when, **extra)
                self.tick()
                self.assertEqual(record.read_state(directory)["live_at"], NOW)
                self.assertEqual(history.get("run-a")["live_at"], NOW)
                self.assertEqual(self.lines, [])
                self.tick(now=NOW + 60)
                self.assertEqual(self.lines, [])

    def test_remote_merge_declaration_is_read_without_fetching_or_changing_the_checkout(self):
        sha = self.remote_merge("echo \"$AK_MERGE_SHA\" > live-proof", deployed="exit 0")
        head = self.git("rev-parse", "HEAD")
        agents = (self.repo / "AGENTS.md").read_text()
        directory = self.merged(sha)
        with record.record(directory) as current:
            current.pop("merge_sha")
        with patch.object(run, "fetch", wraps=run.fetch) as fetch:
            self.tick()
        fetch.assert_not_called()
        self.assertEqual(self.probes.call_count, 2)
        self.assertEqual((self.repo / "live-proof").read_text().strip(), sha)
        self.assertEqual(record.read_state(directory)["live_at"], NOW)
        self.assertEqual(record.read_state(directory)["deployed_at"], NOW)
        self.assertEqual(history.get("run-a")["live_at"], NOW)
        self.assertEqual(self.lines, [])        # the seat owes nothing: recorded, never typed
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual((self.repo / "AGENTS.md").read_text(), agents)
        self.assertIn(f"repos/acme/widget/contents/AGENTS.md?ref={sha}", self.api.call_args.args)
        self.assertEqual(self.api.call_args.kwargs["timeout"], watch.HEALTH_TIMEOUT)
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("cat-file", "-e", f"{sha}^{{commit}}")

    def test_failed_discovery_tells_nothing_and_retries_next_tick(self):
        sha = self.remote_merge("exit 0")
        directory = self.merged(sha)
        self.git("remote", "set-url", "origin", str(self.root / "unavailable.git"))
        self.api.side_effect = [(None, "GitHub unavailable")]
        key = watch.after_merge_repo(PR)[3]
        self.state = {"after_merge": {key: {"notified": "a" * 40, "at": NOW - 1200,
                                           "finished": NOW - 1200}}}
        self.tick()
        self.probes.assert_not_called()
        self.assertNotIn("live_at", record.read_state(directory))
        self.assertEqual(self.lines, [])
        self.assertNotIn(key, self.state["after_merge"])
        self.assertFalse(any("WARN" in line for line in self.logs), self.logs)
        self.api.side_effect = self.github
        self.tick(now=NOW + 60)
        self.assertEqual(self.probes.call_count, 1)
        self.assertEqual(record.read_state(directory)["live_at"], NOW + 60)

    def test_dry_run_can_read_a_remote_declaration_without_fetching_or_running_health(self):
        sha = self.remote_merge("exit 0")
        directory = self.merged(sha)
        before = record.read_state(directory)
        with patch.object(run, "fetch") as fetch:
            self.tick(dry_run=True)
        fetch.assert_not_called()
        self.probes.assert_not_called()
        self.assertEqual(record.read_state(directory), before)
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("cat-file", "-e", f"{sha}^{{commit}}")

    def test_discovery_exception_without_a_probe_tells_nothing(self):
        sha = self.remote_merge("exit 0")
        self.merged(sha)
        key = watch.after_merge_repo(PR)[3]
        self.state = {"after_merge": {key: {"notified": "a" * 40, "at": NOW - 1200,
                                           "finished": NOW - 1200}}}
        self.api.side_effect = OSError("checkout unavailable")
        self.tick()
        self.assertNotIn(key, self.state["after_merge"])
        self.assertFalse(any("WARN" in line for line in self.logs), self.logs)
        self.probes.assert_not_called()

    def test_failure_repeats_until_deployment_passes(self):
        sha = self.declare("echo deployment pending; test -f deployed")
        directory = self.merged(sha)
        self.tick()
        self.tick(now=NOW + 60)
        self.assertEqual(self.probes.call_count, 2)
        self.assertEqual(self.lines, [])
        self.assertNotIn("live_at", record.read_state(directory))
        self.assertIsNone(history.get("run-a")["live_at"])
        (self.repo / "deployed").touch()
        self.tick(now=NOW + 120)
        self.assertEqual(record.read_state(directory)["live_at"], NOW + 120)
        self.assertEqual(self.lines, [])
        self.tick(now=NOW + 180)
        self.assertEqual(self.probes.call_count, 3)

    def test_same_merge_checks_health_and_deployment_in_each_checkout(self):
        sha = self.declare("test -f up", "test -f up")
        other = self.root / "other"
        self.git("clone", "-q", str(self.repo), str(other))
        (other / "up").touch()
        with patch.object(self, "repo", other):
            first = self.merged(sha, "first")
        second = self.merged(sha, "second")
        self.tick()
        live, down = record.read_state(first), record.read_state(second)
        self.assertEqual((live["live_at"], live["deployed_at"]), (NOW, NOW))
        self.assertEqual(history.get(first.name)["live_at"], NOW)
        self.assertNotIn("live_at", down)
        self.assertNotIn("deployed_at", down)
        self.assertFalse(down["deployed_passed"])
        self.assertIsNone(history.get(second.name)["live_at"])
        self.assertEqual(self.probes.call_count, 4)

    def test_one_probe_per_merge_commit_per_tick_records_each_run(self):
        sha = self.declare("exit 0")
        first = self.merged(sha)
        second = self.merged(sha, name="run-b", seat="fix-ui")
        self.rows.append({"name": "fix-ui", "created": 200, "exited": False})
        self.tick()
        self.assertEqual(self.probes.call_count, 1)
        self.assertEqual(self.lines, [])
        for directory in (first, second):
            self.assertEqual(record.read_state(directory)["live_at"], NOW)
            self.assertEqual(history.get(directory.name)["live_at"], NOW)

    def test_deadline_failure_is_told_once_with_last_stdout_and_stderr(self):
        sha = self.declare("for i in {1..20}; do echo line-$i; done; echo still broken >&2; exit 1")
        directory = self.merged(sha, age=watch.AFTER_MERGE_WINDOW - 1)
        self.tick()
        self.assertEqual(self.lines, [])
        self.tick(now=NOW + 1)
        self.assertEqual(len(self.lines), 1)
        seat, line = self.lines[0]
        self.assertEqual(seat, SEAT)
        self.assertIn("health:", line)
        self.assertIn("line-20; still broken", line)
        self.assertNotIn("; line-1;", line)
        self.assertEqual(self.state["after_merge"][watch.after_merge_repo(PR)[3]]["notified"], sha)
        self.assertNotIn("health", record.read_state(directory))
        self.assertEqual(history.get("run-a")["broke_after_merge"], "health")
        self.tick(now=NOW + 2)
        self.tick(now=NOW + 3)
        self.assertEqual((self.probes.call_count, len(self.lines)), (1, 1))

    def test_expired_failure_waits_for_a_seat_without_losing_evidence(self):
        sha = self.declare("echo deployment missing; exit 1")
        directory = self.merged(sha, age=watch.AFTER_MERGE_WINDOW - 1)
        self.tick()
        self.rows = []
        with patch.object(watch, "save_state", side_effect=OSError("disk full")):
            self.tick(now=NOW + 1)
        self.state = watch.load_state()
        self.assertIn("health", record.read_state(directory))
        self.tick(now=NOW + 2)
        self.state = watch.load_state()
        key = watch.after_merge_repo(PR)[3]
        self.assertIn("deployment missing", self.state["after_merge"][key]["pending"]["line"])
        self.assertNotIn("health", record.read_state(directory))
        self.tick(now=NOW + 3)
        self.assertEqual(self.lines, [])
        self.rows = [{"name": SEAT, "created": 100, "exited": False}]
        self.tick(now=NOW + 4)
        self.tick(now=NOW + 5)
        self.assertEqual((self.probes.call_count, len(self.lines)), (1, 1))
        self.assertIn("deployment missing", self.lines[0][1])

    def test_live_notice_retries_its_composer_after_the_window_without_a_new_probe(self):
        sha = self.declare("exit 0")
        directory = self.merged(sha)
        config.plan_path(SEAT).write_text("- [ ] the parser parses\n")   # its turn waits on it
        calls = []
        mark = {"line": "live notice", "seat": 100}

        def compose(seat, line, log, typed=None, receipt=lambda mark: None, **_kw):
            calls.append(typed)
            if typed is None:
                receipt(mark)
                return False
            return self.send(seat, line, log)

        with patch.object(watch, "type_at_prompt", compose):
            self.tick()
            self.assertNotIn("live_notified", record.read_state(directory))
            self.tick(now=NOW + watch.AFTER_MERGE_WINDOW)
            self.tick(now=NOW + watch.AFTER_MERGE_WINDOW + 1)
        self.assertEqual(calls, [None, mark])
        self.assertEqual((self.probes.call_count, len(self.lines)), (1, 1))
        self.assertEqual(record.read_state(directory)["live_at"], NOW)

    def test_absent_declaration_at_merge_is_recorded_once_and_never_probed(self):
        sha = self.declare(None)
        directory = self.merged(sha)
        (self.repo / "AGENTS.md").write_text("---\nhealth: exit 0\n---\n")
        with patch.object(gitcall, "declared_at", wraps=gitcall.declared_at) as read:
            self.tick()
            self.probes.assert_not_called()
            self.assertEqual(self.lines, [])
            self.assertNotIn("live_at", record.read_state(directory))
            # what the merge commit declares is recorded, none included, and read once
            self.assertEqual(record.read_state(directory)["health"], {})
            self.tick()
        self.assertEqual(read.call_count, 2)
        self.assertEqual(self.lines, [])

    def test_dry_run_neither_runs_health_nor_records_live(self):
        sha = self.declare("exit 0")
        directory = self.merged(sha)
        before = record.read_state(directory)
        self.tick(dry_run=True)
        self.probes.assert_not_called()
        self.assertEqual(record.read_state(directory), before)
        self.assertEqual(self.lines, [])
        self.assertIsNone(history.get("run-a")["live_at"])

    def test_follower_waits_after_each_probe_and_a_second_follower_exits(self):
        directory = self.merged(self.declare("exit 0"), age=0)
        with record.record(directory) as current:
            current.update(health={"command": "exit 0"}, finished_at=None)
        now, attempts = [NOW], []
        clock = Mock(wraps=watch.time)
        clock.time.side_effect = lambda: now[0]

        def sleep(seconds):
            now[0] += seconds
            with record.record(directory) as current:
                current["finished_at"] = NOW

        clock.sleep.side_effect = sleep

        def probe(*_args, **_kw):
            attempts.append(now[0])
            self.assertEqual(watch.follow_live(directory), 0)  # its singleton lock is held
            now[0] += 10
            return len(attempts) == 3, "deploying"

        self.probes.side_effect = probe
        with patch.object(watch, "time", clock), patch.object(watch.update, "go_live") as move:
            self.assertEqual(watch.follow_live(directory), 0)
        self.assertEqual(attempts, [NOW + 0.1 + offset for offset in (0, 20, 40)])
        self.assertEqual([call.args for call in clock.sleep.call_args_list],
                         [(0.1,), (10,), (10,)])
        self.assertEqual(record.read_state(directory)["live_at"], attempts[-1] + 10)
        move.assert_not_called()

    def test_legacy_follower_retries_a_directory_missing_after_lookup(self):
        sha = self.declare("true")
        directory = self.legacy(sha, health={"command": "true"}, deployed=None)
        saved = self.root / "saved"
        moves = [directory, self.repo]

        def lookup(*_args, **_kw):
            if moves:
                moves[-1].rename(saved)
            return sha

        def restore(seconds):
            self.now += seconds
            saved.rename(moves.pop())

        with patch.object(watch, "after_merge_sha", lookup), patch.object(watch.time, "sleep", restore):
            self.assertEqual(watch.follow_live(directory), 0)
        self.assertFalse(moves)
        self.assertEqual(record.read_state(directory)["live_at"], self.now)

    def test_expired_follower_leaves_its_failure_for_the_tick(self):
        directory = self.merged(self.declare("exit 1"), age=0)
        with record.record(directory) as current:
            current["health"] = {"command": "exit 1"}
        self.probes.return_value = False, "deployment missing"
        clock = Clock(lambda _seconds: setattr(self, "now", NOW + watch.AFTER_MERGE_WINDOW + 1))
        clock.time = lambda: self.now
        with patch.object(watch, "time", clock):
            self.assertEqual(watch.follow_live(directory), 0)
        self.assertEqual(self.probes.call_count, 1)
        self.assertNotIn("live_at", record.read_state(directory))
        self.assertEqual(self.lines, [])
        self.tick(now=NOW + watch.AFTER_MERGE_WINDOW + 1)
        self.assertEqual(self.probes.call_count, 1)
        self.assertEqual(len(self.lines), 1)
        self.assertIn("deployment missing", self.lines[0][1])

    def test_common_record_write_starts_on_the_merge_without_waiting_for_its_ending(self):
        directory = self.merged(self.declare("exit 0"), age=0)
        with patch.object(record, "time", Mock(time=lambda: NOW)), \
                patch.object(watch, "start_live_probe") as start:
            with record.record(directory) as current:
                current.update(health={"command": "exit 0"}, finished_at=None)
            start.assert_called_once_with(directory)
            with record.record(directory) as current:
                current["finished_at"] = NOW
            start.assert_called_once_with(directory)
            with record.record(directory) as current:
                current["health"]["output"] = "deploying"
            with record.record(directory) as current:
                current.update(live_at=NOW, health={})
            with record.record(directory) as current:
                current["health"] = {"command": "exit 0"}
            start.assert_called_once_with(directory)

    def test_a_late_failed_probe_keeps_another_probes_live_pass(self):
        directory = self.merged(self.declare("exit 1"))

        def another_pass(*_args, **_kw):
            with record.record(directory) as current:
                current["live_at"] = NOW - 1
                current.pop("health", None)
            return False, "old failure"

        self.probes.side_effect = another_pass
        self.tick()
        self.assertEqual(record.read_state(directory)["live_at"], NOW - 1)
        self.assertNotIn("health", record.read_state(directory))
        self.tick(now=NOW + 60)
        self.assertEqual(self.probes.call_count, 1)

    def test_a_watcher_holding_many_descriptors_hears_its_probe_end(self):
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, min(hard, 2048)), hard))
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (soft, hard))
        for _ in range(1030):       # past the 1024 descriptors select can watch
            self.addCleanup(os.close, os.open(os.devnull, os.O_RDONLY))
        self.assertEqual(self.probes(self.repo, "a" * 40, "true"), (True, ""))

    def test_timeout_kills_the_whole_group_and_bounds_reaping(self):
        proc = Mock(pid=12345, returncode=None)

        def start(argv, **kwargs):
            self.assertEqual(argv, ["bash", "-c", "probe"])
            self.assertEqual(kwargs["cwd"], self.repo)
            self.assertEqual(kwargs["env"]["AK_MERGE_SHA"], "a" * 40)
            self.assertTrue(kwargs["start_new_session"])
            kwargs["stdout"].write(b"waiting for deployment\n")
            return proc

        with patch.object(watch.subprocess, "Popen", side_effect=start), \
                patch.object(watch.box, "reaped", return_value=None) as reaped, \
                patch.object(watch.os, "killpg") as kill:
            passed, output = self.probes(self.repo, "a" * 40, "probe")
        self.assertFalse(passed)
        self.assertIn("waiting for deployment", output)
        self.assertIn("timed out", output)
        kill.assert_called_once_with(proc.pid, signal.SIGKILL)
        self.assertEqual([call.args for call in reaped.call_args_list],
                         [(proc.pid, watch.HEALTH_TIMEOUT), (proc.pid, 1)])


if __name__ == "__main__":
    unittest.main()
