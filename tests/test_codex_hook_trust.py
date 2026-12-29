"""A Codex seat trusts exactly the hooks it installs, so it never stops on "Hooks need review"."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit.harness import codex

# What codex-cli 0.160.0's app server answered `hooks/list` with (`key`, `currentHash`) for
# these hooks given on its command line, captured 3 Oct 2026.
HOOKS = {"SessionStart": [("/usr/bin/python3 /repo/tools/codex-seat.py capture", 5)],
         "UserPromptSubmit": [("bash /repo/hooks/seat-state.sh", 3)],
         "Stop": [("bash /repo/hooks/seat-state.sh", 3), ("bash /repo/hooks/orchestrator-stop.sh", 3)],
         "Interrupt": [("bash /repo/hooks/seat-state.sh", 3)],
         "PermissionRequest": [("bash /repo/hooks/seat-state.sh", 3)]}
CODEX = {
    "session_start:0:0": "08f3e8f2cf105abfedf19931921aab34f2c1d1e689099aa7b0e73d76faa9fe92",
    "user_prompt_submit:0:0": "fd11767f233eef29de09af33ade4aadd852035d57078db2319e5a2b994794e35",
    "stop:0:0": "486f75f24bc0da1bd386ebd1ee5d9ac9289f6d59faabd6ff9d431b4edf2f8275",
    "stop:0:1": "8685042ddef8d1705a49c9fc70344cf5a085f538ec4e4f52502081cb01a883d2",
    "interrupt:0:0": "e376187e62d824d7de00d343edc5f71df565877cf47c6f7c5547feb3dede8298",
    "permission_request:0:0": "99205413bb3bf695b0e8c4131068cc1fca5fac81fd9232fd5d0d308dfaa51edc"}
# A group with a matcher hashes it too: the hash codex-cli 0.160.1 trusted on 12 Oct 2026 for
# this hook, in the run that proved its PreToolUse fires for the seat's question tool.
MATCHED = ({"PreToolUse": [("python3 /var/tmp/codex-hookprobe.Ofmeo2/hook.py matched block", 10)]},
           {"PreToolUse": "request_user_input_async"})
# ... and two hooks in a group under a regex matcher, and a tool's end: what codex-cli 0.160.1's
# app server answered `hooks/list` with on 14 Oct 2026, with no warning.
QUESTIONS = ({"PreToolUse": [("/usr/bin/python3 /repo/tools/codex-seat.py ask", 10),
                             ("bash /repo/hooks/seat-state.sh", 3)],
              "PostToolUse": [("/usr/bin/python3 /repo/tools/codex-seat.py answered", 3)]},
             {"PreToolUse": "request_user_input(_async)?"})


def state(flag):
    return {key.removeprefix("/<session-flags>/config.toml:"): value["trusted_hash"]
            .removeprefix("sha256:") for key, value in tomllib.loads(flag)["hooks"]["state"].items()}


def overrides(cmd):
    return [cmd[i + 1] for i, word in enumerate(cmd) if word == "-c"]


class HookTrust(unittest.TestCase):
    def test_hashes_are_codexs_own(self):
        self.assertEqual(state(codex.trust(HOOKS)), CODEX)
        self.assertEqual(state(codex.trust(*MATCHED)), {
            "pre_tool_use:0:0": "442297c174d5350388b64c404bc3f722266af12302224584eb5e568cc0851806"})
        self.assertEqual(state(codex.trust(*QUESTIONS)), {
            "pre_tool_use:0:0": "e0235778b442be3fbec91a18a34bc7550c6e363ba7040b95602ee2bb87ed86ff",
            "pre_tool_use:0:1": "ad06a04bbc6ec7918889960fd8c6563841b77d45e1423cbbba13601771489023",
            "post_tool_use:0:0": "7fa0bfecd8d7c069ec92da951491afd852f4c4f04560e26102a858f9f37cc6e6"})

    def test_seat_launch_trusts_exactly_its_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "codex"
            fake.write_text("#!/bin/sh\necho '  --dangerously-bypass-hook-trust'\n")
            fake.chmod(0o755)
            seen = []
            with patch.dict(os.environ, {codex.RECEIPT_ENV: str(Path(tmp) / "receipt"),
                                         "HOME": tmp}):
                codex.main(["--", str(fake)], launch=lambda cmd, receipt: seen.append(cmd) or 0)
        flags = overrides(seen[0])
        installed, matchers = {}, {}
        for flag in flags:
            hooks = tomllib.loads(flag).get("hooks", {})
            for event, groups in hooks.items():
                if event != "state":
                    self.assertEqual(len(groups), 1, flag)
                    installed[event] = [(h["command"], h["timeout"]) for h in groups[0]["hooks"]]
                    if "matcher" in groups[0]:
                        matchers[event] = groups[0]["matcher"]
        trusted = [flag for flag in flags if flag.startswith("hooks.state=")]
        self.assertEqual(len(installed), 7, installed)
        self.assertEqual(sum(map(len, installed.values())), 8)
        # a Stop goes through the one that hands it on with the background work in flight
        self.assertEqual(len(installed["Stop"]), 1)
        self.assertTrue(installed["Stop"][0][0].endswith("tools/codex-seat.py stop"))
        # a compaction's SessionStart reaches the seat's hook (`orch.rulebook_compacted`)
        self.assertIn("hooks/seat-state.sh", installed["SessionStart"][-1][0])
        # the seat's question tools, and only they: the one that waits for nobody goes to its
        # owner through ak, the Plan-mode dialog's is written down as the seat asking, by the
        # same hook once it lets the call through
        self.assertEqual(len(installed["PreToolUse"]), 1)
        self.assertTrue(installed["PreToolUse"][0][0].endswith("tools/codex-seat.py ask"))
        self.assertEqual(matchers, {"PreToolUse": "request_user_input(_async)?"})
        # a call's end goes through the check that it ends the question, never straight in
        self.assertTrue(installed["PostToolUse"][0][0].endswith("tools/codex-seat.py answered"))
        self.assertEqual(trusted, [codex.trust(installed, matchers)])
        self.assertNotIn("--dangerously-bypass-hook-trust", seen[0])

    def test_a_check_with_no_answer_tells_no_older_codex(self):
        run, launched, opened = subprocess.run, [], []
        with tempfile.TemporaryDirectory(prefix="ak-codex-hooks.") as tmp:
            fake = Path(tmp) / "codex"
            env = {codex.RECEIPT_ENV: str(Path(tmp) / "receipt"), "HOME": tmp, "AGENTKIT_SESSION": ""}
            def ask(cmd, **how):
                if limit is None:
                    raise BlockingIOError("no process left on the host")
                return run(cmd, **how | {"timeout": limit})

            for says, limit, started in (("echo old CLI", 5, opened), ("exit 1", 5, launched),
                                         ("echo old; exit 137", 5, launched), ("exit 0", 5, launched),
                                         ("kill -9 $$", 5, launched), ("echo old", 0, launched),
                                         ("echo old", None, launched), (None, 5, launched)):
                fake.unlink(missing_ok=True)
                if says is not None:    # an update can take the program away for a moment
                    fake.write_text(f"#!/bin/sh\n{says}\n")
                    fake.chmod(0o755)
                with self.subTest(says=says, limit=limit), patch.dict(os.environ, env), \
                     patch.object(codex.subprocess, "run", ask), \
                     patch.object(codex.os, "execvp", lambda _program, cmd: opened.append(cmd)):
                    codex.main(["--", str(fake)], launch=lambda cmd, _receipt: launched.append(cmd))
                    self.assertEqual((len(started), len(opened + launched)), (1, 1))
                    # the server's launch has the hooks, the other has none
                    flags = overrides(started.pop())
                    self.assertEqual(any(f.startswith("hooks.") for f in flags), started is launched)

    def test_installer_warns_only_for_an_older_codex(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "codex"
            env = dict(os.environ, HOME=tmp, PATH=tmp + os.pathsep + os.environ["PATH"])
            for says, warn in (("echo old CLI", True), ("echo old; exit 1", False),
                               ("echo '  '", False), ("echo --dangerously-bypass-hook-trust", False)):
                with self.subTest(says=says):
                    fake.write_text(f"#!/bin/sh\n{says}\n")
                    fake.chmod(0o755)
                    info = subprocess.run([REPO / "adapters/codex.sh", "hooks"], env=env,
                                          capture_output=True, text=True, check=True)
                    self.assertEqual("fall back to screen rules" in info.stderr, warn, info.stderr)

    def test_fresh_home_fails_instead_of_declining_hook_review(self):
        source = (REPO / "tests/e2e-fresh.sh").read_text()
        driver = source.split("cat >\"$WORK/ptydrive.py\" <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        fake = ("import sys\n"
                "if sys.argv[1] == 'review':\n"
                "    print('Hooks need review\\n3. Continue without trusting', flush=True)\n"
                "    if input().strip() != '3': sys.exit(1)\n"
                "print('Ask Codex to do anything', flush=True)\n"
                "input()\n")
        with tempfile.TemporaryDirectory(prefix=".ak-test-", dir=REPO) as tmp:
            tmp = Path(tmp)
            (tmp / "driver.py").write_text(driver)
            (tmp / "steps").write_text("expect 2 Ask Codex to do anything\n")
            for screen, rc in (("prompt", 0), ("review", 1)):
                with self.subTest(screen=screen):
                    result = subprocess.run(
                        [sys.executable, str(tmp / "driver.py"), str(tmp / "screen"),
                         str(tmp / "steps"), "--", sys.executable, "-c", fake, screen],
                        capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, rc, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
