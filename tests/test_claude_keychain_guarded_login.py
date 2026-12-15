"""adapters/claude.sh's guarded login on the macOS Keychain: claude signs in to a stage item kc-exec-locked holds, a
checked email moves it over the live login, and however the login is stopped the stage item goes before its dir."""

import base64, fcntl, json, os, pty, shutil, signal, subprocess, sys, tempfile, termios, time, unittest
from pathlib import Path
from test_claude_keychain_read import ADAPTER, FAKE_SECURITY, OWNER, STAGE, oauth, svc_for
sys.path.insert(0, str(ADAPTER.parents[1]))
from agentkit import pty_relay

FAKE_CLAUDE = f'''#!{sys.executable}
import base64, hashlib, json, os, runpy, signal, subprocess, sys, time, unicodedata
env, cdir, mode, null = os.environ, os.environ["CLAUDE_CONFIG_DIR"], os.environ.get("MODE"), subprocess.DEVNULL
svc = "Claude Code-credentials-" + hashlib.sha256(unicodedata.normalize("NFC", cdir).encode()).hexdigest()[:8]
def put(tok, n=1):
    rows, raw = json.loads(open(env["KC_DB"]).read()) if os.path.exists(env["KC_DB"]) else [], json.dumps({{"claudeAiOauth": {{"accessToken": tok}}}})
    open(env["KC_DB"], "w").write(json.dumps(rows + [[svc, {OWNER!r}, base64.b64encode(raw.encode()).decode()]] * n))
stage = runpy.run_path({str(STAGE)!r})
try: os.close(stage["_kc_lock_open"](svc, blocking=False)); locked = False
except BlockingIOError: locked = True
rec = dict(pid=os.getpid(), ppid=os.getppid(), locked=locked, lock=stage["_kc_lock_path"](svc), secure=env.get("CLAUDE_SECURESTORAGE_CONFIG_DIR"),
           fg=os.tcgetpgrp(0) == os.getpgrp(), ignored=[signal.getsignal(s) == signal.SIG_IGN for s in (signal.SIGINT, signal.SIGQUIT, signal.SIGTTOU)])
if mode == "browser":   # what a login opens outlives it, holding every descriptor claude had
    rec["browser"] = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=null, stdout=null, stderr=null, close_fds=False).pid
if "EMAIL" in env: open(os.path.join(cdir, ".claude.json"), "w").write(json.dumps({{"oauthAccount": {{"emailAddress": env["EMAIL"]}}}}))
if "TOK" in env: put(env["TOK"], int(env.get("DUPS", 1)))
def late(*_):   # a write in flight at the stop, slow as a Keychain round trip, lands once the first cleanup took the dir
    while os.path.exists(cdir): time.sleep(0.01)
    time.sleep(0.5); put("late"); open(env["NOTE"], "w").close(); sys.exit(1)
if mode in ("hang", "late"): signal.signal(signal.SIGTERM, late if mode == "late" else lambda *_: time.sleep(60))
open(env["REC"] + ".tmp", "w").write(json.dumps(rec)); os.replace(env["REC"] + ".tmp", env["REC"])
if mode in ("hang", "late", "wait"): time.sleep(60)
if "RC" in env: sys.exit(int(env["RC"]))
'''

# python3 refusing, pausing or telling as PY_SHIM asks; security holding the live write (or HOLD's) till STALL, or a find's FIND_RC
SHIM = f'''#!{sys.executable}
import os, sys, time
a, env, name, mode = sys.argv[1:], os.environ, os.path.basename(sys.argv[0]), os.environ.get("PY_SHIM")
real, finisher = {sys.executable!r} if name == "python3" else env["FAKE_SECURITY"], a[:2] == ["-I", "-c"] and "os.setsid" in a[2]
note = lambda: open(env["NOTE"], "w").close()
if name == "security":
    while a[:1] == [env.get("HOLD", "-i")] and "STALL" in env and not os.path.exists(env["STALL"]): note(); time.sleep(0.02)
    if len(a) == 5 and a[0] == "find-generic-password" and "FIND_RC" in env: sys.exit(int(env["FIND_RC"]))
elif mode == "nopwd" and any("getpwuid" in x for x in a) or mode == "fail" and (finisher or a[2:3] == ["kc-delete"]): sys.exit(127)
elif mode == "pause" and finisher: note(); time.sleep(60)
elif mode == "flock" and a[2:3] == ["commit-keychain"]:
    import fcntl, runpy; flock, sys.argv = fcntl.flock, a[1:]
    fcntl.flock = lambda fd, op: (op & fcntl.LOCK_NB or note(), flock(fd, op))[1]; runpy.run_path(a[1], run_name="__main__")
os.execv(real, [real, *a])
'''

class GuardedKeychainLogin(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="kc-guard-"))).resolve()
        for name in ("home", "bin", "shim", "tmp"): (self.root / name).mkdir()
        self.home, self.tmp, self.db, self.rec, self.note, self.stall = (self.root / n for n in ("home", "tmp", "kc.json", "rec.json", "note", "stall"))
        for path, body in (("bin/security", FAKE_SECURITY), ("bin/claude", FAKE_CLAUDE), ("shim/python3", SHIM), ("shim/security", SHIM)):
            (self.root / path).write_text(body); (self.root / path).chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "AGENTKIT_"))}
        self.env.update(HOME=str(self.home), PATH=f"{self.root}/bin:{self.env['PATH']}", TMPDIR=str(self.tmp), KC_DB=str(self.db),
                        REC=str(self.rec), NOTE=str(self.note), FAKE_SECURITY=str(self.root / "bin/security"),
                        AGENTKIT_FORBID_EMAILS="Owner@Acme.Test\tmain", CLAUDE_SECURESTORAGE_CONFIG_DIR=str(self.root / "bad"))
        self.shimmed, self.jobs = f"{self.root}/shim:{self.env['PATH']}", self.root / "jobs.sh"
        self.jobs.write_text("set -m\n")   # as a BASH_ENV: job control in every bash the login runs

    def start(self, *args, cmd=None, **env):   # the adapter leading a session of its own, on a terminal it controls
        master, slave = pty.openpty(); self.rec.unlink(missing_ok=True)
        with open(self.root / "out", "w") as out, open(self.root / "err", "a") as err:
            p = subprocess.Popen(cmd or ["bash", str(ADAPTER), "login", *args], stdin=slave, stdout=out, stderr=err,
                                 env={**self.env, **env}, preexec_fn=lambda: (os.setsid(), fcntl.ioctl(0, termios.TIOCSCTTY, 0)))
        os.close(slave)
        self.addCleanup(os.close, master)
        self.addCleanup(lambda: p.poll() is None and (os.killpg(p.pid, signal.SIGKILL), p.wait()))
        return p, master

    def login(self, *args, **env): return self.start(*args, **env)[0].wait(30), (self.root / "out").read_text()

    def until(self, done):
        end = time.monotonic() + 30
        while not done(): self.assertLess(time.monotonic(), end, (self.root / "err").read_text()); time.sleep(0.01)

    def record(self): self.until(self.rec.exists); return json.loads(self.rec.read_text())

    def tokens(self):   # (service, access token) of each Keychain item
        rows = json.loads(self.db.read_text()) if self.db.exists() else []
        return [(svc, json.loads(base64.b64decode(raw))["claudeAiOauth"]["accessToken"]) for svc, _, raw in rows]

    def staged(self): return sorted(p.name for p in self.tmp.iterdir())

    def test_fast_path_checks_the_email_and_needs_the_keychain_account_first(self):
        cfg, creds = self.home / ".claude.json", self.home / ".claude/.credentials.json"
        email = lambda e: cfg.write_text(json.dumps({"oauthAccount": {"emailAddress": e}}))
        email("ok@acme.test")
        self.db.write_text(json.dumps([[svc_for(None), OWNER, base64.b64encode(oauth("live")).decode()]]))
        self.assertEqual(self.login(), (0, "claude: already logged in\n"))   # from the Keychain
        self.db.unlink(); creds.parent.mkdir(); creds.write_bytes(oauth("file"))
        self.assertEqual(self.login(), (0, "claude: already logged in\n"))   # from the file
        for refuse in (lambda: email("OWNER@acme.test"), cfg.unlink):   # a forbidden email, or none written down
            refuse(); self.assertEqual(self.login(), (1, ""))
        email("ok@acme.test")   # with no Keychain account to name, the file's yes is never reached
        self.assertEqual((self.login(PY_SHIM="nopwd", PATH=self.shimmed), self.rec.exists()), ((1, ""), False))

    def test_login_and_again_per_profile_commit_only_an_allowed_login(self):
        for env, cdir in (({}, None), ({"AGENTKIT_ACCOUNT": "two"}, self.home / ".claude-two")):
            live, creds, cfg = svc_for(cdir and str(cdir)), (cdir or self.home / ".claude") / ".credentials.json", (cdir or self.home) / ".claude.json"
            email = lambda: json.loads(cfg.read_text())["oauthAccount"]["emailAddress"]
            self.db.unlink(missing_ok=True)
            self.assertEqual(self.login(**env, TOK="tok-a", EMAIL="a@acme.test", MODE="browser")[0], 0)
            rec = self.record()
            os.kill(rec["browser"], 0); self.addCleanup(os.kill, rec["browser"], signal.SIGKILL)   # it runs on, never holding the lock
            with open(rec["lock"]) as lock: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual((rec["locked"], rec["fg"], rec["ignored"], rec["secure"], self.tokens(), email(), self.staged()),
                             (True, True, [False] * 3, None, [(live, "tok-a")], "a@acme.test", []), env)
            creds.write_bytes(oauth("stale"))
            for tok, mail, rc in (("tok-b", "OWNER@acme.TEST", 1), (None, "b@acme.test", 1), ("tok-c", "c@acme.test", 0)):
                self.assertEqual(self.login("again", **env, EMAIL=mail, **({"TOK": tok} if tok else {}))[0], rc, (env, mail))
                self.assertEqual((self.tokens(), creds.exists() and creds.read_bytes(), email(), self.staged()),
                                 ([(live, tok if rc == 0 else "tok-a")], rc == 1 and oauth("stale"), mail if rc == 0 else "a@acme.test", []), (env, mail))

    def test_stage_dir_goes_only_once_the_keychain_says_its_item_is_gone(self):
        for extra, rc, kept, left in (({"FIND_RC": "36"}, 1, True, 0), ({"DUPS": "16"}, 1, False, 0), ({"DUPS": "17"}, 1, True, 1),
                                      ({"DUPS": "3", "RC": "9"}, 9, False, 0)):   # a login claude fails is cleaned up alike
            self.db.unlink(missing_ok=True)
            self.assertEqual(self.login(TOK="t", EMAIL="owner@acme.test", PATH=self.shimmed, **extra)[0], rc, extra)
            self.assertEqual((len(self.staged()), len(self.tokens())), (int(kept), left), extra)
            for d in self.tmp.iterdir(): shutil.rmtree(d)

    def test_sigterm_stops_the_adapter_alone_and_waits_out_a_write_in_flight(self):
        status = self.root / "status"
        pipe = ["bash", "-c", 'bash "$0" login | tee "$1"; echo "${PIPESTATUS[*]}" >"$2"', str(ADAPTER), str(self.root / "tee"), str(status)]
        p, _ = self.start(cmd=pipe, TOK="t", EMAIL="ok@acme.test", MODE="wait")
        os.kill(self.record()["ppid"], signal.SIGTERM)   # the adapter, beside tee in its pipeline's group
        self.assertEqual((p.wait(30), status.read_text(), self.tokens(), self.staged()), (0, "143 0\n", [], []))
        p, _ = self.start(EMAIL="ok@acme.test", MODE="late")
        self.record()
        os.kill(p.pid, signal.SIGTERM)   # the write claude has in flight lands after the first cleanup; the second takes it
        self.assertEqual((p.wait(30), self.note.exists(), self.tokens(), self.staged()), (143, True, [], []))

    def test_a_hung_claude_stopped_on_pty_relays_schedule_still_leaves_no_stage(self):
        for hold in ({}, {"HOLD": "delete-generic-password", "STALL": str(self.stall), "PATH": self.shimmed}):
            p, _ = self.start(TOK="t", EMAIL="ok@acme.test", MODE="hang", **hold)
            rec = self.record()
            self.assertTrue(pty_relay._stop_pgrp(p, p.pid, signal.SIGTERM, extra_pgrps=lambda: {rec["pid"]}))
            if hold: self.stall.touch(); self.until(lambda: not self.staged())   # a Keychain answering once all is killed
            self.assertEqual((self.tokens(), self.staged()), ([], []), hold)

    def test_a_stop_before_the_commit_begins_cancels_it(self):
        (self.home / ".claude").mkdir()
        with open(self.home / ".claude/.stage-pair.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)   # the commit waits here, its flock call telling the test
            for shim, key, jobs in (("pause", None, ""), ("flock", None, ""), ("flock", b"\x03", ""), ("flock", b"\x03", str(self.jobs))):
                self.note.unlink(missing_ok=True)
                p, tty = self.start(TOK="t", EMAIL="ok@acme.test", PY_SHIM=shim, PATH=self.shimmed, BASH_ENV=jobs)
                self.until(self.note.exists)
                os.write(tty, key) if key else os.kill(p.pid, signal.SIGTERM)
                self.assertEqual((p.wait(30), self.tokens(), self.staged()), (143, [], []), (shim, key))

    def test_a_commit_begun_completes_whatever_stops_the_login(self):
        for stop in ("term", "kill"):
            for path in (self.db, self.note, self.stall): path.unlink(missing_ok=True)
            p, _ = self.start(TOK=stop, EMAIL="ok@acme.test", STALL=str(self.stall), PATH=self.shimmed)
            self.until(self.note.exists)
            if stop == "term": os.kill(p.pid, signal.SIGTERM); time.sleep(0.3)   # forwarded before the write ends
            else: self.assertTrue(pty_relay._stop_pgrp(p, p.pid, signal.SIGTERM))   # TERM, then KILL a second on
            self.stall.touch()
            self.until(lambda: not self.staged())
            self.assertEqual((p.wait(30), self.tokens(), json.loads((self.home / ".claude.json").read_text())["oauthAccount"]),
                             (0 if stop == "term" else -signal.SIGKILL, [(svc_for(None), stop)], {"emailAddress": "ok@acme.test"}))

    def test_errexit_job_control_a_failed_finisher_and_a_denied_cleanup(self):
        denied = json.dumps({"delete-generic-password": [36, "denied\n", False]})
        for env, rc, left in (({"SHELLOPTS": "errexit"}, 0, 0), ({"BASH_ENV": str(self.jobs)}, 0, 0),
                              ({"PY_SHIM": "fail", "PATH": self.shimmed}, 127, 0), ({"KC_FAULT": denied}, 0, 1)):
            self.db.unlink(missing_ok=True)
            self.assertEqual(self.login(TOK="t", EMAIL="ok@acme.test", **env)[0], rc, env)
            self.assertEqual((dict(self.tokens()).get(svc_for(None)), len(self.tokens()), len(self.staged())),
                             ("t" if rc == 0 else None, (rc == 0) + left, left), env)

if __name__ == "__main__":
    unittest.main()
