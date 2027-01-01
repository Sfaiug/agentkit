"""Upgrade the harnesses with acceptance gates and a restorable local snapshot.

Which harnesses, and how each one moves, is `[update]` in `adapters/<harness>.toml` -- the
version command, the upgrade, the versioned reinstall that puts it back and the environment it
needs.  A harness whose manifest names no version and upgrade command is not one `ak update`
moves.

A harness whose installer deletes the build it replaces, with no versioned reinstall, is put
back from the local snapshot its plugin takes before any upgrade (`snapshot`).
Failures attempt rollback and verify the resulting identities; a failed restore is reported
explicitly, with its snapshot retained. Ordinary launches and version checks remain frozen.

A gate that cannot run on this host is a skipped line, never a refusal: the upgrade runs
against the gates that are available, and the report says which ran.  Only the harnesses
this host has are upgraded, none on a client, whose harnesses are its owner's own, and by
`ak update` none while a session is working; the tick upgrades one that is behind its latest
release in the background, sessions or not (see `keep_current`), and no two upgrades ever run
at once.  Agentkit itself moves after the harnesses either way, and the three-minute tick moves
it on its own, to main where this host may push and to origin's checked `live` elsewhere
(`live_target`), on a client only to its home's (`follow`), and never while a harness
upgrade runs: its gates test one agentkit commit from start to end.  The tick starts a check
that makes model calls only once the logins it lends will outlast it (`_waits_for_login`),
`ak update` at once.
"""

from contextlib import ExitStack, contextmanager, nullcontext, redirect_stderr, redirect_stdout, suppress
import fcntl
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime

from . import (command_help, config, gitcall, host, lend, machines, orch, owner, retention,
               transitions, usage, versions, worker)
from . import record as run_record
from .harness import load as harness_plugin

VERSION = re.compile(r"\d+\.\d+\.\d+[^\s()]*")
PINS = config.PINS
STEP_CAP = 30 * 60          # an upgrade that is not done in half an hour is not going to be
LIVE_CAP = 2 * 60 * 60      # the gate makes real model calls and waits out two retry backoffs
E2E_CAP = 90 * 60           # a fresh account, three harness installs and one real merged run
FETCH_CAP = 60              # the tick's look at origin, a client's at its home: one not back
                            # by then is offline
START_WAIT = 2              # the detached start-up check's deadline for origin
UPDATE_TAIL = 10            # how many of a failed start-up update's last lines the menu shows
ASK_EVERY = 60 * 60         # how often the tick asks a harness's latest release, at most
RETRY_AFTER = 24 * 60 * 60  # a gate can fail for what the release did not cause: try it daily

VERSION_KEY = "{version}"   # `[update] revert`: where the version to reinstall goes
MOVING = "agentkit-update.lock"  # under config.TMP: held by each move of ~/agentkit
PUT_BACK = "put-back"  # under config.TMP: the last put-back's `handed`, as a live check's (back.py)
PENDING = "agentkit-install-pending"  # under config.STATE: ~/agentkit's install.sh owed
FAILED = "refs/release/failed/"  # in ak's repository: a commit put back (back.py)
FAILED_UNREADABLE = "agentkit: cannot tell which commits were put back here"
UNSETTLED = 3  # a home's answer to `follow` while its last move of ak is not final
SWAPS = "harness-swaps.json"  # the latest installs and reverts, [harness, began, ended]
SWAPS_KEPT = 16               # far more than can begin between a turn's end and the look at it
LIVE = "live-checks"          # under config.STATE: one directory per check, `<commit>-<started>`
MAY_PUSH = "agentkit-may-push"  # under config.STATE: GitHub's last answer, `true` or `false`
HARNESS_GATES = "harness-gates"  # under config.STATE: one failure episode per harness
FRESH_FAULTS = "fresh-gate-faults"  # under config.STATE: the fresh-install gate's standing faults
# A check of agentkit's tests/live.sh, detached: a throwaway worktree of exactly the commit,
# the script in it, then the output and the exit code, each written whole.  Both run in the
# process group of a holder, a `sleep` this runner starts first and reaps last, after every
# signal to the group, so the group's id names no other process while it signals it.  Once the
# script exits, KILL to the group ends whatever it left there; at the check's cap, or as soon
# as the tick's TERM tells it to, TERM, then KILL after the grace, and a red exit code: so a
# check ends on a host with no /proc for `worker.kill_marked` to read.  The exit code waits,
# up to the grace, until signal 0 finds the group gone, zombies reaped; past the holder's
# reaping it only probes, so an id named anew costs that wait and nothing else.
# Hold the versions directory shared through worktree add: a concurrent adoption would
# take its repository away. The shell's fd 3 outlives the Python that takes the lock,
# but git gets no fd 3, so nothing it leaves running keeps it.
# This script is the only writer of both files; the tick only creates the directory and reads it.
# A pass whose group and tree are gone then becomes the install's `ak watch --go-live`, by exec, as
# one started beside it would find this process's marker and count the check as running. That only
# saves the wait for the next tick, which decides the same wherever this stops short.
LIVE_RUN = r'''import os, signal, stat, subprocess, sys, time
check, repo, commit, cap, grace, versions, log, marker = sys.argv[1:]
os.makedirs(versions, exist_ok=True)
os.chdir(check)
os.environ["AK_LIVE_FAILED"] = f"{check}/failed"
holder = subprocess.Popen(["sleep", "99999999"], process_group=0)
with open("output.tmp", "w") as out:
    script = subprocess.Popen(["sh", "-c", 'exec 3<"$3" && "$4" -c "import fcntl; fcntl.flock(3, '
                               'fcntl.LOCK_SH)" && git -C "$0" worktree add --quiet --detach "$1" "$2" '
                               '3>&- && exec 3>&- && cd "$1" && bash tests/live.sh',
                               repo, f"{check}/tree", commit, versions, sys.executable],
                              stdout=out, stderr=out, process_group=holder.pid)


def end(sig):
    try:
        os.killpg(holder.pid, sig)
    except OSError:     # macOS finds no group where only zombies are left
        pass


try:
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    code = script.wait(max(0, float(cap) - time.time()))
except (KeyboardInterrupt, subprocess.TimeoutExpired):
    code = None
signal.signal(signal.SIGTERM, lambda *_: None)
if code is None:
    end(signal.SIGTERM)
    try:
        script.wait(float(grace))
    except subprocess.TimeoutExpired:
        pass
    code = 124      # as timeout(1) says of what it ended
end(signal.SIGKILL)
script.wait()
holder.wait()
gone, clean = time.monotonic() + float(grace), False
while time.monotonic() < gone:  # a busy host runs what KILL reached only later
    try:
        os.killpg(holder.pid, 0)
    except OSError as error:
        clean = isinstance(error, ProcessLookupError)   # a refused signal found somebody
        break
    time.sleep(0.01)
clean &= not subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", f"{check}/tree"],
                            capture_output=True).returncode
with open("output.tmp", "a") as out:
    out.write(f"[exit {code}]\n")
os.replace("output.tmp", "output")
with open("exit.tmp", "w") as out:
    out.write(f"{code}\n")
os.replace("exit.tmp", "exit")
ak = f"{repo}/bin/ak"
if code or not clean or not os.path.isfile(ak):
    sys.exit()
try:
    # go-live says a failed install only once, so it needs the log. Look at what was opened, not at
    # the path before: a pipe put there meanwhile would hold up the open, or its reader each line.
    out = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW, 0o666)
    if not stat.S_ISREG(os.fstat(out).st_mode):
        sys.exit()
    os.dup2(out, 1)
    os.dup2(out, 2)
    os.chdir(os.path.expanduser("~"))   # go-live may delete the check's directory
    for name in (marker, "AGENTKIT_ACCEPTANCE_REQUIRED", "AGENTKIT_SMOKE_LIVE",
                 "AK_LIVE_FAILED", "AK_LIVE_FAILED_FINAL", "AK_LIVE_NO_MODEL_CALLS"):
        os.environ.pop(name, None)
    # as `_exit` reads it, and last: all above can take until the cap, where the tick stops a check
    if (os.stat(f"{check}/exit").st_mtime < float(cap) and not os.path.exists(f"{check}/stopped")
            and time.time() < float(cap)):
        os.execv(sys.executable, [sys.executable, ak, "watch", "--go-live"])
except OSError:
    pass
'''


def _argv(harness, facts, key):
    """One `[update]` command line out of a manifest, or [] where it names none."""
    value = facts.get(key)
    if value is None or value == []:
        return []
    if not isinstance(value, list) or not all(isinstance(word, str) and word for word in value):
        raise config.Error(f"adapters/{harness}.toml: [update].{key} must be a list of words")
    return list(value)


def harnesses(cfg=None):
    """Every configured harness that says how it is upgraded, in config.toml order.

    The table this used to carry, read off `adapters/<name>.toml` instead, so a fourth harness
    is upgraded, reverted and reported with the three without a line of code here.  A harness
    whose manifest names no `[update] version` and `upgrade` is left out of the plan, the gate
    and the report alike: nothing here knows how to move it, and saying nothing is the truth.
    """
    cfg = config.load() if cfg is None else cfg
    found = {}
    for entry in config.model_entries(cfg).values():
        name = entry.get("harness")
        if not isinstance(name, str) or name in found:
            continue
        facts = harness_plugin(name).update
        version, upgrade = _argv(name, facts, "version"), _argv(name, facts, "upgrade")
        if not version or not upgrade:
            continue
        env = facts.get("env") if isinstance(facts.get("env"), dict) else {}
        found[name] = {"name": name, "version": version, "upgrade": upgrade,
                       "revert": _argv(name, facts, "revert") or None,
                       "latest": _argv(name, facts, "latest"),
                       "env": {str(key): str(value) for key, value in env.items()},
                       "cannot": str(facts.get("cannot") or "")}
    return tuple(found.values())


def say(message):
    print(message, flush=True)


def version(harness):
    """Full release/build identity; an unsuccessful version command cannot identify a build."""
    argv = [config.harness_binary(harness["version"][0]) or harness["version"][0],
           *harness["version"][1:]]
    try:
        proc = subprocess.run(argv, capture_output=True, encoding="utf-8",
                              errors="replace", timeout=120, env={**config.child_env(), **PINS})
    except (OSError, subprocess.TimeoutExpired):
        return ""
    identity = "; ".join(line.strip() for output in (proc.stdout, proc.stderr)
                         for line in output.splitlines() if line.strip())
    if proc.returncode or not VERSION.search(identity):
        return ""
    # a harness whose release label does not identify a build says so itself
    return harness_plugin(harness["name"]).identity(identity, harness["version"])


def step(cmd, fh, env=None, timeout=STEP_CAP, *, target_slice=None):
    """Run one command into the log; True when it exited 0.

    Its stdin is /dev/null: an update runs unattended, and a gate started from a terminal
    must not wait on it -- a suite that did held the host's suite lock for hours.
    """
    cmd = [config.harness_binary(cmd[0]) or cmd[0], *cmd[1:]]
    fh.write(f"\n$ {shlex.join(cmd)}\n")
    fh.flush()
    environment = {**config.child_env(), **PINS, **(env or {})}
    try:
        if target_slice:
            code = orch.call_in_slice(cmd, f"agentkit-update-{time.time_ns()}", environment,
                                      fh, timeout=timeout, log=say, target_slice=target_slice)
        else:
            with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                                  start_new_session=True, env=environment) as proc:
                try:
                    code = proc.wait(timeout=timeout)
                finally:
                    # A timed-out installer can leave a subshell of its own writing.
                    # Signal only while the child is still ours: wait()/poll() may already have
                    # reaped an exited launcher, after which its PID/PGID could be reused.
                    if proc.returncode is None and proc.poll() is None:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        proc.wait()
    except subprocess.TimeoutExpired:
        fh.write(f"[timed out after {timeout}s]\n")
        code = "timeout"
    except OSError as exc:
        fh.write(f"[{exc}]\n")
        code = "could not start"
    fh.write(f"[exit {code}]\n")
    fh.flush()
    if code != 0:
        say(f"update: command={shlex.join(cmd)} exit={code} log={fh.name}")
        for line in Path(fh.name).read_text(errors="replace").splitlines()[-20:]:
            say(f"  {line}")
    return code == 0


@contextmanager
def swapping(name):
    """Record an install or revert of harness `name` as begun, and as ended when it returns.

    Between the two its command is missing or half-installed, and a worker turn that starts
    then fails for it: `swap_end` is how `turns.call_retrying` tells that failure from a harness
    that cannot run.  The gates after it are not a swap, the harness is whole while they run.
    A mark that cannot be written costs a turn its retry, never the upgrade.
    """
    began = time.time()
    _mark_swap(name, began, None)
    try:
        yield
    finally:
        _mark_swap(name, began, time.time())


def _mark_swap(name, began, ended):
    path = config.STATE / SWAPS
    try:
        swaps = [swap for swap in json.loads(path.read_text()) if swap[:2] != [name, began]]
    except (OSError, ValueError, TypeError, KeyError):
        swaps = []
    try:
        path.with_suffix(".tmp").write_text(
            json.dumps([*swaps[1 - SWAPS_KEPT:], [name, began, ended]]))
        os.replace(path.with_suffix(".tmp"), path)
    except OSError:
        pass


def swap_end(name, since, until):
    """When the swaps of harness `name` that overlapped an attempt from `since` to `until` end.

    None when none did.  One that never recorded its end ends `STEP_CAP` after it began, when
    its step is killed: until then it is taken as still running, and after it holds nothing.
    """
    try:
        swaps = [(began, ended or began + STEP_CAP) for harness, began, ended
                 in json.loads((config.STATE / SWAPS).read_text()) if harness == name]
        return max((ended for began, ended in swaps if began <= until and ended > since),
                   default=None)
    except (OSError, ValueError, TypeError):
        return None


def moved(before, after):
    """The harnesses whose version actually changed, as `name old->new`."""
    return [f"{n} {before[n] or '?'}->{after[n] or '?'}" for n in before if before[n] != after[n]]


RELEASE = re.compile(r"\d+\.\d+\.\d+")
BUILD = re.compile(r"\d+\.\d+\.\d+-R\d+(?:\.\d+)*")   # 1.4.1-R4503.1: build 4503.1 of 1.4.1


def _release(text):
    """The build a version identity names, else its first X.Y.Z, or "" when it names neither.

    A label may say `1.4.1` before its build `1.4.1-R4503.1`, and a newer build of the same
    X.Y.Z is a newer release.
    """
    match = BUILD.search(text or "") or RELEASE.search(text or "")
    return match.group(0) if match else ""


def _downgrade(old, new):
    """True when both identities name a release and the new one is the lower.

    A build is compared only with a build: a label without one says nothing about which build
    of its release is installed.
    """
    old_key, new_key = ([int(part) for part in re.findall(r"\d+", _release(text))]
                        for text in (old, new))
    if len(old_key) == 3 or len(new_key) == 3:
        old_key, new_key = old_key[:3], new_key[:3]
    return bool(old_key and new_key) and new_key < old_key


def kept(before, after):
    """Where each harness ended up when nothing had to be put back.  {name: (state, detail)}."""
    landed = {}
    for name in before:
        old, now = before[name], after[name]
        if not old:
            landed[name] = ("unchanged", "not installed here")
        elif now == old:
            landed[name] = ("unchanged", f"still on {old}")
        elif _downgrade(old, now):
            landed[name] = ("kept", f"installed {_release(old)} is newer than "
                                    f"the channel's {_release(now)}")
        else:
            landed[name] = ("upgraded", f"{old}->{now or '?'}")
    return landed


def revert(plan, before, after, fh, log, snapshot=None, attempted=False):
    """Put every harness that moved back where it was.  {name: (state, detail)}.

    A harness that will not go back, or has no command that could, is named with the version it
    is stuck on and with the command to try by hand, because from here on nothing else will.
    """
    landed = kept(before, after)
    for harness in plan:
        name = harness["name"]
        old, now = before[name], after[name]
        if snapshot is not None and attempted and snapshot.harness["name"] == name:
            # A failed installer can replace bytes and still report the old release label.
            log(f"update: restoring {name} from {snapshot.path}")
            try:
                with swapping(name):
                    snapshot.restore()
            except (OSError, RuntimeError, config.Error) as exc:
                landed[name] = ("cannot revert", f"{exc}; snapshot retained at {snapshot.path}")
            else:
                landed[name] = ("reverted", f"back on {old}")
            continue
        if not old or now == old:
            continue
        if harness["revert"] is None:
            landed[name] = ("cannot revert", f"on {now or '?'} and not back on {old}: "
                                             f"{harness['cannot']}, so no command puts it back")
            continue
        log(f"update: reverting {name} to {old}")
        command = [word.replace(VERSION_KEY, VERSION.search(old).group(0))
                   for word in harness["revert"]]
        with swapping(name):
            ok = step(command, fh, harness["env"])
        back = version(harness)
        if ok and back == old:
            landed[name] = ("reverted", f"back on {old}")
        else:
            landed[name] = ("cannot revert",
                            f"on {back or '?'} and not back on {old}; run "
                            f"`{shlex.join(command)}` by hand")
    return landed


def fresh_unavailable():
    """Why the fresh-HOME gate cannot even be attempted here, or "" when it can.

    Missing file and wrong platform are known without running anything.  Whether this
    host can run it is the gate's own to say when it runs: it exits before its first
    check where it cannot, and that is a skip, not a verdict on the upgrade.
    """
    e2e = config.REPO / "tests" / "e2e-fresh.sh"
    if not e2e.is_file():
        return f"no {e2e}"
    if not sys.platform.startswith("linux"):
        return f"Linux only (this is {sys.platform})"
    return ""


def fresh_gate(fh, log):
    """Run the fresh-HOME gate where it can run; where it cannot, skip it.

    This covers borrowed logins, not a clean host.  The script leaves before its first
    check where the host cannot run it, with no acceptance line of its own;
    a run that reached its checks says so there, and a non-zero exit from one is a
    failure, however it ended.  Only what this gate appended is read back: the live
    gate that passed first wrote its own acceptance line to the same log.
    """
    why = fresh_unavailable()
    if why:
        return False, f"skipped: {why}"
    e2e = config.REPO / "tests" / "e2e-fresh.sh"
    log(f"update: running {e2e.name}, the fresh-install gate")
    mark = _end(fh)
    if step(["bash", str(e2e)], fh, {"AGENTKIT_ACCEPTANCE_REQUIRED": "1",
                                     "AK_LIVE_FAILED": str(_failed_path(fh))}, timeout=E2E_CAP):
        return True, "passed (throwaway HOME with borrowed logins; clean host and interactive logins not exercised)"
    text = _since(fh, mark)
    if "acceptance:" not in text and "[exit 2]" in text:
        reason = ""
        for line in text.splitlines():
            if "e2e-fresh.sh:" in line:
                reason = line.split("e2e-fresh.sh:", 1)[1].strip()
        return False, f"skipped: {reason or 'the fresh-install gate could not run on this host'}"
    return False, "failed"


def _end(fh):
    """Where the log `fh` ends now: its gates write to it straight, not through `fh`."""
    try:
        return os.fstat(fh.fileno()).st_size
    except OSError:
        return 0


def _since(fh, mark):
    """What was written to the log `fh` from `mark` on."""
    try:
        with open(fh.name, "rb") as gate_log:
            gate_log.seek(mark)
            return gate_log.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _failed_path(fh):
    """Where a gate logging to `fh` puts the labels of the checks it failed (tests/acceptance.sh)."""
    return Path(f"{fh.name}.failed")


def _read_labels(*paths, errors="strict"):
    """Collect non-empty check labels and remove the files."""
    labels = set()
    for path in paths:
        labels.update((_read_regular(path, errors=errors) or "").splitlines())
        _unlink(path)
    return labels - {""}


def _resets_path(fh):
    """Where a gate logging to `fh` dates each spent check's reset (tests/smoke.sh)."""
    return Path(f"{_failed_path(fh)}.spent-until")


def _read_spent_until(fh):
    """`_resets_path`'s resets by label, the latest of any label's; removing them."""
    path, resets = _resets_path(fh), {}
    for line in (_read_regular(path) or "").splitlines():
        label, _, epoch = line.rpartition("\t")
        if (epoch := _parse_epoch(epoch)) is not None:
            resets[label] = max(epoch, resets.get(label, epoch))
    _unlink(path)
    return resets


def _unlink(path):
    """`path` gone, where it is a file or a link: never a directory or what one holds."""
    with suppress(OSError):
        path.unlink(missing_ok=True)


def _read_regular(path, errors="strict"):
    """The text of the regular file at `path`, or None: a pipe there holds up no reader."""
    try:
        return config.read_regular(path).decode("utf-8", errors)
    except (OSError, UnicodeError):
        return None


def _parse_epoch(text):
    """The epoch `text` names, or None where it names none a clock can show."""
    with suppress(ValueError):
        return epoch if usage._format_clock(epoch := float(text.strip())) else None


def run_gate(key, fh):
    """Run gate `key` ("live" or "fresh") on the box as it stands: (passed, failed labels,
    labels it skipped, its own `FAIL` lines, why).

    A fresh-install gate that cannot run on this host is skipped, which passes; one that ran
    and failed no check clears its standing faults once they are told (`fresh_standing`).
    """
    failed = _failed_path(fh)
    spent, skipped = Path(f"{failed}.spent"), Path(f"{failed}.skipped")
    for path in (failed, spent, skipped):
        path.unlink(missing_ok=True)    # a directory there raises: labels unread pass no check
    _unlink(_resets_path(fh))   # a gate before's: `upgrade` reads this one's
    mark, began = _end(fh), time.time()
    if key == "live":
        # with its model turns on every host, one that may not push too (`may_push`), whatever
        # its caller exported: the owner, 20 Nov 2026, "Leave it" -- they alone catch a harness
        # that broke on this host
        passed = step(["bash", str(live_gate())], fh,
                      {"AGENTKIT_ACCEPTANCE_REQUIRED": "1", "AK_LIVE_FAILED": str(failed),
                       "AK_LIVE_NO_MODEL_CALLS": "0"},
                      timeout=LIVE_CAP, target_slice=orch.slice_name())
        why = "passed" if passed else "failed"
    else:
        passed, why = fresh_gate(fh, say)
    if passed:
        _note_pass(key, began, time.time())
    # A damaged failure list cannot prove a standing fault. Each intact skip still counts.
    labels = _read_labels(failed)
    skipped = _read_labels(spent, skipped, errors="replace")
    if key == "fresh":
        faults = config.STATE / FRESH_FAULTS
        if passed and not labels and (_handed(faults) or {}).get("told"):
            (faults / "handed").unlink()
        passed = passed or why.startswith("skipped:")
    return passed, labels, skipped, _fail_titles(_since(fh, mark)), why


def report(landed, out):
    """One line per harness: what happened to it, and where that leaves it."""
    for name, (state, detail) in landed.items():
        print(f"update: {name}: {state}, {detail}", file=out)


def working_sessions(cfg=None):
    """The sessions whose word is `working` now, or whose turn runs under `needs you`: no harness
    is upgraded while there are any."""
    from . import orch, watch
    if cfg is None:
        try:
            cfg = config.load()
        except config.Error:
            return []
    try:
        sessions = orch.listing(reconcile=False)
    except (config.Error, OSError, ValueError, TypeError, KeyError):
        return []
    working = []
    for session in sessions:
        try:
            # a paused one's turn and runs still end on the harness they began on
            answer = watch.session_state(session["name"], session=session, cfg=cfg, paused=False)
        except (config.Error, OSError, ValueError, TypeError, KeyError):
            continue     # what cannot be read cannot prove anything is working
        # one out of usage, waiting for it to come back, has no turn an upgrade could break
        if answer["word"] == "working" or answer.get("in_turn"):
            working.append(session["name"])
    return working


def agentkit_dir():
    """The checkout the menu updates: ~/agentkit, whatever checkout this runs from."""
    return Path.home() / "agentkit"


def code_moved():
    """Is the code in place other than the code this process read?  Told by difference, never by
    order: a menu opened during a checkout read the old code though it started after the new."""
    return config.code_written() != config.CODE_WRITTEN


def outdated():
    """Was newer agentkit put in place since this process read its code: by the tick, above
    all, under a menu left open?  Only a home with an install's stamp says so."""
    from . import notify
    stamp = notify.install_stamp()
    return bool(stamp) and (stamp > config.STARTED or code_moved())


def publishes():
    """May this process write what every seat's bar shows?  Only the live checkout as it is now
    does -- or anything where there is none, a test's sandbox: a worktree's menu, or one open
    across an install, wrote its own design over the live one's, so bars flipped between the
    two."""
    live = agentkit_dir()
    return not outdated() and (not live.exists() or live.resolve() == config.REPO)


def agentkit_version():
    """How many commits that checkout's history holds, then its date, `2816 · 2026-09-29`: each
    change merged to main is one commit, so a higher number is the newer ak.  The date alone
    where git cannot count that history, or it is cut short (a shallow clone, as install.sh
    first copies ak) and its count would be wrong; "" when it is no checkout at all."""
    # in UTF-8 whatever log encoding the checkout's config asks for, UTF-16 say
    code, date = _git("-c", "i18n.logOutputEncoding=UTF-8", "log", "-1", "--format=%cs")
    if code:
        return ""
    # cut short first: a count taken before that history was completed would hold too few
    if _git("rev-parse", "--is-shallow-repository")[1] != "false":
        return date
    uncounted, count = _git("rev-list", "--count", "HEAD")
    return date if uncounted else f"{count} · {date}"


def behind(timeout=START_WAIT):
    """Whether origin's main has a commit that checkout lacks, as origin itself says.

    `ls-remote` fetches nothing, and an answer not back within `timeout` seconds -- offline,
    or slow -- is not behind, so `ak` opens as it is.  Its process group is killed whole: the
    ssh git starts would otherwise go on waiting on the network after it.
    """
    try:
        with subprocess.Popen(["git", "-C", str(agentkit_dir()), "ls-remote", "origin",
                               "refs/heads/main"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              encoding="utf-8", errors="replace", start_new_session=True,
                              env={**config.child_env(), **PINS}) as proc:
            try:
                head = proc.communicate(timeout=timeout)[0].split()[:1]
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                return False
    except OSError:
        return False
    return bool(not proc.returncode and head
                and _git("merge-base", "--is-ancestor", head[0], "HEAD")[0])


_GIT_TIMEOUT_RAISES = threading.local()


@contextmanager
def _raise_on_git_timeout():
    """Raise TimeoutExpired from `_git` in this thread so display lookups never misread it as a mismatch."""
    previous = getattr(_GIT_TIMEOUT_RAISES, "active", False)
    _GIT_TIMEOUT_RAISES.active = True
    try:
        yield
    finally:
        _GIT_TIMEOUT_RAISES.active = previous


def _git(*args, timeout=60, env=None, strict=False):
    """One git command in that checkout, `env` set over its environment: its exit code and
    output, 1 when it could not run or a successful command wrote to stderr under `strict`."""
    try:
        proc = subprocess.run(["git", "-C", str(agentkit_dir()), *args], capture_output=True,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              env={**config.child_env(), **PINS, **(env or {})})
    except subprocess.TimeoutExpired:
        if getattr(_GIT_TIMEOUT_RAISES, "active", False):
            raise
        return 1, ""
    except OSError:
        return 1, ""
    code = 1 if strict and not proc.returncode and proc.stderr else proc.returncode
    return code, proc.stdout.strip()


def left_as_is():
    """Why ~/agentkit is somebody's work -- `dirty`, or on another branch -- or "" when it is
    main as origin left it, or a version ak swapped in (`versions`), which a move may swap."""
    if versions.owned(agentkit_dir()):
        return ""
    _, branch = _git("symbolic-ref", "--quiet", "--short", "HEAD")
    code, changes = _git("status", "--porcelain", "--untracked-files=normal")
    return (f"on {branch or 'a detached HEAD'}, not main" if branch != "main"
            else "dirty" if code or changes else "")


def startup():
    """The menu's detached check and update; JSON steps and a result on its pipe, no terminal.

    A closed pipe means the menu left, not that the update should stop. Capturing command
    output happens only here, so no thread in the menu redirects another screen's stdout.
    """
    def send(**news):
        try:
            os.write(sys.__stdout__.fileno(), (json.dumps(news) + "\n").encode("utf-8"))
        except OSError:
            pass            # the update still belongs to the checkout after its menu has gone

    def progress(done, total):
        send(progress=done / total)

    said, failed, moved = io.StringIO(), 0, False
    with redirect_stdout(said), redirect_stderr(said):
        try:
            # a client goes where its home's ak is, whatever origin's main is at
            alias = config.server_alias()
            if (agentkit_dir().resolve() == config.REPO and not left_as_is()
                    and (alias or behind())):
                failed = follow(alias, progress)[0] if alias else update_agentkit(progress)
                moved = code_moved()   # even if install.sh then failed
        except Exception as exc:    # detached: the notice is the only way to hear a failure
            say(f"update: {exc!r}")
            failed = 1
    send(moved=moved, lines=said.getvalue().splitlines()[-UPDATE_TAIL:] if failed else [])
    return failed


def _waits_for_tick():
    """Whether a home's forward move waits for an in-flight tick near the rollback deadline.

    Once the keep link is at least `watch.TICK_HUNG` old, at most one normal tick budget
    remains before `back.WAIT`: deferring another forward move lets a healthy tick finish
    on the folder it began in and confirm the install. Missing evidence never holds a move.
    """
    if config.server_alias() or (config.STATE / PENDING).exists():
        return False
    from . import watch
    try:
        info = versions.keep_link().lstat()
    except OSError:
        return False
    if not stat.S_ISLNK(info.st_mode) or time.time() - info.st_mtime < watch.TICK_HUNG:
        return False
    running = watch.tick_running()
    if not running:
        return False
    pid, held = running
    return pid > 0 and 0 <= held < watch.TICK_HUNG


def update_agentkit(progress=None, pull=True, *, locked=False, client_of=None):
    """Move ~/agentkit forward and reinstall from it; the exit code.

    Forward on main only, the new version swapped in whole (`versions.switch`): a clone with
    its own commits, changes of its own or another branch out is somebody's work, and is left
    as it is, saying so.
    Everything both commands print is said out loud, because the menu shows the last lines
    of it; stdout is a pipe, so install.sh sees no tty and asks no questions.
    `progress(done, total)` hears of each step as it begins and of the last one's end: `ak`'s
    start fills the rule under its header from it, and the fetch is a step of its own, so the
    rule moves through the network wait.  The move goes to `live_target`, and with none
    nothing moves or reinstalls.  `pull=False` only reinstalls what is checked out; a commit
    moves to exactly it, already fetched, or nothing moves where it was put back or is held.
    With `client_of`, move only while that alias is still recorded, and pass `--client ALIAS`
    to install.sh both here and on the way back.  Otherwise install.sh decides the role.
    Once install.sh passed, a move not final yet is put back (`back.put_back`) where the new
    version's `ak doctor` fails and the kept one's passes on this home: it is the new program
    that reads the home wrongly, and its next tick would act on that reading.  A fault both
    show is the home's.  A client's move is put back where the program it put live does not start,
    up to the ssh it would run: the next `ak` typed there is that program.  Where no keeper runs
    (`versions.keeper`), its start is what makes the move final; on a standby, its next pass.
    """
    from . import back   # here, before the move: after it, ~/agentkit holds the new version's code
    config.ensure_dirs()
    # go_live already holds the lock from fetch through the last look at origin.
    with nullcontext() if locked else moving(wait=True):
        directory = agentkit_dir()
        why = left_as_is()
        if why:
            say(f"update: agentkit: left as it is: {directory} is {why}")
            return 1
        if upgrading():
            # asked under this lock, which `upgrade` waits for before it begins, so its gates
            # test one commit from start to end; the next tick after it moves this one (go_live)
            say("update: agentkit: moves once the harness upgrade running now ends")
            return 0
        alias = config.server_alias()
        if client_of and client_of != alias:
            say("update: agentkit: recorded home changed or disappeared")
            return 0
        pending = config.STATE / PENDING
        if alias and pending.exists() and not versions.kept():
            # before a move on from it, whose tidy would remove the version to put back
            versions.relink(directory)
        if pull and alias and versions.kept() and versions.keeper():
            # A standby waits for a successful pass of the version it copied.
            say("update: agentkit: moves once a pass of the version live now completes")
            if not pending.exists():
                return 0
            pull = False
        wait = "update: agentkit: moves once the tick running now completes"
        if pull and _waits_for_tick():
            say(wait)
            return 0
        role = ("--client", client_of) if client_of else ()
        install = [str(directory / "install.sh"), *role]
        swap = ["swap"]     # to a commit known later, by `versions.switch`: no command of its own
        steps = ([["git", "-C", str(directory), "fetch", "--quiet", "origin", "main"], swap]
                 if pull is True else [swap] if pull else []) + [install]
        for done, cmd in enumerate(steps):
            if progress:
                progress(done, len(steps))
            if cmd is swap:
                # one named before this lock may have been put back since (back.py), or held:
                # nothing moves, and whoever named it names one again
                failed = _failed(strict=True)
                if failed is None:
                    say(f"update: {FAILED_UNREADABLE}")
                    return 1
                hold = _hold()
                if pull is True:
                    target = _live_target(failed, hold)
                elif pull in failed:
                    say(f"update: agentkit: {pull[:12]} was put back here, so it does not move")
                    return 0
                else:
                    target = pull if _holds(hold, pull) else ""
                if not target:
                    say(f"update: agentkit: held since {hold['commit'][:12]} was put back: moves "
                        f"once {hold.get('seat', 'the seat')}'s fix has merged"
                        if hold else
                        "update: agentkit: no new version to move to")
                    return 0
                why = versions.switch(directory, target)
                if why is None:
                    say(wait)
                    return 0
                say(f"update: {directory} goes to {target[:12]}")
                if why:
                    say(f"update: {why}")
                    return 1
                if hold:    # this move holds the fix, so from here on nothing is held
                    shutil.rmtree(config.TMP / PUT_BACK, ignore_errors=True)
                continue
            if cmd is install:
                # here until install.sh passes: the pull has already moved HEAD, so origin/main
                # is no longer ahead of it, and only this tells the tick to run it again (go_live)
                pending.touch()
            say(f"update: $ {shlex.join(cmd)}")
            try:
                proc = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace",
                                      timeout=STEP_CAP, env={**config.child_env(), **PINS})
            except (OSError, subprocess.TimeoutExpired) as exc:
                say(f"update: {exc}")
                return 1
            for line in proc.stdout.splitlines() + proc.stderr.splitlines():
                say(line)
            if proc.returncode != 0:
                say(f"update: {shlex.join(cmd)} exited {proc.returncode}")
                return proc.returncode
        ak, kept = str(directory / "bin" / "ak"), versions.kept()
        # the role install.sh left: it makes a Mac its Linux machine's client
        if kept and config.server_alias():
            for argv in ([ak, "--help"], [ak, "--dry-run"]):
                code = versions.run(argv, **PINS)[0]
                if code:
                    back.put_back(f": its {shlex.join(argv)} exited {code}", role=role)
                    return 1
            if not versions.keeper():
                # final, the link gone first: the next move keeps a link it finds as its way back
                versions.keep_link().unlink(missing_ok=True)
        elif kept:
            # while the install is still owed, so no tick ending meanwhile makes the move final
            doctor = versions.run([ak, "doctor"], **PINS)[0]
            if doctor and not versions.run([str(versions.keep_link()), "doctor"], **PINS)[0]:
                back.put_back(f": its ak doctor exited {doctor} where the kept version's exited 0")
                return 1
        pending.unlink(missing_ok=True)
        if progress:
            progress(len(steps), len(steps))
        return 0


def follow(alias, progress=None, *, client=False):
    """Move ~/agentkit, on a client of `alias`, to the commit ~/agentkit is at on that home, as
    every move of ak goes (`update_agentkit`), once the home's move there is final
    (`versions.final`), its install.sh run again while it is owed: (exit code, "") once ~/agentkit
    is that commit, its install.sh passed, else (exit code, why not).  Clients, including
    standbys, follow the home's final moves even while its live checks are running.
    With `client=True` the Mac bridge installs and rolls back only as a client of `alias`."""
    # The home's own paths, which its shell resolves under its HOME: a Mac's under /Users follows
    # a Linux home's under /home.  The home is no client, so its keep link is where
    # `versions.keep_link` names it there.  A move links before it swaps, and a put-back swaps
    # before it unlinks: a HEAD the same on both sides of no link is final.
    def there(path):
        return '"$HOME"/' + shlex.quote(str(path.relative_to(Path.home())))
    head = f"git -C {there(agentkit_dir())} rev-parse --verify HEAD"
    script = (f"head=$({head}) || exit\n"
              f"[ ! -L {there(config.TMP / versions.KEEP)} ] || exit {UNSETTLED}\n"
              f'[ "$({head})" = "$head" ] || exit {UNSETTLED}\n'
              'echo "$head"')
    try:
        asked = subprocess.run(["ssh", alias, shlex.join(["sh", "-c", script])],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True, timeout=FETCH_CAP)
        code, commit = asked.returncode, asked.stdout.strip()
    except subprocess.TimeoutExpired:
        code = 255
    if code == 255:     # ssh's own failure
        return 0, "it did not answer"
    if code == UNSETTLED:
        return 0, "its last move of ak is not final yet"
    if code:
        return 0, "it has no install of ak"
    owed = config.STATE / PENDING
    if _git("rev-parse", "HEAD")[1] != commit:
        # forward only, as `versions.switch` goes, asked here: a move to a commit HEAD has
        # would still run install.sh
        ancestor = _git("merge-base", "--is-ancestor", commit, "HEAD")[0]
        if not ancestor:
            return 0, "this machine is ahead of it"
        if commit in _failed():
            return 0, f"{commit[:12]} is marked failed here"
        # no move starts before the last is final (update_agentkit), whose why this is
        if versions.kept() and versions.keeper() and not owed.exists():
            return 0, "the last move of ak here is not final yet"
        if ancestor != 1:   # git's fatal, for a commit not here: from ak's remote, as the home's
            _git("fetch", "--quiet", "origin", "main", timeout=FETCH_CAP)
    elif not owed.exists():
        return 0, ""
    code = update_agentkit(progress, pull=commit, client_of=alias if client else None)
    if _git("rev-parse", "HEAD")[1] == commit and not owed.exists():
        return code, ""
    return code, (f"{commit[:12]} is marked failed here" if commit in _failed()
                  else f"{commit[:12]} could not be had")


def follow_recorded():
    """The Mac bridge's detached update.  Its output goes to macbridge.log."""
    alias = config.server_alias()
    if not alias:
        say("update: agentkit: no home recorded")
    elif agentkit_dir().resolve() != config.REPO:
        say(f"update: agentkit: bridge started outside {agentkit_dir()}")
    elif why := left_as_is():
        say(f"update: agentkit: left {agentkit_dir()} as it is: {why}")
    else:
        code, why = follow(alias, client=True)
        say(f"update: agentkit: {alias}: {why or 'up to date'}")
        return code
    return 0


def self_unavailable():
    """Why agentkit itself cannot move now, or an empty string when it can.

    A working session is no reason: on a busy host one always is, and merged agentkit sat
    hours behind main waiting for none to be.
    """
    if not (agentkit_dir() / ".git").exists():
        return f"no checkout at {agentkit_dir()}"
    return ""


def update_self():
    """Fast-forward agentkit itself; the exit code.

    No checkout where one belongs is a skipped line rather than a failure: the harness
    result already reported stands either way.  A client follows its home (`follow`), and a
    line says why where it stays, no failure either.
    """
    why = self_unavailable()
    if why:
        print(f"update: agentkit: skipped: {why}")
        return 0
    alias = config.server_alias()
    if alias:
        code, why = follow(alias)
        if why and not code:    # a move that failed said why already
            say(f"update: agentkit: does not follow {machines.label(alias)} yet: {why}")
        return code
    code, lines = update_once("update")
    for line in lines:
        say(line)
    return code


def self_plan():
    """What the dry run says of agentkit itself; 0."""
    why = self_unavailable()
    print(f"update: agentkit: skipped: {why}" if why else
          f"update: agentkit {agentkit_version() or '?'}: "
          f"would move forward (the next version swapped in + `install.sh`)")
    return 0


def update_once(where, **kw):
    """`update_agentkit`, and what it said, a failure only the first time: the exit code and lines.

    A checkout left as it is, and a pull or install.sh that failed, is said once per origin
    commit -- by `ak update` and in the tick's log alike, each keeping its own record -- so
    a checkout somebody is working in is not the same lines every three minutes.
    """
    said = io.StringIO()
    with redirect_stdout(said):
        code = update_agentkit(**kw)
    if code:
        # a refusal comes before any pull, so origin is asked afresh: a stale origin/main
        # would hold a new commit to the one already said
        _git("fetch", "--quiet", "origin", "main", timeout=FETCH_CAP)
        head = _origin_tip("main")
        record = config.STATE / f"agentkit-said-{where}"
        try:
            if record.read_text().strip() == head:
                return code, []
        except OSError:
            pass
        record.write_text(head + "\n")
    return code, said.getvalue().splitlines()


def _take_move(lock, wait=False):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


@contextmanager
def moving(*, wait=False, request=False):
    """A byte in the lock asks its holder for a live pass. Set it before trying
    the lock and check again after unlocking so a request cannot fall between
    the holder's last look and its release."""
    from . import watch
    path = config.TMP / MOVING
    if request and (fd := watch.inherited_lock(path)) is not None:
        with os.fdopen(fd, "a") as lock:
            yield lock if _take_move(lock) else None
        return    # the lender finishes the move
    with path.open("a") as lock:
        if request:
            lock.truncate(1)
        if not _take_move(lock, wait):
            yield None
            return
        try:
            yield lock
        finally:
            _finish_moves(lock)


def _finish_moves(lock):
    while True:
        if os.fstat(lock.fileno()).st_size:
            lock.truncate(0)
            if not config.server_alias():
                if agentkit_dir().resolve() == config.REPO:
                    _live_passes(lock, say, previous=_git("rev-parse", "HEAD")[1])
                else:
                    # A keeper can still be on the kept version. Lend its lock to the install.
                    subprocess.run([sys.executable, str(agentkit_dir() / "bin" / "ak"),
                                    "watch", "--go-live"], stdin=lock,
                                   env=versions.unpinned(config.child_env()))
        fcntl.flock(lock, fcntl.LOCK_UN)
        if not os.fstat(lock.fileno()).st_size or not _take_move(lock):
            return


def go_live(log, now=None):
    """Install main before checking it. Hosts following live still check it without model calls.

    The merge and the tick both run ~/agentkit/bin/ak. A pass from a worktree,
    a test's above all, never touches the live one.  A fetch that
    fails is offline, silent, and the next tick fetches again.  An install.sh that has not
    passed since the last pull runs again every tick, without a pull and offline too, until it
    passes; an origin/main that moved meanwhile is pulled and installed instead, so a merge
    that fixes install.sh goes live.  The last put-back's line (`put_back_hand_back`) is
    delivered here too, each tick until a seat has it.
    """
    if agentkit_dir().resolve() != config.REPO or config.server_alias():
        return
    with moving(request=True) as lock:
        if lock:
            _live_passes(lock, log, now)


def _origin_tip(branch, *, timeout=FETCH_CAP, strict=False):
    from . import release_batch
    # Keep tracking-ref probes local: in a partial clone show-ref otherwise lazy-fetches
    # a missing object from the promisor remote.
    code, oid = _git("show-ref", "--verify", "--hash", f"refs/remotes/origin/{branch}",
                     timeout=timeout, strict=strict,
                     env={"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""})
    return oid if not code and release_batch._id(oid) else ""


def _fetch_origin():
    args = ("fetch", "--quiet", "--prune", "origin", "main",
            "+refs/heads/live*:refs/remotes/origin/live*")
    before = _origin_tip("main", strict=True)
    deadline = time.monotonic() + FETCH_CAP
    if not _git(*args, timeout=FETCH_CAP)[0]:
        return True
    # A concurrent fetch moving refs/remotes/origin/main can make this fetch exit
    # non-zero; retry once within the remaining budget only on a clean ref change.
    if not before or (remaining := min(FETCH_CAP, deadline - time.monotonic())) <= 0:
        return False
    after = _origin_tip("main", timeout=remaining, strict=True)
    if not after or after == before or (remaining := min(FETCH_CAP, deadline - time.monotonic())) <= 0:
        return False
    return not _git(*args, timeout=remaining)[0]


def _live_passes(lock, log, now=None, previous=None):
    config.migrate_policy()     # `ak watch --go-live` comes here without bin/ak's or the tick's
    versions.finish(agentkit_dir())
    pushes = may_push()
    _tell_put_back(log)
    while True:
        # A merge during this pass left the move to us. Only a new tip gets another
        # pass, so a failed install is still tried just once per tick.
        lock.truncate(0)
        fetched = _fetch_origin()
        tip = _origin_tip("main") if fetched else ""
        if previous is not None and (not fetched or tip == previous):
            return
        previous = tip
        if pushes:
            _move(log, fetched, pushes)
        live_tick(log, time.time() if now is None else now, fetched, pushes)
        if not pushes:
            _move(log, fetched, pushes)
        if not os.fstat(lock.fileno()).st_size:
            return


def _tell_put_back(log):
    put_back = config.TMP / PUT_BACK
    if ((record := _handed(put_back))
            and _gate_hand_back(put_back, record, log, first=True)):
        log(f"handed agentkit's put-back of {record['commit'][:12]} back to fix")


def _move(log, fetched, pushes):
    target = live_target(log, fetched=fetched, pushes=pushes)
    # exit 1 is the target ahead of HEAD; anything else, a failed fetch above all, is not
    moved = bool(target) and _git("merge-base", "--is-ancestor", target, "HEAD")[0] == 1
    pending = config.STATE / PENDING
    if not (moved or pending.exists()):
        return
    head = target if moved else _git("rev-parse", "HEAD")[1]
    failed, lines = update_once("watch", pull=moved and target, locked=True)
    if not failed:
        code, at = _git("rev-parse", "--verify", "--quiet", "HEAD^{commit}")
        if not pending.exists() and not code and at == head:
            log(f"agentkit is live at {head[:12]}")
    elif lines:
        log(f"WARN agentkit did not go live at {head[:12]}:")
        for line in lines:
            log(f"  {line}")


def _last_pass(key):
    """Check `key`'s ("live" or "fresh") last pass on record: when it ended and how long it took,
    (0, None) while it has none."""
    try:
        ended, took = json.loads((config.STATE / f"{key}-check-passed").read_text())
        return float(ended), float(took)
    except (OSError, ValueError, TypeError):
        return 0, None


def _note_pass(key, began, ended):
    """Keep a pass of check `key` for `margin`, unless a later one is kept: the tick reads one
    check until the install moves, past any upgrade's run since, so each looks and writes under
    one lock.  A failed write costs a margin."""
    record = config.STATE / f"{key}-check-passed"
    try:
        with record.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if ended > _last_pass(key)[0]:
                _put(record, json.dumps([ended, ended - began]))
    except OSError:
        pass


def margin(key):
    """How long the logins a run of check `key` borrows must last: its last pass's time doubled,
    never past its cap, which alone would hold a quarter of go-lives; the cap where none passed."""
    cap = {"live": LIVE_CAP, "fresh": E2E_CAP}[key]
    took = _last_pass(key)[1]
    return cap if took is None else min(2 * took, cap)


def _waits_for_login(key, what, seconds, log, now):
    """Whether `what` waits for a later tick: a login lent to it lapses within `seconds` of when
    it would start, failing all that needs it for no fault of the code, until it is renewed (by its
    harness on use, the tick's usage probes or `auth seat`) or lapsed and lends none.  The log hears
    it once: `key` names the record of what it heard, gone when `what` starts.  `seconds` is
    None where it uses no login, and none is asked for: `auth seat` may renew one with a turn."""
    said = config.STATE / f"{key}-check-held"
    first = None if seconds is None else lend.first_lapse()
    # it starts once all asking ends, never before the tick's `now`: a release's lookup, `auth
    # seat` and lending can each take minutes of a login's life
    now = max(now, time.time())
    if first is None or first[0] >= now + seconds:
        said.unlink(missing_ok=True)
        return False
    line = (f"{what} waits: {first[1]}'s login lapses at "
            f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(first[0]))}, before it could end")
    if not said.exists() or said.read_text() != line:
        log(line)
        _put(said, line)
    return True


def live_checks():
    """Every check of tests/live.sh, oldest first: (started, commit, directory).

    The tick makes the directory, named for both, and `stopped` and `handed` in it; the
    check's own `LIVE_RUN` writes `output` and `exit`, and its suite writes `failed` labels.
    """
    found = []
    for check in (config.STATE / LIVE).glob("*-*"):
        commit, _, started = check.name.partition("-")
        if started.isdigit():
            found.append((int(started), commit, check))
    return sorted(found)


def _exit(check, started):
    """A check's exit code, or None while it has none: one written after `LIVE_CAP` is none,
    and so is any once the tick wrote `stopped`, so every reader counts that check red."""
    try:
        if (not (check / "stopped").exists()
                and (check / "exit").stat().st_mtime < started + LIVE_CAP):
            return int((check / "exit").read_text())
    except (OSError, ValueError):
        pass
    return None


def _alive(check, started, now):
    """Whether anything of that check still runs: whatever carries its marker, whatever its
    script said -- where there is no /proc to read that, until it has an exit code or its cap
    and the grace its runner gives the group after it have passed.

    Every reader asks this before it reads the check's verdict: the tick writes `stopped`
    before it signals anything, so a check it capped that is found ended reads `stopped`, never
    the exit code it wrote before its cap.
    """
    if host.PROC.is_dir():
        return bool(worker.marked_pids(str(check)))
    return _exit(check, started) is None and now < started + LIVE_CAP + worker.MARK_KILL_GRACE


def _put(path, text):
    """`text` into `path` whole: a reader sees the old file or the new one, never half."""
    path.with_suffix(".tmp").write_text(text)
    os.replace(path.with_suffix(".tmp"), path)


def _write_state(path, text):
    """`text` into `path` whole through a new sibling, never into or over a directory there."""
    tmp = None
    try:
        if path.is_dir():   # a link it cannot follow raises here: written over, never into
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", delete=False) as out:
            tmp = Path(out.name)
            out.write(text)
        os.replace(tmp, path)
    except OSError:
        if tmp:
            _unlink(tmp)


def _handed(check):
    """That check's hand-back record, or None while it has none."""
    try:
        return json.loads((check / "handed").read_text())
    except (OSError, ValueError):
        return None


def _live_failed(check):
    try:
        return set((check / "failed").read_text().splitlines()) - {""}
    except (OSError, UnicodeError):
        return set()


def _live_passed(check, started):
    code = _exit(check, started)
    # `baseline` records the tick's comparison of immutable results, before either is pruned.
    return code == 0 or (code is not None and bool(_live_failed(check))
                        and (check / "baseline").exists())


def _live_ended(check, code):
    return (float((check / "stopped").read_text()) if code is None
            else (check / "exit").stat().st_mtime)


def _note_live(check, started):
    """Keep that check's pass for `margin`, unless it ran without model calls (`local`): the
    margin is for those that make them, which take longer."""
    if not (check / "local").exists():
        _note_pass("live", started, _live_ended(check, _exit(check, started)))


def live_target(log=None, *, fetched=True, pushes=None):
    """Where this install can move, or "" while a put-back blocks it or origin is offline."""
    # A broken ref can be why the fetch failed in the first place.
    failed = _failed(strict=True)
    if failed is None:
        if log:
            log(f"WARN {FAILED_UNREADABLE}")
        return ""
    return _live_target(failed, _hold(), pushes) if fetched else ""


def _published():
    # Even a full ref name passed to rev-parse can fall back to a local branch.
    oid = _origin_tip("live")
    if not oid:
        return ""
    code, commit = _git("rev-parse", "--verify", "--quiet", f"{oid}^{{commit}}")
    return commit if not code else ""


def _live_target(failed, hold, pushes=None):
    # Owner, 25 Dec 2026, on going live right after approval, full suite and live checks
    # following with automatic undo: "I guess you convinced me. You'll do the work now."
    tip = _origin_tip("main")
    if (tip and not _git("cat-file", "-e", f"{tip}:tests/live.sh")[0]
            and not (may_push() if pushes is None else pushes)):
        tip = _published()
        # A follower must still advance if live moves during every check.
        passed = {commit for started, commit, check in live_checks() if commit not in failed
                  and not _alive(check, started, time.time()) and _live_passed(check, started)
                  and _holds(hold, commit)}
        if tip in passed:
            return tip
        if not tip or not passed:
            return ""
        newer = _git("rev-list", "--topo-order", f"HEAD..{tip}")[1].split()
        return next((commit for commit in newer if commit in passed), "")
    return tip if tip not in failed and _holds(hold, tip) else ""


def _failed_refs_snapshot(common):
    """Snapshot loose files under `FAILED` and `packed-refs`, or None on unreadable ref dirs."""
    from . import release_batch
    stamp, flags, seen = release_batch._stamp, release_batch._READ | os.O_DIRECTORY, {}
    def walk(path, parent, mode, parts):
        fd = os.open(path, mode, dir_fd=parent)
        try:
            os.stat(".", dir_fd=fd)
            if parts:
                with suppress(FileNotFoundError):
                    return walk(parts[0], fd, flags, parts[1:])
                return True
            for name in os.listdir(fd):
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    return False
                if release_batch._id(name):
                    seen[name] = stamp(info)
            return True
        finally:
            os.close(fd)
    try:
        base = agentkit_dir() / common
        if not walk(base, None, flags & ~os.O_NOFOLLOW, tuple(FAILED.strip("/").split("/"))):
            return None
        packed = None
        with suppress(FileNotFoundError):
            packed = os.lstat(base / "packed-refs")
        return None if packed and not stat.S_ISREG(packed.st_mode) else (packed and stamp(packed), seen)
    except OSError:
        return None


def _failed(*, strict=False):
    """Commits named by put-back refs, or None under `strict` if the scan cannot be trusted."""
    # Git can warn on a broken ref or skip an unreadable ref directory quietly.
    code, common = _git("rev-parse", "--git-common-dir", strict=strict)
    before = None if code or not common else _failed_refs_snapshot(common)
    if strict and before is None:
        return None
    loose = before[1].keys() if before else set()
    code, refs = _git("for-each-ref", "--format=%(objectname) %(refname)", FAILED, strict=strict)
    failed = set()
    for line in refs.splitlines():
        commit, _, ref = line.partition(" ")
        if strict and ref != FAILED + commit:
            return None
        failed.add(ref.removeprefix(FAILED))
    # Git silently omits dangling symbolic refs. Every loose marker must be accounted for.
    if strict and (code or _failed_refs_snapshot(common) != before or not loose <= failed):
        return None
    return failed | loose


def _hold():
    """A confirmed regression holds moves even while the seat is busy. Other put-backs
    hold only once delivered. The fix is the earliest merged run on agentkit launched
    by the seat since the put-back, including one launched before it read the line."""
    record = _handed(config.TMP / PUT_BACK)
    try:
        seat, since = config.resolve_session(record["seat"]), record["back_at"]
    except (config.Error, OSError, TypeError, KeyError):
        if isinstance(record, dict) and record.get("regression"):
            return {**record, "fix": ""}
        return None
    fixes, resolved = [], {}
    for _, state in run_record.runs():
        try:
            if state.get("merged") and _agentkit_run(state, seat, since, resolved):
                fixes.append(((state.get("started_at") or 0, state.get("run_id") or ""),
                              state.get("merge_sha")))
        except (config.Error, OSError, TypeError):
            continue
    fix = min(fixes, key=lambda run: run[0], default=(None, ""))[1]
    return {**record, "fix": fix if isinstance(fix, str) else ""}


def _holds(hold, commit):
    """Whether a move may go to `commit` under that `_hold`: none, or `commit` holds its fix."""
    return hold is None or (bool(hold["fix"])
                            and _git("merge-base", "--is-ancestor", hold["fix"], commit)[0] == 0)


def owed_live(now):
    """(commit, since) for the commit ~/agentkit has owed going live at the longest, or None
    while it owes none: one whose tests/live.sh passed, the fast-forward's target, or HEAD while
    its install.sh is owed, from that pass, else from its landing.  What `stuck.stalls` reads, so
    a move that fails however it fails is not quiet; one a put-back holds (`_hold`) is not owed.
    """
    if agentkit_dir().resolve() != config.REPO:
        return None
    passed, hold = {}, _hold()
    for started, commit, check in live_checks():
        try:
            if not _alive(check, started, now) and _live_passed(check, started):
                passed[commit] = min(passed.get(commit, now), (check / "exit").stat().st_mtime)
        except OSError:
            continue
    # exit 1 is a commit HEAD lacks; anything else, one this checkout never fetched, is not owed
    # A broken ref blocks a move, but the stall monitor still needs to see what is waiting.
    failed = _failed()
    pushes = (_read_regular(config.STATE / MAY_PUSH) or "").strip() == "true"
    owed = {commit for commit in {*passed, _live_target(failed, hold, pushes)} - failed
            if commit and _git("merge-base", "--is-ancestor", commit, "HEAD")[0] == 1
            and _holds(hold, commit)}
    if (config.STATE / PENDING).exists():
        owed.add(_git("rev-parse", "HEAD")[1])
    since = {commit: passed.get(commit) or float(_git("log", "-1", "--format=%ct", commit)[1] or now)
             for commit in owed if commit}
    return min(since.items(), key=lambda found: found[1], default=None)


def may_push():
    """Asks GitHub, keeps its answer; False for a host it never answered."""
    # The owner, 20 Nov 2026, "Drop all three": every login GitHub lets push pays the turns and
    # moves `live` (a second machine of the owner's needs just that); a denial ak could not
    # keep is lost to a tick GitHub does not answer; and a main without tests/live.sh is
    # taken unchecked (`live_target`), as before there was a `live`.
    kept = config.STATE / MAY_PUSH
    try:
        code, said = gitcall.gh(agentkit_dir(), "api", "repos/{owner}/{repo}", "--jq",
                                ".permissions.push", timeout=FETCH_CAP, once=True)
    except OSError:     # no gh to ask is no answer: the tick goes on as for one GitHub ignored
        code, said = None, ""
    try:
        last = kept.read_text().strip()
    except (OSError, UnicodeError):
        last = ""
    if code == 0 and said in ("true", "false"):
        if said != last:
            try:
                orch.replace_file(kept, f"{said}\n".encode())
            except OSError:
                pass
        last = said
    return last == "true"


def _batch_measurement(now):
    """Only an unchanged measured pass with no recovery or hold can buy a poll."""
    from . import release_batch
    stamp, flags = release_batch._stamp, release_batch._READ
    try:
        with ExitStack() as opened:
            state = os.open(config.STATE, flags | os.O_DIRECTORY)
            opened.callback(os.close, state)
            fd = os.open("live-check-passed", flags, dir_fd=state)
            opened.callback(os.close, fd)
            info = os.fstat(fd)
            if (not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 256)
                    or len(raw := os.read(fd, info.st_size + 1)) != info.st_size
                    or os.pread(fd, len(raw) + 1, 0) != raw):
                return None
            for marker in (config.STATE / "live-check-held", config.STATE / PENDING,
                           config.TMP / PUT_BACK, versions.keep_link()):
                with suppress(FileNotFoundError):
                    os.lstat(marker)
                    return None
            if (stamp(os.stat("live-check-passed", dir_fd=state, follow_symlinks=False)) != (file_stamp := stamp(info))
                    or stamp(os.stat(config.STATE, follow_symlinks=False)) != stamp(os.fstat(state))):
                return None
        ended, took = json.loads(raw.decode())
    except (OSError, TypeError, ValueError):
        return None
    return ((ended, took, file_stamp) if run_record.finite_number(ended) and 0 < ended <= now
            and run_record.finite_number(took) and 0 < took <= LIVE_CAP else None)


def live_tick(log, now, fetched, pushes=None):
    """Check the installed commit against the last pass. A follower checks the published
    commit against its install. Keep a check running across moves, up to LIVE_CAP, then
    count it red even if its script later writes success. Only a second consecutive red
    warrants a put-back, and faults shared with the baseline count as a pass. A harness
    upgrade during a red check or its comparison calls for a retry.
    """
    from . import release_batch, watch
    began = time.monotonic()
    if pushes is None:
        pushes = may_push()
    tip, head = _git("rev-parse", "HEAD")[1], _published()
    if not pushes:
        tip, head = head, tip
    had, running, over, passes, done = {}, False, [], [], []
    for started, commit, check in live_checks():
        if commit not in had:
            had[commit] = (head and not _git("merge-base", "--is-ancestor", commit, head)[0]
                           or (tip and _git("merge-base", "--is-ancestor", commit, tip)[0]))
        baseline = commit == head and tip != head
        capped, alive = now >= started + LIVE_CAP, _alive(check, started, now)
        stop = ((not had[commit] or baseline) and not (check / "stopped").exists()
                and (capped if alive else _exit(check, started) is None))
        if stop:
            _put(check / "stopped", f"{now}\n")
        if (alive or stop) and capped:
            # its runner, told to, ends its group within one grace and writes its exit in the next
            worker.kill_marked(str(check), grace=2 * worker.MARK_KILL_GRACE)
            alive = _alive(check, started, now)
        if not alive and _live_passed(check, started):
            _note_live(check, started)
            passes.append((started, check))
        if alive:
            running = True
        elif (had[commit] and not baseline) or (pushes and (check / "local").exists()):
            # a pass dates the install it leaves owed (owed_live), so it stays until that passes
            if not (config.STATE / PENDING).exists():
                over.append(check)
        else:
            done.append((started, commit, check, _exit(check, started)))   # read once it ended
    mine = [(started, check, code) for started, commit, check, code in done if commit == tip]
    needs_base = swapped = False
    candidates = [(s, c, rc) for s, commit, c, rc in done if not had[commit]]
    if candidates and candidates[-1][2] != 0:
        started, check, code = candidates[-1]
        # A swap can stop the check itself, even when there is no baseline to compare.
        since, until = started, _live_ended(check, code)
        shared = None
        # Without an exit code or failed label no comparison could pass this check.
        if code is not None and (failed := _live_failed(check)):
            # The tick that stops one can start the next.
            base = [(s, c, rc) for s, commit, c, rc in done if commit == head
                    and int(_live_ended(c, rc)) > started]
            if base:
                s, other, rc = base[-1]
                since, until = min(since, s), max(until, _live_ended(other, rc))
                if rc and failed <= _live_failed(other):
                    shared = other
            elif head:
                needs_base = not _git("cat-file", "-e", f"{head}:tests/live.sh")[0]
        try:
            swapped = any(began <= until and (ended or began + STEP_CAP) > since
                          for _, began, ended in json.loads((config.STATE / SWAPS).read_text()))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            shared = None      # unread, it excuses no red
        if shared and not swapped:
            _put(check / "baseline", shared.name + "\n")
            _note_live(check, started)
            passes.append((started, check))
    live_standing(passes, now, log)
    for check in over:
        shutil.rmtree(check, ignore_errors=True)
    if over:
        _git("worktree", "prune")
    passed = None
    episode = None      # a pass ends what was red before it; one typed or told stands until then
    reds = 0            # red checks in a row since the last pass, whichever commits they checked
    for started, commit, check, code in done:
        if had[commit]:
            continue
        record = _handed(episode[1]) if episode else None
        if _live_passed(check, started):
            passed, episode, reds = commit, None, 0
            continue
        reds += 1
        if not (record and (record["typed"] or record["told"])):
            episode = (commit, check, code)
    if pushes and (not (main := _origin_tip("main"))
                   or _git("merge-base", "--is-ancestor", tip, main)[0]):
        fetched = False    # never publish a checkout's own commits
    if (pushes and fetched and release_batch._id(passed)
            and not _git("push", "--quiet", "origin", f"{passed}:refs/heads/live",
                         timeout=FETCH_CAP, env={"GIT_TERMINAL_PROMPT": "0"})[0]):
        log(f"origin's live is at {passed[:12]}")
    if episode:
        confirmed = reds > 1 and not needs_base and not swapped
        undo = pushes and confirmed and head
        live_hand_back(*episode, log, hand=confirmed and not undo,
                       rollback=undo if fetched and not running else None)
        if undo:
            return
    if (running or not fetched or not tip or passed == tip
            or (pushes and (config.STATE / PENDING).exists())
            or (head and _git("merge-base", "--is-ancestor", tip, head)[0] != 1)
            or _git("cat-file", "-e", f"{tip}:tests/live.sh")[0]):
        return
    if needs_base and (mine or reds > 1):
        tip = head
    elif mine:
        started, check, code = mine[-1]
        ended = _live_ended(check, code)
        if now < ended + watch.RETRY_BACKOFF[min(len(mine), len(watch.RETRY_BACKOFF)) - 1]:
            return
    # Finish the batch lookup before probing logins; recheck recovery, rollback refs and
    # the measurement before deferring, and re-probe logins if any post-probe lookup ran.
    can_wait = None
    measured = _batch_measurement(now) if pushes and not done else None
    if measured and (failed := _failed(strict=True)) is not None and tip not in failed:
        can_wait = release_batch.wait_budget(agentkit_dir(), "origin/main", tip, measured[1],
                                             config.WATCH_INTERVAL, now)
    need_margin = margin("live") if pushes else None    # without model calls it uses no login
    if _waits_for_login("live", "tests/live.sh", need_margin, log, now):
        return
    if can_wait and can_wait(time.monotonic() - began):
        checked, rescanned = (time.monotonic(), time.time()), False
        if _batch_measurement(now) == measured and can_wait(time.monotonic() - began):
            rescanned, failed = True, _failed(strict=True)
            if (failed is not None and tip not in failed and _batch_measurement(now) == measured
                    and can_wait(time.monotonic() - began)):
                return
        if ((rescanned or (time.monotonic(), time.time()) != checked or margin("live") > need_margin)
                and _waits_for_login("live", "tests/live.sh", margin("live"), log, now)):
            return
    gitcall.no_auto_gc(agentkit_dir())
    log(f"checking agentkit at {tip[:12]} with tests/live.sh")
    check = config.STATE / LIVE / f"{tip}-{int(now)}"
    check.mkdir(parents=True)
    if not pushes:
        (check / "local").touch()
    orch.start_in_slice(
        [sys.executable, "-c", LIVE_RUN, str(check), str(agentkit_dir()), tip,
         str(int(now) + LIVE_CAP), str(worker.MARK_KILL_GRACE), str(config.HOME / versions.VERSIONS),
         str(watch.log_path()), worker.RUN_MARKER],
        f"agentkit-live-{check.name}",
        {**config.child_env(), **PINS, "AGENTKIT_ACCEPTANCE_REQUIRED": "1",
         # set either way: a caller's export must leave no check out of a pass origin's `live` gets
         "AK_LIVE_NO_MODEL_CALLS": "" if pushes else "1",
         worker.RUN_MARKER: str(check)}, os.devnull, log, target_slice=orch.slice_name())


def _fitted(head, titles, tail):
    """`head`, the failed checks' `titles` and `tail` as one line a composer shows whole
    (`watch.too_long`): each title whole or left out, and those left out counted."""
    from . import watch     # here, not at the top: watch imports this module
    for shown in range(len(titles), -1, -1):
        left = len(titles) - shown
        named = [*titles[:shown], *([f"{left} more failed checks left out"] if left else [])]
        line = f"{head}: {' / '.join(named)}. {tail}" if named else f"{head}. {tail}"
        refusal = watch.too_long(line)
        if not refusal:
            return line
    raise config.Error(refusal)     # its fixed words alone are too long: a fault to fix here


def _fail_titles(said):
    """Each failed check's `FAIL` line, without the output its check printed under it."""
    return [line.rstrip() for line in said.splitlines() if line.startswith("FAIL  ")]


def _live_said(check):
    """Where that check's output is, and what it says: "" where it cannot be read."""
    output = check / "output"
    output = output if output.exists() else check / "output.tmp"  # one never finished
    try:
        return output, output.read_text(errors="replace")
    except OSError:
        return output, ""


def _label_titles(said, labels):
    """The `FAIL` or `SKIP` line of each check that failed under those labels."""
    heads = [(line, line[6:].split(":", 1)[0]) for line in said.splitlines()
             if line.startswith(("FAIL  ", "SKIP  "))]
    # A whole label first: check 3's own line, not `3 acme`'s, which shares its first token
    # that acceptance.sh records each `/`-joined label of.
    return [next((line for whole in (True, False) for line, head in heads
                  if head == label or not whole and label in head.split(" ", 1)[0].split("/")),
                 f"{label}: no failure line recorded")
            for label in sorted(labels)]


def live_standing(passes, now, log):
    """Hand back the standing faults of the newest pass of tests/live.sh on disk, if any.

    `standing` beside the checks keeps one line and the output it names, as a check goes once its
    release is live. Each pass is read once and writes that line anew until a composer holds it,
    so a fault gone by then is told to nobody. A fault told stays out of the next lines while each
    pass read fails it, for `RETRY_AFTER` from the last line: one nobody repairs is told again.

    Its record: `read`, when the last pass read began; `failed`, what that failed, and `known`,
    what of it was told before the line; `at`, when the last line was written.
    """
    kept = config.STATE / LIVE / "standing"
    record = _handed(kept) or dict(read=0, at=0, known=[], failed=[], typed=None, told=True)
    began, check = max(passes, default=(0, None))
    if began > record["read"] and (record["told"] or not record["typed"]):
        failed, said, commit, line = _live_failed(check), _live_said(check)[1], check.name[:12], ""

        def titles(labels):
            # One FAIL line can name several checks, as for 31d/31e.
            return list(dict.fromkeys(_label_titles(said, labels)))

        known = failed.intersection(record["failed" if record["told"] else "known"]
                                    if now < record["at"] + RETRY_AFTER else ())
        new = failed - known
        kept.mkdir(exist_ok=True)
        if failed:
            log(f"WARN tests/live.sh has standing faults at {commit}:")
            for title in titles(failed):
                log(f"  {title}")
        if new:
            (kept / "output").write_text(said)
            line = _fitted("tests/live.sh has standing faults on agentkit's main at "
                           f"{commit}, also failed on the comparison commit",
                           titles(new),
                           f"Output: {config.tilde(kept / 'output')}. Fix the standing faults.")
        record = dict(read=began, at=now if line else record["at"], known=sorted(known),
                      failed=sorted(failed), line=line, typed=None, told=not line)
        _put(kept / "handed", json.dumps(record))
    if _gate_hand_back(kept, record, log):
        log("handed the standing faults of agentkit's tests/live.sh back to fix")


def live_hand_back(commit, check, code, log, hand=True, *, rollback=None):
    """Hand that red check of that commit back to fix, once, with its failed checks' titles
    and its output's path; with `hand` false it is only logged, as a first red waiting for its
    retry is.

    Its record is `handed` in the check's directory, the tick's own file: the line, the
    composer's mark while its Enter has not landed, so it is entered and never typed twice,
    and `told` once it has. A regression gives the seat first place until the install
    moves (`first_place`). A rollback uses the put-back's own record instead.
    """
    record = _handed(check)
    if rollback or record is None:
        output, said = _live_said(check)
        failed = rollback and _live_failed(check)       # a `SKIP` fails this gate too
        titles = _label_titles(said, failed) if failed else _fail_titles(said)
        stopped = "" if code is not None else ", stopped before it finished"
        log(f"WARN tests/live.sh failed at {commit[:12]}:")
        for line in [*titles, *([f"[{stopped[2:]}]"] if stopped else [])]:
            log(f"  {line}")
        if rollback:
            from . import back
            saved = check.parent / "last"
            if back.regression(commit, rollback, titles, saved / output.name, log):
                shutil.rmtree(saved, ignore_errors=True)
                check.rename(saved)
                for _, _, old in live_checks():
                    shutil.rmtree(old, ignore_errors=True)
                _tell_put_back(log)
            return
        where = f"Output: {config.tilde(output)}."
        record = dict(line=_fitted(
            f"tests/live.sh failed on agentkit's main at {commit[:12]}{stopped}", titles,
            f"{where} Fix main: your next agentkit run goes first in line until the install "
            "moves, so make it the fix."), typed=None, told=False)
        _put(check / "handed", json.dumps(record))
    if hand and not record["told"]:
        record["install"] = _git("rev-parse", "HEAD")[1]
    if hand and _gate_hand_back(check, record, log, first=True):
        log(f"handed agentkit's failed tests/live.sh at {commit[:12]} back to fix")


def put_back_hand_back(commit, said, titles=(), output=""):
    """Hand back the put-back of `commit`, `said` as `ak back` said it: its record, written over
    the last one's, which each tick delivers (`go_live`), its fix's place is read from
    (`first_place`), and which holds moves until that fix (`_hold`).  Its caller
    holds `MOVING`, as the delivery does.  A record that cannot be written costs its hand-back,
    never the put-back."""
    try:
        (config.TMP / PUT_BACK).mkdir(exist_ok=True)
        where = f"Output: {config.tilde(output)}. " if output else ""
        line = _fitted(f"ak {said}", titles, f"{where}Fix main: your next agentkit run goes "
                       "first in line, so make it the fix.")
        _put(config.TMP / PUT_BACK / "handed", json.dumps(dict(
            commit=commit, back_at=time.time(), regression=bool(output),
            typed=None, told=False, line=line)))
    except OSError:
        pass


def _gate_hand_back(check, record, log, first=False):
    """Deliver a gate's saved line with the same composer receipt across ticks; with `first`,
    the seat told and when are recorded with it."""
    from . import deliver, watch  # here, not at the top: both import this module

    def keep(**change):
        record.update(change)
        _put(check / "handed", json.dumps(record))

    if record["told"]:
        return False
    key = deliver.remote_key(_git("remote", "get-url", "origin")[1])
    seat = watch.after_merge_deliver(None, {}, key, record["line"], log, typed=record["typed"],
                                     receipt=lambda mark: keep(typed=mark))
    if seat:
        keep(told=True, **({"seat": seat, "at": time.time()} if first else {}))
        return True
    return False


def first_place(state):
    """Whether that run goes first to fix a live check or a put-back.

    Until the install moves after a live check's notice, or while a put-back's record
    stands, the seat told of it owns one place: its earliest
    agentkit run of any kind launched since it was told that has not ended.  Read from the
    runs as they stand, never written at a launch, so no refusal or stop can
    lose it; a record or session that cannot be read gives no place.
    """
    try:
        seat = transitions.launched_session(state)
        if not seat:
            return False
        checks = [check for _, _, check in live_checks()] + [config.TMP / PUT_BACK]
        since = min((at for check in checks if (at := _told(check, seat)) is not None), default=None)
        if since is None or not _contender(state, seat, since):
            return False
        mine, resolved = (state.get("started_at") or 0, state.get("run_id") or ""), {}
    except gitcall.Stopped:
        raise
    except (config.Error, OSError, TypeError):
        return False
    for _, other in run_record.unended_or_snapshot():
        try:
            if ((other.get("started_at") or 0, other.get("run_id") or "") < mine
                    and _contender(other, seat, since, resolved)):
                return False
        except gitcall.Stopped:
            raise
        except (config.Error, OSError, TypeError):
            continue
    return True


def _told(check, seat):
    """When the hand-back in that folder told that seat, or None: one whose record or seat's
    session cannot be read told nobody, and takes no other hand-back's place with it."""
    record = _handed(check)
    try:
        if (isinstance(record, dict) and isinstance(record.get("seat"), str)
                and isinstance(record.get("at"), (int, float))
                and config.resolve_session(record["seat"]) == seat):
            if "install" in record and record["install"] != _git("rev-parse", "HEAD")[1]:
                return None
            return record["at"]
    except (config.Error, OSError):
        pass
    return None


def _contender(state, seat, since, resolved=None):
    """Whether that run is the seat's agentkit run since then (`_agentkit_run`), not ended."""
    return (state.get("state") not in run_record.ENDED
            and _agentkit_run(state, seat, since, resolved))


def _agentkit_run(state, seat, since, resolved=None):
    """Whether that run is the seat's, on agentkit's repository, launched since then: a review
    of an agentkit PR, a task whose PR is agentkit's, which outlives the clone it ran in, or a
    task in a clone of agentkit."""
    if ((state.get("started_at") or 0) < since
            or transitions.launched_session(state, resolved) != seat):
        return False
    found = transitions.PR_PARTS.match(state.get("review_pr") or state.get("pr") or "")
    where = (f"{found[1]}/{found[2]}" if found else
             gitcall.git(state["repo"], "remote", "get-url", "origin", check=False)
             if state.get("repo") else "")
    return bool(where) and (gitcall.owner_name(where)
                            == gitcall.owner_name(_git("remote", "get-url", "origin")[1]))


def harness_gate_result(plan, passed, gate, log_path, titles=()):
    """A gate pass clears each harness's episode; its second red in a row, a failed `gate` or,
    with none, a failed install, keeps one hand-back naming `titles`: the failed checks the red
    is the harness's for, or what could not be installed.

    The upgrade lock also protects these records while the tick delivers them.  A record that
    cannot be written costs its hand-back, never the upgrade, as a swap mark does.
    """
    for harness in plan:
        check = config.STATE / HARNESS_GATES / harness["name"]
        if passed:
            (check / "handed").unlink(missing_ok=True)
            _unlink(check / "spent_until")
            continue
        record = _handed(check) or {"reds": 0}
        if record["reds"] >= 2:
            continue
        record["reds"] += 1
        if record["reds"] == 2:
            red, fix = ((f"failed its gate twice in a row ({gate})", "harness upgrade gate") if gate
                        else ("could not be installed twice in a row", "harness install"))
            record.update(line=_fitted(f"The {harness['name']} harness upgrade {red}", list(titles),
                                       f"Log: {config.tilde(log_path)}. Fix the {fix}."),
                          typed=None, told=False)
        try:
            check.mkdir(parents=True, exist_ok=True)
            _put(check / "handed", json.dumps(record))
        except OSError:
            pass


def fresh_standing(failed, lines, log_path):
    """Hand back once the checks `failed` the fresh-install gate failed on the release before
    too, naming their `FAIL` `lines`.

    A line not yet told stands as written, its log saying when those checks failed, until the
    tick delivers it under the upgrade lock; once told, no set of checks it has told since the
    last clean pass hands back anything new, until a clean pass clears it (`run_gate`).
    """
    check = config.STATE / FRESH_FAULTS
    record = _handed(check) or {"told": True, "sets": []}
    if not record["told"] or sorted(failed) in record["sets"]:
        return
    check.mkdir(parents=True, exist_ok=True)
    _put(check / "handed", json.dumps(dict(
        sets=[*record["sets"], sorted(failed)], typed=None, told=False, line=_fitted(
            "The fresh-install gate failed checks that fail on the release before too", lines,
            f"Log: {config.tilde(log_path)}. Fix the standing faults."))))


def latest(harness):
    """The release its `[update] latest` command names, or "" where it names none or says none.

    Asked of the network, so bounded like the tick's look at origin: one not back by then,
    or one that names no release, is no newer release.
    """
    if not harness["latest"]:
        return ""
    argv = [config.harness_binary(harness["latest"][0]) or harness["latest"][0],
            *harness["latest"][1:]]
    try:
        proc = subprocess.run(argv, capture_output=True, encoding="utf-8", errors="replace",
                              stdin=subprocess.DEVNULL, timeout=FETCH_CAP,
                              env={**config.child_env(), **PINS})
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return "" if proc.returncode else _release(proc.stdout)


def one_at_a_time():
    """The host-wide upgrade lock, held, or None while another upgrade holds it.

    `ak update` and the tick's background upgrade both take it, so no gate ever verifies a
    box another upgrade is changing under it.
    """
    lock = (config.TMP / "harness-update.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    return lock


def upgrading():
    """Whether an upgrade holds `one_at_a_time`'s lock now; asking holds it for an instant."""
    held = one_at_a_time()
    if held:
        held.close()
    return held is None


def said_path():
    """What the last background upgrade said: its writer is `background`, its reader the tick."""
    return config.STATE / "harness-update-said.json"


def background(name):
    """`python3 -m agentkit.update <harness>`: the tick's upgrade of one harness; the exit code.

    `upgrade` for that harness alone, whether sessions are working or not: it replaces files,
    never a process, so a seat or run already going keeps working through it.  What it said is
    left for the next tick to write to its log, once.
    """
    config.ensure_dirs()
    held = one_at_a_time()
    if held is None:
        return 0
    out = io.StringIO()
    with held, redirect_stdout(out), redirect_stderr(out):
        if _spent_until(name) > time.time():
            return 0    # an `ak update` since its start found its seat check spent
        try:
            plan = [h for h in harnesses() if h["name"] == name]
            if not plan:
                return 0    # no longer configured, or no longer says how it moves
            code = upgrade(plan, {name: version(plan[0])})
        except Exception as exc:    # detached, this child is heard only through what it said
            say(f"update: {exc!r}")
            code = 1
        said = said_path()
        said.with_suffix(".tmp").write_text(json.dumps(
            {"harness": name, "code": code, "lines": out.getvalue().splitlines()}))
        os.replace(said.with_suffix(".tmp"), said)
    return code


def start(name, *, log=subprocess.DEVNULL):
    """Detach `background(name)` or `--follow` so it survives a restart of its caller."""
    subprocess.Popen([sys.executable, "-m", "agentkit.update", name], cwd=config.REPO,
                     env=owner.unmarked(config.child_env()), stdin=subprocess.DEVNULL,
                     stdout=log, stderr=log, start_new_session=True)


def _seat_of(label):
    """The harness whose seat check that label is: `6h <harness>`, or `6h.<how> <harness>` where
    tests/smoke.sh tells one way to fail from another. "" for any other check's."""
    check, _, name = label.partition(" ")
    return name if check.split(".")[0] == "6h" else ""


def _spent_path(name):
    """Where `name`'s spent-window deadline lives under config.STATE."""
    return config.STATE / HARNESS_GATES / name / "spent_until"


def _spent_until(name):
    """When the window `name`'s seat check last found spent resets (`upgrade`), 0 for none."""
    text = _read_regular(_spent_path(name))
    return _parse_epoch(text or "") or 0


def _probe_model(cfg, name):
    """The model entry for a spent-window probe of `name`, or None where it has no `[check]`.

    Uses the manifest's `[check]` model and effort, or for a multi-provider harness
    (`[providers]`) its configured model so the probe asks the spent login rather than another
    provider's.
    """
    manifest = config.manifest(name)
    check = manifest.get("check")
    if not isinstance(check, dict) or any(
            not isinstance(check.get(k), str) or not check[k].strip()
            for k in ("model", "effort")) or check["model"] == config.DEFAULT_MODEL:
        return None
    block = check
    if manifest.get("providers"):
        defaults = cfg.get("defaults") if isinstance(cfg.get("defaults"), dict) else {}
        orch_name = defaults.get("orchestrator")
        names = dict.fromkeys([*([orch_name] if isinstance(orch_name, str) else ()),
                               *(defaults.get("workers") or ()),
                               *(defaults.get("reviewers") or ()),
                               *config.offered(cfg)])
        entries = config.model_entries(cfg)
        for model_name in names:
            if model_name in entries and entries[model_name].get("harness") == name:
                try:
                    chosen = config.model(cfg, model_name)
                except config.Error:
                    continue
                if all(isinstance(chosen.get(k), str) and chosen[k].strip()
                       for k in ("model", "effort", "provider")):
                    block = chosen
                    break
    entries = config.model_entries(cfg).values()
    previous = next((e for e in entries if e.get("harness") == name
                     and e.get("model") == block["model"]), None)
    previous = previous or next((e for e in entries if e.get("harness") == name), {})
    provider = block.get("provider") or previous.get("provider", name)
    return {"harness": name, "model": block["model"], "effort": block["effort"],
            "provider": provider}


def _probe_spent(name, now, log):
    """Ask one `[check]` turn on `name`'s installed release; return the next reset on a usage
    refusal, else 0 so the upgrade starts and the gate judges it."""
    from . import turns     # here, not at the top: turns imports this module
    try:
        cfg = config.load()
        entry = _probe_model(cfg, name)
        if entry is None:
            return 0
        provider = entry["provider"]
        accounts = config.accounts(cfg, provider)
        account = (config.DEFAULT_ACCOUNT if config.DEFAULT_ACCOUNT in accounts
                   else accounts[0] if accounts else None)
        providers = cfg.get("providers") if isinstance(cfg.get("providers"), dict) else {}
        models = cfg.get("models") if isinstance(cfg.get("models"), dict) else {}
        mine = {**cfg, "models": {**models, name: entry},
                "providers": {**providers,
                              provider: (providers[provider]
                                         if isinstance(providers.get(provider), dict)
                                         else {"mode": "subscription"})}}
        config.ensure_dirs()
        with tempfile.TemporaryDirectory(prefix=f"upgrade-probe-{name}-", dir=config.TMP,
                                         ignore_cleanup_errors=True) as tmp:
            workspace, out = Path(tmp, "workspace"), Path(tmp, "out")
            workspace.mkdir()
            out.mkdir()
            code, text, _, killed, _ = worker.turn(
                mine, name, "Reply OK.\n", workspace, out, role="executor-scratch",
                env={**config.account_env(account), "AGENTKIT_UNKEPT": "1"},
                limit=FETCH_CAP, log=log)
            if killed or turns.cannot_run(code, text, turns.tail(out / "stderr.log"), out, name):
                return 0
            said = turns.harness_said(out, text, name, failures_only=code == 0)
            if not turns.ran_dry(code, said, name, refusal=code == 0 and bool(said)):
                return 0
            reading = usage.account_reading(usage._cached_provider(provider), account)
            until = usage._refusal_mark(mine, provider, reading, turns.try_again_at(said, name),
                                        name, said, now)["exhausted_until"]
            return until if usage._format_clock(until) else now + usage.DRY_FOR
    except (config.Error, worker.LoginExpired, OSError, ValueError):
        return 0


def _waits_for_spent(name, installed, newest, until, log):
    """Whether `name`'s upgrade waits for its window to reset at `until` (0: none); said once."""
    said = config.STATE / f"upgrade-{name}-spent-held"
    if not until:
        _unlink(said)
        return False
    line = (f"{name} {_release(installed)} is behind {newest}: waits for its spent window "
            f"until {usage._format_clock(until)}")
    if _read_regular(said) != line:
        log(line)   # before the record: a log that fails hears it again at the next ask
        _write_state(said, line)
    return True


def keep_current(log, now=None):
    """The tick's half of keeping every harness on its latest release, in the background.

    Only the checkout this tick runs from does it, as with `go_live`, so a tick from a
    worktree -- a test's above all -- never upgrades this host's harnesses.  A harness this
    host has is asked its `[update] latest` at most once an hour; one behind the release two
    asks in a row found is upgraded by `background`, one at a time: a registry names a release
    before all its packages are there, so the ask that first finds one only records it.  A
    failed gate or install has put the harness back and said so; that release is started again
    once `RETRY_AFTER` has passed since its last start, and a newer one at the second ask that
    finds it.  Its second red in a row, gate or install, is handed back once until its
    gates pass, and the fresh gate's standing faults once (`fresh_standing`), retrying delivery
    on later ticks while no seat can receive it.  A checkout that is somebody's work
    (`left_as_is`) holds it, unstarted, until an ask finds it main again: its gates test that
    checkout, and refused a half-moved ~/agentkit, a red that reverted a harness for nothing it
    did.  A login its gates would not outlast (`_waits_for_login`) holds it the same way, till an
    ask finds it again with that login lasting: an installer takes what its channel holds then,
    which only such an ask has just read.  A seat check its gate found spent holds any release
    till that window resets (`_waits_for_spent`); once past it, the next ask probes that login
    with one `[check]` turn before starting anything, extending the hold on a usage refusal and
    starting the upgrade otherwise, its day up or not.
    """
    if agentkit_dir().resolve() != config.REPO:
        return
    said = said_path()
    try:
        result = json.loads(said.read_text())
        said.unlink()
    except (OSError, ValueError):
        result = None
    if isinstance(result, dict):
        name, lines = result.get("harness"), result.get("lines") or []
        log(f"WARN the background upgrade of {name} failed:" if result.get("code")
            else f"the background upgrade of {name}:")
        for line in lines:
            log(f"  {line}")
    held = one_at_a_time()
    if held is None:
        return
    with held:
        for check in sorted((config.STATE / HARNESS_GATES).glob("*")):
            episode = _handed(check)
            if episode and episode["reds"] >= 2:
                if _gate_hand_back(check, episode, log):
                    log(f"handed {check.name}'s failed harness upgrade back to fix")
        faults = config.STATE / FRESH_FAULTS
        if (record := _handed(faults)) and _gate_hand_back(faults, record, log):
            log("handed the fresh-install gate's standing faults back to fix")
    now = time.time() if now is None else now
    record = config.STATE / "harness-latest.json"
    try:
        asked = json.loads(record.read_text())
    except (OSError, ValueError):
        asked = {}
    asked = asked if isinstance(asked, dict) else {}
    for entry in asked.values():
        if isinstance(entry, dict):
            entry.pop("waits", None)    # a release a login held, as an older ak kept it: unread
    for harness in harnesses():
        name = harness["name"]
        entry = asked.get(name) if isinstance(asked.get(name), dict) else {}
        if (not harness["latest"] or not config.harness_binary(harness["version"][0])
                or now - entry.get("asked", 0) < ASK_EVERY):
            continue
        installed, newest = version(harness), latest(harness)
        # behind: both name a release, the installed one is the lower, and the last ask found it
        behind = bool(installed) and _downgrade(newest, installed) and entry.get("found") == newest
        until, started = _spent_until(name), usage._timestamp(entry.get("started")) or 0
        spent = _waits_for_spent(name, installed, newest,
                                 until if behind and until > now else 0, log)
        go = behind and not spent and (entry.get("tried") != newest or now - started >= RETRY_AFTER
                                       or started < until)
        held = go and left_as_is()
        waits = go and not held and _waits_for_login(
            "upgrade", f"{name}'s upgrade", margin("live") + margin("fresh"), log, now)
        if until and go and not (held or waits):
            if probed := _probe_spent(name, now, log):
                probed = float(f"{probed:.0f}")
                _write_state(_spent_path(name), f"{probed:.0f}")
                _waits_for_spent(name, installed, newest, probed, log)
                go = False
            elif (current := _spent_until(name)) > now:
                _waits_for_spent(name, installed, newest, current, log)
                go = False
            elif current == until:
                _unlink(_spent_path(name))
        asked[name] = {**entry, "asked": now, "found": newest,
                       **({"tried": newest, "started": now} if go and not (held or waits) else {})}
        record.write_text(json.dumps(asked))
        if waits:
            return
        if held:
            log(f"{name} {_release(installed)} is behind {newest}: upgraded once "
                f"{agentkit_dir()} is main as origin left it, not {held}: its gates test it")
        elif go:
            log(f"{name} {_release(installed)} is behind {newest}: upgrading it in the background")
            start(name)
            return


def main(argv):
    if command_help.show("update", argv):
        return 0
    dry_run = argv[:1] == ["--dry-run"]
    if argv and not (dry_run and len(argv) == 1):
        raise config.Error(f"usage: ak update [--dry-run]  (got {argv[0]!r})")
    config.ensure_dirs()
    alias = config.server_alias()
    if alias:
        # A client's seats and runs are its home's, and the gate needs the home's logins and
        # shared browser: here it can only fail, putting each upgrade back, or leaving it where
        # the updater installs only the latest release.  So no harness or gate is even read.
        say(f"update: harnesses: skipped: this machine is {machines.label(alias)}'s client; "
            "they are its owner's own")
        return self_plan() if dry_run else update_self()
    live = live_gate()
    plan = harnesses()
    if not plan:
        # with nothing to move, the gate would spend two hours of real model calls proving that
        # the box still is what it was, which is not an update and not a verification either
        raise config.Error("no configured harness says how it is upgraded; give one an "
                           "[update] version and upgrade command in its adapters/<name>.toml")
    before = {h["name"]: version(h) for h in plan}
    # A harness this host does not have is a skipped line, never a failed upgrade that holds the
    # others -- or agentkit itself -- back; the dry run still names it with the rest of the plan.
    # A binary whose version check fails is installed and broken, not absent, so it stays on the
    # trouble path.
    absent = [h["name"] for h in plan
              if not before[h["name"]] and not config.harness_binary(h["version"][0])]
    for name in absent:
        say(f"update: {name}: skipped: not installed here")

    if dry_run:
        for harness in plan:
            name = harness["name"]
            note = ("versioned reinstall available" if harness["revert"] else
                    "frozen installed release, not a reproducible versioned install; "
                    "cannot be reverted by its channel installer; "
                    "requires a complete local snapshot for rollback, checked before upgrading"
                    if harness_plugin(name).snapshots() else
                    f"cannot be reverted: {harness['cannot'] or 'it offers no versioned reinstall'}")
            print(f"{name} {before[name] or 'not installed'} ({note}): "
                  f"{shlex.join(harness['upgrade'])}")
        e2e = config.REPO / "tests" / "e2e-fresh.sh"
        print("update: dry run, nothing changed; each gate below says whether it would run")
        print(f"update: gate live: run (`bash {live}`)")
        fresh_why = fresh_unavailable()
        if fresh_why:
            print(f"update: gate fresh: skipped: {fresh_why}")
        else:
            print(f"update: gate fresh: run (`bash {e2e}`)")
        return self_plan()

    plan = [h for h in plan if h["name"] not in absent]
    before = {h["name"]: before[h["name"]] for h in plan}
    # With no harness here there is nothing to upgrade and nothing the gates could verify,
    # but the checkout below them still moves.  Where the checkout cannot move either,
    # nothing at all happened: that stays the exit-1 it always was, in the same words, and the
    # gate is not run.
    if not plan:
        say("update: no harness installed here; nothing to upgrade")
        why = self_unavailable()
        if why:
            print(f"update: agentkit: skipped: {why}")
            print("update: nothing was upgraded; the gate was not run", file=sys.stderr)
            return 1
        return update_self()
    # A harness upgraded under a working session changes what that session runs on with nobody
    # watching, so while one works no harness moves -- the menu's update item waits the same way,
    # and it is no failure -- and agentkit itself still does.
    working = working_sessions()
    if working:
        say(f"update: harnesses: skipped: {len(working)} sessions are working "
            f"({', '.join(working)}); try when they are done")
        update_self()
        return 0
    held = one_at_a_time()
    if held is None:
        say("update: harnesses: skipped: another upgrade is running; try when it is done")
        update_self()
        return 0
    with held:
        code = upgrade(plan, before)
    return code or update_self()


def live_gate():
    """tests/live.sh, the gate a harness upgrade passes before its fresh install; or the refusal.

    Not tests/smoke.sh: that is the landing suite's offline half, whose fake adapters stand in
    for every harness, and it passed at landing on this commit, so only host load can fail it --
    which twice put back a harness release for nothing it did.
    """
    live = config.REPO / "tests" / "live.sh"
    if not live.is_file():
        raise config.Error(f"no acceptance gate at {live}; an unverified upgrade is not one")
    return live


def upgrade(plan, before):
    """Upgrade `plan` from `before`, and put it back where a gate fails for it; the exit code.

    The one path `ak update` and the tick's background upgrade both take, so the snapshot,
    the gates and the revert are as strong whichever of them starts it.
    """
    # a move of ~/agentkit under way ends before anything here reads it; any later one waits
    # for this upgrade to end (update_agentkit)
    with moving(wait=True):
        pass
    live = live_gate()
    output = tempfile.NamedTemporaryFile(mode="w", prefix=f"update-{datetime.now():%Y%m%d-%H%M%S}-",
                                         suffix=".log", dir=config.TMP, delete=False)
    log_path = Path(output.name)
    upgraded, failed, missing = [], [], []
    with output as fh, retention.artifact(log_path, "update"), ExitStack() as stack:
        snapshot, attempted = None, False
        # npm keeps every release it ever downloaded, 66 of one harness by 25 Dec 2026: an
        # upgrade's downloads go with the upgrade
        cache = stack.enter_context(tempfile.TemporaryDirectory(prefix="update-npm-",
                                                                dir=config.TMP))
        plan = [{**harness, "env": {"npm_config_cache": cache, **harness["env"]}}
                for harness in plan]
        snapshots = stack.enter_context(ExitStack())    # renewed once a restore uses it up
        # the harness whose rollback is a local snapshot rather than a versioned reinstall
        snapshotted = next((h for h in plan if harness_plugin(h["name"]).snapshots()), None)
        try:
            name = snapshotted["name"] if snapshotted else ""
            if name and (before[name] or config.harness_binary(snapshotted["version"][0])):
                if not before[name]:
                    raise config.Error(f"installed {name} failed its pinned version check")
                snapshot = snapshots.enter_context(
                    harness_plugin(name).snapshot(snapshotted, before[name], version))
                say(f"update: {name} snapshot verified at {snapshot.path}")
                fh.write(f"{name} snapshot: {snapshot.path}\n")
                fh.flush()
        except config.Error as exc:
            print(f"update: {exc}; nothing was upgraded; the gate was not run", file=sys.stderr)
            return 1
        for harness in plan:
            name = harness["name"]
            if not before[name]:
                missing.append(name)
                say(f"update: {name} failed its version check; nothing to upgrade")
                continue
            note = ("" if harness is not snapshotted or snapshot is None
                    else f" (local rollback snapshot: {snapshot.path})")
            say(f"update: upgrading {name} from {before[name]}{note}")
            if harness is snapshotted:
                attempted = True
            with swapping(name):
                ok = step(harness["upgrade"], fh, harness["env"])
            if ok:
                upgraded.append(name)
            else:
                failed.append(name)
                say(f"update: WARN upgrading {name} failed; see {log_path}")
        after = {h["name"]: version(h) for h in plan}
        failed += [n for n in upgraded if not after[n]]
        # A channel that moved backwards is not an upgrade: whatever it installed goes back
        # before the gate sees a downgraded box, and the report keeps what was installed.
        downgraded = {harness["name"]: (_release(before[harness["name"]]),
                                        _release(after[harness["name"]]))
                      for harness in plan
                      if _downgrade(before[harness["name"]], after[harness["name"]])}
        for name, (old, now) in downgraded.items():
            say(f"update: {name}: kept: installed {old} is newer than the channel's {now}")
        if downgraded:
            revert([harness for harness in plan if harness["name"] in downgraded],
                   before, after, fh, say, snapshot, attempted)
            after = {h["name"]: version(h) for h in plan}
            failed += [name for name in downgraded if after[name] != before[name]]
        changed = moved(before, after)
        # Upgrading every one of them is the job.  An upgrade that never ran is not a success,
        # whatever the gate then says about the versions that are still sitting there -- so it
        # is named in the result line and it costs the exit code.
        trouble = {**{n: f"{n} could not be upgraded" for n in failed},
                   **{n: f"{n} failed its version check" for n in missing}}
        if trouble:
            # Nothing here is worth verifying: with one harness left behind, the gate would
            # either bless a box that is half new and half old, or -- when nothing ran at all --
            # spend two hours of real model calls proving that the box still is what it was.
            # So whatever moved goes back first, and the gate is not run.
            landed = revert(plan, before, after, fh, say, snapshot, attempted)
            if not upgraded:
                head = "nothing was upgraded"
            elif changed:
                head = (f"{', '.join(changed)}, and then undone where it could be: "
                        "a part of an upgrade is not one")
            else:
                head = f"{', '.join(upgraded)} did not move"
            print(f"update: {head} ({'; '.join(trouble.values())}); the gate was not run "
                  f"-- see {log_path}", file=sys.stderr)
            report(landed, sys.stderr)
            for harness in plan:    # one that installed fine counts no red: no gate judged it
                if harness["name"] in trouble:
                    harness_gate_result([harness], False, "", log_path, [trouble[harness["name"]]])
            return 1
        say(f"update: {', '.join(changed) if changed else 'no harness moved'}; "
            f"running {live.name}")
        # A red gate runs again on the release before: the checks that fail there too are
        # agentkit's own, never the harness's red, and the release the gate tested goes back in.
        # A moved harness's own seat check (`_seat_of`) is never excused that way or by a
        # skip, a spent window's or what this host lacks: the new release is kept only when it
        # passed.
        # The hand-back names only the checks the red is the harness's for: never ones failing
        # on the release before too, nor another gate's.
        seats = {name for name in before if before[name] != after[name]}
        red, titles, seat_red, spent_seat, outcome = "", [], set(), set(), {}
        for key in ("live", "fresh"):
            passed, failed, skipped, lines, outcome[key] = run_gate(key, fh)
            resets = _read_spent_until(fh) if key == "live" else {}
            unproven = {label for label in failed | skipped if _seat_of(label) in seats}
            if passed and not unproven:
                continue
            why = outcome[key]
            red = "live" if key == "live" else f"the fresh-install gate ({why})"
            landed = revert(plan, before, after, fh, say, snapshot, attempted)
            other = failed - unproven
            stuck = any(state == "cannot revert" for state, _ in landed.values())
            if not other or stuck:
                titles = (sorted(other) if other
                          else ([] if unproven and (passed or failed) else lines))
                seat_red = unproven
                if not stuck and (passed or failed):
                    spent_seat = (unproven - failed) & resets.keys()
                break
            own = ", ".join(sorted(failed))
            reverted = [h for h in plan if landed[h["name"]][0] == "reverted"]
            if reverted:    # with none, the box it failed on is the release before
                say(f"update: {red} failed {own}; running it on the release before")
                titles = sorted(other - run_gate(key, fh)[1])
                _unlink(_resets_path(fh))   # the release before's windows, not this one's
                if titles or unproven:
                    seat_red = unproven
                    spent_seat = (unproven - failed) & resets.keys()
                    break
                say(f"update: {red} failed {own} on the release before too: "
                    "agentkit's own checks; installing the release it tested again")
            outcome[key] = f"failed only agentkit's own checks ({own})"
            if key == "fresh":
                fresh_standing(failed, lines, log_path)
            ok = True
            for harness in reverted:
                name = harness["name"]
                if harness is snapshotted:
                    try:
                        snapshots.close()
                        snapshot = snapshots.enter_context(
                            harness_plugin(name).snapshot(harness, before[name], version))
                    except config.Error as exc:
                        say(f"update: {exc}")
                        snapshot, ok = None, False
                        break
                with swapping(name):
                    ok = step(harness["upgrade"], fh, harness["env"]) and ok
            again = {h["name"]: version(h) for h in plan}
            if not ok or again != after:
                red += (", and its release did not install again: "
                        f"{', '.join(moved(after, again)) or 'the reinstall failed'}")
                titles = []     # every check it failed was agentkit's; the red is the reinstall
                landed = revert(plan, before, again, fh, say, snapshot, attempted)
                break
            red = ""
        if not red:
            done = (f"{', '.join(changed)}, live {outcome['live']}" if changed
                    else f"every harness was already current, live {outcome['live']}")
            print(f"update: {done}, fresh-install gate {outcome['fresh']} ({log_path})")
            landed = kept(before, after)
            for name, (old, now) in downgraded.items():
                if after[name] == before[name]:
                    landed[name] = ("kept", f"installed {old} is newer than "
                                            f"the channel's {now}")
            report(landed, sys.stdout)
            if snapshot:
                snapshot.discard()
            harness_gate_result(plan, True, "", log_path)
            return 0
    labeled = sorted((set() if titles is lines else set(titles)) | seat_red)
    named = f" ({', '.join(labeled)})" if labeled else ""
    print(f"update: {red} FAILED after {', '.join(changed) if changed else 'no change'}"
          f"{named} -- see {log_path}", file=sys.stderr)
    report(landed, sys.stderr)
    for seat in seat_red & resets.keys():   # retried once that window resets (`keep_current`)
        _write_state(_spent_path(_seat_of(seat)), f"{resets[seat]:.0f}")
    # A moved harness's unproven seat check belongs only to that harness's notice, and one
    # skipped for a dated spent window waits instead of counting a red; ordinary gate
    # regressions still go to the whole plan as before.
    if seat_red:
        for harness in plan:
            mine = sorted(set(titles) | {label for label in seat_red - spent_seat
                                         if _seat_of(label) == harness["name"]})
            if mine:
                harness_gate_result([harness], False, red, log_path, mine)
    else:
        harness_gate_result(plan, False, red, log_path, titles)
    return 1


if __name__ == "__main__":
    name = sys.argv[1]
    agentkit = name in ("--agentkit", "--follow")
    # `start` and the menu's `update_first` start it unmarked: the mark is its own
    owner.mark("agentkit update" if agentkit else "harness update")
    if name == "--follow":
        sys.exit(follow_recorded())
    sys.exit(startup() if agentkit else background(name))
