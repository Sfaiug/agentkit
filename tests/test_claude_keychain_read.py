"""Per-profile Keychain readers in adapters/claude.sh and account-scoped helpers in tools/stage_login.py."""

import base64, hashlib, json, os, pwd, shlex, subprocess, sys, tempfile, unicodedata, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ADAPTER, STAGE = REPO / "adapters/claude.sh", REPO / "tools/stage_login.py"
FRESH, LAPSED, ENDS, OWNER = 4_102_444_800_000, 1_000_000_000_000, 1_893_456_000_000, pwd.getpwuid(os.getuid()).pw_name

FAKE_SECURITY = f'''#!{sys.executable}
import base64, json, os, shlex, sys
from pathlib import Path
db, fault = Path(os.environ["KC_DB"]), json.loads(os.environ.get("KC_FAULT", "{{}}"))
rows = json.loads(db.read_text()) if db.exists() else []
def shown(b):
    t = "".join(chr(c) if 31 < c < 127 and c != 92 else "\\%03o" % c for c in b)
    return (f'"{{t}}"' if b else "") if t == b.decode("latin-1") else f'0x{{b.hex().upper()}}  "{{t}}"'
def act(verb, args):
    if verb in fault and not fault[verb][2]: sys.stderr.write(fault[verb][1]); return fault[verb][0]
    o, it = {{}}, iter(args)
    for a in it:
        if a in ("-s", "-a", "-w", "-X"): o[a] = next(it)
        elif a in ("-g", "-U"): o[a] = True
    if verb == "add-generic-password":
        raw = base64.b64encode(o["-w"].encode() if "-w" in o else bytes.fromhex(o["-X"])).decode()
        rows[:] = [r for r in rows if (r[0], r[1]) != (o["-s"], o["-a"])] + [[o["-s"], o["-a"], raw]]
        db.write_text(json.dumps(rows)); return 0
    i = next((i for i, r in enumerate(rows) if r[0] == o.get("-s") and o.get("-a", r[1]) == r[1]), None)
    if i is None: sys.stderr.write("security: could not be found\\n"); return 44
    if verb == "delete-generic-password":
        rows.pop(i); db.write_text(json.dumps(rows))
        return (sys.stderr.write(fault[verb][1]), fault[verb][0])[1] if verb in fault else 0
    if "-g" in o:
        sys.stdout.write('    "acct"<blob>=' + (shown(rows[i][1].encode()) or "<NULL>") + "\\n")
        sys.stderr.write("password: " + shown(base64.b64decode(rows[i][2])) + "\\n")
    else: sys.stdout.write('class: "genp"\\n')
    return 0
lines = [shlex.split(l) for l in sys.stdin.read().splitlines() if l.strip()] if sys.argv[1:2] == ["-i"] else [sys.argv[1:]]
sys.exit(next((rc for p in lines if (rc := act(p[0], p[1:]))), 0))
'''

FAKE_CLAUDE = f'''#!{sys.executable}
import base64, hashlib, json, os, pwd, sys, unicodedata
from pathlib import Path
env = os.environ
with open(env["CLAUDE_LOG"], "a") as fh:
    fh.write(json.dumps({{"dir": env.get("CLAUDE_CONFIG_DIR"), "secure": env.get("CLAUDE_SECURESTORAGE_CONFIG_DIR")}}) + "\\n")
if "--model" in sys.argv and "haiku" in sys.argv:
    db = Path(env["KC_DB"]); rows = json.loads(db.read_text()) if db.exists() else []; cdir = env.get("CLAUDE_CONFIG_DIR")
    svc = "Claude Code-credentials" if cdir is None else "Claude Code-credentials-" + hashlib.sha256(unicodedata.normalize("NFC", cdir).encode()).hexdigest()[:8]
    acct = pwd.getpwuid(os.getuid()).pw_name
    raw = base64.b64encode(json.dumps({{"claudeAiOauth": {{"accessToken": "renewed", "refreshToken": "r2", "expiresAt": {FRESH}}}}}, indent=2).encode()).decode()
    rows[:] = [r for r in rows if (r[0], r[1]) != (svc, acct)] + [[svc, acct, raw]]; db.write_text(json.dumps(rows))
elif "-p" in sys.argv: print('{{"type":"result","result":"ok","session_id":"s1"}}')
'''

FAKE_CURL = f'''#!{sys.executable}
import json, os, sys
with open(os.environ["CURL_LOG"], "a") as fh: fh.write(sys.stdin.read())
print(json.dumps({{"data": [{{"id": "claude-opus-5-5", "display_name": "Claude Opus 5.5", "capabilities": {{"effort": {{"supported": True, "high": {{"supported": True}}}}}}}}], "has_more": False}}))
'''

svc_for = lambda d: "Claude Code-credentials" if d is None else "Claude Code-credentials-" + hashlib.sha256(unicodedata.normalize("NFC", d).encode()).hexdigest()[:8]
oauth = lambda tok, exp=FRESH, **x: json.dumps({"claudeAiOauth": {"accessToken": tok, "expiresAt": exp, **x}}, indent=2).encode()

class ClaudeKeychainRead(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="kc-read-")))
        self.home, self.bin, self.db = self.root / "home", self.root / "bin", self.root / "kc.json"
        self.claude_log, self.curl_log = self.root / "claude.jsonl", self.root / "curl.log"
        self.home.mkdir(); self.bin.mkdir()
        for name, body in (("security", FAKE_SECURITY), ("claude", FAKE_CLAUDE), ("curl", FAKE_CURL)):
            (p := self.bin / name).write_text(body); p.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if k not in (
            "CLAUDE_CONFIG_DIR", "CLAUDE_SECURESTORAGE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "AGENTKIT_ACCOUNT")}
        self.env.update(HOME=str(self.home), PATH=f"{self.bin}{os.pathsep}{self.env.get('PATH', '')}",
                        KC_DB=str(self.db), CLAUDE_LOG=str(self.claude_log), CURL_LOG=str(self.curl_log))

    def put(self, svc, raw, acct=OWNER, dup=False):
        rows = json.loads(self.db.read_text()) if self.db.exists() else []
        if not dup: rows = [r for r in rows if (r[0], r[1]) != (svc, acct)]
        rows.append([svc, acct, base64.b64encode(raw).decode()]); self.db.write_text(json.dumps(rows))

    def run_cmd(self, argv, extra=None, **kw):
        return subprocess.run(argv, env={**self.env, **(extra or {})}, capture_output=True, timeout=30, **kw)

    def test_stage_login_keychain_read_and_account_scoped_delete(self):
        for svc, raw in (("s-ascii", b'{"k":"v"}'), ("s-multi", oauth("tok")), ("s-empty", b"")):
            self.put(svc, raw); p = self.run_cmd([sys.executable, "-I", str(STAGE), "keychain-read", svc])
            self.assertEqual((p.returncode, p.stdout), (0, raw), svc)
        self.assertEqual(self.run_cmd([sys.executable, "-I", str(STAGE), "keychain-read", "missing"]).returncode, 1)
        self.assertEqual(self.run_cmd([sys.executable, "-I", str(STAGE), "keychain-read", "s-ascii"],
            {"KC_FAULT": json.dumps({"find-generic-password": [36, "denied\n", False]})}).returncode, 1)
        self.db.unlink(); sa, sb, da, db = (self.root / n for n in ("sa.json", "sb.json", "da.json", "db.json"))
        sa.write_text('{"k":"new"}'); sb.write_text('{"m":{"e":"a@acme.test"}}'); da.write_text('{"k":"old"}'); db.write_text('{"keep":1}')
        self.put("shared", b"mine", "alice"); self.put("shared", b"theirs", "bob")
        pair = lambda extra=None: self.run_cmd([sys.executable, "-I", str(STAGE), "commit-pair",
            str(sa), str(da), "k", str(sb), str(db), "m", "--delete-keychain", "shared", "--delete-keychain-acct", "alice"], extra)
        for fault in ({"delete-generic-password": [51, "denied\n", True]}, {"find-generic-password": [51, "denied\n", False]}):
            self.assertEqual(pair({"KC_FAULT": json.dumps(fault)}).returncode, 1, fault)
            self.assertEqual((da.read_text(), db.read_text(), {(r[0], r[1]) for r in json.loads(self.db.read_text())}),
                             ('{"k":"old"}', '{"keep":1}', {("shared", "alice"), ("shared", "bob")}), fault)
        self.assertEqual((pair().returncode, [(r[0], r[1]) for r in json.loads(self.db.read_text())]), (0, [("shared", "bob")]))
        self.assertEqual(self.run_cmd([sys.executable, "-I", str(STAGE), "keychain-read", "shared", "bob"]).stdout, b"theirs")

    def test_claude_profiles_verbs_renewal_and_securestorage(self):
        custom = f"{self.root}/./cafe\u0301/"
        profiles = [("default", None, {}), ("empty", "", {"CLAUDE_CONFIG_DIR": ""}),
                    ("named", str(self.home / ".claude-two"), {"AGENTKIT_ACCOUNT": "two"}), ("custom", custom, {"CLAUDE_CONFIG_DIR": custom})]
        for name, raw_dir, env in profiles:
            svc = svc_for(raw_dir); self.db.unlink(missing_ok=True); self.curl_log.unlink(missing_ok=True)
            self.put(svc, oauth(f"tok-{name}", refreshToken="r1", refreshTokenExpiresAt=ENDS, subscriptionType="pro"))
            self.assertEqual(self.run_cmd(["bash", str(ADAPTER), "auth"], env, text=True).returncode, 0, name)
            if name == "default":
                (ro := self.root / "ro.sh").write_text("readonly CDPATH\n")
                p_cd = self.run_cmd(["bash", "adapters/claude.sh", "auth"], {**env, "CDPATH": ".", "BASH_ENV": str(ro)}, cwd=REPO, text=True)
                self.assertEqual((p_cd.returncode, p_cd.stderr), (0, ""))
            end = json.loads(self.run_cmd(["bash", str(ADAPTER), "login-end"], env, text=True).stdout)
            self.assertEqual((end["ends"], end["plan"]), (ENDS // 1000, "pro"), name)
            (lent := self.root / f"lent-{name}").mkdir()
            self.assertEqual(self.run_cmd(["bash", str(ADAPTER), "lend", str(lent)], env, text=True).returncode, 0, name)
            self.assertEqual(json.loads((lent / ".claude/.credentials.json").read_text())["claudeAiOauth"]["accessToken"], f"tok-{name}")
            self.assertEqual(self.run_cmd(["bash", str(ADAPTER), "models"], env, text=True).returncode, 0, name)
            self.assertIn(f"Bearer tok-{name}", self.curl_log.read_text(), name)
            p_in = self.run_cmd(["bash", str(ADAPTER), "login"], env, text=True)
            self.assertEqual((p_in.returncode, p_in.stdout.strip()), (0, "claude: already logged in"), name)
            self.put(svc, b"")   # empty Keychain item must not satisfy unguarded login
            self.assertEqual(self.run_cmd(["bash", str(ADAPTER), "login"], env, stdin=subprocess.DEVNULL, text=True).returncode, 1, name)
            if name == "named":
                self.db.unlink(missing_ok=True); self.put(svc, oauth("own")); self.put(svc, oauth("second"), dup=True)
                self.put(svc, oauth("other"), "other"); self.put(svc_for(None), oauth("keep"))
                self.assertEqual(self.run_cmd(["bash", str(ADAPTER), "forget"], {**env, "KC_FAULT": json.dumps({"delete-generic-password": [36, "denied\n", False]})}, text=True).returncode, 1)
                self.assertEqual((self.run_cmd(["bash", str(ADAPTER), "forget"], env, text=True).returncode,
                    [(r[0], r[1]) for r in json.loads(self.db.read_text())], self.run_cmd(["bash", str(ADAPTER), "auth"], env, text=True).returncode,
                    self.run_cmd(["bash", str(ADAPTER), "login"], env, stdin=subprocess.DEVNULL, text=True).returncode,
                    self.run_cmd(["bash", str(ADAPTER), "lend", str(self.root / "lent-gone")], env, text=True).returncode),
                    (0, [(svc, "other"), (svc_for(None), OWNER)], 1, 1, 1))
            if name != "empty":
                self.claude_log.unlink(missing_ok=True); self.put(svc, oauth(f"old-{name}", exp=LAPSED, refreshToken="r1"))
                p_ren = self.run_cmd(["bash", str(ADAPTER), "auth"], {**env, "CLAUDE_SECURESTORAGE_CONFIG_DIR": "/bad"}, text=True)
                calls = [json.loads(l) for l in self.claude_log.read_text().splitlines()]
                self.assertEqual((p_ren.returncode, len(calls), calls[0]["dir"], calls[0]["secure"]), (0, 1, raw_dir, None), name)
        self.claude_log.unlink(missing_ok=True); (pf := self.root / "p.txt").write_text("hi")
        self.assertEqual(self.run_cmd(["bash", str(ADAPTER), "run", "opus", "high", str(self.root), str(pf), str(self.root / "out")],
            {"CLAUDE_SECURESTORAGE_CONFIG_DIR": "/bad"}, text=True).returncode, 0)
        self.assertIsNone(json.loads(self.claude_log.read_text().splitlines()[-1])["secure"])
        (rb := self.root / "rb.md").write_text("rules")
        inter = self.run_cmd(["bash", str(ADAPTER), "interactive", "opus", "high"], {"AGENTKIT_CLAUDE_CHECKED": "1", "AGENTKIT_RULEBOOK": str(rb)}, text=True)
        words = shlex.split(inter.stdout); i = words.index("-u", words.index("CLAUDE_CONFIG_DIR"))
        self.assertEqual((inter.returncode, words[i:i + 2]), (0, ["-u", "CLAUDE_SECURESTORAGE_CONFIG_DIR"]))

if __name__ == "__main__":
    unittest.main()
