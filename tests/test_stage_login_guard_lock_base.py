"""Per-provider flock guard lock (reusing _kc_lock) and explicit commit extractors in tools/stage_login.py."""

import base64, contextlib, fcntl, io, json, os, runpy, stat, subprocess, sys, tempfile, threading, unittest
from pathlib import Path
from unittest import mock

STAGE = Path(__file__).resolve().parents[1] / "tools/stage_login.py"
FORBID = "Owner@Acme.Test\tmain"
mode = lambda p: stat.S_IMODE(p.stat().st_mode)
jwt_doc = lambda p: json.dumps({"tokens": {"id_token": f"eyJhbGciOiJub25lIn0.{base64.urlsafe_b64encode(json.dumps(p).encode()).decode().rstrip('=')}.sig"}})

def probe_fd():
    fd = os.dup(0); os.close(fd); return fd

class StageLoginGuardLockBase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="stage-guard-"))).resolve()
        self.locks, self.cfg = self.root / "locks", self.root / "config.toml"
        self.cfg.write_text("")
        clean = {k: v for k, v in os.environ.items() if not k.startswith("AGENTKIT_")}
        clean["HOME"] = str(self.root)
        self.enterContext(mock.patch.dict(os.environ, clean, clear=True))
        self.g = runpy.run_path(str(STAGE))["main"].__globals__
        self.g["_kc_lock_dir_path"] = lambda: str(self.locks)
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def guard_env(self, provider="acme", cfg=None, state=None, forbid=FORBID):
        env = {"AGENTKIT_PROVIDER": provider, "AGENTKIT_FORBID_EMAILS": forbid}
        env["AGENTKIT_GUARD_STATE" if state is not None else "AGENTKIT_GUARD_CONFIG"] = str(state if state is not None else (cfg or self.cfg))
        return env

    def test_commit_extractors_and_cli(self):
        src, dst = self.root / "src.json", self.root / "out.json"
        with mock.patch.dict(os.environ, {"AGENTKIT_FORBID_EMAILS": FORBID}):
            for text, args, want in (
                (jwt_doc({"email": "ok@acme.test"}), ("--jwt", "tokens.id_token", "email"), 0),
                (jwt_doc({"email": "OWNER@ACME.TEST"}), ("--jwt", "tokens.id_token", "email"), 1),
                (jwt_doc({"sub": "user-1"}), ("--jwt", "tokens.id_token", "email"), 1),
                ('{"acct": {"email": "ok@acme.test"}}', ("--entry", "email"), 0),
                ('{"acct": {"email": "owner@acme.test"}}', ("--entry", "email"), 1),
                ('{"providers": {"other": {"user_email": "owner@acme.test"}, "acme": {"user_email": "ok@acme.test"}}}', ("--json", "providers.acme.user_email"), 0),
                ('{"providers": {"other": {"user_email": "ok@acme.test"}, "acme": {"user_email": "owner@acme.test"}}}', ("--json", "providers.acme.user_email"), 1),
            ):
                dst.unlink(missing_ok=True); src.write_text(text)
                self.assertEqual((self.g["main"](["", "commit", str(src), str(dst), *args]), dst.exists()), (want, want == 0), args)
            class FalsyExtract:
                __len__ = lambda self: 0
                __call__ = lambda self, obj: obj.get("email")
            for mail, want in (("owner@acme.test", 1), ("ok@acme.test", 0)):
                dst.unlink(missing_ok=True); src.write_text(json.dumps({"email": mail}))
                self.assertEqual((self.g["commit"](str(src), str(dst), FalsyExtract()), dst.exists()), (want, want == 0))
            for bad in (("--jwt", "", "email"), ("--jwt", "tok", ""), ("--json", ""), ("--entry", ""), ("--unknown", "x"), ("--jwt", "tok")):
                self.assertEqual(self.g["main"](["", "commit", str(src), str(dst), *bad]), 2, bad)
            raw = b"\xffnot-json"; src.write_bytes(raw); dst.unlink(missing_ok=True)
            self.assertEqual((self.g["main"](["", "commit", str(src), str(dst)]), dst.read_bytes()), (0, raw))

    def test_pre_lock_refusal_creates_no_dirs_or_locks(self):
        src_a, src_b, live = self.root / "a.json", self.root / "b.json", self.root / "missing-live"
        src_a.write_text('{"tok": {"key": "k"}}')
        with mock.patch.dict(os.environ, self.guard_env()):
            for bad in ('{"email": "owner@acme.test"}', "{bad"):
                src_b.write_text(bad)
                self.assertEqual((self.g["main"](["", "commit", str(src_b), str(live / "auth.json"), "--json", "email"]), live.exists(), self.locks.exists()), (1, False, False))
            for bad in ('{"acct": {"emailAddress": "owner@acme.test"}}', '{"acct": {"other": "ok@acme.test"}}'):
                src_b.write_text(bad)
                self.assertEqual((self.g["commit_pair"](str(src_a), str(live / "a.json"), "tok.key", str(src_b), str(live / "b.json"), "acct"), live.exists(), self.locks.exists()), (1, False, False))

    def test_dangling_symlink_commits(self):
        src, target, link = self.root / "src.json", self.root / "real.json", self.root / "link.json"
        src.write_text('{"email": "ok@acme.test"}'); link.symlink_to(target)
        self.assertEqual((self.g["commit"](str(src), str(link)), link.is_symlink(), target.read_text(), mode(target)),
                         (0, True, '{"email": "ok@acme.test"}', 0o600))
        real_open = os.open
        for setup in (lambda: (target.write_text("old"), target.chmod(0o200)),
                      lambda: (target.write_text("old"), os.link(target, self.root / "hard.json"))):
            target.unlink(missing_ok=True); (self.root / "hard.json").unlink(missing_ok=True)
            race = lambda p, fl, *a, **kw: (os.fspath(p) == str(link) and (fl & os.O_WRONLY) and setup(), real_open(p, fl, *a, **kw))[1]
            with mock.patch("os.open", side_effect=race):
                self.assertEqual((self.g["commit"](str(src), str(link)), target.read_text(), mode(target)), (0, '{"email": "ok@acme.test"}', 0o600))
        for bad_rel in ("missing/auth.json", "absent/../auth.json"):
            bad_link = self.root / f"d-{bad_rel.split('/')[0]}"; bad_link.symlink_to(self.root / bad_rel)
            self.assertEqual((self.g["commit"](str(src), str(bad_link)), (self.root / bad_rel.split("/")[0]).exists()), (1, False), bad_rel)
        with mock.patch.dict(os.environ, self.guard_env()):
            sneaky = self.root / "into-locks"; sneaky.symlink_to(self.locks / "sneaky.lock")
            self.assertEqual((self.g["commit"](str(src), str(sneaky)), self.locks.exists()), (1, False))
        # Racing retarget to a held lock fails without truncating, dropping flock, or leaking an fd.
        self.g["_kc_lock_root"](); held_path = Path(self.g["_kc_lock_path"]("held-svc"))
        held_path.write_bytes(b"KEEP"); held_path.chmod(0o600); target.unlink(missing_ok=True)
        with self.g["_kc_lock"]("held-svc"):
            before_fd, raced = probe_fd(), []
            def retarget(p, fl, *a, **kw):
                if os.fspath(p) == str(link) and (fl & os.O_WRONLY):
                    raced.append(1); tmp = self.root / "swap.tmp"; tmp.unlink(missing_ok=True); tmp.symlink_to(held_path); os.replace(tmp, link)
                return real_open(p, fl, *a, **kw)
            with mock.patch("os.open", side_effect=retarget): self.assertEqual(self.g["commit"](str(src), str(link)), 1)
            self.assertEqual((raced, held_path.read_bytes(), probe_fd()), ([1], b"KEEP", before_fd))
            with open(held_path, "rb") as fh: self.assertRaises(BlockingIOError, fcntl.flock, fh, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_lock_overlap_refusal(self):
        with mock.patch.dict(os.environ, self.guard_env()):
            guard = self.g["_provider_guard"](); self.g["_kc_lock_root"]()
            doc = '{"tok": {"key": "k"}, "acct": {"emailAddress": "ok@acme.test"}}'
            in_dir = self.locks / "in.json"; in_dir.write_text(doc)
            sym = self.root / "sym.json"; sym.symlink_to(in_dir)
            lock_f = Path(self.g["_kc_lock_path"](*guard)); lock_f.write_text(doc); lock_f.chmod(0o600)
            hard = self.root / "hard.json"; os.link(lock_f, hard)
            src, dst, live = self.root / "ok.json", self.root / "dst.json", self.root / "live"
            src.write_text(doc); live.mkdir(); a, b = live / "a.json", live / "b.json"
            for bad in (in_dir, sym, hard):
                self.assertEqual((self.g["commit"](str(bad), str(dst)), self.g["commit"](str(src), str(bad)), dst.exists()), (1, 1, False), bad)
                for args in ((bad, a, src, b), (src, a, bad, b), (src, bad, src, b), (src, a, src, bad)):
                    self.assertEqual(self.g["commit_pair"](str(args[0]), str(args[1]), "tok.key", str(args[2]), str(args[3]), "acct"), 1, args)
            plock = live / ".stage-pair.lock"
            for make in (lambda: plock.symlink_to(in_dir), lambda: os.link(lock_f, plock)):
                plock.unlink(missing_ok=True); make()
                self.assertEqual(self.g["commit_pair"](str(src), str(a), "tok.key", str(src), str(b), "acct"), 1)
            plock.unlink(missing_ok=True)
            sym_dir = self.root / "sym-locks"; sym_dir.symlink_to(self.locks)
            for ldir in (self.locks, self.locks / "sub", sym_dir):
                self.assertEqual(self.g["commit_keychain"]("s", "t", "me", str(ldir), "tok.key", str(src), str(b), "acct"), 1, ldir)
            self.assertFalse((self.locks / "sub").exists())

    def test_flock_serialization_concurrency_and_umask(self):
        no_sec, cfg_link = self.root / "no-sec", self.root / "cfg-link.toml"
        no_sec.mkdir(); (no_sec / "python3").symlink_to(sys.executable); cfg_link.symlink_to(self.cfg)
        src, dst = self.root / "src.json", self.root / "sub-out.json"; src.write_text('{"email": "ok@acme.test"}')
        base_env = {**os.environ, "PATH": str(no_sec), "AGENTKIT_PROVIDER": "acme", "AGENTKIT_FORBID_EMAILS": FORBID}
        holder = ("import runpy, sys; g = runpy.run_path(sys.argv[1]); c = g['_kc_lock'](*g['_provider_guard']()); "
                  "c.__enter__(); print('held', flush=True); sys.stdin.read(); c.__exit__(None, None, None)")
        waiter = ("import fcntl, runpy, sys; orig = fcntl.flock\n"
                  "def w(fd, op):\n    try: orig(fd, op | fcntl.LOCK_NB)\n    except BlockingIOError:\n"
                  "        if op & fcntl.LOCK_NB: raise\n        print('waiting', flush=True); orig(fd, op)\n"
                  "fcntl.flock = w; sys.exit(runpy.run_path(sys.argv[1])['main'](sys.argv[1:]))")
        with subprocess.Popen([sys.executable, "-c", holder, str(STAGE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              env={**base_env, "AGENTKIT_GUARD_CONFIG": str(self.cfg)}) as h:
            try:
                self.assertEqual(h.stdout.readline(), b"held\n")
                with subprocess.Popen([sys.executable, "-c", waiter, str(STAGE), "commit", str(src), str(dst), "--json", "email"],
                                      stdout=subprocess.PIPE, env={**base_env, "AGENTKIT_GUARD_CONFIG": str(cfg_link)}) as w:
                    try:
                        self.assertEqual((w.stdout.readline(), dst.exists()), (b"waiting\n", False))
                        h.stdin.close(); self.assertEqual((h.wait(10), w.wait(10), dst.read_text()), (0, 0, '{"email": "ok@acme.test"}'))
                    finally:
                        if w.poll() is None: w.kill()
            finally:
                if h.poll() is None: h.kill()
        with mock.patch.dict(os.environ, self.guard_env()):
            guard = self.g["_provider_guard"](); lock_path = self.g["_kc_lock_path"](*guard)
            waiting, res, orig_flock, tdst = threading.Event(), [], fcntl.flock, self.root / "th-out.json"
            def th_flock(fd, op):
                try: orig_flock(fd, op | fcntl.LOCK_NB)
                except BlockingIOError:
                    if op & fcntl.LOCK_NB: raise
                    waiting.set(); orig_flock(fd, op)
            with self.g["_kc_lock"](*guard):
                os.close(os.open(lock_path, os.O_RDONLY))   # closing another fd to the same inode keeps flock
                self.assertRaises(BlockingIOError, self.g["_kc_lock_open"], guard[0], False, guard[1])
                other_scope = self.root / "other-state"; other_scope.mkdir()
                for extra, out in (({"AGENTKIT_PROVIDER": "beta"}, self.root / "beta.json"),
                                   ({"AGENTKIT_GUARD_CONFIG": "", "AGENTKIT_GUARD_STATE": str(other_scope)}, self.root / "scope2.json")):
                    with mock.patch.dict(os.environ, extra):
                        self.assertEqual((self.g["commit"](str(src), str(out)), out.exists()), (0, True), extra)
                with mock.patch.object(fcntl, "flock", th_flock):
                    t = threading.Thread(target=lambda: res.append(self.g["commit"](str(src), str(tdst)))); t.start()
                    self.assertTrue(waiting.wait(5)); self.assertFalse(tdst.exists())
            t.join(5); self.assertEqual((res, tdst.exists()), ([0], True))
        sa, sb, u = self.root / "pa.json", self.root / "pb.json", self.root / "u177"
        sa.write_text('{"tok": {"key": "k"}}'); sb.write_text('{"acct": {"emailAddress": "ok@acme.test"}}')
        p = subprocess.run([sys.executable, "-I", str(STAGE), "commit-pair", str(sa), str(u / "a.json"), "tok.key",
                            str(sb), str(u / "b.json"), "acct"], env={**base_env, "AGENTKIT_GUARD_CONFIG": str(self.cfg)},
                           preexec_fn=lambda: os.umask(0o177), capture_output=True, text=True, timeout=10)
        self.assertEqual((p.returncode, mode(u), mode(u / "a.json"), mode(u / "b.json"), mode(u / ".stage-pair.lock")),
                         (0, 0o700, 0o600, 0o600, 0o600), p.stderr)

if __name__ == "__main__":
    unittest.main()
