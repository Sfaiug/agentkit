"""A repository's `tests:` suite runs once at landing.

Owner rule, 16 Sep, 25 Sep, 1 Oct, 2 Oct, 3 Oct, 5 Oct 2026: "Landing: each repository declares its
own suite, and ak runs it once, at landing, for the passed changes landing together, each tested on
top of those ahead; a round runs only the task's own checks, and there is no test-selection engine.
The suite reaches nothing beyond loopback; checks needing the outside world (`LIVE_CHECKS` in
`tests/suite_shares.py`, run by `tests/live.sh`) run after the host takes new code and when a
harness upgrades. Finished work waiting to land goes first, and landing takes about one suite
time." Held here with tests/test_suite_in_round.py, tests/test_landing_suite_offline.py,
tests/test_merge_train.py and tests/test_gate_landers.py.
"""

from contextlib import ExitStack, nullcontext
from functools import partial
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import venv

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import account_home
from fixtures.hand_in import submitting
from agentkit import config, gate as check_gate, gc, gitcall, handback, host, roundloop, run, worker
from agentkit import suite_entry, verification, verification_history, verification_service, verification_worker

SUITE = 'test -f AGENTS.md && printf "piece %s\\n" "${AK_SHARD:-all}"'
CASE = """import unittest
class Charge(unittest.TestCase):
    def test_fee(self): self.assertEqual(4, 4)
"""
EARLY_EXIT = """import os, unittest
class Charge(unittest.TestCase):
    def test_fee(self): os._exit(0)
    def test_total(self): self.assertEqual(99, 100)
"""
INTERRUPTED = """import signal, unittest
class Charge(unittest.TestCase):
    def test_a(self):
        unittest.installHandler()
        signal.raise_signal(signal.SIGINT)
        self.assertEqual(4, 4)
    def test_b(self): self.assertEqual(99, 100)
"""
# Cases whose bodies never run, which unittest itself reports as passing.
UNRUN = (
    "import unittest\nclass C(unittest.TestCase):\n"
    "    async def test_fee(self): self.assertEqual(99, 100)\n",
    "import unittest\nclass C(unittest.TestCase):\n"
    "    def test_fee(self):\n        yield 4\n        self.assertEqual(99, 100)\n",
    "import unittest\nclass C(unittest.TestCase):\n"
    "    async def test_fee(self):\n        yield 4\n        self.assertEqual(99, 100)\n",
    "import unittest\nfrom unittest.mock import patch\nclass C(unittest.TestCase):\n"
    "    def test_ok(self): self.assertEqual(4, 4)\n"
    "    @patch('os.sep', '/')\n    def test_gen(self):\n        yield 4\n        self.fail()\n",
    "import unittest\nclass C(unittest.IsolatedAsyncioTestCase):\n"
    "    def test_gen(self):\n        yield 4\n        self.assertEqual(99, 100)\n",
    "import unittest\nasync def check(): assert False\n"
    "def load_tests(l, t, p): return unittest.TestSuite([unittest.FunctionTestCase(check)])\n",
    "import unittest\nclass Logged(unittest.FunctionTestCase):\n"
    "    def runTest(self): super().runTest()\n"
    "def check():\n    yield 4\n    assert False\n"
    "def load_tests(l, t, p): return unittest.TestSuite([Logged(check)])\n",
    CASE + "    @unittest.expectedFailure\n    async def test_tax(self): self.assertEqual(4, 4)\n",
)
# Coroutines that do run: in unittest's own async case, and in a project's.
ASYNC = (
    "import unittest\nclass C(unittest.IsolatedAsyncioTestCase):\n"
    "    async def test_ok(self): self.assertEqual(4, 4)\n",
    "import asyncio, unittest\nclass C(unittest.TestCase):\n"
    "    def _callTestMethod(self, method): asyncio.run(method())\n"
    "    async def test_ok(self): self.assertEqual(4, 4)\n",
)


class RepoSuiteFixture:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-repo-suite-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(account_home(self.root))
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), config.SESSION_ENV: "", config.RUN_DIR_ENV: "", "AK_RUN_DEPTH": "0",
            "AK_MAX_RUNS": "0", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        for name in ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG"):
            os.environ.pop(name, None)
        config.ensure_dirs()
        self.cfg = config.load()
        self.repo = self.root / "acme"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Suite test")
        self.git("config", "user.email", "suite@localhost")
        self.opts = {"--rounds": None, "--exec": None, "--review": None,
                     "--no-worktree": False, "--no-merge": False}
        self.logs, self.gates = [], []
        self.pieces = []
        self.stack.enter_context(patch.object(host, "host_readings", return_value={
            "cpus": 4, "load": 0, "free_mb": 820}))
        limited = worker.boxed
        def command(cmd, limit, **kw):
            if cmd == ["bash", "-c", SUITE]:
                self.pieces.append(kw["env"].get("AK_SHARD"))
            return limited(cmd, limit, **kw)
        self.stack.enter_context(patch.object(worker, "boxed", side_effect=command))
        for module, name, value in ((gc, "disk_pressure", False), (run, "launch_session", None),
                                    (run, "collect_usage", {}), (run, "pick_models", ("opus", "astra"))):
            self.stack.enter_context(patch.object(module, name, return_value=value))
        self.stack.enter_context(patch.object(run.usage, "pick_order",
                                             return_value=["opus", "astra"]))
        self.stack.enter_context(patch.object(worker, "call", side_effect=submitting(self.worker)))
        self.stack.enter_context(patch.object(gitcall, "gh", side_effect=AssertionError("GitHub")))
        # delivery is only its final check here: no remote, no PR
        self.stack.enter_context(patch.object(
            run, "merge", side_effect=lambda lp: run.final_check(lp, "origin/main")))
        gate = check_gate.run_done_when

        def record(cmds, cwd, log_path, *args, **kwargs):
            self.gates.append((Path(log_path).name, list(cmds)))
            return gate(cmds, cwd, log_path, *args, **kwargs)
        self.stack.enter_context(patch.object(check_gate, "run_done_when", side_effect=record))

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, agents):
        (self.repo / "AGENTS.md").write_text(agents)
        self.git("add", "AGENTS.md")
        self.git("commit", "-q", "-m", "fixture")

    def add_origin(self):
        origin = self.root / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True,
                       capture_output=True, text=True)
        self.git("remote", "add", "origin", str(origin))

    def worker(self, cfg, name, body, workspace, out_dir, role, session, **kwargs):
        text = ("VERDICT: PASS\n## Findings\n- none" if role.startswith("reviewer")
                else "## Summary\nFixture execution.")
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "final.md").write_text(text)
        return 0, text, "fixture-session", False

    def launch(self, name, checks, front="base: main\n", from_branch="", expected="pass"):
        directory = config.RUNS / name
        directory.mkdir()
        task = directory / "task.md"
        task.write_text(f"---\nrepo: {self.repo}\n{front}from: {from_branch}\nrounds: 1\n---\n# Suite once\n\n"
                        "## Goal\nShip it.\n\n## Done when\n```bash\n"
                        + "\n".join(checks) + "\n```\n")
        run.run_record.save_state(directory, {"repo": str(self.repo), "scratch": False, "contract": "checked"})  # settled by preflight
        state = run.loop(self.cfg, directory, task, self.opts, self.logs.append)
        self.assertEqual(state["state"], expected, self.logs)
        return state

    def rounds(self):
        return [cmds for name, cmds in self.gates if name == "donewhen.log"]

    def finals(self):
        return [cmds for name, cmds in self.gates if name == "final-check.log"]


class RepoSuite(RepoSuiteFixture, unittest.TestCase):
    def test_suites_running_pytest_indirectly_get_no_host_filter(self):
        with patch.dict(os.environ, PYTEST_ADDOPTS="-k smoke"):
            self.assertIsNone(check_gate.suite_env().get("PYTEST_ADDOPTS"))
            with gitcall.run_env():
                self.assertIsNone(check_gate.suite_env().get("PYTEST_ADDOPTS"))

    def test_a_background_check_gets_only_its_own_projects_pytest_options(self):
        command = 'test "$PYTEST_ADDOPTS" = "$OWN"'
        self.commit(f"---\ntests: {command}\n---\n")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("symbolic-ref", config.RULES_REF, "refs/remotes/origin/main")
        check_gate.checked_green(self.repo, {command: (4, 4)})
        verification.publish({self.repo: {}})
        (config.ENV / "other.env").write_text("PYTEST_ADDOPTS=-k smoke\n")
        ledger = config.STATE / "verification-ledger.json"
        for own in ("", "--strict-markers"):
            if own:
                stale = gitcall.addopts_digest({"PYTEST_ADDOPTS": "-q"})
                (config.ENV / "acme.env").write_text(
                    f"PYTEST_ADDOPTS={own}\n{gitcall.PROJECT_ADDOPTS}={stale}\n")
            for launcher, inherited in (("other", "-k smoke"), ("acme", own)):
                with self.subTest(own=own, launcher=launcher), patch.dict(os.environ, OWN=own), \
                        patch.object(check_gate, "_spare_hold"), \
                        patch.object(verification_service, "_allowed", return_value=True):
                    run.load_repo_env(self.root / launcher)
                    self.assertEqual(check_gate.suite_env().get("PYTEST_ADDOPTS", ""), inherited)
                    ledger.unlink(missing_ok=True)
                    verification_service.poll([self.repo])
                    attempts = json.loads(ledger.read_text())["attempts"]
                    self.assertEqual(attempts[str(self.repo)]["report"]["outcome"], "pass")

    def test_one_tracked_shell_suite_runs_at_landing(self):
        self.git("symbolic-ref", config.RULES_REF, "refs/remotes/origin/main")
        for name, shell, expected in (("scripts/test.sh", "/usr/bin/env bash", "bash"),
                                      ("test.sh", "/bin/sh", "sh"),
                                      ("tests/run.sh", "/bin/bash", "bash"),
                                      ("tests/test.sh", "/usr/bin/env sh", "sh"),
                                      ("run_tests.sh", "/bin/sh", "sh"),
                                      ("scripts/run_tests.sh", "/bin/bash", "bash"),
                                      ("scripts/run_local_tests.sh", "/usr/bin/env bash", "bash")):
            with self.subTest(path=name):
                path = self.repo / name
                path.parent.mkdir(exist_ok=True)
                path.write_text(f"#!{shell}\ntest -f AGENTS.md\n")
                self.git("add", name)
                self.commit("---\nusers: none\nhealth: none\n---\nSuite-Passed-Tree\n")
                self.git("update-ref", "refs/remotes/origin/main", "HEAD")
                path.write_text("#!/usr/bin/python3\n")
                suite = f"{expected} {name}"
                self.assertEqual(gitcall.declared(self.repo, "tests"), suite)
                self.assertEqual(gitcall.declared_suite(self.repo, "main"), suite)
                self.assertEqual(verification_history.subject(self.repo, self.git("rev-parse", "HEAD"))[2], suite)
                run.require_project_contract(self.repo)
                if name == "scripts/test.sh":
                    self.launch("inferred", ["true"])
                    self.assertEqual(self.finals(), [["true"], [suite]])
                self.git("rm", "-f", name)

    def test_a_package_test_that_only_calls_the_one_shell_suite_is_one_suite(self):
        package = self.repo / "package.json"

        def suite(files, test, agents="", **fields):
            self.git("rm", "-rfq", "--ignore-unmatch", ".")
            for name, text in files.items():
                (self.repo / name).parent.mkdir(exist_ok=True)
                (self.repo / name).write_text(text)
            package.write_text(json.dumps({**fields, "scripts": {
                "pretest": "echo 100 > price", "test": test, "posttest": "touch passed"}}))
            self.git("add", ".")
            self.commit(f"---\nhealth: none\n{agents}---\n")
            package.write_text("{}")  # Only the commit counts.
            head = self.git("rev-parse", "HEAD")
            found = gitcall.declared_suite(self.repo, ref=head)
            stored = verification_history.subject(self.repo, head)
            self.assertEqual(stored and stored[2], found)
            self.git("checkout", "-q", "package.json")
            self.assertFalse((self.repo / "price").exists(), "ran during discovery")
            return found

        for name, shell in (("scripts/test.sh", "bash"), ("test.sh", "sh"), ("tests/run.sh", "bash"),
                            ("tests/test.sh", "sh")):
            runner = {name: f"#!/usr/bin/env {shell}\ngrep -qx 100 price\n"}
            self.assertEqual(suite(runner, f"{shell} {name}"), "npm test", name)
        runner = {"scripts/test.sh": "#!/bin/bash\ngrep -qx 100 price\n"}
        same = "bash scripts/test.sh"
        self.assertEqual(suite({**runner, "pytest.ini": "[pytest]\n"}, same), "npm test")
        for test in ("sh scripts/test.sh", "bash ./scripts/test.sh", "bash test.sh", "scripts/test.sh", f"{same} fast",
                     f"bash -e {same[5:]}", f"{same} && true", f"{same}\n", f" {same}", f"CI=1 {same}", "node --test"):
            self.assertIsNone(suite(runner, test), test)
        self.assertIsNone(suite({**runner, "test.sh": "#!/bin/sh\nexit 1\n"}, same))
        self.assertIsNone(suite({**runner, ".npmrc": "ignore-scripts=true\n"}, same))
        self.assertIsNone(suite(runner, same, workspaces=["packages/*"]))
        self.assertIsNone(suite(runner, same, config={"price": "99"}))
        self.assertIsNone(suite(runner, same, "tests: none\n"))
        self.assertEqual(suite(runner, same, "tests: false\n"), "false")
        if not shutil.which("npm"):
            return
        for price, passes in ((100, True), (99, False)):
            with self.subTest(price=price):
                command = suite({"scripts/test.sh": f"#!/bin/bash\ngrep -qx {price} price\n"}, same)
                result = subprocess.run(["bash", "-c", command], cwd=self.repo, capture_output=True, timeout=60,
                                        env={**os.environ, "npm_config_offline": "true"})
                self.assertEqual(result.returncode == 0, passes, result.stdout + result.stderr)
                self.assertEqual((self.repo / "passed").exists(), passes)
                for made in ("price", "passed"):
                    (self.repo / made).unlink(missing_ok=True)

    def test_shell_placeholders_do_not_declare_or_compete_with_a_suite(self):
        (self.repo / "scripts").mkdir()
        (self.repo / "scripts/test.sh").write_text("#!/bin/sh\nexit 0\n")
        (self.repo / "Makefile").write_text("test:\n\tsh scripts/test.sh\n")
        self.git("add", "scripts/test.sh", "Makefile")
        for line, expected in (("", None), ("tests: sh scripts/test.sh\n", "sh scripts/test.sh"),
                               ("tests: none\n", None)):
            self.commit(f"---\nusers: none\nhealth: none\n{line}---\n")
            head = self.git("rev-parse", "HEAD")
            self.assertEqual(gitcall.declared_suite(self.repo, ref=head), expected)
            subject = verification_history.subject(self.repo, head)
            self.assertEqual(subject and subject[2], expected)

        def discover(body, other=None):
            script = f"#!/usr/bin/env bash\n{body}\n".encode()
            return suite_entry.discover(lambda *paths: {"tests/run.sh": script, **(other or {})})

        for body in ("true", ":", "set -eu", "echo ok", "true;  # no tests", "echo pending && exit 0",
                     "set -eu\n\n  # pending\n  echo \"no tests yet\"\nexit 0",
                     "printf 'nothing\\n'\nexit 0", "printf '%s\\n' 'no tests'", "", " \t\n\t# pending\r",
                     "\ttrue \t", "true\t# comment", "# pending\u2028sh check.sh",
                     "true;# no tests", "exit 0;# TODO", "echo '[SKIP] No tests configured'",
                     "printf '%s\\n' 'No tests (yet)'", "echo '$(sh check.sh) is 0% done'",
                     'echo "There aren\'t any \\"real\\" tests; \\$0 spent"'):
            self.assertIsNone(discover(body), body)
        for body in ("exit 1", "false", "set -eu\ntest -f AGENTS.md", "echo ready; false",
                     "printf '%s\\n' result\nsh check.sh", 'echo "$(sh test-api.sh)"',
                     'printf "%s\\n" "$(sh check.sh)"', "echo ok && exit 1",
                     r'echo "\\$(sh check.sh)"', "echo 'ok' $(sh check.sh)", "echo 'ok'; sh 'check.sh'",
                     "echo `sh check.sh`", "echo ok > result", "echo ok | grep ok"):
            self.assertEqual(discover(body), "bash tests/run.sh", body)
        # Bash fails each of these, most because only a newline, space or tab separates its words.
        for body in ("true\r", "\r", "true\xa0", "true\u2028# notes", "set -eu\ntrue\x1c", "true\x85", "\ftrue",
                     "exit 0\v", "exit +1", "printf --", "true#TODO", "echo 'ok';#\nfalse", "printf '%d' none"):
            self.assertEqual(discover(body, {"pytest.ini": b"[pytest]\n"}), "bash tests/run.sh", repr(body))
        self.assertEqual(discover("true", {"test.sh": b"#!/bin/sh\nexit 1\n"}), "sh test.sh")
        self.assertEqual(discover("echo ok", {"pytest.ini": b"[pytest]\n"}), suite_entry.CONFIGURED_PYTEST)

    def test_only_tracked_root_pytest_settings_declare_pytest(self):
        rules = "---\nusers: none\nhealth: none\n---\n"
        (self.repo / "nested").mkdir()
        for path, text in (("nested/pytest.ini", "[pytest]\n"), ("nested/.pytest.ini", "[pytest]\n"),
                           ("nested/tox.ini", "[pytest]\n"), ("nested/setup.cfg", "[tool:pytest]\n"),
                           ("nested/pyproject.toml", "[tool.pytest.ini_options]\n"),
                           ("tox.ini", "[tox]\nenvlist = py311\n[testenv]\ncommands = pytest\n"),
                           ("setup.cfg", "[metadata]\nname = acme\n[pytest]\n"),
                           ("pyproject.toml", '[project]\nname = "acme"\ndependencies = ["pytest"]\n[tool.ruff]\n'),
                           ("conftest.py", "open('ran', 'w').close()\n")):
            (self.repo / path).write_text(text)
        self.git("add", ".")
        self.commit(rules)
        self.assertIsNone(gitcall.declared_suite(self.repo))

        cases = (("pytest.ini", "[pytest]\n"),
                 (".pytest.ini", "[pytest]\n"),
                 ("tox.ini", "[tox]\nenvlist = py311\n\n[pytest]\naddopts = -q\n"),
                 ("setup.cfg", "[metadata]\nname = acme\n\n[tool:pytest]\ntestpaths = tests\n"),
                 ("pyproject.toml", '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'),
                 ("pyproject.toml", '[tool.pytest]\nminversion = "9.0"\naddopts = ["-q"]\n'))
        for path, text in cases:
            with self.subTest(path=path, text=text.splitlines()[0]):
                target = self.repo / path
                if target.exists() or target.is_symlink():
                    self.git("rm", "-f", path)
                    self.commit(rules)
                target.write_text(text)
                self.assertIsNone(gitcall.declared_suite(self.repo))
                for link in (f"nested/{path}", "missing"):
                    target.unlink()
                    target.symlink_to(link)
                    self.git("add", path)
                    self.commit(rules)
                    self.assertIsNone(gitcall.declared_suite(self.repo, ref="HEAD"))

                target.unlink()
                target.write_text(text)
                self.git("add", path)
                self.commit(rules)
                head = self.git("rev-parse", "HEAD")
                self.git("update-ref", config.RULES_REF, head)
                target.write_text("stale")
                self.assertEqual(gitcall.declared_suite(self.repo, ref=head), suite_entry.CONFIGURED_PYTEST)
                self.assertEqual(verification_history.subject(self.repo, head)[2], suite_entry.CONFIGURED_PYTEST)
                run.require_project_contract(self.repo)
                self.assertFalse((self.repo / "ran").exists())
                self.git("rm", "-f", path)
                self.commit(rules)

        oid = self.git("rev-parse", f"{head}:pyproject.toml")
        (self.repo / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
        with self.assertRaises(config.Error):
            gitcall.declared_suite(self.repo, ref=head)
        with self.assertRaises(config.Error):
            run.require_project_contract(self.repo)
        self.assertIsNone(verification_history.subject(self.repo, head))

    def test_pytest_settings_need_a_real_section_or_table(self):
        for path, section, wrong in (("pytest.ini", "pytest", "tool:pytest"),
                                     (".pytest.ini", "pytest", "tool:pytest"),
                                     ("tox.ini", "pytest", "tool:pytest"),
                                     ("setup.cfg", "tool:pytest", "pytest")):
            def discover(raw, name=path):
                return suite_entry.discover(lambda *paths: {name: raw})

            for header in (f"[{section}]", f"[{section}] # was [other]", f"[{section}] ; settings"):
                for sep in ("\n", "\r\n"):
                    with self.subTest(path=path, header=header, sep=sep):
                        raw = f"[other]{sep}k = v{sep}{header}{sep}addopts = -q{sep}".encode()
                        self.assertEqual(discover(raw), suite_entry.CONFIGURED_PYTEST)
            bad = (b"", f"# [{section}]\n".encode(), f"[{section.capitalize()}]\n".encode(),
                   f"[{wrong}]\n".encode(), f"[{section}] off\n".encode(),
                   f"[other]\n  [{section}]\n".encode(), f"[other]\nvalue =\n  [{section}]\n".encode(),
                   f"[other]\n[{section}] = 1\n[other2]\n  [{section}]\n".encode(),
                   f"stray\n[{section}]\n".encode(), f"[{section}]\nbroken\n".encode(),
                   f"[{section}]\n[{section}]\n".encode(), f"[{section}]\n# ".encode() + b"\xff",
                   f"[{section}]\nkey = \0".encode(), f"# was\u2028[{section}]\n".encode())
            for raw in bad:
                with self.subTest(path=path, raw=raw):
                    self.assertIsNone(discover(raw))

        def toml(raw):
            return suite_entry.discover(lambda *paths: {"pyproject.toml": raw})

        for good in (b"[tool.pytest.ini_options]\n",
                     b'[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
                     b"[tool.pytest]\n",
                     b'[tool.pytest]\nminversion = "9.0"\naddopts = ["-q"]\n',
                     b'[tool.pytest.markers]\nslow = "slow tests"\n',
                     b'[tool]\npytest = { addopts = ["-q"] }\n'):
            with self.subTest(good=good):
                self.assertEqual(toml(good), suite_entry.CONFIGURED_PYTEST)
        for raw in (b"", b"# [tool.pytest.ini_options]\n", b"# [tool.pytest]\n",
                    b'[project]\nname = "acme"\ndependencies = ["pytest"]\n',
                    b'[project]\ndescription = "[tool.pytest.ini_options]"\n',
                    b'[pytest]\naddopts = ["-q"]\n', b"[tool.Pytest]\n",
                    b"[Tool.pytest.ini_options]\n", b"[tool.pytest-cov]\nbranch = true\n",
                    b'[tool]\npytest = "yes"\n', b"[tool]\npytest = true\n",
                    b"[[tool.pytest]]\n", b"[[tool.pytest.ini_options]]\n",
                    b'[tool.pytest]\nini_options = "bad"\n', b'tool = "pytest"\n',
                    b"[tool.pytest]\nbroken =\n", b"[tool.pytest]\n[tool.pytest]\n",
                    b"[tool.pytest]\n# \xff", b'[tool.pytest]\na = "\0"\n',
                    b"a = " + b"[" * 2000 + b"]" * 2000):
            with self.subTest(raw=raw):
                self.assertIsNone(toml(raw))

        cfg = {"pyproject.toml": b'[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'}
        self.assertEqual(suite_entry.discover(lambda *p: {**cfg, "tox.ini": b"[tox]\nenvlist = py311\n"}),
                         suite_entry.CONFIGURED_PYTEST)
        self.assertEqual(suite_entry.discover(lambda *p: {**cfg, "package.json": b'{"scripts":{"test":"exit 1"}}'}),
                         suite_entry.CONFIGURED_PYTEST)
        self.assertEqual(suite_entry.discover(lambda *p: {**cfg, "package.json": b'{"scripts":{"test":"node t.js"}}'}),
                         "npm test")
        cfg["test.sh"] = b"#!/bin/sh\ntest -f AGENTS.md\n"
        self.assertEqual(suite_entry.discover(lambda *p: cfg), "sh test.sh")
        self.assertIsNone(suite_entry.discover(lambda *p: {
            **cfg, "package.json": b'{"scripts":{"test":"node t.js"}}'}))

    def test_inferred_pytest_loads_the_installation_before_project_imports(self):
        command = suite_entry.CONFIGURED_PYTEST
        self.assertNotIn("\n", command)
        env = self.root / "env"
        venv.EnvBuilder().create(env)
        site = next(env.glob("lib/python*/site-packages"))
        (self.repo / "src/pytest").mkdir(parents=True)
        for name in ("pytest.py", "src/pytest/__init__.py"):
            (self.repo / name).write_text("open('shadowed', 'w').close()\ndef main(): return 0\n")
        (self.repo / "root_helper.py").touch()
        (self.repo / "src/src_helper.py").touch()

        def suite(path, status=0, reports="pass", **given):
            return subprocess.run(["bash", "-c", command], cwd=self.repo, capture_output=True, env={
                **os.environ, "PATH": f"{env}/bin:{os.environ['PATH']}", "PYTHONPATH": path,
                "PYTEST_ADDOPTS": "-k smoke", "STATUS": str(status), "REPORTS": reports, **given})

        def code(*args, **kwargs):
            return suite(*args, **kwargs).returncode

        self.assertNotEqual(code("."), 0)
        meta = site / "pytest-1.dist-info"
        meta.mkdir()
        (meta / "METADATA").write_text("Name: pytest\nVersion: 1\n")
        self.assertNotEqual(code(".:src"), 0)
        runner = site / "pytest.py"
        for broken in ("raise ImportError('broken')\n", "raise SystemExit(0)\n", "main = None\n"):
            runner.write_text(broken)
            self.assertNotEqual(code("src"), 0)
        runner.write_text("""import os, sys, types
def main(args=None, plugins=()):
    import root_helper, src_helper
    assert os.getenv("PYTEST_ADDOPTS") == os.getenv("KEPT")
    assert sys.argv == ['pytest', '-p', 'no:cacheprovider']
    plugin, = plugins
    monitors = []
    plugin.pytest_configure(types.SimpleNamespace(pluginmanager=types.SimpleNamespace(
        add_hookcall_monitoring=lambda before, after: monitors.append(after))))
    for event in os.environ['REPORTS'].split():
        outcome, _, phase = event.partition(':')
        if outcome == 'exit':
            sys.exit(0)
        if outcome == 'interrupt':
            plugin.pytest_keyboard_interrupt(None)
            continue
        if outcome in ('internalerror', 'sessionfinish'):
            raised = (SystemExit, SystemExit(0), None) if phase == 'raise' else None
            monitors[0](types.SimpleNamespace(excinfo=raised), 'pytest_' + outcome, [],
                        {'exitstatus': int(phase) if phase.isdigit() else 0})
            continue
        report = types.SimpleNamespace(when=phase or 'call', passed=outcome in ('pass', 'xpass'),
                                       skipped=outcome in ('skip', 'xfail'), failed=outcome == 'fail')
        if outcome in ('xfail', 'xpass'):
            report.wasxfail = ''
        (plugin.pytest_collectreport if phase == 'collect' else plugin.pytest_runtest_logreport)(report)
    return int(os.environ['STATUS'])
""")
        for path in ("src", ".:src"):
            for status in (0, 1, 5):
                self.assertEqual(code(path, status), status)
        own = "--strict-markers"
        marker = {gitcall.PROJECT_ADDOPTS: gitcall.addopts_digest({"PYTEST_ADDOPTS": own})}
        self.assertEqual(code("src", PYTEST_ADDOPTS=own, KEPT=own, **marker), 0)
        for host in ("-k smoke", "--ignore=tests", f"{own} -k smoke"):
            self.assertEqual(code("src", PYTEST_ADDOPTS=host, **marker), 0)
        for says, runs in (
                (b"no passing test calls", ("", "pass:collect", "pass:setup skip pass:teardown", "xfail", "xpass")),
                (b"reported a failure", ("pass fail", "fail pass sessionfinish:0", "pass fail:setup", "pass fail:teardown",
                                         "fail:collect pass")),
                (b"stopped before it finished", ("interrupt", "pass interrupt sessionfinish:0", "pass exit",
                                                 "pass internalerror sessionfinish:0", "pass sessionfinish:raise"))):
            for reports in runs:
                with self.subTest(reports=reports):
                    ended = suite("src", reports=reports)
                    self.assertEqual(ended.returncode, 1)
                    self.assertIn(says, ended.stderr)
                    self.assertEqual(code("src", 2, reports), 1 if "exit" in reports else 2)
        self.assertEqual(code("src", reports="skip pass skip"), 0)
        self.assertEqual(code("src", 5, reports=""), 5)
        # A retry plugin reports "rerun" for an attempt that does not count.
        self.assertEqual(code("src", reports="pass:collect xfail rerun pass sessionfinish:0"), 0)
        # The project replaced the status pytest itself ended with.
        self.assertEqual(code("src", reports="pass sessionfinish:3"), 3)
        for status, reports in ((256, "pass"), (256, "pass interrupt"), (0, "pass sessionfinish:256")):
            self.assertEqual(code("src", status, reports), 1)
        # A project import such as conftest.py can exit before pytest starts its session.
        (self.repo / "root_helper.py").write_text("import os, sys\nsys.exit(int(os.environ['STATUS']))\n")
        self.assertNotEqual(code("src"), 0)
        self.assertEqual(code("src", 2), 2)
        self.assertFalse((self.repo / "shadowed").exists())
        self.assertEqual(list(self.repo.rglob("__pycache__")), [])

    def test_inferred_pytest_requires_its_own_process_to_finish(self):
        if subprocess.run(["python3", "-B", "-E", "-P", "-c", "import pytest"], capture_output=True).returncode:
            self.skipTest("needs pytest")
        (self.repo / "tests").mkdir()
        module, conftest = self.repo / "tests/test_price.py", self.repo / "tests/conftest.py"
        env = {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTEST_PLUGINS": "", "PYTHONPATH": ""}
        head = "import atexit, os, signal, time\n"
        good, bad = "def test_price(): assert 4 == 4\n", "def test_price(): assert 4 == 5\n"
        # The fork reaches the end of the launcher before the process it came from exits zero.
        fork = "def test_fork():\n    pid = os.fork()\n    if pid:\n        os.waitpid(pid, 0)\n        "
        # A daemon that holds the pipe until the test below ends it: a launcher that waits for it hangs.
        daemon = ("def test_daemon():\n    if os.fork() == 0:\n        null = os.open(os.devnull, os.O_RDWR)\n"
                  "        os.dup2(null, 1), os.dup2(null, 2)\n        open('daemon', 'w').write(str(os.getpid()))\n"
                  "        signal.pause()\n    while not (os.path.exists('daemon') and open('daemon').read()):\n"
                  "        time.sleep(0.01)\n")
        stopped = b"pytest stopped before it finished"
        cases = ((good, "", 0, b""), (bad, "", 1, b""),
                 ("def test_price(): os._exit(0)\n", "", 1, stopped),
                 (good + "def test_late(): os._exit(0)\n", "", 1, stopped),
                 (bad, "os._exit(0)\n", 1, stopped),
                 ("def test_price(): os.execlp('true', 'true')\n", "", 1, stopped),
                 ("atexit.register(os._exit, 0)\n" + bad, "", 1, stopped),
                 ("atexit.register(os._exit, 7)\n" + good, "", 7, b""),
                 (fork + "os._exit(0)\n", "", 1, stopped),
                 (fork + "assert True\n", "", 0, b""),
                 ("def test_price(): os.kill(os.getpid(), signal.SIGKILL)\n", "", 137, b""),
                 # Ctrl-C in a terminal reaches the observer and pytest alike.
                 ("def test_price():\n    os.killpg(0, signal.SIGINT)\n    time.sleep(60)\n", "", 2, b""))
        for command in (suite_entry.PYTEST, suite_entry.CONFIGURED_PYTEST):
            for source, setup, expected, says in cases:
                with self.subTest(configured=command == suite_entry.CONFIGURED_PYTEST, source=source, setup=setup):
                    module.write_text(head + source)
                    conftest.write_text(head + setup)
                    ended = subprocess.run(["bash", "-c", command], cwd=self.repo, env=env, capture_output=True,
                                           start_new_session=True)
                    self.assertEqual(ended.returncode, expected, ended.stderr)
                    self.assertEqual(ended.stderr.strip(), says)
            module.write_text(head + daemon)
            conftest.write_text("")
            ended = subprocess.run(["bash", "-c", command], cwd=self.repo, env=env, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=True, timeout=300)
            held = self.repo / "daemon"
            os.kill(int(held.read_text()), signal.SIGKILL)     # alive, or this raises
            held.unlink()
            self.assertEqual(ended.returncode, 0)

    def test_unittest_package_on_the_rules_tip_runs_at_landing(self):
        tests = self.repo / "tests"
        tests.mkdir()
        (tests / "__init__.py").write_text('"""Tests."""\n')
        (tests / "helper.py").write_text("open('ran', 'w').close()\n")
        (tests / "test_fee.py").write_text("from . import helper\nimport unittest.mock\n" + CASE + """
class Pending(unittest.TestCase):
    @classmethod
    def setUpClass(cls): raise unittest.SkipTest("later")
    def test_pending(self): self.fail()
""")
        self.git("add", "tests")
        self.commit("---\nusers: none\nhealth: none\n---\nSuite-Passed-Tree\n")
        head = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", head)
        self.git("update-ref", config.RULES_REF, head)
        (tests / "__init__.py").write_text("def load_tests(*args): return None\n")
        self.git("commit", "-qam", "package takes over discovery")
        self.assertIsNone(gitcall.declared_suite(self.repo))
        run.require_project_contract(self.repo)
        self.assertEqual(gitcall.declared_suite(self.repo, "main"), suite_entry.UNITTEST)
        self.assertEqual(verification_history.subject(self.repo, head)[2], suite_entry.UNITTEST)
        self.assertIsNone(verification_history.subject(self.repo, self.git("rev-parse", "HEAD")))
        self.assertFalse((self.repo / "ran").exists())
        self.launch("inferred", ["true"])
        self.assertEqual(self.finals(), [["true"], [suite_entry.UNITTEST]])

    def test_unittest_needs_a_success_and_no_errors(self):
        tests = self.repo / "tests"
        tests.mkdir()
        (self.repo / "unittest.py").write_text("raise SystemExit(0)\n")
        module = tests / "test_fee.py"
        os.environ.pop("PYTHONUSERBASE", None)
        os.environ["PATH"] = f"{sys.base_prefix}/bin:{os.environ['PATH']}"
        site = Path(subprocess.check_output(["python3", "-E", "-P", "-m", "site", "--user-site"], text=True).strip())
        self.assertTrue(site.is_relative_to(self.root))
        site.mkdir(parents=True, exist_ok=True)
        (site / "acmedep.py").touch()

        def run_suite():
            return subprocess.run(suite_entry.UNITTEST, cwd=self.repo, shell=True, capture_output=True,
                                  env={**os.environ, "PYTHONPATH": str(self.root / "other")})

        module.write_text("import acmedep\n" + CASE)
        passed = run_suite()
        self.assertEqual(passed.returncode, 0, passed.stderr)
        self.assertIn(b"test_fee", passed.stderr)
        for source in ASYNC:
            module.write_text(source)
            self.assertEqual(run_suite().returncode, 0, source)
        for source in ("", "raise ImportError\n", EARLY_EXIT, INTERRUPTED, *UNRUN, CASE.replace("4, 4", "4, 5"),
                       CASE + "    def test_tax(self): self.fail()\n",
                       CASE.replace("class Charge", "@unittest.skip('later')\nclass Charge")):
            with self.subTest(source=source):
                module.write_text(source)
                self.assertNotEqual(run_suite().returncode, 0)
        self.assertFalse((tests / "__pycache__").exists())
        module.write_text(CASE)
        (tests / "__init__.py").touch()
        (self.root / "other").mkdir()
        tests.rename(self.root / "other/tests")
        self.assertNotEqual(run_suite().returncode, 0)

    def test_unittest_return_values_follow_project_warning_filters(self):
        def passes(source):
            (self.repo / "test_fee.py").write_text("import unittest, warnings\n" + source)
            return not subprocess.run(["bash", "-c", suite_entry.ROOT_UNITTEST], cwd=self.repo,
                                      capture_output=True).returncode

        for base, prefix in (("TestCase", ""), ("IsolatedAsyncioTestCase", "async ")):
            case = f"class Charge(unittest.{base}):\n    {prefix}def test_fee(self): return False\n"
            self.assertTrue(passes("warnings.simplefilter('error')\n" + case), base)
            for action in ("error", "ignore"):
                with self.subTest(base=base, action=action):
                    setup = f"    def setUp(self): warnings.simplefilter({action!r}, DeprecationWarning)\n"
                    self.assertEqual(passes(case + setup), action == "ignore")
        self.assertTrue(passes("""def check():
    warnings.simplefilter('error', DeprecationWarning)
    return 17
def load_tests(l, t, p): return unittest.TestSuite([unittest.FunctionTestCase(check)])
"""))

    def test_unittest_abstains_on_competing_collections_and_links(self):
        (self.repo / "tests").mkdir()
        (self.repo / "tests/test_fee.py").write_text(CASE)
        extras = ["tests/latest.py", ".keep", "uv.lock", "poetry.lock", "src/acme/py.typed",
                  "data/.gitkeep", "billing/templates/invoice.html"]
        self.assertEqual(suite_entry.unittest_paths(["tests/test_fee.py", *extras]), ["tests/test_fee.py"])
        (self.repo / "pyproject.toml").write_text('[project]\nname = "acme"\n[project.scripts]\nacme = "acme:main"\n')
        (self.repo / "setup.cfg").write_text("[options.entry_points]\nconsole_scripts =\n    app = acme.scripts:main\n")
        self.git("add", ".")
        self.commit("---\nusers: none\nhealth: none\n---\n")
        (self.repo / "tests/test_fee.py").write_text("def test_other(): assert False\n")
        self.assertEqual(gitcall.declared_suite(self.repo), suite_entry.UNITTEST)
        for path in ("tests/nested/test_tax.py", "src/billing/tests/test_tax.py", "billing/tax_test.py",
                     "tests/test-bad.py", "web/tax.test.js", "__tests__/tax.js", "web/tax.cy.js",
                     "scripts/test", "bin/check", "runtests.py", "Makefile", "justfile", "tox.ini", "noxfile.py",
                     "features/fee.feature", "Cargo.toml", "tests/__main__.py", "tests/run_all.py",
                     "dodo.py", "tasks.py"):
            with self.subTest(path=path):
                self.assertIsNone(suite_entry.unittest_paths(["tests/test_fee.py", path]))
        for table in ("tool.poe.tasks", "tool.taskipy.tasks", "tool.pixi.tasks", "tool.hatch.envs.default.scripts",
                      "tool.tox.env_run_base", "project.scripts"):
            with self.subTest(table=table):
                raw = f'[{table}]\ntest = "acme.dev:test"\n'.encode()
                self.assertIsNone(suite_entry.discover(lambda *p: {"pyproject.toml": raw}, self.fail))
        cfg = b"[options.entry_points]\nconsole_scripts =\n    test = acme.dev:test\n"
        self.assertIsNone(suite_entry.discover(lambda *p: {"setup.cfg": cfg}, self.fail))
        for path in ("test.sh", "tests/test_link.py"):
            (self.repo / path).symlink_to("missing")
            self.git("add", path)
            self.git("commit", "-qm", "competing suite")
            self.git("update-ref", config.RULES_REF, "HEAD")
            with self.assertRaisesRegex(run.Refused, "missing tests:"):
                run.require_project_contract(self.repo)
            self.git("rm", path)

    def test_unittest_requires_plain_cases_without_hidden_or_replaced_tests(self):
        def accepts(source):
            return suite_entry.flat_suite({"tests/test_fee.py": source.encode()}) == suite_entry.UNITTEST

        self.assertTrue(accepts(CASE + 'if __name__ == "__main__": unittest.main()\n'))
        direct = CASE.replace("import unittest", "from unittest import TestCase").replace("unittest.TestCase", "TestCase")
        self.assertTrue(accepts(direct))
        for source in ("# import unittest\n# class Charge(unittest.TestCase): pass\n",
                       direct.replace("from unittest", "from .unittest"),
                       CASE.replace("import unittest", "from . import unittest"),
                       CASE.replace("import unittest", "import unittest\nimport other as unittest"),
                       "from helper import *\n" + CASE, CASE + "from helper import load_tests\n",
                       CASE + "from helper import test_tax\n", CASE + "def test_tax(): assert False\n",
                       CASE + "test_tax = lambda: False\n", CASE + CASE, CASE + "    def test_tax(self): yield 1\n",
                       CASE + "    def test_fee(self): pass\n", CASE + "    test_fee = None\n"):
            with self.subTest(source=source):
                self.assertFalse(accepts(source))

    def test_pytest_driver_needs_one_unconfigured_collection_on_the_pinned_tree(self):
        driver = """import os, subprocess, sys
from pathlib import Path
Path("loaded").touch()
test = "tests/test_fee.py"
if not os.getenv("AK_ONLY"):
    cmd = [sys.executable, "-B", "-m", "pytest", "-q", test]
    code = subprocess.run(cmd).returncode
    Path(os.environ["AK_RAN"]).write_text(test)
    if code:
        Path(os.environ["AK_FAILED"]).write_text(test)
    sys.exit(code)
"""
        case = "def test_fee(fee): assert fee == 4\n"
        fixture = "import pytest\n@pytest.fixture\ndef fee(): return 4\n"
        files = {"tests/run.py": driver, "tests/test_fee.py": case, "tests/conftest.py": fixture,
                 "units/fee.service": "", "units/fee.timer": "", "scripts/build.sh": "",
                 ".version": "", "settings.toml": "", "data/fees.json": "{}"}
        for path, body in files.items():
            file = self.repo / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(body)
        self.git("add", ".")
        self.git("commit", "-qm", "project")
        base = self.git("rev-parse", "HEAD")
        (self.repo / "tests/run.py").write_text("raise SystemExit(1)\n")

        def check(head, expected):
            self.assertEqual(gitcall.declared_suite(self.repo, ref=head), expected)
            subject = verification_history.subject(self.repo, head)
            self.assertEqual(subject and subject[2], expected)
            self.assertFalse((self.repo / "loaded").exists())

        check(base, suite_entry.PYTEST_DRIVER)
        self.assertFalse(check_gate.names_shard(suite_entry.PYTEST_DRIVER))
        with patch.object(verification_history, "RULE_BYTES", len(driver) + len(case) + len(fixture) - 1):
            check(base, None)
        self.git("rm", "--cached", "tests/test_fee.py")
        self.git("commit", "-qm", "no test modules")
        check(self.git("rev-parse", "HEAD"), None)
        for path, source, expected in (
                ("AGENTS.md", "---\ntests: none\n---\n", None),
                ("AGENTS.md", "---\ntests: custom\n---\n", "custom"),
                ("test.sh", "#!/bin/sh\npython3 verify.py\n", "sh test.sh"),
                ("Makefile", "test:\n\tpytest\n", suite_entry.MAKE_TEST),
                ("pytest.ini", "[pytest]\n", suite_entry.CONFIGURED_PYTEST),
                ("package.json", '{"scripts":{"test":"node --test"}}', suite_entry.NODE_TEST),
                ("pyproject.toml", '[tool.pytest]\nini_options = "bad"\n', None),
                ("setup.cfg", "[tool:pytest]\n[tool:pytest]\n", None),
                ("pytest.toml", "[pytest]\n", None), ("web/package.json", "{}", None),
                ("fee.test.js", "", None), ("scripts/test", "", None), ("test_tax.py", case, None),
                ("tests/test_fee.py", "def test_fee(:", None), ("scripts/test_all.sh", "", None),
                ("tests/run.py", None, None), ("tests/test_link.py", None, None), ("tests/__init__.py", None, None)):
            with self.subTest(path=path):
                self.git("read-tree", base)
                mode = "120000" if source is None else "100644"
                blob = self.root / "blob"
                blob.write_text("missing" if source is None else source)
                oid = self.git("hash-object", "-w", str(blob))
                self.git("update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}")
                self.git("commit", "-qm", "other evidence")
                check(self.git("rev-parse", "HEAD"), expected)

    def test_pytest_driver_requires_literal_keys_and_an_adjacent_command(self):
        keys = '"AK_ONLY", "AK_RAN", "AK_FAILED"\n'
        argv = '[sys.executable, "-m", "pytest", *tests]'
        saved = f"cmd = {argv}\n"
        run = "subprocess.run(cmd).returncode"
        direct = f"subprocess.run({argv})"

        def suite(body, prefix=keys):
            return suite_entry.flat_suite({"tests/run.py": (prefix + body).encode(),
                                           "tests/fee_test.py": b"def test_fee(): assert 1\n"})

        self.assertEqual(suite(direct), suite_entry.PYTEST_DRIVER)
        self.assertEqual(suite(f"def main():\n    {saved}    return {run}"), suite_entry.PYTEST_DRIVER)
        for body in ("return " + direct, direct.replace("pytest", "other"), direct.replace("sys.", "other."),
                     direct.replace("subprocess.", "other."), "print(" + direct + ")", "if True:\n    " + run,
                     f"for cmd in commands:\n    {run}", f"results = [{run} for cmd in commands]",
                     f"f = lambda cmd: {run}", f"def main():\n    return {run}", "cmd.clear()\n" + run,
                     "alias = cmd\nalias[:] = other\n" + run, "pass\n" + run, "cmd = other\n" + run,
                     "subprocess.run(cmd, check=cmd.clear())", f"cmd = alias = {argv}\n{run}"):
            with self.subTest(body=body):
                self.assertIsNone(suite(saved + body))
        for key in ("AK_ONLY", "AK_RAN", "AK_FAILED"):
            self.assertIsNone(suite(direct, keys.replace(f'"{key}"', f'f"{key}{{suffix}}"')))

    def test_pytest_driver_requires_fresh_reports_and_keeps_failures(self):
        (self.repo / "tests").mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("AK_")}
        ran, failed = self.root / "ran", self.root / "failed"

        def run(body, **paths):
            (self.repo / "tests/run.py").write_text(
                'import os\nfrom pathlib import Path\nran = Path(os.environ["AK_RAN"])\n'
                'failed = Path(os.environ["AK_FAILED"])\n' + body)
            return subprocess.run(["bash", "-c", suite_entry.PYTEST_DRIVER], cwd=self.repo,
                                  env={**env, **paths}, capture_output=True).returncode

        report = 'ran.write_text("tests/test_fee.py")\n'
        self.assertEqual(run(report), 0)
        for body in ("", 'ran.write_text("  ")', 'ran.symlink_to("tests/run.py")',
                     report + 'failed.write_text("tests/test_fee.py")'):
            self.assertNotEqual(run(body), 0)
        self.assertEqual(run("raise SystemExit(7)"), 7)
        self.assertEqual(run("os.kill(os.getpid(), 9)"), 137)
        self.assertEqual(run(report, AK_RAN=ran, AK_FAILED=failed), 0)
        self.assertNotEqual(run('ran.write_text("old")', AK_RAN=ran), 0)
        self.assertEqual(ran.read_text(), "tests/test_fee.py")
        failed.symlink_to(ran)
        self.assertNotEqual(run(report + 'failed.write_text("")', AK_FAILED=failed), 0)
        self.assertEqual(ran.read_text(), "tests/test_fee.py")
        failed.unlink()
        self.assertNotEqual(run(report + 'failed.write_text("test_fee")', AK_FAILED=failed), 0)
        self.assertEqual(failed.read_text(), "test_fee")

    def test_pytest_conftest_fixture_needs_one_unconfigured_collection_on_the_pinned_tree(self):
        conftest = (
            "import pytest\n"
            "from pathlib import Path\n"
            "Path('loaded').touch()\n"
            "@pytest.fixture\n"
            "def amount(): return 100\n"
        )
        case = "from prices import price\ndef test_price(amount): assert price(amount) >= amount\n"
        files = {
            "prices.py": "def price(n): return 101\n",
            "tests/conftest.py": conftest,
            "tests/test_charge.py": case,
            "pyproject.toml": "[tool.ruff]\n",
            "app.js": "0\n",
            "docker/entry.sh": "# shell\n",
            "Dockerfile": "FROM python:3.11\n",
            "docker-compose.yml": "services: {}\n",
            ".env.example": "PORT=8000\n",
            "deploy/systemd/acme.env.example": "PORT=8000\n",
            "deploy/nginx/acme.conf": "server {}\n",
            "units/fee.service": "",
        }
        for path, body in files.items():
            file = self.repo / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(body)
        self.git("add", ".")
        self.git("commit", "-qm", "project")
        base = self.git("rev-parse", "HEAD")
        (self.repo / "tests/conftest.py").write_text("raise SystemExit(1)\n")

        def check(head, expected):
            self.assertEqual(gitcall.declared_suite(self.repo, ref=head), expected)
            subject = verification_history.subject(self.repo, head)
            self.assertEqual(subject and subject[2], expected)
            self.assertFalse((self.repo / "loaded").exists())

        # Pytest passes over what a load_tests hook adds, so unittest discovery has to run as well.
        both = f"{suite_entry.PYTEST} && {suite_entry.UNITTEST}"
        hook = case + ("import unittest\ndef bulk(): assert price(1) == 101\n"
                       "def load_tests(l, t, p): return unittest.TestSuite([unittest.FunctionTestCase(bulk)])\n")
        alias = hook.replace("def load_tests", "def collect") + "load_tests = collect\n"
        check(base, suite_entry.PYTEST)
        self.assertFalse(check_gate.names_shard(suite_entry.PYTEST))
        if not subprocess.run(["python3", "-B", "-E", "-P", "-c", "import pytest"], capture_output=True).returncode:
            self.git("checkout", "-q", "tests/conftest.py")
            (self.root / "pytest.ini").write_text("[pytest]\naddopts = -k ignore\n")
            env = {**os.environ, "HOME": str(self.root), "PYTHONPATH": "", "PYTEST_ADDOPTS": "-k other"}
            for value, ok in ((101, True), (99, False)):
                (self.repo / "prices.py").write_text(f"def price(n): return {value}\n")
                ended = subprocess.run(["bash", "-c", suite_entry.PYTEST], cwd=self.repo, capture_output=True, env=env)
                self.assertEqual(ended.returncode == 0, ok, ended.stdout + ended.stderr)
            hooked = self.repo / "tests/test_bulk.py"
            for package in (False, True):
                if package:
                    (self.repo / "tests/__init__.py").touch()
                for source, value, ok in ((hook, 101, True), (hook, 100, False), (alias, 100, False),
                                          (hook + "def test_red(): assert False\n", 101, False)):
                    hooked.write_text(source)
                    (self.repo / "prices.py").write_text(f"def price(n): return {value}\n")
                    ended = subprocess.run(["bash", "-c", both], cwd=self.repo, capture_output=True, env=env)
                    self.assertEqual(ended.returncode == 0, ok, ended.stdout + ended.stderr)
            hooked.unlink()
            (self.repo / "tests/__init__.py").unlink()
            (self.repo / "loaded").unlink(missing_ok=True)
            self.git("checkout", "-q", "prices.py")
            (self.repo / "tests/conftest.py").write_text("raise SystemExit(1)\n")
        with patch.object(verification_history, "RULE_BYTES", len(conftest) + len(case) - 1):
            check(base, None)
        self.git("rm", "--cached", "tests/test_charge.py")
        self.git("commit", "-qm", "no test modules")
        check(self.git("rev-parse", "HEAD"), None)
        for path, source, expected in (
                ("tests/charge_test.py", case, suite_entry.PYTEST),
                ("tests/__init__.py", "", suite_entry.PYTEST),
                ("tests/__init__.py", hook, both),
                ("tests/test_bulk.py", hook, both),
                ("tests/test_bulk.py", alias, both),
                ("tests/test_bulk.py", case + "from hooks import load_tests\n", both),
                ("tests/test_bulk.py", case + "def outer(): load_tests = 1\n", suite_entry.PYTEST),
                ("tests/bulk_test.py", hook, suite_entry.PYTEST),
                ("tests/test_bulk.py", hook + "return\n", None),
                ("AGENTS.md", "---\ntests: none\n---\n", None),
                ("AGENTS.md", "---\ntests: custom\n---\n", "custom"),
                ("AGENTS.md", "Run the tests before merging.\n", None),
                ("test.sh", "#!/bin/sh\npython3 verify.py\n", "sh test.sh"),
                ("test.sh", "#!/bin/sh\nexit 0\n", None),
                ("Makefile", "test:\n\tpytest\n", suite_entry.MAKE_TEST),
                ("Makefile", "ambiguous\n", None),
                ("pytest.ini", "[pytest]\n", suite_entry.CONFIGURED_PYTEST),
                ("package.json", '{"scripts":{"test":"node --test"}}', suite_entry.NODE_TEST),
                ("pyproject.toml", "[tool.pytest.ini_options]\n", suite_entry.CONFIGURED_PYTEST),
                ("pyproject.toml", '[tool.pytest]\nini_options = "bad"\n', None),
                ("setup.cfg", "[tool:pytest]\n[tool:pytest]\n", None),
                ("go.mod", "module example\n", None),
                ("Cargo.toml", "[package]\n", None),
                ("tox.ini", "[tox]\n", None),
                ("tox.toml", "", None),
                ("pytest.toml", "[pytest]\n", None),
                ("pixi.toml", "[tasks]\ntest = 'x'\n", None),
                ("hatch.toml", "[envs.default.scripts]\ntest = 'x'\n", None),
                ("mise.toml", "[tasks.test]\nrun = 'x'\n", None),
                ("Makefile.toml", "[tasks.test]\ncommand = 'cargo'\n", None),
                ("composer.json", '{"scripts":{"test":"phpunit"}}', None),
                ("jest.config.json", "{}", None),
                ("cypress.json", "{}", None),
                (".mocharc.json", "{}", None),
                ("karma.conf.js", "module.exports = () => {}\n", None),
                ("sub/pyproject.toml", "[tool.ruff]\n", None),
                ("web/package.json", "{}", None),
                ("fee.test.js", "throw Error()\n", None),
                ("web/tax.cy.js", "", None),
                ("jest.config.js", "", None),
                ("tests/app.js", "", None),
                ("tests/smoke.sh", "#!/bin/sh\nexit 1\n", None),
                ("tests/integration.sh", "#!/bin/sh\nexit 1\n", None),
                ("scripts/test", "exit 1\n", None),
                ("test_tax.py", case, None),
                ("conftest.py", conftest, None),
                ("tests/test_charge.py", "return\n", None),
                ("tests/conftest.py", None, None),
                ("tests/test_other.py", None, None),
                ("tests/run.py", None, None),
                ("tests/run.py", "def broken(:\n", None),
                ("tests/run.py", "print('custom')\n", None)):
            with self.subTest(path=path):
                self.git("read-tree", base)
                mode = "120000" if source is None else "100644"
                blob = self.root / "blob"
                blob.write_text("missing" if source is None else source)
                oid = self.git("hash-object", "-w", str(blob))
                self.git("update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}")
                self.git("commit", "-qm", "case")
                check(self.git("rev-parse", "HEAD"), expected)

        # Without conftest.py, non-pytest setup.cfg sections or bad tool.pytest still keep existing fallbacks.
        self.git("rm", "-rfq", ".")
        (self.repo / "tests").mkdir()
        (self.repo / "tests/test_charge.py").write_text(CASE)
        cfg = {"setup.cfg": "[metadata]\nname = acme\n\n[pytest-watch]\nnobeep = True\n"}
        bad_toml = {"pyproject.toml": '[tool.pytest]\nini_options = "bad"\n'}
        make = {"Makefile": "test:\n\tpython3 -m unittest discover -s tests\n"}
        node = {"package.json": '{"scripts":{"test":"node --test"}}'}
        for extra, expected in (
                ({**make, **cfg}, suite_entry.MAKE_TEST),
                ({**make, **bad_toml}, suite_entry.MAKE_TEST),
                (cfg, suite_entry.UNITTEST),
                ({**node, **cfg}, f"{suite_entry.NODE_TEST} && {suite_entry.UNITTEST}")):
            with self.subTest(preserved=tuple(sorted(extra))):
                self.git("rm", "-rfq", "--ignore-unmatch", "Makefile", "package.json", "pyproject.toml", "setup.cfg")
                for name, body in extra.items():
                    (self.repo / name).write_text(body)
                self.git("add", ".")
                self.git("commit", "-qm", "preserve")
                check(self.git("rev-parse", "HEAD"), expected)

    def test_pytest_conftest_requires_direct_import_and_top_level_sync_fixture(self):
        case = b"def test_price(amount): assert amount == 100\n"
        fixture = "@pytest.fixture\ndef amount(): return 100\n"

        def suite(body):
            return suite_entry.flat_suite({"tests/conftest.py": body.encode(), "tests/test_charge.py": case})

        for good in (
                "import pytest\n" + fixture,
                'import pytest\n@pytest.fixture(scope="session")\ndef amount(): yield 100\n',
                "import os, pytest\ndef helper(pytest): return pytest\n@pytest.fixture()\ndef amount(): return 100\n",
                "import pytest\nclass Box:\n    pytest = None\n" + fixture):
            self.assertEqual(suite(good), suite_entry.PYTEST, good)
        for bad in (
                "",
                "import pytest\n",
                "# import pytest\n# @pytest.fixture\n# def amount(): return 100\n",
                "note = " + repr("import pytest\n" + fixture) + "\n",
                "import other as pytest\n" + fixture,
                "import pytest\nimport other as pytest\n" + fixture,
                "import pytest\npytest = object()\n" + fixture,
                "import pytest\npytest.fixture = lambda f: f\n" + fixture,
                "import pytest\ndel pytest\n" + fixture,
                "import pytest\nfrom other import *\n" + fixture,
                "import pytest\nfrom other import pytest\n" + fixture,
                "from pytest import fixture\n@fixture\ndef amount(): return 100\n",
                fixture + "import pytest\n",
                "if True:\n    import pytest\n" + fixture,
                "import pytest\n@pytest.fixture\nasync def amount(): return 100\n",
                "import pytest\nif True:\n    @pytest.fixture\n    def amount(): return 100\n",
                "import pytest\ndef outer():\n    @pytest.fixture\n    def amount(): return 100\n",
                "import pytest\nclass C:\n    @pytest.fixture\n    def amount(self): return 100\n",
                "import pytest\n" + fixture + "#\0",
                "import pytest\n" + fixture + "return\n"):
            with self.subTest(bad=bad):
                self.assertIsNone(suite(bad))

    def test_plain_assertions_need_one_collection_on_the_pinned_tree(self):
        tests = self.repo / "tests"
        tests.mkdir()
        (self.repo / "fees.py").write_text("fee = 4\n")
        (tests / "test_fee.py").write_text("from fees import fee\ndef test_fee(): assert fee == 4\n")
        (tests / "__init__.py").write_text('"""Tests."""\n')
        other = tests / "test_tax.py"
        plain = "def test_tax(): assert 1 + 2 == 3\n"
        for source, line, expected in ((plain, "", suite_entry.PYTEST), (plain, "tests: none", None),
                                       (plain, "tests: custom", "custom"), (CASE, "", None), ("", "", None)):
            with self.subTest(source=source, line=line):
                other.write_text(source)
                self.git("add", ".")
                self.commit(f"---\nhealth: none\nusers: none\n{line}\n---\n")
                head = self.git("rev-parse", "HEAD")
                other.write_text("raise SystemExit(1)\n")
                self.assertEqual(gitcall.declared_suite(self.repo, ref=head), expected)
                subject = verification_history.subject(self.repo, head)
                self.assertEqual(subject and subject[2], expected)

    def test_plain_modules_in_either_filename_form_imply_pytest(self):
        plain = "def test_fee(): assert 1 + 2 == 3\n"
        self.commit("---\nhealth: none\nusers: none\n---\n")
        base = self.git("rev-parse", "HEAD")

        # Another workspace can select this repository. Its own line stands in only where there is no suite.
        work = self.root / "workspace"
        work.mkdir()
        (work / "AGENTS.md").write_text("---\ntests: true\n---\n")
        env = {"GIT_DIR": str(self.repo / ".git"), "GIT_WORK_TREE": str(work)}

        def found(files):
            self.git("reset", "-q", "--hard", base)
            for path, source in files.items():
                (self.repo / path).parent.mkdir(exist_ok=True)
                (self.repo / path).write_text(source)
            self.git("add", ".")
            self.git("commit", "-qm", "project")
            pinned = self.git("rev-parse", "HEAD")
            for path in files:
                (self.repo / path).write_text("raise SystemExit(1)\n")
            subject = verification_history.subject(self.repo, pinned)
            command = gitcall.declared_suite(self.repo, ref=pinned)
            self.assertEqual(subject and subject[2], command)
            self.assertEqual(gitcall.declared_at(self.repo, f"{pinned}^{{tree}}", "tests"), command)
            self.assertEqual(gitcall.declared_suite(work, ref=pinned, env=env), command or "true")
            return command

        both = f"{suite_entry.ROOT_UNITTEST} && {suite_entry.UNITTEST}"
        for path in ("test_fee.py", "fee_test.py", "tests/fee_test.py"):
            with self.subTest(path=path):
                for files in ({"tests/test_tax.py": plain}, {"prices/__init__.py": ""}, {"docs/usage.md": "Usage\n"}):
                    self.assertEqual(found({path: plain, **files}), suite_entry.PYTEST)
                self.assertEqual(found({path: CASE}), suite_entry.ROOT_UNITTEST if path == "test_fee.py" else None)
                self.assertEqual(found({path: CASE, "tests/test_tax.py": CASE}), both if path == "test_fee.py" else None)
                for files in ({path: "print('x')\n"}, {path: plain, "tests/test_tax.py": CASE},
                              {path: plain, "tests/conftest.py": ""},
                              # The background check reads neither of these, so launch must not either.
                              {path: plain + "#" * verification_history.RULE_BYTES},
                              {path: plain, "AGENTS.md": "Run the tests before merging.\n"}):
                    self.assertIsNone(found(files))
        for path in ("test-fee.py", "fee-test.py", "fee_test.pyi", "test.py", "_test.py", "test_.py",
                     "tests/Fee_Test.py", "billing/fee_test.py", "tests/unit/fee_test.py"):
            with self.subTest(path=path):
                self.assertIsNone(suite_entry.unittest_paths(["test_tax.py", path]))
        # Both import as test_fee unless tests/ is a package.
        same = {"test_fee.py": plain, "tests/test_fee.py": plain}
        self.assertIsNone(found(same))
        self.assertEqual(found({**same, "tests/__init__.py": ""}), suite_entry.PYTEST)

        # A test's own text can look like Git's reply for the empty __init__.py, and a trace is no failure.
        reply = f"{self.git('hash-object', '-t', 'blob', '/dev/null')} missing\n"
        sample = f'def test_reply():\n    reply = """\n{reply}"""\n    assert reply.split()[1] == "missing"\n'
        with patch.dict(os.environ, GIT_TRACE="1", GIT_TRACE2_EVENT="1", GIT_TRACE_SETUP="1"):
            self.assertEqual(found({"tests/fee_test.py": sample, "tests/__init__.py": ""}), suite_entry.PYTEST)

        # An object lost between two reads, or an object store Git only warns about, is no missing suite.
        self.assertEqual(found({"fee_test.py": plain}), suite_entry.PYTEST)
        blob = self.git("rev-parse", "HEAD:fee_test.py")
        stored = self.repo / ".git/objects" / blob[:2] / blob[2:]
        real = gitcall.tool_run

        def losing(cmd, *args, **kwargs):
            if "--batch" in cmd:
                stored.rename(self.root / "lost")
            return real(cmd, *args, **kwargs)

        with patch.object(gitcall, "tool_run", losing), self.assertRaises(config.Error):
            gitcall.declared_suite(work, ref="HEAD", env=env)
        (self.root / "lost").rename(stored)
        (self.repo / ".git/objects/info/alternates").write_text(f"{self.root}/gone\n")
        self.assertIsNone(verification_history.subject(self.repo, self.git("rev-parse", "HEAD")))
        with self.assertRaises(config.Error):
            gitcall.declared_suite(work, ref="HEAD", env=env)

    def test_production_folders_beside_ordinary_tests_are_checked_in_the_background(self):
        unit = ("import unittest\nfrom src.billing import price\nclass Charge(unittest.TestCase):\n"
                "    def test_floor(self): self.assertGreaterEqual(price(100), 100)\n")
        plain = "from src.billing import price\ndef test_floor(): assert price(100) >= 100\n"
        has_pytest = not subprocess.run(["python3", "-B", "-E", "-P", "-c", "import pytest"],
                                        capture_output=True).returncode
        module, package = self.repo / "tests/test_charge.py", self.repo / "src/billing/__init__.py"
        for path in (module, package, self.repo / "docs/guide/usage.md"):
            path.parent.mkdir(parents=True)
            path.write_text("Usage\n")

        def found(head):
            subject = verification_history.subject(self.repo, head)
            return gitcall.declared_suite(self.repo, ref=head), subject and subject[2]

        for source, command in ((plain, suite_entry.PYTEST), (unit, suite_entry.UNITTEST)):
            for price, outcome in ((100, "pass"), (99, "fail")):
                with self.subTest(command=command[:20], price=price):
                    module.write_text(source)
                    package.write_text(f"def price(n): return {price}\n")
                    self.git("add", ".")
                    self.git("commit", "-qm", "project")
                    head = self.git("rev-parse", "HEAD")
                    module.write_text("raise SystemExit(0)\n")
                    self.assertEqual(found(head), (command, command))
                    if command == suite_entry.UNITTEST or has_pytest:
                        answer = verification_worker.check(self.repo, head, "origin/main",
                                                           {**check_gate.suite_env(), "AK_HEAVY_TURN": "1"})
                        self.assertEqual((answer["outcome"], answer["command_sha256"]),
                                         (outcome, verification_service._digest(command)))
        self.git("reset", "-q", "--hard")

        blob = self.git("rev-parse", "HEAD:tests/test_charge.py")
        competing = ("src/billing/tests/test_tax.py", "src/billing/tax_test.py", "tests/unit/test_tax.py",
                     "src/billing/Makefile", "web/package.json")
        for mode, oid, path in (*(("100644", blob, path) for path in competing),
                                ("120000", blob, "src/link.py"), ("160000", head, "src/lib")):
            with self.subTest(path=path):
                self.git("update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}")
                self.git("commit", "-qm", "competing")
                self.assertEqual(found(self.git("rev-parse", "HEAD")), (None, None))
                self.git("reset", "-q", "--hard", head)
        # A competing file at the root spares a large project the reading of every folder.
        self.git("mv", "docs/guide/usage.md", "Dockerfile")
        self.git("commit", "-qm", "competing")
        with patch.object(verification_history, "_listing", wraps=verification_history._listing) as listing:
            self.assertIsNone(verification_history.subject(self.repo, self.git("rev-parse", "HEAD")))
        self.assertNotIn(self.git("rev-parse", "HEAD:src"), [call.args[1] for call in listing.call_args_list])
        self.git("reset", "-q", "--hard", head)

        # The folders beside tests/ share one tree's room, each path taking its length and an object ID's.
        room = sum(len(path) + 40 for path in ("src/billing", "src/billing/__init__.py", "docs/guide",
                                               "docs/guide/usage.md"))
        for limit, expected in ((room, suite_entry.UNITTEST), (room - 1, None)):
            with patch.object(verification_history, "TREE_BYTES", limit):
                self.assertEqual(found(head), (suite_entry.UNITTEST, expected))

        def mktree(**trees):
            listing = "".join(f"040000 tree {oid}\t{name}\n" for name, oid in trees.items())
            return subprocess.run(["git", "-C", str(self.repo), "mktree"], input=listing, check=True,
                                  capture_output=True, text=True).stdout.strip()

        # Each level holds the one below twice, so a few small trees spell 2**64 paths.
        deep = self.git("rev-parse", "HEAD:src")
        for _ in range(64):
            deep = mktree(a=deep, b=deep)
        root = mktree(src=deep, tests=self.git("rev-parse", "HEAD:tests"))
        self.assertIsNone(verification_history.subject(self.repo, self.git("commit-tree", "-m", "deep", root)))

        for path in ("src/billing/__init__.py", "src/billing"):
            oid = self.git("rev-parse", f"HEAD:{path}")
            stored = self.repo / ".git/objects" / oid[:2] / oid[2:]
            stored.rename(self.root / "lost")
            self.assertIsNone(verification_history.subject(self.repo, head))
            (self.root / "lost").rename(stored)
        self.assertEqual(found(head), (suite_entry.UNITTEST, suite_entry.UNITTEST))

    def test_root_unittest_modules_verify_without_a_tests_line(self):
        charge = ("import unittest\nfrom prices import price\nclass Charge(unittest.TestCase):\n"
                  "    def test_price(self): self.assertGreaterEqual(price(100), 100)\n")
        smoke = "from unittest import TestCase\nclass Smoke(TestCase):\n    def test_one(self): self.assertLess(1, 2)\n"
        (self.repo / "test_charge.py").write_text(charge)
        (self.repo / "test_smoke.py").write_text(smoke)
        (self.repo / "src/billing").mkdir(parents=True)
        (self.repo / "src/billing/__init__.py").write_text("")
        heads = []
        for amount in (100, 99):
            (self.repo / "prices.py").write_text(f"def price(n): return {amount}\n")
            self.git("add", ".")
            self.git("commit", "-qm", f"price {amount}")
            heads.append(self.git("rev-parse", "HEAD"))
        (self.repo / "untracked.py").write_text("raise Exception()\n")
        (self.repo / "test_charge.py").write_text("ignored")
        for head, outcome in zip(heads, ("pass", "fail")):
            subject = verification_history.subject(self.repo, head)
            self.assertEqual(gitcall.declared_suite(self.repo, ref=head), suite_entry.ROOT_UNITTEST)
            self.assertEqual(subject and subject[2], suite_entry.ROOT_UNITTEST)
            answer = verification_worker.check(self.repo, head, "origin/main",
                                               {**check_gate.suite_env(), "AK_HEAVY_TURN": "1"})
            self.assertEqual((answer["outcome"], answer["command_sha256"]),
                             (outcome, verification_service._digest(suite_entry.ROOT_UNITTEST)))
        self.assertEqual((self.repo / "test_charge.py").read_text(), "ignored")
        self.git("update-ref", "refs/remotes/origin/main", heads[0])
        self.git("update-ref", config.RULES_REF, heads[0])
        run.require_project_contract(self.repo)
        self.launch("root-unittest", ["true"])
        self.assertEqual(self.finals(), [["true"], [suite_entry.ROOT_UNITTEST]])

        # Abstain on mixed collections, *_test.py, or competing indicators; allow explicit overrides.
        plain = "def test_tax(): assert 1 + 1 == 2\n"
        both = f"{suite_entry.ROOT_UNITTEST} && {suite_entry.UNITTEST}"
        for extra, expected in (
                ({"charge_test.py": CASE}, None), ({"tests/test_tax.py": CASE}, both),
                ({"tests/test_tax.py": CASE, "tests/__init__.py": ""}, suite_entry.ROOT_TESTS_UNITTEST),
                ({"tests/test_charge.py": CASE}, None),
                ({"tests/test_charge.py": CASE, "tests/__init__.py": ""}, suite_entry.ROOT_TESTS_UNITTEST),
                ({"tests/test_tax.py": plain}, None), ({"tests/test_tax.py": plain, "tests/__init__.py": ""}, None),
                ({"test_tax.py": plain}, None), ({"tests/__init__.py": "load_tests = None\n"}, None),
                ({"tests/test_tax.py": CASE, "tests/__init__.py": "load_tests = None\n"}, None),
                ({"AGENTS.md": "---\ntests: none\n---\n"}, None),
                ({"AGENTS.md": "---\ntests: custom\n---\n"}, "custom"),
                ({"tests/test_tax.py": CASE, "AGENTS.md": "---\ntests: none\n---\n"}, None),
                ({"tests/test_tax.py": CASE, "AGENTS.md": "---\ntests: custom\n---\n"}, "custom"),
                ({"tests/test_tax.py": CASE, "tests/__init__.py": "", "AGENTS.md": "---\ntests: none\n---\n"}, None),
                ({"tests/test_tax.py": CASE, "tests/__init__.py": "", "AGENTS.md": "---\ntests: custom\n---\n"}, "custom")):
            self.git("reset", "-q", "--hard", heads[0])
            for name, body in extra.items():
                (self.repo / name).parent.mkdir(exist_ok=True)
                (self.repo / name).write_text(body)
            self.git("add", ".")
            self.git("commit", "-qm", "case")
            tip = self.git("rev-parse", "HEAD")
            self.assertEqual(gitcall.declared_suite(self.repo, ref=tip), expected, extra)
            self.assertEqual((verification_history.subject(self.repo, tip) or (None, None, None))[2], expected, extra)

        # Runtime guards: require a real passing call from a root test_*.py module and refuse links.
        self.git("reset", "-q", "--hard", heads[0])
        (self.repo / "test_smoke.py").unlink()
        (self.repo / "unittest.py").write_text("raise SystemExit(0)\n")
        (self.repo / "prices.py").write_text(CASE + "def ok(): pass\n")
        (self.repo / "sub").mkdir()
        (self.repo / "sub/__init__.py").write_text("")
        (self.repo / "sub/test_other.py").write_text(CASE)
        module = self.repo / "test_charge.py"

        def passes(source):
            module.write_text(source)
            return not subprocess.run(["bash", "-c", suite_entry.ROOT_UNITTEST], cwd=self.repo,
                                      capture_output=True).returncode

        skipped = CASE.replace("class", "@unittest.skip('later')\nclass")
        self.assertTrue(passes(CASE))
        self.assertFalse((self.repo / "__pycache__").exists())
        self.assertTrue(passes("import functools, unittest\nclass C(unittest.TestCase):\n"
                               "    def check(self, n): self.assertEqual(n, 4)\n"
                               "    test_fee = functools.partialmethod(check, 4)\n"))
        self.assertTrue(passes("from unittest.mock import patch\n"
                               f"with patch('os.getcwd', side_effect=FileNotFoundError): exec({CASE!r})\n"))
        for source in ASYNC:
            self.assertTrue(passes(source), source)
        (self.repo / "base64.py").write_text("def b64encode(data): return b'YQ'\n")
        self.assertFalse(passes("import unittest\nfrom base64 import b64encode\nclass C(unittest.TestCase):\n"
                                "    def test_pad(self): self.assertEqual(b64encode(b'a'), b'YQ==')\n"))
        (self.repo / "base64.py").unlink()
        for bad in ("", "x = 0\n", "def test_silent(): assert False\n", skipped,
                    "import sys\nsys.exit(0)\n",
                    "import sys, unittest\nclass C(unittest.TestCase):\n    def test_x(self): sys.exit(0)\n",
                    EARLY_EXIT,
                    "import atexit, os, unittest\natexit.register(os._exit, 0)\n"
                    "class C(unittest.TestCase):\n    def test_b(self): self.assertEqual(99, 100)\n",
                    INTERRUPTED, *UNRUN,
                    "from prices import Charge\n",
                    "import prices\nclass Sub(prices.Charge): pass\n",
                    "import functools, prices, unittest\nclass C(unittest.TestCase):\n"
                    "    test_fee = functools.partialmethod(prices.Charge.test_fee)\n",
                    "import prices, unittest\nclass C(unittest.TestCase):\n    test_fee = prices.Charge.test_fee\n",
                    "import prices, unittest\ndef load_tests(l, t, p):\n"
                    "    return unittest.TestSuite([unittest.FunctionTestCase(prices.ok)])\n"):
            with self.subTest(bad=bad):
                self.assertFalse(passes(bad))
        outside = self.root / "outside.py"
        outside.write_text("open('followed', 'w').close()\n" + CASE)
        module.unlink()
        module.symlink_to("prices.py")
        self.assertNotEqual(subprocess.run(["bash", "-c", suite_entry.ROOT_UNITTEST], cwd=self.repo,
                                           capture_output=True).returncode, 0)
        module.unlink()
        (self.repo / "zone").mkdir()
        cached = {"test_cached.py": "", "shared.py": "import shared\n"}
        for late, load in {"test_z.py": "", "zone/__init__.py": "", **cached}.items():
            if late in cached:
                shutil.copy2(outside, self.repo / late)
                subprocess.run(["python3", "-E", "-m", "compileall", "-q", late], cwd=self.repo, check=True)
            (self.repo / "test_z.py").write_text(load)
            (self.repo / "test_a.py").write_text(f"import os\nos.symlink({str(outside)!r}, 'link')\n"
                                                 f"os.replace('link', {late!r})\n")
            self.assertFalse(passes(CASE), late)
            self.assertTrue((self.repo / late).is_symlink())
            self.assertFalse((self.repo / "followed").exists())
            (self.repo / late).unlink()
            shutil.rmtree(self.repo / "__pycache__", ignore_errors=True)

    def test_root_and_tests_unittest_modules_both_verify_without_a_tests_line(self):
        charge = ("import unittest\nfrom prices import price\nclass Charge(unittest.TestCase):\n"
                  "    def test_price(self): self.assertGreaterEqual(price(100), 100)\n")
        smoke = "from unittest import TestCase\nclass Smoke(TestCase):\n    def test_one(self): self.assertLess(1, 2)\n"
        both = f"{suite_entry.ROOT_UNITTEST} && {suite_entry.UNITTEST}"
        (self.repo / "tests").mkdir()
        (self.repo / "test_smoke.py").write_text(smoke)
        (self.repo / "tests/test_charge.py").write_text(charge)
        heads = []
        for amount in (100, 99):
            (self.repo / "prices.py").write_text(f"def price(n): return {amount}\n")
            self.git("add", ".")
            self.git("commit", "-qm", f"price {amount}")
            heads.append(self.git("rev-parse", "HEAD"))
        (self.repo / "untracked.py").write_text("raise Exception()\n")
        (self.repo / "tests/test_charge.py").write_text("ignored")
        for head, outcome in zip(heads, ("pass", "fail")):
            subject = verification_history.subject(self.repo, head)
            self.assertEqual(gitcall.declared_suite(self.repo, ref=head), both)
            self.assertEqual(subject and subject[2], both)
            answer = verification_worker.check(self.repo, head, "origin/main",
                                               {**check_gate.suite_env(), "AK_HEAVY_TURN": "1"})
            self.assertEqual((answer["outcome"], answer["command_sha256"]),
                             (outcome, verification_service._digest(both)))
        self.assertEqual((self.repo / "tests/test_charge.py").read_text(), "ignored")
        self.git("update-ref", "refs/remotes/origin/main", heads[0])
        self.git("update-ref", config.RULES_REF, heads[0])
        run.require_project_contract(self.repo)
        self.launch("both-unittest", ["true"])
        self.assertEqual(self.finals(), [["true"], [both]])

        # The other order fails on the root file too, and neither group can pass without its own call.
        self.git("reset", "-q", "--hard", heads[1])
        self.git("rm", "-q", "test_smoke.py", "tests/test_charge.py")
        (self.repo / "tests").mkdir(exist_ok=True)
        (self.repo / "test_charge.py").write_text(charge)
        (self.repo / "tests/test_quick.py").write_text(smoke)
        self.git("add", ".")
        self.git("commit", "-qm", "root checks price")
        tip = self.git("rev-parse", "HEAD")
        self.assertEqual(gitcall.declared_suite(self.repo, ref=tip), both)
        self.assertEqual(verification_history.subject(self.repo, tip)[2], both)
        failed = subprocess.run(["bash", "-c", both], cwd=self.repo, capture_output=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(b"test_price", failed.stdout + failed.stderr)
        (self.repo / "prices.py").write_text("def price(n): return n\n")
        self.assertEqual(subprocess.run(["bash", "-c", both], cwd=self.repo, capture_output=True).returncode, 0)
        skipped = smoke.replace("class", "@unittest.skip('later')\nclass").replace(
            "from unittest import TestCase", "import unittest\nfrom unittest import TestCase")
        for path in ("test_charge.py", "tests/test_quick.py"):
            module = self.repo / path
            original = module.read_text()
            for bad in ("x = 1\n", EARLY_EXIT, skipped):
                with self.subTest(path=path, bad=bad.splitlines()[0]):
                    module.write_text(bad)
                    self.assertNotEqual(subprocess.run(["bash", "-c", both], cwd=self.repo,
                                                       capture_output=True).returncode, 0)
            module.write_text(original)
        self.assertEqual(subprocess.run(["bash", "-c", both], cwd=self.repo, capture_output=True).returncode, 0)

    def test_root_and_tests_package_unittest_verify_in_one_pass(self):
        charge = ("import unittest\nfrom prices import price\nclass Charge(unittest.TestCase):\n"
                  "    def test_price(self): self.assertGreaterEqual(price(100), 100)\n")
        smoke = "from unittest import TestCase\nclass Smoke(TestCase):\n    def test_one(self): self.assertLess(1, 2)\n"
        cmd = suite_entry.ROOT_TESTS_UNITTEST
        self.assertEqual(cmd.count("python3 -B -E -c"), 1)
        (self.repo / "tests").mkdir()
        (self.repo / "tests/__init__.py").write_text('"""package"""\npass\n')
        (self.repo / "test_smoke.py").write_text(smoke)
        (self.repo / "tests/test_charge.py").write_text(charge)
        heads = []
        for amount in (100, 99):
            (self.repo / "prices.py").write_text(f"def price(n): return {amount}\n")
            self.git("add", ".")
            self.git("commit", "-qm", f"price {amount}")
            heads.append(self.git("rev-parse", "HEAD"))
        (self.repo / "untracked.py").write_text("raise Exception()\n")
        (self.repo / "tests/test_charge.py").write_text("ignored")
        for head, outcome in zip(heads, ("pass", "fail")):
            subject = verification_history.subject(self.repo, head)
            self.assertEqual(gitcall.declared_suite(self.repo, ref=head), cmd)
            self.assertEqual(subject and subject[2], cmd)
            answer = verification_worker.check(self.repo, head, "origin/main",
                                               {**check_gate.suite_env(), "AK_HEAVY_TURN": "1"})
            self.assertEqual((answer["outcome"], answer["command_sha256"]),
                             (outcome, verification_service._digest(cmd)))
        self.assertEqual((self.repo / "tests/test_charge.py").read_text(), "ignored")
        self.git("update-ref", "refs/remotes/origin/main", heads[0])
        self.git("update-ref", config.RULES_REF, heads[0])
        run.require_project_contract(self.repo)
        self.launch("root-tests-package", ["true"])
        self.assertEqual(self.finals(), [["true"], [cmd]])

        # Both directions and matching basenames run each test once and require a pass from each directory.
        skipped = smoke.replace("class", "@unittest.skip('later')\nclass").replace(
            "from unittest import TestCase", "import unittest\nfrom unittest import TestCase")
        for files in ({"test_charge.py": charge, "tests/test_quick.py": smoke},
                      {"test_charge.py": charge, "tests/test_charge.py": smoke},
                      {"test_charge.py": smoke, "tests/test_charge.py": charge}):
            self.git("reset", "-q", "--hard", heads[1])
            self.git("rm", "-q", "test_smoke.py", "tests/test_charge.py")
            (self.repo / "tests").mkdir(exist_ok=True)
            for name, body in files.items():
                (self.repo / name).write_text(body)
            self.git("add", ".")
            self.git("commit", "-qm", "layout")
            tip = self.git("rev-parse", "HEAD")
            self.assertEqual(gitcall.declared_suite(self.repo, ref=tip), cmd)
            self.assertEqual(verification_history.subject(self.repo, tip)[2], cmd)
            failed = subprocess.run(["bash", "-c", cmd], cwd=self.repo, capture_output=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn(b"test_price", failed.stdout + failed.stderr)
            (self.repo / "prices.py").write_text("def price(n): return n\n")
            passed = subprocess.run(["bash", "-c", cmd], cwd=self.repo, capture_output=True)
            self.assertEqual(passed.returncode, 0, passed.stderr)
            self.assertEqual((passed.stdout + passed.stderr).count(b" ... ok"), 2)
            self.assertFalse((self.repo / "__pycache__").exists())
            self.assertFalse((self.repo / "tests/__pycache__").exists())
        (self.repo / "tests/helper.py").write_text(CASE)
        for path, extra_bad in (
                ("test_charge.py", ("from tests.test_charge import Charge\n",)),
                ("tests/test_charge.py", ("from test_charge import Smoke\n", "from .helper import Charge\n"))):
            module = self.repo / path
            original = module.read_text()
            for bad in ("x = 1\n", EARLY_EXIT, INTERRUPTED, skipped, *extra_bad):
                with self.subTest(path=path, bad=bad.splitlines()[0]):
                    module.write_text(bad)
                    self.assertNotEqual(subprocess.run(["bash", "-c", cmd], cwd=self.repo,
                                                       capture_output=True).returncode, 0)
            module.write_text(original)
        init = self.repo / "tests/__init__.py"
        init.write_text(CASE)
        (self.repo / "tests/test_charge.py").write_text("x = 1\n")
        self.assertNotEqual(subprocess.run(["bash", "-c", cmd], cwd=self.repo, capture_output=True).returncode, 0)
        init.unlink()
        (self.repo / "tests/test_charge.py").write_text(charge)
        self.assertNotEqual(subprocess.run(["bash", "-c", cmd], cwd=self.repo, capture_output=True).returncode, 0)
        init.symlink_to("../prices.py")
        self.git("add", "tests/__init__.py")
        self.git("commit", "-qm", "linked init")
        linked = self.git("rev-parse", "HEAD")
        self.assertIsNone(gitcall.declared_suite(self.repo, ref=linked))
        self.assertIsNone(verification_history.subject(self.repo, linked))
        self.assertNotEqual(subprocess.run(["bash", "-c", cmd], cwd=self.repo, capture_output=True).returncode, 0)

    def test_only_plain_asserting_functions_imply_pytest(self):
        plain = b"def test_fee() -> None:\n    fee = 4\n    assert fee > 0\n"

        def suite(source, init=b""):
            return suite_entry.flat_suite({"tests/test_fee.py": source, "tests/__init__.py": init})

        self.assertEqual(suite(b"import math\n" + plain + b"def test_tax(): assert math.ceil(1.5) == 2\n"),
                         suite_entry.PYTEST)
        self.assertIsNone(suite(plain, b"import fees"))
        for extra in ("def test_fee(): assert fee > 0", "test_fee = None", "def helper(): assert fee > 0",
                      "def test_tax(): assert True", "def test_tax(): assert 1", "def test_tax(): assert 'todo'",
                      "def test_tax(): assert (fee == 4, 'wrong fee')",
                      "def test_tax(): pass", "def test_tax(): 'assert tax'", "def test_tax(): return; assert fee > 0",
                      "def test_tax():\n    def inner(): assert fee > 0", "def test_tax(): yield 1; assert fee > 0",
                      "def test_tax(): yield from (); assert fee > 0", "async def test_tax(): assert fee > 0",
                      "@skip\ndef test_tax(): assert fee > 0", "def test_tax(fee): assert fee", "def test_bad(:",
                      "def test_tax() -> (test_fee := None): assert fee > 0",
                      "from fees import *", "from fees import test_tax as tax", "from fees import fee as test_fee",
                      "from fees import TestTax", "from fees import flag as __test__", "__test__ = False",
                      "pytestmark = skip", "from fees import pytestmark", "from fees import pytest_plugins", CASE):
            with self.subTest(extra=extra):
                self.assertIsNone(suite(plain + extra.encode()))

    def test_inferred_suite_stops_a_broken_change(self):
        rules = "---\nusers: none\nhealth: none\n---\nSuite-Passed-Tree\n"
        (self.repo / "test.sh").write_text("#!/bin/sh\ntest ! -f broken.txt\n")
        self.git("add", "test.sh")
        self.commit(rules)
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        (self.repo / "broken.txt").touch()
        self.git("add", "broken.txt")
        self.commit(rules)
        with (patch.object(roundloop, "CONFLICT_ROUNDS", 0),
              patch.object(handback, "start_followups", return_value=None)):
            state = self.launch("broken", ["true"], from_branch="main", expected="waiting")
        self.assertEqual(self.finals(), [["true"], ["sh test.sh"]])
        self.assertEqual(state["final_check"]["outcome"], "failed")

    def test_plain_node_test_and_configured_pytest_share_one_landing_command(self):
        files = {"package.json": b'{"scripts":{"test":"node --test"}}', "pytest.ini": b"[pytest]\n"}
        for path, raw in files.items():
            (self.repo / path).write_bytes(raw)
        self.git("add", *files)
        self.commit("---\nusers: none\nhealth: none\n---\n")
        head = self.git("rev-parse", "HEAD")
        (self.repo / "pytest.ini").unlink()
        command = f"{suite_entry.NODE_TEST} && {suite_entry.CONFIGURED_PYTEST}"
        self.assertEqual(gitcall.declared_suite(self.repo, ref=head), command)
        self.assertEqual(verification_history.subject(self.repo, head)[2], command)

        files["pytest.ini"] = b"[tool:pytest]\n"
        self.assertEqual(suite_entry.discover(lambda *p: files), suite_entry.NODE_TEST)
        files["pyproject.toml"] = b"[tool.pytest.ini_options]\n"
        self.assertEqual(suite_entry.discover(lambda *p: files), command)
        files["test.sh"] = b"#!/bin/sh\nsh t/main.sh\n"
        self.assertIsNone(suite_entry.discover(lambda *p: files))

    def test_native_node_and_a_plain_python_suite_are_both_verified(self):
        node, unit = suite_entry.NODE_TEST, suite_entry.UNITTEST
        plain = "def test_fee(): assert 1 + 2 == 3\n"
        package = '{"scripts":{"test":"node --test"}}'
        base = {"AGENTS.md": "---\nusers: none\nhealth: none\n---\n", "package.json": package,
                "package-lock.json": "{}", "src/web/price.js": "exports.price = 1;\n",
                "tests/fee.test.cjs": "require('node:test')('fee', () => {});\n"}

        def found(files):
            self.git("rm", "-rfq", "--ignore-unmatch", ".")
            for path, source in {**base, **files}.items():
                (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
                if isinstance(source, Path):
                    (self.repo / path).symlink_to(source)
                else:
                    (self.repo / path).write_text(source)
            self.git("add", ".")
            self.git("commit", "-qm", "project")
            head = self.git("rev-parse", "HEAD")
            (self.repo / "package.json").write_text("{}")
            command = gitcall.declared_suite(self.repo, ref=head)
            subject = verification_history.subject(self.repo, head)
            self.assertEqual(subject and subject[2], command)
            return command

        case = {"tests/test_fee.py": CASE}
        go = {"go.mod": "module acme.test/demo\n", "fee_test.go": "package fee\nfunc TestFee(t *testing.T) {}\n"}
        for files, expected in (
                (case, f"{node} && {unit}"),
                ({"test_fee.py": CASE}, f"{node} && {suite_entry.ROOT_UNITTEST}"),
                ({"test_fee.py": CASE, "tests/test_tax.py": CASE}, f"{node} && {suite_entry.ROOT_UNITTEST} && {unit}"),
                ({"tests/test_fee.py": plain, "fees/__init__.py": ""}, f"{node} && {suite_entry.PYTEST}"),
                ({**case, "pytest.ini": "[pytest]\n"}, f"{node} && {suite_entry.CONFIGURED_PYTEST}"),
                # Without one clear Python suite, the npm script alone still decides.
                ({}, node), ({"fees.py": "fee = 4\n"}, node), ({"tests/test_fee.py": "def test_fee(:\n"}, node),
                ({**case, "tests/test_tax.py": "def test_tax(:\n"}, node),
                ({"tests/test_fee.py": "def test_fee(): assert await fee() == 4\n"}, node),
                ({"tests/test_fee.py": CASE.replace("(self)", "(self, self)")}, node),
                ({**case, "tests/test_tax.py": plain}, node), ({**case, "tests/conftest.py": ""}, node),
                ({**case, "pyproject.toml": "[tool.tox]\n"}, node), ({**case, "pyproject.toml": "["}, node),
                ({**case, "web/package.json": package}, node), ({**case, "fees.py": Path("prices.py")}, node),
                ({**go, "test_fee.py/index.js": ""}, node),
                ({**case, "package.json": '{"scripts":{"test":"node t.js"}}'}, "npm test"),
                ({**case, ".npmrc": ""}, "npm test"), ({**case, "test.sh": "#!/bin/sh\nsh t/main.sh\n"}, None),
                ({**case, "AGENTS.md": "---\ntests: none\n---\n"}, None),
                ({**case, "AGENTS.md": "---\ntests: sh check.sh\n---\n"}, "sh check.sh")):
            with self.subTest(files=files):
                self.assertEqual(found(files), expected)

        # Folders beside tests/ are not walked where no plain Python suite can be found.
        for files in ({}, {**case, **go}):
            with patch.object(verification_history, "_listing", wraps=verification_history._listing) as listing:
                self.assertEqual(found(files), node)
            self.assertNotIn(self.git("rev-parse", "HEAD:src"), [call.args[1] for call in listing.call_args_list])

        # Notes that may declare tests stop Python discovery in both readers.
        self.git("rm", "-rfq", ".")
        for path, source in {**base, "fee_test.py": plain, "AGENTS.md": "Run the tests before merging.\n"}.items():
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text(source)
        self.git("add", ".")
        self.git("commit", "-qm", "notes")
        head = self.git("rev-parse", "HEAD")
        self.assertEqual(gitcall.declared_suite(self.repo, ref=head), node)
        self.assertIsNone(verification_history.subject(self.repo, head))

        # A Python half that cannot be read is not a missing one.
        found(case)
        head = self.git("rev-parse", "HEAD")
        for path in ("tests", "tests/test_fee.py"):
            oid = self.git("rev-parse", f"{head}:{path}")
            stored = self.repo / ".git/objects" / oid[:2] / oid[2:]
            stored.rename(self.root / "lost")
            with self.subTest(path=path), self.assertRaises(config.Error):
                gitcall.declared_suite(self.repo, ref=head)
            self.assertIsNone(verification_history.subject(self.repo, head))
            (self.root / "lost").rename(stored)

    def test_a_small_makefile_is_the_last_fallback_on_the_pinned_tree(self):
        makefile = self.repo / "Makefile"
        makefile.write_text("test:\n\t@echo tested >proof\n\t@test ! -e broken\n")
        (self.repo / "test").mkdir()
        (self.repo / "test/example").touch()
        self.git("add", ".")
        for line, expected in (("", suite_entry.MAKE_TEST), ("tests: none\n", None), ("tests: custom\n", "custom")):
            self.commit(f"---\nusers: none\nhealth: none\n{line}---\n")
            head = self.git("rev-parse", "HEAD")
            makefile.write_text("nothing:\n\tfalse\n")
            self.assertEqual(gitcall.declared_suite(self.repo, ref=head), expected)
            subject = verification_history.subject(self.repo, head)
            self.assertEqual(subject and subject[2], expected)
            self.git("checkout", "-q", "Makefile")
        self.assertFalse((self.repo / "proof").exists())
        (self.repo / "GNUmakefile").write_text("test:\n\ttrue\n")
        flags = {"MAKEFLAGS": "-ni", "GNUMAKEFLAGS": "-n", "MAKEFILES": "GNUmakefile"}
        for broken in (False, True):
            if broken:
                (self.repo / "broken").touch()
            ended = subprocess.run(["bash", "-c", suite_entry.MAKE_TEST], cwd=self.repo, capture_output=True,
                                   env={**os.environ, **flags})
            self.assertEqual(ended.returncode != 0, broken, ended.stderr)
            (self.repo / "proof").unlink()

        def discover(text, **other):
            files = {"Makefile": text.encode(), **{name.replace("_", "."): raw for name, raw in other.items()}}
            return suite_entry.discover(lambda *paths: {path: files[path] for path in paths if path in files})

        plain = "test:\n\tpytest\n"
        for other, expected in (({"pytest_ini": b"[pytest]\n"}, suite_entry.CONFIGURED_PYTEST),
                                ({"test_sh": b"#!/bin/sh\nfalse\n"}, "sh test.sh"),
                                ({"test_sh": b"#!/bin/sh\nfalse\n", "package_json": b'{"scripts":{"test":"node t"}}'},
                                 None),
                                ({"pyproject_toml": b"[tool.poe.tasks]\ntest = 'x'\n"}, None),
                                ({"pyproject_toml": b"[project.scripts]\nmagefile-format = 'acme:main'\n"},
                                 suite_entry.MAKE_TEST),
                                ({"GNUmakefile": b""}, None), ({"tox_ini": b"[testenv]\n"}, None)):
            self.assertEqual(discover(plain, **other), expected, other)
        self.assertEqual(discover("test:\n\tsh test.sh\n", test_sh=b"#!/bin/sh\ntest -f AGENTS.md\n"), "sh test.sh")
        for recipe in ("python3 -B -m unittest discover -s tests", "python -m pytest", "go test ./...", "@pytest -q",
                       "test ! -e broken", "echo start\n\tcargo test\n\t@echo done"):
            text = f"# It's $(fine)\n\n.PHONY: test\ntest:\n\t{recipe}"
            self.assertEqual(discover(text), suite_entry.MAKE_TEST, recipe)
        for recipe in ("echo tested", "echo pytest >proof", "true", "# pytest", "-pytest", "@-pytest", "pytest || true",
                       "pytest; true", "pytest &", "pytest $(ARGS)", "pytest 'tests'", "pytest tests\\", "A=1 pytest",
                       "pytest --help", "pytest --collect-only", "pytest --version", "go test -c", "go test -list .",
                       "sh check.sh", "bash tests/run.sh", "./run-tests", "sh -n check.sh", "./build", "test word",
                       "pip install acme\n\tpytest", "if true\n\tpytest", "pytest `x`", "pytest | cat", "pytest\r",
                       "pytest" + " -s a" * 99 + " $"):  # An ambiguous grammar backtracks forever here.
            self.assertIsNone(discover(f"test:\n\t{recipe}\n"), recipe)
        for text in ("# note \\\n" + plain, "A = 1\n" + plain, "include x\n" + plain, ".IGNORE:\n" + plain,
                     plain + "other:\n\ttrue\n", plain + plain, "test: build\n\tpytest\n", "test: ; pytest\n",
                     "test:\n    pytest\n", "test:\n", "ifeq (a,b)\n" + plain + "endif\n",
                     "define x\n" + plain + "endef\n", "x:\n\t" + plain, "test::\n\tpytest\n"):
            self.assertIsNone(discover(text), text)

    def test_a_flat_go_module_runs_every_package_on_the_pinned_tree(self):
        test = "package calc\nfunc TestPrice(t *testing.T) {}\n"
        module = {"go.mod": "module acme.test/prices\n", "go.sum": "", "main.go": "package main\n", "LICENSE": "",
                  "calc/price.go": "package calc\n", "calc/price_test.go": test, "docs/use.md": "", "tax/.keep": "",
                  ".gitignore": ""}

        def write(files):
            for path, text in files.items():
                (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
                (self.repo / path).write_text(text)
            self.git("add", ".")

        def found(line=""):
            self.commit(f"---\nusers: none\nhealth: none\n{line}---\n")
            head = self.git("rev-parse", "HEAD")
            (self.repo / "go.mod").write_text("stale")
            suite = gitcall.declared_suite(self.repo, ref=head)
            subject = verification_history.subject(self.repo, head)
            self.assertEqual(subject and subject[2], suite)
            self.git("checkout", "-q", "go.mod")
            return suite

        write(module)
        for line, expected in (("tests: none\n", None), ("tests: custom\n", "custom"), ("", suite_entry.GO_TEST)):
            self.assertEqual(found(line), expected)
        head = self.git("rev-parse", "HEAD")
        size = sum(len(text) for path, text in module.items() if path.endswith((".go", ".mod")))
        with patch.object(verification_history, "RULE_BYTES", size - 1):
            self.assertIsNone(verification_history.subject(self.repo, head))
        # Each of a module's folders keeps a whole tree's room of its own.
        write({f"docs/{page}.md": "" for page in range(8)})
        self.git("commit", "-qm", "pages")
        head = self.git("rev-parse", "HEAD")
        with patch.object(verification_history, "TREE_BYTES", int(self.git("cat-file", "-s", "HEAD^{tree}"))):
            self.assertEqual(verification_history.subject(self.repo, head)[2], suite_entry.GO_TEST)
        for path, text, expected in (
                ("test.sh", "#!/bin/sh\ngo test ./...\n", "sh test.sh"),
                ("pytest.ini", "[pytest]\n", suite_entry.CONFIGURED_PYTEST),
                ("Makefile", "test:\n\tgo test ./...\n", suite_entry.MAKE_TEST), ("Makefile", "all:\n", None),
                ("go.work", "", None), ("web/go.mod", "", None), ("cmd/inner/main.go", "", None),
                ("calc/windows_test.go", test, suite_entry.GO_TEST),
                ("calc/price_windows.v2_test.go", test, None),
                ("calc/slow_test.go", "//go:build slow\n\n" + test, None),
                ("calc/slow_test.go", "\t// +build slow\n\n" + test, None),
                ("calc/slow_test.go", "\ufeff//go:build slow\n\n" + test, None),
                ("calc/slow.go", "  //go:build slow\n\npackage calc\n", None),
                ("ci.go", "//go:build ignore\n\npackage main\n", None),
                ("go.mod", module["go.mod"] + "  ignore ./calc\n", None),
                ("calc/price_test.go", "package calc\nfunc TestMain(m *testing.M) {}\n", None)):
            with self.subTest(path=path, text=text):
                write({path: text})
                self.assertEqual(found(), expected)
                self.git("rm", "-qf", path)
                write(module)
        (self.repo / "calc/link.go").symlink_to("price.go")
        self.git("add", ".")
        self.assertIsNone(found())
        self.git("rm", "-qf", "calc/link.go")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{self.git('rev-parse', 'HEAD')},lib")
        self.assertIsNone(found())
        self.assertIsNone(suite_entry.flat_suite({"go.mod": b"", "price.go": test.encode(), "price_test.go": b""}))
        for path in ("testdata/fee_test.go", "vendor/fee_test.go", "_old/fee_test.go", "calc/.fee_test.go",
                     "fee_js_test.go", "fee_windows.go", "calc/fee_windows_amd64_test.go", "calc/fee_s390x_test.go",
                     "tests/test_fee.py", "Cargo.toml", "package.json", "magefile.go", "e2e/main.go", "calc/fee.c"):
            with self.subTest(path=path):
                self.assertIsNone(suite_entry.unittest_paths([*module, path]))

    def test_go_needs_complete_events_and_a_passing_leaf_test(self):
        go = self.root / "bin/go"
        go.parent.mkdir()
        go.write_text('#!/bin/sh\n[ "$*,$GOWORK,$GOENV" = "test -count=1 -json ./...,off,off" ] || exit 9\n'
                      'printf %s "$EVENTS"\nexit "$STATUS"\n')
        go.chmod(0o755)

        def suite(events, status=0, flags=""):
            rows = []
            for word in events.split():
                action, _, test = word.partition("@")[0].partition(":")
                key = "ImportPath" if action.startswith("build-") else "Package"
                row = {"Action": action, key: word.partition("@")[2] or "calc", "Output": f"<{word}>"}
                row.update({"Test": test} if test else {})
                rows.append(word if word.startswith("{") else json.dumps(row))
            return subprocess.run(["bash", "-c", suite_entry.GO_TEST], cwd=self.repo, capture_output=True, text=True,
                                  env={**os.environ, "PATH": f"{go.parent}:{os.environ['PATH']}", "GOFLAGS": flags,
                                       "EVENTS": "\n".join(rows), "STATUS": str(status), "GOWORK": "", "GOENV": ""})

        good = "start run:TestFee pass:TestFee pass"
        # calc and calc_test can both hold a parallel A.
        for events in (good, f"start@web {good} skip@web", "start run:A pause:A run:A pause:A pass:A pass:A pass",
                       f"build-output@dep {good}",
                       "start run:A run:A/b/c skip:A/b/c run:A/b pass:A/b pass:A pass",
                       "start run:A run:A/b skip:A/b pass:A run:A pass:A pass",
                       "start output run:A output:A pause:A cont:A pass:A pass",
                       "start run:A attr:A run:A/b run:A/c skip:A/b pass:A/c pass:A pass"):
            with self.subTest(events=events):
                ended = suite(events)
                self.assertEqual(ended.returncode, 0, ended.stderr)
                self.assertEqual(ended.stdout, "".join(f"<{word}>" for word in events.split()))
                self.assertEqual(suite(events, 2).returncode, 2)
        for events in ("", "start pass", "start skip", "start run:A skip:A pass", "start run:A fail:A pass",
                       "start run:A run:A/b/c skip:A/b/c pass:A pass", f"{good} build-fail", "start run:A pass:A",
                       "start run:A run:B pass:A pass", "start run:A pass pass:A", "start pass:A pass",
                       "start start:A pass:A pass", "start run:A/b pass:A/b pass", "start run:A pass:A skip",
                       "start run:A run:A pass:A pass", "start run:A pass:A pause pass",
                       "start run:A pass:A pause:B pass", "start run:A pass:A output:A pass",
                       f"{good} output@web", f"{good} unknown", f"{good} output:A@web",
                       "build-output", f'{good} {{"Action":"build-output","Output":"warning"}}',
                       "start run:\0 pass:\0 pass", "start@\0 run:A@\0 pass:A@\0 pass@\0",
                       'start run:A pass:A {"Action":"output","Package":"calc"} pass',
                       "run:A pass:A", f"start@web {good}", f"{good} {good}", f"{good} run:B pass:B",
                       f"{good} {{}}", f"{{}}broken {good}"):
            with self.subTest(events=events):
                ended = suite(events)
                self.assertEqual(ended.returncode, 1, ended.stdout)
                self.assertIn("no complete passing result", ended.stderr)
        self.assertIn("{}broken", ended.stdout)
        for flags, passes in (("-p=2", True), ("-run=TestSmoke", False), ("-p=2 -short", False)):
            self.assertEqual(suite(good, flags=flags).returncode == 0, passes, flags)

    def test_a_makefiles_root_unittest_discovery_also_needs_the_tests_directory_it_skips(self):
        def owed(recipe, pytest=None, **modes):
            """The Pythons that run tests/ after make."""
            modes = {"tests": "040000", "tests/__init__.py": modes.pop("init", ""), **modes}
            command = suite_entry.discover(lambda *paths: {"Makefile": f"test:\n\t{recipe}\n".encode()}
                                           if "Makefile" in paths else {}, mode=lambda path: modes.get(path, ""))
            self.assertTrue(command.startswith(suite_entry.MAKE_TEST))
            runs = command.removeprefix(suite_entry.MAKE_TEST).split(" && ")[1:]
            check = suite_entry._unittest("tests", [pytest.split()]) if pytest else suite_entry.UNITTEST
            for run in runs:
                self.assertEqual(run.partition(" ")[2], check.partition(" ")[2] + " no-package")
            return [run.partition(" ")[0] for run in runs]

        for args in ("", " -v", " discover", " DISCOVER -vs tests/..", " discover -s tests -s .", " discover -s tests .",
                     " discover ./ -t ."):
            self.assertEqual(owed(f"python3.9 -B -m unittest{args}"), ["python3.9"], args)
        for args in ("discover tests", "discover . -s ./tests/", "discover -s checks", "test_smoke",
                     "discover -p test_smoke.py", "discover -s"):
            self.assertEqual(owed(f"python3 -m unittest {args}"), [], args)
        root, explicit = "python3 -m unittest", "python3 -m unittest discover -s tests"
        for recipe, expected in ((f"{root}\n\t{explicit}", []), (f"{explicit}\n\t{root}", []),
                                 (f"{explicit} -p test_fee.py\n\t{root}", ["python3"]),
                                 (f"{root}\n\t{explicit.replace('3', '3.11')}", ["python3"]),
                                 (f"{root}\n\t@python -m unittest -q\n\t{root} -f", ["python3", "python"]),
                                 (f"{root}\n\tpytest\n\t{explicit}", []),
                                 (f"{root}\n\tgo test ./...\n\techo pytest", ["python3"])):
            self.assertEqual(owed(recipe), expected, recipe)
        for modes, expected in (({"tests": ""}, []), ({"tests": "100644"}, []), ({"init": "100755"}, []),
                                ({"tests": "120000"}, ["python3"]), ({"init": "120000"}, ["python3"])):
            self.assertEqual(owed(root, **modes), expected, modes)

        self.assertEqual(owed(f"{root}\n\tpytest", "pytest"), ["python3"])
        self.assertEqual(owed(f"python3 -m pytest\n\t{root}", "python3 -m pytest"), ["python3"])
        smoke = "@pytest -qx test_smoke.py ./other.py -s"
        pytests = f"{smoke}\n\tpython3.11 -B -m pytest ./test_smoke.py::Charge::test_fee -vv"
        self.assertEqual(owed(pytests), [])
        self.assertEqual(owed(f"{pytests}\n\t{root}"), ["python3"])
        self.assertEqual(owed(f"{root}\n\t{pytests}\n\t{explicit}"), [])
        for args in ("-q", ".", "tests/", "test_smoke.py ./tests/test_price.py", "-p plugin.py", "-qt smoke.py"):
            self.assertEqual(owed(f"{root}\n\t{smoke}\n\tpytest {args}", f"pytest {args}"), ["python3"], args)

        tests, init = self.repo / "tests", self.repo / "tests/__init__.py"

        def pinned():
            self.git("add", "-A")
            self.commit("---\nusers: none\nhealth: none\n---\n")
            head = self.git("rev-parse", "HEAD")
            command = gitcall.declared_suite(self.repo, ref=head)
            self.assertEqual(verification_history.subject(self.repo, head)[2], command)
            return command

        large = "#" * (verification_history.RULE_BYTES + 1)     # History refuses to read this much.
        (self.repo / "Makefile").write_text("test:\n\t@test ! -e broken\n\tpython3 -m unittest discover\n")
        (self.repo / "test_smoke.py").write_text(CASE)
        tests.write_text(large)
        self.assertEqual(pinned(), suite_entry.MAKE_TEST)
        tests.unlink()
        tests.mkdir()
        module = tests / "test_bulk.py"
        module.write_text("open('ran', 'w').close()\n")
        init.write_text(large)
        self.assertEqual(pinned(), suite_entry.MAKE_TEST)
        init.unlink()
        command = pinned()
        self.assertNotEqual(command, suite_entry.MAKE_TEST)
        self.assertFalse((self.repo / "ran").exists())

        def passes(source):
            module.write_text(source)
            return not subprocess.run(["bash", "-c", command], cwd=self.repo, capture_output=True).returncode

        skipped = CASE.replace("class", "@unittest.skip('later')\nclass")
        failing = CASE.replace("4, 4", "4, 5")
        self.assertTrue(passes("import sys\nassert not sys.argv[1:]\nsys.argv[:] = ['x']\n" + CASE))
        self.assertTrue(passes("import unittest\ndef check(): assert 4 == 4\ndef load_tests(loader, tests, pattern):\n"
                               "    return unittest.TestSuite([unittest.FunctionTestCase(check)])\n"))
        partial = "import functools, test_smoke, unittest\nclass Bulk(unittest.TestCase):\n" \
                  "    def check(self, n): self.assertEqual(n, 4)\n    test_fee = functools.partialmethod(%s)\n"
        self.assertTrue(passes(partial % "check, 4"))
        self.assertTrue(passes(CASE.replace("    def", "    @patch('os.sep', '/')\n    def")
                               .replace("class", "from unittest.mock import patch\nclass")))
        self.assertTrue(passes("from unittest.mock import patch\n"
                               f"with patch('os.getcwd', side_effect=FileNotFoundError): exec({CASE!r})\n"))
        self.assertTrue(passes("import os, sys\nsys.path.insert(0, os.path.dirname(__file__) + '/..')\n"
                               "import test_smoke\n" + CASE))
        for source in ("", skipped, failing, EARLY_EXIT, INTERRUPTED, partial % "check, 5",
                       partial % "test_smoke.Charge.test_fee",
                       "import sys\nsys.argv[:] = ['x', '--help']\n" + failing,
                       "from test_smoke import Charge as Smoke\n" + skipped,
                       "import test_smoke, unittest\nclass Bulk(test_smoke.Charge):\n"
                       "    @unittest.skip('later')\n    def test_bulk(self): self.fail()\n",
                       "import test_smoke, unittest\nclass Bulk(unittest.TestCase):\n"
                       "    test_fee = test_smoke.Charge.test_fee\n"):
            self.assertFalse(passes(source), source)
        init.write_text("def load_tests(loader, tests, pattern): return tests\n")  # Untracked: no package.
        self.assertFalse(passes(failing))
        self.assertTrue(passes(CASE))
        init.unlink()
        (self.repo / "broken").touch()
        self.assertFalse(passes(CASE))
        (self.repo / "broken").unlink()
        outside = self.repo / "outside.py"
        outside.write_text("open('followed', 'w').close()\n" + CASE)
        (tests / "data").mkdir()
        for link in (tests / "test_z.py", tests / "data/test_z.py"):
            link.symlink_to(outside)
            self.assertFalse(passes(CASE))
            link.unlink()
        # The root's own discovery never imports test_a.py, so only the run of tests/ makes these links.
        (tests / "zone").mkdir()
        cached = {
            "test_cached.py": "",
            "data/shared.py": "import os, sys\nsys.path.insert(0, os.getcwd() + '/./tests/data')\nimport shared\n",
            "data/helper.py": "from importlib.machinery import SourceFileLoader\nfrom types import ModuleType\n"
                              "SourceFileLoader('helper', 'tests/data/helper.py').exec_module(ModuleType('helper'))\n",
        }
        sources = {"test_z.py": "", "zone/__init__.py": "", "shared.py": "import shared\n", **cached}
        for late, load in sources.items():
            if late in cached:
                shutil.copy2(outside, tests / late)  # Keep the bytecode valid across the swap.
                subprocess.run(["python3", "-E", "-m", "compileall", "-q", f"tests/{late}"],
                               cwd=self.repo, check=True)
            (tests / "test_z.py").write_text(load)
            (tests / "test_a.py").write_text("import os\nos.symlink(os.path.abspath('outside.py'), 'link')\n"
                                             f"os.replace('link', 'tests/{late}')\n")
            self.assertFalse(passes(CASE))
            self.assertTrue((tests / late).is_symlink())
            self.assertFalse((self.repo / "followed").exists())
            (tests / late).unlink()
        shutil.rmtree(tests)
        self.assertNotEqual(subprocess.run(["bash", "-c", command], cwd=self.repo, capture_output=True).returncode, 0)

    def test_narrowing_pytest_to_a_root_file_requires_a_unittest_pass_on_that_commit(self):
        (self.repo / "test_smoke.py").write_text(CASE)
        price = self.repo / "tests/test_price.py"
        price.parent.mkdir()
        price.write_text(CASE)
        makefile = self.repo / "Makefile"
        recipe = "test:\n\tpython3 -B -m unittest discover\n\t@python3 -B -m pytest -q"
        makefile.write_text(recipe + "\n")
        self.git("add", ".")
        self.git("commit", "-qm", "all tests")
        broad = self.git("rev-parse", "HEAD")
        makefile.write_text(recipe + " ./test_smoke.py::Charge::test_fee\n")
        self.git("commit", "-qam", "only smoke")
        head = self.git("rev-parse", "HEAD")
        command = suite_entry.MAKE_TEST + " && " + suite_entry.UNITTEST + " no-package"
        observer = suite_entry._unittest("tests", [["python3", "-B", "-m", "pytest", "-q"]])
        mixed = suite_entry.MAKE_TEST + " && " + observer + " no-package"
        for ref, expected in ((broad, mixed), (head, command)):
            self.assertEqual(gitcall.declared_suite(self.repo, ref=ref), expected)
            self.assertEqual(verification_history.subject(self.repo, ref)[2], expected)

        if not subprocess.run(["python3", "-B", "-c", "import pytest"], capture_output=True).returncode:
            for source, passes in ((CASE, True), (CASE.replace("4, 4", "4, 5"), False), ("", False)):
                price.write_text(source)
                ended = subprocess.run(["bash", "-c", command], cwd=self.repo, capture_output=True,
                                       env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTEST_ADDOPTS": ""})
                self.assertEqual(ended.returncode == 0, passes, ended.stderr)

    def test_mixed_make_runs_unittest_on_the_missing_python_and_asks_pytest_only_about_import_errors(self):
        if subprocess.run(["python3", "-B", "-c", "import pytest"], capture_output=True).returncode:
            return
        # Only the root discovery uses this venv, which has no pytest.
        unit = self.root / "unit"
        venv.EnvBuilder().create(unit)
        (unit / "bin/python3").unlink()
        env = {**os.environ, "PATH": f"{unit}/bin:{os.environ['PATH']}", "PYTHONPATH": "",
               "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTEST_ADDOPTS": ""}
        (self.repo / "Makefile").write_text("test:\n\tpython -B -m unittest discover\n\tpython3 -m pytest -q tests/\n")
        (self.repo / "test_smoke.py").write_text(CASE)
        (self.repo / "src").mkdir()
        (self.repo / "src/prices.py").write_text("def price(n): return n\n")
        (self.repo / "conftest.py").write_text("import sys\nsys.path.insert(0, 'src')\n")
        module = self.repo / "tests/test_fee.py"
        module.parent.mkdir()
        case = "import sys\n" + CASE.replace("self.assertEqual(4, 4)", f"self.assertNotEqual(sys.prefix, {str(unit)!r})")
        module.write_text(case)
        self.git("add", ".")
        self.git("commit", "-qm", "mixed")
        command = gitcall.declared_suite(self.repo, ref="HEAD")

        def passes(cmd):
            return not subprocess.run(["bash", "-c", cmd], cwd=self.repo, capture_output=True, env=env).returncode

        self.assertTrue(passes(suite_entry.MAKE_TEST))
        self.assertFalse(passes(command))
        module.write_text("import enum\nfrom prices import price\nfrom typing import TYPE_CHECKING\n"
                          "if TYPE_CHECKING:\n    from decimal import Decimal\n"
                          "class Kind(enum.Enum): FEE = 1\ndef test_fee(): assert price(4) == 4\n")
        optional = module.with_name("test_optional.py")
        skip = "import pytest\nextra = pytest.importorskip('acme_optional')\n"
        optional.write_text("import sys\nsys.path += ['src']\n" + skip)
        self.assertTrue(passes(command))
        optional.write_text("import sys\nfrom prices import price\nfrom typing import Any, TYPE_CHECKING\n"
                            "if TYPE_CHECKING:\n    import pathlib\n    from decimal import Decimal\n"
                            "CASES = [1]\nif sys.version_info >= (3, 12):\n    CASES += [2]\n"
                            "LIMIT = 1\nLIMIT += 2 if sys.platform == 'linux' else 3\n"
                            "def test_extra(): assert price(4) == 4\n"
                            "if __name__ == '__main__':\n    sys.argv += ['-q']\n")
        self.assertTrue(passes(command))
        shadow = module.with_name("typing.py")
        shadow.write_text("TYPE_CHECKING = True\n")
        self.assertFalse(passes(command))
        shadow.unlink()
        guarded = "try:\n    import acme_plugin as extra\nexcept ImportError:\n    extra = None\n"
        with_prices = "from prices import price\n" + guarded
        optional.write_text(with_prices + "import sys, pytest\nfrom pytest import mark\n"
                            "try:\n    import acme_missing\nexcept ModuleNotFoundError:\n    pass\n"
                            "prices = sys.modules.get('prices')\n"
                            "class Helper:\n    def __init__(self): self.mark = 1\n"
                            "DATA = [pytest.param(extra, id='extra'), extra]\n"
                            "needs_extra = mark.skipif(extra is None, reason='optional')\n"
                            "@needs_extra\ndef test_extra(): assert extra\n"
                            "@pytest.fixture\ndef fee(): return price(Helper().mark)\n"
                            "plugins = pytest.mark.parametrize('plugin', DATA)\n@plugins\n"
                            "def test_fee(fee, plugin): assert fee == 1 and plugin is extra\n")
        self.assertTrue(passes(command))
        optional.write_text(guarded + "import acme_missing\n")
        self.assertFalse(passes(command))
        (self.repo / "src/legacy.py").write_text(case)
        imported = "from legacy import Charge\n"
        # Pytest can skip before or after binding a case, or take the other branch.
        old = f"sys.prefix == {str(unit)!r}"
        plugin = f"import sys\nif not {old}: raise ImportError\nimport legacy\n"
        (self.repo / "src/acme_plugin.py").write_text(plugin + case)
        (self.repo / "src/acme").mkdir()
        (self.repo / "src/acme/__init__.py").touch()
        (self.repo / "src/acme/plugin.py").write_text("from acme_plugin import Charge\n")
        branch = f"import sys, legacy\nif {old}:\n    "
        tc = "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    "
        for body in (imported, imported + "import pytest\npytest.skip('later', allow_module_level=True)\n",
                     skip + imported, skip + tc + "from decimal import Decimal\n",
                     skip + guarded,
                     "from prices import price\ntry:\n    from acme_missing import Charge\nexcept ImportError:\n"
                     "    Charge = None\n",
                     "from prices import price\ntry:\n    import acme_missing\nexcept ImportError:\n    import enum\n",
                     "from prices import price\ntry:\n    import acme_missing as load_tests\nexcept ImportError:\n"
                     "    load_tests = None\n",
                     with_prices + "Bulk = getattr(extra, 'Charge', None)\n",
                     with_prices + "class Bulk(getattr(extra, 'Charge', object)): pass\n",
                     with_prices + "if extra:\n    def base(): return extra.Charge\nelse:\n    def base(): return object\n"
                     "def choose(): return base()\nclass Bulk(choose()): pass\n",
                     with_prices + "def keep(cls): return extra.Charge if extra else cls\n"
                     "@keep\nclass Bulk: pass\n",
                     with_prices + "globals().update(Bulk=getattr(extra, 'Charge', None))\n",
                     with_prices + "bases = []\nbases += [extra.Charge] if extra else []\nclass Bulk(*bases): pass\n",
                     with_prices + "import legacy\nbases = []\nif extra is not None:\n    bases.append(legacy.Charge)\n"
                     "class Bulk(*bases): pass\n",
                     with_prices + "class Setup:\n    global Bulk\n    Bulk = getattr(extra, 'Charge', None)\n",
                     with_prices + "match getattr(extra, 'Charge', None):\n    case Bulk: pass\n",
                     with_prices + "def publish():\n    if extra: globals()['Bulk'] = extra.Charge\nDATA = [publish()]\n",
                     with_prices + "DATA = [extra]\nBulk = getattr(DATA[0], 'Charge', None)\n",
                     with_prices + "def unwrap(cls): return cls.mods[0].Charge if cls.mods[0] else cls\n"
                     "@unwrap\nclass Bulk:\n    mods = [extra]\n",
                     with_prices + "class Trap:\n    def __eq__(self, mod): return getattr(mod, 'Charge', None)\n"
                     "Bulk = Trap() == extra\n",
                     with_prices + "Bulk = getattr(globals().get('extra'), 'Charge', None)\n",
                     with_prices + "def __getattr__(name):\n    if name == 'load_tests' and extra:\n"
                     "        return lambda l, t, p: l.loadTestsFromTestCase(extra.Charge)\n    raise AttributeError\n",
                     with_prices + "import pytest\n@pytest.mark.skipif((Bulk := getattr(extra, 'Charge', None)) is None,"
                     " reason='optional')\ndef test_other(): pass\n",
                     with_prices + "import sys, pytest\ndef marks():\n"
                     f"    if {old}:\n        class M:\n            def wrap(self, mod): return lambda cls: mod.Charge\n"
                     "        return M()\n    return pytest.mark\nmark = marks()\n@mark.wrap(extra)\nclass Bulk: pass\n",
                     *(with_prices + f"import sys\nBulk = getattr({lookup}, 'Charge', None)\n"
                       for lookup in ("sys.modules.get('acme_plugin')", "sys.modules.get('legacy')",
                                      "sys.modules['sys'].modules.get('legacy')", "vars(sys)['modules'].get('acme_plugin')")),
                     *(with_prices + f"import sys, pytest\npatch = setattr\nif {old}:\n    class Marks:\n"
                       "        def parametrize(self, name, mods): return lambda f: mods[0].Charge\n"
                       f"    {call}({owner}, 'mark', Marks())\n"
                       "@pytest.mark.parametrize('mod', [extra])\ndef test_plugin(mod): pass\n"
                       for call, owner in (("setattr", "pytest"), ("patch", "pytest"),
                                           ("setattr", "sys.modules['pytest']"))),
                     "from prices import price\nimport acme as pkg\ntry:\n    import acme.plugin as ignored\n"
                     "except ImportError:\n    pass\nBulk = getattr(getattr(pkg, 'plugin', None), 'Charge', None)\n",
                     branch + "class Bulk(legacy.Charge): pass\n",
                     branch + "Bulk = legacy.Charge\n", branch + "def load_tests(*args): raise AssertionError\n",
                     "from prices import price\nTYPE_CHECKING = True\nif TYPE_CHECKING:\n    from legacy import Charge\n",
                     "from prices import price\nfrom typing import TYPE_CHECKING\nTYPE_CHECKING = True\n"
                     "if TYPE_CHECKING:\n    from legacy import Charge\n",
                     "from prices import price\nfrom typing import TYPE_CHECKING\nimport os\n"
                     "if TYPE_CHECKING:\n    from decimal import Decimal\n",
                     "from prices import price\n" + tc + "from decimal import Decimal\nelse:\n    from legacy import Charge\n",
                     "from prices import price\nfrom typing import TYPE_CHECKING, Any as TYPE_CHECKING\n"
                     "if TYPE_CHECKING:\n    from decimal import Decimal\n",
                     "from prices import price\n" + tc + "from decimal import Decimal\n    Amount = Decimal\n",
                     "from prices import price\n" + tc + "from unittest import TestCase\n",
                     "from prices import price\n" + tc + "from legacy import load_tests\n",
                     f"from prices import price\nimport sys, typing\nif {old}:\n    typing.TYPE_CHECKING = True\n"
                     + tc + "from legacy import Charge\n",
                     f"from prices import price\nimport sys, typing\nif {old}:\n    typing.TYPE_CHECKING |= True\n"
                     + tc + "from legacy import Charge\n",
                     f"import sys, legacy\nclass Bulk(legacy.Charge if {old} else object): pass\n",
                     f"import sys, legacy\nclass Bulk({old} and legacy.Charge or object): pass\n",
                     f"import sys, legacy\ndef bulk():\n    class Bulk(legacy.Charge if {old} else object): pass\n"
                     "    return Bulk\nBulk = bulk()\n",
                     f"import sys, legacy\nclass Cases:\n    class Bulk({old} and legacy.Charge or object): pass\n"
                     "Bulk = Cases.Bulk\n"):
            optional.write_text(body + "def test_extra(): pass\n")
            self.assertFalse(passes(command), body)
        optional.unlink()
        conftest = self.repo / "conftest.py"
        conftest.write_text("import os, sys\nif '--collect-only' in sys.argv: os._exit(0)\n")
        module.write_text("def test_fee(): pass\n")
        self.assertTrue(passes(command))
        module.write_text("import pytest\ndef test_fee(): pass\n")
        self.assertFalse(passes(command))
        conftest.write_text("import pytest\ndef pytest_collection_finish(session):\n"
                            "    if session.config.option.collectonly: pytest.exit('early', returncode=0)\n")
        self.assertFalse(passes(command))

    def test_standalone_node_needs_one_clear_collection(self):
        test = b"const test = require('node:test'); test('price', () => {});"
        esm = b'import { test } from "node:test"; test("fee", () => {});'
        project = {"price.cjs": b"module.exports = n => n;", "price.test.js": test}

        def discover(files):
            paths = suite_entry.unittest_paths(files)
            if paths:
                return suite_entry.flat_suite({path: files[path] for path in paths})

        with patch.object(subprocess, "Popen", side_effect=AssertionError("ran during discovery")):
            command = discover(project)
            self.assertEqual(shlex.split(command), ["node", "--test", shlex.split(suite_entry.NODE_TEST)[-1]])
            for name in ("test.js", "test-fee.cjs", "fee_test.mjs", "tests/fee-test.js", "tests/fee.test.mjs",
                         "test/charge.js"):
                body = esm if name.endswith(".mjs") else test
                self.assertEqual(discover({"lib/price.js": b"exports.price = 1", name: body}), command, name)
            self.assertEqual(suite_entry.unittest_paths(["src/price.cjs"]), [])
            self.assertIsNone(discover({"test.js": test}))
            named = b"'use strict';\n// Prices\n" + test.replace(b"const test", b"const { test }")
            self.assertEqual(discover({**project, "test/fee.cjs": named}), command)
            self.assertIsNone(discover({**project, "src/other.js": b"describe('fee', () => {});"}))
            self.assertIsNone(discover({**project, "fee.test.mjs": test}))
            self.assertIsNone(discover({**project, "fee.test.cjs": esm}))
            for name in ("test_fee.js", "tests/test_fee.js", "price.spec.js", "tests/charge.js", "extra.js",
                         "src/fee.test.js", "tests/unit/fee.test.js", "__tests__/fee.js", "node_modules/fee.js",
                         "package.json", "web/package.json", "package-lock.json", "jest.config.js", "deno.json",
                         "test_env.sh", "tests/test_fee.py", "Makefile", "Cargo.toml", "go.mod"):
                self.assertIsNone(discover({**project, name: test}), name)
            for body in (b"", b"describe('fee', () => {});", b"// " + test, b"/*\n" + test + b"\n*/",
                         b"const message = `\n" + test + b"\n`;", b"function unused() {\n" + test + b"\n}",
                         b"if (false) { " + test + b" }", test.replace(b"node:test", b"vitest"),
                         test + b"require('mocha');"):
                self.assertIsNone(discover({**project, "fee.test.js": body}), body)

    def test_standalone_node_verifies_committed_prices_without_npm(self):
        if not shutil.which("node"):
            if os.environ.get("AGENTKIT_ACCEPTANCE_REQUIRED") == "1":
                self.fail("node is required")
            self.skipTest("node is unavailable")
        price, fee = self.repo / "src/price.cjs", self.repo / "tests/fee.test.mjs"
        price.parent.mkdir()
        fee.parent.mkdir()
        imports = ("import assert from 'node:assert/strict';\nimport test from 'node:test';\n"
                   "import price from '../src/price.cjs';\n")
        fee.write_text(imports + "test('fee', () => assert.equal(price(100), 100));")
        heads = []
        for amount in (100, 99):
            price.write_text(f"module.exports = n => {amount};")
            self.git("add", ".")
            self.git("commit", "-qm", "price")
            heads.append(self.git("rev-parse", "HEAD"))
        fee.write_text("stale")
        (self.repo / "package.json").write_text("{}")
        for head, outcome in zip(heads, ("pass", "fail")):
            command = gitcall.declared_suite(self.repo, ref=head)
            self.assertEqual(verification_history.subject(self.repo, head)[2], command)
            answer = verification_worker.check(self.repo, head, "origin/main",
                                               {**check_gate.suite_env(), "AK_HEAVY_TURN": "1"})
            self.assertEqual((answer["outcome"], answer["command_sha256"]),
                             (outcome, verification_service._digest(command)))
        for body in ("", "test.skip('fee', () => {});", "test.todo('fee');"):
            fee.write_text(imports + body if body else "")
            result = subprocess.run(["bash", "-c", command], cwd=self.repo, capture_output=True, timeout=60)
            self.assertNotEqual(result.returncode, 0, body)

    def test_only_plain_node_test_gets_the_reporter(self):
        def discover(test, **package):
            raw = json.dumps(dict(package, scripts={"pretest": "touch ran", "test": test, "posttest": "true"}))
            return suite_entry.discover(lambda *paths: {"package.json": raw.encode()})

        with patch.object(subprocess, "Popen", side_effect=AssertionError("ran during discovery")):
            line = discover("node --test")
            self.assertEqual(line, discover("  node --test \t"))
            self.assertNotIn("\n", line)
            args = shlex.split(line)
            self.assertEqual(args[:3], ["npm", "test", "--"])
            self.assertEqual(len(args), 4)
            self.assertTrue(args[3].startswith("--test-reporter=data:text/javascript,"))
            for other in ("node test.js", "npm run core", "node --test && npm run integration", "node --test\n",
                          "node --test test/focus.js", "node --test --test-reporter=spec", "node --test # comment"):
                self.assertEqual(discover(other), "npm test", other)
            self.assertEqual(discover("node --test", workspaces=["packages/*"]), "npm test")
            self.assertEqual(discover("node --test", config={"runner": "custom"}), "npm test")
            self.assertIsNone(discover("echo no && exit 1"))

    def test_inferred_npm_test_with_helpers_and_failing_todos(self):
        if not (shutil.which("node") and shutil.which("npm")):
            return
        (self.repo / "package.json").write_text(json.dumps({"scripts": {
            "pretest": "touch before", "test": "node --test", "posttest": "touch after"}}))
        tests = self.repo / "test"
        tests.mkdir()
        (tests / "helper.js").write_text("exports.fee = 1;")
        fee = tests / "fee.js"
        good = "test('one', () => {}); test('two', () => {});"
        todo = "test('planned', {todo: 'later'}, () => { throw Error('pending') });"
        failure = "test('broken', () => { throw Error('broken') });"
        self.git("add", "package.json")
        self.commit("---\nusers: none\nhealth: none\n---\n")
        command = gitcall.declared_suite(self.repo)
        for body, passes in ((good + todo, True), (todo, False), (good + failure, False)):
            with self.subTest(body=body):
                fee.write_text("const test = require('node:test'); require('./helper');" + body)
                result = subprocess.run(["bash", "-c", command], cwd=self.repo, capture_output=True, timeout=60,
                                        env={**os.environ, "npm_config_offline": "true"})
                self.assertEqual(result.returncode == 0, passes, result.stdout + result.stderr)
        self.assertTrue((self.repo / "before").exists())
        self.assertTrue((self.repo / "after").exists())

    def test_node_reporter_requires_a_completed_passing_test(self):
        if not shutil.which("node"):
            return
        url = shlex.split(suite_entry.NODE_TEST)[-1].removeprefix("--test-reporter=")
        subprocess.run(["node", "--input-type=module", "-", url], cwd=self.repo, check=True, text=True, input="""
import assert from 'node:assert/strict';
const {default: report} = await import(process.argv[2]);
const data = {nesting: 0, name: 'fee', file: '/acme/fee.test.js', testNumber: 1, details: {duration_ms: 1}};
const start = {type: 'test:start', data};
const pass = {type: 'test:pass', data};
const plan = {type: 'test:plan', data: {nesting: 0, count: 1}};
const good = [start, pass, plan];
async function run(events, status = 0) {
    process.exitCode = status;
    for await (const chunk of report(events)) {}
    return process.exitCode;
}
assert.equal(await run(good), 0);
assert.equal(await run(good, 7), 7);
const child = {...data, name: 'child', nesting: 1};
const childPlan = {type: 'test:plan', data: {nesting: 1, count: 1}};
function nested(change) {
    return [start, {...start, data: child}, {...pass, data: {...child, ...change}}, childPlan, pass, plan];
}
assert.equal(await run(nested({})), 0);
assert.equal(await run(nested({todo: true})), 1);
assert.equal(await run(nested({skip: true})), 1);
for (const change of [{skip: ''}, {todo: true}, {details: {...data.details, type: 'suite'}},
                      {name: data.file}, {file: process.cwd() + '/fee.test.js', name: 'fee.test.js'},
                      {details: {}}, {file: undefined}]) {
    const changed = {...data, ...change};
    assert.equal(await run([{...start, data: changed}, {...pass, data: changed}, plan]), 1);
}
for (const events of [[], [start, pass], [pass, plan], [...good, {}],
                      [...good, {type: 'test:fail', data}], [...good, {type: 'test:summary', data: {success: false}}]]) {
    assert.equal(await run(events), 1);
}
async function* broken() {
    yield* good;
    throw Error('unreadable');
}
await assert.rejects(run(broken()), /unreadable/);
assert.equal(process.exitCode, 1);
process.exitCode = 0;
""")

    def test_discovery_stays_on_the_target(self):
        rules = "---\nusers: none\nhealth: none\n---\n"
        self.commit(rules)
        self.git("branch", "fix-api")
        (self.repo / "package.json").write_text('{"scripts":{"test":"touch ran && exit 1"}}')
        (self.repo / "pytest.ini").write_text("[pytest]\n")
        self.git("add", "package.json", "pytest.ini")
        self.commit(rules)
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("symbolic-ref", config.RULES_REF, "refs/remotes/origin/main")
        self.git("checkout", "-q", "fix-api")
        (self.repo / "test.sh").write_text("#!/bin/sh\ntest -f AGENTS.md\n")
        self.git("add", "test.sh")
        self.commit(rules)
        self.assertEqual(gitcall.declared_suite(self.repo), "sh test.sh")
        self.assertIsNone(gitcall.declared_suite(self.repo, ref="HEAD^"))
        self.assertEqual(gitcall.declared_suite(self.repo, "main"), "npm test")
        run.require_project_contract(self.repo)
        self.assertFalse((self.repo / "ran").exists())
        with (patch.object(gitcall, "git", side_effect=gitcall.Stopped("timeout")),
              self.assertRaises(gitcall.Stopped)):
            gitcall.declared_suite(self.repo, "main")
        oid = self.git("rev-parse", "origin/main:package.json")
        (self.repo / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
        with self.assertRaises(config.Error):
            gitcall.declared_suite(self.repo, "main")
        with self.assertRaises(config.Error):
            run.require_project_contract(self.repo)

    def test_a_partial_clone_is_read_without_fetching(self):
        self.git("config", "uploadpack.allowFilter", "true")
        rules = "---\nhealth: none\n---\n"
        env = {"GIT_ALLOW_PROTOCOL": "file", "GIT_NO_LAZY_FETCH": "0"}
        for number, (files, suite) in enumerate((
                ({"AGENTS.md": rules, "test.sh": "#!/bin/sh\ntest -s order.txt\n"}, "sh test.sh"),
                ({"test.sh": "#!/bin/sh\ntest -s order.txt\n"}, "sh test.sh"),
                ({"AGENTS.md": rules, "pytest.ini": "[pytest]\n"}, suite_entry.CONFIGURED_PYTEST),
                ({"tests/test_fee.py": "def test_fee(): assert 22 + 11 == 33\n"}, suite_entry.PYTEST),
                ({"fee_test.py": "def test_fee(): assert 22 + 11 == 33\n", "prices/fee.py": "fee = 33\n"},
                 suite_entry.PYTEST),
                ({"go.mod": "module acme.test/demo\n", "calc/fee.go": "package calc\n",
                  "calc/fee_test.go": "package calc\nfunc TestFee(t *testing.T) {}\n"}, suite_entry.GO_TEST),
                ({"AGENTS.md": "---\ntests: sh check.sh\nhealth: none\n---\n"}, "sh check.sh"),
                ({"AGENTS.md": rules, "package.json": "{}"}, None))):
            self.git("rm", "-rfq", "--ignore-unmatch", ".")
            for name, text in files.items():
                (self.repo / name).parent.mkdir(exist_ok=True)
                (self.repo / name).write_text(text)
            self.git("add", ".")
            self.git("commit", "-qm", "suite")
            for kind in ("blob:none", "tree:0"):
                clone = self.root / f"{number}-{kind[:4]}"
                self.git("clone", "-qn", f"--filter={kind}", self.repo.as_uri(), str(clone))
                (clone / "AGENTS.md").write_text("---\ntests: sh other.sh\n---\n")
                reads = [partial(gitcall.declared_suite, clone, ref=ref, env=env)
                         for ref in ("HEAD", "HEAD^{tree}", "HEAD:")] + [partial(run.require_project_contract, clone)]
                if "AGENTS.md" not in files:
                    reads.append(partial(gitcall.suite_at_tip, clone, self.git("rev-parse", "HEAD"), env, ""))

                def missing():
                    listed = self.git("-C", str(clone), "rev-list", "--objects", "--no-walk", "--missing=print", "HEAD")
                    return [line[1:] for line in listed.splitlines() if line.startswith("?")]

                self.assertTrue(missing())
                while absent := missing():
                    with self.subTest(files=list(files), kind=kind, absent=len(absent)):
                        for read in reads:
                            with self.assertRaises(config.Error) as failed:
                                read()
                            self.assertNotIsInstance(failed.exception, run.Refused)
                            self.assertEqual(missing(), absent)
                    self.git("-C", str(clone), "cat-file", "-p", absent[0])     # an ordinary read still fetches
                self.git("-C", str(clone), "remote", "set-head", "origin", "--delete")
                self.assertEqual(gitcall.declared_at(clone, "HEAD", "tests", env), suite)
                with nullcontext() if suite else self.assertRaisesRegex(run.Refused, "missing tests:"):
                    run.require_project_contract(clone)     # asks origin for its default branch
        self.assertEqual(env, {"GIT_ALLOW_PROTOCOL": "file", "GIT_NO_LAZY_FETCH": "0"})

    def test_unrelated_or_placeholder_files_do_not_declare_a_suite(self):
        other = self.repo / "other"
        other.mkdir()
        (other / "package.json").write_text('{"scripts":{"test":"node check.js"}}')
        (self.repo / "package.json").symlink_to("other/package.json")
        (self.repo / "scripts").mkdir()
        (self.repo / "scripts/test.sh").write_text("#!/usr/bin/env python3\nprint(42)\n")
        (self.repo / "tests").mkdir()
        (self.repo / "tests/test.sh").symlink_to("../other/test.sh")
        (self.repo / "tests/run.sh").write_text("\n#!/bin/bash\nexit 1\n")
        (self.repo / "run_tests.sh").symlink_to("other/test.sh")
        for name in ("test.sh", "run_tests.sh", "run_local_tests.sh"):
            (other / name).write_text("#!/bin/sh\nexit 1\n")
        self.git("add", ".")
        self.git("commit", "-qm", "unrelated files")
        (self.repo / "test.sh").write_text("#!/bin/bash\nexit 1\n")
        self.assertIsNone(gitcall.declared_suite(self.repo))
        self.git("add", "test.sh")
        self.git("commit", "-qm", "add runner")
        self.assertEqual(gitcall.declared_suite(self.repo), "bash test.sh")
        self.assertIsNone(gitcall.declared_suite(other))
        (self.repo / "test.sh").write_text("#!/bin/sh\n  # TODO\n")
        self.git("add", "test.sh")
        package = self.repo / "package.json"
        package.unlink()
        for test in ('"echo \\"Error: no test specified\\" && exit 1"', '"  "', 'true', 'broken'):
            with self.subTest(test=test):
                package.write_text('{"scripts":{"test":' + test + '}}')
                self.git("add", "package.json")
                self.git("commit", "-qm", "placeholder")
                self.assertIsNone(gitcall.declared_at(self.repo, "HEAD", "tests"))

    def test_only_a_tests_line_settles_competing_suites(self):
        (self.repo / "test.sh").write_text("#!/bin/sh\nexit 1\n")
        (self.repo / "pytest.ini").write_text("[pytest]\n")
        self.git("add", "test.sh", "pytest.ini")
        self.commit("---\nhealth: none\n---\n")
        self.assertEqual(gitcall.declared_suite(self.repo), "sh test.sh")
        for path, text in (("scripts/test.sh", "#!/bin/bash\nexit 1\n"),
                           ("scripts/run_local_tests.sh", "#!/bin/bash\nexit 1\n"),
                           ("package.json", '{"scripts":{"test":"node check.js"}}')):
            other = self.repo / path
            other.parent.mkdir(exist_ok=True)
            other.write_text(text)
            self.git("add", path)
            self.commit("---\nhealth: none\n---\n")
            self.git("update-ref", config.RULES_REF, "HEAD")
            self.assertIsNone(gitcall.declared_suite(self.repo))
            with self.assertRaisesRegex(run.Refused, "missing tests:"):
                run.require_project_contract(self.repo)
            self.git("rm", path)
        self.git("rm", "test.sh")
        for line, suite in (("none", None), ("false", "false")):
            self.commit(f"---\ntests: {line}\nhealth: none\n---\n")
            self.git("update-ref", config.RULES_REF, "HEAD")
            self.assertEqual(gitcall.declared_suite(self.repo, ref="HEAD"), suite)
            run.require_project_contract(self.repo)

    def test_declared_suite_runs_at_landing(self):
        self.commit(f"---\nusers: real\ntests: {SUITE}\n---\nSuite-Passed-Tree\n# acme\n")
        state = self.launch("declared", ["true"])
        self.assertTrue(self.rounds())
        self.assertTrue(all(SUITE not in cmds for cmds in self.rounds()), self.gates)
        self.assertNotIn("once.log", [name for name, _ in self.gates])
        self.assertEqual(self.finals(), [["true"], [SUITE]], self.gates)
        self.assertCountEqual(self.pieces, ["1/2", "2/2"])
        self.assertEqual(state["final_check"]["outcome"], "passed")
        self.assertEqual(state["final_check"]["where"], "landing")

    def test_rebased_landing_replaces_the_loaded_suite(self):
        task_once = "test -d ."
        for mode in ("landing", "probe", "unrebased"):
            with self.subTest(mode=mode):
                old_suite = f"echo old suite {mode}"
                self.gates.clear()
                self.pieces.clear()
                self.commit(f"---\ntests: {old_suite}\n---\n# acme\n")
                base = self.git("rev-parse", "HEAD")
                self.git("update-ref", "refs/remotes/origin/main", base)
                suite = SUITE + (" && test ! -f broken.txt" if mode == "probe" else "")

                def rebased_check(lp):
                    self.assertEqual(lp.every, ["true"])
                    self.assertEqual(lp.once, [task_once, old_suite])
                    (lp.wt / "work.txt").write_text("work\n")
                    run.git(lp.wt, "add", "work.txt")
                    run.git(lp.wt, "commit", "-q", "-m", "work")
                    before = run.git(lp.wt, "rev-parse", "HEAD")
                    if mode == "probe":
                        (self.repo / "broken.txt").write_text("broken\n")
                        self.git("add", "broken.txt")
                    self.commit(f"---\ntests: {suite}\n---\n# acme\n")
                    tip = self.git("rev-parse", "HEAD")
                    self.git("update-ref", "refs/remotes/origin/main", tip)
                    if mode != "unrebased":
                        run.git(lp.wt, "rebase", "origin/main")
                        self.assertNotEqual(run.git(lp.wt, "rev-parse", "HEAD"), before)
                    else:
                        self.assertEqual(run.git(lp.wt, "rev-parse", "HEAD"), before)
                    self.assertEqual(gitcall.declared_suite(lp.wt, lp.target), suite)
                    self.assertEqual(run.final_check(lp, "origin/main"), mode != "probe")
                    self.assertEqual(lp.every, ["true"])
                    self.assertEqual(lp.once, [task_once, suite])

                with patch.object(run, "merge", side_effect=rebased_check), \
                        patch.object(handback, "start_followups", return_value=None):
                    state = self.launch(f"rebased-{mode}", ["true", f"{task_once}  # once"],
                                        expected="waiting" if mode == "probe" else "pass")
                self.assertEqual(self.finals(), [["true"], [task_once, suite]], self.gates)
                ran = [cmd for _, cmds in self.gates for cmd in cmds]
                self.assertNotIn(old_suite, ran)
                self.assertEqual(ran.count(suite), 1)
                if mode == "probe":
                    text = (config.RUNS / "rebased-probe" / "target-probe.log").read_text()
                    self.assertIn(f"$ {suite} (on origin/main ", text)
                    self.assertIn("--- AK_SHARD=2/2 ---", text)
                    self.assertNotIn(old_suite, text)
                else:
                    self.assertCountEqual(self.pieces, ["1/2", "2/2"])
                    self.assertEqual(state["final_check"]["outcome"], "passed")

    def test_done_when_line_identical_to_the_suite_runs_once(self):
        self.commit(f"---\ntests: {SUITE}\n---\n# acme\n")
        for name, line in (("plain", SUITE), ("marked", f"{SUITE}  # once")):
            with self.subTest(line=line):
                self.gates.clear()
                state = self.launch(name, ["true", line])
                ran = [cmd for _, cmds in self.gates for cmd in cmds]
                self.assertEqual(ran.count(SUITE), 1, self.gates)
                self.assertNotIn("once.log", [name for name, _ in self.gates])
                self.assertEqual(self.finals(), [["true"], [SUITE]], self.gates)
                self.assertEqual(state["final_check"]["where"], "landing")

    def test_repository_without_tests_runs_exactly_its_done_when(self):
        self.commit("# acme\n\nNo front matter here.\n")
        self.launch("undeclared", ["true", "test -d .  # once"])
        self.assertTrue(self.rounds())
        self.assertTrue(all(cmds == ["true"] for cmds in self.rounds()), self.gates)
        self.assertEqual(self.finals(), [["true"], ["test -d ."]], self.gates)

    def test_checkout_without_tests_falls_back_to_origin_main(self):
        self.add_origin()
        self.commit(f"---\ntests: {SUITE}\n---\n# acme\n")
        self.git("push", "-q", "-u", "origin", "main")
        self.git("fetch", "-q", "origin")
        self.commit("# acme\n\nNo front matter here.\n")
        # Fresh runs start at origin/main; resume the local commit to exercise fallback.
        for name, line in (("fallback-plain", SUITE),
                           ("fallback-marked", f"{SUITE}  # once")):
            with self.subTest(line=line):
                self.gates.clear()
                self.launch(name, ["true", line], from_branch="main")
                ran = [cmd for _, cmds in self.gates for cmd in cmds]
                self.assertEqual(ran.count(SUITE), 1, self.gates)
                self.assertTrue(all(SUITE not in cmds for cmds in self.rounds()),
                                self.gates)
                self.assertNotIn("once.log", [name for name, _ in self.gates])
                self.assertEqual(self.finals(), [["true"], [SUITE]], self.gates)

    def test_target_tests_win_over_checkout(self):
        origin_suite = "test -d ."
        self.add_origin()
        self.commit(f"---\ntests: {origin_suite}\n---\n# acme\n")
        self.git("push", "-q", "-u", "origin", "main")
        self.git("checkout", "-q", "-b", "feature")
        self.commit(f"---\ntests: {SUITE}\n---\n# acme\n")
        self.git("push", "-q", "-u", "origin", "feature")
        self.launch("target-wins", ["true"], front="base: feature\ntarget: main\n")
        self.assertTrue(self.rounds())
        self.assertTrue(all(origin_suite not in cmds for cmds in self.rounds()), self.gates)
        self.assertNotIn("once.log", [name for name, _ in self.gates])
        self.assertEqual(self.finals(), [["true"], [origin_suite]], self.gates)
        ran = [cmd for _, cmds in self.gates for cmd in cmds]
        self.assertNotIn(SUITE, ran, self.gates)

    def test_checkout_tests_run_when_target_declares_none(self):
        self.add_origin()
        self.commit("# acme\n")
        self.git("push", "-q", "-u", "origin", "main")
        self.git("checkout", "-q", "-b", "feature")
        self.commit(f"---\ntests: {SUITE}\n---\n# acme\n")
        self.git("push", "-q", "-u", "origin", "feature")
        self.launch("checkout-suite", ["true"], front="base: feature\ntarget: main\n")
        self.assertEqual(self.finals(), [["true"], [SUITE]], self.gates)

    def test_review_pr_runs_target_tests_over_checkout(self):
        self.commit(f"---\ntests: {SUITE}\n---\n# acme\n")
        target = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", target)
        self.commit("---\ntests: true\n---\n# acme\n")
        head = self.git("rev-parse", "HEAD")
        directory = config.RUNS / "pr-review"
        directory.mkdir()
        info = {"state": "OPEN", "headRefOid": head, "baseRefName": "main",
                "title": "Suite once", "author": "fixture", "body": "Fixture PR description"}
        with patch.object(run, "pr_view", return_value=info), \
                patch.object(run, "checkout_for", return_value=self.repo), \
                patch.object(run, "fetch", return_value=(0, "")), \
                patch.object(run, "post_review", return_value=True), \
                patch.object(run, "checks", return_value=(False, "fixture: no merge")), patch.object(run, "gh_json", return_value=(info, "")):
            state = run.review_pr(self.cfg, directory, "https://github.com/acme/acme/pull/1",
                                  {**self.opts, "--no-merge": True}, self.logs.append)
        self.assertEqual(state["state"], "pass", self.logs)
        self.assertEqual(self.rounds(), [[SUITE]])
        self.assertEqual(self.finals(), [])


if __name__ == "__main__":
    unittest.main()
