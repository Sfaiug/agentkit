"""Bind a measured suite cost to its Git store and admit matching unsplit default checks."""

from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from fractions import Fraction
import hashlib, json, numbers, os, stat, tempfile
from pathlib import Path

from . import config, gate, gitcall, verification, verification_history, verification_inputs


def _exact(value):
    try:
        if not isinstance(value, bool) and isinstance(value, numbers.Number):
            exact = Fraction(repr(float(value)) if isinstance(value, float) else value)
            return exact if exact > 0 else None
    except (ArithmeticError, TypeError, ValueError):
        return None


def _key(info, dir_only=False):
    return (info.st_dev, info.st_ino) if dir_only else (
        info.st_mode, info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size)


def _snap(name, dir_fd=None, dir_only=False):
    try:
        ls = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISLNK(ls.st_mode):
        return ("entry", _key(ls, dir_only))
    link = os.readlink(os.fsencode(name), dir_fd=dir_fd)
    if not dir_only and dir_fd is not None and link.startswith(b"refs/"):
        return ("legacy", _key(ls), link)
    return ("link", _key(ls), link, _key(os.stat(name, dir_fd=dir_fd), dir_only))


@contextmanager
def _store(repo):
    try:
        env = gitcall._checkout_env(repo)
    except gitcall.Stopped:
        raise
    except config.Error:
        env = gitcall._checkout_env(repo)    # HEAD may have advanced between its two reads
    top, own, store = (Path(repo).resolve(strict=True), gitcall.git_dir(repo, env=env).resolve(strict=True),
                       gitcall.common_dir(repo, env=env).resolve(strict=True))
    # GIT_COMMON_DIR would bypass core.worktree for a main checkout.
    with ExitStack() as stack:
        open_dir = lambda p: stack.enter_context(verification_inputs._opened(p, verification_inputs._DIR, None))
        fd, pid = open_dir(store), os.getpid()
        own_fd = fd if own == store else open_dir(own)
        found, own_found = os.fstat(fd), os.fstat(own_fd)
        held = {**env, "GIT_DIR": f"/proc/{pid}/fd/{own_fd}",
                **({} if own == store else {"GIT_COMMON_DIR": f"/proc/{pid}/fd/{fd}"})}
        paths = b"\n".join(map(os.fsencode, (store, top, own)))
        for view in (env, held):
            head = gitcall.git_bytes(repo, "show-ref", "--verify", "--hash", "HEAD", env=view).strip()
            named = gitcall._git_stdout(
                repo, "rev-parse", "--path-format=absolute", "--git-common-dir",
                "--show-toplevel", "--absolute-git-dir", "--verify", f"{head}^{{commit}}", env=view)
            if named != paths + b"\n" + head.encode() + b"\n":
                raise config.Error("Git store identity changed")
        identity = (top, _snap(repo, None, True), own, store, _key(own_found), _key(found), _snap(top / ".git"),
                    _snap("commondir", own_fd), *(_snap(n, fd, True) for n in ("refs", "reftable")))
        digest = lambda cmd, exact: hashlib.sha256(json.dumps(
            [os.fsencode(store).hex(), found.st_dev, found.st_ino, cmd, *map(str, exact)]).encode()).hexdigest()
        yield held, own_fd, fd, digest, identity


def source(repo, command, seconds, cpus):
    try:
        checkout = Path(p) if isinstance(p := os.fspath(repo), str) and p else None
        exact = (_exact(seconds), _exact(cpus))
        if not checkout or type(command) is not str or not command or None in exact:
            return None
        with _store(checkout) as (_, _, _, digest, _):
            return digest(command, exact)
    except gitcall.Stopped:
        raise
    except (config.Error, OSError, TypeError, ValueError):
        return None


@contextmanager
def _pinned_dir(checkout, held, own_fd, store_fd):
    """Private GIT_DIR pinned to open fds while preserving worktree-local and top-level refs."""
    pid, common = os.getpid(), f"/proc/{os.getpid()}/fd/{store_fd}"
    with ExitStack() as stack:
        pin = Path(pinned := stack.enter_context(tempfile.TemporaryDirectory()))
        (pin / "commondir").write_text(f"{common}\n")
        (pin / "HEAD").write_bytes(b"ref: refs/heads/.invalid\n")
        def read_head(fd):
            data = b""
            while len(data) <= 65536 and (chunk := os.pread(fd, 65537 - len(data), len(data))):
                data += chunk
            if len(data) > 65536:
                raise config.Error("Git ref exceeds size bound")
            return data
        def pin_entry(name, dir_only=False):
            if (snap := _snap(name, own_fd, dir_only)) is None:
                return None, None, None
            dest = os.fsencode(pin / name)
            if name == "HEAD":
                os.unlink(dest)
            if snap[0] == "legacy":
                return snap, None, os.symlink(snap[2], dest)
            if not dir_only and not stat.S_ISREG(snap[-1][0]):
                raise config.Error(f"unsupported top-level ref: {name}")
            flags = (os.O_PATH | os.O_DIRECTORY if dir_only else
                     os.O_RDONLY | os.O_NONBLOCK | (os.O_NOFOLLOW if snap[0] == "entry" else 0))
            fd = os.open(name, flags, dir_fd=own_fd)
            stack.callback(os.close, fd)
            if _key(os.fstat(fd), dir_only) != snap[-1]:
                raise config.Error(f"worktree {name} changed while opening")
            if name != "HEAD":
                return snap, fd, os.symlink(f"/proc/{pid}/fd/{fd}", dest)
            (pin / name).write_bytes(data := read_head(fd))
            return snap, fd, data
        entries = {n: (True, pin_entry(n, True)) for n in ("refs", "reftable")}
        pin_env, ref = {**held, "GIT_DIR": pinned, "GIT_COMMON_DIR": common}, config.RULES_REF
        for _ in range(5):
            if not (target := gitcall.git(checkout, "symbolic-ref", "--quiet", "--no-recurse", "--", ref,
                                          check=False, env=pin_env, decode=gitcall.probe_decode).removesuffix("\n")):
                break
            if "/" not in target:
                if target in (".", "..", "commondir", "refs", "reftable") or "\0" in target:
                    raise config.Error(f"unsupported top-level ref: {target}")
                if target not in entries:
                    entries[target] = (False, pin_entry(target))
            ref = target
        def unchanged(wanted):
            return ref == f"refs/remotes/{wanted}" and all(
                _snap(n, own_fd, d) == snap and (fd is None or _key(os.fstat(fd), d) == snap[-1])
                and (data is None or read_head(fd) == data)
                for n, (d, (snap, fd, data)) in entries.items())
        yield pin_env, unchanged


def measured(repo, target, tip, wall_seconds, cpu_seconds):
    """`tip`'s unsplit `tests:` command when the current fetched default is `(target, tip)` and
    this store's last green whole measurement fits both `wall_seconds` and `cpu_seconds`."""
    try:
        checkout = Path(p) if isinstance(p := os.fspath(repo), str) and p else None
        wall, cpu = _exact(wall_seconds), _exact(cpu_seconds)
        rule = checkout and wall and cpu and verification_history.subject(checkout, tip)
        if not rule or gate.names_shard(command := rule[2]):
            return None
        with _store(checkout) as (held, own_fd, store_fd, digest, before):
            main = gitcall._repository_paths(checkout, held)[0].resolve()
            key = hashlib.sha256(f"{main}\n{command}".encode("utf-8", "surrogateescape")).hexdigest()
            cost = gate.read_suite_cost(config.STATE / f"suite-{key}.json")
            seconds, cpus = _exact(cost.get("green_seconds")), _exact(cost.get("green_cpus"))
            if (None in (seconds, cpus) or seconds > wall or seconds * cpus > cpu
                    or cost.get("green_source") != digest(command, (seconds, cpus))):
                return None
            with _pinned_dir(checkout, held, own_fd, store_fd) as (pin_env, unchanged):
                request = verification._request(checkout, pin_env, None)
                if not request or (request["target"], request["tip"]) != (target, tip) or not unchanged(target):
                    return None
        with _store(checkout) as (_, _, _, _, after):
            return command if after == before else None
    except gitcall.Stopped:
        raise
    except (config.Error, OSError, TypeError, ValueError, RecursionError):
        return None


@contextmanager
def turn(repo, row, log_path, wall, cpu):
    """Held spare-turn environment while `row`'s fetched default keeps an affordable measured
    command before and under `gate.spare_turn`, else None."""
    target = row.get("target") if isinstance(row, Mapping) else None
    tip = row.get("tip") if isinstance(row, Mapping) else None
    command = (measured(repo, target, tip, wall, cpu)
               if type(target) is str and target and type(tip) is str and tip else None)
    if type(command) is str and command:
        with gate.spare_turn(repo, log_path, command) as env:
            if (env is not None and type(again := measured(repo, target, tip, wall, cpu)) is str
                    and again == command):
                yield env
                return
    yield None
