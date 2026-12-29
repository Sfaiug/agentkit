"""Finding 16: public help and parser contracts, with only repo-local offline fixtures."""

import compileall
from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
import gc
import importlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import selectors
import shlex
import signal
import subprocess
import sys
import tempfile
import tomllib
import traceback
import unittest
import urllib.request
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
MODULE_NAMES = {"attach": "menu", "fetch": "macbridge", "doctor": "watch",
                "wait": "watch", "hand-in": "hand_in", "models": "matrix"}
PROBE_TIMEOUT = 15


def _writable(path, *, executable=False):
    if not path or not os.access(path, os.W_OK | os.X_OK):
        return False
    if not executable:
        return True
    try:
        return not (os.statvfs(path).f_flag & getattr(os, "ST_NOEXEC", 0))
    except OSError:
        return False


# Keep fixture data and compiled bytecode off the busy checkout disk.
SHM = "/dev/shm" if _writable("/dev/shm") else None


def _exec_root(candidates=None):
    """First writable, executable directory for spy binaries and fake adapters."""
    for candidate in (candidates if candidates is not None
                      else (SHM, tempfile.gettempdir(), str(REPO))):
        if _writable(candidate, executable=True):
            return candidate
    return str(REPO)


sys.path.insert(0, str(REPO))

# Independent expectations: command, first usage line, incomplete/extra arguments,
# and every supported public flag (help itself is implicit).
MATRIX = [
    ("", "usage: ak [", ["--client"], None),
    ("usage", "usage: ak usage [--json]", ["--json"], {"--json"}),
    ("models", "usage: ak models [--json]", ["--json"], {"--json"}),
    ("worker", "usage: ak worker MODEL TASK", ["MISSING", "missing.md", "--role"],
     {"--workspace", "--out", "--session", "--role"}),
    ("hand-in", "usage: ak hand-in finding PATH:LINE", ["missing"], {"--run", "--quote", "--before"}),
    ("hand-in finding", "usage: ak hand-in finding PATH:LINE", ["api.py:1"], {"--run", "--quote"}),
    ("hand-in follow-up", "usage: ak hand-in follow-up PATH:LINE", ["api.py:1"],
     {"--run", "--quote", "--before"}),
    ("hand-in dispute", "usage: ak hand-in dispute PATH:LINE", ["api.py:1"], {"--run", "--quote"}),
    ("hand-in done", "usage: ak hand-in done", ["extra"], set()),
    ("hand-in blocked", 'usage: ak hand-in blocked "WHY"', [], set()),
    ("hand-in not-needed", 'usage: ak hand-in not-needed "WHY"', [], set()),
    ("run", "usage: ak run TASK", ["missing.md", "--exec"],
     {"--rounds", "--exec", "--review", "--anyway", "--first", "--no-worktree", "--no-merge",
      "--bg", "--parallel", "--in-order", "--review-pr", "--history", "--why", "--plain", "--json",
      "--tests", "--dry-run", "--automatic", "--keep"}),
    ("run status", "usage: ak run status [ID]", ["MISSING", "--history"],
     {"--history", "--why", "--plain", "--json", "--tests"}),
    ("run resume", "usage: ak run resume ID", ["MISSING", "--rounds"],
     {"--rounds", "--bg"}),
    ("run stop", "usage: ak run stop ID", ["MISSING", "--keep"],
     {"--keep"}),
    ("run merge", "usage: ak run merge ID", ["MISSING"], set()),
    ("run clean", "usage: ak run clean ID", ["MISSING"], set()),
    ("run gc", "usage: ak run gc [--dry-run [--automatic]]", ["--dry-run"], {"--dry-run", "--automatic"}),
    ("orch", "usage: ak orch [NAME]", ["missing-seat", "--model"],
     {"--model", "--workers", "--dry-run", "--why", "--auto"}),
    ("orch list", "usage: ak orch list [--why]", ["unexpected"], {"--why"}),
    ("orch why", "usage: ak orch why NAME", ["MISSING"], set()),
    ("orch check", "usage: ak orch check SEAT", ["MISSING"], set()),
    ("orch look", "usage: ak orch look FILE", ["chart.png"], set()),
    ("orch stop", "usage: ak orch stop NAME", ["MISSING"], set()),
    ("orch rename", "usage: ak orch rename [--auto] [OLD] NEW", ["MISSING", "NEW"], {"--auto"}),
    ("orch project", "usage: ak orch project [SEAT] CHECKOUT", ["MISSING", "acme"], set()),
    ("notify", "usage: ak notify needs", ["--check"],
     {"--session", "--dry-run", "--check"}),
    ("notify needs", "usage: ak notify needs", ["Question?", "--session"],
     {"--session", "--dry-run"}),
    ("wait", "usage: ak wait PR_URL|RUN_ID", ["https://github.com/acme/api/pull/12"], set()),
    ("plan", "usage: ak plan", ["unexpected"], {"--check", "--repo"}),
    ("update", "usage: ak update [--dry-run]", ["--dry-run"], {"--dry-run"}),
    ("watch", "usage: ak watch [--dry-run]", ["--dry-run"], {"--dry-run"}),
    ("doctor", "usage: ak doctor", ["unexpected"], set()),
    ("browser", "usage: ak browser <status|login|mcp-register|install>", ["unexpected"], set()),
    ("browser status", "usage: ak browser status", ["unexpected"], set()),
    ("browser login", "usage: ak browser login", ["unexpected"], set()),
    ("browser mcp-register", "usage: ak browser mcp-register", ["unexpected"], set()),
    ("browser install", "usage: ak browser install", ["unexpected"], set()),
    ("attach", "usage: ak attach [--client]", ["--client"],
     {"--client", "--dry-run"}),
    ("fetch", "usage: ak fetch PATH", ["--serve"], {"--serve"}),
    ("macbridge", "usage: ak macbridge [--reader]", ["--lock-fd"], {"--reader"}),
    ("standby", "usage: ak standby [ALIAS]", ["acme-mini"], {"--copied", "--home"}),
]


def _run_forked(fn, timeout=PROBE_TIMEOUT):
    """Run `fn()` in a fresh child process with a `timeout`-second alarm (None for none)
    and capture its exit code, stdout and stderr."""
    (out, out_w), (err, err_w) = os.pipe(), os.pipe()
    pid = os.fork()
    if not pid:
        null = os.open(os.devnull, os.O_RDONLY)
        for fd, target in ((null, 0), (out_w, 1), (err_w, 2)):
            os.dup2(fd, target)
        for fd in (null, out, out_w, err, err_w):
            os.close(fd)
        if timeout:
            signal.alarm(timeout)
        try:
            code = fn()
        except SystemExit as exc:
            code = exc.code
        except BaseException:
            traceback.print_exc()
            code = 1
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0 if code is None else (code if isinstance(code, int) else 1))
    os.close(out_w)
    os.close(err_w)
    output = {out: b"", err: b""}
    with selectors.DefaultSelector() as pending:
        for fd in output:
            pending.register(fd, selectors.EVENT_READ)
        while pending.get_map():
            for key, _ in pending.select():
                chunk = os.read(key.fd, 65536)
                output[key.fd] += chunk
                if not chunk:
                    pending.unregister(key.fd)
                    os.close(key.fd)
    return {"returncode": os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]),
            "stdout": output[out].decode(), "stderr": output[err].decode()}


def serve():
    """Forks one probe per request line and answers with its exit and output. This parent
    imports only the standard library, so each probe still imports agentkit fresh and
    alone, without paying an interpreter start-up of its own."""
    # Collections in a probe then skip this parent's objects, leaving their pages shared.
    gc.freeze()
    for line in sys.stdin:
        request = json.loads(line)
        env = request.pop("env")
        timeout = None if "cases" in request else request.get("timeout", PROBE_TIMEOUT)

        def run():
            os.environ.update(env)
            os.chdir(os.environ["HELP_FIXTURE"])
            return probe(request)

        print(json.dumps(_run_forked(run, timeout=timeout)), flush=True)
    sys.exit()


def probe(request):
    """Fresh imports against a private HOME, including guards inside the CLI process."""
    cases = request.get("cases")
    batch = cases is not None
    if not batch:
        cases = [request["args"]]
    mode = request["mode"]
    root = Path(os.environ["HELP_FIXTURE"])
    adapters = Path(os.environ["AGENTKIT_ADAPTER_DIR"])
    from agentkit import config
    assert config.HOME == root / ".agentkit"
    module = None
    if mode == "module":
        name = MODULE_NAMES.get(cases[0][0], cases[0][0])
        module = importlib.import_module(f"agentkit.{name}")
    elif mode == "notify":
        from agentkit import channels, notify
    elif mode == "worker":
        from agentkit import worker

    calls = []

    def blocked(name):
        def fail(*_args, **_kwargs):
            calls.append(name)
            raise AssertionError(f"operational work: {name}")
        return fail

    def audit(event, values):
        if event in ("subprocess.Popen", "os.system", "os.posix_spawn", "os.exec", "os.fork",
                     "os.kill", "os.killpg", "socket.connect", "socket.bind", "socket.getaddrinfo"):
            if (mode == "worker" and event in ("subprocess.Popen", "os.posix_spawn") and
                    Path(values[0]).resolve().parent == adapters):
                return
            blocked(event)()
        if event == "open" and isinstance(values[0], (str, bytes, os.PathLike)):
            path = os.fsdecode(values[0])
            # the one read `owner.mark` makes with no seat's tag to drop, its own start, matched
            # whole: no other file of this process, and nothing reached through /proc/self/root
            if path.startswith("/proc/") and path != "/proc/self/stat":
                blocked("process inspection")()
            flags = values[2]
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                if mode in ("help", "module") or not Path(path).resolve().is_relative_to(root):
                    blocked(f"write {path}")()
        if event in ("os.mkdir", "os.remove", "os.rmdir", "os.rename", "os.chmod", "os.symlink"):
            if mode in ("help", "module"):
                blocked(event)()

    def install(cm):
        cm.enter_context(patch.object(urllib.request, "urlopen", side_effect=blocked("HTTP")))
        if mode == "worker":
            # Replace only the box boundary: its probe and wrapper belong to the turn.
            def unboxed(argv, env, *_args, **_kw):
                return nullcontext((argv, env, {}))
            cm.enter_context(patch.object(worker.box, "command", side_effect=unboxed))
            # Fake adapters leave no children; keep the process guard on for worker turns too.
            cm.enter_context(patch.object(worker, "marked_pids", return_value=[]))
            if request.get("extra_command"):
                limited = worker.limited

                def extra_work(*_args, **_kwargs):
                    subprocess.run(request["extra_command"], check=True)
                    return limited(*_args, **_kwargs)
                cm.enter_context(patch.object(worker, "limited", side_effect=extra_work))
        if mode in ("help", "module"):
            for name in ("ensure_dirs", "load", "current_session", "resolve_session", "server_alias"):
                cm.enter_context(patch.object(config, name, side_effect=blocked(f"config.{name}")))
        if mode == "notify":
            def parsed(name):
                def record(*_args, **_kwargs):
                    print(json.dumps({"call": name, "args": _args, "kwargs": _kwargs}))
                    return 0
                return record
            for target, name in ((notify, "shaped"), (channels, "check")):
                cm.enter_context(patch.object(target, name, side_effect=parsed(name)))
        if mode == "check":
            response = io.BytesIO(b'{}')
            response.status = request["status"]
            cm.enter_context(patch.object(urllib.request, "urlopen", return_value=response))

    def execute(args):
        if mode == "read":
            Path(request["path"]).read_bytes()
            code = 0
        elif module:
            # the same entry points bin/ak's ENTRY names, under the same names
            entry = getattr(module, {"fetch": "fetch_main", "doctor": "doctor",
                                     "wait": "wait_main"}.get(args[0], "main"))
            try:
                code = entry(args[1:])
            except config.Error as exc:
                print(str(exc), file=sys.stderr)
                code = 2
        else:
            sys.argv = [str(REPO / "bin/ak"), *args]
            try:
                runpy.run_path(str(REPO / "bin/ak"), run_name="__main__")
            except SystemExit as exc:
                code = exc.code
        if mode == "help":
            # Public help must return before command imports.
            loaded = [name for name in ("usage", "worker", "hand_in", "run", "notify", "orch", "menu",
                                        "update", "watch", "browser", "macbridge", "plan")
                      if f"agentkit.{name}" in sys.modules]
            assert not loaded, f"help imported operational modules: {loaded}"
        return 0 if code is None else code

    def run_isolated(args):
        sys.addaudithook(audit)
        with ExitStack() as cm:
            install(cm)
            try:
                return execute(args)
            finally:
                assert not calls, f"command/network spies fired: {calls}"

    if not batch:
        return run_isolated(cases[0])
    if mode == "help":
        # Reuse the already-imported config module, but evict every module imported by bin/ak
        # and restore env/path/config attributes before each case so conditional imports on
        # sys.argv run cold every time.
        sys.addaudithook(audit)
        results = []
        with ExitStack() as cm:
            install(cm)
            before_mods = set(sys.modules)
            before_env = dict(os.environ)
            before_path = list(sys.path)
            before_config = dict(vars(config))
            for args in cases:
                for name in list(sys.modules):
                    if name not in before_mods:
                        del sys.modules[name]
                        parent, _, attr = name.rpartition(".")
                        if parent in sys.modules:
                            vars(sys.modules[parent]).pop(attr, None)
                os.environ.clear()
                os.environ.update(before_env)
                sys.path[:] = before_path
                vars(config).clear()
                vars(config).update(before_config)
                calls.clear()
                out_buf, err_buf = io.StringIO(), io.StringIO()
                signal.alarm(PROBE_TIMEOUT)
                try:
                    with redirect_stdout(out_buf), redirect_stderr(err_buf):
                        code = execute(args)
                    assert not calls, f"command/network spies fired: {calls}"
                except BaseException:
                    traceback.print_exc(file=err_buf)
                    code = 1
                finally:
                    signal.alarm(0)
                results.append({"returncode": code, "stdout": out_buf.getvalue(),
                                "stderr": err_buf.getvalue()})
        print(json.dumps(results))
        return 0
    # Module, worker and error batches keep one pre-imported parent and fork a fresh child per
    # case so every invocation gets isolated globals, env, audit hook and its own alarm.
    gc.freeze()
    print(json.dumps([_run_forked(lambda a=args: run_isolated(a)) for args in cases]))
    return 0


class CommandHelp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = cls.enterClassContext(tempfile.TemporaryDirectory(
            prefix=".ak-test-command-help-", dir=SHM))
        cls.base = Path(base).resolve()
        exec_root = _exec_root()
        if exec_root == SHM and SHM is not None:
            cls.exec_base = cls.base
        else:
            cls.exec_base = Path(cls.enterClassContext(tempfile.TemporaryDirectory(
                prefix=".ak-test-command-help-exec-", dir=exec_root))).resolve()
        cls.binaries = cls.exec_base / "bin"
        cls.binaries.mkdir()
        # Defense in depth: no tool name can reach a real service, model, or tmux server.
        spy = f'''#!{sys.executable}
import os, pathlib, sys
name = pathlib.Path(sys.argv[0]).name
if name == "tmux":
    assert sys.argv[1:3] == ["-L", "agentkit-test"]
with pathlib.Path(os.environ["HELP_FIXTURE"], "command-spy").open("a") as fh:
    fh.write(repr(sys.argv) + "\\n")
sys.exit(91)
'''
        for name in ("tmux", "gh", "git", "bwrap", "ssh", "scp", "curl", "wget", "systemctl", "sudo",
                     "ps", "pgrep", "npx", "npm", "claude", "codex", "muse", "launchctl"):
            path = cls.binaries / name
            path.write_text(spy)
            path.chmod(0o755)
        cls.adapters = cls.exec_base / "adapters"
        cls.adapters.mkdir()
        cls.cfg = tomllib.loads((REPO / "config.default.toml").read_text())
        adapter = f'''#!{sys.executable}
import json, os, pathlib, sys
assert sys.argv[1] == "run"
out = pathlib.Path(sys.argv[6])
assert out.is_relative_to(pathlib.Path(os.environ["HELP_FIXTURE"]))
(out / "adapter.json").write_text(json.dumps(sys.argv[1:]))
(out / "final.md").write_text("offline turn")
(out / "session_id").write_text("fixture-session")
sys.exit(int(os.environ.get("HELP_WORKER_EXIT", "0")))
'''
        for harness in {entry["harness"] for entry in cls.cfg["models"].values()}:
            path = cls.adapters / f"{harness}.sh"
            path.write_text(adapter)
            path.chmod(0o755)
        cls.pycache = cls.base / "pycache"
        cls.pycache.mkdir()
        # Probes may not write bytecode, so pre-compile once into SHM (and in the main
        # process so idle-priority CPU wait here counts toward the watchdog credit).
        previous = sys.pycache_prefix
        sys.pycache_prefix = str(cls.pycache)
        try:
            compileall.compile_dir(REPO / "agentkit", quiet=2)
        finally:
            sys.pycache_prefix = previous
        cls.server = cls.enterClassContext(subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--probe"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, cwd=cls.base, env={
                "HOME": str(cls.base), "TMPDIR": str(cls.base),
                "PATH": f"{cls.binaries}:/usr/bin:/bin",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONPYCACHEPREFIX": str(cls.pycache),
            }, text=True))

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="case-", dir=self.base))
        self.root = Path(tmp).resolve()
        sockets = self.root / "sockets"
        sockets.mkdir(mode=0o700)
        self.env = {
            "HOME": str(self.root), "TMPDIR": str(self.root), "HELP_FIXTURE": str(self.root),
            "PATH": f"{self.binaries}:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPYCACHEPREFIX": str(self.pycache),
            "XDG_CONFIG_HOME": str(self.root / ".config"),
            "AGENTKIT_TMUX_SOCKET": "agentkit-test", "TMUX_TMPDIR": str(sockets),
            "AGENTKIT_ADAPTER_DIR": str(self.adapters), "AGENTKIT_DISCORD_WEBHOOK": "off",
        }

    def cli(self, args, mode="help", env=None, **kwargs):
        print(json.dumps({"args": args, "mode": mode, "env": {**self.env, **(env or {})}, **kwargs}),
              file=self.server.stdin, flush=True)
        result = subprocess.CompletedProcess(args, **json.loads(self.server.stdout.readline()))
        self.assertFalse((self.root / "command-spy").exists(), result.stderr)
        return result

    def cli_batch(self, cases, mode="help", env=None, **kwargs):
        print(json.dumps({"cases": cases, "mode": mode, "env": {**self.env, **(env or {})}, **kwargs}),
              file=self.server.stdin, flush=True)
        reply = json.loads(self.server.stdout.readline())
        self.assertFalse((self.root / "command-spy").exists(), reply["stderr"])
        self.assertEqual(reply["returncode"], 0, reply["stderr"])
        self.assertEqual(reply["stderr"], "")
        return [subprocess.CompletedProcess(args, **item)
                for args, item in zip(cases, json.loads(reply["stdout"]), strict=True)]

    def assert_help(self, result, usage, flags):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        if usage == "usage: ak [":
            self.assertTrue(result.stdout.startswith(usage), result.stdout)
        else:
            # every command's own help starts with its one-line purpose, then
            # its usage as before
            purpose, _, rest = result.stdout.partition("\n\n")
            self.assertTrue(purpose.strip() and "\n" not in purpose, result.stdout)
            self.assertTrue(rest.startswith(usage), result.stdout)
        self.assertRegex(result.stdout, r"(?m)^Example: ak(?: |$)")
        if flags is not None:
            # the usage block carries the flags: the purpose line and the prose
            # around it neither add nor hide one
            parts = result.stdout.split("\n\n")
            syntax = parts[1] if usage != "usage: ak [" and len(parts) > 1 else parts[0]
            self.assertEqual(set(re.findall(r"--[a-z-]+", syntax)), flags)
        return result.stdout

    def test_fixture_and_bytecode_stay_off_checkout(self):
        if SHM is not None:
            memory = Path(SHM).stat().st_dev
            self.assertEqual(self.root.stat().st_dev, memory)
            self.assertEqual(self.pycache.stat().st_dev, memory)
            self.assertFalse(self.root.is_relative_to(REPO))
            self.assertFalse(self.pycache.is_relative_to(REPO))
        elif not Path(tempfile.gettempdir()).resolve().is_relative_to(REPO):
            self.assertFalse(self.root.is_relative_to(REPO))
            self.assertFalse(self.pycache.is_relative_to(REPO))
        for path in self.adapters.iterdir():
            self.assertTrue(os.access(path, os.X_OK), f"{path} must be executable")
        if hasattr(os, "ST_NOEXEC"):
            real_statvfs = os.statvfs

            def noexec_shm(path):
                res = real_statvfs(path)
                if path == "/dev/shm":
                    return type("VFS", (), {"f_flag": res.f_flag | os.ST_NOEXEC})()
                return res

            with patch.object(os, "statvfs", side_effect=noexec_shm):
                self.assertNotEqual(_exec_root(["/dev/shm", tempfile.gettempdir(), str(REPO)]),
                                    "/dev/shm")

    def test_public_help_matrix_before_any_operational_work(self):
        items = [(command, tail, usage, flags)
                 for command, usage, extra, flags in MATRIX
                 for flag in ("-h", "--help")
                 for tail in ([flag], [*extra, flag], [flag, *extra])]
        before = sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*"))
        self.assertFalse((self.root / ".agentkit").exists())
        results = self.cli_batch([[*command.split(), *tail] for command, tail, *_ in items])
        self.assertEqual(sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*")), before)
        for (command, tail, usage, flags), result in zip(items, results, strict=True):
            with self.subTest(command=command, tail=tail):
                self.assert_help(result, usage, flags)

    def test_module_entries_share_the_same_early_help(self):
        groups = {}
        for command, usage, extra, flags in MATRIX:
            if not command:
                continue
            name = MODULE_NAMES.get(command.split()[0], command.split()[0])
            for flag in ("-h", "--help"):
                groups.setdefault(name, []).append((command, flag, [*command.split(), *extra, flag],
                                                    usage, flags))
        for items in groups.values():
            before = sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*"))
            self.assertFalse((self.root / ".agentkit").exists())
            results = self.cli_batch([args for _, _, args, *_ in items], mode="module")
            self.assertEqual(sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*")), before)
            for (command, flag, _, usage, flags), result in zip(items, results, strict=True):
                with self.subTest(command=command, flag=flag):
                    self.assert_help(result, usage, flags)

    def test_all_public_commands_are_in_the_matrix(self):
        entry = runpy.run_path(str(REPO / "bin/ak"))
        public = {command for command, *_ in MATRIX if command and " " not in command}
        self.assertEqual(public, set(entry["SUBS"]))

    def test_notify_documented_variants_match_parsing(self):
        expected = [
            (["needs", "Question?"], "shaped", ["needs", "Question?"],
             {"session": None, "dry_run": False}),
            (["needs", "Question?", "--session", "seat", "--dry-run"], "shaped",
             ["needs", "Question?"], {"session": "seat", "dry_run": True}),
            (["--check"], "check", [], {}),
        ]
        for args, call, parsed, kwargs in expected:
            with self.subTest(args=args):
                result = self.cli(["notify", *args], mode="notify")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout),
                                 {"call": call, "args": parsed, "kwargs": kwargs})
        # The actual notify examples printed by every help variant must also parse.
        for command in ("notify", "notify needs"):
            text = self.cli([*command.split(), "--help"]).stdout
            example = next(line.removeprefix("Example: ") for line in text.splitlines()
                           if line.startswith("Example: "))
            result = self.cli(shlex.split(example)[1:], mode="notify")
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / ".agentkit").exists())

    def test_all_documented_worker_roles_reach_only_fake_adapters(self):
        from agentkit import worker
        text = self.cli(["worker", "--help"]).stdout
        roles = re.search(r"\[--role ([^\]]+)\]", text)[1].split("|")
        self.assertEqual(set(roles), set(worker.PREAMBLES))
        task = self.root / "task.md"
        task.write_text("Offline task body")
        model = next(iter(self.cfg["models"]))
        entry = self.cfg["models"][model]
        role_cases = [["worker", "--role", role, model, str(task), "--out", str(self.root / role),
                       "--workspace", str(self.root), "--session", "resume-me"] for role in roles]
        for role, result in zip(roles, self.cli_batch(role_cases, mode="worker"), strict=True):
            with self.subTest(role=role):
                out = self.root / role
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), str(out / "final.md"))
                self.assertEqual(json.loads((out / "adapter.json").read_text()),
                                 ["run", entry["model"], entry["effort"], str(self.root),
                                  str(out / "prompt.md"), str(out), "resume-me"])
                self.assertEqual((out / "prompt.md").read_text(),
                                 worker.PREAMBLES[role].format(workspace=self.root) + "\n\nOffline task body")
        result = self.cli(["worker", model, str(task)], mode="worker", env={"HELP_WORKER_EXIT": "7"})
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertIn("exited 7", result.stderr)
        for args in (["worker"], ["worker", "--bogus"]):
            error = self.cli(args, mode="error")
            self.assertEqual(error.returncode, 2)
            self.assertEqual(re.search(r"\[--role ([^\]]+)\]", error.stderr)[1].split("|"), roles)

    def test_worker_audit_still_blocks_commands_outside_the_box(self):
        task = self.root / "task.md"
        task.write_text("Offline task body")
        model = next(iter(self.cfg["models"]))
        for command in (["git", "config", "--get-regexp", r"^credential(\..*)?\.helper$"],
                        ["git", "status"], ["bwrap", "--", "true"]):
            with self.subTest(command=command):
                result = self.cli(["worker", model, str(task), "--workspace", str(self.root)],
                                  mode="worker", extra_command=command)
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertIn("operational work: subprocess.Popen", result.stderr)

    def test_non_help_errors_keep_their_exit_codes(self):
        cases = [
            (["bogus"], "unknown subcommand"),
            (["preview"], "unknown subcommand 'preview'"),
            (["usage", "--bogus"], "usage: ak usage"),
            (["worker", "--out"], "--out needs a value"),
            (["worker", "MODEL", "missing", "--role", "bogus"], "--role must be one of"),
            (["worker", "MODEL", "missing"], "no such task file"),
            (["run"], "usage: ak run"),
            (["run", "--exec"], "--exec needs a value"),
            (["run", "missing.md", "--rounds", "0"], "--rounds must be a positive integer"),
            (["run", "missing.md", "--rounds", "5"], "--rounds 5 is over the budget: 3 rounds"),
            (["run", "--review-pr", "bad"], "--review-pr needs a GitHub PR URL"),
            (["run", "status", "MISSING"], "no such run"),
            (["run", "status", "--bogus"], "usage: ak run status"),
            (["run", "resume", "MISSING"], "no resumable run"),
            (["run", "resume", "MISSING", "--rounds", "0"], "usage: ak run resume"),
            (["run", "resume", "MISSING", "--rounds", "5"], "--rounds 5 is over the budget"),
            (["run", "merge", "MISSING"], "merge requires a finished PASS"),
            (["run", "clean", "MISSING"], "no such run"),
            (["run", "gc", "--bogus"], "usage: ak run gc"),
            (["orch", "--model"], "--model needs a model name"),
            (["orch", "list", "extra"], "usage: ak orch list"),
            (["orch", "why"], "usage: ak orch why"),
            (["orch", "why", "a", "b"], "usage: ak orch why"),
            (["orch", "stop"], "usage: ak orch stop"),
            (["orch", "rename"], "usage: ak orch rename"),
            (["notify"], "usage: ak notify"),
            (["notify", "needs", "Question?", "--file", "missing"], "was removed"),
            (["notify", "done", "Summary"], "usage: ak notify needs"),
            (["notify", "needs", "Question?", "--session"], "--session needs a session name"),
            (["notify", "message", "--file"], "usage: ak notify"),
            (["notify", "message", "--dry-run"], "usage: ak notify"),
            (["notify", "message", "--session", "seat"], "usage: ak notify"),
            (["update", "--bogus"], "usage: ak update"),
            (["watch", "--bogus"], "usage: ak watch"),
            (["attach", "--bogus"], "usage: ak"),
            (["fetch"], "usage: ak fetch"),
            (["fetch", "--serve", "extra"], "usage: ak fetch"),
            (["browser"], "usage: ak browser"),
            (["browser", "bogus"], "unknown command"),
        ]
        cases += [(["browser", command, "extra"], "takes no arguments")
                  for command in ("status", "login", "mcp-register", "install")]
        results = self.cli_batch([args for args, _ in cases], mode="error")
        for (args, message), result in zip(cases, results, strict=True):
            with self.subTest(args=args):
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(message, result.stdout + result.stderr)
                self.assertNotIn("Traceback", result.stderr)
        for webhook, code in (("", 2), ("bad-url", 1)):
            result = self.cli(["notify", "--check"], mode="error",
                              env={"AGENTKIT_DISCORD_WEBHOOK": webhook})
            self.assertEqual(result.returncode, code, result.stderr)
        for status, code in ((200, 0), (403, 1)):
            result = self.cli(["notify", "--check"], mode="check", status=status,
                              env={"AGENTKIT_DISCORD_WEBHOOK": "https://example.invalid/hook"})
            self.assertEqual(result.returncode, code, result.stderr)

    def test_process_inspection_stays_blocked_but_for_the_mark_s_own_start(self):
        result = self.cli([], mode="read", path="/proc/self/stat")
        self.assertEqual(result.returncode, 0, result.stderr)
        for path in ("/proc/self/status", "/proc/self/environ", "/proc/thread-self/stat",
                     "/proc/self/root/proc/self/stat", "/proc/1/stat"):
            with self.subTest(path=path):
                result = self.cli([], mode="read", path=path)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("operational work: process inspection", result.stderr)

    def test_fetch_literal_help_filename_after_separator(self):
        path = self.root / "--help"
        path.write_text("a local file")
        result = self.cli(["fetch", "--", "--help"], mode="error")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(path))


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe"]:
        serve()
    unittest.main()
