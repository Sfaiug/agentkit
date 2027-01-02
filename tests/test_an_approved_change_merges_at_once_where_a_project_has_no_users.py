"""Approval with passing chosen tests can deliver now, even after a conflict or an interruption."""

from contextlib import closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import subprocess
import threading
import time
import unittest
from unittest.mock import Mock, patch

import test_key_every_change_lands_through_the_whole_suite as whole
import test_merge_step as step
from agentkit import (behind, change_rules, config, deliver, gate, gitcall, helper, history, host,
                      land, landing_history, prompts, record, round_tests, roundloop, run,
                      suite_times, verification_delta, verification_patterns, watch)
from fixtures.clock import Clock

RULES = whole.RULES.replace("health:", "users: none\nhealth:")
# finds tests in folders of their own and times each, as a project's runner does
NESTED = whole.NAMED.replace("ls t", "find t -name '*.sh' -type f").replace(
    ' "$@" ||', ' "$@" && echo "PASS  t/${t#t/} (0.1s)" ||')
# a suite that runs just the tests it is handed, kept as the fixture's release.py
HANDED = "sh release.py"
RUNNER = 'while read -r t; do echo "$t" >>"$AK_RAN"; sh "$t" || { echo "$t" >>"$AK_FAILED"; exit 1; }; done <"$AK_ONLY"\n'


class Approved(unittest.TestCase):
    line = whole.EveryChangeLandsThroughTheWholeSuite.line
    start = whole.EveryChangeLandsThroughTheWholeSuite.start

    def test_without_timings_the_first_change_passes_the_whole_suite_before_merging(self):
        line = self.line(**{"AGENTS.md": RULES})
        timings, = (line.home.path / ".agentkit/state").glob("test-times-*.json")
        timings.unlink()
        directory = self.start(line, whole.PROSE)
        state = json.loads((directory / "run.json").read_text())
        self.assertTrue(state["merged"], state)
        self.assertEqual(state["final_check"]["where"], "landing")
        self.assertEqual(line.whole(), 1)
        self.assertNotIn(("alone", ""), line.runs())
        turn = directory.parent / deliver.merge_lock_path(str(line.rig.bare), "origin/main").name
        self.assertFalse(turn.with_suffix(".behind").exists())

    def test_chosen_tests_then_merge_then_whole_suite(self):
        line = self.line(**{"AGENTS.md": RULES})
        first = self.start(line, whole.IMAGE)
        cold = json.loads((first / "run.json").read_text())
        self.assertTrue(cold["merged"], cold)
        self.assertEqual(cold["final_check"]["where"], "landing")
        self.assertEqual(line.whole(), 1)
        chosen = line.runs().count(("alone", ""))
        self.assertGreater(chosen, 0)
        runs = line.home.path / ".agentkit/runs"
        turn = runs / deliver.merge_lock_path(str(line.rig.bare), "origin/main").name
        with turn.with_suffix(".lander.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            directory = self.start(line, whole.PROSE)
            state = json.loads((directory / "run.json").read_text())
            self.assertTrue(state["merged"], state)
            self.assertEqual(state["final_check"]["where"], "behind")
            self.assertGreater(line.runs().count(("alone", "")), chosen)
            self.assertEqual(line.whole(), 1)
            tree = line.rig.origin("rev-parse", "main^{tree}")
            message = line.rig.origin("log", "-1", "--format=%b", "main")
            self.assertTrue(message.endswith(f"\n\nSuite-Follows-Tree: {tree}"), message)
            owed, = json.loads(turn.with_suffix(".behind").read_text())
            self.assertEqual((owed["run"], owed["commit"]), (directory.name, line.rig.head()))
        line.rig.git("config", "remote.origin.fetch", "+refs/heads/ak/*:refs/remotes/origin/ak/*")
        line.rig.git("update-ref", "refs/remotes/origin/main", line.base)
        done = line.home.ak("run", "--lander", turn.name, timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual(line.whole(), 2)
        self.assertIn(tree, json.loads(turn.with_suffix(".green").read_text())["trees"])
        self.assertFalse(turn.with_suffix(".behind").exists())

    def test_a_warm_suite_and_its_replacement_both_pass_before_merging(self):
        line = self.line(**{"AGENTS.md": RULES})
        self.start(line, whole.IMAGE)
        replacement = RULES.replace(whole.SUITE, whole.SUITE + " next")
        directory = self.start(line, {"AGENTS.md": replacement})
        state = json.loads((directory / "run.json").read_text())
        self.assertTrue(state["merged"], state)
        self.assertEqual(state["final_check"]["where"], "landing")
        self.assertEqual((line.whole(), line.whole("next")), (2, 1))

    def test_a_new_test_merges_first_only_where_its_review_ran_it(self):
        line = self.line("t/test_ok.sh", **{"AGENTS.md": RULES, "suite.sh": NESTED, "t/test_ok.sh": "true\n"})
        turn = deliver.merge_lock_path(str(line.rig.bare), "origin/main").with_suffix(".lander.lock").name

        def landed(files):
            state = json.loads((self.start(line, files) / "run.json").read_text())
            self.assertTrue(state["merged"], state)
            return state["final_check"]["where"], line.whole()

        self.assertEqual(landed(whole.IMAGE), ("landing", 1))
        # No timed test beside it: the review leaves it out, so the suite comes first.
        self.assertEqual(landed({"t/bulk/test_new.sh": "true\n"}), ("landing", 2))
        with (line.home.path / ".agentkit/runs" / turn).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)    # what follows the merge waits
            self.assertEqual(landed({"t/test_new.sh": "true\n"}), ("behind", 2))


def contract(suite="true", *, users="real"):
    return f"---\nhealth: none\nusers: {users}\ntests: {suite}\n---\n"


class JoinBench(unittest.TestCase):
    setUp = step.MergeStep.setUp
    review_call = step.MergeStep.review_call

    def chosen(self, lp, command="true", tests=(), **go):
        """The passing go of the review's chosen tests, and the receipt naming them (`tests`, else base.txt)."""
        tests = tests or ["base.txt"]
        head = run.git(lp.wt, "rev-parse", "HEAD")
        receipt = lp.round_dir / f"selection-{head}.json"
        # A file's time can lag the clock by a tick, and a review decides well before it writes.
        round_tests._publish((receipt, lp.run_dir.name, lp.rnd, head), time.time() - 1, None, command,
                             [(test, "edited", None) for test in tests], dict, None)
        with history.check((lp.run_dir, lp.rnd, "chosen", head), command, time.time()) as check:
            check.update({"exit": 0, "selected": dict.fromkeys(tests, 1), **go})
        return receipt

    def passed(self, users="none", kit="", once="true", body="", chosen="true", suite="true", warm="true", **files):
        _, self.owner, wt = step.make_repos(self.root)
        (self.owner / "AGENTS.md").write_text(contract(suite, users=users) + body)
        (self.owner / "release.py").write_text(kit)
        self.advance()
        run.git(wt, "fetch", "origin")
        run.git(wt, "rebase", "origin/main")
        for path, text in files.items():
            (wt / path).parent.mkdir(parents=True, exist_ok=True)
            (wt / path).write_text(text)
        if files:
            run.git(wt, "add", ".")
            run.git(wt, "commit", "-m", "change")
        lp, directory, _ = step.make_loop(self.root, wt)
        review = lp.state["review"]
        review["reviewed_head_sha"] = review["head_sha"]
        prior = directory.with_name("prior")
        history.start_run(prior.name, repo=wt)
        state = {"waiting_on": {"line": deliver.turn_path(lp, lp.upstream).name}}
        identity = {"head_sha": "a" * 40, "tree_sha": "b" * 40}
        with landing_history.check(prior, state, identity, "check", None,
                                   shadow=("c" * 40, identity["tree_sha"], (warm,))) as result:
            with history.check((prior, None, "landing", identity["head_sha"]), warm, time.time()) as check:
                check.update(exit=0)
            result.outcome, result.marks = "pass", [0]
        history.start_run(directory.name, repo="acme")
        if chosen:
            self.chosen(lp, chosen, list(filter(prompts.test_named, files)))
        (directory / "task.md").write_text(
            f"# Work\n\n## Done when\n```bash\ntest -f work.txt\n{once}  # once\n```\n")
        return lp

    def advance(self):
        run.git(self.owner, "add", ".")
        run.git(self.owner, "commit", "-m", "target")
        run.git(self.owner, "push", "origin", "main")

    def parked(self, lp):
        self.assertFalse(deliver.join_line(lp, lp.upstream, lambda: self.fail("delivered")))
        self.assertEqual(lp.state["state"], "waiting")
        self.assertTrue(land.unchecked(lp.state["waiting_on"]))

    def merge(self, lp):
        return deliver.push(lp) and deliver.do_merge(lp, step.URL, lp.upstream)


class Join(JoinBench):
    def test_a_first_suite_needs_the_line(self):
        lp = self.passed(suite="none", once="", chosen=None, **{"AGENTS.md": contract("exit 4", users="none")})
        self.parked(lp)
        self.assertEqual(land._landing_checks(lp.run_dir, lp.state, lp.wt, lp.base_sha), ("exit 4",))

    def test_a_checkout_fallback_cannot_make_a_first_suite_look_unchanged(self):
        lp = self.passed(suite="", once="", **{"AGENTS.md": contract(users="none")})
        self.assertEqual(gitcall.declared_suite(lp.wt, ref=lp.base_sha), "true")
        self.parked(lp)

    def test_an_unreadable_candidate_cannot_count_as_no_suite(self):
        lp = self.passed(suite="none", once="", chosen=None,
                         **{"AGENTS.md": contract("none", users="none") + "# acme\n"})
        self.assertTrue(self.decided(lp))
        blob = run.git(lp.wt, "rev-parse", "HEAD:AGENTS.md")
        path = run.git(lp.wt, "rev-parse", "--git-path", f"objects/{blob[:2]}/{blob[2:]}")
        (lp.wt / path).unlink()
        self.assertFalse(self.decided(lp))

    def test_a_discovered_replacement_needs_the_line(self):
        lp = self.passed(**{"AGENTS.md": "---\nhealth: none\nusers: none\n---\n",
                            "test.sh": "#!/bin/sh\ntest -f work.txt\n"})
        self.parked(lp)
        self.assertEqual(land._landing_checks(lp.run_dir, lp.state, lp.wt, lp.base_sha), ("true", "sh test.sh"))

    def test_a_replacement_needs_both_commands_on_its_own_tree(self):
        replacement = "test -s work.txt"
        lp = self.passed(**{"AGENTS.md": contract(replacement, users="none")})
        self.assertFalse(self.decided(lp))
        lp.state.update(line_pass=deliver._approval(lp.state), line_checks=["true"],
                        line_tree=lp.state["review"]["tree_sha"])
        self.assertFalse(self.decided(lp))
        lp.state["line_checks"].append(replacement)
        self.assertTrue(self.decided(lp))
        lp.state["line_tree"] = run.git(lp.wt, "rev-parse", "origin/main^{tree}")
        self.assertFalse(self.decided(lp))

    def test_a_replacement_keeps_its_place_when_the_target_moves_during_landing(self):
        lp = self.passed(**{"AGENTS.md": contract("test -s work.txt", users="none")})
        self.parked(lp)
        wait = lp.state["waiting_on"]
        joined = wait["joined"]
        tree = lp.state["review"]["tree_sha"]
        wait.update(land=tree, after={})
        checks = land._landing_checks(lp.run_dir, lp.state, lp.wt, lp.base_sha)
        self.assertEqual(checks, ("true", "test -s work.txt"))
        land.note(deliver.turn_path(lp, lp.upstream), [tree], lp.run_dir.name, checks=checks)
        (self.owner / "other").write_text("merged meanwhile")
        self.advance()
        self.parked(lp)
        self.assertEqual(lp.state["waiting_on"]["joined"], joined)
        self.assertNotEqual(lp.state["review"]["tree_sha"], tree)

    def test_an_old_review_without_a_known_head_waits_only_if_there_is_a_suite(self):
        lp = self.passed(once="")
        del lp.state["review"]["reviewed_head_sha"]
        self.parked(lp)
        lp.state.pop("waiting_on")
        (self.owner / "AGENTS.md").write_text(contract("none", users="none"))
        self.advance()
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})

    def test_a_saved_early_decision_needs_the_target_command_even_on_the_same_tip(self):
        lp = self.passed(chosen="other")
        lp.state["waiting_on"] = {"line": deliver.turn_path(lp, lp.upstream).name, "joined": 1,
                                  "land": lp.state["review"]["tree_sha"], "behind": True, "tip": lp.base_sha}
        self.parked(lp)

    def test_a_saved_early_delivery_losing_health_must_run_the_whole_suite(self):
        lp = self.passed()
        with patch.object(deliver, "merge_lock", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            deliver.join_line(lp, lp.upstream, self.fail)
        lp.state = record.read_state(lp.run_dir)
        self.assertTrue(lp.state["waiting_on"]["behind"])
        (self.owner / "AGENTS.md").write_text("---\nusers: none\ntests: true\n---\n")
        self.advance()
        self.parked(lp)
        lp.state["waiting_on"].update(land=lp.state["review"]["tree_sha"], after={})
        with patch.object(deliver.shutil, "which", return_value="/fixture/gh"), \
                patch.object(deliver, "rights", return_value=("acme/widget", "WRITE")), \
                self.assertRaisesRegex(run.Blocked, "health:"):
            deliver.merge(lp)
        self.assertEqual(lp.state["final_check"]["outcome"], "passed")

    def decided(self, lp, **how):
        return deliver._merges_ahead(lp, run.git(lp.wt, "rev-parse", "origin/main"),
                                     deliver.turn_path(lp, lp.upstream).name, **how)[0]

    def ahead(self, lp, *tests, **go):
        """Whether HEAD merges first where its review chose `tests`, nothing else on record."""
        head = lp.state["review"]["reviewed_head_sha"] = run.git(lp.wt, "rev-parse", "HEAD")
        (lp.round_dir / f"selection-{head}.json").unlink(missing_ok=True)
        with closing(history._connect()) as db, db:
            db.execute("DELETE FROM checks WHERE run_id=?", (lp.run_dir.name,))
        self.receipt = self.chosen(lp, tests=tests, **go)
        return self.decided(lp)

    def commit(self, lp):
        run.git(lp.wt, "add", "-A")
        run.git(lp.wt, "commit", "-m", "more")

    def integrate_target(self, lp):
        self.advance()
        run.git(lp.wt, "fetch", "origin")
        run.git(lp.wt, "rebase", "origin/main")

    def test_a_short_suite_owes_its_untimed_peers_unless_the_review_ran_them_whole(self):
        lp = self.passed()
        peer, missing = "t/test_ok.sh", "t/limit_test.sh"
        (self.owner / "t").mkdir()
        for path in (peer, missing, "t/helper.sh", "t/test_other.py", "test_elsewhere.sh"):
            (self.owner / path).write_text("true\n")
        (self.owner / missing).chmod(0o755)
        (self.owner / "t/test_link.sh").symlink_to("test_ok.sh")
        self.integrate_target(lp)
        times = suite_times._path(gitcall.repository_ids(lp.wt)[1])

        times.write_text(json.dumps({"./" + peer: round_tests.LONGEST}))
        self.assertFalse(self.ahead(lp, peer))
        # A check predating the saved timing evidence cannot borrow another run's later report.
        times.write_text(json.dumps({peer: 1, missing: 1}))
        self.assertFalse(self.decided(lp))
        times.write_text(json.dumps({peer: round_tests.LONGEST + 1}))
        self.assertFalse(self.decided(lp))
        times.write_text(json.dumps({peer: 1, "": {peer: {"another version": 1}}}))
        self.assertFalse(self.ahead(lp, missing + "::case"))
        self.assertFalse(self.ahead(lp, missing, selected=None))
        self.assertTrue(self.ahead(lp, "./" + missing))
        times.write_text(json.dumps({peer: 1, missing + "::case": 2}))
        self.assertFalse(self.ahead(lp, peer, missing + "::case"))
        times.write_text(json.dumps({"./" + peer + "::case": 1}))
        self.assertFalse(self.ahead(lp, peer))
        times.write_text(json.dumps({peer: round_tests.LONGEST, peer + "::case": 0.1}))
        self.assertTrue(self.ahead(lp, peer))
        times.write_text(json.dumps({peer: 1, "./" + missing: 1}))
        self.assertTrue(self.ahead(lp))
        with patch.object(verification_delta, "LIMIT", times.stat().st_size):
            self.assertFalse(self.decided(lp))   # the directory listing cannot fit
        # A stale path, a link and a helper cannot establish a test group.
        (lp.wt / "t/test_gone.sh").write_text("true\n")
        times.write_text(json.dumps({"t/test_gone.sh": 1, "t/test_link.sh": 1, "t/helper.sh": 1}))
        self.assertTrue(self.decided(lp))

    def test_delivery_keeps_the_selectors_prices_through_a_restart(self):
        lp = self.passed(chosen=None)
        peer, missing = "test_one.sh", "test_two.sh"
        for path in (peer, missing):
            (self.owner / path).write_text("true\n")
        self.integrate_target(lp)
        lp.state.update(run_id=lp.run_dir.name, base_sha=run.git(lp.wt, "rev-parse", "origin/main"))
        lp.validation = gitcall.commit_identity(lp.wt)
        times = suite_times._path(gitcall.repository_ids(lp.wt)[1])
        times.write_text(json.dumps({peer: 1}))

        def check(lp, named, head):
            command, tests = named
            self.assertEqual(tests, [peer])
            # Another run writes even before the first chosen group starts.
            times.write_text(json.dumps({peer: 1, missing: round_tests.LONGEST}))
            with history.check((lp.run_dir, lp.rnd, "chosen", head), command, time.time()) as done:
                done.update(exit=0, selected={peer: 1})
            return True, ""

        with patch.object(roundloop, "chosen_tests", check):
            self.assertEqual(roundloop.review(lp, "work", True, ""), "PASS")
        lp.state = record.read_state(lp.run_dir)
        self.assertFalse(self.decided(lp))
        times.write_text(json.dumps({peer: 1, missing: 1}))
        self.assertFalse(self.decided(lp))

    def test_a_large_suite_can_still_merge_ahead_with_more_than_a_megabyte_of_timings(self):
        lp = self.passed(chosen=None)
        raw = json.dumps({f"packages/module-{n:05}/src/components/__tests__/test_component_{n:05}.py": 1.5
                          for n in range(15000)})
        self.assertGreater(len(raw), verification_delta.LIMIT)
        suite_times._path(gitcall.repository_ids(lp.wt)[1]).write_text(raw)
        self.assertTrue(self.ahead(lp))

    def test_unreadable_or_ambiguous_times_cannot_establish_coverage(self):
        lp = self.passed()
        times = suite_times._path(gitcall.repository_ids(lp.wt)[1])
        for raw in ('null', '{"test_a.py":1,"test_a.py":2}', '{"test_a.py":Infinity}', '{"test_a.py":false}'):
            times.write_text(raw)
            self.assertFalse(self.decided(lp), raw)
        times.write_text("{}")
        self.assertTrue(self.decided(lp))
        with patch.object(verification_patterns, "MAX_CHANGE_BYTES", 1):
            self.assertFalse(self.decided(lp))

    def test_an_untimed_peer_needs_proof_on_its_integrated_version(self):
        lp = self.passed()
        peer, missing = "test_ok.sh", "test_limit.sh"
        before = run.git(lp.wt, "rev-parse", "HEAD")
        for name in (peer, missing):
            (self.owner / name).write_text("true\n")
        self.integrate_target(lp)
        suite_times._path(gitcall.repository_ids(lp.wt)[1]).write_text(json.dumps({peer: 1}))
        self.assertTrue(self.ahead(lp, missing))
        (self.owner / missing).write_text("false\n")
        self.integrate_target(lp)
        self.assertFalse(self.decided(lp))
        (lp.wt / missing).unlink()
        run.git(lp.wt, "replace", "HEAD", before)
        self.assertFalse(self.ahead(lp, peer))

    def test_an_added_test_needs_proof_that_its_whole_file_ran(self):
        new = "t/bulk/test_limit.sh"
        lp = self.passed(**{new: "true"})
        self.assertTrue(self.ahead(lp, "t/ok.sh", "./" + new))
        for name in ("t/ok.sh", new + "::limit", new + "#1", "bulk/test_limit.sh", "t/../" + new):
            self.assertFalse(self.ahead(lp, name), name)
        # Named as not there (AK_NOT_THERE), it leaves a green go without its time.
        self.assertFalse(self.ahead(lp, new, selected=None))

        self.assertTrue(self.ahead(lp, new))
        saved = json.loads(self.receipt.read_text())
        for wrong in ({"command_fingerprint": "0" * 64}, {"head_sha": "a" * 40}, {"run_id": "other"},
                      {"round": lp.rnd + 1}, {"tests": []}, {"tests": [{"name": new}, {"name": "t/ok.sh"}]}):
            self.receipt.write_text(json.dumps({**saved, **wrong}))
            self.assertFalse(self.decided(lp), wrong)
        self.receipt.unlink()
        self.assertFalse(self.decided(lp))

        # A resumed review can choose again, while the receipt keeps the first choice.
        self.ahead(lp, new)
        self.chosen(lp, tests=["t/ok.sh"])
        self.assertFalse(self.decided(lp))

    def test_an_added_test_that_git_cannot_show_as_run_waits(self):
        lp = self.passed()
        plain = run.git(lp.wt, "rev-parse", "HEAD")
        for name in ("t/test_a#b.sh", "t/test_a::b.sh", "t/test_a b.sh"):
            (lp.wt / "t").mkdir(exist_ok=True)
            (lp.wt / name).write_text("true")
            self.commit(lp)
            self.assertFalse(self.ahead(lp, name), name)
            run.git(lp.wt, "reset", "--hard", plain)
        (lp.wt / "test_link.sh").symlink_to("work.txt")
        self.commit(lp)
        self.assertFalse(self.ahead(lp, "test_link.sh"))
        run.git(lp.wt, "replace", "HEAD", plain)
        self.assertFalse(self.ahead(lp, "t/ok.sh"))

        run.git(lp.wt, "reset", "--hard", plain)
        self.assertTrue(self.ahead(lp, "t/ok.sh"))
        with patch.object(gitcall, "git_bytes", side_effect=config.Error("unreadable")):
            self.assertFalse(self.decided(lp))

    def test_a_regular_test_replacing_a_link_needs_proof_that_it_ran(self):
        lp = self.passed()
        name = "test_release.sh"
        (self.owner / name).symlink_to("release.py")
        self.advance()
        run.git(lp.wt, "fetch", "origin")
        run.git(lp.wt, "rebase", "origin/main")
        (lp.wt / name).unlink()
        (lp.wt / name).write_text("true\n")
        self.commit(lp)
        self.assertFalse(self.ahead(lp, "t/ok.sh"))
        self.assertTrue(self.ahead(lp, name))

    def test_a_moved_test_waits_once_a_rebase_brings_it_the_targets_edits(self):
        lines = [f"echo {n}\n" for n in range(20)]
        lp = self.passed(kit="".join(lines))
        run.git(lp.wt, "mv", "release.py", "test_release.sh")
        self.commit(lp)
        self.assertFalse(self.ahead(lp, "t/ok.sh"))
        self.assertTrue(self.ahead(lp, "test_release.sh"))
        for path, text, ahead in (("other", "unrelated", True), ("release.py", "".join(["false\n", *lines]), False)):
            (self.owner / path).write_text(text)
            self.advance()
            run.git(lp.wt, "fetch", "origin")
            run.git(lp.wt, "rebase", "origin/main")
            self.assertEqual(self.decided(lp), ahead, path)
        self.assertIn("false", (lp.wt / "test_release.sh").read_text())

    def chose_limit(self, price, **extra):
        lp = self.passed(suite=HANDED, warm=HANDED, kit=RUNNER, once="", chosen=None, price=price, **extra)
        (self.owner / "t").mkdir()
        (self.owner / "t/ok.sh").write_text("true\n")
        self.limit(98)
        self.integrate_target(lp)
        self.assertEqual(self.ahead(lp, "./t/limit.sh", "t/limit.sh", "t/ok.sh", command=HANDED), not extra)
        lp.state["review"].update(gitcall.commit_identity(lp.wt))
        lp.write()
        return lp

    def limit(self, least, *, push=False):
        (self.owner / "t/limit.sh").write_text(f'test "$(cat price)" -ge {least}\n')
        if push:
            self.advance()

    def drop_checks(self, kind="chosen-moved", how="DELETE FROM checks"):
        with closing(history._connect()) as db, db:
            db.execute(f"{how} WHERE kind=?", (kind,))

    @contextmanager
    def goes(self, lp, effect=step.REAL_DONE_WHEN):
        """The goes of changed chosen tests on the real runner, never under the merge lock."""
        go, others = Mock(side_effect=effect), gate.run_done_when
        def check(*args, **kwargs):
            if kwargs["checked"][2] != "chosen-moved":
                return others(*args, **kwargs)
            with (config.RUNS / deliver.turn_path(lp, lp.upstream).name).open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return go(*args, **kwargs)
        with patch.object(gate, "run_done_when", check):
            yield go

    def test_a_chosen_test_the_target_changed_passes_on_the_combined_commit_before_delivery(self):
        lp = self.chose_limit("101")
        self.limit(100, push=True)
        with self.goes(lp) as go:
            self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        go.assert_called_once()
        self.assertEqual(go.call_args.kwargs["only"], ["./t/limit.sh", "t/limit.sh"])   # a test can read $0
        self.assertEqual(lp.state["final_check"], {"where": "behind"})
        with closing(history._connect(readonly=True)) as db:
            rows = list(db.execute("SELECT kind, tree, exit FROM checks WHERE command=? AND run_id=? AND kind<>'chosen'", (HANDED, lp.run_dir.name)))
        self.assertEqual(rows, [("chosen-moved", run.git(lp.wt, "rev-parse", "HEAD"), 0)])

    def test_a_changed_chosen_test_gets_one_go_on_each_combined_commit(self):
        lp = self.chose_limit("99")
        self.limit(100, push=True)
        with self.goes(lp) as go:
            for _ in range(2):      # failed there, it is not asked again
                self.parked(lp)
                lp.state.pop("waiting_on")
            go.assert_called_once()
        self.limit(99, push=True)
        with self.goes(lp, KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            deliver.join_line(lp, lp.upstream, self.fail)
        lp.state = record.read_state(lp.run_dir)
        with self.goes(lp) as go:
            self.parked(lp)         # nor where its go was cut off
            go.assert_not_called()

    def test_a_repeat_of_chosen_tests_keeps_its_place_in_line_through_a_restart(self):
        lp = self.chose_limit("101")
        line, tree = deliver.turn_path(lp, lp.upstream), lp.state["review"]["tree_sha"]
        lp.state["waiting_on"] = {"line": line.name, "joined": 7, "land": tree, "behind": True, "tip": "old"}
        lp.write()
        self.limit(99, push=True)
        with (patch.object(deliver, "land_from_line", side_effect=deliver._Reintegrate("moved", "origin/main")),
              self.goes(lp, KeyboardInterrupt) as go, self.assertRaises(KeyboardInterrupt)):
            run.git(lp.wt, "fetch", "origin")
            deliver.join_line(lp, lp.upstream, self.fail)
        go.assert_called_once()
        cut = record.read_state(lp.run_dir)
        self.assertNotIn("waiting_on", cut)
        place = cut["line_joined"]
        self.assertEqual(place, {"line": line.name, "joined": 7})
        for saved, keeps in ((place, True), ({**place, "line": "other"}, False), ([7], False), (None, False),
                             *(({**place, "joined": bad}, False)
                               for bad in ("7", True, None, -1, float("nan"), 10 ** 400))):
            with self.subTest(saved=str(saved)[:60]):
                lp.state = {**json.loads(json.dumps(cut)), "line_joined": saved}
                self.parked(lp)
                self.assertEqual(lp.state["waiting_on"]["joined"] == 7, keeps)
                self.assertGreater(lp.state["waiting_on"]["joined"], 0)
                self.assertNotIn("line_joined", record.read_state(lp.run_dir))
        for state, keeps in (("interrupted", True), ("error", True), ("pass", False), ("fail", False)):
            record.save_state(lp.run_dir, {**cut, "state": state})
            self.assertEqual("line_joined" in record.read_state(lp.run_dir), keeps, state)
        log = lp.run_dir / "red.log"
        log.write_text("red\n")
        for landing in (True, False):
            lp.state = {**json.loads(json.dumps(cut)), "own_pr": True, "head_sha": tree}
            deliver.fail_pr_landing(lp, {"line": "red", "log": str(log)}, landing=landing)
            self.assertNotIn("line_joined", lp.state)

    def test_a_target_moving_again_before_the_lock_gets_a_go_of_its_own(self):
        lp = self.chose_limit("101")
        self.limit(100, push=True)
        with self.goes(lp) as go:
            with patch.object(deliver, "merge_lock", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                deliver.join_line(lp, lp.upstream, self.fail)
            lp.state = record.read_state(lp.run_dir)
            with self.assertRaises(KeyboardInterrupt):      # resumed, it delivers on the pass it has
                deliver.join_line(lp, lp.upstream, Mock(side_effect=KeyboardInterrupt))
            joined, head = json.dumps(lp.state), run.git(lp.wt, "rev-parse", "HEAD")
            # The same files, as a test can still count commits; a limit it fails; its tests, then one of
            # them, as the review ran them, which another file can break.
            for least, lands, ran, more in ((100, True, 2, []), (102, False, 3, []), (98, False, 3, []),
                                            (100, False, 3, ["t/ok.sh"])):
                self.limit(least)
                run.git(self.owner, "commit", "--allow-empty", "-am", "release")
                run.git(self.owner, "push", "origin", "main")
                lp.state = json.loads(joined)
                [asked.extend(more) for asked in lp.state["moved_tests"].values()]
                run.git(lp.wt, "reset", "--hard", head)
                self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True)) if lands else self.parked(lp)
                self.assertEqual(go.call_count, ran)
        lp.state, lock = json.loads(joined), deliver.merge_lock
        run.git(lp.wt, "reset", "--hard", head)
        lp.state.update(line_pass=deliver._approval(lp.state), line_checks=[HANDED], line_tree=lp.state["review"]["tree_sha"])
        for least, act in ((97, lambda: (self.limit(100), (self.owner / "other").write_text("restored\n"), self.advance())),
                           (96, self.drop_checks),
                           (95, lambda: (self.limit(102), (self.owner / "AGENTS.md").write_text(contract("none", users="none")), self.advance()))):
            lp.state.pop("waiting_on", None)
            self.limit(least, push=True)
            with self.goes(lp) as go, patch.object(deliver, "merge_lock", lambda *a, f=act: (f(), lock(*a))[1]):
                self.parked(lp)
            go.assert_called_once()
            lp.state.pop("line_pass", None)

    def test_a_saved_full_pass_stands_once_the_chosen_tests_the_target_changed_pass_again(self):
        lp = self.chose_limit("99", users="real", billing="99")
        self.parked(lp)
        tree = lp.state["review"]["tree_sha"]
        lp.state["waiting_on"].update(land=tree, after={})
        land.note(deliver.turn_path(lp, lp.upstream), [tree], lp.run_dir.name, checks=[HANDED, "sh ./release.py"])
        saved, head = json.dumps(lp.state), run.git(lp.wt, "rev-parse", "HEAD")
        with self.goes(lp) as go:
            (self.owner / "other").write_text("unrelated\n")
            self.advance()
            self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
            go.assert_not_called()
            for least, act, ran, lands in (
                    (97, lambda: None, 1, True), (100, lambda: None, 1, False),
                    # A file that printed no time leaves a gap in the review's record. The suite ran it since.
                    (96, lambda: self.drop_checks("chosen", "UPDATE checks SET selected_times=NULL"), 1, True),
                    (95, lambda: lp.state["review"].pop("reviewed_head_sha"), 0, False),
                    (94, lambda: (self.owner / "AGENTS.md").write_text(contract("sh ./release.py", users="real")), 1, True),
                    # Without its whole record nobody knows what the review ran: the suite decides.
                    (93, lambda: self.drop_checks("chosen"), 0, False),
                    (92, lambda: (self.receipt.unlink(), lp.state.update(chosen_times={lp.state["review"]["reviewed_head_sha"]: {}})), 0, False)):
                lp.state = json.loads(saved)
                run.git(lp.wt, "reset", "--hard", head)
                act()
                self.limit(least, push=True)
                go.reset_mock()
                with self.subTest(least):
                    self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True)) if lands else self.parked(lp)
                    self.assertEqual(go.call_count, ran)

    def test_a_saved_full_pass_after_a_failed_selection_needs_all_it_chose_to_pass_again_risky_or_not(self):
        new = "t/test_price.sh"
        lp = self.chose_limit("101", users="real", **{new: "true\n"})
        (self.owner / "t/limit.sh").write_text('test "$(cat price)" -ge "$(cat floor)"\n')
        (self.owner / "floor").write_text("121")
        (self.owner / "t/link.sh").symlink_to("ok.sh")
        (self.owner / "t/gone.sh").write_text("true\n")
        self.integrate_target(lp)
        chose = ["./t/limit.sh", "t/limit.sh", "t/ok.sh", new]
        self.assertFalse(self.ahead(lp, *chose, command=HANDED, exit=1, selected=None))
        lp.state["review"].update(gitcall.commit_identity(lp.wt), risk={"kind": "none", "why": "prices only"})
        (self.owner / "floor").write_text("100")
        (self.owner / "t/link.sh").unlink()
        (self.owner / "t/link.sh").write_text("true\n")
        (self.owner / "t/gone.sh").unlink()
        self.advance()
        self.parked(lp)
        tree = lp.state["review"]["tree_sha"]
        lp.state["waiting_on"].update(land=tree, after={})
        land.note(deliver.turn_path(lp, lp.upstream), [tree], lp.run_dir.name, checks=[HANDED])
        saved, head = json.dumps(lp.state), run.git(lp.wt, "rev-parse", "HEAD")
        lp.state.update(line_pass=deliver._approval(lp.state), line_checks=[HANDED], line_tree=tree)
        self.assertTrue(self.decided(lp))       # on the very tree that passed nothing runs again
        receipt, at = json.loads(self.receipt.read_text()), self.receipt.stat().st_mtime_ns

        def named(*tests):
            self.receipt.write_text(json.dumps({**receipt, "tests": [{"name": test} for test in tests]}))
            os.utime(self.receipt, ns=(at, at))
        for floor, act, ran, lands in (
                ("99", lambda: None, chose, True), ("102", lambda: None, chose, False),
                ("98", lambda: lp.state["review"].update(risk={"kind": "access", "why": "paid access"}), chose, True),
                ("97", lambda: named(new, "t/ok.sh"), [new, "t/ok.sh"], True),
                ("96", lambda: named("t/limit.sh", "t/ok.sh"), None, False),    # without the test it adds
                ("95", lambda: named(new, "t/link.sh"), None, False),           # a link when reviewed
                ("93", lambda: named(new, "t/gone.sh"), [new], True),           # gone before the whole check
                ("94", self.receipt.unlink, None, False)):                      # nobody knows what failed
            lp.state = json.loads(saved)
            run.git(lp.wt, "reset", "--hard", head)
            act()
            (self.owner / "floor").write_text(floor)
            self.advance()
            with self.subTest(floor), self.goes(lp) as go:
                self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True)) if lands else self.parked(lp)
                self.assertEqual([call.kwargs["only"] for call in go.call_args_list], [sorted(ran)] if ran else [])

    def test_a_full_pass_asks_nothing_of_a_chosen_test_gone_before_its_check(self):
        lp, t = self.chose_limit("99", users="real", billing="99"), self.owner / "t"
        (t / "link.sh").symlink_to("ok.sh")
        self.integrate_target(lp)
        saved, head = json.dumps(lp.state), run.git(lp.wt, "rev-parse", "HEAD")
        drop, folder = (t / "ok.sh").unlink, lambda: (t.rename(self.owner / "u"), t.symlink_to("u"))
        for case, path, before, stacked, since, ran, lands in (
                ("the target dropped it before", "t/ok.sh", drop, "none", None, [], True),
                ("one checked with it drops it", "t/ok.sh", None, "t/ok.sh", None, [["t/ok.sh"]], True),
                ("the target dropped it since", "t/ok.sh", None, "none", drop, [], False),
                ("it was a link", "t/link.sh", (t / "link.sh").unlink, "none", None, [], False),
                ("its folder is a link", "t/ok.sh", folder, "none", None, [], False)):
            lp.state = json.loads(saved)
            run.git(lp.wt, "reset", "--hard", head)
            self.ahead(lp, "t/limit.sh", path, command=HANDED)
            (t / "ok.sh").write_text("true\n")
            (self.owner / "other").write_text(case)
            if before:
                before()
            self.integrate_target(lp)
            lp.state["review"].update(gitcall.commit_identity(lp.wt))
            self.parked(lp)
            run.git(lp.wt, "rm", "-q", "--cached", "--ignore-unmatch", stacked)
            tree, tested = lp.state["review"]["tree_sha"], run.git(lp.wt, "write-tree")
            run.git(lp.wt, "reset", "--hard")
            lp.state["waiting_on"].update(land=tree, tested=tested, after={}, behind=True)
            land.note(deliver.turn_path(lp, lp.upstream), [tree], lp.run_dir.name, checks=[HANDED], tested=tested)
            (self.owner / "other").write_text("moved on")
            if since:
                since()
            self.advance()
            with self.subTest(case), self.goes(lp) as go:
                self.assertEqual(bool(deliver.join_line(lp, lp.upstream, lambda: True)), lands)
                self.assertEqual([call.kwargs["only"] for call in go.call_args_list], ran)

    def _failed_selection_batch(self):
        """A change whose failed selection passed a whole batch, ready for a moved target."""
        lp = self.chose_limit("101")
        (self.owner / "t/limit.sh").write_text('test "$(cat price)" -ge "$(cat floor)"\n')
        (self.owner / "floor").write_text("121")
        self.integrate_target(lp)
        self.assertFalse(self.ahead(lp, "./t/limit.sh", "t/limit.sh", "t/ok.sh", command=HANDED, exit=1, selected=None))
        lp.state["review"].update(gitcall.commit_identity(lp.wt))
        (self.owner / "floor").write_text("100")
        self.advance()
        self.parked(lp)
        tree = lp.state["review"]["tree_sha"]
        lp.state["waiting_on"].update(land=tree, after={})
        land.note(deliver.turn_path(lp, lp.upstream), [tree], lp.run_dir.name, checks=[HANDED])
        return lp, json.dumps(lp.state), run.git(lp.wt, "rev-parse", "HEAD")

    def stacked(self, lp, **wait):
        """`lp` green in a batch on top of a change that did not land, its limit read through a helper."""
        (lp.wt / "earlier").write_text("only that change\n")
        run.git(lp.wt, "add", "earlier")
        tree = run.git(lp.wt, "write-tree")
        run.git(lp.wt, "reset", "--hard")
        turn = deliver.turn_path(lp, lp.upstream)
        lp.state["waiting_on"] = {"line": turn.name, "joined": 7, "land": tree, "after": {"earlier": "a" * 40}, **wait}
        lp.write()
        land.note(turn, [tree], lp.run_dir.name, checks=[HANDED])
        return json.dumps(lp.state), run.git(lp.wt, "rev-parse", "HEAD")

    def chose_floor(self, price="101", **extra):
        def helper(_least):
            (self.owner / "t/limit.sh").write_text('test "$(cat price)" -ge "$(cat floor)"\n')
            (self.owner / "floor").write_text("98")
        with patch.object(self, "limit", helper):
            return self.chose_limit(price, **extra)

    def floor(self, least):
        (self.owner / "floor").write_text(least)
        self.advance()

    def test_a_batch_member_whose_predecessor_did_not_land_goes_on_its_own_checks(self):
        lp = self.chose_floor()
        saved, head = self.stacked(lp)
        old = {"line_pass": "c" * 40, "line_head": "d" * 40, "line_checks": [HANDED], "line_tree": "9" * 40}
        lp.state.update(old)
        with self.goes(lp) as go:       # on the very tree its selection passed nothing runs again
            self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
            go.assert_not_called()
        self.assertEqual(lp.state["final_check"], {"where": "behind"})
        self.assertTrue({*old, "recheck_chosen"}.isdisjoint(lp.state))
        for least, lands in (("99", True), ("102", False)):
            lp.state = json.loads(saved)
            run.git(lp.wt, "reset", "--hard", head)
            self.floor(least)
            with self.subTest(least), self.goes(lp) as go:
                self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True)) if lands else self.parked(lp)
                self.assertEqual([call.kwargs["only"] for call in go.call_args_list], [["./t/limit.sh", "t/limit.sh", "t/ok.sh"]])
                self.assertNotIn("recheck_chosen", lp.state)
        self.assertEqual(lp.state["waiting_on"]["joined"], 7)

    def test_a_member_going_on_its_own_checks_owes_them_all_through_a_stop_and_a_moving_target(self):
        lp = self.chose_floor()
        self.stacked(lp)
        with patch.object(roundloop, "integrate", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            deliver.join_line(lp, lp.upstream, self.fail)
        lp.state = record.read_state(lp.run_dir)
        self.assertEqual((lp.state["line_joined"]["joined"], lp.state["recheck_chosen"]), (7, True))
        lock, floors = deliver.merge_lock, ["102"]

        def moves(*args):       # only after the first decision, which needed no go
            if floors:
                self.floor(floors.pop())
            return lock(*args)
        with self.goes(lp) as go, patch.object(deliver, "merge_lock", moves):
            self.parked(lp)
        go.assert_called_once()
        self.assertEqual(go.call_args.kwargs["only"], ["./t/limit.sh", "t/limit.sh", "t/ok.sh"])
        self.assertEqual(lp.state["waiting_on"]["joined"], 7)

    def test_a_member_without_its_own_proof_waits_for_the_whole_check_again(self):
        lp = self.chose_floor()
        saved, head = self.stacked(lp)
        turn, tree = deliver.turn_path(lp, lp.upstream), lp.state["waiting_on"]["land"]
        now = deliver._approval(lp.state)
        for change in ({"landing_reds": 1}, {"line_pass": "c" * 40}, {"line_head": "d" * 40},
                       {"line_pass": "c" * 40, "line_head": None}, {"line_pass": now, "line_head": "d" * 40},
                       {"line_pass": "c" * 40, "line_head": head}, {"over": ["old"]}, {"checks": ["other"]}):
            lp.state = json.loads(saved)
            if "over" in change:
                lp.state["waiting_on"].update(change)
            elif "checks" in change:
                land.note(turn, [tree], lp.run_dir.name, **change)
            else:
                lp.state.update(change)
            with self.subTest(change), patch.object(roundloop, "integrate", side_effect=self.fail):
                self.parked(lp)
                self.assertEqual(lp.state["waiting_on"]["joined"], 7)

        land.note(turn, [tree], lp.run_dir.name, checks=[HANDED])
        aside = self.receipt.with_suffix(".aside")
        for name, act, undo in (
                ("receipt", lambda: self.receipt.rename(aside), lambda: aside.rename(self.receipt)),
                ("rerun", lambda: self.drop_checks("chosen", "UPDATE checks SET rerun=1"),
                 lambda: self.drop_checks("chosen", "UPDATE checks SET rerun=0")),
                ("times", lambda: self.drop_checks("chosen", "UPDATE checks SET selected_times=NULL"), lambda: None),
                ("go", lambda: self.drop_checks("chosen"), lambda: None)):
            lp.state = json.loads(saved)
            act()
            with self.subTest(name), patch.object(roundloop, "integrate", side_effect=self.fail):
                self.parked(lp)
            undo()

    def test_a_risky_member_waits_for_the_whole_check_again(self):
        lp = self.chose_floor(users="real", billing="99")
        for kind, lands in (("none", True), ("access", False)):
            lp.state["review"]["risk"] = {"kind": kind, "why": "accounts"}
            self.stacked(lp)
            with self.subTest(kind):
                self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True)) if lands else self.parked(lp)

    def test_a_long_moved_selection_runs_groups_side_by_side_and_proves_every_group(self):
        lp, saved, head = self._failed_selection_batch()
        prices = {"t/limit.sh": 1, "./t/limit.sh": 0.0, "t/ok.sh": 1}
        snap = suite_times.snapshot(lp.wt)
        for fault, floor in (("clean", "99"), ("miss", "98"), ("extra", "97"), ("flaky", "96"),
                             ("missing", "95"), ("none", "94"), ("moved", "93"), ("red", "102"), ("lost", "92")):
            lp.state = json.loads(saved)
            run.git(lp.wt, "reset", "--hard", head)
            self.drop_checks()
            with closing(history._connect()) as db, db:
                db.execute("DROP TRIGGER IF EXISTS drop_second")
                if fault == "lost":
                    db.execute("CREATE TRIGGER drop_second BEFORE INSERT ON checks "
                               "WHEN NEW.kind='chosen-moved' AND NEW.split_id LIKE '%:2/2' "
                               "BEGIN SELECT RAISE(FAIL, 'lost'); END")
            (self.owner / "floor").write_text(floor)
            (self.owner / "t/ok.sh").write_text(f"echo OK-{fault}\n")
            self.advance()
            counts, groups, seen_checks, seen_snaps = [], [], [], []
            held, lock_check, original = threading.Barrier(2, timeout=30), threading.Lock(), gate.run_done_when

            def invoke(*args, **kw):
                if kw.get("checked", ("", "", ""))[2] != "chosen-moved":
                    return original(*args, **kw)
                with lock_check, (config.RUNS / deliver.turn_path(lp, lp.upstream).name).open("a") as lk:
                    fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
                counts.append(kw["checked"])
                groups.append(kw["only"])
                seen_checks.append(getattr(gitcall._RUN_CONTEXT, "check", None))
                seen_snaps.append(getattr(gate._GATE_HELD, "times", None))
                self.assertIs(kw["night"], True)
                self.assertIs(kw["retry_commands"], False)
                self.assertEqual(kw["shard"], "1/1")
                held.wait()
                res = step.REAL_DONE_WHEN(*args, **kw)
                if "t/ok.sh" in kw["only"]:
                    if fault == "miss":
                        kw["seen"].clear()
                    elif fault == "extra":
                        kw["seen"].append("else.sh")
                    elif fault == "flaky":
                        kw["flaky"].append("t/ok.sh")
                    elif fault == "missing":
                        kw["missing"].append("t/ok.sh")
                    elif fault == "none":
                        return None, res[1]
                    elif fault == "moved":
                        (Path(args[1]) / "price").write_text("999")
                return res

            with (self.subTest(fault=fault),
                  patch.object(gate, "run_done_when", side_effect=invoke),
                  patch.object(suite_times, "snapshot", return_value=snap),
                  patch.object(suite_times, "estimates", return_value=prices),
                  patch.object(host, "cpu_count", return_value=2),
                  patch.object(gate, "_piece_fits", return_value=True),
                  patch.object(helper, "places", side_effect=AssertionError("helper offered")),
                  patch.object(gate, "selected_piece", side_effect=AssertionError("helper used"))):
                sent = deliver.join_line(lp, lp.upstream, lambda: True)
            with closing(history._connect(readonly=True)) as db:
                rows = list(db.execute("SELECT split_id, exit FROM checks WHERE kind='chosen-moved' ORDER BY rowid"))
            self.assertEqual(len(counts), 2)
            self.assertEqual(len(rows), 1 if fault == "lost" else 2)
            self.assertEqual(len({r[0].split(":")[0] for r in rows}), 1)
            self.assertEqual(sorted(sum((list(g) for g in groups), [])), ["./t/limit.sh", "t/limit.sh", "t/ok.sh"])
            self.assertTrue(all(seen_checks) and seen_checks[0] is seen_checks[1])
            self.assertEqual(seen_snaps, [snap, snap])
            self.assertEqual(sent, fault == "clean")
            self.assertEqual(list(lp.run_dir.glob("chosen-*.log")), [])
            if sent:
                self.assertEqual(lp.state["final_check"], {"where": "behind"})
                combined = (lp.run_dir / f"moved-tests-{lp.state['review']['head_sha'][:12]}.log").read_text()
                self.assertIn("OK-clean", combined)

    def test_a_moved_selection_keeps_one_group_when_unsplittable_and_paces_or_stops_locally(self):
        lp, saved, head = self._failed_selection_batch()
        prices = {"t/limit.sh": 1, "./t/limit.sh": 0.0, "t/ok.sh": 1}
        # Unknown times or one CPU keep the simple unsplit path (no splitting from name count alone).
        for label, est, cpus, floor in (("unknown", {}, 2, "99"), ("one-cpu", prices, 1, "98")):
            lp.state = json.loads(saved)
            run.git(lp.wt, "reset", "--hard", head)
            self.drop_checks()
            (self.owner / "floor").write_text(floor)
            self.advance()
            with (self.subTest(label), self.goes(lp) as go,
                  patch.object(suite_times, "estimates", return_value=est),
                  patch.object(host, "cpu_count", return_value=cpus),
                  patch.object(helper, "places", side_effect=AssertionError("helper offered"))):
                self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
            go.assert_called_once()
            self.assertEqual(len(go.call_args.kwargs["checked"]), 4)
            self.assertEqual(go.call_args.kwargs["only"], ["./t/limit.sh", "t/limit.sh", "t/ok.sh"])
            with closing(history._connect(readonly=True)) as db:
                rows = list(db.execute("SELECT split_id, exit FROM checks WHERE kind='chosen-moved'"))
            self.assertEqual(rows, [(None, 0)])
        # Tight local capacity serializes split groups locally without offering them to helpers.
        lp.state = json.loads(saved)
        run.git(lp.wt, "reset", "--hard", head)
        self.drop_checks()
        (self.owner / "floor").write_text("97")
        self.advance()
        events, original = [], gate.run_done_when
        def serial(*args, **kw):
            if kw.get("checked", ("", "", ""))[2] != "chosen-moved":
                return original(*args, **kw)
            events.append("start")
            res = step.REAL_DONE_WHEN(*args, **kw)
            events.append("end")
            return res
        with (patch.object(gate, "run_done_when", side_effect=serial),
              patch.object(suite_times, "estimates", return_value=prices),
              patch.object(host, "cpu_count", return_value=2),
              patch.object(gate, "_piece_fits", return_value=False),
              patch.object(helper, "places", side_effect=AssertionError("helper offered")),
              patch.object(gate, "selected_piece", side_effect=AssertionError("helper used"))):
            self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(events, ["start", "end", "start", "end"])
        # Interruption cleans up and leaves no second go on resume; zero budget fails closed.
        lp.state = json.loads(saved)
        run.git(lp.wt, "reset", "--hard", head)
        (self.owner / "floor").write_text("96")
        self.advance()
        def interrupt(*args, **kw):
            if kw.get("checked", ("", "", ""))[2] == "chosen-moved":
                raise KeyboardInterrupt
            return original(*args, **kw)
        with (patch.object(suite_times, "estimates", return_value=prices),
              patch.object(host, "cpu_count", return_value=2),
              patch.object(gate, "_piece_fits", return_value=True),
              patch.object(gate, "run_done_when", side_effect=interrupt),
              self.assertRaises(KeyboardInterrupt)):
            deliver.join_line(lp, lp.upstream, self.fail)
        self.assertEqual(list(lp.run_dir.glob("chosen-*.log")), [])
        lp.state = record.read_state(lp.run_dir)
        with (self.goes(lp) as go, patch.object(suite_times, "estimates", return_value=prices),
              patch.object(host, "cpu_count", return_value=2)):
            self.parked(lp)
            go.assert_not_called()
        lp.state = json.loads(saved)
        run.git(lp.wt, "reset", "--hard", head)
        lp.done_when_limit = 0
        (self.owner / "floor").write_text("95")
        self.advance()
        with (patch.object(suite_times, "estimates", return_value=prices),
              patch.object(host, "cpu_count", return_value=2),
              patch.object(gate, "_piece_fits", return_value=True)):
            self.parked(lp)

    def test_a_changed_chosen_test_needs_a_report_that_agrees(self):
        lp = self.chose_limit("101")
        for text, ahead in (("true", True), ("true  # custom", True), ('echo ./t/limit.sh >>"$AK_FLAKY"', False),
                            ('echo t/ok.sh >>"$AK_FAILED"', False), (': >"$AK_RAN"', False), ('echo t/gone.sh >>"$AK_NOT_THERE"', False),
                            ("echo edited >>base.txt", False), ("git update-index --force-remove base.txt", False),
                            ("git branch build-snapshot", False), ("git symbolic-ref HEAD refs/heads/unborn", False),
                            ("git update-index --skip-worktree base.txt && echo edited >>base.txt", False),
                            ("git -c user.name=a -c user.email=a commit -qm moved --allow-empty", False),
                            ("git replace -f HEAD:base.txt HEAD:price", False), ("git replace -f HEAD:base.txt HEAD:price  # custom", False),
                            ("git config filter.a.clean 'git show HEAD:base.txt' && echo edited >>base.txt && "
                             "echo 'base.txt filter=a' >.git/info/attributes", False), ("true  # unrecorded", False)):
            if "unrecorded" in text:
                with closing(history._connect()) as db, db:
                    db.execute("CREATE TRIGGER full BEFORE INSERT ON checks BEGIN SELECT RAISE(FAIL, 'full'); END")
            (self.owner / "t/limit.sh").write_text(text + "\n")
            self.integrate_target(lp)
            lp.state["review"].update(gitcall.commit_identity(lp.wt))
            env = {"GIT_REPLACE_REF_BASE": "refs/custom/"} if "custom" in text else {}
            with patch.dict(os.environ, env), self.goes(lp) as go:
                self.assertEqual(self.decided(lp, run=True), ahead, text)
                self.drop_checks()
                self.assertFalse(self.decided(lp, run=True), text)
            go.assert_called_once()

    def test_a_target_change_that_could_reach_a_chosen_test_unseen_waits(self):
        lp = self.passed()
        (self.owner / "t").mkdir()
        for name in ("ok.sh", "old.sh", "foo#1.py"):
            (self.owner / "t" / name).write_text("true\n")
        (self.owner / "t/link.sh").symlink_to("ok.sh")
        self.integrate_target(lp)
        def moved(path, *tests, edit=lambda p: p.write_text((p.read_text() if p.exists() else "") + "# more\n"), again=False, **go):
            self.assertTrue(self.ahead(lp, *tests, **go))
            if again:
                self.chosen(lp, tests=tests)
            edit(self.owner / path)
            self.integrate_target(lp)
            return self.decided(lp, run=True)
        self.assertTrue(moved("other", "t/ok.sh"))
        self.assertTrue(moved("other", "t/ok.sh", "t/old.sh", selected={"t/ok.sh": 1, "t/old.sh": None}))
        for args, kw in ((("t/foo#1.py", "t/ok.sh", "t/foo#1.py::limit"), {}), (("t/ok.sh", "t/link.sh"), {}), (("other.py", "t/gone.sh"), {}),
                         (("t/gone.sh", "t/gone.sh"), {}),      # Git has it only now
                         (("t/link.sh", "t/link.sh"), {"edit": lambda p: (p.unlink(), p.write_text("true\n"))}), (("t/ok.sh", "t/ok.sh"), {"selected": None}),
                         (("t/old.sh", "t/old.sh"), {"edit": lambda p: p.rename(p.with_name("new.sh"))}), (("t/new.sh", "t/new.sh"), {"again": True})):
            self.assertFalse(moved(*args, **kw), args)
        with patch.object(deliver, "_tree_entries", side_effect=ValueError("unreadable")):
            self.assertFalse(moved("other", "t/ok.sh"))
        gate.run_done_when.assert_not_called()

    def test_a_changed_file_counts_where_the_suite_names_its_path(self):
        for command, path in (("export AK_SHARD; python3 -B suite.py", "suite.py"), ("sh ././release.py", "release.py"),
                              ("sh kit/.//run.sh|tee log", "kit/run.sh"), ("bash -c 'sh \"./kit/run all.sh\"'", "kit/run all.sh"),
                              (r"sh kit/run\ all.sh", "kit/run all.sh"), ("sh 'kit'/\"run.sh\";", "kit/run.sh"), ("sh it\\'s.sh", "it's.sh"),
                              ("(. ./env.sh&&sh<run.sh)", "env.sh"), ("(. ./env.sh&&sh<run.sh)", "run.sh"),
                              ("sh ${KIT:-./run.sh}", "run.sh"), ("sh ${KIT:-run.sh}", "run.sh"), ("sh kit/run.sh", "kit")):
            self.assertTrue(deliver._names_any(command, ["other", path]), (command, path))
        for command, path in (("sh release.py", "release.p"), ("sh release.py", "elease.py"), ("sh release.py", "releaseXpy"),
                              ("sh pre-release.py", "release.py"), ("sh release.py.old", "release.py"), ("sh .release.py", "release.py"),
                              ("sh kit/release.py", "release.py"), ("sh ./kit/release.py", "release.py"), ("sh release.py", "kit/release.py"),
                              ("sh /release.py", "release.py"), ("sh release.py-old", "release.py"), ("sh release.py", "Release.py")):
            self.assertFalse(deliver._names_any(command, [path]), (command, path))

    def test_a_script_the_suite_names_needs_a_whole_check_once_it_changes(self):
        suite = "export AK_SHARD; sh release.py && sh './kit/run all.sh' && { [ ! -f more.sh ] || sh more.sh; }"
        lp = self.passed(suite=suite, warm=suite, once="", chosen=None)
        for path in ("kit/run all.sh", "t/ok.sh"):
            (self.owner / path).parent.mkdir()
            (self.owner / path).write_text("true\n")
        self.integrate_target(lp)
        reviewed = run.git(lp.wt, "rev-parse", "HEAD")
        for path, edit, ahead in (
                ("release.py", lambda p: p.write_text("exit 6\n"), False), ("release.py", Path.unlink, False),
                ("kit/run all.sh", lambda p: p.rename(p.with_name("run.sh")), False), ("more.sh", lambda p: p.write_text("exit 6\n"), False),
                ("kit/run all.sh", lambda p: (p.unlink(), p.symlink_to("../base.txt")), False), ("release.py", lambda p: p.chmod(0o755), False),
                ("release.p", lambda p: p.write_text("more\n"), True), ("kit/release.py", lambda p: p.write_text("more\n"), True)):
            with self.subTest(path=path, ahead=ahead):
                edit(lp.wt / path)
                self.commit(lp)
                self.assertEqual(self.ahead(lp, "t/ok.sh", command=suite), ahead)
                run.git(lp.wt, "reset", "--hard", reviewed)
                self.assertTrue(self.ahead(lp, "t/ok.sh", command=suite))
                edit(self.owner / path)
                self.integrate_target(lp)
                self.assertEqual(self.decided(lp), ahead)
                run.git(self.owner, "revert", "--no-commit", "HEAD")
                self.integrate_target(lp)
                self.assertTrue(self.decided(lp))       # as its review ran it again
                reviewed = run.git(lp.wt, "rev-parse", "HEAD")

    def test_a_line_pass_covers_the_suites_script_only_until_it_changes(self):
        lp = self.passed(suite=HANDED, warm=HANDED, kit=RUNNER, once="", chosen=None,
                         **{"release.py": "true\n" + RUNNER, "t/ok.sh": "true\n"})
        self.assertFalse(self.ahead(lp, "t/ok.sh", command=HANDED))

        def moved(path, text):
            self.assertEqual(self.line_passes(lp), (HANDED,))
            (self.owner / path).write_text(text)
            self.advance()

        self.parked(lp)
        moved("release.py", RUNNER + "true\n")
        self.parked(lp)
        # The group passed with the script of a member that has left the line since.
        tree = lp.state["review"]["tree_sha"]
        (lp.wt / "release.py").write_text("true\n")
        run.git(lp.wt, "add", "release.py")
        tested = run.git(lp.wt, "write-tree")
        run.git(lp.wt, "reset", "--hard", "HEAD")
        lp.state["waiting_on"].update(land=tree, tested=tested, after={}, behind=True)
        land.note(deliver.turn_path(lp, lp.upstream), [tree], lp.run_dir.name, checks=[HANDED], tested=tested)
        self.parked(lp)
        self.line_passes(lp)
        saved, head = json.dumps(lp.state), run.git(lp.wt, "rev-parse", "HEAD")
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))   # the line's pass of both edits lands it
        self.assertEqual(lp.state["final_check"]["where"], "landing")
        # Its edit of the script passed whole: that stands on a newer target, after a failed selection too.
        for go, ran in (({}, 0), ({"exit": 1, "selected": None}, 1)):
            lp.state = json.loads(saved)
            run.git(lp.wt, "reset", "--hard", head)
            self.ahead(lp, "t/ok.sh", command=HANDED, **go)
            moved("other", f"{go}\n")
            with self.subTest(go), self.goes(lp) as again:
                self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
                self.assertEqual(lp.state["final_check"], {"where": "behind"})
                self.assertEqual(again.call_count, ran)

    def test_a_line_pass_covers_a_moved_test_only_as_the_suite_ran_it(self):
        lines = [f"echo {n}\n" for n in range(20)]
        lp = self.passed(kit="".join(lines), chosen=None, once="")
        run.git(lp.wt, "mv", "release.py", "test_release.sh")
        self.commit(lp)
        identity = gitcall.commit_identity(lp.wt)
        lp.state["review"].update(identity, reviewed_head_sha=identity["head_sha"])
        lp.write()

        def suite_passed_then(path, text):
            self.parked(lp)
            tree = lp.state["review"]["tree_sha"]
            lp.state["waiting_on"].update(land=tree, after={})
            land.note(deliver.turn_path(lp, lp.upstream), [tree], lp.run_dir.name, checks=["true"])
            (self.owner / path).write_text(text)
            self.advance()

        suite_passed_then("release.py", "".join(["false\n", *lines]))
        self.parked(lp)
        self.assertIn("false", (lp.wt / "test_release.sh").read_text())
        lp.state.pop("waiting_on")
        suite_passed_then("other", "unrelated")
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})
        self.assertTrue(self.decided(lp))
        # Only a full object ID still names the tree the suite ran on; an older ak saved none.
        for tree in (None, "HEAD", lp.state["line_tree"][:12], [lp.state["line_tree"]]):
            lp.state["line_tree"] = tree
            self.assertFalse(self.decided(lp), tree)

    def test_a_saved_early_decision_needs_its_added_tests_proven_on_the_same_tip(self):
        new = "t/bulk/test_limit.sh"
        lp = self.passed(**{new: "true"})
        with patch.object(deliver, "merge_lock", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            deliver.join_line(lp, lp.upstream, self.fail)
        lp.state = record.read_state(lp.run_dir)
        self.assertTrue(lp.state["waiting_on"]["behind"])
        next(lp.round_dir.glob("selection-*.json")).unlink()
        self.parked(lp)

    def test_a_commit_while_waiting_for_the_merge_lock_needs_its_own_review(self):
        lp = self.passed()
        (self.owner / "other").write_text("another change")
        self.advance()
        lock = deliver.merge_lock
        approved = {}

        def wait(lp, upstream):
            approved.update(lp.state["review"])
            (lp.wt / "work.txt").write_text("unreviewed")
            self.commit(lp)
            return lock(lp, upstream)

        with patch.object(deliver, "merge_lock", wait), self.assertRaises(deliver.turns.Exhausted):
            deliver.join_line(lp, lp.upstream, self.fail)
        saved = record.read_state(lp.run_dir)
        self.assertEqual(saved["review"], approved)
        self.assertNotIn("waiting_on", saved)

    def test_a_green_selection_survives_a_clean_rebase_and_restart(self):
        lp = self.passed()
        (self.owner / "other").write_text("another change")
        self.advance()
        with patch.object(deliver, "merge_lock", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            deliver.join_line(lp, lp.upstream, self.fail)
        lp.state = record.read_state(lp.run_dir)
        review = lp.state["review"]
        self.assertNotEqual(review["head_sha"], review["reviewed_head_sha"])
        (self.owner / "more").write_text("merged while waiting")
        self.advance()
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertTrue(roundloop.current_review(lp))
        self.assertEqual(lp.base_sha, run.git(self.owner, "rev-parse", "HEAD"))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})

    def interrupted_integration(self, how, hook=None, *, pause=False, pick=1):
        files = {"fix.pyc": "second commit"} if pause else {}
        if pick > 1:
            files.update({"work.txt": "updated", "second.txt": "second commit"})
        lp = self.passed(**files)
        if pause:
            (self.owner / "link").symlink_to("other")
            (self.owner / "lib").mkdir()
            run.git(self.owner, "update-index", "--add", "--cacheinfo", "160000", lp.base_sha, "lib")
            gitcall.exclude_junk(lp.wt, lp.log)
            (lp.wt / "cache.pyc").write_text("ignored")
        with patch.object(deliver, "merge_lock", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            deliver.join_line(lp, lp.upstream, self.fail)
        (self.owner / "other").write_text("another change")
        self.advance()
        lp.state["merge_method"] = how
        integrate = getattr(gitcall, how)

        def stop(wt, tip):
            if hook:
                # Stop Git at the hook, before it clears the operation.
                path = wt / ".git/hooks" / hook
                path.parent.mkdir(exist_ok=True)
                holding = "[ -e .git/index.lock ] || exit 0\n" if hook == "reference-transaction" else ""
                if pick > 1:
                    holding += f'[ "$(cat .git/rebase-merge/msgnum)" = {pick} ] || exit 0\n'
                signal = "STOP" if pause else "KILL"
                path.write_text(f"#!/bin/sh\n{holding}kill -{signal} $PPID\n")
                path.chmod(0o755)
                if pause:
                    self.git = subprocess.Popen(["git", "-C", wt, *gitcall.REBASE, tip], env=gitcall.tool_env())
                    self.addCleanup(self.git.wait)
                    self.addCleanup(self.git.kill)
                    self.assertTrue(os.WIFSTOPPED(os.waitpid(self.git.pid, os.WUNTRACED)[1]))
                else:
                    integrate(wt, tip)
                path.unlink()
            else:
                run.git(wt, "rebase", "-x", "false", tip, check=False)
            raise KeyboardInterrupt

        with patch.object(gitcall, how, stop), self.assertRaises(KeyboardInterrupt):
            deliver.join_line(lp, lp.upstream, self.fail)
        self.assertTrue(gitcall.in_progress(lp.wt, how))
        lp.state = record.read_state(lp.run_dir)
        return lp

    def resumes_integration(self, how, hook=None):
        lp = self.interrupted_integration(how, hook)
        if how == "rebase":
            lock = lp.wt / ".git/refs/heads/ak/test.lock"
            lock.touch()
            with self.assertRaisesRegex(config.Error, "branch is locked"):
                deliver._finish_rewrite(lp, interrupted=True)
            self.assertTrue(gitcall.in_progress(lp.wt, how))
            lock.unlink()
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: roundloop.current_review(lp)))
        self.assertFalse(gitcall.in_progress(lp.wt, how, "cherry-pick"))
        self.assertEqual(gitcall.head_branch(lp.wt), "refs/heads/ak/test")
        self.assertEqual(run.git(lp.wt, "diff", "--name-only", "origin/main", "HEAD"), "work.txt")

    def test_an_interrupted_rebase_restarts_from_the_reviewed_branch(self):
        self.resumes_integration("rebase")

    def test_an_interruption_before_committing_a_rebase_pick_resumes(self):
        self.resumes_integration("rebase", "prepare-commit-msg")

    def test_an_interruption_after_committing_a_rebase_pick_resumes(self):
        self.resumes_integration("rebase", "post-commit")

    def test_a_waiting_rewrite_alone_cannot_take_a_lock_or_discard_edits(self):
        lp = self.passed()
        path, lock = lp.wt / "work.txt", lp.wt / ".git/index.lock"
        path.write_text("local work")
        with lock.open("xb") as writer:
            gitcall.abort_interrupted(lp.wt, "rebase", lp.base_sha, "refs/heads/ak/test",
                                      lp.state["review"]["head_sha"], "ak-" + "0" * 32)
            self.assertTrue(os.path.samestat(lock.stat(), os.fstat(writer.fileno())))
        self.assertEqual(path.read_text(), "local work")

    def test_a_pick_waits_for_git_in_its_hook_and_for_writers_to_either_lock(self):
        lp = self.interrupted_integration("rebase", "reference-transaction", pause=True)
        own = lp.wt / ".git"
        index, lock, auto = (own / name for name in ("index", "index.lock", "AUTO_MERGE.lock"))

        def blocked():
            paths = (index, lock, auto, lp.wt / "work.txt", lp.wt / "other")
            before = list(map(gitcall.retention.fingerprint, paths))
            self.assertRaises(config.Error, deliver._finish_rewrite, lp, interrupted=True)
            self.assertEqual(list(map(gitcall.retention.fingerprint, paths)), before)

        blocked()
        self.git.kill()
        self.git.wait()
        for path in (lock, auto):
            with path.open("ab"):
                blocked()
        with patch.dict(lp.state["waiting_on"]["rewrite"], action="ak-" + "0" * 32):
            blocked()
        with patch.dict(os.environ, GIT_INDEX_FILE=str(index)):
            blocked()
        for name in ("work.txt", "other", "extra", "fix.pyc"):
            path = lp.wt / name
            original = path.read_bytes() if path.exists() else None
            path.write_text("local work")
            blocked()
            self.assertEqual(path.read_text(), "local work")
            path.unlink()
            if original is not None:
                path.write_bytes(original)
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: roundloop.current_review(lp)))
        self.assertEqual((lp.wt / "cache.pyc").read_text(), "ignored")

    def test_a_pick_needs_its_own_tree(self):
        lp = self.interrupted_integration("rebase", "reference-transaction")
        auto = lp.wt / ".git/AUTO_MERGE.lock"
        auto.write_text(run.git(lp.wt, "rev-parse", "HEAD^{tree}") + "\n")
        self.assertRaises(config.Error, deliver._finish_rewrite, lp, interrupted=True)
        auto.unlink()
        auto.symlink_to(auto.parent / "HEAD")
        self.assertRaises(config.Error, deliver._finish_rewrite, lp, interrupted=True)
        self.assertTrue(auto.is_symlink())

    def test_a_later_pick_needs_the_record_of_the_earlier_picks(self):
        lp = self.interrupted_integration("rebase", "reference-transaction", pick=2)
        own = lp.wt / ".git"
        rewritten = own / "rebase-merge/rewritten-list"
        original = rewritten.read_bytes()
        rewritten.write_bytes(original.replace(run.git(lp.wt, "rev-parse", "HEAD").encode(), lp.base_sha.encode()))
        self.assertRaises(config.Error, deliver._finish_rewrite, lp, interrupted=True)
        self.assertTrue((own / "index.lock").exists())
        self.assertTrue((own / "AUTO_MERGE.lock").exists())
        rewritten.write_bytes(original)
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: roundloop.current_review(lp)))
        self.assertEqual((lp.wt / "work.txt").read_text(), "updated")
        self.assertEqual((lp.wt / "second.txt").read_text(), "second commit")

    def test_a_pick_resumes_with_empty_skipped_and_dropped_commits(self):
        make_loop = step.make_loop

        def more(root, wt):
            run.git(self.owner, "commit", "--allow-empty", "-m", "rerun target checks")
            run.git(wt, "commit", "--allow-empty", "-m", "rerun checks")
            for name in ("alone", "combined", "last"):
                (wt / name).write_text(name)
                run.git(wt, "add", name)
                run.git(wt, "commit", "-m", name)
            run.git(wt, "commit", "--allow-empty", "-m", "check again")
            (self.owner / "alone").write_text("alone")
            run.git(self.owner, "add", "alone")
            run.git(self.owner, "commit", "-m", "alone")
            (self.owner / "combined").write_text("combined")
            return make_loop(root, wt)

        with patch.object(step, "make_loop", more):
            lp = self.interrupted_integration("rebase", "reference-transaction", pick=5)
        pick = lp.wt / ".git/rebase-merge"
        self.assertEqual(len((pick / "done").read_text().splitlines()), 5)
        self.assertEqual((lp.wt / "last").read_text(), "last")
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: roundloop.current_review(lp)))
        self.assertEqual(run.git(lp.wt, "log", "--format=%s", "origin/main..HEAD").splitlines(),
                         ["check again", "last", "rerun checks", "change", "work"])
        self.assertEqual(run.git(lp.wt, "diff", "--name-only", "origin/main", "HEAD"), "last\nsecond.txt\nwork.txt")

    def test_an_ignored_file_in_the_way_of_an_earlier_pick_survives(self):
        make_loop = step.make_loop

        def third(root, wt):
            run.git(wt, "rm", "second.txt")
            run.git(wt, "commit", "-m", "remove temporary file")
            return make_loop(root, wt)

        with patch.object(step, "make_loop", third):
            lp = self.interrupted_integration("rebase", "reference-transaction", pick=3)
        (lp.wt / ".git/info/exclude").write_text("second.txt\n")
        local = lp.wt / "second.txt"
        local.write_text("local work")
        self.assertRaises(config.Error, deliver._finish_rewrite, lp, interrupted=True)
        self.assertEqual(local.read_text(), "local work")
        local.unlink()
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: roundloop.current_review(lp)))

    def test_recovery_can_stop_between_locks_and_at_either_ref_update_of_abort(self):
        lp = self.interrupted_integration("rebase", "reference-transaction", pick=2)
        own = lp.wt / ".git"
        remove = gitcall.retention.remove_tmp_file

        def interrupt(*args, **kwargs):
            self.assertTrue(remove(*args, **kwargs))
            raise KeyboardInterrupt

        with patch.object(gitcall.retention, "remove_tmp_file", interrupt), self.assertRaises(KeyboardInterrupt):
            deliver._finish_rewrite(lp, interrupted=True)
        self.assertFalse((own / "AUTO_MERGE.lock").exists())
        path = lp.wt / "work.txt"
        path.rename(lp.wt / "later")
        self.assertRaises(config.Error, deliver._finish_rewrite, lp, interrupted=True)
        self.assertTrue((own / "index.lock").exists())
        (lp.wt / "later").rename(path)
        hook = own / "hooks/reference-transaction"
        branch = "refs/heads/ak/test"
        for phase, ref in (("prepared", branch), ("committed", branch), ("committed", "HEAD"), ("committed", "HEAD")):
            hook.write_text(f'#!/bin/sh\n[ "$1" = {phase} ] && read old new ref && [ "$ref" = {ref} ] '
                            '&& kill -9 $PPID\nexit 0\n')
            hook.chmod(0o755)
            self.assertRaises(config.Error, deliver._finish_rewrite, lp, interrupted=True)
            hook.unlink()
            if phase == "prepared":
                self.assertRaises(config.Error, deliver._finish_rewrite, lp, interrupted=True)
                self.assertTrue((own / "rebase-merge/ak-recovery").is_file())
                (own / (ref + ".lock")).unlink()
        self.assertEqual(gitcall.head_branch(lp.wt), branch)
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: roundloop.current_review(lp)))

    def test_an_interruption_in_post_rewrite_resumes(self):
        self.resumes_integration("rebase", "post-rewrite")

    def test_an_interruption_in_post_merge_resumes(self):
        self.resumes_integration("merge", "post-merge")

    def test_a_later_commit_is_not_reset_by_aborting_the_interrupted_rebase(self):
        lp = self.interrupted_integration("rebase", "post-rewrite")
        run.git(lp.wt, "commit", "--allow-empty", "-m", "unreviewed")
        later = run.git(lp.wt, "rev-parse", "HEAD")
        with self.assertRaises(config.Error):
            deliver.join_line(lp, lp.upstream, self.fail)
        self.assertEqual(run.git(lp.wt, "rev-parse", "HEAD"), later)
        self.assertFalse(roundloop.current_review(lp))

    def interrupted_amend(self):
        lp = self.passed()
        lp.state["merge_method"] = "rebase"

        def push():
            with patch.object(deliver, "_finish_rewrite", side_effect=KeyboardInterrupt):
                deliver.push(lp)

        with self.assertRaises(KeyboardInterrupt):
            deliver.join_line(lp, lp.upstream, push)
        lp.state = record.read_state(lp.run_dir)
        self.assertNotEqual(run.git(lp.wt, "rev-parse", "HEAD"), lp.state["review"]["head_sha"])
        return lp

    def test_an_interrupted_trailer_amendment_keeps_its_review(self):
        lp = self.interrupted_amend()
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: roundloop.current_review(lp)))

    def test_another_commit_after_the_interrupted_amendment_needs_review_even_on_the_same_tree(self):
        lp = self.interrupted_amend()
        approved = dict(lp.state["review"])
        run.git(lp.wt, "commit", "--allow-empty", "-m", "unreviewed")
        with self.assertRaises(deliver.turns.Exhausted):
            deliver.join_line(lp, lp.upstream, self.fail)
        self.assertEqual(record.read_state(lp.run_dir)["review"], approved)

    def test_a_conflict_fix_cannot_use_the_previous_reviews_selection(self):
        lp = self.passed(shared="ours")
        lp.once = ["true"]    # the previous approval remains the probe head
        (self.owner / "shared").write_text("theirs")
        self.advance()
        with patch.object(roundloop, "execute", side_effect=lambda *args: step.resolve(lp.wt)):
            self.parked(lp)
        review = lp.state["review"]
        self.assertNotEqual(review["reviewed_head_sha"], review["passed_head_sha"])

    def test_github_is_asked_ever_later_while_it_calls_an_up_to_date_head_behind(self):
        lp, asked, waits = self.passed(), [], []
        clock, run_id = Clock(waits.append), lp.state["run_id"]
        clock.time = lambda: 1000 + sum(waits)

        def gh(cwd, *args, **_kw):
            asked.append(args[:2])
            answers = {("pr", "merge"): (1, "Pull Request is not mergeable"), ("pr", "view"): (0, "BEHIND")}
            return answers.get(args[:2], (0, json.dumps("Work")))

        with patch.object(gitcall, "gh", side_effect=gh), patch.object(deliver, "time", clock), \
                patch.object(roundloop, "time", clock), patch.object(history, "time", clock):
            history.start_run(run_id, repo="acme")
            history.open_step(run_id, "merge", 990)
            self.assertFalse(deliver.join_line(lp, lp.upstream, lambda: self.merge(lp)))
            history.close_step(run_id, clock.time() + 5)
        self.assertEqual(waits, [60, 300, 900])
        self.assertEqual(history.get(run_id)["merge_seconds"], 15)     # the waits are no work
        self.assertEqual(asked.count(("pr", "merge")), 5)
        self.assertEqual((lp.state["state"], lp.state["error"]), ("waiting", "the PR is BEHIND"))
        self.assertTrue(land.green_delivery(lp.state["waiting_on"]))

    def test_a_target_that_moved_is_tried_at_once_and_our_own_merge_owes_its_suite(self):
        lp, merges, waits, heads = self.passed(), [], [], []

        def gh(cwd, *args, **_kw):
            if "graphql" in args:
                return 0, json.dumps("Work")
            if args[:2] == ("pr", "merge"):
                merges.append(len(waits))
                heads.append(args[args.index("--match-head-commit") + 1])
                if len(merges) == 3:
                    (self.owner / "other").write_text("another change")
                    self.advance()
                return 1, step.IN_PROGRESS if len(merges) == 8 else step.NOT_YET
            if args[:2] == ("pr", "view"):
                return 0, "CLEAN" if len(merges) == 2 else "BEHIND"
            opened = step.on_github(self.root / "origin.git")
            run.git(self.owner, "fetch", "origin")
            run.git(self.owner, "merge", "--squash", "origin/ak/test")
            self.advance()
            return 0, opened

        with patch.object(gitcall, "gh", side_effect=gh), \
                patch.object(deliver, "time", Clock(waits.append)):
            deliver.join_line(lp, lp.upstream, lambda: self.merge(lp))
        self.assertEqual(merges, [0, 0, 0, 0, 0, 1, 2, 3])
        # A CLEAN retry on the same head still has to rejoin when the target moves.
        self.assertEqual(heads[1], heads[2])
        self.assertNotEqual(heads[2], heads[3])
        self.assertTrue(lp.state["on_target"])
        owed, = behind.owed(deliver.turn_path(lp, lp.upstream))
        self.assertEqual(owed["commit"], run.git(self.owner, "rev-parse", "HEAD"))

    def rolls_back(self, before="test ! -f work.txt", **how):
        """A change on a target asking for `true`, and what takes that target back to asking for `before`."""
        lp = self.passed(suite=before, once="", **how)
        old = run.git(self.owner, "rev-parse", "HEAD")
        (self.owner / "AGENTS.md").write_text(contract(users="none"))
        (self.owner / "other").write_text("rolled back")
        self.advance()
        return lp, old, lambda: run.git(self.owner, "push", "--force", "origin", f"{old}:main")

    def owes_the_old_suite(self, *, raced):
        """The target rolls back before the merge request or, `raced`, as GitHub refuses the first."""
        lp, old, roll_back = self.rolls_back()
        merges = []

        def gh(cwd, *args, **_kw):
            if args[:2] == ("pr", "merge"):
                merges.append(args)
                roll_back()
                return 1, step.BASE_RACE
            return 0, json.dumps("Work") if "graphql" in args else step.on_github(lp.wt)

        def send():
            self.assertTrue(deliver.push(lp))
            if not raced:
                roll_back()
            return deliver.do_merge(lp, step.URL, lp.upstream)

        with patch.object(gitcall, "gh", side_effect=gh), patch.object(deliver.time, "sleep"):
            self.assertFalse(deliver.join_line(lp, lp.upstream, send))
        self.assertEqual(len(merges), raced)
        self.assertTrue(land.unchecked(lp.state["waiting_on"]))
        self.assertEqual(lp.base_sha, old)
        self.assertIn("test ! -f work.txt", land._landing_checks(lp.run_dir, lp.state, lp.wt, old))

    def test_a_target_rolled_back_before_the_merge_request_owes_its_own_suite(self):
        self.owes_the_old_suite(raced=False)

    def test_a_target_rolled_back_before_a_retry_owes_its_own_suite(self):
        self.owes_the_old_suite(raced=True)

    def test_a_target_rolled_back_to_the_same_suite_still_merges_ahead(self):
        lp, old, roll_back = self.rolls_back("true")
        sent = []

        def send():
            sent.append(lp.base_sha)
            if len(sent) == 1:
                roll_back()
            return deliver._line_target_ready(lp, lp.upstream, fetch=True)

        self.assertTrue(deliver.join_line(lp, lp.upstream, send))
        self.assertEqual(sent[1:], [old])
        self.assertEqual(lp.state["final_check"], {"where": "behind"})

    def line_passes(self, lp):
        """The lander passes this tree on the target as it is now; the checks it ran."""
        run.git(lp.wt, "fetch", "origin")
        tree = lp.state["review"]["tree_sha"]
        checks = land._landing_checks(lp.run_dir, lp.state, lp.wt, "origin/main")
        lp.state["waiting_on"].update(land=tree, after={})
        land.note(deliver.turn_path(lp, lp.upstream), [tree], lp.run_dir.name, checks=checks)
        return checks

    def pass_needs_the_old_suite(self, lp, roll_back):
        joined, tree = lp.state["waiting_on"]["joined"], lp.state["review"]["tree_sha"]
        self.assertEqual(self.line_passes(lp), ("true",))
        roll_back()
        self.parked(lp)
        self.assertEqual((lp.state["waiting_on"]["joined"], lp.state["review"]["tree_sha"]), (joined, tree))
        self.assertIn("test ! -f work.txt", self.line_passes(lp))
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"]["suite"], "test ! -f work.txt")

    def test_a_pass_of_the_line_does_not_cover_an_older_target(self):
        lp, _, roll_back = self.rolls_back(chosen=None)
        self.parked(lp)
        self.pass_needs_the_old_suite(lp, roll_back)

    def test_a_pass_of_the_line_does_not_cover_a_rewritten_target(self):
        lp, old, _ = self.rolls_back(chosen=None)
        self.parked(lp)

        def rewrite():
            run.git(self.owner, "reset", "--hard", old)
            run.git(self.owner, "commit", "--allow-empty", "-m", "rewritten")
            run.git(self.owner, "push", "--force", "origin", "main")

        self.pass_needs_the_old_suite(lp, rewrite)

    def test_a_pass_on_a_newer_target_does_not_cover_the_one_the_branch_is_on(self):
        lp = self.passed(suite="test ! -f work.txt", once="", chosen=None, **{"AGENTS.md": contract(users="none")})
        self.parked(lp)
        (self.owner / "AGENTS.md").write_text(contract(users="none"))
        self.advance()
        self.pass_needs_the_old_suite(
            lp, lambda: run.git(self.owner, "push", "--force", "origin", f"{lp.base_sha}:main"))

    def test_a_pass_over_a_targets_own_red_does_not_cover_one_without_it(self):
        lp, _, roll_back = self.rolls_back("true", chosen=None)
        self.parked(lp)
        turn, tree = deliver.turn_path(lp, lp.upstream), lp.state["review"]["tree_sha"]
        red = run.git(lp.wt, "rev-parse", f"{lp.base_sha}^{{tree}}")
        lp.state["waiting_on"].update(land=tree, after={}, over=["old"])
        land.note(turn, [], lp.run_dir.name, red={red: {"probe": {"command": "true"}, "tests": ["old"]},
                                                  tree: {"as": red}})
        roll_back()
        self.parked(lp)

    def test_an_origin_replaced_while_github_refuses_is_not_read(self):
        lp = self.passed()
        lp.state.update(review_pr=step.URL, head_sha=lp.state["delivery_sha"])
        run.git(self.owner, "commit", "--allow-empty", "-m", "another repository's")
        tip = run.git(self.owner, "rev-parse", "HEAD")

        def refused():
            run.git(lp.wt, "remote", "set-url", "origin", str(self.owner))
            return deliver.rejoin_line(lp, lp.upstream, "the PR is BEHIND")

        self.assertFalse(deliver.join_line(lp, lp.upstream, refused))
        self.assertTrue(lp.state["merge_failed"])
        self.assertIn(lp.state["waiting_on"]["line"], lp.state["merge_note"])
        self.assertNotEqual(gitcall.git_out(lp.wt, "cat-file", "-e", tip)[0], 0)

    def test_own_once_still_needs_the_line(self):
        self.parked(self.passed(once="test -f work.txt"))

    def passed_by_the_line(self, users="none", once="true"):
        """It waited for the suite; as that passed, another change merged and the project has `users`."""
        old = "Suite-Passed-Tree\n"
        lp = self.passed(users="real", once=once, body=old)
        body = old if users == "real" else ""
        self.parked(lp)
        lp.state["waiting_on"]["land"] = run.git(lp.wt, "rev-parse", "HEAD^{tree}")
        (self.owner / "AGENTS.md").write_text(contract(users=users) + body)
        (self.owner / "other").write_text("merged meanwhile\n")
        self.advance()
        return lp

    def test_one_the_line_passed_lands_on_that_where_its_target_stood_still(self):
        lp = self.passed()
        lp.state["waiting_on"] = {"line": deliver.turn_path(lp, lp.upstream).name, "joined": 1,
                                  "land": run.git(lp.wt, "rev-parse", "HEAD^{tree}")}
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"]["where"], "landing")

    def test_one_the_line_passed_merges_though_its_target_moved(self):
        lp = self.passed_by_the_line()
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: not deliver.owe_suite(lp.state, lp.wt)))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})
        owed, = behind.owed(deliver.turn_path(lp, lp.upstream))
        self.assertEqual(owed["run"], lp.state["run_id"])

    def test_one_the_line_passed_goes_back_where_its_project_waits_for_the_suite(self):
        self.parked(self.passed_by_the_line("real"))

    def test_one_the_line_passed_goes_back_for_a_check_only_the_line_runs(self):
        self.parked(self.passed_by_the_line(once="test -f work.txt"))

    def test_a_branch_cannot_switch_off_real_users(self):
        self.parked(self.passed(users="real", **{"AGENTS.md": RULES}))

    def test_upgrading_an_old_kit_goes_through_the_line(self):
        self.parked(self.passed(kit="Suite-Passed-Tree", **{"release.py": "Suite-Follows-Tree"}))

    def test_a_repair_naming_the_suite_lands_on_a_target_with_the_new_kit(self):
        lp = self.passed(kit="Suite-Passed-Tree\nSuite-Follows-Tree")
        lp.state.update(repair={"command": "true"}, repair_tip=lp.base_sha)
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})

    def test_a_merge_that_finishes_during_the_retry_still_owes_its_suite(self):
        lp = self.passed()
        merges = []

        def gh(cwd, *args, **_kw):
            if args[:2] == ("pr", "merge"):
                merges.append(args)
                return 1, step.IN_PROGRESS
            if "graphql" in args:
                return 0, json.dumps("Work")
            # GitHub read the PR as open, then finished merging before git read main.
            run.git(self.owner, "fetch", "origin")
            run.git(self.owner, "merge", "--squash", "origin/ak/test")
            self.advance()
            return 0, step.on_github(self.root / "origin.git")

        with patch.object(gitcall, "gh", side_effect=gh), patch.object(deliver.time, "sleep"):
            deliver.join_line(lp, lp.upstream, lambda: self.merge(lp))
        self.assertEqual(len(merges), 1)
        self.assertTrue(lp.state["on_target"])
        owed = behind.owed(deliver.turn_path(lp, lp.upstream))
        self.assertEqual([(m["run"], m["commit"]) for m in owed],
                         [(lp.state["run_id"], run.git(self.owner, "rev-parse", "HEAD"))])

    def test_a_conflict_settled_in_line_goes_ahead_as_any_approval(self):
        lp = self.passed(shared="branch intent\n")
        (self.owner / "shared").write_text("target intent\n")
        self.advance()
        saved, head, log = json.dumps(lp.state), run.git(lp.wt, "rev-parse", "HEAD"), lp.run_dir / "line.log"
        log.write_text("CONFLICT (add/add): Merge conflict in shared\n")
        for case, conflict, reds, tested, lands in (("settled and tested", True, 0, True, True),
                                                    ("its tests have no run", True, 0, False, False),
                                                    ("its fixers gave up", True, 0, None, False),
                                                    ("a check was red", False, 0, True, False),
                                                    ("a check was red before", True, 1, True, False)):
            place = {"line": deliver.turn_path(lp, lp.upstream).name, "joined": 10}
            lp.state = {**json.loads(saved), "landing_reds": reds, "waiting_on": {
                **place, "fix": {"line": "it stopped", "log": str(log), "conflict": conflict}}}
            run.git(lp.wt, "reset", "--hard", head)

            def settle(*args):
                if tested is None:
                    return "## Summary\nStuck."
                summary = step.resolve(lp.wt)
                if tested:
                    self.chosen(lp)
                return summary

            merge = Mock(return_value=True)
            with self.subTest(case), patch.object(roundloop, "execute", side_effect=settle):
                self.assertEqual(deliver.join_line(lp, lp.upstream, merge), lands)
                self.assertEqual(merge.call_count, lands)
                self.assertEqual(lp.state.get("waiting_on"), None if lands else place)

    def test_a_repair_of_an_early_deliverys_red_required_check_waits_for_the_line(self):
        lp = self.passed()
        saved, head = json.dumps(lp.state), run.git(lp.wt, "rev-parse", "HEAD")

        def repair(*args):
            (lp.wt / "fix.txt").write_text("fixed\n")
            run.git(lp.wt, "add", ".")
            run.git(lp.wt, "commit", "-m", "fix")
            self.chosen(lp)
            return "## Summary\nFixed."

        for reds, back in ((0, False), (1, True)):
            lp.state = {**json.loads(saved), "landing_reds": reds}
            run.git(lp.wt, "reset", "--hard", head)
            with (self.subTest(reds=reds), patch.object(roundloop, "execute", side_effect=repair) as fixer,
                  patch.object(deliver, "checks", return_value=(False, "required checks failed: unit"))):
                self.assertFalse(deliver.join_line(lp, lp.upstream, lambda: deliver.wait_checks(lp, step.URL)))
                self.assertEqual(lp.state["final_check"], {"where": "behind"})
                lp.state["waiting_on"]["joined"] = 10
                self.parked(lp)
                fixer.assert_called_once()
                self.assertEqual(lp.state["waiting_on"]["joined"] > 10, back)

    def test_a_saved_delivery_resolves_a_new_conflict_outside_the_lock_then_delivers_once(self):
        lp = self.passed(shared="branch intent\n")
        # A narrow clone keeps origin/main at its old tip even after delivery fetched the new one.
        run.git(lp.wt, "config", "remote.origin.fetch", "+refs/heads/ak/*:refs/remotes/origin/ak/*")
        with patch.object(deliver, "merge_lock", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                deliver.join_line(lp, lp.upstream, lambda: self.fail("interrupted"))
        lp.state = record.read_state(lp.run_dir)
        wait = lp.state["waiting_on"]
        self.assertTrue(land.green_delivery(wait) and wait["behind"])
        self.assertEqual(lp.state["state"], "running")
        (self.owner / "shared").write_text("target intent\n")
        self.advance()

        def resolve(*args):
            with (config.RUNS / wait["line"]).open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            summary = step.resolve(lp.wt)
            self.chosen(lp)
            return summary

        merge = Mock(return_value=True)
        with patch.object(roundloop, "execute", side_effect=resolve) as fixer:
            self.assertTrue(deliver.join_line(lp, lp.upstream, merge))
        fixer.assert_called_once()
        merge.assert_called_once_with()
        self.assertTrue(roundloop.current_review(lp))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})
        self.assertNotIn("waiting_on", lp.state)


class RealUsers(JoinBench):
    def approved(self, *, risk=("none", "presentation only"), **files):
        lp = self.passed(users="real", **files)
        if risk is not None:
            lp.state["review"]["risk"] = {"kind": risk[0], "why": risk[1]}
            lp.write()
        return lp

    def test_ordinary_code_tests_and_prose_go_ahead(self):
        lp = self.approved(**{"web/table.css": "width: auto", "app/table.py": "login(session)",
                              "app/billing/tax.py": "stripe.Refund.create()\n# truncate long lines\n",
                              "web/Floor.tsx": '<button>Add table</button><p className="truncate block">\n',
                              "tests/billing/a.sql": "CREATE TABLE x (id INT)\n",
                              "tests/test_db.py": "ALTER TABLE t ADD COLUMN c INT\n",
                              "auth.spec.js": "password", "docs/stripe.MD": "DROP TABLE orders;\n",
                              "app/test_checkout.py": "secret", "AGENTS.md": contract() + "# Payments\n"})
        with patch.object(deliver, "_merges_ahead", wraps=deliver._merges_ahead) as ahead:
            self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        ahead.assert_called_once()
        self.assertEqual(lp.state["final_check"], {"where": "behind"})

    def test_what_the_reviewer_says_a_mistake_could_do_decides(self):
        self.assertFalse(hasattr(deliver, "RISK_PATH"))
        self.assertFalse(hasattr(deliver, "RISK_LINE"))
        lp = self.approved(kit="DROP INDEX old_idx\n", **{"app/prices.py": "x <= limit\n"})
        plain = run.git(lp.wt, "rev-parse", "HEAD")
        for kind, why in (("payments", "the early price ends a day later"),
                          ("access", "free tier stays open past its limit"),
                          ("database", "rewrites stored totals in place")):
            with self.subTest(kind=kind):
                lp.state.pop("waiting_on", None)
                lp.state["review"]["risk"] = {"kind": kind, "why": why}
                self.parked(lp)
                self.assertEqual(lp.state["error"], f"waiting for the whole suite: {kind} ({why})")
        # Nobody answered (no reviewer, approved before this, or malformed): waits too.
        for bad in (None, {}, {"kind": "other", "why": "x"}, {"kind": "none", "why": " "}):
            with self.subTest(bad=bad):
                lp.state.pop("waiting_on", None)
                lp.state["review"].pop("risk", None)
                if bad is not None:
                    lp.state["review"]["risk"] = bad
                self.parked(lp)
                self.assertEqual(lp.state["error"], "waiting for the whole suite: no reviewer answer")
        # Kept across a clean rebase, and SQL DDL stays a check even when the reviewer said none.
        lp.state.pop("waiting_on", None)
        lp.state["review"]["risk"] = {"kind": "payments", "why": "the early price ends a day later"}
        (self.owner / "other").write_text("target moved\n")
        self.advance()
        self.assertTrue(roundloop.integrate(lp, lp.upstream))
        self.assertEqual(lp.state["review"]["risk"], {"kind": "payments", "why": "the early price ends a day later"})
        plain = run.git(lp.wt, "rev-parse", "HEAD")
        lp.state["review"]["risk"] = {"kind": "none", "why": "only a refactor"}
        for name, text in (*(("app/store.py", f"{line}\n") for line in (
                             "ALTER TABLE orders ALTER COLUMN total TYPE numeric(12,2)",
                             "  ALTER total TYPE integer", "  ADD COLUMN discount INT",
                             "create or replace materialized view totals as select 1",
                             'db.execute("DROP TABLE " + name)', "<sql>DROP TABLE old_orders</sql>",
                             'psql --command "TRUNCATE orders"',
                             r'db.executescript("BEGIN;\nDROP INDEX old;\nCOMMIT;")')),
                           ("release.py", "ok\n")):
            with self.subTest(sql=(name, text.strip())):
                run.git(lp.wt, "reset", "--hard", plain)
                (lp.wt / name).parent.mkdir(parents=True, exist_ok=True)
                (lp.wt / name).write_text(text)
                run.git(lp.wt, "add", name)
                run.git(lp.wt, "commit", "-m", "sql")
                lp.state["review"].update(gitcall.commit_identity(lp.wt))
                lp.state.pop("waiting_on", None)
                self.parked(lp)
                self.assertEqual(lp.state["error"], f"waiting for the whole suite: a database change ({name})")
        run.git(lp.wt, "reset", "--hard", plain)
        (lp.wt / "AGENTS.md").write_text(contract(users="none"))
        run.git(lp.wt, "add", "AGENTS.md")
        run.git(lp.wt, "commit", "-m", "users")
        lp.state["review"].update(gitcall.commit_identity(lp.wt))
        lp.state.pop("waiting_on", None)
        self.parked(lp)
        self.assertEqual(lp.state["error"], "waiting for the whole suite: tests or users (AGENTS.md)")

    def test_database_changes(self):
        lp = self.approved(**{"migrations/0012_tax.py": "table"})
        self.parked(lp)
        self.assertEqual(lp.state["error"], "waiting for the whole suite: a database change (migrations/0012_tax.py)")
        for path in ("db/migrate/12.rb", "app/db/migrate/13.rb", "prisma/schema.prisma", "tables.SQL"):
            self.assertTrue(change_rules.schema(path), path)

    def test_neither_context_nor_file_headers_are_edits(self):
        lp = self.approved(kit="ALTER TABLE t ADD COLUMN x INT\nold\n",
                           **{"release.py": "ALTER TABLE t ADD COLUMN x INT\nnew\n", "create_table.py": "ok"})
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))

    def test_changing_the_suite_waits(self):
        self.parked(self.approved(**{"AGENTS.md": contract("false")}))

    def test_an_unreadable_change_waits(self):
        lp = self.approved()
        with patch.object(deliver.prompts, "changed_paths", side_effect=config.Error("unreadable")):
            self.parked(lp)

    def test_a_failed_stamp_lookup_cannot_look_like_a_new_kit(self):
        lp = self.approved()
        git_out = gitcall.git_out

        def failed(wt, *args, **kw):
            if args[:3] == ("grep", "-qFi", "Suite-Follows-Tree"):
                return 128, "unreadable"
            return git_out(wt, *args, **kw)

        with patch.object(gitcall, "git_out", side_effect=failed):
            self.parked(lp)

    def test_a_new_target_with_users_stops_an_unchecked_delivery(self):
        lp = self.passed(**{"author.py": "new"})
        with patch.object(deliver, "merge_lock", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            deliver.join_line(lp, lp.upstream, self.fail)
        (self.owner / "AGENTS.md").write_text(contract())
        self.advance()
        self.parked(lp)
        self.assertIn("no reviewer answer", lp.state["error"])

    def checked(self, **files):
        lp = self.approved(chosen=None, risk=("access", "changes sign-in checks"),
                           **{"app/Sign_In.py": "work", **files})
        self.parked(lp)
        tree = lp.state["review"]["tree_sha"]
        lp.state["waiting_on"].update(land=tree, after={})
        land.note(deliver.turn_path(lp, lp.upstream), [tree], lp.run_dir.name, checks=["true"])
        (self.owner / "other").write_text("merged meanwhile")
        self.advance()
        return lp

    def test_a_pass_counts_after_a_clean_rebase(self):
        lp = self.checked()
        with patch.object(roundloop, "verify_work", wraps=roundloop.verify_work) as verify:
            self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        verify.assert_called_once()
        self.assertEqual(lp.state["final_check"], {"where": "behind"})

    def test_a_risky_change_lands_from_a_full_check_that_sent_another_back(self):
        lp = self.approved(chosen=None, risk=("access", "changes sign-in checks"),
                           **{"test_access.py": "assert True\n"})
        self.parked(lp)
        turn = deliver.turn_path(lp, lp.upstream)
        tree = lp.state["review"]["tree_sha"]
        (lp.wt / "culprit.txt").write_text("bad\n")
        run.git(lp.wt, "add", "culprit.txt")
        tested = run.git(lp.wt, "write-tree")
        run.git(lp.wt, "rm", "-f", "culprit.txt")
        lp.state["waiting_on"].update(land=tree, tested=tested, after={}, behind=True)
        land.note(turn, [tree], lp.run_dir.name, checks=["true"], tested=tested)

        def merge():
            head = run.git(lp.wt, "rev-parse", "HEAD")
            self.assertEqual(deliver._suite_trailer(lp, head), f"Suite-Follows-Tree: {tree}")
            deliver.owe_suite(lp.state, lp.wt)
            return True

        self.assertTrue(deliver.join_line(lp, lp.upstream, merge))
        self.assertEqual(lp.state["line_tree"], tested)
        self.assertEqual(lp.state["final_check"], {"where": "behind"})
        self.assertEqual([m["run"] for m in behind.owed(turn)], [lp.state["run_id"]])

    def test_a_pass_over_a_red_target_goes_back(self):
        lp = self.checked()
        wait = lp.state["waiting_on"]
        turn = deliver.turn_path(lp, lp.upstream)
        target_tree = run.git(lp.wt, "rev-parse", f"{lp.base_sha}^{{tree}}")
        wait["over"] = ["old"]
        land.note(turn, [], lp.run_dir.name, red={
            target_tree: {"probe": {"command": "true"}, "tests": ["old"]},
            wait["land"]: {"as": target_tree},
        })
        self.assertIsNone(land.passed(turn, wait["land"]))
        self.parked(lp)

    def test_a_changed_suite_rejoins_with_updated_review_then_reuses_new_pass(self):
        lp = self.approved(once="true", risk=("access", "changes sign-in checks"), **{"app/Sign_In.py": "work"})
        self.parked(lp)
        turn = deliver.turn_path(lp, lp.upstream)

        def passed(cmd):
            checks = land._landing_checks(lp.run_dir, record.read_state(lp.run_dir), lp.wt, lp.base_sha)
            self.assertEqual(checks, (cmd,))
            tree = gitcall.commit_identity(lp.wt)["tree_sha"]
            lp.state["waiting_on"].update(land=tree, after={})
            land.note(turn, [tree], lp.run_dir.name, checks=checks)
            lp.write()

        passed("true")
        (self.owner / "AGENTS.md").write_text(contract("test ! -f work.txt"))
        self.advance()
        self.parked(lp)
        self.assertTrue(roundloop.current_review(lp))
        passed("test ! -f work.txt")
        (self.owner / "other").write_text("unrelated\n")
        self.advance()
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})

    def test_an_independent_check_only_temporarily_matches_the_suite(self):
        lp = self.approved(once="true  # once\ntest -f base.txt", risk=("access", "changes sign-in checks"),
                           **{"app/Sign_In.py": "work"})
        rules = self.owner / "AGENTS.md"
        rules.write_text(contract("test -f base.txt"))
        self.advance()
        self.parked(lp)
        rules.write_text(contract("test -f work.txt"))
        self.advance()
        run.git(lp.wt, "fetch", "origin")
        self.assertEqual(land.once_commands(lp.run_dir, lp.state, lp.wt, lp.upstream),
                         ["test -f base.txt", "test -f work.txt"])

    def test_an_absent_receipt_goes_back(self):
        lp = self.approved(once="", risk=("access", "changes sign-in checks"), **{"app/Sign_In.py": "work"})
        self.parked(lp)
        lp.state["waiting_on"].update(land=lp.state["review"]["tree_sha"], after={})
        (self.owner / "other").write_text("merged meanwhile")
        self.advance()
        self.parked(lp)

    def test_an_expired_receipt_cannot_substitute_the_base_suite(self):
        lp = self.approved(once="", risk=("access", "changes sign-in checks"), **{"app/Sign_In.py": "work"})
        self.parked(lp)
        rules = self.owner / "AGENTS.md"
        original = rules.read_text()
        rules.write_text(original.replace("true", "test -f work.txt"))
        self.advance()
        run.git(lp.wt, "fetch", "origin")
        checked = run.git(lp.wt, "merge-tree", "--write-tree", "origin/main", "HEAD")
        turn = deliver.turn_path(lp, lp.upstream)
        lp.state["waiting_on"].update(land=checked, after={})
        lp.write()
        land.note(turn, [checked], lp.run_dir.name, checks=["test -f work.txt"],
                  at=time.time() - land.KEEP - 1)
        self.assertIsNone(land.passed(turn, checked))
        rules.write_text(original)
        (self.owner / "more").write_text("restore original suite")
        self.advance()
        self.parked(lp)

    def test_a_saved_line_pass_does_not_cover_a_changed_suite_after_red_park(self):
        lp = self.checked()
        with patch.object(roundloop, "verify_work", return_value=(False, "red")), \
                patch.object(roundloop, "target_fails", return_value="red"):
            self.assertFalse(deliver.join_line(lp, lp.upstream, self.fail))
        lp.state = record.read_state(lp.run_dir)
        lp.state.pop("waiting_on")
        (self.owner / "AGENTS.md").write_text(contract("test ! -f work.txt"))
        (self.owner / "other").write_text("mended with new suite")
        self.advance()
        lp.state["state"] = "running"
        roundloop.rounds(lp)
        self.parked(lp)

    def test_a_saved_line_pass_does_not_cover_a_suite_change_before_delivery(self):
        lp = self.checked()
        verify = roundloop.verify_work

        def change_suite(lp):
            (self.owner / "AGENTS.md").write_text(contract("test ! -f work.txt"))
            self.advance()
            return verify(lp)

        with patch.object(roundloop, "verify_work", side_effect=change_suite):
            self.parked(lp)
        self.assertTrue(roundloop.current_review(lp))

    def test_a_saved_line_pass_without_checks_needs_checks_only_for_a_suite(self):
        lp = self.approved(once="", risk=("access", "changes sign-in checks"), **{"app/Sign_In.py": "work"})
        lp.state["line_pass"] = lp.state["review"]["head_sha"]
        self.parked(lp)
        lp.state.pop("waiting_on")
        (self.owner / "AGENTS.md").write_text(contract("none"))
        self.advance()
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})

    def test_a_saved_behind_delivery_rechecks_unproven_suite_on_the_same_tip(self):
        lp = self.checked(once="")
        turn = deliver.turn_path(lp, lp.upstream)
        (self.owner / "AGENTS.md").write_text(contract("test ! -f app/Sign_In.py"))
        self.advance()
        lp.state.update(line_pass=deliver._approval(lp.state), line_head=lp.state["review"]["head_sha"])
        lp.state.pop("waiting_on")
        self.assertTrue(roundloop.integrate(lp, lp.upstream))
        lp.state["waiting_on"] = {"line": turn.name, "joined": 1, "land": lp.state["review"]["tree_sha"],
                                  "behind": True, "tip": lp.base_sha}
        lp.write()
        self.parked(lp)

    def test_an_over_verdict_delivers_when_the_next_tip_has_no_suite(self):
        lp = self.checked(once="")
        wait = lp.state["waiting_on"]
        turn = deliver.turn_path(lp, lp.upstream)
        target_tree = run.git(lp.wt, "rev-parse", f"{lp.base_sha}^{{tree}}")
        wait["over"] = ["old"]
        land.note(turn, [], lp.run_dir.name, red={
            target_tree: {"probe": {"command": "true"}, "tests": ["old"]},
            wait["land"]: {"as": target_tree},
        })
        self.assertIsNone(land.passed(turn, wait["land"]))
        (self.owner / "AGENTS.md").write_text(contract("none"))
        self.advance()
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})

    def test_a_target_with_no_suite_needs_no_command_proof(self):
        lp = self.approved(once="", risk=("access", "changes sign-in checks"), **{"app/Sign_In.py": "work"})
        (self.owner / "AGENTS.md").write_text(contract("none"))
        self.advance()
        run.git(lp.wt, "fetch", "origin")
        run.git(lp.wt, "rebase", "origin/main")
        roundloop.set_base(lp, run.git(lp.wt, "rev-parse", "origin/main"))
        lp.state["review"].update(gitcall.commit_identity(lp.wt))
        lp.write()
        self.parked(lp)
        lp.state["waiting_on"].update(land=lp.state["review"]["tree_sha"], after={})
        (self.owner / "other").write_text("merged meanwhile")
        self.advance()
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})

        lp.state.pop("waiting_on", None)
        (self.owner / "AGENTS.md").write_text(contract("test ! -f work.txt"))
        self.advance()
        self.parked(lp)

    def test_a_pass_outlives_a_park_on_a_red_target(self):
        lp = self.checked()
        with patch.object(roundloop, "verify_work", return_value=(False, "red")), \
                patch.object(roundloop, "target_fails", return_value="red"):
            self.assertFalse(deliver.join_line(lp, lp.upstream, self.fail))
        lp.state = record.read_state(lp.run_dir)
        self.assertEqual(lp.state.pop("waiting_on"), {"ref": lp.upstream, "sha": lp.base_sha})
        (self.owner / "other").write_text("mended")
        self.advance()
        lp.state["state"] = "running"
        roundloop.rounds(lp)
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})

    def test_a_second_move_before_delivery_still_has_the_same_approval(self):
        lp = self.checked()
        verify = roundloop.verify_work

        def another_merge(lp):
            (self.owner / "another").write_text("merged during recheck")
            self.advance()
            return verify(lp)

        with patch.object(roundloop, "verify_work", side_effect=another_merge):
            self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})
        self.assertEqual(lp.base_sha, run.git(self.owner, "rev-parse", "HEAD"))

    def test_a_pass_on_an_unlanded_change_goes_back(self):
        lp = self.checked()
        lp.state["waiting_on"]["after"] = {"earlier": "a" * 40}
        self.parked(lp)

    def test_one_checked_on_top_wakes_once_the_one_that_lands_anew_merged(self):
        lp, woken = self.checked(), []
        lp.state.update(state="running", **record.process_owner())
        lp.write()
        wait, later = lp.state["waiting_on"], lp.run_dir.with_name("later")
        later.mkdir()
        land.note(later.with_name(wait["line"]), [wait["land"]], lp.run_dir.name, checks=["true"])
        on_top = {"run_id": "later", "state": "waiting", "waiting_on": {
            **wait, "after": {lp.run_dir.name: wait["land"]}}}
        record.save_state(later, on_top)

        def wake(name, _log):
            woken.append((name, record.read_state(lp.run_dir)["merged"]))
            if not woken[-1][1]:    # it finds the one ahead of it not landed, and goes back
                record.save_state(later, {**on_top, "waiting_on": {"line": wait["line"], "joined": 1}})

        with patch.object(config, "RUNS", later.parent), patch.object(watch, "launch_resume", side_effect=wake):
            self.assertTrue(deliver.join_line(
                lp, lp.upstream, lambda: lp.state.update(merged=True) or lp.write() or True))
            self.assertEqual(woken, [("later", True)])
            for change, anew in (({}, {"run"}), ({"step": "merge"}, {"run"}), ({"step": "executor"}, set()),
                                 ({"state": "waiting"}, set()), ({"on_target": True}, set()), ({"merged": True}, set())):
                record.save_state(lp.run_dir, {**lp.state, "merged": False, "step": "done-when", **change})
                ahead = deliver.members_ahead(Mock(run_dir=later, state=on_top), later.with_name(wait["line"]))
                self.assertEqual((land.landing_anew(), ahead), (anew, len(anew)), change)   # woken early, it waits

    def test_a_conflict_fix_needs_its_own_pass(self):
        lp = self.checked(shared="our work")
        lp.once = ["true"]    # the re-review keeps the probe head
        (self.owner / "shared").write_text("their work")
        self.advance()
        with patch.object(roundloop, "execute", side_effect=lambda *args: step.resolve(lp.wt)) as fixer:
            self.parked(lp)
        fixer.assert_called_once()
        self.assertIn("no reviewer answer", lp.state["error"])


if __name__ == "__main__":
    unittest.main()
