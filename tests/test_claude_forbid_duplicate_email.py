"""Staged login email guard and commit-pair helper for adapters/claude.sh and tools/stage_login.py."""

import importlib.util, json, os, pty, shutil, signal, stat, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
ADAPTER, STAGE = REPO / "adapters/claude.sh", REPO / "tools/stage_login.py"
FAKE_CLAUDE = f'''#!{sys.executable}
import json, os, stat, sys
from pathlib import Path
cfg = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
cfg_json = Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".claude.json" if os.environ.get("CLAUDE_CONFIG_DIR") else Path.home() / ".claude.json"
with open(os.environ["FAKE_LOG"], "a") as fh:
    fh.write(json.dumps({{
        "dir": os.environ.get("CLAUDE_CONFIG_DIR"),
        "secure": os.environ.get("CLAUDE_SECURESTORAGE_CONFIG_DIR"),
        "mode": stat.S_IMODE(cfg.stat().st_mode) if cfg.exists() else None,
        "argv": sys.argv[1:],
    }}) + "\\n")
if sys.argv[1:3] == ["auth", "login"]:
    if "FAKE_CREDS" in os.environ:
        cfg.mkdir(parents=True, exist_ok=True)
        (cfg / ".credentials.json").write_text(os.environ["FAKE_CREDS"])
    if "FAKE_CFG" in os.environ:
        cfg_json.parent.mkdir(parents=True, exist_ok=True)
        cfg_json.write_text(os.environ["FAKE_CFG"])
'''
FAKE_SECURITY = f'''#!{sys.executable}
import os, sys
with open(os.environ["SEC_LOG"], "a") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")
sys.exit(1)
'''

def creds_json(tok="tok-1"): return json.dumps({"claudeAiOauth": {"accessToken": tok}})
def cfg_json(email, **extra): return json.dumps({**extra, "oauthAccount": {"emailAddress": email}})

def load_stage_module():
    spec = importlib.util.spec_from_file_location("stage_login", STAGE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

class ClaudeForbidDuplicateEmail(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="claude-forbid-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home, self.log, self.sec_log = self.root / "home", self.root / "claude.jsonl", self.root / "sec.log"
        self.bin, self.sec_bin = self.root / "bin", self.root / "sec-bin"
        for d in (self.home, self.bin, self.sec_bin): d.mkdir()
        for tool in ("bash", "env", "mktemp", "chmod", "rm", "grep"):
            src = shutil.which(tool)
            self.assertIsNotNone(src, tool)
            (self.bin / tool).symlink_to(src)
        (self.bin / "python3").symlink_to(sys.executable)
        (self.bin / "claude").write_text(FAKE_CLAUDE); (self.bin / "claude").chmod(0o755)
        (self.sec_bin / "security").write_text(FAKE_SECURITY); (self.sec_bin / "security").chmod(0o755)
        self.env = {"HOME": str(self.home), "PATH": str(self.bin), "TMPDIR": str(self.root),
                    "FAKE_LOG": str(self.log), "SEC_LOG": str(self.sec_log)}

    def run_cmd(self, cmd, *, forbid=None, creds=None, cfg=None, account=None, extra_env=None,
                with_security=False, umask=None, tty=False):
        env = dict(self.env)
        if with_security: env["PATH"] = f"{self.sec_bin}:{env['PATH']}"
        for k, v in (("AGENTKIT_FORBID_EMAILS", forbid), ("FAKE_CREDS", creds),
                     ("FAKE_CFG", cfg), ("AGENTKIT_ACCOUNT", account)):
            if v is not None: env[k] = v
        if extra_env: env.update(extra_env)
        pre = (lambda: os.umask(umask)) if umask is not None else None
        if not tty:
            return subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, preexec_fn=pre, timeout=30)
        p, s = pty.openpty()
        try: return subprocess.run(cmd, env=env, stdin=s, capture_output=True, text=True, preexec_fn=pre, timeout=30)
        finally: os.close(p); os.close(s)

    def login(self, *args, tty=True, **kw):
        self.log.unlink(missing_ok=True); self.sec_log.unlink(missing_ok=True)
        proc = self.run_cmd([str(self.bin / "bash"), str(ADAPTER), "login", *args], tty=tty, **kw)
        calls = [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []
        return proc, calls

    def test_guarded_email_securestorage_security_and_umask(self):
        forbid = "Owner@Acme.Test\tmain"
        creds, cfg = self.home / ".claude/.credentials.json", self.home / ".claude.json"
        p, calls = self.login(forbid=forbid, creds=creds_json(), cfg=cfg_json("OWNER@ACME.TEST"),
                              extra_env={"CLAUDE_SECURESTORAGE_CONFIG_DIR": str(self.root / "sec-store")})
        self.assertEqual((p.returncode, creds.exists(), cfg.exists()), (1, False, False))
        self.assertIn("claude: OWNER@ACME.TEST is already added as main", p.stderr)
        self.assertEqual((calls[0]["secure"], calls[0]["mode"], Path(calls[0]["dir"]).exists()), (None, 0o700, False))
        p, calls = self.login(forbid=forbid, with_security=True, account="two", creds=creds_json(), cfg=cfg_json("ok@acme.test"))
        self.assertEqual((p.returncode, calls, self.sec_log.exists()), (1, [], False))
        p, _ = self.login(forbid=forbid, creds=creds_json("tok-u1"), cfg=cfg_json("fresh@acme.test"), umask=0o200)
        self.assertEqual((p.returncode, stat.S_IMODE(creds.parent.stat().st_mode),
                          stat.S_IMODE(creds.stat().st_mode), stat.S_IMODE(cfg.stat().st_mode),
                          stat.S_IMODE((creds.parent / ".stage-pair.lock").stat().st_mode)),
                         (0, 0o700, 0o600, 0o600, 0o600))
        p, _ = self.login("again", forbid=forbid, creds=creds_json("tok-u2"), cfg=cfg_json("fresh@acme.test"), umask=0o200)
        self.assertEqual((p.returncode, json.loads(creds.read_text())["claudeAiOauth"]["accessToken"]), (0, "tok-u2"))

    def test_0100_fast_path_and_invalid_inputs_refused(self):
        forbid = "Owner@Acme.Test\tmain"
        cdir = self.home / ".claude"; creds, cfg = cdir / ".credentials.json", self.home / ".claude.json"
        cdir.mkdir(mode=0o700); self.addCleanup(lambda: cdir.chmod(0o700))
        creds.write_text(creds_json("tok-ok")); cfg.write_text(cfg_json("fresh@acme.test", keep=42))
        cdir.chmod(0o100)
        p, calls = self.login(forbid=forbid, tty=False)
        self.assertEqual((p.returncode, p.stdout, calls), (0, "claude: already logged in\n", []))
        cfg.write_text(cfg_json("owner@acme.test"))
        p, calls = self.login(forbid=forbid, tty=False)
        self.assertEqual((p.returncode, p.stdout, calls), (1, "", []))
        cdir.chmod(0o700)
        cfg.write_text(cfg_json("keep@acme.test", keep=42))
        p, _ = self.login("again", forbid=forbid, creds=creds_json("   "), cfg=cfg_json("new@acme.test"))
        self.assertEqual((p.returncode, json.loads(creds.read_text())["claudeAiOauth"]["accessToken"]), (1, "tok-ok"))
        cfg.write_text("{corrupt")
        p, _ = self.login("again", forbid=forbid, creds=creds_json("tok-new"), cfg=cfg_json("new@acme.test"))
        self.assertEqual((p.returncode, cfg.read_text(), json.loads(creds.read_text())["claudeAiOauth"]["accessToken"]),
                         (1, "{corrupt", "tok-ok"))
        cfg.unlink(); dangling = self.root / "missing-cfg.json"; cfg.symlink_to(dangling)
        p, _ = self.login("again", forbid=forbid, creds=creds_json("tok-new"), cfg=cfg_json("new@acme.test"))
        self.assertEqual((p.returncode, dangling.exists(), cfg.is_symlink(),
                          json.loads(creds.read_text())["claudeAiOauth"]["accessToken"]), (1, False, True, "tok-ok"))

    def test_allowed_commit_preserves_keys_and_unguarded_unchanged(self):
        forbid = "Owner@Acme.Test\tmain"
        creds, cfg = self.home / ".claude/.credentials.json", self.home / ".claude.json"
        big_digits = "9" * 5000
        cfg.write_text('{"numStartups": 7, "big": ' + big_digits + ', "oauthAccount": {"emailAddress": "old@acme.test"}}')
        p, _ = self.login(forbid=forbid, creds=creds_json("tok-new"), cfg=cfg_json("new@acme.test", ignored=True))
        self.assertEqual(p.returncode, 0, p.stderr)
        saved_raw = cfg.read_text()
        self.assertIn(big_digits, saved_raw)
        saved = json.loads(saved_raw.replace(big_digits, "0"))
        self.assertEqual((saved["numStartups"], saved["oauthAccount"], "ignored" in saved),
                         (7, {"emailAddress": "new@acme.test"}, False))
        p, _ = self.login(forbid=forbid, account="two", creds=creds_json("tok-2"), cfg=cfg_json("acct@acme.test"))
        self.assertEqual((p.returncode, json.loads((self.home / ".claude-two/.claude.json").read_text())["oauthAccount"]["emailAddress"]),
                         (0, "acct@acme.test"))
        creds.unlink(); cfg.unlink()
        p, calls = self.login(forbid="", with_security=True, creds=creds_json("plain"), cfg=cfg_json("owner@acme.test"))
        self.assertEqual((p.returncode, calls[0]["dir"], json.loads(creds.read_text())["claudeAiOauth"]["accessToken"]),
                         (0, None, "plain"))

    def test_commit_pair_rollback_and_target_checks(self):
        mod = load_stage_module()
        sa, sb = self.root / "sa.json", self.root / "sb.json"
        sa.write_text(creds_json("tok-new")); sb.write_text(cfg_json("ok@acme.test"))
        da, db = self.root / "live/a.json", self.root / "live/b.json"
        da.parent.mkdir(); da.write_text(creds_json("tok-old")); db.write_text('{"keep":1}')
        other = da.parent / ".stage-other"; other.write_text("keep")
        seen, real_replace = [], os.replace
        def fail_second(src, dst):
            seen.append(signal.SIGTERM in signal.pthread_sigmask(signal.SIG_BLOCK, set()))
            if len(seen) == 2: raise OSError("injected second replace failure")
            return real_replace(src, dst)
        with mock.patch("os.replace", side_effect=fail_second):
            rc = mod.commit_pair(str(sa), str(da), "claudeAiOauth.accessToken", str(sb), str(db), "oauthAccount")
        leftovers = lambda: sorted(p.name for p in da.parent.glob(".stage-*"))
        self.assertEqual((rc, seen, da.read_text(), db.read_text(), leftovers()),
                         (1, [True, True, True], creds_json("tok-old"), '{"keep":1}', [".stage-other", ".stage-pair.lock"]))
        self.assertNotIn(signal.SIGTERM, signal.pthread_sigmask(signal.SIG_BLOCK, set()))
        da.unlink(); seen.clear()
        with mock.patch("os.replace", side_effect=fail_second):
            rc = mod.commit_pair(str(sa), str(da), "claudeAiOauth.accessToken", str(sb), str(db), "oauthAccount")
        self.assertEqual((rc, da.exists(), db.read_text(), leftovers()),
                         (1, False, '{"keep":1}', [".stage-other", ".stage-pair.lock"]))
        alias = self.root / "live/alias.json"; alias.symlink_to(db)
        sub = self.root / "live/sub"; sub.mkdir()
        self.assertEqual((mod.commit_pair(str(sa), str(alias), "claudeAiOauth.accessToken", str(sb), str(db), "oauthAccount"),
                          mod.commit_pair(str(sa), str(da), "claudeAiOauth.accessToken", str(sb), str(sub), "oauthAccount")), (1, 1))

if __name__ == "__main__":
    unittest.main()
