"""Staged login email guard and commit-pair helper for adapters/claude.sh and tools/stage_login.py."""

import hashlib, json, os, pty, runpy, shlex, shutil, signal, stat, subprocess, sys, tempfile, unittest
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
KEYCHAIN_SECURITY = f'''#!{sys.executable}
import os, shlex, sys
from pathlib import Path
home = Path(os.environ["HOME"])
def run_cmd(argv):
    if argv[0] == "find-generic-password":
        entry = home / argv[argv.index("-s") + 1]
        if entry.is_file():
            if "-w" in argv: print(entry.read_text())
            return 0
        return 44
    if argv[0] == "delete-generic-password":
        entry = home / argv[argv.index("-s") + 1]
        if entry.is_file():
            entry.unlink()
            return 0
        return 44
    if argv[0] == "add-generic-password":
        if os.environ.get("SEC_RO"): return 1
        svc = argv[argv.index("-s") + 1]
        (home / svc).write_bytes(bytes.fromhex(argv[argv.index("-X") + 1]))
        return 0
    return 1
if sys.argv[1] == "-i":
    rc = 0
    for line in sys.stdin:
        parts = shlex.split(line)
        if parts: rc = run_cmd(parts) or rc
    sys.exit(rc)
sys.exit(run_cmd(sys.argv[1:]))
'''
KEYCHAIN_CLAUDE = f'''#!{sys.executable}
import hashlib, json, os, sys
from pathlib import Path
assert sys.argv[1:3] == ["auth", "login"], sys.argv
home, directory = Path.home(), os.environ.get("CLAUDE_CONFIG_DIR")
storage = os.environ.get("CLAUDE_SECURESTORAGE_CONFIG_DIR", directory)
svc = "Claude Code-credentials" + ("-" + hashlib.sha256(storage.encode()).hexdigest()[:8] if storage else "")
if "NEW_TOKEN" in os.environ:
    (home / svc).write_text(json.dumps({{"claudeAiOauth": {{"accessToken": os.environ["NEW_TOKEN"],
                                                          "expiresAt": 4102444800000}}}}))
if "NEW_EMAIL" in os.environ:
    cfg = (Path(directory) if directory else home) / ".claude.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({{"oauthAccount": {{"emailAddress": os.environ["NEW_EMAIL"]}}}}))
'''

def kc_service(directory=None):
    return "Claude Code-credentials" + (
        "-" + hashlib.sha256(os.path.abspath(str(directory)).encode()).hexdigest()[:8] if directory else ""
    )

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
        mac_creds, mac_cfg = self.home / ".claude-mac/.credentials.json", self.home / ".claude-mac/.claude.json"
        self.assertEqual((p.returncode, calls[0]["secure"], calls[0]["mode"], Path(calls[0]["dir"]).exists(),
                          json.loads(mac_creds.read_text())["claudeAiOauth"]["accessToken"]),
                         (0, None, 0o700, False, "tok-1"))
        before_mac = (mac_creds.read_bytes(), mac_cfg.read_bytes())
        p, calls = self.login("again", with_security=True, account="mac", tok="tok-2", email="OWNER@ACME.TEST")
        self.assertEqual((p.returncode, len(calls), mac_creds.read_bytes(), mac_cfg.read_bytes()),
                         (1, 1, *before_mac))
        self.assertIn("claude: OWNER@ACME.TEST is already added as main", p.stderr)
        p, calls = self.login(with_security=True, account="mac", tty=False)
        self.assertEqual((p.returncode, p.stdout, calls), (0, "claude: already logged in\n", []))
        # Refused email-only, stale-email-with-new-token, and missing-email attempts leave live state untouched.
        self.assertEqual((self.login(with_security=True, email="fresh@acme.test")[0].returncode,
                          self.creds.exists(), self.cfg.exists()), (1, False, False))
        self.assertEqual((self.login("again", with_security=True, account="mac", tok="tok-3")[0].returncode,
                          mac_creds.read_bytes(), mac_cfg.read_bytes()), (1, *before_mac))
        self.assertEqual((self.login(with_security=True, account="noemail", tok="unverified")[0].returncode,
                          (self.home / ".claude-noemail/.credentials.json").exists()), (1, False))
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

    def test_macos_keychain_staging_profiles_override_and_rollback(self):
        for tool in ("jq", "cat", "date", "mkdir"):
            if not (self.bin / tool).exists():
                (self.bin / tool).symlink_to(shutil.which(tool))
        (self.sec_bin / "security").write_text(KEYCHAIN_SECURITY)
        (self.bin / "claude").write_text(KEYCHAIN_CLAUDE)
        # Existing Keychain entry without an access token is not treated as logged in.
        (self.home / kc_service()).write_text('{"claudeAiOauth":{}}')
        self.cfg.write_text(cfg_json("old@acme.test"))
        self.assertEqual(self.login(with_security=True, tty=False)[0].returncode, 1)
        (self.home / kc_service()).unlink()
        self.cfg.unlink()
        # Default, named account, and explicit CLAUDE_CONFIG_DIR profiles commit, pass auth seat & repeat login,
        # reject duplicate/read-only logins without mutating live state, and clear CLAUDE_SECURESTORAGE_CONFIG_DIR.
        other = self.home / ".claude-other"
        other_entry = self.home / kc_service(other)
        other_entry.write_text(creds_json("other-account"))
        other_before = other_entry.read_bytes()
        for label, account, cdir in (("default", None, None),
                                     ("team", "team", self.home / ".claude-team"),
                                     ("custom", None, self.home / "custom-claude")):
            entry = self.home / kc_service(cdir)
            cfg = (cdir / ".claude.json") if cdir else self.cfg
            base_env = {"CLAUDE_CONFIG_DIR": str(cdir)} if (cdir and not account) else {}
            # First-time duplicate refused with no Keychain or config mutation and no leftover stage entries.
            p, _ = self.login(with_security=True, account=account, extra_env={
                **base_env, "NEW_TOKEN": "dup", "NEW_EMAIL": "OWNER@ACME.TEST"})
            self.assertEqual((p.returncode, entry.exists(), cfg.exists()), (1, False, False), label)
            self.assertEqual([f.name for f in self.home.glob("Claude Code-credentials*")], [other_entry.name], label)
            # Read-only Keychain write is refused without writing config.
            p, _ = self.login(with_security=True, account=account, extra_env={
                **base_env, "SEC_RO": "1", "NEW_TOKEN": "ro", "NEW_EMAIL": "fresh@acme.test"})
            self.assertEqual((p.returncode, entry.exists(), cfg.exists()), (1, False, False), label)
            # Allowed login succeeds, ignores inherited CLAUDE_SECURESTORAGE_CONFIG_DIR, preserves existing config keys.
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text('{"keep": 7}\n')
            p, _ = self.login(with_security=True, account=account, extra_env={
                **base_env, "CLAUDE_SECURESTORAGE_CONFIG_DIR": str(other),
                "NEW_TOKEN": f"tok-{label}", "NEW_EMAIL": f"{label}@acme.test"})
            self.assertEqual((p.returncode, entry.exists(), other_entry.read_bytes()), (0, True, other_before), p.stderr)
            self.assertEqual(json.loads(cfg.read_text()), {"keep": 7, "oauthAccount": {"emailAddress": f"{label}@acme.test"}})
            auth = subprocess.run([str(self.bin / "bash"), str(ADAPTER), "auth", "seat"],
                                  env={**self.env, "PATH": f"{self.sec_bin}:{self.bin}",
                                       **base_env, "AGENTKIT_ACCOUNT": account or ""},
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
            self.assertEqual(auth.returncode, 0, auth.stdout + auth.stderr)
            repeat, _ = self.login(with_security=True, account=account, extra_env=base_env, tty=False)
            self.assertEqual((repeat.returncode, repeat.stdout), (0, "claude: already logged in\n"), repeat.stderr)
            # Duplicate re-login leaves live Keychain and config untouched.
            before_live = (entry.read_bytes(), cfg.read_bytes())
            p, _ = self.login("again", with_security=True, account=account, extra_env={
                **base_env, "NEW_TOKEN": "dup-2", "NEW_EMAIL": "OWNER@ACME.TEST"})
            self.assertEqual((p.returncode, entry.read_bytes(), cfg.read_bytes()), (1, *before_live), label)
            entry.unlink()
            cfg.unlink()
        # commit_keychain rolls back Keychain if replacing the config file fails.
        stage_login = runpy.run_path(str(STAGE))
        stage_svc, target_svc = "Claude Code-credentials-stage001", "Claude Code-credentials-target01"
        (self.home / stage_svc).write_text(creds_json("tok-new"))
        (self.home / target_svc).write_text(creds_json("tok-old"))
        sb, db = self.root / "kc-sb.json", self.root / "kc-live/cfg.json"
        sb.write_text(cfg_json("ok@acme.test"))
        db.parent.mkdir()
        db.write_text('{"keep":1}')
        env_patch = {"HOME": str(self.home), "PATH": f"{self.sec_bin}:{self.bin}"}
        with mock.patch.dict(os.environ, env_patch), mock.patch("os.replace", side_effect=OSError("fail replace")):
            rc = stage_login["commit_keychain"](stage_svc, target_svc, str(db.parent),
                                                "claudeAiOauth.accessToken", str(sb), str(db), "oauthAccount")
            self.assertEqual((rc, (self.home / target_svc).read_text(), db.read_text()),
                             (1, creds_json("tok-old"), '{"keep":1}'))
            (self.home / target_svc).unlink()
            rc = stage_login["commit_keychain"](stage_svc, target_svc, str(db.parent),
                                                "claudeAiOauth.accessToken", str(sb), str(db), "oauthAccount")
            self.assertEqual((rc, (self.home / target_svc).exists(), db.read_text()), (1, False, '{"keep":1}'))

if __name__ == "__main__":
    unittest.main()
