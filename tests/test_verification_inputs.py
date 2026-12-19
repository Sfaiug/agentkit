"""A frozen verification checkout guards its original raw entries and modes; additions pass."""
import os, resource, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import record, verification_inputs as inputs


class VerificationInputs(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.p = p = self.base / "outer/checkout"
        for rel, data in ((".gitattributes", b"script text\n"), ("script", b"run\n"),
                          ("sub/blob", b"x" * 300_000)):
            (p / rel).parent.mkdir(parents=True, exist_ok=True)
            (p / rel).write_bytes(data)
        (p / "empty").mkdir()
        (p / "link").symlink_to("dangling")
        self.git("init", "-q", "--template=")
        self.git("add", "-A")
        (self.base / "outer").chmod(0o300)  # a parent its owner may pass through but not list
        self.addCleanup((self.base / "outer").chmod, 0o700)

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.p), *args], capture_output=True, check=True)

    def test_additions_pass_and_raw_changes_fail(self):
        p, script, link = self.p, self.p / "script", self.p / "link"
        attempts, watching = [], [True]  # an audit hook lasts as long as the process

        def writes(event, args):  # reading opens read-only and lists; utime, chmod or more write
            writing = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC
            if watching and not (event == "os.scandir" or event == "open" and not args[2] & writing):
                attempts.append(event)

        def state():  # what any write leaves, audited or not (a restored time shows only above)
            return {x: (i.st_mode, i.st_size, i.st_mtime_ns, i.st_ctime_ns)
                    for d, dirs, files in os.walk(p)
                    for x in (Path(d) / n for n in [".", *dirs, *files]) for i in [x.lstat()]}
        before = state()
        sys.addaudithook(writes)
        guard = inputs.freeze(str(p))
        frozen = guard()
        watching.clear()
        self.assertEqual((frozen, attempts, state()), (True, [], before))
        (p / "empty/out.log").write_text("ok")
        (p / "artifacts").mkdir()
        self.assertTrue(guard())
        script.write_bytes(b"run\r\n")
        self.assertFalse(guard())
        self.git("diff", "--quiet")  # Git's normalization hides what the guard caught
        for mutate in (
                lambda: ((st := script.stat()), script.write_bytes(b"fun\r\n"),
                         os.utime(script, ns=(st.st_atime_ns, st.st_mtime_ns))),
                lambda: (p / "sub/blob").write_bytes(b"x" * 299_999 + b"y"),
                lambda: (p / ".git/HEAD").write_bytes(b"ref: refs/heads/other\n"),
                lambda: (p / ".gitattributes").unlink(),
                *(lambda t=t, bit=bit: t.chmod((t.stat().st_mode & 0o7777) ^ bit)
                  for t, bit in ((script, 0o100), (script, 0o040), (p / "empty", 0o002), (p, 0o001))),
                lambda: (link.unlink(), link.symlink_to("other")),
                lambda: (link.unlink(), link.write_text("dangling")),
                lambda: (p / ".git/index").unlink()):  # the last: a capture needs the index
            guard = inputs.freeze(p)
            mutate()
            self.assertFalse(guard())

    def test_replaced_directories_and_links(self):
        # Nothing behind a link counts, not even a parent: a fresh capture takes an ordinary link.
        p, base = self.p, self.base
        for target, moved in ((p / "sub", base / "m1"), (p / "script", base / "m2"),
                              (base / "outer", base / "m3")):
            guard = inputs.freeze(p)
            target.rename(moved)
            target.symlink_to(moved)
            fresh = inputs.freeze(p)
            self.assertEqual((guard(), fresh is None), (False, target == base / "outer"))
            target.unlink()
            moved.rename(target)

    def test_refusals(self):
        p, base = self.p, self.base
        for name, make in (("wt1", lambda x: x.symlink_to(p / ".git")),
                           ("wt2", lambda x: x.write_text(f"gitdir: {p / '.git'}\n"))):
            (base / name).mkdir()
            make(base / name / ".git")
        (base / "sym").symlink_to(p)
        refused = (None, 3, str(p)[1:], f"{p}\0", p / "missing", p / "script", base / "outer", base / "sym",
                   base / "wt1", base / "wt2")
        self.assertEqual([inputs.freeze(r) for r in refused], [None] * len(refused))
        entries = 1 + sum(len(d) + len(f) for _, d, f in os.walk(p))
        with patch.object(inputs, "MAX_ENTRIES", entries):
            self.assertTrue(inputs.freeze(p)())
        with patch.object(inputs, "MAX_ENTRIES", entries - 1):
            self.assertIsNone(inputs.freeze(p))
        head = (p / ".git/HEAD").read_bytes()
        (p / ".git/HEAD").unlink()
        (p / ".git/HEAD").symlink_to("refs/heads/main")
        self.assertIsNone(inputs.freeze(p))
        (p / ".git/HEAD").unlink()
        (p / ".git/HEAD").write_bytes(head)
        if os.geteuid():
            (p / "script").chmod(0o000)
            self.assertIsNone(inputs.freeze(p))
            (p / "script").chmod(0o644)
        guard = inputs.freeze(p)
        (p / "script").unlink()
        os.mkfifo(p / "script")  # opening it would block this test
        self.assertEqual((guard(), inputs.freeze(p)), (False, None))

    def test_errors_fail_closed_and_stops_propagate(self):
        guard, fds = inputs.freeze(self.p), len(os.listdir("/proc/self/fd"))
        with patch.object(os, "stat", side_effect=MemoryError):
            self.assertEqual((inputs.freeze(self.p), guard()), (None, False))
        for failing in ("read", "readlink"):  # a file's bytes or a link's target, mid-listing
            with patch.object(os, failing, side_effect=PermissionError):
                self.assertEqual((inputs.freeze(self.p), guard()), (None, False))
        with patch.object(os, "stat", side_effect=record.StopRequested("stop")):
            self.assertRaises(record.StopRequested, inputs.freeze, self.p)
            self.assertRaises(record.StopRequested, guard)
        self.assertEqual(len(os.listdir("/proc/self/fd")), fds)
        self.assertTrue(guard())

    def test_deep_tree_needs_neither_recursion_nor_many_descriptors(self):
        leaf, (soft, hard) = self.p, resource.getrlimit(resource.RLIMIT_NOFILE)
        try:
            for _ in range(sys.getrecursionlimit() + 30):
                (leaf / "side").mkdir()
                (leaf := leaf / "d").mkdir()
            (leaf / "file").write_text("deep")
            resource.setrlimit(resource.RLIMIT_NOFILE, (64, hard))
            guard = inputs.freeze(self.p)
            self.assertTrue(guard())
            (leaf / "file").write_text("Deep")
            self.assertFalse(guard())
        finally:
            resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
            subprocess.run(["rm", "-rf", str(self.p / "d")], check=True)


if __name__ == "__main__":
    unittest.main()
