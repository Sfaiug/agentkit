"""A list's commands of one checkout share its tree on a suite helper: each asks for room at its
own price, and the tree serves it while the machine takes tests and still has it; a machine with
no room, role or answer keeps it for the list's next command and its end. Offline:
test_suite_helper.py's fake ssh.
"""

import os
import subprocess
import time
import unittest
from unittest.mock import patch

import test_suite_helper as fixture
from fixtures.clock import Clock
from agentkit import config, helper

TAKES = 'suite_helper = "acme-mac"\n'
WITHDRAWN = TAKES + '[machines."acme-mac"]\nwork = ["turns"]\n'
TWO = '[machines."acme-mac"]\n[machines."acme-box"]\n'


class ListTrees(unittest.TestCase):
    turn = fixture.SuiteHelper.turn

    def setUp(self):
        fixture.SuiteHelper.setUp(self)
        self.trees, self.prepared, self.codes, self.during = {}, {}, {}, {}
        self.finished, self.probes, self.now = [], {}, 0.0
        clock = Clock(time.sleep)
        clock.monotonic = lambda: self.now
        self.stack.enter_context(patch.object(helper, "time", clock))
        self.holds = []
        self.known, self.attempts = "", []
        remote = helper._remote

        def answer(alias, verb, *args, **kwargs):
            # The fake helper answers, `during[verb]` runs before ak reads it, and it exits as
            # `codes[verb]` says.
            reply = remote(alias, verb, *args, **kwargs)
            if verb == "probe" and alias in self.probes:
                reply.stdout = self.probes[alias]
            if verb == "known":
                reply.stdout = self.known
            if verb == "prepare":
                self.attempts.append(args[0])
                self.holds.append(args[3:])
            if verb == "finish":
                self.finished.append(args[0])
            self.during.pop(verb, lambda: None)()
            if verb in self.codes:
                reply.returncode = self.codes.pop(verb)
            return reply
        self.stack.enter_context(patch.object(helper, "_remote", side_effect=answer))

    def start(self, cpus, mem=500, command="true", **kw):
        (self.fake / "calls").unlink(missing_ok=True)
        away, why = helper.start(cpus, mem, self.repo, lambda _: None, command,
                                 prepared=self.prepared, trees=self.trees, **kw)
        calls = self.fake / "calls"
        return away, why, calls.read_text().split() if calls.exists() else []

    def configure(self, text):
        (config.HOME / config.CONFIG_NAME).write_text(text)

    def advance(self, seconds, after=lambda: None):
        def step():
            self.now += seconds
            after()
        return step

    def test_one_place_reserves_just_its_own_cpus_at_preparation(self):
        for free, count, cpus in ((2, 1, 2), (3, 1, 3), (4, 2, 2)):
            with self.subTest(free=free):
                self.trees.clear()
                self.probes["acme-mac"] = f"cpus 8\nload {8 - free}\nroom_mb 8192\n"
                away, why, _ = self.start(1)
                self.assertIsNotNone(away, why)
                self.assertEqual((away.count, away.cpus), (count, cpus))
                self.assertEqual(self.holds.pop(), (cpus, "quote", 1000) if count == 1
                                 else ("", "", 1000))

    def test_only_a_suite_quotes_the_first_vm_including_its_memory_floor(self):
        self.configure(TAKES + '[machines."acme-mac"]\nwork = ["tests", "turns"]\n')
        self.probes["acme-mac"] = "cpus 8\nload 0\nroom_mb 8192\nturns 1\n"
        commit = subprocess.check_output([*self.git, "rev-parse", "HEAD"], text=True).strip()
        with patch.object(helper, "_least", return_value=3120):
            for kw, quote in (({}, ("", "", 3120)), ({"one": True}, (4, "", 3120)),
                              ({"one": True, "warm": True, "commit": commit}, (4, "warm", 3120)),
                              ({"turn": lambda tar: None}, (2,))):
                with self.subTest(quote=quote):
                    away, why = helper.start(2, 450, self.repo, lambda _: None, "true", **kw)
                    self.assertIsNotNone(away, why)
                    self.assertEqual(self.holds.pop(), quote)

    def test_each_command_asks_for_room_at_its_own_price_and_reuses_the_tree(self):
        # six idle CPUs: VMs of two CPUs at least, a piece's memory twice over
        first, _, calls = self.start(1)
        self.assertEqual((first.count, first.cpus, first.memory_mb, calls),
                         (3, 2, 1000, ["probe", "known", "prepare"]))
        self.assertEqual((self.trees, list(self.prepared)), ({"acme-mac": first}, [first.key]))
        self.assertEqual(self.start(7)[1:], ("helper acme-mac has no room (6 spare CPUs and "
                                             "524288 MiB)", ["probe"]))
        second, _, calls = self.start(3, 800)
        self.assertEqual((second.key, second.count, second.cpus, second.memory_mb, calls),
                         (first.key, 2, 3, 1600, ["probe", "keep"]))
        self.assertEqual((self.trees, list(self.prepared)), ({"acme-mac": second}, [first.key]))

    def test_machines_rerank_at_each_command_s_price_and_retain_each_tree(self):
        self.configure(TWO)
        self.probes = {"acme-mac": "cpus 6\nload 0\nroom_mb 2000\n",
                       "acme-box": "cpus 4\nload 0\nroom_mb 8000\n"}
        first = self.start(1, 300)[0]       # acme-mac fits 3 vs 2 on acme-box
        second = self.start(1, 1000)[0]     # acme-box fits 2 vs 1 on acme-mac
        self.assertEqual((first.alias, first.count, second.alias, second.count),
                         ("acme-mac", 3, "acme-box", 2))
        self.assertEqual(self.trees, {"acme-mac": first, "acme-box": second})
        third, _, calls = self.start(1, 300)
        self.assertEqual((third, calls), (first, ["probe", "probe", "keep"]))
        self.assertEqual(self.trees, {"acme-mac": first, "acme-box": second})

    def test_a_machine_without_the_role_or_an_answer_keeps_the_tree_for_the_next_command(self):
        first = self.start(1)[0]
        self.configure(WITHDRAWN)
        self.assertEqual(self.start(1), (None, "no suite helper set up", []))
        self.configure(TAKES)
        self.codes["keep"] = helper.LOST
        self.assertEqual(self.start(1)[1:], ("helper acme-mac did not answer (asleep or away)",
                                             ["probe", "keep"]))
        self.assertEqual(self.start(1)[::2], (first, ["probe", "keep"]))
        self.assertEqual(self.trees, {"acme-mac": first})

    def test_a_role_withdrawn_while_the_helper_answers_gets_nothing(self):
        first = self.start(1)[0]
        # A probe or `keep` answered as the role went sends nothing more: the list's tree stays
        # with it, expired or not, and one prepared as the role went goes at once.
        for tree, verb, code, calls in (
                (first, "probe", 0, ["probe"]), (first, "keep", 0, ["probe", "keep"]),
                (first, "keep", helper.BROKEN, ["probe", "keep"]),
                (None, "probe", 0, ["probe"]),
                (None, "prepare", 0, ["probe", "known", "prepare", "finish"])):
            with self.subTest(tree=bool(tree), verb=verb, code=code):
                self.configure(TAKES)
                self.trees.clear()
                self.trees.update({"acme-mac": tree} if tree else {})
                self.codes, self.during[verb] = {"keep": code}, lambda: self.configure(WITHDRAWN)
                self.assertEqual(self.start(1), (None, "helper acme-mac takes no tests", calls))
                self.assertEqual(self.trees, {"acme-mac": tree} if tree else {})

    def test_eligibility_checked_before_sending_a_parcel(self):
        first = self.start(1)[0]
        self.known = subprocess.check_output([*self.git, "rev-parse", "HEAD"], text=True).strip()
        parcel = helper._parcel

        def pack(cwd, default, known, *args, **kw):
            heads = parcel(cwd, default, known, *args, **kw)
            self.during.pop("parcel" if known else "retry", lambda: None)()
            return heads

        for when, packs, calls in (("known", 0, []), ("parcel", 1, []),
                                   ("prepare", 1, ["prepare", "finish"]),
                                   ("retry", 2, ["prepare", "finish"])):
            with self.subTest(when=when), patch.object(helper, "_parcel", side_effect=pack) as packed:
                self.configure(TAKES)
                self.attempts.clear()
                self.finished.clear()
                self.codes.update(keep=helper.BROKEN, prepare=helper.LACKS)
                self.during[when] = lambda: self.configure(WITHDRAWN)
                self.assertEqual(self.start(1), (None, "helper acme-mac takes no tests",
                                                 ["probe", "keep", "known", *calls]))
                self.assertEqual(packed.call_count, packs)
                self.assertEqual(self.finished, self.attempts)
                self.assertNotIn(first.key, self.finished)
                self.assertEqual((self.trees, list(self.prepared)),
                                 ({"acme-mac": first}, [first.key]))

    def test_no_answer_to_known_leaves_nothing_to_finish(self):
        self.codes["known"] = helper.LOST
        self.assertEqual(self.start(1), (None, "helper acme-mac did not answer (asleep or away)",
                                         ["probe", "known"]))

    def test_one_place_can_go_to_the_next_machine_after_known(self):
        self.configure(TWO)
        self.probes["acme-box"] = "cpus 2\nload 0\nroom_mb 8192\n"
        self.during["known"] = lambda: self.configure('[machines."acme-box"]\n')
        away, why, calls = self.start(1, one=True)
        self.assertEqual((away.alias, why, calls),
                         ("acme-box", "", ["probe", "probe", "known", "known", "prepare"]))
        self.assertEqual((self.trees, list(self.prepared)), ({"acme-box": away}, [away.key]))

    def test_a_turn_withdrawn_while_packing_is_not_sent(self):
        self.configure(WITHDRAWN)    # turns only
        self.probes["acme-mac"] = "cpus 8\nload 0\nroom_mb 8192\nturns 1\n"
        self.assertEqual(self.start(1, turn=lambda tar: self.configure(TAKES)),
                         (None, "helper acme-mac takes no turns", ["probe", "known"]))
        self.assertEqual((self.trees, self.prepared), ({}, {}))

    def test_a_kept_tree_keeps_the_branches_its_parcel_holds(self):
        subprocess.run([*self.git, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD"],
                       check=True)
        first = self.start(1)[0]
        subprocess.run([*self.git, "remote", "set-head", "origin", "main"], check=True)
        self.assertEqual(self.start(1)[::2], (first, ["probe", "keep"]))

    def test_each_machine_s_own_line_must_fit(self):
        long = f"topic/{'a' * 200}/{'b' * 200}"
        subprocess.run([*self.git, "update-ref", f"refs/remotes/origin/{long}", "HEAD"], check=True)
        origin = lambda name: subprocess.run([*self.git, "remote", "set-head", "origin", name],
                                             check=True)
        origin(long)
        first, wide = self.start(1)[0], 2 ** 64 - 1
        origin("main")
        line = helper.piece(first._replace(cpus=wide, memory_mb=wide, default="main"),
                            f"{wide}/{wide}", "true #")[-1]
        command = "true #" + "x" * (helper.MAX_ARG_STRLEN - 1 - len(os.fsencode(line)))
        # The tree kept for the long branch cannot take it: a fresh one there can, and replaces it
        # once granted; and still can once origin names the long branch again, which no fresh one
        # could take.
        self.codes["prepare"] = helper.FULL
        self.assertEqual(self.start(1, command=command)[1:],
                         ("helper acme-mac has no room", ["probe", "known", "prepare", "finish"]))
        self.assertEqual(self.trees, {"acme-mac": first})
        second, _, calls = self.start(1, command=command)
        self.assertEqual((second.default, calls), ("main", ["probe", "known", "prepare", "finish"]))
        origin(long)
        self.assertEqual(self.start(1, command=command)[::2], (second, ["probe", "keep"]))
        self.trees.clear()
        self.assertEqual(self.start(1, command=command)[::2], (None, []))

    def test_a_tree_expired_there_is_prepared_anew_where_a_broken_one_is_not(self):
        first = self.start(1)[0]
        self.codes["keep"] = helper.BROKEN
        second, _, calls = self.start(1)
        self.assertEqual((second.alias, calls), ("acme-mac", ["probe", "keep", "known", "prepare",
                                                              "finish"]))
        self.assertNotEqual(second.key, first.key)
        self.assertEqual((self.trees, list(self.prepared)),
                         ({"acme-mac": second}, [first.key, second.key]))
        self.codes.update(keep=helper.BROKEN, prepare=helper.BROKEN)
        self.assertEqual(self.start(1), (None, "helper acme-mac could not prepare or run the "
                                         "container", ["probe", "keep", "known", "prepare",
                                                       "finish"]))
        # The list's own tree still serves while no fresh one is tried there.
        self.assertEqual(self.start(1)[::2], (second, ["probe", "keep"]))
        self.codes["keep"] = helper.BROKEN
        self.assertEqual(self.start(1), (None, "helper acme-mac could not prepare or run the "
                                         "container", ["probe", "keep"]))
        self.assertEqual(self.trees, {"acme-mac": second})

    def test_replacing_an_expired_tree_excludes_old_finish_from_prepare_time(self):
        first = self.start(1)[0]
        self.finished.clear()
        self.codes["keep"] = helper.BROKEN
        self.during.update(known=self.advance(3), prepare=self.advance(5),
                           finish=self.advance(23))
        second, _, calls = self.start(1)
        self.assertEqual((second.alias, calls, self.finished),
                         ("acme-mac", ["probe", "keep", "known", "prepare", "finish"],
                          [first.key]))
        self.assertEqual((self.trees, self.prepared[second.key]), ({"acme-mac": second}, 8.0))

    def test_role_withdrawn_during_old_tree_finish_finishes_new_key_and_grants_nothing(self):
        first = self.start(1)[0]
        self.finished.clear()
        self.codes["keep"] = helper.BROKEN
        self.during.update(known=self.advance(3), prepare=self.advance(5),
                           finish=self.advance(23, lambda: self.configure(WITHDRAWN)))
        self.assertEqual(self.start(1), (None, "helper acme-mac takes no tests",
                                         ["probe", "keep", "known", "prepare", "finish",
                                          "finish"]))
        self.assertEqual((self.trees, list(self.prepared)), ({}, [first.key]))
        self.assertEqual((len(self.finished), self.finished[0]), (2, first.key))
        self.assertNotEqual(self.finished[1], first.key)


if __name__ == "__main__":
    unittest.main()
