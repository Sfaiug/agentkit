"""A red batch whose suite piece named the tests that failed again alone is narrowed by those
tests first: each halfway step runs them alone, a pass, each named as run, moving the search
deeper, and the stack right behind the deepest one they pass in is the member that turned them
red.  A confirmed failure moves the search earlier.  It fixes, at once as they fail on the
target's tip with it alone too and pass on its bare tip; the tests run alone on the top rebuilt without it, and passing there, that top, checked whole, lands with every stack under it
in the same pass.  An inconclusive step gets its whole check, as without them.  No stack below
the first holding a red test's file runs it; a test named by no file runs there, and a suite
naming it not there passes it, unless it named it run and failed too or the run moved its
checkout, and a probe on a suite helper passes it only on names the helper handed back.  A
probe silence stopped before it ended them is red in them, as one failing them is; one the
shell or a signal ended, here or there, proves nothing of what it named, nor does such a step.

An independent red on the default branch narrows alike, a probe a step, from a pass before it to
its tip, until a pass and that same failure stand on adjacent revisions; a probe off its rule,
unpinned, unknown or failing other tests ends the search with nothing.

Offline: real Git and checks, the suite a shell runner that runs only those asked for and
names each it runs and each that fails, sandbox records, fake processes and wakes; a helper's
piece runs here, its names read back through a stand-in for its ssh.
"""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_lander
import test_merge_train
from fixtures.landing import proven
from agentkit import (config, delivery_latency, gate, gitcall, helper, history, land, local_objects, record,
                      release_batch, run, turns, verification, verification_history, verification_isolation,
                      verification_result)

# t_fine then t_tax, or just those AK_ONLY lists; t_tax fails on a tree holding broken.txt.
NAMED = ('if [ -n "$AK_ONLY" ]; then tests=$(cat "$AK_ONLY"); else tests="t_fine t_tax"; fi; '
         ': "$AK_SHARD"; code=0; for t in $tests; do echo "$t" >> "${AK_RAN:-/dev/null}"; '
         'if [ "$t" = t_tax ] && [ -f broken.txt ]; '
         'then echo "FAIL $t"; echo "$t" >> "${AK_FAILED:-/dev/null}"; code=1; '
         'else echo "PASS $t"; fi; done; exit $code')
# Every test_*.sh the tree holds, or those AK_ONLY lists that it holds, naming each it runs.
FILES = ('if [ -n "$AK_ONLY" ]; then tests=$(cat "$AK_ONLY"); else tests=$(ls test_*.sh); fi; '
         ': "$AK_SHARD"; code=0; for t in $tests; do [ -f "$t" ] || continue; '
         'echo "$t" >> "${AK_RAN:-/dev/null}"; bash "$t" || '
         '{ echo "$t" >> "${AK_FAILED:-/dev/null}"; code=1; }; done; exit $code')
# FILES, its tests named by no file as test functions are (test_new.sh as test_new), a listed
# test the tree does not hold failing the run, named as not there.
ABSENT = ('if [ -n "$AK_ONLY" ]; then tests=$(cat "$AK_ONLY"); '
          'else tests=$(basename -s .sh test_*.sh); fi; '
          ': "$AK_SHARD"; code=0; for t in $tests; do [ -f "$t.sh" ] || '
          '{ echo "$t" >> "${AK_NOT_THERE:-/dev/null}"; code=1; continue; }; '
          'echo "$t" >> "${AK_RAN:-/dev/null}"; bash "$t.sh" || '
          '{ echo "$t" >> "${AK_FAILED:-/dev/null}"; code=1; }; done; exit $code')


def on(*members):
    """The files a stack of those members holds."""
    return {f"member-{n}.txt" for n in members}


class NarrowFixture(test_lander.LanderFixture):
    stacked_files = test_merge_train.MergeTrain.stacked_files
    assert_members_deliver_in_order = test_merge_train.MergeTrain.assert_members_deliver_in_order

    def check(self, cmds, cwd, log_path, *args, **kw):
        self.trees.append(set(run.git(cwd, "ls-tree", "--name-only", "HEAD").splitlines()))
        return super().check(cmds, cwd, log_path, *args, **kw)

    def setUp(self):
        super().setUp()
        self.trees = []
        self.log = []

    def narrow(self, suite, base, count, culprit, change, waits=False):
        """Land `count` members on a target declaring `suite` and holding `base`, the
        `culprit` adding `change`, which `waits` for the members ahead of it where its tests'
        check on the target's tip with it alone proves nothing: the checks that ran, as
        (members, tests), its red."""
        for name, text in {"AGENTS.md": f"---\ntests: {suite}\n---\n", **base}.items():
            (self.repo / name).write_text(text)
        self.commit("declare a suite that names its failed tests")
        run.git(self.repo, "push", "origin", "main")
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        proven(self.repo, self.turn.name, suite)
        members = [self.member(f"member-{n}", joined=n, **{
            f"member-{n}.txt": f"{n}\n", **(change if n == culprit else {})})
            for n in range(1, count + 1)]
        self.advance()
        with patch.object(gate, "derived_heavy_limit", return_value=1):
            land.check_line(self.turn, self.log.append)
        good = [member for n, member in enumerate(members, 1) if n != culprit]
        for index, member in enumerate(good):
            wait = self.wait(member)
            self.assertNotIn("fix", wait)
            self.assertEqual(wait["after"], {m.name: self.wait(m)["land"] for m in good[:index]})
            self.assertFalse(set(change) & self.stacked_files(wait["land"]))
        # red on top of members ahead, it waits for them to leave the line unless its tests fail
        # on the target's tip with it alone too; with none ahead, or so, it is fixed now
        ahead = {m.name: self.wait(m)["land"] for m in members[:culprit - 1]} if waits else {}
        self.assertEqual(self.wait(members[culprit - 1]).get("after", {}), ahead)
        self.assertEqual(sorted(call.args[0] for call in self.wake.call_args_list),
                         sorted(m.name for m in members if m == good[0] or m not in good and not ahead))
        self.assert_members_deliver_in_order(good)
        self.assert_cleaned()
        checked = [({f for f in files if f.startswith("member-")}, kw.get("only"))
                   for files, (_, _, kw) in zip(self.trees, self.checks)]
        return checked, self.wait(members[culprit - 1])["fix"]


class RedNarrowedByItsFailedTests(NarrowFixture, unittest.TestCase):
    def test_an_unconfirmed_failure_guides_probes_until_the_whole_check_decides(self):
        suite = 'if [ -n "$AK_ONLY" ] && [ -f broken.txt ]; then unset AK_RAN; fi; ' + NAMED
        history.start_run("member-4", repo="acme")
        with patch.object(helper, "places", return_value=0), patch.object(gate, "places", return_value=1):
            checked, fix = self.narrow(suite, {}, 8, 2, {"broken.txt": "broken\n"}, waits=True)
        self.assertEqual([len(m) for m, tests in checked if tests is None], [8, 2, 7])
        self.assertEqual(fix["tests"], ["t_tax"])
        self.assertIn("reports an unconfirmed failure up to member-4", "\n".join(self.log))
        with closing(history._connect(readonly=True)) as db:
            self.assertEqual(db.execute("SELECT outcome FROM landing_decisions WHERE "
                                        "decision='probe' AND run_id='member-4'").fetchall(), [(None,)])

    def test_a_misleading_failure_leaves_the_search_free_to_go_deeper(self):
        suite = ('if [ -n "$AK_ONLY" ] && [ -f member-2.txt ] && [ ! -f member-3.txt ]; '
                 'then echo t_tax >> "$AK_FAILED"; exit 1; fi; ' + NAMED)
        with patch.object(helper, "places", return_value=0), patch.object(gate, "places", return_value=1):
            checked, fix = self.narrow(suite, {}, 4, 3, {"broken.txt": "broken\n"})
        self.assertEqual([m for m, tests in checked if tests is None],
                         [on(1, 2, 3, 4), on(1, 2), on(1, 2, 4)])
        self.assertEqual(fix["tests"], ["t_tax"])

    def test_a_deeper_pass_in_the_same_round_outweighs_a_hint(self):
        suite = ('if [ -n "$AK_ONLY" ] && [ ! -f member-4.txt ]; '
                 'then echo t_tax >> "$AK_FAILED"; exit 1; fi; ' + NAMED)
        with patch.object(helper, "places", return_value=0), patch.object(gate, "places", return_value=2):
            checked, fix = self.narrow(suite, {}, 8, 7, {"broken.txt": "broken\n"}, waits=True)
        self.assertIn("unconfirmed failure up to member-2, passes up to member-5", "\n".join(self.log))
        self.assertEqual([len(m) for m, tests in checked if tests is None], [8, 7])
        self.assertEqual(fix["tests"], ["t_tax"])

    def test_a_bad_fourth_of_six_is_found_by_its_failed_tests_alone(self):
        checked, fix = self.narrow(NAMED, {}, 6, 4, {"broken.txt": "broken\n"})
        self.assertEqual(checked, [
            (on(1, 2, 3, 4, 5, 6), None),       # the deepest, whole: red on t_tax
            (on(1, 2, 3), ["t_tax"]),           # halfway: they pass, deeper
            (on(1, 2, 3, 4), ["t_tax"]),        # confirmed red, behind their pass
            (on(4), ["t_tax"]),                 # on the tip with it alone: red
            (on(), ["t_tax"]),                  # on the bare tip: green, so its own
            (on(1, 2, 3, 5, 6), ["t_tax"]),     # rebuilt: they pass, so whole checks go on
            (on(1, 2, 3, 5, 6), None)])         # rebuilt, whole
        self.assertEqual(fix["tests"], ["t_tax"])
        self.assertIn("FAIL t_tax", Path(fix["log"]).read_text())

    def test_a_test_a_later_member_added_blames_no_stack_without_it(self):
        checked, fix = self.narrow(FILES, {"test_existing.sh": "exit 0\n"}, 4, 3,
                                   {"test_new.sh": "exit 1\n"})
        self.assertEqual(checked, [
            (on(1, 2, 3, 4), None),             # the deepest, whole: red on test_new.sh
            (on(1, 2, 3), ["test_new.sh"]),     # the first holding it: confirmed red, blamed
            (on(3), ["test_new.sh"]),           # on the tip with it alone: red
            (on(), ["test_new.sh"]),            # on the bare tip: not there, so its own
            (on(1, 2, 4), ["test_new.sh"]),     # rebuilt: not there, proves nothing
            (on(1, 2, 4), None)])               # rebuilt, whole
        self.assertEqual(fix["tests"], ["test_new.sh"])

    def test_a_stack_whose_suite_names_the_red_test_not_there_passes_it(self):
        checked, fix = self.narrow(ABSENT, {"test_existing.sh": "exit 0\n"}, 4, 3,
                                   {"test_new.sh": "exit 1\n"})
        self.assertEqual(checked, [
            (on(1, 2, 3, 4), None),             # the deepest, whole: red on test_new.sh
            (on(1, 2), ["test_new"]),           # not there: it passes, deeper
            (on(1, 2, 3), ["test_new"]),        # confirmed red, behind its pass
            (on(3), ["test_new"]),              # on the tip with it alone: red
            (on(), ["test_new"]),               # on the bare tip: not there, so its own
            (on(1, 2, 4), ["test_new"]),        # rebuilt: not there, it passes
            (on(1, 2, 4), None)])               # rebuilt, whole
        self.assertEqual(fix["tests"], ["test_new"])

    def test_a_checkout_the_tests_alone_moved_is_put_back_and_moves_no_branch(self):
        run.git(self.repo, "branch", "kept")
        kept = run.git(self.repo, "rev-parse", "kept")
        # Run alone on a stack ahead of the bad one, the tests check out the branch `kept`.
        moving = '[ -z "$AK_ONLY" ] || [ -f broken.txt ] || git checkout -q kept; '
        checked, _ = self.narrow(moving + NAMED,
                                 {}, 6, 4, {"broken.txt": "broken\n"})
        self.assertEqual(checked, [
            (on(1, 2, 3, 4, 5, 6), None),
            (on(1, 2, 3), ["t_tax"]),           # moved its checkout: proves nothing
            (on(1, 2, 3), None),                # on the stack itself: green
            (on(1, 2, 3, 4), ["t_tax"]),
            (on(4), ["t_tax"]),
            (on(), ["t_tax"]),                  # on the bare tip: moved, not red again
            (on(1, 2, 3, 5, 6), ["t_tax"]),     # moved its checkout: proves nothing
            (on(1, 2, 3, 5, 6), None)])
        self.assertEqual(run.git(self.repo, "rev-parse", "kept"), kept)

    def test_a_test_not_there_after_the_tests_alone_moved_the_checkout_proves_nothing(self):
        run.git(self.repo, "branch", "kept")
        moving = '[ -z "$AK_ONLY" ] || [ -f test_new.sh ] || git checkout -q kept; '
        checked, _ = self.narrow(moving + ABSENT, {"test_existing.sh": "exit 0\n"}, 4, 3,
                                 {"test_new.sh": "exit 1\n"})
        self.assertEqual(checked, [
            (on(1, 2, 3, 4), None),
            (on(1, 2), ["test_new"]),           # moved its checkout: proves nothing
            (on(1, 2), None),                   # on the stack itself: green
            (on(1, 2, 3), ["test_new"]),
            (on(3), ["test_new"]),
            (on(), ["test_new"]),
            (on(1, 2, 4), ["test_new"]),
            (on(1, 2, 4), None)])


HIDING = ('flag=hidden; if [ -n "$AK_SHARD" ]; then flag=broken; elif [ -f ../outage ]; then exit 1; fi; '
          'if [ -f times.txt ]; then cat times.txt; fi; '
          + NAMED.replace("broken.txt", "$flag.txt") + " # price")


class TheFirstCheckRunsTheSuiteWhole(NarrowFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(gate, "derived_heavy_limit", return_value=2))
        self.stack.enter_context(patch.object(gate, "whole_checks_that_fit", return_value=1))
        self.advance(**{"AGENTS.md": f"---\ntests: {HIDING}\n---\n"})
        self.base = run.git(self.repo, "rev-parse", "HEAD")

    def join(self, name, joined, **files):
        member = self.member(name, joined=joined, once="", **files)
        history.start_run(name, repo=self.repo)
        return member

    def landed(self, name, **files):
        member = self.join(name, time.time(), **files)
        land.check_line(self.turn, self.log.append)
        with closing(history._connect(readonly=True)) as db:
            return self.wait(member), sorted(db.execute(
                "SELECT command, exit FROM checks WHERE run_id=? AND kind='landing'", (name,)))

    def whole_seconds(self, seconds):
        with closing(history._connect()) as db, db:
            db.execute("UPDATE landing_decisions SET started_at=started_at-? WHERE run_id='good'", (seconds + 1,))
            db.execute("UPDATE checks SET requested_at=requested_at-?, started_at=finished_at-? "
                       "WHERE run_id='good' AND command=?", (seconds + 1, seconds, HIDING))

    def test_recording_landing_whole_keeps_snapshot_aligned_with_write_state(self):
        member = self.join("plain", time.time(), **{"plain.txt": "ok"})
        path = member / "run.json"
        saved = json.loads(path.read_text())
        saved.pop("line_since", None)
        path.write_text(json.dumps(saved))
        land.check_line(self.turn, self.log.append)
        self.assertIn("land", self.wait(member))
        self.assertEqual(record.read_state(member).get("landing_whole"), [HIDING])

    def test_a_short_whole_pass_keeps_the_next_change_from_hiding_a_failure(self):
        wait, rows = self.landed("good", **{"times.txt": "PASS  t_fine (999s)\nPASS  t_tax (1s)\n"})
        self.assertIn("land", wait)
        self.assertEqual(rows, [(HIDING, 0)])
        self.whole_seconds(1)
        self.assertTrue(verification_result.suite_passed(self.turn.name, history.suite_repository(self.repo), HIDING))
        wait, rows = self.landed("later", **{"hidden.txt": "99"})
        self.assertNotIn("land", wait)
        self.assertEqual((wait["fix"]["failed"], rows), (["t_tax"], [(HIDING, 1)] * 2))

    def test_a_whole_pass_at_the_median_target_supersedes_an_older_split(self):
        proven(self.repo, self.turn.name, HIDING)
        good = self.join("good", time.time())
        with record.record(good) as state:
            state["landing_whole"] = [HIDING]
        land.check_line(self.turn)
        self.assertIn("land", self.wait(good))
        with patch.object(delivery_latency, "TARGETS", (300, 90)):
            self.whole_seconds(90)
            self.assertEqual(self.landed("later", **{"later.txt": "ok"})[1], [(HIDING, 0)])

    def test_a_split_is_trusted_only_once_its_own_command_passed_whole_on_the_line(self):
        wait, rows = self.landed("bad", **{"hidden.txt": "99\n"})
        self.assertEqual((wait["fix"]["piece"], wait["fix"]["failed"], rows), ("", ["t_tax"], [(HIDING, 1)] * 2))
        first = self.member("first", joined=time.time(), once="test -f base.txt", **{"a.txt": "a"})
        self.assertCountEqual(self.landed("good", **{"good.txt": "ok"})[1], [("test -f base.txt", 0), (HIDING, 0)])
        self.assertEqual(release_batch.pending(self.wait(first)["land"], self.turn, time.time())[:2], (1, 2))
        self.whole_seconds(min(delivery_latency.TARGETS) + 1)
        split = [(f"AK_SHARD={k}/2 {HIDING}", 0) for k in (1, 2)]
        self.assertEqual(self.landed("later", **{"later.txt": "x\n"})[1], split)
        fresh = HIDING + " # fresh"     # owes a whole pass of its own
        _, rows = self.landed("rewrite", **{"AGENTS.md": f"---\ntests: {fresh}\n---\n"})
        self.assertCountEqual(rows, [(fresh, 0), *split])

    def test_narrowing_and_rebuilding_run_whole_even_after_a_pass(self):
        ahead = self.join("ahead", 1)
        price = self.join("price", 2, **{"hidden.txt": "99"})
        docs = self.join("docs", 3, **{"docs.txt": "ok"})
        tree = run.git(self.repo, "rev-parse", "ak/price^{tree}")
        land.note(self.turn, [], "other", checks=[HIDING], red_stacks={tree: {"command": HIDING, "piece": "1/2"}})
        land.check_line(self.turn)
        self.assertEqual(self.wait(price)["fix"].get("failed"), ["t_tax"])
        self.assertTrue(all("land" in self.wait(member) for member in (ahead, docs)))
        self.assertTrue(all(isinstance(cmd, gate.Unsharded) and not kw["only"]
                            for (cmd,), _, kw in self.checks))

    def test_a_proven_rewrite_cannot_probe_the_unproven_target_in_pieces(self):
        other = NAMED.replace("broken.txt", "hidden.txt")
        proven(self.repo, self.turn.name, other)
        price = self.join("price", 1, **{"hidden.txt": "99"})
        rewrite = self.join("rewrite", 2, **{"AGENTS.md": f"---\ntests: {other}\n---\n"})
        land.check_line(self.turn)
        self.assertIn("fix", self.wait(price))
        self.assertIn("land", self.wait(rewrite))

    def test_a_clone_leaves_after_an_outage_and_the_lander_dies_after_the_tip_passes(self):
        proven(self.repo, self.turn.name, HIDING)
        price = self.join("price", 1, **{"hidden.txt": "99"})
        other = self.root / "acme-two"
        run.git(self.root, "clone", "-c", "user.name=fixture", "-c", "user.email=fixture@localhost",
                str(self.remote), str(other))
        with patch.object(self, "repo", other):
            second = self.join("second", 2, **{"b.txt": "b"})
        outage = config.WT / "outage"
        outage.touch()
        with patch.object(turns, "transient_delay", return_value=0):
            land.check_line(self.turn)
            shutil.rmtree(second)
            land.check_line(self.turn)
            self.assertEqual([red["probes"] for red in land._trees(self.turn, "red")[1].values()], [2])
            outage.unlink()
            with patch.object(land, "_check_members", side_effect=KeyboardInterrupt):
                self.assertRaises(KeyboardInterrupt, land.check_line, self.turn)
            self.assertFalse(land._trees(self.turn, "red")[1])
            land.check_line(self.turn)
            tree = Path(self.wait(price)["fix"]["log"]).stem.removeprefix("lander-")
            land.note(self.turn, [tree], "other", checks=[HIDING, HIDING + " (AK_SHARD unset)"])
            with record.record(price) as state:
                state["waiting_on"] = {"line": self.turn.name, "joined": time.time()}
            land.check_line(self.turn)
            self.assertEqual(self.wait(price)["fix"]["failed"], ["t_tax"])


class ARedTestsFileIsOneItsTreeHolds(test_lander.LanderFixture, unittest.TestCase):
    def test_only_a_file_the_red_stack_holds_bounds_the_search(self):
        trees = []
        for path in ("ok.sh", "t_tax/data.txt", "t/new.sh", "member-4.txt"):
            (self.repo / path).parent.mkdir(exist_ok=True)
            (self.repo / path).write_text("x\n")
            run.git(self.repo, "add", path)
            trees.append(run.git(self.repo, "write-tree"))
        stacks = [(None, None, self.repo, tree) for tree in trees]
        for tests, first in ((["t/new.sh"], 2), (["./t/new.sh::case", "t/new.sh#2"], 2),
                             (["t//new.sh", "t/./new.sh", ".//t/.//./new.sh"], 2),
                             (["t_tax"], 0),        # a directory
                             (["::t_tax"], 0), (["#t_tax"], 0), (["/t_tax"], 0), (["../t_tax"], 0),
                             (["/t/new.sh"], 0), (["./t_tax/../t/new.sh"], 0),
                             *(([f"t/new.sh{end}"], 0) for end in ("/", "//", "/.", "/./")),
                             (["t/new.sh", "t_tax"], 0)):
            with self.subTest(tests=tests):
                self.assertEqual(land._first_holding(stacks, 3, tests), first)


# A piece naming test_new.sh not there.
GONE = 'echo test_new.sh >> "$AK_NOT_THERE"; '


class AProbePassesOnlyOnWhatItsHelperHandsBack(test_lander.LanderFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.directory = self.member(**{"test_new.sh": "exit 1\n"})
        self.state = record.read_state(self.directory)
        self.scratch = self.root / "probe"
        run.git(self.repo, "worktree", "add", "--detach", str(self.scratch),
                self.state["review"]["head_sha"])
        self.addCleanup(run.git, self.repo, "worktree", "remove", "--force", str(self.scratch))

    def probe(self, command, tests=("test_new.sh",), unread=(), here=False):
        """land._probe's answer for `tests`, its piece `command` run here naming into files, as
        piece.sh's do, the lists `unread` never handed back; `here`, with no helper at all."""
        names = {name: self.root / name for name in ("ran", "failed", "flaky", "not-there")}
        for path in names.values():
            path.unlink(missing_ok=True)
        files = " ".join(f"AK_{name.upper().replace('-', '_')}={shlex.quote(str(path))}"
                         for name, path in names.items())

        def remote(_alias, verb, _key, _vm, named, **_kw):
            if verb == "reports":
                raw = b"".join((path.read_bytes() if path.exists() else b"") + b"\0"
                               for path in names.values())
                return subprocess.CompletedProcess([], 255 if unread else 0, raw, b"")
            text = names[named].read_text() if names[named].exists() else ""
            return subprocess.CompletedProcess([], 255 if named in unread else 0, text, "")

        away = SimpleNamespace(alias="acme-linux", key="acme")
        with patch.object(helper, "start", return_value=(away, "")), \
                patch.object(helper, "piece", side_effect=lambda _away, _share, there:
                             ["bash", "-c", f"export {files}\n{there}"]), \
                patch.object(helper, "_remote", side_effect=remote), \
                patch.object(helper, "finish"):
            return land._probe(self.directory, self.state, self.scratch, "tree", command,
                               list(tests), (1, 100), here)

    def test_a_test_its_piece_names_not_there_passes(self):
        self.assertIs(self.probe(GONE + "exit 1"), True)

    def test_a_probe_survives_a_failed_display_binding_and_honours_a_stop(self):
        command = 'echo test_new.sh > "$AK_RAN"'
        with patch.object(land.check_activity, "partial", side_effect=[MemoryError, record.StopRequested]):
            self.assertIs(self.probe(command), True)
            self.assertRaises(record.StopRequested, self.probe, command)

    def test_only_an_ended_failure_of_a_requested_test_neither_run_nor_absent_hints(self):
        failed = 'echo test_new.sh >> "$AK_FAILED"; '
        self.assertEqual(self.probe(failed + "exit 2"), "hint")
        self.assertIs(self.probe(failed + GONE + "exit 1"), True)
        self.assertIsNone(self.probe(failed + GONE + "exit 1", ("test_new.sh", "t_tax")))
        self.assertIsNone(self.probe(failed + "exit 1", ("test_new.sh::case",)))
        for code in (0, 124, 143):
            self.assertIsNone(self.probe(failed + f"exit {code}"))
        for lost in ("ran", "failed", "not-there"):
            self.assertIsNone(self.probe(failed + "exit 1", unread=(lost,)))

    def test_a_test_named_not_there_that_ran_and_failed_is_red(self):
        red = 'echo test_new.sh >> "$AK_RAN"; echo test_new.sh >> "$AK_FAILED"; ' + GONE + "exit 1"
        self.assertIs(self.probe(red), False)
        answer = land._check_tests(self.directory, self.state, self.scratch, "tree", red, "1/1",
                                   ["test_new.sh"], lambda _: None)
        self.assertEqual(answer["fix"]["tests"], ["test_new.sh"])

    def test_a_missing_case_excuses_no_failure_in_the_file_that_ran(self):
        history.start_run(self.directory.name, repo=self.repo)
        head = self.state["review"]["head_sha"]
        only = ["test_new.sh", "test_new.sh::gone"]
        command = ('echo test_new.sh > "$AK_RAN"; if grep -qx test_new.sh::gone "$AK_ONLY"; then '
                   'echo test_new.sh::gone | tee "$AK_NOT_THERE" > "$AK_FAILED"; fi; ')

        def narrow(end, tests=only):
            return land._check_tests(self.directory, self.state, self.scratch, "tree",
                                     command + end, "1/1", tests, lambda _: None)

        self.assertEqual(narrow("exit 0"), {"land": "tree"})
        for tests, code in ((only[:1], 0), (only, 0), (only, 2)):
            with self.subTest(tests=tests, code=code):
                red = f'echo test_new.sh#price >> "$AK_FAILED"; exit {code}'
                self.assertNotIn("land", narrow(red, tests))
                self.assertEqual(self._recorded()[0][-2:], [(code or 1, head)] * 2)
        self.assertNotIn("land", narrow('echo test_new.sh::gone >> "$AK_RAN"; exit 0'))
        self.assertEqual(narrow('echo other.sh | tee -a "$AK_RAN" >> "$AK_FAILED"; exit 0'),
                         {"land": "tree"})
        ok, text = self.gate_run([command + "exit 0"], self.scratch, self.directory / "quick.log",
                                 set(), only=only, shard="1/1", chosen=True)
        self.assertTrue(ok, text)
        self.assertNotIn("flaky:", text)

    def test_names_the_helper_does_not_hand_back_prove_nothing(self):
        red = 'echo t_tax >> "$AK_RAN"; echo t_tax >> "$AK_FAILED"; ' + GONE + "exit 1"
        self.assertIs(self.probe(red, ("t_tax", "test_new.sh")), False)
        self.assertIsNone(self.probe(red, ("t_tax", "test_new.sh"), unread=("failed",)))

    def test_a_run_its_runner_did_not_end_proves_nothing_of_what_it_named(self):
        # t_tax named as run, or as run and failed, and test_new.sh as not there
        ran = 'echo t_tax >> "$AK_RAN"; ' + GONE
        for named, probed, step in ((ran, True, ["land"]),
                                    (ran + 'echo t_tax >> "$AK_FAILED"; ', False, ["fix"])):
            for code in (1, 143, 126, 127):     # its runner's end, SIGTERM's, the shell's
                with self.subTest(named=named, code=code):
                    command, ended = f"{named}exit {code}", code == 1
                    for here in (False, True):
                        self.assertIs(self.probe(command, ("t_tax", "test_new.sh"), here=here),
                                      probed if ended else None)
                    answer = land._check_tests(self.directory, self.state, self.scratch, "tree",
                                               command, "1/1", ["t_tax", "test_new.sh"],
                                               lambda _: None)
                    self.assertEqual(list(answer), step if ended else [])

    def test_a_probe_silence_stopped_before_its_tests_ended_is_red(self):
        self.state["silence_minutes"] = 0.02
        for here in (False, True):
            with self.subTest(here=here):
                self.assertIs(self.probe("exec sleep 60", here=here), False)

    def test_a_test_not_there_on_a_clone_its_piece_moved_proves_nothing(self):
        self.assertIsNone(self.probe(f"git checkout -q --detach {self.base}; {GONE}exit 1"))

    def test_a_probe_here_that_moved_its_checkout_proves_nothing_and_puts_it_back(self):
        head = run.git(self.scratch, "rev-parse", "HEAD")
        self.assertIsNone(self.probe(f"git checkout -q --detach {self.base}; {GONE}exit 1",
                                     here=True))
        self.assertEqual(run.git(self.scratch, "rev-parse", "HEAD"), head)
        self.assertIs(self.probe(GONE + "exit 1", here=True), True)

    def _recorded(self):
        with closing(history._connect(readonly=True)) as db:
            checks = db.execute("SELECT exit, tree FROM checks WHERE run_id=? ORDER BY rowid",
                                (self.directory.name,)).fetchall()
            decisions = db.execute(
                "SELECT decision, outcome FROM landing_decisions WHERE run_id=? ORDER BY rowid",
                (self.directory.name,)).fetchall()
        return checks, decisions

    def test_a_zero_exit_probe_never_records_a_pass_on_reported_failure_or_lost_report(self):
        history.start_run(self.directory.name, repo=self.repo)
        head = self.state["review"]["head_sha"]
        # A clean zero-exit pass keeps exit 0 and check_passed.
        self.assertIs(self.probe('echo test_new.sh > "$AK_RAN"; exit 0', here=True), True)
        self.assertTrue(history.check_passed(self.directory.name, "landing", head))
        # Ran and failed with exit 0: fails both locally and on a helper, never check_passed.
        red = 'echo test_new.sh > "$AK_RAN"; echo test_new.sh > "$AK_FAILED"; exit 0'
        for here in (True, False):
            self.assertIs(self.probe(red, here=here), False)
            checks, decisions = self._recorded()
            self.assertEqual(checks[-1], (1, head))
            self.assertEqual(decisions[-1], ("probe", "fail"))
            self.assertFalse(history.check_passed(self.directory.name, "landing", head))
        # Non-zero raw exit is preserved on confirmed failure.
        self.assertIs(self.probe(red.replace("exit 0", "exit 2"), here=False), False)
        self.assertEqual(self._recorded()[0][-1], (2, head))
        # A lost helper report or an unreported exit 0 is inconclusive, never a recorded pass.
        for command, unread, expected_exit in (
                (red, ("not-there",), None),
                ('echo test_new.sh > "$AK_RAN"; exit 0', ("failed",), None),
                ('echo test_new.sh > "$AK_RAN"; exit 2', ("not-there",), 2),
                ("exit 0", (), None)):
            with self.subTest(command=command, unread=unread):
                self.assertIsNone(self.probe(command, unread=unread, here=not unread))
                checks, decisions = self._recorded()
                self.assertEqual(checks[-1], (expected_exit, head))
                self.assertEqual(decisions[-1], ("probe", None))
                self.assertFalse(history.check_passed(self.directory.name, "landing", head))

    def test_a_nested_failure_counts_while_absent_parts_and_other_profiles_stay_separate(self):
        history.start_run(self.directory.name, repo=self.repo)
        head = self.state["review"]["head_sha"]
        # Nested case failing under a requested file that ran counts even on exit 0.
        for part in ("test_new.sh::price", "test_new.sh#price"):
            cmd = f'echo test_new.sh > "$AK_RAN"; echo {part} > "$AK_FAILED"; exit 0'
            for here in (True, False):
                with self.subTest(part=part, here=here):
                    self.assertIs(self.probe(cmd, ("test_new.sh",), here=here), False)
                    checks, decisions = self._recorded()
                    self.assertEqual(checks[-1], (1, head))
                    self.assertEqual(decisions[-1], ("probe", "fail"))
                    self.assertFalse(history.check_passed(self.directory.name, "landing", head))
        # Parent running does not prove an absent requested case ran.
        only = ("test_new.sh", "test_new.sh::gone")
        absent_cmd = ('echo test_new.sh > "$AK_RAN"; echo test_new.sh::gone > "$AK_NOT_THERE"; '
                      'echo test_new.sh::gone > "$AK_FAILED"; ')
        for code in (0, 1):
            for here in (True, False):
                with self.subTest(absent_code=code, here=here):
                    self.assertIs(self.probe(f"{absent_cmd}exit {code}", only, here=here), True)
                    self.assertEqual(self._recorded()[0][-1], (code, head))
        # Explicitly run and failed still counts even if also marked absent.
        both_cmd = absent_cmd + 'echo test_new.sh::gone >> "$AK_RAN"; '
        for here in (True, False):
            self.assertIs(self.probe(both_cmd + "exit 0", only, here=here), False)
            self.assertFalse(history.check_passed(self.directory.name, "landing", head))
        # An absent enclosing group does not hide a nested failure under a more specific run test.
        grouped = ("test_new.sh", "test_new.sh::cart", "test_new.sh::cart::price")
        grouped_cmd = ('echo test_new.sh > "$AK_RAN"; echo test_new.sh::cart::price >> "$AK_RAN"; '
                       'echo test_new.sh::cart > "$AK_NOT_THERE"; '
                       'echo test_new.sh::cart::price::USD > "$AK_FAILED"; ')
        for raw, expected_exit in ((0, 1), (2, 2)):
            for here in (True, False):
                with self.subTest(grouped_raw=raw, here=here):
                    self.assertIs(self.probe(f"{grouped_cmd}exit {raw}", grouped, here=here), False)
                    checks, decisions = self._recorded()
                    self.assertEqual(checks[-1], (expected_exit, head))
                    self.assertEqual(decisions[-1], ("probe", "fail"))
                    self.assertFalse(history.check_passed(self.directory.name, "landing", head))
        # Failures outside the requested profile keep existing pass/inconclusive/hint behavior.
        other = 'echo test_new.sh > "$AK_RAN"; echo other.sh >> "$AK_RAN"; echo other.sh > "$AK_FAILED"; '
        self.assertIs(self.probe(other + "exit 0", ("test_new.sh",), here=True), True)
        self.assertIsNone(self.probe(other + "exit 1", ("test_new.sh",), here=True))
        self.assertEqual(self._recorded()[0][-1], (1, head))
        parent = 'echo test_new.sh > "$AK_RAN"; echo test_new.sh::case > "$AK_FAILED"; '
        self.assertIsNone(self.probe(parent + "exit 0", ("test_new.sh::case",), here=True))
        self.assertEqual(self.probe(parent + "exit 2", ("test_new.sh::case",), here=True), "hint")
        self.assertEqual(self._recorded()[0][-1], (2, head))


# A suite command a selected probe can split.
SPLIT = ': "$AK_SHARD"; sh suite.sh'


class AnIndependentRedIsNarrowedOneProbeAtATime(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git("init", "-q")
        self.files, self.labels = ["tests/case.py"], [hashlib.sha256(b"tests/case.py").hexdigest()]
        self.ids = [self.commit(SPLIT) for _ in range(3)]

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True,
                                       env={**os.environ, **gitcall.STAMP}).strip()

    def commit(self, suite, note=""):
        (self.repo / "AGENTS.md").write_text(f"---\ntests: {suite}\n---\n{note}")
        self.git("add", ".")
        self.git("commit", "--allow-empty", "-qm", "step")
        return self.git("rev-parse", "HEAD")

    def answer(self, at, labels=()):
        """The worker's selected answer on self.ids[at]: a pass, or a failure of `labels`."""
        tree, rules, command = verification_history.subject(self.repo, self.ids[at])
        return dict(commit=self.ids[at], tree=tree, rules=rules, kind="selected",
                    command_sha256=hashlib.sha256(json.dumps([command]).encode()).hexdigest(),
                    asked=self.labels, reported=2, labels=list(labels), outcome="fail" if labels else "pass",
                    flaky=[], absent=[], seconds=0.1, peak_mb=None, box_cpu_seconds=None)

    def step(self, replies, before=0, tip=-1, files=None, labels=None):
        return verification_isolation.step(self.repo, self.ids[before], self.ids[tip],
                                           self.files if files is None else files,
                                           self.labels if labels is None else labels, replies)

    def test_one_revision_is_narrowed_by_before_and_tip_alone(self):
        self.assertEqual(self.step([], 1), dict(check=self.ids[1]))
        self.assertEqual(self.step([self.answer(1)], 1), dict(check=self.ids[2]))
        self.assertEqual(self.step([self.answer(1), self.answer(2, self.labels)], 1),
                         dict(passed=self.ids[1], failed=self.ids[2]))

    def test_only_before_passing_and_tip_failing_the_same_tests_open_the_bracket(self):
        ok, red = self.answer(0), self.answer(2, self.labels)
        self.assertEqual(self.step([ok, red]), dict(check=self.ids[1]))
        self.assertEqual(self.step([ok, red, self.answer(1)]), dict(passed=self.ids[1], failed=self.ids[2]))
        self.assertEqual(self.step([ok, red, self.answer(1, self.labels)]),
                         dict(passed=self.ids[0], failed=self.ids[1]))
        self.assertEqual(ok["tree"], self.answer(1)["tree"])
        unpriced = {key: value for key, value in ok.items() if key != "peak_mb"}
        for replies in ([self.answer(0, self.labels)], [ok, self.answer(2)], [ok, self.answer(2, ["0" * 64])],
                        [ok, red, self.answer(1, ["0" * 64])],
                        [ok, red, ok],      # another commit of the same tree
                        [unpriced], [dict(ok, flaky=self.labels)], [dict(ok, asked=["0" * 64])]):
            with self.subTest(replies=replies):
                self.assertIsNone(self.step(replies))

    def test_a_revision_off_before_s_rule_is_never_asked(self):
        # ids 3: another rule blob, same command; 5 and 6: a suite no probe can split
        self.ids += [self.commit(SPLIT, "note: revised\n"), self.commit(SPLIT),
                     self.commit("sh suite.sh"), self.commit("sh suite.sh")]
        ok, red = self.answer(0), self.answer(4, self.labels)
        self.assertEqual(self.step([ok, red], 0, 4), dict(check=self.ids[2]))
        for replies, before, tip in (([ok, red, self.answer(2)], 0, 4), ([], 0, 3), ([], 5, 6)):
            with self.subTest(before=before, tip=tip, replies=len(replies)):
                self.assertIsNone(self.step(replies, before, tip))

    def test_no_search_without_its_window_files_or_labels(self):
        for before, tip in ((0, 0), (2, 0)):
            self.assertIsNone(self.step([], before, tip))
        with patch.object(verification, "MAX_PENDING", 1):
            self.assertIsNone(self.step([]))
        for labels in ([], self.labels * 2, [self.labels[0].upper()], [1]):
            self.assertIsNone(self.step([], labels=labels))
        for files in ([], ["tests/case.py\n"], ["../case.py"]):
            self.assertIsNone(self.step([], files=files))
        self.assertIsNone(self.step(()))
        with patch.object(local_objects, "reader", side_effect=gitcall.Stopped("stop")):
            self.assertRaises(gitcall.Stopped, self.step, [])


if __name__ == "__main__":
    unittest.main()
