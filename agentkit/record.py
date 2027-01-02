"""Run records: reads, stop-safe writes, recovery locks and process ownership.

One process never takes over another run's record (its pid, its stop, its ending): it leaves a
verdict in that record and wakes its owner to act.
"""

import codecs
import contextvars
import copy
import errno
import fcntl
import hashlib
import itertools
import json
import math
import os
import stat
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

from . import config, host, look, parsed

SILENCE_MINUTES = 20            # no command output or harness event for this long is a death
CEILING_HOURS = 6               # the whole done-when list, even if it keeps printing
_RECOVERY_HELD = threading.local()   # each recovery or delivery lock this thread is in: what its release runs
_SHARED = contextvars.ContextVar("record._SHARED", default=None)   # `share_strings`' json hook
_RUN_TEMP = "run.tmp"
DELIVERY_TEMP = "delivery.tmp"
RECOVERY_LOCK = "recovery.lock"
DELIVERY_LOCK = "delivery.lock"
SCRATCH = ".ak-scratch"    # its maker, in a temporary folder of a run's folder (`scratch`)
# A PR decision's line typed into a seat and not yet seen sent (`watch.sent_pending`): an older
# copy put back would have its Enter pressed again, so a whole save never writes it (`save_state`).
DELIVERY_ONLY = ("decision_typed",)
# The state word a run's record holds, grouped by what the rest of ak asks of it. A new
# word joins its groups here; a tuple of state words anywhere else is a second copy.
ACTIVE = ("queued", "running")              # a loop is working the run, or is about to
FAILED = ("fail", "error", "blocked")       # ended with nothing delivered, and not by choice
ENDED = ("pass", *FAILED, "stopped", "not_needed")
JUDGED = ("pass", "fail", "blocked")        # ended with a verdict on the work itself
GOING = (*ACTIVE, "waiting", "exhausted", "stalled", "waiting_login")   # resumes itself


class StopRequested(Exception):
    """A stop landed while this attempt still ran: the disk already says `stopped`.

    Raised by `save_state` when it would overwrite a deliberate end, so a job thread
    whose children were just killed aborts instead of saving `running` back over it.
    Never user-facing: `drive` catches it and keeps the record as the stop left it.
    """



def branch_gone(state):
    """Whether the run's local branch went with its checkout. A confirmed deletion wins
    over an earlier save. Only infer from the ending without a recorded outcome."""
    if state.get("branch_removed"):
        return True
    if state.get("branch_kept") and state["branch_kept"] == state.get("branch"):
        return False
    return ((state.get("state") == "stopped" and not state.get("stop_kept"))
            or state.get("state") == "not_needed" or state.get("merged") is True)


def text(state, *keys):
    """The first nonblank string under these names, as recorded."""
    for key in keys:
        value = state.get(key)
        if isinstance(value, str) and value.strip():
            return value


def finite_number(value):
    """Whether `value` is a finite int or float convertible to float, a bool being none."""
    try:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    except OverflowError:
        return False


def same_timestamp(left, right):
    """Reading the same NaN twice must not look like a new attempt."""
    return left == right or (isinstance(left, float) and isinstance(right, float)
                             and math.isnan(left) and math.isnan(right))


MERGE_SHA = ("merge_sha", "merge_commit", "merge_commit_sha")    # today's name, then older runs'
PREFLIGHT_PR_COMMITS = "preflight_pr_commits"                    # diagnostic base/head from preflight


def merge_sha(state):
    """The recorded merge commit, including the names older runs used."""
    sha = text(state, *MERGE_SHA)
    return sha.strip() if sha else None


def _writable(value):
    try:
        str(value)
    except ValueError:
        return hex(value)
    return value


def _rename_policy(state):
    """A current name wins unless only the older name holds a readable limit."""
    policy = state.get("policy")
    if not isinstance(policy, dict):
        return None
    if config.POLICY_RENAMES.keys() & policy.keys():
        readable = kept_policy(state)
        for old, new in config.POLICY_RENAMES.items():
            if old in readable and new not in readable:
                policy.pop(new, None)
        config.rename_policy(policy)
    return policy


def record_limits(state):
    """Migrate old receipts without reviving task-specific time budgets."""
    for key in ("done_when_minutes", "turn_hours", "stall_minutes"):
        state.pop(key, None)
    if (policy := _rename_policy(state)) is not None:
        # json writes a number in decimal, which Python refuses past sys.get_int_max_str_digits,
        # and a host's POLICY numbers have no top: one that long is kept in hex, as config.toml
        # keeps it (config.whole), a string every reader of run.json parses; `kept_policy`
        # reads it back.
        state["policy"] = {key: _writable(value) for key, value in policy.items()}
    state.setdefault("silence_minutes", SILENCE_MINUTES)
    state.setdefault("ceiling_hours", CEILING_HOURS)


def _state(path):
    return _parsed(path.read_text())


@contextmanager
def share_strings():
    """Records parsed meanwhile on this thread keep each equal key and string once between them.
    A pool kept past this read would hold every old history's text."""
    pool = {name: name for name in config.POLICY_RENAMES.values()}   # what a migration puts in
    token = _SHARED.set(lambda pairs: {pool.setdefault(key, key): _shared(value, pool)
                                       for key, value in pairs})
    try:
        yield
    finally:
        _SHARED.reset(token)
        pool.clear()        # whatever still holds the hook (a traceback) holds no text


def _shared(value, pool):
    if isinstance(value, str):
        return pool.setdefault(value, value)
    if isinstance(value, list):     # the parser's own; each dict in it is already shared
        value[:] = [_shared(item, pool) for item in value]
    return value


def _parsed(text):
    hook = _SHARED.get()
    try:
        state = json.loads(text, object_pairs_hook=hook)    # None: the plain parse, frame for frame
    except RecursionError:
        if hook is None:
            raise
        state = json.loads(text)    # the hook's frames ran out first: a plain parse reaches deeper
    if isinstance(state, dict):
        _rename_policy(state)
        return state


GONE = errno.ENOENT, errno.ENOTDIR, errno.EISDIR, errno.ELOOP   # a run no retry reads: none, or a loop


def _regular(path):
    # Checking before open leaves a race with a pipe replacing the record.
    with open(path, opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK)) as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            return None, None, False
        return parsed.measure(file.fileno, lambda: _parsed(file.read()))


def _read_regular(path, *, nofollow=False):
    """Read a regular receipt without waiting on a pipe."""
    # Open directly with os.open: open(..., opener=...) audits the path before opener adds O_NONBLOCK.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | (os.O_NOFOLLOW if nofollow else 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path} is no regular file")
        os.set_blocking(fd, True)
        file = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with file:
        return file.read().decode()


def read_state(run_dir, shared=False, strict=False, *, nonblocking=False, reuse=False, nofollow=False):
    """The run's record, None for none or an unreadable one; `shared` is what it held when last
    parsed while it has not changed since (`parsed`), every reader's, so its caller only reads it.
    With `reuse`, borrow a current parse for reading only. A miss keeps no new parse.
    With `nonblocking`, share only regular files so a pipe cannot stall the census.
    With `nofollow`, read only a regular file without following links or blocking on a pipe.
    With `strict`, one that a retry may read raises."""
    try:
        if nofollow:
            return _parsed(_read_regular(Path(run_dir) / "run.json", nofollow=True))
        if nonblocking:
            return parsed.read(os.path.join(run_dir, "run.json"), _state, from_open=_regular)
        if shared:
            return parsed.read(os.path.join(run_dir, "run.json"), _state, from_text=_parsed)
        if reuse and (state := parsed.current(os.path.join(run_dir, "run.json"), _state)) is not None:
            return state
        return _state(run_dir / "run.json")
    except (OSError, ValueError, RecursionError) as error:
        if strict and isinstance(error, OSError) and error.errno not in GONE:
            raise
        return None


def state_absent(run_dir, *, lock=...):
    """Only a missing run directory or a real one without a run.json entry proves absence.
    At publication the lock must still cover that directory: a restore can replace it
    while the tick waits to write history."""
    try:
        try:
            fd = os.open(run_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return True
        try:
            os.lstat("run.json", dir_fd=fd)
        except FileNotFoundError:
            if lock is ...:
                return True
            return (lock is not None
                    and os.path.samestat(os.fstat(lock.fileno()), os.stat(RECOVERY_LOCK, dir_fd=fd))
                    and os.path.samestat(os.fstat(fd), os.lstat(run_dir)))
        finally:
            os.close(fd)
    except (OSError, ValueError):
        pass
    return False


def saved(run_dir):
    """`read_state(run_dir)`; in a pass, as its first ask on this thread found it (`look`) or
    this thread last wrote it (`_write_state`), so only read: a listing and the history beside
    it open each record once."""
    return look.once(_seen(run_dir), lambda: read_state(Path(run_dir)))


def _seen(run_dir):
    """What a pass keeps a run's record under (`saved`)."""
    return "run record", Path(run_dir)


# The numbers a run's record held when records began to keep them (`run.prepare`).
FIRST_KEPT = ("review_rounds", "executor_lines", "orchestrator_lines")


def kept_policy(state):
    """Every readable launch limit, including numbers `record_limits` kept in hex."""
    policy = state.get("policy")
    if not isinstance(policy, dict):
        return {}
    kept = {}
    for key, value in policy.items():
        if isinstance(value, str) and value.startswith("0x"):
            try:
                value = int(value, 16)
            except ValueError:
                continue
        if (type(value) is int and value >= 0) or (key.endswith("_lines") and value == "no limit"):
            kept[key] = value
    return kept


def policy_of(state):
    """Only records from before saved limits inherit the host's FIRST_KEPT numbers.
    Otherwise each missing or unreadable launch limit takes ak's default."""
    if state.get("policy") in (None, {}):
        return config.host_policy(keys=FIRST_KEPT)
    return {**{key: default for key, (default, *_) in config.POLICY.items()}, **kept_policy(state)}


def review_off(state):
    """Whether the run reviews nothing: zero review rounds, or a task, a job's too, or an own-PR
    launch, marked or naming its writer (`run.pr_writer`), bound to no reviewers.  It picks no
    reviewer and has one round."""
    if kept_policy(state).get("review_rounds") == 0:
        return True
    return (state.get("reviewers") == []
            and (state.get("own_pr") is True or bool(state.get("own_orchestrator"))
                 or (not state.get("review_pr") and state.get("own_pr") is not False)))


def no_review(state):
    """Whether the run delivers without reviewer evidence: under `review_off`, or with a change
    its last round found touching only paths its target marks checks-only (`roundloop.review`)."""
    return review_off(state) or state.get("checks_only") is True


def round_shown(state):
    """The round every display of a run counts: its last recorded (`round_summaries`), or one a
    step began past its own number (`step_round`, an extra round: `transitions.extra_round`),
    whichever is later.  A review its budget refused never began a step, so it is never one."""
    done = len(state.get("round_summaries") or [])
    begun = state.get("step_round") or 0
    return max(done, begun) if state.get("rounds") and begun > state["rounds"] else done


def run_paths(path, fd=None, *, skipped=None, strict=False):
    # Sorted as strings: comparing thousands of Paths was most of a tick's reads of the runs.
    paths = []
    with os.scandir(path if fd is None else fd) as entries:
        for entry in entries:
            try:
                if entry.is_dir():
                    paths.append(entry.path)
            except OSError as error:
                if strict and error.errno not in GONE:
                    raise
                if skipped is not None:
                    skipped.append(entry.name)
    if fd is not None:
        # Descriptor scans give bare names, always as text.
        prefix = os.path.join(os.fsdecode(path), "")
        paths = [prefix + name for name in paths]
        if isinstance(os.fspath(path), bytes):
            paths = list(map(os.fsencode, paths))
    paths.sort()
    return paths


def _run_paths(strict=False):
    try:
        return run_paths(config.RUNS, strict=strict)
    except FileNotFoundError:
        return []


def run_dirs(strict=False, *, paths=True):
    names = _run_paths(strict)
    return [Path(name) for name in names] if paths else names


def runs_entries(prefix, suffix=""):
    """Entries in `config.RUNS` starting with `prefix` and ending with `suffix`, as Paths.

    Filters `os.scandir` entries as they arrive so memory scales with the matches rather than
    every run directory, and closes the scan before returning so callers never hold the directory
    descriptor while opening a matched file.
    """
    runs, minimum = config.RUNS, len(prefix) + len(suffix)
    if sys.version_info < (3, 13) and not runs.is_dir():
        return []
    try:
        with os.scandir(runs) as entries:
            return [Path(entry.path) for entry in entries
                    if (name := entry.name).startswith(prefix)
                    and (not suffix or (len(name) >= minimum and name.endswith(suffix)))]
    except (OSError if sys.version_info >= (3, 12) else PermissionError):
        return []


def named_runs(exclude=None):
    """Each run path with its current compact fields if held. Missing or changed ones need a read."""
    _prime_named()
    excluded = _name(exclude) if exclude is not None else None
    for directory in _run_paths():
        if excluded is None or _name(directory) != excluded:
            yield directory, parsed.current(os.path.join(directory, "run.json"), _named)


def sweep_records():
    """A read-only pass, reusing whole records the tick already has without retaining any more."""
    for directory in run_dirs():
        if state := read_state(directory, reuse=True):
            yield directory, state


def runs_now(strict=False, *, paths=True):
    """Every run's (directory, record), those with a readable one, each every reader's
    (`read_state`), so only read: each record's stat asked now, and parsed again only once its
    file changed since this process last parsed it.  With `strict`, a run that a retry may read
    raises, whether its listing or its record failed.  With `paths=False`, directory stays the
    text path `_run_paths` returned, so a caller narrowing first builds `Path`s only for what it
    keeps."""
    directories = run_dirs(strict) if paths else run_dirs(strict, paths=False)
    return [(directory, state) for directory in directories
            if (state := read_state(directory, shared=True, strict=strict)) is not None]


def runs(*, paths=True):
    """`runs_now()`; in a pass, as its first ask on this thread found them (`look`), always with
    `Path` directories so every reader in the pass shares one list."""
    return runs_now(paths=False) if not paths and not look.passing() else look.once("runs", runs_now)


# A peer still counts for attendance and supersession. Only a whole record can carry
# ownership into the view: a rename during use could otherwise promote a summary.
_PEER_FIELDS = {"repo": (str,), "run_id": (str,), "title": (str,), "merged": (bool,), "from": (str,),
                "finished_at": (int, float), "started_at": (int, float),
                "task": (str,), "unattended": (bool,)}
_SEAT_FIELDS = {**_PEER_FIELDS, "launched_session": (str,), "session": (str,)}


def valid_seat_summary(state):
    return state.keys() == _SEAT_FIELDS.keys() and all(
        value is None or type(value) in _SEAT_FIELDS[key]
        and (not isinstance(value, float) or math.isfinite(value))
        for key, value in state.items())


def seat_summary(state):
    return {key: state.get(key) for key in _SEAT_FIELDS}


def seat_runs(prefetch, select, census, seat, damaged):
    """If `select` needs more than `prefetch` predicted, start the census afresh.
    A new stall may already have a replacement in a new directory."""
    def summarize(text):
        nonlocal whole
        whole = _parsed(text)
        if whole is not None:
            return seat_summary(whole)

    needed, candidates = set(), dict(census.recovered)     # each proof a read that may pass keeps
    while True:
        runs = []
        for directory in run_dirs():
            whole, path, proof = None, directory / "run.json", candidates.pop(directory, None)
            try:
                if proof is not None and parsed._stamp(os.stat(path)) != proof[0]:
                    proof = None    # held: its own stat looks, opening nothing a lease or lock may hold
                if proof is not None:
                    candidates[directory], state = proof, proof[1]
                elif (state := parsed.read(path, seat_summary, from_text=summarize)) is not None and (
                        directory in needed or prefetch(state)):
                    needed.add(directory)
                    state = whole if whole is not None else _state(path)
            except (ValueError, RecursionError):
                continue
            except OSError as error:
                state = census.recover(directory, proof, candidates, error)
            if state is None:
                continue
            if directory in candidates and prefetch(state):     # whole from the census
                needed.add(directory)
            runs.append((directory, state))
        shown, mine = select(runs)
        if mine <= needed:
            shown, mine = census.confirm(shown, mine, candidates, seat, damaged)
            return [(d, s if d in mine else {key: s.get(key) for key in _PEER_FIELDS})
                    for d, s in shown]
        needed.update(mine)


_NAMED_FIELDS = ("repo", "branch", "run_id", "change", "pr", "review_pr", "state", "error_retry_at",
                 "followup", "split_suite")
_NAMED_HINT_FILE = "named-runs.json"
_NAMED_HEADER = 65        # SHA-256 in hex and the newline
_NAMED_LIMIT = 64 << 20   # A long repo name repeated through the archive can exceed 16 MiB.
_PRIMED_NAMED = set()
_PENDING_NAMED = {}       # stamps to compare at the first admission after priming


def _bad_retry_stamp(state):
    return isinstance(state.get("error_retry_at"), (str, list, dict))


def _named(state):
    """The compact fields kept of a record (`branches`, `matching`), None for none."""
    if state is None:
        return None
    named = {key: state[key] for key in _NAMED_FIELDS if key in state}
    if _bad_retry_stamp(named):
        del named["error_retry_at"]  # A malformed stamp could keep a whole history.
    if "followup" in named:
        followup = named["followup"]
        parent = followup.get("run") if isinstance(followup, dict) else None
        named["followup"] = {"run": parent} if isinstance(parent, str) else bool(followup)
    if "split_suite" in named:
        named["split_suite"] = bool(named["split_suite"])
    return named


def _read_named_hints(path, root):
    header = _NAMED_HEADER
    with config.open_regular(path) as file:
        size = os.fstat(file.fileno()).st_size
        if not header <= size < _NAMED_LIMIT:
            return {}
        digest = file.read(header)
        if len(digest) != header or not digest.endswith(b"\n"):
            return {}
        # Stream-read, hash, decode, and share names per entry in one pass: never hold the whole
        # archive bytes or decoded text in memory, and never pass a Python hook into C _json.
        decoder, space = json.JSONDecoder(), json.decoder.WHITESPACE.match
        class Row:
            """CPython shares the key table of these instance dictionaries."""

        # A long prefix of sparse entries would shrink the shared table before
        # we reach a record with every field.
        fields = vars(Row())
        for key in _NAMED_FIELDS:
            fields[key] = None
        hasher, read_bytes, eof, inc, pending = hashlib.sha256(), 0, False, None, b""
        buf, pos, chunk_size = "", 0, 65536

        def fill():
            nonlocal read_bytes, eof, inc, pending, buf, pos
            if pos:
                buf, pos = buf[pos:], 0
            while not eof:
                chunk = file.read(min(chunk_size, size - header - read_bytes + 1))
                if chunk:
                    read_bytes += len(chunk)
                    hasher.update(chunk)
                    if read_bytes > size - header:
                        eof = True
                        return
                else:
                    eof = True
                if inc is None:
                    pending += chunk
                    if not pending or (len(pending) < 4 and not eof):
                        continue
                    inc = codecs.getincrementaldecoder(json.detect_encoding(pending))("surrogatepass")
                    text, pending = inc.decode(pending, eof), b""
                else:
                    text = inc.decode(chunk, eof)
                if text:
                    buf += text
                    return

        def skip_ws():
            nonlocal pos
            while True:
                pos = space(buf, pos).end()
                if pos < len(buf) or eof:
                    return
                fill()

        def take(token):
            nonlocal pos
            skip_ws()
            if buf.startswith(token, pos):
                pos += 1
                return True
            return False

        def decode_value():
            nonlocal pos
            skip_ws()
            while True:
                try:
                    value, end = decoder.raw_decode(buf, pos)
                except json.JSONDecodeError:
                    if eof:
                        raise
                else:
                    if end < len(buf) or eof:
                        pos = end
                        return value
                fill()

        def member():
            skip_ws()
            if not buf.startswith('"', pos):
                raise ValueError
            word = decode_value()
            if not take(":"):
                raise ValueError
            return word

        def read_entries():
            # Every controller holds the archive's names: keep each once, a run's name as its key.
            entries, shared, valid = {}, {word: word for word in (*_NAMED_FIELDS, *ENDED)}, True
            if take("}"):
                return entries
            while True:
                name = member()
                item = decode_value()
                if valid:
                    if (name in ("", ".", "..") or os.sep in name or "\0" in name
                            or not os.fsencode(name)
                            or not isinstance(item, list) or len(item) != 2
                            or not isinstance(stamp := item[0], list) or len(stamp) != 5
                            or not all(type(n) is int for n in stamp)
                            or not isinstance(value := item[1], dict)
                            or value.get("state") not in ENDED
                            or not value.keys() <= fields.keys() or _bad_retry_stamp(value)):
                        valid = False
                        entries.clear()
                        shared.clear()
                    else:
                        name = shared.setdefault(name, name)
                        compact = vars(Row())
                        for key in fields:
                            if key in value:
                                word = value[key]
                                compact[key] = shared.setdefault(word, word) if isinstance(word, str) else word
                        followup = compact.get("followup")
                        if isinstance(followup, dict) and isinstance(parent := followup.get("run"), str):
                            followup["run"] = shared.setdefault(parent, parent)
                        stamp[0] = shared.setdefault(stamp[0], stamp[0])
                        if stamp[2] == stamp[3]:
                            stamp[3] = stamp[2]
                        entries[name] = (tuple(stamp), compact)
                if take(","):
                    continue
                if not take("}"):
                    raise ValueError
                return entries if valid else None

        try:
            meta, entries = {}, None
            if not take("{"):
                decode_value()
            elif not take("}"):
                while True:
                    field = member()
                    if field == "entries" and take("{"):
                        entries = read_entries()
                    else:
                        value = decode_value()
                        if field == "entries":
                            entries = None
                        elif field in ("v", "runs", "fields"):
                            meta[field] = value
                    if take(","):
                        continue
                    if not take("}"):
                        raise ValueError
                    break
            skip_ws()
            if pos != len(buf):
                raise ValueError
        except ValueError:
            while not eof:
                chunk = file.read(min(chunk_size, size - header - read_bytes + 1))
                if not chunk:
                    eof = True
                    break
                read_bytes += len(chunk)
                hasher.update(chunk)
                if read_bytes > size - header:
                    return {}
            if read_bytes + header != size or digest != hasher.hexdigest().encode() + b"\n":
                return {}
            raise
    if (read_bytes + header != size or digest != hasher.hexdigest().encode() + b"\n"
            or type(meta.get("v")) is not int or meta["v"] != 1
            or meta.get("runs") != root or meta.get("fields") != list(_NAMED_FIELDS)
            or not isinstance(entries, dict)):
        return {}
    return entries


def _encode_named_hints(root, entries):
    # Encode entries in batches into one buffer so refresh avoids whole-archive copies;
    # ASCII escapes round-trip surrogateescaped bytes in root and run names.
    encode = json.JSONEncoder(separators=(",", ":")).encode
    prefix = encode({"v": 1, "runs": root, "fields": _NAMED_FIELDS, "entries": {}}).encode("ascii")
    if _NAMED_HEADER + len(prefix) >= _NAMED_LIMIT:
        return None
    buf = bytearray(_NAMED_HEADER)
    buf.extend(prefix[:-2])
    if entries:
        step = math.isqrt(len(entries))
        items = iter(entries.items())
        first = True
        while batch := dict(itertools.islice(items, step)):
            with memoryview(encode(batch).encode("ascii")) as chunk:
                if len(buf) + (0 if first else 1) + len(chunk) >= _NAMED_LIMIT:
                    return None
                if not first:
                    buf.extend(b",")
                buf.extend(chunk[1:-1])
            first = False
    buf.extend(b"}}")
    with memoryview(buf) as view:
        view[:_NAMED_HEADER] = hashlib.sha256(view[_NAMED_HEADER:]).hexdigest().encode("ascii") + b"\n"
    return buf


def _prime_named():
    try:
        runs, tmp = os.fsdecode(config.RUNS), config.TMP
        root = os.path.realpath(runs)
        scope = runs, root, os.path.realpath(tmp), os.getpid()
    except (OSError, RecursionError):
        return
    if scope in _PRIMED_NAMED:
        return scope
    _PRIMED_NAMED.add(scope)
    path = os.path.join(tmp, _NAMED_HINT_FILE)
    try:
        entries = _read_named_hints(path, root)
        previous = {}
        for name, (stamp, value) in entries.items():
            previous[name] = tuple(stamp)
            parsed.keep(os.path.join(runs, name, "run.json"), _named, previous[name], value)
    except (OSError, ValueError, RecursionError, MemoryError):
        previous = {}
    _PENDING_NAMED[scope] = path, root, previous
    return scope


def _parsed_or_none(text):
    # Only deterministic JSON errors cache None; RecursionError depends on call-stack depth.
    try:
        return _parsed(text)
    except ValueError:
        return None


def read_matching(directory, want):
    """The shared record if it matches, else None. `want` decides from `_NAMED_FIELDS` and
    is rechecked on the complete record, so unrelated receipts stay compact."""
    deciding = False

    def wanted(state):
        # A caller's exception (including truth conversion) isn't a failed read.
        nonlocal deciding
        deciding = True
        answer = bool(want(state))
        deciding = False
        return answer

    try:
        return parsed.read(os.path.join(directory, "run.json"), _state,
                           from_text=_parsed_or_none, select=(_named, wanted))
    except (OSError, ValueError, RecursionError):
        if deciding:
            raise
        return None


def _name(path):
    if isinstance(path, Path):
        return path.name
    text = os.fspath(path).rstrip(os.sep)
    while text.endswith(os.sep + "."):
        text = text[:-2].rstrip(os.sep)
    return "" if text in ("", ".") else os.path.basename(text)


def matching(want, *, exclude=None):
    """Each (directory, record) from `read_matching` in `run_dirs` order, skipping `exclude`."""
    _prime_named()
    excluded = _name(exclude) if exclude is not None else None
    for directory in _run_paths():
        if excluded is not None and _name(directory) == excluded:
            continue
        if (state := read_matching(directory, want)) is not None:
            yield (directory if isinstance(directory, Path) else Path(directory)), state


def matching_or_snapshot(want):
    """Like `matching`, selecting from the shared snapshot in a pass."""
    if look.passing():
        return ((directory, state) for directory, state in runs() if want(state))
    return matching(want)


def not_ended(state):
    return state.get("state") not in ENDED


def prewarm_unended():
    """Only a complete prewarm listing can tell which names have gone."""
    skipped = []
    try:
        directories = run_paths(config.RUNS, skipped=skipped)
    except OSError:
        return
    scope = _prime_named()
    for directory in directories:
        read_matching(directory, not_ended)
    if skipped or (pending := _PENDING_NAMED.pop(scope, None)) is None:
        return
    target, root, previous = pending
    try:
        # A whole record already held can answer prewarm without confirming a compact hint.
        compact, whole = parsed.confirmed(_named), parsed.confirmed(_state)
        current = {}
        for directory in directories:
            path = os.path.join(directory, "run.json")
            pair = whole.get(path) or compact.get(path)
            if pair and (value := pair[1]) and value.get("state") in ENDED:
                name = os.path.basename(directory)
                if name == value.get("run_id"):
                    name = value["run_id"]
                current[name] = (pair[0], _named(value)) if path in whole else pair
        changed = len(previous.keys() - current.keys()) + sum(
            previous.get(name) != stamp for name, (stamp, _) in current.items())
        if not changed or changed * changed < len(current):
            return
        if (data := _encode_named_hints(root, current)) is not None:
            from . import orch
            os.makedirs(os.path.dirname(target), exist_ok=True)
            orch.replace_file(target, data)
    except (OSError, ValueError, TypeError, RecursionError, MemoryError):
        pass


def unended():
    """Every readable run outside ENDED, as it stands now even in a pass, in run_dirs order."""
    return list(matching(not_ended))


def unended_or_snapshot():
    """For readers that already exclude ended runs, share the menu's whole snapshot in a pass."""
    return runs() if look.passing() else unended()


def _read_named(path):
    try:
        return parsed.read(path, _named, prefer=_state,
                           from_text=lambda text: _named(_parsed_or_none(text)))
    except (OSError, UnicodeDecodeError, RecursionError):
        return None


def saved_repo(run_dir):
    """Share the pass's saved record, otherwise reuse a whole or compact record if kept."""
    path = os.path.join(run_dir, "run.json")
    if look.passing() or (parsed.kept(path, _state) is None and parsed.kept(path, _named) is None):
        state = saved(run_dir)
    else:
        state = _read_named(path)
    return state.get("repo") if state else None


def branches(repo):
    """Hides how a run's record holds its repository and branch, and what reading thousands costs:
    every branch a readable record of a run in `repo` holds, an ended run's too.

    `parsed` keeps each record read only as `_named`, one that does not parse as none, so a cold
    look parses one record at a time and keeps none whole, and a look again opens only the records
    changed since, stamped from the file opened.  A record that cannot be read is skipped, and read
    again by the next look.
    """
    _prime_named()
    repo, taken = str(repo), set()
    for directory in _run_paths():
        held = _read_named(os.path.join(directory, "run.json"))
        # A branch that is no name, a damaged record's, reserves none and stops no other.
        if held is not None and held.get("repo") == repo and isinstance(held.get("branch"), str):
            taken.add(held["branch"])
    return taken


def process_owner(pid=None):
    pid = os.getpid() if pid is None else pid
    return {"pid": pid, "process_identity": host.process_identity(pid)}


def process_boot(state):
    owner = state.get("process_identity")
    return text(owner, "boot") if isinstance(owner, dict) else None


def containing_run(path):
    """The run folder containing a resolved path, if any."""
    runs = config.RUNS.resolve()
    if runs in path.parents:
        return runs / path.relative_to(runs).parts[0]


@contextmanager
def scratch(near, *, prefix=None):
    """A temporary folder, gone when the `with` ends, straight in the folder of the run `near`
    lies in, else in `near`, naming this process as its maker: one a killed process left there
    goes at the next collection (`gc.left_scratch`), never one whose maker lives."""
    near = Path(near).resolve()
    with tempfile.TemporaryDirectory(dir=containing_run(near) or near, prefix=prefix) as folder:
        Path(folder, SCRATCH).write_text(json.dumps(process_owner()))
        yield folder


@contextmanager
def writable_scratch(name, parent=None):
    """Restore owner access through the no-follow handle. A folder closed to reading
    can still be opened with O_PATH."""
    fd = os.open(name, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        if stat.S_IMODE(os.fstat(fd).st_mode) != 0o700:
            os.chmod(f"/proc/self/fd/{fd}", 0o700)
        yield fd
    finally:
        os.close(fd)


class UnreadableIdentity(AttributeError):
    """A live PID with a damaged fingerprint cannot be safely reaped."""


def process_active(state):
    pid = state.get("pid")
    if not host.alive(pid):
        return False
    current = host.process_identity(pid)
    if current is None:
        # A zombie still answers kill(0). An unreadable /proc, however, is not proof of death.
        stat = host.proc_stat(pid)
        return stat is None or not stat.exited
    saved = state.get("process_identity")
    if saved:
        if not isinstance(saved, dict):
            raise UnreadableIdentity("invalid process_identity")
        return all(saved.get(key) == current[key] for key in ("boot", "ticks"))
    # Old records lack the fingerprint: check birth time and the actual run command. A
    # recycled PID starts after the old receipt, or belongs to a different kind of process.
    started = state.get("started_at")
    if finite_number(started) and started > 0 and current["started_at"] > started + 1:
        return False
    try:
        args = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")
    except OSError:
        return True
    return any(Path(arg).name == "ak" and args[i + 1:i + 2] == ["run"]
               for i, arg in enumerate(args))


def held_locks():
    """This thread's `_RECOVERY_HELD`: a recovery lock by its run directory, a delivery lock by its file."""
    if not hasattr(_RECOVERY_HELD, "paths"):
        _RECOVERY_HELD.paths = {}
    return _RECOVERY_HELD.paths


@contextmanager
def recovery_lock(run_dir, *, wait=True, create_only=False):
    """Serialize reaping, acknowledgment and launch handoff; never hold across model work.

    Reentrant within a thread, and counted here because flock is not: `save_state`
    takes it for every write it makes, and `reap`, `cmd_stop` and the launch handoff
    hold it across the read-decide-write the save is the end of.  What `after_release` was
    given runs once the outermost hold lets go, however it left. With `create_only`,
    fail if another caller already created the lock file.  Only the outermost hold yields
    the locked file, so a caller can check that it still covers the run.
    """
    held, mine = held_locks(), str(run_dir)
    if mine in held:
        if create_only:
            raise FileExistsError(Path(run_dir) / RECOVERY_LOCK)
        yield
        return
    held[mine] = None
    try:
        with (Path(run_dir) / RECOVERY_LOCK).open("x" if create_only else "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield lock
    finally:
        if finish := held.pop(mine):
            finish()


def after_release(run_dir, finish):
    """Run `finish` once this thread lets go of `run_dir`'s recovery lock and delivery lock, and
    True; False, and nothing kept, when it holds neither.  Of several asks before then only the
    last runs: for work that waits on the recovery lock, here or from another process
    (`worktrees._drop_told`).  `reap` takes the delivery lock inside the recovery lock, so that
    wait under the delivery lock alone would be a deadlock.
    """
    held = held_locks()
    for mine in (str(run_dir), f"{run_dir}/{DELIVERY_LOCK}"):   # the outer lock first
        if mine in held:
            held[mine] = finish
            return True
    return False


def _line_wait(state):
    """The unmerged landing-line wait dict a record carries, or None."""
    wait = state.get("waiting_on")
    if (isinstance(wait, dict) and not state.get("merged")
            and isinstance(wait.get("line"), str)
            and finite_number(wait.get("joined"))):
        return wait


def _line_verdict(state):
    """The verdict identity a record holds in its line, from saved fields alone.

    A parked member keeps its `land` or `fix` verdict (ignoring `excused`).  A non-waiting
    record continues a green verdict unless an earlier write recorded departure (`verdict_left`)
    or an ended state; the write in progress calls this only after `land.member(state)` passed.
    """
    from . import land
    wait = _line_wait(state)
    if wait is None or land.unchecked(wait) or state.get("verdict_left"):
        return None
    if state.get("state") == "waiting":
        fix = wait.get("fix")
        if isinstance(fix, dict):
            # The target's own failures can be discovered after this verdict.
            fix = {key: value for key, value in fix.items() if key != "excused"}
        return wait["line"], wait["joined"], wait.get("land"), fix
    if land.green_delivery(wait) and state.get("state") not in ENDED:
        return wait["line"], wait["joined"], wait.get("land"), None
    return None


@contextmanager
def _write_lock(run_dir):
    """Held for one read and replace of run.json and nothing else, so it never waits on another lock.

    `mark_delivery` writes under `delivery_lock` and every other writer under `recovery_lock`:
    without this one, either could read the record before the other's write and put its older
    copy back over it -- a rename erasing a notice's told mark, and the notice said twice.  On
    the run's directory, which no write replaces, so no lock file is left in it.
    """
    directory = os.open(run_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        yield
    finally:
        os.close(directory)


def _nonregular_receipt(run_dir):
    """True when run.json exists as a link, pipe or other non-regular entry."""
    try:
        return not stat.S_ISREG(os.lstat(Path(run_dir) / "run.json").st_mode)
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _write_state(run_dir, state, temp=_RUN_TEMP, onto=None):
    """The bare record write every save ends in; the stop guard lives in `save_state`.

    The record on disk is read and replaced in one stretch under `_write_lock`.  With `onto`,
    what is written is `onto(record)`, the record as it stands then (None when unreadable),
    and nothing at all when that returns None: a writer that changes some keys keeps every
    other writer's, even one that wrote after it read.  Returns whether it wrote.
    One temporary file per lock a writer holds: `mark_delivery` writes under another lock
    than a save, and two writers filling one temporary file would put a torn record in place.
    A place in the line counts from the write that gives it to the write that ends it, its
    start read from the record on disk, never from a writer's older copy; the ending write
    adds it to the run's history.
    """
    from . import delivery_intervals, history, land
    with _write_lock(run_dir):
        if _nonregular_receipt(run_dir):
            raise Unreadable("run.json cannot be read")
        previous = read_state(run_dir, nofollow=True)
        if previous is None and _nonregular_receipt(run_dir):
            raise Unreadable("run.json cannot be read")
        # A copy: `previous` stays the before against which the line starts below are decided.
        if onto is not None and (state := onto(copy.deepcopy(previous))) is None:
            return False
        previous = previous or {}
        now = time.time()
        member = land.member(state)
        since = previous.get("line_since")
        if member and "fix" not in state["waiting_on"]:
            state["line_since"] = now if since is None else since
        else:
            state.pop("line_since", None)
        # A green member keeps its place and a red one loses it. Both begin a new wait at
        # the verdict, even if an older writer later saves again; leaving the line while
        # retaining a green wait marks `verdict_left` so a return dates anew.
        state.pop("verdict_at", None)
        state.pop("verdict_left", None)
        if member:
            if verdict := _line_verdict(state):
                if verdict != _line_verdict(previous):
                    state["verdict_at"] = now
                elif "verdict_at" in previous:
                    state["verdict_at"] = previous["verdict_at"]
        elif (wait := _line_wait(state)) is not None and land.green_delivery(wait):
            state["verdict_left"] = True
        # The place a change integrating again keeps (`deliver._join_line`) ends with the next wait
        # or the landing; an error is retried, so it ends neither.
        if state.get("waiting_on") or state.get("state") in ENDED and state["state"] != "error":
            state.pop("line_joined", None)
        record_limits(state)
        tmp = run_dir / temp
        text = json.dumps(state, indent=2)
        tmp.write_text(text)
        if _nonregular_receipt(run_dir):
            with suppress(OSError):
                tmp.unlink()
            raise Unreadable("run.json cannot be read")
        tmp.replace(run_dir / "run.json")
        # what `saved` answers in this pass, as a read would parse it, never opened again
        current = _parsed(text)
        look.keep(_seen(run_dir), current)
    try:
        reviewed = delivery_intervals.reviewed_merge(run_dir.name, previous, current, now)
    except StopRequested:
        raise
    except Exception:
        reviewed = False
    # A corrupt start must not make SQLite reject the merge along with the wait.
    if "line_since" in state or not finite_number(since) or not 0 <= since < 2**63:
        since = None
    try:
        if reviewed:
            history.observed_merge(run_dir.name, now, line_since=since)
        elif since is not None:
            history.add_wait(state.get("run_id"), "merge", now - since, now, began=since)
    except StopRequested:
        raise
    except Exception:
        pass  # A lost measurement must not prevent the wakeups below.
    if state.get("merged") and not previous.get("merged"):
        try:
            from . import watch
            watch.start_go_live(run_dir, state)
        except StopRequested:
            raise
        except Exception:
            pass  # The tick still moves ak.
    waits = [wait if isinstance(wait := saved.get("waiting_on"), dict) else {}
             for saved in (previous, state)]
    if (any(waits[0].get(key) != waits[1].get(key) for key in ("line", "joined", "land", "fix"))
            or (previous.get("state") != state.get("state")
                and state.get("state") not in ACTIVE)):
        # A wake's bookkeeping must not put another suite ahead of its delivery.
        for name in {wait["line"] for wait in waits if isinstance(wait.get("line"), str)}:
            land.start_line(config.RUNS / name)
    healths = [health if isinstance(health := saved.get("health"), dict) else {}
               for saved in (previous, state)]
    if (state.get("merged") and not state.get("live_at")
            and healths[1].get("command")
            and not (previous.get("merged") and healths[0].get("command"))):
        from . import watch
        pending = {**state, "finished_at": now} if state.get("finished_at") is None else state
        if watch.awaiting_live(pending, now):
            watch.start_live_probe(run_dir)
    return True


def save_state(run_dir, state):
    """Write the record, unless a stop landed first -- the check and the write are atomic.

    The guard reads under `recovery_lock`, the same lock a stop marks under, so a
    writer that read `running` can never replace the `stopped` receipt afterward: it
    either lands first and the stop re-reads it, or it raises `StopRequested` and the
    deliberate end stands.  `mark_delivery` alone writes past this, through
    `_write_state`: it holds `delivery_lock`, marks endings a stop always refuses, and
    taking this lock there would invert `reap`'s lock order into a deadlock.

    A first write skips the lock: a stop refuses a run with no receipt, so none can
    be racing it -- and no lock file is left behind for a record written once.

    A mark only `mark_delivery` writes (`DELIVERY_ONLY`) is no save's to decide, and
    `mark_delivery` skips this lock, so it may have changed since the caller read: the
    save writes it as the record holds it, onto the caller's copy too.
    """
    if not (run_dir / "run.json").exists():
        return _write_state(run_dir, state)

    def onto(current):
        for key in DELIVERY_ONLY if current is not None else ():
            if key in current:
                state[key] = current[key]
            else:
                state.pop(key, None)
        return state

    with recovery_lock(run_dir):
        if state.get("state") != "stopped":
            try:
                existing = json.loads(_read_regular(run_dir / "run.json"))
            except (OSError, ValueError, RecursionError):
                existing = None
            if isinstance(existing, dict) and existing.get("state") == "stopped":
                raise StopRequested(f"{run_dir.name} was stopped")
        _write_state(run_dir, state, onto=onto)


class Record(dict):
    """A run's record as `record` read it; changed as a dict, written by `record` or `flush`."""

    def __init__(self, run_dir, loaded):
        super().__init__(loaded)
        self.run_dir, self.stopped = run_dir, loaded.get("state") == "stopped"
        self.written = copy.deepcopy(loaded)

    def flush(self):
        """Write now what changed since the read or the last flush, and only if something did.

        For a caller whose next step reads this write's time.  The guard is `save_state`'s: a
        record that says `stopped` never goes back to anything else.  Only the changed keys go
        onto the record as it stands, so a mark `mark_delivery` wrote since the read stays.
        """
        if self == self.written:
            return
        if self.stopped and self.get("state") != "stopped":
            raise StopRequested(f"{self.run_dir.name} was stopped")
        changed = {key: value for key, value in self.items()
                   if key not in self.written or self.written[key] != value}
        removed = self.written.keys() - self.keys()

        def onto(current):
            current = copy.deepcopy(self.written) if current is None else current
            for key in removed:
                current.pop(key, None)
            current.update(copy.deepcopy(changed))
            return current

        _write_state(self.run_dir, self, onto=onto)
        self.written = copy.deepcopy(dict(self))


class Unreadable(OSError):
    """`record` found no run.json it could read, and wrote nothing: the caller skips the run."""


@contextmanager
def record(run_dir):
    """The one way to change a record that exists: read, change and write it under one lock.

    Yields the record as it stands under `recovery_lock`, the lock every save and a stop hold;
    the caller changes keys (a key popped is removed) and a clean exit writes once, if anything
    changed.  An exception writes nothing.  A run.json that is missing or cannot be read raises
    `Unreadable` before the block runs: nobody can tell what it held, so nothing is written
    over it -- not a copy read before the lock, and not a record of only the changed keys.
    One block per run at a time: a second one inside would read the record without the first
    one's changes, and write over them.
    """
    run_dir = Path(run_dir)
    with ExitStack() as held:
        try:
            held.enter_context(recovery_lock(run_dir))
        except FileNotFoundError:   # its directory is gone, run.json with it
            raise Unreadable("run.json cannot be read") from None
        # Only a regular receipt is safe to read and replace: a link would be split, a pipe can block.
        loaded = read_state(run_dir, nofollow=True)
        if loaded is None:
            raise Unreadable("run.json cannot be read")
        current = Record(run_dir, loaded)
        yield current
        current.flush()


def stop_check(run_dir):
    """Raise `StopRequested` if the run was stopped: every spawn boundary asks first.

    Read under `recovery_lock`, the lock a stop marks under, so the read itself
    cannot straddle the commit: a checker queued behind the stop sees the stopped
    record and never starts work the sweep already passed.  A missing run, or a
    receipt that cannot be read, is not a stop -- direct unit-test callers and a
    record removed underfoot carry on as before.
    """
    if run_dir is None:
        return
    receipt = Path(run_dir) / "run.json"
    try:
        # Follow links to regular receipts as `stop.cmd_stop` does, without blocking on a pipe.
        if not stat.S_ISREG(os.stat(receipt).st_mode):
            return
        with recovery_lock(run_dir):
            try:
                loaded = json.loads(_read_regular(receipt))
                stopped = isinstance(loaded, dict) and loaded.get("state") == "stopped"
            except (OSError, ValueError, RecursionError):
                return
    except OSError:
        return
    if stopped:
        raise StopRequested(f"{Path(run_dir).name} was stopped")


def writing(run_dir):
    """A pending write, including a dangling link the collector must leave alone."""
    return any(os.path.lexists(Path(run_dir) / name) for name in (_RUN_TEMP, DELIVERY_TEMP))
