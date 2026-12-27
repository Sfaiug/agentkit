"""Grok Build's shared settings, launcher-issued conversation followed to each session its own
process runs a prompt in, pinned session title and the sessions nobody wrote to for 30 days."""

import fcntl
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib
from urllib.parse import quote

from .. import config
from . import LAUNCHER

SOURCE = "grokbuild-hook"   # `id_source`: a session the seat's own Grok ran a prompt in (`follow`)
# a conversation a seat left here opens again by its id alone: `grok --resume <id>` opens a
# session by its id (`Harness.reopens`), and `opened` says whether it exists
REOPENS = True
# An answered `ask_user_question` card's result, around the owner's answers (`given`).
ANSWERED = ("User has answered your questions: ",
            ". You can now continue with the user's answers in mind.")


def share_settings(usual, directory):
    """Keep credentials private while every login uses the usual user preferences.

    Grok Build 1.0.46's bundled Configuration guide names these two files. Its user
    config writer follows leaf symlinks, unlike its project config writer. Checked
    in a temporary HOME with user-scoped MCP saves, /vim-mode, and /settings'
    Respect manual folds toggle (which saves pager.toml): both links survive.
    """
    from ..config import _toml_key, _toml_value

    def fill(shared, own):
        changed = False
        for key, value in own.items():
            if key not in shared:
                shared[key] = value
                changed = True
            elif isinstance(shared[key], dict) and isinstance(value, dict):
                changed = fill(shared[key], value) or changed
        return changed

    usual, directory = Path(usual).resolve(), Path(directory)
    # Serialize first launches across logins without creating another state file.
    lock = os.open(usual, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for name in ("config.toml", "pager.toml"):
            source, link = usual / name, directory / name
            if link.is_symlink() and link.resolve() == source.resolve():
                continue
            if link.exists():
                own_text = link.read_text()
                own = tomllib.loads(own_text)
                target = source.resolve()
                if target.exists():
                    shared = tomllib.loads(target.read_text())
                    changed = fill(shared, own)
                    text = "".join(f"{_toml_key(key)} = {_toml_value(value)}\n"
                                   for key, value in shared.items()) if changed else None
                else:
                    text = own_text
                if text is not None:
                    tomllib.loads(text)
                    fd, temporary = tempfile.mkstemp(dir=target.parent)
                    temporary = Path(temporary)
                    try:
                        with os.fdopen(fd, "w") as handle:
                            handle.write(text)
                        if target.exists():
                            temporary.chmod(target.stat().st_mode & 0o777)
                        temporary.replace(target)
                    finally:
                        temporary.unlink(missing_ok=True)
            link.unlink(missing_ok=True)
            link.symlink_to(source)
    finally:
        os.close(lock)


def session_dir(cwd, conversation, account=None):
    """Where the login `account` keeps `conversation` for `cwd`: a named login reads its own
    sessions/ where one exists, else the usual one its launch links there (`share`); the usual
    login reads `$GROK_HOME` or `~/.grok`."""
    home, env = Path.home(), os.environ.get("GROK_HOME")
    named = config.account_env(account)[config.ACCOUNT_ENV]
    if isinstance(named, str) and named:
        own = home / f".grok-{named}/sessions"
        # match adapters/grokbuild.sh's raw `"$HOME"/.grok-*` check for `$USUAL`
        usual = (home / ".grok" if env and env.startswith(f"{os.environ.get('HOME', '')}/.grok-")
                 else Path(env or home / ".grok"))
        root = own if os.path.lexists(own) else usual / "sessions"
    else:
        root = Path(env or home / ".grok") / "sessions"
    return root / quote(str(cwd), safe="") / str(conversation)


def follow(launched, payload, pid):
    """A prompt the seat's own Grok ran in another session than its record's moves the seat
    there (`claim`), whoever typed it: in 1.0.46 only a prompt names the session /new, Ctrl+N or
    /dashboard went to, so every session the seat ran one in stays its own, read whichever its
    words landed in, and the last is the one its screen showed last."""
    from .. import orch
    from . import claim
    if isinstance(payload, dict) and payload.get("hook_event_name") == "UserPromptSubmit":
        session, transcript = payload.get("session_id"), payload.get("transcript_path")
        # A session's first prompt names none in 1.0.46, its updates.jsonl not yet written:
        # the session's file in the directory it was typed in is the one it is about to write.
        if transcript is None and isinstance(session, str) and isinstance(payload.get("cwd"), str):
            transcript = str(session_dir(payload["cwd"], session) / "updates.jsonl")
        claim(launched, "grokbuild", session, transcript,
              lambda record, session: (session_dir(record["cwd"], session, record.get("account"))
                                       / "updates.jsonl"),
              pid, lambda words: orch.program(words) == "grok", id_source=SOURCE)


def resumable(record, cwd, conversation):
    """A session the launcher issued, or one the seat's own Grok ran a prompt in (`follow`)."""
    return bool(conversation) and record.get("id_source") in (LAUNCHER, SOURCE)


def reconcile(record):
    return ({"conversation": None, "resumable": False}
            if record.get("conversation") and not resumable(record, None, record["conversation"])
            else {})


def transcript(record, cwd, conversation):
    """The chat history the new orchestrator reads the last exchange from.

    Only where the harness has written one: a conversation nobody typed into has no
    file, and the handover says so instead of pointing at it.
    """
    where = cwd or record.get("cwd")
    if not conversation or not where:
        return None
    path = session_dir(where, conversation, record.get("account")) / "chat_history.jsonl"
    return str(path) if path.exists() else None


def running(record, cwd, conversation):
    """Grok Build 1.0.46 saves model and effort changes in summary.json immediately, before
    any answer.  Its write time lets a look leave a summary from before the launch alone."""
    where = cwd or record.get("cwd")
    if not conversation or not where:
        return None
    try:
        with (session_dir(where, conversation, record.get("account")) / "summary.json").open(
                encoding="utf-8") as handle:
            data = json.load(handle)
            model = data.get("current_model_id")
            return ((model, data.get("reasoning_effort"), os.fstat(handle.fileno()).st_mtime)
                    if isinstance(model, str) and model else None)
    except (OSError, ValueError, AttributeError):
        return None


def read_by(record, cwd, conversation):
    """The durable UI record its messages and answers are read from, None where it has none."""
    where = cwd or record.get("cwd")
    return (session_dir(where, conversation, record.get("account")) / "updates.jsonl"
            if conversation and where else None)


def messages(record, cwd, conversation):
    """The durable UI record's messages, oldest first, as (who, {at, text}), chunks joined and
    host turns, shell commands and other updates left out; it outlives model-context compaction,
    each given in its place as ("checkpoint", {at, file}) (`compacted`)."""
    from . import entries, moment, user_message
    current, key = None, None
    for entry in entries(read_by(record, cwd, conversation)):
        params = entry.get("params")
        params = params if isinstance(params, dict) else {}
        update = params.get("update")
        update = update if isinstance(update, dict) else {}
        meta = update.get("_meta")
        meta = meta if isinstance(meta, dict) else {}
        content = update.get("content")
        content = content if isinstance(content, dict) else {}
        who = {"user_message_chunk": "user", "agent_message_chunk": "model"}.get(
            update.get("sessionUpdate"))
        spoken = (entry.get("method") == "session/update"
                  and params.get("sessionId") == conversation
                  and who and not meta.get("hostTurn"))
        chunk_key = (who, meta.get("promptIndex"), meta.get("interjection", False))
        if current and (not spoken or chunk_key != key or meta.get("interjection")):
            yield key[0], current
            current = None
        if (update.get("sessionUpdate") == "compaction_checkpoint"
                and params.get("sessionId") == conversation):
            yield "checkpoint", {"at": moment(entry.get("timestamp")),
                                 "file": update.get("checkpoint_file")}
        if not spoken or content.get("type") != "text":
            continue
        content_meta = content.get("_meta")
        content_meta = content_meta if isinstance(content_meta, dict) else {}
        # Grok Build 1.0.92 marks local shell commands with `bash_command`; earlier builds used `bashCommand`.
        if (content_meta.get("bashCommand") is not None
                or content_meta.get("bash_command") is not None):
            continue
        text = content_meta.get("displayText", content.get("text"))
        kept = user_message(entry.get("timestamp"), text)
        if kept:
            if current:
                current["text"] += kept["text"]
            else:
                current, key = kept, chunk_key
    if current:
        yield key[0], current


def user_messages(record, cwd, conversation):
    return (message for who, message in messages(record, cwd, conversation) if who == "user")


def answers(record, cwd, conversation):
    """Each question the owner answered on an `ask_user_question` card, beside the question and
    options the seat asked with, dated when they submitted the card: its call's `completed`
    update, whose result holds the only record of their answers (`given`).  A dismissed card's
    result is another message, which answers nothing."""
    from . import entries, moment
    asked = {}
    for entry in entries(read_by(record, cwd, conversation)):
        said = []
        try:    # a line of any other shape answers nothing
            params, update = entry["params"], entry["params"]["update"]
            call, at = update["toolCallId"], moment(entry.get("timestamp"))
            if entry["method"] != "session/update" or params["sessionId"] != conversation:
                continue
            if (update["sessionUpdate"] == "tool_call"
                    and update["_meta"]["x.ai/tool"]["name"] == "ask_user_question"):
                asked[call] = update["rawInput"]["questions"]
            elif (update["sessionUpdate"] == "tool_call_update" and call in asked
                  and update["status"] == "completed" and at is not None):
                said = [{"at": at, **answer} for answer in given(
                    asked.pop(call), update["rawOutput"]["UserAnswered"]["message"])]
        except (AttributeError, KeyError, TypeError):
            continue
        yield from said


def dialog(record, cwd, conversation):
    """The call of the `ask_user_question` card up in that session: the newest not over."""
    from . import last_entry
    over = []

    def up(entry):
        try:    # a line of any other shape is no card's
            update = entry["params"]["update"]
            if update.get("status") in ("completed", "failed"):
                over.append(update["toolCallId"])
            return (update["sessionUpdate"] == "tool_call" and update["toolCallId"] not in over
                    and update["_meta"]["x.ai/tool"]["name"] == "ask_user_question")
        except (AttributeError, KeyError, TypeError):
            return False
    path = read_by(record, cwd, conversation)
    entry = path and last_entry(path, up)
    return entry["params"]["update"]["toolCallId"] if entry else None


def calls(record, cwd, conversation, after=None):
    """Each `tool_call` dated in the second the owner's last word (`after`, None for all) falls
    in or later, as (name, rawInput): its `tool_call_update`s repeat or complete it, and a cut
    turn's last may have none.  Grok Build dates its lines and that word by whole seconds, so a
    call made in that second just before the word goes too: one too many is harmless, a missing
    one is not."""
    from . import entries, moment
    made = []
    for entry in entries(read_by(record, cwd, conversation)):
        try:    # a line of any other shape made no call
            params, update = entry["params"], entry["params"]["update"]
            at = moment(entry.get("timestamp"))
            if (entry["method"] == "session/update" and params["sessionId"] == conversation
                    and update["sessionUpdate"] == "tool_call"
                    and (after is None or at is not None and at >= math.floor(after))):
                made.append((update["_meta"]["x.ai/tool"]["name"], update["rawInput"]))
        except (AttributeError, KeyError, TypeError):
            continue
    return made


def given(questions, message):
    """Each of the card's `questions` an answered card's `message` answers, with its choices and
    the owner's answer: the label picked or the labels ticked, then any words typed on a line of
    their own.

    Grok Build 1.0.46 lists the questions answered in the order asked, joined by ", ", each as
    `"<question>"="<chosen>"`, nothing escaped: the label picked, the labels ticked joined by
    ", ", or "Other" where they only typed, then ` user notes: ` and any words typed.  Each
    question is read only with what it offered, so a label, or words typed, holding the
    message's own punctuation, or a question's opening with an answer it did not offer, read
    whole."""
    asked = [(question["question"], [{"label": option["label"],
                                      "description": option.get("description", "")}
                                     for option in question.get("options") or ()])
             for question in questions]
    head, tail = ANSWERED
    body = re.fullmatch(f"{re.escape(head)}(.*){re.escape(tail)}", message, re.S)
    pattern = ""
    for text, choices in asked:     # each question there or not, the first there opening the list
        label = "|".join(re.escape(choice["label"]) for choice in choices)
        pattern += (rf'(?:(?:\A|, )"{re.escape(text)}"="((?:{label})(?:, (?:{label}))*'
                    r'|Other(?=" user notes: ))"(?: user notes: (.*?))?)?')
    found = body and re.fullmatch(pattern, body[1], re.S)
    chosen = found.groups() if found else ()
    for (text, choices), picked, typed in zip(asked, chosen[::2], chosen[1::2]):
        if picked is not None:
            yield {"question": text, "choices": choices, "answer": "\n".join(filter(None, (
                None if picked == "Other" and typed is not None else picked, typed)))}


def said(record, cwd, conversation):
    """Read from the UI record, not chat_history.jsonl: that is the model's context, which a
    compaction rewrites and which wraps every prompt in tags of its own."""
    where = cwd or record.get("cwd")
    if (not conversation or not where
            or not session_dir(where, conversation, record.get("account")).is_dir()):
        return None
    return [{"who": who, "text": message["text"]}
            for who, message in messages(record, cwd, conversation) if who != "checkpoint"]


def compacted(record, cwd, conversation):
    """The summary is in the file the last checkpoint names, beside the record: the last message
    there marked `compaction_meta`, unless it is the `<user_info>` marked so before it (1.0.106)."""
    last, since = None, []
    for who, message in messages(record, cwd, conversation):
        if who == "checkpoint":
            last, since = message, []
        elif last:
            since.append({"who": who, "text": message["text"]})
    if not last:
        return None
    try:    # a file that is not there, not the session's own or of any other shape left none
        folder = read_by(record, cwd, conversation).parent.resolve()
        path = (folder / last["file"]).resolve()
        if not path.is_relative_to(folder):
            return None
        history = json.loads(config.read_regular(path))["compacted_history"]
        text = [message["content"] for message in history
                if message.get("synthetic_reason") == "compaction_meta"][-1]
        if not isinstance(text, str):
            text = "\n".join(part["text"] for part in text if part["type"] == "text")
    except (AttributeError, IndexError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        return None     # RuntimeError: a symlink loop, or JSON nested past the parser
    opening = text.lstrip()
    return ((text, last["at"], since) if opening and not opening.startswith("<user_info>")
            and last["at"] is not None else None)


def error(record, cwd, conversation):
    """The error Grok Build recorded as the end of that session's last turn, "" where it ended
    otherwise or the owner's words stand after it, or None where the session has no
    updates.jsonl.

    Grok Build ends every turn in a `turn_completed` update whose `stop_reason` says how; one
    that failed holds `stop_reason: "error"` and the message in `agent_result`, and one stopped
    by a rate limit holds `stop_reason: "rate_limit"` and the message in `error.data`.  A
    `user_message_chunk` after it is the conversation going on.
    """
    from . import last_entry

    def pick(entry):
        params = entry.get("params")
        update = params.get("update") if isinstance(params, dict) else None
        if not isinstance(update, dict) or params.get("sessionId") != conversation:
            return False
        kind = update.get("sessionUpdate")
        if entry.get("method") == "_x.ai/session/update" and kind == "turn_completed":
            return True
        meta = update.get("_meta")
        return (entry.get("method") == "session/update" and kind == "user_message_chunk"
                and not (isinstance(meta, dict) and meta.get("hostTurn")))

    path = read_by(record, cwd, conversation)
    if not path:
        return None
    try:
        entry = last_entry(path, pick)
    except FileNotFoundError:
        return None
    update = entry["params"]["update"] if entry else {}
    if update.get("sessionUpdate") != "turn_completed":
        return ""
    reason = update.get("stop_reason")
    if reason == "error":
        result = update.get("agent_result")
    elif reason == "rate_limit":
        err = update.get("error")
        result = err.get("data") if isinstance(err, dict) else None
    else:
        return ""
    return result if isinstance(result, str) else ""


def error_words(record, cwd, conversation):
    """What Grok Build's StopFailure hook hands as `last_assistant_message` for `error`:
    `Turn failed: ` before the recorded message (1.0.92), or `""` / `None` where `error` returns
    those.

    Shaped in the plugin rather than reading `error_details` in `hooks/seat-state.sh`: Claude
    Code's StopFailure also defines an optional `error_details` apart from the
    `last_assistant_message` its transcript records, and keeping each harness's hook form in its
    own plugin leaves the shared hook harness-agnostic.
    """
    said = error(record, cwd, conversation)
    if not said:
        return said
    return f"Turn failed: {said}".strip() if said.strip() else ""


def last_request(record, cwd, conversation):
    """The moment (`ts`) of the last `phase_changed` to `waiting_for_model` in that
    conversation's `events.jsonl`, where no `turn_started` stands after it, or None."""
    # A long turn whose login was parked while it ran is "judged by when its last request was
    # sent" ("Keep building", owner, 22 Nov 2026), and unparking applies to every harness:
    # "I want you to also apply to every other harness. All should work the same way with ak."
    # (owner, 26 Nov 2026).  Grok Build 1.0.92 logs each outgoing model request as
    # `phase_changed` to `waiting_for_model` in `events.jsonl` beside `updates.jsonl`.
    from . import last_entry, moment
    where = cwd or record.get("cwd")
    if not conversation or not where:
        return None

    def sent(entry):
        return entry.get("type") == "phase_changed" and entry.get("phase") == "waiting_for_model"

    try:
        entry = last_entry(
            session_dir(where, conversation, record.get("account")) / "events.jsonl",
            lambda entry: sent(entry) or entry.get("type") == "turn_started",
            skip=(ValueError, RecursionError))
    except OSError:
        return None
    return moment(entry.get("ts")) if entry and sent(entry) else None


def opened(cwd, conversation, account=None):
    """Has Grok written that conversation down yet, where the login `account` keeps them?

    One directory per workspace under its sessions, named for the url-encoded working
    directory, each conversation a directory of its own inside it.  A directory that
    exists is resumed; one that does not is opened fresh under the same id, which is what
    `--session-id` demands: a valid UUID that does not already exist.  A named login reads
    its own sessions/ where one exists, else the usual one its launch links there (`share`).
    """
    if (not cwd or not isinstance(conversation, str) or conversation in ("", ".", "..")
            or "/" in conversation):
        return False
    return session_dir(cwd, conversation, account).is_dir()


def title_command(name):
    return f"/rename {name}"


def title_ready(record, state):
    # A responding turn can queue input. Wait for the prompt, including our held line,
    # and for this conversation's summary to exist before touching the composer.
    return state in ("at_prompt", "draft") and session_title(record) is not None


def session_title(record):
    """Only a manual title in this conversation's summary can name or confirm the seat."""
    conversation, cwd = record.get("conversation"), record.get("cwd")
    if not cwd or not resumable(record, cwd, conversation):
        return None
    try:
        data = json.loads(
            (session_dir(cwd, conversation, record.get("account")) / "summary.json").read_text(
                encoding="utf-8"))
        if data.get("info") != {"id": conversation, "cwd": str(cwd)}:
            return None
        if data.get("title_is_manual") is not True:
            return ""
        title = data.get("generated_title")
        return title if isinstance(title, str) and title.strip() else ""
    except (OSError, ValueError, AttributeError):
        return None


def conversation_stores():
    """Each login home's own sessions folder, a folder per session under its url-encoded cwd:
    Grok ends none unless its owner sets `storage.cleanup_ttl_days`.  An account's home links
    its sessions to ~/.grok's unless Grok made the folder first; a linked one is scanned there."""
    from .. import gc
    # tmp_listdir, not glob: planning leaves HOME's atime alone.
    homes = [Path.home() / name for name in (".grok", *(name for name in gc.tmp_listdir(Path.home())
                                                        if name.startswith(".grok-")))]
    return [{"root": home / "sessions", "pattern": "*/*/", "id": re.compile("(.+)")}
            for home in homes if not (home / "sessions").is_symlink()]


def end_conversation(path, ends):
    """`grok sessions delete`, which takes the session's folder and its session_search.sqlite
    row, run on the home that keeps it.  In 1.0.46 it needs no leader, login or answer, and
    takes none of the session's .lock files, so there is no lock to hold first; a session it
    cannot read it reports missing and exits 0, so a folder still there is a failure too."""
    folder = Path(path)
    if not ends():
        return
    subprocess.run([config.harness_binary("grok") or "grok", "sessions", "delete", folder.name],
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
                   env={**os.environ, "GROK_HOME": str(folder.parents[2])}, check=True)
    if folder.exists():
        raise OSError(f"grok sessions delete left {folder}")


def turn_usage(out):
    """The closing `result`'s `usage`, the turn's own, under the model the worker launched it
    with (`launched_model`), as `Harness.turn_usage` gives them: none where no `result` holds a
    whole count of any kind, as one holding only tool metrics counts no tokens.

    Measured on two turns of one session (1.0.46, 17 Nov 2026): the second's counts were
    smaller than the first's, so they total no session; its cached input is beside its input,
    not in it; and `modelUsage` names the model with a suffix of Grok's own (`-build`), not the
    configured model id."""
    from . import last_entry, launched_model, token_counts
    out = Path(out)
    try:
        result = last_entry(out / "events.jsonl", lambda entry: entry.get("type") == "result")
    except OSError:
        return None
    counts = token_counts((result or {}).get("usage"))
    if counts is not None:
        return None, False, {launched_model(out): counts}
