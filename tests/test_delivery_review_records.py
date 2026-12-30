"""Looking up earlier attempts on one change keeps whole records only for possible matches."""

import errno, os, sys, tracemalloc, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox, parses
from agentkit import config, parsed, record, transitions

URL, OTHER, UNRELATED, BULK = (
    "https://github.com/acme/widget/pull/7", "https://github.com/acme/widget/pull/8", 200, 50_000)


def complete_runs_on(*, pr=None, change=None, exclude=None):
    wanted = transitions.pr_key(pr)
    return [s for d in record.run_dirs() if (exclude is None or d.name != Path(exclude).name)
            and (s := record.read_state(d)) and (wanted in transitions.pr_keys(s)
            or (change is not None and transitions.change_of(s) == change))]


class DeliveryReviewRecords(Sandbox):
    def setUp(self):
        super().setUp()
        for ctx in (patch.dict(parsed._KEPT, clear=True), patch.object(parsed, "FRESH", 0)):
            self.stack.enter_context(ctx)
        self.repo = self.root / "acme"
        self.repo.mkdir()

    def receipt(self, name, rounds=0, *, state="fail", branch=None, repo=None, **extra):
        directory = config.RUNS / name
        directory.mkdir(parents=True, exist_ok=True)
        record.save_state(directory, {
            "run_id": name, "state": state, "repo": str(repo or self.repo), "branch": branch or f"ak/{name}",
            "round_summaries": [{"round": n, "verdict": "FAIL", "summary": ""} for n in range(1, rounds + 1)], **extra})
        return directory / "run.json"

    def ids(self, **q): return [s["run_id"] for s in transitions.runs_on(**q)]
    def budget(self, **q): return transitions.round_budget(3, 3, what="PR #7", **q)
    def whole_names(self): return [d.name for d in record.run_dirs() if parsed.kept(d / "run.json", record._state)]

    def assert_matches_complete(self, **q):
        self.assertEqual(list(transitions.runs_on(**q)), complete_runs_on(**q))
        with patch.object(transitions, "runs_on", complete_runs_on):
            expected = (self.budget(**q), self.budget(reserved=False, **q),
                        transitions.change_reviewed(pr=q.get("pr"), change=q.get("change")))
        self.assertEqual((self.budget(**q), self.budget(reserved=False, **q),
                          transitions.change_reviewed(pr=q.get("pr"), change=q.get("change"))), expected)

    def test_matches_complete_read_across_keys_edits_errors_and_spelling(self):
        first = "20260101-0100-first"
        self.receipt(first, 1, branch="ak/first", review_pr="https://github.com/Acme/Widget/pull/7/")
        active = self.receipt("20260101-0200-active", 0, state="running", pr=" " + URL,
                              change=first, step="executor", step_round=1)
        inherited = self.receipt("20260101-0300-child", 1, change=first)
        self.receipt("20260101-0400-other", 3, pr=OTHER, review_pr=OTHER)
        for name, raw in (("20260101-0050-bad", b"\xff\xfe"), ("20260101-0060-torn", b'{"pr": "bad", '), ("20260101-0070-null", b"null")):
            (config.RUNS / name).mkdir()
            (config.RUNS / name / "run.json").write_bytes(raw)
        for q in ({"pr": URL}, {"pr": "https://github.com/ACME/widget/pull/7/"}, {"pr": "  https://github.com/Acme/WIDGET/pull/7  "},
                  {"change": first}, {"change": "20260101-0300-child"}, {"pr": URL, "change": first},
                  {"pr": "not-a-pr", "change": first}, {"pr": URL, "change": first, "exclude": active.parent},
                  {"pr": URL, "exclude": str(active.parent)}, {"pr": OTHER}, {"pr": "not-a-pr"}, {}):
            self.assert_matches_complete(**q)
        self.assertEqual((self.budget(pr=URL, change=first), transitions.change_reviewed(pr=URL)),
                         ((0, "3 review rounds spent on PR #7 across 3 runs: 3 per pull request is the budget; split or redesign it"), True))
        active_state = record.read_state(active.parent)
        with patch.object(transitions, "runs_on", complete_runs_on):
            want_cap = (transitions.change_budget(active_state, active.parent, 3), transitions.lineage_cap(active_state, active.parent))
        self.assertEqual((transitions.change_budget(active_state, active.parent, 3), transitions.lineage_cap(active_state, active.parent)), want_cap)
        retry, real_open = self.receipt("20260101-0500-retry", 1, pr=URL), Path.open
        with patch.object(Path, "open", lambda p, *a, **k: (_ for _ in ()).throw(OSError(errno.EIO, "eio")) if p == retry else real_open(p, *a, **k)):
            self.assertEqual(self.ids(pr=URL), [first, "20260101-0200-active"])
        self.assert_matches_complete(pr=URL)
        retry.unlink()
        self.assertEqual((list(transitions.runs_on(pr=URL)), parsed.kept(retry, record._state)), (complete_runs_on(pr=URL), None))
        self.assert_matches_complete(pr=URL)
        inherited.parent.rename(config.RUNS / "20260101-0350-renamed")
        self.receipt("20260101-0600-added", 1, change=first)
        self.assert_matches_complete(pr=URL, change=first)
        self.assertIsNone(parsed.kept(retry, record._state))

    def test_a_saved_stop_needs_no_search_for_more_review_rounds(self):
        state = dict(run_id="retry", state="fail", change="first", worktree=str(self.repo),
                     rounds=2, policy={"review_rounds": 4})
        stop, again = {"rescope": "split this task"}, {"rescope": None}
        with patch.object(record, "matching", side_effect=AssertionError):
            for limit in (0, 1, 2, "0x2"):
                with self.subTest(limit=limit):
                    spent = dict(state, policy={"review_rounds": limit}, round_summaries=[again, again])
                    self.assertEqual(transitions.continue_line(spent), "")
            self.assertEqual(transitions.continue_line(dict(state, round_summaries=[again, stop])), "")

        # A later round can supersede a stop. A sibling may have spent the balance since.
        state["round_summaries"] = [stop, again]
        self.receipt("first", 1)
        self.assertEqual(transitions.continue_line(state), "continue: ak run resume retry --rounds 3")
        self.receipt("first", 2)
        self.assertEqual(transitions.continue_line(state), "")

    def test_change_lookup_does_not_read_every_pull_request(self):
        self.receipt("first", pr=URL)
        self.receipt("inherited", 1, change="first", review_pr=OTHER)
        self.receipt("unrelated", review_pr=URL)
        with patch.object(transitions, "pr_keys", side_effect=AssertionError):
            self.assertEqual(self.ids(change="first"), ["first", "inherited"])
            self.assertTrue(transitions.change_reviewed(change="first"))
            self.assertFalse(transitions.change_reviewed(pr="invalid", change="later"))
        self.assertEqual(self.ids(pr=URL, change="first"), ["first", "inherited", "unrelated"])

    def test_cold_lookup_retains_no_unrelated_whole_receipts_and_shares_compact_with_branches(self):
        for n in range(UNRELATED):
            self.receipt(f"other-{n:03}", 1, pr=f"https://github.com/acme/widget/pull/{100 + n}", repo=self.root / f"other-{n}", notes="x" * BULK)
        self.receipt("match-a", 1, pr=URL, notes="m" * 200)
        self.receipt("match-b", 1, review_pr=URL + "/", notes="m" * 200)
        text = sum((d / "run.json").stat().st_size for d in record.run_dirs())
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        with parses() as names:
            found, got = list(transitions.runs_on(pr=URL)), self.budget(pr=URL)
        current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        self.assertEqual((found, got, len(names), names.count("match-a"), names.count("match-b"), self.whole_names()),
                         (complete_runs_on(pr=URL), (1, None), UNRELATED + 2, 1, 1, ["match-a", "match-b"]))
        self.assertTrue(all(s["notes"] == "m" * 200 for s in found) and max(current, peak) < text / 10)
        for d in record.run_dirs():
            p = d / "run.json"
            if d.name.startswith("other-"):
                kept = parsed.kept(p, record._named)
                self.assertIsNotNone(kept)
                self.assertIsNone(parsed.kept(p, record._state))
                self.assertTrue(set(kept[1]) <= set(record._NAMED_FIELDS) and "notes" not in kept[1])
            else:
                kept = parsed.kept(p, record._state)
                self.assertIsNotNone(kept)
                self.assertEqual(kept[1]["notes"], "m" * 200)
        locked = []
        list(record.matching(lambda s: locked.append(parsed._LOCK.locked()) or s.get("pr") == URL))
        self.assertTrue(locked and not any(locked))
        for call, expected in ((lambda: self.budget(pr=URL), (1, None)), (lambda: record.branches(self.repo), {"ak/match-a", "ak/match-b"})):
            with parses() as names:
                self.assertEqual((call(), names, self.whole_names()), (expected, [], ["match-a", "match-b"]))
        parsed._KEPT.clear()
        self.assertEqual((record.branches(self.repo), self.whole_names()), ({"ak/match-a", "ak/match-b"}, []))
        with parses() as names:
            self.assertEqual((self.ids(pr=URL), names, self.whole_names()), (["match-a", "match-b"], ["match-a", "match-b"], ["match-a", "match-b"]))

    def test_same_size_replacement_one_stat_and_freshness(self):
        path = self.receipt("20260101-0100-swap", 1, pr=OTHER)
        self.assertEqual((self.ids(pr=URL), self.whole_names()), ([], []))
        for replacement, expected_ids, expected_budget in ((URL, ["20260101-0100-swap"], (2, None)), (OTHER, [], (3, None))):
            before = path.stat()
            self.receipt("20260101-0100-swap", 1, pr=replacement)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            self.assertEqual((path.stat().st_size, self.ids(pr=URL), self.budget(pr=URL)), (before.st_size, expected_ids, expected_budget))
        self.assertIsNone(parsed.kept(path, record._state))
        self.receipt("20260101-0100-swap", 2, pr=URL)
        self.assertIsNotNone(record.read_state(path.parent, shared=True))
        real_stat, seen = os.stat, []
        with patch.object(os, "stat", lambda t, *a, **k: (_ for _ in ()).throw(OSError(errno.EIO, "2nd"))
                          if Path(t) == path and (seen.append(1) or len(seen) > 1) else real_stat(t, *a, **k)), parses() as names:
            self.assertEqual((self.budget(pr=URL), len(seen), names), ((1, None), 1, []))
        parsed._KEPT.clear()
        with patch.object(parsed, "FRESH", 10**9), patch.object(parsed.time, "time_ns", return_value=path.stat().st_ctime_ns):
            self.assertEqual((self.ids(pr=URL), parsed.kept(path, record._state), self.ids(pr=OTHER), parsed.kept(path, record._named)),
                             (["20260101-0100-swap"], None, [], None))

    def test_concurrency_obsolete_payload_and_transient_branch_errors(self):
        path = self.receipt("20260101-0100-race", 1, pr=OTHER, branch="ak/fix-api")
        real_open, real_stat, newer, seen = Path.open, os.stat, [], []
        promote = lambda: self.receipt("20260101-0100-race", 2, pr=URL, branch="ak/fix-api")
        fail_open = lambda p: patch.object(Path, "open", lambda t, *a, **k:
                (_ for _ in ()).throw(OSError(errno.EIO, "eio")) if t == p else real_open(t, *a, **k))
        with patch.object(Path, "open", lambda t, *a, **k: (s := real_open(t, *a, **k),
                t == path and not seen and not seen.append(1) and (promote(), newer.extend(transitions.runs_on(pr=URL))))[0]):
            self.assertEqual(list(transitions.runs_on(pr=URL)), [])
        with parses() as names:
            self.assertEqual((parsed.current(path, record._state) is newer[0], self.budget(pr=URL), names), (True, (1, None), []))
        parsed._KEPT.clear()
        self.receipt("20260101-0100-race", 1, pr=OTHER, branch="ak/fix-api")
        self.assertEqual(record.branches(self.repo), {"ak/fix-api"})
        with patch.object(os, "stat", lambda t, *a, **k: (i := real_stat(t, *a, **k),
                Path(t) == path and len(seen) == 1 and not seen.append(2) and (promote(), record.read_state(path.parent, shared=True)))[0]):
            self.assertEqual((self.budget(pr=URL), len(seen)), ((1, None), 2))
        with patch.object(os, "stat", lambda t, *a, **k: (_ for _ in ()).throw(OSError(errno.EIO, "eio"))
                if Path(t) == path and len(seen) == 2 and not seen.append(3) else real_stat(t, *a, **k)):
            self.assertEqual((record.branches(self.repo), len(seen)), ({"ak/fix-api"}, 3))
        parsed._KEPT.clear()
        with patch.object(record, "_parsed", side_effect=RecursionError("deep")):
            self.assertEqual(record.branches(self.repo), set())
        self.assertEqual((parsed.kept(path, record._named), self.budget(pr=URL)), (None, (1, None)))
        for bf in (False, True):
            p = self.receipt(f"20260101-0200-{bf}", 2, pr=URL, notes="x" * BULK)
            self.assertEqual(self.ids(pr=URL), ["20260101-0100-race", p.parent.name])
            self.receipt(p.parent.name, 0, pr=OTHER, notes="short")
            bf and self.assertIn(f"ak/{p.parent.name}", record.branches(self.repo))
            self.assertEqual((self.ids(pr=URL), parsed.kept(p, record._state)), (["20260101-0100-race"], None))
        for mode in ("full", "review", "branch"):
            parsed._KEPT.clear()
            self.receipt("20260101-0100-race", 0, pr=OTHER, branch="ak/old")
            orig = record.branches(self.repo) if mode == "branch" else record.read_state(path.parent, shared=True)
            step = []
            with patch.object(os, "stat", lambda t, *a, **k: (Path(t) == path and not step and not step.append(1) and (
                    self.budget(pr=URL) if mode == "branch" else self.assertIs(record.read_state(path.parent, shared=True), orig),
                    self.receipt("20260101-0100-race", 0 if mode == "branch" else 2, pr=OTHER if mode == "branch" else URL, branch="ak/new")), real_stat(t, *a, **k))[1]):
                record.branches(self.repo) if mode == "branch" else (record.read_state(path.parent, shared=True) if mode == "full" else self.budget(pr=URL))
            with fail_open(path):
                self.assertEqual(record.branches(self.repo) if mode == "branch" else self.budget(pr=URL),
                                 {"ak/new", "ak/20260101-0200-False", "ak/20260101-0200-True"} if mode == "branch" else (1, None))
        d, u9 = config.RUNS / "20260101-0300-link", "https://github.com/acme/widget/pull/9"
        d.mkdir()
        link, alt, mat = (d / n for n in ("run.json", "alt.json", "mat.json"))
        alt.write_text('{"run_id":"link","state":"fail","pr":"' + OTHER + '","repo":"' + str(self.repo) + '","branch":"ak/l"}')
        mat.write_text('{"run_id":"link","state":"fail","pr":"' + u9 + '","round_summaries":[{},{}]}')
        point = lambda t: (d / "x.link").symlink_to(t) or (d / "x.link").replace(link)
        for warm in (True, False):
            parsed._KEPT.clear()
            warm and (point(alt), record.branches(self.repo))
            point(mat)
            whole, hit = record.read_state(d, shared=True), []
            point(alt)
            back = lambda: (hit.append(False), point(mat), hit.__setitem__(0, record.read_state(d, shared=True) is whole))
            hook = (patch.object(os, "stat", lambda t, *a, **k: (r := real_stat(t, *a, **k), Path(t) == link and not hit and back())[0]) if warm
                    else patch.object(Path, "open", lambda t, *a, **k: (s := real_open(t, *a, **k), t == link and not hit and back())[0]))
            with hook, patch.object(parsed, "FRESH", 0 if warm else 10**9), patch.object(parsed.time, "time_ns", return_value=alt.stat().st_ctime_ns):
                self.budget(pr=u9)
            with fail_open(link):
                self.assertEqual((hit, self.budget(pr=u9)), ([True], (1, None)))
        look = {"review": lambda: self.budget(pr=u9), "branches": lambda: record.branches(self.repo)}
        for delayed, peer in (("review", "branches"), ("review", "review"), ("branches", "review")):
            parsed._KEPT.clear()
            point(alt)
            done = []
            self.assertIn("ak/l", record.branches(self.repo))
            with patch.object(os, "stat", lambda t, *a, **k: (done.append(1), look[peer](), (_ for _ in ()).throw(OSError(errno.EIO, "eio")))
                    if Path(t) == link and not done else real_stat(t, *a, **k)):
                look[delayed]()
            with fail_open(link):
                self.assertIn("ak/l", record.branches(self.repo))


if __name__ == "__main__":
    unittest.main(verbosity=2)
