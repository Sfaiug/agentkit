"""The usual OpenCode login ignores any inherited OPENCODE_DB.

Black-box: `adapters/opencode.sh` with a fake `opencode` on PATH that keeps each database's
credentials apart (`OPENCODE_DB`) and records the environment a TUI launch sees.
"""

import json, subprocess, tempfile, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ADAPTER = str(REPO / "adapters/opencode.sh")

FAKE_OPENCODE = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if os.environ.get("FAKE_TUI_LOG"):
    Path(os.environ["FAKE_TUI_LOG"]).write_text(json.dumps(
        {"has_db": "OPENCODE_DB" in os.environ, "db": os.environ.get("OPENCODE_DB"), "argv": args}), encoding="utf-8")
    sys.exit(0)
data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "opencode"
db = data / os.environ.get("OPENCODE_DB", "opencode.db")
pos = [a for i, a in enumerate(args) if a != "--standalone" and a not in ("--format", "--method")
       and (i == 0 or args[i - 1] not in ("--format", "--method"))]
try: creds = json.loads(db.read_text(encoding="utf-8"))
except (FileNotFoundError, ValueError): creds = {}
if pos[:2] == ["auth", "list"]:
    print(json.dumps([{"id": p, "name": p.title(), "connections": [
        {"type": "credential", "id": c, "label": p.title(), "method": "key"} for c in cs
    ]} for p, cs in creds.items() if cs]))
elif pos[:2] == ["auth", "logout"] and len(pos) >= 4:
    creds[pos[2]] = [c for c in creds.get(pos[2], []) if c != pos[3]]
    if not creds[pos[2]]: del creds[pos[2]]
    db.write_text(json.dumps(creds), encoding="utf-8")
elif pos[:2] in (["api", "integration.list"], ["api", "provider.list"]): print('{"data":[]}')
elif pos[:2] == ["api", "config.get"]: print("[]")
else: sys.stderr.write(f"fake opencode: {args}\\n"); sys.exit(2)
"""


class UsualOpencodeLoginEnvironment(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix=".ak-test-oc-usual-", dir=REPO)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.data, bin_dir = self.home / ".local/share/opencode", self.root / "bin"
        self.data.mkdir(parents=True); bin_dir.mkdir()
        fake = bin_dir / "opencode"; fake.write_text(FAKE_OPENCODE, encoding="utf-8"); fake.chmod(0o755)
        self.env = {"HOME": str(self.home), "PATH": f"{bin_dir}:/usr/bin:/bin", "AGENTKIT_PROVIDER": "mimo"}

    def write_db(self, name, creds): (self.data / name).write_text(json.dumps(creds), encoding="utf-8")
    def read_db(self, name): return json.loads((self.data / name).read_text(encoding="utf-8"))

    def run_adapter(self, *args, env=None):
        return subprocess.run(["/bin/bash", ADAPTER, *args], capture_output=True, text=True,
                              env={**self.env, **(env or {})}, stdin=subprocess.DEVNULL)

    def test_auth_and_logout_ignore_inherited_opencode_db(self):
        second, custom = {"mimo": ["cred_second"]}, {"mimo": ["cred_custom"]}
        for inherited in ("opencode-second.db", "./opencode-second.db",
                          str(self.data / "opencode-second.db"), "custom.db"):
            with self.subTest(OPENCODE_DB=inherited):
                self.write_db("opencode-second.db", second)
                self.write_db("custom.db", custom)
                (self.data / "opencode.db").unlink(missing_ok=True)
                env = {"OPENCODE_DB": inherited}
                self.assertEqual(self.run_adapter("auth", env=env).returncode, 1)
                self.write_db("opencode.db", {"mimo": ["cred_usual"]})
                self.assertEqual(self.run_adapter("auth", env=env).returncode, 0)
                out = self.run_adapter("logout", env=env)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual((self.read_db("opencode.db"), self.read_db("opencode-second.db"),
                                  self.read_db("custom.db")), ({}, second, custom))
                self.assertEqual(self.run_adapter("auth", env=env).returncode, 1)

    def test_interactive_unsets_inherited_opencode_db(self):
        rb = self.root / "rules.md"; rb.write_text("Follow the task.\n", encoding="utf-8")
        tui_log = self.root / "tui.json"
        printed = self.run_adapter("interactive", "mimo/mimo-v2.6-pro", "high",
                                   env={"AGENTKIT_RULEBOOK": str(rb), "OPENCODE_DB": "opencode-second.db"})
        self.assertEqual(printed.returncode, 0, printed.stderr)
        ran = subprocess.run(["sh", "-c", printed.stdout], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                             env={**self.env, "OPENCODE_DB": "opencode-second.db", "FAKE_TUI_LOG": str(tui_log)})
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(json.loads(tui_log.read_text(encoding="utf-8")),
                         {"has_db": False, "db": None, "argv": ["--standalone", "--auto"]})


if __name__ == "__main__": unittest.main()
