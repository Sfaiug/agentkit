#!/usr/bin/env python3
"""The rest of the `tests:` suite: every tests/test_*.py neither smoke.sh nor landing.py's
static checks (STATIC_CHECKS) run.

AGENTS.md runs this beside smoke.sh, so a file no task happened to list cannot go red on main
unseen.  It is no part of smoke.sh.  Each test runs once, its file in a process of its own from the
checkout's root with no stdin, and without the caller's AGENTKIT_*/AK_* variables: a file
started from inside a run must not pass for part of it (AGENTKIT_RUN, AK_RUN_DEPTH,
AK_PARENT_RUN ...).  A piece of a sharded run (AK_SHARD k/N, N above 1), or a run of the tests
AK_ONLY lists, runs one file at a time.  A whole run runs as many at once as live memory fits;
waiting files can outnumber cores. Before each start it samples CPU pressure, running one file
at a time while it is high, and rereads host and cgroup headroom.
The share is cut, and its files start longest first, by each file's last measured seconds,
the record in the file AK_TIMES names (agentkit/suite_times.py), or one never measured by its size
at the measured files' seconds per byte.
A failing file, or one reporting no executed cases, is named as it ends and runs once more after
the pool, alone, as does one stopped past STRETCH times the seconds the record gives it, at
least LEAST, its own process alone. A selected file at idle priority gets back its measured
wait for CPU once, up to that limit. Silence alone stops one the record gives none:
landing.py passes a descriptor that reads end-of-file once its other parts have ended, and
the re-run waits for that too; failing again it fails the whole and is named with its last
lines. Unittest's tally reports the count; other scripts print TESTS_RUN=<count> after their
checks. Python under agentkit/, tools/, bin/ and tests/ must parse with the grammar of Python
3.11, the oldest ak supports, as `ast.parse`'s `feature_version` applies it (f-strings it still
reads by the running interpreter's rules), and import only from the standard library or this
repository, including files smoke.sh already ran. A file failing again is also named in the
file AK_FAILED names, and one passing it in AK_FLAKY's.  A whole run names each test in the file
AK_RAN names as it starts it, so one that silence stops names what it had begun (gate.unfinished);
with AK_ONLY set only the files its file lists run, whatever the share, smoke.sh's among them,
each named there as the run ends.  The imports are a test of their own, IMPORTS, named as run,
as failed and as passed like a file, in a whole run too; AK_ONLY set, they are checked only where
it lists them.

    python3 tests/every_file.py [checkout [descriptor]]
"""

import ast
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import time
import tokenize
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True   # another piece may be compiling the checkout
sys.path.insert(0, str(REPO))
from agentkit import guard, host, orch, suite_times
from suite_shares import HEADERS, LIVE_CHECKS, STATIC_CHECKS, listed, name_failed, shard, shares

FILE_MEM_MB = 230   # reservation floor: the measured peak was 229 MB with children;
                    # bigger hosts fit more files, busier or smaller hosts fit fewer
CPU_PRESSURE_MAX = 20  # stall ceiling: background scheduling makes PSI positive even with
                       # idle cores; bigger hosts can still fill memory, busier ones run serially
POLL = 0.1          # ceiling on polling waits: contention stops growth at the next sample,
                    # while an idle host keeps admitting files even beyond its core count
TAIL = 30           # a failing file's last lines: unittest ends on the traceback and tally
IMPORTS = "tests/every_file.py"   # the import check's test ID
STRETCH = 10        # the busiest hours measured, load above 130 on 18 cores, ran a command 2.3
                    # times its calm time: a run past this many times its record's hangs
LEAST = 60          # a stop's floor in seconds: a file of a few seconds can start slowly
# Recovery helpers, by the module owning each: callers name them `owner.helper`, so a test
# patching the owner sees every call, and the call patterns tests/test_boundaries.py counts stay
# whole. A from-import elsewhere binds a second name for one, which neither sees.
RECOVERY = {"agentkit.worktrees": {"run_repo_cleanup", "_run_cleanup_line", "preserve_checkout"},
            "agentkit.job": {"job_start_task", "run_job_loop", "spawn_job_bg", "cmd_job_resume",
                             "save_job"},
            "agentkit.watch": {"wait_mark", "wait_over"}}
# The names ak calls those modules by, through which tests/test_boundaries.py counts the helpers:
# under any other, or through another of agentkit's own, a use would go uncounted.
CALLED = {"agentkit.worktrees": ("worktrees",), "agentkit.job": ("jobs", "job"),
          "agentkit.watch": ("watch", "_watch"), "agentkit": ("agentkit",)}
STAR_NAMES = {name for names in CALLED.values() for name in names if not name.startswith("_")}
PRODUCT = ("agentkit", "tools", "bin")   # the folders of ak's own code: tests/ only tests it


def source_files(root):
    # Never descend into another piece's partially written fixtures or Git metadata.
    for directory, folders, names in os.walk(root):
        folders[:] = [name for name in folders
                      if name != ".git" and not name.startswith(".ak-test-")]
        for name in names:
            yield Path(directory) / name


def python_files(folder):
    """Each Python file under `folder`, in order: a .py file or a script whose first line runs
    python."""
    for path in sorted(source_files(folder)):
        if not path.is_file():
            continue
        if path.suffix != ".py":
            first = path.read_bytes().split(b"\n", 1)[0]
            if not first.startswith(b"#!") or b"python" not in first:
                continue
        yield path


def _import_nodes(tree):
    # An expression cannot contain an import statement; traverse statement containers
    # generically in breadth-first order without descending into expressions.
    todo = deque([tree])
    iter_child_nodes = ast.iter_child_nodes
    expr = ast.expr
    imports = (ast.Import, ast.ImportFrom)
    while todo:
        node = todo.popleft()
        if isinstance(node, imports):
            yield node
            continue
        for child in iter_child_nodes(node):
            if not isinstance(child, expr):
                todo.append(child)


def _exports(tree, imported):
    # Check every import, but pass on only names another module can import. In source
    # order an unconditional binding replaces earlier ones, a conditional one may add
    # a source. A local binding can reach the module only through a global declaration.
    direct = set(tree.body)
    sources = {}

    def visit(node, scope=None):
        def bind(name, value=None):
            if scope is not None and name not in scope:
                return
            if isinstance(value, ast.Name):
                values = sources.get(value.id, ())
            elif isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name):
                values = [f"{module}.{value.attr}" for module in sources.get(value.value.id, ())]
            else:
                values = [value] if isinstance(value, str) else ()
            if node in direct:
                sources[name] = set(values)
            else:
                sources.setdefault(name, set()).update(values)

        if node in imported:
            for called, name in imported[node]:
                if called == "*":
                    for receiver in STAR_NAMES:
                        sources.setdefault(receiver, set()).add(name[:-1] + receiver)
                else:
                    bind(called, name)
            return
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            bind(node.name)
            scope = set()
        elif isinstance(node, ast.Global) and scope is not None:
            scope.update(node.names)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    bind(target.id, node.value)
            return
        elif (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
              and ast.unparse(node.test) in ("__name__ == '__main__'", "'__main__' == __name__")):
            for child in node.orelse:
                visit(child, scope)
            return
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, ast.expr):
                visit(child, scope)

    visit(tree)
    return sources


def import_errors(root):
    local = set()
    for path in source_files(root):
        if path.suffix != ".py":
            continue
        local.add(path.stem)
        local.update(path.relative_to(root).parts[:-1])
    allowed = sys.stdlib_module_names | local
    errors = []
    imports = {}
    exports = {}
    for folder in (*PRODUCT, "tests"):
        owners = RECOVERY if folder in PRODUCT else {}
        for path in python_files(root / folder):
            try:
                with tokenize.open(path) as fh:
                    tree = ast.parse(fh.read(), filename=str(path), feature_version=(3, 11))
            except (SyntaxError, UnicodeError) as exc:
                errors.append(f"{path.relative_to(root)}: invalid Python 3.11: {exc}")
                continue
            package = ".".join(path.relative_to(root).parts[:-1])
            # Only a module's own .py file is its owner; a script beside it is a caller.
            own = f"{package}.{path.stem}" if path.suffix == ".py" else None
            if path.name == "__init__.py":
                own = package
            recovery = {}   # line: owners of the helpers it from-imports
            imported = {}
            for node in _import_nodes(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                    module = None
                else:
                    names = [] if node.level else [node.module]
                    try:
                        module = importlib.util.resolve_name(
                            "." * node.level + (node.module or ""), package)
                    except ImportError:   # past the top-level package: it names no module
                        continue
                if owners:
                    # A script can import a sibling without the package prefix.
                    if module and not node.level and (path.parent / f"{module}.py").is_file():
                        module = f"{package}.{module}"
                    helpers = owners.get(module, ()) if module != own else ()
                    for alias in node.names:
                        if alias.name in helpers:
                            recovery.setdefault(alias.lineno, set()).add(module)
                        # Without "as", import a.b binds a.
                        if module:
                            name = f"{module}.{alias.name}"
                        else:
                            name = alias.name if alias.asname else alias.name.partition(".")[0]
                        called = alias.asname or name.rpartition(".")[2]
                        where = f"{path.relative_to(root)}:{alias.lineno}"
                        imports.setdefault(name, []).append((where, called))
                        imported.setdefault(node, []).append((called, name))
                for name in names:
                    if name.split(".")[0] not in allowed:
                        errors.append(f"{path.relative_to(root)}:{node.lineno}: import {name} "
                                      "is outside the standard library and repository")
            if own and imported:
                for called, sources in _exports(tree, imported).items():
                    for source in sources:
                        exports.setdefault(source, []).append(f"{own}.{called}")
            errors += [f"{path.relative_to(root)}:{line}: from-imports a recovery helper owned by "
                       f"{' and '.join(sorted(modules))}"
                       for line, modules in sorted(recovery.items())]
    # A module can pass on a name it imports (from agentkit.run import jobs).
    # Follow each such name once, independent of file order.
    pending = deque(CALLED.items())
    while pending:
        name, receivers = pending.popleft()
        pending.extend((target, receivers) for target in exports.pop(name, ()))
        for where, called in imports.pop(name, ()):
            if called not in receivers:
                errors.append(f"{where}: calls {name} {called}, "
                              "a name no boundary counts its helpers by")
    return errors


def cases_run(output):
    return sum(int(tally or explicit) for tally, explicit in re.findall(
        r"^Ran (\d+) tests? in [^\n]+$|^TESTS_RUN=(\d+)$", output, re.MULTILINE))


def smoke_runs(smoke, offline):
    """The test modules `bash tests/smoke.sh` runs in its plain mode or, `offline`, in the one
    AGENTKIT_SMOKE_OFFLINE=1 selects: every one it names outside a comment, a live check and
    the blocks that mode skips.  Both skip the argument blocks above the offline block; the
    plain mode skips the offline block, and the offline mode exits at its end.  The live checks
    (LIVE_CHECKS) run only in the live mode, AGENTKIT_SMOKE_LIVE=1, which tests/live.sh starts."""
    names, block, below, live = set(), None, False, False
    for line in smoke.splitlines():
        header = HEADERS.match(line + "\n")
        if header:
            live = header[1] in LIVE_CHECKS
        if live:
            continue
        opens = block is None and not below and line.startswith("if ") and line.endswith("then")
        if opens and "AGENTKIT_SMOKE_OFFLINE" in line:
            block, below = "offline", True
        elif opens and '"${1:-}"' in line:
            block = "argument"
        elif block and line == "fi":
            if block == "offline" and offline:
                break
            block = None
        elif (block is None or block == "offline" and offline) and not line.lstrip().startswith("#"):
            names.update(re.findall(r"\btest_\w+", line))
    return names


def _idle_wait(proc, began):
    """Elapsed seconds at the sample and the main thread's wait for CPU, if known."""
    try:
        if not os.environ.get("AK_ONLY") or proc.returncode is not None:
            return None
        own = host._usable_cgroup(host.process_cgroup())
        if not own:
            return None
        idle, _ = host._group_text(host.cgroup_path(own) / "cpu.idle", root=host.cgroup_path())
        if idle not in ("1", "1\n"):
            return None
        # A descendant can hold stdout open after the child exits. Only an unreaped
        # child still owns its pid, and only this worker can reap it after poll().
        pid = proc.pid
        if type(pid) is not int or pid <= 0 or proc.poll() is not None:
            return None
        stats, _ = host._group_text(host.PROC / str(pid) / "schedstat", root=host.PROC)
        # A busy thread can account for every instant up to the read, past the poll.
        elapsed = time.monotonic() - began
        if not re.fullmatch(r"[0-9]+ [0-9]+ [0-9]+\n?", stats or ""):
            return None
        ran, waited, _ = map(int, stats.split())
        if (ran + waited) / 1_000_000_000 <= elapsed:
            return elapsed, waited / 1_000_000_000
    except (AttributeError, OSError, TypeError, ValueError, OverflowError):
        pass
    return None


def run_file(root, path, env, recorded):
    """Run the file `path`, returning code None if stopped. No record means no limit."""
    began, stopped = time.monotonic(), False
    limit = max(LEAST, STRETCH * recorded) if recorded is not None else None
    credit = 0
    # Files can run beside smoke.sh in the same checkout. Their HOME and temp files must
    # not reach another file's sandbox; their bytecode is the piece's own (`env`).
    # tmux canonicalizes TMUX_TMPDIR; a long worktree path cannot hold its socket.
    # A process the file leaves behind may still write here as it goes: that fails no file.
    with tempfile.TemporaryDirectory(prefix="ak-test-file-", dir="/tmp",
                                     ignore_cleanup_errors=True) as sandbox:
        with subprocess.Popen([sys.executable, str(path.relative_to(root))], cwd=root,
                              env=dict(env, HOME=sandbox, TMPDIR=sandbox), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
            out = None
            while out is None:
                try:
                    out = proc.communicate(timeout=POLL)[0]
                except subprocess.TimeoutExpired as exc:
                    # Stopped, what it read is all where a process the file left holds its output
                    # open; once that is closed, the next call returns it all.
                    if stopped and not proc.stdout.closed:
                        out = exc.output or b""
                if stopped or limit is None:
                    continue
                elapsed = time.monotonic() - began
                if (out is None and not credit and elapsed > limit
                        and (sample := _idle_wait(proc, began))):
                    elapsed, waited = sample
                    credit = min(limit, waited)
                if elapsed > limit + credit:
                    stopped = True
                    proc.kill()     # what it left is its piece's to end, as when it ends itself
    code = None if stopped else proc.returncode
    return code, out.decode(errors="replace"), time.monotonic() - began


def failure(code, took, recorded):
    """Why a run that took `took` seconds and exited `code`, None where it was stopped, the
    record giving it `recorded` seconds, failed, as its lines say it."""
    if code is None:
        return f"stopped after {took:.0f}s, the record giving it {recorded:.1f}s"
    return f"{f'exit {code}' if code else 'no tests ran'} after {took:.0f}s"


def pool_limit(readings):
    """A live memory bound, serial while CPU is contended.

    Reserve each active file's whole peak, even before its children allocate.
    One is the progress floor on a small, unreadable or contended host: other work can keep
    the host contended longer than the gate waits for output, and a sweep that waited it out
    would never end. Absent pressure readings keep an otherwise larger pool serial.
    """
    pressure = host._reading(readings, "cpu_pressure", "slice_cpu_pressure")
    quota = host._reading(readings, "slice_cpu_quota")
    used = host._reading(readings, "slice_cpu_used")
    if ((pressure is not None and pressure > CPU_PRESSURE_MAX)
            or (quota is not None and used is not None and used >= quota)):
        return 1
    room = []
    free = host._reading(readings, "free_mb", "mem_available_mb", "mem_available")
    if free is not None:
        room.append(free)
    slice_used = host._reading(readings, "slice_memory_used_mb")
    slice_high = host._reading(readings, "slice_memory_high_mb")
    if slice_used is not None and slice_high is not None:
        room.append(slice_high - slice_used)
    limits = readings.get("unit_limits")
    if isinstance(limits, (tuple, list)):
        for entry in limits:
            unit = host._unit_memory({"unit_limits": [entry]})
            if unit is not None:
                room.append(unit[1] - unit[0])
    unit = host._unit_memory(readings)
    if unit is not None:
        room.append(unit[1] - unit[0])
    return max(1, int(min(room) / FILE_MEM_MB)) if room and pressure is not None else 1


def on_record():
    """Each test's seconds by ID as the file AK_TIMES names holds them."""
    record = os.environ.get("AK_TIMES", "")
    try:
        record = Path(record).read_text() if record else ""
    except OSError:
        pass    # an ak from before the file hands the record itself, as the variable's text
    return suite_times.read(record)


def costs(root, paths, times):
    """Each file in `paths`'s seconds by ID: as the record, `times`, holds them, else its size at
    the measured files' seconds a byte."""
    sizes = {str(path.relative_to(root)): path.stat().st_size for path in paths}
    measured = [name for name in sizes if name in times]
    rate = (sum(times[name] for name in measured)
            / (sum(sizes[name] for name in measured) or 1)) if measured else 1
    return {name: times.get(name, size * rate) for name, size in sizes.items()}


def main(root, others=None, *, early=()):
    """Run this piece's files. `early`, the same test IDs in every piece's process, have a whole
    run's first pieces to themselves (`shares`) once the record holds any file's seconds."""
    try:
        number, total = shard()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    only = listed()
    imports = [IMPORTS] if only is None or IMPORTS in only else []
    name_failed(imports, "AK_RAN")
    began = time.monotonic()
    errors = import_errors(root) if imports else []
    if errors:
        for error in errors:
            print(f"FAIL  {error}", flush=True)
        name_failed(imports)
        return 1
    for test in imports:
        print(suite_times.passed(test, time.monotonic() - began), flush=True)
    tests = root / "tests"
    # smoke.sh runs in the mode this caller's environment gives it; a file AK_ONLY lists runs
    # here even where smoke.sh would run it, as the list can leave smoke.sh out.
    skip = set(STATIC_CHECKS) | (smoke_runs((tests / "smoke.sh").read_text(),
                                            os.environ.get("AGENTKIT_SMOKE_OFFLINE", "0") == "1")
                                 if only is None else set())
    times = on_record()
    cost = costs(root, sorted(path for path in tests.glob("test_*.py") if path.stem not in skip
                              and (only is None or str(path.relative_to(root)) in only)), times)
    if only is None:
        # Exclude everything smoke runs before dividing the rest, regardless of its piece.
        # With no file measured the costs are bytes, no work to divide pieces by.
        owners = shares(cost, total, early=early if cost.keys() & times.keys() else ())
        cost = {test: seconds for test, seconds in cost.items() if owners[test] == number}
    todo = sorted(cost, key=lambda name: -cost[name])
    # One bytecode cache for the piece: each file compiling all of agentkit again cost
    # about three quarters of a short file's CPU. No other piece writes or reads it. It is in
    # the checkout, where the boxes the files start see it: a box has its own /tmp. A process
    # a file leaves behind may still compile into it as it goes; the loop removes the rest.
    pycache = tempfile.TemporaryDirectory(prefix=".ak-test-pycache-", dir=root,
                                          ignore_cleanup_errors=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENTKIT_", "AK_"))}
    # This checkout's code and shims are under test, never the ones installed on the caller's
    # PATH: a test's own shim takes the first `git` after it for the real one.
    installed = str(guard.shim_dir())
    env["PATH"] = os.pathsep.join(part for part in env.get("PATH", "").split(os.pathsep)
                                  if part != installed)
    # The caller's Go build cache, which a check's box names, stays its own: a turn's box shows one
    # beneath writes kept on disk (`box._warm`), and unmounting that waits until everything the
    # host has written there is synced: seconds or more on a busy one, twice a fake turn.
    env.pop("GOCACHE", None)
    env["PYTHONPYCACHEPREFIX"] = pycache.name
    pending = iter(todo)
    name = next(pending, None)
    again, failed, flaky, jobs = [], [], [], 0
    with pycache, ThreadPoolExecutor(max(1, len(todo))) as pool:
        running = {}
        while name is not None or running:
            for done in [job for job in running if job.done()]:
                file = running.pop(done)
                code, out, took = done.result()
                if code == 0 and cases_run(out) > 0:
                    print(suite_times.passed(file, took), flush=True)
                else:
                    again.append((file, out))
                    # Said now: its re-run waits for the pool, which can outlast the silence limit.
                    print(f"RETRY {file}: {failure(code, took, times.get(file))}, "
                          "runs again alone once the others end", flush=True)
            if name is not None:
                # ak's places run as many pieces as the cores fit: pieces sizing their own pools
                # read the same calm moment and widen together. Only a whole run decides alone;
                # ak runs AK_ONLY's tests, a round's among them, beside others on no turn.
                # One start per sample lets its startup show in the next CPU reading;
                # submitting every file at once would bypass later pressure and memory changes.
                serial = total > 1 or only is not None
                if len(running) < (1 if serial else pool_limit(host.host_readings(
                        slice_dir=orch.slice_cgroup, pressure_window=POLL, all_limits=True))):
                    if only is None:
                        name_failed([name], "AK_RAN")
                    running[pool.submit(run_file, root, root / name, env,
                                        recorded=times.get(name))] = name
                    jobs = max(jobs, len(running))
                    name = next(pending, None)
            if running:
                wait(running, timeout=POLL, return_when=FIRST_COMPLETED)
            elif name is not None:
                time.sleep(POLL)
        # Under load a timing test fails by chance: the gate would run the whole piece again
        # for it, so each failed file first runs once more with no other file beside it.
        if again and others is not None:
            os.read(others, 1)  # end-of-file: what landing.py ran beside the pool has ended
        for name, out in again:
            code, rerun, took = run_file(root, root / name, env, recorded=times.get(name))
            if code == 0 and cases_run(rerun) > 0:
                flaky.append(name)
                print(suite_times.passed(name, took))
                print(f"flaky: {name} failed, then passed on its re-run")
            else:
                failed.append(name)
                out = rerun
                print(f"FAIL  {name}: {failure(code, took, times.get(name))}, its last lines:")
            print("\n".join(f"      {line}" for line in out.splitlines()[-TAIL:]), flush=True)
    passed = f"{len(todo) - len(failed)} passed" + (f" ({len(flaky)} flaky)" if flaky else "")
    print(f"test files: {passed}, {len(failed)} failed, {jobs} at once, "
          f"{time.monotonic() - began:.0f}s")
    name_failed(failed)
    name_failed(flaky, "AK_FLAKY")
    if only is not None:
        name_failed((test for test in only if test in cost), "AK_RAN")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else REPO,
                  *map(int, sys.argv[2:3])))
