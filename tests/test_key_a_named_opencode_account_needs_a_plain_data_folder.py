"""A named OpenCode account is refused unless its data folder is a plain absolute path.

Black-box: runs `adapters/opencode.sh` with a fake `opencode` first on PATH that logs each call
and its `OPENCODE_DB`, checking every verb refuses non-plain folders without starting `opencode`
or touching any file, while doubled/trailing slashes and the usual login still work.
"""

import json, os, subprocess, tempfile, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ADAPTER = str(REPO / "adapters/opencode.sh")
VERBS = ("auth", "models", "logout", "forget", "login", "usage")

FAKE_OPENCODE = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_CALLS_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "opencode_db": os.environ.get("OPENCODE_DB")}) + "\\n")
if sys.argv[1:3] == ["auth", "list"]:
    print(json.dumps([{"id": "mimo", "name": "Mimo", "connections": [
        {"type": "credential", "id": "cred_mimo", "label": "Mimo", "method": "key"}]}]))
elif sys.argv[1:3] == ["auth", "export"]:
    print(json.dumps([{"id": "cred_mimo", "integrationID": "mimo", "label": "Mimo", "active": True,
        "value": {"type": "key", "key": "key-dummy"}}]))
"""


def plain_tempdir(prefix):
    for d in (os.environ.get("TMPDIR", ""), tempfile.gettempdir(), "/tmp", "/var/tmp", str(REPO)):
        if d.startswith("/") and len(d) < 3500 and not {".", ".."}.intersection(d.split("/")) and all(32 <= ord(c) <= 126 and c != ":" for c in d):
            try: return tempfile.TemporaryDirectory(prefix=prefix, dir=d)
            except OSError: pass
    return tempfile.TemporaryDirectory(prefix=prefix)
def snapshot(root):
    items = {}
    for cur, dirs, files in os.walk(root):
        for name in sorted(dirs) + sorted(files):
            p = Path(cur) / name; st = os.lstat(p)
            items[str(p.relative_to(root))] = (
                ("link", st.st_mode, st.st_mtime_ns, os.readlink(p)) if p.is_symlink()
                else (("dir", st.st_mode, st.st_mtime_ns) if p.is_dir() else ("file", st.st_mode, st.st_mtime_ns, p.read_bytes())))
    return items
class NamedOpencodeAccountPlainDataFolder(unittest.TestCase):
    def setUp(self):
        self.tmp = plain_tempdir("ak-test-oc-path-"); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tree, self.home, self.bin = self.root / "tree", self.root / "home", self.root / "bin"
        for d in (self.tree, self.home, self.bin): d.mkdir()
        fake = self.bin / "opencode"; fake.write_text(FAKE_OPENCODE, encoding="utf-8"); fake.chmod(0o755)
        self.calls_log = self.root / "calls.jsonl"
        self.base_env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "LC_ALL": "C.UTF-8",
                         "AGENTKIT_PROVIDER": "mimo", "FAKE_CALLS_LOG": str(self.calls_log)}

    def seed_db(self, data_dir):
        db = data_dir / "opencode" / "opencode-second.db"; db.parent.mkdir(parents=True, exist_ok=True)
        db.write_text("db-content\n", encoding="utf-8"); return db

    def run_adapter(self, verb, extra_env):
        env = dict(self.base_env)
        for k, v in extra_env.items(): env.pop(k, None) if v is None else env.__setitem__(k, v)
        return subprocess.run(["/bin/bash", ADAPTER, verb], capture_output=True, text=True, env=env, cwd=self.tree, stdin=subprocess.DEVNULL)

    def read_calls(self):
        return [json.loads(ln) for ln in self.calls_log.read_text(encoding="utf-8").splitlines()] if self.calls_log.exists() else []

    def test_refuses_non_plain_data_folders_and_allows_plain_or_usual(self):
        (self.tree / "real" / "child").mkdir(parents=True); (self.tree / "link").symlink_to(self.tree / "real" / "child")
        (self.tree / "parent" / "sub").mkdir(parents=True)
        for sub in ("rel", "dot", "real/sib", "sib", "parent", "nl\n", "nl", "cr\r", "cr", "café", "rel-home/.local/share"):
            self.seed_db(self.tree / sub)

        refused = [
            ("relative-xdg", {"AGENTKIT_ACCOUNT": "second", "XDG_DATA_HOME": "rel"}),
            ("dot-component", {"AGENTKIT_ACCOUNT": "second", "XDG_DATA_HOME": f"{self.tree}/./dot"}),
            ("symlink-dotdot", {"AGENTKIT_ACCOUNT": "second", "XDG_DATA_HOME": f"{self.tree}/link/../sib"}),
            ("trailing-dotdot", {"AGENTKIT_ACCOUNT": "second", "XDG_DATA_HOME": f"{self.tree}/parent/sub/.."}),
            ("trailing-lf", {"AGENTKIT_ACCOUNT": "second", "XDG_DATA_HOME": f"{self.tree}/nl\n"}),
            ("trailing-cr", {"AGENTKIT_ACCOUNT": "second", "XDG_DATA_HOME": f"{self.tree}/cr\r"}),
            ("non-ascii", {"AGENTKIT_ACCOUNT": "second", "XDG_DATA_HOME": f"{self.tree}/café"}),
            ("relative-home", {"AGENTKIT_ACCOUNT": "second", "XDG_DATA_HOME": None, "HOME": "rel-home"}),
        ]

        before = snapshot(self.root)
        for label, extra in refused:
            for verb in VERBS:
                with self.subTest(case=label, verb=verb):
                    proc = self.run_adapter(verb, extra)
                    if verb == "usage":
                        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
                        lines = proc.stdout.splitlines(); self.assertEqual(len(lines), 1, lines)
                        body = json.loads(lines[0]); self.assertEqual((body["meters"], "none" in body), ([], False))
                        msg = body["error"].lower()
                    else:
                        self.assertEqual((proc.returncode, proc.stdout), (1, ""))
                        lines = proc.stderr.splitlines(); self.assertEqual(len(lines), 1, lines); msg = lines[0].lower()
                    self.assertTrue("refused" in msg and "data folder must be a plain absolute path" in msg, msg)
        self.assertEqual(self.read_calls(), []); self.assertEqual(snapshot(self.root), before)

        plain_db = self.seed_db(self.tree / "plain" / "data")
        plain_env = {"AGENTKIT_ACCOUNT": "second", "XDG_DATA_HOME": f"{self.tree}/plain//data/"}
        self.assertEqual(self.run_adapter("auth", plain_env).returncode, 0)
        calls = self.read_calls(); self.assertTrue(calls and all(c["opencode_db"] == "opencode-second.db" for c in calls), calls)
        self.assertEqual(self.run_adapter("forget", plain_env).returncode, 0); self.assertFalse(plain_db.exists())

        self.calls_log.unlink(missing_ok=True); self.assertEqual(self.run_adapter("auth", {"XDG_DATA_HOME": "rel"}).returncode, 0)
        usual_calls = self.read_calls(); self.assertTrue(usual_calls and all(c["opencode_db"] is None for c in usual_calls), usual_calls)


if __name__ == "__main__":
    unittest.main()
