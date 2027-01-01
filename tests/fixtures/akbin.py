"""Run an ak program from outside, the way a person, a model or a harness does.

The answer key's tests (tests/test_key_*.py) judge ak only by its exit code, what it prints and
what it writes, so one test holds whichever build `AK_BIN` names: this checkout's `bin/ak` when
unset, and a relative name is read from the checkout.  Nothing here imports agentkit.

`Home` is a throwaway HOME for the program, with the shipped `config.default.toml` as its config.
The program sees an environment built from nothing, never the caller's: no `AK_*`, `AGENTKIT_*`,
tmux or harness variable reaches it, so it is nobody's seat or run and can find no login, no user
systemd manager and no repository above its HOME; notifications go nowhere; and `home.bin` leads
PATH.  There a fake of each host tool in `REFUSED` logs its call and refuses it, so no test
reaches GitHub, the live host, the owner's units or a harness unless it puts a fake of its own
there with `home.fake`.  `tmux` is the real one, held to a socket directory of this Home's own:
judge it by its state through `home.tmux`, never by the commands ak sent it, which another build
may send another way.

    from fixtures.akbin import Home
    with Home() as home:
        done = home.ak("run", "-h")
        assert done.code == 0, done.err

`home.tick()` runs one `ak watch` in a box (`boxable()` says whether bubblewrap can build
one here) and waits out what it detached there, so nothing of it outlives the test.
A test whose ticks run another copy of the program, or act on processes it started, which that
box cannot see, ends with `rerun_boxed()` before `unittest.main()`: the whole file then runs in
one such box, `BOXED`.
"""

from collections import namedtuple
import fcntl
import functools
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from string import Template
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parents[2]
_NAMED = Path(os.environ.get("AK_BIN") or "bin/ak")
AK = str(_NAMED if _NAMED.is_absolute() else REPO / _NAMED)
SOCKET = "agentkit-test"    # the tmux server ak's seats are on in every Home
# Only the system's own directories: the caller's PATH may lead to ak's tmux shim or a harness.
SYSTEM = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin")
REAL_TMUX = shutil.which("tmux", path=os.pathsep.join(SYSTEM))

# GitHub, the live host, the owner's units and crontab, desktop notices, the network, the
# owner's Tailscale network and each harness's own login.
REFUSED = ("gh", "ssh", "curl", "systemctl", "systemd-run", "loginctl", "journalctl", "crontab",
           "notify-send", "tailscale", "claude", "codex", "muse", "grok", "opencode", "agy")

Done = namedtuple("Done", "code out err")


def shipped_rules():
    """ak's rules in the checkout the program is in, as a Home that sets no number of its own
    is handed them: bin/ak's is one directory up."""
    written = next(found for found in (folder / "orchestrator.md" for folder in Path(AK).resolve().parents)
                   if found.is_file()).read_text()
    return Template(written).safe_substitute(
        Review_rounds="Three", s="s", max_checks=3,
        executor_size="at most 300 added lines with its tests; ak refuses more with `split it`",
        orchestrator_size="you build at most 50 added lines; anything bigger you write as a task "
                          "and an executor builds it while you write the next. "
                          "ak refuses your own PR above 50 lines")


# cron's line: a tick's two streams appended to its log, the program as $0
CRON = '"$0" watch "$@" >>"$HOME/.agentkit/tmp/watch.log" 2>&1'

# ak's collection sweeps /tmp: a /tmp of the box's own keeps the host's out of its reach.
_FILES = ("bwrap", "--dev-bind", "/", "/", "--tmpfs", "/tmp")
# A tick's box (`Home.tick`), where it runs this file's `_last`.
_PID_BOX = (*_FILES, "--unshare-pid", "--proc", "/proc")
_BOX = (*_PID_BOX, "--unshare-net")


@functools.cache
def _boxable(box):
    # The piece's shared marker speaks for the tick's box alone: a host may build only `_FILES`.
    mark = os.environ.get("AKBIN_BOXABLE_FILE") if box == _BOX else None
    if mark and Path(mark).is_file():
        return True
    # No short wall-clock cap: on a CPU-starved host `bwrap` can wait past a minute while the
    # test runner's own bound still allows the file to finish.
    ok = bool(shutil.which("bwrap")) and subprocess.run(
        [*box, "--", "true"], capture_output=True).returncode == 0
    if ok and mark:
        try:
            Path(mark).touch()
        except OSError:
            pass
    return ok


def boxable(box=_BOX):
    """Whether bubblewrap can build `box` here, `home.tick()`'s unless named.  A test that only
    ever boxes with `boxed=True` names `_FILES`: a loaded host can take over a minute to make the
    network namespace it never enters."""
    return _boxable(tuple(box))


boxable.cache_clear = _boxable.cache_clear


def _binds(*paths):
    """What keeps those of `paths` under /tmp or /var/tmp in the box, whose own /tmp, or
    /var/tmp a test gives it, hides the host's."""
    return [arg for path in sorted(map(str, paths), key=len)
            if Path(path).is_relative_to("/tmp") or Path(path).is_relative_to("/var/tmp")
            for arg in ("--bind", path, path)]


BOXED = "AKBIN_BOXED" in os.environ


def rerun_boxed():
    """Run this test file in one tick box, every Home and ak of it inside, and exit with its
    status; inside one, or where bwrap cannot build one, return."""
    if BOXED or not shutil.which("bwrap"):
        return
    # The launch is its own probe: a box built only to ask waits a second time for the host's
    # network lock, which a busy host holds for over a minute.
    with tempfile.TemporaryFile() as status:
        code = subprocess.call(
            [*_BOX, *_binds(REPO, Path(AK).resolve().parent), "--json-status-fd",
             str(status.fileno()), "--setenv", "AKBIN_BOXED", "1", "--", sys.executable,
             os.path.abspath(sys.argv[0]), *sys.argv[1:]], pass_fds=[status.fileno()])
        status.seek(0)
        # bwrap exits 1 for a box it cannot build, and names an exit code only for what it ran
        if code == 1 and b'"exit-code"' not in status.read():
            return
    sys.exit(code)


def rerun_on_tmpfs(at=None):
    """Run this test file again with TMPDIR a tmpfs on a fresh directory in `at`, the caller's
    TMPDIR unless named, and exit with its status. Return the mount for fixtures that name
    their own parent directory, or the original parent where bwrap cannot build one.

    A turn's warm Go cache overlays onto its out dir, which the kernel refuses on another overlay,
    as a container's root filesystem is. The tmpfs covers that directory alone, with no checkout
    bind over it, so a test's files stay where it would keep them without one."""
    if "AKBIN_TMPFS" in os.environ:
        return Path(tempfile.gettempdir())
    if not boxable():
        return at
    with tempfile.TemporaryDirectory(prefix=".ak-test-tmpfs-", dir=at) as tmp:
        mount = str(Path(tmp).resolve())
        sys.exit(subprocess.call(["bwrap", "--dev-bind", "/", "/", "--tmpfs", mount,
                                  "--setenv", "TMPDIR", mount, "--setenv", "AKBIN_TMPFS", "1",
                                  "--", sys.executable, os.path.abspath(sys.argv[0]),
                                  *sys.argv[1:]]))


def owner(pid):
    """The process identity `ak run` records for itself: the boot, and the process's start."""
    stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    btime = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                 if line.startswith("btime "))
    ticks = int(stat[19])
    return {"pid": pid, "process_identity": {
        "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(), "ticks": ticks,
        "started_at": btime + ticks / os.sysconf("SC_CLK_TCK")}}


LOG = "#!/bin/sh\n{python} -c 'import json, sys; print(json.dumps(sys.argv[1:]))' \"$@\" >>{log}\n"
REFUSE = LOG + 'echo "{name}: not scripted in this test" >&2\nexit 1\n'
# A socket path could name any server on the machine, as could a socket name holding a slash
# (`-L ../../tmux-1000/agentkit` walks out of TMUX_TMPDIR), and TMUX or TMUX_PANE the caller's
# own.  The one path let through is the Home's own server's, as tmux gives it to a seat's pane
# (in TMUX, up to its first comma), matched as a string: no spelling of a path is judged by where
# it leads.  Its flags are read as tmux's getopt reads them: bundled, a value attached or in the
# next word.
TMUX = LOG + """refuse() {{ echo "tmux: a test's tmux takes no socket path but its own" >&2; exit 2; }}
value() {{
  case $1 in
    L) case $2 in */*) refuse ;; esac ;;
    S) [ "$2" = {own} ] || refuse ;;
  esac
}}
want=
for a do
  if [ -n "$want" ]; then value "$want" "$a"; want=; continue; fi
  case $a in --|-|[!-]*) break ;; esac
  flags=${{a#-}}
  while [ -n "$flags" ]; do
    flag=${{flags%"${{flags#?}}"}}; flags=${{flags#?}}
    case $flag in
      [cfLST]) if [ -n "$flags" ]; then value "$flag" "$flags"; else want=$flag; fi; break ;;
    esac
  done
done
case ${{TMUX-}} in {own},*) ;; *) unset TMUX TMUX_PANE ;; esac
export TMUX_TMPDIR={tmpdir}
exec {real} "$@"
"""


class Home:
    """A throwaway HOME the program runs in; `close` (or leaving `with`), or else the death of
    the process that made it, ends every process it left and removes it.  `tmux_log=True` keeps
    a log of the program's tmux calls (`calls`), each of which then starts a Python: a tick makes
    about a hundred, which a loaded host takes past `tick`'s bound.  `at` is where its commands
    find its root, if not where it is: on a machine of tests/fixtures/twohomes.py, at the path
    every machine's is at.  Its root is made in `at`, so that a machine's commands, finding theirs
    there, find no other, and `at` goes, with what else it holds, with the last of them."""

    program = AK    # what `ak`, `tick` and `spawn` run: a machine's is its install's

    def __init__(self, tmux_log=False, at=None, *, outside_tmp=False):
        # Plan checks get private temp directories. Keep the fixture's PATH and HOME visible.
        if outside_tmp:
            self.root = Path(tempfile.mkdtemp(prefix=".ak-test-home-", dir=REPO))
        else:
            self.root = Path(tempfile.mkdtemp(prefix="akbin-", dir=at)).resolve()
        self.at = Path(at or self.root)
        self.path = self.root / "home"
        self.bin = self.root / "bin"
        # A socket's path must fit in 104 bytes, and TMPDIR may be deep inside a checkout.
        self.tmux_dir = Path(tempfile.mkdtemp(prefix="akt-", dir="/tmp")).resolve()
        # The Home's lifeline: only this process holds the pipe on the reaper's stdin, not even
        # a process it forks, so the reaper reads its end once this process dies, however it
        # died, and does `close`'s work.  A shell waits, holding this file open, and Python runs
        # it only then, though the checkout be gone by then.  It holds neither of this process's
        # outputs, which a runner reads to their end, and no group of this process kills it.
        with open(__file__, "rb") as opened:
            # past the standard streams, which the reaper's own replace
            script = fcntl.fcntl(opened, fcntl.F_DUPFD_CLOEXEC, 3)
        try:
            self._reaper = subprocess.Popen(
                ["/bin/sh", "-c", 'read _ || exec "$@"', "sh", sys.executable, "-I",
                 f"/dev/fd/{script}", "reap", self.root, self.tmux_dir, self.at],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, pass_fds=[script])
        finally:
            os.close(script)
        os.register_at_fork(after_in_child=self._reaper.stdin.close)
        self._spawned = []
        for directory in (self.path / ".agentkit" / "state", self.bin, self.root / "tmp",
                          self.root / "run", self.root / "logs"):
            directory.mkdir(parents=True)
        self.root.joinpath("run").chmod(0o700)
        shutil.copy(REPO / "config.default.toml", self.path / ".agentkit" / "config.toml")
        self.write(".gitconfig", "[user]\n\tname = acme\n\temail = acme@example.com\n"
                                 "[init]\n\tdefaultBranch = main\n")
        for name in REFUSED:
            self.refuse(name)
        if REAL_TMUX:
            tmux = TMUX if tmux_log else "#!/bin/sh\n" + TMUX.removeprefix(LOG)
            self.refuse("tmux", tmux, tmpdir=shlex.quote(str(self.tmux_dir)),
                        own=shlex.quote(str(self.tmux_dir / f"tmux-{os.getuid()}" / SOCKET)),
                        real=shlex.quote(REAL_TMUX))
        else:
            self.refuse("tmux")
        self.env = {
            "HOME": str(self.at / "home"),
            "PATH": os.pathsep.join([str(self.at / "bin"), str(Path(sys.executable).parent),
                                     *SYSTEM]),
            "USER": os.environ.get("USER", "acme"), "LOGNAME": os.environ.get("LOGNAME", "acme"),
            "SHELL": "/bin/sh", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TZ": "UTC",
            "TERM": "dumb", "NO_COLOR": "1", "TMPDIR": str(self.at / "tmp"),
            "TMUX_TMPDIR": str(self.tmux_dir), "AGENTKIT_TMUX_SOCKET": SOCKET,
            # an empty runtime directory: no user systemd manager or session bus to find
            "XDG_RUNTIME_DIR": str(self.at / "run"),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
            "GIT_CEILING_DIRECTORIES": str(self.at),
            "AK_NOTIFY_SINK": "dry-run",
            # nobody's nested run, and no slot gate parking a launch behind the host's load
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0",
            # a pick takes the marks as marked, never by the minute a run's id holds
            "AK_PICK_DRAW": "",
            # no full-disk collection firing on the host's own disk fill
            "AGENTKIT_GC_DISK_PERCENT": "100",
        }

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def close(self):
        for proc in self._spawned:
            _end(proc)
        _clear(self.root, self.tmux_dir, self.at)
        _end(self._reaper)      # last: a close cut short leaves the rest to it

    def checkpoint(self, case):
        """Keep a stopped test world's files for each case to start from. A worktree
        names absolute paths, so put everything back at the very same paths."""
        self.saved = case.enterClassContext(tempfile.TemporaryDirectory())
        shutil.copytree(self.root, self.saved, symlinks=True, dirs_exist_ok=True)

    def restore(self):
        _clear(self.root, self.tmux_dir, self.at)
        self.tmux_dir.mkdir(mode=0o700)
        shutil.copytree(self.saved, self.root, symlinks=True)

    def log(self, name):
        return self.root / "logs" / f"{name}.log"

    def fake(self, name, script):
        """Put an executable `name` first on the program's PATH.

        Replaced by rename so a child already execing the old script never meets a half-written
        file or holds it open with ETXTBSY."""
        path = self.bin / name
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(fd, "w") as out:
                out.write(script)
            os.chmod(tmp, 0o755)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return path

    def refuse(self, name, script=REFUSE, **values):
        """Put a fake `name` first on the program's PATH that logs each call (`calls`) and
        refuses it, or else does what `script`, LOG's kind, does."""
        return self.fake(name, script.format(
            python=shlex.quote(sys.executable), name=name, **values,
            # where the commands that call it find it: a machine's, tests/fixtures/twohomes.py's
            log=shlex.quote(str(self.at / self.log(name).relative_to(self.root)))))

    def calls(self, name):
        """Each argv a logging fake was called with, oldest first."""
        try:
            return [json.loads(line) for line in self.log(name).read_text().splitlines()]
        except FileNotFoundError:
            return []

    def write(self, relative, data, *, ago=None):
        """Write a file under HOME, a dict or list as JSON; `ago` seconds back-dates it."""
        path = self.path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data, indent=1))
        if ago is not None:
            stamp = time.time() - ago
            os.utime(path, (stamp, stamp))
        return path

    def ticked(self, ago=60):
        """The watch.json of a tick that ended `ago` seconds back: without one, `ak doctor`
        calls the tick hung and exits 1."""
        ended = time.time() - ago
        return self.write(".agentkit/state/watch.json", {"tick": {
            "started_at": ended - 12.5, "ended_at": ended,
            "slowest": {"pass": "incoming prs", "seconds": 9.1}}})

    def metered(self, *providers, accounts=()):
        """A reading of each of `providers`, and of its `accounts`, for the usage grid to draw."""
        from fixtures import meters     # here, as the reaper runs this file without the fixtures
        meters.read(self.path / ".agentkit/state", providers, accounts)

    def tree(self):
        """Every file and directory under HOME, with each file's bytes: what a command left."""
        return {str(path.relative_to(self.path)): path.read_bytes() if path.is_file() else None
                for path in sorted(self.path.rglob("*"))}

    def ak(self, *args, boxed=False, **kwargs):
        """Run the program once; see `run`.  `boxed` gives it the /tmp of `box`."""
        return self.run(*(self.box() if boxed else ()), self.program, *args, **kwargs)

    def run(self, *argv, input=None, tty=False, env=None, cwd=None, timeout=120, keep=(),
            raw=False):
        """Run a command in this Home and wait for it.  `tty` puts a terminal on its stdin with
        `input` typed into it, as a person would.  `keep` are descriptors it, and whatever it
        starts, inherits.  `raw` keeps the bytes of its pipes, undecoded.  A hang fails the test,
        naming the command, and leaves nothing of it running."""
        typist = terminal = None
        if tty:
            typist, terminal = os.openpty()
            os.write(typist, (input or "").encode())
            input = None
        try:
            proc = self._popen(argv, env, cwd, stdin=terminal if tty else subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=not raw,
                               pass_fds=keep)
            try:
                out, err = proc.communicate(input, timeout=timeout)
            except subprocess.TimeoutExpired:
                _end(proc)
                raise AssertionError(f"still running after {timeout} s: "
                                     f"{shlex.join(map(str, argv))}") from None
        finally:
            for fd in (typist, terminal):
                if fd is not None:
                    os.close(fd)
        return Done(proc.returncode, out, err)

    def tick(self, env=None, box=(), cron=False, raw=False):
        """One `ak watch` on private loopback. A boxed file already has the sink there, so
        only an unboxed file needs a new network and a relay to the sink. Collection sweeps
        /tmp, so each tick gets one holding only this Home and the program.
        `box` adds bwrap's words to that box: a file of the test's
        bound over one of the machine's, say.  `cron` runs it by cron's line, `CRON`.  `raw`
        keeps the bytes it printed, undecoded."""
        def watch(sandbox, port="", way=""):
            # a run the tick resumes goes on in the box to its end: as long as an `ak run`
            return self.run(*self.box((*sandbox, *box)), sys.executable, "-I",
                            Path(__file__).resolve(), "tick", port, way,
                            *(("sh", "-c", CRON, self.program) if cron else
                              (self.program, "watch")), env=env, timeout=300, raw=raw)

        # Even in a boxed file, _last needs a private /proc to wait out the tick's children.
        if BOXED:
            return watch(_PID_BOX)
        named = self._env(env)
        sink = urlsplit(named.get("AK_NOTIFY_SINK", ""))
        port = sink.port if sink.hostname == "127.0.0.1" else None
        way = self.tmux_dir / "sink.sock"     # a socket's path must fit in 104 bytes
        listener = socket.create_server(str(way), family=socket.AF_UNIX)
        relay = _relay(listener, socket.AF_INET, ("127.0.0.1", port))
        try:
            return watch(_BOX, str(port or ""), str(way))
        finally:
            listener.shutdown(socket.SHUT_RDWR)     # wakes its `accept`, as `close` would not
            listener.close()
            relay.join()
            way.unlink()

    def box(self, box=_FILES):
        """bwrap's words putting a command in `box`, by default one whose /tmp holds only this
        Home and the program, on the host's network and processes so pages reach the test's
        sink and what it starts can outlive it; `boxable(_FILES)` says whether bwrap can here."""
        return [*box, *_binds(*{self.root, self.tmux_dir, REPO, Path(AK).resolve().parent}), "--"]

    def spawn(self, *args, env=None, cwd=None, boxed=False):
        """Start the program and leave it running, its output in `home.log(...)`; `close` ends
        it.  `boxed` gives it the /tmp of `box`."""
        name = f"spawn-{len(self._spawned) + 1}"
        with self.log(f"{name}.out").open("w") as out, self.log(f"{name}.err").open("w") as err:
            proc = self._popen([*(self.box() if boxed else ()), self.program, *args], env, cwd,
                               stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        self._spawned.append(proc)
        return proc

    def tmux(self, *args, server=SOCKET):
        """Ask one of this Home's tmux servers, ak's unless named, as the test and not as ak."""
        proc = subprocess.run([REAL_TMUX, "-L", server, *args], capture_output=True, text=True,
                              env=self._env(None), timeout=30)
        return Done(proc.returncode, proc.stdout, proc.stderr)

    def _popen(self, argv, env, cwd, **kwargs):
        """Start `argv` in a session of its own: in `cwd`, by default HOME, with this Home's
        environment and `env` over it.  Every command a Home runs starts here."""
        return subprocess.Popen(argv, cwd=cwd or self.path, env=self._env(env),
                                start_new_session=True, **kwargs)

    def _env(self, extra):
        """This Home's environment with `extra` over it; a None value removes the variable."""
        merged = {**self.env, **(extra or {})}
        return {key: value for key, value in merged.items() if value is not None}


class Manager:
    """The control socket a running `systemd --user` listens on, answering nothing."""

    def __init__(self, home):
        path = Path(home.env["XDG_RUNTIME_DIR"]) / "systemd" / "private"
        path.parent.mkdir()
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(str(path))
        self.listener.listen(64)
        self.thread = threading.Thread(target=self.serve)
        self.thread.start()

    def serve(self):
        while True:
            try:
                peer, _ = self.listener.accept()
            except OSError:
                return
            peer.close()

    def close(self):
        self.listener.shutdown(socket.SHUT_RDWR)    # wakes its accept, as a close does not
        self.thread.join()
        self.listener.close()


# Seconds a Home's cleanup waits for a process to end, or for an exec to finish: a host slower
# than that is stuck, and the cleanup goes on without it.
STUCK = 30


def _clear(root, tmux_dir, at):
    """End the tmux servers the Home at `root` started, and its strays, and remove it, and `at`,
    the folder its commands found it at, once that holds no other Home's root."""
    servers = Path(tmux_dir, f"tmux-{os.getuid()}")
    for socket in servers.iterdir() if servers.is_dir() else ():
        ask = [REAL_TMUX, "-S", str(socket)]
        pid = subprocess.run([*ask, "display-message", "-p", "#{pid}"], capture_output=True,
                             text=True, timeout=30).stdout.strip()
        subprocess.run([*ask, "kill-server"], capture_output=True, timeout=30)
        _wait_gone(int(pid) if pid.isdigit() else None)
    # what the program detached from them: a stray still writing would put the Home back.  All
    # die before any is waited for: a parent a running `run` reaps goes only once its children
    # let go of the pipes that `run` reads.
    strays = _strays(root, tmux_dir, at)
    for pid in strays:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    for pid in strays:
        _wait_gone(pid)
    shutil.rmtree(root, ignore_errors=True)
    shutil.rmtree(tmux_dir, ignore_errors=True)
    if not any(Path(at).glob("akbin-*")):     # the machines' origin with the last of them
        shutil.rmtree(at, ignore_errors=True)


def _strays(root, tmux_dir, at=None):
    """Processes still running in the Home at `root`: their environment names its home there as
    HOME, or `tmux_dir`, its own, as TMUX_TMPDIR, or they see `root` at `at`, where its commands
    find it.  Every machine of tests/fixtures/twohomes.py has its HOME at `at`, no machine's
    root, and only its own commands see its root there, whatever they drop from their
    environment.  Those caught in an exec are read again till it ends, for `STUCK` seconds in
    all: an exec stuck longer, the Home's or another's, would hold the cleanup up for good."""
    marks = {f"HOME={Path(root, 'home')}".encode(), f"TMUX_TMPDIR={tmux_dir}".encode()}
    try:     # a plain Home's root is where every process sees it, which marks none
        seen = os.stat(root) if at and Path(at) != Path(root) else None
    except FileNotFoundError:     # removed already: no process to tell by it
        seen = None
    found, entries, deadline = [], Path("/proc").glob("[0-9]*"), time.monotonic() + STUCK
    while True:
        execing = []
        for entry in entries:
            try:
                env = _environ(entry)
            except OSError:      # gone meanwhile, or not ours to read
                continue
            if env is None:
                execing.append(entry)
            elif marks.intersection(env.split(b"\0")) or seen and _sees(entry, at, seen):
                found.append(int(entry.name))
        if not execing or time.monotonic() >= deadline:
            return found
        entries = execing
        time.sleep(0.001)


def _sees(entry, at, seen):
    """Whether the process at `entry` sees at `at` the folder `seen` stats."""
    try:
        return os.path.samestat(seen, os.stat(f"{entry}/root{at}"))
    except OSError:      # nothing there, or not ours to look
        return False


def _proc(entry, field):
    """`field` (`environ` or `cmdline`) of the process at `entry`, or None while an exec sets
    it.  Linux's exec places the new image's code (`start_code`) only once its arguments and
    environment are set, so a process caught in one, like a child its program just detached,
    reads as having none: an empty read is believed only from a process with no memory (a zombie,
    a kernel thread), or between two equal looks at one image whose code is placed."""
    data = (entry / field).read_bytes()
    if data:
        return data
    before = _image(entry)
    data = (entry / field).read_bytes()
    size, image = _image(entry)
    return data if data or not size or image == before[1] and image[0] != b"0" else None


def _environ(entry):
    """The environment of the process at `entry`, or None while an exec sets it."""
    return _proc(entry, "environ")


def _image(entry):
    """Its memory's size, and where its image lies: code, stack, arguments and environment,
    each of which an exec moves.  From its stat: fields 23, 26-28 and 48-51."""
    fields = (entry / "stat").read_bytes().rsplit(b")", 1)[1].split()   # bytes: any name
    return int(fields[20]), [fields[i] for i in (23, 24, 25, 45, 46, 47, 48)]


def _wait_gone(pid):
    """Wait for a process that is not this one's child to end; a tmux server goes a moment after
    it is told to."""
    deadline = time.monotonic() + STUCK
    while pid and time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)


def _end(proc):
    """Kill a process's whole session and collect it, without waiting on its pipes: a process
    it detached may hold them open long after."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe:
            pipe.close()


def _relay(listener, family, address):
    """Carry each connection `listener` takes to `address`, both ways, until it ends; the
    thread returned takes them until `listener` is shut down."""
    def pipe(source, sink):
        try:
            while data := source.recv(65536):
                sink.sendall(data)
            sink.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def carry(near):
        with near, socket.socket(family) as far:     # closed once both ways have ended
            try:
                far.connect(address)
            except OSError:
                return
            back = threading.Thread(target=pipe, args=(far, near), daemon=True)
            back.start()
            pipe(near, far)
            back.join()

    def serve():
        while True:
            try:
                near = listener.accept()[0]
            except OSError:     # the tick is over
                return
            threading.Thread(target=carry, args=(near,), daemon=True).start()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return thread


def _last(port, way, *program):
    """A tick's last breath in its box: the sink's port carried in from the socket at `way`, and
    what the program detached waited out before the box goes, as long as `Home.tick` gives it."""
    if port:
        _relay(socket.create_server(("127.0.0.1", int(port))), socket.AF_UNIX, way)
    code = subprocess.call(program)
    while [p for p in os.listdir("/proc") if p.isdigit() and int(p) not in (1, os.getpid())]:
        time.sleep(0.1)
    sys.exit(code)


if __name__ == "__main__":
    {"tick": _last, "reap": _clear}[sys.argv[1]](*sys.argv[2:])
