"""A named ChatGPT subscription serves every Codex verb from its own login; offline.

adapters/codex.sh is told the account in AGENTKIT_ACCOUNT.  A named one lives in ~/.codex-<name>
and nothing of the usual login -- ~/.codex/auth.json, OPENAI_API_KEY, CODEX_API_KEY -- answers
for it; with no account named, every verb uses ~/.codex as it always did.  Fake `codex` and
`curl` on PATH record the login each call used, and HOME is temporary, so no real login,
subscription or endpoint is reached.
"""

import json
import os
from pathlib import Path
import pty
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_codex_refused_login import auth_doc

REPO = Path(__file__).resolve().parents[1]
ADAPTER = REPO / "adapters/codex.sh"

# One JSON line per call: its arguments, the CODEX_HOME and keys it was handed, and the token
# of the login it read.  `login` signs in by writing a fresh auth.json where codex would, and
# `logout` signs out by removing it.  A resume reads its thread from the sessions of the home
# it runs under.
FAKE_CODEX = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
args = sys.argv[1:]
call = {"args": args, "home": os.environ.get("CODEX_HOME"),
        "keys": [os.environ.get("OPENAI_API_KEY"), os.environ.get("CODEX_API_KEY")]}
result = os.environ.get("FAKE_RESULT")
code = 0
if args[-2:] == ["login", "--device-auth"]:
    auth = home / "auth.json"
    auth.unlink(missing_ok=True)    # as codex 0.163's: the old login goes first
    if result != "cancel":    # cut short: exit 0, no login
        auth.write_text(os.environ["FAKE_LOGIN"])
    if result == "failure":
        code = 7
elif args[-2:] == ["login", "status"]:
    code = int(result == "rejected" or not (home / "auth.json").is_file())
elif "logout" in args:
    (home / "auth.json").unlink()
else:
    call["token"] = json.loads((home / "auth.json").read_text())["tokens"]["access_token"]
    if "resume" in args:
        call["resumed"] = (home / "sessions" / (args[args.index("resume") + 1] + ".jsonl")).read_text()
    sys.stdin.read()
    print(json.dumps({"type": "thread.started", "thread_id": "thread-2"}))
if "FAKE_STANDING" in os.environ:
    standing = Path(os.environ["FAKE_STANDING"])
    call["standing"] = standing.read_text() if standing.is_file() else None
    config = home / "config.toml"
    call["config"] = config.read_text() if config.is_file() else None
    call["mode"] = home.stat().st_mode & 0o777
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(call) + "\n")
sys.exit(code)
'''

# The bearer token out of the `-H @file` header, logged with the URL; every endpoint answers
# 200 the way chatgpt.com does, one reset credit in hand.
FAKE_CURL = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
header = open(next(a[1:] for a in args if a.startswith("@"))).read()
url = next(a for a in args if a.startswith("https://"))
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps({"url": url, "token": header.split("Bearer ")[1].split()[0]}) + "\n")
if url.endswith("/consume"):
    body = {"code": "reset"}
elif url.endswith("/rate-limit-reset-credits"):
    body = {"credits": [{"id": "credit-1", "status": "available"}]}
else:
    body = {"rate_limit": {"secondary_window": {"used_percent": 40, "reset_at": 4102444800,
                                                "limit_window_seconds": 604800}}}
sys.stdout.write(json.dumps(body) + "\n200")
'''

VALID = 4102444800000   # 2100, in milliseconds


class CodexAccounts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="codex-accounts-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.usual, self.second = self.root / ".codex", self.root / ".codex-second"
        for home, token in ((self.usual, "tok-default"), (self.second, "tok-second")):
            home.mkdir()
            self.login(home, token)
        for store in ("sessions", "archived_sessions"):
            (self.usual / store).mkdir()
        (self.usual / "config.toml").write_text('model = "test-model"\n')
        (self.usual / "sessions/thread-1.jsonl").write_text('{"begun":"on the usual login"}\n')
        fake = self.root / "fake"
        (fake / "bin").mkdir(parents=True)
        for name, text in (("codex", FAKE_CODEX), ("curl", FAKE_CURL)):
            (fake / "bin" / name).write_text(text)
            (fake / "bin" / name).chmod(0o755)
        self.log = fake / "calls"
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("AK_", "AGENTKIT_")) and k != "CODEX_HOME"}
        self.env.update(HOME=str(self.root), PATH=f"{fake / 'bin'}:{os.environ['PATH']}",
                        FAKE_LOG=str(self.log), FAKE_LOGIN=auth_doc("tok-new"), OPENAI_API_KEY="test-key",
                        CODEX_API_KEY="test-exec-key")

    def login(self, home, token, expires=VALID):
        login = json.loads(auth_doc(token))
        login["tokens"]["expires_at"] = expires
        (home / "auth.json").write_text(json.dumps(login))

    def adapter(self, account, *args, stdin=subprocess.DEVNULL):
        env = dict(self.env, AGENTKIT_ACCOUNT="" if account == "default" else account)
        if account != "default":
            env["CODEX_HOME"] = str(self.usual)   # inherited from a seat of the usual login
        self.log.unlink(missing_ok=True)
        proc = subprocess.run(["bash", str(ADAPTER), *args], env=env, stdin=stdin, cwd=self.root,
                              capture_output=True, text=True, timeout=60)
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        return proc, [json.loads(line) for line in calls]

    def tree(self, home):
        """Every entry of a home, with its bytes or where it links: what a verb may not change."""
        found = {}
        for path in sorted(home.rglob("*")):
            found[str(path.relative_to(home))] = (
                os.readlink(path) if path.is_symlink()
                else None if path.is_dir() else path.read_bytes())
        return found

    def each(self, verb):
        """Run `verb` on the named account and on the usual one; each leaves the other alone."""
        for account, own, other in (("second", self.second, self.usual),
                                    ("default", self.usual, self.second)):
            with self.subTest(account=account):
                before = self.tree(other)
                verb(account, own, "tok-" + account)
                self.assertEqual(self.tree(other), before)

    def test_run_uses_the_account_login_and_resumes_the_shared_conversation(self):
        def run(account, own, token):
            out = self.root / f"out-{account}"
            prompt = self.root / "prompt.md"
            prompt.write_text("go\n")
            for sid in ("", "thread-1"):
                proc, calls = self.adapter(account, "run", "default", "high", str(self.root),
                                           str(prompt), str(out), *([sid] if sid else []))
                self.assertEqual(proc.returncode, 0, proc.stderr)
                [call] = calls
                self.assertEqual(call["token"], token)
                self.assertEqual((out / "session_id").read_text(), "thread-2")
                if sid:
                    self.assertEqual(call["resumed"], '{"begun":"on the usual login"}\n')
                if account == "default":
                    self.assertIsNone(call["home"])
                    self.assertEqual(call["keys"], ["test-key", "test-exec-key"])
                    self.assertNotIn('cli_auth_credentials_store="file"', call["args"])
                else:
                    self.assertEqual(call["home"], str(own))
                    self.assertEqual(call["keys"], [None, None])
                    self.assertIn('cli_auth_credentials_store="file"', call["args"])
        self.each(run)

    def test_meters_and_resets_are_read_and_spent_with_the_account_token(self):
        def meters(account, own, token):
            for verb, calls_made in (("usage", 1), ("reset-status", 2), ("reset", 4)):
                proc, calls = self.adapter(account, verb)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIsNone(json.loads(proc.stdout)["error"], proc.stdout)
                self.assertEqual([c["token"] for c in calls], [token] * calls_made, verb)
        self.each(meters)

    def test_auth_answers_about_the_account_login_alone(self):
        def auth(account, own, token):
            for seat in ([], ["seat"]):
                proc, _ = self.adapter(account, "auth", *seat)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn(str(own / "auth.json"), proc.stdout)
            for bad, expires in ((token, 1), ("   ", VALID)):
                self.login(own, bad, expires)
                proc, _ = self.adapter(account, "auth")
                self.assertEqual(proc.returncode, 1)
                self.assertIn(str(own / "auth.json"), proc.stderr)
            self.login(own, token)
        self.each(auth)

    def test_auth_refuses_a_truncated_login_with_errexit(self):
        self.env["SHELLOPTS"] = "errexit"
        (self.usual / "auth.json").write_text('{"tokens":')
        for seat in ([], ["seat"]):
            proc, _ = self.adapter("default", "auth", *seat)
            self.assertEqual((proc.returncode, len(proc.stderr.splitlines())), (1, 1))
            self.assertIn("codex login", proc.stderr)

    def test_login_signs_the_account_in_to_its_own_home(self):
        def login(account, own, token):
            proc, calls = self.adapter(account, "login")
            self.assertEqual((proc.returncode, proc.stdout), (0, "codex: already logged in\n"))
            self.assertEqual(calls, [])
            (own / "auth.json").unlink()
            primary, secondary = pty.openpty()
            try:
                proc, calls = self.adapter(account, "login", stdin=secondary)
            finally:
                os.close(primary)
                os.close(secondary)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            [call] = calls
            self.assertEqual(call["args"][-2:], ["login", "--device-auth"])
            self.assertEqual((own / "auth.json").read_text(), auth_doc("tok-new"))
            if account == "default":
                self.assertEqual((call["home"], call["args"]), (None, ["login", "--device-auth"]))
            else:
                self.assertEqual(call["home"], str(own))
                self.assertEqual(call["args"][:2], ["-c", 'cli_auth_credentials_store="file"'])
            self.login(own, token)
        self.each(login)

    def test_reauthentication_keeps_the_working_login_available(self):
        primary, secondary = pty.openpty()
        self.addCleanup(os.close, primary)
        self.addCleanup(os.close, secondary)

        def renew(account, own, _token):
            auth = own / "auth.json"
            old, inode = auth.read_text(), auth.stat().st_ino
            fresh = json.loads(old)
            tokens = fresh["tokens"]
            tokens["access_token"] = "tok-new"
            config = f'forced_chatgpt_workspace_id = "{tokens["account_id"]}"\n'
            (own / "config.toml").write_text(config)
            self.env["FAKE_STANDING"] = str(auth)
            for result, candidate in (
                    ("cancel", None), ("failure", fresh), ("invalid", {}), ("rejected", fresh),
                    ("expired", dict(fresh, tokens=dict(tokens, expires_at=1))),
                    ("blank", dict(fresh, tokens=dict(tokens, access_token="   "))),
                    ("no refresh time", {"auth_mode": "chatgpt", "tokens": tokens}),
                    ("no tokens", {"auth_mode": "chatgpt", "last_refresh": fresh["last_refresh"],
                                   "access_token": tokens["access_token"]}),
                    ("success", fresh)):
                with self.subTest(result=result):
                    self.env["FAKE_RESULT"] = result
                    self.env["FAKE_LOGIN"] = json.dumps(candidate)
                    proc, calls = self.adapter(account, "login", "again", stdin=secondary)
                    self.assertEqual(proc.returncode == 0, result == "success", proc.stderr)
                    self.assertTrue(calls, proc.stderr)
                    device = calls[0]
                    self.assertEqual(device["args"][-2:], ["login", "--device-auth"])
                    for call in calls:
                        self.assertEqual(call["standing"], old)
                        self.assertEqual(call["config"], config)
                        self.assertEqual(call["mode"], 0o700)
                        self.assertEqual(call["home"], device["home"])
                        self.assertEqual(call["keys"], [None, None])
                        self.assertIn('cli_auth_credentials_store="file"', call["args"])
                    self.assertFalse(Path(device["home"]).exists())
                    if result in ("success", "rejected"):
                        self.assertEqual(calls[-1]["args"][-2:], ["login", "status"])
                    if result == "success":
                        self.assertNotEqual(auth.stat().st_ino, inode)
                        self.assertEqual(json.loads(auth.read_text()), fresh)
                        self.assertEqual(auth.stat().st_mode & 0o777, 0o600)
                    else:
                        self.assertEqual(auth.stat().st_ino, inode)
                        self.assertEqual(auth.read_text(), old)
                    self.assertEqual(list(own.glob("auth.json*")), [auth])
        self.each(renew)

    def test_first_named_sign_in_cut_short_fails(self):
        (self.second / "auth.json").unlink()
        self.env["FAKE_RESULT"] = "cancel"
        primary, secondary = pty.openpty()
        try:
            proc, _ = self.adapter("second", "login", stdin=secondary)
        finally:
            os.close(primary)
            os.close(secondary)
        self.assertEqual((proc.returncode, (self.second / "auth.json").exists()), (1, False))

    def test_logout_signs_out_the_account_login_alone(self):
        def logout(account, own, token):
            proc, [call] = self.adapter(account, "logout")
            self.assertEqual((proc.returncode, call["args"][-1]), (0, "logout"), proc.stderr)
            self.assertFalse((own / "auth.json").exists())
            self.assertTrue((self.usual / "sessions/thread-1.jsonl").exists())
        self.each(logout)
        proc, calls = self.adapter("second", "logout")       # nothing left to sign out
        self.assertEqual((proc.returncode, calls), (0, []))

    def test_interactive_opens_the_seat_on_the_account_home(self):
        def interactive(account, own, token):
            proc, calls = self.adapter(account, "interactive", "default", "high")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual([call["args"][2:] for call in calls], [["features", "list"]])
            prefix = f"env -u OPENAI_API_KEY -u CODEX_API_KEY CODEX_HOME={own} "
            self.assertEqual(proc.stdout.startswith(prefix), account != "default", proc.stdout)
            if account != "default":
                self.assertEqual((own / "sessions").resolve(), self.usual / "sessions")
                self.assertEqual((own / "config.toml").resolve(), self.usual / "config.toml")
        self.each(interactive)

    def test_simultaneous_first_launches_share_links_without_failing_or_looping(self):
        rulebook = self.root / "rulebook.md"
        rulebook.write_text("rules\n")
        wrap_bin = self.root / "wrap-bin"
        wrap_bin.mkdir()
        (wrap_bin / "ln").write_text(
            "#!/bin/bash\n"
            'if [ "${@: -1}" = "$WATCH" ] && [ "${SIDE:-}" = acme ]; then\n'
            '  : >"$WAITING"\n'
            '  while [ ! -e "$RELEASE" ]; do sleep 0.01; done\n'
            "fi\n"
            f'exec "{shutil.which("ln")}" "$@"\n')
        (wrap_bin / "ln").chmod(0o755)
        cmd = ["bash", str(ADAPTER), "interactive", "default", "high"]
        for item in ("config.toml", "sessions", "archived_sessions"):
            with self.subTest(item=item):
                for name in ("config.toml", "sessions", "archived_sessions"):
                    (self.second / name).unlink(missing_ok=True)
                waiting, release = self.root / f"wait-{item}", self.root / f"rel-{item}"
                env = {**self.env, "PATH": f"{wrap_bin}:{self.env['PATH']}",
                       "AGENTKIT_ACCOUNT": "second", "AGENTKIT_RULEBOOK": str(rulebook),
                       "WATCH": str(self.second / item),
                       "WAITING": str(waiting), "RELEASE": str(release)}
                first = subprocess.Popen(cmd, cwd=self.root, env={**env, "SIDE": "acme"},
                                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, text=True)
                try:
                    deadline = time.monotonic() + 15
                    while not waiting.exists() and first.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(waiting.exists(), f"first launch did not pause at {item}")
                    second = subprocess.Popen(cmd, cwd=self.root, env={**env, "SIDE": "quay"},
                                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                              stderr=subprocess.PIPE, text=True)
                    out2, err2 = second.communicate(timeout=30)
                finally:
                    release.touch()
                out1, err1 = first.communicate(timeout=30)
                self.assertEqual((first.returncode, second.returncode), (0, 0), err1 + err2)
                self.assertTrue(out1.strip() and out2.strip())
                self.assertEqual((err1, err2), ("", ""))
                self.assertTrue((self.second / item).is_symlink())
                self.assertTrue((self.second / item).samefile(self.usual / item))
                if item != "config.toml":
                    self.assertFalse((self.usual / item / item).is_symlink())

    def test_first_launch_refuses_unexpected_directory_or_wrong_link_without_descending(self):
        rulebook = self.root / "rulebook.md"
        rulebook.write_text("rules\n")
        wrap_bin = self.root / "wrap-bin-conflict"
        wrap_bin.mkdir()
        (wrap_bin / "ln").write_text(
            "#!/bin/bash\n"
            'if [ "${@: -1}" = "$WATCH" ]; then\n'
            '  : >"$WAITING"\n'
            '  while [ ! -e "$RELEASE" ]; do sleep 0.01; done\n'
            "fi\n"
            f'exec "{shutil.which("ln")}" "$@"\n')
        (wrap_bin / "ln").chmod(0o755)
        other = self.root / "other-sessions"
        other.mkdir()
        cases = [("wrong-link", lambda p: p.symlink_to(other))]
        if sys.platform == "linux":
            cases.append(("real-dir", lambda p: p.mkdir()))
        for label, create in cases:
            with self.subTest(case=label):
                target = self.second / "sessions"
                if target.is_symlink():
                    target.unlink()
                elif target.is_dir():
                    shutil.rmtree(target)
                waiting, release = self.root / f"w-{label}", self.root / f"r-{label}"
                env = {**self.env, "PATH": f"{wrap_bin}:{self.env['PATH']}",
                       "AGENTKIT_ACCOUNT": "second", "AGENTKIT_RULEBOOK": str(rulebook),
                       "WATCH": str(target), "WAITING": str(waiting), "RELEASE": str(release)}
                proc = subprocess.Popen(["bash", str(ADAPTER), "interactive", "default", "high"],
                                        cwd=self.root, env=env, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    deadline = time.monotonic() + 15
                    while not waiting.exists() and proc.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(waiting.exists(), f"launch did not pause for {label}")
                    create(target)
                finally:
                    release.touch()
                _, err = proc.communicate(timeout=30)
                self.assertEqual(proc.returncode, 2, err)
                self.assertTrue(err.strip())
                self.assertFalse((other / "sessions").is_symlink())
                self.assertFalse((target / "sessions").is_symlink())


if __name__ == "__main__":
    unittest.main()
