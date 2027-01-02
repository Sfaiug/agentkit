"""Check parked landing-line stacks and wake each run to deliver or fix its own work.

Green evidence names the tested tree, including for stacks it covers. A red stack
after a green one blames its newest member, whose fixer waits until the runs ahead of it in
that stack have left the line, unless the tests it failed fail again on the target's tip with
it alone; later stacks are rebuilt without it, by the next pass where the target moved meanwhile.
A red suite piece runs again on the target's tip alone before anyone is blamed: red there
pauses the line on the retry ladder, and red through the ladder is the target's own and
gets one repair, at once where the tests that failed it fail again there alone.  So does a
file whose tests failed, then passed, on two trees (`_flaked`).  The lander never owns a member's
process or delivery.  Merges that went ahead of the suite are proven behind it (`_prove_tip`).
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, contextmanager, nullcontext, suppress
import copy
import fcntl
from fractions import Fraction
import functools
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from . import (behind, change_rules, check_activity, config, gitcall, landing_history, look,
               prompts, record, suite_maintenance, suite_times, transitions, turns, update, versions)

KEEP = 24 * 3600    # a recorded tree older than a day lands through its own suite again
CHECKED = 60        # a pass shorter than a minute checked nothing: it says nothing of the pace
FLAKY = 7 * 24 * 3600   # a file's tests failing, then passing, on two trees this close get one
                        # repair, which holds the file as long unless a change editing it merges
# A stack's scratch checkout says so in its own git directory, naming the checker that made it:
# one a killed checker left goes when a checker next starts a pass (`_clear_left`), or with gc a
# day unused, whatever it holds, and no other checkout for it.
SCRATCH_MARK = "ak-lander-scratch"
WAKE = 10           # a blamed run waits at most this long once no run it waits on is in line
BATCH = 2 * 3600    # on a busy host a whole suite waits at most this long for company,
COMPANY = 3         # and at most this many times its last green check (`gate.green_seconds`):
# two hours were sized on suites of some 40 minutes, and one of 94 seconds waited 2 h 02 min.
# Waiting three times its length, a suite holds the host a quarter of the time at most, as two
# hours held those; the owner chose "3x own check" (18 Nov 2026).
IDLE_SPAN = 60      # the seconds a mean of the host's idle processors spans at least: a run's end
                    # leaves its processors idle for about a minute before waiting work takes
                    # them (16 Nov 2026, #3746)


def _trees(turn, kind="trees"):
    path = turn.with_suffix(".green")
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return path, {}
    kept = data.get(kind) if isinstance(data, dict) else None
    now = time.time()
    # Red probes do not age out into duplicate repairs; each tick checks the receipt.
    return path, {tree: entry for tree, entry in (kept or {}).items()
                  if isinstance(entry, dict)
                  and (kind == "red" or now - entry.get("at", 0) < KEEP)}


def passed(turn, tree):
    """The suite evidence for `tree` on `turn` -- `leader`, `tested`, `at`, `code` -- or None."""
    return _trees(turn)[1].get(tree)


def _red(turn, tree):
    """The tree whose target red `tree` has, its own or one it landed over (`as`), and that red."""
    reds = _trees(turn, "red")[1]
    root = (reds.get(tree) or {}).get("as", tree)
    red = reds.get(root)
    return root, None if red is None or "as" in red else red


def red_tests(turn, tree):
    """The tests the line holds its target at `tree` red on by name (`_red`)."""
    return (_red(turn, tree)[1] or {}).get("tests", [])


@functools.cache
def _code():
    """The ak commit this lander checks under: what another commit's lander saw holds only once
    both commits passed a check of the line (`_answering`)."""
    from . import run
    try:
        return run.git(config.REPO, "rev-parse", "HEAD")
    except config.Error:
        return None


def _answering(turn, kind):
    """The evidence of `kind` that answers this lander: its own commit's, and another's once
    that commit and this one each passed a check of the line -- an ak update that breaks the
    checks themselves passes none, so nothing seen before it or under it is trusted."""
    passing = ({entry.get("code") for entry in _trees(turn)[1].values()}
               | set(_trees(turn, "passed")[1])) - {None}
    return {tree: entry for tree, entry in _trees(turn, kind)[1].items()
            if entry.get("code") == _code()
            or {entry.get("code"), _code()} <= passing}


def note(turn, trees, leader, *, checks=(), tested=None, at=None, code=None, red=None,
         red_stacks=None, delivery=None, unsplit=()):
    """Keep stack evidence, with the `checks` it ran and the lander `code` that ran them,
    separately from target probes awaiting their repair.  A pass a later one of the same tree
    replaces stays on record as its code's (`passed`), as it still proves that code passed the
    line.  Evidence kept again from an earlier pass (`at`) keeps that pass's code.  A newly
    executed passing batch's final entry may also keep `delivery` (`members` and `trees` in
    tested stack order)."""
    # Runs check beside the lander and each other; only the evidence write is serialized.
    with turn.with_suffix(".green.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path, kept = _trees(turn)
        failed = {} if red_stacks == {} else _trees(turn, "red_stacks")[1]
        repairs = _trees(turn, "red")[1]
        passes = _trees(turn, "passed")[1]
        for old in (kept[tree] for tree in trees if kept.get(tree, {}).get("code")):
            passes[old["code"]] = {"at": max(old["at"], passes.get(old["code"], {}).get("at", 0))}
        checked_at = time.time() if at is None else at
        modes = {"unsplit": sorted(set(checks) & set(unsplit))} if unsplit else {}
        kept.update({tree: {"at": checked_at, "tested": tested or tree, "leader": leader,
                            "checks": list(checks), **modes, "code": _code() if at is None else code,
                            **({"delivery": delivery} if delivery and at is None and tree == tested
                               else {})}
                     for tree in trees})
        for tree, entry in (red or {}).items():
            if entry is None:
                repairs.pop(tree, None)     # the target's tip passed the piece again
            else:
                repairs[tree] = entry
                kept.pop(tree, None)     # a target found red holds no earlier pass
        failed.update({tree: {"at": time.time(), **fix, "checks": list(checks), **modes, "code": _code()}
                       for tree, fix in (red_stacks or {}).items()})
        for tree in trees:
            failed.pop(tree, None)
        fresh = path.with_name(path.name + ".new")
        fresh.write_text(json.dumps({"trees": kept, "red": repairs,
                                    "red_stacks": failed, "passed": passes}))
        fresh.replace(path)


@contextmanager
def _pass(turn):
    """The line's singleton flock, and the time each held pass takes: its start and process
    while it runs, then the last 20 that checked something.  While this process holds it, the
    pass's own: `fruitless`, how many passes before it in a row checked something and moved
    nobody, a pass whose process died mid-check one of them unless its record says it `moved`,
    and `moved`, None until it checks members, then whether it wrote one a verdict, and `waited`,
    whether it ended holding a whole suite off for company (`_waits_for_company`) or as a green
    delivery ahead changed, and `idle`, the reading of the host it keeps (`_idle_mean`).  A pass that
    only waited counts for neither, and one that held a suite off neither, nor among the last
    20: a busy host holds one off at every retry, and their time would set the pace `stuck`
    reads."""
    from . import host
    with turn.with_suffix(".lander.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        kept = passes(turn)
        took = kept.get("took") or []
        held = SimpleNamespace(moved=None, fruitless=0 if kept.get("moved") else kept.get(
            "fruitless", 0) + bool(kept.get("started") and not record.process_active(kept)),
            waited=False, idle=host.IdleReading.of(kept.get("idle")), next_idle=None, suite_hold=None,
            prior_hold=kept.get("held_stack"), held_stack=None,
            carried=kept.get("carried") if isinstance(kept.get("carried"), dict) and kept.get("carried") else None)
        counted = {"fruitless": held.fruitless} if held.fruitless else {}
        started = time.time()
        held.start = {"took": took, **counted, "started": started, **record.process_owner()}
        # Keep the last decision visible while we look again. Only a fresh refusal
        # carries it past the end of this pass.
        if kept.get("suite_hold"):
            held.start["suite_hold"] = kept["suite_hold"]
        if held.carried:
            held.start["carried"] = held.carried
        _keep_passes(turn, held.start)
        try:
            yield held
        finally:
            spent = time.time() - started
            checked = spent >= CHECKED and not held.waited
            fruitless = 0 if held.moved else held.fruitless + (held.moved is False and checked)
            idle = held.idle if held.waited else held.next_idle
            _keep_passes(turn, {"took": (took + [spent])[-20:] if checked else took,
                                **({"fruitless": fruitless} if fruitless else {}),
                                **({"suite_hold": held.suite_hold} if held.suite_hold else {}),
                                **({"held_stack": held.held_stack} if held.held_stack else {}),
                                **({"carried": held.carried} if held.carried else {}),
                                **({"idle": idle._asdict()} if idle else {})})


def passes(turn):
    """The line's passes (`_pass`): `took`, the seconds of its last passes that checked
    something, `fruitless` while the last of those moved nobody, `idle` where a suite still waits,
    `held_stack` where the last held a suite off, `carried` leads from a moved target,
    `suite_hold` for display only, and while one runs its `started`, process and, once it wrote
    a verdict, `moved`."""
    try:
        data = json.loads(turn.with_suffix(".passes").read_text())
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _keep_passes(turn, data):
    path = turn.with_suffix(".passes")
    fresh = path.with_name(path.name + ".new")

    def write():
        fresh.write_text(json.dumps(data))
        fresh.replace(path)

    optional = ("suite_hold", "held_stack", "carried")
    if any(key in data for key in optional):
        with check_activity._optional():
            return write()
        for key in optional:
            data.pop(key, None)
    write()


@check_activity._optional()
def _admitted(turn, held, snapshots):
    # Queuing at the gate can take hours. A split batch may still have members
    # waiting for room, each with its original start.
    if not (previous := held.start.get("suite_hold")):
        return
    members = previous["members"]
    before = len(members)
    for directory, _ in snapshots:
        members.pop(directory.name, None)
    if len(members) != before:
        if not members:
            del held.start["suite_hold"]
        _keep_passes(turn, held.start)


def member(state):
    """Whether a record holds a place in its line: parked, or a green delivery that continues
    itself."""
    wait = state.get("waiting_on")
    return (isinstance(wait, dict) and not state.get("merged")
            and (state.get("state") == "waiting" or _continues(state, wait))
            and isinstance(wait.get("line"), str)
            and record.finite_number(wait.get("joined")))


def _continues(state, wait):
    # A parked record is judged from itself alone: only a delivery continuing itself asks
    # handback, so judging a snapshot (`release_batch.prefix`) opens no module.
    from . import handback
    return (green_delivery(wait) and state.get("state") not in record.ENDED
            and handback.followup_open(state)
            and (record.process_active(state) or transitions.tick_resumes(state)))


def _class(state):
    """A shortened pass must reach a held install's fix or a confirmed target failure
    before flaky repairs.  Then come first seats unless the line failed them twice
    (`deliver.rejoin_line`), then ordinary work."""
    repair = state.get("repair")
    flaky = isinstance(repair, dict) and repair.get("flaky")
    if (repair and not flaky) or update.first_place(state):
        return 0
    if flaky:
        return 1
    return 2 if _first(state) else 3


def _first(state):
    return state.get("landing_reds", 0) < 2 and transitions.launched_first(state)


def first_waits(turn):
    """Whether a change launched under a name marked first waits in the line `turn` for a check."""
    return any(_first(state) for _, state in line(turn) if unchecked(state["waiting_on"]))


def line(turn):
    """Green deliveries in tested stack order, then join order within each priority (`_class`).
    Everyone behind the target's repair is checked on its stack with none of the target's
    failures excused (`holding`).  The records are shared by all readers, so only read."""
    members = [(directory, state) for directory, state in record.unended_or_snapshot()
               if member(state) and state["waiting_on"]["line"] == turn.name]
    deliveries = {directory.name: state["waiting_on"]["land"] for directory, state in members
                  if green_delivery(state["waiting_on"])}
    # A repaired member keeps its join place behind the deliveries its tree includes.
    # A predecessor's replacement verdict does not stand in for its earlier tested tree.
    return sorted(members, key=lambda member: (
        not green_delivery(member[1]["waiting_on"]),
        sum(deliveries.get(name) == tree
            for name, tree in member[1]["waiting_on"].get("after", {}).items())
        if green_delivery(member[1]["waiting_on"])
        else _class(member[1]),
        member[1]["waiting_on"]["joined"], member[0].name))


def unchecked(wait):
    """Whether `wait`'s member has no verdict yet: it waits for the check under way in its line,
    whichever changes that holds, as the next starts only behind it."""
    return not {"land", "fix"} & wait.keys()


def green_delivery(wait):
    """A green delivery stays ahead: the stacks behind it are the ones that can land."""
    return "land" in wait and "fix" not in wait


def red_stack(wait):
    """Whether the lander found `wait`'s member red on top of runs ahead of it, named in its
    `after`.  Its fixer works on the member's branch rebased onto the target, which holds
    none of their changes until they land, so it waits for them to leave the line before
    waking to fix.  A delivery's red required checks keep `land` beside their `fix`: theirs."""
    return "fix" in wait and "land" not in wait and bool(wait.get("after"))


def red_behind(wait, names):
    """Whether a `red_stack` verdict still waits on runs in the line, `names`."""
    return red_stack(wait) and bool(wait["after"].keys() & names)


@contextmanager
def _waking(turn, log):
    """The pass's `wake`: each parked member of the line as it stands with a `fix` that waits
    on no run in it (`red_behind`) is woken, once a pass.  Asked as the pass starts and ends,
    for each verdict it gives, and every WAKE seconds while it runs: the runs ahead leave on
    their own time, and one check holds a pass for hours (a run blamed behind runs that all
    merged at 20:26 waited past 22:40 for the next pass, 5 Nov 2026).  Each wake ends with
    the line's next delivery (`deliver_next`)."""
    from . import watch
    # a resume takes its record a moment after its start, and one refused leaves it parked:
    # that one the next pass wakes again
    woken, launched, done = set(), {}, threading.Event()

    def wake():
        members = line(turn)
        names = {directory.name for directory, _ in members}
        for directory, state in members:
            if (state.get("state") == "waiting" and "fix" in state["waiting_on"]
                    and not red_behind(state["waiting_on"], names)):
                # `woken` under the run's own lock: two threads of the pass wake it once
                with record.recovery_lock(directory):
                    if (directory.name not in woken and record.read_state(directory) == state
                            and not record.process_active(state)):
                        woken.add(directory.name)
                        watch.launch_resume(directory.name, log)
        deliver_next(turn, log, launched, members)

    def watching():
        while not done.wait(WAKE):
            wake()

    wake()
    watcher = threading.Thread(target=watching, daemon=True)
    watcher.start()
    try:
        yield wake
    finally:
        done.set()
        watcher.join()
    wake()


def landing_anew():
    """Names of the runs their line passed that land anew, outside the merge lock: rebased onto a
    target that moved, their own checks run again (`deliver.land_from_line`); one at its fixer is
    none.  Those checked on top of one hold no place meanwhile and are not woken: they would find it
    not landed and go back for another suite, as 23 of a green 24 did in 3 min (29 Dec 2026)."""
    return {directory.name for directory, state in record.unended_or_snapshot()
            if state.get("line_pass") and state.get("state") == "running"
            and state.get("step") in ("merge", "done-when") and not (state.get("merged") or state.get("on_target"))}


def deliver_next(turn, log=lambda _: None, launched=None, members=None):
    """Wake the line's head, its first green delivery, once it is parked with no process and
    no resume of it is coming up; no other delivery is woken for its place.

    Only the head takes the merge lock (`deliver.members_ahead`): each delivery woken behind
    it only polls for its turn.  On 13 Nov 2026 a green stack of 41 woke 41 runs, the load
    went from 125 to 215 on 18 cores and one merged every ~100 s (7 in 12 min), against 15 to
    25 s uncontended.  Asked by each wake of a pass (`_waking`), the one after each verdict
    too, and by each delivery as it ends (`deliver.land_from_line`), handing on the turn.
    A resume coming up writes the run's log (`watch.resumes`) until it takes the record or
    ends; a terminal's only follows the run it started, as long as the run waits in line.
    `launched` holds the (pid, identity) of each head a pass woke while that process lives:
    one refused or dead is woken again at the pass's next wake."""
    from . import host, watch
    try:
        members = line(turn) if members is None else members
        ready = [(d, s) for d, s in members if green_delivery(s["waiting_on"])]
        # A long check wakes every WAKE seconds. Only a predecessor can justify a second scan.
        anew = landing_anew() if any(s["waiting_on"].get("after") for _, s in ready) else set()
        green = [(d, s) for d, s in ready if anew.isdisjoint(s["waiting_on"].get("after", ()))]
        if not green:
            return False
        head, state = green[0]
        # under the run's own lock, as `_waking`'s: two threads of a pass wake it once
        with record.recovery_lock(head):
            pid, identity = (launched or {}).get(head.name, (None, None))
            if ((identity is not None and host.process_identity(pid) == identity)
                    or state.get("state") != "waiting"
                    or record.read_state(head) != state or record.process_active(state)
                    or any(writes for _, writes in watch.resumes(head).values())):
                return False
            pid = watch.launch_resume(head.name, log)
            if not pid:
                return False
            if launched is not None:
                launched[head.name] = (pid, host.process_identity(pid))
        log(f"{head.name} delivers next in {turn.name}, {len(green) - 1} waiting behind it")
        return True
    except (OSError, config.Error) as exc:
        log(f"WARN could not wake the next delivery in {turn.name}: {exc}")
        return False


def _lander_name(turn):
    return f"agentkit-lander-{turn.stem.removeprefix('.merge-')}-"


def _lander_weight(turn, log):
    """An older caller can start today's checker at yesterday's much higher CPU weight."""
    from . import host, orch, run
    if not (relative := host._usable_cgroup(host.process_cgroup())):
        return
    unit = host.cgroup_path(relative)
    if (re.fullmatch(re.escape(_lander_name(turn)) + r"[0-9]+\.(scope|service)", unit.name)
            and unit.parent == orch.run_slice_cgroup()
            and (host._direct_weight(host._read_counter(unit / "cpu.weight")) or 0) > host.CPU_WEIGHT_MAX):
        try:
            run.set_property(unit.name, "CPUWeight", host.CPU_WEIGHT_MAX, log)
        except OSError as exc:
            log(f"WARN could not set CPU weight on {unit.name}: {exc}")


def start_line(turn, log=lambda _: None):
    """Start a fresh checker when no pass is running; the tick and every follower of a
    member (`job.job_await`) retry a missed start."""
    from . import host, orch, run, worker
    turn = Path(turn)
    if turn.parent != config.RUNS or not turn.name.startswith(".merge-"):
        return False
    try:
        with turn.with_suffix(".lander.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            members = line(turn)
            if not any(state.get("state") == "waiting" and not record.process_active(state)
                       for _, state in members) and not behind.owed(turn):
                return False
        # The suite gets the run's derived allowance or the largest recorded need,
        # never the small scope of the run or tick that happened to start this pass.
        readings = host.host_readings(slice_dir=orch.slice_cgroup)
        total = host._reading(readings, "mem_total_mb", "total_mb", "mem_total")
        ceiling = orch.slice_memory_max_mb(total) or total
        caps = [value for _, state in members for key in ("memory_cap_mb", "peak_rss_mb")
                if type(value := state.get(key)) in (int, float)
                and math.isfinite(value) and value > 0]
        if ceiling and ceiling > 0:
            caps.append(run.memory_cap_mb(ceiling))
        # Every passed run waits behind this check: it outweighs every run for the CPU, and,
        # never niced as runs are, does so where no scope weighs it too.
        properties = ("-p", f"CPUWeight={host.CPU_WEIGHT_MAX}")
        if caps:
            _, properties = run.run_scope_limits(cap_mb=math.ceil(max(caps)),
                                                 cpu_weight=host.CPU_WEIGHT_MAX)
        env = gitcall.handoff_env()
        # This work outlives its caller and must not belong to the caller's stop sweep,
        # nor inherit a caller's checkout or config-file selector.
        for key in (worker.RUN_MARKER, "AK_PARENT_RUN", "AK_RUN_LOG", "AK_RUN_ROLE",
                    config.JOB_DIR_ENV, config.SESSION_ENV, config.UNATTENDED_ENV,
                    *gitcall.CHECKOUT_ENV):
            env.pop(key, None)
        env["AK_RUN_DEPTH"] = "0"
        return orch.start_in_slice(
            [sys.executable, str(versions.installed_ak()), "run", "--lander", turn.name],
            f"{_lander_name(turn)}{time.time_ns()}",
            env, turn.with_suffix(".log"), log, target_slice=orch.run_slice_name(),
            properties=properties)
    except (OSError, config.Error) as exc:
        log(f"WARN could not start lander for {turn.name}: {exc}")
        return False


def paused(red):
    """Whether a red target entry holds the line on the retry ladder: probed red on the
    target's tip alone, with no repair started and the ladder not yet climbed.  An entry an
    earlier lander kept counts no probes: it is the target's own, as that lander judged."""
    return (bool(red) and not red.get("run")
            and 0 < red.get("probes", 0) <= len(turns.TRANSIENT_BACKOFF))


def _scratch(repo, commit, opened, *, env=None):
    """A scratch checkout of `commit`, removed when `opened` closes, or None with why not."""
    from . import run
    config.WT.mkdir(parents=True, exist_ok=True)
    scratch = Path(opened.enter_context(tempfile.TemporaryDirectory(dir=config.WT, prefix="land-")))
    opened.callback(os.close, os.open(scratch, os.O_RDONLY))
    code, out = gitcall.add_worktree(repo, scratch, "--detach", commit, mark=SCRATCH_MARK, env=env)
    opened.callback(run.git_out, repo, "worktree", "remove", "--force", str(scratch),
                    env=gitcall.project_env(repo) if env is None else env)
    return (scratch, "") if not code else (None, f"[exit {code}]\nERROR: checkout of {commit} failed\n{out}")


def _clear_left():
    """Remove each scratch checkout (`_scratch`), of any line, whose checker is gone: a killed
    one removes none of its own (two left 187, about 28 GiB, 10 Nov 2026).  One whose mark names
    no maker yet is gc's."""
    for scratch in config.WT.glob("land-*"):
        env = gitcall.project_env(scratch)
        try:
            maker = json.loads((gitcall.git_dir(scratch, env=env) / SCRATCH_MARK).read_text())
        except gitcall.Stopped:
            raise
        except (config.Error, OSError, ValueError):
            continue
        if isinstance(maker, dict) and not record.process_active(maker):
            # twice: one killed before `add_worktree` unlocked it is still locked as its own
            gitcall.git_out(scratch, "worktree", "remove", "--force", "--force", str(scratch),
                            env=env)


def _isolation(directory, state, covered):
    members = [(directory, state)] if covered is None else covered
    return check_activity.prepare(members, isolating=True)


def _repeats(marks, exits):
    """Whether the one piece a check ran failed on every go, more than one, each ended by its
    runner. A hang (`gate.unfinished`) supplies no failing exit."""
    from . import gate
    return (len(marks) == len(exits) == 1 and isinstance(exits[0], list) and len(exits[0]) > 1
            and all(type(code) is int and code != 0 and gate.ran_to_end(code)
                    for code in (marks[0], *exits[0])))


def _probe_tip(turn, directory, state, scratch, tip, upstream, tree, suite, piece, log, green,
               tests=None, over=(), behind=False, cut=False, covered=None, lead=False, ended=None):
    # The same comparison can continue on a newer target or walk back to the first red.
    with _isolation(directory, state, covered):
        return _compare_tip(turn, directory, state, scratch, tip, upstream, tree, suite, piece,
                            log, green, tests, over, behind, cut, lead, ended)


def _compare_tip(turn, directory, state, scratch, tip, upstream, tree, suite, piece, log, green,
                 tests, over, behind, cut, lead, ended):
    """Run the red `piece` of `suite` ("" for the suite whole) on `scratch`, the target's tip
    alone, for the member in `directory`: True when it passes there, so the red is the
    member's own, the piece then in `green`, what the tip passed on this pass.  Where
    the stack's red was its `tests` failing again alone, those alone run there first: passing
    there, each named as run (`gate.run_suite(only=)`), the member's change is what fails them,
    and the piece need not run.  Failing there again, named as run and as failed by a run its
    runner ended failing on the pinned tip (`gate.run_suite(confirmed=)`), they are a red that
    repeats, which no step of the retry ladder would clear: the target's own, repaired at once,
    and the piece need not run either.  A probe that neither passes nor confirms one of them
    (the tests are not on the tip, as a test the member added is not; its runner named nothing)
    proves nothing, so the whole piece then decides, but for a member `behind` green stacks
    (`blame`): the red stays the member's own and no whole piece runs on the tip, as the member
    alone on the tip did fail them, nothing says the tip does, and a piece on the tip for every
    member blamed for its own new test would cost each pass minutes -- but beside `over`, the
    target's named red, only the tip naming them as not there (`absent`) says so: a run that
    skipped them unnamed, or was cut off, may hide an outage the suite whole there shows.  Only
    where its runner ended each run failing (`_repeats`) does `ended`, a list, get the tests the
    probe confirmed; a `lead` (`probe_siblings`) confirming none is dropped, True.
    Red there is the target's: the entry under `tree` counts the probe and holds the line
    (`paused`) until the retry ladder's next step, and red through the whole ladder starts the
    target's one repair (`_repair`); a repeat of named tests keeps them in the entry, with those
    it kept before, excuses them in the fixes the line gave before (`_excuse`), and walks for
    the commit that first turned the target red (`_blame_tip`).
    Where the stack excused `over`, the target's named red, the suite whole decides instead: red
    there in nothing else, the red is the member's own, and the entry stays as it is; cut off
    confirming nothing (`red_part`'s `interrupted`), it answers nothing, the entry stays too and
    no stack's red is kept, but tests the tip named as not there (`absent`) failed on the member
    alone, its own.  The suite whole decides too for a red `cut` off beside a piece killed
    confirming none (`red_part`'s `interrupted`) that its tests leave unanswered, as for a red
    that named no piece."""
    path, whole = directory / "target-probe.log", _ran_whole(suite)
    again, clean, absent = None, False, []
    if tests:
        tip_marks, tip_exits = [], []
        ok, probe, red = _check(directory, state, scratch, [suite], path, log, suite=suite,
                                shard=piece or None, only=tests, kind="tip", absent=absent,
                                marks=tip_marks, exits=tip_exits, lead=lead)
        again = red.get("tests")
        if ok:
            log(f"{upstream} at {tip[:12]} passes {' '.join(tests)} of its piece "
                f"AK_SHARD={piece}, run alone: that red is not the target's")
            return True
        _put_back(scratch, tip)
        clean = (bool(again) and not red.get("interrupted") and not red.get("short")
                 and _repeats(tip_marks, tip_exits))
        if clean and ended is not None:
            ended.extend(again)
        if not again and (lead or behind and (absent or not over)):
            return True
    if not again:       # a repeat needs no piece to say the tip is red
        # a pinned piece confirms none of the tests it failed: only those say a red is `over`'s,
        # or that one cut off is no outage's
        piece = "" if over or cut else piece
        ok, probe, red = _check(directory, state, scratch, [suite], path, log, suite=suite,
                                shard=piece or None, kind="tip", over=over)
        if "over" in red:
            green.add("whole" if whole else piece)
            return True
        if "interrupted" in red:
            log(f"{upstream} at {tip[:12]} was cut off running its suite: " + (
                f"{' '.join(absent)} not there, the red is {directory.name}'s own" if absent
                else "nobody is blamed; the next pass checks again"))
            if not absent:
                # a stack's red kept this pass may be the outage's alone
                note(turn, [], directory.name, red_stacks={})
            return bool(absent)
    if (whole and (held := _red(turn, tree)[1]) and held["probe"].get("command") == suite
            and not held["probe"].get("whole")):
        # This comparison answers the stack alone. The target still owes its split repair.
        return ok
    if ok:
        # the pass is the piece's, named so it covers no stack's own checks
        note(turn, [tree], directory.name, checks=[f"{suite} (AK_SHARD={piece})" if piece else suite],
             red={tree: None})
        green.add("whole" if whole else piece)
        return True
    return _red_tip(turn, directory, state, scratch, tip, upstream, tree, suite, piece, probe,
                    again, log, recheck=bool(clean and not over and not cut
                                             and not state.get("review_pr")
                                             and not state.get("repair")))


def _passed_on_newer_target(directory, state, tip, upstream, tree, suite, again, log, *, repair_merge=None):
    """The newer commit SHA if `upstream` moved to a descendant with a different tree and
    identical sharded `suite` where one clean first attempt ran and passed every test in `again`,
    else None.  Any doubt keeps normal repair handling; stop requests propagate."""
    from . import gate, run
    if not (suite and gate.names_shard(suite) and again) or repair_merge == tip:
        return None
    try:
        repo = Path(state["repo"])
        gitcall.no_auto_gc(repo)
        if _upstream(state) != upstream:
            return None
        branch = upstream.removeprefix("origin/")
        if not branch:
            return None
        repo_env = gitcall.base_env(repo)
        run.fetch(repo, "origin", f"+refs/heads/{branch}:refs/remotes/{upstream}", check=True,
                  env=repo_env)
        newer = gitcall.upstream_tip(repo, upstream, env=repo_env)
        new_tree = run.git(repo, "rev-parse", "--verify", f"{newer}^{{tree}}", env=repo_env)

        def ancestor(base, head):
            return run.git_out(repo, "merge-base", "--is-ancestor", base, head, env=repo_env)[0] == 0

        # A late receipt can describe a repair the failing tip already included.
        if (newer == tip or new_tree == tree or not ancestor(tip, repair_merge or newer)
                or repair_merge and repair_merge != newer and not ancestor(repair_merge, newer)):
            return None
        for commit in (tip, newer):
            code, rules = run.git_out(repo, "show", f"{commit}:AGENTS.md", env=repo_env)
            if code != 0 or gitcall.front_value(rules, "tests") != suite:
                return None
        expected = {"head_sha": newer, "tree_sha": new_tree}
        with ExitStack() as opened:
            fresh, _ = _scratch(repo, newer, opened, env=repo_env)
            if fresh is None:
                return None
            fresh_env = {**repo_env, **gitcall.reset_env(fresh)}
            excused = _absent_sparse(fresh, fresh_env)
            marks, exits, flaky, absent, seen, missing, failed = [], [], [], [], [], [], []
            ok, _, fresh_red = _check(
                directory, state, fresh, [suite], directory / f"target-probe-{newer[:12]}.log",
                log, suite=suite, shard="1/1", only=list(again), kind="tip",
                marks=marks, exits=exits, flaky=flaky, absent=absent,
                seen=seen, missing=missing, failed=failed, night=True, identity=expected,
                git_env=fresh_env, excused=excused, retry_commands=repair_merge is None)
            still_pinned = (gitcall.commit_identity(fresh, env=fresh_env) == expected
                            and _clean_checkout(fresh, fresh_env, excused))
        if (ok is True and still_pinned
                and len(marks) == 1 and type(marks[0]) is int and marks[0] == 0
                and len(exits) == 1 and len(exits[0]) == 1
                and type(exits[0][0]) is int and exits[0][0] == 0
                and set(seen) == set(again)
                and not flaky and not absent and not missing and not failed and not fresh_red):
            return newer
    except (gitcall.Stopped, record.StopRequested):
        raise
    except (config.Error, OSError, ValueError):
        return None
    return None


def _cheaper_tip_walk(attempt, suite, piece, again):
    """Pick another confirmed part of `suite` for `_blame_tip` only when this finished failed
    `behind` check's own measured narrow retries both took strictly less time than either retry
    of every other confirmed part, keeping `(piece, again)` on any gap, mismatch or read error."""
    from . import gate, verification_result

    row = getattr(attempt, "row", None)
    evidence = getattr(attempt, "evidence", None)
    if (type(row) is not int or row <= 0 or getattr(attempt, "outcome", None) != "fail"
            or type(suite) is not str or not suite
            or type(piece) is not str or not piece
            or type(again) is not list or not again
            or type(evidence) is not tuple or len(evidence) != 3):
        return piece, again
    parts, flaky, exits = evidence
    if (type(parts) is not list or len(parts) < 2
            or type(flaky) is not list or flaky
            or type(exits) is not list or len(exits) < len(parts)):
        return piece, again
    for codes in exits:
        if (type(codes) is not list or len(codes) not in (1, 3)
                or any(type(code) is not int or not gate.ran_to_end(code) for code in codes)
                or len(codes) > 1 and 0 in codes):
            return piece, again
    if sum(len(codes) == 3 for codes in exits) != len(parts):
        return piece, again
    candidates = {}
    for part in parts:
        if type(part) is not dict or part.get("command") != suite:
            return piece, again
        share, tests = part.get("piece"), part.get("tests")
        if (type(share) is not str or not share or share in candidates
                or type(tests) is not list or not tests
                or any(type(test) is not str or not test for test in tests)):
            return piece, again
        candidates[share] = tests
    if parts[0]["piece"] != piece or parts[0]["tests"] != again:
        return piece, again
    try:
        repeats = verification_result.tip_repeats(row)
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        return piece, again
    if type(repeats) is not dict or repeats.keys() != candidates.keys():
        return piece, again
    for pair in repeats.values():
        if (type(pair) is not tuple or len(pair) != 2
                or any(not record.finite_number(seconds) or seconds <= 0 for seconds in pair)):
            return piece, again
    fastest = min(repeats, key=lambda share: max(repeats[share]))
    if all(max(repeats[fastest]) < min(pair) for share, pair in repeats.items()
           if share != fastest):
        return fastest, candidates[fastest]
    return piece, again


def _red_tip(turn, directory, state, scratch, tip, upstream, tree, suite, piece, probe, again, log,
             *, attempt=None, recheck=False, repair_merge=None, batch_start=None):
    """Keep the target's own red, `probe` what `piece` of `suite` printed on its tip: held on the
    retry ladder, or repaired at once where its tests `again` failed again alone (`_probe_tip`)."""
    held = _red(turn, tree)[1] or {}
    if (held.get("probe") or {}).get("command", suite) != suite:
        held = {}       # another command's red, landed over: its names are not this suite's
    # A repeat is kept as the whole ladder climbed: a later pass, after a PR's fixer took the
    # red or a crash came before its repair was noted, finds the target's own red, never a pause.
    probes = (len(turns.TRANSIENT_BACKOFF) + 1 if again else
              held.get("probes", 0) + 1 if (held.get("probe") or {}).get("sha") == tip else 1)
    red = {"probe": {"command": suite, "piece": piece, **_ran_whole(suite),
                     "check": f"{suite}  # once", "sha": tip,
                     "text": prompts.red_target_text(suite, upstream, tip, probe, directory,
                                                     piece=piece)},
           "at": time.time(), "probes": probes,
           **({"run": held["run"]} if held.get("run")
              and (held.get("probe") or {}).get("sha") == tip else {}),
           **({"tests": sorted({*held.get("tests", ()), *again})} if again else {})}
    # A stack found red on this tip may have been red in nothing but the tip's own red.
    note(turn, [], directory.name, red={tree: red}, red_stacks={})
    what = f"its piece AK_SHARD={piece}" if piece else "its suite"
    if probes > len(turns.TRANSIENT_BACKOFF):
        how = (f"{' '.join(again)} of {what} again, run alone" if again else
               f"{what} alone through the retry ladder")
        newer = (_passed_on_newer_target(directory, state, tip, upstream, tree, suite, again, log,
                                         repair_merge=repair_merge)
                 if (recheck or repair_merge) and again and not held else None)
        if newer:
            log(f"{upstream} at {tip[:12]} fails {how}, while {upstream} at {newer[:12]} passes "
                f"{' '.join(again)} alone: no repair started")
            _blame_tip(directory, state, scratch, tip, suite, piece, again, log, batch_start=batch_start)
            return False
        log(f"{upstream} at {tip[:12]} fails {how}: the target's own red, repaired")
        repaired = _repair(turn, directory, state, tree, red, log)
        # A red that named no test blames nobody: on an earlier commit a piece's number holds
        # other tests, and a walk of whole suites is not worth a history row.
        if again:
            _excuse(turn, red["tests"], suite)
            walk_piece, walk_tests = (_cheaper_tip_walk(attempt, suite, piece, again)
                                      if repaired else (piece, again))
            _blame_tip(directory, state, scratch, tip, suite, walk_piece, walk_tests, log,
                       batch_start=batch_start)
    else:
        log(f"{upstream} at {tip[:12]} fails {what} alone: the line waits, nobody is blamed; "
            f"probed again in {turns.transient_delay(probes) // 60} min")
    return False


def _excuse(turn, tests, command):
    """Name `tests`, the target's own red just found, `excused` in each parked fix the line's
    checks gave (`red_part`): one given before they were known, often on the very pass that
    found them, tells its fixer of them as one given after does (`prompts.excused`).  As there,
    a stack that held a repair of `command`, the repair or a member behind it (`after`), answers
    for them (`_check_members`), and a fix of another command keeps its failures its own."""
    members = line(turn)
    repairs = {directory.name for directory, state in members
               if (state.get("repair") or {}).get("command") == command}
    for directory, state in members:
        fix = state["waiting_on"].get("fix") or {}
        # a conflict, moved head or rule has no command
        if (fix.get("whole") or fix.get("command") != command or fix.get("excused") == tests
                or repairs & {directory.name, *state["waiting_on"].get("after", ())}):
            continue
        with record.recovery_lock(directory):
            if record.read_state(directory) == state and not record.process_active(state):
                with record.record(directory) as current:
                    current["waiting_on"] = {**current["waiting_on"],
                                             "fix": {**fix, "excused": tests}}


def _blame_tip(directory, state, scratch, tip, suite, piece, tests, log, *, batch_start=None):
    """Find the first red first-parent commit within KEEP and 64 commits, by just the `tests`
    of `suite`'s `piece` that failed again alone on the tip: the oldest first, then halving.

    A red the clock or the host made (a fixture's date passed) fails on every commit, and the
    pass, and so the line, waits for each check: the oldest red ends the walk at one check
    where halving takes six, at the price of one more for a commit's red.

    The tip already failed twice. Start its repair before walking; no blame waits on a
    repair's outcome, and no repair waits on these checks. A commit that does not hold the
    tests passes them (`gate.passes_what_it_holds`); one red without failing them again by name
    ends the walk, as a fail followed by a pass does, never a green boundary.
    """
    from . import gate, history, run
    try:
        commits = run.git(scratch, "rev-list", "--first-parent", "--max-count=64",
                          f"--since=@{int(time.time() - KEEP)} +0000", tip,
                          env=gitcall.reset_env(scratch)).splitlines()[::-1]
        low, high, broken = -1, len(commits) - 1, tests
        while high - low > 1:
            mid = (low + high) // 2 if low >= 0 else 0
            if low == 0 and batch_start and batch_start in commits:
                # Skip likely greens on the usual walk just once. Only a check can move low.
                first = commits.index(batch_start)
                while mid < (later := (mid + high) // 2) < first:
                    mid = later
                batch_start = None
            sha = commits[mid]
            _put_back(scratch, sha)
            exits, flaky, absent = [], [], []
            ok, _, red = _check(directory, state, scratch, [suite], directory / f"tip-{sha}.log",
                                log, suite=suite, shard=piece or None, only=tests, kind="tip",
                                exits=exits, flaky=flaky, absent=absent)
            if flaky or any(0 in attempts and any(code != 0 for code in attempts)
                            for attempts in exits):
                log(f"{sha[:12]} is flaky: nobody is blamed")
                return
            ok = ok or bool(absent)
            repeated = any(len(attempts) >= 2 and all(code and gate.ran_to_end(code)
                                                     for code in attempts) for attempts in exits)
            if not exits or red.get("short") or not (ok or repeated and red.get("tests")):
                log(f"{sha[:12]} has no repeated red: nobody is blamed")
                return
            if ok:
                low = mid
            else:
                # Another of `tests`, green here, is not this merge's, yet may be red before it.
                high, broken = mid, red["tests"]
        if not commits:
            return
        if high == 0:
            log(f"red before {commits[0][:12]}: nobody is blamed")
            return
        sha = commits[high]
        name = history.blame_merge(sha, "tip", log=log)
        if name:
            # A round's choice learns from what a merge broke as from what a landing stopped.
            history.test_reds((name, None, "landing", sha), {suite: broken}, ())
        log(f"{sha[:12]} first turned the target red: {name}" if name else
            f"{sha[:12]} merged outside ak: no history row to blame")
    except (OSError, config.Error) as exc:
        log(f"WARN could not find the target's first red commit: {exc}")
    finally:
        _put_back(scratch, tip)


def _repair(turn, directory, state, tree, red, log):
    """Keep the probe before launch: a crash can reuse its repair receipt without a suite.

    A PR's own seat is its fixer, as for its review findings: a PR never gets a repair run,
    and is handed the red target as its own landing finding -- its next head is checked on
    its own merits, so one that repairs the target lands (see `check_line`).
    """
    if state.get("review_pr"):
        path = directory / "target-red.log"
        path.write_text(red["probe"]["text"] + "\n")
        with record.recovery_lock(directory):
            if record.read_state(directory) != state or record.process_active(state):
                return None
            with record.record(directory) as current:
                current["waiting_on"] = {**current["waiting_on"], "fix": {
                    "line": red["probe"]["text"].splitlines()[0], "log": str(path)}}
        return None     # the pass wakes it (`_waking`)
    name = _start_repair(state, directory, red["probe"], log)
    if name:
        note(turn, [], directory.name, red={tree: {**red, "run": name}})
    return name


def _start_repair(state, directory, repair, log):
    """The member in `directory`'s repair run of the target: started, already open, or None."""
    from . import handback
    try:
        return handback.start_followups(state, directory, log, repair=repair)
    except record.StopRequested:
        raise
    except Exception as exc:  # a refused repair leaves the line waiting, unblamed
        log(f"WARN no repair could start: {exc}")
        return None


def _file(test):
    """The file `test` is in: its name up to its first `::` (a pytest node) or `#` (a smoke
    block), all of it with neither."""
    return test.split("::")[0].split("#")[0]


def _may_probe_tip(state, tests):
    """Probing a repair's own failure could start another repair. A flake owns only its file."""
    repair = state.get("repair")
    if not repair:
        return True
    if not repair.get("flaky") or not tests:
        return False
    return all(_file(test) not in ("", repair["command"]) for test in tests)


def _flaky_hint(checks, suite, marks, red, parts, exits, flaky, over=()):
    """Test file (`_file`) a fresh whole split of `suite` suggests watching for a ready repair on."""
    from . import gate
    if (over or not suite or list(checks) != [suite] or not gate.names_shard(suite)
            or marks != [1] or type(marks[0]) is not int or not red
            or red.get("command") != suite or red.get("short") or red.get("interrupted")
            or red.get("tests") or red.get("excused") or "over" in red or parts
            or len(flaky) != 1 or not isinstance(flaky[0], str) or not flaky[0]):
        return None
    piece = red.get("piece")
    if not (isinstance(piece, str) and re.fullmatch(r"[1-9][0-9]*/[1-9][0-9]*", piece)):
        return None
    part, total = map(int, piece.split("/"))
    if not (part <= total and len(exits) == total
            and all(isinstance(c, list) and all(type(x) is int for x in c) for c in exits)
            and exits.count([1, 0] * gate.WHOLE_AGAIN + [1]) == 1 and exits.count([0]) == total - 1):
        return None
    return _file(flaky[0]) or None


def _waiting_flaky_repair(turn, repo, upstream, hint_file, seen_members):
    """Eligible inactive waiting flaky repair on `turn` outside `look`, rechecked under its lock."""
    def repo_key(path):
        resolved = Path(path).resolve()
        return ((True, gitcall.common_dir(resolved).resolve()) if (resolved / ".git").exists()
                else (False, resolved))

    def has_commit(where, head):
        return (isinstance(where, (str, Path)) and bool(str(where)) and "\x00" not in str(where)
                and (Path(where) / ".git").exists()
                and gitcall.git_out(where, "--no-lazy-fetch", "cat-file", "-e", f"{head}^{{commit}}")[0] == 0)

    def matches(state):
        try:
            wait, repair, review = state["waiting_on"], state.get("repair"), state.get("review")
            if (not isinstance(state, dict) or state.get("state") != "waiting"
                    or state.get("on_target") or not member(state) or wait["line"] != turn.name
                    or {"fix", "land"} & wait.keys() or wait.get("looks") or record.no_review(state)
                    or not isinstance(repair, dict) or not isinstance(review, dict)):
                return False
            flaky, target, head = repair.get("flaky"), repair.get("target"), review.get("head_sha")
            c_repo, pid, started = state.get("repo"), state.get("pid"), state.get("started_at")
            reviewer, proc_id = review.get("reviewer"), state.get("process_identity")
            if (repair.get("revert") or repair.get("command") != hint_file
                    or not (flaky is True or record.finite_number(flaky) and flaky > 0)
                    or not isinstance(target, str)
                    or target.removeprefix("origin/") != upstream.removeprefix("origin/")
                    or _upstream(state) != upstream or review.get("verdict") != "PASS"
                    or review.get("no_review")
                    or ("reviewer" in review and not (isinstance(reviewer, str) and reviewer.strip()))
                    or not (isinstance(head, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head) and head.strip("0"))
                    or not (isinstance(c_repo, str) and c_repo and "\x00" not in c_repo)
                    or not (pid is None or type(pid) is int and 0 <= pid < 2**31)
                    or not (proc_id is None or isinstance(proc_id, dict)
                            and isinstance(proc_id.get("boot"), str) and bool(proc_id["boot"].strip())
                            and type(proc_id.get("ticks")) is int and proc_id["ticks"] >= 0)
                    or not (started is None or record.finite_number(started))
                    or not (c_repo == str(repo) or repo_key(c_repo) == expected_repo)):
                return False
            return not expected_repo[0] or has_commit(repo, head) or has_commit(state.get("worktree"), head)
        except (AttributeError, config.Error, KeyError, OSError, OverflowError, RuntimeError, TypeError, ValueError):
            return False

    try:
        expected_repo = repo_key(repo)
    except (config.Error, OSError, RuntimeError, ValueError):
        expected_repo = False, Path(repo)
    try:
        with look.aside():
            members = line(turn)
    except (AttributeError, OSError, OverflowError, TypeError, ValueError):
        return None
    for directory, state in members:
        if directory.name in seen_members or not matches(state) or record.process_active(state):
            continue
        try:
            with record.recovery_lock(directory, wait=False):
                current = record.read_state(directory)
                if matches(current) and not record.process_active(current):
                    return directory
        except OSError:
            continue
    return None


def _first_holding(stacks, red, tests):
    """The first of `stacks` whose tree holds a file (`_file`) of `tests`, where the stack at
    `red` holds each one's, else 0: a test named by no file there may fail anywhere.  Each path
    is read as a revision names it once rid of what changes nothing on disk, a leading `./` and
    a `/` or `./` after a `/`, so `./t/a.sh` and `t//a.sh` are `t/a.sh`.  The rest stays, so a
    `..` (a symlink may stand before it), a trailing `/` or `/.` (a directory's), a directory,
    or a name no path can be, is no file."""
    from . import run
    files = {re.sub(r"^(\./)+|(?<=/)\.?/", "", _file(test)) for test in tests}

    def holds(index):
        return [run.git_out(stacks[red][2], "cat-file", "-t", f"{stacks[index][3]}:{path}")
                == (0, "blob") for path in files]
    return next(index for index in range(red + 1) if any(holds(index))) if all(holds(red)) else 0


def _flaked(turn, directory, state, scratch, tree, log_path, log, flaky, failed, passed):
    """Keep in the record of the line `turn` the tests that failed, then passed, on `tree`, as
    this member's check there found them: `flaky`, those `gate.run_done_when` names, and those
    a check confirmed red there (`failed`, by command) once a later one passes them (`passed`,
    by command: the tests it ran, None for all), each toward its file.  A file seen so on two
    trees within FLAKY, whichever of its tests, gets one repair of the target, owned by this
    member, and holds it until a change editing it merges or FLAKY has passed; what its tests
    saw before then is that repair's."""
    from . import run
    now = time.time()
    with turn.with_suffix(".flakes.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = turn.with_suffix(".flakes")
        try:
            kept = json.loads(path.read_text())
        except (OSError, ValueError):
            kept = {}
        seen, repairs = kept.get("seen", []), kept.get("repairs", [])
        for name, entry in kept.get("tests", {}).items():     # kept by test before files
            seen += [{"test": name, **sight} for sight in entry.get("seen", ())]
            repairs += [{"file": _file(name), **entry["repair"]}] if "repair" in entry else []
        seen = [sight for sight in seen if now - sight["at"] < FLAKY]
        repairs = [repair for repair in repairs if now - repair["at"] < FLAKY]
        logs, reds = {test: [] for test in flaky if suite_times.runner_path(test)}, []     # each test seen, its red's log first
        for red in (red for red in kept.get("red", ()) if now - red["at"] < FLAKY):
            ran = passed.get(red["command"], ()) if red["tree"] == tree else ()
            logs.update((test, [red["log"]]) for test in red["tests"] if ran is None or test in ran)
            rest = [test for test in red["tests"] if ran is not None and test not in ran]
            if rest:
                reds.append({**red, "tests": rest})
        if not (logs or any(failed.values())):
            return
        # a later check of the tree writes over its log: the one that shows it is kept
        handle, shown = tempfile.mkstemp(dir=log_path.parent, prefix=f"{log_path.stem}-seen-",
                                         suffix=log_path.suffix)
        os.close(handle)
        shutil.copyfile(log_path, shown)
        reds += [{"tree": tree, "command": cmd, "tests": valid, "at": now, "log": shown}
                 for cmd, named in failed.items()
                 if (valid := [t for t in named if suite_times.runner_path(t)])]
        tip = None
        for file in dict.fromkeys(map(_file, logs)):
            upstream = _upstream(state)
            held = max((repair for repair in repairs if repair["file"] == file),
                       key=lambda repair: repair["at"], default=None)
            if held:
                tip = tip or gitcall.upstream_tip(scratch, upstream)
                if not run.git_out(scratch, "diff", "--quiet", held["sha"], tip, "--", file)[0]:
                    seen = [sight for sight in seen if _file(sight["test"]) != file]    # the repair's
                    continue
            repairs = [repair for repair in repairs if repair["file"] != file]  # released for good
            seen += [{"test": test, "tree": tree, "at": now, "logs": [*before, shown]}
                     for test, before in logs.items() if _file(test) == file]
            sights = [sight for sight in seen if _file(sight["test"]) == file]
            trees = {sight["tree"] for sight in sights}
            if len(trees) > 1:
                tip = tip or gitcall.upstream_tip(scratch, upstream)
                suite = gitcall.declared_suite(scratch, ref=tip)
                # its first sight keys the repair: no run of an earlier hold answers for it
                name = _start_repair(state, directory, {
                    "command": file, "check": f"{suite}  # once", "sha": tip,
                    "flaky": min(sight["at"] for sight in sights),
                    "text": prompts.flaky_test_text(file, state["repo"], upstream, sights)}, log)
                if name:
                    log(f"{file} failed, then passed, on {len(trees)} trees: repaired by {name}")
                    seen = [sight for sight in seen if _file(sight["test"]) != file]
                    repairs.append({"file": file, "run": name, "at": now, "sha": tip})
        fresh = path.with_name(path.name + ".new")
        fresh.write_text(json.dumps({"red": reds, "seen": seen, "repairs": repairs}))
        fresh.replace(path)


@gitcall.run_env()
@gitcall.preserve_caller_controls()
def check_line(turn, log=lambda _: None):
    """Check ready stacks from the first member without a verdict, under the singleton flock.

    The singleton is separate from delivery so checks and merges can overlap.
    Saved verdicts are woken again if a crash or refused launch left them parked.  A member
    can resume or stop during its check: only an unchanged, processless parked record gets
    the verdict.  The recovery lock covers that write and the wake, never the suite.
    """
    from . import handback, history, roundloop, run
    turn = Path(turn)
    _code()     # read as the pass starts: an update installed during a check is not this pass's
    with _pass(turn) as held, ExitStack() as waking:
        if not held:
            return
        _lander_weight(turn, log)
        _clear_left()
        # Checks may return after their first group; no saved red waits for that walk to reach it.
        wake = waking.enter_context(_waking(turn, log))
        target, owed, prefix, tip_green = None, (), [], set()    # the pieces the tip passed on this pass
        # In the line's order, every member goes through a whole check. A path's suffix does not
        # say what a product does with a file (a stylesheet can hide a login control, prose can
        # be what a project's assistant answers members from).  Owner, 13 Nov 2026: "Money,
        # login, member data, e-mails and database changes must never break: always fully tested
        # before going live."; 28 Nov 2026, of a lane that landed such changes on their chosen
        # tests: "Remove the lane (Recommended)".  11 Dec 2026, asked whether to drop skipping
        # tests of this suite by hard-coded rules in any repository (their ask of 24 Nov, "to
        # speed things up"): "Drop it (Recommended)".  Five such rules replayed on 3-16 Nov each
        # left out tests that then failed: the best 8 of 78 on one project, 10 of 189 on another.
        # Read once, as each stack is built on those ahead of it: a name marked first, or a
        # change that joins, during the pass orders the next one.
        members = copy.deepcopy(line(turn))     # its own: it writes its answers into them
        for index, (directory, state) in enumerate(members):
            with record.recovery_lock(directory):
                if record.read_state(directory) != state or record.process_active(state):
                    if green_delivery(state["waiting_on"]):
                        prefix.append((directory, state))
                    continue
                if "fix" in state["waiting_on"]:
                    continue
            if state.get("state") != "waiting":
                prefix.append((directory, state))
                continue
            if target is None:
                owed = behind.owed(turn)
                target = _fetch_target(state)
                if owed:
                    owed = _unproven(turn, owed, target[0], target[2], log)
            repo, upstream, tip, target_tree = target
            root, red = _red(turn, target_tree)
            name = over = None
            if paused(red):
                # the target's tip fails a piece of its suite alone: the line waits on the
                # retry ladder, nobody woken, and at each step the piece runs there again
                if time.time() - red["at"] < turns.transient_delay(red["probes"]):
                    return
                with ExitStack() as opened:
                    scratch, text = _scratch(repo, tip, opened)
                    if scratch is None:
                        log(f"WARN {text.splitlines()[-1]}")
                        return
                    piece = red["probe"].get("piece") or ""
                    if not _probe_tip(turn, directory, state, scratch, tip, upstream, target_tree,
                                      _as_run(red["probe"]["command"], red["probe"]), piece,
                                      log, tip_green):
                        return
                red = None
            if red and (passed(turn, target_tree) or {}).get("tested") != target_tree:
                name = red.get("run")
                repair = record.read_state(config.RUNS / name) if name else None
                holds = repair and handback.repair_open(repair, red["probe"]["sha"])
                if not (holds or repair and transitions.delivered(repair)
                        or state.get("review_pr")):
                    # none yet, or the last let go of this red unmended: another goes first
                    if repair:
                        log(f"{name} ended without mending {upstream} at {tip[:12]}: "
                            f"another repair")
                    name = holds = _repair(turn, directory, state, root, red, log)
                    if not name:
                        continue    # refused: a later member may start it, a PR may mend it
                if (holds and red.get("tests") and red["probe"].get("command")
                        not in (None, gitcall.declared_at(repo, tip, "tests"))):
                    name = None     # a `tests:` line landed since: this suite owns no such red
                elif holds and red.get("tests"):
                    # named tests are their repair's alone: the line lands over them meanwhile
                    over, name = {"tree": root, "tests": red["tests"], "run": name}, None
                elif not holds or state.get("review_pr"):
                    name = None     # it mended the target, or a PR's own tree may mend it
                if name and directory.name != name:
                    continue
            verdict = {key: state["waiting_on"][key] for key in ("land", "fix")
                       if key in state["waiting_on"]}
            checked = not verdict
            if checked:
                if any(saved["waiting_on"].get("looks") for _, saved in prefix):
                    # a verdict of looks alone an older lander saved: no suite stands on a tree
                    # none passed, and its delivery rejoins the line (`deliver.land_from_line`)
                    return
                if (state.get("review") or {}).get("verdict") != "PASS":
                    continue
                candidates = [(directory, state)]
                for later, saved in members[index + 1:] if not name else ():
                    with record.recovery_lock(later):
                        if (record.read_state(later) != saved or record.process_active(saved)
                                or saved.get("state") != "waiting" or "fix" in saved["waiting_on"]):
                            continue
                        if ((saved.get("review") or {}).get("verdict") == "PASS"
                                and "land" not in saved["waiting_on"]):
                            candidates.append((later, saved))
                # After passes that moved nobody, fewer: one alone always ends in a verdict or
                # in the target's own red.
                take = max(1, len(candidates) >> held.fruitless)
                if take < len(candidates):
                    log(f"{held.fruitless} pass{'es' if held.fruitless > 1 else ''} in a row "
                        f"checked this line and moved nobody: this one checks the first {take} of "
                        f"the {len(candidates)} members waiting, as fewer change under a shorter pass")
                    candidates = candidates[:take]
            else:
                candidates = [(directory, state)]
            sent, snapshots, offered, cut = set(), dict(candidates), {}, len(candidates)
            unproven = [merge["run"] for merge in owed] if checked else []
            proved = set()

            def publish(answers, whole=None):
                """Write each verdict offered this pass that still stands, under the recovery
                locks, and say how many candidates, from the first, a verdict of it could still
                go to.  Candidates stack in line order, so a candidate's tree holds the prefix
                and those ahead of it, never one behind: the first that changes under the pass,
                the cut, costs the verdicts from it on, and nothing ahead of it.  A verdict a
                later stack's check covered (`tested`) stands only while that stack is ahead of
                the cut too, as its member must land with it.  A changed prefix member or first
                candidate leaves none: every tree stands on it.  A pass that had checked 3.5
                hours with 60 stacked was thrown away for one member that changed, one of 32
                such passes in the logs (13 Nov 2026)."""
                nonlocal cut
                if checked and held.moved is None:
                    # asked before each check: a pass that never came to one only waited
                    held.moved = False
                if not cut:
                    return 0
                offered.update(answers)
                # Delivery rewrites ownership and rebase receipts, but keeps the reviewed
                # work and tested tree. Only an unwoken recipient must stay processless.
                with ExitStack() as locks:
                    for place, (member, saved) in enumerate(prefix + candidates[:cut]):
                        locks.enter_context(record.recovery_lock(member))
                        if member in sent and "fix" in saved["waiting_on"]:
                            continue  # this member is already omitted from rebuilt stacks
                        current = record.read_state(member)
                        if member not in snapshots or member in sent:
                            review = (current or {}).get("review") or {}
                            tree = saved["waiting_on"]["land"]
                            same = (current and review.get("verdict") == "PASS"
                                    and roundloop.passed_review_head(current) == roundloop.passed_review_head(saved)
                                    and ((current.get("waiting_on") == saved["waiting_on"]
                                          and current.get("state") not in record.ENDED
                                          and (current.get("state") == "waiting"
                                               or (handback.followup_open(current)
                                                   and (record.process_active(current) or transitions.tick_resumes(current))))
                                          and review.get("tree_sha") in (saved["review"].get("tree_sha"), tree))
                                         or ((current.get("merged") or current.get("on_target"))
                                             and review.get("tree_sha") == tree)))
                        else:
                            same = current == saved and not record.process_active(current)
                        if not same:
                            cut = max(0, place - len(prefix))
                            # a delivery ahead that lands anew says nothing of those behind it
                            held.waited |= place < len(prefix)
                            if cut:
                                log(f"{member.name} changed during this pass, which goes on for the "
                                    f"{cut} ahead of it: it and the {len(candidates) - cut - 1} "
                                    "behind it wait for the next pass")
                            break
                        if whole and member not in sent and whole.get(member):
                            owed = sorted(set(saved.get("landing_whole", ())) | whole[member])
                            if owed != saved.get("landing_whole"):
                                with record.record(member) as current:
                                    current["landing_whole"] = owed
                                # `_write_state` may also stamp or normalize fields such as
                                # `line_since`; match the snapshot to what is now on disk so
                                # later checks do not mistake this pass's write for outside change.
                                if (written := record.read_state(member)) is not None:
                                    for key in saved.keys() - written.keys():
                                        saved.pop(key, None)
                                    saved.update(written)
                                else:
                                    saved["landing_whole"] = owed
                    # the member a covered verdict's check ran on gives its own verdict just after
                    tested = {answer["land"]: member for member, answer in offered.items()
                              if "land" in answer and "tested" not in answer}
                    places = {member: place for place, (member, _) in enumerate(candidates)}

                    def stands(member, answer):
                        under = (tested.get(answer["tested"])
                                 if "tested" in answer and not answer.get("behind") else member)
                        return max(places[member], places.get(under, cut)) < cut

                    fresh = {member: answer for member, answer in offered.items() if member not in sent
                             and (cut == len(candidates) or stands(member, answer))}
                    if not fresh:
                        # No answers asks only whether a verdict of this pass could still be
                        # written: not once each candidate ahead of the cut has had its own.
                        return cut if answers or cut == len(candidates) or any(
                            member not in sent for member, _ in candidates[:cut]) else 0
                    for member, answer in sorted(fresh.items(), key=lambda item: "land" in item[1]):
                        with record.record(member) as current:
                            current["waiting_on"] = {**current["waiting_on"], **answer}
                            if answer.get("behind") and "tested" not in answer:
                                # Back in line, its own checks did not do: it needs the suite whole.
                                current["landing_shortened"] = True
                        # Later answers still compare against this pass's own writes.
                        snapshots[member]["waiting_on"] = dict(current["waiting_on"])
                        # A landing's reds, once, as the verdict blaming them is written: a
                        # check's red the pass then found the target's own blames nobody.
                        fix = answer.get("fix") or {}
                        history.test_reds((member, None, "landing", fix.get("commit")),
                                          {fix.get("piece"): fix.get("tests") or
                                           fix.get("failed", ())}, ())
                    sent.update(fresh)
                    if unproven and any((member, answer.get("land")) in proved and "tested" not in answer
                                        and not answer.get("over") for member, answer in fresh.items()):
                        behind.prove(turn, unproven)
                        log(f"{upstream} at {tip[:12]} passed in a stack check and proves "
                            f"the {len(unproven)} merges it held")
                        unproven.clear()
                    if checked and not held.moved:
                        # kept at once: a pass killed after this moved the line all the same
                        held.moved = True
                        held.start["moved"] = True
                        _keep_passes(turn, held.start)
                    wake()      # fixes, and the line's next delivery (`deliver_next`)
                return cut

            if checked and over:
                log(f"{upstream} fails {' '.join(over['tests'])} of its own, which {over['run']} "
                    "repairs: this pass lands a stack red in nothing else over them, unproven")
            verdicts = (_check_members(turn, candidates, repo, tip, target_tree, log, prefix=prefix,
                                      ready=publish, held=held, tip_green=tip_green, over=over,
                                      proved=proved if unproven else None)
                        if checked else {directory: verdict})
            if not verdicts:
                return
            if publish(verdicts) and checked and not getattr(held, "keep_red", False):
                # A reparked member must retry red suffixes discarded during rebuilding.
                note(turn, [], directory.name, red_stacks={})
            if checked:
                return
            if green_delivery(state["waiting_on"]):    # as its record took it: a fresh one
                prefix.append((directory, state))     # it refused stacks nothing
        _prove_tip(turn, held, log)


def _fetch_target(state, *, merged=False):
    """`state`'s project, the branch it lands on, and that branch's commit and tree, fetched now."""
    from . import run
    # The project's checkout, not the member's: a member delivers as soon as it
    # has its `land`, its checkout going with it, while this pass goes on.
    repo = Path(state["repo"])
    gitcall.no_auto_gc(repo)
    run.load_repo_env(repo)
    upstream = _upstream(state)
    return repo, upstream, *refresh_target(repo, upstream)


def refresh_target(repo, upstream):
    """Fetch origin and confirm its advertised commit and tree on a direct tracking ref."""
    from . import run
    tip = transitions.origin_branch_sha(repo, upstream)
    env = {**gitcall.base_env(repo), "GIT_NO_REPLACE_OBJECTS": "1"}
    run.fetch(repo, *run.FETCH_ORIGIN_BRANCHES, check=True, env=env)
    # A successful fetch can skip a shallow update. Read the ref and its object together
    # so a concurrent change cannot switch a direct ref to an alias between checks.
    ref = f"refs/remotes/{upstream}"
    refs = run.git(repo, "for-each-ref",
                   "--format=%(symref)%00%(objectname)%00%(objecttype)%00%(tree)%00%(refname)",
                   "--", ref, env=env, decode=bytes)
    for row in refs.split(b"\n"):
        match row.split(b"\0"):
            case [b"", oid, b"commit", tree, name]:
                if name == os.fsencode(ref) and oid == tip.encode() and tree:
                    return tip, tree.decode()
    raise config.Error(f"cannot confirm {ref} at {tip} in {repo}")


def _unproven(turn, owed, repo, tip, log):
    """The merges `owed` that no commit of the target proves.  One whose tree passed the whole
    suite proves each merge it holds: a passed stack leaves such a tree as its last member lands."""
    owed = [merge for merge in owed if not merge.get("proven")]
    since = next((merge["commit"] for merge in owed if merge["commit"]), None)
    # not `git log`, which prints signatures among its lines where `log.showSignature` is on
    words = (since and gitcall.git(repo, "rev-list", "--first-parent", "--format=%T",
                                   tip, "--not", f"{since}^@", check=False) or "").split()
    rows, trees = list(zip(words[1::3], words[2::3])), _answering(turn, "trees")
    for index, (commit, tree) in enumerate(rows):
        kept = trees.get(tree, {})
        if (kept.get("tested") == tree and (suite := gitcall.declared_at(repo, commit, "tests"))
                and suite in kept.get("checks", ())):
            held = {older for older, _ in rows[index:]}
            behind.prove(turn, proven := [merge["run"] for merge in owed if merge["commit"] in held])
            log(f"{commit[:12]} passed the whole suite and proves the {len(proven)} merges it holds")
            return [merge for merge in owed if merge["run"] not in proven]
    return owed


def _one_confirmed_piece(attempt, tip, suite, red, split_attempts):
    """One named failure with two failing retries, every other piece finished green."""
    from . import gate
    if (attempt.outcome != "fail" or type(attempt.row) is not int or attempt.row <= 0
            or not isinstance(attempt.marks, list) or len(attempt.marks) != 1
            or type(attempt.marks[0]) is not int or not attempt.marks[0] or not gate.ran_to_end(attempt.marks[0])
            or not isinstance(attempt.evidence, tuple) or len(attempt.evidence) != 3):
        return False
    parts, flaky, exits = attempt.evidence
    piece, tests = red.get("piece"), red.get("tests")
    part = {"command": suite, "piece": piece, "tests": tests}
    if (parts != [part] or red != {**part, "commit": tip}
            or not isinstance(tests, list) or not tests or not isinstance(flaky, list)
            or any(not isinstance(test, str) or not test for test in tests + flaky)
            or not isinstance(exits, list) or not split_attempts or None in split_attempts):
        return False
    # Exits are in completion order. A sibling may have recovered on its own retries.
    for codes in exits:
        if (not isinstance(codes, list) or not codes
                or any(type(code) is not int or not gate.ran_to_end(code) for code in codes)):
            return False
    failures = [codes for codes in exits if codes[-1]]
    whole = {share for share, narrow, _ in split_attempts if not narrow}
    if (len(failures) != 1 or len(failures[0]) != 3 or not all(failures[0])
            or len(split_attempts) != sum(map(len, exits))
            or whole != {f"{i + 1}/{len(exits)}" for i in range(len(exits))}):
        return False
    # A retry can stop at its first failure. Account for every name on each go.
    recovered, expected = set(flaky), set(tests)
    remaining = [(share, narrow, failed) for share, narrow, names in split_attempts
                 if (failed := names - recovered)]
    return remaining == [(piece, False, expected), (piece, True, expected), (piece, True, expected)]


@check_activity._optional()
def _repair_merge(turn, owed, upstream, suite, tests, started, finished):
    """The merge the line acquired during this check for these same failures, if any."""
    before = {merge["run"] for merge in owed}
    new = {m["run"]: m for m in behind.owed(turn) if m["run"] not in before
           and m.get("proven", False) is False and started <= m["at"] <= finished}
    if not new:
        return None
    for old in _trees(turn, "red")[1].values():
        name, probe = record.text(old, "run"), old.get("probe")
        if (not name or name not in new or name in (".", "..") or "/" in name
                or "as" in old or not isinstance(probe, dict) or probe.get("command") != suite
                or not isinstance(old.get("tests"), list) or set(old["tests"]) != set(tests)):
            continue
        commit = new[name].get("commit")
        saved = record.read_state(config.RUNS / name)
        if (saved and saved.get("run_id") == name and saved.get("merged") is True
                and record.merge_sha(saved) == commit and prompts.commit_pair(probe.get("sha"), commit)
                and saved.get("repair_tip") == probe["sha"]
                and saved.get("repair") == {"target": upstream.removeprefix("origin/"), "command": suite}
                and behind.matches(saved, turn.name, new[name]["at"])):
            return commit
    return None


def _prove_tip(turn, held, log):
    """Run the target's whole suite on its tip for the merges the line owes that (`behind`), under
    the newest of their runs still on disk.  A pass, or an earlier one's evidence, settles those
    owed before the fetch, as the tip holds them; a red is handled at once as the target's own
    (`_red_tip`).  Nothing runs before it: the merges' likeliest tests once did, one group after
    another on a full machine, and kept the suite waiting for 57 and 124 minutes (28 Dec 2026)."""
    owed = behind.owed(turn)
    runs = [(directory, state) for merge in reversed(owed)
            if (state := record.read_state(directory := config.RUNS / merge["run"]))]
    if not runs:
        return owed and log(f"WARN {turn.name} owes a suite with no run left to check it under")
    directory, state = runs[0]
    ordinary = not (state.get("review_pr") or state.get("repair"))
    # Merged, each left the line, and a PR's seat mends the target no more: a repair run does.
    for _, merged in runs:
        merged.update(review_pr=None, waiting_on={"line": turn.name})
    repo, upstream, tip, tree = _fetch_target(state, merged=True)
    left = _unproven(turn, owed, repo, tip, log)
    if not left:
        return
    state["waiting_on"]["joined"] = left[0]["at"]
    kept, (root, red) = _answering(turn, "trees").get(tree, {}), _red(turn, tree)
    if red and kept.get("tested") != tree:
        repair = red.get("run") and record.read_state(config.RUNS / red["run"])
        if paused(red):
            if time.time() - red["at"] < turns.transient_delay(red["probes"]):
                return
        elif not (repair and transitions.delivered(repair)):
            # the one open already, or another: refused under one run, the next may start it
            return any(_repair(turn, *merged, root, red, log) for merged in runs)
    def proven(suite):
        return kept.get("tested") == tree and suite in kept.get("checks", ())

    def wait(cwd, suite):
        held.waited = _waits_for_company(turn, held, [(directory, state, cwd, tree)],
                                         (suite,), suite, log, left[0]["at"])
        if held.waited:
            check_activity.hold(held, runs, left)
        return held.waited

    # Read from the fetched commit, not the checkout, so waiting for company needs no scratch worktree.
    early = gitcall.declared_at(repo, tip, "tests")
    if early and not proven(early) and wait(repo, early):
        return
    with ExitStack() as opened:
        scratch, text = _scratch(repo, tip, opened)
        if scratch is None:
            return log(f"WARN {text.splitlines()[-1]}")
        suite = gitcall.declared_suite(scratch, ref=tip)
        checked = suite and not proven(suite)
        if checked:
            if suite != early and wait(scratch, suite):
                return
            _admitted(turn, held, runs)
            identity = gitcall.commit_identity(scratch, env=_scratch_env(scratch))
            batch = [merge["run"] for merge in left], len(left)
            from . import gate
            command = (_as_run(suite, red["probe"]) if red
                       else gate.Unsharded(suite) if _short_whole(directory, state, suite, repo)
                       else suite)
            with check_activity.prepare_behind(runs, left), landing_history.check(
                    directory, state, identity, "behind", batch,
                    shadow=(tree, tree, (suite,))) as attempt:
                split_attempts = [] if ordinary else None
                started = time.time()
                ok, text, red = _check(directory, state, scratch, [command], directory / "target-probe.log",
                                       log, suite=suite, kind="tip", exits=[], parts=[], attempt=attempt,
                                       split_attempts=split_attempts)
                finished = time.time()
                attempt.outcome = "pass" if ok else "short" if red.get("short") else "fail"
            if not ok:
                again = red.get("tests")
                merge = None
                if split_attempts and _one_confirmed_piece(attempt, tip, suite, red, split_attempts):
                    merge = _repair_merge(turn, owed, upstream, suite, again, started, finished)
                with check_activity.prepare_behind(runs, left, isolating=True):
                    result = _red_tip(turn, directory, state, scratch, tip, upstream, tree, command,
                                      red["piece"] if again else "", text, again, log,
                                      attempt=attempt, repair_merge=merge,
                                      batch_start=left[0].get("commit"))
                with check_activity._optional():
                    behind.failed(turn, left)
                return result
            note(turn, [tree], directory.name, checks=[suite], red={tree: None},
                 unsplit=[suite] if _ran_whole(command) else ())
    more = behind.settle(turn, [merge["run"] for merge in owed])
    if checked and more:
        # A newer merge already waits. Count only idle time after this suite finished.
        from . import host
        held.next_idle = host.idle_reading()
    log(f"{upstream} at {tip[:12]} settles the {len(left)} merged ahead of its whole suite")


def _short_whole(directory, state, command, repo=None):
    """Latest pass before this run: True if short and unsplit, False if split or long, else None."""
    from . import delivery_latency, gate, history, verification_result
    if not gate.names_shard(command):
        return False
    wait = state["waiting_on"]
    found = verification_result.suite_pass(
        wait["line"], history.suite_repository(repo or state["repo"]), command,
        before=(directory.name, wait["joined"]))
    if found is None:
        return None
    return not found["split"] and found["seconds"] <= min(delivery_latency.TARGETS)


def _needs_whole(directory, state, command, repo=None):
    """Keep a suite whole until a pass before this run shows it split or over the median target."""
    return (command in state.get("landing_whole", ())
            or _short_whole(directory, state, command, repo) is not False)


def _as_run(command, red):
    from . import gate
    return gate.Unsharded(command) if red.get("whole") and red["command"] == command else command


def _ran_whole(command):
    from . import gate
    return {"whole": True} if isinstance(command, gate.Unsharded) else {}


def red_part(cmds, marks, pieces, confirmed, suite, ok, parts=None, over=()):
    """What the checks found red, from the exits the runner saw (`marks`, and `pieces` by
    command and share): the first failing `command`, its first confirmed red `piece`'s share
    (`k/N`), or its first red piece where none is confirmed, and
    the `tests` that piece named that failed, or hung, again alone (`confirmed`), if any; a
    command run whole runs none alone, and names as `failed` those its last go failed, for its
    verdict to keep (`check_line`).  The
    piece is "" where the command ran whole or a piece was killed confirming none -- at the
    limit, which stops its siblings with it, or for silence -- but where one `interrupted` (below)
    stands beside a piece that confirmed tests of its own, and the suite whole where no
    command failed and yet the checks did not pass (the
    checkout changed under them, the suite's own doing as far as the lander can tell); {}
    where the checks passed or no exits were reported. A memory kill (`gate.OUT_OF_MEMORY`)
    makes the check `short` only if no command has another unexcused failure.
    `parts`, a list, gets every red piece of that command that confirmed tests no
    piece before it did, each as this names one, with just those tests, and this one first, where
    this one confirmed any.
    Tests among `over`, the target's own red, are named by none of `suite`, whose red that is
    (another command failing one of the same name is red in its own): a piece of it that
    confirmed nothing else is not red, checks red in nothing else are `over` those they failed,
    and a red of anything else of `suite` has them all `excused`; that red, or one `short`, is
    `interrupted` where a piece its runner did not end (`gate.ran_to_end`: a signal, a timeout, the limit, memory) confirmed
    none: what the checks found then may be the host's, so it gets no `parts`, no later pass
    keeps it and the bare tip answers it afresh (`_check_members`).  So is a red its tests
    confirmed alone beside a piece killed confirming none where the check, sure of that red,
    started no more pieces, which left no exit (`gate.run_suite`'s `blamed`)."""
    from . import gate
    if ok or not marks:
        return {}
    suite = next((cmd for cmd in cmds if cmd == suite), suite)      # as it ran
    landed = []     # the tests of `over` the checks failed
    short = None
    excused = {"excused": list(over)} if over else {}
    for cmd, mark in zip(cmds, marks):
        if mark == 0:
            continue
        codes, named = pieces.get(cmd, {}), confirmed.get(cmd) or {}
        whole = _ran_whole(cmd)
        if whole and not codes:
            codes, named = {"1/1": mark}, named if gate.ran_to_end(mark) else {}
        known = over if cmd == suite else ()
        own = {share: [test for test in named.get(share, ()) if test not in known]
               for share in codes}
        def probeable(tests):
            return tests if tests and all(suite_times.runner_path(t) for t in tests) else []
        reds = sorted((share for share, code in codes.items()
                       if code != 0 and (own[share] or not named.get(share))),
                      key=lambda share: (codes[share] == gate.OUT_OF_MEMORY,
                                         not probeable(own[share]),
                                         int(share.split("/")[0])))
        if not reds and any(code != 0 for code in codes.values()):
            landed += [test for tests in named.values() for test in tests]
            continue
        killed = any(code is None and not named.get(share) for share, code in codes.items())
        stopped = reds and probeable(own[reds[0]]) and len(codes) < int(reds[0].split("/")[1])
        cut = {"interrupted": True} if known and any(
            not named.get(share) and not gate.ran_to_end(code) for share, code in codes.items()
        ) or killed and stopped else {}
        piece = reds[0] if reds and (not killed or cut and probeable(own[reds[0]])) else ""
        if piece and codes[piece] == gate.OUT_OF_MEMORY:
            short = short or {"command": cmd, "piece": piece, "short": True, **cut}
            continue
        tests = probeable(own[piece]) if piece and not whole else None
        if tests and parts is not None and not cut:
            # A test every piece runs, red in each, is one question: asked once for each piece,
            # it ran alone on the top rebuilt without the culprit 21 times, passing each time,
            # before that top went whole (14 Nov 2026).
            asked = set()
            for share in reds:
                still_open = [test for test in probeable(own[share]) if test not in asked]
                if codes[share] != gate.OUT_OF_MEMORY and still_open:
                    parts.append({"command": cmd, "piece": share, "tests": still_open})
                    asked.update(still_open)
        failed = (
            [test for test in own[piece] if suite_times.runner_path(test)]
            if piece and not tests
            else [] if codes else [test for tests in named.values() for test in tests
                                   if test not in known and suite_times.runner_path(test)])
        return {"command": cmd, "piece": "" if whole else piece, **whole, **({"tests": tests} if tests else {}),
                **({"failed": failed} if failed else {}), **(excused if known else {}), **cut}
    if short:
        return short
    if landed:
        return {"over": sorted(set(landed))}
    return {"command": suite, "piece": "", **_ran_whole(suite), **excused} if suite else {}


def _scratch_env(wt):
    # Neither the caller's object store nor core.worktree may redirect the comparison.
    return {**gitcall.base_env(wt), **gitcall.reset_env(wt)}


def _absent_sparse(wt, env):
    """Skip-worktree paths intentionally absent on entry, including in populated submodules."""
    submodules = []
    absent = {path for tag, _, path in gitcall.index_entries(wt, env, submodules)
              if tag.upper() == "S" and not os.path.lexists(Path(wt, path))}
    # check-rules can still read leftover patterns after sparse checkout is disabled.
    if absent and gitcall.git_out(wt, "config", "--bool", "--get", "core.sparseCheckout",
                                  env=env) != (0, "true"):
        absent.clear()
    if absent:
        included = gitcall.git(wt, "sparse-checkout", "check-rules", "-z", env=env,
                               data=os.fsencode("\0".join(absent) + "\0"), decode=gitcall.probe_decode)
        absent.difference_update(included.split("\0"))
    for path in submodules:
        sub = Path(wt, path)
        absent.update(f"{path}/{p}" for p in _absent_sparse(sub, _scratch_env(sub)))
    return frozenset(absent)


def _clean_checkout(wt, env=None, excused=(), prefix=""):
    """Whether `wt`'s tracked files and index both match HEAD, including intent-to-add
    entries, assume-unchanged edits, stat-cache-hidden edits and newly missing skip-worktree
    paths; only `excused` paths may stay absent."""
    base = ("-c", f"core.hooksPath={os.devnull}", "-c", "core.ignoreStat=false",
            "-c", "core.fsmonitor=false", "-c", "core.trustctime=true",
            "-c", "core.checkStat=default", "-c", "core.fileMode=true")
    temp = (*base, "-c", "core.splitIndex=false", "-c", "index.sparse=false",
            "-c", "core.sparseCheckout=false")
    ro_env = {**(env or {}), "GIT_OPTIONAL_LOCKS": "0"}
    try:
        # Check intent-to-add entries both visible (new paths) and invisible (empty tracked files).
        if (gitcall.git_out(wt, *base, "diff-index", "--cached", "--quiet",
                            "--ignore-submodules=none", "HEAD", "--", env=ro_env)[0]
                or gitcall.git_out(wt, *base, "diff-index", "--cached", "--ita-invisible-in-index",
                                   "--quiet", "--ignore-submodules=none", "HEAD", "--",
                                   env=ro_env)[0]):
            return False
        submodules = []
        absent = [path for _, _, path in gitcall.index_entries(wt, ro_env, submodules)
                  if prefix + path in excused and not os.path.lexists(Path(wt, path))]
        # Read HEAD into a fresh uncached index so cached stats, flags and hooks cannot hide edits.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_env = {**(env or {}), "GIT_INDEX_FILE": str(Path(tmp) / "index")}
            gitcall.git(wt, *temp, "read-tree", "HEAD", env=tmp_env)
            if absent:
                gitcall.git(wt, *temp, "update-index", "--skip-worktree", "-z", "--stdin",
                            env=tmp_env, decode=bytes,
                            data=b"".join(os.fsencode(p) + b"\0" for p in absent))
            gitcall.git_out(wt, *temp, "update-index", "-q", "--refresh", env=tmp_env)
            # Keep sparse overrides and optional writes off diff-files so submodule checks stay read-only.
            if gitcall.git_out(wt, *base, "diff-files", "--quiet", "--ignore-submodules=none",
                               "--", env={**tmp_env, "GIT_OPTIONAL_LOCKS": "0"})[0]:
                return False
        # Git's --ignore-submodules=none only overrides ignore settings one level down.
        for path in submodules:
            sub = Path(wt, path)
            if not _clean_checkout(sub, _scratch_env(sub), excused, prefix + path + "/"):
                return False
        return True
    except gitcall.Stopped:
        raise
    except (config.Error, OSError):
        return False


def _check(directory, state, scratch, cmds, log_path, log, *, suite=None, shard=None,
           only=None, kind="landing", exits=None, flaky=None, absent=None, parts=None, over=(),
           attempt=None, clean_timings=None, checked_target=None, before_replay=None,
           marks=None, night=False, seen=None, missing=None, failed=None, identity=None,
           git_env=None, excused=None, retry_commands=True, split_attempts=None, lead=False,
           finish_all=False, shorten=False):
    """(whether the checks passed, their output, what they found red as `red_part` reads it,
    with the `commit` checked, `suite` standing for a red no command showed, `parts` getting its
    pieces that confirmed tests, a landing check's where those cost less together than the
    commands took); with `shard` every command runs as that one piece alone, on one turn, and
    with `only` just those tests, on none, `absent` getting those not there where it passed the
    rest (`gate.passes_what_it_holds`).
    Each command, or piece of one, leaves its `kind` row in history under the member's run, on
    the commit checked: `landing`, its reds kept by the verdict that blames them on a change
    (`check_line`), or `tip` for a probe of the target's. `exits` keeps each
    piece's attempt exits and `flaky` the tests that failed, then passed; a moved checkout
    clears the exits and `absent`.  `attempt` gets these as its evidence unless the red may be
    the host's or excuses some tests.  `over`, the target's own red tests, is `red_part`'s and
    `run_suite`'s `known`; `before_replay` is `gate._run_suite`'s.  With `shorten` a go of fewer
    tests may stand in for a red piece's replay (`gate._run_suite`'s `owed`): the checks did not
    pass, and what they found is `shortened`.  A `lead`'s failed tests are
    confirmed, and kept as the tip's anywhere, only where it `_repeats`: its runs' rows stay."""
    from . import gate, history, machine_setup
    # Every stack fails alike on a machine that still lacks what the project needs of it.
    if machine_setup.pending(repo := state["repo"]):
        log(f"waiting for {Path(repo).name}'s setup on this machine")
        with check_activity.waiting("setup"):
            while machine_setup.pending(repo):
                time.sleep(gate.GATE_POLL)
    env = git_env if git_env is not None else _scratch_env(scratch)
    pinned = identity is not None
    if not pinned:
        identity = attempt.identity if attempt else gitcall.commit_identity(scratch, env=env)
    if excused is None:
        excused = _absent_sparse(scratch, env)
    clean = ((not pinned or gitcall.commit_identity(scratch, env=env) == identity)
             and _clean_checkout(scratch, env, excused))
    if pinned and not clean:
        text = (f"Commit: {identity['head_sha']}\nTree: {identity['tree_sha']}\n\n"
                "Checkout changed during the final check; these commands do not verify the pinned commit.")
        log_path.write_text(text)
        return False, text, {}
    # The checker takes a heavy turn without marking any member's record.
    wait = state["waiting_on"]
    context = {"repo": state["repo"], "run_id": directory.name, "landing": True,
               "since": wait["joined"], "line": wait["line"]}
    marks = attempt.marks if attempt else ([] if marks is None else marks)
    pieces, confirmed = {}, {}
    timings, lengths, excluded = {}, {}, []
    prices = None

    def charge(times, tests):
        return sum(times.get(test, 0) for test in tests)

    def spare_replay(tests):
        # The check may end here only if it already took what its parts are charged below, at
        # these same prices: another check can publish dearer ones before it ends.
        times = suite_times.read(suite_times.handed(scratch, ref=None))

        def keep():
            nonlocal prices
            prices = times
        return keep if charge(times, tests) <= time.monotonic() - started - sum(excluded) else None

    def owed():
        # A test file the stack adds is on no record yet.
        added = [path for path, old in suite_times.origins(scratch, checked_target[2]).items() if path != old]
        return dict.fromkeys(prompts.changed_test_paths(None, named=False, changed=added)) | listed

    flaky = [] if flaky is None else flaky
    absent = [] if absent is None else absent
    checked = (directory, None, kind, identity["head_sha"])
    # Tests named alone cost what a model's own test does, which takes no turn: on a host out of
    # CPU none comes until it is idle, and the wait held whole lines up to an hour (30 Oct 2026).
    with ((nullcontext() if only else gate.list_turn(None, log_path, log, cmds, scratch,
                                                     shard=shard, context=context)) as sharded,
          gate._record(scratch) if finish_all else nullcontext() as snapshot):
        # Every test on record, as it stood for this check: one edited since it was timed is owed too.
        listed = suite_times.estimates(snapshot) if finish_all else None
        helper_free = None
        # A spare check must never get the last turn ahead of the check it predicts.
        if (checked_target and not only and sharded and sharded == suite and len(cmds) == 1
                and attempt and attempt.sample):
            try:
                from . import verification_trial
                helper_free = verification_trial.dispatch(
                    *checked_target, identity["head_sha"], wait["line"], identity["tree_sha"],
                    attempt.sample)
            except (gitcall.Stopped, record.StopRequested):
                raise
            except Exception:
                pass
        started = time.monotonic()      # a wait for the turn is no part of what a check costs
        ok, text = gate.run_done_when(
            cmds, scratch, log_path, set(),
            3600 * state.get("ceiling_hours", record.CEILING_HOURS), log,
            silence=60 * state.get("silence_minutes", record.SILENCE_MINUTES), heavy=True,
            marks=marks, shard=shard, pieces=pieces, only=only, confirmed=confirmed,
            flaky=flaky, checked=checked, exits=exits, timings=timings, took=lengths,
            absent=absent, known={suite: over} if over else {}, blamed=lead or kind == "landing",
            clean_timings=clean_timings, excluded=excluded, before_replay=before_replay,
            finish_all=finish_all, owed=owed if shorten else None,
            spare_replay=spare_replay if len(cmds) == 1 and not (shard or only or over or finish_all) and (
                kind == "landing" or kind == "tip" and attempt) else None,
            helper_free=helper_free,
            **({"night": True} if night else {}),
            **({"retry_commands": False} if not retry_commands else {}),
            **({"split_attempts": split_attempts} if split_attempts is not None else {}),
            **({"seen": seen} if seen is not None else {}),
            **({"missing": missing} if missing is not None else {}),
            **({"failed": failed} if failed is not None else {}),
            **({"git_env": git_env} if git_env is not None else {}))
        took = time.monotonic() - started - sum(excluded)
    if ok and suite and kind == "landing" and not shard and not only:
        base = (checked_target[2] if checked_target and checked_target[2]
                else lambda: gitcall.upstream_tip(scratch, _upstream(state)))
        if failure := suite_times.refusal(scratch, base, suite, timings):
            ok = False
            text += "\n\n" + failure
    moved = (not clean or gitcall.commit_identity(scratch, env=env) != identity
             or not _clean_checkout(scratch, env, excused))
    if moved:
        ok = False
        for items in (exits, seen, missing, failed):
            if items is not None:
                items.clear()
        confirmed.clear()   # a test that failed on whatever it moved to says nothing of the pin
        absent.clear()      # nor one that was not there
        text += ("\n\nCheckout changed during the final check; "
                 "these commands do not verify the pinned commit.")
    if lead:
        if not _repeats(marks, exits):
            confirmed.clear()
        for named in confirmed.values():
            history.test_reds(checked, named, ())
    if ok and not shard and not only:
        # Green only here: a suite's pieces end on a helper, in retries or at the deadline after
        # the gate's own measure, and a suite that passed is refused above.
        costs = gate.checked_green(scratch, lengths)
        # The line as this tree declares it: a change that itself cuts the suite starts no run.
        own = gitcall.declared(scratch, "tests")
        if own in costs:
            gate.split_suite_run(directory, state, own, lengths[own][0], costs[own], log)
            gate.tidy_suite_run(directory, state, own, scratch, costs[own], log)
    text = f"Commit: {identity['head_sha']}\nTree: {identity['tree_sha']}\n\n{text}"
    log_path.write_text(text)
    if not moved and not night:
        # a pinned piece passing ran just `only` of its tests, and without them, none it names
        _flaked(config.RUNS / wait["line"], directory, state, scratch, identity["tree_sha"],
                log_path, log, flaky,
                {cmd: [test for tests in confirmed.get(cmd, {}).values() for test in tests]
                 for cmd in cmds},
                {cmd: only if shard else None for cmd, mark in zip(cmds, marks)
                 if mark == 0 and (only or not shard)})
    red = red_part(cmds, marks, pieces, confirmed, suite, ok, parts, over)
    if gate.SHORTENED in pieces.get(suite, {}).values() and not moved:     # every other piece passed
        red["shortened"] = True
    # Parts run alone one after another, at what the record holds for their tests, where the
    # check runs its pieces at once: a change that broke every piece left 22 parts, close to two
    # hours, ahead of a whole check that took one (14 Nov 2026).
    # A tip's parts are only recorded.
    if parts and kind == "landing":
        if finish_all:
            prices = listed
        times = prices if prices is not None else suite_times.read(suite_times.handed(scratch, ref=None))
        if charge(times, (test for part in parts for test in part["tests"])) > took:
            parts.clear()
    # A moved checkout cleared its confirmations above. Every red piece must
    # have a repeat of its own, and even a recovered timeout costs a whole check.
    if (finish_all and listed and (ok or parts and red["command"] == suite) and (codes := pieces.get(suite))
            and len(codes) == int(next(iter(codes)).split("/")[1])
            and all(gate.ran_to_end(code) for tries in exits for code in tries)
            and all(code == 0 or confirmed.get(suite, {}).get(share) for share, code in codes.items())):
        attempt.rerun = SimpleNamespace(
            tree=identity["tree_sha"], suite=suite, times=listed, took=took, parts=parts, at=time.time(), code=_code(),
            passed=suite_times.resolve_labels(gate._without_failed_times(timings[suite][0], flaky)))
    if attempt and not any(map(red.get, ("short", "interrupted", "excused"))):
        attempt.evidence = parts, flaky, exits
    return ok, text, red and {**red, "commit": identity["head_sha"]}


def _upstream(state):
    """The remote branch `state`'s run lands on."""
    upstream = state.get("target") or state["base"]
    return upstream if upstream.startswith("origin/") else f"origin/{upstream}"


def _put_back(scratch, commit):
    """Put `scratch` at `commit`, clean, for the next check on it: detached, as a branch a check
    checked out there is shared with the repository and keeps its commit."""
    from . import run
    env = gitcall.reset_env(scratch)
    run.git(scratch, "checkout", "--force", "--detach", commit, env=env)
    # With one -f, Git skips repositories cloned by a check and still succeeds.
    run.git(scratch, "clean", "-ffdx", env=env)


def _member_commit(repo, state, head):
    """One remote's line can contain private commits from separate clones."""
    from . import run
    if run.git_out(repo, "cat-file", "-e", f"{head}^{{commit}}")[0] == 0:
        return 0, ""
    source = state.get("worktree") or state.get("repo") or str(repo)
    return run.git_out(repo, "fetch", "--no-tags", "--no-write-fetch-head", "--", str(source), head)


def _pr_moved(directory, state, heads):
    """Why a PR in the line no longer holds the head that passed its review, or "": its seat
    pushed since.  `heads` keeps each PR's head for the pass; an unreadable one is not moved."""
    from . import deliver, run
    url = state.get("review_pr")
    if not url:
        return ""
    if url not in heads:
        current = {}
        try:
            head = run.pr_view(url, observe=current.update).get("headRefOid")
        except config.Error:
            head = None
        heads[url] = head, current
    head, current = heads[url]
    if current and deliver.source_conflict(state, current):
        with record.record(directory) as saved:
            if saved.get("delivery_sha") == state["delivery_sha"]:
                state["delivery_conflict"] = saved["delivery_conflict"] = True
    if not head or head in deliver.own_pr_heads(state):
        return ""
    return (f"its PR's head moved to {head[:12]} after review of "
            f"{(state.get('head_sha') or '?')[:12]}: the new commits are reviewed before "
            "the line checks them")


def _stack_member(repo, state, top, upstream, opened, scratch=None):
    """Integrate a reviewed head in scratch, the one given put back at the head; no scratch
    means setup failed."""
    from . import roundloop, run
    head = (state.get("review") or {}).get("head_sha")
    if not head:
        # A green delivery whose review an older ak erased in the line: its resume takes it
        # out (`transitions.leaves_line`), and the line is checked without it.
        return None, "ERROR: no reviewed commit: the run's review is gone\n"
    if scratch:
        _put_back(scratch, head)
    else:
        code, out = _member_commit(repo, state, head)
        if code:
            return None, f"[exit {code}]\nERROR: reviewed commit {head} is unavailable\n{out}"
        scratch, text = _scratch(repo, head, opened)
        if text:
            return None, text
    lp = SimpleNamespace(state=state, wt=scratch,
                         base_sha=state.get("base_sha") or
                         run.git(scratch, "merge-base", head, top))
    how = roundloop.how_to_integrate(lp)
    code, out = (gitcall.merge if how == "merge" else gitcall.rebase)(scratch, top)
    args = ("merge", "--no-edit") if how == "merge" else gitcall.REBASE
    text = (f"$ git {' '.join(args)} {top}\n[exit {code}]\n"
            f"ERROR: {how} of {upstream} failed\n{out}") if code else ""
    return scratch, text


def once_commands(directory, state, scratch, tip):
    """The task's landing commands, including the target suite even if the task omitted it."""
    from . import task
    _, body, _ = task.parse_task(directory / "task.md")
    # A review PR owes the target's suite, never an earlier head's suite too.
    cmds = [] if state.get("review_pr") else task.done_when(body, directory / "task.md")
    # Only the original base and the tip a repair was written for identify old spellings
    # of the suite. An intermediate base can match an independent check by coincidence.
    base = state.get("task_base_sha", state.get("base_sha"))
    earlier = []
    for commit in (base, state.get("repair_tip")):
        if commit:
            # Unreadable history keeps the task's `# once` line rather than dropping it or failing.
            with suppress(config.Error, OSError):
                if suite := gitcall.declared_at(scratch, f"{commit}^{{commit}}", "tests"):
                    earlier.append((suite, True))
    cmds = [cmd for cmd in cmds if task.split_once(cmd) not in earlier]
    return task.group_commands(gitcall.with_suite(cmds, scratch, ref=tip))[1]


def _landing_checks(directory, state, scratch, tip):
    """The member's own landing checks on `scratch`: its `# once` commands and the suite.

    The target's suite judges the change, and a `tests:` line the change rewrites must pass
    too: once on the target it is the only suite every later change lands through, and one
    that cannot run there would refuse them all (owner rule, 21 Oct 2026: "landing also runs a
    branch's changed tests: line, besides main's, and refuses the branch if that new line
    fails")."""
    from . import gate
    once = once_commands(directory, state, scratch, tip)
    # Added after grouping: a shell line with an odd quote would hide a `# once` marker.
    own = gitcall.declared(scratch, "tests")
    suite = gitcall.declared_suite(scratch, ref=tip)
    if own and suite and own != suite:
        # A line starts as many pieces at once as the host fits at its cost: unmeasured, a
        # rewritten line took twice the places its suite's cost fits (11 Nov 2026).
        gate.inherit_suite_cost(own, suite, scratch)
    if own and own not in (suite, *once):
        once.append(own)
    return tuple(once)


def _check_tests(directory, state, scratch, tree, command, piece, tests, log, over=(), batch=None,
                 covered=None, *, required=False):
    """The stack's answer from just `tests` of `command`'s `piece`, or {} if inconclusive.  A
    pass, each test named as run or as not there, one a later member adds
    (`gate.passes_what_it_holds`), moves the narrowing deeper and answers for nothing else; a
    failure, of the tests confirmed, moves it earlier.  Anything else proves nothing -- a test
    the suite skips without naming it -- so that stack gets its whole check on its original
    checkout. A rerun of files known to be present (`required`) cannot pass by reporting
    them absent. Those among `over`, the target's own red, the stack passes unrun.
    """
    tests = [test for test in tests if test not in over]
    if not tests:
        return {"land": tree}
    identity = gitcall.commit_identity(scratch, env=_scratch_env(scratch))
    log_path = directory / f"lander-{tree}-tests.log"
    absent, exits = [], []
    with (_isolation(directory, state, covered),
          landing_history.check(directory, state, identity, "narrow", batch) as attempt):
        ok, text, red = _check(directory, state, scratch, [command], log_path, log, suite=command,
                               shard=piece or None, only=tests, absent=absent, exits=exits, over=over,
                               attempt=attempt)
        _put_back(scratch, identity["head_sha"])
        if (ok or absent) and not (required and absent):
            attempt.outcome = "pass"
            return {"land": tree}
        if not red.get("tests"):
            # gate.unnamed turns a zero into a 1. Only the original exits distinguish silence.
            if (attempt.marks == [1] and type(attempt.marks[0]) is int
                    and not red.get("interrupted") and not red.get("short")
                    and len(exits) == 1 and type(exits[0]) is list and len(exits[0]) > 1
                    and all(type(code) is int and code == 0 for code in exits[0])):
                attempt.outcome = "unanswered"
            return {}
        attempt.outcome = "fail"
        return {"fix": {"line": prompts.first_failure(text), "log": str(log_path), **red}}


def _probe(directory, state, scratch, tree, command, tests, cost, here=False, batch=None,
           covered=None):
    """Whether just `tests` of `command` pass on the stack `scratch` holds, run once as a suite
    helper's piece of `cost` (CPUs, MiB) runs them (`gate.pinned`), on a helper or `here` in a
    box as the single step runs them: True where each was named as run (`AK_RAN`) or as not
    there (`gate.passes_what_it_holds`), False where a requested test or a part inside one shown
    run (`gate._shown_run`, excluding tests named absent unless individually run) was named as
    failed (`AK_FAILED`) even on exit 0, or silence stopped it before it ended one of them
    (`gate.unfinished`).  A failed run naming a requested test as failed but neither run nor
    absent gives only a "hint" to try earlier stacks.  None otherwise, including a runner
    that did not end (`gate.ran_to_end`) or a helper that lost a report.
    It takes no turn and keeps no flaky sighting: a red only a probe shows is no evidence
    (`_check_tests` decides)."""
    from . import gate, history, run
    with _isolation(directory, state, covered) as publish, ExitStack() as done:
        asked, head = time.time(), run.git(scratch, "rev-parse", "HEAD", env=gitcall.reset_env(scratch))
        times = suite_times.handed(scratch)
        log_path = directory / f"lander-{tree}-probe.log"
        silence = 60 * state.get("silence_minutes", record.SILENCE_MINUTES)
        stops = []
        alias, _, piece = done.enter_context(
            gate.selected_piece(scratch, command, tests, times, cost, here=here))
        if here:
            done.callback(_put_back, scratch, head)
        elif not alias:
            return None
        on_child = publish.bind(place=alias) if publish else None
        on_wait = publish.wait(None) if alias and on_child else None
        identity = {"head_sha": head, "tree_sha": tree}
        attempt = done.enter_context(landing_history.check(directory, state, identity, "probe", batch))
        with history.check((directory, None, "landing", head), command, asked, alias) as ended:
            with log_path.open("wb") as output:
                # A hang ends as a suite piece's first go does, at its suite's pace: its round
                # waits for it.
                how = {"cwd": str(scratch), "activity": log_path, "output": output,
                       "silence": gate.quiet_window(command, scratch, None, silence) or silence,
                       "on_timeout": lambda why, _pid: stops.append(why),
                       "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
                limit = 3600 * state.get("ceiling_hours", record.CEILING_HOURS)
                try:
                    code, killed, named = piece(limit, ended, on_child=on_child, on_wait=on_wait,
                                                **how)
                finally:
                    if on_wait:
                        publish.finished(None)
            # Resolve before history.check commits so exit 0 never masks a reported failure or lost report.
            if stops == ["silence"] and gate.unfinished(tests, log_path, named["failed"]):
                ended["exit"] = None if killed else code or 1
                return False
            if killed or not gate.ran_to_end(code):
                ended["exit"] = None if killed else code
                return None
            ran, failed, absent = named.values()
            if None in (ran, failed, absent):
                ended["exit"] = code or None
                return None
            eligible = [test for test in failed if gate._in_tests(test, tests)
                        and (test not in absent or test in ran)]
            if gate._shown_run(tests, ran, eligible):
                ended["exit"] = code or 1
                attempt.marks.append(ended["exit"])
                attempt.outcome = "fail"
                return False
            if code and set(tests).intersection(failed).difference(absent):
                ended["exit"] = code
                attempt.marks.append(code)
                return "hint"
            if gate.passes_what_it_holds(code, tests, ran, failed, absent):
                ended["exit"] = code
                attempt.marks.append(code)
                attempt.outcome = "pass"
                return True
            ended["exit"] = code or None
            attempt.marks.append(code)
            return None


def _round(stacks, floor, high, command, tests, log, batch):
    """One round of a red stack's narrowing: probes (`_probe`) of the stacks between `floor` and
    `high`, as many as the suite helpers have places for, or where they have none as this host
    fits (`gate.places`), spread evenly and all at once, and each probed stack's answer once
    the last has ended; {} where neither has a place.  Probes running the same tests end about
    together, so waiting for the last costs little, and none outlives its round: nothing is
    ever called off on a helper."""
    from . import gate, helper
    cost = gate.suite_cost(command, stacks[high][2], None)[1:]
    away = helper.places(*cost, stacks[high][2])
    count = min(away or gate.places(*cost), high - floor - 1)
    picked = [floor + (n + 1) * (high - floor) // (count + 1) for n in range(count)]
    with ThreadPoolExecutor(max_workers=max(1, count)) as pool:
        probes = {index: pool.submit(_probe, *stacks[index][:4], command, tests, cost, not away,
                                     *batch(index))
                  for index in picked}
    answers = {index: probe.result() for index, probe in probes.items()}
    if answers:
        said = {True: "passes", False: "fails", "hint": "reports an unconfirmed failure",
                None: "proves nothing"}
        log(f"{' '.join(tests)} {'on the suite helpers' if away else 'on this host'}: " +
            ", ".join(f"{said[answer]} up to {stacks[index][0].name}"
                      for index, answer in answers.items()))
    # A hint can shorten the search only beyond the deepest pass in this round.
    passed = max((index for index, answer in answers.items() if answer is True), default=floor)
    for index, answer in answers.items():
        if answer == "hint":
            answers[index] = False if index > passed else None
    return answers


class _Obsolete(Exception):
    """A run in the stack under check was stopped: no answer for that stack is worth a retry."""


def _tree_blob(where, tree_oid, path):
    """(mode, blob OID) of regular file `path` in `tree_oid`, or None if absent, non-regular or unreadable."""
    if not landing_history._oid(tree_oid):
        return None
    env = {**gitcall.base_env(where), **gitcall.EXACT_PATHS, **gitcall.LOCAL_OBJECTS, "GIT_NO_REPLACE_OBJECTS": "1"}
    try:
        raw = gitcall.git(where, "ls-tree", "-z", "--full-tree", tree_oid, "--", path, env=env, decode=bytes)
    except gitcall.Stopped:
        raise
    except (config.Error, OSError):
        return None
    if not raw.endswith(b"\0") or len(entries := raw[:-1].split(b"\0")) != 1:
        return None
    meta, sep, name = entries[0].partition(b"\t")
    if sep != b"\t" or name != path.encode() or not meta.isascii():
        return None
    mode, kind, oid = (meta.decode("ascii").split() + ["", "", ""])[:3]
    return (mode, oid) if mode in ("100644", "100755") and kind == "blob" and landing_history._oid(oid) else None


def _upstream_changed_test(state, scratch, tree, target_tree, checked_target, tests):
    """`(path, new_tip)` when upstream edited an inherited regular test file in `tests`, else None."""
    from . import gate
    if not (tests and checked_target and all(map(landing_history._oid, (checked_target[2], target_tree, tree)))):
        return None
    repo, upstream, tip = checked_target
    files = dict.fromkeys(p for t in tests if isinstance(t, str) and suite_times.runner_path(t) and (p := gate._test_file(t)))
    inherited = {p: base for p in files if (base := _tree_blob(repo, target_tree, p)) and _tree_blob(scratch, tree, p) == base}
    if not inherited:
        return None
    try:
        new_repo, new_upstream, new_tip, new_tree = _fetch_target(state)
    except (gitcall.Stopped, record.StopRequested):
        raise
    except (config.Error, OSError, ValueError):
        return None
    if new_upstream != upstream or new_tip == tip or new_tree == target_tree or not all(map(landing_history._oid, (new_tip, new_tree))):
        return None
    for path, base in inherited.items():
        if (fresh := _tree_blob(new_repo, new_tree, path)) and fresh != base:
            return path, new_tip
    return None


def _check_tree(directory, state, scratch, tree, checks, log, suite, over=(), batch=None,
                target_tree=None, checked_target=None, covered=None, isolating=False, cold=None,
                finish_all=False, shorten=False):
    """The stack's answer from its whole check, a red one with the `parts` it confirmed
    (`red_part`), {} where it ran out of memory again or an inherited repeated test file changed
    upstream, `land` with `behind` where a red piece's replay was shortened (`_check`), or None
    where an unmerged run in it was stopped before its red pieces went whole again: they had hours
    to go for a tree nobody will land, so the check ends there, interrupted in history, its runs'
    rows kept."""
    from . import gate
    log_path = directory / f"lander-{tree}.log"
    parts, exits, flaky = [], [], []
    identity = gitcall.commit_identity(scratch, env=_scratch_env(scratch))
    clean_timings = None if over else {}
    shadow = None if over or target_tree is None else (target_tree, tree, checks)
    names = batch[0] if batch else [directory.name]
    # those after its own member only share the answer: the tree holds none of them
    included = names[:names.index(directory.name) + 1]
    moved_test = None

    def check_stopped():
        for name in included:
            try:
                record.stop_check(directory.parent / name)
            except record.StopRequested as exc:
                # one already on the target holds its place under the stack, as the pass
                # reads it (`publish`): its stop leaves the tree as wanted as before
                stopped = record.read_state(directory.parent / name) or {}
                if stopped.get("merged") or stopped.get("on_target"):
                    continue
                log(f"{exc} during its check: the stack's red pieces do not run whole again")
                raise _Obsolete from exc

    def still_wanted(repeated=()):
        nonlocal moved_test
        check_stopped()
        if not (repeated and finish_all and not isolating and not over
                and batch and batch[1] > 1 and suite and list(checks) == [suite]
                and suite not in cold and gate.names_shard(suite)
                and identity["tree_sha"] == tree):
            return False
        changed = _upstream_changed_test(state, scratch, tree, target_tree, checked_target, repeated)
        if not changed:
            return False
        check_stopped()
        moved_test = changed
        path, new_tip = changed
        log(f"{checked_target[1]} changed {path} at {new_tip[:12]} while {directory.name}'s tree "
            f"still fails it: ending this pass for a fresh whole check on {new_tip[:12]}")
        return True

    members = covered or [(directory, state)]
    with suppress(_Obsolete), check_activity.prepare(members, isolating=isolating), landing_history.check(
            directory, state, identity, "check", batch, collect=clean_timings is not None,
            shadow=shadow, scratch=scratch) as attempt:
        checks = list(checks)
        if cold is None:
            cold = {cmd for cmd in checks if _needs_whole(directory, state, cmd)}
        runs = [gate.Unsharded(cmd) if cmd in cold else cmd for cmd in checks]
        ok, text, red = _check(directory, state, scratch, runs, log_path, log, suite=suite,
                               exits=exits, flaky=flaky, parts=parts, over=over, attempt=attempt,
                               clean_timings=clean_timings, checked_target=checked_target,
                               before_replay=still_wanted, finish_all=finish_all, shorten=shorten)
        if red.get("short"):
            if gate.names_shard(red["command"]):
                why = (f"AK_SHARD={red['piece']} of {directory.name}'s tree "
                       "ran out of memory again, run alone")
            else:
                why = f"{red['command']} on {directory.name}'s tree ran out of memory"
            log(f"{why}: nobody is blamed; the next pass checks it again")
            attempt.outcome = "short"
            return {}
        if red.get("shortened"):
            log(f"AK_SHARD={red['piece']} of {directory.name}'s tree never passed whole: each change in it "
                "may land on its own checks, and the suite still owes its answer")
            attempt.outcome = "unanswered"
            return {"land": tree, "behind": True}
        if ok and clean_timings:
            attempt.maintenance = suite_maintenance.observation(
                scratch, identity["tree_sha"], clean_timings)
        if ok or "over" in red:
            attempt.outcome = "pass" if ok else "over"
            return {"land": tree, **red, **({"rerun": attempt.rerun} if hasattr(attempt, "rerun") else {})}
        attempt.outcome = "fail"
        if moved_test:
            return {}
        fix = {"line": prompts.first_failure(text, red.get("command")), "log": str(log_path), **red}
        hint = _flaky_hint(checks, suite, attempt.marks, red, parts, exits, flaky, over)
        return {"fix": fix, "parts": parts, **({"hint": hint} if hint else {}),
                **({"rerun": attempt.rerun} if hasattr(attempt, "rerun") else {})}


def _waits_for_company(turn, held, stacks, checks, suite, log, since=None):
    """Whether `checks`, the whole check of the last of `stacks` on those before it, wait, the
    pass then ending with none started: where they run a suite, the target's `suite` or a
    `tests:` line one of `stacks` declares (`_landing_checks`), while the host has no room
    for all its pieces at once (`gate.fits_whole`), the line holds no member launched
    `--first`, no repair and no held install's fix (`update.first_place`, admitted as `--first`
    is), and its longest-ready member without a verdict (or the oldest unproven merge owed, if
    older) has waited under COMPANY times the longest any of those suites took in its last green
    whole check, and under BATCH, both from `since` where the check is no member's (`_prove_tip`):
    a suite never measured green waits none, as its first check measures it.
    Nor do they wait where every suite without that room has a kept use (`gate.green_cpus`)
    above 0 and no higher than the processors the host had idle on average since the line's
    kept reading (`_idle_mean`): two lines held 64 hours from 17 to 20 Nov 2026 while their
    suites, using 3.8 and 5.3 processors, would have fitted in idle ones in four of five held
    minutes. A single sharded suite that chooses the turn also starts if its recorded pace
    on spare places here beats the remaining wait. A turn here asks no helper (`gate_turn`).
    The owner, 24 Nov 2026: landing's speed-up stops at this hold.  A line still checks with its
    whole suite, and a piece still counts `gate.HEAVY_CPUS` at least: only the tests a change can
    reach would find a red late and put several merges back, and more pieces at once fail tests
    on timing, either for minutes off a check of 20 to 26 (measured 22 and 23 Nov 2026).
    Lines ran their suites whole back to back, 19 to 32 runs a day a project, each for the few
    members that joined during the last, on a host loaded over twice its processors (13 to 16
    Nov 2026): one run now covers up to two hours of changes.  A run's end left a processor idle
    for a minute, and 27 of a day's 65 runs started in that dip for the one or two members there
    (16 Nov 2026): a suite takes every free turn for some 40 minutes, so only room for all of it
    says no other work waits on it, or its use idle on average a minute and more.  Asked of
    the clock, the readings and the line as they are, whatever led the pass to the run, and
    only the host's reading informs a later decision: the callers that retry a pass ask again.
    The test suites' `AK_MAX_RUNS=0` lifts it, as every host gate."""
    from . import gate, history
    if os.environ.get("AK_MAX_RUNS") == "0":
        return False
    members = [state for _, state in line(turn)]
    if since is None:
        starts = [state["waiting_on"]["joined"] for state in members
                  if state.get("state") == "waiting" and not record.process_active(state)
                  and (state.get("review") or {}).get("verdict") == "PASS"
                  and unchecked(state["waiting_on"])]
        starts += [merge["at"] for merge in behind.owed(turn) if not merge.get("proven")]
        since = min(starts, default=0)
    if any(state.get("first") or state.get("repair") or update.first_place(state)
           for state in members):
        return False
    cwd = stacks[-1][2]
    suites = {suite, *(gitcall.declared_at(scratch, tree, "tests")
                       for _, _, scratch, tree, *_ in stacks)} & set(checks)
    ends = since + min(BATCH, COMPANY * max(
        (gate.green_seconds(command, cwd) for command in suites), default=0))
    if time.time() >= ends:
        return False
    cramped = [command for command in suites if not gate.fits_whole(command, cwd)]
    mean = _idle_mean(held) if cramped else None
    # the use as its decimal was kept: the float 2.1 is above 21/10
    if not cramped or mean is not None and all(
            0 < Fraction(str(gate.green_cpus(command, cwd))) <= mean for command in cramped):
        return False
    # A sharded `# once` command ahead of the suite chooses the turn for both (`_check`).
    command = next(filter(gate.names_shard, checks), None)
    forecast = None
    if mean and suites == {command} and gate._home_tests():
        _, cpus, mem_mb = gate.suite_cost(command, cwd, None)
        places = min(gate.places(cpus, mem_mb), mean // Fraction(str(cpus)))
        if places:
            _, project = gitcall.repository_ids(cwd)
            pace, _ = history.suite_pace(project, command, places)
            forecast = pace.get(history.machine_name())
    now = time.time()
    remaining = ends - now
    if remaining <= 0 or forecast is not None and forecast < remaining:
        return False
    # half up, as the float 2.55 is below 51/20
    log(f"no room for all the suite's pieces at once: this hold ends by "
        f"{time.strftime('%H:%M', time.localtime(ends))}" + ("" if mean is None else
        f", {math.floor(mean * 10 + Fraction(1, 2)) / 10:.1f} processors idle on average"))
    held.window = now, ends
    return True


def _idle_mean(held):
    """The processors the host had idle on average since the line's kept reading (`held.idle`),
    a Fraction, or None if either reading is missing, their tick rates differ, the boot clock
    or idle counter moved backwards, or less than IDLE_SPAN elapsed.  Admission reads the host
    once a pass and leaves `held.idle` as what the pass keeps should it wait: the kept reading
    where that is under IDLE_SPAN old or the host unread, else now's."""
    from . import host
    if "mean" not in vars(held):
        now, kept, held.mean = host.idle_reading(), held.idle, None
        if now and kept and kept.clk_tck == now.clk_tck and kept.boot_ns <= now.boot_ns and (
                kept.cpu_idle_ticks <= now.cpu_idle_ticks):
            if now.boot_ns - kept.boot_ns < IDLE_SPAN * 10**9:
                return None
            held.mean = Fraction((now.cpu_idle_ticks - kept.cpu_idle_ticks) * 10**9,
                                 now.clk_tck * (now.boot_ns - kept.boot_ns))
        if now:
            held.idle = now
    return held.mean


def _held_stack(raw):
    if (isinstance(raw, dict) and raw.keys() == {"digest", "trees"}
            and isinstance(raw["digest"], str) and re.fullmatch("[0-9a-f]{64}", raw["digest"])
            and isinstance(raw["trees"], list) and raw["trees"] and all(map(landing_history._oid, raw["trees"]))):
        return raw


@check_activity._optional()
def _hold_inputs(turn, repo, members):
    """The mutable inputs to scratch integration. Check both sides of the build."""
    if line(turn) != members or any(s.get("review_pr") or s.get("repair") or s.get("first")
                                   or Path(s["repo"]) != repo for _, s in members):
        return
    env = {k: v for k, v in os.environ.items() if k.startswith("GIT_")}
    if any(env.get(k) for k in ("GIT_REPLACE_REF_BASE", "GIT_GRAFT_FILE", "GIT_SHALLOW_FILE")):
        return
    layouts = {p: gitcall._integration_identity(Path(p), False)
               for p in sorted({s.get("worktree") or str(repo) for _, s in members} | {str(repo)})}
    common = layouts[str(repo)][0][2]
    if any(layout[0][2] != common for layout in layouts.values()):
        return
    cfg = gitcall.git(repo, "config", "--list", "--null", decode=bytes)
    settings = {k.lower(): os.fsdecode(v) for k, _, v in (item.partition(b"\n") for item in cfg.split(b"\0"))}
    if any(k.startswith((b"includeif.", b"include.", b"filter.")) or k == b"extensions.worktreeconfig"
           or k.startswith(b"merge.") and k.endswith(b".driver") for k in settings):
        return
    hooks = Path(settings.get(b"core.hookspath", common / "hooks"))
    if not hooks.is_absolute() or hooks != Path(os.devnull) and hooks.exists() and any(
            not path.name.endswith(".sample") for path in hooks.iterdir()):
        return
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    attributes = Path(settings.get(b"core.attributesfile", xdg / "git/attributes"))
    if not attributes.is_absolute():
        return
    files = []
    for path in (common / "info/attributes", Path("/etc/gitattributes"), attributes):
        if path != Path(os.devnull):
            with suppress(FileNotFoundError):
                files.append((path, gitcall._metadata_input(path)))
    refs = gitcall.git(repo, "--no-lazy-fetch", "for-each-ref", "--format=%(refname) %(symref) %(objectname)",
                       "--", "refs/replace", *(f"refs/heads/{s['branch']}" for _, s in members))
    if "refs/replace/" not in refs:
        return hashlib.sha256(repr((layouts, cfg, files, refs, sorted(env.items()))).encode()).hexdigest()


@check_activity._optional()
def _hold_plan(repo, tip, target_tree, members, trees, inputs, prior=None):
    """Only plain stacks with the target's unchanged rules. No verdict comes from these trees."""
    suite = gitcall.declared_at(repo, tip, "tests")
    own = [tuple(once_commands(d, s, repo, tip)) for d, s in members]
    raw = [_code(), tip, target_tree, inputs, [(str(d), s) for d, s in members], suite, own, trees]
    digest = hashlib.sha256(json.dumps(raw, sort_keys=True, allow_nan=False).encode()).hexdigest()
    if not suite or len(trees) != len(members) or prior and digest != prior["digest"]:
        return
    git = functools.partial(gitcall.git, repo, "--no-lazy-fetch")
    heads = {s["review"]["head_sha"] for _, s in members}
    commits = heads | {s[k] for _, s in members
                       for k in ("base_sha", "task_base_sha", "repair_tip") if s.get(k)}
    if not all(map(landing_history._oid, commits)):
        return
    for head in heads:
        commits.update(git("merge-base", "--all", tip, head).splitlines())
    agents = git("ls-tree", target_tree, "--", "AGENTS.md")
    if not agents.startswith(("100644 blob ", "100755 blob ")) or any(
            git("ls-tree", tree, "--", "AGENTS.md") != agents for tree in trees):
        return
    objects = functools.partial(git, "rev-list", "--objects", "--no-object-names", "--missing=error")
    replay = objects(*(f"{tip}..{head}" for head in heads))
    contents = objects(*(f"{ref}^{{tree}}" for ref in commits | set(trees) | {tip}))
    # Enumeration alone can read the header of a truncated blob. Force Git to read
    # the contents, including blobs only an intermediate rebase step needs.
    packed = gitcall.run_capped(
        ["git", "-C", str(repo), "--no-lazy-fetch", "pack-objects", "--stdout", "-q", "--threads=1",
         "--compression=0", "--window=0", "--depth=0", "--no-reuse-object"],
        gitcall.local_cap(), data=f"{contents}\n{replay}".encode(), stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL, env=gitcall.call_env())
    if packed.returncode:
        return
    return {"digest": digest, "trees": trees}, suite, own


def _batch_commands(own, suite):
    owed = dict.fromkeys(cmd for checks in own for cmd in checks)
    return tuple(cmd for cmd in owed if cmd != suite) + ((suite,) if suite else ())


def _recheck_hold(turn, members, repo, tip, target_tree, log, ready, held, inputs):
    from . import gate
    prior = _held_stack(held.prior_hold)
    if not prior or not (plan := _hold_plan(repo, tip, target_tree, members, prior["trees"], inputs, prior)):
        return False
    hint, suite, own = plan
    trees = hint["trees"]
    limit = gate.whole_checks_that_fit(suite)
    if limit < 1 or len(members) > 1 and len(set(zip(trees, own))) <= limit:
        return False
    if any(set(trees).intersection(_answering(turn, kind)) for kind in ("trees", "red_stacks")):
        return False
    stacks = [(m, s, repo, t) for (m, s), t in zip(members, trees)]
    checks = own[0] if len(own) == 1 else _batch_commands(own, suite)
    if ready({}) != len(members) or not _waits_for_company(turn, held, stacks, checks, suite, log):
        return False
    landing_history.hold(turn.name, members[-1][0].name, trees[-1], ([m.name for m, _ in members], len(members)))
    held.waited, held.held_stack = True, hint
    check_activity.hold(held, members)
    return True


def _last_check(turn, members, repo):
    """What the line's last whole check with company proved (`_check`), while it holds one of `members` as last
    approved: where the target failed it, or one ahead did not land, the next pass goes on from it.  Those it
    answered deliver in turn, so the first that has not landed had its go, however that ended, and nobody behind
    it: that one is for the next whole check, or it could come back on the same proof again and again."""
    from . import deliver, run
    with suppress(OSError, ValueError, LookupError, TypeError, AttributeError):    # none kept, or no proof
        kept = json.loads(turn.with_suffix(".checked").read_text())
        proof = SimpleNamespace(**{key: kept[key] for key in (
            "tree", "suite", "times", "took", "parts", "at", "code", "passed", "members")})
        # A test timed since has no pass there either.
        proof.times = suite_times.read(suite_times.handed(repo, ref=None)) | proof.times
        proof.members.pop(next((name for name in kept["answered"]
                                if not deliver._predecessors_landed({"after": [name]})), None), None)
        if (any(_held(proof, *member) for member in members) and time.time() - proof.at < KEEP
                and landing_history._oid(proof.tree)
                and run.git_out(repo, "cat-file", "-t", proof.tree) == (0, "tree")):
            return proof


def _held(proof, member, saved):
    """Whether `proof` holds that change as it is approved now: one fixed since brings code it never saw."""
    from . import deliver
    return proof.members.get(member.name) == deliver._approval(saved) is not None


def _run_again(stacks, rerun, carried, suite):
    """The last check's red parts, every recorded test without a pass on this file and the test files the
    tree gained since."""
    if rerun.suite != suite or any(s[3] == rerun.tree for s in stacks) or not any(s[4] == (suite,) for s in stacks):
        return None
    scratch, tree = stacks[-1][2:4]
    files = set(gitcall.git_bytes(scratch, "ls-tree", "-r", "-z", "--name-only", tree).split("\0")[:-1])
    changed, added = (prompts.changed_paths(SimpleNamespace(wt=scratch), tree, *only, since=rerun.tree)
                      for only in ((), ("--diff-filter=A",)))
    gained = prompts.changed_test_paths(None, named=False, changed=added)
    pieces = {test: part["piece"] for part in carried for test in part["tests"]}
    parts, cost = {}, 0
    for test in pieces | rerun.times | dict.fromkeys(gained):
        path = str(Path(_file(test)))
        if path in files and (test in pieces or test not in rerun.passed or path in changed):
            cost += rerun.times.get(test, 0)
            if cost > rerun.took or not suite_times.runner_path(test):
                return None
            parts.setdefault(pieces.get(test, "1/1"), []).append(test)
    return [{"command": suite, "piece": piece, "tests": tests} for piece, tests in parts.items()]


def _carried_parts(parts, suite, *, stored=False):
    """Valid confirmed retry candidates for `suite`, deduplicated in order, or [] on bad input."""
    from . import gate, verification_result
    if not (isinstance(suite, str) and suite and gate.names_shard(suite)
            and isinstance(parts, list) and len(parts) <= verification_result.PIECES):
        return []
    keys, kept, seen = ({"piece", "tests"} if stored else {"command", "piece", "tests"}), [], set()
    for part in parts:
        if (not isinstance(part, dict) or part.keys() != keys or (not stored and part["command"] != suite)
                or not (isinstance(piece := part["piece"], str)
                        and re.fullmatch(r"[1-9][0-9]{0,6}/[1-9][0-9]{0,6}", piece))):
            return []
        k, n = map(int, piece.split("/"))
        if (not 1 <= k <= n <= verification_result.PIECES
                or not isinstance(tests := part["tests"], list) or not tests
                or any(not (isinstance(t, str) and t and suite_times.runner_path(t)) or t in seen for t in tests)
                or len(set(tests)) != len(tests)):
            return []
        seen.update(tests)
        kept.append({"piece": piece, "tests": list(tests)})
    return kept


def _pack_carried(parts, suite, pending, verdicts, at, checked_members):
    """Remaining confirmed target-suite parts to carry past a moved target, or None."""
    if not (record.finite_number(at) and at > 0 and landing_history._oid(code := _code())):
        return None
    kept = _carried_parts([p for p in parts if isinstance(p, dict) and p.get("command") == suite], suite)
    members = {m.name: head for m, s in pending
               if m not in verdicts and m in checked_members
               and landing_history._oid(head := (s.get("review") or {}).get("head_sha"))}
    payload = {"at": at, "code": code, "suite": suite, "members": members, "parts": kept}
    with suppress(TypeError, ValueError):
        if kept and members and len(json.dumps(payload, allow_nan=False)) <= behind._LIMIT:
            return payload
    return None


def _unpack_carried(raw, suite, stacks, scratch):
    """Restore valid, non-stale target-suite leads matching `stacks`, or ([], None).
    Hints only: another valid ak commit ID is accepted; only fresh checks decide outcomes."""
    from . import gate
    if (not isinstance(raw, dict) or raw.keys() != {"at", "code", "suite", "members", "parts"}
            or not landing_history._oid(raw["code"]) or raw["suite"] != suite):
        return [], None
    with suppress(TypeError, ValueError, RecursionError):
        if len(json.dumps(raw, allow_nan=False)) <= behind._LIMIT:
            at, now, saved = raw["at"], time.time(), raw["members"]
            if (record.finite_number(at) and 0 < at <= now and now - at < KEEP
                    and isinstance(saved, dict) and saved
                    and all(isinstance(n, str) and n and landing_history._oid(h) for n, h in saved.items())
                    and any(m.name in saved and saved[m.name] == (s.get("review") or {}).get("head_sha")
                            for m, s, *_ in stacks)
                    and (kept := _carried_parts(raw["parts"], suite, stored=True))):
                if (green := gate.green_seconds(suite, scratch)) > 0:
                    times = suite_times.read(suite_times.handed(scratch, ref=None))
                    if sum(times.get(test, 0) for part in kept for test in part["tests"]) > green:
                        return [], None
                return [{"command": suite, "piece": p["piece"], "tests": list(p["tests"])} for p in kept], at
    return [], None


def _check_members(turn, members, repo, tip, target_tree, log, *, ready, held, prefix=(),
                   tip_green=None, over=None, proved=None):
    from . import deliver, gate, run, worker
    if prefix:
        wait = prefix[-1][1]["waiting_on"]
        # A cut-short batch must finish delivering before its target can be probed, and no stack
        # stands on changes no whole check passed.
        if wait.get("behind") or wait.get("tested", wait["land"]) != wait["land"]:
            return {}
    directory, state = members[0]
    upstream = _upstream(state)
    inputs = None
    if not (prefix or over or tip_green or held.fruitless or os.environ.get("AK_MAX_RUNS") == "0"):
        inputs = _hold_inputs(turn, repo, members)
        if inputs and _recheck_hold(turn, members, repo, tip, target_tree, log, ready, held, inputs):
            return {}
    # Consumed once on entry to checking so stale or non-matching leads never linger.
    prior_carried = getattr(held, "carried", None)
    if prior_carried is not None:
        held.carried = None
        if isinstance(getattr(held, "start", None), dict) and held.start.pop("carried", None) is not None:
            _keep_passes(turn, held.start)
    pending, verdicts = list(members), {}
    heads = {}      # each PR's head on GitHub, read once a pass
    tip_green = set(tip_green or ())   # the pieces the target's tip passed on this pass, the
                                       # pass's own re-probe of a paused piece included
    limit = whole_over = None
    # Only PRs may repair a missing health contract.
    task = next((s for _, s in members if not s.get("review_pr")), state)
    target = SimpleNamespace(wt=repo, target=upstream, state=task)
    ahead_of_suite = not over and deliver.ahead_users(target, tip)
    rerun = _last_check(turn, members, repo) if ahead_of_suite else None    # only for the members it checked
    # the red parts the last red whole check confirmed (`_check_tree`), and when it did
    carried, carried_at = ([*rerun.parts], rerun.at) if rerun else ([], None)

    def go_whole():
        """What the last check proved settles nothing here: say whether it never had some who wait."""
        nonlocal rerun, pending
        others = not all(_held(rerun, *member) for member in pending)
        pending = [(m, s) for m, s in pending if m not in verdicts or "land" in verdicts[m]]
        turn.with_suffix(".checked").unlink(missing_ok=True)
        rerun = None
        return others

    def target_moved():
        if _fetch_target(state)[3] in {
                target_tree, *(saved["waiting_on"]["land"] for _, saved in prefix),
                *(answer.get("land") for answer in verdicts.values())}:
            return False
        log(f"{upstream} moved during this pass; the next pass checks the rest on it")
        return True

    def ahead(index):
        """The runs under the stack at `index`, by name, with the tree each was checked as."""
        return {m.name: s["waiting_on"]["land"] for m, s in prefix} | {
            previous[0].name: previous[3] for previous in stacks[:index]}

    def alone(member, answer):
        # A verdict no stack ahead can change -- the member against the target's bare tip --
        # goes out at once, so its fix runs beside the checks of the members behind it.
        verdicts[member] = answer
        ready({member: answer})

    while pending:
        with ExitStack() as opened:
            top, stacks, under = tip, [], []
            # `over`'s tests are no stack's to answer for below the one holding its repair `run`
            holding = not over or over["run"] in [member.name for member, _ in prefix]
            for member, saved in prefix:
                scratch, text = _stack_member(repo, saved, top, upstream, opened)
                if text:
                    return verdicts
                top = run.git(scratch, "rev-parse", "HEAD")
                if run.git(scratch, "rev-parse", "HEAD^{tree}") != saved["waiting_on"]["land"]:
                    return verdicts
                under.append((member, saved, scratch, saved["waiting_on"]["land"],
                              _landing_checks(member, saved, scratch, tip)))
            for member, saved in pending:
                # A member that conflicted only with the culprit was never under this check.
                if rerun and not _held(rerun, member, saved):
                    continue
                moved = _pr_moved(member, saved, heads)
                if moved:
                    # The seat pushed past the head that passed review: checking that head
                    # tests code nobody will land, so the PR goes back to be reviewed.
                    log_path = member / "lander.log"
                    log_path.write_text(moved + "\n")
                    alone(member, {"fix": {"line": moved, "log": str(log_path), "moved": True}})
                    continue
                # Earlier changes can hide a target conflict, so try the bare tip first, then the
                # stack in the same checkout: a checkout of a large repository takes half a minute
                # on a busy disk (two for each of 24 members held a pass 28 minutes, 30 Oct 2026).
                scratch, text = _stack_member(repo, saved, tip, upstream, opened)
                if text:
                    if member == directory or scratch is not None:
                        log_path = member / "lander.log"
                        log_path.write_text(text)
                        # with no checkout no command ran for `first_failure` to name: the ERROR says it
                        line = prompts.first_failure(text) or next(
                            said for said in text.splitlines() if said.startswith("ERROR: "))
                        alone(member, {"fix": {"line": line, "log": str(log_path),
                                               **({"conflict": True} if scratch is not None else {})}})
                    continue
                if top != tip:
                    scratch, text = _stack_member(repo, saved, top, upstream, opened, scratch)
                    if text:
                        continue
                # AGENTS.md is measured on the tree that lands, before any evidence answers it: a
                # tree green on a target with larger rules says nothing about the ceiling.
                failure = change_rules.rules_check(scratch, tip)
                if failure:
                    # Changes ahead of it can lengthen or shorten the file: it waits for their
                    # verdicts, and only with none ahead is the size its own to fix.
                    if top == tip:
                        log_path = member / "lander.log"
                        log_path.write_text(failure + "\n")
                        alone(member, {"fix": {"line": failure, "log": str(log_path)}})
                    continue
                top = run.git(scratch, "rev-parse", "HEAD")
                tree = run.git(scratch, "rev-parse", "HEAD^{tree}")
                holding = holding or member.name == over["run"]
                # what a stack excuses is its answer's, as its tree and checks are: two stacks
                # of one tree either side of the repair are answered each its own way
                stacks.append((member, saved, scratch, tree,
                               _landing_checks(member, saved, scratch, tip),
                               () if holding else tuple(over["tests"])))
            if not stacks:
                if rerun and go_whole() and not target_moved():
                    continue
                break
            suite = gitcall.declared_suite(stacks[0][2], ref=tip)
            if limit is None:
                limit = gate.whole_checks_that_fit(suite)
            green, red = (_answering(turn, kind) for kind in ("trees", "red_stacks"))
            # A single contributing clone can force the whole stack to run a command unsplit.
            # Keep each member's share before checking, even if that clone leaves during a retry.
            probe = (_red(turn, target_tree)[1] or {}).get("probe", {})
            cold = {suite} if "whole" in tip_green or probe.get("whole") and probe["command"] == suite else set()
            own_checks = {}
            for member, saved, _, _, own, _ in stacks:
                own_checks[member] = set(_batch_commands([own], suite))
                cold.update(cmd for cmd in own_checks[member] - cold if any(
                    _needs_whole(member, saved, cmd, where) for where in {str(repo), saved["repo"]}))
            whole = {member: checks & cold for member, checks in own_checks.items()}
            if prior_carried is not None:
                if (not rerun and not over and suite not in cold
                        and not (_red(turn, target_tree)[1]
                                 and (passed(turn, target_tree) or {}).get("tested") != target_tree)):
                    carried[:], carried_at = _unpack_carried(prior_carried, suite, stacks, stacks[-1][2])
                prior_carried = None
            # The first stack has no green prefix to attribute a cached failure to.
            # Retry its own check after a kill or flake; later evidence survives a crash.
            if not prefix:
                red.pop(stacks[0][3], None)

            def spared(command, excused):
                """Those of `excused`, its suite's own red, that `command` is spared."""
                return excused if command == suite else ()

            # Evidence answers a stack only for the checks it ran: two tasks can stack
            # the same tree, and each owes its own `# once` commands.
            def checked(entry, checks):
                ran = iter(entry.get("checks", ()))
                return (cold.intersection(checks).issubset(entry.get("unsplit", ()))
                        and all(cmd in ran for cmd in checks))

            def cached_red(tree, checks, excused):
                kept = red.get(tree, {})
                if (kept.get("checks") == list(checks)
                        and cold.intersection(checks) == set(kept.get("unsplit", ()))
                        and kept.get("excused", []) == list(spared(kept.get("command"), excused))):
                    return {"fix": {key: kept[key] for key in (
                        "line", "log", "command", "piece", "tests", "failed", "excused",
                        "whole", "commit") if key in kept}}

            def green_answer(tree, tested):
                return {"land": tree} if tree == tested else {"land": tree, "tested": tested}

            def commands(index):
                # A covered member still owes its own once-commands, on the tested tree.  What
                # two of them owe runs there once: a `tests:` line a change ahead rewrote is
                # every later stack's own too.
                return _batch_commands((stack[4] for stack in stacks[:index + 1]), suite)

            positions = {stack[3]: index for index, stack in enumerate(stacks)}
            # Coverage can be reused only when this line can still deliver its tested tip.
            green = {tree: entry for tree, entry in green.items()
                     if entry.get("tested") == tree
                     or (tree in positions and entry.get("tested") in green
                         and positions.get(entry.get("tested"), -1) >= positions[tree]
                         and checked(entry, commands(positions[entry["tested"]])))}
            answers = {}
            flaky_hints = {}    # (tree, checks, excused): file from a fresh whole split's sole flake
            checked_repairs = set()
            passed_alone = {}   # (index, what failed): whether just that passed run alone there
            probed_red = set()  # (index, what failed): a probe found just that red there
            for _, _, _, tree, checks, excused in stacks:
                if tree in green and checked(green[tree], checks):
                    answers[tree, checks, excused] = green_answer(tree, green[tree]["tested"])
                elif cached := cached_red(tree, checks, excused):
                    answers[tree, checks, excused] = cached
            # what one check proved is asked of all it had at once, a red among them found as in a batch
            batched = bool(rerun) or len({stack[3:] for stack in stacks if stack[3:] not in answers}) > limit

            def covered_stacks(index):
                return stacks[:index + 1] if batched else [stacks[index]]

            def batch(index):
                # The same answer key also settles later members skipped by `active`.
                covered = covered_stacks(index)
                keys = {stack[3:] for stack in covered}
                shared = [s for s in stacks[index + 1:] if s[3:] in keys]
                names = [*ahead(index + 1), *(s[0].name for s in shared)]
                snapshots = [s[:2] for s in covered + shared]
                return (names, len(snapshots)), snapshots

            def cover(index, checks, tested, at=None, code=None, unsplit=cold, failed=(), behind=False):
                covered = covered_stacks(index)
                # A rerun cannot replace a whole pass or answer # once commands.
                # Their whole check in turn must preserve the rerun receipts.
                if behind:
                    covered = [s for s in covered if s[4] == (suite,) and s[3:] not in answers]
                else:
                    covered = [s for s in covered if not answers.get(s[3:], {}).get("behind")]
                delivery = None
                # Only a fresh passing whole batch with a declared suite, distinct member trees
                # and no later shared key records its exact tested stack order for release decisions.
                if (at is None and not behind and not failed and not stacks[index][5]
                        and len(covered) == index + 1 > 1
                        and (suite and suite in checks or any(
                            (declared := gitcall.declared_at(scratch, tree, "tests"))
                            and declared in checks for _, _, scratch, tree, *_ in covered))):
                    batch_members = [stack[0].name for stack in covered]
                    batch_trees = [stack[3] for stack in covered]
                    keys = {stack[3:] for stack in covered}
                    if (batch_trees[-1] == tested
                            and len(set(batch_trees)) == len(batch_trees)
                            and len(set(batch_members)) == len(batch_members)
                            and not any(stack[3:] in keys for stack in stacks[index + 1:])):
                        delivery = {"members": batch_members, "trees": batch_trees}
                # landed over the target's red, proven green by none: each tree holds that red
                note(turn, [] if failed else [stack[3] for stack in covered], directory.name,
                     checks=checks, tested=tested, at=at, code=code, unsplit=unsplit,
                     red=failed and {stack[3]: {"as": over["tree"]} for stack in covered
                                     if stack[3] != over["tree"]},
                     delivery=delivery)
                for _, _, _, tree, own, excused in covered:
                    answers[tree, own, excused] = {**green_answer(tree, tested),
                                          **({"behind": True} if behind else {}),
                                          **({"over": failed} if failed else {})}

            if batched:
                for index, (_, _, _, tree, checks, excused) in enumerate(stacks):
                    if cached := cached_red(tree, commands(index), excused):
                        answers[tree, checks, excused] = cached
                    evidence = green.get(tree)
                    if evidence and checked(evidence, commands(index)):
                        cover(index, evidence["checks"], evidence["tested"], evidence["at"],
                              evidence.get("code"), evidence.get("unsplit", ()))

            def keep(proof):
                """Leave `proof` for the next pass (`_last_check`), with those who have their answer by now in
                the order they deliver."""
                path = turn.with_suffix(".checked")
                fresh = path.with_name(path.name + ".new")
                fresh.write_text(json.dumps({**vars(proof), "answered": [s[0].name for s in under] + [
                    s[0].name for s in stacks if "land" in (verdicts.get(s[0]) or answers.get(s[3:], {}))]}))
                fresh.replace(path)

            def answer_tree(index, checks, check, failed=None, over_used=()):
                nonlocal short, rerun, carried_at
                answer = check.result()
                if answer is None:      # a run in it was stopped: `stopped` rebuilds without it
                    return
                proof = answer.pop("rerun", None)
                if failed is not None:
                    passed_alone[index, failed] = "land" in answer
                    if "fix" not in answer:
                        return
                    # A confirmed failed part makes the stack's planned check red.
                    checks = commands(index)
                tree, own, excused = stacks[index][3:]
                if not answer:      # the host's red (`_check_tree`): this pass ends
                    short = True
                elif answer.get("behind"):
                    # Nothing passed whole, so nothing is kept: no later pass and no merge owed the
                    # suite may read it.  Whoever has a better answer keeps it.
                    for stack in covered_stacks(index):
                        answers.setdefault(stack[3:], {"land": stack[3], "behind": True})
                elif "land" in answer:
                    cover(index, checks, tree, failed=answer.get("over"))
                    # Two members can share a tree. Only publishing the checked member's
                    # own verdict proves the target, even if the other lands first.
                    if (proved is not None and not answer.get("over") and not over_used
                            and (target_suite := gitcall.declared_at(repo, tip, "tests"))
                            and target_suite in checks):
                        proved.add((stacks[index][0], tree))
                else:
                    if failed is None:
                        carried[:] = answer.pop("parts")
                        carried_at = time.time() if carried else None
                        rerun = proof
                        if hint := answer.pop("hint", None):
                            flaky_hints[tree, own, excused] = hint
                    answers[tree, own, excused] = answer
                    # beside the target's own red, it may be nothing else; cut off
                    # (`red_part`'s `interrupted`), nothing at all
                    if not target_red and "interrupted" not in answer["fix"]:
                        note(turn, [], directory.name, checks=checks, unsplit=cold,
                             red_stacks={tree: answer["fix"]})
                if proof:       # one that brings checks of its own needs them in a whole one
                    proof.members, before = {}, {suite}
                    for member, saved, scratch, landed, brings, *_ in [*under, *stacks[:index + 1]]:
                        if before.issuperset(brings):
                            proof.members[member.name] = deliver._approval(saved)
                        before.add(gitcall.declared_at(scratch, landed, "tests"))
                    keep(proof)

            rebuild, target_red, stale, short = False, False, False, False

            def stopped():
                """Has the line changed under this pass?  Asked before every check it would
                start.  Where none of its verdicts could be written any more, it starts no
                check, and the next pass checks the line as it is now.  Where only the members
                from one that changed on can get none (`ready`), the stacks are rebuilt without
                them, as without a culprit: a check green with one answers nobody ahead of it."""
                nonlocal stale, pending, rebuild
                if stale:
                    return True
                standing = ready({}, whole)
                if not standing:
                    stale = True
                    log("the line changed during this pass; the next pass checks it afresh")
                    return True
                behind = dict(members[standing:])
                if not any(member in behind for member, _ in pending):
                    return False
                pending = [(m, s) for m, s in pending if m not in behind]
                for member, _ in pending:
                    # a green verdict a stack behind covered is offered again once its own
                    # stack is answered without them
                    verdicts.pop(member, None)
                rebuild = True
                return True

            def blame(index, answer):
                """Give the member of the red stack at `index`, right behind green ones, its
                verdict, and leave it out of the stacks rebuilt next.  With runs under it, the
                tests it failed run once more on the target's tip with it alone, on its stack's
                checkout, whose check has answered: red there, the red is its own, and that
                check's verdict goes out as one against the bare tip does, its fix at once
                (blamed for a name one test refuses anywhere, a member waited two hours for the
                24 runs ahead of it to land, 14 Nov 2026).  Unless the repair owns it, a red
                of the suite first answers on the bare tip (`_probe_tip`): the green stacks ahead
                say the tip passed those tests only when they were checked, and a test the clock
                turned red there was each member's in turn (seven fixers over a fixture's date
                in an hour, 16 Nov 2026).  Only the tests that probe confirms as failed again
                (`again`) are the target's (`target_red`), nobody's, and its repair starts.  A
                probe that neither passes nor confirms one of them (the tests are not on the
                tip, as a test the member added is not; its runner named nothing) leaves the red
                its own and runs no whole piece on the tip: the member alone on the tip did fail
                them, nothing says the tip does, and a piece on the tip for every member blamed
                for its own new test would cost each pass minutes.  Otherwise the red may need a
                run ahead, and its verdict names them (`after`)."""
                nonlocal pending, rebuild, target_red
                member, saved, scratch = stacks[index][:3]
                fix, after, there = answer["fix"], ahead(index), {}
                # cut off, its red the bare tip answered already (`decide`); no verdict keeps it
                compared = fix.pop("interrupted", None)
                # alone on the tip it stands on no repair of `over` but its own
                known = () if not over or member.name == over["run"] else spared(
                    fix.get("command"), tuple(over["tests"]))
                if member not in verdicts:
                    if after and fix.get("tests") and not stopped():
                        _, text = _stack_member(repo, saved, tip, upstream, opened, scratch)
                        if not text:
                            there = _check_tests(member, saved, scratch,
                                                 run.git(scratch, "rev-parse", "HEAD^{tree}"),
                                                 fix["command"], fix["piece"], fix["tests"], log,
                                                 known)
                    if ("fix" in there and fix["command"] == suite and not compared
                            and _may_probe_tip(saved, there["fix"]["tests"])):
                        _put_back(scratch, tip)
                        if not _probe_tip(turn, member, saved, scratch, tip, upstream, target_tree,
                                          suite, fix["piece"], log, tip_green,
                                          there["fix"]["tests"], known, behind=True):
                            target_red = True
                            return
                    if "fix" in there:
                        log(f"{' '.join(fix['tests'])} fail on {upstream} at {tip[:12]} with "
                            f"{member.name} alone: its fix starts now")
                        alone(member, there)
                    else:
                        verdicts[member] = {**answer, "after": after}
                        ready({member: verdicts[member]})
                pending = [(m, s) for m, s in pending if m not in verdicts or "land" in verdicts[m]]
                rebuild = True

            def probe_siblings(tests):
                """The first stack's `tests` repeated on the tip: ask it too for the other parts the
                last red whole check confirmed, or each of the target's own reds costs a whole suite
                more to find (four at one target, 1 Jan 2027).  They are only leads: one failing
                there again joins the target's red, and any other answer says nothing of anyone."""
                member, saved, scratch = stacks[0][:3]
                for part in carried:
                    if (part["command"] != suite or set(part["tests"]) & set(tests)
                            or not _may_probe_tip(saved, part["tests"])):
                        continue
                    # a target that moved on leaves this tip's reds to nobody
                    if stopped() or gitcall.upstream_tip(repo, upstream) != tip:
                        return
                    _put_back(scratch, tip)
                    _probe_tip(turn, member, saved, scratch, tip, upstream, target_tree, suite,
                               part["piece"], log, tip_green, part["tests"], lead=True,
                               covered=batch(0)[1])

            def decide():
                nonlocal target_red
                if target_red:
                    return
                for index, (member, saved, scratch, tree, checks, excused) in enumerate(stacks):
                    answer = answers.get((tree, checks, excused))
                    # A red is blamed only behind stacks all answered green: an unanswered
                    # one ahead may be the culprit, and removing it changes every later tree.
                    if answer is None:
                        break
                    # The target's tip answers for a red suite before anyone is blamed, whatever
                    # pass the target has on record, as the host, not the change, may have
                    # failed it: the red piece's failed tests (`red_part`, from the exits the
                    # runner saw) run there alone, and a red that named none asks the suite
                    # whole there, as the suite deals each tree's test files into its pieces,
                    # so on the tip that piece's number holds other tests (11 Nov 2026).  A red
                    # check of the member's own is the member's.  What the tip passed on this
                    # pass, that piece or the suite whole, answers again, tests named or not:
                    # failing there, they would hand the probe back to that piece.
                    fix = answer.get("fix") or {}
                    tests = fix.get("tests")
                    piece = fix.get("piece") if tests else ""
                    # A piece cut off beside the target's named red, confirming nothing
                    # (`red_part`), asks the tip afresh wherever its stack stands, whatever the
                    # tip passed before: cut off there too, the outage is nobody's.
                    # A prefix green in pieces says nothing about a failure found whole.
                    # Reruns can put different tests in the same piece on each rebuild.
                    if ("piece" in fix and fix["command"] == suite and _may_probe_tip(saved, tests)
                            and (fix.get("interrupted") or (
                                "whole" not in tip_green if fix.get("whole") else
                                index == 0 and not prefix and (rerun or not {piece, ""} & tip_green)))):
                        if fix.get("whole") and whole_over is not None and not fix.get("interrupted"):
                            target_red = True
                            return
                        if stopped():
                            return
                        _put_back(scratch, tip)
                        ended = []
                        if not _probe_tip(turn, member, saved, scratch, tip, upstream,
                                          target_tree, _as_run(suite, fix), piece, log,
                                          tip_green, tests, excused, cut=fix.get("interrupted"),
                                          covered=batch(index)[1], ended=ended):
                            target_red = True
                            if (ended and not fix.get("interrupted")
                                    and not saved.get("review_pr")):
                                probe_siblings(tests)
                            return
                    if "fix" in answer:
                        # Only this green-to-red transition identifies a culprit.
                        # Later stacks need new checks on trees without this member.
                        blame(index, answer)
                        return
                    if member not in verdicts:
                        verdicts[member] = {**answer, "after": ahead(index)}
                        ready({member: verdicts[member]})

            def keep_carried(parts=None):
                if suite in cold or not any("fix" in answer for answer in verdicts.values()):
                    return
                if payload := _pack_carried(carried if parts is None else parts, suite, pending,
                                            verdicts, carried_at, {s[0] for s in stacks}):
                    held.carried = payload
                    if isinstance(getattr(held, "start", None), dict):
                        held.start["carried"] = payload

            with ThreadPoolExecutor(max_workers=max(1, limit)) as pool:
                running = {}
                try:
                    if rerun:       # an answer from other evidence is its member's turn too
                        keep(rerun)
                    decide()
                    # Try the last check's reds before going whole. Where its passes stand,
                    # each removal asks the original check again, even for parts just passed.
                    top = len(stacks) - 1
                    probeable = set(commands(top)) - cold
                    carried[:] = [part for part in carried if part["command"] in probeable]
                    parts = None
                    # A red on record below the top is some member's: passing on top clears nobody under it.
                    if (rerun and not (rebuild or target_red or stopped()) and stacks[top][3:] not in answers
                            and not any("fix" in answer for answer in answers.values())):
                        parts = _run_again(stacks, rerun, carried, suite) if suite in probeable else None
                        if parts is None:
                            rebuild = go_whole()
                            if target_moved():
                                keep_carried()
                                return verdicts
                    for part in parts if parts is not None else list(carried):
                        if stacks[top][3:] in answers or rebuild or target_red or stopped():
                            break
                        known = spared(part["command"], stacks[top][5])
                        failed = part["command"], tuple(part["tests"])
                        answer_tree(top, None, pool.submit(
                            _check_tests, *stacks[top][:4], part["command"], part["piece"],
                            part["tests"], log, known, *batch(top), required=parts is not None), failed)
                        if stacks[top][3:] in answers:
                            batched = True
                            decide()
                            break
                        if parts is not None and not passed_alone.get((top, failed)):
                            rebuild = go_whole()
                            if target_moved():
                                keep_carried([p for p in carried if not passed_alone.get(
                                    (top, (p["command"], tuple(p["tests"]))))])
                                return verdicts
                            break
                        if parts is None:
                            carried.remove(part)
                    else:
                        if parts is not None and not (rebuild or target_red or stopped()):
                            cover(top, [suite], rerun.tree, behind=True, at=rerun.at, code=rerun.code)
                            keep(rerun)
                            decide()
                            if any(s[3:] not in answers for s in stacks) and target_moved():
                                return verdicts
                    while not rebuild and not target_red and not short and not stopped():
                        unchecked = [index for index, stack in enumerate(stacks)
                                     if stack[3:] not in answers]
                        narrowing, command, owner = None, None, 0
                        red_index, green_end = None, unchecked[0] if unchecked else 0
                        if batched and unchecked:
                            # Narrow the first unresolved red between the last green and it.
                            red_index = next((index for index in range(unchecked[0], len(stacks))
                                              if "fix" in answers.get(tuple(stacks[index][3:]), {})), None)
                            low = unchecked[0] - 1
                            high = red_index
                            if red_index is not None:
                                # Each step runs just the tests of the first failing command's
                                # piece that failed again alone, from the deepest stack they
                                # passed in; a failure narrows earlier, and only an inconclusive
                                # run gets its whole check.  A piece that named none narrows by
                                # whole checks: the suite deals each tree's test files into its
                                # pieces, so on another stack its number stands for other tests,
                                # and passing there it sent bystanders to their fixers
                                # (10 Nov 2026).
                                failing = answers[tuple(stacks[red_index][3:])]
                                command = failing["fix"].get("command")
                                tests = tuple(failing["fix"].get("tests") or ())
                                # one cut off (`red_part`) narrows by whole checks too: its
                                # tests may be the host's, and each whole check carries its own
                                # cut to the bare tip (`decide`)
                                if command and tests and "interrupted" not in failing["fix"]:
                                    narrowing = command, tests
                                    owner = next((index for index, stack in enumerate(stacks)
                                                  if command in stack[4]), 0)
                                    # No stack below the first holding their file can fail
                                    # them: run there, a suite that names no test as not there
                                    # proved nothing, and that stack went whole (13 Nov 2026).
                                    low = max(low, _first_holding(stacks, red_index, tests) - 1)
                                    # a probe's red bounds it sooner, though it blames nobody,
                                    # until a pass here outweighs it
                                    high = min([red_index] + [
                                        index for index, failed in probed_red
                                        if failed == narrowing and index > low
                                        and not passed_alone.get((index, failed))])
                                    low = max([low] + [
                                        index for (index, failed), ok in passed_alone.items()
                                        if ok and failed == narrowing and index < high])
                            if narrowing and low + 1 == red_index:
                                # It passes alone on the stack just ahead and fails on its own:
                                # its change turned it red, whatever the stacks ahead hold.
                                blame(red_index, failing)
                                break
                            # No stack below the command's first runs it: the search starts
                            # just ahead of that one, and it reaches lower only on evidence.
                            floor = max(low, owner - 1)
                            if narrowing and floor + 1 < high:
                                # The stacks between go many at once, a round at a time, to
                                # the suite helpers or else this host: one step at a time took
                                # 127 of a pass's 370 minutes (5 Nov 2026).  A round that proves
                                # nothing leaves the step to this host.
                                probed = _round(stacks, floor, high, command, tests, log, batch)
                                passed_alone.update(((index, narrowing), True)
                                                    for index, ok in probed.items() if ok)
                                probed_red.update((index, narrowing)
                                                  for index, ok in probed.items() if ok is False)
                                if any(ok is not None for ok in probed.values()):
                                    continue
                            # A probe's red right after a pass runs here: it decides the blame,
                            # with the flaky handling a probe has none of, and passing here it
                            # moves the narrowing on above it.
                            unchecked = [unchecked[-1] if red_index is None else
                                         high if low + 1 == high else (floor + high) // 2]
                        active = {tuple(stacks[index][3:]) for index, *_ in running.values()}
                        for index in unchecked:
                            member, saved, scratch, tree, own, excused = stacks[index]
                            if stacks[index][3:] in active or len(running) >= limit:
                                continue
                            # Ahead of the command's first stack the target's suite runs where
                            # that stack's `tests:` line does: its tests that failed run there.
                            runs = narrowing and (index, narrowing) not in passed_alone and (
                                command if index >= owner else suite)
                            # A new command's red cannot authorize a piece of an unproven suite.
                            if runs in cold:
                                runs = None
                            group, snapshots = batch(index)
                            if runs:
                                excused = spared(runs, excused)
                                job = pool.submit(_check_tests, member, saved, scratch, tree,
                                                  runs, failing["fix"]["piece"], tests, log,
                                                  excused, group, snapshots)
                                running[job] = index, None, narrowing, ()
                            else:
                                if (batched and red_index is not None and index < red_index
                                        and not (running or over or target_red or carried) and held.moved
                                        and green_end > 0
                                        and (hint_file := flaky_hints.get(red_key := tuple(stacks[red_index][3:])))
                                        and (red_key, green_end) not in checked_repairs):
                                    trees, tail = {s[3] for s in stacks[:green_end]}, verdicts.get(stacks[green_end - 1][0], {})
                                    if (all(green_delivery(v := verdicts.get(s[0], {})) and v.get("tested", v["land"]) in trees
                                            for s in stacks[:green_end]) and tail.get("tested", tail["land"]) == tail["land"]):
                                        checked_repairs.add((red_key, green_end))
                                        target_issue = (_red(turn, target_tree)[1]
                                                        and (passed(turn, target_tree) or {}).get("tested") != target_tree)
                                        if not target_issue and (repair := _waiting_flaky_repair(
                                                turn, repo, upstream, hint_file, {m.name for m, _ in (*prefix, *members)})):
                                            log(f"{repair.name} repairs {hint_file} and is ready in line: "
                                                "ending this pass after the green prefix")
                                            held.keep_red = short = True
                                            break
                                checks = commands(index) if batched else own
                                if _waits_for_company(turn, held, stacks[:index + 1], checks,
                                                      suite, log):
                                    landing_history.hold(turn.name, member.name, tree, group)
                                    held.waited = short = True      # this pass ends
                                    check_activity.hold(held, snapshots)
                                    if (inputs and not (verdicts or running or answers or carried or rebuild)
                                            and snapshots == members and index == len(members) - 1
                                            and inputs == _hold_inputs(turn, repo, members)
                                            and (plan := _hold_plan(repo, tip, target_tree, members,
                                                                    [s[3] for s in stacks], inputs))
                                            and plan[1:] == (suite, [s[4] for s in stacks])
                                            and all(gitcall.declared(s[2], "tests") == suite for s in stacks)):
                                        held.held_stack = plan[0]
                                    if running:    # earlier checks can delay the pass's final write for hours
                                        with check_activity._optional():
                                            _keep_passes(turn, held.start)
                                    break
                                _admitted(turn, held, snapshots)
                                # A split red excuses only names the bare tip also fails unsplit.
                                if excused and suite in cold:
                                    if whole_over is None:
                                        bare, text = _scratch(repo, tip, opened)
                                        if bare is None:
                                            log(f"WARN {text.splitlines()[-1]}")
                                            return verdicts
                                        with _isolation(member, saved, snapshots):
                                            ok, _, issue = _check(
                                                member, saved, bare, [gate.Unsharded(suite)], member / "target-probe.log",
                                                log, suite=suite, kind="tip", over=excused)
                                        whole_over = tuple(issue.get("over", ()))
                                        if ok or whole_over:
                                            tip_green.add("whole")
                                    excused = whole_over
                                finish_all = ahead_of_suite and len(under) + len(snapshots) > 1
                                # Only where each may still land on its own checks, and never in the
                                # search for a culprit, which reads a pass as clearing those it holds.
                                shorten = (finish_all and batched and red_index is None
                                           and ahead_of_suite == "none" and checks == (suite,)
                                           and not any(s.get("landing_shortened") for _, s in snapshots)
                                           and all(worker.users_declared(s[2], s[3]) == "none"
                                                   for s in covered_stacks(index)))
                                job = pool.submit(_check_tree, member, saved, scratch, tree,
                                                  checks, log, suite, excused, group, target_tree,
                                                  (repo, upstream, tip), covered=snapshots,
                                                  isolating=red_index is not None, cold=cold,
                                                  finish_all=finish_all, shorten=shorten)
                                running[job] = index, checks, None, excused
                            active.add(stacks[index][3:])
                        if not running:
                            break
                        check = next(as_completed(running))
                        index, checks, failed, over_used = running.pop(check)
                        answer_tree(index, checks, check, failed, over_used)
                        decide()
                finally:
                    # Keep suffix evidence even if a wake or verdict write crashes.
                    for check, (index, checks, failed, over_used) in running.items():
                        answer_tree(index, checks, check, failed, over_used)
            if target_red or stale or short or not rebuild:
                break
            if proved:
                proved.clear()    # a kept answer on the rebuilt stack proves nothing
            # A culprit just left, and the members still waiting need another whole check, hours
            # long: on a target that moved it would prove a tree nobody lands, so the next pass
            # checks them there.  A green stack of this line that merged moved it only to a tree
            # the rebuilt stacks stand on.
            if (not rerun and any("fix" in verdicts.get(stack[0], {}) for stack in stacks)
                    and any(member not in verdicts for member, _ in pending)
                    and target_moved()):
                keep_carried()
                break
    return verdicts
