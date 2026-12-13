"""tools/stage_login.py's commit-keychain --clear-file, and the stage dir kc-exec-locked hands its command."""

import hashlib, os, unittest
from pathlib import Path
from unittest import mock
import test_stage_login_keychain as kc

OLD = b'{"tok": "old"}'

class ClearFile(unittest.TestCase):
    setUp = kc.StageLoginKeychain.setUp
    security = kc.StageLoginKeychain.security
    keychain = kc.StageLoginKeychain.keychain

    def test_commit_clears_the_file_and_keeps_a_symlink_naming_one(self):
        cred, real = self.home / "cred.json", self.root / "real.json"
        self.home.mkdir()
        self.kc["stage", "me"] = new = (self.root / "a.json").read_bytes()
        self.assertEqual((self.keychain(clear=cred), cred.exists(), self.kc["live", "me"]), (0, False, new))   # none
        cred.write_bytes(OLD)
        self.assertEqual((self.keychain(clear=cred), cred.exists()), (0, False))
        real.write_bytes(OLD)
        real.chmod(0o640)
        cred.symlink_to(real)
        self.assertEqual((self.keychain(clear=cred), cred.read_bytes(), kc.mode(real), cred.samefile(real)), (0, b"{}\n", 0o640, True))

    def test_failure_puts_the_file_back_before_the_keychain(self):
        cred, link, real, kc_write, seen = self.home / "cred.json", self.home / "link", self.root / "real.json", self.g["_kc_write"], []
        self.home.mkdir()
        link.symlink_to(real)
        self.kc.update({("stage", "me"): (self.root / "a.json").read_bytes(), ("live", "me"): b"old"})
        for target, clear, emptied in ((cred, cred, []), (real, link, [mock.DEFAULT])):
            target.write_bytes(OLD)
            target.chmod(0o604)
            state = lambda: (target.read_bytes(), kc.mode(target), dict(self.kc), self.cfg.exists())
            before = state()
            with mock.patch.dict(self.fault, {"add-generic-password": (1, "", False)}):
                self.assertEqual((self.keychain(clear=clear), state()), (1, before), target)
            with (mock.patch("os.replace", side_effect=[*emptied, OSError("injected"), mock.DEFAULT], wraps=os.replace),
                  mock.patch.dict(self.g, _kc_write=lambda *a, **kw: (seen.append(target.exists() and target.read_bytes()),
                                                                      kc_write(*a, **kw)))):
                self.assertEqual((self.keychain(clear=clear), state()), (1, before), target)
        self.assertEqual(seen, [OLD] * 4)   # each write, then its undo once the file was back

    def test_refuses_another_file_before_any_change(self):
        self.g["_kc_lock_dir_path"] = lambda: str(self.root / "locks")
        sub = self.home / "sub"
        (self.root / "dangling").symlink_to(self.root / "missing")
        for clear in (sub / "cfg.json", self.root / "b.json", sub / ".stage-pair.lock",   # dst_b, src_b, its own lock
                      self.g["_kc_lock_path"]("live"), self.root / "dangling", self.root):
            self.assertEqual((self.keychain(clear=clear, dst_b=sub / "cfg.json"), self.log, sub.exists()), (1, [], False), clear)
        self.assertEqual((self.keychain(clear=""), self.log), (2, []))

    def stage(self, tmp, during=lambda d: None):   # the dir and service exported, its exec failing after during(dir)
        self.g["_kc_lock_dir_path"], env = lambda: str(self.root / "locks"), {}
        def execvp(*_):
            env.update((k, os.environ[k]) for k in ("AGENTKIT_STAGE_DIR", "AGENTKIT_STAGE_SVC"))
            during(env["AGENTKIT_STAGE_DIR"])
            raise OSError("injected")
        with mock.patch("tempfile.tempdir", str(tmp)), mock.patch("os.execvp", execvp):
            self.assertEqual(self.g["main"](["", "kc-exec-locked", "s", "live", "--", "unused"]), 1)
        return Path(env["AGENTKIT_STAGE_DIR"]), env["AGENTKIT_STAGE_SVC"]

    def test_exec_exports_the_resolved_dir_and_its_nfc_service(self):
        real, chmod = self.root.resolve(), os.chmod
        svc = lambda p: "s" + hashlib.sha256(str(p).encode()).hexdigest()[:8]
        (real / "dir").mkdir()
        (self.root / "link").symlink_to(real / "dir")
        d, s = self.stage(self.root / "link")
        self.assertEqual((d.parent, s, d.exists()), (real / "dir", svc(d), False))
        (real / "é").mkdir()   # decomposed, as some filesystems hand a name back
        d, s = self.stage(real / "é")
        self.assertEqual((d.parent, s), (real / "é", svc(real / "é" / d.name)))
        def relocate(*a):   # the TMPDIR moves before chmod, and a symlink takes its place
            os.rename(real / "tmp", real / "moved")
            os.symlink("moved", real / "tmp")
            chmod(*a)
        (real / "tmp").mkdir()
        with mock.patch("os.chmod", relocate): d, s = self.stage(real / "tmp")
        self.assertEqual((d.parent, s, list((real / "moved").iterdir())), (real / "moved", svc(d), []))

    def test_exec_removes_only_its_own_dir(self):
        (wx := self.root / "wx").mkdir()
        wx.chmod(0o300)   # its names cannot be listed
        d, _ = self.stage(wx)
        wx.chmod(0o700)
        self.assertEqual((d.parent, list(wx.iterdir())), (wx.resolve(), []))
        d, _ = self.stage(wx, lambda d: (os.rename(d, d + ".old"), os.mkdir(d)))   # another dir rotated in
        self.assertEqual((d.is_dir(), Path(f"{d}.old").is_dir()), (True, True))

if __name__ == "__main__":
    unittest.main()
