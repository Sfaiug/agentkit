"""Selective cached run-record reads keep unrelated receipts compact and never lose live hits."""

from contextlib import contextmanager, nullcontext
import errno, json, os, sys, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox, parses
from agentkit import config, parsed, record, transitions, watch

BULK, PR, EIO = 20_000, "https://example.invalid/pr/7", OSError(errno.EIO, "io")
_boom = lambda exc=EIO: (_ for _ in ()).throw(exc)


class Selection(Sandbox):
    def setUp(self):
        super().setUp()
        for ctx in (patch.dict(parsed._KEPT, clear=True), patch.object(parsed, "FRESH", 0)):
            self.stack.enter_context(ctx)
        self.repo = str(self.root / "acme")
        self.want = lambda s: s.get("repo") == self.repo and s.get("pr") == PR and s.get("state") == "running"

    def receipt(self, name, raw=None, *, forget=False, **fields):
        d = config.RUNS / name
        d.mkdir(exist_ok=True)
        p, t = d / "run.json", d / "run.tmp"
        forget and self.forget(p)
        (t.write_bytes(raw) if isinstance(raw, bytes) else t.write_text(raw if raw is not None else json.dumps({
            "run_id": name, "repo": self.repo, "branch": f"ak/{name}", "change": "fix-api",
            "pr": "https://example.invalid/pr/1", "review_pr": None, "state": "pass", "notes": "x" * BULK, **fields})))
        t.replace(p)
        return d, p

    def forget(self, path):
        for key in (record._state, record._named):
            parsed.forget(path, key)

    def notes(self, want=None, *, name=None, **kw):
        pred = want or self.want
        return [(d, s["notes"]) for d, s in record.matching(pred if name is None else lambda s: s.get("run_id") == name and pred(s), **kw)]

    def traced(self, fn):
        with parses() as opened:
            return fn(), opened

    @contextmanager
    def on_stat(self, path=None, action=None):
        real, seen = os.stat, []
        def intercept(t, *a, **kw):
            info = real(t, *a, **kw)
            os.fspath(t).endswith("/run.json") and seen.append(Path(t).parent.name)
            path is not None and os.fspath(t) == os.fspath(path) and action(seen.count(Path(path).parent.name))
            return info
        with patch.object(os, "stat", intercept):
            yield seen

    def fail_on(self, owner, attr, path, exc=EIO):
        real = getattr(owner, attr)
        return patch.object(owner, attr, lambda t, *a, **kw: _boom(exc) if os.fspath(t) == os.fspath(path) else real(t, *a, **kw))

    def fail_second_stat(self, path):
        return self.on_stat(path, lambda n: _boom() if n >= 2 else None)


class DeliveryParsedSelection(Selection):
    def test_cold_unrelated_compact_branch_reuse_and_single_match_read(self):
        others = [self.receipt(f"other-{n:02}", repo=f"{self.root}/other-{n}")[1] for n in range(12)]
        self.receipt("ended", state="pass")
        (match_b, path_b), (match_a, path_a), (skip_dir, skip_path) = (
            self.receipt(n, state="running", pr=PR) for n in ("match-b", "match-a", "match-skip"))
        with self.on_stat() as statted:
            found, opened = self.traced(lambda: list(record.matching(self.want, exclude=skip_dir)))
        self.assertEqual(([d for d, _ in found], opened.count("match-a"), opened.count("match-b"), all(len(s["notes"]) == BULK for _, s in found),
                          "match-skip" in opened + statted, bool(parsed.kept(path_a, record._state)), bool(parsed.kept(path_b, record._state)),
                          parsed.kept(skip_path, record._named), all(parsed.kept(p, record._state) is None and set(parsed.kept(p, record._named)[1]) <= set(record._NAMED_FIELDS) for p in others)),
                         ([match_a, match_b], 1, 1, True, False, True, True, None, True))
        self.assertEqual(self.traced(lambda: record.branches(self.repo)), ({"ak/ended", "ak/match-a", "ak/match-b", "ak/match-skip"}, ["match-skip"]))
        with self.on_stat() as statted:
            self.assertEqual((*self.traced(lambda: list(record.matching(self.want, exclude="match-skip"))), len(statted), statted.count("other-00"), parsed.kept(others[0], record._state)), (found, [], 15, 1, None))
        fresh_dir, fresh_path = self.receipt("match-fresh", state="running", pr=PR)
        with patch.object(parsed, "FRESH", 10**9), patch.object(parsed.time, "time_ns", return_value=fresh_path.stat().st_ctime_ns):
            self.assertEqual((*self.traced(lambda: self.notes(lambda s: s.get("run_id") == "match-fresh", exclude=skip_dir)), parsed.kept(fresh_path, record._named), parsed.kept(fresh_path, record._state)), ([(fresh_dir, "x" * BULK)], ["match-fresh"], None, None))
        self.assertEqual((self.notes(lambda s: not s.get("notes"), name="match-fresh"), parsed.kept(fresh_path, record._state)), ([], None))

    def test_a_seats_runs_are_found_without_parsing_an_ended_one_again(self):
        mine = {"launched_session": "fix-api"}
        for ending in record.ENDED:
            self.receipt(f"ended-{ending}", state=ending, **mine)
        self.receipt("elsewhere", state="running", launched_session="tidy")
        live = [self.receipt(state, state=state, recovery_pending=True, **mine)[0] for state in ("error", "queued")]
        record.branches(self.repo)
        self.assertEqual(self.traced(lambda: transitions.seat_runs("fix-api")),
                         (live, ["elsewhere", "ended-error", "error", "queued"]))

    def test_recovery_checks_each_receipt_when_it_reaches_it_and_skips_finished_histories(self):
        for ending in record.ENDED:
            self.receipt(f"ended-{ending}", state=ending)
        self.receipt("a", state="queued")
        self.receipt("z", state="pass")
        record.branches(self.repo)
        seen, logs = [], []

        def dead(state, directory, now):
            seen.append((directory.name, state["state"]))
            if directory.name == "a":
                self.receipt("z", state="interrupted")

        with parses() as read, patch.object(watch, "dead_loop", dead):
            watch.resume_dead_loops(cfg={}, dry_run=True)
            self.assertEqual(seen, [("a", "queued"), ("z", "interrupted")])
            self.receipt("z", state="stalled")
            watch.recover_runs(cfg={}, dry_run=True, log=logs.append)
            self.assertEqual(logs, ["would notify the parking of z again"])
            self.receipt("z", state="waiting_login", waiting_for="fake")
            with patch.object(watch.worker, "auth_ok", return_value=(False, None)) as ask:
                watch.resume_waiting_login(dry_run=True)
                ask.assert_called_once_with("fake")
            self.assertEqual(read, ["a", "z", "z", "z"])

    def test_warm_reuse_and_transient_second_stat_failure(self):
        for warm in ("whole", "compact"):
            run_dir, path = self.receipt(f"warm-{warm}", forget=True, state="running", pr=PR, notes="payload")
            self.assertTrue(record.read_state(run_dir, shared=True) if warm == "whole" else f"ak/warm-{warm}" in record.branches(self.repo) and parsed.kept(path, record._state) is None)
            if warm == "compact":
                with self.fail_on(os, "stat", path):
                    self.assertEqual(self.notes(name=run_dir.name), [])
                self.assertIsNotNone(parsed.kept(path, record._named))
            with self.fail_second_stat(path) as statted:
                self.assertEqual((*self.traced(lambda: self.notes(name=run_dir.name)), statted.count(run_dir.name)),
                                 ([(run_dir, "payload")], [run_dir.name] * int(warm == "compact"), 1))
        (_, quiet), (_, stale) = self.receipt("quiet", state="pass"), self.receipt("stale", state="running", pr=PR)
        self.assertTrue({"ak/quiet", "ak/stale"} <= record.branches(self.repo))
        with self.fail_second_stat(quiet) as statted:
            self.assertEqual((*self.traced(lambda: self.notes(name="quiet")), statted.count("quiet"), parsed.kept(quiet, record._state)), ([], [], 1, None))
        self.assertEqual((self.receipt("stale", state="pass", pr="https://example.invalid/pr/9") and self.notes(name="stale"), parsed.kept(stale, record._state)), ([], None))

    def test_replacement_malformed_recovery_unreadable_and_missing(self):
        run_dir, path = self.receipt("swap", state="pass", notes="aaaa")
        self.assertEqual((self.notes(), parsed.kept(path, record._state)), ([], None))
        def swap(**fields):
            before = path.stat()
            self.assertEqual(self.receipt("swap", **fields)[1].stat().st_size, before.st_size)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        swap(state="running", pr=PR, notes="a")
        self.assertEqual(self.traced(self.notes), ([(run_dir, "a")], ["swap"]))
        swap(state="pass", notes="bbbb")
        held_dir, held_path = self.receipt("held", state="pass", notes="whole-held")
        held_state = record.read_state(held_dir, shared=True)
        self.assertEqual((*self.traced(self.notes), parsed.kept(held_path, record._state)[1] is held_state,
                          *self.traced(self.notes), parsed.kept(path, record._state)), ([], ["swap"], True, [], [], None))
        for mode, text in (("cold", '{"state": '), ("cold", "[]"), ("whole", '{"state": '), ("compact", '{"state": '), ("foreign", '{"state": ')):
            bad_dir, bad_path = self.receipt("bad", forget=True, state="running", pr=PR, notes="ok")
            (record.read_state(bad_dir, shared=True) if mode == "whole" else record.branches(self.repo)) if mode in ("whole", "compact") else None
            hook = (self.on_stat(bad_path, lambda n, t=text: n == 1 and (record.branches(self.repo), self.receipt("bad", raw=t)))
                    if mode == "foreign" else (self.receipt("bad", raw=text), nullcontext())[1])
            with hook:
                hits, opened = self.traced(self.notes)
            self.assertEqual((hits, opened.count("bad"), *self.traced(self.notes),
                              *(self.receipt("bad", state="running", pr=PR, notes="recovered") and self.traced(self.notes))),
                             ([], 2 if mode == "foreign" else 1, [], [], [(bad_dir, "recovered")], ["bad"]))
        rep_dir, rep_path = self.receipt("rep", raw='{"state": ')
        self.assertEqual((record.read_state(rep_dir, shared=True), self.receipt("rep", repo="other", state="running", pr=PR)[0], self.notes(name="rep"),
                          parsed.kept(rep_path, record._state), record.read_state(self.receipt("rep", raw='{"state": ', forget=True)[0], shared=True)), (None, rep_dir, [], None, None))
        with self.fail_second_stat(self.receipt("rep", state="running")[1]):
            self.assertIn("ak/rep", record.branches(self.repo))
        deep_dir, deep_path = self.receipt("deep", state="running", pr=PR, notes="deep-ok")
        with patch.object(record, "_parsed", side_effect=RecursionError):
            self.assertEqual((self.notes(name="deep"), parsed.kept(deep_path, record._named), parsed.kept(deep_path, record._state)), ([], None, None))
        self.assertEqual(self.notes(name="deep"), [(deep_dir, "deep-ok")])
        flaky_dir, flaky_path = self.receipt("flaky", state="running", pr=PR, notes="ok")
        for owner, attr, exc in ((Path, "open", EIO), (os, "stat", PermissionError("no"))):
            with self.fail_on(owner, attr, flaky_path, exc):
                self.assertEqual((self.forget(flaky_path), self.notes(name="flaky"))[1], [])
            self.assertEqual(self.notes(name="flaky"), [(flaky_dir, "ok")])
        self.assertEqual((self.receipt("flaky", b"\xff\xfe", forget=True) and self.notes(name="flaky"),
                          self.receipt("flaky", state="running", pr=PR, notes="utf8") and self.notes(name="flaky")), ([], [(flaky_dir, "utf8")]))
        for state, key, extra in (("pass", record._named, {}), ("running", record._state, {"pr": PR})):
            _, gone = self.receipt(f"gone-{state}", state=state, **extra)
            self.assertIsNotNone((self.notes(name=f"gone-{state}"), parsed.kept(gone, key))[1])
            gone.unlink()
            self.assertEqual((self.notes(name=f"gone-{state}"), parsed.kept(gone, key)), ([], None))

    def test_concurrent_races_stale_exclusions_and_descriptor_hits(self):
        run_dir, path = self.receipt("race", state="running", pr=PR, change="a", notes="A")
        real_parse, swapped, branches = record._parsed, [], lambda: record.branches(self.repo)
        with patch.object(record, "_parsed", lambda t: (not swapped and (swapped.append(True), self.receipt("race", state="running", pr=PR, change="b", notes="B"), self.assertEqual(record.read_state(run_dir, shared=True)["notes"], "B")), real_parse(t))[1]):
            self.assertEqual((self.notes(), parsed.kept(path, record._state)[1]["notes"]), ([(run_dir, "A")], "B"))
        self.assertEqual(self.traced(lambda: (record.read_state(run_dir, shared=True)["notes"], self.notes())), (("B", [(run_dir, "B")]), []))
        with self.on_stat(path, lambda n: n == 1 and branches()):
            hits, opened = self.traced(lambda: (self.forget(path), self.notes())[1])
        self.assertEqual((hits, opened.count("race"), parsed.kept(path, record._state)[1]["notes"]), ([(run_dir, "B")], 2, "B"))
        self.receipt("race", forget=True, state="running", pr=PR, change="prev", notes="P") and branches() and self.receipt("race", raw='{"state": ')
        want_b = lambda s: s.get("change") == "b"
        with patch.object(record, "_parsed", lambda t: (
                t == '{"state": ' and (self.receipt("race", state="running", pr=PR, change="b", notes="B2"),
                                       self.assertEqual(self.notes(want_b), [(run_dir, "B2")])), real_parse(t))[1]):
            self.assertEqual(self.notes(), [])
        with self.fail_on(Path, "open", path):
            self.assertEqual(self.notes(want_b), [(run_dir, "B2")])
        for peer in ("whole", "compact"):
            self.assertEqual((self.receipt("race", forget=True, state="pass", notes="old") and self.notes()), [])
            with self.on_stat(path, lambda n, p=peer: n == 1 and (self.receipt("race", state="running", pr=PR, notes="promoted"),
                                                                  record.read_state(run_dir, shared=True) if p == "whole" else branches())):
                self.assertEqual(self.notes(), [(run_dir, "promoted")])
        look = {"match": self.notes, "branches": branches}
        for delayed, peer in (("match", "branches"), ("match", "match"), ("branches", "match")):
            self.assertIn("ak/race", self.receipt("race", forget=True, state="pass", notes="keep") and branches())
            with self.on_stat(path, lambda n, p=peer: (look[p](), _boom()) if n == 1 else None):
                look[delayed]()
            with self.fail_on(Path, "open", path):
                self.assertIn("ak/race", branches())
        real_named, confirmed = record._named, []
        with patch.object(record, "_named", lambda s: (not confirmed and confirmed.append(record.read_state(run_dir, shared=True)), real_named(s))[1]):
            self.assertEqual((self.receipt("race", forget=True, state="pass", notes="hit") and self.notes(), parsed.kept(path, record._state)[1] is confirmed[0]), ([], True))
        swap, old, live = run_dir / "swap", self.root / "old.json", self.root / "live.json"
        point = lambda target: (swap.symlink_to(target), swap.replace(path))
        old.write_text(json.dumps({"repo": self.repo, "branch": "ak/old", "state": "pass"}))
        # The stat misses but the descriptor names the kept file again.
        live.write_text("{}")
        real_open = Path.open
        for hint in (False, True):
            self.forget(path), point(old)
            whole = {"state": "pass"} if hint else record.read_state(run_dir, shared=True)
            if hint:
                parsed.keep(path, record._state, parsed._stamp(path.stat()), whole)
            point(live)
            with patch.object(Path, "open", lambda t, *a, **kw: (t == path and point(old), real_open(t, *a, **kw))[1]):
                self.assertEqual(self.notes(), [])
            with self.fail_on(Path, "open", path):
                self.assertIs(record.read_state(run_dir, shared=True), whole)
        for live_state in ("pass", "running"):
            live.write_text(json.dumps({"repo": self.repo, "branch": "ak/live", "state": live_state, "pr": PR}))
            self.forget(path), point(live), self.assertEqual(branches(), {"ak/live"})
            before, _ = parsed.kept(path, record._named), point(old)
            with patch.object(record, "_parsed", lambda t: ((v := real_parse(t)) and v.get("branch") == "ak/old"
                                                            and (point(live), self.assertEqual(branches(), {"ak/live"})), v)[1]):
                self.assertEqual(self.notes(), [])
            with self.fail_on(Path, "open", path):
                self.assertEqual((branches(), parsed.kept(path, record._state), parsed.kept(path, record._named)[1] is before[1]), ({"ak/live"}, None, True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
