"""Staged login email guard and commit-pair helper for adapters/claude.sh and tools/stage_login.py."""

import json, os, pty, runpy, shutil, signal, stat, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
ADAPTER, STAGE = REPO / "adapters/claude.sh", REPO / "tools/stage_login.py"
FORBID = "Owner@Acme.Test\tmain"
FAKE_CLAUDE = f'''#!{sys.executable}
import json, os, stat, sys
from pathlib import Path
env, cdir = os.environ, os.environ.get("CLAUDE_CONFIG_DIR")
cfg = Path(cdir) if cdir else Path.home() / ".claude"
rec = {{"dir": cdir, "secure": env.get("CLAUDE_SECURESTORAGE_CONFIG_DIR"),
       "mode": stat.S_IMODE(cfg.stat().st_mode) if cfg.exists() else None}}
with open(env["FAKE_LOG"], "a") as fh: fh.write(json.dumps(rec) + "\\n")
if sys.argv[1:3] == ["auth", "login"]:
    cfg.mkdir(parents=True, exist_ok=True)
    if "FAKE_CREDS" in env: (cfg / ".credentials.json").write_text(env["FAKE_CREDS"])
    if "FAKE_CFG" in env: ((Path(cdir) if cdir else Path.home()) / ".claude.json").write_text(env["FAKE_CFG"])
'''
FAKE_SECURITY = '#!/bin/sh\necho "$*" >>"$SEC_LOG"\nexit 1\n'

def creds_json(tok="tok-1"): return json.dumps({"claudeAiOauth": {"accessToken": tok}})
def cfg_json(email, **extra): return json.dumps({**extra, "oauthAccount": {"emailAddress": email}})
def mode(path): return stat.S_IMODE(path.stat().st_mode)

class ClaudeForbidDuplicateEmail(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="claude-forbid-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home, self.log, self.sec_log = self.root / "home", self.root / "claude.jsonl", self.root / "sec.log"
        self.creds, self.cfg = self.home / ".claude/.credentials.json", self.home / ".claude.json"
        self.bin, self.sec_bin = self.root / "bin", self.root / "sec-bin"
        for d in (self.home, self.bin, self.sec_bin): d.mkdir()
        for tool in ("bash", "env", "mktemp", "chmod", "rm", "grep"):
            src = shutil.which(tool)
            self.assertIsNotNone(src, tool)
            (self.bin / tool).symlink_to(src)
        (self.bin / "python3").symlink_to(sys.executable)
        for path, body in ((self.bin / "claude", FAKE_CLAUDE), (self.sec_bin / "security", FAKE_SECURITY)):
            path.write_text(body)
            path.chmod(0o755)
        self.env = {"HOME": str(self.home), "PATH": str(self.bin), "TMPDIR": str(self.root),
                    "FAKE_LOG": str(self.log), "SEC_LOG": str(self.sec_log)}

    def tok(self): return json.loads(self.creds.read_text())["claudeAiOauth"]["accessToken"]

    def login(self, *args, forbid=FORBID, tok=None, email=None, cfg_extra=None, account=None,
              extra_env=None, with_security=False, umask=None, tty=True):
        for p in (self.log, self.sec_log): p.unlink(missing_ok=True)
        env = {**self.env, "AGENTKIT_FORBID_EMAILS": forbid, **(extra_env or {})}
        if with_security: env["PATH"] = f"{self.sec_bin}:{env['PATH']}"
        if tok is not None: env["FAKE_CREDS"] = creds_json(tok)
        if email is not None: env["FAKE_CFG"] = cfg_json(email, **(cfg_extra or {}))
        if account is not None: env["AGENTKIT_ACCOUNT"] = account
        cmd = [str(self.bin / "bash"), str(ADAPTER), "login", *args]
        kw = dict(env=env, capture_output=True, text=True, timeout=30,
                  preexec_fn=(lambda: os.umask(umask)) if umask is not None else None)
        fds = pty.openpty() if tty else ()
        try: proc = subprocess.run(cmd, stdin=fds[1] if tty else subprocess.DEVNULL, **kw)
        finally:
            for fd in fds: os.close(fd)
        calls = [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []
        return proc, calls

    def test_guarded_email_securestorage_security_and_umask(self):
        p, calls = self.login(tok="tok-1", email="OWNER@ACME.TEST",
                              extra_env={"CLAUDE_SECURESTORAGE_CONFIG_DIR": str(self.root / "sec-store")})
        self.assertEqual((p.returncode, self.creds.exists(), self.cfg.exists()), (1, False, False))
        self.assertIn("claude: OWNER@ACME.TEST is already added as main", p.stderr)
        self.assertEqual((calls[0]["secure"], calls[0]["mode"], Path(calls[0]["dir"]).exists()), (None, 0o700, False))
        p, calls = self.login(with_security=True, account="mac", tok="tok-1", email="ok@acme.test")
        self.assertEqual((p.returncode, calls[0]["dir"], self.sec_log.exists()), (0, str(self.home / ".claude-mac"), False))
        p, calls = self.login("again", with_security=True, account="mac", tok="tok-2", email="OWNER@ACME.TEST")
        self.assertEqual((p.returncode, len(calls)), (1, 1))
        self.assertIn("claude: OWNER@ACME.TEST is already added as main", p.stderr)
        p, calls = self.login(with_security=True, account="mac")
        self.assertEqual((p.returncode, calls), (1, []))
        p, _ = self.login(tok="tok-u1", email="fresh@acme.test", umask=0o200)
        self.assertEqual((p.returncode, mode(self.creds.parent), mode(self.creds), mode(self.cfg),
                          mode(self.creds.parent / ".stage-pair.lock")), (0, 0o700, 0o600, 0o600, 0o600))
        self.assertEqual((self.login("again", tok="tok-u2", email="fresh@acme.test", umask=0o200)[0].returncode,
                          self.tok()), (0, "tok-u2"))

    def test_0100_fast_path_and_invalid_inputs_refused(self):
        cdir = self.creds.parent
        cdir.mkdir(mode=0o700)
        self.addCleanup(lambda: cdir.chmod(0o700))
        self.creds.write_text(creds_json("tok-ok"))
        cdir.chmod(0o100)
        for email, want in (("fresh@acme.test", (0, "claude: already logged in\n", [])),
                            ("owner@acme.test", (1, "", []))):
            self.cfg.write_text(cfg_json(email, keep=42))
            p, calls = self.login(tty=False)
            self.assertEqual((p.returncode, p.stdout, calls), want)
        cdir.chmod(0o700)
        self.cfg.write_text(cfg_json("keep@acme.test", keep=42))
        self.assertEqual((self.login("again", tok="   ", email="new@acme.test")[0].returncode, self.tok()), (1, "tok-ok"))
        self.cfg.write_text("{corrupt")
        self.assertEqual((self.login("again", tok="tok-new", email="new@acme.test")[0].returncode,
                          self.cfg.read_text(), self.tok()), (1, "{corrupt", "tok-ok"))
        self.cfg.unlink()
        dangling = self.root / "missing-cfg.json"
        self.cfg.symlink_to(dangling)
        self.assertEqual((self.login("again", tok="tok-new", email="new@acme.test")[0].returncode,
                          dangling.exists(), self.cfg.is_symlink(), self.tok()), (1, False, True, "tok-ok"))

    def test_allowed_commit_preserves_keys_and_unguarded_unchanged(self):
        big_digits = "9" * 5000
        self.cfg.write_text(f'{{"numStartups": 7, "big": {big_digits}, "oauthAccount": {{"emailAddress": "old@acme.test"}}}}')
        p, _ = self.login(tok="tok-new", email="new@acme.test", cfg_extra={"ignored": True})
        saved_raw = self.cfg.read_text()
        saved = json.loads(saved_raw.replace(big_digits, "0"))
        self.assertEqual((p.returncode, big_digits in saved_raw, saved["numStartups"], saved["oauthAccount"], "ignored" in saved),
                         (0, True, 7, {"emailAddress": "new@acme.test"}, False), p.stderr)
        p, _ = self.login(account="two", tok="tok-2", email="acct@acme.test")
        acct_email = json.loads((self.home / ".claude-two/.claude.json").read_text())["oauthAccount"]["emailAddress"]
        self.assertEqual((p.returncode, acct_email), (0, "acct@acme.test"))
        for p_old in (self.creds, self.cfg): p_old.unlink()
        p, calls = self.login(forbid="", with_security=True, tok="plain", email="owner@acme.test")
        self.assertEqual((p.returncode, calls[0]["dir"], self.tok()), (0, None, "plain"))

    def test_commit_pair_rollback_and_target_checks(self):
        stage_login = runpy.run_path(str(STAGE))
        sa, sb = self.root / "sa.json", self.root / "sb.json"
        da, db = self.root / "live/a.json", self.root / "live/b.json"
        da.parent.mkdir()
        for path, text in ((sa, creds_json("tok-new")), (sb, cfg_json("ok@acme.test")),
                           (da, creds_json("tok-old")), (db, '{"keep":1}'), (da.parent / ".stage-other", "keep")):
            path.write_text(text)
        pair = lambda a, b: stage_login["commit_pair"](str(sa), str(a), "claudeAiOauth.accessToken", str(sb), str(b), "oauthAccount")
        leftovers = lambda: sorted(p.name for p in da.parent.glob(".stage-*"))
        seen, fail_rb, real_replace = [], False, os.replace
        def fail_second(src, dst):
            seen.append(signal.SIGTERM in signal.pthread_sigmask(signal.SIG_BLOCK, set()))
            if len(seen) == 2 or (fail_rb and len(seen) == 3): raise OSError("injected replace failure")
            return real_replace(src, dst)
        with mock.patch("os.replace", side_effect=fail_second):
            self.assertEqual((pair(da, db), seen, da.read_text(), db.read_text(), leftovers()),
                             (1, [True, True, True], creds_json("tok-old"), '{"keep":1}', [".stage-other", ".stage-pair.lock"]))
            self.assertNotIn(signal.SIGTERM, signal.pthread_sigmask(signal.SIG_BLOCK, set()))
            da.unlink()
            seen.clear()
            self.assertEqual((pair(da, db), da.exists(), db.read_text(), leftovers()),
                             (1, False, '{"keep":1}', [".stage-other", ".stage-pair.lock"]))
            da.write_text(creds_json("tok-old"))
            fail_rb = True
            seen.clear()
            self.assertEqual((pair(da, db), [p.read_text() for p in da.parent.glob(".stage-*")
                                             if p.name not in (".stage-other", ".stage-pair.lock")]),
                             (1, [creds_json("tok-old")]))
        alias, sub, lock = self.root / "live/alias.json", self.root / "live/sub", da.parent / ".stage-pair.lock"
        alias.symlink_to(db)
        sub.mkdir()
        fifo = self.root / "fifo-dir/.stage-pair.lock"
        fifo.parent.mkdir()
        os.mkfifo(fifo)
        self.assertEqual((pair(alias, db), pair(da, sub), pair(lock, db), pair(da, lock),
                          stage_login["has_json"](str(fifo), "a"), pair(fifo.parent / "a", fifo.parent / "b")),
                         (1, 1, 1, 1, 1, 1))

if __name__ == "__main__":
    unittest.main()
