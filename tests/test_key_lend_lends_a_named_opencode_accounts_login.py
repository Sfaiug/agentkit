"""`adapters/opencode.sh lend <home> own` lends a named OpenCode account's own login.

Black-box: `adapters/opencode.sh` and `ak lend --subscriptions` with a fake `opencode` first on
PATH keeping each database's credentials apart by `OPENCODE_DB` and its data folder, taking
`auth export`, `auth import` and `api config.get`.
"""

import json, stat, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home
from fixtures.hookdrive import ROOT

ADAPTER = str(ROOT / "adapters/opencode.sh")
FAKE_OPENCODE = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if "--standalone" not in args: sys.exit(3)
data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "opencode"
db, pos = data / os.environ.get("OPENCODE_DB", "opencode.db"), [a for a in args if a != "--standalone"]
if pos[:2] == ["api", "config.get"]: print(os.environ.get("FAKE_CONFIG_DOCS", "[]"))
elif pos[:2] == ["auth", "export"]:
    try: print(json.dumps(json.loads(db.read_text(encoding="utf-8"))))
    except (FileNotFoundError, ValueError): print("[]")
    if os.environ.get("FAKE_EXPORT_RC"): sys.exit(int(os.environ["FAKE_EXPORT_RC"]))
elif pos[:2] == ["auth", "import"]:
    if any(k in os.environ for k in ("creds", "copy", "dst_data")): sys.stderr.write("leaked env\\n"); sys.exit(4)
    if os.environ.get("FAKE_IMPORT_LOG"): Path(os.environ["FAKE_IMPORT_LOG"]).write_text(str(db), encoding="utf-8")
    if os.environ.get("FAKE_IMPORT_RC"): sys.exit(int(os.environ["FAKE_IMPORT_RC"]))
    rows = json.loads(sys.stdin.read())
    if not isinstance(rows, list) or any(not isinstance(r, dict) or "id" not in r for r in rows):
        sys.stderr.write('Missing key at [0]["id"]\\n'); sys.exit(1)
    if not os.environ.get("FAKE_IMPORT_SKIP_WRITE"):
        data.mkdir(parents=True, exist_ok=True)
        db.write_text(json.dumps(rows), encoding="utf-8"); db.chmod(0o600)
    print(f"Imported {len(rows)} credential")
else: sys.stderr.write(f"fake opencode: {args}\\n"); sys.exit(2)
"""


def cred(provider, key, active=True, kind="key"):
    val = {"type": "key", "key": key} if kind == "key" else {"type": "oauth", "methodID": "web"}
    return {"id": f"cred_{provider}_{key}", "integrationID": provider, "label": provider.title(),
            "active": active, "value": val}


class LendNamedOpencodeAccount(unittest.TestCase):
    def setUp(self):
        self.home = Home(); self.addCleanup(self.home.close)
        self.home.fake("opencode", FAKE_OPENCODE); self.home.fake("security", "#!/bin/sh\nexit 1\n")
        self.data = self.home.path / ".local/share/opencode"; self.data.mkdir(parents=True)

    def write_db(self, name, rows):
        p = self.data / name; p.write_text(json.dumps(rows), encoding="utf-8"); return p

    def lend(self, dest, *own, provider="acme", account="second", cwd=None, extra=None):
        env = {"AGENTKIT_ACCOUNT": account, "AGENTKIT_PROVIDER": provider, **(extra or {})}
        return self.home.run("/bin/bash", ADAPTER, "lend", str(dest), *own, env=env, cwd=cwd)

    def test_lends_asked_provider_key_alone_and_strips_config_keys(self):
        usual, acme_row = self.write_db("opencode.db", [cred("acme", "usual-acme")]), cred("acme", "second-acme")
        acct = self.write_db("opencode-second.db", [
            acme_row, cred("acme", "stale-acme", active=False),
            cred("acme", "oauth-acme", kind="oauth"), cred("beta", "second-beta")])
        usual_before, acct_before = usual.read_bytes(), acct.read_bytes()
        self.home.write(".config/opencode/opencode.json", {
            "$schema": "https://opencode.ai/config.json",
            "provider": {"acme": {"options": {"apiKey": "cfg-acme", "baseURL": "https://acme.test"}}},
            "providers": {"beta": {"settings": {"apiKey": "cfg-beta", "baseURL": "https://beta.test"}}},
        })
        for name, cwd in ((self.home.root / "lent-abs", None), ("lent-rel", self.home.root)):
            lent = self.home.root / name
            with self.subTest(dest=name):
                done = self.lend(name, "own", cwd=cwd, extra={"SHELLOPTS": "allexport", "creds": "caller", "copy": "caller", "dst_data": "caller"})
                self.assertEqual((done.code, done.out, done.err), (0, "", ""))
                lent_db = lent / ".local/share/opencode/opencode-second.db"
                self.assertEqual(json.loads(lent_db.read_text(encoding="utf-8")), [acme_row])
                self.assertEqual(stat.S_IMODE(lent_db.stat().st_mode), 0o600)
                self.assertEqual((usual.read_bytes(), acct.read_bytes()), (usual_before, acct_before))
                cfg = json.loads((lent / ".config/opencode/opencode.json").read_text(encoding="utf-8"))
                self.assertNotIn("apiKey", json.dumps(cfg))
                self.assertEqual(cfg["provider"]["acme"]["options"], {"baseURL": "https://acme.test"})
                self.assertEqual(cfg["providers"]["beta"]["settings"], {"baseURL": "https://beta.test"})
        dash_cfg = self.home.root / "-cfg"; dash_cfg.mkdir()
        (dash_cfg / "opencode.json").write_text(json.dumps({"provider": {"acme": {"options": {"apiKey": "dash-key", "baseURL": "https://dash.test"}}}}), encoding="utf-8")
        self_doc = json.dumps([{"type": "document", "path": "-cfg/opencode.json", "info": {"provider": {"acme": {"options": {"apiKey": "dash-key"}}}}}])
        dash_lent = self.home.root / "lent-dash"
        done = self.lend(dash_lent, "own", cwd=self.home.root, extra={"OPENCODE_CONFIG_DIR": "-cfg", "FAKE_CONFIG_DOCS": self_doc})
        self.assertEqual((done.code, done.out, done.err), (0, "", ""))
        self.assertEqual(json.loads((dash_lent / ".config/opencode/opencode.json").read_text(encoding="utf-8")), {"provider": {"acme": {"options": {"baseURL": "https://dash.test"}}}})
        self.assertEqual(json.loads((dash_lent / ".local/share/opencode/opencode-second.db").read_text(encoding="utf-8")), [acme_row])

    def test_missing_provider_key_and_other_config_doc_exit_1_writing_nothing(self):
        self.write_db("opencode-second.db", [
            cred("acme", "second-acme"), cred("beta", "second-beta"), cred("oauthco", "tok", kind="oauth")])
        other_doc = json.dumps([{"type": "document", "path": "/etc/other.json",
                                 "info": {"provider": {"acme": {"options": {"apiKey": "x"}}}}}])
        for idx, (provider, extra) in enumerate((("gamma", None), ("acme gamma", None),
                                                 ("oauthco", None), ("acme", {"FAKE_CONFIG_DOCS": other_doc}),
                                                 ("acme", {"FAKE_EXPORT_RC": "1"}))):
            lent = self.home.root / f"miss-{idx}"
            done = self.lend(lent, "own", provider=provider, extra=extra)
            self.assertEqual((done.code, done.out, lent.exists()), (1, "", False), (provider, done.err))
        self.home.write(".config/opencode/opencode.json", '// comment\n{"$schema": "https://opencode.ai/config.json"}\n')
        jsonc_lent = self.home.root / "miss-jsonc"
        done = self.lend(jsonc_lent, "own")
        self.assertEqual((done.code, done.out, "cannot be read as JSON" in done.err, jsonc_lent.exists()), (1, "", True, False), done.err)

    def test_refusals_and_import_failures_exit_2(self):
        self.write_db("opencode-second.db", [cred("acme", "second-acme")])
        existing = self.home.root / "taken"; (existing / ".local/share/opencode").mkdir(parents=True)
        for bad in (self.home.root / "a/../b", self.home.root / "café", existing):
            done = self.lend(bad, "own")
            self.assertEqual((done.code, done.out), (2, ""), (bad, done.err))
        xdg, import_log = self.home.root / "xdg", self.home.root / "import.log"
        (xdg / "opencode").mkdir(parents=True)
        (xdg / "opencode/opencode-second.db").write_text(json.dumps([cred("acme", "second-acme")]), encoding="utf-8")
        (self.data / "opencode-second.db").unlink(); self.data.rmdir()
        done = self.lend(self.home.path, "own", extra={"XDG_DATA_HOME": str(xdg), "FAKE_IMPORT_LOG": str(import_log)})
        self.assertEqual((done.code, done.out, import_log.exists(), self.data.exists()), (2, "", False, False), done.err)
        self.data.mkdir(parents=True); self.write_db("opencode-second.db", [cred("acme", "second-acme")])
        no_own = self.home.root / "no-own"
        done = self.lend(no_own)
        self.assertEqual((done.code, done.out, no_own.exists()), (1, "", False), done.err)
        for idx, extra in enumerate(({"FAKE_IMPORT_RC": "1"}, {"FAKE_IMPORT_SKIP_WRITE": "1"})):
            done = self.lend(self.home.root / f"fail-{idx}", "own", extra=extra)
            self.assertEqual((done.code, done.out), (2, ""), done.err)
        usual_cwd = self.home.root / "usual-empty"; usual_cwd.mkdir()
        self.write_db("opencode.db", [cred("acme", "usual-acme")])
        done = self.home.run("/bin/bash", ADAPTER, "lend", "", env={"AGENTKIT_PROVIDER": "acme"}, cwd=usual_cwd)
        self.assertEqual((done.code, done.out, (usual_cwd / ".config/opencode/opencode.json").is_file()), (0, "", True), done.err)

    def test_ak_lend_subscriptions_names_the_lent_opencode_account(self):
        acme_row = cred("acme", "second-acme")
        self.write_db("opencode-second.db", [acme_row, cred("beta", "second-beta")])
        self.home.write(".config/opencode/opencode.json", {"$schema": "https://opencode.ai/config.json"})
        cfg = self.home.path / ".agentkit/config.toml"
        cfg.write_text(cfg.read_text(encoding="utf-8") + (
            '\n[models.acme]\nharness = "opencode"\nmodel = "acme/acme-1"\neffort = "none"\n'
            'provider = "acme"\n\n[providers.acme]\nmode = "subscription"\naccounts = ["second"]\n'
        ), encoding="utf-8")
        lent = self.home.root / "lent-sub"
        done = self.home.ak("lend", "--subscriptions", str(lent))
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(json.loads(done.out.splitlines()[-1]), {"acme": "second"})
        self.assertEqual(json.loads((lent / ".local/share/opencode/opencode-second.db").read_text()), [acme_row])
        self.assertNotIn("apiKey", (lent / ".config/opencode/opencode.json").read_text())


if __name__ == "__main__":
    unittest.main()
