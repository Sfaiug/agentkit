"""Project fetches overlap across Git stores and publish the defaults seen in each pass."""

from contextlib import ExitStack, contextmanager, nullcontext
import errno, hashlib, json, os, shutil, stat, subprocess, sys, tempfile, threading, time, unittest
from functools import partial
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from fixtures.sandbox import Sandbox
from agentkit import (config, gate, gitcall, host, machines, orch, owner, record, run, suite_entry, verification,
                      verification_admission, verification_history, verification_service,
                      verification_worker, watch, worker)


class ProjectFetch(Sandbox):
    def setUp(self):
        super().setUp(); config.CODE.mkdir(parents=True, exist_ok=True); self._seq = 0
        self.shadow = config.STATE / "verification.json"

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=Acme", "-c", "user.email=acme@example.com", *args], check=True, capture_output=True, text=True).stdout.strip()

    def make_repo(self, name, checkout=None, *, update=None, branch=None):
        up, self._seq = self.root / "remotes" / f"{name}-{self._seq}", self._seq + 1
        up.parent.mkdir(parents=True, exist_ok=True)
        self.git(self.root, "init", "-q", "-b", "main", str(up))
        (up / "AGENTS.md").write_text(f"# {name}\n\n{name} rule one.\n")
        self.git(up, "add", "AGENTS.md"); self.git(up, "commit", "-qm", "init")
        target = config.CODE / name if checkout is None else Path(checkout)
        target.parent.mkdir(parents=True, exist_ok=True)
        self.git(self.root, "clone", "-q", str(up), str(target))
        if update:
            branch and self.git(up, "checkout", "-qb", branch)
            (up / "AGENTS.md").write_text(update); self.git(up, "commit", "-qam", "update")
        return up, target

    def seats(self, **mapping):
        for name, repo in mapping.items():
            config.save_session(self.cfg, name, "opus", ["astra"], {"cwd": str(repo), "repo": str(repo)})

    def run_fetch(self, cpus, *patches, fetched=None):
        result, before = (set() if fetched is None else fetched), set(threading.enumerate())
        with ExitStack() as stack:
            stack.enter_context(patch.object(host, "cpu_count", return_value=cpus))
            if hasattr(os, "sched_getaffinity"):
                stack.enter_context(patch.object(os, "sched_getaffinity", return_value=set(range(cpus))))
            list(map(stack.enter_context, patches))
            orch.fetch_projects(result)
        self.assertFalse([t for t in set(threading.enumerate()) - before if t.is_alive()])
        return result

    def trace_fetch(self, on_enter=None, *, filter_set=None):
        lock, real, st = threading.Lock(), orch.fetch_project, {"active": 0, "peak": 0, "order": [], "seen": {}}
        def wrapped(repo):
            counted = filter_set is None or repo in filter_set
            with lock:
                st["order"].append(repo)
                if counted:
                    st["active"] += 1
                    st["peak"], st["seen"][repo] = max(st["peak"], st["active"]), st["active"]
                n = len(st["order"])
            try:
                on_enter and on_enter(repo, n)
                return real(repo)
            finally:
                if counted:
                    with lock: st["active"] -= 1
        return patch.object(orch, "fetch_project", side_effect=wrapped), st

    def test_overlap_shared_worktree_aliases_renamed_default_and_caller_set(self):
        _, shared = self.make_repo("acme-shared", update="Shared two.\n")
        wt, symlink, pad = self.root / "b-shared-wt", self.root / "c-shared-link", self.root / "pad"
        self.git(shared, "worktree", "add", "-q", "-b", "side", str(wt))
        symlink.symlink_to(shared); pad.mkdir()
        dotdot = pad / ".." / "code" / "acme-shared"
        _, same_1 = self.make_repo("acme", self.root / "d-one/acme", update="One release.\n", branch="release")
        _, same_2 = self.make_repo("acme", self.root / "e-two/acme", update="Two two.\n")
        self.seats(s_main=shared, s_wt=wt, s_link=symlink, s_dotdot=dotdot, s_one=same_1, s_two=same_2)
        shared_paths, barrier = sorted((shared, wt, symlink, dotdot)), threading.Barrier(3, timeout=5)
        traced, st = self.trace_fetch(lambda r, _: barrier.wait() if r in (shared_paths[0], same_1, same_2) else None, filter_set=set(shared_paths))
        caller, keep = threading.current_thread(), self.root / "already-fetched"
        class CallerSet(set):
            def add(inner, item):
                self.assertIs(threading.current_thread(), caller); super().add(item)
        fetched = self.run_fetch(16, traced, fetched=CallerSet([keep]))
        self.assertEqual((st["peak"], [r for r in st["order"] if r in shared_paths], fetched), (1, shared_paths, {keep, shared, wt, symlink, dotdot, same_1, same_2}))
        for name, text in (("s_main", "Shared two."), ("s_wt", "Shared two."), ("s_link", "Shared two."), ("s_one", "One release."), ("s_two", "Two two.")):
            self.assertIn(text, config.seat_rulebook(name))

    def test_failures_ungrouped_order_and_inherited_git_env(self):
        _, other = self.make_repo("acme-other", self.root / "outside/acme-other", update="Other two.\n")
        up_bad, bad_remote = self.make_repo("a-bad-remote", self.root / "a-bad-remote")
        up_bad.rename(up_bad.with_name("removed"))
        _, hub = self.make_repo("b-hub", self.root / "b-hub", update="Hub two.\n")
        before_refs = tuple(self.git(r, "rev-parse", "refs/remotes/origin/main") for r in (other, hub))
        child, gone = hub / "c-gone-git", self.root / "d-missing"; child.mkdir()
        _, ok_1 = self.make_repo("y-ok", self.root / "y-ok", update="Ok one.\n")
        _, ok_2 = self.make_repo("z-ok", self.root / "z-ok", update="Ok two.\n")
        wt_y = self.root / "x-wt-ok"
        self.git(ok_1, "worktree", "add", "-q", "-b", "side", str(wt_y))
        self.seats(s_bad=bad_remote, s_child=child, s_gone=gone, s_wt=wt_y, s_y=ok_1, s_z=ok_2)
        traced, st = self.trace_fetch()
        real_common = gitcall.common_dir
        probe = lambda r, *a, **kw: (_ for _ in ()).throw(gitcall.Stopped("timeout")) if r == wt_y else real_common(r, *a, **kw)
        fetched = {other, bad_remote}
        env = {"GIT_DIR": str(other / ".git"), "GIT_COMMON_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other)}
        with self.assertRaises(config.Error) as raised:
            self.run_fetch(16, patch.dict(os.environ, env), patch.object(gitcall, "common_dir", probe), traced, fetched=fetched)
        names = ("a-bad-remote", "c-gone-git", "d-missing")
        self.assertEqual([next((n for n in names if n in m), "") for m in str(raised.exception).split("; ")], list(names))
        self.assertEqual(([st["seen"][r] for r in (child, gone, wt_y)], fetched), ([1, 1, 1], {other, bad_remote, wt_y, ok_1, ok_2}))
        self.assertEqual(json.loads(self.shadow.read_bytes()), {
            str(r): {"target": "origin/main", "tip": self.git(r, "rev-parse", "origin/main"), "noticed": 10000,
                     "pending": [], "incomplete": True}
            for r in (wt_y, ok_1, ok_2)})
        self.assertLess(st["order"].index(wt_y), st["order"].index(ok_1))
        for name, text in (("s_y", "Ok one."), ("s_z", "Ok two.")):
            self.assertIn(text, config.seat_rulebook(name))
        self.assertEqual(tuple(self.git(r, "rev-parse", "refs/remotes/origin/main") for r in (other, hub)), before_refs)

    def test_shadow_reads_the_git_directory_and_configuration_used_by_fetch(self):
        links, target = self.root / "links", self.root / "target"
        self.make_repo("other", links / "acme", update="Other.\n", branch="release")
        up, _ = self.make_repo("acme", target / "acme", update="Changed.\n", branch="trunk")
        (target / "deep").mkdir()
        (links / "link").symlink_to(target / "deep")
        alias = links / "link" / ".." / "acme"
        self.seats(seat=alias)
        tip = self.git(up, "rev-parse", "HEAD")
        (self.root / ".gitconfig").write_text("[malformed\n")
        with patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull):
            self.assertEqual(self.run_fetch(1), {alias})
            self.assertEqual(self.git(alias, "rev-parse", config.RULES_REF), tip)
            self.assertEqual(self.git(links / "acme", "symbolic-ref", config.RULES_REF), "refs/remotes/origin/main")
        self.assertEqual(json.loads(self.shadow.read_bytes()), {
            str(alias): {"target": "origin/trunk", "tip": tip, "noticed": 10000, "pending": [], "incomplete": True}})

    def revision(self, repo):
        return self.git(repo, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()

    def request(self, tip, noticed):
        return dict(target="origin/main", tip=tip * 40, noticed=noticed, pending=[], incomplete=True)

    def test_capacity_refusal_keeps_the_oldest_wait_but_admission_spends_it(self):
        a, b, other = (self.root / name for name in ("acme", "demo", "other"))
        registered, eligible = {a, b}, {a, b, other}
        visits = []

        def publish(tip, at):
            rows = {str(other): self.request("e", 1), str(a): self.request(tip, at), str(b): self.request("b", 3)}
            self.shadow.write_text(json.dumps(rows))

        def visit(repo, row, prior, slot):
            verification.consume(registered, eligible, forbidden, forbidden)
            visits.append((repo, row["tip"], prior, slot))
            return {"checked": row["tip"]}

        forbidden = Mock(side_effect=AssertionError)
        turn = Mock(return_value=nullcontext(None))
        publish("a", 2)
        verification.consume(registered, eligible, turn, forbidden)
        turn.assert_called_once_with(a, self.request("a", 2))
        turn.return_value = nullcontext("slot")
        publish("c", 4)
        verification.consume(registered, {other}, forbidden, forbidden)
        verification.consume(registered, eligible, turn, visit)
        publish("d", 1)  # Clock correction after admission cannot put acme back ahead of demo.
        verification.consume(registered, eligible, turn, visit)
        verification.consume(registered, {a}, turn, visit)
        self.assertEqual(visits, [
            (a, "c" * 40, None, "slot"), (b, "b" * 40, None, "slot"),
            (a, "d" * 40, dict(target="origin/main", tip="c" * 40, completed=True,
                               report={"checked": "c" * 40}), "slot")])

    def test_fetch_gap_and_ineligibility_keep_an_attempt_until_unregistered(self):
        up, repo = self.make_repo("acme")
        turn, visit = Mock(return_value=nullcontext(1)), Mock(return_value={})
        self.run_fetch(1)
        verification.consume({repo}, {repo}, turn, visit)
        parked = up.rename(self.root / "offline")
        with self.assertRaises(config.Error):
            self.run_fetch(1)
        verification.consume({repo}, {repo}, turn, visit)
        parked.rename(up)
        self.run_fetch(1, patch.object(time, "time", return_value=20000))
        with patch.object(orch, "replace_file") as write:
            verification.consume({repo}, set(), turn, visit)
            verification.consume({repo}, {repo}, turn, visit)
            write.assert_not_called()
        turn.assert_called_once()
        verification.consume(set(), {repo}, turn, visit)
        verification.consume({repo}, {repo}, turn, visit)
        self.shadow.unlink()
        verification.consume(set(), {repo}, turn, visit)
        self.run_fetch(1)
        verification.consume({repo}, {repo}, turn, visit)
        self.assertEqual([call.args[2] for call in visit.call_args_list], [None, None, None])

    @patch.object(verification, "STATE_BYTES", 1024)
    def test_changed_or_ambiguous_request_inside_turn_defers_even_the_same_ticket(self):
        repo, other = self.root / "acme", self.root / "demo"
        row = self.request("a", 1)
        rows = {str(repo): row, str(other): dict(self.request("b", 2), pending=[["b" * 40, "c" * 40]] * 256)}
        original = json.dumps(rows)

        @contextmanager
        def acquire(path, row):
            self.shadow.write_text(changed)
            yield 1

        visit = Mock(return_value=None)
        duplicate = json.dumps({str(repo): self.request("b", 2)})
        row["pending"] = [["a" * 40, "b" * 40]]
        conflict = original.replace('"noticed":', '"noticed": 2, "noticed":', 1)
        for changed in (duplicate[:-1] + ", " + original[1:], conflict, json.dumps(rows)):
            self.shadow.write_text(original)
            verification.consume({repo, other}, {repo, other}, acquire, visit)
            verification.consume({repo, other}, set(), acquire, visit)
        visit.assert_not_called()
        verification.consume({repo, other}, {repo, other}, acquire, visit)
        verification.consume({repo}, {repo}, acquire, visit)
        visit.assert_called_once_with(repo, row, None, 1)

    def test_only_a_reserved_attempt_runs_and_only_completion_replaces_the_report(self):
        repo = self.root / "acme"
        turn, visit = MagicMock(), Mock(return_value={"first": 1})
        turn.return_value.__exit__.return_value = True  # Even a suppressing context must let failures through.

        def step(tip, at):
            self.shadow.write_text(json.dumps({str(repo): self.request(tip, at)}))
            verification.consume({repo}, {repo}, turn, visit)

        with patch.object(turn.return_value, "__enter__", side_effect=StopIteration), self.assertRaises(StopIteration):
            step("a", 1)
        with patch.object(orch, "replace_file", side_effect=OSError("full")):
            step("a", 1)
        with patch.object(orch, "replace_file", side_effect=record.StopRequested), self.assertRaises(
                record.StopRequested):
            step("a", 1)
        visit.assert_not_called()
        step("a", 1)
        visit.side_effect = OSError("caller")
        with self.assertRaisesRegex(OSError, "caller"):
            step("b", 2)
        step("b", 3)

        def full(*args):
            write.side_effect = OSError("full")
            return {"second": 2}

        with patch.object(orch, "replace_file", wraps=orch.replace_file) as write:
            visit.side_effect = full
            step("c", 4)
        visit.side_effect = [{"large": "x" * verification.REPORT_BYTES}, None]
        step("c", 5)
        step("d", 6)
        step("e", 7)
        self.assertEqual([call.args[2] for call in visit.call_args_list[2:]], [
            dict(target="origin/main", tip=tip * 40, completed=False, report={"first": 1}) for tip in "bcd"])

    def test_a_default_back_at_a_visited_tip_offers_the_history_between_once(self):
        up, repo = self.make_repo("acme")
        base, visits, later = self.git(up, "rev-parse", "HEAD"), [], []
        ledger = config.STATE / "verification-ledger.json"

        def detour(message):
            self.git(up, "commit", "--allow-empty", "-qm", message)
            self.run_fetch(1)
            revision = self.revision(up)
            self.git(up, "reset", "-q", "--hard", base)
            self.run_fetch(1)
            return revision

        def visit(path, row, prior, slot):
            reserved = json.loads(ledger.read_bytes())["attempts"][str(path)]
            self.assertEqual((reserved["completed"], reserved["history"]), (False, verification._history(row)))
            visits.append((row["pending"], prior))
            if len(visits) == 2:  # The window grows while its reservation runs.
                later.append(detour("c"))
            return {"visit": len(visits)}

        def consume(slot=1):
            verification.consume({repo}, {repo}, lambda path, row: nullcontext(slot), visit)

        self.run_fetch(1)
        consume()
        b = detour("b")
        consume(None)
        with patch.object(orch, "replace_file", side_effect=OSError(errno.ENOSPC, "full")) as write:
            consume()
            write.assert_called_once()
        self.assertEqual(len(visits), 1)
        consume()
        consume()
        state = json.loads(ledger.read_bytes())
        del state["attempts"][str(repo)]["history"]  # A ledger from before the digest
        ledger.write_text(json.dumps(state))
        consume()
        self.run_fetch(1)
        consume()
        done = [dict(target="origin/main", tip=base, completed=True, report={"visit": n}) for n in (1, 2, 3)]
        self.assertEqual(visits, [([], None), ([b], done[0]), ([b, *later], done[1]), ([b, *later], done[2])])

    def test_an_already_accounted_rewind_keeps_completion_while_an_unreadable_one_clears_it(self):
        up, repo = self.make_repo("acme", update="---\ntests: check it\n---\n")
        ledger, calls = config.STATE / "verification-ledger.json", []
        digest = hashlib.sha256(b'["check it"]').hexdigest()

        def put(name):
            (up / "file").write_text(name)
            self.git(up, "add", "file"); self.git(up, "commit", "-qm", name)
            return self.revision(up)

        def publish(*tips):
            for tip in tips:
                self.git(up, "reset", "-q", "--hard", tip[0])
                self.run_fetch(1)
            return json.loads(self.shadow.read_bytes())[str(repo)]

        def check(path, commit, target, slot, outcome="pass"):
            calls.append(commit)
            return dict(kind="whole", commit=commit, tree=self.git(path, "rev-parse", f"{commit}^{{tree}}"),
                        rules=self.git(path, "rev-parse", f"{commit}:AGENTS.md"),
                        command_sha256=digest, outcome=outcome, seconds=3, peak_mb=91)

        def attempt():
            return json.loads(ledger.read_bytes())["attempts"][str(repo)]

        def consume(checker=check, turn=lambda *_: nullcontext("turn")):
            verification.consume({repo}, {repo}, turn, partial(verification_service.visit, check=checker))
            return attempt()

        a = self.revision(up)
        publish(a); consume()
        b = put("b")
        publish(b); consume(partial(check, outcome="fail"))
        publish(a)
        last = consume()
        self.assertEqual((last["completed"], last["report"]["coverage"]["unanswered"]), (True, [b]))
        self.assertEqual(publish(b, a)["pending"], [b, b])

        # A failed read must need no rollback, even on a volume that just became read-only.
        real_replace = os.replace
        before = len(calls)
        def blocked_write(src, dest):
            if probe.called and Path(dest) == ledger:
                raise OSError(errno.EROFS, "read-only")
            return real_replace(src, dest)

        for failure in (subprocess.TimeoutExpired(["git"], 1), OSError(errno.EAGAIN, "busy"),
                        OSError(errno.EDQUOT, "quota"), OSError(errno.EMFILE, "fds"),
                        subprocess.CompletedProcess(["git"], -9, b"", b"")):
            with patch.object(subprocess, "run", side_effect=[failure]) as probe, \
                 patch.object(os, "replace", blocked_write):
                self.assertEqual((consume(), calls[before:]), (last, []))
                self.assertIn("--show-object-format", probe.call_args.args[0])
        with patch.object(subprocess, "run", side_effect=record.StopRequested), \
             self.assertRaises(record.StopRequested):
            consume()
        self.assertEqual(attempt(), last)

        def tree(oid):
            return repo / ".git" / "objects" / oid[:2] / oid[2:]

        self.git(repo, "config", "include.path", "~/shared.gitconfig")
        invalid = self.root / "shared.gitconfig"
        invalid.write_text("[invalid\n")
        hidden = tree(b[1]).rename(self.root / "hidden")
        with patch.object(subprocess, "run", wraps=subprocess.run) as probe, \
             patch.object(tempfile, "mkdtemp", side_effect=OSError(errno.ENOSPC, "full")), \
             patch.object(verification_history, "subject", side_effect=gitcall.Stopped("timeout")):
            noop = consume()
            probe.assert_called_once()
            self.assertIn("--show-object-format", probe.call_args.args[0])
        hidden.rename(tree(b[1]))
        invalid.unlink()
        self.assertEqual((noop["completed"], noop["report"]), (True, last["report"]))
        consume(turn=Mock(side_effect=AssertionError))
        c = put("c")
        self.assertEqual(publish(c, a)["pending"], [b, b, c])
        with patch.object(tempfile, "mkdtemp", side_effect=OSError(errno.ENOSPC, "full")):
            self.assertEqual(consume(), noop)
        fmt = subprocess.CompletedProcess(["git"], 0, b"sha1\n", b"")
        for failure in (OSError(errno.EMFILE, "fds"), subprocess.CompletedProcess(["git"], -9)):
            with patch.object(subprocess, "run", side_effect=[fmt, failure]):
                self.assertEqual(consume(), noop)
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 1)), \
             self.assertRaises(gitcall.Stopped):
            consume()
        self.assertEqual(attempt(), noop)
        final = consume()
        self.assertEqual((calls[before:], final["completed"], final["report"]["coverage"]["unanswered"]),
                         ([], True, [b, c]))

        # An unreadable same-tip rewind still leaves the attempt incomplete so a later window retries A.
        publish(put("d"), a)
        hidden = tree(a[1]).rename(self.root / "hidden")
        unavailable_a = consume()
        hidden.rename(tree(a[1]))
        self.assertEqual((unavailable_a["completed"], unavailable_a["report"]), (False, final["report"]))
        e = put("e")
        publish(e, a)
        for check_err in (gitcall.Stopped("stop"), verification.Deferred("from worker")):
            with self.assertRaises(type(check_err)):
                consume(Mock(side_effect=check_err))
            self.assertFalse(attempt()["completed"])
            publish(e, a)
        before = len(calls)
        retried = consume(partial(check, outcome="fail"))
        self.assertEqual((calls[before:], retried["completed"], retried["report"]["outcome"]),
                         ([a[0]], True, "fail"))

        # Check the refusal on normal return too. A stop alone could hide a successful
        # format probe against the wrong repository by preventing the completion write.
        dup = publish(b, a)
        saved = ledger.read_bytes()
        repo.rename(self.root / "old-acme")
        self.git(self.root, "init", "-q", "--object-format=sha256", str(repo))
        expected = dict(retried, completed=False, history=verification._history(dup))
        self.assertEqual(consume(), expected)
        ledger.write_bytes(saved)

        @contextmanager
        def stop_on_release(*_args):
            yield 1
            raise record.StopRequested("stop")
        with self.assertRaises(record.StopRequested):
            consume(turn=stop_on_release)
        self.assertEqual(attempt(), expected)

    def test_a_full_ledger_admits_in_stored_order_and_defers_only_new_arrivals(self):
        a, b, busy = self.root / "acme", self.root / "demo", {self.root / f"busy-{i}" for i in range(16)}
        ledger, visit = config.STATE / "verification-ledger.json", Mock(return_value={})

        def poll(rows, slot):
            self.shadow.write_text(json.dumps({str(k): row for k, row in rows.items()}))
            verification.consume({a, b, *busy}, {a, b}, lambda path, row: nullcontext(slot), visit)

        # Never room for every busy wait. 128 bytes hold one reservation, once retargeting spends acme's wait.
        for target, room, order in (("origin/main", 1024, (a, b)), ("origin/release", 128, (b,))):
            ledger.unlink(missing_ok=True)
            visit.reset_mock()
            poll({a: self.request("b", 1)}, None)
            rows = {a: dict(self.request("d", 3), target=target), b: self.request("c", 2)}
            rows |= {k: self.request("e", 4) for k in busy}
            with patch.object(verification, "STATE_BYTES", ledger.stat().st_size + room):
                poll(rows, None)
                poll(rows, 1)
                poll(rows, 1)
            self.assertEqual([call.args[:2] for call in visit.call_args_list], [(k, rows[k]) for k in order])

    def test_a_full_ledger_drops_no_wait_saved_earlier_in_the_poll_for_a_reservation_or_report(self):
        first, oldest, newer = (self.root / name for name in ("acme", "demo", "other"))
        ledger, visits = config.STATE / "verification-ledger.json", []

        def visit(repo, row, prior, slot):
            visits.append(repo)
            return {"x": "x" * (verification.STATE_BYTES - ledger.stat().st_size)}  # Never fits beside the waits

        def poll(*rows, slot=1):
            self.shadow.write_text(json.dumps({str(repo): self.request(tip, at) for repo, tip, at in rows}))
            verification.consume({first, oldest, newer}, {first, oldest, newer}, lambda path, row: nullcontext(slot),
                                 visit)

        arrivals = (first, "b", 1), (oldest, "c", 2), (newer, "d", 3)
        poll(*arrivals, slot=None)
        size = ledger.stat().st_size
        for room, admitted in ((64, []), (1024, [first])):  # 64 bytes never hold a reservation beside the waits
            ledger.unlink()
            visits.clear()
            with patch.object(verification, "STATE_BYTES", size + room):
                poll(*arrivals)
                poll((oldest, "e", 4), (newer, "d", 3))
            self.assertEqual(visits, [*admitted, oldest])

    def test_a_full_ledger_from_before_the_digest_defers_new_waits_to_admit_one(self):
        a, b, ledger = self.root / "acme", self.root / "demo", config.STATE / "verification-ledger.json"
        legacy, visit = dict(target="origin/main", tip="a" * 40, completed=True, report={}), Mock(return_value={})
        ledger.write_text(json.dumps({"waiting": {}, "attempts": {str(a): legacy, str(b): legacy}}))
        self.shadow.write_text(json.dumps({str(a): self.request("b", 2), str(b): self.request("a", 1)}))
        with patch.object(verification, "STATE_BYTES", ledger.stat().st_size + 128):  # a digest, never a wait too
            for _ in range(2):
                verification.consume({a, b}, {a}, lambda path, row: nullcontext(1), visit)
        visit.assert_called_once_with(a, self.request("b", 2), legacy, 1)

    def test_a_ledger_at_its_limit_from_before_the_digest_compacts_to_admit(self):
        repo, ledger = self.root / "acme", config.STATE / "verification-ledger.json"
        legacy = dict(target="origin/main", tip="a" * 40, completed=True, report={"pairs": [["b" * 40, "c" * 40]] * 64})
        ledger.write_text(json.dumps({"waiting": {}, "attempts": {str(repo): legacy}}))
        self.shadow.write_text(json.dumps({str(repo): self.request("b", 1)}))
        visit = Mock(return_value={})
        with patch.object(verification, "STATE_BYTES", ledger.stat().st_size):
            verification.consume({repo}, {repo}, lambda path, row: nullcontext(1), visit)
        visit.assert_called_once_with(repo, self.request("b", 1), legacy, 1)

    def test_unreadable_state_never_starts_work(self):
        repo = self.root / "acme"
        self.shadow.write_text(json.dumps({str(repo): self.request("a", 1)}))
        forbidden = Mock(side_effect=AssertionError)
        ledger = config.STATE / "verification-ledger.json"
        attempt = dict(target="origin/main", tip="a" * 40, completed=False, report=None, history="x" * 64)
        malformed = json.dumps({"waiting": {}, "attempts": {str(repo): attempt}}).encode()
        with patch.object(orch, "replace_file") as write, patch.object(verification, "STATE_BYTES", 1024):
            for bad in (b"{", b"{}", b'{"waiting": {}, "attempts": []}', b" " * 1024 + b'{"waiting": {}, "attempts": {}}',
                        malformed):
                ledger.write_bytes(bad)
                verification.consume({repo}, {repo}, forbidden, forbidden)
            write.assert_not_called()

    def test_shadow_keeps_every_new_default_revision(self):
        up, repo = self.make_repo("acme", config.CODE / 'a"\\b\n c')
        linked = config.CODE / "linked"
        self.git(self.root, "clone", "-q", str(up), str(linked))
        store = (linked / ".git").rename(self.root / "store")
        (linked / ".git").symlink_to(store)

        def check(now, noticed, pending):
            self.run_fetch(1, patch.object(time, "time", return_value=now))
            row = {"target": "origin/main", "tip": self.revision(up)[0], "noticed": noticed,
                   "pending": pending, "incomplete": True}
            self.assertEqual(json.loads(self.shadow.read_bytes()), {str(repo): row, str(linked): row})

        check(10, 10, [])
        (up / "AGENTS.md").write_text("Broken.\n")
        self.git(up, "commit", "-qam", "break")
        broken = self.revision(up)
        self.git(up, "revert", "--no-edit", "HEAD")
        fixed = self.revision(up)
        check(20, 20, [broken, fixed])
        rows = json.loads(self.shadow.read_bytes())
        rows[str(repo)]["noticed"] = float("nan")
        self.shadow.write_text(json.dumps(rows))
        check(20, 20, [broken, fixed])
        with patch.object(orch, "replace_file", wraps=orch.replace_file) as write:
            check(30, 20, [broken, fixed])
            write.assert_not_called()

        self.git(up, "config", "receive.denyCurrentBranch", "updateInstead")
        self.git(repo, "merge", "--ff-only", "origin/main")
        self.git(repo, "commit", "--allow-empty", "-qm", "external")
        self.git(repo, "push", "origin", "main")
        check(40, 40, [broken, fixed, self.revision(repo)])

    def test_shadow_only_carries_a_complete_baseline_across_proven_history(self):
        up, repo = self.make_repo("acme")

        def poll(*patches):
            self.run_fetch(1, *patches)
            row = json.loads(self.shadow.read_bytes())[str(repo)]
            self.assertEqual(row["tip"], self.revision(up)[0])
            return row["pending"], row["incomplete"]

        def baseline():
            row = json.loads(self.shadow.read_bytes())[str(repo)]
            row.update(pending=[], incomplete=False)
            self.shadow.write_text(json.dumps({str(repo): row}))

        poll()
        baseline()
        with patch.object(verification, "MAX_PENDING", 2):
            revisions = []
            for i in range(3):
                self.git(up, "commit", "--allow-empty", "-qm", str(i))
                revisions.append(self.revision(up))
                self.assertEqual(poll(), (revisions[-2:], i == 2))
                if i == 1:
                    self.assertEqual(poll(), (revisions, False))
        baseline()
        self.git(up, "checkout", "-qb", "release")
        self.assertEqual(poll(), ([], True))
        baseline()
        self.git(up, "reset", "--hard", "HEAD^")
        self.assertEqual(poll(), ([], True))
        baseline()
        self.git(up, "commit", "--allow-empty", "-qm", "timeout")
        self.assertEqual(poll(patch.object(verification_history, "window", side_effect=gitcall.Stopped())), ([], True))
        self.assertEqual(poll(), ([], True))
        baseline()
        self.git(up, "commit", "--allow-empty", "-qm", "missing parent")
        self.git(up, "commit", "--allow-empty", "-qm", "new tip")
        self.git(repo, "fetch", "--depth=1", "origin")
        self.assertEqual(poll(), ([], True))

    def test_shadow_coalesces_only_consecutive_observations_of_the_same_default_and_tip(self):
        up, repo = self.make_repo("acme", update="Changed.\n", branch="trunk")

        def check(now, target, noticed, pending=()):
            self.run_fetch(1, patch.object(time, "time", return_value=now))
            self.assertEqual(json.loads(self.shadow.read_bytes()), {
                str(repo): {"target": target, "tip": self.git(up, "rev-parse", "HEAD"), "noticed": noticed,
                            "pending": list(pending), "incomplete": True}})

        self.shadow.write_bytes(b"{")
        check(10, "origin/trunk", 10)
        self.assertNotEqual(self.git(repo, "rev-parse", "HEAD"), self.git(up, "rev-parse", "HEAD"))
        with patch.object(orch, "replace_file", wraps=orch.replace_file) as write:
            check(20, "origin/trunk", 10)
            write.assert_not_called()
        self.git(up, "checkout", "-qb", "release/next")
        check(30, "origin/release/next", 30)
        self.git(up, "commit", "--allow-empty", "-qm", "external")
        check(40, "origin/release/next", 40, [self.revision(up)])
        parked = repo.rename(self.root / "parked")
        orch.fetch_projects()
        self.assertEqual(json.loads(self.shadow.read_bytes()), {})
        parked.rename(repo)
        check(50, "origin/release/next", 50)

    def test_subject_reads_only_the_rule_one_fetched_revision_stores(self):
        up, repo = self.make_repo("acme", update="---\ntests: sh check.sh\n---\n")
        first = self.git(repo, "rev-parse", "HEAD")

        def fetch(data, link=False):
            # Commits data as AGENTS.md, as a link's own text, or no file for None.
            (up / "AGENTS.md").unlink(missing_ok=True)
            if link:
                (up / "AGENTS.md").symlink_to(os.fsdecode(data))
            elif data is not None:
                (up / "AGENTS.md").write_bytes(data)
            self.git(up, "add", "-A"); self.git(up, "commit", "-qm", "rule")
            self.run_fetch(1)
            return self.git(repo, "rev-parse", "origin/main")

        def expect(where, oid, suite):
            ids = self.git(where, "rev-parse", f"{oid}^{{tree}}", f"{oid}:AGENTS.md").splitlines()
            self.assertEqual(verification_history.subject(where, oid), (*ids, suite))

        self.run_fetch(1)
        old = self.git(repo, "rev-parse", "origin/main")
        (repo / "AGENTS.md").write_text("---\ntests: false\n---\n")
        expect(repo, old, "sh check.sh")
        rule = b"---\r\ntests: sh other.sh\r\n---\r\n"
        new = fetch(rule)
        expect(repo, new, "sh other.sh")
        expect(repo, old, "sh check.sh")
        with patch.object(verification_history, "RULE_BYTES", len(rule)):
            expect(repo, new, "sh other.sh")
        shallow = self.root / "shallow"
        self.git(self.root, "clone", "-q", "--depth=1", f"file://{up}", str(shallow))
        expect(shallow, new, "sh other.sh")
        sha256 = self.root / "sha256"
        self.git(self.root, "init", "-q", "--object-format=sha256", str(sha256))
        (sha256 / "AGENTS.md").write_bytes(rule)
        self.git(sha256, "add", "AGENTS.md"); self.git(sha256, "commit", "-qm", "rule")
        expect(sha256, self.git(sha256, "rev-parse", "HEAD"), "sh other.sh")

        self.git(repo, "tag", "-am", "release", "v1", new)
        tag, tree = self.git(repo, "rev-parse", "v1", f"{new}^{{tree}}").splitlines()

        def write(*args, data):
            return subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True,
                                  check=True).stdout.decode().strip()

        # Objects Git never writes itself: a commit as the root tree, a same-size tag as the blob.
        raw = self.git(repo, "cat-file", "commit", new).replace(f"tree {tree}", f"tree {new}") + "\n"
        rerooted = write("hash-object", "-t", "commit", "-w", "--stdin", data=raw.encode())
        signed = b"object %s\ntype blob\ntag rule\ntagger Acme <acme@example.com> 1700000000 +0000\n\nrule\n"
        padded = write("hash-object", "-w", "--stdin", data=rule.ljust(len(signed % new.encode())))
        listing = b"100644 AGENTS.md\0" + bytes.fromhex(write("mktag", data=signed % padded.encode()))
        retagged = self.git(repo, "commit-tree", write("hash-object", "-t", "tree", "-w", "--stdin", data=listing),
                            "-m", "tag")
        outputs, run = [], subprocess.run

        def spy(*args, **kwargs):
            outputs.append(result := run(*args, **kwargs))
            return result

        with patch.object(subprocess, "run", spy):
            refused = [verification_history.subject(repo, rerooted)]
        # The root it names is another commit, whose own tree never stands in.
        self.assertFalse([out for out in outputs if b"\tAGENTS.md" in out.stdout])
        with patch.object(verification_history, "RULE_BYTES", len(rule) - 1):
            refused.append(verification_history.subject(repo, new))
        refused += [verification_history.subject(repo, oid) for oid in (first, new[:12], "v1", tag, tree, retagged)]
        rule = b"---\ntests: sh check.sh\n---\n"
        for data, link in ((b"---\ntests: none\n---\n", False), (b"# acme\n", False), (None, False),
                           (b"---\ntests: sh check.sh\ntests: none\n---\n", False),
                           (rule, True), (rule + b"\xff\n", False), (rule + b"\0", False)):
            refused.append(verification_history.subject(repo, fetch(data, link)))
        self.assertEqual(refused, [None] * 15)

    def test_subject_discovers_one_bounded_suite_from_committed_objects_only(self):
        rules = "---\nusers: none\nhealth: none\n---\n"
        up, repo = self.make_repo("acme-infer", update=rules)

        def commit(files, *, agents=rules):
            for entry in list(up.iterdir()):
                if entry.name != ".git":
                    shutil.rmtree(entry) if entry.is_dir() and not entry.is_symlink() else entry.unlink()
            if agents is not None:
                (up / "AGENTS.md").symlink_to(agents[1]) if isinstance(agents, tuple) else (up / "AGENTS.md").write_bytes(agents if isinstance(agents, bytes) else agents.encode())
            for rel, spec in files.items():
                dest = up / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(spec, tuple):
                    dest.symlink_to(spec[1])
                elif spec == "dir":
                    dest.mkdir(exist_ok=True); (dest / "keep").write_text("x")
                else:
                    dest.write_bytes(spec if isinstance(spec, bytes) else spec.encode())
            self.git(up, "add", "-A"); self.git(up, "commit", "-qm", "case", "--allow-empty")
            self.run_fetch(1)
            return self.git(repo, "rev-parse", "origin/main")

        def write_obj(*args, data):
            return subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True, check=True).stdout.decode().strip()

        def expect(where, oid, cmd):
            ids = self.git(where, "rev-parse", f"{oid}^{{tree}}", f"{oid}:AGENTS.md").splitlines()
            self.assertEqual(verification_history.subject(where, oid), (*ids, cmd))

        sh_body, npm_body = "#!/bin/sh\nnode --test\n", '{"scripts":{"test":"node --test"}}\n'
        nested = commit({"scripts/test.sh": sh_body})
        npm = commit({"package.json": npm_body})
        # Checkout edits never override committed candidates or rules.
        (repo / "scripts").mkdir(exist_ok=True); (repo / "scripts/test.sh").write_text("checkout\n")
        (repo / "package.json").write_text("checkout\n")
        expect(repo, nested, "sh scripts/test.sh")
        (repo / ".npmrc").write_text("workspaces=true\n")
        expect(repo, npm, suite_entry.NODE_TEST)
        self.assertEqual((gitcall.declared_suite(repo, ref=nested), gitcall.declared_suite(repo, ref=npm)),
                         ("sh scripts/test.sh", suite_entry.NODE_TEST))
        (repo / ".npmrc").unlink()
        for oid in (commit({"package.json": npm_body, ".npmrc": "workspaces=true\n"}),
                    commit({"package.json": npm_body, ".npmrc": ("link", "settings")}),
                    commit({"package.json": npm_body}, agents="---\ntests: npm test\n---\n")):
            expect(repo, oid, "npm test")
            self.assertEqual(gitcall.declared_suite(repo, ref=oid), "npm test")
        # Non-regular siblings (symlink, file-as-parent, dir) are ignored without blocking one regular script.
        mixed = commit({"test.sh": sh_body, "package.json": ("link", "other"), "scripts": "file", "tests/run.sh": "dir"})
        expect(repo, mixed, "sh test.sh")
        # SHA-256 repository with nested script.
        sha256 = self.root / "sha256-infer"
        self.git(self.root, "init", "-q", "--object-format=sha256", str(sha256))
        (sha256 / "AGENTS.md").write_text(rules); (sha256 / "scripts").mkdir()
        (sha256 / "scripts/test.sh").write_text("#!/usr/bin/env bash\ntest -f AGENTS.md\n")
        self.git(sha256, "add", "."); self.git(sha256, "commit", "-qm", "s256")
        expect(sha256, self.git(sha256, "rev-parse", "HEAD"), "bash scripts/test.sh")
        self.git(sha256, "rm", "-q", "AGENTS.md")
        self.git(sha256, "commit", "-qm", "script alone")
        head, tree = self.git(sha256, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()
        self.assertEqual(verification_history.subject(sha256, head), (tree, f"tree:{tree}", "bash scripts/test.sh"))
        # Explicit declarations, duplicates, ambiguity and malformed AGENTS.md are never overridden.
        expect(repo, commit({"test.sh": sh_body, "tests/run.sh": sh_body}, agents="---\ntests: sh check.sh\n---\n"), "sh check.sh")
        refused = [commit({"test.sh": sh_body}, agents=a) for a in (
            "---\ntests: none\n---\n", "---\ntests: a\ntests: b\n---\n",
            "\n---\nusers: none\nhealth: none\ntests: none\n---\n",
            "\n---\nusers: none\nhealth: none\ntests: sh check.sh\n---\n",
            "\n---\nusers: none\nhealth: none\ntests: a\ntests: b\n---\n",
            "---\nusers: none\nhealth: none\ntests: none\n", "---\nusers: none\n---bad\ntests: none\n---\n",
            "---\nusers: none\ntests:\n---\n", "---\nusers: none\nhealth: none\ntests\n---\n",
            "---\nusers: none\nhealth: none\ntests = none\n---\n",
            "---\nusers: none\nhealth: none\ntests none\n---\n",
            "---\nusers: none\nhealth: none\ntest: none\n---\n", ("link", "test.sh"),
            b"---\nusers: none\n---\n\xff", b"---\nusers: none\n---\n\0")]
        refused += [commit({"test.sh": sh_body, "tests/run.sh": sh_body}, agents=a) for a in (rules, None)]
        refused += [commit({"test.sh": ("link", "other")}), commit({"scripts": ("link", "other")})]
        # Crafted objects: tag-as-blob, tag/commit-as-subtree, slash entries, and adjacent or out-of-order duplicates.
        mkblob = lambda data: write_obj("hash-object", "-w", "--stdin", data=data)
        rblob, rnone, sblob, bblob = map(mkblob, (rules.encode(), b"---\ntests: none\n---\n", sh_body.encode(), b"#!/bin/bash\nexit 1\n"))
        ent = lambda name, oid, mode="100644": f"{mode} {name}\0".encode() + bytes.fromhex(oid)
        mktree = lambda raw: write_obj("hash-object", "-t", "tree", "--literally", "-w", "--stdin", data=raw)
        sub, other_sub, dup_sub = mktree(ent("test.sh", sblob)), mktree(ent("keep", sblob)), mktree(ent("test.sh", sblob) + ent("z", sblob) + ent("test.sh", bblob))
        mktag = lambda oid, kind: write_obj("mktag", data=f"object {oid}\ntype {kind}\ntag t\ntagger A <a@a> 1700000000 +0000\n\nt\n".encode())
        btag, ttag, csub = mktag(sblob, "blob"), mktag(sub, "tree"), self.git(repo, "commit-tree", sub, "-m", "sub")
        # Plain notes leave the suite to discovery, unless they may hold a fence or mention a test at all.
        noted = lambda text: self.git(repo, "commit-tree", mktree(ent("AGENTS.md", mkblob(text.encode())) + ent("test.sh", sblob)), "-m", "notes")
        for text in ("# acme\n", "# acme\r\n\r\n- Use the latest version.\r\n", "Contest | fastest_route\n--|--\n"):
            with self.subTest(notes=text):
                expect(repo, oid := noted(text), "sh test.sh")
                self.assertEqual(gitcall.declared_suite(repo, ref=oid), "sh test.sh")
        for text in ("", " \n", "tests: none\n", "- tests sh check.sh\n", "- `tests` sh check.sh\n", "# acme\n\n## Test\n",
                     "Run the\nTESTS before committing.\n", "- __tests__: none\n", "tests\u202f: sh check.sh\n", "Line.\u2028tests: none\n",
                     "--- # acme\nusers: none\n", "# acme\n\n---\nusers: none\n---\n", "a | b\n---|---\n"):
            with self.subTest(notes=text):
                self.assertIsNone(verification_history.subject(repo, noted(text)))
        base_entry, z = ent("AGENTS.md", rblob), ent("z", sblob)
        refused += [self.git(repo, "commit-tree", mktree(ent("test.sh", sblob) + extra), "-m", "crafted")
                    for extra in (z + z, ent("AGENTS.md", sub, "40000"), ent("AGENTS.md", "f" * len(sblob)),
                                  z + ent("AGENTS.md", rnone), ent("AGENTS.md", sblob, "120000"))]
        refused += [self.git(repo, "commit-tree", mktree(base_entry + extra), "-m", "crafted") for extra in (
            ent("test.sh", btag), ent("scripts", ttag, "40000"), ent("scripts", csub, "40000"),
            ent("test.sh", sblob) + ent("test.sh", sblob, "100755"), ent("test.sh", sblob) + z + ent("test.sh", bblob),
            ent("scripts", dup_sub, "40000"), ent("scripts", other_sub, "40000") + z + ent("scripts", sub, "40000"),
            ent("test.sh", sblob) + z + ent("AGENTS.md", rnone),
            ent("scripts", sub, "40000") + ent("scripts/test.sh", bblob),
            ent("tests", mktree(ent("run.sh", sblob)), "40000") + ent("tests/run.sh", bblob),
            ent("test.sh", sblob) + ent("scripts/test.sh", bblob))]
        self.assertEqual([verification_history.subject(repo, oid) for oid in refused], [None] * len(refused))
        # Bounded blob and tree sizes, missing candidate blob and missing subtree decline verification.
        padded, pkg_size = commit({"test.sh": sh_body, "package.json": "{}" + " " * 64}), len("{}" + " " * 64)
        with patch.object(verification_history, "RULE_BYTES", pkg_size):
            expect(repo, padded, "sh test.sh")
        for attr, cap in (("RULE_BYTES", pkg_size - 1), ("TREE_BYTES", 1)):
            with patch.object(verification_history, attr, cap):
                self.assertIsNone(verification_history.subject(repo, padded))
        with_sub = commit({"test.sh": sh_body, "scripts/other.sh": "x"})
        for commit_oid, spec in ((padded, f"{padded}:package.json"), (with_sub, f"{with_sub}:scripts")):
            oid = self.git(repo, "rev-parse", spec)
            obj = repo / ".git/objects" / oid[:2] / oid[2:]
            saved = obj.rename(self.root / f"gone-{oid[:8]}")
            self.assertIsNone(verification_history.subject(repo, commit_oid))
            saved.rename(obj)
        # Timeouts during candidate discovery propagate as gitcall.Stopped.
        real_run = subprocess.run
        slow = lambda cmd, *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 1)) if cmd[:3] == ["git", "ls-tree", "-z"] and "--" not in cmd else real_run(cmd, *a, **kw)
        with patch.object(subprocess, "run", slow), self.assertRaises(gitcall.Stopped):
            verification_history.subject(repo, nested)

    def test_broken_notice_times_start_fresh(self):
        _, repo = self.make_repo("acme")
        row = {"target": "origin/main", "tip": self.git(repo, "rev-parse", "origin/main")}
        with patch.object(orch, "fetch_project", gitcall.project_env):
            for bad in (True, "1", 0, -1, float("nan"), float("inf"), 10**400):
                self.shadow.write_text(json.dumps({str(repo): dict(row, noticed=bad)}))
                orch.fetch_projects()
                self.assertEqual(json.loads(self.shadow.read_bytes()), {
                    str(repo): dict(row, noticed=10000, pending=[], incomplete=True)})

    def test_only_a_symbolic_origin_head_naming_a_commit_can_request_verification(self):
        _, repo = self.make_repo("acme")
        _, other = self.make_repo("acme-other")
        self.git(repo, "update-ref", "--no-deref", config.RULES_REF, "HEAD")
        self.git(repo, "update-ref", "refs/remotes/origin/blob", "HEAD:AGENTS.md")
        with patch.object(orch, "fetch_project", gitcall.project_env):
            for target in (None, "refs/heads/main", "refs/remotes/origin/blob"):
                if target:
                    self.git(repo, "symbolic-ref", config.RULES_REF, target)
                self.assertEqual(self.run_fetch(1), {repo, other})
                self.assertEqual(list(json.loads(self.shadow.read_bytes())), [str(other)])

    def test_failed_publication_preserves_fetch_results_errors_and_previous_snapshot(self):
        _, repo = self.make_repo("acme")
        up, bad = self.make_repo("acme-other")
        self.run_fetch(1)
        before = self.shadow.read_bytes()
        up.rename(self.root / "offline")
        fetched = set()
        with patch.object(orch, "replace_file", side_effect=OSError("full")) as write:
            with self.assertRaisesRegex(config.Error, bad.name):
                self.run_fetch(1, fetched=fetched)
            write.assert_called_once()
        self.assertEqual(fetched, {repo})
        self.assertEqual(self.shadow.read_bytes(), before)
        with self.assertRaises(record.StopRequested):
            self.run_fetch(1, patch.object(orch, "replace_file", side_effect=record.StopRequested))

    def test_unchanged_notice_survives_a_large_drop_in_fetched_projects(self):
        up, repo = self.make_repo("acme")
        offline, bad = self.make_repo("acme-other")
        offline.rename(self.root / "offline")
        row = {"target": "origin/main", "tip": self.git(up, "rev-parse", "HEAD"), "noticed": 1234}
        archived = {f"/archive/{i}/{'a' * 200}": row for i in range(15000)}
        self.shadow.write_bytes(json.dumps({**archived, str(repo): row}, sort_keys=True).encode())
        with self.assertRaisesRegex(config.Error, bad.name):
            self.run_fetch(1)
        row.update(pending=[], incomplete=True)
        self.assertEqual(json.loads(self.shadow.read_bytes()), {str(repo): row})

        # A corrupt tail invalidates the matching entry without reading the whole file.
        with self.shadow.open("r+b", buffering=0) as file:
            size = file.truncate(16 << 20)
            open_regular = config.open_regular

            def measured(path):
                # The duplicate shares its offset even after the reader closes it.
                if path == self.shadow:
                    return os.fdopen(os.dup(file.fileno()), "rb")
                return open_regular(path)

            with patch.object(config, "open_regular", measured), self.assertRaisesRegex(config.Error, bad.name):
                self.run_fetch(1)
            self.assertGreater(file.tell(), 0)
            self.assertLess(file.tell(), size)
        self.assertEqual(json.loads(self.shadow.read_bytes()), {str(repo): dict(row, noticed=10000)})

    def test_serial_fallbacks_thread_failure_emfile_interrupt_and_bound(self):
        _, repo_a = self.make_repo("acme-a")
        no_thread = patch.object(threading.Thread, "start", side_effect=AssertionError("thread"))
        self.assertEqual(self.run_fetch(16, no_thread), {repo_a})
        up_b, repo_b = self.make_repo("acme-b")
        repos = [repo_a, repo_b, *(self.make_repo(f"acme-{i}")[1] for i in range(2))]
        self.assertEqual(self.run_fetch(1, no_thread), set(repos))
        self.assertEqual(self.run_fetch(16, patch.object(threading.Thread, "start", side_effect=RuntimeError("no"))), set(repos))
        offline, real_start, real_fetch = up_b.with_name("offline-b"), threading.Thread.start, orch.fetch_project
        up_b.rename(offline)
        caller, release, starts, calls, fetched = threading.current_thread(), threading.Event(), [], [], set()
        def fail_second(t):
            starts.append(t)
            if len(starts) == 2:
                release.set(); raise RuntimeError("can't start new thread")
            return real_start(t)
        def once_fetch(repo):
            calls.append(repo)
            repo == repo_a and threading.current_thread() is not caller and release.wait(5)
            try: return real_fetch(repo)
            finally: repo == repo_b and offline.exists() and offline.rename(up_b)
        with self.assertRaises(config.Error):
            self.run_fetch(8, patch.object(threading.Thread, "start", fail_second), patch.object(orch, "fetch_project", once_fetch), fetched=fetched)
        self.assertEqual((calls.count(repo_b), fetched), (1, set(repos) - {repo_b}))
        emfile = [True]
        emfile_p, _ = self.trace_fetch(lambda r, _: (_ for _ in ()).throw(OSError(errno.EMFILE, "EMFILE")) if r == repo_b and threading.current_thread() is not caller and emfile and emfile.pop() else None)
        self.assertEqual(self.run_fetch(8, emfile_p), set(repos))
        # Interrupts during join, cleanup wait, or Thread.start stop queued repos and finish active workers.
        active, unblock, hit = threading.Event(), threading.Event(), [0]
        real_join, real_wait = threading.Thread.join, threading.Event.wait
        slow, slow_st = self.trace_fetch(lambda _, n: (active.set() if n == 2 else None, real_wait(unblock, 5)))
        def interrupt_join(t, *a, **kw):
            if threading.current_thread() is caller and not hit[0] and real_wait(active, 5):
                hit[0] = 1; raise KeyboardInterrupt
            return real_join(t, *a, **kw)
        def interrupt_wait(ev, *a, **kw):
            if threading.current_thread() is caller:
                if hit[0] == 1 and not ev.is_set():
                    hit[0] = 2; raise KeyboardInterrupt
                hit[0] == 2 and unblock.set()
            return real_wait(ev, *a, **kw)
        with self.assertRaises(KeyboardInterrupt):
            self.run_fetch(4, patch.object(threading.Thread, "join", interrupt_join), patch.object(threading.Event, "wait", interrupt_wait), slow)
        self.assertEqual((len(slow_st["order"]), hit[0], slow_st["active"]), (2, 2, 0))
        with self.assertRaises(KeyboardInterrupt):
            self.run_fetch(8, patch.object(threading.Thread, "start", side_effect=KeyboardInterrupt))
        entered, done = threading.Event(), threading.Event()
        with self.assertRaises(KeyboardInterrupt):
            self.run_fetch(8, patch.object(threading.Thread, "start", lambda t: (real_start(t), entered.wait(5) and (_ for _ in ()).throw(KeyboardInterrupt))), patch.object(orch, "fetch_project", lambda r: (entered.set(), real_fetch(r), done.set())[1] if r == repo_a else real_fetch(r)))
        self.assertTrue(done.is_set())
        repos += [self.make_repo(f"acme-more-{i}")[1] for i in range(2)]
        cap, barrier, spawned = 3, threading.Barrier(3, timeout=5), [0]
        bounded, b_st = self.trace_fetch(lambda _, n: barrier.wait() if n <= cap else None)
        fetched = self.run_fetch(9, patch.object(threading.Thread, "start", lambda t: (spawned.__setitem__(0, spawned[0] + 1), real_start(t))[1]), bounded)
        self.assertEqual((spawned[0], b_st["peak"], fetched), (cap, cap, set(repos)))

    def test_watch_pass_launches_detached_child_only_after_fresh_publication(self):
        _, repo = self.make_repo("acme")
        up_bad, bad = self.make_repo("acme-bad")
        up_bad.rename(self.root / "offline")
        pass_fn = dict((n, s) for n, s, _ in watch.local_passes({}, False, lambda _: None))["project rules"]
        real_popen, launched, boom = subprocess.Popen, [], [None]

        def fake_popen(argv, *args, **kw):
            if argv[0] != sys.executable:
                return real_popen(argv, *args, **kw)
            if boom[0] is not None:
                raise boom[0]
            inp = kw["stdin"]
            mode = stat.S_IMODE(os.fstat(inp.fileno()).st_mode)
            launched.append((argv, kw["cwd"], kw["env"], inp.read(), mode,
                             kw["stdout"], kw["stderr"], kw["start_new_session"]))
            return Mock()

        dirty = {owner.MARK: "1 2 3 4 ak", owner.TMUX_OWNER: "seat", "PYTHONPATH": "/tmp/bad",
                 "GIT_DIR": "/tmp/bad", config.SESSION_ENV: "seat", worker.RUN_MARKER: "/tmp/run",
                 "AK_HEAVY_TURN": "1", "AK_SHARD": "1/2", "AK_RUN_ROLE": "worker"}
        with patch.dict(os.environ, dirty), patch.object(machines, "work", return_value=["tests"]), \
             patch.object(subprocess, "Popen", side_effect=fake_popen):
            os.environ.pop("AK_MAX_RUNS", None)
            verification.publish({repo: gitcall.project_env(repo)})
            with self.assertRaisesRegex(config.Error, bad.name):
                self.run_fetch(1)
            self.assertEqual(launched, [])
            with self.assertRaisesRegex(config.Error, bad.name):
                pass_fn()
            self.assertEqual(len(launched), 1)
            argv, cwd, env, payload, mode, out, err, detached = launched[0]
            self.assertEqual((argv, cwd, mode, out, err, detached), (
                [sys.executable, "-s", "-E", "-m", "agentkit.verification_service"],
                config.REPO, 0o600, subprocess.DEVNULL, subprocess.DEVNULL, True))
            self.assertEqual(json.loads(payload.decode()), sorted([str(repo), str(bad)]))
            self.assertFalse(set(dirty) & set(env))
            # Refusals: AK_MAX_RUNS=0, disabled for tests, failed publish, busy lock, corrupt ledger.
            with patch.dict(os.environ, {"AK_MAX_RUNS": "0"}), self.assertRaises(config.Error):
                pass_fn()
            with patch.object(machines, "work", return_value=["turns"]), self.assertRaises(config.Error):
                pass_fn()
            with patch.object(orch, "replace_file", side_effect=OSError("full")), self.assertRaises(config.Error):
                self.shadow.write_bytes(b"{")
                pass_fn()
            with config.seat_file_lock(config.STATE / "verification-ledger.lock", wait=False):
                with self.assertRaises(config.Error):
                    pass_fn()
            ledger = config.STATE / "verification-ledger.json"
            ledger.write_bytes(b"{")
            with self.assertRaises(config.Error):
                pass_fn()
            ledger.unlink()
            self.assertEqual(len(launched), 1)
            # Launch error leaves fetch behavior intact; explicit stop propagates.
            boom[0] = OSError("fork")
            with self.assertRaisesRegex(config.Error, bad.name):
                pass_fn()
            boom[0] = record.StopRequested("stop")
            with self.assertRaises(record.StopRequested):
                pass_fn()
        for args, data in ((["extra"], b"[]"), ([], b""), ([], b"not-json"), ([], b'["relative"]')):
            res = subprocess.run([sys.executable, "-s", "-E", "-m", "agentkit.verification_service", *args],
                                 cwd=config.REPO, input=data, capture_output=True)
            self.assertEqual((res.returncode, res.stdout, res.stderr), (0, b"", b""))

    def test_poll_checks_one_priced_default_skips_ineligible_and_records_isolated_result(self):
        def project(name, line, cost):
            up, w = self.make_repo(name, self.root / name, update=f"---\ntests: {line}\n---\n")
            self.git(w, "fetch", "-q", "origin")
            if cost:
                gate.checked_green(w, {line: cost})
            return up, w

        up_a, a = project("first", "true", (8, 12))
        _, b = project("next", "exit 1", (14, 16))
        _, unpriced = project("unpriced", "true", None)
        _, expensive = project("expensive", "true", (20, 402))
        _, split = project("split", "export AK_SHARD; true", (2, 1))
        up_m, moving = project("moving", "true", (4, 4))
        regs = [moving, a, b, unpriced, expensive, split]
        # Give `first` a multi-revision backlog: only one check runs on its tip, keeping earlier debt.
        (up_a / "extra").write_text("1\n"); self.git(up_a, "add", "extra"); self.git(up_a, "commit", "-qm", "e1")
        self.git(a, "fetch", "-q", "origin"); verification.publish(dict.fromkeys(regs, {}))
        (up_a / "extra").write_text("2\n"); self.git(up_a, "commit", "-qam", "e2")
        mid = self.revision(up_a)
        (up_a / "extra").write_text("3\n"); self.git(up_a, "commit", "-qam", "e3")
        self.git(a, "fetch", "-q", "origin"); verification.publish(dict.fromkeys(regs, {}))
        (up_m / "m").write_text("moved\n"); self.git(up_m, "add", "m"); self.git(up_m, "commit", "-qm", "move")
        self.git(moving, "fetch", "-q", "origin")

        seen_turns, blocked, move_in_turn = [], {a}, [False]
        @contextmanager
        def spare(repo, path, command=None):
            seen_turns.append((repo, command))
            if repo in blocked:
                yield None; return
            if move_in_turn[0] and repo == a:
                move_in_turn[0] = False
                self.git(a, "update-ref", "refs/remotes/origin/main", "HEAD")
            yield {**gate.suite_env(), "AK_HEAVY_TURN": "1"}

        with patch.dict(os.environ), patch.object(machines, "work", return_value=["tests"]), \
             patch.object(gate, "spare_turn", side_effect=spare), \
             patch.object(verification_worker, "check", wraps=verification_worker.check) as checked:
            os.environ["AK_MAX_RUNS"] = "0"
            verification_service.poll(regs)
            os.environ.pop("AK_MAX_RUNS", None)
            with patch.object(machines, "work", return_value=["turns"]):
                verification_service.poll(regs)
            self.assertEqual((seen_turns, checked.call_count), ([], 0))
            verification_service.poll(regs)
            self.assertEqual(([r for r, _ in seen_turns], checked.call_count), ([a, b], 1))
            verification_service.poll(regs)
            self.assertEqual(checked.call_count, 1)
            saved_tip = self.git(a, "rev-parse", "refs/remotes/origin/main")
            blocked.clear(); move_in_turn[0] = True
            verification_service.poll(regs)
            self.assertEqual(checked.call_count, 1)
            self.git(a, "update-ref", "refs/remotes/origin/main", saved_tip)
            verification_service.poll(regs); verification_service.poll(regs)
            self.assertEqual((checked.call_count, all(r in (a, b) for r, _ in seen_turns)), (2, True))
            self.shadow.write_text(json.dumps({str(unpriced): self.request("a", 1)}))
            with patch.object(verification_admission, "measured", side_effect=gitcall.Stopped("stop")), \
                 self.assertRaises(gitcall.Stopped):
                verification_service.poll([unpriced])
        paid = json.loads((config.STATE / "verification-ledger.json").read_bytes())["attempts"]
        self.assertEqual(set(paid), {str(a), str(b)})
        self.assertEqual((paid[str(b)]["completed"], paid[str(b)]["report"]["outcome"]), (True, "fail"))
        self.assertEqual((paid[str(a)]["completed"], paid[str(a)]["report"]["outcome"],
                          paid[str(a)]["report"]["commit"], paid[str(a)]["report"]["coverage"]["unanswered"]),
                         (True, "pass", saved_tip, [mid]))

    def test_fetch_project_custom_fetch_mapping_leaves_local_state_untouched(self):
        mapping = "+refs/heads/dev:refs/heads/dev"
        for held in (False, True):
            with self.subTest(held=held):
                up, repo = self.make_repo(f"acme-custom-{int(held)}", self.root / f"custom-{int(held)}")
                base = self.git(repo, "rev-parse", "HEAD")
                self.git(repo, "checkout", "-qb", "dev", base)
                self.git(repo, "commit", "--allow-empty", "-qm", "local dev")
                saved_dev = self.git(repo, "rev-parse", "dev")
                self.git(repo, "branch", "other", base)
                if not held:
                    self.git(repo, "checkout", "-q", "main")
                self.git(repo, "tag", "only-here", saved_dev)
                self.git(repo, "update-ref", "refs/remotes/origin/stale", base)
                (repo / "AGENTS.md").write_text("Staged.\n")
                self.git(repo, "add", "AGENTS.md")
                staged = self.git(repo, "diff", "--cached")
                head_ref = self.git(repo, "symbolic-ref", "HEAD")
                self.git(repo, "config", "remote.origin.fetch", mapping)
                self.git(repo, "config", "remote.origin.pruneTags", "true")
                self.git(up, "checkout", "-qb", "dev")
                self.git(up, "commit", "--allow-empty", "-qm", "origin dev")
                dev_tip = self.git(up, "rev-parse", "HEAD")
                self.git(up, "checkout", "-qb", "trunk")
                (up / "AGENTS.md").write_text("Trunk.\n")
                self.git(up, "commit", "-qam", "trunk")
                trunk_tip = self.git(up, "rev-parse", "HEAD")
                with patch.object(run, "fetch", wraps=run.fetch) as fetch:
                    orch.fetch_project(repo)
                fetch.assert_called_once()
                self.assertEqual(self.git(repo, "rev-parse", "refs/remotes/origin/dev"), dev_tip)
                self.assertEqual(self.git(repo, "symbolic-ref", config.RULES_REF), "refs/remotes/origin/trunk")
                self.assertEqual(self.git(repo, "rev-parse", config.RULES_REF), trunk_tip)
                self.assertEqual(self.git(repo, "rev-parse", "dev"), saved_dev)
                self.assertEqual(self.git(repo, "rev-parse", "other"), base)
                self.assertEqual(self.git(repo, "symbolic-ref", "HEAD"), head_ref)
                self.assertEqual(self.git(repo, "diff", "--cached"), staged)
                self.assertEqual(self.git(repo, "rev-parse", "--verify", "refs/tags/only-here"), saved_dev)
                self.assertNotEqual(run.git_out(repo, "show-ref", "--verify", "--quiet",
                                                "refs/remotes/origin/stale")[0], 0)
                self.assertEqual(self.git(repo, "config", "--get-all", "remote.origin.fetch"), mapping)


if __name__ == "__main__":
    unittest.main(verbosity=2)
