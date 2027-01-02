"""A full landing saves only the costs of the suite its checked tree declares."""

from contextlib import closing, contextmanager, nullcontext
from decimal import Decimal
from fractions import Fraction
import hashlib
import json
import math
import os
import sqlite3
import time
import unittest
from unittest.mock import Mock, patch

from test_delivery_landing_observations import LandingHistoryFixture, NAMING, ONCE, PIECES
from test_delivery_local_objects import git
from fixtures.akline import rules
from fixtures.clock import Clock
from fixtures.sandbox import Sandbox
from agentkit import (config, deliver, gate, gitcall, history, host, land, landing_history, machines, record, run,
                      suite_maintenance, suite_times, verification, verification_admission,
                      verification_delta, verification_history, verification_patterns, verification_result,
                      verification_service, verification_worker, worker)
from agentkit.verification_admission import compare, measured, source, turn

PROJECT = "abcd1234abcd"
TARGET = """if [ "$AK_SHARD" = 1/2 ]; then echo 'PASS  base.txt (180.0s)'; fi"""
NEW = TARGET.replace("180.0", "22.0")
SUITE, OTHER, SPLIT = "sh suite.sh", "sh other.sh", 'sh suite.sh "$AK_SHARD"'


class CostSource(Sandbox):
    def project(self, name, store=None):
        repo = self.root / name
        apart = ("--separate-git-dir", str(store)) if store else ()
        git(self.root, "init", "-q", *apart, str(repo))
        git(repo, "commit", "--allow-empty", "-qm", "base", env=gitcall.STAMP)
        return repo

    def test_exact_command_and_decimal_measurements_on_a_non_utf8_path(self):
        repo = self.project(os.fsdecode(b"acme-\xff"))
        store = (repo / ".git").resolve()
        found = store.stat()
        bound = [os.fsencode(store).hex(), found.st_dev, found.st_ino, TARGET, "11/10", "2"]
        key = hashlib.sha256(json.dumps(bound).encode()).hexdigest()
        self.assertEqual(source(repo, TARGET, 1.1, 2), key)
        self.assertEqual(source(repo, TARGET, 1.1, 2.0), key)
        for command, seconds, cpus in ((TARGET + " ", 1.1, 2), (TARGET, 1.2, 2), (TARGET, 1.1, 3)):
            other = source(repo, command, seconds, cpus)
            self.assertRegex(other, "^[0-9a-f]{64}$")
            self.assertNotEqual(other, key)
        self.assertNotEqual(source(repo, TARGET, 2**53, 2), source(repo, TARGET, 2**53 + 1, 2))

    def during(self, repo, change=lambda: None, restore=lambda: None, name="_checkout_env", plain=False):
        read = getattr(gitcall, name)

        def changed(*args, **kwargs):
            env = kwargs.get("env") or {}
            if plain and (env.get("GIT_COMMON_DIR") or env.get("GIT_DIR") != str(repo / ".git")):
                return read(*args, **kwargs)
            change()
            try:
                return read(*args, **kwargs)
            finally:
                restore()

        with patch.object(gitcall, name, side_effect=changed):
            return source(repo, TARGET, 4, 2)

    def test_linked_worktrees_share_a_source_only_with_their_own_store(self):
        repo, other, linked = self.project("acme"), self.project("other"), self.root / "linked"
        key = source(repo, TARGET, 4, 2)
        self.assertIsNotNone(key)
        advance = lambda: git(repo, "commit", "--allow-empty", "-qm", "next", env=gitcall.STAMP)
        self.assertEqual(self.during(repo, advance, name="_git_stdout"), key)
        add = lambda: git(repo, "worktree", "add", "-q", "--detach", str(linked))
        self.assertEqual(self.during(repo, add), key)
        self.assertEqual(self.during(linked, lambda: git(repo, "config", "ak.unrelated", "new")), key)
        self.assertEqual(source(linked, TARGET, 4, 2), key)
        directory = str(other / ".git")
        with patch.dict(os.environ, GIT_DIR=directory, GIT_COMMON_DIR=directory,
                        GIT_WORK_TREE=str(other)):
            self.assertEqual(source(linked, TARGET, 4, 2), key)
            self.assertIsNone(source(self.root, TARGET, 4, 2))

        link, target = gitcall.git_dir(linked) / "commondir", self.root / "location"
        link.unlink()
        link.symlink_to(target)
        point = lambda checkout: target.write_bytes(os.fsencode(checkout / ".git") + b"\n")
        point(other)
        self.assertIsNone(source(linked, TARGET, 4, 2))
        self.assertIn(self.during(linked, lambda: point(repo), lambda: point(other)), (key, None))

    def test_stores_sharing_a_cost_path_keep_distinct_sources_even_after_a_move(self):
        alpha, beta = (self.project(name, self.root / f"{name}.git") for name in ("alpha", "beta"))
        self.assertEqual(gate.suite_cost(TARGET, alpha, None)[0], gate.suite_cost(TARGET, beta, None)[0])
        key = source(beta, TARGET, 4, 2)
        self.assertIsNotNone(key)
        self.assertNotEqual(source(alpha, TARGET, 4, 2), key)
        git(beta, "init", "-q", "--separate-git-dir", str(self.root / "gamma.git"))
        git(alpha, "init", "-q", "--separate-git-dir", str(self.root / "beta.git"))
        for repo in (alpha, beta):
            moved = source(repo, TARGET, 4, 2)
            self.assertIsNotNone(moved)
            self.assertNotEqual(moved, key)

    def test_only_the_store_verified_for_this_checkout_can_supply_its_identity(self):
        active, spare, pending = (self.root / name for name in ("active", "spare", "pending"))
        active.mkdir()
        spare.mkdir()
        store, neighbor = active / "repo.git", spare / "repo.git"
        repo, other = self.project("acme", store), self.project("other", neighbor)
        git(other, "config", "core.worktree", str(other))
        key = source(repo, TARGET, 4, 2)
        self.assertIsNotNone(key)
        pointer = repo / ".git"
        original, foreign = pointer.read_bytes(), (other / ".git").read_bytes()
        for name, initial, temporary in (("common_dir", original, foreign),
                                         ("_checkout_env", foreign, original)):
            pointer.write_bytes(initial)
            observed = self.during(repo, lambda: pointer.write_bytes(temporary),
                                   lambda: pointer.write_bytes(initial), name)
            self.assertIn(observed, (key, None))

        def swap(left=active, right=spare):
            left.rename(pending)
            right.rename(left)
            pending.rename(right)

        pointer.write_bytes(original)
        swap()
        for name, plain in (("_checkout_env", False), ("_git_stdout", False), ("_git_stdout", True)):
            self.assertIn(self.during(repo, swap, swap, name, plain), (key, None))
        swap()
        observed = self.during(repo, restore=lambda: swap(store, neighbor), name="common_dir")
        self.assertIn(observed, (key, None))
        swap(store, neighbor)
        git(other, "config", "--unset", "core.worktree")
        git(other, "tag", "-a", "candidate", "-m", "annotated", env=gitcall.STAMP)
        git(other, "symbolic-ref", "HEAD", "refs/tags/candidate")
        self.assertIn(self.during(repo, restore=swap, name="common_dir"), (key, None))

    def test_invalid_inputs_and_unavailable_checkout(self):
        class Other(gate.Unsharded):
            pass

        repo = self.project("acme")
        for bad in (True, False, None, "2", 0, -1, math.inf, -math.inf, math.nan):
            with self.subTest(bad=bad):
                self.assertIsNone(source(repo, TARGET, bad, 2))
                self.assertIsNone(source(repo, TARGET, 4, bad))
        for command in ("", None, 1, gate.Unsharded(SUITE), Other(TARGET)):
            self.assertIsNone(source(repo, command, 4, 2))
        self.assertIsNone(source("", TARGET, 4, 2))    # git -C "" would use the caller's checkout
        with patch.object(gitcall, "common_dir", side_effect=gitcall.Stopped), self.assertRaises(gitcall.Stopped):
            source(repo, TARGET, 4, 2)
        git(repo, "symbolic-ref", "HEAD", "refs/heads/unborn")
        self.assertIsNone(source(repo, TARGET, 4, 2))

    def test_default_read_propagates_a_git_stop_and_keeps_no_ref_and_publication(self):
        repo = self.project("acme")
        env = gitcall.project_env(repo)
        self.assertIsNone(verification._request(repo, env, None))
        with patch.object(gitcall, "tool_run", return_value=(128, "", "fatal: not a git repository")):
            self.assertIsNone(verification._request(repo, env, None))
        for stopped in ((None, "", "timeout"), (128, "", "fatal: terminal prompts disabled")):
            with self.subTest(stopped=stopped), patch.object(gitcall, "tool_run", return_value=stopped):
                with self.assertRaises(gitcall.Stopped):
                    verification._request(repo, env, None)
                verification.publish({repo: env})
        self.assertEqual(json.loads((config.STATE / "verification.json").read_bytes()), {})


class Admission(Sandbox):
    def project(self, name, store=None):
        git(self.root, "init", "-q", *(("--separate-git-dir", str(store)) if store else ()),
            str(repo := self.root / name))
        return repo, self.pin(repo, SUITE)

    def pin(self, repo, suite, branch="main"):
        (repo / "AGENTS.md").write_text(rules(suite))
        [git(repo, *a, env=gitcall.STAMP) for a in (("add", "AGENTS.md"), ("commit", "-qm", "rules"),
         ("update-ref", f"refs/remotes/origin/{branch}", "HEAD"),
         ("symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{branch}"))]
        return git(repo, "rev-parse", "HEAD")

    def green(self, repo, seconds, cpus, command=SUITE):
        path = gate.suite_cost(command, repo, None)[0]
        gate.write_suite_cost(path, {"green_seconds": seconds, "green_cpus": cpus,
                                     "green_source": source(repo, command, seconds, cpus)})
        return path

    def fits(self, repo, wall, cpu, target="origin/main", tip=None):
        return measured(repo, target, tip or self.tip, wall, cpu)

    def none_while(self, mod, name, change, args, restore=lambda: None):
        read = getattr(mod, name)
        def moved(*a, **kw):
            change()
            try: return read(*a, **kw)
            finally: restore()
        with patch.object(mod, name, side_effect=moved): self.assertIsNone(self.fits(*args))

    def test_budgets_prices_and_default_tip_rules(self):
        (r, self.tip), fit, R = self.project("acme"), self.fits, "refs/remotes/origin/"
        self.assertIsNone(fit(r, 6, 12))
        path = self.green(r, 6, 2)
        cases = ((6, 12), (Fraction(6), 12.0), (Decimal(6), Decimal(12)), (5.9, 12), (6, 11.9), (True, 12),
                 (6, -1), ("6", 12), (math.inf, 12), (6, math.nan), (Decimal("Infinity"), 12))
        self.assertEqual([fit(r, w, c) for w, c in cases], [SUITE] * 3 + [None] * 8)
        cost = gate.read_suite_cost(path)
        raws = (json.dumps({**cost, "cpus": 10**400, "mem_mb": 10**400}),
                '{"quiet":' + "[" * 10**5 + "]" * 10**5 + "}", *(json.dumps({**cost, **s}) for s in (
                    {"green_seconds": 1}, {"green_cpus": 1}, {"green_source": None},
                    {"green_seconds": True}, {"green_seconds": 10**400})))
        self.assertEqual([(path.write_text(x), fit(r, 6, 12))[1] for x in raws], [SUITE] + [None] * 6)
        self.green(r, 7, 7.7 / 7)
        odd, _ = self.project(os.fsdecode(b"acme-\xff"))
        self.assertEqual([fit(r, 7, c) for c in (7.7, Fraction(77, 10), 7.69)]
                         + [fit(odd, 6, 12), (self.green(odd, 6, 2), fit(odd, 6, 12))[1],
                            fit(os.fsencode(r), 6, 12)], [SUITE, SUITE, None, None, SUITE, None])
        self.green(r, 4, 2)
        [git(r, *a) for a in (("update-ref", f"{R}next", "HEAD"), ("symbolic-ref", f"{R}HEAD", f"{R}next"))]
        self.assertEqual((fit(r, 4, 8), fit(r, 4, 8, "origin/next")), (None, SUITE))
        self.none_while(gate, "read_suite_cost", lambda: git(r, "symbolic-ref", f"{R}HEAD", f"{R}main"),
                        (r, 4, 8, "origin/next"))
        changed = self.pin(r, OTHER, "next")
        self.assertIsNone(fit(r, 4, 8, "origin/next", changed))
        self.green(r, 4, 2, OTHER)
        (r / "AGENTS.md").write_text(rules(SPLIT))
        self.assertEqual((fit(r, 4, 8, "origin/next", changed), fit(r, 4, 8, "origin/next")), (OTHER, None))
        self.green(r, 4, 2, SPLIT)
        split = self.pin(r, SPLIT, "next")
        git(r, "symbolic-ref", "HEAD", "refs/heads/unborn")
        self.assertEqual((fit(r, 4, 8, "origin/next", split), fit(r, 6, 12)), (None, None))

    def test_worktrees_refs_symlinks_stores_and_stops(self):
        (r, self.tip), fit, R = self.project("acme"), self.fits, "refs/remotes/origin/"
        sym = lambda x, a, b: git(x, "symbolic-ref", a, b)
        put = lambda p, b: (p.unlink(missing_ok=True), p.write_bytes(b))
        link = lambda p, d: (p.unlink(missing_ok=True), os.symlink(d, p))
        race = lambda fn, args=(r, 4, 8), back=lambda: None: self.none_while(verification, "_request", fn, args, back)
        linked, (other, _) = self.root / "linked", self.project("other")
        git(r, "worktree", "add", "-q", "--detach", str(linked))
        self.green(linked, 4, 2)
        self.assertEqual((fit(r, 4, 8), fit(linked, 4, 8)), (SUITE, SUITE))
        [git(x, "commit", "--allow-empty", "-qm", "next", env=gitcall.STAMP) for x in (r, other)]
        later, l_own = git(r, "rev-parse", "HEAD"), gitcall.git_dir(linked)
        ptr, init_ptr = l_own / "commondir", (l_own / "commondir").read_bytes()
        [git(other, *a) for a in (("update-ref", f"{R}main", later), ("symbolic-ref", f"{R}HEAD", f"{R}main"))]
        race(lambda: ptr.write_bytes(os.fsencode(other / ".git") + b"\n"),
             (linked, 4, 8, "origin/main", later), lambda: ptr.write_bytes(init_ptr))
        git(r, "update-ref", f"{R}next", later)
        own, orig_head, D = r / ".git", (r / ".git/HEAD").read_bytes(), "DEFAULT_HEAD"
        saved = [(p, p.stat().st_mode, p.chmod(m)) for od, k in ((own, 1), (l_own, 0))
                 for p, m in ((od, 0o300), (od / "index", 0), *((od / "COMMIT_EDITMSG", 0),) * k)]
        try:
            for name in ("refs/worktree/default", D):
                [sym(c, name, f"{R}{br}") for c, br in ((r, "main"), (linked, "next"))]
                sym(r, f"{R}HEAD", name)
                self.assertEqual((fit(r, 4, 8), fit(linked, 4, 8, "origin/next", later)), (SUITE, SUITE))
        finally: [p.chmod(m) for p, m, _ in saved]
        mref, nref = f"ref: {R}main".encode(), f"ref: {R}next\n".encode()
        longs = ((D, 4070, None), (D, 5000, SUITE), ("HEAD", 5000, SUITE), ("HEAD", 70000, None))
        self.assertEqual([(sym(r, f"{R}HEAD", n), put(own / n, mref + b" " * p + (b"bad\n" if p == 4070 else b"\n")),
                           fit(r, 4, 8))[2] for n, p, _ in longs], [w for _, _, w in longs])
        for n, fn in (("HEAD", lambda: (own / "HEAD").write_bytes(nref)),
                      (D, lambda: sym(r, D, f"{R}next"))):
            sym(r, f"{R}HEAD", n)
            put(own / n, mref + b"\n")
            race(fn)
            if n == "HEAD": put(own / "HEAD", orig_head)
        put(own / "OTHER_HEAD", mref + b"\n")
        self.assertEqual([(link(own / D, d), fit(r, 4, 8))[1] for d in ("OTHER_HEAD", f"{R}main")]
                         + [(bad(own / D), fit(r, 4, 8))[1] for bad in (
                             lambda p: (put(p, mref + b"\n"), p.chmod(0)), lambda p: (p.unlink(), os.mkfifo(p)))],
                         [SUITE, SUITE, None, None])
        sw, sa, sb = self.root / "sw", self.root / "sa", self.root / "sb"
        switch = lambda d, a, b, x: (link(sw, a), link(d, sw), race(lambda: link(sw, b), x, lambda: link(sw, a)))
        [put(p, b) for p, b in ((sa, nref), (sb, mref + b"\n"),
                                (own / os.fsdecode(b"DEFAULT_\xff"), mref + b"\n"))]
        switch(own / D, sa, sb, (r, 4, 8))
        (own / f"{R}HEAD").write_bytes(b"ref: DEFAULT_\xff\n")
        self.assertEqual(fit(r, 4, 8), SUITE)
        r_refs, f_refs = self.root / "r_refs", self.root / "f_refs"
        sym(r, f"{R}HEAD", "refs/worktree/default")
        (l_own / "refs").rename(r_refs)
        (f_refs / "worktree").mkdir(parents=True)
        put(f_refs / "worktree/default", mref + b"\n")
        switch(l_own / "refs", r_refs, f_refs, (linked, 4, 8))
        (own / "HEAD").unlink()
        self.assertEqual(fit(linked, 4, 8, "origin/next", later), SUITE)
        (alpha, _), (beta, _) = (self.project(n, self.root / f"{n}.git") for n in ("alpha", "beta"))
        self.assertEqual((self.green(beta, 4, 2), SUITE, None),
                         (gate.suite_cost(SUITE, alpha, None)[0], fit(beta, 4, 8), fit(alpha, 4, 8)))
        self.green(alpha, 4, 2)
        own_d, aside, own_ptr = self.root / "alpha.git", self.root / "aside.git", (alpha / ".git").read_bytes()
        race(lambda: (own_d.rename(aside), aside.rename(own_d)), (alpha, 4, 8))
        race(lambda: (alpha / ".git").write_bytes((beta / ".git").read_bytes()),
             (alpha, 4, 8), lambda: (alpha / ".git").write_bytes(own_ptr))
        orig, req, seen = gitcall.tool_run, verification._request, []
        with patch.object(verification, "_request", side_effect=lambda *a, **kw: (
                seen.append(gitcall.tool_run is orig), req(*a, **kw))[1]):
            self.assertEqual((fit(alpha, 4, 8), seen, gitcall.tool_run is orig), (SUITE, [True], True))
        with patch.object(verification_history, "subject", side_effect=gitcall.Stopped):
            self.assertRaises(gitcall.Stopped, fit, alpha, 4, 8)
        for sub in ("for-each-ref", "symbolic-ref"):
            seen.clear()
            with patch.object(gitcall, "tool_run", side_effect=lambda c, _s=sub, **kw:
                              (seen.append(c), (None, "", "timeout"))[1] if _s in c else orig(c, **kw)):
                self.assertRaises(gitcall.Stopped, fit, alpha, 4, 8)
            self.assertEqual(len(seen), 1)

    def test_turn_rechecks_under_the_hold_and_always_releases(self):
        (r, tip), log = self.project("acme"), config.TMP / "check"
        path, row = self.green(r, 4, 2), {"target": "origin/main", "tip": tip}
        cost, held, events, hook = gate.read_suite_cost(path), {"AK_HEAVY_TURN": "1"}, [], [None]

        @contextmanager
        def fake_turn(repo, log_path, command=None):
            self.assertEqual((repo, log_path, command), (r, log, SUITE))
            events.append("open")
            try:
                if hook[0]: hook[0]()
                yield held
            finally: events.append("closed")

        attempt = lambda item=row, wall=4, cpu=8: turn(r, item, log, wall, cpu)
        with patch.object(gate, "spare_turn", side_effect=fake_turn):
            for args in ((None,), ({},), ({"target": "origin/main"},), ({"tip": tip},),
                         ({"target": None, "tip": tip},), ({"target": "", "tip": tip},),
                         (row, 3, 8), (row, 4, 7)):
                with attempt(*args) as slot: self.assertIsNone(slot)
            self.assertEqual(events, [])
            mutated = dict(row)
            hook[0] = mutated.clear
            with attempt(mutated) as slot:
                self.assertEqual(slot, (held, None, None))
                self.assertEqual(events, ["open"])
            self.assertEqual(events, ["open", "closed"])
            hook[0] = None
            with self.assertRaisesRegex(RuntimeError, "caller"), attempt() as slot:
                self.assertEqual(slot, (held, None, None))
                raise RuntimeError("caller")
            self.assertEqual(events, ["open", "closed"] * 2)
            for withdraw, restore in (
                (lambda: path.write_text(json.dumps({**cost, "green_seconds": 5})),
                 lambda: path.write_text(json.dumps(cost))),
                (lambda: self.pin(r, OTHER),
                 lambda: git(r, "update-ref", "refs/remotes/origin/main", tip)),
            ):
                hook[0] = withdraw
                with attempt() as slot:
                    self.assertIsNone(slot)
                    self.assertEqual(events[-1], "closed")
                restore()
            hook[0] = None
            priced = (SUITE, None, None)
            with patch.object(verification_admission, "_priced", side_effect=[priced, (OTHER, None, None)]):
                with attempt() as slot:
                    self.assertIsNone(slot)
                    self.assertEqual(events[-1], "closed")
            with patch.object(verification_admission, "_priced", side_effect=[priced, gitcall.Stopped]):
                with self.assertRaises(gitcall.Stopped), attempt(): self.fail("stopped recheck")
                self.assertEqual(events[-1], "closed")
        with patch.object(gate, "spare_turn", return_value=nullcontext()) as spare, \
                patch.object(verification_admission, "_priced", return_value=priced) as check:
            with attempt() as slot: self.assertIsNone(slot)
            self.assertEqual((spare.call_count, check.call_count), (1, 1))
        for exc in (gitcall.Stopped, record.StopRequested):
            with patch.object(verification_admission, "_priced", side_effect=exc), \
                    patch.object(gate, "spare_turn") as spare, \
                    self.assertRaises(exc), attempt(): self.fail("stopped precheck")
            spare.assert_not_called()
            with patch.object(gate, "spare_turn", side_effect=exc), \
                    self.assertRaises(exc), attempt(): self.fail("stop entered")

    def poll(self, repo):
        verification_service.poll([repo])
        entry = verification._ledger(config.STATE / "verification-ledger.json")["attempts"].get(str(repo))
        return entry and entry["report"]

    def test_compare_charges_three_long_unsharded_runs_before_taking_a_turn(self):
        r, tip = self.project("acme")
        row = dict(target="origin/main", tip=tip)
        attempt = lambda wall=1000, cpu=1000: compare(r, row, wall, cpu)
        whole = gate.Unsharded(SPLIT)
        with (patch.object(host, "cpu_count", return_value=2) as cores,
              patch.object(gate, "spare_turn", return_value=nullcontext({})) as spare,
              patch.object(verification_worker, "compare_partition") as worker_check):
            self.green(r, 70, 0.5)
            self.assertIsNone(attempt())
            row["tip"] = self.pin(r, SPLIT)
            self.assertIsNone(attempt())
            path = self.green(r, 70, 0.5, SPLIT)
            self.assertIsNone(attempt())
            gate.write_suite_cost(path, {"cpus": 2})
            for seconds, cpus in ((1, 0.5), (60, 2), (100.01, 0.5), (70, 1.5)):
                self.green(r, seconds, cpus, whole)
                self.assertIsNone(attempt())
            self.green(r, 70.1, 0.5, whole)
            gate.write_suite_cost(path, {"green_cpus": None})
            self.assertIsNone(attempt())
            gate.write_suite_cost(path, {"green_cpus": 0.5})
            for wall, cpu in ((0, 300), (300, True), (math.inf, 300), (300, math.nan),
                              (Decimal("210.29999999999999999"), 300), (300, Decimal("105.14999999999999999"))):
                self.assertIsNone(attempt(wall, cpu))
            cores.return_value = 1
            self.assertIsNone(attempt())
            spare.assert_not_called()
            cores.return_value = 2
            with patch.object(verification_admission, "time") as clock:
                clock.monotonic.side_effect = [10, 15, 10, 310]
                self.assertIs(attempt(210.3, Fraction(2103, 20)), worker_check.return_value)
                self.assertIsNone(attempt())
            worker_check.assert_called_once_with(r, row["tip"], row["target"], {}, 2, "", 205.3, observe=None)

    def test_compare_rechecks_under_one_spare_turn_and_passes_current_times(self):
        r, _ = self.project("acme")
        git(r, "remote", "add", "origin", "git@example.com:acme/widget.git")
        suite = ('test "$(cat "$AK_TIMES")" = "{}" || exit 127; case "${AK_SHARD-unset}" in '
                 'unset) printf "a\\nb\\n";; 1/2) echo a;; 2/2) echo b;; *) exit 127;; esac > "$AK_RAN"')
        row = dict(target="origin/main", tip=self.pin(r, suite))
        times = suite_times._path(gitcall.repository_ids(r)[1])
        price = {gate.Unsharded(suite): (70, 35)}
        path = gate.checked_green(r, price)[suite]
        original = path.read_bytes()
        env = {**gate.suite_env(), "AK_HEAVY_TURN": "1"}
        attempt = lambda: compare(r, row, 300, 300)

        @contextmanager
        def spare(repo, log, command):
            self.assertEqual((repo, log, command), (r, None, suite))
            times.write_text("{}")
            yield enter()

        enter = lambda: env
        with (patch.object(host, "cpu_count", return_value=4),
              patch.object(gate, "spare_turn", side_effect=spare) as take):
            answer = attempt()
            take.assert_called_once()
            self.assertEqual((answer["kind"], answer["outcome"], answer["reported"]), ("split", "pass", 2))
            self.assertEqual(path.read_bytes(), original)
            with patch.object(verification_worker, "compare_partition") as worker_check:
                enter = lambda: None
                self.assertIsNone(attempt())
                enter = lambda: gate.checked_green(r, price) and env
                self.assertIsNone(attempt())
                enter = lambda: env
                with patch.object(suite_times, "handed", side_effect=gitcall.Stopped) as read:
                    self.assertRaises(gitcall.Stopped, attempt)
                    read.assert_called_once_with(r, limit=verification_delta.LIMIT, ref=row["tip"])
                enter = lambda: self.pin(r, OTHER) and env
                self.assertIsNone(attempt())
                worker_check.assert_not_called()

    def test_a_new_green_whole_is_compared_with_its_split_on_the_rest_of_the_poll(self):
        r, _ = self.project("acme")
        git(r, "remote", "add", "origin", "git@example.com:acme/widget.git")
        opened, ledger = [], config.STATE / "verification-ledger.json"
        worker_check, whole = verification_worker.compare_partition, verification_worker.check
        during, limits, used, now = [lambda: None], [], [1, 50], [0]
        after, stuck = [lambda: None], []

        @contextmanager
        def spare(repo, log, command=None):
            with config.seat_file_lock(ledger.with_suffix(".lock"), wait=False) as free:
                self.assertEqual(free, len(opened) % 2 == 1)    # the whole's turn holds it, the split's does not
            opened.append(command)
            try:
                yield {**gate.suite_env(), "AK_HEAVY_TURN": "1"}
            finally:
                if stuck:
                    raise stuck.pop()

        def comparing(*args, observe):
            limits.append(args[-1])
            def seen(attempt):
                observe(attempt)
                if attempt["share"] == "1/2":
                    during[0]()
            return worker_check(*args, observe=seen)

        def stop():
            stuck.append(OSError("cannot unlock"))
            raise record.StopRequested

        def visited(ending, price=(70, 35)):
            suite = (f'case "${{AK_SHARD-unset}}" in unset) printf "one\\ntwo\\n";; 1/2) echo one;; '
                     f'2/2) {ending};; *) exit 20;; esac > "${{AK_RAN:-/dev/null}}"')
            self.tip = self.pin(r, suite)
            self.path = gate.checked_green(r, {gate.Unsharded(suite): price})[suite]
            verification.publish({r: {}})
            self.before = gate.read_suite_cost(self.path)
            opened.clear(), limits.clear()
            return self.poll(r)

        def split():
            cost = gate.read_suite_cost(self.path)
            kept = cost.pop("partition", None)
            self.assertEqual(cost, self.before)
            return kept

        def checked(*args, **kw):
            reply = whole(*args, **kw)
            now[0] += used[1]
            after[0]()
            return {**reply, "box_cpu_seconds": used[0]}

        def full(path, updates):
            if "partition" in updates:
                raise OSError("full")
            save_cost(path, updates)

        ran = lambda share, reported, outcome="pass", failures=0: dict(
            share=share, outcome=outcome, reported=reported, failures=failures)
        replace = lambda: self.path.with_suffix(".new").write_bytes(self.path.read_bytes()) and \
            self.path.with_suffix(".new").replace(self.path)
        save_cost, clock = gate.write_suite_cost, Mock(monotonic=lambda: now[0])
        both = [ran(None, 2), ran("1/2", 1)]
        red = 'echo two; echo two > "$AK_FAILED"; exit 1'
        with (patch.dict(os.environ), patch.object(machines, "work", return_value=["tests"]),
              patch.object(host, "cpu_count", return_value=3), patch.object(gate, "spare_turn", side_effect=spare),
              patch.object(verification_worker, "check", side_effect=checked),
              patch.object(verification_service, "time", clock), patch.object(verification_admission, "time", clock),
              patch.object(verification_worker, "compare_partition", side_effect=comparing)):
            os.environ.pop("AK_MAX_RUNS", None)
            for ending, outcome, last in (
                    ("echo two", "pass", ran("2/2", 1)), (red, "fail", ran("2/2", 1, "fail", 1)),
                    ("echo one", "unknown", ran("2/2", 1)), ("echo two; exit 127", "unknown", ran("2/2", 1, "unknown"))):
                with self.subTest(ending):
                    report = visited(ending)
                    self.assertEqual(report["outcome"], "pass")
                    self.assertEqual(split(), dict(
                        commit=self.tip, green_source=self.before["green_source"], pieces=2, outcome=outcome,
                        attempts=[*both, last], **({"reported": 2} if outcome == "pass" else {})))
                    self.assertEqual((limits, len(opened)), ([250], 2))
            self.assertEqual((self.poll(r), len(opened)), (report, 2))    # reconciled, never again

            during[0] = replace
            self.assertEqual(visited("echo two; : replaced")["outcome"], "pass")
            self.assertEqual((split(), len(opened)), (None, 2))
            during[0] = stop
            self.assertRaises(record.StopRequested, visited, "echo two; : stopped")
            self.assertEqual((split()["outcome"], split()["attempts"]), ("unknown", both))
            self.assertTrue(verification._ledger(ledger)["attempts"][str(r)]["completed"])
            with patch.object(gate, "write_suite_cost", side_effect=full):
                self.assertRaises(record.StopRequested, visited, "echo two; : full")

            during[0] = lambda: (self.path.write_text('{"quiet":' + "[" * 10**5 + "]" * 10**5 + "}"), stop())
            self.assertRaises(record.StopRequested, visited, "echo two; : nested")
            broken = patch.object(gate, "read_suite_cost", side_effect=RecursionError)
            during[0] = lambda: (broken.start(), stop())
            self.assertRaises(record.StopRequested, visited, "echo two; : broken")
            broken.stop()

            unread = patch.object(gate, "read_suite_cost", return_value={})
            during[0] = unread.start
            visited("echo two; : unread")
            unread.stop()
            self.assertEqual((split(), len(opened)), (None, 2))

            during[0] = lambda: self.fail("compared")
            unseen = patch.object(verification_admission, "_snap", side_effect=OSError("unseen"))
            after[0] = unseen.start
            visited("echo two; : unseen")
            unseen.stop()
            after[0] = lambda: None
            self.assertEqual((split(), len(opened)), (None, 1))
            # Only the price that admitted the whole admits its comparison.
            with patch.object(verification_admission, "compare", side_effect=lambda *a, **kw: (
                    replace(), compare(*a, **kw))[1]):
                visited("echo two; : repriced")
            self.assertEqual((split(), len(opened)), (None, 1))
            # Three wholes of 70 seconds and 35 CPU seconds leave the first 90 and 195 of 300.
            for cpu, wall, price in ((None, 50, 70), (196, 50, 70), (1, 91, 70), (1, 50, 60)):
                used[:] = cpu, wall
                self.assertEqual(visited(f"echo two; : {cpu} {wall} {price}", (price, 35))["outcome"], "pass")
                self.assertEqual((split(), len(opened)), (None, 1))
            save, saves = verification._save, []
            with patch.object(verification, "_save", side_effect=lambda *a: (
                    saves.append(a), len(saves) < 3 and save(*a))[1]):
                visited("echo two; : unsaved")
            self.assertEqual((len(saves), split(), len(opened)), (3, None, 1))

    def test_a_split_round_can_replace_the_turn_price_without_replacing_the_green(self):
        r, _ = self.project("acme")
        self.tip = self.pin(r, SPLIT)
        git(r, "remote", "add", "origin", "git@example.com:acme/widget.git")
        path = gate.suite_cost(SPLIT, r, None)[0]

        def ran(pieces, cpus, memory):
            measure = gate._SuiteMeasure(None)
            measure.cpu = [(4 * cpus, 4)] * pieces
            measure.baseline, measure.peak = 0, pieces * memory
            measure.save(path, pieces, pieces, True)

        ran(1, 4, 900)
        whole = {gate.Unsharded(SPLIT): (4, 16)}
        gate.checked_green(r, whole)
        self.assertEqual(self.fits(r, 4, 16), SPLIT)
        acquire = gate._spare_hold

        def cheap_turn(*args, **kw):
            ran(2, 0.7, 410)
            try:
                return acquire(*args, **kw)
            finally:
                ran(1, 4, 900)

        with (patch.dict(os.environ), patch.object(machines, "work", return_value=["tests"]),
              patch.object(gate, "spare_capacity", return_value=lambda others: not others) as room):
            for key in ("AK_MAX_RUNS", "AK_HEAVY_TURN", worker.RUN_MARKER):
                os.environ.pop(key, None)
            row = dict(target="origin/main", tip=self.tip)
            with turn(r, row, None, 4, 16) as slot:
                self.assertIsNotNone(slot)
            room.assert_called_with((4, 900))
            with patch.object(gate, "_spare_hold", cheap_turn), turn(r, row, None, 4, 16) as slot:
                self.assertIsNone(slot)
            room.assert_called_with((0.7, 410))
            gate.checked_green(r, {gate.Unsharded(SPLIT): (70, 35)})
            room.reset_mock()
            with (patch.object(host, "cpu_count", return_value=2), patch.object(gate, "_spare_hold", cheap_turn),
                  patch.object(verification_worker, "compare_partition") as worker_check):
                self.assertIsNone(compare(r, row, 210, 105))
                room.assert_called_once_with((0.7, 410))
                worker_check.assert_not_called()
            gate.checked_green(r, whole)
        for cpus, memory in ((4, 410), (0.7, 900)):
            ran(2, cpus, memory)
            self.assertIsNone(self.fits(r, 4, 16))
        gate.checked_green(r, whole)    # even at recording time the turn must cover green_cpus
        self.assertIsNone(self.fits(r, 4, 16))

    def test_an_unsharded_price_pays_only_for_the_pinned_command_without_a_share(self):
        r, _ = self.project("acme")
        git(r, "remote", "add", "origin", "git@example.com:acme/widget.git")
        suite = 'test -z "${AK_SHARD+x}${AK_ONLY+x}${AK_TIMES+x}" || exit 127; test "$(cat price)" = 100'

        def publish(price):
            (r / "price").write_text(price)
            git(r, "add", "price")
            self.tip = self.pin(r, suite)
            verification.publish({r: {}})

        publish("100")
        whole = {gate.Unsharded(suite): (4, 2)}
        path = gate.checked_green(r, whole)[suite]
        self.assertEqual((self.fits(r, 4, 2), self.fits(r, 3.9, 2), self.fits(r, 4, 1.99)),
                         (suite, None, None))
        cost = gate.read_suite_cost(path)
        self.assertNotEqual(cost["green_source"], source(r, suite, 4, 0.5))
        for change in (dict(green_source=None), dict(green_seconds=1), dict(green_cpus=0.1)):
            gate.write_suite_cost(path, {**cost, **change})
            self.assertIsNone(self.fits(r, 4, 2))
        gate.checked_green(r, whole)

        @contextmanager
        def spare(repo, log, command=None):
            self.assertEqual((repo, command), (r, suite))
            if replace:
                gate.checked_green(r, {suite: (4, 2)})
            yield {**gate.suite_env(), "AK_SHARD": "1/1", "AK_ONLY": "wrong", "AK_TIMES": "wrong"}

        with (patch.dict(os.environ), patch.object(machines, "work", return_value=["tests"]),
              patch.object(gate, "spare_turn", side_effect=spare)):
            os.environ.pop("AK_MAX_RUNS", None)
            replace = True
            self.assertIsNone(self.poll(r))
            self.assertIsNone(self.fits(r, 4, 2))
            replace = False
            gate.checked_green(r, whole)
            passed = self.poll(r)
            self.assertEqual((passed["commit"], passed["outcome"]), (self.tip, "pass"))
            publish("99")
            (r / "price").write_text("100")
            failed = self.poll(r)
            self.assertEqual((failed["commit"], failed["outcome"]), (self.tip, "fail"))

    def test_a_split_prices_one_whole_check_that_must_report_its_files(self):
        suite = 'test "$AK_SHARD$AK_ONLY" = 1/1 && printf "a\\nb\\n" > "$AK_RAN"'
        r, _ = self.project("acme")
        self.tip = self.pin(r, suite)
        tree, project = git(r, "rev-parse", "HEAD^{tree}"), gitcall.repository_ids(r)[1]
        line = deliver.merge_lock_path("https://example.com/acme/widget", "origin/main").name
        # In floats 3 * 1.6 is over 4.8, and 0.7 * 1.6 under 1.12.
        cost = dict(split=(project, "0" * 24, 3), head="4" * 40, place=history.machine_name(),
                    commands=hashlib.sha256(json.dumps([suite]).encode()).hexdigest(), box_cpu_seconds=2.1,
                    max_box_cpu_seconds=1.12, max_seconds=1.6, peak_mb=410, decision=1)
        offers, turns, moves = {(line, tree): cost}, [], []

        def keep(*files, shared={}, tree=tree):
            suite_maintenance._keep(project, tree, hashlib.sha256(suite.encode()).hexdigest(),
                                    (dict.fromkeys(files, 1.0), shared, 1.0, 3))

        @contextmanager
        def spare(repo, _log, command=None):
            turns.append((repo, command))
            if moves: keep(*moves.pop())
            yield gate.suite_env()

        fit = lambda wall=4.8, cpu=2.1: self.fits(r, wall, cpu)
        with (patch.dict(os.environ), patch.object(machines, "work", return_value=["tests"]),
              patch.object(gate, "spare_turn", side_effect=spare),
              patch.object(verification_result, "same_tree_cost", side_effect=lambda *key: offers.get(key))):
            os.environ.pop("AK_MAX_RUNS", None)
            keep("a", "b")
            self.assertIsNone(fit())    # no origin names no line
            git(r, "remote", "add", "origin", "git@example.com:acme/widget.git")
            with patch.object(host, "cpu_count", return_value=2):
                self.assertIsNone(compare(r, dict(target="origin/main", tip=self.tip), 300, 300))
                self.assertEqual(turns, [])    # split history alone can pay for a check, never a comparison
            gate.checked_green(r, {suite: (1, 1)})    # even a cheaper green split still needs its files
            self.assertEqual((fit(), fit(4.79), fit(cpu=2.09)), (suite, None, None))
            for change in (dict(split=("9" * 12, "0" * 24, 3)), dict(split=(project, "0" * 24, 2)), dict(place="other"),
                           dict(commands="8" * 64), dict(peak_mb=410.5), dict(max_box_cpu_seconds=1.13)):
                with self.subTest(change), patch.dict(cost, change): self.assertIsNone(fit())
            limit = verification_patterns.MAX_OUTPUT
            for files, want in ((range(limit), suite), (range(limit + 1), None), ((), None), (("a::x",), None)):
                keep(*map(str, files))
                self.assertEqual(fit(), want)
            for other in (dict(shared={"c": (2, 1.0)}), dict(tree="1" * 40)):
                keep("a", **other)
                self.assertIsNone(fit())

            verification.publish({r: {}})
            keep("a", "b")
            moves.append(("a", "c"))
            self.assertIsNone(self.poll(r))    # its files changed while it took the turn
            unread = self.poll(r)    # it never reports c
            self.assertEqual((unread["outcome"], unread["coverage"]["unanswered"]), ("unknown", [[self.tip, tree]]))
            (config.STATE / "verification-ledger.json").unlink()
            keep("a", "b")
            passed = self.poll(r)
            self.assertEqual((passed["outcome"], passed["commit"], passed["coverage"]["unanswered"]),
                             ("pass", self.tip, []))
            self.assertEqual((self.poll(r), turns), (passed, [(r, suite)] * 3))


class CostRecord(LandingHistoryFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        run.git(self.repo, "config", "ak.repository", "123456789abc")
        run.git(self.repo, "config", "ak.suiteRepository", PROJECT)
        self.advance(**{"AGENTS.md": rules(TARGET)})
        self.base = run.git(self.repo, "rev-parse", "main")

    def assert_report(self, command, files):
        (raw,), = self.rows("SELECT maintenance FROM landing_decisions")
        self.assertEqual(json.loads(raw), {
            "repository_id": PROJECT, "suite": hashlib.sha256(command.encode()).hexdigest(),
            "total": 22.0, "pieces": 2, "files": files})

    def test_both_suites_run_but_only_the_new_price_belongs_to_the_tree(self):
        member = self.member("first", **{"AGENTS.md": rules(NEW)})
        land.check_line(self.turn)
        tree = self.wait(member)["land"]
        (head,), = self.rows("SELECT head_sha FROM landing_decisions")
        self.assertEqual(run.git(self.repo, "rev-parse", f"{head}^{{tree}}"), tree)
        self.assertEqual(self.rows("SELECT run_id, decision, tree_sha, outcome, after_check, "
                                   "through_check FROM landing_decisions"),
                         [("first", "check", tree, "pass", 0, 5)])
        self.assertCountEqual(self.rows("SELECT c.command, c.exit, c.repository_id" + PIECES),
                              [(ONCE, 0, None)] + [(f"AK_SHARD={k}/2 {cmd}", 0, PROJECT)
                                                   for cmd in (TARGET, NEW) for k in (1, 2)])
        self.assertEqual(suite_times.read(suite_times.handed(self.repo)), {"base.txt": 22.0})
        blob = run.git(self.repo, "rev-parse", f"{tree}:base.txt")
        self.assert_report(NEW, [["base.txt", blob, 22.0]])

    def test_a_missing_sample_never_falls_back_to_the_clean_target(self):
        member = self.member("first", **{"AGENTS.md": rules(NEW.replace("22.0", "unknown"))})
        land.check_line(self.turn)
        self.assertIn("land", self.wait(member))
        self.assertEqual(self.rows("SELECT outcome, through_check FROM landing_decisions"),
                         [("pass", 5)])
        self.assert_no_maintenance()

    def test_a_passing_split_refused_for_a_new_slow_file_keeps_its_failure(self):
        command = TARGET.replace("base.txt", "work.txt")
        member = self.member("first", **{"AGENTS.md": rules(command)})
        with patch.object(suite_maintenance, "expensive") as read:
            land.check_line(self.turn)
        read.assert_not_called()
        self.assertIn("fix", self.wait(member))
        self.assertEqual(self.rows("SELECT c.exit" + PIECES), [(0,)] * 5)
        self.assertEqual(self.rows("SELECT outcome, through_check FROM landing_decisions"),
                         [("fail", 5)])
        self.assert_no_maintenance()

    def test_a_known_empty_list_is_a_record(self):
        command = NEW.replace("base.txt", "base.txt::part")
        member = self.member("first", **{"AGENTS.md": rules(command)})
        land.check_line(self.turn)
        self.assertIn("land", self.wait(member))
        self.assert_report(command, [])

    def clone(self, **files):
        member = self.member("first", **files)
        state = record.read_state(member)
        scratch = self.root / "check"
        gitcall.clone_borrowing(self.repo, scratch, "--branch", state["branch"])
        return member, state, scratch, state["review"]["tree_sha"]

    def test_inventory_time_does_not_change_which_named_retries_fit(self):
        stack = self.clone(**{"AGENTS.md": rules(NAMING), "test_api.sh": "exit 1\n"})
        clock = Clock(time.sleep)
        for seconds, fits in ((4, True), (40, False)):
            suite_times._path(PROJECT).write_text(json.dumps({"test_api.sh": seconds}))
            with (self.subTest(seconds=seconds), patch.object(gate, "time", clock),
                  patch.object(land, "time", clock),
                  patch.object(worker, "boxed", wraps=worker.boxed) as piece,
                  patch.object(suite_times, "inventory", wraps=suite_times.inventory) as read):
                # Five seconds of checks, fifty more to read the first suite's timings.
                clock.monotonic = lambda: 100 + piece.call_count + 50 * read.call_count
                answer = land._check_tree(*stack, [TARGET, NAMING], lambda _: None, TARGET)
                read.assert_called_once()
                self.assertEqual(answer["fix"]["tests"], ["test_api.sh"])
                self.assertEqual(bool(answer["parts"]), fits)

    def test_an_unreadable_suite_key_cannot_charge_the_helper_repository(self):
        stack = self.clone()
        tool_run = gitcall.tool_run

        def timeout(cmd, **kw):
            if green.called and cmd[-1] == "ak.suiteRepository":
                return None, "", "git config timed out"
            return tool_run(cmd, **kw)

        with (patch.object(gate, "checked_green", wraps=gate.checked_green) as green,
              patch.object(gitcall, "tool_run", side_effect=timeout)):
            self.assertEqual(land._check_tree(*stack, [TARGET], lambda _: None, TARGET),
                             {"land": stack[3]})
        self.assertEqual(self.rows("SELECT c.repository_id, c.exit" + PIECES), [(PROJECT, 0)] * 2)
        self.assert_no_maintenance()

    def test_only_a_full_pass_with_a_successful_lookup_in_a_check_clone(self):
        member, state, scratch, tree = self.clone()

        def check(over=()):
            return land._check_tree(member, state, scratch, tree, [TARGET], lambda _: None,
                                    TARGET, over)

        self.assertEqual(check(), {"land": tree})
        with patch.object(suite_maintenance, "expensive", side_effect=RuntimeError("disk")) as read:
            self.assertEqual(check(("known",)), {"land": tree})
            read.assert_not_called()
            self.assertEqual(check(), {"land": tree})
            read.assert_called_once_with(scratch, tree, ({"base.txt": 180.0}, {}, 180.0, 2))
        with patch.object(suite_maintenance, "expensive", return_value=None):
            self.assertEqual(check(), {"land": tree})
        with patch.object(suite_maintenance, "expensive", side_effect=record.StopRequested):
            with self.assertRaises(record.StopRequested):
                check()
        rows = self.rows("SELECT outcome, through_check - after_check, maintenance "
                         "FROM landing_decisions ORDER BY rowid")
        self.assertEqual(json.loads(rows[0][2])["repository_id"], PROJECT)
        self.assertEqual(rows[1:], [("pass", 2, None)] * 3 + [(None, 2, None)])

    def test_clean_full_checks_record_an_identical_pair_outside_the_slow_budget(self):
        cmd = NEW.replace(
            "22.0s)'",
            "22.0s)'; echo 'PASS  a.py (4.0s)'; echo 'PASS  b.py (3.0s)'; echo 'PASS  c.py (0.25s)'")
        blobs = []
        for name in ("first", "last"):
            member = self.member(name, **{"AGENTS.md": rules(cmd), "a.py": "same", "b.py": "same",
                                          "c.py": name, f"{name}.txt": name})
            land.check_line(self.turn)
            tree = self.wait(member)["land"]
            blobs.append(run.git(self.repo, "rev-parse", f"{tree}:a.py"))
            record.save_state(member, {"state": "pass"})
        rows = self.rows("SELECT decision, outcome, maintenance FROM landing_decisions ORDER BY rowid")
        self.assertEqual((len(rows), len(set(blobs))), (2, 1))
        for decision, outcome, raw in rows:
            self.assertEqual((decision, outcome), ("check", "pass"))
            files = json.loads(raw)["files"]
            self.assertEqual([name for name, _, _ in files], ["base.txt", "a.py", "b.py"])
            self.assertEqual(files[1:], [["a.py", blobs[0], 4.0], ["b.py", blobs[0], 3.0]])
        with closing(sqlite3.connect(history.path())) as db:
            seen = landing_history.spend(db, self.turn.name, PROJECT, cmd, 0, time.time() + 1)
        self.assertEqual(set(seen), {"base.txt", "a.py", "b.py"})
        self.assertEqual((seen["a.py"][0], seen["b.py"][0]), (blobs[0], blobs[0]))


if __name__ == "__main__":
    unittest.main()
