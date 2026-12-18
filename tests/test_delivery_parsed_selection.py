"""Selective cached run-record reads keep unrelated receipts compact and never lose live hits."""

from contextlib import contextmanager, nullcontext
import errno, json, os, sys, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox, parses
from agentkit import config, parsed, record

BULK, PR = 20_000, "https://example.invalid/pr/7"


class DeliveryParsedSelection(Sandbox):
    def setUp(self):
        super().setUp()
        for ctx in (patch.dict(parsed._KEPT, clear=True), patch.object(parsed, "FRESH", 0)):
            self.stack.enter_context(ctx)
        self.repo, self.want = str(self.root / "acme"), (
            lambda s: s.get("repo") == self.repo and s.get("pr") == PR and s.get("state") == "running")

    def receipt(self, name, raw=None, *, forget=False, **fields):
        directory = config.RUNS / name
        directory.mkdir(exist_ok=True)
        path, tmp = directory / "run.json", directory / "run.tmp"
        forget and self.forget(path)
        (tmp.write_bytes(raw) if isinstance(raw, bytes) else tmp.write_text(raw if raw is not None else json.dumps({
            "run_id": name, "repo": self.repo, "branch": f"ak/{name}", "change": "fix-api",
            "pr": "https://example.invalid/pr/1", "review_pr": None, "state": "pass", "notes": "x" * BULK, **fields})))
        tmp.replace(path)
        return directory, path

    def forget(self, path):
        for key in (record._state, record._named):
            parsed.forget(path, key)

    def notes(self, want=None, *, name=None, **kw):
        pred = want or self.want
        return [(d, s["notes"]) for d, s in record.matching(
            pred if name is None else lambda s: s.get("run_id") == name and pred(s), **kw)]

    @contextmanager
    def on_stat(self, path=None, action=None):
        real, seen = os.stat, []
        def intercept(target, *a, **kw):
            info = real(target, *a, **kw)
            os.fspath(target).endswith("/run.json") and seen.append(Path(target).parent.name)
            path is not None and os.fspath(target) == os.fspath(path) and action(seen.count(Path(path).parent.name))
            return info
        with patch.object(os, "stat", intercept):
            yield seen

    def fail_on(self, owner, attr, path, exc=OSError(errno.EIO, "io")):
        real = getattr(owner, attr)
        return patch.object(owner, attr, lambda t, *a, **kw: (_ for _ in ()).throw(exc)
                            if os.fspath(t) == os.fspath(path) else real(t, *a, **kw))

    def fail_second_stat(self, path):
        return self.on_stat(path, lambda n: (_ for _ in ()).throw(OSError(errno.EIO, "io")) if n >= 2 else None)

    def test_cold_unrelated_compact_branch_reuse_and_single_match_read(self):
        others = [self.receipt(f"other-{n:02}", repo=f"{self.root}/other-{n}")[1] for n in range(12)]
        self.receipt("ended", state="pass")
        (match_b, path_b), (match_a, path_a), (skip_dir, skip_path) = (
            self.receipt(n, state="running", pr=PR) for n in ("match-b", "match-a", "match-skip"))
        with parses() as opened, self.on_stat() as statted:
            found = list(record.matching(self.want, exclude=skip_dir))
        self.assertEqual(([d for d, _ in found], opened.count("match-a"), opened.count("match-b"),
                          all(len(s["notes"]) == BULK for _, s in found), "match-skip" in opened + statted,
                          bool(parsed.kept(path_a, record._state)), bool(parsed.kept(path_b, record._state)),
                          parsed.kept(skip_path, record._named),
                          all(parsed.kept(p, record._state) is None
                              and set(parsed.kept(p, record._named)[1]) <= set(record._NAMED_FIELDS) for p in others)),
                         ([match_a, match_b], 1, 1, True, False, True, True, None, True))
        with parses() as opened:
            self.assertEqual((record.branches(self.repo), opened),
                             ({"ak/ended", "ak/match-a", "ak/match-b", "ak/match-skip"}, ["match-skip"]))
        with parses() as opened, self.on_stat() as statted:
            self.assertEqual((list(record.matching(self.want, exclude="match-skip")), opened, len(statted),
                              statted.count("other-00"), parsed.kept(others[0], record._state)), (found, [], 15, 1, None))
        fresh_dir, fresh_path = self.receipt("match-fresh", state="running", pr=PR)
        with patch.object(parsed, "FRESH", 10**9), \
                patch.object(parsed.time, "time_ns", return_value=fresh_path.stat().st_ctime_ns), parses() as opened:
            self.assertEqual((self.notes(lambda s: s.get("run_id") == "match-fresh", exclude=skip_dir), opened,
                              parsed.kept(fresh_path, record._named), parsed.kept(fresh_path, record._state)),
                             ([(fresh_dir, "x" * BULK)], ["match-fresh"], None, None))
        self.assertEqual((self.notes(lambda s: not s.get("notes"), name="match-fresh"), parsed.kept(fresh_path, record._state)), ([], None))

    def test_warm_reuse_and_transient_second_stat_failure(self):
        for warm in ("whole", "compact"):
            run_dir, path = self.receipt(f"warm-{warm}", forget=True, state="running", pr=PR, notes="payload")
            self.assertTrue(record.read_state(run_dir, shared=True) if warm == "whole"
                            else f"ak/warm-{warm}" in record.branches(self.repo) and parsed.kept(path, record._state) is None)
            with self.fail_second_stat(path) as statted, parses() as opened:
                self.assertEqual((self.notes(name=run_dir.name), statted.count(run_dir.name), opened.count(run_dir.name)),
                                 ([(run_dir, "payload")], 1, int(warm == "compact")))
        _, quiet = self.receipt("quiet", state="pass")
        _, stale = self.receipt("stale", state="running", pr=PR)
        self.assertTrue({"ak/quiet", "ak/stale"} <= record.branches(self.repo))
        with self.fail_second_stat(quiet) as statted, parses() as opened:
            self.assertEqual((self.notes(name="quiet"), statted.count("quiet"), opened.count("quiet"), parsed.kept(quiet, record._state)), ([], 1, 0, None))
        self.receipt("stale", state="pass", pr="https://example.invalid/pr/9")
        self.assertEqual((self.notes(name="stale"), parsed.kept(stale, record._state)), ([], None))

    def test_replacement_malformed_recovery_unreadable_and_missing(self):
        run_dir, path = self.receipt("swap", state="pass", notes="aaaa")
        self.assertEqual((self.notes(), parsed.kept(path, record._state)), ([], None))
        def swap(**fields):
            before = path.stat()
            self.assertEqual(self.receipt("swap", **fields)[1].stat().st_size, before.st_size)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        swap(state="running", pr=PR, notes="a")
        with parses() as opened:
            self.assertEqual((self.notes(), opened), ([(run_dir, "a")], ["swap"]))
        swap(state="pass", notes="bbbb")
        held_dir, held_path = self.receipt("held", state="pass", notes="whole-held")
        held_state = record.read_state(held_dir, shared=True)
        with parses() as opened:
            self.assertEqual((self.notes(), opened, parsed.kept(held_path, record._state)[1] is held_state), ([], ["swap"], True))
        with parses() as opened:
            self.assertEqual((self.notes(), opened, parsed.kept(path, record._state)), ([], [], None))
        for mode, text in (("cold", '{"state": '), ("cold", "[]"), ("whole", '{"state": '), ("compact", '{"state": '), ("foreign", '{"state": ')):
            bad_dir, bad_path = self.receipt("bad", forget=True, state="running", pr=PR, notes="ok")
            if mode in ("whole", "compact"):
                record.read_state(bad_dir, shared=True) if mode == "whole" else record.branches(self.repo)
            hook = (self.on_stat(bad_path, lambda n, t=text: n == 1 and (record.branches(self.repo), self.receipt("bad", raw=t)))
                    if mode == "foreign" else (self.receipt("bad", raw=text), nullcontext())[1])
            with parses() as opened, hook:
                self.assertEqual((self.notes(), opened.count("bad")), ([], 2 if mode == "foreign" else 1))
            with parses() as opened:
                self.assertEqual((self.notes(), "bad" in opened), ([], False))
            self.receipt("bad", state="running", pr=PR, notes="recovered")
            with parses() as opened:
                self.assertEqual((self.notes(), opened.count("bad")), ([(bad_dir, "recovered")], 1))
        rep_dir, rep_path = self.receipt("rep", raw='{"state": ')
        self.assertEqual((record.read_state(rep_dir, shared=True), self.receipt("rep", repo="other", state="running", pr=PR)[0],
                          self.notes(name="rep"), parsed.kept(rep_path, record._state),
                          record.read_state(self.receipt("rep", raw='{"state": ', forget=True)[0], shared=True)),
                         (None, rep_dir, [], None, None))
        self.receipt("rep", state="running")
        with self.fail_second_stat(rep_path):
            self.assertIn("ak/rep", record.branches(self.repo))
        deep_dir, deep_path = self.receipt("deep", state="running", pr=PR, notes="deep-ok")
        with patch.object(record, "_parsed", side_effect=RecursionError):
            self.assertEqual((self.notes(name="deep"), parsed.kept(deep_path, record._named), parsed.kept(deep_path, record._state)), ([], None, None))
        self.assertEqual(self.notes(name="deep"), [(deep_dir, "deep-ok")])
        flaky_dir, flaky_path = self.receipt("flaky", state="running", pr=PR, notes="ok")
        for owner, attr, exc in ((Path, "open", OSError(errno.EIO, "io")), (os, "stat", PermissionError("no"))):
            with self.fail_on(owner, attr, flaky_path, exc):
                self.assertEqual((self.forget(flaky_path), self.notes(name="flaky"))[1], [])
            self.assertEqual(self.notes(name="flaky"), [(flaky_dir, "ok")])
        self.receipt("flaky", b"\xff\xfe", forget=True)
        self.assertEqual((self.notes(name="flaky"), self.receipt("flaky", state="running", pr=PR, notes="utf8")[0],
                          self.notes(name="flaky")), ([], flaky_dir, [(flaky_dir, "utf8")]))
        for state, key, extra in (("pass", record._named, {}), ("running", record._state, {"pr": PR})):
            _, gone = self.receipt(f"gone-{state}", state=state, **extra)
            self.assertEqual((self.notes(name=f"gone-{state}") is not None, parsed.kept(gone, key) is not None), (True, True))
            gone.unlink()
            self.assertEqual((self.notes(name=f"gone-{state}"), parsed.kept(gone, key)), ([], None))

    def test_concurrent_races_stale_exclusions_and_move_guards(self):
        run_dir, path = self.receipt("race", state="running", pr=PR, change="a", notes="A")
        real_parse, swapped = record._parsed, []
        with patch.object(record, "_parsed", lambda t: (
                not swapped and (swapped.append(True), self.receipt("race", state="running", pr=PR, change="b", notes="B"),
                                 self.assertEqual(record.read_state(run_dir, shared=True)["notes"], "B")), real_parse(t))[1]):
            self.assertEqual((self.notes(), parsed.kept(path, record._state)[1]["notes"]), ([(run_dir, "A")], "B"))
        with parses() as opened:
            self.assertEqual((record.read_state(run_dir, shared=True)["notes"], self.notes(), opened), ("B", [(run_dir, "B")], []))
        with self.on_stat(path, lambda n: n == 1 and record.branches(self.repo)), parses() as opened:
            self.assertEqual((self.forget(path), self.notes(), opened.count("race"), parsed.kept(path, record._state)[1]["notes"]), (None, [(run_dir, "B")], 2, "B"))
        self.receipt("race", forget=True, state="running", pr=PR, change="prev", notes="P")
        record.branches(self.repo)
        self.receipt("race", raw='{"state": ')
        want_b = lambda s: s.get("change") == "b"
        with patch.object(record, "_parsed", lambda t: (
                t == '{"state": ' and (self.receipt("race", state="running", pr=PR, change="b", notes="B2"),
                                       self.assertEqual(self.notes(want_b), [(run_dir, "B2")])), real_parse(t))[1]):
            self.assertEqual(self.notes(), [])
        with self.fail_on(Path, "open", path):
            self.assertEqual(self.notes(want_b), [(run_dir, "B2")])
        for peer in ("whole", "compact"):
            self.receipt("race", forget=True, state="pass", notes="old")
            self.assertEqual(self.notes(), [])
            with self.on_stat(path, lambda n, p=peer: n == 1 and (
                    self.receipt("race", state="running", pr=PR, notes="promoted"),
                    record.read_state(run_dir, shared=True) if p == "whole" else record.branches(self.repo))):
                self.assertEqual(self.notes(), [(run_dir, "promoted")])
        look = {"match": self.notes, "branches": lambda: record.branches(self.repo)}
        for delayed, peer in (("match", "branches"), ("match", "match"), ("branches", "match")):
            self.receipt("race", forget=True, state="pass", notes="keep")
            self.assertIn("ak/race", record.branches(self.repo))
            with self.on_stat(path, lambda n, p=peer: (look[p](), (_ for _ in ()).throw(OSError(errno.EIO, "eio"))) if n == 1 else None):
                look[delayed]()
            with self.fail_on(Path, "open", path):
                self.assertIn("ak/race", record.branches(self.repo))
        self.receipt("race", forget=True, state="pass", notes="hit")
        real_named, confirmed = record._named, []
        with patch.object(record, "_named", lambda s: (not confirmed and confirmed.append(record.read_state(run_dir, shared=True)), real_named(s))[1]):
            self.assertEqual((self.notes(), parsed.kept(path, record._state)[1] is confirmed[0]), ([], True))
        hinted = {"state": "pass"}
        self.forget(path)
        parsed.keep(path, record._state, parsed._stamp(path.stat()), hinted)
        self.assertEqual((parsed.move(path, record._state, hinted, record._named, {"state": "pass"}), parsed.kept(path, record._state)[1] is hinted), (False, True))
        link, swap = run_dir / "run.json", run_dir / "swap"
        old, live = self.root / "old.json", self.root / "live.json"
        point = lambda target: (swap.symlink_to(target), swap.replace(link))
        for live_state in ("pass", "running"):
            self.forget(link)
            old.write_text(json.dumps({"repo": self.repo, "branch": "ak/old", "state": "pass"}))
            live.write_text(json.dumps({"repo": self.repo, "branch": "ak/live", "state": live_state, "pr": PR}))
            point(live)
            self.assertEqual(record.branches(self.repo), {"ak/live"})
            before = parsed.kept(link, record._named)
            point(old)
            def confirm_live(text):
                value = real_parse(text)
                if value and value.get("branch") == "ak/old":
                    point(live)
                    self.assertEqual(record.branches(self.repo), {"ak/live"})
                return value
            with patch.object(record, "_parsed", confirm_live):
                self.assertEqual(self.notes(), [])
            with self.fail_on(Path, "open", link):
                self.assertEqual((record.branches(self.repo), parsed.kept(link, record._state),
                                  parsed.kept(link, record._named)[1] is before[1]), ({"ak/live"}, None, True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
