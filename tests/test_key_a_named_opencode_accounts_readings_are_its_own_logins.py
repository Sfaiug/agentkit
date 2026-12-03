"""A named OpenCode account's usage and models come from `opencode-<account>.db` (`--standalone`).

Black-box: fake `opencode` keeps each database apart (`OPENCODE_DB`), lists `models --standalone`
per database as 2.4.3 does, and logs any call without `--standalone`; fake `curl` answers MiMo's
console only for `opencode-second.db`'s key; `lend` refuses a named account.
"""
import json, os, subprocess, tempfile, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ADAPTER, FIXTURES = str(REPO / "adapters/opencode.sh"), REPO / "tests/fixtures"
FAKE_OPENCODE = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args, db_name = sys.argv[1:], os.environ.get("OPENCODE_DB", "opencode.db")
if "--standalone" not in args and os.environ.get("FAKE_SHARED_LOG"):
    with open(os.environ["FAKE_SHARED_LOG"], "a", encoding="utf-8") as fh: fh.write(json.dumps({"db": db_name, "argv": args}) + "\\n")
data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "opencode"
cfg_path = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode/opencode.json"
pos = [a for i, a in enumerate(args) if a != "--standalone" and a not in ("--format", "--method") and (i == 0 or args[i - 1] not in ("--format", "--method"))]
try: creds = json.loads((data / db_name).read_text(encoding="utf-8"))
except (FileNotFoundError, ValueError): creds = {}
try: cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
except (FileNotFoundError, ValueError): cfg = {}
env_p = [p for p, k in (("deepseek", "DEEPSEEK_API_KEY"), ("mimo", "MIMO_API_KEY")) if os.environ.get(k)]
if pos[:2] == ["auth", "list"]:
    if os.environ.get("FAKE_LIST_LOG"): open(os.environ["FAKE_LIST_LOG"], "a", encoding="utf-8").write(db_name + "\\n")
    print(json.dumps([{"id": p, "name": p.title(), "connections": [*([{"type": "credential", "id": f"cred_{p}", "label": p.title(), "method": "key"}] if p in creds else []), *([{"type": "env", "name": f"{p.upper()}_API_KEY"}] if p in env_p else [])]} for p in dict.fromkeys([*creds, *env_p])]))
elif pos[:2] == ["auth", "export"]:
    if os.environ.get("FAKE_LIST_LOG"): open(os.environ["FAKE_LIST_LOG"], "a", encoding="utf-8").write(db_name + "\\n")
    print(json.dumps([{"id": f"cred_{p}", "integrationID": p, "label": p, "active": True, "value": {"type": "key", "key": k}} for p, k in creds.items()]))
elif pos[:1] == ["models"]:
    table = {"deepseek": ["deepseek/deepseek-chat", "deepseek/local alias"], "mimo": ["mimo/mimo-v2.6-pro"]}
    cfg_p = {*(cfg.get("provider") or {}), *(cfg.get("providers") or {})}
    print("\\n".join(["opencode/big-pickle", *(m for p in dict.fromkeys([*creds, *cfg_p, *env_p]) for m in table.get(p, ()))]))
elif pos[:2] in (["api", "model.list"], ["api", "provider.list"]): print('{"data":[]}')
else: sys.stderr.write(f"fake opencode: {args}\\n"); sys.exit(2)
"""
FAKE_CURL = """#!/bin/sh
first=${1:-}; url=""; hf=""; prev=""
for a in "$@"; do [ "$prev" = "-H" ] && case "$a" in @*) hf=${a#@};; esac; case "$a" in https://*) url=$a;; esac; prev=$a; done
hdr=$([ -n "$hf" ] && cat "$hf" || true); [ -n "${FAKE_CURL_LOG:-}" ] && printf '%s|%s|%s\\n' "$first" "$url" "$hdr" >>"$FAKE_CURL_LOG"
[ "$hdr" = "Authorization: Bearer ${FAKE_ACCEPT_KEY:-}" ] || { printf '{"code":401}\\n401\\n'; exit 0; }
case "$url" in */tokenPlan/usage) cat "$FAKE_USAGE_BODY"; printf '\\n200\\n';; */tokenPlan/detail) cat "$FAKE_DETAIL_BODY"; printf '\\n200\\n';; *) printf '\\n404\\n';; esac
"""


class NamedOpencodeReadings(unittest.TestCase):
    def setUp(self):
        for d in (os.environ.get("TMPDIR", ""), tempfile.gettempdir(), "/tmp", "/var/tmp", str(REPO)):
            if d.startswith("/") and len(d) < 3500 and not {".", ".."}.intersection(d.split("/")) and all(32 <= ord(c) <= 126 and c != ":" for c in d):
                try: self.tmp = tempfile.TemporaryDirectory(prefix="ak-test-oc-read-", dir=d); break
                except OSError: pass
        else: self.tmp = tempfile.TemporaryDirectory(prefix="ak-test-oc-read-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name); self.home = self.root / "home"
        self.data, self.cfg_dir, self.bin = self.home / ".local/share/opencode", self.home / ".config/opencode", self.root / "bin"
        for d in (self.data, self.cfg_dir, self.bin): d.mkdir(parents=True)
        for name, body in (("opencode", FAKE_OPENCODE), ("curl", FAKE_CURL)):
            p = self.bin / name; p.write_text(body, encoding="utf-8"); p.chmod(0o755)
        self.shared_log, self.curl_log = self.root / "shared.jsonl", self.root / "curl.log"
        self.env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "AGENTKIT_ACCOUNT": "second", "FAKE_SHARED_LOG": str(self.shared_log), "FAKE_CURL_LOG": str(self.curl_log), "FAKE_USAGE_BODY": str(FIXTURES / "mimo-tokenplan-usage.json"), "FAKE_DETAIL_BODY": str(FIXTURES / "mimo-tokenplan-detail.json")}
    def write_db(self, name, creds): (self.data / name).write_text(json.dumps(creds), encoding="utf-8")
    def run_adapter(self, *args, env=None): return subprocess.run(["/bin/bash", ADAPTER, *args], capture_output=True, text=True, env={**self.env, **(env or {})}, stdin=subprocess.DEVNULL)
    def assert_all_standalone(self): self.assertFalse(self.shared_log.exists(), self.shared_log.read_text() if self.shared_log.exists() else "")

    def test_usage_deepseek(self):
        (self.cfg_dir / "opencode.json").write_text(json.dumps({"provider": {"deepseek": {"options": {"apiKey": "usual-ds"}}}}), encoding="utf-8")
        self.write_db("opencode.db", {"deepseek": "usual-db-ds"}); env = {"AGENTKIT_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "env-ds"}
        miss, _ = self.run_adapter("usage", env=env), self.write_db("opencode-second.db", {"deepseek": "second-ds"})
        hit = self.run_adapter("usage", env=env); ma, ha = json.loads(miss.stdout), json.loads(hit.stdout)
        self.assertEqual((miss.returncode, ma["provider"], ma["meters"], "none" in ma, "no login" in ma["error"]), (0, "deepseek", [], False, True))
        self.assertEqual((hit.returncode, ha["provider"], ha["meters"], ha["error"], "no meter" in ha["none"]), (0, "deepseek", [], None, True))
        self.assert_all_standalone()

    def test_usage_mimo_uses_account_key_alone_and_rejects_nul_key(self):
        (self.cfg_dir / "opencode.json").write_text(json.dumps({"provider": {"mimo": {"options": {"apiKey": "usual-mimo"}}}}), encoding="utf-8")
        self.write_db("opencode.db", {"mimo": "usual-db-mimo"})
        called, bridge = self.root / "forbidden.log", self.home / ".local/share/browser-bridge"
        (bridge / "venv/bin").mkdir(parents=True); (bridge / "bridge.py").write_text("# fake\n", encoding="utf-8")
        for path in (bridge / "venv/bin/python", self.bin / "mimo"): path.write_text(f'#!/bin/sh\necho "$0 $*" >>"{called}"\nexit 1\n', encoding="utf-8"); path.chmod(0o755)
        env = {"AGENTKIT_PROVIDER": "mimo", "MIMO_API_KEY": "env-mimo", "FAKE_ACCEPT_KEY": "second-mimo"}
        for creds, want in (({}, "no login"), ({"mimo": "second-\x00mimo"}, "could not read")):
            self.write_db("opencode-second.db", creds); bad = self.run_adapter("usage", env=env); ans = json.loads(bad.stdout)
            self.assertEqual((bad.returncode, ans["meters"], "none" in ans, want in ans["error"], bad.stderr), (0, [], False, True, ""))
        self.assertFalse(self.curl_log.exists() or called.exists()); self.write_db("opencode-second.db", {"mimo": "second-mimo"})
        ok, denied = json.loads(self.run_adapter("usage", env=env).stdout), json.loads(self.run_adapter("usage", env={**env, "FAKE_ACCEPT_KEY": "other"}).stdout)
        self.assertEqual((ok["provider"], ok["error"], "none" in ok, [(m["name"], m["used"]) for m in ok["meters"]]), ("mimo", None, False, [("plan", 6.0), ("compensation", 5.0), ("month", 34.8)]))
        self.assertEqual((denied["meters"], denied["error"], "401" in denied["none"], "shared browser" in denied["none"]), ([], None, True, False))
        self.assertTrue(all(ln.startswith("-q|") for ln in self.curl_log.read_text(encoding="utf-8").splitlines()))
        self.assertFalse(called.exists()); self.assert_all_standalone()

    def test_models_deepseek_and_catalog_fallback(self):
        (self.cfg_dir / "opencode.json").write_text(json.dumps({"provider": {"deepseek": {"options": {"apiKey": "usual-ds"}}, "mimo": {"options": {"apiKey": "usual-mimo"}}}}), encoding="utf-8")
        self.write_db("opencode.db", {"deepseek": "usual-db-ds"})
        empty = self.run_adapter("models", env={"AGENTKIT_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "env-ds"})
        self.assertEqual((empty.returncode, empty.stdout), (1, ""))
        self.write_db("opencode-second.db", {"deepseek": "second-ds", "other\nprovider": "other-key"}); list_log = self.root / "list.log"
        ds = self.run_adapter("models", env={"AGENTKIT_PROVIDER": "deepseek mimo", "MIMO_API_KEY": "env-mimo", "FAKE_LIST_LOG": str(list_log)})
        self.assertEqual((ds.returncode, [l.split("\t") for l in ds.stdout.splitlines()], list_log.read_text(encoding="utf-8").splitlines()), (0, [["deepseek/deepseek-chat", "deepseek/deepseek-chat", ""], ["deepseek/local alias", "deepseek/local alias", ""]], ["opencode-second.db"]))
        self.write_db("opencode-second.db", {"deepseek": "second-ds", "mimo": "second-mimo"})
        mm = self.run_adapter("models", env={"AGENTKIT_PROVIDER": "mimo"})
        self.assertEqual((mm.returncode, [l.split("\t") for l in mm.stdout.splitlines()]), (0, [["mimo/mimo-v2.6-pro", "MiMo V2.6 Pro", "none high"]]))
        self.assert_all_standalone()

    def test_lend_refused_and_auth_json_refusal(self):
        self.write_db("opencode.db", {"deepseek": "usual-db-ds"}); self.write_db("opencode-second.db", {"deepseek": "second-ds"})
        for home in (self.root / "lent-new", self.root / "lent-empty"):
            if home.name == "lent-empty": home.mkdir()
            p = self.run_adapter("lend", str(home), "own", env={"AGENTKIT_PROVIDER": "deepseek"})
            self.assertEqual((p.returncode, p.stdout, "account second refused" in p.stderr, list(home.rglob("*")) if home.exists() else []), (1, "", True, []))
        (self.data / "auth.json").write_text("{}", encoding="utf-8")
        for args in (("usage",), ("models",), ("lend", str(self.root / "blocked"), "own")):
            p = self.run_adapter(*args, env={"AGENTKIT_PROVIDER": "deepseek"}); self.assertEqual((p.returncode, "auth.json" in p.stdout + p.stderr), (0 if args == ("usage",) else 1, True))
        self.assert_all_standalone()

if __name__ == "__main__": unittest.main()
