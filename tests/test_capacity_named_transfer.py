"""A fresh controller reuses only confirmed names of unchanged finished runs."""

import hashlib, json, os, resource, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import parses
from agentkit import config, gate, history, orch, parsed, record

ROOMY = {"free_mb": 64000, "mem_total_mb": 128000, "cpus": 32, "load": 1}
BASE = ["active", "broken"]
REPO = "acme/" + "component/" * 75 + "widgets-🌱"


def probe(mode, extra_mb):
    parsed.FRESH = 0
    if extra_mb:
        vm = int(Path("/proc/self/statm").read_text().split()[0]) * resource.getpagesize()
        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        resource.setrlimit(resource.RLIMIT_AS, (vm + (extra_mb << 20), hard))
    with parses() as opened:
        if mode == "admit":
            me = dict(run_id="me", state="queued", slot_waiting=True, queued_at=0, launched_session="acme")
            with patch.object(history, "recent_peak_rss_mb", return_value=2048), \
                    patch.object(history, "peaks_so_far", return_value={}), gate.admission(), parses() as under:
                result = [gate.slot_counts(me), [s["run_id"] for s in gate._holders(me)],
                          gate.claim_slot(me, 2, readings=ROOMY), under]
        else:
            result = sorted(record.branches(REPO))
    whole = sorted(Path(p).parent.name for p, fn in parsed._KEPT if fn is record._state)
    print(json.dumps([opened, whole, result]))


class NamedTransfer(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())) / os.fsdecode(b"home-\xfe")
        self.enterContext(patch.object(config, "HOME", home / ".agentkit"))
        self.enterContext(patch.object(parsed, "FRESH", 0))
        self.enterContext(patch.dict(parsed._KEPT, clear=True))
        self.env = dict(os.environ, HOME=str(home), AGENTKIT_SESSION="", AK_RUN_DEPTH="0")
        for key in ("AK_MAX_RUNS", "AK_MIN_FREE_MB", "AK_MAX_LOAD"):
            self.env.pop(key, None)
        config.RUNS.mkdir(parents=True)
        self.hint = config.TMP / record._NAMED_HINT_FILE
        self.names = {}
        self.put("active", state="running")
        self.put("broken").write_text("{")
        del self.names["broken"]

    def put(self, name, branch=None, state="pass", **fields):
        path = config.RUNS / name / "run.json"
        path.parent.mkdir(exist_ok=True)
        self.names[name] = branch or "ak/" + name
        owner = record.process_owner() if state == "running" else {}
        path.write_text(json.dumps(dict(run_id=name, repo=REPO, branch=self.names[name],
                                        state=state, notes="private", **owner, **fields)))
        return path

    def seed(self, count):
        for i in range(count - 1):
            self.put(str(i), state=record.ENDED[i % len(record.ENDED)])
        self.put(os.fsdecode(b"byte-\xff"))
        self.check("admit", [*self.names, "broken"])

    def check(self, mode, opened, holders=("active",), extra_mb=0):
        args = [sys.executable, __file__, "--probe", mode, str(extra_mb)]
        got = json.loads(subprocess.check_output(args, env=self.env))
        if mode == "admit":
            want = [[len(holders), 0, []], sorted(holders), len(holders) < 2, []]
            self.assertEqual(got, [sorted(opened), sorted(holders), want])
        else:
            self.assertEqual(got, [sorted(opened), [], sorted(self.names.values())])

    def test_fresh_controllers_share_repeated_names(self):
        url = "https://github.com/acme/widget/pull/42"
        self.put("original")
        for name in ("first", "second"):
            self.put(name, "release/maintenance", change="original", pr=url, review_pr=url)
        self.seed(len(record.ENDED) * 2 + 1)
        entries = record._read_named_hints(self.hint, os.path.realpath(config.RUNS))
        self.assertEqual(set(entries), self.names.keys() - {"active"})
        first, second = entries["first"][1], entries["second"][1]
        for key in ("branch", "change", "pr", "review_pr"):
            self.assertIs(first[key], second[key])
        self.assertIs(first["change"], entries["original"][1]["run_id"])
        self.assertIs(first["pr"], first["review_pr"])
        self.assertIs(entries["0"][1]["state"], entries[str(len(record.ENDED))][1]["state"])
        for name, (stamp, value) in entries.items():
            self.assertIs(name, value["run_id"])
            self.assertIs(value["repo"], entries["0"][1]["repo"])
            if stamp[2] == stamp[3]:
                self.assertIs(stamp[2], stamp[3])

        self.hint.unlink()
        record.branches(REPO)
        first, second = (parsed.kept(config.RUNS / name / "run.json", record._named)[1]
                         for name in ("first", "second"))
        for key in ("repo", "state", "branch", "change", "pr", "review_pr"):
            self.assertIs(first[key], second[key])

    def test_fresh_admission_and_branches(self):
        self.seed(7790)
        entries = json.loads(self.hint.read_bytes().partition(b"\n")[2])["entries"]
        self.assertEqual(set(entries), self.names.keys() - {"active"})
        self.assertTrue(all("notes" not in value for _, value in entries.values()))
        self.check("admit", BASE)
        # A separate wide string for each copy of REPO would alone exceed this budget.
        self.check("branches", BASE, extra_mb=22)

        path = config.RUNS / "0/run.json"
        before = path.stat()
        self.put("0", "ak/x")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = path.stat()
        self.assertEqual((after.st_ino, after.st_size, after.st_mtime_ns),
                         (before.st_ino, before.st_size, before.st_mtime_ns))
        self.assertNotEqual(after.st_ctime_ns, before.st_ctime_ns)
        replacement = config.RUNS / "1/run.json"
        before = replacement.stat()
        replacement.replace(replacement.with_suffix(".old"))
        self.put("1", "ak/y", record.ENDED[1])
        os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.put("2", "ak/revived", "running")
        self.put("new")
        self.put("live", state="running")
        opened = [*BASE, "0", "1", "2", "new", "live"]
        self.check("branches", opened)
        self.check("admit", opened, ["active", "2", "live"])

    def test_refresh_and_optional_cache(self):
        self.seed(16)
        older = self.hint.read_bytes()
        self.check("branches", BASE, extra_mb=8)
        self.put("a")
        self.check("admit", [*BASE, "a"])
        self.assertEqual(self.hint.read_bytes(), older)
        for name in "bcde":
            self.put(name)
        self.check("admit", [*BASE, *"abcde"])
        self.check("admit", BASE)
        self.hint.write_bytes(older)
        self.check("branches", [*BASE, *"abcde"])

        cold = [*self.names, "broken"]
        body = json.loads(older.partition(b"\n")[2])
        broken = {**body["entries"], "0": [[], {}]}
        stamp, state = body["entries"]["0"]
        extra = {**body["entries"], "0": [stamp, dict(state, notes="unrelated")]}
        retry = {**body["entries"], "0": [stamp, dict(state, error_retry_at=["history"])]}
        # A stale archive can fit in memory as bytes but exhaust it during decoding.
        stale = {name: [stamp, dict(state, repo="acme", run_id=name, branch="ak/" + name, pr=None)]
                 for name in (f"old-{i}" for i in range(14000))}
        for change in ({"runs": "other"}, {"fields": ["state"]}, {"entries": broken},
                       {"entries": extra}, {"entries": retry}, {"entries": stale}):
            payload = json.dumps({**body, **change}).encode()
            self.hint.write_bytes(hashlib.sha256(payload).hexdigest().encode() + b"\n" + payload)
            self.check("branches", cold, extra_mb=8)
        self.hint.write_bytes(older.replace(b"ak/0", b"ak/x"))
        self.check("admit", cold)
        self.check("branches", BASE)
        with self.hint.open("wb") as file:
            file.truncate(128 << 20)
        self.check("branches", cold, extra_mb=8)
        self.hint.unlink()
        self.hint.mkdir()
        self.check("admit", cold)

    def test_limit_applies_before_read_and_follows_open_descriptor(self):
        config.TMP.mkdir()
        with self.hint.open("w+b") as file, patch.object(config, "open_regular", return_value=file):
            file.truncate(64 << 20)
            self.hint.unlink()
            self.hint.write_bytes(b"small")
            with patch.object(file, "read", side_effect=AssertionError):
                record._named_paths()

    def test_removed_runs_count_toward_refresh_without_entering_the_cache(self):
        self.seed(2)
        gone = config.RUNS / "0"
        gone.rename(config.TMP / "0")
        record.branches(REPO)
        self.assertIsNone(parsed.kept(gone / "run.json", record._named))
        record.prewarm_unended()
        entries = json.loads(self.hint.read_bytes().partition(b"\n")[2])["entries"]
        self.assertEqual(set(entries), self.names.keys() - {"active", "0"})

    def test_partial_listing_does_not_forget_restored_runs(self):
        self.seed(4)
        hidden = config.RUNS / "0"
        hidden.rename(config.TMP / "0")
        self.assertNotIn("ak/0", record.branches(REPO))
        with patch.object(record, "_read_named_hints", side_effect=AssertionError):
            record.unended()
        (config.TMP / "0").rename(hidden)
        with parses() as opened:
            self.assertIn("ak/0", record.branches(REPO))
        self.assertEqual(opened, [])

    def test_confirmed_only_and_once_before_lock(self):
        self.seed(4)
        path = config.RUNS / "0/run.json"
        local = record._read_named(path)
        record._named_paths()
        self.assertEqual(list(parsed.confirmed(record._named)), [str(path)])
        self.assertIs(parsed.kept(path, record._named)[1], local)
        # A failed scan must not replace the archive with just the one local confirmation.
        with patch.object(os, "scandir", side_effect=FileNotFoundError), gate.admission():
            pass
        self.check("branches", BASE)
        for name in "abc":
            self.put(name)
        replace = orch.replace_file

        def publish(path, data):
            self.assertFalse(parsed._LOCK.locked())
            return replace(path, data)

        with patch.object(orch, "replace_file", side_effect=publish) as write:
            with gate.admission():
                write.assert_called_once()
                self.put("late", state="running")
                self.assertEqual([s["run_id"] for _, s in record.unended()], ["active", "late"])
            for name in "defgh":
                self.put(name)
            with gate.admission():
                write.assert_called_once()

    def test_whole_reads_do_not_evict_names(self):
        self.seed(4)
        record.runs_now()
        with patch.object(orch, "replace_file", side_effect=AssertionError), gate.admission():
            pass
        self.check("branches", BASE)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--probe"]:
        probe(sys.argv[2], int(sys.argv[3]))
    else:
        unittest.main(verbosity=2)
