"""A fresh controller reuses only confirmed names of unchanged finished runs."""

import hashlib, json, os, resource, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import parses
from agentkit import config, gate, history, orch, parsed, record

ROOMY = {"free_mb": 7000, "mem_total_mb": 10000, "cpus": 32, "load": 1}
BASE = ["active", "broken"]


def probe(mode, extra_mb, repo="acme"):
    parsed.FRESH = 0
    if extra_mb:
        vm = int(Path("/proc/self/statm").read_text().split()[0]) * resource.getpagesize()
        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        resource.setrlimit(resource.RLIMIT_AS, (vm + (extra_mb << 20), hard))
    if mode == "restored":
        hidden, moved = config.RUNS / "run-0000", config.TMP / "run-0000"
        hidden.rename(moved)
        try:
            record.branches(repo)
        finally:
            moved.rename(hidden)
        path_open, denied = Path.open, hidden / "run.json"

        def open_receipt(path, *args, **kwargs):
            if path == denied:
                raise PermissionError("restored receipt cannot be opened")
            return path_open(path, *args, **kwargs)

        with patch.object(Path, "open", open_receipt), \
                patch.object(record, "_read_named_hints", side_effect=AssertionError):
            found = record.branches(repo)
        print(json.dumps([len(found), "ak/run-0000" in found]))
        return
    with parses() as opened:
        if mode == "admit":
            me = dict(run_id="me", state="queued", slot_waiting=True, queued_at=0, launched_session="acme")
            with patch.object(history, "recent_peak_rss_mb", return_value=2048), \
                    patch.object(history, "peaks_so_far", return_value={}), gate.admission(), parses() as under:
                result = [gate.slot_counts(me), [s["run_id"] for s in gate._holders(me)],
                          gate.claim_slot(me, readings=ROOMY), under]
        else:
            result = sorted(record.branches(repo))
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

    def put(self, name, branch=None, state="pass", repo="acme", **fields):
        path = config.RUNS / name / "run.json"
        path.parent.mkdir(exist_ok=True)
        self.names[name] = branch or "ak/" + name
        owner = record.process_owner() if state == "running" else {}
        path.write_text(json.dumps(dict(run_id=name, repo=repo, branch=self.names[name],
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

    def test_finished_records_share_key_storage(self):
        for i in range(64):
            self.put(f"000-{i}")
        expected = {}
        for i in range(64):
            name = f"entry-{i}"
            extra = {"followup": {"run": "entry-0"}} if i % 2 else {}
            self.put(name, pr=None, review_pr=None, **extra)
            expected[name] = dict(repo="acme", branch=self.names[name], run_id=name,
                                  pr=None, review_pr=None, state="pass", **extra)
        record.prewarm_unended()
        entries = record._read_named_hints(self.hint, os.path.realpath(config.RUNS))
        rows = [entries[name][1] for name in expected]
        self.assertEqual(len({id(row) for row in rows}), len(rows))
        for row, want in zip(rows, expected.values()):
            self.assertIs(type(row), dict)
            self.assertEqual(list(row.items()), list(want.items()))
        if sys.implementation.name == "cpython":
            self.assertLess(sum(map(sys.getsizeof, rows)), sum(map(sys.getsizeof, expected.values())))

    def test_followups_share_the_parent_name_and_device(self):
        self.put("original")
        for name in ("before", "after"):
            self.put(name, followup={"run": "original"})
        self.seed(1)
        entries = record._read_named_hints(self.hint, os.path.realpath(config.RUNS))
        stamp, parent = entries["original"]
        for name in ("before", "after"):
            child, value = entries[name]
            self.assertIs(value["followup"]["run"], parent["run_id"])
            self.assertIs(child[0], stamp[0])

    def test_deep_non_ascii_archive_under_tight_memory(self):
        for repo in ("acme/" + "component/" * 75 + "widgets-🌱",
                     "acme/" + "コンポーネント/" * 40 + "widgets-🌱"):
            self.hint.unlink(missing_ok=True)
            with patch.dict(parsed._KEPT, clear=True), patch.object(record, "_PRIMED_NAMED", set()):
                for i in range(7790):
                    self.put(f"run-{i:04}", state=record.ENDED[i % len(record.ENDED)], repo=repo)
                record.prewarm_unended()
            self.assertTrue(self.hint.is_file())
            for extra_mb in (22, 36):
                with self.subTest(repo_bytes=len(repo.encode()), extra_mb=extra_mb):
                    args = [sys.executable, __file__, "--probe", "restored", str(extra_mb), repo]
                    got = json.loads(subprocess.check_output(args, env=self.env))
                    self.assertEqual(got, [7790, True])

    def test_restored_run_keeps_its_archived_name(self):
        self.seed(10)
        hidden, aside = config.RUNS / "0", config.TMP / "0"
        for first in (record.prewarm_unended, lambda: record.branches("acme")):
            with patch.dict(parsed._KEPT, clear=True), patch.object(record, "_PRIMED_NAMED", set()):
                hidden.rename(aside)
                first()
                aside.rename(hidden)
                with patch.object(record, "_read_named_hints", side_effect=AssertionError), \
                        patch.object(Path, "open", side_effect=OSError):
                    self.assertEqual(record.branches("acme"), set(self.names.values()))

    def test_fresh_admission_and_branches(self):
        self.seed(7790)
        entries = json.loads(self.hint.read_bytes().partition(b"\n")[2])["entries"]
        self.assertEqual(set(entries), self.names.keys() - {"active"})
        self.assertTrue(all("notes" not in value for _, value in entries.values()))
        self.check("admit", BASE)
        self.check("branches", BASE)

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
        for encoding in ("ascii", "utf-8-sig", "utf-16", "utf-32"):    # each one json.loads reads
            payload = older.partition(b"\n")[2].decode().encode(encoding)
            self.hint.write_bytes(hashlib.sha256(payload).hexdigest().encode() + b"\n" + payload)
            self.check("branches", [*BASE, *"abcde"])

        cold = [*self.names, "broken"]
        body = json.loads(older.partition(b"\n")[2])
        broken = {**body["entries"], "0": [[], {}]}
        stamp, state = body["entries"]["0"]
        extra = {**body["entries"], "0": [stamp, dict(state, notes="unrelated")]}
        retry = {**body["entries"], "0": [stamp, dict(state, error_retry_at=["history"])]}
        unhashable = {**body["entries"], "0": [stamp, dict(state, state=[])]}
        for change in ({"runs": "other"}, {"fields": ["state"]}, {"entries": broken},
                       {"entries": extra}, {"entries": retry}, {"entries": unhashable}):
            payload = json.dumps({**body, **change}).encode()
            self.hint.write_bytes(hashlib.sha256(payload).hexdigest().encode() + b"\n" + payload)
            self.check("branches", cold)
        for bad_payload in (b"[]", older.partition(b"\n")[2] + b" trailing"):
            self.hint.write_bytes(hashlib.sha256(bad_payload).hexdigest().encode() + b"\n" + bad_payload)
            self.check("branches", cold)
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
                record._prime_named()

    def test_confirmed_only_and_once_before_lock(self):
        self.seed(4)
        path = config.RUNS / "0/run.json"
        local = record._read_named(path)
        record._prime_named()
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

    def test_refresh_reuses_confirmed_names_and_pairs(self):
        self.put("finished-run")
        self.put("other-run").parent.rename(config.RUNS / "renamed")
        self.put("whole-run")
        record.read_state(config.RUNS / "whole-run", shared=True)
        confirmed, compact = parsed.confirmed, {}

        def snapshot(reader):
            pairs = confirmed(reader)
            if reader is record._named:
                compact.update(pairs)
            return pairs

        with patch.object(parsed, "confirmed", snapshot), \
                patch.object(record, "_encode_named_hints", wraps=record._encode_named_hints) as encode:
            record.prewarm_unended()
        encode.assert_called_once()
        entries = encode.call_args.args[1]
        self.assertEqual(set(entries), {"finished-run", "renamed", "whole-run"})
        self.assertEqual(entries["renamed"][1]["run_id"], "other-run")
        self.assertNotIn("notes", entries["whole-run"][1])
        for name, pair in entries.items():
            if name != "renamed":
                self.assertIs(name, pair[1]["run_id"])
            if name != "whole-run":
                self.assertIs(pair, compact[str(config.RUNS / name / "run.json")])

    def test_refresh_encodes_records_in_batches(self):
        root = os.path.realpath(config.RUNS)
        orig_encode = json.JSONEncoder.encode

        def reference(entries):
            payload = json.dumps({"v": 1, "runs": root, "fields": record._NAMED_FIELDS, "entries": entries},
                                 separators=(",", ":")).encode("ascii")
            return hashlib.sha256(payload).hexdigest().encode("ascii") + b"\n" + payload

        def refresh_with_spy():
            encoded = []

            def spy(encoder, obj):
                encoded.append(obj)
                return orig_encode(encoder, obj)

            with patch.dict(parsed._KEPT, clear=True), patch.object(record, "_PRIMED_NAMED", set()), \
                    patch.dict(record._PENDING_NAMED, clear=True), \
                    patch.object(record, "_encode_named_hints", wraps=record._encode_named_hints) as helper, \
                    patch.object(json.JSONEncoder, "encode", spy):
                record.prewarm_unended()
            return encoded, helper

        # Multi-batch refresh with ASCII escapes, non-ASCII text and surrogateescaped names.
        for name, repo, branch in (
            (os.fsdecode(b"byte-\xff"), "acme/コンポーネント/widgets-🌱", 'ak/"q\\\n\t'),
            ('quoted-"\\name"', 'acme/with,comma:{brace}\\"line\n', "ak/special"),
            ("run-🌱", "acme/widgets", "ak/sprout"),
        ):
            self.put(name, branch=branch, repo=repo)
        for i in range(14):
            self.put(f"run-{i:02}", state=record.ENDED[i % len(record.ENDED)])

        encoded, helper = refresh_with_spy()
        helper.assert_called_once()
        captured = helper.call_args.args[1]
        published = self.hint.read_bytes()
        self.assertEqual(len(captured), 17)
        self.assertTrue(published.isascii())
        self.assertEqual(published, reference(captured))
        self.assertEqual(set(record._read_named_hints(self.hint, root)), set(captured))

        parents = [obj for obj in encoded if isinstance(obj, dict) and "entries" in obj]
        batches = [obj for obj in encoded if isinstance(obj, dict) and "entries" not in obj]
        self.assertEqual(len(parents), 1)
        self.assertEqual(parents[0]["entries"], {})
        self.assertGreater(len(batches), 1)
        self.assertTrue(all(0 < len(batch) < len(captured) for batch in batches))
        self.assertEqual([key for batch in batches for key in batch], list(captured))

        # Size boundary: exact fit (< _NAMED_LIMIT), exact reject (== _NAMED_LIMIT), and early stop.
        previous = reference({"prev": ([1, 2, 3, 4, 5], {"repo": "acme", "run_id": "prev", "state": "pass"})})
        self.hint.write_bytes(previous)
        with patch.object(record, "_NAMED_LIMIT", len(published) + 1):
            refresh_with_spy()
        self.assertEqual(self.hint.read_bytes(), published)

        self.hint.write_bytes(previous)
        with patch.object(record, "_NAMED_LIMIT", len(published)), \
                patch.object(orch, "replace_file", side_effect=AssertionError):
            refresh_with_spy()
        self.assertEqual(self.hint.read_bytes(), previous)

        tight = len(reference(batches[0])) + 1
        with patch.object(record, "_NAMED_LIMIT", tight), \
                patch.object(orch, "replace_file", side_effect=AssertionError):
            stopped, _ = refresh_with_spy()
        self.assertEqual(self.hint.read_bytes(), previous)
        self.assertLess(len(stopped), len(encoded))

        # Empty refresh after all finished runs are gone.
        self.hint.write_bytes(published)
        for name in list(self.names):
            if name != "active":
                for child in (config.RUNS / name).iterdir():
                    child.unlink()
                (config.RUNS / name).rmdir()
                del self.names[name]
        empty_encoded, _ = refresh_with_spy()
        empty_want = reference({})
        self.assertEqual(self.hint.read_bytes(), empty_want)
        self.assertEqual(record._read_named_hints(self.hint, root), {})
        self.assertEqual(len(empty_encoded), 1)
        self.assertEqual(empty_encoded[0]["entries"], {})

        with patch.object(record, "_NAMED_LIMIT", len(empty_want) + 1):
            self.assertEqual(record._encode_named_hints(root, {}), empty_want)
        with patch.object(record, "_NAMED_LIMIT", len(empty_want)):
            self.assertIsNone(record._encode_named_hints(root, captured))

        # Single large record: fits below limit, rejected at exact limit leaving previous file alone.
        self.put("huge", repo="acme/" + "segment/" * 2048)
        _, huge_helper = refresh_with_spy()
        huge_published = self.hint.read_bytes()
        huge_captured = huge_helper.call_args.args[1]
        self.assertEqual(set(huge_captured), {"huge"})
        self.assertEqual(huge_published, reference(huge_captured))
        self.assertEqual(set(record._read_named_hints(self.hint, root)), {"huge"})
        self.hint.write_bytes(empty_want)
        with patch.object(record, "_NAMED_LIMIT", len(huge_published)), \
                patch.object(orch, "replace_file", side_effect=AssertionError):
            refresh_with_spy()
        self.assertEqual(self.hint.read_bytes(), empty_want)

    def test_whole_reads_do_not_evict_names(self):
        self.seed(4)
        record.runs_now()
        with patch.object(orch, "replace_file", side_effect=AssertionError), gate.admission():
            pass
        self.check("branches", BASE)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--probe"]:
        probe(sys.argv[2], int(sys.argv[3]), *(sys.argv[4:5]))
    else:
        unittest.main(verbosity=2)
