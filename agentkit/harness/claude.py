"""Claude Code: its launched conversation, followed by its hooks and live client records.

An alternate login also needs the seat's trust in its own config directory; it reads the usual
login's settings through a link (adapters/claude.sh's `share`).
"""

from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
import codecs
import hashlib
import json
import math
import os
import re
import stat
import sys

SOURCE = "claude-hook"
TMP_CLAUDE_AGE = 86400          # a gone session's scratch folder goes after a day
TMP_SESSION = "claude-session"
PROJECT_CUT = 200               # Claude Code ends a project name past this with a hash of the path
# a conversation a seat left here opens again by its id alone, `--resume <id>` (`Harness.reopens`)
REOPENS = True


# What Claude Code writes as the conversation's last message when the owner interrupts a turn
# with Esc after it said anything, the turn's only end it reports: no Stop comes.
INTERRUPTS = ("[Request interrupted by user]", "[Request interrupted by user for tool use]")


def project(cwd):
    """The folder Claude Code files a working directory's conversations and scratch under.

    Its JavaScript replaces each UTF-16 unit that is not an ASCII letter or digit, so a
    character beyond the BMP leaves two hyphens.  A longer name keeps its start and ends with
    the path's 31-times string hash, as a signed 32-bit number's magnitude in base 36, so two
    long paths sharing that start stay apart.
    """
    text = str(cwd)
    name = re.sub(r"[^A-Za-z0-9]", lambda m: "--" if ord(m[0]) > 0xFFFF else "-", text)
    if len(name) <= PROJECT_CUT:
        return name
    units = text.encode("utf-16-be", "surrogatepass")
    value = 0
    for at in range(0, len(units), 2):
        value = (value * 31 + int.from_bytes(units[at:at + 2], "big")) & 0xFFFFFFFF
    value = abs(value - (value >> 31 << 32))
    digits = ""
    while value or not digits:
        value, digit = divmod(value, 36)
        digits = "0123456789abcdefghijklmnopqrstuvwxyz"[digit] + digits
    return f"{name[:PROJECT_CUT]}-{digits}"


def config_dir(record):
    account = record.get("account")
    return Path.home() / (f".claude-{account}" if account and account != "default" else ".claude")


def transcript_path(record, conversation):
    return config_dir(record) / "projects" / project(record["cwd"]) / f"{conversation}.jsonl"


def kept(conversation):
    """ak's own name for that conversation's transcript, which the tick gives it (`keep`)."""
    from .. import config
    return config.STATE / "conversations" / f"claude-{conversation}.jsonl"


def keep(record, cwd, conversation):
    """Give that conversation's transcript ak's own name (`kept`) where it has none yet: a hard
    link, the same file, so what Claude wrote stays after its `cleanupPeriodDays` delete its
    own.  Claude appends a transcript in place, so a link made once stays the file it writes;
    it is never replaced, and one of a transcript Claude writes anew keeps the old file.
    Nothing is kept where no link can be made, as across two filesystems."""
    if not record.get("cwd"):
        return
    try:
        kept(conversation).parent.mkdir(parents=True, exist_ok=True)
        os.link(transcript_path(record, conversation), kept(conversation))
    except OSError:
        pass        # no transcript yet, a link made already, or none can be made


def conversation_stores():
    """ak's names (`kept`): Claude ends its own transcripts, never these, each a second name of
    one while Claude keeps it."""
    copies = kept("*")
    return [{"root": copies.parent, "pattern": copies.name,
             "id": re.compile(r"claude-(.+)\.jsonl"), "names": 2}]


def end_conversation(path, ends):
    """ak's name alone: the transcript it names, while Claude keeps it, is Claude's to end."""
    if ends():
        os.unlink(path)


def read_by(record, cwd, conversation):
    """The names that conversation's transcript is read by, in order (`harness.entries`):
    Claude's own while it is there, then ak's (`kept`), the same file Claude deleted.  None
    where the seat has no conversation or no checkout."""
    if conversation and record.get("cwd"):
        return [transcript_path(record, conversation), kept(conversation)]
    return None


def transcript(record, cwd, conversation):
    """The transcript the new orchestrator reads the last exchange from.

    Only where the harness has written one: a conversation nobody typed into has no
    file, and the handover says so instead of pointing at it.
    """
    if not conversation or not record.get("cwd"):
        return None
    path = transcript_path(record, conversation)
    return str(path) if path.is_file() else None


def seat_token_sources(record, conversation=None):
    conversation = record.get("conversation") if conversation is None else conversation
    if (not isinstance(conversation, str) or not re.fullmatch(r"[\w-]+", conversation)
            or not isinstance(record.get("cwd"), str) or not record["cwd"]):
        return []
    path = transcript_path(record, conversation)
    return [path, *path.with_suffix("").glob("subagents/**/*.jsonl")]


def zero_is_placeholder(entry):
    """Claude Code (2.1.346) fills in zeros on both the synthetic API error message and
    the closing result when the API gave no counts."""
    if entry.get("type") == "result":
        return entry.get("terminal_reason") == "api_error"
    return entry.get("type") == "assistant" and (
        entry.get("is_api_error_message") is True or entry.get("isApiErrorMessage") is True)


def seat_token_usage(entry, cursor):
    from . import TOKEN_TYPES
    if entry.get("type") != "assistant":
        return None
    message = entry.get("message") or {}
    usage = message.get("usage") or {}
    counts = [usage.get(key, 0) for key in TOKEN_TYPES]
    if set(TOKEN_TYPES) & set(usage) and all(type(value) is int and value >= 0 for value in counts):
        if not any(counts) and zero_is_placeholder(entry):
            return None
        model = message.get("model")
        return (entry.get("timestamp"), message.get("id") or entry.get("uuid"), sum(counts),
                model if isinstance(model, str) else None, counts)


def seat_turn(entry):
    """The turn whose end Claude Code wrote down with the length it timed."""
    from . import seconds
    if (isinstance(entry, dict) and entry.get("type") == "system"
            and entry.get("subtype") == "turn_duration"
            and (length := seconds(entry.get("durationMs"))) is not None):
        return entry.get("timestamp"), entry.get("uuid"), length


def starts_turn(entry):
    return (entry.get("type"), entry.get("subtype")) == ("system", "init")


def _is_turn_entry(entry):
    return entry.get("type") == "result" or starts_turn(entry)


def _read_worker(stream, messages, session=None):
    """Keep the last turn's messages and return the last result or init and latest matching init."""
    from . import event_entries
    found = init = None
    for n, entry in enumerate(event_entries(stream)):
        if _is_turn_entry(entry):
            found = entry
            if starts_turn(entry):
                messages.clear()
                if not session or entry.get("session_id") == session:
                    init = entry
        else:
            _keep_message(messages, entry, (None, n))
    return found, init


def _worker_receipts(out):
    from .. import box, config
    with suppress(OSError):
        report = (out / box.PROCESSES).lstat()
        if stat.S_ISREG(report.st_mode) and report.st_size:
            with config.open_regular(out / "harness", nofollow=True) as marker:
                return marker.read().strip() == b"claude"
    return False


def turn_usage(out):
    """The turn's last result's counts, as `Harness.turn_usage` gives them.

    `modelUsage` totals the session, its subagents too, which the turn's own `usage` leaves
    out.  Without it the result counts that `usage` under no model.  A killed turn or a refusal
    with no counts keeps the usage of the turn's own messages.
    """
    from . import last_entry, token_counts
    from .. import closed_stream
    out = Path(out)
    events = out / "events.jsonl"
    archived_messages = None
    try:
        result = last_entry(events, _is_turn_entry, skip=(ValueError, RecursionError))
    except FileNotFoundError:
        archived_messages = {}
        try:
            with closed_stream.open_text(events) as stream:
                result, _ = _read_worker(stream.buffer, archived_messages)
        except closed_stream.STREAM_ERRORS:
            return None
    except OSError:
        return None
    if result is None:
        return None
    own = token_counts(result.get("usage"))
    # A refused resume repeats the previous turn's session totals in `modelUsage`.
    if (result.get("type") != "result"
            or own is None and result.get("is_error") is True
            or zero_is_placeholder(result) and not any(own or ())):
        if archived_messages is None:
            return _message_usage(out, result)
        # Compression lost the last event's time, so no transcript span is known.
        if archived_messages and starts_turn(result) and _worker_receipts(out):
            return _message_totals(archived_messages, None)
        return None
    models = result.get("modelUsage")
    if isinstance(models, dict):
        keys = ("inputTokens", "cacheCreationInputTokens", "cacheReadInputTokens", "outputTokens")
        by_model = {model: counts for model, usage in models.items()
                    if (counts := token_counts(usage, keys)) is not None}
        if by_model:
            return result.get("session_id"), own or (0,) * 4, by_model
    if own is not None:
        return result.get("session_id"), False, {None: own}


def _keep_message(messages, event, fallback, window=None):
    from . import moment
    try:
        usage = seat_token_usage(event, None)
        if usage is None:
            return False
        stamp, key, tokens, model, counts = usage
        if window and ((at := moment(stamp)) is None or not window[0] <= at <= window[1]):
            return False
        # A message's lines repeat it; the one counting most holds its final counts.
        key = key or fallback
        if key not in messages or tokens > messages[key][0]:
            messages[key] = (tokens, model, counts)
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _message_usage(out, entry):
    """(the session named by the result or holding a message in its transcripts, False,
    {model: counts}) of the turn's own messages, each at the most a line counts it: those its
    stream names, and those the session's transcripts hold from the turn's `harness` receipt to
    its last event, the span history keeps the turn under; None where none is found.

    The stream counts a message's input and cache but only its first chunk of output; the
    transcript keeps each message's final counts, and a resumed session's earlier turns too.  A
    turn on another machine (agentkit/machine_turn.py) brings its transcript home only when it
    ends with its session reported, so one killed there keeps its stream's counts, and this
    host's conversation, which a later turn resumes, holds none of them.
    """
    from . import event_entries
    events = out / "events.jsonl"
    session = entry.get("session_id")
    held = entry.get("type") == "result"
    try:
        account = (out / "account").read_text()
    except OSError:
        account = None
    messages = {}
    try:
        with events.open("rb") as stream:
            _, init = _read_worker(stream, messages, session)
        init = init or entry
        session = session or init.get("session_id")
        began, ended = ((out / name).stat().st_mtime for name in ("harness", "events.jsonl"))
        transcripts = seat_token_sources({"account": account, "cwd": init.get("cwd")}, session)
    except OSError:
        transcripts = []    # only the stream's messages are known to be this turn's
    for path in transcripts:
        try:
            with path.open("rb") as stream:
                for n, event in enumerate(event_entries(stream)):
                    if _keep_message(messages, event, (path, n), (began, ended)):
                        held = True
        except OSError:
            continue        # a transcript that never came home, or a subagent's gone since
    return _message_totals(messages, session if held else None)


def _message_totals(messages, session):
    if not messages:
        return None
    totals = {}
    for _, model, counts in messages.values():
        totals[model] = tuple(map(sum, zip(totals.get(model, (0,) * 4), counts)))
    return session, False, totals


# Lines no one said here: bookkeeping, a compaction's summary, a subagent's, view-only ones.
UNSAID = ("isMeta", "isCompactSummary", "isSidechain", "isVisibleInTranscriptOnly")


def prompt(entry):
    """The owner's words one transcript line holds, or None for anything else."""
    if any(entry.get(key) for key in UNSAID):
        return None
    if entry.get("type") == "attachment":
        attachment = entry.get("attachment")
        if not isinstance(attachment, dict) or attachment.get("type") != "queued_command":
            return None
        origin = attachment.get("origin")
        if (not isinstance(origin, dict) or origin.get("kind") != "human"
                or attachment.get("commandMode", "prompt") != "prompt"):
            return None
        content = attachment.get("prompt")
    elif entry.get("type") == "user":
        origin = entry.get("origin")
        if isinstance(origin, dict) and origin.get("kind") not in (None, "human"):
            return None
        message = entry.get("message")
        if not isinstance(message, dict) or message.get("role") != "user":
            return None
        content = message.get("content")
    else:
        return None
    if isinstance(content, list):
        if any(isinstance(part, dict) and part.get("type") == "tool_result"
               for part in content):
            return None
        content = _text(content)
    # Claude renders command results and interrupts as unmarked user entries.
    # These protocol frames are bookkeeping even when isMeta is absent.
    if entry.get("type") == "user" and isinstance(content, str) and (
            content.startswith(("<command-name>", "<local-command-stdout>",
                "<local-command-stderr>", "<local-command-caveat>", "<task-notification>"))
            or content in INTERRUPTS):
        return None
    return content if isinstance(content, str) and content else None


def answer(entry):
    """The model's visible words one transcript line holds, or None for its thinking, its tool
    calls, and what `_parts` reads none of."""
    if parts := _parts(entry):
        return _text(parts) or None


def _parts(entry):
    """The content parts of a line of the model's, or None for anything else: a subagent's, and
    an API error Claude Code wrote in its place."""
    message = entry.get("message")
    if (entry.get("type") != "assistant" or entry.get("isApiErrorMessage")
            or any(entry.get(key) for key in UNSAID) or not isinstance(message, dict)
            or not isinstance(message.get("content"), list)):
        return None
    return message["content"]


def _text(parts):
    """The text parts of a message's content, a line each."""
    return "\n".join(part["text"] for part in parts if isinstance(part, dict)
                     and part.get("type") == "text" and isinstance(part.get("text"), str))


# One of these is on every line the readers below take anything from.  No other is parsed: over
# half of a long transcript.
HOLDING = (b'"user"', b'"assistant"', b'"queued_command"', b'"queue-operation"')


def said(record, cwd, conversation):
    names = read_by(record, cwd, conversation)
    # a conversation nobody typed into has no file yet: it said nothing
    if not names:
        return None
    return _read(names)[0] if any(Path(name).is_file() for name in names) else []


def compacted(record, cwd, conversation):
    """A compaction's summary is the line Claude Code writes in place of the turns it compacted."""
    return _read(read_by(record, cwd, conversation))[1]


def calls(record, cwd, conversation, after=None):
    """Each tool_use part of the model's lines since the owner's last word (`after`, None for
    all), as (name, input)."""
    from . import entries, moment
    # Past the owner's line (`marked`) a call counts whatever its time; one before `start` does not.
    made, start, marked = [], 0, after is None
    for entry in entries(read_by(record, cwd, conversation), HOLDING):
        at = moment(entry.get("timestamp"))
        later = after is not None and at is not None and at > after
        if after is not None and at == after:
            # Only a queued line, written once it was read, counts the calls before it made since
            # it was sent; no other call before it stays in memory.
            queued = entry.get("type") == "attachment" and prompt(entry) is not None
            made = [one for one in made if one[0]]
            start, marked = 0 if queued else len(made), True
        elif marked or later:
            made += [(later, (part.get("name"), part.get("input"))) for part in _parts(entry) or ()
                     if isinstance(part, dict) and part.get("type") == "tool_use"]
    return [call for _, call in made[start:]]


def unread(record, cwd, conversation):
    """Claude Code 2.1.357 records its queue: a line `enqueue`d leaves by the `remove` or `popAll`
    (back into the composer) naming it, or by a `dequeue` naming none, told by the user line that
    follows, whatever marks it: a prompt Claude scheduled for itself is `isMeta`.  Its place never
    tells: a process that resumes the conversation starts with an empty queue, so an older line
    here can be one the last process ended with, never read.  Words read after they were queued
    twice, as when sent again to that next process, are read."""
    # queued as the owner's words are, and none: a notice, another session's message, a command
    # to Claude Code itself (no user line tells it was taken); a picture alone holds no words
    return [line for line in _read(read_by(record, cwd, conversation))[4]
            if line[1] and not re.match(
                r"<task-notification>|\[Cross-session|/[\w:-]+(\s|$)", line[1])]


def user_messages(record, cwd, conversation):
    """Asked at every look and tick of a seat with a question standing, so what a tool returned,
    most of a long transcript and nobody's words (`prompt`), is not parsed for it.  Words that
    name such a part hold its quotes escaped."""
    from . import entries, one_reading, user_message
    names = read_by(record, cwd, conversation)
    if one_reading():
        return _read(names)[2]
    return [kept for entry in entries(names, (b'"user"', b'"queued_command"'),
                                      (b'"type":"tool_result"',))
            if (text := prompt(entry)) and (kept := user_message(entry.get("timestamp"), text))]


# What a card's result records as the pick of a question the owner only wrote notes on (2.1.318).
NOTES_ONLY = "(notes only)"


def answers(record, cwd, conversation):
    """Each question the owner answered on an AskUserQuestion card, from the result Claude Code
    records beside the questions and options the seat wrote: the options picked, comma-separated,
    or the words typed, then the notes added, then any free text written in place of a pick, as
    recorded when the owner sent the card or went idle on it.  A line no one said here (`UNSAID`),
    a subagent's card among them, holds no answer of the owner's."""
    return _read(read_by(record, cwd, conversation))[3]


def _read(names):
    """(`said`, `compacted`, `user_messages`, `answers`, the lines still in its queue) of the
    transcript under the first of `names` there (`read_by`), from one pass over it: the only one
    in `harness.one_read`."""
    from . import entries, moment, once, turn, user_message

    def parse():
        exchange, summary, messages, answered, cards, queue = [], None, [], [], set(), []
        for entry in entries(names, HOLDING):
            message, kind = entry.get("message"), entry.get("type")
            content = message.get("content") if isinstance(message, dict) else None
            text = content
            if isinstance(content, list) and (entry.get("isCompactSummary") or queue and kind == "user"):
                text = _text(content)
            if one := turn(entry, prompt, answer):
                exchange.append(one)
                kept = one["who"] == "user" and user_message(entry.get("timestamp"), one["text"])
                if kept:
                    messages.append(kept)
            if entry.get("isCompactSummary"):
                summary = text, moment(entry.get("timestamp")), len(exchange)
            if kind == "queue-operation" and entry.get("operation") == "enqueue":
                queue.append((moment(entry.get("timestamp")), entry.get("content")))
            elif queue and kind in ("queue-operation", "user"):
                gone = text if kind == "user" else entry.get("content")
                queue = [line for line in queue if line[1] != gone]
            answered += _answered(entry, content, cards)
        text, at, then = summary or (None, None, 0)
        stood = isinstance(text, str) and text.strip() and at is not None
        return exchange, (text, at, exchange[then:]) if stood else None, messages, answered, queue
    return once((_read, *(names or ())), parse)


def _answered(entry, content, cards):
    """The answers that line holds to a card `cards` names, the ids of those asked so far: a blank
    one to a question the owner left."""
    if not isinstance(content, list) or any(entry.get(key) for key in UNSAID):
        return []
    said = []
    try:    # a line of any other shape answers nothing
        parts = [part for part in content if isinstance(part, dict)]
        cards.update(part["id"] for part in parts if part.get("type") == "tool_use"
                     and part.get("name") == "AskUserQuestion")
        if not cards or not any(part.get("type") == "tool_result" and part.get("tool_use_id") in cards
                                for part in parts):
            return []
        from . import moment
        if (at := moment(entry.get("timestamp"))) is None:
            return []
        result = entry.get("toolUseResult")
        picks, notes = result.get("answers", {}), result.get("annotations", {})
        for asked in result["questions"]:
            question = asked["question"]
            pick = picks.get(question)
            words = [text for text in (None if pick == NOTES_ONLY else pick,
                                       notes.get(question, {}).get("notes"),
                                       result.get("response"))
                     if isinstance(text, str) and text.strip()]
            said.append({"at": at, "question": question, "answer": "\n".join(words),
                         "choices": [{"label": option["label"],
                                      "description": option.get("description", "")}
                                     for option in asked.get("options") or ()]})
    except (AttributeError, KeyError, TypeError):
        return []
    return said


def error(record, cwd, conversation):
    """The error `error_at` reads, without its moment."""
    return error_at(record, cwd, conversation)[0]


def error_at(record, cwd, conversation, kind=True):
    """(error, moment): the API error Claude Code recorded as that conversation's last message, "" where none
    ends it, or None where it has no transcript, and that entry's own `timestamp`.

    A request that failed ends in an entry of its own, `isApiErrorMessage`, holding the text
    the seat showed and, on a line of its own after it unless `kind` is False, the typed kind
    it records apart from those words (`apiError` or `apiErrorCode`), as they change. A later
    prompt, answer or owner interruption in this conversation supersedes the failure.
    """
    from . import last_entry, moment
    path = transcript(record, cwd, conversation)
    if not path:
        return None, None

    def message_here(entry):
        if entry.get("type") == "assistant":
            return not any(entry.get(key) for key in UNSAID)
        # Claude marks both bookkeeping and prompts it starts itself as isMeta.
        return not entry.get("isSidechain") and (begins(entry) or _interrupt(entry))

    entry = last_entry(path, message_here)
    if not entry or entry.get("type") != "assistant" or entry.get("isApiErrorMessage") is not True:
        return "", None
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    parts = content if isinstance(content, list) else [{"text": content}]
    words = [part["text"] for part in parts
             if isinstance(part, dict) and isinstance(part.get("text"), str)]
    if kind:
        typed = entry.get("apiError") or entry.get("apiErrorCode")
        if isinstance(typed, str):
            words.append(typed)
    return "\n".join(words).strip(), moment(entry.get("timestamp"))


def error_words(record, cwd, conversation):
    """`error`'s words alone, without the kind it typed apart from them."""
    return error_at(record, cwd, conversation, kind=False)[0]


def _interrupt(entry):
    if not entry or entry.get("type") != "user":
        return None
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    parts = content if isinstance(content, list) else [{"text": content}]
    return next((part["text"] for part in parts if isinstance(part, dict)
                 and part.get("text") in INTERRUPTS), None)


def interrupted(record, cwd, conversation):
    """When the owner interrupted that conversation's turn, where that is its last message, or
    None: a prompt or an answer after it is the conversation going on."""
    from . import last_entry, user_message
    path = transcript(record, cwd, conversation)
    entry = path and last_entry(path, lambda entry: entry.get("type") in ("user", "assistant"))
    said = _interrupt(entry)
    kept = said and user_message(entry.get("timestamp"), said)
    return kept["at"] if kept else None


def wrapped_up(record, cwd, conversation):
    """When Claude Code told that conversation's turn its usage limit was reached, where no prompt
    came after it, or None.  Its note of its own (`usageLimitNote: wrap_up`, 2.1.292) asks the
    model to finish the piece in hand and stop, so the turn ends with nothing refused; the next
    prompt, with room again, brings its `release` note."""
    from . import last_entry, user_message
    path = transcript(record, cwd, conversation)
    entry = path and last_entry(path, lambda entry: entry.get("usageLimitNote") == "wrap_up"
                                or prompt(entry) is not None)
    kept = (entry and entry.get("usageLimitNote") == "wrap_up"
            and user_message(entry.get("timestamp"), "wrap_up"))
    return kept["at"] if kept else None


def unanswered(record, cwd, conversation):
    """The owner's prompt that is that conversation's last message, as {at, text}, or None: one
    nothing has answered or interrupted yet.  An Esc before any answer leaves it so (2.1.292),
    and puts it back in the composer."""
    from . import last_entry, user_message
    path = transcript(record, cwd, conversation)
    entry = path and last_entry(path, lambda entry: entry.get("type") in ("user", "assistant"))
    said = entry and entry.get("type") == "user" and prompt(entry)
    return user_message(entry.get("timestamp"), said) if said else None


def begins(entry):
    """Whether a transcript line begins a turn: the owner's prompt, or the line Claude Code marks
    with the origin of the turn it begins (`turnOrigin`, 2.1.302; a compaction's summary carries
    it on inside the turn), before that a task notification by its own origin."""
    if entry.get("isCompactSummary"):
        return False
    origin = entry.get("origin")
    return (prompt(entry) is not None or bool(entry.get("turnOrigin"))
            or isinstance(origin, dict) and origin.get("kind") == "task-notification")


def by_model(entry):
    """Whether a transcript line is the model's message, not one Claude Code wrote in its place
    (`<synthetic>`)."""
    message = entry.get("message")
    return (entry.get("type") == "assistant" and isinstance(message, dict)
            and message.get("model") not in (None, "<synthetic>"))


def holds_result(entry):
    """Whether a transcript line holds a tool's result."""
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return entry.get("type") == "user" and isinstance(content, list) and any(
        isinstance(part, dict) and part.get("type") == "tool_result" for part in content)


def running(record, cwd, conversation):
    """The newer of that conversation's last answer and its status-line report, the answer
    dated by the line that began its turn, else by its own time: Claude Code stamps each
    answer with the effort its turn began at, an `/effort` taken in that turn notwithstanding
    (2.1.323), so an answer of a turn a move went into says what the move left."""
    from . import last_entry, model_report, moment
    path = transcript(record, cwd, conversation)
    found, began = [], []

    def pick(entry):
        # Read back from the end: the last answer, then the line its turn began with.  A prompt
        # queued while a turn runs goes to the model beside a tool's result, inside that turn.
        if entry.get("isSidechain"):
            return False
        if not found:
            if by_model(entry):
                found.append(entry)
            return False
        if began and entry.get("type") == "assistant":
            return True
        if began and holds_result(entry):
            began.clear()
        if begins(entry):
            began[:] = [entry]
            return entry.get("type") == "user"
        return False
    path and last_entry(path, pick)
    latest = ((found[0]["message"]["model"], found[0].get("effort"),
               moment((began or found)[0].get("timestamp"))) if found else None)
    report = model_report(conversation)
    return report if report and (not latest or report[2] > (latest[2] or 0)) else latest


def still_runs(record, cwd, conversation, model, effort):
    """Whether that conversation's last answer, and its status-line report where it has one, both
    name that model and effort: `running` reads back to the line the answer's turn began with,
    megabytes away in a turn of hours."""
    from . import last_entry, model_report
    path, report = transcript(record, cwd, conversation), model_report(conversation)
    last = path and last_entry(path, lambda entry: not entry.get("isSidechain") and by_model(entry))
    return bool(last) and (last["message"]["model"], last.get("effort")) == (model, effort) and (
        not report or report[:2] == (model, effort))


def last_request(record, cwd, conversation):
    """When the last request of the seat's own turn went out on that conversation's record
    (`api-request` of `repl_main_thread`, 2.1.332), else when the last tool's result outside a
    sidechain was written, where none of the owner's words stand after it, or None."""
    from . import last_entry, moment
    path = transcript(record, cwd, conversation)

    # The owner's words end the read only to keep it short, as `wrapped_up`'s: a request or
    # result before them is older than the turn their hook began.
    def sent(entry):
        return ((entry.get("type"), entry.get("querySource")) == ("api-request", "repl_main_thread")
                or holds_result(entry))

    entry = path and last_entry(path, lambda entry: not entry.get("isSidechain")
                                and (sent(entry) or prompt(entry) is not None))
    return moment(entry.get("timestamp")) if entry and sent(entry) else None


def resumable(record, cwd, conversation):
    from . import LAUNCHER
    return bool(conversation) and record.get("id_source") in (LAUNCHER, SOURCE)


def reconcile(record):
    return ({"conversation": None, "resumable": False}
            if record.get("conversation") and not resumable(record, None, record["conversation"])
            else {})


def follow(launched, payload, pid):
    """Only the seat's interactive process can report its replacement conversation: a new one
    after /clear, or an earlier one of its directory after /resume, which Claude Code (2.1.319)
    goes on appending to in place. Claude Code reports a fork when it copies a resumed
    conversation to another account. A prompt in the copy can recover a missed SessionStart.

    Run while the hook's parent is still alive: an inherited seat name and pane alone
    cannot distinguish a nested Claude from the one the owner is talking to (`claim`).
    """
    from . import claim
    if not isinstance(payload, dict) or payload.get("agent_id") or payload.get("agent_type"):
        return
    event = payload.get("hook_event_name")
    if event == "UserPromptSubmit" or (event == "SessionStart"
                                       and payload.get("source") in ("clear", "resume", "fork")):
        filed = (transcript_path if event == "SessionStart" else
                 lambda record, sid: transcript(record, record["cwd"], sid))
        claim(launched, "claude", payload.get("session_id"), payload.get("transcript_path"),
              filed, pid, is_process, id_source=SOURCE)


recover_prompt = follow


def _clients(directory):
    from .. import config, host, owner
    limit = 64 * 1024
    with suppress(OSError, ValueError), os.scandir(directory) as entries:
        for entry in entries:
            with suppress(OSError, ValueError, RecursionError):
                if (not re.fullmatch(r"[0-9]+\.json", entry.name) or not entry.is_file(follow_symlinks=False)
                        or entry.stat().st_size > limit):
                    continue
                # parse_constant sees only NaN and signed or unsigned Infinity. int rejects all three.
                data = json.loads(config.read_regular(entry, limit).decode("utf-8"), parse_constant=int)
                if not isinstance(data, dict) or data.get("kind") != "interactive":
                    continue
                pid = data.get("pid")
                if (type(pid) is int and pid == int(entry.name[:-5]) and (proc := host.proc_stat(pid))
                        and data.get("procStart") == str(proc.start)):
                    env = owner.environ(pid)
                    keys = ("TMUX", "TMUX_PANE", "AK_RUN_ROLE")
                    yield pid, data.get("sessionId"), {key: env.get(key) for key in keys}


def follow_live(name, clients):
    """Share one reading per directory. The next tick repairs any concurrent change."""
    from .. import config, orch
    if not (record := config.session_record(name)) or not record.get("cwd"):
        return
    with suppress(OSError, ValueError, RuntimeError):
        directory = (config_dir(record) / "sessions").resolve(strict=True)
        if directory not in clients:
            clients[directory] = list(_clients(directory))
        for pid, sid, env in clients[directory]:
            with orch.for_seat(name, **env), suppress(OSError, ValueError, RuntimeError):
                recover_prompt(name, {"hook_event_name": "UserPromptSubmit", "session_id": sid,
                                      "transcript_path": str(transcript_path(record, sid))}, pid)


def is_process(words):
    """Both the native executable and npm's Node entry point run the seat's client."""
    from .. import orch
    program = orch.program(words, full=True)
    return (Path(program).name == "claude"
            or program.endswith("/@anthropic-ai/claude-code/cli.js"))


def numbered(session):
    """The folder under `s` in /tmp/claude-<uid> that Claude Code 2.1.358 keeps an interactive
    session's scratch in, where 2.1.319 took one of its id under its project's: 12 digits of the
    id's SHA-256."""
    return f"{int.from_bytes(hashlib.sha256(session.encode()).digest()[:8], 'big') % 10**12:012d}"


def tmp_claude_live(table):
    """What live clients may still use, as (sessions, projects), or None without an inventory.

    A client is named by its pid record: Claude updates it after /clear, and procStart must
    match too, so a reused pid or a stale record in another account cannot stand in for the
    live client.  A headless turn writes none; it is named by its stdout, the event stream ak
    launched it writing to.  A client neither names, or a process of an unknown program, keeps
    its working directory's project and every numbered folder, all its scratch can be under.
    """
    from .. import retention, worker
    if table is None:
        return None
    try:
        roots = [path for path in Path.home().glob(".claude*") if path.is_dir()]
        if os.environ.get("CLAUDE_CONFIG_DIR"):
            roots.append(Path(os.environ["CLAUDE_CONFIG_DIR"]))
        sessions, projects = set(), set()
        for pid, row in table.items():
            if row["uid"] != os.getuid() or (row["args"] and not is_process(row["args"])):
                continue
            stream = row.get("stdout")
            found = ({worker.recovered_session(Path(stream).parent)}
                     if stream and Path(stream).name == "events.jsonl" else set())
            for root in roots:
                record = retention.read_json(root / "sessions" / f"{pid}.json") or {}
                if record.get("pid") == pid and str(record.get("procStart")) == row["start"]:
                    found.add(record.get("sessionId"))
            found = {session for session in found
                     if isinstance(session, str) and re.fullmatch(r"[A-Za-z0-9_-]+", session)}
            if found:
                sessions |= found | set(map(numbered, found))
            else:
                projects |= {project(row["cwd"]), "s"}
        return sessions, projects
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def is_scratch_root(path):
    from .. import retention
    return (path.name == f"claude-{os.getuid()}" and retention.safe(path)
            and os.path.isdir(path))


def tmp_claude_session_stale(path, now, paths, live, *, observe=None, expected=None,
                             on_identity=None):
    """Why that Claude session folder goes, or None when it stays.

    Its session is gone, untouched for a day, and held by nobody.
    """
    from .. import gc, retention
    if retention.busy(path, paths) or path.name in live[0] or path.parent.name in live[1]:
        return None
    newest = gc.tmp_tree_newest(path, observe=observe, expected=expected,
                                on_identity=on_identity)
    if newest is None or not retention.expired(newest, now, TMP_CLAUDE_AGE):
        return None
    days = int((now - newest) // 86400)
    return f"session {path.name} is gone, untouched for {days} day{'s' if days != 1 else ''}"


def tmp_top_stale(path, now, paths, live, *, observe=None, expected=None, on_identity=None):
    """Why that top-level /tmp entry goes whole, or None.

    The same live-client protection covers both whole trees and session folders.
    """
    from .. import gc, retention
    if expected is not None:
        try:
            if retention.fingerprint(path) != expected:
                return None
        except OSError:
            return None
    sessions, projects = live
    try:
        if any(folder in projects
               or any((path / folder / session).is_dir() for session in sessions)
               for folder in gc.tmp_listdir(path)):
            return None
    except OSError:
        return None
    return gc.tmp_entry_stale(path, now, paths, observe=observe, expected=expected,
                              on_identity=on_identity)


def tmp_session_entries(path, now, paths, live):
    """Gone session folders inside this user's scratch tree, unless the whole tree goes."""
    from .. import gc
    if not is_scratch_root(path):     # The planner consumes these entries later.
        return
    try:
        projects = gc.tmp_listdir(path)
    except OSError:
        return
    for project in projects:
        if gc.tmp_protected(project):
            continue
        project_path = path / project
        try:
            if not project_path.is_dir() or project_path.is_symlink():
                continue
            sessions = gc.tmp_listdir(project_path)
        except OSError:
            continue
        for session_id in sessions:
            if gc.tmp_protected(session_id):
                continue
            session_path = project_path / session_id
            try:
                if not session_path.is_dir() or session_path.is_symlink():
                    continue
            except OSError:
                continue
            identity = []
            why = tmp_claude_session_stale(session_path, now, paths, live,
                                           on_identity=identity.append)
            if why and identity:
                yield {"action": "remove", "kind": TMP_SESSION,
                       "path": str(session_path), "why": why,
                       "identity": identity[0]}
                if not is_scratch_root(path):
                    return


def tmp_rule(table):
    """Protect live clients in scratch trees and collect gone sessions within our own."""
    live = tmp_claude_live(table)

    def rule(path, now, paths, *, kind=None, observe=None, expected=None, on_identity=None):
        root = path if kind is None else path.parents[1]
        if not (root.name.startswith("claude-") and root.name[7:].isdigit()):
            return None
        if live is None or not is_scratch_root(root):
            return (None, ()) if kind is None else None
        if kind is None:
            return (tmp_top_stale(path, now, paths, live, observe=observe,
                                  expected=expected, on_identity=on_identity),
                    tmp_session_entries(path, now, paths, live))
        if kind != TMP_SESSION or expected is None:
            return None
        from .. import gc, retention, session_scratch
        base = gc.TMP_BASE if root.parent == gc.TMP_BASE else gc.VAR_TMP_BASE
        scratch = session_scratch.Removal(base, path)
        if (tmp_claude_session_stale(path, now, paths, live,
                                     observe=scratch.observe, expected=expected)
                and path in scratch.observed
                and retention._stat_fingerprint(scratch.observed[path]) == expected):
            return scratch.remove
        return None

    return rule


def title_command(name):
    """Remote Control takes /rename live, including while a turn is running."""
    return f"/rename {name}"


def title_restores(record, title):
    """Claude Code 2.1.341 titles a conversation it copies itself: the first prompt cut short,
    then " (Branch)", numbered " (Branch 2)" and up from the second copy on.  The base is never
    the seat's name, so the ending alone tells it."""
    return bool(re.search(r" \(Branch(?: (?:[2-9]|[1-9]\d+))?\)\Z", title or ""))


def session_title(record):
    """Read only this seat's conversation, under the login its launch selected."""
    from .. import config

    # The old conversation notes had no seat to collect them.
    for old in config.STATE.glob("claude-title-*.json"):
        try:
            old.unlink(missing_ok=True)
        except OSError:
            pass
    conversation, cwd = record.get("conversation"), record.get("cwd")
    if not conversation or not cwd:
        return None
    path = transcript_path(record, conversation)
    try:
        found = path.stat()
    except OSError:
        return None
    stamp = [found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns]
    # Cron starts a fresh process each tick, so the last reading lives on disk.
    name = next((name for name, seat in config.session_records().items()
                 if all(seat.get(key) == record.get(key)
                        for key in ("cwd", "conversation", "account"))), None)
    cache = config.title_path(name) if name else None
    try:
        cached = json.loads(cache.read_text(encoding="utf-8")) if cache else None
    except (OSError, ValueError):
        cached = None
    title, offset, readable = None, 0, True
    # An older note cannot tell an absent title from a failed read.
    if (isinstance(cached, dict) and cached.get("path") == str(path)
            and isinstance(cached.get("readable"), bool)):
        before, stop = cached.get("stamp"), cached.get("offset")
        if (isinstance(before, list) and len(before) == len(stamp)
                and isinstance(before[2], int) and isinstance(stop, int)
                and 0 <= stop <= before[2]):
            if before == stamp:
                if not cached["readable"]:
                    return None
                title = cached.get("title")
                return title if isinstance(title, str) and title.strip() else ""
            if before[:2] == stamp[:2] and before[2] < stamp[2]:
                title, offset, readable = cached.get("title"), stop, cached["readable"]
    try:
        with path.open("rb") as transcript:
            transcript.seek(offset)
            # A pending line may split UTF-8; keep its byte offset until the newline arrives.
            while offset < found.st_size:
                line = transcript.readline(found.st_size - offset)
                if not line.endswith(b"\n"):
                    # A split codepoint can finish later; corrupt bytes still mean unreadable.
                    codecs.utf_8_decode(line, "strict", False)
                    break
                offset = transcript.tell()
                line = line.decode("utf-8")
                if '"custom-title"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if (isinstance(event, dict) and event.get("type") == "custom-title"
                        and event.get("sessionId") == conversation):
                    title = event.get("customTitle")
    except OSError:
        return None
    except UnicodeError:
        readable = False
    title = (title if isinstance(title, str) and title.strip() else "") if readable else None
    try:
        if cache:
            _write(cache, {"path": str(path), "stamp": stamp, "offset": offset,
                           "title": title, "readable": readable})
    except OSError:
        pass        # a cache that cannot be written must not hide the title
    return title


def opened(cwd, conversation, account=None):
    """Has Claude Code written that conversation down yet, where the login `account` keeps them?

    Its directory per workspace: every character that is not a letter or a digit becomes a
    dash, and each transcript is named for the session it holds.  Claude Code writes the
    transcript at the first message and not at the prompt, so a seat nobody typed into has
    nothing to resume, and `--resume` on it is an error rather than a conversation.  A login
    reads only its own projects/, so the login asked is the one launched on.
    """
    path = transcript_path({"cwd": cwd, "account": account}, conversation)
    if not path.parents[1].exists():    # the launch links it to the usual login's (`share`)
        path = transcript_path({"cwd": cwd}, conversation)
    return path.exists()


@contextmanager
def hold_history(cwd, conversation, source, target, *, continuing):
    from .. import config
    # Hold the file open so even removing its last name cannot free its inode for a replacement.
    sources = read_by({"cwd": cwd, "account": source}, cwd, conversation) or []
    destination = transcript_path({"cwd": cwd, "account": target}, conversation)
    with ExitStack() as files:
        original = None
        for path in sources:
            with suppress(FileNotFoundError):
                original = files.enter_context(config.open_regular(path))
                break
        else:
            # The usual login's fallback in opened() cannot identify a vanished login's file.
            if continuing:
                raise FileNotFoundError(f"no source transcript for {conversation}")

        def same_history(resumed):
            if not resumed:
                for path in (*sources, destination):
                    with suppress(FileNotFoundError):
                        os.lstat(path)
                        return False
                return True
            # Command preparation already ran `share`. The target's own path must work now.
            with config.open_regular(destination) as current:
                if original is not None and not os.path.sameopenfile(original.fileno(), current.fileno()):
                    return False
                # Re-check the live source (and retained link if none was held) so a file that
                # appeared after preparation cannot be bypassed by an unrelated destination file.
                for path in (sources[:1] if original is not None else sources):
                    with suppress(FileNotFoundError):
                        with config.open_regular(path) as live:
                            return os.path.sameopenfile(live.fileno(), current.fileno())
                return True

        yield original is not None, same_history


def _write(path, data):
    """Replace a config file from a temp file no other launch shares.

    Seats open side by side, so a fixed temp name collides: one launch renames
    it away while another is still writing.  An existing file keeps its mode
    and a new one gets 0600, regardless of umask.
    """
    from agentkit import config
    config.replace_config(path, json.dumps(data) + "\n")


def config_entries():
    """The user-scope ~/.claude.json: `register_mcp` and `account_config` write there."""
    return {"file": Path.home() / ".claude.json", "trust": "projects", "mcp": "mcpServers"}


def register_mcp(servers):
    """Put `servers` into ~/.claude.json's top-level mcpServers, user scope, in place.

    A URL is Claude's `http` server and a command its `stdio` one.  An entry of the same name
    from before is replaced whole, leaving no stale command behind.  A seat on a named login
    takes them from there as it opens (`account_config`).
    """
    from .. import config
    path = config_entries()["file"]      # user scope lives at the top level
    try:
        with config.harness_lock(path):
            return _register_mcp(path, servers)
    except OSError as exc:
        raise config.Error(f"cannot write {path}: {exc}") from None


def _register_mcp(path, servers):
    from .. import config
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise config.Error(f"cannot read {path}: {exc}") from None
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise config.Error(f"{path}: {exc}") from None
        if not isinstance(data, dict):
            raise config.Error(f"{path}: expected a JSON object")
    existing = data.get("mcpServers")
    if existing is not None and not isinstance(existing, dict):
        raise config.Error(f"{path}: mcpServers is not an object")
    wanted = {name: {"type": "http" if "url" in server else "stdio", **server}
              for name, server in servers.items()}
    merged = {**(existing or {}), **wanted}
    if existing == merged:
        return f"already registered in {path} (user scope)"
    data["mcpServers"] = merged
    _write(path, data)
    return f"registered in {path} (user scope)"


def answered(data):
    """A seat's first-run questions answered in its global config: the theme, the onboarding,
    the auto-mode offer, and trust in the launch's actual cwd, so the TUI opens on the prompt
    rather than on "do you trust this folder?", whose default is "No, exit"."""
    data["hasSeenAutoDefaultNudge"] = True
    data.setdefault("theme", "dark")
    data["hasCompletedOnboarding"] = True
    project = data.setdefault("projects", {}).setdefault(str(Path.cwd().resolve()), {})
    project["hasTrustDialogAccepted"] = True


CHECKED_ENV = "AGENTKIT_CLAUDE_CHECKED"   # the launch has read Claude's settings: adapters/claude.sh


def _settings(account):
    """(paths, what each holds) of the configuration a seat on that login is opened with: the
    owner's settings, which every login reads, and the login's global config.  A file not there
    holds nothing; one that is not a JSON object is a ValueError."""
    home = Path.home()
    paths = (home / ".claude/settings.json",
             home / f".claude-{account}/.claude.json" if account else home / ".claude.json")
    values = []
    for path in paths:
        try:
            values.append(json.loads(path.read_text()) if path.exists() else {})
        except ValueError as exc:
            raise ValueError(f"{path} is not JSON: {exc}") from exc
        if not isinstance(values[-1], dict):
            raise ValueError(f"{path} is not a JSON object")
    return paths, values


def checked(account):
    """Refuse a launch whose settings Claude Code could not be started with, before the pane it
    would replace is touched, and tell the adapter so: it then starts no Python to read them
    again (`--check`, which an adapter run on its own still does)."""
    from .. import config
    try:
        _settings(account)
    except (OSError, ValueError) as exc:
        raise config.Error(f"Claude's settings cannot be read: {exc}") from exc
    return {CHECKED_ENV: "1"}


def account_config(check=False):
    """Keep the owner's configuration beside an alternate login's own credentials.

    Claude's config override moves both its user settings and its global .claude.json.
    Validate before respawning the pane; on either login, answer the first-run questions
    (`answered`) in the launch's actual cwd.  What every seat runs with comes on its command
    line (adapters/claude.sh's PINS), so the usual login's settings are never rewritten here.
    """
    account = os.environ.get("AGENTKIT_ACCOUNT")
    if check:
        _settings(account)
        return
    from agentkit import config
    with config.harness_lock(config_entries()["file"]):
        _prepare_account(account)


def _prepare_account(account):
    paths, values = _settings(account)
    if not account:
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        answered(values[1])
        _write(paths[1], values[1])
        return
    from agentkit import config
    home = Path.home()
    directory = home / f".claude-{account}"
    config.make_dir(directory)
    try:
        usual = json.loads((home / ".claude.json").read_text())
    except (OSError, ValueError):
        usual = {}
    if not isinstance(usual, dict):
        usual = {}
    # A notice answered once is answered everywhere: only `true` flags travel, and the usual
    # login's MCP servers (the shared browser and desktop `ak browser mcp-register` writes there),
    # each over one of its name, so the named login keeps its own account, ids, caches, projects
    # and servers.
    for key, value in usual.items():
        if value is True:
            values[1][key] = True
    servers, own = usual.get("mcpServers"), values[1].get("mcpServers")
    if isinstance(servers, dict) and servers:
        values[1]["mcpServers"] = {**(own if isinstance(own, dict) else {}), **servers}
    answered(values[1])
    _write(paths[1], values[1])
    for name in ("CLAUDE.md", "agents", "skills", "commands", "plugins"):
        source, target = home / ".claude" / name, directory / name
        if source.exists() and not target.exists() and not target.is_symlink():
            target.symlink_to(source, target_is_directory=source.is_dir())
    os.environ["CLAUDE_CONFIG_DIR"] = str(directory)


# The account's two windows as Claude Code names them, and the meters ak reads them as: the session
# window is usage.SESSION_SECS; the week is seven days, as adapters/claude.sh names them off the
# endpoint's groups.
WINDOWS = (("five_hour", "session", 18000), ("seven_day", "weekly_all", 604800))


def _meters(windows, used, resets, whole):
    """Endpoint meters of each of WINDOWS that `windows` holds as an object: its `used` share of
    `whole` and its `resets` epoch second, each a finite number in range; [] for none."""
    def number(value):
        return (not isinstance(value, bool) and isinstance(value, (int, float))
                and math.isfinite(value))
    meters = []
    for key, name, window in WINDOWS:
        reading = windows.get(key) if isinstance(windows, dict) else None
        if not isinstance(reading, dict):
            continue
        share, at = reading.get(used), reading.get(resets)
        if number(share) and 0 <= share <= whole and number(at) and at > 0:
            meters.append({"name": name, "used": float(share) * (100.0 / whole),
                           "resets_at": at, "window_secs": window})
    return meters


def turn_meters(out):
    """The account's limits this turn printed in its own stream, as endpoint meters, or [].

    Every `claude -p` turn prints `rate_limit_event`s carrying the account's five-hour
    and seven-day utilizations (0 to 1) with their resets. The last one is the reading,
    so the turn's own account is measured with no request. A turn without the event, or
    with no valid window in it, says nothing.
    """
    path = Path(out)
    path = path if path.is_file() else path / "events.jsonl"
    found = None
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if "rate_limit_event" not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict) or event.get("type") != "rate_limit_event":
                    continue
                info = event.get("rate_limit_info")
                meters = _meters(info.get("unifiedWindows") if isinstance(info, dict) else None,
                                 "utilization", "resetsAt", 1)
                if meters:
                    found = meters
    except OSError:
        return []
    return found or []


def turn_windows():
    return [name for _, name, _ in WINDOWS]


def status_meters(windows):
    """The account's limits a status render carried, as endpoint meters, or []: each window of
    its `rate_limits` (2.1.322) as hooks/claude-status.sh's jq printed it, `{"seven_day":
    "<used_percentage> <resets_at>"}`, there only while the API reports it and it has not reset.
    """
    limits = {window: dict(zip(("used_percentage", "resets_at"), map(float, words.split())))
              for window, words in windows.items()}
    return _meters(limits, "used_percentage", "resets_at", 100)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    checking = sys.argv[1:] == ["--check"]
    account_config(check=checking)
    if not checking:
        os.execvp(sys.argv[2], sys.argv[2:])
