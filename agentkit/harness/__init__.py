"""A harness is a plugin: `adapters/<name>.sh`, `adapters/<name>.toml`, and nothing else.

`load(name)` answers with every hook a harness can implement, defaulted, so a harness that
brings no Python at all works: the adapter script runs it, the adapter manifest says what its
screen, its quota, its update and its conversation are, and the defaults here answer the rest.
A harness that needs Python puts it in `agentkit/harness/<name>.py` and implements only the
hooks it has something to say about -- `claude.py` the transcript it writes and the counts by
model its results report, `codex.py` the launch receipt its thread is proven by,
`grokbuild.py` the session directory it opens and the result its turns' tokens are by type,
`muse.py` its launcher build, the snapshot an upgrade is put back from, its own usage probe,
the receipt its SessionStart hook writes its session into, the session each turn's end names,
the session store its tokens and messages are in and the sessions gc ends,
`opencode.py` the receipt it keeps its seat's session in, the endpoint that says
how a model is paid, the sessions gc ends and the session totals its turns' tokens are by type,
`antigravity.py` the database each of its conversations is, and which one a seat's agy holds
open.  A script its adapter runs on its own sits beside its module, named for it:
`muse_usage.py` is Muse's billed usage probe.

No module outside this package names a harness: the core asks
`harness.load(config.model(cfg, m)["harness"]).<hook>(...)` and takes the answer.
"""

import contextlib
import contextvars
import errno
import fcntl
import functools
import importlib
import json
import math
import os
from datetime import datetime
from pathlib import Path
import re
import sqlite3
import stat
import time

from .. import config

LAUNCHER = "launcher"      # `id_source`: the id in the record is one the launcher handed out
# What a launch writes about the conversation it owns: the launcher's own id, each
# harness's receipt and the way its results go in (`Harness.queues_on`), and the title that
# launch takes. A restart that fails puts these back from the record as it was, so the seat
# keeps its own conversation; a typing receipt keeps them where its conversation is not
# named yet (`Harness.receipt`).
LAUNCH_KEYS = ("conversation", "transcript", "resumable", "id_source", "before", "codex_launch",
               "codex_queues", "codex_history", "opencode_launch", "muse_launch",
               "antigravity_launch", "antigravity_open", "session_title", "title_sync")
FRESH_WORDS = "no conversation recorded; it starts fresh"   # `[conversation] fresh_words`

# `[update]`: how `ak update` moves this harness, and what it cannot do.  A harness that names
# no `version` and `upgrade` is not one `ak update` touches.  `latest` names its newest release,
# which the tick keeps it on in the background.
UPDATE = {"version": None, "upgrade": None, "revert": None, "latest": None, "env": {},
          "cannot": ""}
# `[usage]`: what its usage call needs beyond `<adapter> usage`.  `none` is the harness
# without a meter at all: no reading is a neutral provider, never a failed probe.
# `probe_every` is how often the harness may be asked at all, in seconds: its own fact,
# and None where the manifest names none, which is the host's usual minute.
USAGE = {"capture": False, "strips_timestamp": False, "reset": False, "none": False,
         "probe_every": None}
# A subscription that has ended or is unpaid, as a harness or its provider types it.  Never in the
# words shown: Claude Code reworded them (2.1.352, 17 Dec 2026), and its seats stood where they were.
UNPAID = ("billing_error", "oauth_not_allowed_for_organization")
# `[stall]`: the words no one harness owns, read for every harness beside its manifest's own:
# HTTP's, the shell's, a command line's, a login's and a model name's, which any harness may
# pass on.  An outage's status code counts only beside HTTP, a status or an API error.
STALL = {"quotas": ("402", *UNPAID, "payment required"),
         "refusals": ("API Error", "529", "unexpected status"),
         "outages": ("overloaded", "at capacity", "Internal server error", "Bad Gateway",
                     "Gateway Timeout", "Service unavailable", "The service is busy",
                     "idle timeout", "Can't reach the API server", "HTTP~5##", "status~5##",
                     "API Error~5##"),
         "faults": ("command not found", "Argument list too long", "not installed",
                    "unknown flag", "unknown flags", "unknown shorthand flag",
                    "unknown shorthand flags", "unknown option", "unknown options",
                    "unknown argument", "unknown arguments", "unknown command",
                    "unknown commands", "unknown model", "unknown models",
                    "unrecognized option", "unrecognized options", "unrecognized argument",
                    "unrecognized arguments", "unexpected argument", "unexpected arguments",
                    "invalid option", "invalid options", "invalid model", "invalid models",
                    "model … not found", "model … not exist", "model … not supported",
                    "model~not~found", "ModelNotFoundError", "not logged in", "please~log~in",
                    "please~run~log~in", "unauthorized", "unauthorised",
                    "authentication~failed", "authentication~required", "authentication~error",
                    "invalid~api~key", "invalid~x~api~key")}
# A rate limit, in any harness's words: HTTP's 429 and the provider asking to slow down, which
# alone never says the window is spent.  A quota word that says one of these is only a limit.
LIMITS = ("429", "too many requests", "rate~limit", "rate~limited", "rate~limit~error")
# What a failed turn's own output says, as `Harness.failure` reads it: the account's window is
# spent, or only rate limited, the provider declined the turn or is down, or the harness never
# ran the turn at all.
SPENT, LIMITED, REFUSAL, OUTAGE, FAULT = "spent", "limited", "refusal", "outage", "fault"
# What a turn its provider's safety check refused is said to have ended on, whatever its words were.
SAFETY_REFUSAL = "a safety check's refusal"

_LOADED = {}


def says(text, word):
    """Does `text` say `word` on its own: never inside a longer word, nor its digits inside a
    longer number, a file path or a run id, nor a word without digits inside a run id?

    A `#` in a word is any one digit, a `~` up to three characters that are neither letters
    nor digits, or none (`status~5##` is `"status": 503` too), and `…` joins parts that each
    stand on their own, in that order on one line, at most 80 characters apart.
    """
    parts = [part.strip() for part in word.split("…")]
    if not all(parts):
        return False
    pattern = ".{0,80}".join(
        (r"(?<!\w)(?<!\d\.)" if re.match(r"[\w#]", part) else "")
        + re.escape(part).replace(r"\#", r"\d").replace(r"\~", r"[\W_]{0,3}")
        + (r"(?!\w)(?!\.\d)" if re.search(r"[\w#]$", part) else "")
        for part in parts)
    matches = list(re.finditer(pattern, text, re.I))
    if not matches:
        return False
    # Paths and file names with their rotation and line references (`run.log.429`,
    # `run.py:429:7`, a traceback's `", line 429`), and ak's run and job ids (a date-time
    # stamp, then words) join numbers with punctuation too. A match of a word with digits
    # stands unless every number in it sits inside one: `HTTP/1.1 429`, `HTTP-503` and
    # `Error-429` are still the status. A word without digits stands unless the whole match
    # sits inside a run or job id as ak makes it -- the stamp, then the slug's letters and
    # digits joined by hyphens (`run.slugify`) -- which names every run's worktree and
    # directory, so a worker naming its own paths (`wt/20261005-0626-fix-agentkit-quota-wait`)
    # says no limit. Each kind is found on its own and every span counts, so one never cuts
    # another short.
    digits = re.search(r"[\d#]", word)
    kinds = ((r'''(?:[^\s"'`{}<>,:;|]*/[^\s"'`{}<>,:;|]*|(?:[A-Za-z]:\\|\\\\)[^\s"'`{}<>,:;|]*)(?::\d+)*''',
              r"\b\w+(?:[-.]\w+)*\.[A-Za-z]\w*(?:[-.]\w+)*\b(?::\d+)*",
              r"\b\d{8}-\d{4,6}(?:-[\w.]+)+", r'(?<=", )line \d+') if digits else
             (r"\b\d{8}-\d{4,6}(?:-[a-z0-9]+)+",))
    ignored = [span.span() for kind in kinds for span in re.finditer(kind, text)]

    def stands(match):
        inner = ([(match.start() + number.start(), match.start() + number.end())
                  for number in re.finditer(r"\d+", match.group())] if digits else [match.span()])
        return not all(any(start <= first and last <= end for start, end in ignored)
                       for first, last in inner)

    return any(stands(match) for match in matches)


def limited(text):
    """Does `text` say a rate limit (`LIMITS`), whole?"""
    return any(says(text, word) for word in LIMITS)


def model_report(conversation):
    """The model, effort and time of that conversation's last changed status render."""
    if not conversation:
        return None
    try:
        with (config.STATE / f"model-{conversation}.json").open() as stream:
            report = json.load(stream)
            # Read the timestamp from the same inode: another render may have replaced it.
            at = os.fstat(stream.fileno()).st_mtime
        if isinstance(report, dict) and isinstance(report.get("model"), str) and report["model"]:
            return report["model"], report.get("effort"), at
    except (OSError, ValueError):
        pass
    return None


def event_entries(stream):
    """Read event objects with the same byte framing and JSON decoding as `last_entry`."""
    for line in stream:
        try:
            entry = json.loads(line.removesuffix(b"\n"))
        except (ValueError, RecursionError):
            continue
        if isinstance(entry, dict):
            yield entry


def last_entry(path, pick, *, skip=ValueError):
    """The last line of that JSON-lines file `pick` takes, read back from its end, or None.

    A conversation's file grows for as long as the conversation does, and a tick wants only
    its last event: a line still being written, or one that is not JSON, is passed over.
    """
    with open(path, "rb", opener=lambda name, flags: os.open(
            name, flags | os.O_NONBLOCK | os.O_NOCTTY)) as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", os.fspath(path))
        end, rest = fh.seek(0, 2), b""
        while end:
            start = max(0, end - 65536)
            fh.seek(start)
            lines = (fh.read(end - start) + rest).split(b"\n")
            rest = lines.pop(0) if start else b""     # the head of a line the next read ends
            for line in reversed(lines):
                try:
                    entry = json.loads(line)
                except skip:
                    continue
                if isinstance(entry, dict) and pick(entry):
                    return entry
            end = start
    return None


def launched_model(out):
    """The model the worker launched the turn in `out` with, its `model` receipt: None where
    that is missing, empty or `default`, as the harness then ran one of its choosing."""
    try:
        model = (Path(out) / "model").read_text()
    except OSError:
        return None
    return model if model not in ("", "default") else None


# A usage object's counts as Anthropic's API names them, in the order a usage row keeps them:
# input, cache write, cache read, output.
TOKEN_TYPES = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
               "output_tokens")


def token_counts(usage, keys=TOKEN_TYPES):
    """The reported counts, filling gaps with 0, or None if no key holds a whole count."""
    if not isinstance(usage, dict):
        return None
    counts = {key: value for key, value in usage.items()
              if key in keys and type(value) is int and value >= 0}
    if counts:
        return tuple(counts.get(key, 0) for key in keys)


# Every reader here takes a record it cannot read for one that holds nothing, except inside
# `strictly`: there, a record that is there and cannot be read is an error (`unread`).  The done
# check reads so, since an owner it could not read is no owner who said nothing.  It is one read
# of them, too (`one_read`).
_STRICT = contextvars.ContextVar("strict", default=(False, False))
_READ = contextvars.ContextVar("read", default=None)


@contextlib.contextmanager
def one_read():
    """What any reader here parsed, the next one asking takes (`once`), one opened inside another
    being part of it: a long conversation takes seconds to go through."""
    held = _READ.set({} if _READ.get() is None else _READ.get())
    try:
        yield
    finally:
        _READ.reset(held)


@contextlib.contextmanager
def strictly(*, check_lines=True):
    """Share one read and report file errors, even when skipping unreadable lines."""
    held = _STRICT.set((True, check_lines))
    try:
        with one_read():
            yield
    finally:
        _STRICT.reset(held)


def checking_lines():
    return _STRICT.get()[1]


def unread(exc):
    """Raise `exc`, a record failing to read, inside `strictly`, unless it says the record is
    not there: a record that is gone holds nothing either way."""
    if _STRICT.get()[0] and not isinstance(exc, FileNotFoundError):
        raise exc


def one_reading():
    """Whether this is inside `one_read`, where one parse of a record serves every reader."""
    return _READ.get() is not None


def once(key, parse):
    """`parse()`; inside `one_read`, what it gave the first reader there asking for `key`, so only
    read."""
    found = _READ.get()
    if found is None:
        return parse()
    if key not in found:
        found[key] = parse()
    return found[key]


def _names(path):
    """The names a record is read by, in order: its path, or a list of them, as for one that
    has a second name ak gave it (`claude.kept`)."""
    return path if isinstance(path, list) else [path]


AHEAD = 1 << 20     # bytes read at once: a line can be long, and a small buffer joins it up


def _opened(path):
    """That record open to read, by the first of its names there as it is opened, so one going
    between finding it and opening it is read by the next; FileNotFoundError where none is."""
    *first, last = _names(path)
    for name in first:
        try:
            return open(name, "rb", buffering=AHEAD)
        except FileNotFoundError:
            continue
    return open(last, "rb", buffering=AHEAD)


def entries(path, holding=(b"",), lacking=()):
    """Complete JSON objects in a growing record, by its first name there (`_opened`); an
    unfinished last line can wait.  Only lines `holding` one of those and `lacking` each of these
    are parsed: most of the time a long record takes to read."""
    if not path:
        return
    try:
        yield from objects(path, holding=holding, lacking=lacking)
    except FileNotFoundError:
        return


@contextlib.contextmanager
def input_receipt(name, sent):
    """Append one typing receipt to `name`'s input file on its own line, readable before the
    send runs, and yield `retract` to restore the exact prior bytes if the send explicitly
    refuses.  The caller serializes the seat."""
    path = config.seat_file("input", name)
    row = json.dumps(sent, ensure_ascii=False).encode("utf-8") + b"\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NONBLOCK | os.O_NOCTTY, 0o666)
    closed = retracted = False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "not a regular file", os.fspath(path))
        before = info.st_size
        # Inspect only the trailing byte so an unterminated final record stays readable beside ours.
        if before and os.pread(fd, 1, before - 1) != b"\n":
            row = b"\n" + row

        def truncate():
            try:
                os.ftruncate(fd, before)
            except OSError:
                os.ftruncate(fd, before)

        try:
            if os.write(fd, row) != len(row):
                raise OSError(errno.EIO, "short write", os.fspath(path))
        except BaseException:
            truncate()
            raise

        def retract():
            nonlocal retracted
            if retracted:
                return
            if closed:
                raise ValueError("input receipt is closed")
            truncate()
            retracted = True

        yield retract
    finally:
        closed = True
        os.close(fd)


def objects(path, *, check_lines=False, holding=(b"",), lacking=()):
    """`entries`, but FileNotFoundError where none of the record's names is there.
    With `check_lines`, every finished line must hold a JSON object."""
    with _opened(path) as fh:
        for number, line in enumerate(fh, 1):
            if (not any(map(line.__contains__, holding))
                    or any(map(line.__contains__, lacking))):
                continue
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError) as exc:
                if check_lines and line.endswith(b"\n"):
                    raise ValueError(f"{path}:{number}: {exc}") from exc
                continue
            if isinstance(entry, dict):
                yield entry
            elif check_lines and line.endswith(b"\n"):
                raise ValueError(f"{path}:{number}: expected a JSON object")


def turn(entry, prompt, answer):
    """One JSON-lines entry as `said` gives a turn (`{who, text}`), or None if neither reads it."""
    for who, read in (("user", prompt), ("model", answer)):
        text = read(entry)
        if text:
            return {"who": who, "text": text}
    return None


def turns(path, prompt, answer):
    """That JSON-lines record's messages as `said` gives them, oldest first: a line `prompt`
    reads is the user side's, one `answer` reads the model's, by its first name there
    (`_opened`).  None where no record is there."""
    if not path or not any(Path(name).is_file() for name in _names(path)):
        return None
    return [one for entry in entries(path) if (one := turn(entry, prompt, answer))]


def last_compaction(path, prompt, answer, summary):
    """`Harness.compacted` of that JSON-lines record: `summary` gives a compaction's line as
    (text, when), None for any other line, and `prompt` and `answer` read the turns `turns`
    does -- every line's, as what one shows can rest on a line before the compaction."""
    last, since = None, []
    for entry in entries(path):
        one, found = turn(entry, prompt, answer), summary(entry)
        if found:
            last, since = found, []
        elif last and one:
            since.append(one)
    text, at = last or (None, None)
    return (text, at, since) if isinstance(text, str) and text.strip() and at is not None else None


def rows(path, query, *args):
    """What `query` (or what it gives, asked of the open store) reads from that SQLite store,
    opened read-only: a harness's own database, which ak never writes.  None where there is
    none, or it cannot be read (`unread`)."""
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            unread(OSError(errno.EINVAL, "not a regular file", os.fspath(path)))
            return None
    except OSError as exc:
        unread(exc)
        return None
    try:
        with contextlib.closing(sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=ro",
                                                uri=True)) as db:
            return db.execute(query(db) if callable(query) else query, args).fetchall()
    except sqlite3.Error as exc:
        unread(OSError(f"cannot read {path}: {exc}"))
        return None


def moment(at):
    """That time in seconds since the epoch -- a number, or an ISO 8601 time with its zone --
    or None where it is neither."""
    if isinstance(at, str):
        try:
            stamp = datetime.fromisoformat(at)
        except ValueError:
            return None
        at = stamp.timestamp() if stamp.tzinfo else None
    try:
        if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
            return None
    except OverflowError:
        return None
    return at


def seconds(ms):
    """The seconds a length of `ms` milliseconds holds, or None where it is no number of zero or
    more."""
    try:
        seconds = ms / 1000
    except (TypeError, OverflowError):      # no number, or an integer whose seconds no float holds
        return None
    # the sign of the length itself: a negative one this small has seconds of -0.0
    if type(ms) is not bool and 0 <= ms and seconds < math.inf:
        return seconds


def token_family(paths, roots, metadata):
    """Find descendants from small session headers, never scanning other sessions' messages."""
    from .. import parsed

    def header(path):
        if not path.is_file():
            raise ValueError("not a file")
        # A scan can visit thousands of files for the first line alone. Read up to
        # 16 KiB per fill (two reads for a typical 28 KiB header), more as needed.
        with path.open("rb", buffering=16 * 1024) as source:
            try:
                os.posix_fadvise(source.fileno(), 0, 0, os.POSIX_FADV_RANDOM)
            except (AttributeError, NotImplementedError, OSError):
                pass

            def read():
                line = source.readline()
                if not line.endswith(b"\n"):
                    raise ValueError("incomplete header")
                return metadata(json.loads(line))
            return parsed.measure(source.fileno, read)

    children, found, pending = {}, {}, list(roots)
    for path in paths:
        try:
            session, parent = parsed.read(path, metadata, from_open=header)
            found[session] = path
            children.setdefault(parent, []).append(session)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            continue
    seen = set()
    while pending:
        session = pending.pop()
        if session not in seen:
            seen.add(session)
            pending.extend(children.get(session, ()))
    return [found[session] for session in seen if session in found]


def issued(name, conversation, **fields):
    """Write down the launcher's own id as what that launch owns, beside `fields`."""
    config.update_session(name, conversation=conversation, resumable=bool(conversation),
                          id_source=LAUNCHER if conversation else None, before=None, **fields)


@contextlib.contextmanager
def claims():
    """Held while a seat claims a conversation (`claim`) and while a seat is renamed
    (`orch.rename`): two claiming one would each see it free, and a claim names its seat."""
    with (config.STATE / "conversations.lock").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        yield


def claim(launched, harness, conversation, path, filed, pid, is_client, keep=False, **fields):
    """The seat launched as `launched`, on `harness`, goes on in that conversation, `fields`
    beside it, where a hook whose parent is `pid` reported it at `path`: only from the
    seat's own interactive process (`orch.owns_hook`, by `is_client`), with that conversation's
    own file for the seat (`filed`), and no other seat's record naming it (`named_elsewhere`), as
    the records stand once no seat learns one meanwhile (`Harness.learning`).  The one its
    harness says the seat is in (`Harness.conversation`) goes into its record first, whether the
    seat moves or not: a harness that learns it from evidence this very prompt moves on (a
    launch's receipt, the database its agy holds open) may not have written it there yet.  Left,
    that one stays the seat's for its done check (`notify.conversations_of`); one it goes back to
    is its current one again, read once.  A seat in none yet, or only in another seat's, takes
    this one as its first; one in a conversation its harness cannot resume stays there.  To
    `keep` one is to add it to those it left, unless it is among them already, and move nothing:
    a report that may come late or twice then undoes no move.  No seat's lock, which a delivery
    holds while it types the very prompt a hook may report: the seat's name holds under `claims`
    instead."""
    from .. import notify, orch
    if (os.environ.get("AK_RUN_ROLE") == "worker" or not isinstance(conversation, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]+", conversation) or conversation.startswith("-")
            or not isinstance(path, str)):
        return
    if config.session_records().get(config.resolve_session(launched), {}).get(
            "conversation") == conversation:
        return      # the seat's already: decided without waiting on a rename
    with claims():
        name = config.resolve_session(launched)
        record, plugin = config.session_records().get(name, {}), load(harness)
        if orch.seat_harness(record) != harness or not record.get("cwd"):
            return
        current = plugin.conversation(record, record["cwd"])
        current = None if current in named_elsewhere(config.session_records(), name) else current
        if current and not plugin.resumable(record, record["cwd"], current):
            return
        if current and record.get("conversation") != current:
            record = config.update_session(name, conversation=current) or record
        if (record.get("conversation") == conversation
                or not (own := filed(record, conversation))
                or Path(path).resolve() != Path(own).resolve()):
            return
        session = orch.find(name)
        if not session or not orch.owns_hook(session, pid, is_client):
            return
        with plugin.learning():
            if conversation in named_elsewhere(config.session_records(), name):
                return
            if keep and conversation in (was.get("conversation") for was in record.get("left", [])):
                return
            fields = ({"left": notify.left(record, harness, conversation)} if keep else
                      {"conversation": conversation, **fields, "left": [
                          was for was in notify.left(record, harness, current)
                          if was["conversation"] not in (conversation, None)]})  # none to leave yet
            while (config.update_session(name, **fields) is None
                   and config.resolve_session(name) != name):
                name = config.resolve_session(name)     # moved meanwhile: written where it went


def recorded_conversations(record):
    """Ids already proven by a seat record; `owned` must neither discover nor claim one."""
    return [record.get("conversation"), *(module.owned(record) for module in _plugins("owned"))]


def named_elsewhere(records, name):
    """Each conversation a seat record other than `name`'s names, as its own or as one it left:
    never that seat's to claim or learn."""
    return {conversation for other, record in records.items() if other != name
            for conversation in (*recorded_conversations(record),
                                 *(was.get("conversation") for was in record.get("left") or ()
                                   if isinstance(was, dict)))}


def user_message(at, text):
    """Keep the recorded text and time, never inventing either for a notice."""
    if not isinstance(text, str) or not text:
        return None
    at = moment(at)
    return None if at is None else {"at": at, "text": text}


def prompt(entry):
    """The owner's words one transcript line holds, or None for bookkeeping, injected rules,
    a tool result or anything else: whichever harness wrote it says so in its module's
    `prompt`, and no two write the same shape."""
    for module in _plugins("prompt"):
        said = module.prompt(entry)
        if said is not None:
            return said
    return None


def starts_turn(entry):
    """Whether this event starts a new turn, superseding all earlier usage in the stream."""
    return any(module.starts_turn(entry) for module in _plugins("starts_turn"))


def zero_is_placeholder(entry):
    """Whether a harness wrote a zero in this event because usage was unavailable."""
    return any(module.zero_is_placeholder(entry) for module in _plugins("zero_is_placeholder"))


def reported_tokens(out):
    """Kept turn usage, including a plugin's session store when events carry no counters."""
    from .. import history
    out = Path(out)
    total = history.event_tokens(out / "events.jsonl")
    if total is None:
        for module in _plugins("tokens"):
            total = module.tokens(out)
            if total is not None:
                break
    return total


def turn_token_counts(run_dir):
    """Kept event files mapped to (reported usage, turn spend) by their harness."""
    return {path: (total, spent) for module in _plugins("token_counts")
            for path, total, spent in module.token_counts(run_dir)}


def config_entries():
    """Where each harness keeps the trust and MCP entries agentkit writes for it, as
    [{"file": its config, read as JSON or TOML by its suffix, "trust": the table of trusted
    directories, "mcp": the table of MCP servers}], from every plugin that keeps any.
    `ak gc` prunes the entries naming a gone sandbox or checkout."""
    return [module.config_entries() for module in _plugins("config_entries")]


def conversation_stores():
    """Where each harness keeps conversations nothing else ends, as [{"harness": its name,
    "root": a folder, "pattern": the glob under it, at its depth, of one conversation's file or
    folder, "id": a regex that name fullmatches, its first group the conversation's id,
    "names": how many names one's file may have, 1 unless the store says}], from every plugin
    that keeps any, each in as many folders as it keeps.  `ak gc` ends one nobody wrote to for
    30 days, as Claude Code ends its own, unless a seat holds it."""
    return [{"harness": module.__name__.rpartition(".")[2], "names": 1, **store}
            for module in _plugins("conversation_stores") for store in module.conversation_stores()]


def seat_stores():
    """The folders a harness keeps its seats' conversations in where its turns' are in others
    (`[worker] sessions`), from every plugin that keeps any: what its seats carry on from."""
    return [folder for module in _plugins("seat_stores") for folder in module.seat_stores()]


def idle_conversations(before):
    """Each conversation a harness keeps as rows of its own database and never ends itself, as
    [{"harness": its name, "id": its id}]: a top-level one nobody updated since `before` (Unix
    seconds), which takes its children along when it ends."""
    return [{"harness": module.__name__.rpartition(".")[2], "id": conversation}
            for module in _plugins("idle_conversations")
            for conversation in module.idle_conversations(before)]


def end_conversation(harness, path, ends):
    """End the conversation that file, or that id of `idle_conversations`, keeps, the harness's
    own way, with whatever it indexed of it, only if `ends(*its other parts)` holds once
    nothing of it can change before it goes.  True where an id's conversation went."""
    return _module(harness).end_conversation(path, ends)


@functools.cache
def _plugins(hook):
    """Every plugin module beside this file that answers `hook`.  Found in this package, not
    the adapter directories, so `ak gc`'s planning, which reads only what it plans for, can ask."""
    modules = (_module(path.stem) for path in sorted(Path(__file__).resolve().parent.glob("*.py")))
    return tuple(module for module in modules if hasattr(module, hook))


def _module(name):
    """`agentkit/harness/<name>.py`, or None where that harness brings no Python.

    Only a plain file beside this one, named exactly for the harness, is imported: a harness
    name is a path component and never a dotted import path, so nothing else can be reached
    from here.
    """
    if not isinstance(name, str) or not config.HARNESS.fullmatch(name):
        return None
    if not (Path(__file__).resolve().parent / f"{name}.py").is_file() or not name.isidentifier():
        return None
    try:
        return importlib.import_module(f".{name}", __name__)
    except ImportError:
        return None


class Harness:
    """One harness's hooks, each answered by its module or by the default beside it.

    The manifest is read on every access rather than remembered, because `config.manifest`
    already caches it by mtime and an adapter toml that changes must show up on the next draw.
    """

    def __init__(self, name):
        self.name = name
        self.module = _module(name)

    def _section(self, table, defaults):
        block = config.manifest(self.name).get(table)
        return {**defaults, **(block if isinstance(block, dict) else {})}

    def _hook(self, name):
        return getattr(self.module, name, None)

    # --- the adapter manifest's own words ---------------------------------

    @property
    def update(self):
        """Its `[update]` table: the commands that move it, and what it cannot put back."""
        return self._section("update", UPDATE)

    @property
    def usage(self):
        """Its `[usage]` table: a captured probe, a stripped timestamp, a spendable reset."""
        facts = self._section("usage", USAGE)
        facts["none"] = bool(facts.get("none"))
        return facts

    def plan_name(self, plan):
        """What a screen calls `plan`, one its `login-end` names: its `[plan_names]` word for
        it, else those words."""
        named = self._section("plan_names", {}).get(plan)
        return named if isinstance(named, str) else plan

    def lost(self, said):
        """Whether a failed turn's own output says the harness holds no such conversation: its
        `[stall]` `lost` words, as `failure` reads the others."""
        block = config.manifest(self.name).get("stall")
        listed = block.get("lost") if isinstance(block, dict) else None
        return any(isinstance(word, str) and says(said, word) for word in listed or ())

    def failure(self, said, ran=True):
        """What a failed turn's own output says, in its `[stall]` words: (outcome, word).

        `said` is the harness's own -- its stderr, its failure events, a final.md nothing
        answered (`turns.harness_said`), a seat's error line -- never the model's answer, and a
        word counts only standing on its own (`says`).  A spent window (`quotas`) outranks a
        refusal (`refusals`), and a refusal an outage (`outages`); where every quota word said
        is only a rate limit (`limited`), the window is LIMITED rather than SPENT, with the
        same first word.  In a turn that never `ran` -- it left no answer at all -- a `faults`
        word says the harness could not run it, and that outranks the rest, unless an outage
        word says the provider was down beside it.  (None, None) where it said none of them.
        """
        def first(key):
            return next(self._heard(key, said), None)

        outage = self.outage(said)
        fault = None if ran or outage else first("faults")
        quotas = list(self._heard("quotas", said))
        spent = LIMITED if all(limited(word) for word in quotas) else SPENT
        for outcome, word in ((FAULT, fault), (spent, quotas[0] if quotas else None),
                              (REFUSAL, first("refusals")), (OUTAGE, outage)):
            if word:
                return outcome, word
        return None, None

    def outage(self, said):
        """The `[stall] outages` word that output says, or None: the provider was down, whatever
        else it says beside that."""
        return next(self._heard("outages", said), None)

    def _heard(self, key, said):
        block = config.manifest(self.name).get("stall")
        listed = block.get(key) if isinstance(block, dict) else None
        words = (listed if isinstance(listed, list) else []) + list(STALL.get(key, ()))
        return (word for word in words if isinstance(word, str) and says(said, word))

    @property
    def conversation_facts(self):
        return self._section("conversation", {"fresh_words": "", "always_offered": False})

    @property
    def fresh_words(self):
        """What a seat starting without a past is said to be doing, in this harness's words."""
        return self.conversation_facts.get("fresh_words") or FRESH_WORDS

    @property
    def always_offered(self):
        """Whether a seat of this harness keeps its row after tmux has lost it.

        True where ownership is decided by evidence outside the record -- a launch receipt --
        so a row has to be recomputed rather than read, and a seat that owns nothing is still
        offered, under its own name, starting fresh.
        """
        return bool(self.conversation_facts.get("always_offered"))

    # --- the conversation a seat holds ------------------------------------

    def seat_auth(self, account, provider=None):
        """Whether this account can open a seat for `provider`, including logins only seats support."""
        hook = self._hook("seat_auth")
        if hook:
            return hook(account, provider)
        from .. import worker
        # A second subscription of one OpenCode provider is signed in to that provider alone:
        # asking about every provider on the harness refused it over another provider's login and
        # kept a seat on a spent usual login while the second subscription had room (review of the
        # named OpenCode login task, 2 Dec 2026). The owner, 19 Nov 2026: "Obvisouly the account
        # should switch if another has usage remaining. This should happen as fast as possible.";
        # of every harness, 26 Nov 2026: "All should work the same way with ak."; asked on 30 Nov
        # 2026 whether to build a second login on OpenCode: "Build it".
        return worker.auth_ok(self.name, seat=True, account=account, provider=provider)

    def checked(self, account):
        """What a launch on that login checks before its adapter is asked, refusing it with a
        `config.Error`; the env pairs that tell the adapter it is done, so the adapter starts
        nothing to do it again.  By default nothing."""
        hook = self._hook("checked")
        return hook(account) if hook else {}

    def conversation(self, record, cwd=None):
        """The conversation this seat owns: by default the one its record was launched with."""
        hook = self._hook("conversation")
        return hook(record, cwd) if hook else record.get("conversation")

    def learning(self):
        """Held while this harness learns which conversation a seat owns (`conversation`), and
        while a seat claims one (`claim`), so neither takes one the other is taking: by default
        it learns none, and nothing is held."""
        hook = self._hook("learning")
        return hook() if hook else contextlib.nullcontext()

    def claim(self, record, cwd=None):
        """(The conversation `conversation` gives while each file its proof reads is as it is
        now, those files): claimed, the proof not made, for a harness whose proof reads the
        conversation itself, as Codex's reads its rollout's first line.  By default what
        `conversation` gives, and no file."""
        hook = self._hook("claim")
        return hook(record, cwd) if hook else (self.conversation(record, cwd), [])

    def resumable(self, record, cwd, conversation):
        """Whether that conversation may be resumed: by default only a launcher-issued id."""
        hook = self._hook("resumable")
        if hook:
            return bool(hook(record, cwd, conversation))
        return bool(conversation) and record.get("id_source") == LAUNCHER

    def restart_word(self, record):
        """Why a row restarts instead of resuming, or None where it has no words for it."""
        hook = self._hook("restart_word")
        return hook(record) if hook else None

    def switchable(self, model, effort):
        """Whether its running seat takes `model` at `effort` from its `[switch]` lines, rather
        than only from a launch: by default it does."""
        hook = self._hook("switchable")
        return hook(model, effort) if hook else True

    def reconcile(self, record):
        """The record fields to write down before anything claims this seat is resumable.

        By default a conversation the launcher did not hand out is not this seat's to resume,
        and is dropped rather than offered.
        """
        hook = self._hook("reconcile")
        if hook:
            return hook(record)
        return ({"conversation": None, "resumable": False}
                if record.get("conversation") and record.get("id_source") != LAUNCHER else {})

    def launched(self, name, cwd, conversation):
        """Write down what this launch owns; the env pairs its command has to carry.

        By default the launcher's own id is the record, and the command needs nothing.
        """
        hook = self._hook("launched")
        if hook:
            return hook(name, cwd, conversation)
        issued(name, conversation)
        return {}

    @property
    def first_turn_rulebook(self):
        """Whether the harness hands its launch rulebook only to a thread's first turn."""
        return self._hook("FIRST_TURN_RULEBOOK") is True

    def follow(self, launched, payload, pid):
        """The seat goes on in the conversation its own process went to, as that hook's payload
        says (`claim`); by default it stays on the one it was launched on."""
        hook = self._hook("follow")
        if hook:
            hook(launched, payload, pid)

    def plain_stop(self, script, caller):
        """PIDs of hooks/seat-state.sh and its original caller at a main Stop."""
        if hook := self._hook("plain_stop"):
            hook(script, caller)

    def follow_prompt(self, launched, payload, pid, owner, after_news):
        """Recover a missed session change after this prompt's usual output, or follow its owner."""
        if recover := self._hook("recover_prompt"):
            after_news.callback(recover, launched, payload, pid)
        elif owner:
            self.follow(launched, payload, pid)

    def title_command(self, name):
        """The line that changes a seat's launch title, or None for a harness without one."""
        hook = self._hook("title_command")
        return hook(name) if hook else None

    def sync_title(self, name, record):
        """Set a title without typing: True once confirmed, False pending, None unsupported."""
        hook = self._hook("sync_title")
        return hook(name, record) if hook else None

    @property
    def prompt_hook(self):
        """Its manifest's `UserPromptSubmit` event, or None: the hook that reports each prompt
        as it is sent, the owner's answer to a question among them."""
        events = (config.manifest(self.name).get("hooks") or {}).get("event") or ()
        return next((event for event in events
                     if isinstance(event, dict) and event.get("name") == "UserPromptSubmit"), None)

    @property
    def prompt_context(self):
        """Does what its `UserPromptSubmit` hook prints as `hookSpecificOutput.additionalContext`
        reach the model with that prompt (`context` on that event in its manifest)?"""
        return (self.prompt_hook or {}).get("context") is True

    def context_fits(self, text):
        """Does `text` reach the model whole from its prompt hook: no longer than that event's
        `context_limit`, in UTF-16 code units as Claude Code counts it, or `context_bytes`, in
        bytes as Codex does?  Where neither is declared, any length does."""
        hook = self.prompt_hook or {}
        return (len(text.encode("utf-16-le")) // 2 <= hook.get("context_limit", math.inf)
                and len(text.encode()) <= hook.get("context_bytes", math.inf))

    @property
    def title_facts(self):
        """The original title-hook contract; adapters can require a stored receipt instead."""
        return self._section("title", {"at_launch": True, "unreadable": True})

    def title_ready(self, record, state):
        """May this owned conversation accept a title now, including a retry?"""
        hook = self._hook("title_ready")
        return hook(record, state) if hook else True

    def session_title(self, record):
        """The latest custom title, empty if absent, or None if the record cannot be read."""
        hook = self._hook("session_title")
        return hook(record) if hook else None

    def forget(self, record):
        """Drop whatever else this harness kept for a seat that is ending."""
        hook = self._hook("forget")
        if hook:
            hook(record)

    def retire(self, record):
        """Drop that launch's receipt alone: the one a started launch replaced, or one whose
        harness never started.  The seat goes on, so nothing else it kept goes."""
        hook = self._hook("retire")
        if hook:
            hook(record)

    def opened(self, cwd, conversation, account=None):
        """Has the harness written that conversation down yet, where the login `account` reads?

        Not a question of whose conversation it is -- the launcher settled that -- only of
        whether there is one to resume.  A store nothing here knows is taken at its word.
        """
        hook = self._hook("opened")
        return bool(hook(cwd, conversation, account)) if hook else True

    def hold_history(self, cwd, conversation, source, target, *, continuing):
        """Hold the source history across a login move. Yield `(held, check)`: whether source or
        retained history already exists, and a final check for `resumed` (or None where `opened`
        alone decides)."""
        hook = self._hook("hold_history")
        if hook:
            return hook(cwd, conversation, source, target, continuing=continuing)
        return contextlib.nullcontext((False, None))

    def transcript(self, record, cwd, conversation):
        """Where that conversation's transcript is, for a model taking the seat over.

        A path the new orchestrator can read the last exchange from, a database where its
        harness keeps it in one, or None where there is none yet or this harness names none.
        """
        hook = self._hook("transcript")
        return hook(record, cwd, conversation) if hook else None

    def keep(self, record, cwd, conversation):
        """Give that conversation's own file, where its harness deletes it in time, a second
        name of ak's that outlives it.  The tick's alone (`watch.keep_conversations`), so no
        two readers race to give one."""
        hook = self._hook("keep")
        if hook and conversation:
            hook(record, cwd, conversation)

    def said(self, record, cwd, conversation):
        """That conversation as {who: "user" or "model", text}, oldest first, read from the
        harness's own store each time: what the user side typed, ak included, and the model's
        visible answers, never tool calls or results, thinking, subagents, compaction summaries
        or protocol frames.  None where this harness keeps nothing ak can read."""
        hook = self._hook("said")
        return hook(record, cwd, conversation) if hook else None

    def compacted(self, record, cwd, conversation):
        """The summary of that conversation's last compaction, read where `said` reads it, as
        (text, when its line was written in seconds since the epoch, the turns after it as `said`
        gives them, read in the same pass), or None: none there, or the last holding no text, for
        which an older one never stands."""
        hook = self._hook("compacted")
        return hook(record, cwd, conversation) if hook else None

    def compactions(self, conversation):
        """How many compactions that conversation's store holds, where the harness has no hook to
        say one happened (`orch.rulebook_compacted`); 0 for any other."""
        hook = self._hook("compactions")
        return hook(conversation) if hook else 0

    def calls(self, record, cwd, conversation, after=None):
        """The tool calls that conversation made since `after` (the owner's last word, in seconds
        since the epoch; None for every call), read where `said` reads it, as (name, input as
        recorded), oldest first; none where this harness reads none."""
        hook = self._hook("calls")
        return hook(record, cwd, conversation, after) if hook else []

    def unread(self, record, cwd, conversation):
        """What that conversation was sent while it worked and never took in, oldest first, as (when
        in seconds since the epoch, text): its harness's process alone held it, so it ends there."""
        hook = self._hook("unread")
        return hook(record, cwd, conversation) if hook else []

    def read_by(self, record, cwd, conversation):
        """The names of the file that conversation's messages and answers are read from, in the
        order its readers try them (`entries`), or of its files, oldest first, where its harness
        goes on in another; none where it has no file yet.  None where its harness keeps it in
        no file of its own, as in a database, or names none."""
        hook = self._hook("read_by")
        if not hook:
            return None
        names = hook(record, cwd, conversation)
        return _names(names) if names else []

    def raw(self, was):
        """Where each command run in the conversation `was`, an entry of a seat's `left`, stands
        with its output: every file it is read from now, one of two names once
        (`claude.kept`), else the transcript recorded as the seat left it."""
        conversation, found = was["conversation"], {}
        for name in (self.read_by(was, was.get("cwd"), conversation)
                     or filter(None, [was.get("transcript")])):
            with contextlib.suppress(OSError):
                info = os.stat(name)
                found.setdefault((info.st_dev, info.st_ino), str(name))
        # a database holds other conversations too
        return [name if conversation in name else f"{name} (session {conversation})"
                for name in found.values()]

    @property
    def reads_messages(self):
        """Whether it can say which messages of a conversation are the owner's (`user_messages`)."""
        return self._hook("user_messages") is not None

    @property
    def names_answered(self):
        """Whether its messages name the questions they answer (`replies`)."""
        return self._hook("card_answers") is not None

    def user_messages(self, record, cwd, conversation, *, seat=None, after=None):
        """Owner messages, oldest first, as {at: Unix seconds, text: original words}.

        The plugin rejects its own synthetic input. A queued result must match both its
        message id and text in the named conversation. The seat's typing receipts remove
        ak's input, a line each at most, in whichever of the seat's conversations it went into
        (`notify.conversations_of`): the one it names, and each copy of that line in another,
        else the first after it in another, as a screen showing another than the seat's record
        names takes it (`grokbuild.follow`).
        Relayed owner replies and identical later prompts stay.
        A native answer may include `replies`, the opaque ids of the questions it answers.
        With `after`, only messages dated later than it are returned. Outside `strictly`,
        earlier conversations go unread when there are none or each later text has
        receipts naming this conversation alone.
        """
        hook = self._hook("user_messages")
        if not hook:
            return []

        def read(*args):
            return sorted(hook(*args), key=lambda message: message["at"])

        def public(message):
            # Keep receipt evidence private without changing a shared strict read.
            if "message_id" in message:
                message = message.copy()
                del message["message_id"]
            return message

        said = {conversation: read(record, cwd, conversation)}
        if not seat:
            return [public(message) for message in said[conversation]
                    if after is None or message["at"] > after]
        # Other conversations can only rule a current message out, never supply one.
        later = set()
        if after is not None and not _STRICT.get()[0]:
            later = {message["text"] for message in said[conversation] if message["at"] > after}
            if not later:
                return []
        seat = config.resolve_session(seat)
        receipts = (sent for sent in entries(config.seat_file("input", seat))
                    if sent.get("harness") == self.name)
        local = False
        if later and isinstance(conversation, str) and conversation.strip():
            # A named match here wins first. A fallback elsewhere cannot take a copy here.
            # Use the same receipts to decide and match, even as the file grows.
            receipts = list(receipts)
            relevant = [sent for sent in receipts
                        if isinstance(sent.get("text"), str) and sent["text"] in later]
            local = ({sent["text"] for sent in relevant} == later
                     and all(sent.get("conversation") == conversation for sent in relevant))
            if local:
                receipts = relevant
        if not local:
            from .. import notify
            for plugin, *was in notify.conversations_of(seat):
                if plugin.name == self.name and was[-1] not in said:
                    try:
                        said[was[-1]] = read(*was)
                    except (OSError, ValueError) as exc:
                        unread(exc)     # this one's own words still read
        # every line, oldest first, a conversation's own in its order; lines of two at one time
        # by their conversations' names, so a receipt takes the same whichever is read
        lines = sorted(((message["at"], into, index) for into, messages in said.items()
                        for index, message in enumerate(messages)),
                       key=lambda line: (line[0], str(line[1])))
        taken, excluded = set(), set()

        def match(sent):
            if "message_id" in sent:
                message_id, named = sent["message_id"], sent.get("conversation")
                if not (isinstance(named, str) and named.strip()
                        and isinstance(message_id, str) and message_id.strip()):
                    return None
                return next(((named, index) for index, message in enumerate(said.get(named, ()))
                             if message.get("message_id") == message_id
                             and message["text"] == sent.get("text") and (named, index) not in taken), None)
            named = self.went_into(sent)
            # another only where the one it names was read: one the seat no longer holds, or
            # that cannot be read, may hold its line
            fits = [(into, index) for at, into, index in lines
                    if (into, index) not in taken and said[into][index]["text"] == sent.get("text")
                    and (index >= sent.get("after", math.inf) if into == named
                         else named in said and at >= sent.get("at", math.inf))]
            # the first in the conversation it names, else the first after it
            return min(fits, key=lambda fit: fit[0] != named, default=None)

        # Reserve identified lines before a typing receipt can take them by text.
        for sent in sorted(receipts, key=lambda row: "message_id" not in row):
            if line := match(sent):
                named, found = self.went_into(sent), said[line[0]][line[1]]
                # Claude opens a compacted conversation on copies of the last messages before it
                same = {line} | {(into, index) for at, into, index in lines
                                 if line[0] == named != into and at == found["at"]
                                 and said[into][index]["text"] == found["text"]}
                taken |= same
                if sent.get("source") != "owner":
                    excluded |= same
        return [public(message) for index, message in enumerate(said[conversation])
                if (conversation, index) not in excluded
                and (after is None or message["at"] > after)]

    def receipt(self, record, conversation, text, source="ak"):
        """The typing receipt `user_messages` tells that line by, written before it goes into
        that seat's conversation: the messages already there are `after` it.  Where its harness
        has not named that conversation yet, as on a fresh Codex launch, it keeps what that
        launch wrote in the record (`launch`), by which the harness names it once it has."""
        sent = {"at": time.time(), "text": text, "source": source, "harness": self.name,
                "conversation": conversation,
                "after": len(self.user_messages(record, record.get("cwd"), conversation))}
        if conversation is None:
            sent["launch"] = {key: record[key] for key in LAUNCH_KEYS
                              if record.get(key) is not None}
        return sent

    def went_into(self, sent):
        """The conversation a receipt's line went into: the one it names, else the one its
        launch's own evidence reported (`receipt`), however far its harness has moved that
        launch's evidence on since, as Muse's registry once did (its module's `reported`); None
        while that names none."""
        launch = sent.get("launch")
        if sent.get("conversation") or not isinstance(launch, dict):
            return sent.get("conversation")
        reported = self._hook("reported")
        return reported(launch) if reported else self.conversation(launch)

    def answers(self, record, cwd, conversation, left=False):
        """Each question the owner answered on its own question card, oldest first, as {at,
        question, choices: [{label, description}], answer}: the answer in the owner's words as
        the harness recorded it, the question and choices in the seat's.  Unless its module
        reads them, none; nor one with any part of it not text, nor, but with `left`, one its
        module tells they left without an answer, that one blank."""
        hook = self._hook("answers")
        return [answer for answer in hook(record, cwd, conversation) if all(
            isinstance(text, str) for text in (answer["question"], answer["answer"], *(
                text for choice in answer["choices"]
                for text in (choice["label"], choice["description"]))))
            and (left or answer["answer"].strip())] if hook else []

    def error(self, record, cwd, conversation):
        """The error the harness recorded as that conversation's last event: the text it showed,
        and any kind it typed apart from that text; of a safety check's refusal, `SAFETY_REFUSAL`.

        "" where the conversation went on after it, None where no record exists; OSError where
        one exists and cannot be read.  Only what it said: what it means is `failure`'s and the
        `[auth]` words' to say, as for a screen's error line.
        """
        hook = self._hook("error")
        return hook(record, cwd, conversation) if hook else None

    def error_words(self, record, cwd, conversation):
        """What the harness's failed-turn hook says of `error` -- `error`'s text alone without a
        kind typed apart from it, or with the prefix its hook puts on it -- so `watch.hook_look`
        can compare the record against the hook fact's text.  All of `error` by default."""
        hook = self._hook("error_words")
        return hook(record, cwd, conversation) if hook else self.error(record, cwd, conversation)

    def error_at(self, record, cwd, conversation):
        """(error, when) from the same error entry `error` reads: `when` in seconds since the
        epoch, or None where no error ends the record or the record names no moment.  OSError
        where a record exists and cannot be read."""
        hook = self._hook("error_at")
        return hook(record, cwd, conversation) if hook else (
            self.error(record, cwd, conversation), None)

    @property
    def safety_kinds(self):
        """`[stall] safety_kinds`: the error kinds that say its provider's safety check refused a
        turn; [] where the manifest holds no list there."""
        kinds = self._section("stall", {}).get("safety_kinds")
        return [kind for kind in kinds if kind and isinstance(kind, str)] if isinstance(kinds, list) else []

    def safety_paused(self, record, cwd, conversation):
        """Whether that conversation's last turn ended on its provider's safety check refusing it:
        its error's kind (`error_kind`) is one of `[stall] safety_kinds`.  False where it lists or
        reads none; None where no record exists, OSError where one cannot be read, as `error`."""
        kinds, hook = self.safety_kinds, self._hook("error_kind")
        kind = hook(record, cwd, conversation) if kinds and hook else ""
        return None if kind is None else kind in kinds

    def turn_refused(self, out_dir):
        """Whether its provider's safety check refused the worker's turn that left `out_dir`: the
        error's kind its adapter wrote there is one of `[stall] safety_kinds`."""
        kind = out_dir / "error_kind"
        return kind.is_file() and kind.read_text().strip() in self.safety_kinds

    def goal_refused(self, record, cwd, conversation):
        """When its provider's safety check refused the turn that left that conversation's goal
        stopped, whatever turns ended since, or None (`goal_error`); OSError as `error`."""
        hook = self._hook("goal_error")
        kind, at = hook(record, cwd, conversation) if hook else (None, None)
        return at if kind in self.safety_kinds else None

    def interrupted(self, record, cwd, conversation):
        """When the owner interrupted that conversation's turn, where the harness recorded it as
        the last event -- an end it reports by no hook -- or None.  OSError where a record
        exists and cannot be read."""
        hook = self._hook("interrupted")
        return hook(record, cwd, conversation) if hook else None

    def wrapped_up(self, record, cwd, conversation):
        """When the harness told that conversation's turn its usage limit was reached and to stop
        -- an end that refuses nothing -- where no prompt came after it, or None.  OSError where
        a record exists and cannot be read."""
        hook = self._hook("wrapped_up")
        return hook(record, cwd, conversation) if hook else None

    def card(self, record, cwd):
        """Its harness's own question card in the conversation that seat owns, as the hook fact
        {event, kind, text, at} its going up or its settling writes, or None.  OSError where a
        record exists and cannot be read."""
        hook = self._hook("card")
        return hook(record, cwd, self.conversation(record, cwd)) if hook else None

    def forms(self, record, cwd, conversation):
        """The native question forms its launch lists open in that conversation, or `every` one, each with its
        `id`: [] for none, or None where it publishes no list, as by default.  OSError where
        its list exists and cannot be read."""
        hook = self._hook("forms")
        return hook(record, cwd, conversation) if hook else None

    def unanswered(self, record, cwd, conversation):
        """The owner's prompt that is that conversation's last message, as {at, text}, or None:
        one nothing has answered or interrupted yet.  OSError where a record exists and cannot
        be read."""
        hook = self._hook("unanswered")
        return hook(record, cwd, conversation) if hook else None

    def running(self, record, cwd, conversation):
        """(model id, effort, when) last recorded for that conversation by its harness
        -- the effort None where it records none, when the harness took them by that record, in
        seconds since the epoch (moment) -- or None where it records neither.  OSError where a
        record exists and cannot be read."""
        hook = self._hook("running")
        return hook(record, cwd, conversation) if hook else None

    def still_runs(self, record, cwd, conversation, model, effort):
        """Whether that conversation still ends on that model at that effort, as its plugin tells
        without dating its last answer (`running`); False where the plugin does not say."""
        hook = self._hook("still_runs")
        return bool(hook and hook(record, cwd, conversation, model, effort))

    def same_model(self, entry, model, effort):
        """Whether `entry` launches as `(model, effort)` under another spelling of the same
        id, as Antigravity's full `<model>-<effort>` ids do; False by default."""
        hook = self._hook("same_model")
        return bool(hook(entry, model, effort)) if hook else False

    def last_request(self, record, cwd, conversation):
        """When that conversation's last request to its model went out (or the last tool's result
        before it where the record names no request), with none of the owner's words after it, in
        seconds since the epoch (moment), or None where its harness's plugin does not say."""
        hook = self._hook("last_request")
        return hook(record, cwd, conversation) if hook else None

    def turn_at(self, record, cwd, conversation):
        """When that conversation's record last says a turn of it began, went on or ended, in
        seconds since the epoch (moment), or None where it says none or its harness's plugin does
        not say.  OSError where a record exists and cannot be read."""
        hook = self._hook("turn_at")
        return hook(record, cwd, conversation) if hook else None

    def refused_at(self, record, cwd, conversation):
        """(began, ended) of a conversation ending on a refusal step after its last owner step,
        in seconds since the epoch (moment), or None where its harness's plugin does not say or
        the conversation does not end on one."""
        hook = self._hook("refused_at")
        return hook(record, cwd, conversation) if hook else None

    def main_activity(self, name, expected, deadline=None):
        """'idle', 'active', or 'asking' its owner, for the seat's expected main conversation, None if unknown."""
        hook = self._hook("read_thread_status")
        return hook(name, expected, deadline=deadline) if hook else None

    def queues_on(self, record):
        """The main conversation that seat's launch takes a result on (`queue_result`'s
        `expected`), None while its launch cannot say yet, or False where it takes none that
        way. Only the route: `queue_result` proves the conversation before anything goes."""
        hook = self._hook("result_thread")
        return hook(record) if hook else False

    def queue_result(self, name, expected, line, message_id, allow, deadline=None):
        """Offer one result to the idle main conversation. 'accepted' confirms queueing only.
        Only 'unsent' rules out delivery. Never retry an 'uncertain' offer. The caller holds
        the seat's session lock."""
        return self._to_main("queue_submission", name, expected, line, message_id, allow, deadline)

    def start_queued(self, name, expected, line, message_id, allow, deadline=None):
        """Begin a line `queue_result` queued there that stands in the queue with nothing beside it."""
        return self._to_main("start_submission", name, expected, line, message_id, allow, deadline)

    def continue_main(self, name, expected, line, message_id, allow, deadline=None, *, refused=False, beside=False):
        """Start the idle main conversation again, as `queue_result` offers a result and with its
        answers: its unfinished goal, else `line`. A goal its owner stopped stays: 'unsent', or
        `line` beside one they paused before the message whose turn was `refused`. With `beside`, only
        that goal, in a running turn too: for one refused before that turn (`goal_refused`)."""
        return self._to_main("continue_submission", name, expected, line, message_id, allow, deadline,
                             refused=refused, beside=beside)

    def _to_main(self, hook, name, expected, line, message_id, allow, deadline, **how):
        def receipt():
            return input_receipt(name, {"at": time.time(), "source": "ak", "harness": self.name,
                                        "conversation": expected, "text": line, "message_id": message_id})

        hook = self._hook(hook)
        return hook(name, expected, line, message_id, allow, receipt, deadline=deadline, **how) if hook else "unsent"

    def result_seen(self, name, expected, line, message_id, deadline=None, **hint):
        """True when the result reached a turn on the verified main conversation (saying nothing of
        completion); False once it never will; else None. `hint` (e.g. `offered_at`) bounds how far
        back that reads; one given as None is none."""
        hook = self._hook("read_result_seen")
        hint = {key: value for key, value in hint.items() if value is not None}
        seen = hook(name, expected, line, message_id, deadline=deadline, **hint) if hook else None
        return seen if isinstance(seen, bool) else None

    def holds(self, record):
        """The type of each piece of background work that seat's harness says it runs now, in
        `held_work`'s terms, or None where it cannot be asked: its last Stop's list stands."""
        hook = self._hook("holds")
        return hook(record) if hook else None

    def side_chat_open(self, record):
        """Whether a side chat is open in that seat, shown or not; None where its harness cannot say."""
        hook = self._hook("side_chat_open")
        return hook(record) if hook else None

    def goal(self, record):
        """The goal that seat's harness keeps it at, after how it stands (`active: ...`), or None
        where it has none or cannot be asked now: its conversation may not say it."""
        hook = self._hook("goal")
        return hook(record) if hook else None

    def goal_stopped(self, record):
        """Whether that seat's owner stopped its goal, which ak then leaves (`continue_main`);
        False too where its harness cannot be asked now."""
        hook = self._hook("goal_stopped")
        return bool(hook and hook(record))

    @property
    def keeps_errors(self):
        """Whether `error` reads anything: a transcript alone may hold no error a reader knows."""
        return self._hook("error") is not None

    @property
    def reopens(self):
        """Whether a conversation a seat left on it opens again by its id alone, its plugin's
        `REOPENS`: False by default."""
        return self._hook("REOPENS") is True

    # --- what its own installation and usage call know --------------------

    def identity(self, text, argv):
        """Its `[update] version` output as a build identity, refined where it has more to say."""
        hook = self._hook("identity")
        return hook(text, argv) if hook else text

    def snapshots(self):
        """Whether an upgrade of it is put back from a local snapshot it takes itself (`snapshot`).

        False by default: its `[update] revert` puts it back, or nothing can.
        """
        return self._hook("snapshot") is not None

    def snapshot(self, harness, identity, version):
        """Its installed build, saved and verified before `ak update` moves it: a context
        manager whose `restore()` puts it back.  Only for a harness that `snapshots()`.

        `harness` is its `ak update` plan entry, `identity` the build installed now and
        `version(harness)` how `ak update` reads the installed identity.
        """
        return self._hook("snapshot")(harness, identity, version)

    def signed_in(self, state_dir, account):
        """A sign-in to `account` ended: drop what this harness kept of the login before it."""
        hook = self._hook("signed_in")
        if hook:
            hook(state_dir, account)

    def usage_extra(self, out, data, state_dir):
        """After a usage probe: whatever else this harness knows about what it just said."""
        hook = self._hook("usage_extra")
        if hook:
            hook(out, data, state_dir)

    def usage_recorded(self, state_dir, now):
        """Meters this harness wrote down itself -- a refused run's quota -- still standing, or []."""
        hook = self._hook("usage_recorded")
        return hook(state_dir, now) if hook else []

    def refusal_meter(self, name, seconds, same=()):
        """The live name and length behind a refusal's label, or None for a regular meter.
        `same` holds (name, length) pairs of meters with the same reset."""
        hook = self._hook("refusal_meter")
        return hook(name, seconds, same) if hook else None

    def usage_policy(self, entry, effort):
        """Whether that config.toml entry is a probe of this harness's own to run.

        False by default: a harness with no probe of its own has no policy to satisfy.
        """
        hook = self._hook("usage_policy")
        return bool(hook(entry, effort)) if hook else False

    def mode(self, entry):
        """`subscription` or `payg` where the harness's own config says how that model is paid.

        None by default: config.toml's `[providers.*] mode` stands.
        """
        hook = self._hook("mode")
        return hook(entry) if hook else None

    def tmp_rule(self, table):
        """A temp rule for this process inventory, or None when the harness owns no folder.

        The rule takes (path, now, paths, *, kind=None, observe=None, expected=None,
        on_identity=None) and returns (removal reason, nested candidates) or None if unowned.
        Given the kind of a nested candidate, it returns a removal function only if the
        candidate still qualifies with the planned stat fingerprint `expected`.
        """
        hook = self._hook("tmp_rule")
        return hook(table) if hook else None

    def register_mcp(self, servers):
        """Point this harness at `servers` in its own config, as `ak browser mcp-register`
        does: what it did and where, or None where its plugin writes no MCP entry.

        `servers` is {name: {"url": …}} for a server by URL and {name: {"command", "args",
        "env"}} for one it starts itself.
        """
        hook = self._hook("register_mcp")
        return hook(servers) if hook else None

    # --- what seats and headless turns spent ---------------------------------

    def seat_token_sources(self, record, conversation=None):
        """Usage logs for this seat and its children, or for `conversation` alone where the seat
        left it (`notify.left`), each a path filed under the record's login; None means no reader
        is available."""
        hook = self._hook("seat_token_sources")
        if not hook:
            return None
        return hook(record) if conversation is None else hook(record, conversation)

    def seat_token_stamp(self, source):
        """A reader-versioned string identifying a quiet whole source, else None."""
        hook = self._hook("seat_token_stamp")
        return hook(source) if hook else None

    def seat_token_entries(self, source):
        """Each entry of that usage source for `seat_token_usage` and `seat_turn`, the source
        read whole, where it is no log of lines, as a database is; None where it is
        one, as by default.  OSError where it cannot be read."""
        hook = self._hook("seat_token_entries")
        return hook(source) if hook else None

    def seat_token_usage(self, entry, cursor):
        """One log entry's (time, unique event id, tokens, model, [input, cache write, cache
        read, output]), model and counts None where unknown; or None.  cursor survives readings;
        what an entry changed in it is undone where its usage files no row."""
        hook = self._hook("seat_token_usage")
        return hook(entry, cursor) if hook else None

    def seat_turn(self, entry):
        """One log entry's (the moment a turn ended, unique event id, its seconds) as this
        harness timed the turn itself, or None."""
        hook = self._hook("seat_turn")
        return hook(entry) if hook else None

    def record_turn(self, out, state_dir, account):
        """Import this harness's reports after the box closes, without exposing ak's records."""
        hook = self._hook("record_turn")
        if hook:
            hook(Path(out), state_dir, account)

    def tokens(self, out):
        """The tokens the turn written to `out` spent, or None where this harness said nothing.

        By default they are in the event log its adapter wrote there; a harness that keeps
        them elsewhere reads them from there.
        """
        hook = self._hook("tokens")
        if hook:
            return hook(Path(out))
        from .. import history   # here, not at the top: history is what reads this
        return history.event_tokens(Path(out) / "events.jsonl")

    def turn_usage(self, out):
        """(the session holding the turn's usage, None where none does; False where its counts
        are this turn's alone, else, as they total that session, what it said the turn used
        itself, zeros where it did not; {model: (input, cache write, cache read, output)}) the
        turn written to `out` reported, the model None where it named none; None where it
        reported none, as by default.
        """
        hook = self._hook("turn_usage")
        return hook(Path(out)) if hook else None

    def token_replay(self):
        """Scope for one worker history replay so a harness keeps a consistent view."""
        hook = self._hook("token_replay")
        return hook() if hook else contextlib.nullcontext()

    def replay_turn_usage(self, out, recorded):
        """`turn_usage`, given `recorded(turns)` for earlier turns already kept in this run."""
        hook = self._hook("replay_turn_usage")
        return hook(Path(out), recorded) if hook else self.turn_usage(out)

    def later_turns(self, out):
        """Later turns that could have counted this one's usage, nearest first."""
        hook = self._hook("later_turns")
        return hook(Path(out)) if hook else ()

    def later_turn_counts(self, out, recorded):
        """(turn, spent) for later turns, accounting for `recorded(turns)` where needed."""
        hook = self._hook("later_turn_counts")
        if hook:
            return hook(Path(out), recorded)
        return ((later, self.tokens(later)) for later in self.later_turns(out))

    def turn_meters(self, out):
        """The meters the turn in `out` reported about its own account, or [].

        By default a harness reports none: only one that prints its account's limits in
        its stream has anything to say, and what it says is endpoint-shaped meters.
        """
        hook = self._hook("turn_meters")
        if hook:
            return hook(Path(out))
        return []

    @property
    def turn_windows(self):
        """The names of the meters `turn_meters` reads: none by default."""
        hook = self._hook("turn_windows")
        return frozenset(hook() if hook else ())

    def status_meters(self, windows):
        """The meters a seat's status render said of its own account (`watch.hook_meters`)."""
        hook = self._hook("status_meters")
        return hook(windows) if hook else []

    def seat_dirs(self, home):
        hook = self._hook("seat_dirs")
        return hook(home) if hook else []


def load(name):
    """The plugin for that harness: its module's hooks where it has them, defaults elsewhere.

    Kept per name, because the module is all it holds: the manifest behind every fact it
    answers is read through `config.manifest`, which rereads a toml the moment it changes.
    """
    key = name if isinstance(name, str) else ""
    if key not in _LOADED:
        _LOADED[key] = Harness(name if isinstance(name, str) else None)
    return _LOADED[key]
