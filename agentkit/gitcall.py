"""Git, gh and tool calls, and the checkouts they work in.

The run side's git, gh and tool calls go through here, with their stop handling: a tool
that times out or asks a question raises Stopped, never an empty answer.  Beside them,
what a run reads off a checkout -- the declared suite and rules, the front matter -- and what it
makes and cleans: worktrees, leftovers, sandboxes, the reviewer's copy and the probe checkouts.
The run's child environment, depth and logger live here too, as every leaf starts tools.
"""

import codecs
import errno
import fcntl
import hashlib
import io
import json
import os
import posixpath
import re
import shlex
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections import namedtuple
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from . import (config, guard, host, record as run_record, retention, review_space, sentences,
               suite_entry, task as taskfile, worker)


# what a test run or a build drops next to the work: no commit takes it and cleanup may remove it
JUNK = ("__pycache__/", "*.pyc", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/",
        "node_modules/", ".DS_Store")
# what git hides; being hidden is no leave to remove: an editor's recovery file can be the only
# copy of a draft
EXCLUDED = (*JUNK, "*.swp")


# what the suites leave inside the checkout when a test is killed mid-way: every sandbox
# tests/smoke.sh and the test_*.py files create there is named under this one prefix, which
# tests/test_leftover_staged_and_sandboxes.py holds every one of them to.  The leftover sweep
# never commits these and the loop removes them before the next turn, whatever the
# repository's .gitignore says.
SANDBOX_PREFIX = ".ak-test-"


TOOL_CAP = 120                  # seconds allowed for each git or gh attempt
LOCAL_CEILING = 3600            # the most `local_cap` gives a git asking no remote
# seconds a timed-out git or gh gets between SIGTERM and SIGKILL, a ceiling: on SIGTERM git
# removes its index and ref locks and exits at once, where SIGKILL leaves them for the next
# git to fail on ("File exists"); one that ignores SIGTERM is killed when this ends
TOOL_GRACE = 5


# the line a fetch prints for a ref another process holds: the ref moved under it, or git's
# lock on it is held -- not a ref no retry can write, such as a stale name in its way; see
# `fetch`.  `.*`, not `[^']*`: a ref name or a checkout path may hold an apostrophe
REF_LOCKED = re.compile(r"error: cannot lock ref '.*': (?:is at \w+ but expected \w+|"
                        r"Unable to create '.*': File exists\.)")


# what git and gh say when the prompt they wanted was refused; each is a stop, never a wait
PROMPTED = re.compile(r"terminal prompts disabled|could not read (?:Username|Password)|"
                      r"prompts (?:are )?disabled|askpass", re.I)


LIST_CAP = 500                  # files a scratch run's reviewer is shown before it is told the count



FRONT = re.compile(r"^---\n(|.*?\n)---", re.S)  # `---\n---` is a fence holding nothing


integration = ContextVar("integration", default=None)
reflog_action = ContextVar("reflog_action", default=None)
_RUN_CONTEXT = threading.local()  # job threads export their own depth and slot owner


class Stopped(config.Error):
    """A git or gh that ran out of time or was refused the prompt it wanted.

    Not the same as a tool that answered `no`: nothing was learned, so nothing can be decided
    on it, and the run keeps its work for the command that picks it up once the tool works again.
    """


class _FetchTimeout(Stopped):
    """Only a timeout can leave an earlier ref lock as the fetch's last answer."""


def tool_env():
    """What git and gh are given: this run's environment, with every prompt turned off and the
    seat's name dropped.

    A headless run has no terminal to answer on, so a credential prompt is not a question --
    it is a wait with nobody at the other end of it.

    ak's git and gh speak for no seat: a merge or a push ak runs is ak's own machinery, not a
    seat's hand, wherever it runs from (a background run, a seat's own `ak run merge`, a job).
    Dropping $AGENTKIT_SESSION keeps the tmux and gh shims' seatless premise true by construction
    -- they engage only on a seat's own by-hand call -- so ak's own merge is never refused.
    """
    env = {k: v for k, v in config.child_env().items() if k != config.SESSION_ENV}
    env.update(GIT_TERMINAL_PROMPT="0", GH_PROMPT_DISABLED="1")
    if action := reflog_action.get():
        env["GIT_REFLOG_ACTION"] = action
        n = int(env.get("GIT_CONFIG_COUNT") or 0)
        env[f"GIT_CONFIG_KEY_{n}"], env[f"GIT_CONFIG_VALUE_{n}"] = "core.logAllRefUpdates", "true"
        env["GIT_CONFIG_COUNT"] = str(n + 1)
    run_id = getattr(_RUN_CONTEXT, "state", {}).get("run_id")
    if run_id:
        # A git or gh the loop runs is the run's own: it carries the run's marker, so
        # detached or timeout-surviving descendants die with the run like any child.
        # An inherited marker already comes through child_env; this is the loop's own
        # context, which the loop never exports.
        env[worker.RUN_MARKER] = worker.run_marker(run_id) + getattr(_RUN_CONTEXT, "process_suffix", "")
    return integration_env(env)


def call_env(env=None):
    defaults = tool_env()
    check_integration(defaults)
    if env and (current := integration.get()) and env.get("GIT_DIR") == str(current.wt / ".git"):
        # Even our own pins (e.g. commit_leftovers) would redirect Git inside hooks.
        env = {k: v for k, v in env.items() if k not in (
            "GIT_DIR", "GIT_WORK_TREE", "GIT_NO_REPLACE_OBJECTS", "GIT_ALTERNATE_OBJECT_DIRECTORIES")}
    return {k: v for k, v in {**defaults, **(env or {})}.items() if v is not None}


# the git commands that merge file contents, and so read a merge driver (`merge_config`)
MERGES = ("merge", "merge-tree", "rebase")


def merge_config(git, cwd, env, timeout):
    """`env` with ak's own git config after any it carries, for a `git` (with its own options) that
    merges: `*.md` merges sentence by sentence (`sentences`).  Git reads one global attributes
    file, so ak's names the driver for `*.md` first and then holds the file this call's git
    would have read, as it reads now: every line of it, a `*.md` one included, decides as
    before, and a repository's own `.gitattributes` before that.  The lookup is part of the
    call, under its timeout.  A file named by a relative path, one ak cannot read, or a state
    it cannot write merges by git's line rule, as before."""
    driver = f"merge.{sentences.NAME}.driver"
    count = int(env.get("GIT_CONFIG_COUNT") or 0)
    if driver in (env.get(f"GIT_CONFIG_KEY_{n}") for n in range(count)):
        return env
    named = run_capped([*git, "config", "--path", "--get", "core.attributesFile"], cwd=cwd,
                       text=True, stdin=subprocess.DEVNULL, timeout=timeout, env=env)
    if named.returncode not in (0, 1):
        return env
    # unset, git reads $XDG_CONFIG_HOME/git/attributes, or $HOME/.config/git/attributes
    own = named.stdout.rstrip("\n") if named.returncode == 0 else os.path.join(
        env.get("XDG_CONFIG_HOME") or os.path.join(env.get("HOME", ""), ".config"), "git", "attributes")
    if not os.path.isabs(own):
        return env
    text = f"*.md merge={sentences.NAME}\n".encode()
    try:
        try:
            text += Path(own).read_bytes().removeprefix(codecs.BOM_UTF8)    # git skips it on line 1
        except FileNotFoundError:
            pass
        path = config.STATE / "merge-attributes" / hashlib.sha256(text).hexdigest()[:16]
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            fresh = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
            fresh.write_bytes(text)
            os.replace(fresh, path)
    except OSError:
        return env
    pairs = (("core.attributesFile", str(path)),
             (driver, f"{shlex.quote(sys.executable)} -I {shlex.quote(sentences.__file__)} %O %A %B %L"))
    for n, (key, value) in enumerate(pairs, count):
        env[f"GIT_CONFIG_KEY_{n}"], env[f"GIT_CONFIG_VALUE_{n}"] = key, value
    env["GIT_CONFIG_COUNT"] = str(count + len(pairs))
    return env


def run_capped(cmd, timeout, *, data=None, **popen):
    """subprocess.run's captured call, except that one stopped -- past `timeout`, or interrupted
    -- gets SIGTERM, and SIGKILL only after TOOL_GRACE.  Both go through the Popen holding the
    child, so neither reaches its pid once it is reaped."""
    popen.setdefault("stdout", subprocess.PIPE)
    with subprocess.Popen(cmd, stderr=subprocess.PIPE, **popen) as proc:
        try:
            out, err = proc.communicate(input=data, timeout=timeout)
        except BaseException:
            proc.terminate()
            try:
                proc.wait(TOOL_GRACE)
            except subprocess.TimeoutExpired:
                pass
            finally:
                proc.kill()     # also when a second interrupt cuts the grace short
            raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def local_cap():
    """Seconds a git that asks no remote gets before it counts as hung: TOOL_CAP times the host's
    load per core where that is over one, as a git waiting its turn for a core is not hung, and
    LOCAL_CEILING at most.  (12 Nov 2026: at 16 times its cores' load, seven runs stopped so.)"""
    return min(LOCAL_CEILING, round(TOOL_CAP * max(1, host.load_per_core())))


def tool_run(cmd, cwd=None, timeout=None, env=None, once=False, *, decode=None, before_retry=None,
             data=None):
    """(exit code, stdout, stderr) for every git and gh call this module makes, in `tool_env`
    as `env` changes it (None drops a variable), with `merge_config` for a git that merges.
    Pass `decode` to read stdout directly from bytes without newline translation.
    `data` supplies stdin, bytes with `decode`, text otherwise.

    Git's fetch, push and ls-remote, and gh get one timeout retry, unless `once`. Other calls
    stop so their callers can recover any unfinished checkout edits. The code is None on timeout;
    a refused prompt gets credential advice, no retry. The run's outcome names the next command.
    """
    # Repeating checkout edits can turn a timeout into an "already in progress" failure.
    start = 1
    while cmd[0] == "git" and start < len(cmd) and cmd[start].startswith("-"):
        start += 2 if cmd[start] in guard.GIT_VALUED else 1     # git's own options, `-C`, `-c`
    args = cmd[start:]
    remote = cmd[0] == "gh" or (cmd[0] == "git" and args and args[0] in ("fetch", "push", "ls-remote"))
    if timeout is None:
        timeout = TOOL_CAP if remote else local_cap()    # every other call asks no remote
    retry = remote and not once
    merges = cmd[0] == "git" and args and args[0] in MERGES
    text = {} if decode else {"encoding": "utf-8", "errors": "replace"}
    for attempt in range(2):
        try:
            call = call_env(env)
            if merges:
                current = integration.get()
                call = merge_config(cmd[:start], cwd, call, timeout)
                if integration.get() != current:
                    raise config.Error("Git checkout changed during attributes lookup")
            with moving_head(cmd[:start], args, call) if merges else nullcontext():
                proc = run_capped(cmd, timeout=timeout, cwd=None if cwd is None else str(cwd),
                                  stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
                                  data=data, env=call, **text)
            break
        except subprocess.TimeoutExpired:
            if attempt or not retry:
                tries = " on both attempts" if attempt else ""
                return None, "", shown(f"`{' '.join(cmd[:3])}` was killed after {timeout:g}s"
                                       f"{tries}: the remote did not answer")
            if run_id := (getattr(_RUN_CONTEXT, "state", None) or {}).get("run_id"):
                from . import turns     # turns imports this module
                turns.mark_wait(config.RUNS / run_id, 1, "remote retry")
            time.sleep(1)
            if before_retry is not None:
                before_retry()
    out = decode(proc.stdout) if decode else proc.stdout
    err = proc.stderr.decode(errors="replace") if decode else proc.stderr
    if proc.returncode != 0 and PROMPTED.search(
            (out.decode(errors="replace") if isinstance(out, bytes) else out) + err):
        err = (err.rstrip() + shown(f"\n`{' '.join(cmd[:3])}` asked for a credential it may not "
                                    "ask for: check `gh auth status` and the remote's credentials "
                                    "by hand"))
    return proc.returncode, out, err


def stopped(code, text):
    """Did this call stop rather than answer -- out of time, or refused its prompt?"""
    return code is None or (code != 0 and bool(PROMPTED.search(text)))


# ak's own temporary commits: identical trees and parents give every attempt the same commit.
STAMP = {"GIT_AUTHOR_NAME": "ak", "GIT_AUTHOR_EMAIL": "ak@localhost",
         "GIT_COMMITTER_NAME": "ak", "GIT_COMMITTER_EMAIL": "ak@localhost",
         "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"}


def git(repo, *args, check=True, env=None, decode=None, data=None):
    """The command's stdout, trimmed by default or exactly as `decode` reads it from bytes.

    `check=False` tolerates a git that said no, never one that never answered: a timeout, or a
    prompt it was refused, is not an empty result, and reading it as one is how a run loses the
    thing it was about to do.
    """
    code, out, err = tool_run(["git", "-C", str(repo), *args], env=env, decode=decode, data=data)
    halted = stopped(code, err)
    if (check or halted) and code != 0:
        raise (Stopped if halted else config.Error)(
            shown(f"git {' '.join(args)} failed in {repo}: {diagnostic(err.strip(), env, prompted=halted and code is not None)}"))
    return out if decode else trimmed(args, out)


def trimmed(args, out):
    """Keep names intact. A ref can end in Unicode whitespace and a -z listing can
    start with a space that distinguishes ` venv` from `venv`."""
    if args and args[0] == "symbolic-ref":
        return out.removesuffix("\n")
    return out if "-z" in args else out.strip()


def git_out(repo, *args, timeout=None, env=None, before_retry=None):
    """(exit code, output) -- for the steps whose failure is a result to report, not an exception.
    The output is git's stdout, with its stderr after it only when it failed: a diagnostic beside
    an answer is no part of it.

    A stop is never a result: a timeout, or a prompt it was refused, raises Stopped, so no
    caller can route it into conflict handling or read it as an ordinary non-zero exit.
    """
    extra = {"before_retry": before_retry} if before_retry is not None else {}
    code, out, err = tool_run(["git", "-C", str(repo), *args], timeout=timeout, env=env, **extra)
    if stopped(code, err):
        fetching = args[:1] == ("fetch",)
        detail = diagnostic((out + err).strip(), env, fetch=fetching, prompted=code is not None)
        problem = _FetchTimeout if fetching and code is None else Stopped
        raise problem(shown(f"git {' '.join(args)} stopped in {repo}: {detail}"))
    return code, trimmed(args, out if code == 0 else out + err)


def fetch_diagnostic(out, env=None):
    return diagnostic(out, env, fetch=True)


def diagnostic(out, env=None, *, fetch=False, prompted=False):
    """Git can echo inline settings in pieces. Hide the whole diagnostic only when
    reporting a failure, since ref lock and missing pull ref retries need the original."""
    if prompted and integration.get():
        return "check the Git settings (Git output hidden)"
    pr = hasattr(_RUN_CONTEXT, "pr_git")
    if not (pr or fetch or integration.get()):
        return out
    for name, value in {**tool_env(), **(env or {})}.items():
        if not value:
            continue
        key = os.fsencode(name)
        if pr and (key == b"GIT_REPLACE_REF_BASE"
                   or key in (b"GIT_CONFIG_GLOBAL", b"GIT_CONFIG_SYSTEM") and os.fsdecode(value) != os.devnull
                   or key in (b"GIT_CONFIG_NOSYSTEM", b"GIT_NO_REPLACE_OBJECTS")
                   and os.fsdecode(value) not in ("0", "1")):
            return "check the Git settings (Git output hidden)"
        if key == b"GIT_CONFIG_PARAMETERS" or (
                key == b"GIT_CONFIG_COUNT" and not re.fullmatch(rb"\s*[+-]?0+", os.fsencode(value))):
            return "check the inline Git settings (Git output hidden)"
    return out


def fetch(repo, *args, check=False, env=None, before_retry=None):
    """`git fetch` as `git_out` answers it; `check` raises on a failure as `git` does.

    Every run's worktree shares one repository's refs, so two runs fetching at once race for
    the same remote-tracking ref and the loser's fetch fails on git's ref lock.  That lock
    already put the two in order: the loser goes again at once, until it goes through or
    TOOL_CAP, counted from its first try, is spent (a timed-out call still gets one retry),
    so a passed run is never handed back over another run's fetch.  Any other ref it could
    not write fails the fetch at once as before.
    """
    deadline = time.monotonic() + TOOL_CAP
    extra = {"before_retry": before_retry} if before_retry is not None else {}
    code, out = git_out(repo, "fetch", *args, env=env, **extra)
    while code != 0 and time.monotonic() < deadline and ref_held(out):
        if before_retry is not None:
            before_retry()
        if (remaining := deadline - time.monotonic()) <= 0:
            break
        try:
            code, out = git_out(repo, "fetch", *args, timeout=remaining, env=env, **extra)
        except _FetchTimeout:
            if time.monotonic() < deadline:
                raise
            break           # the limit ran out mid-try: the lock it kept losing is the answer
    if check and code != 0:
        raise config.Error(f"git fetch {' '.join(args)} failed in {repo}: {fetch_diagnostic(out, env)}")
    return code, out


def ref_held(out):
    """Did this failed fetch fail only on refs another process holds?

    Every error it printed and every ref it rejected has to be one: a tag it would clobber
    or a stale name beside a lost race is a failure no retry clears.  A `-q` fetch prints no
    rejected ref, so no loop fetch is quiet.
    """
    failed = [line for line in out.splitlines()
              if line.startswith(("error:", "fatal:"))
              or line.strip().startswith("!") and not line.endswith("(unable to update local ref)")]
    return bool(failed) and all(REF_LOCKED.fullmatch(line) for line in failed)


# `git merge -s <name>` runs `git-merge-<name>` off PATH
STRATEGIES = config.REPO / "tools" / "merge"


def merge(wt, tip):
    """`git merge --no-edit tip` on the checked-out branch, as `git_out` answers it, with a
    clean merge's tree from `tip` as "ours" (`tools/merge/git-merge-target-first`): a
    union-merged file then reads the target's lines first, as a rebase onto it orders them.
    A merge that conflicts is git's own, as without it."""
    if git_out(wt, "merge-tree", "--write-tree", tip, "HEAD")[0]:
        return git_out(wt, "merge", "--no-edit", tip)
    path = os.pathsep.join((str(STRATEGIES), tool_env().get("PATH", os.defpath)))
    return git_out(wt, "merge", "--no-edit", "-s", "target-first", tip, env={"PATH": path})


# Even a detached rebase can move other branches when the caller sets rebase.updateRefs.
REBASE = ("rebase", "--no-update-refs")


def rebase(wt, tip):
    return git_out(wt, *REBASE, tip)


# What git keeps in a checkout's own git directory while each of these waits on its conflicts:
# a cherry-pick of several commits keeps the rest in `sequencer`, with no CHERRY_PICK_HEAD where
# `--no-commit` or local edits stopped it.
STOPS = {"rebase": ("rebase-merge", "rebase-apply"), "merge": ("MERGE_HEAD",),
         "cherry-pick": ("CHERRY_PICK_HEAD", "sequencer"), "revert": ("REVERT_HEAD",)}


def in_progress(wt, *hows):
    """Is a `git <how>` of `hows` still sitting in the worktree, unfinished?"""
    here = Path(os.path.realpath(wt))
    root = next((p for p in (here, *here.parents) if os.path.lexists(p / ".git")), here)
    own = own_git_dir(wt, project_env(root))
    return any((own / name).exists() for how in hows for name in STOPS[how])


def own_git_dir(wt, env):
    """The git directory `env` pins for `wt`, once git's own discovery from `wt` finds it too.
    Only discovery refuses a checkout of dubious ownership, whose config may run commands on
    any read, and a pinned `.git` that discovery skips (broken, or gone) for an enclosing
    checkout's is no checkout git would work on."""
    own = git_dir(wt, env={**env, "GIT_DIR": None})
    if git_dir(wt, env=env) != own:
        raise config.Error(f"git found a different checkout from {wt}")
    return own


def gh(cwd, *args, timeout=None, once=False):
    """(exit code, output); the code is None when the command ran out of time.  The output is
    gh's stdout, with its stderr after it only when it failed: a diagnostic beside an answer is
    no part of it.

    A run's call that fails while GitHub's own count says its API allowance is spent waits
    for the reset and asks again, for as long as GitHub says spent, so a checks wait, merge,
    PR read or review post finishes late instead of failing.  Said once per reset.  `once` is
    one attempt and nothing more, for a call whose failure only costs what it would have said.
    """
    said = None
    while True:
        code, out, err = tool_run(["gh", *args], cwd=cwd, timeout=timeout, once=once)
        reset = allowance_reset(cwd) if code and not once else None
        if reset is None:
            return code, (out if code == 0 else out + err).strip()
        from . import turns     # turns imports this module
        run_dir = config.RUNS / _RUN_CONTEXT.state["run_id"]
        if reset != said:
            logger(run_dir)(f"waiting for GitHub's API allowance until "
                            f"{datetime.fromtimestamp(reset, timezone.utc):%H:%M} UTC")
            said = reset
        # a reset that looks past while GitHub still counts it spent is a clock apart from
        # GitHub's, asked again after a floor rather than at once
        turns.run_wait(run_dir, max(ALLOWANCE_FLOOR, reset - time.time()))


ALLOWANCE_FLOOR = 60    # seconds a run waits before asking a spent allowance again


def allowance_reset(cwd):
    """When the spent GitHub API allowance comes back, the latest reset of `core` and `graphql`
    with none left, or None: not a run's call (the tick asks again next tick), none spent, or
    no count to read.

    Read off GitHub's own count, whose read spends none of it, never gh's words.
    Every gh command spends one or both, and which is not mapped: a failure of another cause
    while one is spent waits for its reset once, then fails as before.
    """
    if not getattr(_RUN_CONTEXT, "state", {}).get("run_id"):
        return None
    code, out, _err = tool_run(["gh", "api", "rate_limit"], cwd=cwd)
    try:
        counts = json.loads(out)["resources"]
        spent = [float(counts[name]["reset"]) for name in ("core", "graphql")
                 if counts[name]["remaining"] == 0]
    except (ValueError, KeyError, TypeError):
        return None
    return max(spent) if code == 0 and spent else None


WORKTREE_ENV = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE",
                "GIT_INDEX_FILE", "GIT_PREFIX")
CHECKOUT_ENV = (*WORKTREE_ENV, "GIT_CONFIG")
PROJECT_ADDOPTS = "AK_PROJECT_PYTEST_ADDOPTS_SHA256"


def addopts_digest(env):
    # A check may itself start ak (pieces, cheaper). Mark just the value the project
    # supplied, without copying a possibly private option into a second variable.
    if "PYTEST_ADDOPTS" in env:
        return hashlib.sha256(os.fsencode(env["PYTEST_ADDOPTS"])).hexdigest()


def set_addopts(env, project):
    """Replace the pytest options in `env` with those of the env file `project`, marked as its own."""
    for key in ("PYTEST_ADDOPTS", PROJECT_ADDOPTS):
        env.pop(key, None)
    if digest := addopts_digest(project):
        env.update({"PYTEST_ADDOPTS": project["PYTEST_ADDOPTS"], PROJECT_ADDOPTS: digest})


@contextmanager
def run_env(checkout=CHECKOUT_ENV):
    # Each run or landing pass owns its process. Let git discover each checkout from
    # its cwd and start with no pytest options, even below another project's run.
    keys = (*checkout, "PYTEST_ADDOPTS", PROJECT_ADDOPTS)
    saved = {key: os.environ.pop(key) for key in keys if key in os.environ}
    try:
        yield
    finally:
        for key in keys:
            if key in saved:
                os.environ[key] = saved[key]
            else:
                os.environ.pop(key, None)


def _worktree_env(repo):
    """Pin git to `repo`'s checkout while keeping caller config and object-store overrides."""
    # Keep ".." after a symlink for the filesystem to follow just as git -C does.
    return {**dict.fromkeys(WORKTREE_ENV), "GIT_DIR": str(Path(repo).absolute() / ".git")}


def reset_env(wt):
    # Pin both the commit read and the reset. Even the checkout's own core.worktree can point elsewhere.
    return {**_worktree_env(wt), "GIT_WORK_TREE": str(Path(wt).absolute())}


def project_env(repo):
    """What git's environment changes to work on the checkout at `repo` and nothing else, None
    for a variable it drops (`tool_run`).  GIT_DIR names the checkout's own `.git`, so git looks
    nowhere else: not in a parent directory's repository when that `.git` was moved away or is
    none (git fails instead), not where an inherited GIT_DIR points.  The other variables git
    keeps for one repository are dropped, as git drops them entering a submodule."""
    code, out, _err = tool_run(["git", "rev-parse", "--local-env-vars"])
    return {**dict.fromkeys([*LOCAL_ENV, *(out.split() if code == 0 else [])]),
            **_worktree_env(repo)}


# What `git rev-parse --local-env-vars` names, for a git that never answers: a kept
# GIT_OBJECT_DIRECTORY would write the checkout's commits into another repository's store.
# A newer git's answer adds to it.
LOCAL_ENV = ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS",
             "GIT_CONFIG_COUNT", "GIT_OBJECT_DIRECTORY", "GIT_GRAFT_FILE",
             "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_SHALLOW_FILE", *WORKTREE_ENV)
REDIRECTS = set(LOCAL_ENV) - {"GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_ALTERNATE_OBJECT_DIRECTORIES"}


def integration_env(env):
    """Let Git discover the checkout from each command's cwd, including a hook's own git -C."""
    if integration.get():
        for key in REDIRECTS:
            env.pop(key, None)
        env["GIT_NO_REPLACE_OBJECTS"] = "1"
    return env


def tracked_file(cwd, path, ref="HEAD"):
    """(mode, bytes) of the file `ref` has at `path`; ValueError: none there, or a link."""
    env = {k: v for k, v in {**os.environ, **_worktree_env(cwd)}.items() if v is not None}
    entry = subprocess.run(["git", "-C", str(cwd), "ls-tree", "-z", ref, "--", path],
                           capture_output=True, text=True, env=env).stdout
    info, _, name = entry.partition("\t")
    mode, _, blob = info.partition(" blob ")
    if name != posixpath.normpath(path) + "\0" or mode not in ("100644", "100755"):
        raise ValueError(f"{path} is not a file {ref} tracks")
    return int(mode[3:], 8), subprocess.run(["git", "-C", str(cwd), "cat-file", "blob", blob],
                                            capture_output=True, check=True, env=env).stdout


def agents_text(repo, ref, env=None):
    """The AGENTS.md committed at `ref` in `repo`, whole: its body (`agents_body`) is what each
    worker's prompt carries of its repository, and a seat's rulebook takes its project's numbers
    and text from one read of it, so no fetch between two reads can pair two revisions.

    Read from git, never a checkout's file: the rules are what was merged, not what one checkout
    holds or one piece of work is changing.  "" where there is none, where it is a link -- its
    text is a path, not rules (`rules_check` refuses one) -- or where it cannot be read.
    """
    if not repo or not ref:
        return ""
    env = base_env(repo) if env is None else env
    try:
        return _tracked_agents(repo, ref, env)
    except Exception:
        return ""


def _tracked_agents(repo, ref, env):
    """The regular AGENTS.md at ref, empty if absent. A failed read raises."""
    return _tracked_files(repo, ref, env, "AGENTS.md").get("AGENTS.md", "")


def _tracked_files(repo, ref, env, *paths, decode=None):
    """Regular files only. A fetch can move ref, so read the listed blobs directly."""
    entries = git(repo, "ls-tree", "-z", "--full-tree", ref, "--", *paths,
                  env={**env, **EXACT_PATHS})
    files = {}
    for entry in entries.split("\0"):
        meta, _, name = entry.partition("\t")
        if name in paths:
            mode, kind, oid = meta.split()
            if mode in ("100644", "100755") and kind == "blob":
                files[name] = git(repo, "cat-file", "blob", oid, env=env, decode=decode)
    return files


def agents_body(text):
    """An AGENTS.md's `text` with its front matter removed."""
    match = FRONT.match(text)
    return (text[match.end():] if match else text).strip()


def repo_rules(wt, ref):
    """The body of the repository's AGENTS.md at `ref` (`agents_text`), for every worker prompt.

    ak reads only its front matter itself, and a harness loads the body on its own terms
    (some never, some only beside no file of their own), so without this each brand
    worked to different rules.  Read at the base commit, never the checkout: the work
    under review cannot rewrite the rules it is judged by.
    """
    text = agents_body(agents_text(wt, ref))
    if not text:
        return ""
    return ("\n\n## Repository AGENTS.md\n"
            "The repository's own instructions, as on the base commit. Where they differ "
            f"from the rest of this prompt, the rest of this prompt wins.\n\n{text}\n")


def declared_suite(wt, target=None, *, ref=None, env=None):
    """The target's `tests:` suite at a pinned ref or its tracking branch, else the checkout's.

    A change cannot loosen its own landing checks; its line applies after it merges.  The
    branch is read by its exact ref: git's own lookup takes a tag named
    `origin/<target>` first, and one named `refs/remotes/origin/<target>` where it is missing.
    `env` changes git's environment (`tool_run`).
    """
    if not ref and target:
        ref = f"refs/remotes/origin/{target.removeprefix('origin/')}"
    if not ref:
        return declared(wt, "tests") or None
    return _suite_at(wt, ref, env, checkout=True) or None


def is_suite(cmd, suite):
    """Whether `cmd` is the declared `tests:` suite, edge whitespace aside.

    A command worded otherwise is a check even where it runs the same tests: its words cannot
    say what it runs, and the owner chose to leave that case (30 Nov 2026, "Leave it").
    """
    return bool(suite and suite.strip()) and cmd.strip() == suite.strip()


def with_suite(cmds, wt, target=None, *, landing=True, ref=None):
    """Task checks, plus the declared `tests:` suite as a `# once` line when landing.

    A repository names its full suite once, in AGENTS.md, rather than every task writing it
    into every round: it runs once at landing on the commit to be merged.  A task line matching
    it, edge whitespace aside, is that line, so it runs once, not twice.  A line already marked
    `# once` keeps today's meaning: only one identical to the suite is that line. Without
    landing that line runs nowhere, the branch's landing runs the suite, and every other line
    runs each round, its mark stripped: the owner, 28 Nov 2026, "Remove the special rule" that
    kept a run that does not land running the suite's line each round.
    """
    suite = declared_suite(wt, target, ref=ref)
    kept = []
    for cmd in cmds:
        bare, once = taskfile.split_once(cmd)
        if not (bare == suite if once else is_suite(bare, suite)):
            kept.append(cmd if landing else bare)
    return kept + [f"{suite}  # once"] if suite and landing else kept


def round_commands(cmds, wt, target, *, scratch, landing):
    """The done-when as a round runs it, in one reading for preflight, which counts its checks
    (`task.checks_refusal`), and the loop, which runs them: a scratch task's lines with their
    `# once` marks stripped; else the task's lines with the target's suite as the one `# once`
    line when landing, and every other line each round without a landing
    (`with_suite`, which reads `origin/<target>`'s `tests:` line, else the checkout's)."""
    if scratch:
        return [taskfile.split_once(cmd)[0] for cmd in cmds]
    return with_suite(cmds, wt, target, landing=landing)


def owner_name(url):
    """`owner/name`, lowercase, of a clone's URL or path: a GitHub slug, and a local origin's
    last two parts, without URL credentials, port, query or fragment."""
    text = url.strip()
    if scheme := re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*://", text):
        authority, _, path = re.split(r"[?#]", text[scheme.end():], maxsplit=1)[0].partition("/")
        hostport = authority.rpartition("@")[2]
        host = (hostport[1:].partition("]")[0] if hostport.startswith("[")
                else hostport.partition(":")[0])
    elif scp := re.fullmatch(r"(?:[^/]+@)?(\[[^\]]+\]|[^:/]+):(?!//)(.*)", text):
        host, path = scp[1].strip("[]"), scp[2]
    else:
        host, path = "", text
    parts = [part for part in path.rstrip("/").removesuffix(".git").split("/") if part]
    if host:
        parts = [host, *parts]
    return "/".join(parts[-2:]).lower()


def slugify(title):
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].strip("-")
    return slug or "task"


def repo_line(meta, task_path):
    """The path a task's `repo:` names, `~` expanded, or None when it names none.

    `~name` for a user this host has no home for cannot be expanded, and pathlib says so with a
    RuntimeError nothing up the stack expects: it is the task's own error, named here.
    """
    named = meta.get("repo") or ""
    if named.lower() in ("", "none"):
        return None
    try:
        return Path(named).expanduser()
    except RuntimeError:
        raise config.Error(f"{task_path}: repo {named} names a home directory this host "
                           "does not have") from None


# Caller config and replacement-object controls name no repository, so pinned reads keep them.
CALLER_CONTROLS = ("GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
                   "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE")
GIT_CONTROLS = (*CALLER_CONTROLS, "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM")
GIT_INDEX = re.compile(r"GIT_CONFIG_(KEY|VALUE)_(0|[1-9][0-9]*)")
PR_GIT_FIELD = "pr_git_fingerprint"
# Like os.environ, shared by the lander's checks and its thread waking parked runs.
_CALLER_LOCK = threading.Lock()
_CALLER_DEPTH = 0
_CALLER = None


def git_controls(env):
    return {key: value for key, value in env.items()
            if key in GIT_CONTROLS or GIT_INDEX.fullmatch(key)}


def set_git_controls(env, controls):
    for key in git_controls(env).keys() - controls.keys():
        env.pop(key, None)
    env.update(controls)


def controls_fingerprint(controls):
    """Empty marker for no caller Git controls, or a digest keeping their values off disk."""
    controls = git_controls(controls)
    if not controls:
        return ""
    digest = hashlib.sha256()
    for key, value in sorted(controls.items()):
        for part in (os.fsencode(key), os.fsencode(value)):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
    return digest.hexdigest()


def _compact_git_pairs(env, count):
    # Visit the supplied entries, even for a sparse, very large count.
    indexed = {"KEY": {}, "VALUE": {}}
    for name in list(env):
        if index := GIT_INDEX.fullmatch(name):
            value = env.pop(name)
            if len(index[2]) <= 10 and (i := int(index[2])) < count:
                indexed[index[1]][i] = value
    keys, values = indexed["KEY"], indexed["VALUE"]
    pairs = sorted(keys.keys() & values.keys())
    env["GIT_CONFIG_COUNT"] = str(len(pairs))
    for n, i in enumerate(pairs):
        env[f"GIT_CONFIG_KEY_{n}"] = keys[i]
        env[f"GIT_CONFIG_VALUE_{n}"] = values[i]


def apply_pr_env(target, caller, project=()):
    """Overlay `project` onto `caller` Git controls in `target`, compacting sparse pairs."""
    # Either half of a pair may come from the caller. Always start from the original
    # indices: after closing a gap, VALUE_0 might have belonged to KEY_1.
    env = dict(caller)
    env.update(project)
    # Leave invalid counts for Git to diagnose.
    match = re.fullmatch(r"\s*\+?0*([0-9]{1,10})", env.get("GIT_CONFIG_COUNT", ""), re.ASCII)
    if match and (count := int(match[1])) <= 2147483647:
        _compact_git_pairs(env, count)
    set_git_controls(target, env)


def match_pr_controls(state):
    """Caller Git controls for PR cleanup, or None for ordinary work and legacy PR records."""
    if not state.get("review_pr") or PR_GIT_FIELD not in state:
        return None
    marker = state[PR_GIT_FIELD]
    if marker == "":
        return {}
    with preserve_caller_controls() as caller:
        if isinstance(marker, str) and controls_fingerprint(caller) == marker:
            return caller
    raise config.Error("caller Git settings do not match the review")


def handoff_env():
    """Fresh child_env with the enclosing operation's original caller Git controls."""
    env = config.child_env()
    with _CALLER_LOCK:
        caller = _CALLER
    if caller is not None:
        set_git_controls(env, config.child_env_from(caller))
    return env


@contextmanager
def preserve_caller_controls():
    """Snapshot caller Git controls before any project overlay and restore them on exit."""
    global _CALLER, _CALLER_DEPTH
    with _CALLER_LOCK:
        if _CALLER_DEPTH == 0:
            _CALLER = git_controls(os.environ)
        _CALLER_DEPTH += 1
        caller = dict(_CALLER)
    try:
        yield caller
    finally:
        with _CALLER_LOCK:
            _CALLER_DEPTH -= 1
            if _CALLER_DEPTH == 0:
                set_git_controls(os.environ, _CALLER)
                _CALLER = None


def base_env(repo):
    """Pin the checkout while keeping caller URL rewrites and replacement-object controls."""
    return {name: value for name, value in project_env(repo).items()
            if name not in CALLER_CONTROLS}


def default_base(repo, log):
    """The default as `origin/<branch>`, or the current branch when there is no remote default."""
    return default_branch(repo, log)[0]


def branch_name(ref):
    """Strip one namespace so `refs/heads/origin/main` keeps its full name `origin/main`."""
    return re.sub(r"^(refs/heads/|(?:refs/remotes/)?origin/)", "", ref)


def current_branch(repo, env):
    return branch_name(head_branch(repo, env=env)) or "HEAD"


def default_branch(repo, log):
    """(Base name, exact ref). Git's --short changes the name when a tag looks like the branch."""
    env = base_env(repo)
    for attempt in (1, 2):
        head = git(repo, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD",
                   check=False, env=env)
        if head.startswith("refs/remotes/origin/"):
            return head.removeprefix("refs/remotes/"), head
        if attempt == 1:
            # a clone made before origin had a HEAD, or a remote added by hand: ask origin once
            git(repo, "remote", "set-head", "origin", "--auto", check=False, env=env)
    current = head_branch(repo, env=env) or "HEAD"
    name = branch_name(current)
    log(f"WARN {repo} has no origin/HEAD; basing this run on the current branch {name}")
    return name, current


def origin_default(repo):
    """The branch origin calls default now, as origin answers: unlike `default_base`, never a
    tracking ref missing or left behind when origin's default moved, nor the current branch."""
    ref = git(repo, "ls-remote", "--symref", "origin", "HEAD").partition("\t")[0]
    if not ref.startswith("ref: refs/heads/"):
        raise config.Error(f"origin names no default branch for {repo}")
    return ref.removeprefix("ref: refs/heads/")


def upstream_tip(repo, upstream, *, check=True, env=None):
    """Exact commit at `upstream`'s remote-tracking ref, never a same-named tag."""
    return ref_tip(repo, f"refs/remotes/{upstream}", check=check, env=env)


def ref_tip(repo, ref, *, check=True, env=None):
    oid = git(repo, "show-ref", "--verify", "--hash", ref, check=check, env=env)
    if not oid:
        return ""
    return git(repo, "rev-parse", "--verify", f"{oid}^{{commit}}", check=check, env=env)


def base_tip(repo, spelling, *, local_fallback=False, check=True, env=None):
    """Resolve literal branch names exactly, leaving revision expressions to Git."""
    ref = f"refs/remotes/{spelling}" if spelling.startswith("origin/") else spelling
    if local_fallback and not ref.startswith("refs/"):
        local = f"refs/heads/{spelling}"
        tip = ref_tip(repo, local, check=False, env=env)
        if tip and not (len(spelling) == len(tip) and re.fullmatch("[0-9a-fA-F]+", spelling)):
            # With ambiguity warnings on, Git prints no symbolic name for a tag and branch
            # pair. Let Git distinguish that pair from a qualified revision like tags/v1.
            chosen = git(repo, "-c", "core.warnAmbiguousRefs=false", "rev-parse", "--verify",
                         "--symbolic-full-name", "--end-of-options", spelling, check=False, env=env)
            if chosen in (local, f"refs/tags/{spelling}"):
                return tip
    if (not ref.startswith(("refs/remotes/origin/", "refs/heads/"))
            or git_out(repo, "check-ref-format", ref, env=env)[0]):
        return git(repo, "rev-parse", "--verify", f"{spelling}^{{commit}}", check=check, env=env)
    # Only a run's short base can also name a local branch literally called origin/b.
    if local_fallback and spelling.startswith("origin/"):
        return (upstream_tip(repo, spelling, check=False, env=env)
                or ref_tip(repo, f"refs/heads/{spelling}", check=check, env=env))
    return ref_tip(repo, ref, check=check, env=env)


def _listing(wt, *args, check=False, env=None):
    """A `-z` path listing, every byte kept. Under `check`, a non-zero exit or stderr diagnostic
    fails so a partial listing (such as an unreadable directory or failing filter on exit 0)
    never passes as complete, while trace variables are silenced for this read only."""
    call_env = env
    if check:
        call_env = {**(env or {}),
                    **{k: None for k in (*tool_env(), *(env or ())) if k.startswith("GIT_TRACE")},
                    "GIT_TRACE2": "0", "GIT_TRACE2_PERF": "0", "GIT_TRACE2_EVENT": "0"}
    code, out, err = tool_run(["git", "-C", str(wt), *args], env=call_env, decode=probe_decode)
    halted = stopped(code, err)
    if halted or (check and (code != 0 or err.strip())):
        raise (Stopped if halted else config.Error)(
            shown(f"git {' '.join(args)} failed in {wt}: {err.strip() or f'exit {code}'}"))
    return trimmed(args, out)


def dirty_paths(wt, env=None, check=False, *, rev="HEAD"):
    """Every uncommitted path: tracked edits (staged or not) and untracked files, no ignored ones.

    Two plumbing calls rather than `status --porcelain`, whose output would have to be
    un-quoted and split off its status column; `-z` hands back the raw paths, and every byte
    is kept: a Mac's `Icon\\r` read as `Icon\\n` is another file. `--no-renames` keeps both
    paths so a selected commit takes a rename's deletion too. `env` is the
    reader's: an index of its own (`GIT_INDEX_FILE`) for a checkout another process works in,
    whose own index is then neither locked nor rewritten. `check` raises on a listing git
    could not finish, as `git` does, for a caller that must not read part of one as all of it.
    """
    # The parent records only the gitlink. Build output inside a submodule must not mark
    # that link as a gate artifact and hide a later change to its commit.
    tracked = _diff_paths(wt, rev, check=check, env=env, ignore_submodules="dirty")
    return tracked + _untracked_paths(wt, env, check)


def _untracked_paths(wt, env, check):
    untracked = _listing(wt, "ls-files", "--others", "--exclude-standard", "-z",
                         check=check, env=env)
    return [p for p in untracked.split("\0") if p]


def nested_holds(entry, paths):
    """Whether `entry` is a nested repository, which `dirty_paths` lists whole as `<dir>/`,
    holding any of `paths`: Git names the directory and no longer the paths inside it."""
    return entry.endswith("/") and any(path.startswith(entry) for path in paths)


class AmbiguousArtifact(config.Error):
    """An old gate receipt cannot distinguish a draft from generated output."""


def _legacy_name(raw):
    return raw.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")


def _sensitive(name):
    return "\n" in name or "\ufffd" in name


def _artifact_names(labels):
    # Git never lists a leading ./, so it vouches for an exact name even where a
    # text read could have produced the same label from different bytes.
    exact, ambiguous = {}, set()
    for label in labels:
        raw = label.encode("utf-8", "surrogateescape")
        if not label.startswith("./") and _sensitive(label) and label == _legacy_name(raw):
            ambiguous.add(label)
        else:
            exact[label] = probe_decode(raw.removeprefix(b"./"))
    return exact, ambiguous


def update_artifacts(labels, before, after):
    # A nested repository over a draft is the executor's, however new its listing
    # or old its label. Only known output can be ruled out as a draft.
    exact, ambiguous = _artifact_names(labels)
    drafts = before.difference(exact.values())
    if ambiguous:
        drafts.update(p for p in before if _legacy_name(os.fsencode(p)) in ambiguous)
    labels.difference_update(label for label, p in exact.items() if nested_holds(p, drafts))
    for path in after - before:
        if not nested_holds(path, drafts):
            name = os.fsencode(path).decode("utf-8", "surrogateescape")
            labels.add("./" + name if _sensitive(name) else name)


def artifact_paths(labels, *listings):
    """Exact gate output in Git's current spelling. A match for an older text
    receipt is unsafe even if only one candidate remains or a later gate marked it."""
    exact, ambiguous = _artifact_names(labels)
    if ambiguous:
        for paths in listings:
            for path in paths:
                if _legacy_name(os.fsencode(path)) in ambiguous:
                    raise AmbiguousArtifact(f"ambiguous done-when output for {shown(path)}")
    return set(exact.values())


def head_branch(wt, *, env=None):
    """The checked-out branch's full ref, or `""` when detached.

    `symbolic-ref --quiet` exits 0 at a symbolic ref, 1 with no output when detached, and
    another code when Git could not read HEAD: a failed read never reads as detached.
    """
    args = ("symbolic-ref", "--quiet", "HEAD")
    code, out, err = tool_run(["git", "-C", str(wt), *args], env=env)
    branch = trimmed(args, out)
    halted = stopped(code, err)
    if halted or code not in (0, 1) or (code == 0) != bool(branch):
        raise (Stopped if halted else config.Error)(
            f"git {' '.join(args)} failed in {wt}: {err.strip() or f'exit {code}'}")
    return branch


def checkout_state(wt, *, env=None):
    """The checked commit, branch (`""` when detached) and dirty paths before any checkout edit."""
    head = git(wt, "rev-parse", "--verify", "HEAD^{commit}", env=env)
    branch = head_branch(wt, env=env)
    before = set(dirty_paths(wt, env=env, check=True))
    return head, branch, before


def reset_checkout(wt, head, before):
    """Discard tracked changes and only paths created since the checkout was recorded."""
    git(wt, "reset", "--quiet", "--hard", head, "--")
    # `-ff` takes a nested Git repository a check or proof left behind too, unless it holds
    # a path `before` named.
    new = sorted(p for p in set(dirty_paths(wt, check=True)) - before if not nested_holds(p, before))
    if new:
        git(wt, "clean", "--quiet", "-ffd", "--", *(f":(literal){p}" for p in new))


def writable_review_dirs(path, log):
    """Git does not record directory modes; the private copy must remain removable."""
    path = Path(path)
    if path.is_symlink():
        return
    try:
        mode = path.stat().st_mode
        if mode & 0o700 != 0o700:
            path.chmod(mode | 0o700)
            log(f"WARN made reviewer directory writable for cleanup: {path}")
        with os.scandir(path) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    writable_review_dirs(entry.path, log)
    except FileNotFoundError:
        pass
    except OSError as exc:
        log(f"WARN skipped {path} during reviewer cleanup: {exc}")


def base_rules(checkout, names, commit):
    """Put each of `names` in the reviewer's private `checkout` as `commit` holds it, whatever stands
    there, and return those that then differ from HEAD's, the branch's own.  A link stays out, and
    so does what a name reaches through one: it leads to the branch's files."""
    env = _worktree_env(checkout)
    def held(ref, path):
        listed = git(checkout, "ls-tree", "-r", "-z", ref, "--", path, env=env, decode=os.fsdecode)
        return [entry for entry in listed.split("\0") if entry]
    differing = []
    for name in names:
        # A link on the way to it goes itself: what lies past it may be outside the copy.
        place = next((str(parent) for parent in reversed(Path(name).parents)
                      if (checkout / parent).is_symlink()), name)
        target = checkout / place
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        elif os.path.lexists(target):
            target.unlink()
        rules = held(commit, name)
        if rules:
            git(checkout, "restore", f"--source={commit}", "--worktree", "--", f":(literal){name}",
                env=env)
        files = [entry for entry in rules if not entry.startswith("120000 ")]
        for link in set(rules).difference(files):
            (checkout / link.partition("\t")[2]).unlink()
        if held("HEAD", place) != files:
            differing.append(place)
    return differing


def _review_git_inputs(wt, env):
    """Git inputs that size a private review copy, excluding borrowed objects and other worktrees."""
    common = common_dir(wt, env=env)
    index = _git_dir(wt, "--path-format=absolute", "--git-path", "index", env=env)
    read_env = {**env, **LOCAL_OBJECTS}

    def read(*args):
        code, out, err = tool_run(["git", "-C", str(wt), *args], env=read_env, decode=bytes)
        if stopped(code, err):
            raise Stopped(shown(f"git {' '.join(args)} stopped in {wt}: {diagnostic(err.strip(), read_env)}"))
        return out if code == 0 else None

    index_listing = read("ls-files", "-z")
    refs_listing = read("for-each-ref", "--format=%(objectname) %(refname)")
    oid_hex = len(refs_listing.partition(b" ")[0]) if refs_listing else 0
    if oid_hex in (40, 64):
        oid_bytes = oid_hex // 2
    else:
        oid_bytes = 32 if git(wt, "rev-parse", "--show-object-format", check=False, env=env) == "sha256" else 20
    return review_space.GitInputs(
        index=index,
        index_listing=index_listing or b"",
        refs_listing=refs_listing,
        packed_refs=common / "packed-refs",
        oid_bytes=oid_bytes,
        exclude=common / "info" / "exclude",
        alternates=common / "objects" / "info" / "alternates",
        dirty=_snapshot_paths(wt, read_env),
        staged=read("diff-index", "--cached", "--name-only", "-z", "--ignore-submodules=dirty", "HEAD",
                    "--"),
    )


def _snapshot_paths(wt, env):
    """Every path, as bytes, the copy's first snapshot can store anew, or None where Git can't tell:
    that snapshot starts from HEAD, so an index flag that hides an edit here hides nothing there."""
    env = {**env, "GIT_OPTIONAL_LOCKS": "0"}
    # The copy lacks this repository's own config, so a file ignored only through it is added there.
    scope = git(wt, "config", "--show-scope", "--get", "core.excludesFile", check=False, env=env)
    if scope.startswith(("local\t", "worktree\t")):
        return None
    try:
        # Not `dirty_paths`: its `git diff` rewrites the source's index even with optional locks off.
        listed = _listing(wt, "-c", "advice.sparseIndexExpanded=false", "status", "--porcelain", "-z",
                          "--no-renames", "--untracked-files=all", "--ignore-submodules=dirty",
                          check=True, env=env)
        paths = [entry[3:] for entry in listed.split("\0") if entry]
        paths += [path for tag, _, path in index_entries(wt, env) if tag.islower() or tag == "S"]
    except Stopped:
        raise
    except config.Error:    # an unreadable directory, say, which the copy skips with a warning
        return None
    return {os.fsencode(path) for path in paths}


@contextmanager
def _review_index(out_dir):
    """Keep disposable indexes collectible if the reviewer dies before its cleanup runs."""
    run = run_record.containing_run(Path(out_dir).parent.resolve())
    with (run_record.scratch(run) if run else tempfile.TemporaryDirectory()) as tmp:
        yield Path(tmp) / "index"


@contextmanager
def reviewer_checkout(wt, out_dir, log, prepare=lambda _checkout: None, *, log_allocation=False):
    """Keep the reviewer's files and refs apart from the suite running in the task checkout.
    `prepare` changes the private copy before its first look, so nothing it does there reads as
    the reviewer's edit; a plain workspace is no copy and is never prepared."""
    wt = Path(wt).resolve()
    # Keep caller global/CLI config and object stores, but ignore GIT_CONFIG targeting another repo.
    source_env = {**_worktree_env(wt), "GIT_CONFIG": None}
    # Only the root is inside a worktree with no directories to climb.
    if git(wt, "rev-parse", "--is-inside-work-tree", "--show-cdup", check=False,
           env=source_env) != "true":
        # Role-only callers can use a plain workspace inside some other repository.
        yield wt
        return
    checkout = Path(out_dir).parent / "review-checkout"
    checkout.parent.mkdir(parents=True, exist_ok=True)
    allocated = 0 if log_allocation else None

    def measure(target):
        nonlocal allocated
        if allocated is None:
            return
        try:
            info = target.lstat()
            if stat.S_ISREG(info.st_mode):
                allocated += info.st_blocks * 512
        except (OSError, AttributeError, TypeError):
            allocated = None

    @contextmanager
    def inputs(source):
        with os.scandir(source) as entries:
            if source == wt:
                entries = (entry for entry in entries
                           if entry.name != ".git" and not entry.name.startswith(SANDBOX_PREFIX))
            yield entries

    def copy_files(source, destination):
        destination.mkdir(exist_ok=True)
        with inputs(source) as entries:
            for entry in entries:
                target = destination / entry.name
                try:
                    if entry.is_dir(follow_symlinks=False):
                        copy_files(Path(entry.path), target)
                    elif entry.is_file(follow_symlinks=False) or entry.is_symlink():
                        try:
                            shutil.copy2(entry.path, target, follow_symlinks=False)
                        except OSError:
                            # Remove any partial bytes written before copy2 failed; retry once
                            # on a transient unlink error and never swallow a leftover partial file.
                            for attempt in range(2):
                                try:
                                    target.unlink(missing_ok=True)
                                    break
                                except OSError as exc:
                                    if exc.errno in (errno.ENAMETOOLONG, errno.ENOTDIR):
                                        break
                                    if attempt:
                                        raise config.Error(
                                            f"could not remove partial review file {target}: {exc}"
                                        ) from exc
                            raise
                        measure(target)
                    else:
                        log(f"WARN skipped {entry.path} in review checkout: not a regular file or link")
                except FileNotFoundError:
                    # The live suite can remove listed files or directories before copying.
                    pass
                except OSError as exc:
                    from .gc import SPACE_ERRNOS     # gc imports gitcall
                    # The destination ran out of room. Even tracked inputs can be missing.
                    if exc.errno in SPACE_ERRNOS:
                        raise config.Error(f"could not copy {entry.path} for review: {exc}") from exc
                    log(f"WARN skipped {entry.path} in review checkout: {exc}")

    def remove_checkout():
        if checkout.exists():
            writable_review_dirs(checkout, log)
            shutil.rmtree(checkout)

    def make_copy():
        copy_env = {**_worktree_env(checkout), "GIT_CONFIG": None}
        # A mirror keeps the source's base refs but owns its refs and index; a linked
        # worktree would still let a reviewer move the task branch through shared refs.
        clone_borrowing(wt, checkout / ".git", "--mirror", env=source_env)
        # Keep the copied refs without a mirror push destination back into the source.
        git(checkout, "config", "--local", "--remove-section", "remote.origin", env=copy_env)
        git(checkout, "config", "--local", "core.bare", "false", env=copy_env)
        # A mirror copies origin/HEAD as a commit; it names the default branch here as there.
        if default := git(wt, "symbolic-ref", "-q", "refs/remotes/origin/HEAD", check=False,
                          env=source_env):
            git(checkout, "symbolic-ref", "refs/remotes/origin/HEAD", default, env=copy_env)
        # A disposable index keeps write-tree from touching the source, but also hides its lock.
        source = _git_dir(wt, "--path-format=absolute", "--git-path", "index", env=source_env)
        lock = source.with_suffix(".lock")
        if os.path.lexists(lock):
            raise config.Error(shown(f"cannot start review while the Git index is locked: {lock}"))
        with _review_index(out_dir) as index:
            with suppress(FileNotFoundError):
                shutil.copyfile(source, index)
            # The source can be read-only: the staged tree goes where the copy keeps its objects.
            # Git still runs in the source, where a split index has its shared half.
            objects = _git_dir(checkout, "--path-format=absolute", "--git-path", "objects", env=copy_env)
            tree = git(wt, "write-tree", env={**source_env, "GIT_INDEX_FILE": str(index),
                                              "GIT_OBJECT_DIRECTORY": str(objects)})
        git(checkout, "read-tree", tree, env=copy_env)
        copy_files(wt, checkout)
        for key in ("user.name", "user.email"):
            value = git(wt, "config", "--get", key, check=False, env=source_env)
            if value:
                git(checkout, "config", "--local", key, value, env=copy_env)
        exclude = common_dir(wt, env=source_env) / "info/exclude"
        if exclude.is_file():
            (checkout / ".git/info").mkdir(exist_ok=True)
            shutil.copyfile(exclude, checkout / ".git/info/exclude")

    remove_checkout()
    try:
        with ExitStack() as review:
            # Preparing and the first snapshot write to the copy too; the review itself holds no room.
            with review_space.for_copy(wt, checkout.parent, inputs, log,
                                       git=lambda: _review_git_inputs(wt, source_env)):
                make_copy()
                if log_allocation:
                    size = "allocation unknown" if allocated is None else f"{allocated} bytes allocated"
                    with suppress(OSError):     # The copy is complete even if its measurement cannot be logged.
                        log(f"review inputs: {size}")
                prepare(checkout)
                review.enter_context(reviewer_changes(checkout, out_dir, log))
            yield checkout
    finally:
        remove_checkout()


FIRST_LOOK = ".git/first-look"      # the index of a reviewer's copy as its turn began


def reviewer_edits(wt):
    """The `dirty_paths` of a reviewer's copy against its first look, none where none was kept.
    What git ignores is no edit: tests write such files, as 21 of 34 kept copies of one app show
    (Jan 2027), and a reviewer runs tests."""
    first = Path(wt, FIRST_LOOK).absolute()
    if not first.exists():
        return []
    env = {**_worktree_env(wt), "GIT_INDEX_FILE": str(first)}
    # The box can hide the borrowed objects a tree diff needs. Compare index entries instead:
    # add applies Git's line endings even when restore changed a file's size.
    with tempfile.TemporaryDirectory(dir=first.parent) as tmp:
        index = shutil.copyfile(first, Path(tmp) / "index")
        current = {**env, "GIT_INDEX_FILE": str(index)}
        git(wt, "-c", "core.ignoreStat=false", "add", "-u", env=current)
        now = {path: entry for _, entry, path in index_entries(wt, current)}
    changed = [path for _, entry, path in index_entries(wt, env) if now.get(path) != entry]
    return changed + _untracked_paths(wt, env, check=True)


@contextmanager
def reviewer_changes(wt, out_dir, log):
    """Keep what a review turn changed in its copy as its round's patch, a failed turn's too: the
    copy itself goes (`reviewer_checkout`)."""
    env = _worktree_env(wt)
    writable_review_dirs(wt, log)
    head, branch, before = checkout_state(wt, env=env)
    staged = git(wt, "write-tree", env=env)
    # An index of its own records untracked files too, and leaves the reviewer's as it was.
    with _review_index(out_dir) as path:
        index = {**env, "GIT_INDEX_FILE": str(path)}
        git(wt, "read-tree", head, env=index)
        # Refresh stat info so clean tracked files reuse borrowed objects even on a read-only source.
        git(wt, "update-index", "-q", "--refresh", check=False, env=index)
        skipped = []

        def snapshot():
            try:
                git(wt, "-c", "core.ignoreStat=false", "add", "--ignore-errors", "-A", "--", ".", env=index)
            except Stopped:
                raise
            except config.Error as exc:
                skipped.append(str(exc))
                log(f"WARN skipped unreadable reviewer paths: {exc}")
            return git(wt, "write-tree", env=index)

        # Date the private index past every file for the first snapshot so unchanged files
        # restored or dated at/ahead of this clock reuse borrowed objects, then restore its
        # mtime so later same-size edits are still checked.
        try:
            orig = path.stat()
        except OSError:
            orig = None
        if orig is not None:
            for stamp in (0xFFFFFFFF * 10**9 + 999_999_999, 0x7FFFFFFF * 10**9 + 999_999_999):
                try:
                    os.utime(path, ns=(orig.st_atime_ns, stamp))
                    break
                except (OSError, OverflowError):
                    pass
        try:
            tree = snapshot()
        finally:
            if orig is not None:
                with suppress(OSError):
                    os.utime(path, ns=(orig.st_atime_ns, orig.st_mtime_ns))
        if not skipped:
            shutil.copyfile(path, Path(wt, FIRST_LOOK))
        try:
            yield
        finally:
            writable_review_dirs(wt, log)
            after = git(wt, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", check=False,
                        env=env)
            branch_after = git(wt, "symbolic-ref", "--quiet", "HEAD", check=False, env=env)
            # A conflicted index has no tree, but its staged diff and entries remain readable.
            index_diff = git(wt, "diff", "--cached", "--binary", staged, env=env)
            tree_after = snapshot()
            if skipped or index_diff or (after, branch_after, tree_after) != (head, branch, tree):
                path = Path(out_dir).parent / "reviewer-changes.patch"
                paths, patches = set(dirty_paths(wt, env=env)) - before, set()
                with path.open("a") as saved:
                    saved.write(f"# {Path(out_dir).name}: HEAD {head} -> {after or 'unborn HEAD'}\n")
                    for error in skipped:
                        saved.write("# skipped: " + error.replace("\n", "\n# ") + "\n")
                    if branch_after != branch:
                        saved.write(f"# checkout: {branch or 'detached HEAD'} -> "
                                    f"{branch_after or 'detached HEAD'}\n")
                    def save_diff(label, *args):
                        diff = git(wt, "diff", "--binary", *args, env=env)
                        paths.update(p for p in git(wt, "diff", "--name-only", "-z", *args,
                                                    env=env, decode=probe_decode).split("\0") if p)
                        diff = re.sub(r"^\* Unmerged path ", "# Unmerged path ", diff, flags=re.M)
                        if diff and diff not in patches:
                            saved.write(f"# {label}\n{diff}\n")
                            patches.add(diff)

                    save_diff("checkout", tree, tree_after)
                    if after:
                        save_diff("commits", head, after)
                    save_diff("index", "--cached", staged)
                    unmerged = git(wt, "ls-files", "--unmerged", env=env)
                    if unmerged:
                        saved.write("# unmerged index\n# " + unmerged.replace("\n", "\n# ") + "\n")
                        # Unmerged blobs can differ from the worktree, especially binary files.
                        entries = [entry.split("\t", 1) for entry in git(
                            wt, "ls-files", "--unmerged", "-z", env=env,
                            decode=probe_decode).split("\0") if entry]
                        empty = git(wt, "mktree", env=env)
                        for stage in ("1", "2", "3"):
                            git(wt, "read-tree", "--empty", env=index)
                            for info, name in entries:
                                mode, blob, entry_stage = info.split()
                                if entry_stage == stage:
                                    git(wt, "update-index", "--add", "--cacheinfo", mode, blob,
                                        name, env=index)
                            save_diff(f"unmerged stage {stage}", empty,
                                      git(wt, "write-tree", env=index))
                changed = [f"checkout of {branch_after or 'a detached HEAD'}" * (branch_after != branch),
                           (f"commit {after[:12]}" if after else "unborn HEAD") * (after != head),
                           ", ".join(sorted(paths)) or "unreadable paths" * bool(skipped)]
                log(f"WARN undid reviewer changes: {'; '.join(filter(None, changed))}; "
                    f"saved {path}")


def main_checkout(repo):
    """The main checkout of the repository at `repo`: itself, or what a linked worktree was added from.

    A run launched from inside a linked worktree without `repo:` records that worktree, and a
    gate keyed on it would take a second set of turns for the same repository.  A path git
    cannot read as a checkout -- gone, never one, or a git that never answered -- keys on
    itself: a turn's key is not worth stopping the run over.
    """
    return _repository_paths(repo)[0]


def _repository_paths(repo, env=None, *, strict=None):
    """The path used by `main_checkout` and the Git directory if stored separately."""
    from . import update, versions
    if strict is None:
        strict = env is not None
    try:
        common = common_dir(repo, env=env).resolve()
    except config.Error:
        if strict:
            raise
        return Path(repo), None
    if common == versions.repository().resolve():
        return update.agentkit_dir(), None     # each version of ~/agentkit is a worktree of it
    return common.parent, common if common.name != ".git" else None


def repository_id(repo, *, env=None):
    """A short name shared by a repository's worktrees and its check clones (`clone_borrowing`)."""
    return repository_ids(repo, env=env)[0]


def _checkout_env(repo):
    """Pin reads to this worktree and require its HEAD to be a local commit."""
    own = Path(repo).absolute() / ".git"
    if not (own.is_dir() or own.is_file()):
        raise config.Error(f"no Git checkout at {repo}")
    # A failed --local-env-vars probe must never leave another repository in charge.
    env = dict.fromkeys(name for name in tool_env()
                        if name.startswith("GIT_") and name != "GIT_TERMINAL_PROMPT")
    env.update(GIT_DIR=str(own), GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
               GIT_NO_REPLACE_OBJECTS="1")
    named = git_bytes(repo, "rev-parse", "--show-toplevel", "--verify", "HEAD", env=env)
    top, _, head = named.removesuffix("\n").rpartition("\n")
    if top.encode("utf-8", "surrogateescape") != os.fsencode(own.parent.resolve()):
        raise config.Error(f"no Git checkout at {repo}")
    # Even show-ref can fetch on older Git. Look up the object locally first, then
    # verify the exact ref: rev-parse alone can take a tag named HEAD for an unborn branch.
    if (git(repo, "rev-parse", f"--disambiguate={head}", env=env) != head
            or git(repo, "show-ref", "--verify", "--hash", "HEAD", env=env) != head
            or git(repo, "rev-parse", "--verify", f"{head}^{{commit}}", env=env) != head):
        raise config.Error(f"no local HEAD commit in {repo}")
    return env


def repository_ids(repo, *, strict=False, env=None):
    """The existing helper key and the key for suite timings. Separate Git directories can
    share a parent, but changing the helper key would lose its saved VM memory floor.
    A strict read requires the requested checkout to answer for itself or raises config.Error."""
    env = _checkout_env(repo) if strict else env

    def configured(name):
        code, told, err = tool_run(["git", "-C", str(repo), "config", "--local", "--get", name], env=env)
        if strict and code != 0 and (code, told, err) != (1, "", ""):     # only a silent 1 means unset
            raise config.Error(f"git config {name} gave no answer in {repo}")
        if code == 0 and re.fullmatch("[0-9a-f]{12}", told.strip()):
            return told.strip()

    if key := configured("ak.repository"):
        return key, configured("ak.suiteRepository") or key
    checkout, separate = _repository_paths(repo, env, strict=strict)
    key = hashlib.sha256(os.fsencode(checkout)).hexdigest()[:12]
    if separate:
        return key, hashlib.sha256(b"gitdir\0" + os.fsencode(separate)).hexdigest()[:12]
    return key, key


def clone_borrowing(source, target, *how, env=None):
    """A clone of the checkout `source` borrowing its objects, for one check. It says which repository
    it is, as nothing else about it does: under names of their own, 169 clones each sent one machine
    the whole history until its memory was full (2 Nov 2026), and measured their suites afresh."""
    objects = common_dir(source, env=env) / "objects"
    key, suite = repository_ids(source, env=env)
    args = (*how, "--config", f"ak.repository={key}", "--config", f"ak.suiteRepository={suite}",
            str(source), str(target))
    # A pin names the source for reads. Clone needs to choose its own Git directory.
    clone_env = None if env is None else {**env, "GIT_DIR": None}
    # --shared can write either path unquoted and adds a level of nesting.
    if "\n" in str(source) or "\n" in str(objects) or (objects / "info/alternates").is_file():
        with tempfile.TemporaryDirectory() as template:
            alternate = Path(template) / "objects/info/alternates"
            alternate.parent.mkdir(parents=True)
            # List Git's resolved alternates first to keep them at their original depth.
            counts = git_bytes(source, "count-objects", "-v", env=env).encode("utf-8", "surrogateescape")
            borrowed = b"".join(line.removeprefix(b"alternate: ")
                                for line in counts.splitlines(keepends=True)
                                if line.startswith(b"alternate: "))
            quoted = b"".join(b"\\%03o" % byte for byte in os.fsencode(objects))
            alternate.write_bytes(borrowed + b'"' + quoted + b'"\n')
            git(source, "clone", "--quiet", "--no-local", "--template", template, *args, env=clone_env)
    else:
        git(source, "clone", "--quiet", "--shared", *args, env=clone_env)


def leftover_junk(wt, path):
    """Whether `path` in `wt` is a test sandbox, a run lock, a dependency tree or a Go build cache.
    Names match, not targets: a dependency symlink is junk even when Git ignores only directories."""
    parts = path.rstrip("/").split("/")
    return (parts[0].startswith(SANDBOX_PREFIX)
            or any(part in (run_record.RECOVERY_LOCK, run_record.DELIVERY_LOCK, "node_modules", "venv", ".venv")
                   for part in parts)
            or go_build_cache(wt, path))


# How Go's README at a build cache's root begins (cmd/go/internal/cache).  GOCACHE may name that
# directory anything, so only this tells one: a check that set it inside the checkout had its
# cache's 2153 files committed with the work, and the run refused at 3604 lines before review.
GO_CACHE_README = b"This directory holds cached build artifacts from the Go build system.\n"


def go_build_cache(wt, path):
    """Whether `path` is in a Go build cache in `wt`: below a directory holding the README Go
    writes at a cache's root, that README included, the checkout's own root among them."""
    parts = path.split("/")
    for depth in range(len(parts)):
        try:
            # nonblocking: a FIFO named README would otherwise hold the run until a writer came
            with open(Path(wt, *parts[:depth], "README"), "rb",
                      opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK)) as readme:
                if readme.read(len(GO_CACHE_README)) == GO_CACHE_README:
                    return True
        except OSError:
            continue                    # no README here, or not a file: not a cache's root
    return False


# Global pathspec settings can read `:(literal)` as name text, match another case or refuse it.
EXACT_PATHS = dict.fromkeys(("GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS",
                            "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"))

# A read of local objects only: a partial clone would fetch a missing one from origin. Older Git
# ignores the first setting, and with no transport allowed its fetch fails too.
LOCAL_OBJECTS = {"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}

# An inherited index is not the checkout's; the caller's other settings stay.
OWN_INDEX = {"GIT_INDEX_FILE": None}


def _edit_index(wt, *args, paths, env):
    """Keep one index update even when the literal pathspecs would overflow argv."""
    specs = "".join(f":(literal){path}\0" for path in paths)
    if specs:
        git(wt, *args, "--pathspec-from-file=-", "--pathspec-file-nul",
            env={**(env or {}), **EXACT_PATHS}, decode=bytes, data=os.fsencode(specs))


def add_paths(wt, paths, env=None):
    """Keep git add's sparse checkout checks and honor force-added files and gitlinks.
    Where a directory replaces an indexed entry, update only that entry. Its children
    are selected separately, and adding the directory would take excluded files too.
    """
    indexed = set(git(wt, "ls-files", "-z", env=env, decode=probe_decode).split("\0"))
    add, update = [], []
    for path in paths:
        place = Path(wt) / path
        if path in indexed and not os.path.islink(place) and os.path.isdir(place):
            update.append(path)
        elif path in indexed or _restaged(wt, path):
            add.append(path)
    _edit_index(wt, "add", "-f", "-u", paths=update, env=env)
    _edit_index(wt, "add", "-f", paths=add, env=env)


def _stage_work(wt, real, gone, index):
    """Fill the index `index` names with HEAD, less the staged deletions `gone`, plus `real`.
    Deletions go by name and first: `add` reads any directory at a submodule's old name as that
    submodule, unchanged, and `rm` refuses one while `.gitmodules` has changes."""
    git(wt, "read-tree", "HEAD", env=index)
    if gone:
        git(wt, "update-index", "--force-remove", "-z", "--stdin", env=index, decode=bytes,
            data=os.fsencode("".join(f"{path}\0" for path in gone)))
    if real:
        add_paths(wt, real, env=index)


@contextmanager
def leftover_commit(wt, artifacts=(), directory=None):
    """Borrow the commit `commit_leftovers` will leave at HEAD and the index the loop's reads find."""
    real, sandbox, displaced = _sort_dirty(wt, artifacts)
    deleted = git(wt, "diff", "--cached", "--ignore-submodules=none", "--name-only", "--no-renames",
                  "--diff-filter=D", "-z", "HEAD", "--", env=OWN_INDEX, decode=probe_decode)
    gone = sorted({*real, *sandbox, *displaced} & set(deleted.split("\0")))
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        index = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        head = git(wt, "rev-parse", "HEAD")
        if real or gone:    # else the loop commits nothing, and a merge still pending stays so
            _stage_work(wt, real, gone, index)
            merging = Path(wt) / git(wt, "rev-parse", "--git-path", "MERGE_HEAD", env=OWN_INDEX)
            sides = merging.read_text().split() if merging.is_file() else ()
            parents = git(wt, "rev-parse", head, *(f"{side}^{{commit}}" for side in sides)).split()    # a tag's too
            head = git(wt, "commit-tree", git(wt, "write-tree", env=index),
                       *(arg for parent in parents for arg in ("-p", parent)), "-m", "hand-in", env=STAMP)
        # The loop keeps other staged entries, which Git reads when attributes are absent on disk.
        source = Path(wt) / git(wt, "rev-parse", "--git-path", "index", env=OWN_INDEX)
        if source.is_file():
            shutil.copyfile(source, index["GIT_INDEX_FILE"])
        else:
            git(wt, "read-tree", "--empty", env=index)
        _edit_index(wt, "reset", "-q", paths=sorted(set(sandbox) - set(gone)), env=index)
        add_paths(wt, real, env=index)
        yield head, index


def _selects(checkout, own, wt, env):
    """Does the `.git` of `checkout`, a directory, a link or a file naming separate storage, select
    the git directory `own` as git reads it?  Read from `wt`, as every write is: a variable
    naming a path reads the same.  The work tree is pinned to `checkout`: a core.worktree a
    move left stale would have git refuse the read, though it never changes what `.git` names."""
    try:
        return os.path.samefile(git_dir(wt, {**env, **reset_env(checkout)}), own)
    except Stopped:
        raise       # a read that never answered is no evidence either way
    except (OSError, config.Error):     # no git directory there
        return False


def _refuse_enclosing(wt, own, env):
    for up in Path(os.path.realpath(wt)).parents:
        if os.path.lexists(up / ".git") and _selects(up, own, wt, env):
            raise config.Error(f"{own} is the git directory of {up}, which encloses {wt}")


def commit_leftovers(wt, log, artifacts, state):
    """Commit whatever the executor left uncommitted, so the reviewer sees a real diff.

    The commit carries the run's title: a lone commit's headline becomes its squash merge's
    subject on the target, where changelogs read it.

    The reviewer only ever reads `base...HEAD`.  An executor that wrote the whole change and
    forgot to commit would otherwise be reviewed on an empty diff -- and a review of nothing
    is worse than no review, because it produces a verdict.

    Everything the done-when commands generated is left alone.  Committing that instead earns
    a FAIL on junk the next round's commands recreate, so the fixer can never get out of it.

    Test sandboxes, run locks and dependency trees, symlinks included, and Go build caches
    are left alone too, whatever the repository's .gitignore says.  Ignored untracked files
    stay out as well.  Ignored junk is listed separately for the count below, since
    `dirty_paths` never sees it.

    The done-when only verifies a checkout clean at HEAD, so nothing left out may stay
    staged: a staged `venv` would fail every round as a changed checkout.  It is unstaged,
    and a staged deletion of junk (`git rm --cached venv`) is committed with the rest.  The
    commit is built in an index of its own: `git commit -- venv` would add the link back
    from the worktree, and the real index keeps whatever else the executor staged.

    Every git here works on `wt` alone, whatever an inherited variable or `wt`'s core.worktree
    names (`project_env`), and only on a `.git` git finds there itself (`own_git_dir`) that no
    physically enclosing directory's `.git` selects (`_selects`): a `gitdir: ../.git` there, or
    a copy of an enclosing `.git` file, would commit onto that checkout's branch and index.
    Nor is it the `.git` of another checkout a `.git` file's core.worktree names, as git reads
    it with no variable inherited: a copy of a `git init --separate-git-dir` checkout whose
    storage names the original would rewrite the original's HEAD and index.  So would a copy of
    a linked worktree, whose git directory records the checkout it is of (`_backlink`).  The
    caller's config and choice of replacement objects name no repository, so they stay.
    """
    alone = project_env(wt)     # asked once: every read below drops the same variables
    env = {name: value for name, value in alone.items() if name not in CALLER_CONTROLS}
    env["GIT_WORK_TREE"] = str(Path(wt).absolute())
    try:
        own = own_git_dir(wt, env)
        if os.path.lexists(own / "commondir"):      # a linked worktree's
            try:
                _backlink(own, wt)
            except (OSError, ValueError) as exc:
                raise config.Error(str(exc)) from exc
        _refuse_enclosing(wt, own, alone)
        if (Path(wt) / ".git").is_file():
            try:
                top = _git_dir(wt, "--show-toplevel", env=alone)
                shared = not os.path.samefile(top, wt) and _selects(top, own, wt, alone)
            except Stopped:
                raise       # a read that never answered is no evidence either way
            except (OSError, config.Error):     # no such checkout
                shared = False
            if shared:
                raise config.Error(f"{own} is the git directory of {top}, its core.worktree")
        real, sandbox, displaced = _sort_dirty(wt, artifacts, env)
        status = git(wt, "diff", "--cached", "--ignore-submodules=none", "--name-status",
                     "--no-renames", "-z", "HEAD", "--", check=False, env=env,
                     decode=probe_decode).split("\0")
        staged = dict(zip(status[1::2], status[::2]))
        gone = sorted(p for p in {*real, *sandbox, *displaced} if staged.get(p) == "D")
        unstage = sorted(p for p in set(sandbox) - set(gone) if p in staged)
        sandbox = sorted(set(sandbox) | set(ignored_sandbox_paths(wt, artifacts, env)))
        if sandbox:
            log(f"left {len(sandbox)} untracked sandbox files uncommitted: "
                f"{', '.join(sandbox[:3])}")
        if unstage:
            _edit_index(wt, "reset", "-q", paths=unstage, env=env)
            log(f"unstaged {len(unstage)} sandbox files the executor staged: "
                f"{', '.join(unstage[:3])}")
        if not real and not gone:
            return
        if real:
            add_paths(wt, real, env=env)
        with tempfile.TemporaryDirectory() as tmp:
            index = {**env, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
            _stage_work(wt, real, gone, index)
            with moving_head():
                git(wt, "commit", "-m", state["title"], env=index)
    except (Stopped, AmbiguousArtifact):
        # An untracked draft alone can leave a clean diff. Never review past uncertainty.
        raise
    except config.Error as exc:
        log(f"WARN could not commit the executor's uncommitted changes: {exc}")
        return
    log("WARN committed uncommitted executor changes: " + ", ".join(dict.fromkeys(real + gone)))


def committable_paths(wt, artifacts=(), env=None, check=False):
    """(the dirty paths a commit of the checkout would take, the leftover junk it leaves): the
    one rule of what a run's uncommitted work is.  Test sandboxes, run locks, dependency
    trees and Go build caches (`leftover_junk`), ignored untracked files and what the
    done-when generated (`artifacts`) are left.  `env` goes to every
    git read, `OWN_INDEX` unless given; `check`, for a checkout about to go, raises on any
    of them git could not finish, as in `dirty_paths`, and on work such a commit would leave
    behind without a word.  Of a complete file/directory replacement only the new side is
    named: git drops the old one as it takes the new, and naming the old one too would take
    whatever else its directory holds, or reach through the link in its place."""
    return _sort_dirty(wt, artifacts, env, check)[:2]


def _sort_dirty(wt, artifacts=(), env=None, check=False, *, rev="HEAD"):
    """`committable_paths`, and the old side it does not name (`_displaced`), which an index
    read from HEAD still holds."""
    dirty = dirty_paths(wt, OWN_INDEX if env is None else env, check, rev=rev)
    real, sandbox, hidden = [], [], set()
    if check:
        hidden = hidden_edits(wt, env or project_env(wt),
                              lambda path: os.path.lexists(Path(wt, path)))
    output = artifact_paths(artifacts, dirty, hidden)
    deleted, displaced = refuse_undone_deletions(wt, artifacts, env, dirty, rev=rev)
    env = OWN_INDEX if env is None else env     # only now: the refusal above pins more than the index
    for path in dict.fromkeys([*dirty, *sorted(hidden)]):
        if path in output:
            continue
        if leftover_junk(wt, path):
            sandbox.append(path)
            continue
        if path in hidden:
            raise config.Error(f"an index flag hides the change to {shown(path)}")
        if check and path.endswith("/"):        # git lists it whole, and would commit its name alone
            raise config.Error(f"{shown(path)} is a repository of its own")
        if path in displaced:
            continue
        # check-ignore answers 0 (ignored) or 1 (not); anything else is a read that failed.
        # `./` keeps a name like `:(draft)notes.md` a path: check-ignore refuses all pathspec
        # magic, `:(literal)` too, and would fail on it in a healthy repository.  It fails below
        # a link, where no add could take the path either.
        code, out = git_out(wt, "check-ignore", "-q", "--", f"./{path}",
                            env={**env, **EXACT_PATHS})
        if code not in (0, 1):
            raise config.Error(shown(f"git check-ignore -q -- {path} failed in {wt}: {out}"))
        if check and _taken(wt, path) and (code == 0 or os.path.isdir(Path(wt, path))):
            raise config.Error(f"something unstaged is in the place of {shown(path)}")
        # A staged deletion is gone from the index, so check-ignore sees it as untracked.
        (sandbox if code == 0 and path not in deleted else real).append(path)
    return real, sandbox, displaced


def _diff_paths(wt, *args, env=None, check=False, ignore_submodules="none"):
    # `--` disambiguates `HEAD` from a path of that name; silence ref-ambiguity and CRLF
    # advisories so a checked tracked listing fails only on real read errors.
    out = _listing(wt, "-c", "core.safecrlf=false", "-c", "core.warnAmbiguousRefs=false",
                   "-c", "core.ignoreStat=false", "-c", "advice.sparseIndexExpanded=false",
                   "-c", f"diff.orderFile={os.devnull}", "diff", f"--ignore-submodules={ignore_submodules}",
                   "--no-renames", "--name-only", "-z", *args, "--",
                   check=check, env=env)
    return [p for p in out.split("\0") if p]


def _populated(wt, path):
    """Only an absent or empty gitlink can be treated as uninitialized."""
    sub = Path(wt)
    try:
        for part in path.split("/"):
            sub /= part
            if not stat.S_ISDIR(sub.lstat().st_mode):
                raise config.Error(shown(f"not a submodule directory: {sub}"))
        with os.scandir(sub) as entries:
            if next(entries, None) is None:
                return False
    except FileNotFoundError:
        return False
    dot = sub / ".git"
    if dot.is_symlink() or not (dot.is_dir() or dot.is_file()):
        raise config.Error(shown(f"cannot verify submodule at {sub}"))
    return True


def index_entries(wt, env, submodules=None):
    """Yield flag, staged entry and path, collecting populated submodules from the same listing."""
    entries = _listing(wt, "-c", "advice.sparseIndexExpanded=false",
                       "ls-files", "-v", "--stage", "-z", check=True, env=env)
    for entry in filter(None, entries.split("\0")):
        tag, staged = entry.split(" ", 1)
        path = staged.partition("\t")[2]
        if submodules is not None and staged.startswith("160000 ") and _populated(wt, path):
            submodules.append(path)
        yield tag, staged, path


def hidden_edits(wt, env, wanted, *, submodules=None):
    """The tracked paths `wanted` picks that differ from the index where an index flag
    (assume-unchanged, skip-worktree) keeps them out of Git's own listings."""
    flagged, info = set(), []
    for tag, staged, path in index_entries(wt, env, submodules):
        if (tag.islower() or tag == "S") and wanted(path):
            flagged.add(path)
        elif path.rpartition("/")[2] != ".gitattributes":
            continue
        info.append(os.fsencode(staged) + b"\0")
    if not flagged:
        return flagged
    with tempfile.TemporaryDirectory() as tmp:
        tmp_env = {**env, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        git(wt, "-c", "core.splitIndex=false", "-c", "index.sparse=false",
            "-c", "core.ignoreStat=false",
            "update-index", "-z", "--index-info", env=tmp_env, decode=bytes, data=b"".join(info))
        return set(_diff_paths(wt, env=tmp_env, check=True)) & flagged


def refuse_mixed_staged(wt, artifacts=(), env=None, *, rev="HEAD"):
    """Refuse any path staged differently from HEAD that also differs on disk, skipping
    `leftover_junk` unless in `artifacts` (matching `refuse_undone_deletions`).  `env`
    defaults to `project_env(wt)`, and all listings are checked so a read error holds."""
    call_env = project_env(wt) if env is None else env
    staged = _diff_paths(wt, "--cached", rev, env=call_env, check=True)
    _refuse_mixed(wt, staged, artifact_paths(artifacts, staged), call_env)


def _refuse_mixed(wt, staged, artifacts, env):
    if not staged:
        return
    unstaged = set(_diff_paths(wt, env=env, check=True))
    unstaged |= hidden_edits(wt, env, (set(staged) - unstaged).__contains__)
    mixed = [path for path in staged if path in unstaged
             and (path in artifacts or not leftover_junk(wt, path))]
    if mixed:
        raise config.Error(f"a cleanup would lose staged work for {shown(', '.join(mixed[:3]))}: "
                           "index and disk hold different versions")


def refuse_undone_deletions(wt, artifacts=(), env=None, dirty=None, *, rev="HEAD"):
    """Refuse a staged deletion a cleanup would undo, or a file/directory replacement or a
    submodule move it would split.  Done-when artifacts are left out, and staging adds
    some names back (`_restaged`).  Junk's own deletions are committed as they are.
    `env` defaults to `project_env(wt)` to read the checkout's own index.  Git must list
    every addition and deletion, whatever a caller's `check`.  Returns the staged deletions
    and the subset displaced by complete replacements (`_displaced`, given the caller's `dirty`)."""
    # Plumbing reads no diff.orderFile and fails outside a repository, where `git diff` would
    # compare files instead.  An intent-to-add entry counts as absent: a commit leaves it out.
    env = project_env(wt) if env is None else env
    out = _listing(wt, "-c", "core.safecrlf=false", "-c", "core.warnAmbiguousRefs=false",
                   "diff-index", "--cached", "--ita-invisible-in-index",
                   "--ignore-submodules=none", "--no-renames", "--diff-filter=ADMTU", "--raw",
                   "--no-abbrev", "-z", rev, "--", check=True, env=env)
    added, deleted, staged = set(), {}, {}
    old_links, new_links = {}, {}
    fields = iter(out.split("\0"))
    for info, path in zip(fields, fields):
        _, _, old, new, status = info.split()
        if status == "D":
            deleted[path] = old
        else:
            staged[path] = new
            if status in "AU":      # an unmerged entry matches no disk: `_refuse_mixed` holds it
                added.add(path)
        if info.startswith(":160000 "):
            old_links[path] = old
        if " 160000 " in info:
            new_links[path] = new
    # A staged edit restored on disk to HEAD is absent from the dirty listing.
    artifacts = artifact_paths(artifacts, staged, deleted)
    undone = []
    for path in deleted:
        # git refuses to stage a name inside a submodule the index holds
        inside = any(str(up) in new_links for up in Path(path).parents[:-1])
        if path in artifacts or (not inside and _restaged(wt, path)
                                 and not leftover_junk(wt, path)):
            undone.append(path)
    if undone:
        raise config.Error("a cleanup would undo the staged deletion of "
                           f"{shown(', '.join(undone[:3]))}: still on disk or done-when output; "
                           "commit the deletion")
    # A submodule may move and change its commit, and its old name may hold something else by
    # now: where submodules changed at two names or more, each is taken as a side of the move.
    links = old_links | new_links
    if old_links and len(links) > 1 and any(
            path in artifacts or not leftover_junk(wt, path) for path in new_links):
        for path in filter(staged.__contains__, links):
            if leftover_junk(wt, path):
                # unstaged as junk, what replaced the submodule would bring it back
                split = path in old_links and (path not in new_links
                                               or old_links[path] in new_links.values())
            else:
                split = path in new_links and not _checked_out(wt, path, new_links[path])
            if split or path in artifacts:
                raise config.Error(f"a cleanup would split a staged submodule move at {shown(path)}: "
                                   "done-when output, junk, or not checked out at the staged commit")
    displaced = _displaced(wt, deleted, staged, dirty, artifacts, env, rev)
    if not added or not deleted:
        return deleted, displaced

    def file_parents(files, children):
        for path in children:
            for parent in map(str, Path(path).parents[:-1]):
                if parent in files:
                    yield parent, path

    old_parents, children = set(), set()
    for parent, path in file_parents(deleted, added):
        old_parents.add(parent)
        children.add(path)
    replaced_oids = {deleted[path] for path in old_parents}
    new_parents = set()
    for parent, path in file_parents(added, deleted):
        new_parents.add(parent)
        replaced_oids.add(deleted[path])
    if not replaced_oids:
        return deleted, displaced
    # Moving over a tracked name modifies it or changes its type.
    exact = {path for path, oid in staged.items() if oid in replaced_oids}
    for path in artifacts:
        if path in new_parents or path in exact:
            raise config.Error(f"a cleanup would omit staged {shown(path)} as done-when output "
                               "during a file/directory replacement")
    junk = {path for path in exact if leftover_junk(wt, path)}
    lost = {staged[path] for path in junk} - {staged[path] for path in exact - junk}
    for path in displaced:
        if deleted[path] in lost and not leftover_junk(wt, path):
            raise config.Error(f"a cleanup would leave out {shown(path)}, moved to a junk name")
    # Even an exact match can be a copy. Any selected addition could be a changed move.
    # Staging a former file by name also stages its children, unlike unrelated artifacts.
    if any(not leftover_junk(wt, path) for path in old_parents | new_parents):
        _refuse_mixed(wt, added.difference(artifacts) | children | exact, artifacts, env)
    return deleted, displaced


def _displaced(wt, deleted, staged, dirty, artifacts, env, rev):
    """The staged deletions whose names staged work took: a file's by the files of a directory,
    a directory's files' by a file, link or submodule.  Refuse a replacement whose new side is
    not staged, not on disk, or all junk and done-when output, and one that would drop staged
    work or tracked output.  With no listing given, as for a merged run's checkout, whose
    unstaged leftovers go with it, a replacement with nothing staged passes."""
    listed = dirty or ()
    if dirty is None and (deleted or staged):
        listed = dirty_paths(wt, env, check=True, rev=rev)
    names = {path.rstrip("/"): path for path in (*deleted, *staged, *listed)}
    sides, whole = {}, set()
    for path in names.values():
        for parent in filter(None, (names.get(str(up)) for up in Path(path).parents[:-1])):
            old, new = (path, parent) if _restaged(wt, parent) else (parent, path)
            sides.setdefault(old, []).append(new)
    for old, new in sides.items():
        work = [path for path in new if path not in artifacts and not leftover_junk(wt, path)]
        held = [path for path in work if path in staged]
        if old in deleted or old in staged:
            split = old in staged or not held or not all(_restaged(wt, path) for path in held)
        else:       # nothing staged: output may replace output, and work replace work
            split = dirty is not None and bool(work) == (old in artifacts)
        if split and not leftover_junk(wt, old):
            raise config.Error(f"a cleanup would split the replacement of {shown(old)}: a side of it "
                               "is unstaged, missing, junk or done-when output")
        if old in deleted and not split:
            whole.add(old)
    return whole


def _checked_out(wt, path, oid):
    """Whether the submodule at `path` in `wt`, reached through directories alone and never a
    link, has `oid` checked out, as its own `.git` says: an empty directory there would have
    git answer for the repository around it."""
    place = Path(wt, path).absolute()
    env = project_env(place)
    try:
        if not all(stat.S_ISDIR(os.lstat(Path(wt, part)).st_mode)
                   for part in (path, *Path(path).parents[:-1])):
            return False
        own_git_dir(place, env)
        return git(place, "rev-parse", "--verify", "HEAD", env=env) == oid
    except Stopped:
        raise       # a read that never answered is no evidence either way
    except (OSError, config.Error):
        return False


def _restaged(wt, path):
    """Whether staging `path` in `wt` by name puts an entry of that name back: a file or a link,
    a dangling one too, or a directory holding a repository, as any other directory stages
    only what it holds; never below a link, which git does not follow.  What cannot be read
    may be there."""
    place = Path(wt, path)
    try:
        raw = os.fsencode(place)    # an unreadable parent cannot hide an unencodable name
        # from the top down, so no lookup passes through a link before that link is seen
        ups = reversed(Path(path).parents[:-1])
        if any(stat.S_ISLNK(os.lstat(Path(wt, up)).st_mode) for up in ups):
            return False
        if stat.S_ISDIR(os.lstat(raw).st_mode):
            os.lstat(place / ".git")
    except (FileNotFoundError, NotADirectoryError, UnicodeEncodeError):
        return False
    except OSError:
        pass
    return True


def _taken(wt, path):
    """Whether something else is on disk in the place of `path`: a plain directory of its name,
    or a file or link above it."""
    place = Path(wt, path)
    there = next(up for up in (place, *place.parents) if os.path.lexists(up))
    return not _restaged(wt, path) and (os.path.isdir(place) or not os.path.isdir(there))


def ignored_sandbox_paths(wt, artifacts, env):
    """Ignored `leftover_junk` files: invisible to `dirty_paths`, still uncommitted.

    Once the repository's .gitignore names the suite's sandbox prefix, a killed test's
    sandbox never reaches the leftover sweep's classifier -- and without this listing its
    `left N ...` log line would never fire in a real checkout.  Collapsed directory
    entries are expanded to the files inside them, so the count is files, not sandboxes.
    """
    out = git(wt, "ls-files", "--others", "--ignored", "--exclude-standard", "-z",
              check=False, env=env, decode=probe_decode)
    artifacts = artifact_paths(artifacts)
    found = []
    for entry in out.split("\0"):
        if not entry or entry in artifacts:
            continue
        if not leftover_junk(wt, entry):
            continue
        if not entry.endswith("/"):
            found.append(entry)
            continue
        try:
            members = sorted((Path(wt) / entry).rglob("*"))
        except OSError:
            continue
        found.extend(str(member.relative_to(wt)) for member in members
                     if not member.is_dir()
                     and str(member.relative_to(wt)) not in artifacts)
    return found


def sweep_sandboxes(wt, log):
    """Remove killed-test sandboxes from the worktree before a turn starts.

    A test killed mid-way leaves its sandbox behind, and the next turn's executor would
    otherwise find stub binaries and fake adapters sitting in its checkout.  Only top-level
    names under the suite sandbox prefix are touched; anything else is the work's own.
    """
    try:
        names = sorted(path.name for path in Path(wt).iterdir()
                       if path.name.startswith(SANDBOX_PREFIX))
    except OSError as exc:
        log(f"WARN could not list test sandboxes in {wt}: {exc}")
        return
    removed = []
    for name in names:
        check_integration()
        try:
            path = Path(wt) / name
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
        except OSError as exc:
            log(f"WARN could not remove test sandbox {name}: {exc}")
            continue
        removed.append(name)
    if removed:
        log(f"removed test sandboxes left by a killed test: {', '.join(removed)}")


def exclude_junk(wt, log):
    """Hide the usual build junk from git in `wt`, so no run can commit it.

    The executor runs the test suite itself, long before the loop's own done-when snapshot,
    so its `__pycache__` is already there when the leftover sweep looks -- and a sweep that
    commits it hands the reviewer droppings to fail the round on.

    `git rev-parse --git-path info/exclude` names the *shared* exclude file even inside a
    linked worktree: git keeps `info/` in the common dir, so `.git/worktrees/<id>/info/exclude`
    can be written but is never read (checked on git 2.39.5).  The lookup runs under
    `base_env(wt)` once `own_git_dir` confirms Git's own discovery finds that checkout, so
    dubious ownership and a lost checkout fail here while inherited Git variables cannot
    redirect the write to another repository.  The file therefore belongs to the repo rather
    than to this run, and is treated the way `--no-worktree` demands either way: only the
    patterns it is missing are appended, and nothing is ever rewritten.

    Failing to write it ends the run.  The guarantee is that junk never reaches a commit, and
    a run that carried on with git still seeing `__pycache__` would break it the first time
    the sweep looked -- before any model call, so nothing is wasted by stopping here.
    """
    try:
        env = base_env(wt)
        own_git_dir(wt, env)
        named = git(wt, "rev-parse", "--git-path", "info/exclude", env=env, decode=os.fsdecode)
        path = Path(wt) / named.removesuffix("\n")
        raw = path.read_bytes() if path.exists() else b""
        # Git splits exclude rules on LF only and trims one CR per line; text mode's universal
        # newlines turn a lone CR into LF, dropping the separator and misreading embedded CRs.
        lines = {line.removesuffix(b"\r") for line in raw.split(b"\n")}
        missing = [pat for pat in EXCLUDED if pat.encode() not in lines]
        if not missing:
            return
        # Only create `info/` inside an existing git directory, never `.git` itself if it vanished.
        path.parent.mkdir(exist_ok=True)
        with path.open("ab") as fh:
            fh.write((b"" if not raw or raw.endswith(b"\n") else b"\n")
                     + b"# agentkit: build junk a run must never commit\n"
                     + b"".join(f"{pat}\n".encode() for pat in missing))
    except Stopped:
        # a git that stopped is not a git that said no: it takes the same path as every other
        # stopped tool -- `exhausted`, remedy in log and result, resumable -- never `error`
        raise
    except (config.Error, OSError) as exc:
        raise config.Error(f"cannot exclude build junk in {wt}: {exc}; without that git would "
                           "hand the executor's own __pycache__ to the leftover sweep")
    log(f"excluded build junk in {shown(str(path))}: {', '.join(missing)}")


def listing(work):
    """Every file in the workspace with its size: what a scratch run has instead of a diff."""
    root = Path(work)
    try:
        paths = sorted(p for p in root.rglob("*") if not p.is_dir())
    except OSError as exc:
        return f"(cannot read {root}: {exc})"
    rows = []
    for path in paths[:LIST_CAP]:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0        # a dangling symlink is still a file the reviewer should see
        rows.append(f"{size:>10}  {path.relative_to(root)}")
    if len(paths) > LIST_CAP:
        rows.append(f"... and {len(paths) - LIST_CAP} more files")
    return "\n".join(rows) or "(the workspace is empty)"


def links(work):
    """Every file in the workspace as a link to it, uncapped: result.md's deliverables.

    Whatever the name, the link reaches the file: the destination is percent-encoded, the
    few characters that would end the text early are escaped, and a control character is
    shown encoded, since a line break would end the link.
    """
    root = Path(work)
    try:
        paths = sorted(p for p in root.rglob("*") if not p.is_dir())
    except OSError as exc:
        return f"(cannot read {root}: {exc})"
    rows = []
    for path in paths:
        text = "".join("\\" + c if c in "\\[]`<" else c if c.isprintable()
                       else quote(c, errors="surrogateescape")
                       for c in str(path.relative_to(root)))
        rows.append(f"- [{text}]({quote(os.fsencode(path))})")
    return "\n".join(rows) or "(the workspace is empty)"


# The reason ak locks a checkout it makes under ~/.agentkit/wt while git makes it.  Git writes
# a reason as given, in every language, so a maker killed before it unlocks leaves a checkout
# gc knows holds nothing yet.
MAKING = "ak is making this checkout"


def no_auto_gc(repo):
    # Linked worktrees share this config: a turn's detached gc can lock all their HEADs,
    # then leave those locks behind when the worker stops its leftover processes.
    env = project_env(repo)
    common = common_dir(repo, env)
    with (common / "ak-config.lock").open("a") as turn:
        # Git refuses a config write outright while another holds config.lock, so concurrent
        # check-and-writes take turns on a file git never replaces.
        fcntl.flock(turn, fcntl.LOCK_EX)
        for key, value in (("gc.auto", "0"), ("maintenance.auto", "false")):
            if git(repo, "config", "--local", "--get", key, check=False, env=env) != value:
                git(repo, "config", "--local", "--replace-all", key, value, env=env)
            if git(repo, "config", "--get", key, check=False, env=env) != value:
                git(repo, "config", "--worktree", "--replace-all", key, value, env=env)


def add_worktree(repo, path, *args, mark=None, env=None):
    """(exit code, output) of `git worktree add` making `path`, locked as `MAKING` until git
    has made it and, given `mark`, that file, naming this process as its maker
    (`record.process_owner`), is in the checkout's own git directory."""
    no_auto_gc(repo)
    env = _worktree_env(repo) if env is None else env
    code, out = git_out(repo, "worktree", "add", "--lock", "--reason", MAKING, str(path), *args,
                        env=env)
    if code == 0:
        if mark:
            (git_dir(path, env=project_env(path)) / mark).write_text(
                json.dumps(run_record.process_owner()))
        code, out = git_out(repo, "worktree", "unlock", str(path), env=env)
    return code, out


def make_worktree(repo, run_id, slug, base):
    # The name has to be free on the remote too: two runs that picked the same one locally both
    # push it, and the second is rejected with `stale info` after its work has passed -- a PASS
    # that cannot be delivered.  One ls-remote answers for all of them, bounded so an
    # unreachable origin cannot hold the run: no `origin`, no network, a credential prompt, a
    # timeout or any other error means the empty set and local-only naming, exactly as before,
    # because naming is not worth failing a run over.
    env = _worktree_env(repo)
    taken = set()
    try:
        code, out, _ = tool_run(["git", "-C", str(repo), "ls-remote", "--heads", "origin",
                                 f"refs/heads/ak/{slug}*"], timeout=60, env=env)
        if code == 0:
            for line in out.splitlines():
                _, _, ref = line.partition("\t")
                if ref.startswith("refs/heads/"):
                    taken.add(ref[len("refs/heads/"):])
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    # Every run's record read before the lock, so that under it only one changed since is opened.
    run_record.branches(repo)
    # One run names a branch at a time, the repository's `refs` locked from the look to the
    # branch made: two runs of one title started together would both find a name free, and the
    # second fail to make it.  Its checkout comes after, so a slow one holds no other run.
    refs = os.open(common_dir(repo, env=env) / "refs", os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(refs, fcntl.LOCK_EX)
        # A name a run's record holds stays that run's once its branch is gone: an ending takes
        # its branch by name more than once (`worktrees.settle_run`), and a run of the same title
        # given the name in between lost its branch before its checkout held it.
        taken |= run_record.branches(repo)
        branch, suffix = f"ak/{slug}", 1
        while branch in taken or git(repo, "rev-parse", "--verify", "--quiet",
                                     f"refs/heads/{branch}", check=False, env=env):
            suffix += 1
            branch = f"ak/{slug}-{suffix}"
        # A bare object ID lets git branch pick a tag named for that ID as the start point.
        git(repo, "branch", branch, f"{base}^{{commit}}", env=env)
    finally:
        os.close(refs)
    wt = config.WT / run_id
    code, out = add_worktree(repo, wt, branch)
    if code:
        raise config.Error(f"git worktree add {wt} failed in {repo}: {diagnostic(out)}")
    return wt, branch


def commit_identity(wt, *, env=None):
    # Read HEAD itself and open only its root by matching the reserved top-level .git.
    # --simplify-merges moves parent comparisons into the walk that --no-walk skips.
    # Otherwise even --sparse compares a merge with its first parent for the pathspec.
    raw = git(wt, "-c", "core.commitGraph=false", "rev-list", "--no-walk=unsorted", "--simplify-merges",
              "--objects", "--no-object-names", "HEAD", "--", ":(top,literal).git",
              env={**(env or {}), **EXACT_PATHS, "GIT_NO_LAZY_FETCH": "1"}, decode=bytes)
    if isinstance(raw, bytes) and (pair := re.fullmatch(rb"([0-9a-f]+)\n([0-9a-f]+)\n", raw)):
        head, tree = pair.groups()
        if len(head) == len(tree) in (40, 64) and head.strip(b"0") and tree.strip(b"0"):
            return {"head_sha": head.decode(), "tree_sha": tree.decode()}
    raise config.Error(f"git rev-list returned an invalid commit and tree in {wt}")


def integrated_base(wt, base, upstream=None, head="HEAD"):
    """The newest target fork `head` already integrated, never behind the run's base."""
    if upstream is None:
        # Older turns named only a base; a single remote tip is unambiguous.
        tips = set(git(wt, "for-each-ref", "--format=%(objectname)", "refs/remotes/").split())
        upstream = tips.pop() if len(tips) == 1 else None
    if not upstream:
        return base
    code, fork = git_out(wt, "merge-base", head, upstream)
    if code != 0 or not fork or fork == base:
        return base
    return fork if git_out(wt, "merge-base", "--is-ancestor", base, fork)[0] == 0 else base


def rules_bytes(repo, rev, env=None):
    """The bytes of AGENTS.md at `rev` as a checkout holds it, Git's line-end conversion and
    filters applied: what a harness reads, not the stored blob, and read as bytes, since a text
    read would fold CRLF to LF.  None where `rev` has no AGENTS.md file -- none, or a link,
    whose text is a path -- and config.Error, with what git said, where it cannot be read."""
    entry = git(repo, "ls-tree", rev, "--", "AGENTS.md")
    if not entry or entry.startswith("120000 "):
        return None
    try:
        read = subprocess.run(["git", "-C", str(repo), "cat-file", "--filters", f"{rev}:AGENTS.md"],
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=local_cap(),
                              env=call_env(env))
    except subprocess.TimeoutExpired as exc:
        raise Stopped(f"git cat-file --filters {rev}:AGENTS.md was killed after {exc.timeout:g}s "
                      f"in {repo}") from exc
    if read.returncode != 0:
        raise config.Error(read.stderr.decode("utf-8", "replace").strip())
    return read.stdout


# Big5, for example, decodes A1 FE and A2 41 alike. Where the filesystem codec can
# lose a spelling, keep every non-ASCII byte as a surrogate all the way back to Git.
if sys.getfilesystemencoding() in ("utf-8", "ascii"):
    probe_decode = os.fsdecode
else:
    def probe_decode(raw):
        return raw.decode("ascii", "surrogateescape")


def restore_probe_checkout(lp):
    """Put back a checkout that an older ak, killed during a proof, left on another commit.

    Nothing writes this receipt any more: a proof runs in a throwaway copy (`worker.boxed`).
    Delete this in February 2027, when no run from before 2027 is resumed."""
    probe = lp.state["probe_checkout"]
    head, branch, label = probe["head"], probe["branch"], probe["label"]
    if "before_hex" in probe:
        before = {probe_decode(bytes.fromhex(value)) for value in probe["before_hex"]}
    else:
        # Older receipts folded newlines and replaced invalid UTF-8. Even an exact match
        # could be new output while the probe revision ignores the original draft.
        if any("\n" in p or "\ufffd" in p for p in probe["before"]):
            raise config.Error(f"ambiguous saved paths for {label}; checkout recovery is still pending")
        before = {probe_decode(p.encode("utf-8")) for p in probe["before"]}
    # The saved branch may ignore output that only the probe commit can list.
    reset_checkout(lp.wt, "HEAD", before)
    git(lp.wt, "checkout", "--quiet", branch or head, check=False)
    if git(lp.wt, "rev-parse", "HEAD", check=False) != head:
        git(lp.wt, "checkout", "--quiet", head, check=False)
    restored = (git(lp.wt, "rev-parse", "HEAD", check=False) == head
                and (not branch or git(lp.wt, "symbolic-ref", "--quiet", "--short",
                                       "HEAD", check=False) == branch)
                and git_out(lp.wt, "diff", "--quiet", "HEAD", "--")[0] == 0
                and not (set(dirty_paths(lp.wt, check=True)) - before))
    if not restored:
        lp.log(f"WARN the probe of {label} did not restore {branch or head[:12]} "
               "cleanly; checkout recovery is still pending")
        raise config.Error(f"could not restore the checkout after the probe of {label}")
    lp.state.pop("probe_checkout", None)
    lp.write()


def run_depth():
    value = os.environ.get("AK_RUN_DEPTH", "0")
    if not value.isascii() or not value.isdigit():
        raise config.Error("AK_RUN_DEPTH must be a non-negative integer")
    return int(value)


def run_child_env():
    """The next depth and the run's marker, including to a job thread's done-when commands."""
    state = getattr(_RUN_CONTEXT, "state", {})
    env = {**config.seatless_env(),
           "AK_RUN_CODE": str(config.REPO),
           "AK_RUN_DEPTH": str(state.get("run_depth", run_depth()) + 1),
           "AK_PARENT_RUN": state.get("parent_run") or state.get("run_id") or
                            os.environ.get("AK_PARENT_RUN", "")}
    if state.get("run_id"):
        # The marker every process of this run carries, so the run's end -- and every
        # killed turn, every retry and every finished gate -- finds them however detached.
        env[worker.RUN_MARKER] = (worker.run_marker(state["run_id"])
                                  + getattr(_RUN_CONTEXT, "process_suffix", ""))
    return integration_env(env)


def log_is_stdout(run_dir, stream="stdout"):
    """Whether the standard `stream` is the run's log: detached wakes already write the log;
    following it would feed it back into itself."""
    try:
        return os.path.samefile(run_dir / "log.txt", getattr(sys, stream).fileno())
    except (AttributeError, OSError, ValueError):
        return False


def run_streams(run_dir):
    """A run's standard streams that are its log (`run_dir`, where given) write UTF-8 into the
    same file, as the log is read back (`gate.wait_for_slot`), whatever encoding the terminal that
    launched the run handed down, and escape what is no text; any other that goes nowhere is
    `discarded`.  Set on the streams, not in the environment every tool of the run inherits."""
    for name in ("stdout", "stderr"):
        if run_dir and log_is_stdout(Path(run_dir), name):
            getattr(sys, name).reconfigure(encoding="utf-8", errors="backslashreplace")
        else:
            discarded(getattr(sys, name))


def discarded(stream):
    """`stream`, where it is /dev/null, escapes what its encoding cannot hold: nobody reads it, so
    nothing printed there may end the run.  A closed reader leaves stdout there (`tell`) for every
    ak the run enters again.  A stream someone reads keeps its encoding and handler, so a reader
    gets what was printed or a failure, never a path that names no file."""
    with suppress(AttributeError, OSError, ValueError):     # none, or no descriptor
        if os.path.samestat(os.fstat(stream.fileno()), os.stat(os.devnull)):
            stream.reconfigure(errors="backslashreplace")


def shown(text):
    """`text` with each byte that is no text, as a file's name may hold, spelled out (`\\xe9`): a
    strict stream or record refuses the byte itself."""
    return re.sub("[\udc80-\udcff]", lambda byte: f"\\x{ord(byte[0]) - 0xDC00:02x}", text)


def tell(line, flush=False):
    """Print `line`, spelling out what a strict stream refuses: neither a file's name nor a reader
    that left ends the work told of.  It waits in the buffer unless `flush`, as `print`'s does."""
    try:
        try:
            print(line, flush=flush)
        except UnicodeEncodeError:
            encoding = sys.stdout.encoding
            print(shown(line).encode(encoding, "backslashreplace").decode(encoding), flush=flush)
    except BrokenPipeError:
        # whoever read the launch stopped reading (`| head`): that ends the reading, never
        # the run, whose log keeps every line; later prints go nowhere
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        discarded(sys.stdout)


def say(message):
    """One line on standard output with its time, written through before this returns: a
    file there buffers whole blocks, and a log read while its process runs must be current."""
    line = f"[{datetime.now():%H:%M:%S}] {message}"
    tell(line, flush=True)
    return line


def logger(run_dir):
    def log(message):
        line = say(message)
        if not log_is_stdout(run_dir):
            with (run_dir / "log.txt").open("a", errors="backslashreplace") as fh:
                fh.write(line + "\n")

    def file_only(message):
        # Write directly to a regular run log without buffering into sys.stdout or blocking on a
        # FIFO, so a suppressed ENOSPC or stalled pipe never leaves exit 120 or a hung sampler.
        line = f"[{datetime.now():%H:%M:%S}] {message}\n"
        if log_is_stdout(run_dir):
            fd = sys.stdout.fileno()
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return
            sys.stdout.flush()
            with open(fd, "a", closefd=False, encoding="utf-8", errors="backslashreplace") as fh:
                fh.write(line)
            return
        flags = os.O_NONBLOCK | os.O_NOFOLLOW
        with open(Path(run_dir) / "log.txt", "a", encoding="utf-8", errors="backslashreplace",
                  opener=lambda path, mode: os.open(path, mode | flags)) as fh:
            if stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                fh.write(line)

    log.file_only = file_only
    return log


def git_bytes(repo, *args, env=None):
    """git's output with every byte kept (surrogateescape), names included: a carriage return or
    a byte that is not UTF-8 stays itself, and handed back to git names the same file.  `env`
    changes git's environment as in `tool_run`."""
    return _git_stdout(repo, *args, env=env).decode("utf-8", "surrogateescape")


def _git_stdout(repo, *args, env=None):
    return _read_git(repo, args, call_env(env))


def _read_git(repo, args, env):
    try:
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=local_cap(), env=env)
    except subprocess.TimeoutExpired as exc:
        raise Stopped(shown(f"git {' '.join(args[:2])} ran past {exc.timeout:g}s in {repo}"))
    if proc.returncode:
        detail = diagnostic(proc.stderr.decode(errors="replace").strip(), env)
        raise config.Error(shown(f"git {' '.join(args[:2])} failed in {repo}: {detail}"))
    return proc.stdout


def _git_dir(repo, *args, env=None):
    # Only Git's final LF is framing. The path itself uses the filesystem encoding.
    named = _git_stdout(repo, "rev-parse", *args, env=env)
    return Path(os.fsdecode(named.removesuffix(b"\n")))


def git_dir(repo, env=None):
    """The checkout's own absolute git directory."""
    return _git_dir(repo, "--absolute-git-dir", env=env)


def common_dir(repo, env=None):
    """The absolute git directory the checkout at `repo` shares with its linked worktrees."""
    return _git_dir(repo, "--path-format=absolute", "--git-common-dir", env=env)


METADATA_CAP = 1 << 20          # bytes of one Git layout file, Git's own .git file ceiling
_GETVERSION = (2 << 30) | (struct.calcsize("l") << 16) | (ord("v") << 8) | 1


def _stat_id(info, fd=None):
    # Generation survives same-tick reuse without tripping on dir writes; ctime backs it up.
    gen = None
    if fd is not None and sys.platform == "linux":
        with suppress(OSError):
            gen = fcntl.ioctl(fd, _GETVERSION, bytes(struct.calcsize("l")))
    return (info.st_dev, info.st_ino, gen, None if gen is not None else info.st_ctime_ns)


def _dir_identity(path):
    resolved = retention.resolved_directory(path)
    try:
        fd = os.open(resolved, os.O_RDONLY | os.O_DIRECTORY | os.O_NONBLOCK)
    except PermissionError:
        if not stat.S_ISDIR((info := os.stat(resolved)).st_mode):
            raise ValueError(f"not a directory: {resolved}")
        return resolved, _stat_id(info)
    try:
        return resolved, _stat_id(os.fstat(fd), fd)
    finally:
        os.close(fd)


def _metadata_input(path):
    linfo = os.lstat(path)
    # nonblocking: a FIFO would otherwise wait for a writer
    with open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK)) as fh:
        info = os.fstat(fh.fileno())
        data = fh.read(METADATA_CAP + 1) if stat.S_ISREG(info.st_mode) else None
        if data is None or len(data) > METADATA_CAP:
            raise ValueError(f"invalid layout file: {path}")
        return _stat_id(linfo), _stat_id(info, fh.fileno()), data


def checkout_layout(repo):
    """Snapshot an absolute checkout's local layout without running Git: None if uncertain or any
    required input is missing, oversized or special; else `(checkout, own, common, ...)`."""
    if not isinstance(repo, (str, Path)) or not os.path.isabs(repo):
        return None
    try:
        checkout, checkout_id = _dir_identity(repo)
        dot_lstat = os.lstat(dot := checkout / ".git")
        if stat.S_ISDIR(dot_lstat.st_mode):
            own, own_id, dot_input = *_dir_identity(dot), ("dir",)
        elif stat.S_ISLNK(dot_lstat.st_mode) and stat.S_ISDIR(os.stat(dot).st_mode):
            own, own_id, dot_input = *_dir_identity(dot), ("link", _stat_id(dot_lstat), os.readlink(dot))
        else:
            dot_file = _metadata_input(dot)
            own, own_id, dot_input = *_dir_identity(retention.git_pointer(checkout, dot_file[2])), ("file", dot_file)
        try:
            os.lstat(commondir := own / "commondir")
        except FileNotFoundError:
            common, common_id, commondir_input = own, own_id, None
        else:
            commondir_input = _metadata_input(commondir)
            common, common_id = _dir_identity(retention.git_pointer(own, commondir_input[2], b""))
        head_lstat = os.lstat(head := own / "HEAD")
        if stat.S_ISLNK(head_lstat.st_mode):
            if not (target := os.readlink(head)).startswith("refs/"):
                raise ValueError(f"invalid HEAD symlink: {head}")
            head_input = ("link", _stat_id(head_lstat), target)
        else:
            head_input = ("file", _metadata_input(head))
        return (checkout, own, common, (checkout_id, own_id, common_id,
                *_dir_identity(common / "objects"), *_dir_identity(common / "refs")),
                (dot_input, head_input, commondir_input))
    except (OSError, ValueError):
        return None


@contextmanager
def changing_common_dir(layout):
    """Keep the original checkout layout, allowing writes to its common directory."""
    checkout, own, common, (root_id, own_id, common_id, *rest), inputs = layout
    if common_id[2] is not None:
        yield lambda: layout
        return
    # Without an inode generation, only the open directory can supply a new
    # ctime without accepting a replacement at the same path.
    fd = os.open(common, getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY)
    try:
        if _stat_id(os.fstat(fd)) != common_id:
            raise ValueError("the common Git directory changed")

        def updated():
            current = _stat_id(os.fstat(fd))
            ids = root_id, current if own == common else own_id, current, *rest
            return checkout, own, common, ids, inputs

        yield updated
    finally:
        os.close(fd)


def _backlink(own, checkout):
    """The record by which a linked worktree's git directory `own` names its checkout's `.git`, as
    read: ValueError or OSError where that is not the one in `checkout`."""
    backlink = _metadata_input(own / "gitdir")
    # by its raw bytes: a Path would drop the end of `.git/` and `.git/.`
    parent, slash, name = os.fsdecode(backlink[2]).rstrip("\r\n").rpartition("/")
    if name != ".git" or not os.path.samefile(os.path.join(own, parent + slash), checkout):
        raise ValueError(f"{own} is not registered to {checkout}")
    return backlink


def _registration(repo):
    """All that registers the checkout at `repo`, as it reads now: its layout, its backlink where
    it is a linked worktree, and the shared and own settings.  ValueError or OSError where that
    already is no registration."""
    if not (layout := checkout_layout(repo)):
        raise ValueError(f"no checkout: {repo!r}")
    checkout, own, common, _, (*_, commondir) = layout
    backlink, settings = None, []
    if commondir is not None:
        backlink = _backlink(own, checkout)
        if not os.path.samefile(own.parent, common / "worktrees"):
            raise ValueError(f"{own} is not registered to {checkout}")
    for path in (common / "config", own / "config.worktree"):
        try:
            settings.append(_metadata_input(path))
        except FileNotFoundError:
            settings.append(None)
        except (OSError, ValueError):
            settings.append((b"[",))    # no setting parses so: refused, but only if Git reads it
    return layout, backlink, settings


_Integration = namedtuple("_Integration", "wt identity writing branch expected stop starting aborting",
                          defaults=(b"", (), (), (), False))


def _operation(own):
    stops = {name: how for how, names in STOPS.items() for name in names if os.path.lexists(own / name)}
    # Git keeps CHERRY_PICK_HEAD while committing each pick of a rebase, including during hooks.
    if "rebase-merge" in stops:
        stops.pop("CHERRY_PICK_HEAD", None)
    if not stops:
        return ()
    if len(stops) != 1:
        raise ValueError("multiple Git operations in progress")
    name, how = stops.popitem()
    path = own / name
    if how == "merge":
        marker = _metadata_input(path)
        return how, marker[2].strip(), marker
    if how != "rebase":
        raise ValueError(f"{how} in progress")
    # head-name lasts through later conflicts, but a second rebase replaces it.
    branch, onto, original = (_metadata_input(path / name) for name in ("head-name", "onto", "orig-head"))
    return how, onto[2].strip(), branch, original


def recorded_update(wt, branch, before, after, action):
    """Whether the last update of this branch was this exact rewrite, even across a restart."""
    latest = git(wt, "log", "-g", "-1", "--no-show-signature", "--format=%H%x00%gs", branch, "--")
    return (latest.startswith(after + "\0" + action)
            and git(wt, "rev-parse", "--verify", branch + "@{1}", check=False) == before)


def _pick_files(wt, listing, refs, env):
    # Check raw bytes even where a clean filter or core.filemode could hide a change.
    seen = {wt: retention.fingerprint(wt)}
    for line in filter(None, listing.split("\0")):
        entry, name = line.split("\t", 1)
        _, raw_mode, oid, _ = entry.split()
        if any(part in ("", ".", "..", ".git") for part in name.split("/")):
            raise ValueError("invalid pick path")
        mode, path = int(raw_mode, 8), wt / name
        for parent in path.parents:
            if parent in seen:
                break
            if not retention.safe(parent) or not parent.is_dir():
                raise ValueError(f"unsafe pick directory at {parent}")
            seen[parent] = retention.fingerprint(parent)
        if mode == 0o160000 and not _populated(wt, name):
            if path.exists():
                seen[path] = retention.fingerprint(path)
            continue
        info = path.lstat()
        seen[path] = retention._stat_fingerprint(info)
        if mode == 0o120000:
            if os.readlink(os.fsencode(path)) == _git_stdout(wt, "cat-file", "blob", oid):
                continue
        elif retention.matches_blob(path, info, mode, bytes.fromhex(oid)):
            continue
        raise ValueError(f"changed file at {path}")
    if _listing(wt, "ls-files", "--others", "--exclude-standard", "-z", env=env, check=True):
        raise ValueError("unexpected files in checkout")
    # Even an intermediate pick can overwrite an ignored file on the next rebase.
    extra = _listing(wt, "ls-files", "--others", "-z", env=env, check=True)
    if extra:
        paths = {Path(name) for name in extra.split("\0") if name}
        parents = {parent for path in paths for parent in path.parents}
        for ref in refs:
            restored = _listing(wt, "ls-tree", "-r", "--name-only", "-z", ref, check=True)
            for path in map(Path, filter(None, restored.split("\0"))):
                if path in parents or path in paths or not paths.isdisjoint(path.parents):
                    raise ValueError(f"extra file in the way of rebase at {path}")
    return seen


def _idle_pick(wt):
    # Git can close a lock before waiting for a hook. A lease alone misses that Git.
    processes = {p.name: p for p in retention.process_dirs() if p.name.isdigit()}
    if str(os.getpid()) not in processes:
        raise ValueError("cannot verify running Git processes")
    for proc in processes.values():
        with suppress(FileNotFoundError, ProcessLookupError):
            if (proc.stat().st_uid == os.getuid() and (proc / "comm").read_bytes().startswith(b"git")
                    and os.path.samefile(proc / "cwd", wt)):
                raise ValueError(f"a git may still hold the index at {wt}")


def _pick_index(wt, tmp, tree, base, refs, head, retry, locks, attached, seen):
    def entries(oid):
        return _listing(wt, "ls-tree", "-r", "-z", "--format=H %(objectmode) %(objectname) 0\t%(path)",
                        oid, check=True)

    # Abort restores the reviewed index before reattaching HEAD.
    staged = ("ls-files", "-v", "--stage", "-z")
    candidate, actual = entries(tree), _listing(wt, *staged, check=True)
    env = fresh = None
    if retry and not locks and actual == entries(head):
        candidate = actual
    elif attached:
        raise ValueError("abort did not restore the reviewed index")
    elif not retry or actual != candidate:
        if len(locks) != 2 or actual != entries(base):
            raise ValueError("changed Git index")
        fresh = tmp / "index"
        env = {"GIT_INDEX_FILE": str(fresh)}
        git(wt, "-c", "core.splitIndex=false", "read-tree", tree, env=env)
        if not retention.safe(fresh) or not fresh.is_file() or _listing(wt, *staged, check=True, env=env) != candidate:
            raise ValueError("cannot build the pick index")
        seen[fresh] = retention.fingerprint(fresh)
    seen.update(_pick_files(wt, candidate, refs, env))
    return fresh


def _pick_tree(wt, pick, tip, head, action, attached):
    # Rebase skips equivalent patches but keeps commits that started empty, even if marked equivalent.
    marked = git(wt, "rev-list", "--reverse", "--topo-order", "--no-merges", "--cherry-mark",
                 "--right-only", f"{tip}...{head}")
    series = []
    for line in marked.splitlines():
        oid = line[1:]
        if line.startswith("="):
            tree, parent = git(wt, "rev-parse", oid + "^{tree}", oid + "^^{tree}").splitlines()
            if tree != parent:
                continue
        series.append(oid)

    # Git moves a pick to done before applying it.
    done, todo = (_metadata_input(pick / name)[2].splitlines(keepends=True)
                  for name in ("done", "git-rebase-todo"))
    if (not done or len(done) + len(todo) != len(series)
            or any(not re.fullmatch(rb"pick " + oid.encode() + rb"( [^\n]*)?\n", line)
                   for oid, line in zip(series, done + todo))):
        raise ValueError("unexpected rebase commands")
    *prior, current = series[:len(done)]

    history = git(wt, "log", "-g", "--format=%H%x00%gs%x00%P%x00%T", "--no-show-signature", "HEAD", "--")
    entries = [line.split("\0") for line in history.split("\n") if line]
    # A previous abort can have reattached HEAD before it cleared the operation.
    offset = 0
    if attached:
        back = [head, f"rebase (abort): returning to {attached}"]
        while offset < len(entries) and entries[offset][:2] == back:
            offset += 1
        if not offset:
            raise ValueError("missing rebase abort")
    pos = offset
    while pos < len(entries) and entries[pos][1].startswith(f"{action} (pick):"):
        pos += 1
    if (len(entries) <= pos + 1 or entries[pos + 1][0] != head
            or entries[pos][:2] != [tip, f"{action} (start): checkout {tip}"]):
        raise ValueError("changed rebase start")

    def apply(base, oid):
        # A pick applies only the change from its original parent, even on a previously edited path.
        return git(wt, "merge-tree", "--write-tree", f"--merge-base={oid}^", base, oid)

    path = pick / "rewritten-list"
    if bool(prior) != os.path.lexists(path):
        raise ValueError("unexpected rewritten commits")
    rewritten = _metadata_input(path)[2].splitlines(keepends=True) if prior else []
    base = tip
    refs = {tip, head, *series}
    for oid, pair in zip(prior, rewritten, strict=True):
        tree = apply(base, oid)
        # A pick made redundant by a larger upstream change records the same HEAD without moving it.
        if pair == f"{oid} {base}\n".encode() and tree == entries[pos][3]:
            continue
        pos -= 1
        if pos < offset or entries[pos][2:] != [base, tree]:
            raise ValueError("changed rewritten commit")
        base = entries[pos][0]
        if pair != f"{oid} {base}\n".encode():
            raise ValueError("unexpected rewritten commits")
        refs.add(base)
    if pos != offset or check_integration() != (head if attached else base).encode():
        raise ValueError("unexpected rewritten commits")
    return base, apply(base, current), refs


def _recover_pick(wt, own, stop, tip, head, action, attached, stack):
    """Finish only the index write of the recorded pick, never edit the worktree."""
    pick = own / "rebase-merge"
    index, lock, auto = (own / name for name in ("index", "index.lock", "AUTO_MERGE.lock"))
    receipt = pick / "ak-recovery"
    names = set(os.listdir(own))
    commands = set(os.listdir(pick)) if pick.name in names else set()
    retry = receipt.name in commands
    if not retry and lock.name not in names and auto.name not in names:
        return
    if ((REDIRECTS - {"GIT_NO_REPLACE_OBJECTS"}) & tool_env().keys()
            or not re.fullmatch("ak-[0-9a-f]{32}", action)
            or not retention.safe(pick) or not pick.is_dir()):
        raise ValueError("cannot identify the interrupted pick")
    # Abort deletes rebase-merge wholesale, including interrupted preparations.
    known = {"done", "git-rebase-todo", "git-rebase-todo.backup", "head-name", "onto", "orig-head",
             "author-script", "msgnum", "end", "interactive", "no-reschedule-failed-exec",
             "drop_redundant_commits", "rewritten-list", receipt.name}
    if any(not name.startswith(action + ".") or not (pick / name).is_dir() for name in commands - known):
        raise ValueError("unexpected rebase files")
    inputs = [index, own / "logs/HEAD", own / "ORIG_HEAD", *(pick / name for name in commands & known)]
    inputs.extend(path for path in (lock, auto) if path.name in names)
    if not all(retention.safe(path) and path.is_file() for path in inputs):
        raise ValueError("unsafe rebase input")
    seen = {path: retention.fingerprint(path) for path in inputs}
    stack.enter_context(integration_checkout(wt, writing=True, stop=stop))
    if (integration.get().identity[1] != own
            or _metadata_input(own / "ORIG_HEAD")[2] != head.encode() + b"\n"
            or {"CHERRY_PICK_HEAD", "AUTO_MERGE"} & names
            or any(name.endswith(".lock") for name in names - {auto.name, lock.name})):
        raise ValueError("unexpected rebase commands")

    with ExitStack() as held:
        retention._lease(held.enter_context(retention.reading(index)), fcntl.F_RDLCK)
        locks = {path: held.enter_context(retention.reading(path)) for path in (auto, lock) if path in seen}
        for path, fd in locks.items():
            retention._lease(fd, fcntl.F_WRLCK)
            if retention._stat_fingerprint(os.fstat(fd)) != seen[path]:
                raise ValueError(f"changed lock at {path}")
        base, tree, refs = _pick_tree(wt, pick, tip, head, action, attached)
        if (not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", tree)
                or (lock in locks and os.read(locks[lock], 1))
                or (auto in locks and os.read(locks[auto], 66) != tree.encode() + b"\n")):
            raise ValueError("unexpected unfinished tree")

        # Remember both identities so a retry never claims a new lock.
        if retry:
            saved = _metadata_input(receipt)[2].splitlines()
            if (len(saved) != 4 or saved[:2] != [action.encode(), tree.encode()]
                    or any(path in locks and saved[n] != str(seen[path]).encode()
                           for n, path in enumerate((lock, auto), 2))):
                raise ValueError("changed recovery locks")
        elif len(locks) != 2 or lock.lstat().st_ctime_ns > auto.lstat().st_ctime_ns:
            raise ValueError("missing or changed Git locks")

        tmp = Path(held.enter_context(tempfile.TemporaryDirectory(dir=pick, prefix=action + ".")))
        fresh = _pick_index(wt, tmp, tree, base, refs, head, retry, locks, attached, seen)
        _idle_pick(wt)

        def unchanged():
            check_integration()
            if (not leased() or set(os.listdir(pick)) != commands | {tmp.name}
                    or any((path in seen) != os.path.lexists(path) for path in (auto, lock))
                    or any(retention.fingerprint(path) != value for path, value in seen.items())):
                raise ValueError("changed checkout")

        def leased(matches=lambda: True):
            return all(map(retention._write_leased, locks.values())) and matches()

        unchanged()
        if not retry:
            proof = tmp / "proof"
            proof.write_text(f"{action}\n{tree}\n{seen[lock]}\n{seen[auto]}\n")
            proof.rename(receipt)
            commands.add(receipt.name)
            seen[receipt] = retention.fingerprint(receipt)
        if fresh:
            fresh.replace(index)
            del seen[fresh]
            seen[index] = retention.fingerprint(index)
        for path in locks:
            if not retention.remove_tmp_file(path, seen.pop(path), guard=leased):
                raise ValueError(f"changed lock at {path}")
        unchanged()


def _check_branch_lock(wt, common, ref):
    # Git can report a successful abort and drop the rebase without reattaching HEAD.
    if ref != b"detached HEAD":
        with suppress(FileNotFoundError):
            (common / (os.fsdecode(ref) + ".lock")).lstat()
            raise config.Error(f"branch is locked at {wt}")


def abort_in_progress(wt, how):
    if not in_progress(wt, how):
        return 0, ""
    if how == "rebase":
        # A fixer can leave a revert inside the rebase. Git aborts both.
        own = git_dir(wt)
        try:
            for name in STOPS[how]:
                if os.path.lexists(own / name):
                    ref = _metadata_input(own / name / "head-name")[2].strip()
                    _check_branch_lock(wt, common_dir(wt), ref)
        except (OSError, ValueError) as exc:
            raise config.Error(f"cannot verify Git operation at {wt}: {exc}") from exc
    return git_out(wt, how, "--abort")


def abort_interrupted(wt, how, tip, branch, head, action):
    """Abort only the recorded integration. A rebase abort resets the original branch."""
    try:
        own = git_dir(wt)
        stop = _operation(own)
    except (OSError, ValueError) as exc:
        raise config.Error(f"cannot verify Git operation at {wt}: {exc}") from exc
    if not stop:
        return
    # Git updates the branch before running post-merge or post-rewrite and clearing the operation.
    current = git(wt, "rev-parse", "--verify", branch)
    attached = head_branch(wt)
    if (stop[:2] != (how, os.fsencode(tip))
            or (how == "merge" and attached != branch)
            or (how == "rebase" and (attached not in ("", branch)
                                     or stop[2][2].strip() != os.fsencode(branch)
                                     or stop[3][2].strip() != os.fsencode(head)))
            or (current != head and not recorded_update(wt, branch, head, current, action))):
        raise config.Error(f"unexpected or changed Git operation at {wt}")
    with ExitStack() as stack:
        if how == "rebase":
            try:
                _check_branch_lock(wt, common_dir(wt), os.fsencode(branch))
                _recover_pick(wt, own, stop, tip, head, action, attached, stack)
            except (OSError, ValueError) as exc:
                raise config.Error(f"cannot recover the interrupted rebase at {wt}: {exc}") from exc
        git(wt, how, "--abort")


def _integration_identity(wt, writing):
    try:
        (root, own, common, ids, (dot, head, shared)), backlink, settings = _registration(wt)
        if (b"[",) in settings:
            raise ValueError("unreadable Git settings")
        shallow = None
        if os.path.lexists(common / "shallow"):
            shallow = _metadata_input(common / "shallow")
        stop = _operation(own) if writing else ()
    except (OSError, ValueError) as exc:
        raise config.Error(f"cannot verify the Git checkout at {wt}: {exc}") from exc
    # GIT_NO_REPLACE_OBJECTS does not disable legacy grafts.
    if os.path.lexists(common / "info/grafts"):
        raise config.Error(f"cannot integrate with Git grafts in {common}")
    # Directory timestamps change as we work. HEAD and settings must be stable during discovery.
    dirs = tuple(key[:3] if isinstance(key, tuple) else key for key in ids)
    return (root, own, common, dirs, dot, shared, backlink, shallow), head, settings, stop


def check_target_objects(wt, tip):
    """A shallow server can return success with only part of the target history."""
    env = LOCAL_OBJECTS
    if (git(wt, "rev-parse", "--verify", f"{tip}^{{commit}}", env=env) != tip
            or git(wt, "cat-file", "-t", f"{tip}^{{tree}}", env=env) != "tree"):
        raise config.Error(f"cannot confirm target commit and tree at {tip}")
    # Git treats shallow boundaries as roots. Only history already in HEAD may stop there.
    shallow = integration.get().identity[-1]
    roots = git(wt, "-c", "core.commitGraph=false", "rev-list",
                "--max-parents=0" if shallow else "--quiet", tip, "--not", "HEAD", "--", env=env)
    if shallow and set(roots.encode().split()).intersection(shallow[2].lower().split()):
        raise config.Error(f"incomplete shallow history for {tip}")


def check_integration(env=None, *, hold_head=None):
    """Check the checkout and any stopped operation before Git or a worker starts, again while its
    settings are being written, TOOL_CAP seconds at most: every session's branches stand in the
    config of the one store, and a new one ended a merge that had passed (31 Dec 2026)."""
    if not (current := integration.get()):
        return
    until = time.monotonic() + TOOL_CAP
    while True:
        # Held to what the last look found: `git switch -c` writes its branch's settings, then HEAD.
        oid, current, settled = _look(current, env)
        if settled:
            break
        if time.monotonic() >= until:
            raise config.Error(f"Git settings kept changing during integration at {current.wt}")
    if hold_head is not None:
        integration.set(current if hold_head else current._replace(expected=()))
    return oid


def _look(current, env):
    """The commit the checkout is at, `current` held to all this look found, and whether the
    settings Git found it by stood still meanwhile. Whatever else moved is an error."""
    wt, identity, writing = current.wt, current.identity, current.writing
    root, own, common, *_ = identity
    layout, head, settings, stop = _integration_identity(wt, writing)
    changed = f"Git checkout changed during integration at {wt}"
    if layout != identity:
        raise config.Error(changed)
    env = env or tool_env()
    args = ("rev-parse", "--path-format=absolute", "--absolute-git-dir", "--show-toplevel",
            "--git-common-dir", "HEAD", "--symbolic-full-name", "HEAD")
    # A symlink in core.worktree can move without any change to the configuration file.
    found = _read_git(wt, args, env)
    paths, oid, branch, _ = found.rsplit(b"\n", 3)
    if paths != os.fsencode(f"{own}\n{root}\n{common}") or found != _read_git(wt, args, env):
        raise config.Error(f"Git found a different checkout at {wt}, check core.worktree")
    # A copied gitfile adopts the caller's cwd. Separate storage must name its own root.
    if writing and own == common and own != root / ".git":
        if _read_git(own, ("rev-parse", "--show-toplevel"), env) != os.fsencode(root) + b"\n":
            raise config.Error(f"{own} is not registered to {wt}")
    # A fixer may finish before a retry or handover. Only Git can start a new operation.
    if stop != current.stop and (current.expected or stop[:2] != current.starting[:2]):
        raise config.Error(f"unexpected or changed Git operation at {wt}")
    if stop and stop[0] == "rebase":
        _, _, name, original = stop
        ref, old = name[2].strip(), original[2].strip()
        if branch != b"HEAD" and not (current.aborting and branch == ref and oid == old):
            raise config.Error(changed)
        if current.starting and old != current.starting[2]:
            raise config.Error(changed)
        if ref != b"detached HEAD":
            branch = ref
            if current.aborting:
                _check_branch_lock(wt, common, ref)
            # Abort would reset this branch even if it moved while HEAD was detached.
            args = ("rev-parse", os.fsdecode(ref), "--symbolic-full-name", os.fsdecode(ref))
            if _read_git(wt, args, env) != old + b"\n" + ref + b"\n":
                raise config.Error(changed)
    after = _integration_identity(wt, writing)
    if (after != (layout, head, after[2], stop)
            or (current.branch and branch != current.branch)
            or (current.expected and (head, found) != current.expected)):
        raise config.Error(changed)
    return oid, current._replace(branch=branch if writing else b"", stop=stop, starting=(),
                                 expected=(head, found)), after[2] == settings


@contextmanager
def moving_head(git=(), args=(), env=None):
    """Allow an edit on the same branch and pin its result even on interruption."""
    current = integration.get()
    if (not current or not current.writing or git and (
            args[0] == "merge-tree" or git[1:2] != ["-C"] or Path(git[2]).absolute() != current.wt)):
        check_integration()
        yield
        return
    oid = check_integration(env, hold_head=False)
    if args and not current.stop and not args[-1].startswith("-"):
        integration.set(integration.get()._replace(starting=(args[0], os.fsencode(args[-1]), oid)))
    try:
        yield
    finally:
        check_integration(hold_head=True)


@contextmanager
def integration_checkout(wt, *, writing=False, failed=None, stop=()):
    """Require Git discovery to keep finding this registration, including in child commands."""
    wt = Path(wt).absolute()
    identity = _integration_identity(wt, writing)[0]
    token = integration.set(_Integration(wt, identity, writing, stop=stop, aborting=bool(stop)))
    try:
        check_integration(hold_head=True)
        _refuse_enclosing(wt, identity[1], {})
        yield
        try:
            check_integration()
        except config.Error as exc:
            if isinstance(exc, Stopped) or not (failed and failed()):
                raise
    finally:
        integration.reset(token)


def _registration_config(listing, own):
    """The settings of a `git config -z --list` that Git reads to find a worktree, as a config
    file.  A relative core.worktree starts at `own`, so it is written out in full."""
    def quoted(text):
        return b'"%s"' % text.replace(b"\\", b"\\\\").replace(b'"', b'\\"').replace(b"\n", b"\\n")

    lines = []
    for entry in listing.split(b"\0"):
        key, valued, value = entry.partition(b"\n")
        section, _, rest = key.partition(b".")
        if section != b"extensions" and key not in (
                b"core.repositoryformatversion", b"core.bare", b"core.worktree"):
            continue
        if key == b"core.worktree" and value and not value.startswith(b"/"):
            value = os.path.join(os.fsencode(own), value)
            if not os.path.isdir(value):
                value = b""         # Git refuses this one too, unless a later one replaces it
        sub, dotted, name = rest.rpartition(b".")
        lines.append(b"[%s%s]\n%s%s\n" % (section, b" " + quoted(sub) if dotted else b"", name,
                                          b" = " + quoted(value) if valued else b""))
    return b"".join(lines)


def _registered_root(layout, _backlink, settings):
    """Whether Git, given what `_registration` read, finds the checkout to be its own root.  It
    reads private copies, so nothing put in a file's place since can hang or mislead it."""
    checkout, own, _, (*_, objects, _, refs, _), (_, head, commondir) = layout

    def asked(git_dir, *args, data=b""):
        # Not `tool_env`, which reads the adapters: this git needs no more than its program.
        # `-C` and not `cwd`, from which a relative PATH would be looked up.
        env = {"PATH": os.environ.get("PATH", os.defpath), "GIT_DIR": str(git_dir),
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        try:
            proc = run_capped(["git", "-C", str(checkout), *args], local_cap(), data=data,
                              stdin=subprocess.PIPE, env=env)
        except subprocess.TimeoutExpired as exc:
            raise Stopped(f"git {args[0]} ran past {exc.timeout:g}s for {checkout}") from exc
        return None if proc.returncode else proc.stdout

    with tempfile.TemporaryDirectory() as tmp:
        private = shared = Path(tmp)
        if commondir is not None:
            (shared := private / "shared").mkdir()
            (private / "commondir").write_bytes(b"shared\n")
        if head[0] == "link":
            (private / "HEAD").symlink_to(head[2])
        else:
            (private / "HEAD").write_bytes(head[1][2])
        (shared / "objects").symlink_to(objects)
        (shared / "refs").symlink_to(refs)
        for copy, source in zip((shared / "config", private / "config.worktree"), settings):
            if source is not None:
                listing = asked(os.devnull, "config", "--no-includes", "--file", "-", "-z",
                                "--list", data=source[-1])
                copy.write_bytes(b"[" if listing is None else _registration_config(listing, own))
        return asked(private, "rev-parse", "--show-toplevel") == os.fsencode(checkout) + b"\n"


def registered_checkout(repo):
    """Whether `repo`, an absolute path, is the root of a local Git worktree by its registration
    alone: its `.git`, the Git directories that names, and their own settings, no include's."""
    try:
        before = _registration(repo)
        # Judged twice, between equal reads: core.worktree may lead through a link no read holds.
        return all(_registered_root(*before) and _registration(repo) == before for _ in range(2))
    except (OSError, ValueError):
        return False


def patch_args(command, *args):
    """git's arguments for `command`'s patch (diff, log) as Git prints it itself, whatever the
    user's config says of quoting, prefixes, drivers and submodules, for `patch_files`."""
    return ("-c", "core.quotePath=false", command, "-U0", "--find-renames", "--no-color",
            "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/",
            "--submodule=short", *args)


def patch_files(patch):
    """Each file of a patch made with `patch_args`, as (old path, new path, its hunks' lines),
    a path None where that side is not a file.  A file's header names its sides, where Git
    quotes a name holding a quote, a backslash or a control character C-style and ends one
    holding a space with a tab, and its hunks hold the lines; a content line never starts a
    line of the patch bare, so neither the file split nor the first hunk's mark can land
    inside one."""
    for chunk in ("\n" + patch).split("\ndiff --git ")[1:]:
        header, _, body = chunk.partition("\n@@")
        yield _patch_name(header, "---", "a/"), _patch_name(header, "+++", "b/"), body.split("\n")


def _patch_name(header, mark, prefix):
    """The path a patch's file header gives the side `mark` names, or None for /dev/null."""
    found = re.search(rf"^{re.escape(mark)} (.*?)\t?$", header, re.M)
    name = found.group(1) if found else ""
    if name.startswith('"'):
        name = codecs.escape_decode(name[1:-1])[0].decode(errors="replace")
    return name[len(prefix):] if name.startswith(prefix) else None


def declared(wt, key, *, strict=False):
    """The checkout's declaration, with a missing suite inferred from HEAD."""
    return _checkout_value(wt, key, strict=strict, infer=True)


def _checkout_value(wt, key, *, strict=False, infer=False):
    path = Path(wt) / "AGENTS.md"
    try:
        if key == "tests":
            text = ""
            with (suppress(FileNotFoundError), config.open_regular(path, nofollow=True) as raw,
                  io.TextIOWrapper(raw, errors="replace") as file):
                text = file.read()
        else:
            text = path.read_text(errors="replace")
    except OSError as exc:
        if not strict:
            return None
        try:
            mode = path.lstat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            if isinstance(exc, (FileNotFoundError, NotADirectoryError)):
                return None
            raise
        if isinstance(exc, IsADirectoryError) and stat.S_ISDIR(mode):
            return None
        raise
    line = front_value(text, key)
    if infer and key == "tests" and line is None:
        return declared_at(wt, "HEAD", key)
    return line


def front_values(text, key):
    """Each of `key`'s values in order, empty for `tests: none` and `health: none`."""
    match = FRONT.match(text)
    values = []
    for line in match.group(1).splitlines() if match else ():
        name, sep, value = line.strip().partition(":")
        if sep and name.strip() == key and value.strip():
            value = value.strip()
            values.append("" if key in ("tests", "health") and value == "none" else value)
    return values


def front_value(text, key):
    """`key`'s first value, None if missing, or empty for `tests: none` and `health: none`."""
    return next(iter(front_values(text, key)), None)


def _suite_oid(wt, ref, env):
    # Neither show-ref --verify nor peeling the ref distinguishes a missing commit
    # from a missing ref. Only the latter leaves the suite up to the checkout.
    if ref.startswith("refs/") and not re.search(r"[~^:]|@\{", ref):
        listing = git(wt, "for-each-ref", "--count=1", "--format=%(refname) %(objectname)",
                      ref, env=env)
        name, _, oid = listing.partition(" ")
        return oid if name == ref else None  # the pattern also matches descendants
    code, oid = git_out(wt, "rev-parse", "--verify", "--quiet", "--end-of-options", ref, env=env)
    if code == 1:
        # A missing commit or tree on the way answers the same. Reading only what the last step
        # needs raises on one; otherwise the expression names nothing. As Git splits it, a path
        # starts at the first colon outside braces.
        step = re.fullmatch(r"((?:[^:{]|\{[^}]*\})+)(~|\^\{/|\^\{|\^|:)(.*)", ref, re.S)
        if step and (oid := _suite_oid(wt, step[1], env)):
            walk = {"~": ["--first-parent"], "^": ["--no-walk"], "^{/": []}.get(step[2])
            if walk is None:
                path = [step[3]] if step[2] == ":" and step[3] else []
                git(wt, "ls-tree", "--full-tree", oid, "--", *path, env={**env, **EXACT_PATHS})
            else:
                git(wt, "rev-list", "--quiet", *walk, oid, "--", env=env)
        return None
    if code:
        raise config.Error(f"git rev-parse failed in {wt}: {diagnostic(oid, env)}")
    return oid


def suite_at_tip(wt, oid, env, text):
    """Prefer the tests line, including none, over the suite in the very same tree."""
    line = front_value(text, "tests")
    if line is not None:
        return line
    env = {**env, **LOCAL_OBJECTS}
    suite = suite_entry.discover(lambda *paths: _tracked_files(wt, oid, env, *paths, decode=bytes),
                                 lambda native=False: None if native else _flat_suite(wt, oid, env),
                                 mode=lambda path: git(wt, "ls-tree", "-z", "--full-tree", oid, "--", path,
                                                       env={**env, **EXACT_PATHS}).partition(" ")[0])
    # Only the background check looks for plain Python tests beside a native Node script.
    return suite == suite_entry.NODE_TEST and _background_suite(wt, oid, env) or suite


def _flat_suite(wt, oid, env):
    entries = git(wt, "ls-tree", "-rz", "--full-tree", oid, env=env, decode=os.fsdecode)
    blobs = {}
    for entry in entries.split("\0")[:-1]:
        meta, _, path = entry.partition("\t")
        mode, kind, blob = meta.split()
        if mode not in ("100644", "100755") or kind != "blob":
            return None  # A link or submodule could hide another suite.
        blobs[path] = blob
    paths = suite_entry.unittest_paths(blobs)
    if not paths:
        return None
    if any(path.endswith(".py") and not path.startswith(("tests/test_", "tests/__init__.py")) for path in paths):
        return _background_suite(wt, oid, env)
    request = "".join(f"{blobs[path]}\n" for path in paths).encode()
    stream = io.BytesIO(git(wt, "cat-file", "--batch", env=env, data=request, decode=bytes))
    sources = {}
    for path in paths:
        header = stream.readline().split()
        if len(header) != 3 or header[:2] != [blobs[path].encode(), b"blob"]:
            raise config.Error(f"cannot read {path} at {oid}")
        sources[path] = stream.read(int(header[2]))
        if stream.read(1) != b"\n":
            return None
    return suite_entry.flat_suite(sources)


def _background_suite(wt, oid, env):
    """The background check refuses some trees and rules that launch reads. Only tests/test_*.py
    projects already rely on the difference, so for any other module name its rules decide."""
    from . import verification_history     # verification_history imports this module

    # Each read below stops on anything Git says on stderr, where a trace would go too. Git's own
    # configuration can also ask for a trace2 one, and only these variables turn that off.
    traces = {"GIT_TRACE2", "GIT_TRACE2_EVENT", "GIT_TRACE2_PERF",
              *(name for name in (*os.environ, *env) if name.startswith("GIT_TRACE"))}
    quiet = {**env, **dict.fromkeys(traces, "0")}

    def read(*args, input=b""):
        code, out, err = tool_run(["git", "-C", str(wt), *args], env=quiet, decode=bytes, data=input)
        # The background check takes a failed read for no suite, and then the checkout's own line
        # would stand in. Git can exit 0 for a missing object or a broken object store.
        missing, replies = False, io.BytesIO(out if input and code == 0 else b"")
        for head in replies:
            missing |= head.endswith(b" missing\n")
            if "--batch" in args and not missing:
                replies.seek(int(head.split()[2]) + 1, os.SEEK_CUR)     # a file's own text is no reply
        if code != 0 or err or missing:
            raise (Stopped if stopped(code, err) else config.Error)(
                shown(f"cannot read {oid} in {wt}: {diagnostic(err.strip(), env) or 'missing objects'}"))
        return subprocess.CompletedProcess(args, 0, out, b"")

    return verification_history.tree_suite(read, git(wt, "rev-parse", "--verify", f"{oid}^{{tree}}", env=env))


def _suite_at(wt, ref, env, *, checkout=False):
    """Only an explicit checkout line can stand in for a target without a suite."""
    if (env or {}).get("GIT_DIR") or os.path.lexists(Path(wt) / ".git"):
        env = {**_worktree_env(wt), **(env or {}), **LOCAL_OBJECTS, "GIT_NO_REPLACE_OBJECTS": "1"}
        try:
            oid = _suite_oid(wt, ref, env)
        except (Stopped, OSError):
            if checkout and ref.startswith("refs/") and (line := _checkout_value(wt, "tests")) is not None:
                return line
            raise
        if oid:
            suite = suite_at_tip(wt, oid, env, _tracked_agents(wt, oid, env))
            if suite is not None:
                return suite
    return _checkout_value(wt, "tests") if checkout else None


def declared_at(wt, ref, key, env=None):
    """`key`'s value in the front matter of AGENTS.md at `ref`, or None.

    Once the target resolves, losing its tests to a failed read must stop the check.
    Other keys still treat a failed read as no declaration.
    """
    if key == "tests":
        return _suite_at(wt, ref, env)
    try:
        text = git(wt, "show", f"{ref}:AGENTS.md", check=False, env=env)
    except Exception:
        return None
    if not text:
        return None
    return front_value(text, key)


def project_answer(command, checkout, wait, what):
    """A project's own `command` in `checkout`: (its JSON answer, "") or (None, the one line saying
    why, calling it `what`).  Its stdin is nothing, so an ssh in it never reads the keys, and it
    carries no seat's name (`config.owner_env`): an ssh in it is never the live host reached by
    a seat the screen was opened in (`guard.reached_live`).

    It runs in a session of its own, and one past `wait` seconds is killed with everything it
    started: the shell alone would leave its ssh going, and a `set` said to have failed could
    still flip the switch after it.
    """
    try:
        with subprocess.Popen(command, shell=True,
                              cwd=checkout, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
                              env=config.owner_env(), start_new_session=True) as proc:
            try:
                out, err = proc.communicate(timeout=wait)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                return None, f"{what}: no answer in {wait} s"
    except OSError as exc:
        return None, f"{what}: {exc}"
    said = err.strip().splitlines()
    if proc.returncode:
        return None, said[-1] if said else f"{what} exited {proc.returncode}"
    try:
        return json.loads(out), ""
    except ValueError:
        return None, f"{what} answered no JSON"
