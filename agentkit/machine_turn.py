"""A model turn on a machine marked for turns in config.toml once the home's words lack `turns` or
this host has no room for it (`_room_here`), its results back here when it ends. Hidden here: the
machine, the busiest taking turns (agentkit/helper.py), and the ssh to it; the parcel beside a
suite's:
the out dir, the checkout's uncommitted paths, ak itself, a HOME of the turn's own, holding a copy
of its login the adapter lends and the conversation it resumes, and the harness program to run,
which the machine fetches the first time a turn names it (mac.sh's `fetch`), a new version here
reaching it at its next turn; the container tools/helper/turn.sh runs the turn in, at this host's
paths; and what comes back: the out dir, a bundle of the turn's commits, the last holding what it
left uncommitted, which git applies here, and the conversation it reported, at its place under this
host's HOME. While it runs, a renewal of its login here reaches it (`_following`).
"""

import base64
from contextlib import contextmanager
import fnmatch
import glob
import io
import math
import os
from pathlib import Path
import re
import shlex
import subprocess
import tarfile
import tempfile
import threading
import time

from . import config, gitcall, helper, host, machines

AK = ("adapters", "agentkit", "bin", "tools")    # ak itself, read-only there, `bin` on PATH
# Seconds a lent login must last, else the turn runs here: a longer turn would end on an expired
# login. A harness may say fewer (`[worker] lent_for`).
LENT_FOR = 3600
# What a turn is given on a machine (helper.start), and what this host must spare to keep it
# (`_room_here`): 2 CPUs and 2048 MiB, twice that, 4 GiB, for its VM (helper.each_mb), as on 30 Oct
# 2026 this host's runs peaked at a median of 768 MiB and p90 of 1868 MiB, test pieces included,
# with one at 5438 MiB.
CPUS, MEMORY_MB = 2, 2048
# Seconds at most a bound found in a turn's container holds it before the machine is asked again:
# past the silence limit the watchdog asks on every poll, and a command ending before its bound
# holds the turn at most this long more.
KEPT = 60
# Seconds between a follower's looks at the login files: a renewal revokes the turn's copy, and a
# real harness re-read its file for only 1.7 s of refusals (2 Nov 2026), `lend` and sending within,
# where a new ssh to a far machine took 3.7 s and the turn died of the refusals.
LOOK = 0.25


def _sessions(harness):
    """Where the harness keeps a conversation, `[worker] sessions`: globs under HOME with `{id}`."""
    return [place.removeprefix("~/") for place in
            config.manifest(harness).get("worker", {}).get("sessions", ())]


def conversations(harness):
    """The folders under HOME the harness's conversations are in, those `sessions` start from:
    all of a turn's HOME that comes home, and what a standby's pass copies beside the logins."""
    return {os.path.dirname(re.split(r"[*?[{]", place)[0]) for place in _sessions(harness)}


def _conversation(harness, session):
    """The globs under HOME of the conversation `session`: it is what they match and all under
    that. An id with a `/` names no file, so an id a turn reported reaches nowhere else."""
    if not session or "/" in session:
        return []
    return [place.replace("{id}", glob.escape(session)) for place in _sessions(harness)]


def inside(argv):
    """The command a turn `call` sent to a machine runs, off the words a process table shows of
    its ssh (`helper._call`): those after the volumes' `--` and turn.sh's four words.  Any other
    as given."""
    called = helper._call(argv)
    if not called or called[0] != "turn":
        return argv
    tail = called[1][4:]    # past key, image, memory_mb, repo
    if "--" not in tail:
        return argv
    cmd = tail[tail.index("--") + 5:]    # past `--`, cwd, repo, branch, default
    return cmd or argv


def call(entry, cmd, cwd, out_dir, env, places, session, watch):
    """(exit, killed, session) of the turn `cmd` of the model `entry` on a machine with room, or
    None: it runs here, as with the switch off, `places`, room here while the home takes turns
    (`_room_here`), no program for it (`_program`), a checkout where a rebase, merge or cherry-pick
    stopped (`_stopped`), no login to lend, no recipe, no room there, a harness with no `sessions`,
    or a `session` to resume that
    this host does not hold, as here is where a later resume would look for it too.
    `watch(argv, **kwargs)` runs ssh as the worker's watchdog runs a turn, handed
    `machine=away.alias`, into the out dir's events.jsonl and stderr.log, its silence held while a
    command in the turn's container is inside its declared timeout. A lost machine's turn fails,
    this host's files as they were, and leaves `session`, the conversation it was given: the id it
    streamed names one that is nowhere. One whose results came home leaves the conversation it
    reported, whatever its exit."""
    harness = entry["harness"]
    try:
        on = any("turns" in machines.work(name) for name in machines.helpers())
        program = (_program(harness) if on and not places and _sessions(harness)
                   and not ("turns" in machines.work(machines.HERE) and _room_here()) else None)
    except config.Error:    # a config.toml mid-edit fails no turn: it runs here
        program = None
    if not program or _stopped(cwd):
        return None
    held = [name for place in _conversation(harness, session)
            for name in glob.glob(place, root_dir=env["HOME"])]
    if session and not held:
        return None
    cwd, out_dir = Path(cwd).absolute(), Path(out_dir).absolute()
    logins = [*config.manifest_paths(config.manifest(harness).get("worker", {}).get("logins", ()),
                                     env, cwd)]
    seen = [*map(_stamp, logins)]    # before the lend: a renewal as it prepares is sent too
    with tempfile.TemporaryDirectory() as home:
        lasting = config.manifest(harness).get("worker", {}).get("lent_for", LENT_FOR)
        lent = _lend(entry, cmd[0], env, home, lasting)
        if not lent:
            return None
        away = helper.start(
            CPUS, MEMORY_MB, cwd, lambda line: None, shlex.join(cmd),
            lambda tar: _parcel(tar, program, cwd, out_dir, env, home, lent, held))[0]
    if away is None:
        return None
    volumes = [f"home:{env['HOME']}", f"work:{cwd}", f"out:{out_dir}",
               *(f"ak/{name}:{config.REPO / name}:ro" for name in AK)]
    try:
        with _following(entry, cmd[0], env, logins, seen, lent) as renewals, \
                (out_dir / "events.jsonl").open("ab") as events, \
                (out_dir / "stderr.log").open("ab") as err:
            code, _, killed = watch(helper._remote(
                away.alias, "turn", away.key, away.image, away.memory_mb, away.repo, *volumes,
                "--", cwd, config.REPO, away.branch, away.default, *cmd),
                declared=_declared(away), stdin=renewals, stdout=events, stderr=err,
                machine=away.alias)
        if code == helper.FULL:    # its room went to another before it started: it runs here
            return None
        if not killed:    # the turn's own exit and conversation come home with its results
            code, session = code == 0 and _home(away, harness, cwd, out_dir, env["HOME"]) or (
                helper.LOST, session)
    finally:
        helper.finish(away)
    return code, killed, session


def _room_here():
    """Has this host room for a turn? Its readings show its cores less its one-minute load leave a
    turn's CPUs, any finite positive caller CPU ceiling fits those CPUs too, its free memory less a
    turn's VM's stays above what a run needs to be admitted here (gate.resource_limits), and any
    finite hard memory limit headroom fits that VM too; config.Error where a config.toml is
    mid-edit."""
    from . import gate    # here, not at the top: gate reaches this module through the worker
    readings = host.host_readings(caller_cpu_limit=True)
    cpus, load, free, headroom, cpu_limit = (host._reading(readings, name) for name in (
        "cpus", "load", "free_mb", "unit_memory_max_headroom_mb", "caller_cpu_limit"))
    need = helper.each_mb(MEMORY_MB, 0)
    finite = isinstance(headroom, int) or (headroom is not None and math.isfinite(headroom))
    bounded = ((isinstance(cpu_limit, int) or (cpu_limit is not None and math.isfinite(cpu_limit)))
               and cpu_limit > 0)
    return (None not in (cpus, load, free) and cpus - load >= CPUS
            and (not bounded or cpu_limit >= CPUS)
            and free - need > gate.resource_limits(readings)[0]
            and (not finite or headroom >= need))


def _declared(away):
    """The watchdog's check of a declared bound (worker.limited) for the turn on the machine: is a
    command in its container inside the timeout it declared? The machine is asked again once the
    bound it last named ends, or KEPT seconds on; one that does not answer holds nothing. The argv
    it sends are read and dropped, never logged: a command line may hold what the turn was given."""
    from .worker import timeout_seconds    # here, not at the top: the worker calls this module
    until = -math.inf

    def within(_pid):
        nonlocal until
        if time.monotonic() >= until:
            try:
                reply = helper._remote(away.alias, "processes", away.key, text=True,
                                       errors="replace", timeout=30).stdout
            except (OSError, subprocess.TimeoutExpired):
                reply = ""
            # from its arrival: the seconds each process has run were read as it was sent
            now, left = time.monotonic(), 0
            for line in reply.splitlines():
                seconds, *argv = line.split() or [""]
                bound = seconds.isdecimal() and timeout_seconds(argv)
                if bound:
                    left = max(left, bound - int(seconds))
            until = now + min(left, KEPT)
        return time.monotonic() < until
    return within


def _stopped(cwd):
    """Is one of git's `STOPS` unfinished in the checkout at `cwd`? git keeps it in the
    checkout's own git directory, which no parcel carries: a machine's clone has none to go on."""
    try:
        return gitcall.in_progress(cwd, *gitcall.STOPS)
    except config.Error:    # a directory git cannot answer for goes as any other
        return False


def _program(harness):
    """(`<harness>/<version>/<program>`, {`uname -m`: URL}) of the program a machine needs for this
    harness's turn: the URLs its toml's `[fetch]` names, with `{version}` the version `ak update`
    reads here. None: it names none, or that version cannot be read."""
    from . import update    # here, not at the top: update reaches this module through the worker
    where = config.manifest(harness).get("fetch")
    entry = next((entry for entry in update.harnesses() if entry["name"] == harness), None)
    identity = where and entry and update.version(entry)
    if not identity:
        return None
    version = update.VERSION.search(identity).group(0)
    return (f"{harness}/{version}/{config.harness_program(harness)}",
            {machine: url.replace(update.VERSION_KEY, version) for machine, url in where.items()})


def _stamp(path):
    """What `stat` says of `path`, which forks nothing, however many turns look at once."""
    try:
        found = path.stat()
    except OSError:
        return None
    return found.st_mtime_ns, found.st_size, found.st_ino


@contextmanager
def _following(entry, adapter, env, logins, seen, sent):
    """Gives the stdin for the turn's ssh. While inside it, a change of the files `logins` from their
    stamps `seen` asks the adapter for a new copy, and one differing from the copy `sent` goes down
    that connection to replace it on the machine (mac.sh's `renewals`): there at once, and what the
    connection loses the turn loses too. None lent leaves nothing to send. Its thread's failures
    reach nothing, and leaving stops it."""
    stop = threading.Event()
    stdin, renewals = os.pipe()

    def follow(seen, sent):
        while not stop.wait(LOOK):
            try:
                if (stamps := [*map(_stamp, logins)]) != seen:
                    seen = stamps
                    with tempfile.TemporaryDirectory() as home:
                        fresh = _lend(entry, adapter, env, home, 0)    # any beats a revoked one
                    if fresh and fresh != sent:
                        sent = fresh
                        lines = memoryview(b"".join(
                            base64.b64encode(data) + b" " + path.encode() + b"\n"
                            for path, data in fresh.items()))
                        while lines:
                            lines = lines[os.write(renewals, lines):]
            except (OSError, subprocess.SubprocessError, config.Error):
                pass

    follower = threading.Thread(target=follow, args=(seen, sent), daemon=True)
    follower.start()
    try:
        yield stdin
    finally:
        os.close(stdin)    # with the ssh gone, a write it left waiting fails
        stop.set()
        follower.join()
        os.close(renewals)


def _lend(entry, adapter, env, home, lasting):
    """{path under `home`: its bytes} of the login the adapter lent there for the account `env`
    names, none where it lends none lasting `lasting` seconds. The account is `lend`'s alone: the
    machine's adapter runs with none, reading the copy where the usual login lives. Which login it
    read is its alone too, so it holds one whose renewal no file shows to LENT_FOR itself."""
    try:
        done = config.run_adapter([adapter, "lend", home], 60, env={
            **env, **config.provider_env([entry["provider"]]),
            "AK_UNFOLLOWED_LASTS": str(LENT_FOR)})
        if done.returncode or float(done.stdout or "inf") < time.time() + lasting:
            return {}
        return {str(path.relative_to(home)): path.read_bytes()
                for path in Path(home).rglob("*") if path.is_file()}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def _parcel(tar, program, cwd, out_dir, env, home, lent, held):
    """Adds the turn's own to its parcel: turn.sh, the out dir, ak, the uncommitted paths (`paths`
    lists them all, `dirty/` holds those the checkout has), info/exclude, the HOME's .gitconfig,
    the login lent from `home` (`lent` lists its paths, which `turn` removes), `held`, the
    conversation it resumes, the program (`harness`, and `fetch/` where each kind of machine gets
    it) and the environment, never the loop's whole one."""
    from .worker import RUN_MARKER    # here, not at the top: the worker calls this module
    def put(name, text):
        info, data = tarfile.TarInfo(name), text.encode(errors="surrogateescape")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    tar.add(helper.TOOLS / "turn.sh", "turn.sh")
    tar.add(out_dir, "out")
    for name in AK:
        tar.add(config.REPO / name, f"ak/{name}",
                filter=lambda member: None if "__pycache__" in member.name else member)
    paths = gitcall.dirty_paths(cwd)
    if (cwd / gitcall.FIRST_LOOK).is_file():
        put("first-look", gitcall.FIRST_LOOK + "\n")
    put("paths", "".join(f"{path}\0" for path in paths))
    for path in paths:
        if os.path.lexists(cwd / path):
            tar.add(cwd / path, f"dirty/{path}", recursive=False)
    exclude = cwd / gitcall.git(cwd, "rev-parse", "--git-path", "info/exclude")
    if exclude.is_file():
        tar.add(exclude, "exclude")
    who = [gitcall.git_out(cwd, "config", f"user.{key}")[1] for key in ("name", "email")]
    put("home/.gitconfig", "[user]\n\tname = {}\n\temail = {}\n".format(*who))
    put("lent", "".join(f"{path}\0" for path in lent))
    for path in lent:
        tar.add(Path(home, path), f"home/{path}")
    for name in held:
        tar.add(Path(env["HOME"], name), f"home/{name}")
    put("harness", program[0])
    for machine, url in program[1].items():
        put(f"fetch/{machine}", url)
    put("env", "".join(f"{key}={value}\0" for key, value in {**env, "TMPDIR": "/var/tmp"}.items()
                       if key.startswith(("AK_", "BASH_"))
                       or key in (RUN_MARKER, "HOME", "LANG", "SHELL", "TMPDIR")))


def _replace(path, data):
    """Replace `path` whole through a 0600 hidden staging file beside it: a reader sees the old
    file or the whole new one, no glob matches the staging name, and a write cut short leaves
    `path` as it was and nothing behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, staging = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name[:16]}.")
    try:
        with os.fdopen(fd, "wb") as part:
            part.write(data)
        os.replace(staging, path)
    except BaseException:
        Path(staging).unlink(missing_ok=True)
        raise


def _home(away, harness, cwd, out_dir, home):
    """(the turn's exit, the conversation it reported) once all its results came home before any
    applied, else None: its commits, HEAD moved to its last, the checkout made its left commit and
    the index HEAD, so what it left uncommitted stays so; then the out dir, but the events and
    stderr streamed here already; last the conversation it reported, each file whole, which is all
    of its HOME that comes home: from the folders `sessions` start from, so its caches do not
    travel."""
    from .turns import session_of    # here, not at the top: the worker calls this module
    try:
        reply = helper._remote(away.alias, "collect", away.key, *conversations(harness),
                               timeout=600)
        if reply.returncode:
            return None
        # Its regular files by relative name alone, each part a name: nothing it sends reaches
        # past the out dir, nor lands elsewhere than the name a glob matched.
        with tarfile.open(fileobj=io.BytesIO(reply.stdout)) as tar:
            files = {member.name: tar.extractfile(member).read() for member in tar
                     if member.isfile() and {"", ".", ".."}.isdisjoint(member.name.split("/"))}
        code = int(files.pop("code"))
        with tempfile.TemporaryDirectory() as back:
            bundle = Path(back, "back.bundle")
            bundle.write_bytes(files.pop("back.bundle"))
            left = gitcall.git(cwd, "bundle", "list-heads", bundle, "refs/ak/left").split()[0]
            gitcall.git(cwd, "bundle", "unbundle", bundle)
            index = {"GIT_INDEX_FILE": f"{back}/index"}
            gitcall.git(cwd, "read-tree", "HEAD", env=index)
            gitcall.git(cwd, "add", "-A", env=index)
            gitcall.git(cwd, "update-ref", "HEAD", f"{left}^")
            gitcall.git(cwd, "read-tree", "--reset", "-u", left, env=index)
            gitcall.git(cwd, "read-tree", "HEAD")
        for name, data in files.items():
            path = out_dir / name[4:]
            # a file that came home unchanged keeps its time: the `harness` receipt's is when
            # the turn began
            if name.startswith("out/") and name not in ("out/events.jsonl", "out/stderr.log") \
                    and not (path.is_file() and path.read_bytes() == data):
                _replace(path, data)
        session = session_of(out_dir)
        globs = [place.split("/") for place in _conversation(harness, session)]
        real = Path(home).resolve()
        for name, data in files.items():
            parts = name.split("/")[1:]
            path = real.joinpath(*parts)
            # Through no link on its way, one a turn run here could leave to lead out of HOME.
            if name.startswith("home/") and path.parent.resolve() == path.parent and any(
                    len(parts) >= len(place) and all(map(fnmatch.fnmatchcase, parts, place))
                    for place in globs):
                _replace(path, data)
    except (OSError, subprocess.SubprocessError, tarfile.TarError, IndexError, KeyError,
            ValueError, config.Error):
        return None
    return code, session
