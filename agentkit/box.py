"""The worker's filesystem and process walls, built in one place.

Offline worker fixtures may patch command to yield (argv, env, {}), keeping
their process audit active outside the turn. The real walls are exercised by
tests/test_worker_box.py.

A change here is tried twice before it is pushed: inside one of ak's own boxes, as the lander
runs every test, and on a host with a route out, where the offline suite never goes.
"""

import json
import os
from pathlib import Path
import pwd
import re
import resource
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, contextmanager
from string import Template

# What a box never passes on: GitHub tokens, and the SSH agent's address.
TOKENS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "SSH_AUTH_SOCK")
PROCESSES = "box-processes.json"
# A standby's copy leaves out box scratch wherever it lies.
SCRATCH = ".box-"
TRANSIENT = tuple(map(Path, ("/run", "/tmp", "/var/tmp", "/dev/shm")))
OVERLAY_REMEDY = ("install bubblewrap with --tmp-overlay support and use a kernel that allows "
                  "overlayfs in unprivileged user namespaces")
# The supervisor runs from the text this module was loaded from: the file on disk can change
# under a running launcher, when a probe checks out another revision of ak's own checkout.
SUPERVISOR = None if __name__ == "__main__" else Path(__file__).read_text()
# Seconds PID 1 waits on the command's process group after TERM: under worker.KILL_GRACE, the
# hard stop that would end PID 1 with its report unwritten.
TERM_WAIT = 4


def _contents(root, *, skip=()):
    """Every path under root, through linked directories too, each directory once.

    A closed directory on the way raises PermissionError: what it holds is unknown."""
    found, seen, pending = [], set(), [Path(root)]
    while pending:
        directory = pending.pop()
        try:
            real = directory.resolve(strict=True)
            entries = [] if real in seen else list(os.scandir(directory))
        except PermissionError:
            raise
        except (OSError, RuntimeError):
            # Missing, looping or not a directory: nothing readable through it.
            continue
        seen.add(real)
        for entry in entries:
            if skip and real / entry.name in skip:
                continue
            found.append(Path(entry.path))
            try:
                if entry.is_dir():
                    pending.append(Path(entry.path))
            except PermissionError:
                raise
            except OSError:
                continue
    return found


def _ours(program):
    """ak's own copy of a program: the first in a directory ak's own PATH names in full.

    Its answers decide what a box hides, opens for writing and names. The command's PATH, a
    relative entry and the current directory may each name the project's own."""
    return shutil.which(program, path=os.pathsep.join(filter(os.path.isabs, os.get_exec_path())))


def _git(args, env, cwd, *, text=True, **kwargs):
    git = _ours("git")
    if git is None:
        from . import config
        raise config.Error("worker box needs git in a directory PATH names in full")
    return subprocess.run([git, *args], cwd=cwd,
                          env={**env, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"},
                          capture_output=True, text=text, timeout=10, **kwargs)


def _go_cache(env):
    """The build cache `go env GOCACHE` names outside the box, where one is there, or None."""
    go = _ours("go")
    if go is None:
        return None
    try:
        # Go starts by writing its telemetry under HOME, making a missing one, so it answers in
        # a read-only view of the host. Local: ak's own Go answers, never a toolchain it would
        # fetch; from /, no go.mod is read.
        named = subprocess.run(["bwrap", "--unshare-user", "--ro-bind", "/", "/", "--dev", "/dev",
                                "--", go, "env", "GOCACHE"], cwd="/", capture_output=True,
                               timeout=10, env={**env, "GOTOOLCHAIN": "local"}).stdout
        # A path is bytes, any of them its own: only Go's line end is not.
        named = Path(os.fsdecode(named.removesuffix(b"\n")))
        # `off`, empty or relative: Go keeps no cache.
        return named.resolve(strict=True) if named.is_absolute() else None
    except (OSError, RuntimeError, subprocess.SubprocessError):
        # No answer, or nothing where it points.
        return None


def _warm(cache, hidden):
    """bwrap's words showing a turn the account's Go build cache at /var/tmp/go-build, what the
    turn writes there kept in memory; none where the cache is missing, holds or lies in a hidden
    place, a hidden file has a second name, or the kernel refuses the overlay, leaving the turn an
    empty cache of its own there.

    Turns compiling the standard library and every package from nothing asked for more CPU than
    the host had (15 Nov 2026). Never kept on disk, though a turn rewriting many packages writes
    hundreds of MB: unmounting an overlay makes the kernel write out everything the host still
    holds for the disk its writes are on. Two of those a turn, 17 to 47 seconds each on a busy
    host, were half of its load and wrote out every short-lived file (25 Dec 2026)."""
    # The overlay shows the cache as the host holds it, past the box's masks.
    if cache is None or any(cache.is_relative_to(path) or path.is_relative_to(cache)
                            for path in hidden):
        return []
    try:
        # A mask covers one name of a file; a hard link in the cache is another.
        if any(not stat.S_ISDIR(info.st_mode) and info.st_nlink > 1 for info in (
                path.lstat() for place in hidden for path in (place, *_contents(place)))):
            return []
    except OSError:
        # A closed or vanishing place may hold one.
        return []
    layers = ["--overlay-src", str(cache), "--tmp-overlay"]
    # The kernel stacks no overlay on two others, and a box whose overlay it refused would not
    # start.
    probe = subprocess.run(["bwrap", "--unshare-user", "--ro-bind", "/", "/", *layers, str(cache),
                            "--", "true"], stderr=subprocess.DEVNULL)
    return [*layers, "/var/tmp/go-build"] if probe.returncode == 0 else []


def _homes(env, cwd):
    base = Path(cwd or os.getcwd())
    homes = {base / (env.get("HOME") or Path.home())}
    try:
        homes.add(Path(pwd.getpwuid(os.getuid()).pw_dir))
    except KeyError:
        # A user that is only a number (a container started as its host's user, 25 Nov 2026)
        # has no account, so no home but the one its environment names.
        pass
    return homes


def _secrets(homes):
    """ak's own keys, and the repositories' variables, in each home a box covers: their folders and
    all that is in them. A command finds the variables it needs in its environment."""
    from . import config
    roots = {config.HOME, *(home / ".agentkit" for home in homes)}
    folders = {root / config.PLACES[name] for root in roots for name in ("SECRETS", "ENV")}
    # A link back to ak must not walk live scratch or checkouts. The box mounts its
    # own output and checkout over the copy, including a proof's throwaway layers.
    skip = {Path(root, config.PLACES[name]) for root in map(os.path.realpath, roots)
            for name in ("RUNS", "TMP", "WT")}
    return folders.union(*(_contents(path, skip=skip) for path in folders)), skip


def _credentials(env, cwd, agent=None):
    # The turn reads a relative path in its environment from its own directory.
    base = Path(cwd or os.getcwd())
    homes = _homes(env, cwd)
    configs = {home / ".config" for home in homes}
    if env.get("XDG_CONFIG_HOME"):
        configs.add(base / env["XDG_CONFIG_HOME"])
    gh = {root / "gh" for root in configs}
    if env.get("GH_CONFIG_DIR"):
        gh.add(base / env["GH_CONFIG_DIR"])
    caches = {home / ".cache" for home in homes}
    if env.get("XDG_CACHE_HOME"):
        caches.add(base / env["XDG_CACHE_HOME"])
    places = {home / ".git-credential-cache" for home in homes}
    places.update(root / "git/credential" for root in caches)
    places.update(home / ".git-credentials" for home in homes)
    places.update(root / "git/credentials" for root in configs)
    places.update(root / "hosts.yml" for root in gh)
    # A worker reaches no server: only the orchestrator's own shell holds SSH keys and agent.
    places.update(home / name for home in homes for name in (".ssh", ".netrc"))
    if agent:
        # The address is the caller's, so a relative one names a place in the caller's directory;
        # the box passes no address on, so nothing inside reads it any other way.
        places.add(Path(os.getcwd(), agent))
    # A named credential store is just as readable as the default one. Ask Git so
    # includes and repository-local settings use its own precedence and quoting.
    result = _git(["config", "--get-regexp", r"^credential(\..*)?\.helper$"], env, cwd)
    for line in result.stdout.splitlines():
        try:
            helper = line.split(None, 1)[1]
            words = shlex.split(helper)
        except (IndexError, ValueError):
            continue
        if not words or Path(words[0]).name not in (
                "store", "git-credential-store", "cache", "git-credential-cache"):
            continue
        flag = "--socket" if "cache" in words[0] else "--file"
        for i, word in enumerate(words[1:], 1):
            value = word[len(flag) + 1:] if word.startswith(flag + "=") else (
                words[i + 1] if word == flag and i + 1 < len(words) else None)
            if value:
                literal = f"'{value}'" in helper or f"'{flag}={value}'" in helper
                if not literal:
                    value = Template(value).safe_substitute(env)
                path = Path(value.replace("~/", str(env.get("HOME") or Path.home()) + "/", 1)
                            if value.startswith("~/") and not literal else value)
                places.add(base / path)
    # A masked folder's files and links must not gain another name in /run's copy.
    for path in tuple(places):
        places.update(_contents(path))
    return places


def _devices():
    """The host's device nodes a box binds: those whose mode gives the account read or write
    access. None is opened to find out, and no link or directory is copied."""
    for device in sorted(Path("/dev").rglob("*")):
        # The box gets a shm of its own; do not bind the host's transient files.
        if device.is_relative_to("/dev/shm"):
            continue
        # ptmx needs its devpts mount; binding one inode breaks terminal allocation.
        # Bubblewrap supplies that pair, whose terminals end with their descriptors.
        if device == Path("/dev/ptmx") or device.is_relative_to("/dev/pts"):
            continue
        if device.is_symlink() or not (device.is_char_device() or device.is_block_device()):
            continue
        if os.access(device, os.R_OK) or os.access(device, os.W_OK):
            yield device


def _walls(cmd):
    """Make the whole filesystem read-only, keeping the devices the account has access to."""
    cmd.extend(["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"])
    # A read-only bind disables devices too. Bubblewrap's own /dev holds its standard nodes
    # and links, whatever their modes. Beyond those, restore the account's own: one without
    # access was no use outside either, and every bind is a mount that each box started in
    # this one copies again.
    for device in _devices():
        cmd.extend(["--dev-bind", str(device), str(device)])
    cmd.extend(["--remount-ro", "/dev"])


def _checkout(cwd, workspace, held):
    """Optional evidence for a retry. Keep each inode in use until the last comparison."""
    identities = []

    def opened(path, flags):
        fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
        held.callback(os.close, fd)
        info = os.fstat(fd)
        identities.append((info.st_dev, info.st_ino))
        return fd, info

    def directory(path, *, via=None):
        if (via or path).resolve(strict=True) != path:
            raise ValueError
        return opened(path, getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY)[0]

    def pointer(path):
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError
        fd, info = opened(path, os.O_RDONLY)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 8192:
            raise ValueError
        data = os.read(fd, info.st_size + 1)
        if len(data) != info.st_size or not data.endswith(b"\n") or re.search(br"[\0\r\n]", data[:-1]):
            raise ValueError
        return data[:-1]

    dot = workspace / ".git"
    try:
        root = directory(workspace, via=Path(cwd))
        if stat.S_ISDIR(dot.lstat().st_mode):
            own = common = dot
        else:
            named = pointer(dot)
            own = Path(os.fsdecode(named.removeprefix(b"gitdir: ")))
            common = own.parent.parent
            if (not own.is_absolute() or named != b"gitdir: " + os.fsencode(own)
                    or own.parent.name != "worktrees" or common.name != ".git"):
                return None
            directory(own)
            directory(own.parent)
            if (pointer(own / "gitdir") != os.fsencode(dot)
                    or pointer(own / "commondir") != b"../.."):
                return None
        directory(common)
        for name in ("commondir", "gitdir"):
            try:
                (common / name).lstat()
            except FileNotFoundError:
                continue
            return None
        # Optional evidence must leave room for Popen's stdout, stderr and exec-error pipes.
        with ExitStack() as spare:
            for _ in range(6):
                spare.callback(os.close, os.dup(root))
        return own, common, identities
    except (OSError, RuntimeError, ValueError):
        return None


def _workspace(clean, cwd):
    """The checkout at `cwd` and its Git storage."""
    workspace = Path(cwd).resolve()
    places = {workspace}
    if not (workspace / ".git").exists():
        return places
    git_env = {key: value for key, value in clean.items()
               if key not in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE")}

    def answers(env):
        for flag in ("--absolute-git-dir", "--git-common-dir"):
            yield _git(["rev-parse", flag], env, workspace, check=True, text=False).stdout

    def unchanged():
        with ExitStack() as sample:
            return _checkout(cwd, workspace, sample) == before

    with ExitStack() as held:
        before = _checkout(cwd, workspace, held)
        if before is None:
            held.close()
        first = []
        try:
            for raw in answers(git_env):
                first.append(raw)
                # Paths may hold CR, LF or bytes outside the locale. Only Git's final LF goes.
                places.add((workspace / os.fsdecode(raw.removesuffix(b"\n"))).resolve())
            return places
        except subprocess.CalledProcessError as error:
            ceiling = str(workspace.parent)
            if error.returncode != 128 or before is None or os.pathsep in ceiling:
                raise
            own, common, _ = before
            absolute = os.fsencode(own) + b"\n"
            if first and (first != [absolute] or places != {workspace, own}):
                raise
            if not unchanged():
                raise
            # Exclude an enclosing repository even if the checkout vanishes between samples.
            from . import config
            try:
                git_dir, shared = answers({**git_env, "GIT_CEILING_DIRECTORIES": ceiling})
            except (OSError, ValueError, subprocess.SubprocessError, config.Error):
                pass
            else:
                expected = {os.fsencode(common) + b"\n"}
                if own == common:
                    expected.add(b".git\n")
                if git_dir == absolute and shared in expected and unchanged():
                    return {workspace, own, common}
            raise


def _writable(clean, cwd, out_dir, state, places, logins, *, thrown=False):
    """The command's own places: its workspace and Git storage, out dir and harness state."""
    from . import config
    writable = set()
    for path in [*config.manifest_paths(state, clean, cwd), *map(Path, places)]:
        path = path.resolve()
        path.mkdir(parents=True, exist_ok=True)
        writable.add(path)
    # A sandbox HOME lends credential files as links. Their targets must also
    # allow an in-place token refresh; renaming over the link uses its state dir.
    for path in config.manifest_paths(logins, clean, cwd):
        if path.is_symlink():
            target = path.resolve()
            if not target.exists():
                # A shared refresh lock can be lent before its first use. Create
                # only that file, keeping its parent read-only inside the turn.
                target.parent.mkdir(parents=True, exist_ok=True)
                target.touch()
            writable.add(target)
    if cwd is not None and not thrown:
        writable |= _workspace(clean, cwd)
    if out_dir is not None:
        writable.add(Path(out_dir).resolve())
    return writable


def _copy_run(source, destination, hidden):
    """Keep readable directories, links and files; let the kernel resolve their paths."""
    if source in hidden or any(parent in hidden for parent in source.parents):
        return
    # Bind mounts and hard links can give the same credential another path.
    hidden_ids = set()
    for path in hidden:
        try:
            info = path.stat()
        except OSError:
            continue
        hidden_ids.add((info.st_dev, info.st_ino))
    for directory, dirs, files, fd in os.fwalk(source):
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) in hidden_ids:
            dirs.clear()
            continue
        directory = Path(directory)
        # An out dir in /run must not copy its own growing scratch back into itself.
        # Credentials must never gain a second path on disk, even if the launcher dies.
        dirs[:] = [name for name in dirs if directory / name != destination.parent
                   and directory / name not in hidden]
        files = [name for name in files if directory / name not in hidden]
        if directory == source:
            dirs[:] = [name for name in dirs if name != "user"]
            files = [name for name in files if name != "user"]
        target = destination / directory.relative_to(source)
        target.mkdir(parents=True, exist_ok=True)
        for name in dirs + files:
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if (info.st_dev, info.st_ino) in hidden_ids:
                    if name in dirs:
                        dirs.remove(name)
                    continue
                mode = info.st_mode
                link = os.readlink(name, dir_fd=fd) if stat.S_ISLNK(mode) else None
            except OSError:
                continue
            if stat.S_ISDIR(mode):
                (target / name).mkdir(exist_ok=True)
            elif link is not None:
                (target / name).symlink_to(link)
            elif stat.S_ISREG(mode):
                try:
                    # A service may replace an entry during the copy. Never follow its new
                    # link or block on its new FIFO; read only an opened regular file.
                    opened = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                except OSError:
                    continue
                with os.fdopen(opened, "rb") as readable:
                    info = os.fstat(opened)
                    if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) not in hidden_ids:
                        with (target / name).open("wb") as copied:
                            while True:
                                try:
                                    content = readable.read(shutil.COPY_BUFSIZE)
                                except OSError:
                                    (target / name).unlink()
                                    break
                                if not content:
                                    break
                                copied.write(content)


def spilled(cwd):
    """The note that the kernel killed a check of this repository for memory, which its temporary
    files may have filled: for a day its checks keep them on disk."""
    from . import config, gitcall
    return config.STATE / f"checks-on-disk-{gitcall.repository_id(cwd)}"


def _own(scratch, clean, cwd, writable, hidden, check=False):
    """A copy of /run without services, and empty temporary and runtime directories: each in
    scratch, but /dev/shm and a capped check's temporary ones (None) in memory, counted against
    the cap. On disk, tests' short-lived files made one host write 9 TB a day and four files of
    database tests take 204 seconds, not 114 (25 Dec 2026)."""
    from . import config, host
    own = {path.resolve() for path in TRANSIENT}
    for path in config.manifest_paths(("$XDG_RUNTIME_DIR",), clean, cwd):
        if path.is_dir():
            real = path.resolve()
            # A writable workspace or state inside /tmp exposes its children again, so its
            # host runtime directory still needs a cover of its own.
            if not any(place == real or place in real.parents for place in own) or any(
                    place == real or place in real.parents for place in writable):
                own.add(real)
    # Bubblewrap's /dev has a shm directory even where the host's links into /run.
    own.add(Path("/dev/shm"))
    memory, note = {Path("/dev/shm")}, check and spilled(cwd)
    # Without a cap no kill would end files that outgrow the memory: the host would run out.
    if check and host.memory_capped() and not (note.exists() and time.time() - note.stat().st_mtime < 86400):
        memory.update((Path("/tmp").resolve(), Path("/var/tmp").resolve()))
    binds = {path: None if path in memory else Path(scratch, str(i))
             for i, path in enumerate(sorted(own))}
    for source in filter(None, binds.values()):
        source.mkdir(parents=True, exist_ok=True)
    run = Path("/run").resolve()
    _copy_run(run, binds[run], hidden)
    runtime = Path("user", str(os.getuid()))
    (binds[run] / runtime).mkdir(mode=0o700, parents=True)
    binds[run / runtime] = binds[run] / runtime
    clean["XDG_RUNTIME_DIR"] = str(Path("/run") / runtime)
    return binds


def _bind(own, writable, homes=(), thrown=()):
    """Mount HOME and `thrown` overlays, private and writable places, parents first so deeper
    mounts win; and say whether overlays alone show a path and all beneath it, so that what is
    written through it goes when the box ends, and every place mounted."""
    from . import config, retention
    readonly = {config.REPO} if config.REPO.is_dir() else set()
    try:
        readonly.update((retention.git_directory(config.REPO), retention.common_directory(config.REPO)))
    except (OSError, ValueError):
        pass
    thrown = set(thrown)
    clash = sorted(own.keys() & (writable | thrown))
    if clash:
        raise config.Error(f"{clash[0]} is a place the box keeps empty and one it writes through "
                           "to; give each a directory of its own")
    if (inside := sorted(w for t in thrown for w in writable if w == t or t in w.parents)):
        raise config.Error(f"{inside[0]} cannot be writable inside a throwaway copy")
    overlays = (set(homes) - own.keys() - writable) | thrown
    mounts = {Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4]))
              for line in Path("/proc/self/mountinfo").read_text().splitlines()} if overlays else set()
    # Overlayfs refuses inherited child mounts. Refuse a throwaway workspace that holds one;
    # leave such homes read-only rather than rebuilding their contents: a box's arguments must
    # not grow with directory entries.
    if (blocked := [(p, m) for p in sorted(thrown) for m in sorted(mounts) if p in m.parents]):
        raise config.Error(f"cannot make a throwaway copy of {blocked[0][0]}: {blocked[0][1]} is mounted inside it")
    overlays = {path for path in overlays if not any(path in mount.parents for mount in mounts)}
    binds = {**{path: path for path in readonly | overlays}, **own,
             **{path: path for path in writable}}
    args = []
    for path in sorted(binds):
        # What the nearest mounted parent already shows needs no mount of its own, and a
        # redundant file mount prevents atomic refresh within its writable parent.
        parent = next((parent for parent in path.parents if parent in binds), None)
        if path in overlays:
            args.extend(["--overlay-src", str(path), "--tmp-overlay", str(path)])
        elif binds[path] is None:
            # A tmpfs stops at half the host's memory, which a cap may exceed, and a full one kills
            # nothing, so `spilled` would never hear of it. 4 TiB leaves the end to the cap.
            args.extend([*(() if path == Path("/dev/shm") else ("--size", str(4 << 40))),
                         "--tmpfs", str(path)])
        elif (parent is None or parent in overlays or (parent in readonly and path in writable)
              or binds[parent] is None
              or binds[parent] / path.relative_to(parent) != binds[path]):
            args.extend(["--ro-bind" if path in readonly - writable else "--bind",
                         str(binds[path]), str(path)])

    def overlaid(path):
        # The deepest place mounted at or above path shows it, and a place mounted beneath shows
        # its own: a writable one there keeps what is written through path.
        shown = next((place for place in (path, *path.parents) if place in binds), None)
        return shown in overlays and all(place in overlays for place in binds
                                         if path in place.parents)
    return args, overlaid, binds


def inside(argv):
    """The command a box `command` built runs, off the words a process table shows of it: those
    after bwrap's own, up to `--`, and after the supervisor's an out dir adds.  Any other as given."""
    if argv[:1] != ["bwrap"] or "--" not in argv:
        return argv
    argv = argv[argv.index("--") + 1:]
    if len(argv) > 4 and Path(argv[4]).name == PROCESSES:
        argv = argv[5:]
        return argv[1:] if argv[:1] == ["--drain"] else argv
    return argv


def _frozen_bytes(frozen_times, offline):
    """Validate and UTF-8 encode an offline-only frozen timing snapshot, or return None."""
    if frozen_times is None:
        return None
    if not isinstance(frozen_times, str):
        raise TypeError("frozen_times must be str")
    if offline is not True:
        raise ValueError("frozen_times requires offline=True")
    return frozen_times.encode("utf-8")


def _scratch(out):
    from . import record, retention
    run = record.containing_run(out)
    # Inside a reviewer's box the run is read-only and our pid belongs to that box.
    if run is not None and os.access(run, os.W_OK | os.X_OK):
        # A check's output is already scratch when the same process owns both.
        if out.parent != run or retention.read_json(out / record.SCRATCH) != record.process_owner():
            return record.scratch(run, prefix=SCRATCH)
    return tempfile.TemporaryDirectory(prefix=SCRATCH, dir=out)


@contextmanager
def _blank(files, out_dir, skip):
    """Fileless folder copies for _bind and bwrap's words showing files empty and read-only.

    The folders and links stand so what leads through them still does. The blank is a regular
    file since Codex 0.180.0 does not start on a config.toml that is /dev/null, and has a name
    since a box inside this one mounts its own over it."""
    with tempfile.TemporaryDirectory(prefix=SCRATCH, dir=out_dir) as scratch:
        blank, words, copies = Path(scratch, "blank"), [], {}
        omitted = skip | {Path(scratch)}
        blank.touch(0o600)

        def ignore(directory, names):
            return [name for name in names if Path(directory, name) in omitted]

        for i, path in enumerate(files):
            if path.is_dir():
                copies[path] = shutil.copytree(path, Path(scratch, str(i)), symlinks=True,
                                               copy_function=lambda *_: None, ignore=ignore)
            else:
                words += ["--ro-bind", str(blank), str(path)]
        yield copies, words


@contextmanager
def _frozen_times(data, scratch, run_source):
    """Stage exact timing bytes in an unlinked temp fd mounted read-only at a box-controlled path."""
    if data is None:
        yield [], (), None, None
        return
    frozen_dir = Path("/run").resolve() / Path(tempfile.mkdtemp(prefix=".ak-times-", dir=run_source)).name
    frozen_path = frozen_dir / "AK_TIMES"
    with tempfile.TemporaryFile(dir=scratch) as fh:
        fh.write(data)
        fh.flush()
        fh.seek(0)
        fd = fh.fileno()
        # A read-only tmpfs mount point prevents renaming or replacing either the file or its
        # parent directory; --ro-bind-data uses a private fd closed right after spawn or on error.
        yield (["--tmpfs", str(frozen_dir), "--perms", "0444", "--ro-bind-data", str(fd),
                str(frozen_path), "--remount-ro", str(frozen_dir)],
               (fd,), str(frozen_path), fh.close)


def _view(*named):
    """Each directory a worktree view stands on, its real path and identity: a moved one differs."""
    from . import config
    try:
        # The kernel walks the name as given: Python 3.11 resolves `file/..`, which leads nowhere.
        return [(Path(path).resolve(strict=True), *os.stat(os.path.join(path, "."))[1:3])
                for path in named]
    except (OSError, RuntimeError, ValueError) as exc:
        raise config.Error(f"worktree view unavailable: {exc}") from None


def _shown(view, placed, writable, hidden, scratch):
    """The mounts showing a view's checkout alone under its root. Refused where the root would
    cover a place the box needs, or the checkout's second path, having none of the mounts and
    masks its first has, would show what those cover."""
    from . import config, retention
    root, workspace, out = (path for path, *_ in view)
    git = workspace / ".git"
    system = {Path(path).resolve() for path in (sys.executable, sys.prefix, sys.base_prefix, *(
        "/bin /dev /etc /lib /lib64 /proc /run /sbin /sys /usr".split()))}
    apart = [*((root, path) for path in system | writable | hidden),
             *((workspace, path) for path in hidden | {out})]
    clash = ({path for own, path in apart if path.is_relative_to(own) or own.is_relative_to(path)}
             | {path for path in placed - writable if {root, workspace} & {path, *path.parents}}
             | ({git} if git.is_symlink() else set()))
    if clash:
        raise config.Error(f"worktree view of {workspace} in {root} conflicts with {min(clash)}")
    shown = root / workspace.name
    args = ["--tmpfs", str(root), "--bind", str(workspace), str(shown)]
    if git.is_file() and not (named := git.read_bytes()).startswith(b"gitdir: /"):
        # A relative Git directory is beside the checkout itself, not beside where it is shown.
        pointer = Path(scratch, "git")
        pointer.write_bytes(b"gitdir: " + os.fsencode(retention.git_pointer(workspace, named)))
        args += ["--ro-bind", str(pointer), str(shown / ".git")]
    return [*args, "--remount-ro", str(root), "--chdir", str(shown)]


@contextmanager
def command(argv, env, out_dir=None, *, cwd=None, state=(), places=(), logins=(), hidden=(),
            home_overlay=False, thrown=False, drain=False, offline=False, frozen_times=None,
            worktree_view=False):
    """Yield spawn arguments; wait for teardown, and with drain, a check's, for its output EOF.

    `state` names a manifest's paths, expanded from the environment; `places` are literal
    directories the command may also write; `hidden` are literal files and folders it finds empty,
    as it does the credentials, a folder also in `state` to write in and lose. With an out dir,
    /run is copied without services or /run/user, and temporary and runtime directories are the
    box's own, empty. Everything
    else is read-only; `home_overlay` gives checks throwaway writes in the account's home and
    HOME without child mounts, beneath the writable places and credential masks. `offline` gives
    the box a network of its own, holding only loopback. `frozen_times`, with `offline=True` and
    an out dir, mounts those exact UTF-8 bytes read-only at a box-controlled `AK_TIMES` path. A
    sync to disk returns at once (`syncs`), so spawn with the `pass_fds` yielded.
    `worktree_view`, for an offline check given no state, places or logins, starts it in `cwd`
    shown alone under `config.WT`, as landing's checkouts are; the host's stays where it is.
    `thrown` overlays the workspace and its Git storage instead of writing through; never with `worktree_view`.
    """
    from . import config
    frozen = _frozen_bytes(frozen_times, offline)
    if frozen is not None and out_dir is None:
        raise ValueError("frozen_times requires out_dir")
    if not isinstance(worktree_view, bool):
        raise TypeError("worktree_view must be bool")
    if not isinstance(thrown, bool):
        raise TypeError("thrown must be bool")
    if worktree_view:
        if thrown or not (offline is True and home_overlay is True and out_dir and cwd):
            raise ValueError("worktree_view requires offline, home_overlay, out_dir and cwd, not thrown")
        # From where the checkout is shown, a relative HOME is another than the one masked.
        if (any(True for given in (state, places, logins) for _ in given)
                or not all(map(os.path.isabs, (config.WT, env.get("HOME") or "/")))):
            raise config.Error("a worktree view takes full paths and no state, places or logins")
        view = _view(config.WT, cwd, out_dir)
    elif thrown and not cwd:
        raise ValueError("thrown requires cwd")
    clean = {key: value for key, value in env.items() if key not in TOKENS}
    # The network stays the host's, as a harness reaches its model's API from here: /run copied
    # without its sockets keeps host services out of reach, but a socket elsewhere (under HOME)
    # and every abstract socket stay reachable. Offline, bubblewrap brings the new namespace's
    # loopback up, or fails the launch on a host that cannot make one: never a networked command.
    cmd = ["bwrap", "--unshare-user", "--unshare-pid", *(["--unshare-net"] if offline else []),
           "--as-pid-1", "--die-with-parent", "--new-session"]
    _walls(cmd)
    at = len(cmd)
    if out_dir is not None:
        for path in TRANSIENT:
            if not path.is_dir():
                raise config.Error(f"worker box needs {path}: the host directory is missing")
    # The checkout and its Git storage each get a layer of their own: Git copies a clone's
    # objects across mounts, and refuses its own hard link within one layer, where linking a
    # file changes its inode.
    tree = _workspace(clean, cwd) if thrown else set()
    writable = _writable(clean, cwd, out_dir, state, places, logins, thrown=thrown)
    # Mount the real target too: a sandbox HOME often links the account's login.
    targets, secret_targets = set(), set()
    try:
        homes = {path.resolve() for path in _homes(clean, cwd)} if home_overlay else set()
        secrets, skip = _secrets(homes) if home_overlay else (set(), set())
        for path in [*_credentials(clean, cwd, env.get("SSH_AUTH_SOCK")), *map(Path, hidden), *secrets]:
            try:
                target = path.resolve(strict=True)
            except PermissionError:
                raise
            except (OSError, RuntimeError):
                # Missing, looping or under a file: nothing to hide there.
                continue
            targets.add(target)
            if path in secrets:
                secret_targets.add(target)
    except PermissionError as exc:
        # The command could open a closed directory it owns, so what it holds stays unknown.
        real = Path(os.path.realpath(exc.filename))
        closed = next(path for path in (*reversed(real.parents), real)
                      if path == real or not os.access(path, os.R_OK | os.X_OK))
        raise config.Error(f"{closed} is closed to you, so the worker box cannot see what it must "
                           f"hide there; run `chmod u+rx {shlex.quote(str(closed))}`") from None
    folders, files = {path for path in targets if path.is_dir()}, []
    mounted = folders | writable | tree
    for path in sorted(targets):
        # A closer checkout or output mount brings its files back into view.
        if next((parent for parent in path.parents if parent in mounted), None) in folders:
            continue
        # A folder the command also writes takes its writes, which go when the box ends.
        if path in folders and path not in secret_targets:
            cmd.extend(["--tmpfs", str(path), *(() if path in writable else ("--remount-ro", str(path)))])
        elif not path.is_char_device():    # /dev/null, where a store is told to keep nothing, stays one
            files.append(path)
    from . import syncs
    if out_dir is None:
        with syncs.ignored() as (filtered, fds), _blank(files, out_dir, skip) as (copies, blank):
            cmd[at:at] = _bind(copies, writable, homes, tree)[0]
            yield [*cmd, *blank, *filtered, "--", *argv], clean, {"pass_fds": fds}
        return
    report = Path(out_dir).resolve() / PROCESSES
    if not worktree_view:
        report.unlink(missing_ok=True)
    # PID 1 records children before exiting; its exit makes the kernel kill
    # every descendant, even one with a new session or an empty environment.
    argv = [sys.executable, "-I", "-c", SUPERVISOR, str(report),
            *(["--drain"] if drain else []), *argv]
    target = None
    lock = threading.Lock()

    def namespace():
        nonlocal write, target
        with lock:
            if write is not None:
                os.close(write)
                write = None
                with os.fdopen(read) as info:
                    target = _pidfd(info.read())
        return target

    def stop(proc, grace):
        target = namespace()
        deadline = time.monotonic() + grace
        if target is not None:
            fd, pid = target
            # The info pipe precedes exec. PID 1 ignores TERM until the supervisor
            # installs its handler, so an early interruption must wait for it.
            while proc.poll() is None and time.monotonic() < deadline:
                try:
                    status = Path(f"/proc/{pid}/status").read_text()
                    caught = next(line.split()[1] for line in status.splitlines()
                                  if line.startswith("SigCgt:"))
                    if int(caught, 16) & (1 << (signal.SIGTERM - 1)):
                        signal.pidfd_send_signal(fd, signal.SIGTERM)
                        break
                except (FileNotFoundError, ProcessLookupError):
                    break
                time.sleep(.01)
        try:
            proc.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            proc.kill()
        finally:
            # However bwrap ended, by this stop or killed before it, PID 1 ends too.
            if target is not None:
                _kill(target[0])

    def declared(_pid):
        # The box's own /proc holds its command's processes and nothing else, so a look at it
        # takes as long as the command is large, never as the host is busy: one scanning the
        # host's every process could finish after a bound it began beside had ended.
        from . import worker    # here, not at the top: the worker imports this module
        target = namespace()
        proc = Path(f"/proc/{target[1]}/root/proc") if target else None
        try:
            return bool(proc) and worker.declared_in(proc, filter(str.isdigit, os.listdir(proc)))
        except OSError:
            return False

    with _scratch(report.parent) as scratch, \
            syncs.ignored() as (filtered, fds), _blank(files, report.parent, skip) as (copies, blank):
        read, write = os.pipe()
        try:
            # Short aliases allow Unix sockets even when out has a long run id.
            own = _own(scratch, clean, cwd, writable, targets, home_overlay)
            mounts, overlaid, placed = _bind({**own, **copies}, writable, homes, tree)
            if worktree_view:
                mounts += _shown(view, {*placed, *homes}, writable, targets - copies.keys(), scratch)
                folders.add(view[0][0])     # covered, so no place for Go's cache below
            clean["TMPDIR"] = "/var/tmp"
            if not home_overlay:
                # Go caches builds under HOME, read-only here: a turn's build failed (5 Nov 2026).
                mounts += _warm(_go_cache(clean), targets)
                clean["GOCACHE"] = "/var/tmp/go-build"
            elif "GOCACHE" not in clean:
                # A check's throwaway HOME shows the account's warm cache, but a command moving
                # HOME, as tasks ask of every manual run, left it and compiled the standard
                # library past its own timeout (6 Nov 2026). Naming it mounts nothing, so what the
                # box hides stays hidden and what Go writes there goes with the overlay.
                cache = _go_cache(clean)
                if cache and overlaid(cache) and folders.isdisjoint((cache, *cache.parents)):
                    clean["GOCACHE"] = str(cache)
            with _frozen_times(frozen, scratch, own[Path("/run").resolve()]) as (
                    frozen_args, frozen_fds, frozen_path, close_frozen):
                if frozen_path is not None:
                    clean["AK_TIMES"] = frozen_path
                cmd[at:at] = mounts
                spawn = {"pass_fds": (write, *fds, *frozen_fds), "stop": stop,
                         "began": report.exists, "declared": declared}
                if close_frozen is not None:
                    spawn["on_spawn"] = close_frozen
                if worktree_view:
                    if _view(config.WT, cwd, out_dir) != view:
                        raise config.Error("the worktree view's root, checkout or out dir moved")
                    report.unlink(missing_ok=True)
                yield ([*cmd, *blank, *frozen_args, *filtered, "--info-fd", str(write), "--", *argv],
                       clean, spawn)
        finally:
            target = namespace()
            if target is not None:
                _wait(target[0])


def _pidfd(info):
    # A killed bwrap can exit before its PID 1 finishes killing descendants.
    # Its private info pipe names that process; a pidfd waits for the kernel's
    # teardown, not an environment sweep or a delay guessed to be long enough.
    try:
        info = json.loads(info)
        pid = info["child-pid"]
        fd = os.pidfd_open(pid)
    except (ValueError, KeyError, ProcessLookupError):
        return
    try:
        try:
            same = Path(f"/proc/{pid}/ns/pid").stat().st_ino == info["pid-namespace"]
        except FileNotFoundError:
            # The namespace link disappears before PID 1 finishes teardown.
            same = True
    except BaseException:
        os.close(fd)
        raise
    if not same:
        os.close(fd)
        return None
    return fd, pid


def _kill(fd):
    # Bwrap ties PID 1 to its own life only as it execs the command: killed while it still
    # builds the box, it leaves PID 1 running. Ending PID 1 itself ends everything inside.
    try:
        signal.pidfd_send_signal(fd, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _wait(fd):
    try:
        _kill(fd)
        poll = select.poll()
        poll.register(fd, select.POLLIN)
        poll.poll()
    finally:
        os.close(fd)


def check():
    """Refuse before a run is allocated, including hosts that cannot nest a box."""
    from . import config
    remedy = "sudo apt-get install -y bubblewrap"
    if not shutil.which("bwrap"):
        raise config.Error(f"worker box needs bubblewrap; run `{remedy}`")
    try:
        with command(["true"], os.environ) as (inner, env, held):
            with command(inner, env) as (outer, env, spawn):
                result = subprocess.run(outer, env=env, capture_output=True, text=True, timeout=10,
                                        pass_fds=held["pass_fds"] + spawn["pass_fds"])
        if result.returncode == 0:
            return
        why = result.stderr.strip() or f"exit {result.returncode}"
    except subprocess.TimeoutExpired:
        # A host that cannot nest a box says so at once; a slow probe is load, and every
        # turn keeps its own silence and ceiling limits.
        return
    except BlockingIOError:
        raise   # no room to start a process is the host's for a moment, not a box it cannot build
    except (OSError, subprocess.SubprocessError) as exc:
        why = str(exc)
    for path, setting in (("/proc/sys/kernel/unprivileged_userns_clone",
                           "kernel.unprivileged_userns_clone=1"),
                          ("/proc/sys/kernel/apparmor_restrict_unprivileged_userns",
                           "kernel.apparmor_restrict_unprivileged_userns=0")):
        try:
            value = Path(path).read_text().strip()
        except OSError:
            continue
        if value == ("0" if "clone" in path else "1"):
            remedy = f"sudo sysctl -w {setting}"
            break
    raise config.Error(f"worker box cannot start: {why}; run `{remedy}`; "
                       "the host must allow nested unprivileged user and PID namespaces")


def _report(out_dir):
    try:
        return json.loads((Path(out_dir) / PROCESSES).read_text())
    except (OSError, ValueError):
        return {}


def launch_error(out_dir, env):
    """Name missing overlay support only when a plain box starts and an isolated overlay fails."""
    message = "check box cannot start"
    probe = ["bwrap", "--unshare-user", "--unshare-pid", "--ro-bind", "/", "/"]
    noop = ["--", sys.executable, "-I", "-c", "pass"]
    try:
        plain = subprocess.run([*probe, *noop], env=env, capture_output=True,
                               text=True, timeout=10)
        if plain.returncode == 0:
            with tempfile.TemporaryDirectory(dir=out_dir) as home:
                overlay = subprocess.run([*probe, "--overlay-src", home, "--tmp-overlay", home,
                                          *noop], env=env, capture_output=True,
                                         text=True, timeout=10)
            if overlay.returncode != 0:
                message += f": HOME overlays unavailable: {overlay.stderr.strip()}; {OVERLAY_REMEDY}"
    except (OSError, subprocess.SubprocessError):
        # The launcher's own diagnostic already names an ordinary mount or namespace failure.
        pass
    return f"\n{message}\n"


def returncode(out_dir, fallback):
    """Keep signal deaths distinct from explicit exits like 137 and 143."""
    return _report(out_dir).get("returncode", fallback)


def leftovers(out_dir):
    """Processes recorded inside this turn's PID namespace, before it was destroyed."""
    return _report(out_dir).get("processes", [])


def cpu_seconds(out_dir):
    """The CPU seconds the box's processes needed (`_needed`), or None where PID 1 reported none."""
    return _report(out_dir).get("cpu_seconds")


def _state(entry):
    """The state letter of the process or thread at /proc's `entry`, read as host.proc_stat reads
    it, whose copy this is: the name before it is the program's own, any bytes, `)` among them."""
    return (Path(entry) / "stat").read_text(errors="replace").rsplit(")", 1)[1].split()[0]


def _needed():
    """Start counting the CPU seconds the box's processes but PID 1 asked for: once a second,
    each of their threads running or ready to run stands for the time since the look before.
    A process living 5 ms is seen by one look in 200, so 200 of them count as one second, where
    a thread's own count of its waits is lost once it ends between two reads.  Return what ends
    the count and gives what the processes needed from the seconds they spent: never less, and
    no more where the host shows no thread states.  Injected readings (`AK_HOST_READINGS`) give
    the seconds waited as `cpu_wait_seconds`, as they give the host's cores."""
    try:
        readings = json.loads(os.environ.get("AK_HOST_READINGS", ""))
    except ValueError:
        readings = None
    if isinstance(readings, dict):
        return lambda spent: spent + readings.get("cpu_wait_seconds", 0)
    asked, ended = 0, threading.Event()

    def ready():
        count = 0
        for pid in os.listdir("/proc"):
            if not pid.isdigit() or int(pid) == os.getpid():
                continue
            try:
                threads = os.listdir(f"/proc/{pid}/task")
            except OSError:
                continue
            for thread in threads:
                try:
                    count += _state(f"/proc/{pid}/task/{thread}") == "R"
                except (OSError, IndexError):
                    continue
        return count

    def watch():
        nonlocal asked
        last = time.monotonic()
        while not ended.wait(1):
            now = time.monotonic()
            asked += (now - last) * ready()
            last = now
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()

    def end(spent):
        ended.set()
        watcher.join()
        return max(spent, asked)
    return end


def used(out_dir):
    """What the box's command used (`reaped`) and all its reaped processes' CPU
    (`box_cpu_seconds`), {} where PID 1 reported none."""
    found = _report(out_dir).get("used")
    return found if isinstance(found, dict) else {}


def reaped(pid=-1, within=None):
    """Reap `pid`, by default any child, once it ends, or None where it runs on `within` seconds:
    its pid and exit status, and what it and every descendant it waited for used, from
    `os.wait4`: `cpu_seconds`, user plus system, and `peak_mb`, the largest resident memory any
    one of them reached (Linux counts it in KiB)."""
    if within is not None:
        fd = os.pidfd_open(pid)
        try:
            # poll, as select refuses a descriptor past its 1024 a busy watcher reaches
            ended = select.poll()
            ended.register(fd, select.POLLIN)
            if not ended.poll(within * 1000):
                return None
        finally:
            os.close(fd)
    pid, status, usage = os.wait4(pid, 0)
    return pid, status, {"cpu_seconds": usage.ru_utime + usage.ru_stime,
                         "peak_mb": usage.ru_maxrss / 1024}


def _supervise(report, argv, drain=False):
    Path(report).touch()    # the box is up: silence counts from here (`worker.limited`)
    if drain:
        # A check runs again and a killed piece is retried; a seat's conversation or a turn
        # cannot be. So wherever memory runs out, at the run's cap, in its slice or host-wide,
        # the kernel ends a check first. Children inherit the score; raising it takes no right.
        try:
            Path("/proc/self/oom_score_adj").write_text("1000")
        except OSError:
            pass
    try:
        proc = subprocess.Popen(argv, start_new_session=True, **(
            {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT} if drain else {}))
    except OSError as exc:
        # A command that never started proves no defect; keep the shell's launch codes.
        code = 127 if isinstance(exc, FileNotFoundError) else 126
        print(exc, file=sys.stderr)
        Path(report).write_text(json.dumps({"returncode": code, "processes": []}))
        return code

    needed = _needed()
    wait_until = 0

    def term(signum, _frame):
        # Outer bwrap cannot forward TERM; leave it alive while the harness saves
        # its session. The kernel still ends detached descendants with PID 1.
        nonlocal wait_until
        wait_until = time.monotonic() + TERM_WAIT
        try:
            os.killpg(proc.pid, signum)
        except ProcessLookupError:
            pass

    def group_runs():
        try:
            os.killpg(proc.pid, 0)
        except OSError:
            return False
        return True

    def reap():
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            pass

    signal.signal(signal.SIGTERM, term)
    reader = None
    if drain:
        # Checks have always waited for children holding their output pipe. Keep
        # PID 1 alive until EOF so those children still face the silence watchdog.
        def forward():
            with proc.stdout:
                for chunk in iter(lambda: proc.stdout.read1(64 * 1024), b""):
                    sys.stdout.buffer.write(chunk)
                    sys.stdout.buffer.flush()
        reader = threading.Thread(target=forward)
        reader.start()
    # PID 1 also inherits orphans. Reap them while waiting for the adapter, so a
    # long turn cannot accumulate zombies from double-forked commands.
    while True:
        pid, status, usage = reaped()
        if pid == proc.pid:
            code = proc.returncode = os.waitstatus_to_exitcode(status)
            break
    while reader is not None and reader.is_alive():
        # Whoever still holds the output may leave more orphans; reap them until EOF.
        reader.join(0.05)
        reap()
    while time.monotonic() < wait_until and group_runs():
        # TERM may end a shell adapter at once while the harness it started still saves.
        time.sleep(0.01)
        reap()
    left = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            if _state(entry) in ("Z", "X"):
                continue
            command = (entry / "cmdline").read_bytes().decode(errors="replace").replace("\0", " ").strip()
        except FileNotFoundError:
            continue
        except OSError:
            command = "command unavailable"
        left.append([int(entry.name), command])
    if os.getpid() == 1:
        # What PID 1's exit would end ends now and is reaped here, so every process's CPU,
        # a server's the command left running included, is in PID 1's children's, final.
        try:
            os.kill(-1, signal.SIGKILL)
            while True:
                os.waitpid(-1, 0)
        except (ProcessLookupError, ChildProcessError):
            pass
    spent = resource.getrusage(resource.RUSAGE_CHILDREN)
    box_cpu = spent.ru_utime + spent.ru_stime
    Path(report).write_text(json.dumps({"returncode": code, "processes": left,
                                        "cpu_seconds": needed(box_cpu),
                                        "used": {**usage, "box_cpu_seconds": box_cpu}}))
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    drain = sys.argv[2] == "--drain"
    sys.exit(_supervise(sys.argv[1], sys.argv[3:] if drain else sys.argv[2:], drain))
