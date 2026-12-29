"""tools/stage_login.py's stdin JSON check, and its Keychain and pair commits putting back exactly what they replaced."""

import contextlib, fcntl, io, json, os, runpy, shlex, stat, subprocess, sys, tempfile, types, unittest
from pathlib import Path
from unittest import mock

STAGE = Path(__file__).resolve().parents[1] / "tools/stage_login.py"
sys.path.insert(0, str(STAGE.parents[1]))
from agentkit import config
from agentkit.harness import claude

GONE = "security: SecKeychainSearchCopyNext: The specified item could not be found in the keychain.\n"

def shown(b):
    """b as `security -g` prints it: quoted when every byte is printable but a backslash, else 0x<HEX> then text."""
    text = "".join(chr(c) if 31 < c < 127 and c != 92 else "\\%03o" % c for c in b)
    return (f'"{text}"' if b else "") if text == b.decode("latin-1") else f'0x{b.hex().upper()}  "{text}"'
def mode(path): return stat.S_IMODE(path.stat().st_mode)

class StageLoginKeychain(unittest.TestCase):
    def setUp(self):
        root = self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="stage-kc-")))
        self.enterContext(mock.patch.dict(os.environ, HOME=str(root)))
        self.home, self.kc, self.log, self.fault = root / "home", {}, [], {}
        self.da, self.cfg, self.lock = self.home / "a.json", self.home / "cfg.json", self.home / ".stage-pair.lock"
        (root / "a.json").write_text('{"tok": {"key": "new"}, "acct": {"email": "new@acme.test"}}')
        os.link(root / "a.json", root / "b.json")   # sources are only read, so they may share one file
        self.g = runpy.run_path(str(STAGE))["main"].__globals__   # the namespace its functions run in
        self.g["subprocess"] = types.SimpleNamespace(run=self.security, DEVNULL=subprocess.DEVNULL)
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def security(self, argv, input=None, stdin=None, capture_output=False):
        """`security` over self.kc, {(service, account): password}; self.fault[verb] is (exit, stderr, done first)."""
        # only a write takes a stdin, its line; a read or delete has none for a prompt to wait on
        self.assertEqual((capture_output, input is None, stdin), (True, argv[1] != "-i", None if input else subprocess.DEVNULL))
        verb, *args = shlex.split(input.decode()) if input else argv[1:]
        o = dict(zip(*[iter(a for a in args if a not in ("-U", "-g"))] * 2))
        held = False
        if self.lock.exists():   # a second open of the lock is refused while the commit holds it
            with open(self.lock, "rb") as fh:
                try: fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError: held = True
        self.log.append((verb, held))
        done = lambda rc=0, out="", err="": subprocess.CompletedProcess(argv, rc, out.encode(), err.encode())
        rc, err, acts = self.fault.get(verb, (0, "", True))
        if not acts: return done(rc, err=err)
        key = next((k for k in self.kc if k[0] == o["-s"] and o.get("-a", k[1]) == k[1]), None)
        if verb == "add-generic-password" and "-U" not in args and key is not None: return done(45)
        if verb == "add-generic-password": self.kc[o["-s"], o["-a"]] = o["-w"].encode() if "-w" in o else bytes.fromhex(o["-X"])
        elif key is None: return done(44, err=GONE)
        elif verb == "delete-generic-password": del self.kc[key]
        else: return done(rc, f'    "acct"<blob>={shown(key[1].encode()) or "<NULL>"}\n', f"password: {shown(self.kc[key])}\n")
        return done(rc, err=err)

    def keychain(self, lock=None, dst_b=None, clear=None):
        return self.g["main"](["", "commit-keychain", "stage", "live", "me", str(lock or self.home), "tok.key",
                               f"{self.root}/b.json", str(dst_b or self.cfg), "acct",
                               *(() if clear is None else ("--clear-file", str(clear)))])

    def pair(self, *svc, dst_a=None, dst_b=None):
        return self.g["main"](["", "commit-pair", f"{self.root}/a.json", str(dst_a or self.da), "tok.key",
                               f"{self.root}/b.json", str(dst_b or self.cfg), "acct", *svc])

    def test_seat_waits_from_profile_read_through_replace(self):
        self.enterContext(contextlib.chdir(self.root))
        self.kc["stage", "me"] = (self.root / "a.json").read_bytes()
        read, replace, flock = self.g["read_reg_mode"], os.replace, fcntl.flock

        def seat(at):
            with mock.patch("os.replace", replace), mock.patch("fcntl.flock", lambda fd, op: flock(fd, op | fcntl.LOCK_NB)):
                self.assertRaises(config.RecordBusy, claude.account_config)
            waited.append(at)

        def reading(path, *args):
            if Path(path) == profile: seat("read")
            return read(path, *args)

        def publishing(src, dst):
            if Path(dst) == profile: seat("replace")
            return replace(src, dst)

        for account, commit in (("", self.pair), ("harbor", self.keychain)):
            os.environ["AGENTKIT_ACCOUNT"] = account
            waited = []
            profile = (Path.cwd() / f".claude-{account}" if account else Path.cwd()) / ".claude.json"
            with mock.patch.dict(self.g, read_reg_mode=reading), mock.patch("os.replace", publishing):
                self.assertEqual(commit(dst_b=profile), 0)
            self.assertEqual(waited, ["read", "replace"])
            claude.account_config()
            data = json.loads(profile.read_text())
            self.assertEqual(data["acct"], {"email": "new@acme.test"})
            self.assertTrue(data["projects"][str(Path.cwd())]["hasTrustDialogAccepted"])

    def test_seat_replaces_profile_link_before_login_gets_the_lock(self):
        self.enterContext(contextlib.chdir(self.root))
        self.home.mkdir()
        self.kc["stage", "me"] = (self.root / "a.json").read_bytes()
        lock = config.harness_lock

        def launch_first(path):
            with mock.patch.object(config, "harness_lock", lock):
                claude.account_config()
            return lock(path)

        for account, commit in (("", self.pair), ("harbor", self.keychain)):
            os.environ["AGENTKIT_ACCOUNT"] = account
            profile = (self.root / f".claude-{account}" if account else self.root) / ".claude.json"
            profile.parent.mkdir(exist_ok=True)
            self.cfg.write_text('{"acct": "old"}')
            profile.symlink_to(self.cfg)
            with mock.patch.object(config, "harness_lock", launch_first):
                self.assertEqual(commit(dst_b=profile), 0)
            data = json.loads(profile.read_text())
            self.assertEqual(data["acct"], {"email": "new@acme.test"})
            self.assertTrue(data["projects"][str(Path.cwd())]["hasTrustDialogAccepted"])
            self.assertEqual(self.cfg.read_text(), '{"acct": "old"}')

    def test_stdin_json_reading_and_quoting(self):
        for raw, want in ((b'{"a": {"b": "x"}}', 0), (b'{"a": {"b": " "}}', 1), (b'{"a": ', 1), (b"\xff", 1)):
            self.assertEqual(subprocess.run([sys.executable, "-I", STAGE, "has-json-stdin", "a.b"], input=raw).returncode,
                             want, raw)
        for out, err, want in ((b'    "acct"<blob>="me"\n', b'password: "deadbeef"\n', (True, "me", b"deadbeef")),
                               (b'    "acct"<blob>=<NULL>\n', b"password: 0xDeAdBeEf\n", (True, "", b"\xde\xad\xbe\xef")),
                               (b'"acct"<blob>="me"\n', b"password: \n", (True, "me", b"")),
                               (b'"acct"<blob>="me"\n', b'password: "a\tb"\n', OSError),   # never text, so never quoted
                               (b'"acct"<blob>="me"\n', b"password: <NULL>\n", OSError),   # an account's empty only
                               (b'"acct"<blob>="me"\n', b'password: "a\x00b"\n', OSError),
                               (b'"acct"<blob>="me"\n', b'password: "\xc3\xa9"\n', OSError)):
            self.g["subprocess"].run = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, out, err)
            if want is OSError: self.assertRaises(OSError, self.g["_kc_read"], "live")
            else: self.assertEqual(self.g["_kc_read"]("live"), want)
        for bad in ("a\tb", "a\nb", "a\rb", "a\x7f", "a\x85", "a\x9b", "a\u2028", "a\u2029"):   # each ends or splits a line
            self.assertRaises(ValueError, self.g["_kc_cmd"], "live", bad, b"x")
        self.assertEqual(self.g["_kc_cmd"]("li ve", 'm"e\\', b""), b'add-generic-password -U -s "li ve" -a "m\\"e\\\\" -w ""\n')

    def test_keychain_commit_puts_the_old_item_back_byte_for_byte(self):
        big = b'{"tok": {"key": "%s"}}' % (b"x" * 2600)   # fits the -i line as -w text, not as -X hex
        multi = b'{\n  "tok": {"key": "k"}\n}'   # its newlines go as -X hex
        self.kc.update(rows := {("stage", "me"): big, ("live", "other"): b"x"})
        self.assertEqual((self.keychain(), self.kc, self.cfg.exists()), (1, rows, False))   # live is another account's
        del self.kc["live", "other"]
        self.assertEqual(self.keychain(f"{self.root}/new/lock/"), 0)   # a missing lock dir, with a trailing slash
        self.assertEqual((self.kc["live", "me"], mode(self.root / "new/lock")), (big, 0o700))
        cfg = self.cfg.read_text()
        for new, old in ((big, b"deadbeef"), (multi, b"\xde\xad\xbe\xef"), (big, multi), (multi, b"")):
            self.kc.update(rows := {("stage", "me"): new, ("live", "me"): old})
            with mock.patch("os.replace", side_effect=OSError("injected")):
                self.assertEqual((self.keychain(), self.kc, self.cfg.read_text()), (1, rows, cfg), old)
        for rc in (44, 1):   # a failed write, though the item already holds what it wrote
            self.kc.update(rows := {("stage", "me"): multi, ("live", "me"): multi})
            with mock.patch.dict(self.fault, {"add-generic-password": (rc, GONE, False)}):
                self.assertEqual((self.keychain(), self.kc, self.cfg.read_text()), (1, rows, cfg), rc)
        self.kc["live", "me"] = b"old"
        self.assertEqual((self.keychain(), self.kc["live", "me"]), (0, multi))

    def test_pair_puts_back_only_what_it_replaced(self):
        self.home.mkdir()
        for path, text, m in ((self.da, "old a", 0o4640), (self.cfg, '{"keep": 1}', 0o2654)):
            path.write_text(text)
            path.chmod(m)
        self.kc.update({("cred", "me"): b"stale", ("stage", "me"): b'{"tok": {"key": "k"}}'})
        state = lambda: ([(p.read_text(), mode(p)) for p in (self.da, self.cfg)], dict(self.kc))
        before, sub = state(), self.home / "sub"
        self.assertEqual(before[0], [("old a", 0o4640), ('{"keep": 1}', 0o2654)])
        os.link(self.da, self.lock)   # its fchmod would reach a.json
        os.link(self.da, alias := self.root / "a-link")
        self.assertEqual((self.pair(dst_b=sub / "cfg.json"), self.pair(dst_a=sub / "a.json", dst_b=sub),
                          self.keychain(sub / "cfg.json", sub / "cfg.json"), sub.exists()), (1, 1, 1, False))
        self.lock.unlink()
        self.assertEqual((self.pair(dst_b=alias), self.pair(dst_b=self.root / "b.json"), self.lock.exists(), state()),
                         (1, 1, False, before))   # one file written twice, and a source written
        os.link(self.cfg, link := self.root / "cfg-link")
        self.log.clear()
        with mock.patch("os.replace", side_effect=[mock.DEFAULT, OSError("injected"), mock.DEFAULT], wraps=os.replace):
            self.assertEqual(self.pair("--delete-keychain", "cred"), 1)   # the second rename fails
        self.assertEqual((state(), self.cfg.samefile(link), self.log),
                         (before, True, [("find-generic-password", True)]))   # read under the lock, never deleted
        kc_write, files = self.g["_kc_write"], []
        self.g["_kc_write"] = lambda *a: (files.append(state()[0]), kc_write(*a))
        for fault in ({"delete-generic-password": (-2, "", True)}, {"find-generic-password": (51, "denied", False)}):
            with mock.patch.dict(self.fault, fault):   # deleted then interrupted, and a denial that is no absence
                self.assertEqual((self.pair("--delete-keychain", "cred"), state()), (1, before), fault)
        self.assertEqual(files, [before[0]])   # both files were back before the Keychain's restore began
        write_temp = self.g["write_temp"] = mock.Mock(wraps=self.g["write_temp"])   # a plain pair never copies cfg
        self.assertEqual((self.pair(), [c.args[1] for c in write_temp.call_args_list].count(b'{"keep": 1}')), (0, 0))
        self.assertEqual((self.pair("--delete-keychain", "cred"), ("cred", "me") in self.kc), (0, False))

if __name__ == "__main__":
    unittest.main()
