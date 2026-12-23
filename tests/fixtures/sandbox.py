"""A throwaway ak HOME for tests that drive ak in-process.

`Sandbox` gives each test its own HOME with ak's state directories, a fixed clock for the menu
(`time.time()` reads 10000), no real seats and fake host readings; `menu_input` scripts the
menu's reads.  Tests import it as `from fixtures.sandbox import Sandbox`.

A hook run as a subprocess stamps the real clock into `$HOME/.agentkit/state`: copy its record
across and compare against its own stamps.  A test asserting a glyph the menu draws (│ ▶ ✓)
pins `LANG` and `LC_ALL` to `C.UTF-8`: under LANG=C the menu draws ASCII, and the landing suite
runs in the caller's locale.
"""

from contextlib import ExitStack, contextmanager, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from agentkit import box, host, config, gc, menu, orch, terminal, watch
from agentkit import record as run_record
from fixtures import meters
from fixtures.hand_in import records


@contextmanager
def _passwd(home):
    with tempfile.NamedTemporaryFile(dir=home, prefix="passwd-", mode="w") as passwd:
        passwd.write(f"acme:x:{os.getuid()}:{os.getgid()}:Fixture:{home}:/bin/sh\n")
        passwd.flush()
        yield passwd.name


@contextmanager
def account_home(home, *, places=()):
    """Give boxes a temporary passwd home and declared writable fixture state."""
    command = box.command

    @contextmanager
    def boxed(*args, **kwargs):
        kwargs["places"] = (*kwargs.get("places", ()), *places)
        with command(*args, **kwargs) as (argv, env, spawn):
            at = argv.index("--")
            argv[at:at] = ["--ro-bind", passwd, "/etc/passwd"]
            yield argv, env, spawn

    with _passwd(home) as passwd, \
            patch.object(box.pwd, "getpwuid", return_value=box.pwd.struct_passwd(
                ("acme", "x", os.getuid(), os.getgid(), "Fixture", str(home), "/bin/sh"))), \
            patch.object(box, "command", boxed):
        yield


def in_account_home(argv, home, **kwargs):
    """Subprocesses need the same temporary account home, through their own passwd file."""
    # Their temporary files go where the caller's do: were the checkout the only place they may
    # write, Python's tempfile would fall back to the working directory, the checkout.
    temp = tempfile.gettempdir()
    with _passwd(home) as passwd:
        return subprocess.run(["bwrap", "--unshare-user", "--ro-bind", "/", "/",
                               "--dev", "/dev", "--proc", "/proc",
                               "--bind", str(REPO), str(REPO), "--bind", temp, temp,
                               "--ro-bind", passwd, "/etc/passwd", "--", *argv], **kwargs)


@contextmanager
def parses():
    """The runs whose run.json is parsed meanwhile, by name, in the order parsed."""
    original, names = Path.open, []

    def opening(path, mode="r", *args, **kwargs):
        if path.name == "run.json" and "r" in mode:
            names.append(path.parent.name)
        return original(path, mode, *args, **kwargs)

    with patch.object(Path, "open", opening):
        yield names


@contextmanager
def menu_input(*, wait=None, **read_kw):
    """Scripted reads also answer waits; a silent open stdin must never strand the menu."""
    def read_key(prompt, *_args, **_kw):
        return menu.read(prompt, "")

    # A probe thread could call usage.collect after the test's mocks have gone.
    with patch.object(menu, "read", **read_kw) as read, \
            patch.object(menu, "wait_key", side_effect=wait if wait is not None else read_key), \
            patch.object(menu.Live, "probe", return_value=False):
        yield read


class Sandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-sandbox-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # the machine's `agentkit-test` server is every test's at once: a session another holds
        # there refuses its name to this one. A socket's path must fit in 104 bytes.
        sockets = tempfile.TemporaryDirectory(prefix="akt-", dir="/tmp")
        self.addCleanup(sockets.cleanup)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(account_home(self.root))
        # a menu leaves its reads, looks and maintenance going: they end before this HOME goes
        threads = set(threading.enumerate())

        def settle():
            for thread in set(threading.enumerate()) - threads:
                # enumerate includes threads whose start() is still waiting for bootstrap.
                self.assertTrue(thread._started.wait(15), f"{thread.name} did not start")
                thread.join(15)

        self.addCleanup(settle)
        self.stack.enter_context(patch.dict(os.environ, {"HOME": str(self.root),
                                 "NO_COLOR": "1", "AGENTKIT_TMUX_SOCKET": "agentkit-test",
                                 "TMUX_TMPDIR": sockets.name,
                                 # this HOME's OpenCode config, never the caller's: mimo is payg
                                 "OPENCODE_CONFIG_DIR": str(self.root / ".config/opencode"),
                                 # picks as marked, never by the minute a run's id holds
                                 "AK_PICK_DRAW": ""}))
        # the owner's commands, never those of the seat the suite happens to be started in
        os.environ.pop(config.SESSION_ENV, None)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        # no live harness listing in a throwaway HOME: a background `_keep` child outlives
        # `catalog_now`'s short wait and races `tmp.cleanup()` on `STATE/listings/`
        self.stack.enter_context(patch.dict(config._ASKED, clear=True))
        self.stack.enter_context(patch.object(config, "_ask", return_value=None))
        # no detached tick child in an in-process test's throwaway HOME
        self.stack.enter_context(patch.object(watch, "start_tick"))
        self.stack.enter_context(patch.object(orch, "sessions", return_value=[]))
        self.stack.enter_context(patch.object(terminal, "height", return_value=24))
        self.stack.enter_context(patch.object(menu.time, "time", return_value=10000))
        self.stack.enter_context(patch.object(host, "host_readings", return_value={
            "free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
            "unit_memory_current_mb": 100, "unit_memory_high_mb": 1000}))
        self.cfg = config.load()
        config.ensure_dirs()
        system_tmp = self.root / "system-tmp"
        system_tmp.mkdir(exist_ok=True)
        self.stack.enter_context(patch.object(gc, "TMP_BASE", system_tmp))
        self.stack.enter_context(patch.object(gc, "VAR_TMP_BASE", system_tmp))

    def metered(self, *accounts):
        """A reading of every provider, and of its `accounts`, for the usage grid to draw."""
        meters.read(config.STATE, self.cfg["providers"], accounts)

    def x_from_a_pipe(self, seats, *answers, stop=None):
        """`x` read from a pipe in the popup over the first of `seats`, answered with `answers`,
        then the menu left: its reads and `menu.stop_behind`, a mock doing `stop` in place of the
        stop's own process (`teardown`), which would see none of a test's patches."""
        with patch.object(orch, "listing", return_value=[dict(seat) for seat in seats]), \
                patch.object(orch, "job_notices", return_value=[]), \
                patch.object(menu, "draw", return_value=(0, 1)), \
                patch.object(menu, "stop_behind", side_effect=stop) as stopped, \
                patch.object(config, "current_session", return_value=seats[0]["name"]), \
                menu_input(side_effect=["x", *answers, ""]) as read, \
                redirect_stdout(io.StringIO()):
            menu.loop(self.cfg, overlay=True)
        return read, stopped

    def ended(self, name, owner="gone-seat", **extra):
        directory = config.RUNS / name
        directory.mkdir()
        state = {"run_id": name, "title": f"Finished {name}", "state": "pass",
                 "verdict": "PASS", "launched_session": owner, "reported": False,
                 "executor": "opus", "reviewer": "astra",
                 "review": {"executor": "opus", "reviewer": "astra", "returncode": 0,
                            "executor_provider": config.model(self.cfg, "opus")["provider"],
                            "reviewer_provider": config.model(self.cfg, "astra")["provider"],
                            "verdict": "PASS", "done_when": True},
                 "finished_at": 9990, **extra}
        if "findings" in extra and "review_records" not in extra:
            state["review_records"] = records(extra["findings"])
        run_record.save_state(directory, state)
        return directory

    def rollout(self, filename, cwd, stamp, sid="thread", **extra):
        root = self.root / ".codex/sessions/2026/09/10"
        root.mkdir(parents=True, exist_ok=True)
        path = root / f"rollout-{filename}.jsonl"
        path.write_text(json.dumps({"type": "session_meta", "payload": {
            "cwd": str(cwd), "timestamp": stamp, "id": sid, **extra}}) + "\n")
        return path
