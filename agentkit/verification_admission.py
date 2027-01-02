"""Bind a measured suite cost to its Git store and admit default checks whose measured cost fits."""

from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from fractions import Fraction
import hashlib, json, numbers, os, stat, subprocess, tempfile, time
from pathlib import Path

from . import (config, deliver, delivery_latency, gate, gitcall, history, host, landing_history,
               suite_times, verification, verification_delta, verification_history, verification_inputs,
               verification_patterns, verification_result, verification_worker)

SHARES = 2    # the smallest split, all `compare` tries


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


def _unsharded(command, price):
    # A split round can replace both turn costs without writing a new green. Even at the
    # memory floor the gate distinguishes measured memory from an estimate.
    return ["unsharded", command, *price, gate._measured(price)]


def source(repo, command, seconds, cpus):
    try:
        checkout = Path(p) if isinstance(p := os.fspath(repo), str) and p else None
        exact = (_exact(seconds), _exact(cpus))
        unsharded = type(command) is gate.Unsharded and gate.names_shard(str(command))
        if not checkout or not (type(command) is str or unsharded) or not command or None in exact:
            return None
        with _store(checkout) as (_, _, _, digest, _):
            if unsharded:
                command = _unsharded(command, gate.suite_cost(command, checkout, None)[1:])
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


def _split_files(checkout, env, target, tree, command, wall, cpu):
    """The files a whole run of split-capable `command` must report at least, or None unless the
    newest check of `tree` on `target`'s line, one clean split here, fits `wall`, `cpu` and one
    spare turn even with its pieces end to end, each as long as the slowest.

    That check may have run another commit of `tree`, so it only estimates the cost."""
    url = gitcall.git(checkout, "remote", "get-url", "origin", env=env)
    cost = verification_result.same_tree_cost(deliver.merge_lock_path(url, target).name, tree)
    if not (cost and (found := landing_history._snapshot(checkout, tree, [command]))):
        return None
    (repository, _, pieces), (_, kept) = cost["split"], found
    commands = hashlib.sha256(json.dumps([command], separators=(",", ":")).encode()).hexdigest()
    slowest, spent, most, peak = (_exact(cost[key]) for key in (
        "max_seconds", "box_cpu_seconds", "max_box_cpu_seconds", "peak_mb"))
    cpus, memory = map(_exact, gate.suite_cost(command, checkout, None)[1:])    # what `gate.spare_turn` holds
    if ((repository, pieces, cost["commands"], cost["place"])
            != (kept["repository_id"], kept["pieces"], commands, history.machine_name())
            or kept["shared"] or not 1 <= len(kept["single"]) <= verification_patterns.MAX_OUTPUT
            or pieces * slowest > wall or spent > cpu or peak > memory or most > cpus * slowest):
        return None
    return sorted(kept["single"])


def _whole_price(checkout, path, digest, command, wall, cpu):
    cost = gate.read_suite_cost(path)
    seconds, cpus = _exact(cost.get("green_seconds")), _exact(cost.get("green_cpus"))
    if None in (seconds, cpus) or seconds > wall or seconds * cpus > cpu:
        return None
    if type(command) is gate.Unsharded:
        current, *price = gate.suite_cost(command, checkout, None)
        if current != path or cpus > _exact(price[0]):
            return None
        command = _unsharded(command, price)
    if cost.get("green_source") == digest(command, (seconds, cpus)):
        return seconds, cost["green_source"]


def measured(repo, target, tip, wall_seconds, cpu_seconds):
    """`tip`'s `tests:` command when the current fetched default is `(target, tip)` and its
    measured cost fits both `wall_seconds` and `cpu_seconds` for a run with AK_SHARD unset
    or a split meeting the requirements of `_split_files`."""
    priced = _priced(repo, target, tip, wall_seconds, cpu_seconds)
    return priced and priced[0]


def _priced(repo, target, tip, wall_seconds, cpu_seconds):
    """Command, required split reports and any unsharded price that must survive acquisition, or None."""
    try:
        checkout = Path(p) if isinstance(p := os.fspath(repo), str) and p else None
        wall, cpu = _exact(wall_seconds), _exact(cpu_seconds)
        rule = checkout and wall and cpu and verification_history.subject(checkout, tip)
        if not rule:
            return None
        tree, _, command = rule
        files = None
        with _store(checkout) as (held, own_fd, store_fd, digest, before):
            main = gitcall._repository_paths(checkout, held)[0].resolve()
            path = gate._suite_cost_path(command, main)
            split = gate.names_shard(command)
            whole = gate.Unsharded(command) if split else command
            # A split price could last only long enough to buy the turn. Each cost write
            # replaces the file, even one restoring the original price before the recheck.
            version = _snap(path) if split else None
            price = _whole_price(checkout, path, digest, whole, wall, cpu)
            if not price:
                if not split or not (files := _split_files(checkout, held, target, tree, command, wall, cpu)):
                    return None
                version = None
            elif version:
                version = path, version, *price
            with _pinned_dir(checkout, held, own_fd, store_fd) as (pin_env, unchanged):
                request = verification._request(checkout, pin_env, None)
                if not request or (request["target"], request["tip"]) != (target, tip) or not unchanged(target):
                    return None
        with _store(checkout) as (_, _, _, _, after):
            return (command, files, version) if after == before else None
    except gitcall.Stopped:
        raise
    except (config.Error, OSError, TypeError, ValueError, RecursionError):
        return None


@contextmanager
def _spare(repo, row, log_path, price):
    target = row.get("target") if isinstance(row, Mapping) else None
    tip = row.get("tip") if isinstance(row, Mapping) else None
    priced = price(target, tip) if type(target) is str and target and type(tip) is str and tip else None
    if priced:
        command, files, version = priced
        failure = None
        try:
            with gate.spare_turn(repo, log_path, command) as env:
                try:
                    if env is not None and price(target, tip) == priced:
                        yield env, files, version, tip, target
                        return
                except BaseException as exc:
                    failure = exc
                    raise
        except OSError:    # a turn that fails to release never hides a stop under it
            if failure is not None:
                raise failure
            raise
    yield None


@contextmanager
def turn(repo, row, log_path, wall, cpu):
    """(held spare-turn environment, files to report or None for AK_SHARD unset, `_priced`'s
    unsharded price or None) while `row`'s fetched default keeps one affordable measured command
    and those same files and price before and under `gate.spare_turn`, else None."""
    with _spare(repo, row, log_path, lambda target, tip: _priced(repo, target, tip, wall, cpu)) as slot:
        yield slot and slot[:3]


def compare(repo, row, wall, cpu, *, bound=None, observe=None):
    """Compare two shares on one spare turn, charging a whole run for each and for the reference.
    Nothing runs unless the unsharded price is still `bound`, where `turn` handed one out.
    `observe` is `verification_worker.compare_partition`'s."""
    started = time.monotonic()
    shares = SHARES
    ceiling = Fraction(max(delivery_latency.TARGETS))
    wall, cpu = (min(_exact(value) or 0, ceiling) for value in (wall, cpu))
    if not wall or not cpu:
        return None

    def price(target, tip):
        if host.cpu_count() < shares:
            return None
        priced = _priced(repo, target, tip, wall / (shares + 1), cpu / (shares + 1))
        if priced and priced[2] and bound in (None, priced[2]):
            path, version, seconds, _ = priced[2]
            if seconds > min(delivery_latency.TARGETS) and _snap(path) == version:
                return priced

    try:
        with _spare(repo, row, None, price) as slot:
            if slot:
                env, _, _, tip, target = slot
                times = suite_times.handed(repo, limit=verification_delta.LIMIT, ref=tip)
                remaining = float(wall) - (time.monotonic() - started)
                if remaining > 0:
                    return verification_worker.compare_partition(
                        repo, tip, target, env, shares, times, remaining, observe=observe)
    except gitcall.Stopped:
        raise
    except (config.Error, OSError, TypeError, ValueError, RecursionError, subprocess.SubprocessError):
        return None


def keep_partition(repo, price, report, deadline, cpu):
    """Compare the whole that passed in `report` with its split, until `deadline` on the monotonic
    clock, and keep what was seen as `partition` beside `price`, the unsharded price it ran under.

    Only a measurement: nothing may credit a delivery with it. `commit` and `green_source` name
    what it is about, as the default can move and the price be replaced later."""
    path, version, _, green = price
    row = dict(target=report["target"], tip=report["commit"])
    attempts, summary = [], None

    def observe(attempt):    # counts only: even hashed names have no reader here
        attempts.append({"share": attempt["share"], "outcome": attempt["outcome"],
                         "reported": attempt["reported"], "failures": len(attempt["labels"])})

    try:
        summary = compare(repo, row, deadline - time.monotonic(), cpu, bound=price, observe=observe)
    finally:    # a stop goes on once what came before it is kept
        if attempts:
            kept = dict(commit=row["tip"], green_source=green, pieces=SHARES, attempts=attempts,
                        outcome="pass" if summary else
                        "fail" if any(each["outcome"] == "fail" for each in attempts) else "unknown")
            if summary:
                kept["reported"] = summary["reported"]
            try:
                with gate.watch.state_lock():
                    # Every cost write replaces the file, even one leaving identical bytes.
                    # Writing back what was read loses nothing when `write_suite_cost` cannot read.
                    if _snap(path) == version and (
                            cost := gate.read_suite_cost(path)).get("green_source") == green:
                        gate.write_suite_cost(path, {**cost, "partition": kept})
            except (config.Error, *verification._STORAGE_ERRORS):    # none may replace a stop
                pass
