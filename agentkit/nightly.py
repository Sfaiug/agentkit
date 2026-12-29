"""A project's failed night starts one reviewed fix by itself, and nobody is told.

A project's merge gate may run only part of the suite its own host runs at night, and nobody reads
a failed night: the owner decided on 2 Nov 2026 that ak does.  Its `nightly:` names a command that
prints the newest night as JSON and exits 0, other fields ignored:
`{"started": "<names the night>", "passed": false, "failed": ["tests/a.py::b"]}`.

Hidden here: reading that, every EVERY at most, in each checkout declaring it on its default
branch; what makes a night usable; the fix run's task, the file of names its done-when hands
the project's suite, what hands them to it on a suite helper (`selection`), and what tells that
check from any other on the target (`target_check`); and state/nightly.json, holding by checkout
when its night was last read (`asked`) and the last night a run started for.  Whatever starts no
run leaves no mark, so the next read tries again.
"""

import hashlib
import json
import os
from pathlib import Path
import time

from . import config, gate, gitcall, handback, orch, record, run, task as taskfile

EVERY = 3600    # how often a checkout's night is read
CEILING = 60    # a read still running then fails
# The most names a fix run's check takes: a shell line has a limit, more failures than that
# usually share a cause, and the next night names what is left.
FIRST = 100


def tick(log):
    """The tick's pass: each checkout's night read, once every EVERY.  Each keeps its own stamp,
    taken as its read starts: a slow read before it must not shorten its hour."""
    path = config.STATE / "nightly.json"
    try:
        record = dict(json.loads(path.read_text()))
    except (OSError, TypeError, ValueError):
        record = {}
    # A number is the one stamp the version before kept: every checkout's, until it has its own.
    before = record.get("asked")
    record["asked"] = asked = before if isinstance(before, dict) else {}
    # Which goes first decides nothing, each stamp being its own; last name first only because the
    # check this fix landed under counts on the first name's slow read coming after the others.
    for checkout in reversed(orch.checkouts()):
        now, last = time.time(), asked.get(str(checkout), before)
        if isinstance(last, (int, float)) and 0 <= now - last < EVERY:
            continue
        asked[str(checkout)] = now
        started = _read(checkout, record.get(str(checkout)), log)
        if started:
            record[str(checkout)] = started
        orch.replace_file(path, json.dumps(record).encode())


def _one_line(value):
    """Whether a night's value can stand as one line of a task, or of the file of names."""
    return isinstance(value, str) and len(value.strip().splitlines()) == 1


def _read(checkout, handled, log):
    """The checkout's night once a run started for it, `handled` being the last that did; None
    for all else, with one line logged where something is wrong."""
    env = gitcall.project_env(checkout)
    command = gitcall.declared_at(checkout, config.RULES_REF, "nightly", env=env)
    if not command:
        return None
    night, why = gitcall.project_answer(command, checkout, CEILING, "nightly")
    started = night.get("started") if isinstance(night, dict) else None
    if not _one_line(started) or not isinstance(night.get("passed"), bool):
        log(f"WARN {checkout.name}: its night is unread: {why or 'no usable JSON'}")
        return None
    if night["passed"] or started == handled:
        return None
    failed = night.get("failed")
    names = [n.strip() for n in failed if _one_line(n)] if isinstance(failed, list) else []
    tests = gitcall.declared_at(checkout, config.RULES_REF, "tests", env=env)
    try:
        if not names or not tests:
            raise config.Error("no tests: to check a fix by" if names else "no failures named")
        fix = _start(checkout, started, names, tests)
    except (config.Error, OSError) as exc:
        log(f"WARN {checkout.name}: no fix run for its night {started}: {exc}")
        return None
    log(f"{checkout.name}: its night {started} failed; {fix} fixes it")
    return started


def _start(checkout, started, names, tests):
    """The night's fix run, started on no seat; its id.  `ak run` refuses this where the owner
    marks nobody to execute (a seat's orchestrator then builds its own work), so the run is bound
    to the marked executors, else that orchestrator, and to the marked reviewers."""
    task = _write_task(checkout, started, names, tests)
    meta, body, title = taskfile.parse_task(task)
    commands = taskfile.done_when(body, task)
    cfg = config.load()
    repo = run.launch_checkout(task)
    refusal = run.launch_refusal(meta, commands, task, cfg, repo)
    rivals = run.already_under_way(task, repo, title, commands)
    if refusal or rivals:
        raise config.Error(refusal or f"{rivals[0]['id']} is under way")
    _seed_cost(checkout, commands, tests)
    defaults = config.run_defaults(cfg)
    workers = defaults["workers"] or [defaults["orchestrator"]]
    directory = handback.free_run_dir(gitcall.slugify(title))
    directory.mkdir(parents=True)
    (directory / "task.md").write_text(task.read_text())
    (directory / "log.txt").touch()
    run.launch_for_seat(directory, {**defaults, "workers": workers,
                                    "reviewers": defaults.get("reviewers", workers)},
                        {"night": started, "night_names": names[:FIRST], "night_tests": tests,
                         "repo": str(checkout)}, cfg, task_file=task, pick_first=True)
    return directory.name


def _seed_cost(checkout, commands, tests):
    """Give the fix's `AK_ONLY` command the suite's measured CPU and memory under the exact
    receipt checkout, leaving `# once` alone where landing reads a different main checkout."""
    if len(commands) != 1 or not isinstance(commands[0], str):
        return
    command, once = taskfile.split_once(commands[0])
    target = checkout
    if once:
        try:
            raw = os.fspath(checkout)
            if not isinstance(raw, str) or not raw:
                return
            target = Path(raw).resolve()
            main = gitcall._repository_paths(
                target, env=gitcall.project_env(target))[0].resolve()
        except (record.StopRequested, gitcall.Stopped):
            raise
        except (config.Error, OSError, RuntimeError, TypeError, ValueError):
            return
        if main != target:
            return
    gate.inherit_suite_cost(command, tests, target, exact=True)


def _names_file(task):
    return Path(task).with_suffix(".names")


def _listed(names):
    return "".join(f"{name}\n" for name in names).encode()


def target_check(state, task, every):
    """(the project's suite, the tests) where `every`, the checks each round of the run `state`
    records takes, and its `task` hold just the line `_write_task` wrote for a suite cut by
    AK_SHARD, its file of names unchanged; None for any other check, which runs as it is written.
    Both are the record's, never read out of the line: that cannot tell where the suite ends and
    a command added to it starts. A record from before `night_tests` matches nothing."""
    try:
        tests, names = state["night_tests"], state["night_names"]
        listed = _names_file(state["task_file"])
        written = [gate.exporting(listed, tests)]
        if (names and gate.names_shard(tests) and every == written
                and taskfile.done_when(taskfile.parse_task(task)[1], task) == written
                and listed.read_bytes() == _listed(names)):
            return tests, names
    except (config.Error, KeyError, OSError, TypeError, ValueError):
        pass
    return None


def selection(command):
    """(the line, the tests) a suite helper's piece runs for `command`, the check of a night's fix
    run that has not ended; None for any other command. The file the check exports is on this
    machine alone: there the line reads the one its parcel brings (`gate.pinned`), and runs nothing
    without one, as the suite would then run whole. The tests are those the run's record was
    launched with, never what a line or a file says. It asks every run, as a landing checks the
    commands of several under the name of one."""
    for _, state in record.unended() if command.startswith(gate.EXPORTS) else ():
        names = state.get("night_names")
        if names and command.startswith(
                export := gate.exporting(_names_file(state["task_file"]), "")):
            return f': "${{AK_ONLY:?}}"; {command.removeprefix(export)}', names
    return None


def _write_task(checkout, started, names, tests):
    """The fix run's task and the file of names its done-when exports as `AK_ONLY`, the contract
    a red piece's retry uses (`worker.boxed`); the task's path. Their names hash what the night
    says, so a read writing them, refused or not, never changes a running fix's list."""
    held = hashlib.sha256(json.dumps([started, names]).encode()).hexdigest()[:16]
    task = config.HOME / "tasks" / checkout.name / f"night-{held}.md"
    task.parent.mkdir(parents=True, exist_ok=True)
    orch.replace_file(_names_file(task), _listed(names[:FIRST]))
    listed = "".join(f"- {name}\n" for name in names)
    task.write_text(f"---\nrepo: {checkout}\n---\n"
                    f"# Fix the tests {checkout.name}'s last night failed\n\n"
                    f"The night {started} failed these tests:\n\n{listed}\n"
                    f"The command below runs the first {FIRST} at most; the next night names what "
                    f"is left.\n\n{taskfile.FIX_THE_COMMAND}\n\n## Done when\n```bash\n"
                    f"{gate.exporting(_names_file(task), tests)}\n```\n")
    return task
