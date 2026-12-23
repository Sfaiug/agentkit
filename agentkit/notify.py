"""Discord webhook notification.  The orchestrator's, and the orphaned run's.

Two shapes, each one line naming its seat and nothing it said (the owner keeps what a seat
asked or did out of Discord): `ak notify needs "<question>"` when the orchestrator needs the
user, and Done when the seat's plan proves the job done.  A question records itself as the session's
last notification, which is what the menu shows as that session's state. `ak notify` records
the question; the session-state transition sends the card.

Workers are silent by construction. A needs episode is sent once after it has stood for a minute
and the owner has typed nothing into the seat for a minute. A question a seat asks during its own turn is
kept back in its record, apart from every notice, until a look finds that turn ended
(`watch.ask_kept_back`): only then is the seat waiting for the answer. A done episode is sent
once when the session state becomes done, and its work once whatever episodes, or versions,
it turns up in. A card once out is never edited: he has read it by the time he answers, and
a question over before Discord took its card is never sent late. Nothing is sent, or
retried, for a seat the owner closed himself, or an episode begun before this agentkit was
installed.

A run stays quiet while the orchestrator that launched it is alive to report it -- a job that
fans out into a dozen runs must not fan out into a dozen pings -- and speaks for itself only
when that seat is gone; a run nobody launched from a seat never speaks at all. Required events
are persisted before delivery and retried by `ak watch`. No webhook means exit 0 and a stderr
note; an unusable configured webhook or an event that cannot be persisted returns failure.
`--check` proves the webhook is live without posting anything.

A test never reaches the owner: $AK_NOTIFY_SINK, which the suites set around everything they
start, outranks the configured webhook -- a sink of the suite's own, or `dry-run`, which posts
nowhere -- and a post that was diverted says so on stderr.
"""

import fcntl
import hashlib
import itertools
import json
import math
import os
import re
import secrets
import stat
import sys
import threading
import time
import urllib.error
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import command_help, config, history, look, retention, transitions
from . import harness

FILE_CAP = 8 * 1024 * 1024
UA = "agentkit/1 (+https://github.com)"
# Where a seat's question must have asked: a seat's bar and its menu row show a question from its
# start and cut the rest, so context written before the ask hides it.  One classic terminal line.
ASK_CAP = 80
TITLES = {"needs": "Needs you", "done": "Done"}
EMOJI = {"needs": "\U0001f64b", "done": "\u2705"}     # 🙋 a seat with its hand up, ✅ work done
CARD_WAIT = 60
# How long after a question, or his last key there, a terminal open on its seat is him reading.
# Of 33 questions that stood five minutes behind an open terminal, half were answered within 24
# and the rest stood from 32 minutes to 45 hours, no card sent (one host, 26 Nov to 22 Dec 2026).
READING = 15 * 60
SINK_ENV = "AK_NOTIFY_SINK"   # the suites' destination; it outranks the owner's webhook
SINK_LOG_ENV = "AK_NOTIFY_SINK_LOG"   # where a diversion is written, for the suite to fail on
WEBHOOK_ENV = "AGENTKIT_DISCORD_WEBHOOK"
USER_ID_ENV = "AGENTKIT_DISCORD_USER_ID"
ENV_NAMES = (SINK_ENV, SINK_LOG_ENV, WEBHOOK_ENV, USER_ID_ENV)
RETRY_BACKOFF = (60, 180, 600, 1800, 3600)
WATCHER_SOURCES = ("auth:", "stuck:", "stall:", "wait:")
USAGE = command_help.NOTIFY_USAGE


def terminal_targets(session):
    """Visible panes on our server, once per window; never the seat being reported.

    A linked window shared with the source seat needs per-client output to suppress that
    seat's toast. Exited panes retain stale tty names, so their clients need direct output
    too. Otherwise pane output passes through tmux to every client viewing it. A control-mode
    client (`tmux -C`) has no terminal to show a toast.
    """
    from . import orch
    rc, output = orch.tmux_out("list-clients", "-F",
                               "#{client_tty}\t#{session_name}\t#{window_id}\t#{pane_tty}\t#{pane_dead}"
                               "\t#{client_control_mode}",
                               socket=orch.socket_name())
    if rc:
        return []
    clients = [parts + [""] * (6 - len(parts)) for line in output.splitlines()
               if 2 <= len(parts := line.split("\t")) <= 6]
    clients = [client for client in clients if client[5] != "1"]
    excluded = {window for _, attached, window, _, dead, _ in clients
                if attached == session or dead != "0"}
    targets, seen = [], set()
    for tty, attached, window, pane, *_ in clients:
        if not attached or attached == session:
            continue
        passthrough = bool(pane and window and window not in excluded)
        target = pane if passthrough else tty
        key = window if passthrough else tty
        if key not in seen and target.startswith("/dev/"):
            targets.append((target, passthrough))
            seen.add(key)
    return targets


def terminal_notice(session, text, dry_run=False, targets=None, *, current=None):
    """Best-effort OSC 9; never queue, retry or record terminal delivery.

    Write output to a pane tty, not input into its harness. For a client tty outside tmux's
    parser send the OSC itself; only pane output needs the DCS passthrough wrapper.
    """
    from . import orch
    if os.environ.get("AK_RUN_ROLE") == "worker":
        return False
    text = " ".join("".join(c if c.isprintable() else " " for c in text).split())[:1000]
    if dry_run:
        print(f"terminal notice: {text}", file=sys.stderr)
        return False
    sent = False
    osc = f"\033]9;{text}\007"
    targets = terminal_targets(session) if targets is None else targets
    if any(passthrough for _, passthrough in targets):
        # Also upgrade an already-running server that has not started a new seat yet.
        orch.tmux_out("set-option", "-g", "allow-passthrough", "on", socket=orch.socket_name())
    for tty, passthrough in targets:
        sequence = "\033Ptmux;" + osc.replace("\033", "\033\033") + "\033\\" if passthrough else osc
        try:
            fd = os.open(tty, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK | os.O_NOFOLLOW)
            try:
                if stat.S_ISCHR(os.fstat(fd).st_mode) and os.isatty(fd):
                    data = sequence.encode()
                    if current is not None and not current():
                        break
                    if os.write(fd, data) == len(data):
                        sent = True
            finally:
                os.close(fd)
        except OSError:
            pass
    return sent


def _secret(env_var, filename):
    """$env_var, else the one-line secrets file, else None."""
    value = os.environ.get(env_var)
    if value:
        return value.strip()
    path = config.SECRETS / filename
    try:
        if not path.exists():
            return None
        return path.read_text().strip() or None
    except (OSError, UnicodeError) as exc:
        if filename == "discord_webhook":
            raise config.Error("notify: cannot read the configured webhook") from None
        print(f"notify: cannot read {path} ({exc})", file=sys.stderr)
        return None


def sink():
    """The suites' destination, or None outside a test.

    A test must never post to the owner's Discord, whatever webhook the environment it
    inherited happens to name: `AK_NOTIFY_SINK=<url>` posts there instead, and anything else
    -- `dry-run`, `off` -- posts nowhere at all.
    """
    return (os.environ.get(SINK_ENV) or "").strip() or None


def diverted(line):
    """Say it on stderr, and leave it where the suite's own accounting fails the gate on it.

    A test aiming at the owner's webhook is the failure rule 6 is about, so it may not be a
    warning nobody reads: `$AK_NOTIFY_SINK_LOG` is the file `tests/acceptance.sh` checks.
    """
    # The acceptance gate needs the log even if stderr stalls.
    if path := os.environ.get(SINK_LOG_ENV):
        with suppress(OSError, ValueError), open(path, "a") as fh:
            fh.write(line + "\n")
    with suppress(OSError, ValueError):
        print(f"notify: {line}", file=sys.stderr)


def webhook(report=False):
    """Where a post goes: the sink outranks the configured webhook, always.

    `report` names a diversion on the way out, so a suite whose run tried to reach the owner
    fails on that line instead of the owner hearing about it.
    """
    marker = sink()
    if marker is None:
        return _secret(WEBHOOK_ENV, "discord_webhook")
    target = marker if marker.startswith(("https://", "http://")) else "off"
    if report and (line := _diversion(target)):
        diverted(line)
    return target


def _diversion(target):
    with suppress(config.Error):
        configured = _secret(WEBHOOK_ENV, "discord_webhook")
        if configured and configured != target:
            return (f"{SINK_ENV} is set; this notification went to the test sink and not to "
                    "the configured webhook")


def _scrub(exc, url):
    """The URL is the secret; scrub it in case the exception quotes it back."""
    return str(exc).replace(url, "<webhook>")


def _read(paths):
    """[(name, bytes)] for the attachments, or an Error naming the file that cannot be sent.

    A refused attachment is an error, not a truncated message: a deliverable the user was told
    to expect and never got is worse than a command that says why.
    """
    files = []
    for raw in paths:
        path = Path(raw).expanduser()
        if not path.is_file():
            raise config.Error(f"--file {path}: no such file")
        size = path.stat().st_size
        if size > FILE_CAP:
            raise config.Error(f"--file {path}: {size} bytes is over Discord's "
                               f"{FILE_CAP // (1024 * 1024)} MB limit per file")
        try:
            files.append((path.name, path.read_bytes()))
        except OSError as exc:
            raise config.Error(f"--file {path}: {exc}")
    return files


def title(kind, session):
    """All a card says: its emoji, two words and its seat, `🙋 Needs you · atlas-growth`, the
    seat carried whole as the menu shows it; `agentkit` outside a seat, never what was said."""
    return (f"{EMOJI[kind]} {TITLES[kind]} \u00b7 "
            f"{' '.join((session or '').split()) or 'agentkit'}")


def card_payload(kind, session, line=None, mention=True):
    """What a page posts: its title, or `line` in its place, then, if `mention`, the owner's
    mention, the only one it may ping.  No embed: what was asked or done stays in the seat.
    Once out it is never edited: the owner has read it by the time it is answered (owner, 19 Oct
    2026)."""
    user_id = _secret(USER_ID_ENV, "discord_user_id") if mention else None
    return {"username": "agentkit",
            "content": (line or title(kind, session)) + (f" <@{user_id}>" if user_id else ""),
            "allowed_mentions": {"users": [user_id]} if user_id else {"parse": []}}


def webhook_url(url, message_id=None):
    """Keep webhook query options (e.g. thread_id), replacing wait for POST receipts."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "wait"]
    path = parts.path.rstrip("/")
    if message_id:
        path += f"/messages/{message_id}"
    else:
        query.append(("wait", "true"))
    return urlunsplit((parts.scheme, parts.netloc, path, urlencode(query), ""))


def _check_url(url):
    """Reject a missing host or malformed port before loading the HTTP client."""
    parts = urlsplit(url)
    if not parts.hostname:
        raise ValueError("webhook has no host")
    parts.port   # reject malformed port numbers before treating them as an outage


def post(payload, files, message, receipt=None):
    """POST; optionally collect a message id without putting the webhook secret in state."""
    return _post(webhook(report=True), payload, message, receipt)


def _post(url, payload, message, receipt, *, current=None, report=False):
    """POST, leaving the receipt empty if the prepared request is vetoed."""
    result = receipt if receipt is not None else {}

    def unsent(reason, error=None):
        print(f"notify: {reason}", file=sys.stderr)
        if current and not current():
            return 0
        if error is None:
            result["status"] = "disabled"
            return 0
        result.update(status="blocked", error=error)
        return 1

    if not url or url.lower() == "off":
        return unsent(f"no webhook configured; message: {message}")
    if not url.startswith(("https://", "http://")):
        return unsent("the configured webhook is not an http(s) URL", "webhook is not an http(s) URL")
    try:
        _check_url(url)
        target = webhook_url(url) if receipt is not None else url
        # Load the HTTP client only when a post goes out; short-lived commands pay none.
        from http.client import HTTPException
        import urllib.request
        req = urllib.request.Request(target, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": UA})
    except ValueError as exc:
        return unsent(f"webhook POST failed ({type(exc).__name__})", type(exc).__name__)
    # Capture the configuration before the call, but only report an attempted request.
    diversion = _diversion(url) if report else None
    if current and not current():
        return 0
    if diversion:
        result["diversion"] = diversion
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            reply = resp.read()
        result["status"] = "delivered"
        if receipt is not None:
            try:
                data = json.loads(reply)
            except ValueError:
                data = None
            if isinstance(data, dict) and str(data.get("id", "")).isdigit():
                receipt.update(message_id=str(data["id"]),
                               webhook=hashlib.sha256(url.encode()).hexdigest())
            if isinstance(data, dict) and isinstance(data.get("mentions"), list):
                _learn(data["mentions"])
    except urllib.error.HTTPError as exc:
        result.update(status="pending" if exc.code in (408, 429) or exc.code >= 500 else "blocked",
                      error=f"HTTP {exc.code}")
        if exc.code == 429:
            result["retry_after"] = retry_after(exc)
    except (urllib.error.URLError, OSError, ValueError, HTTPException) as exc:
        # Exception text can contain tokens or query parameters even without the full URL.
        result.update(status="blocked" if isinstance(exc, ValueError) else "pending",
                      error=type(exc).__name__)
    else:
        return 0
    line = f"notify: webhook POST failed ({result['error']})"
    if current:
        result["diagnostic"] = line
    else:
        print(line, file=sys.stderr)
    return 1


def _learn(mentions):
    """Keep the name Discord gave the user a delivered card pinged, for the `c` screen's row.

    No bot may ask Discord who an id is, and a webhook's own GET names nobody; the message a
    card created does, in its `mentions`. Best effort: the card was delivered either way.
    """
    for user in mentions:
        if isinstance(user, dict) and user.get("id") and isinstance(user.get("username"), str):
            path = config.STATE / "discord-user.json"
            tmp = path.with_suffix(".tmp")
            try:
                tmp.write_text(json.dumps({"id": str(user["id"]), "name": user["username"]}) + "\n")
                tmp.replace(path)
            except OSError:
                pass


def pinged(user_id):
    """The Discord name a delivered card's receipt gave `user_id`, or None until one has."""
    try:
        data = json.loads((config.STATE / "discord-user.json").read_text())
    except (OSError, ValueError):
        return None
    return data.get("name") if isinstance(data, dict) and data.get("id") == user_id else None


def retry_after(exc):
    """Discord's seconds, or HTTP's seconds/date header, bounded like our own backoff."""
    from email.utils import parsedate_to_datetime
    from http.client import HTTPException
    delay = 0
    value = exc.headers.get("Retry-After", "") if exc.headers else ""
    try:
        delay = float(value)
    except ValueError:
        try:
            delay = parsedate_to_datetime(value).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError):
            pass
    try:
        body = json.loads(exc.read())
        if isinstance(body, dict):
            delay = max(delay, float(body.get("retry_after", 0)))
    except (OSError, ValueError, TypeError, HTTPException):
        pass
    return min(RETRY_BACKOFF[-1], max(RETRY_BACKOFF[0], delay)) if math.isfinite(delay) else RETRY_BACKOFF[-1]


def worker_blocked(kind, dry_run=False):
    """A worker's descendants inherit the guard and the run log, even outside its cwd."""
    if os.environ.get("AK_RUN_ROLE") != "worker":
        return False
    line = f"notify: {kind} suppressed: AK_RUN_ROLE=worker; only an orchestrator may notify"
    print(line)
    log = os.environ.get("AK_RUN_LOG")
    if log and not dry_run:
        try:
            with Path(log).open("a") as fh:
                fh.write(f"[{datetime.now():%H:%M:%S}] {line}\n")
        except OSError:
            pass
    return True



# --- the two shapes ---------------------------------------------------------


class _Held(threading.local):
    def __init__(self):
        self.names = set()      # the seats whose lock this thread holds


_HELD = _Held()


def _name_now(session):
    """The name a seat goes by this moment, in a pass too: its lock is taken under that name."""
    with look.aside():
        return config.resolve_session(session)


def _clear_paths():
    return outbox().glob("*.clear")


def _pending_clears(session):
    for path in _clear_paths():
        try:
            request = config._read_json(path)
            if (not isinstance(request, dict) or not isinstance(request.get("session"), str)
                    or not isinstance(request.get("prefix"), str)):
                continue
            target = _name_now(request["session"])
        except config.Error:
            # Another seat's unreadable record or request cannot abort this seat; leave it queued.
            continue
        if target == session:
            yield path, request["prefix"]


def has_pending_clear(session):
    if not any(_clear_paths()):
        return False
    with config.locked_session_name(session) as name:
        return any(_pending_clears(name))


@contextmanager
def _session_lock(session, wait=True, *, drain=True):
    if wait and _name_now(session) in _HELD.names:
        yield _name_now(session)
        return
    while True:
        session = _name_now(session)
        with name_lock(session, wait) as locked:
            if not locked:
                yield None
                return
            if _name_now(session) != session:
                continue       # a rename won while this writer waited for the lock
            _HELD.names.add(session)
            try:
                if drain:
                    for path, prefix in _pending_clears(session):
                        clear(session, prefix=prefix)
                        path.unlink(missing_ok=True)
                yield session
            finally:
                _HELD.names.discard(session)
            return


def session_lock(session, wait=True):
    """Serialize repeat checks, posts, acknowledgement and project votes across concurrent ak processes.

    `wait=False` is for a caller that must never wait on it -- a harness hook, which a delivery
    holding this lock may be typing the prompt for: it gets None at once while another has it.
    A thread waiting for one it holds already holds it on, as a switch lifts a seat's text and
    respawns it in one hold.
    """
    return _session_lock(session, wait)


def name_lock(name, wait=True):
    """The lock file of that very name, never followed to the seat it leads to: a rename back to
    an earlier name holds it, so a writer reaching that name once its record moves there waits
    for the files to follow."""
    return config.seat_file_lock(config.notify_path(name).with_suffix(".lock"), wait)


class _PublishAborted(Exception):
    """A pre-publication hook declined to publish the staged notice."""


class _BeforePublishError(Exception):
    """Carries a pre-publication hook error past `shaped`'s persistence catch."""


def _run_before_publish(before_publish, on_abort=None):
    if before_publish is None:
        return
    try:
        proceed = before_publish()
    except BaseException as exc:
        if on_abort is not None:
            on_abort()
        raise _BeforePublishError() from exc
    if proceed is False:
        if on_abort is not None:
            on_abort()
        raise _PublishAborted()


def record(session, kind, text, *, _before_publish=None, _on_temp_write_error=None, **extra):
    """Remember the last thing a session said, so the menu can show it as the session's state."""
    config.ensure_dirs()
    path = config.notify_path(session)
    tmp = path.with_suffix(".tmp")
    payload = json.dumps({"session": session, "kind": kind, "text": text,
                          "time": time.time(), **extra}) + "\n"

    def discard():
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass

    try:
        tmp.write_text(payload)
    except OSError as exc:
        discard()
        if _on_temp_write_error is not None:
            _on_temp_write_error(exc)
        raise
    _run_before_publish(_before_publish, discard)
    tmp.replace(path)


def _watcher_source(source):
    """Whether a notice source belongs to ak's watcher rather than a seat's own question."""
    return isinstance(source, str) and source.startswith(WATCHER_SOURCES)


def _has_question_id(data):
    ids = data.get("question_ids")
    if isinstance(ids, dict):
        return any(isinstance(qid, str) and qid.strip() for qid in ids.values())
    return ids is not None


def _legacy_wait_alert(data):
    """Older standalone wait: notices had watcher False before wait: joined WATCHER_SOURCES."""
    return (data.get("watcher") is False
            and isinstance(data.get("source"), str) and data["source"].startswith("wait:")
            and "questions" not in data
            and not _has_question_id(data))


def _normalize_notice(data):
    """Normalize legacy case-folded notice maps to the questions' exact whitespace-normalized keys."""
    maps = ({f: data[f] for f in ("asked_at", "question_times", "question_ids", "card_times")
             if isinstance(data.get(f), dict)}
            if isinstance(data, dict) and isinstance(data.get("text"), str) else {})
    if not maps:
        return data
    present = {k for m in maps.values() for k in m}
    keys = list(dict.fromkeys(question_key(q) for q in questions(data)))
    source = {k: k for k in keys if k in present}
    claimed = set(source)
    for k in keys:
        if k not in source and (folded := k.casefold()) in present and folded not in claimed:
            source[k] = folded
            claimed.add(folded)
    if all(src == k for k, src in source.items()):
        return data
    return {**data, **{f: {**{k: m[source[k]] for k in keys if k in source and source[k] in m},
                           **{k: v for k, v in m.items() if k not in claimed}}
                       for f, m in maps.items()}}


def last(session, include_seen=False):
    """The last notification, every reader's (`parsed`), so only read; resolved history stays on
    disk but off the menu."""
    try:
        data = config._read_json(config.notify_path(session), shared=True)
    except config.Error:
        return None
    if (not isinstance(data, dict) or data.get("kind") != "needs"
            or not isinstance(data.get("text"), str) or (resolved(data) and not include_seen)):
        return None
    data = _normalize_notice(data)
    return {**data, "watcher": True} if _legacy_wait_alert(data) else data


def may_ask(session):
    """Whether that seat's notice, read afresh, stands as its owner's to answer or is too damaged
    to rule that out.  No notice, one resolved and the watcher's own alert ask nothing."""
    try:
        data = config._load_json(config.notify_path(session), False)
        if not (isinstance(data, dict) and isinstance(data.get("kind"), str)
                and data["kind"] in TITLES and isinstance(data.get("text"), str)
                and isinstance(data.get("time"), (int, float)) and math.isfinite(data["time"])):
            return True
        return (data["kind"] == "needs" and data.get("watcher") is not True
                and not _legacy_wait_alert(data) and not resolved(data))
    except FileNotFoundError:
        return False
    except (OSError, OverflowError, config.Error):
        return True


def resolved(data):
    """An owner's later prompt, or fresh output after an open, answers a question.

    These facts travel with the notice, so rendering never acknowledges it or depends on
    whether tmux reports a client attached. `seen` also covers explicit retirement and
    guarded retraction of the watcher's own recovery alerts.
    """
    if data.get("seen"):
        return True
    stamps = [data.get(key) for key in ("time", "answered_at")]
    if (all(isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
            for n in stamps) and stamps[0] < stamps[1]):
        return True
    stamps = [data.get(key) for key in ("time", "opened_at", "last_progress_at")]
    return (all(isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
                for n in stamps) and stamps[0] <= stamps[1] < stamps[2])


def _answered_kept(name, replies, at, renewed, renewed_at, *, after=None):
    """Answer kept questions matching `replies`, keeping each exact wording's latest native card
    even when a trailing plain copy follows it, and record waits not covered by the notice."""
    from . import watch
    with watch.seat_lock(name):
        data = watch.seat_read(name)
        kept = watch.questions_kept(data.get("unasked"))
        latest = {question_key(q["text"]): q.get("id") for q in kept}
        latest.update(renewed)

        def answers(reply, q):
            key = question_key(q["text"])
            cards = [q.get("id"), *([latest[key]] if renewed_at.get(key, -math.inf) < at else ())]
            return q.get("at", at) < at and any(replied([reply], q["text"], card) for card in cards)

        found = [q for q in kept if any(answers(reply, q) for reply in replies)]
        before = again(found)
        first = next((q for q in found if q.get("asked_again") == before), None)
        def lead(q):
            return first if q.get("asked_again", -math.inf) < before else q
        found = [q for q in kept if q in found or lead(q) is first]
        if not found:
            return []
        watch._seat_put(name, data, {"unasked": watch._kept([q for q in kept if q not in found])})
    removed = {qid for q in found if isinstance(qid := q.get("id"), str) and qid}
    if _prune_delivered(name, removed) and after is not None:
        after.callback(_prune_delivered, name, removed)
    notice = last(name)
    noticed = [reply for reply in replies if notice and card_answered(
        notice, [reply], at, renewed, before if first and answers(reply, first) else -math.inf, renewed_at)]
    asked = {}
    for q in found:
        key = question_key(lead(q)["text"])
        if not any(answers(reply, lead(q)) for reply in noticed):
            asked[key] = min(q.get("at", at), asked.get(key, math.inf))
    for moment in asked.values():
        history.owner_time("asked", moment, session=name)
    waited(name, {"asked_at": asked}, at)
    return found


def _prune_delivered(session, removed):
    """Forget answered delivery ids unless still pending or noticed, and settle a delivered
    screen queue once its last open id is answered with no standing notice."""
    with suppress(OSError, ValueError, RecursionError, config.Error), ExitStack() as locks:
        card = _card_read(session) if removed else {}
        delivered = card.get("delivered_question_ids")
        has_delivered = isinstance(delivered, list) and any(isinstance(q, str) and q in removed for q in delivered)
        has_active = bool(active := _queue_event_ids(card, ("delivered",)) if removed else []) and not removed.isdisjoint(active)
        if not has_delivered and not has_active:
            return False
        from . import watch
        # The answer is already written. A replay can't retry it.
        try:
            locks.enter_context(watch.seat_lock(session))
        except OSError:
            locks.enter_context(watch.seat_lock(session))
        seat = config._read_json(config.seat_state_path(session))
        current = watch.questions_kept(seat.get("unasked") if isinstance(seat, dict) else None)
        notice = config._read_json(config.notify_path(session), shared=True)
        open_ids = {q["id"] for q in current if isinstance(q["id"], str)} | set(notice_question_ids(notice))
        updated = card
        if has_delivered and (kept := [q for q in delivered if not (isinstance(q, str) and q in removed - open_ids)]) != delivered:
            updated = ({**updated, "delivered_question_ids": kept} if kept
                       else {k: v for k, v in updated.items() if k != "delivered_question_ids"})
        if has_active and set(active).isdisjoint(open_ids):
            updated = {**{k: v for k, v in updated.items() if k != "terminal_queue"}, "settled_episode": updated["episode"]}
        if updated is not card:
            _card_write(session, updated)
        return bool(removed & open_ids or (has_active and not set(active).isdisjoint(open_ids)))
    return False


def answered(session, at, typed=None, replies=None):
    """The owner submitted a prompt; only the seat's question already standing is answered.

    The hook owns this fact. Keep it on the notice so a later line of ak's own or a rename
    cannot reopen it. The background look checks the pane and waits for this lock; card
    delivery stays with the tick. Watcher alerts end through their own recovery rules.
    With no question notice standing, the needs you only the screen said -- a dialog, a
    waiting prompt -- is what was answered, and its card keeps the answer.  An answered
    question lets go of the stall latch it held (`watch.forget`): opening the seat kept it.
    A question the seat kept back for its turn's end, that end on record, is the one he read
    at its stop and answers: it is asked here first, whoever held this lock when it ended.
    `typed` dates a message of the owner's read from the seat's conversation (`answer_written`):
    it answers only what was asked before it (`asked_at`), judged here, where the seat cannot
    ask another meanwhile.  `replies` name what a native card's answer answered (`replied`):
    only those, and those one takes the place of (`again`).  True once one was answered.
    """
    from . import watch    # here, not at the top: watch imports this module
    with session_lock(session) as session, ExitStack() as after:
        # a standing question asked again, kept back under a newer card, is that card's now,
        # as its turn's end will record it (`_said`)
        renewed, renewed_at = {}, {}
        for q in watch.questions_kept(watch.seat_read(session).get("unasked")):
            if q.get("id"):
                key = question_key(q["text"])
                if not renewed.get(key) or q.get("at", math.inf) >= renewed_at.get(key, -math.inf):
                    renewed[key] = q["id"]
                    if "at" in q:
                        renewed_at[key] = q["at"]
                    else:
                        renewed_at.pop(key, None)
        reply_at = typed or at
        took = _answered_kept(session, replies, reply_at, renewed, renewed_at, after=after) if replies is not None else []
        partial = bool(took)
        ask_kept(session, ended=True)
        previous = dict(last(session) or {})      # its own: what is answered goes in below
        if replies is None and typed is not None and not typed > (asked_at(session) or math.inf):
            return
        if previous and previous.get("watcher") is True:
            return
        notice_ids = set()

        def record_answer():
            record(session, previous["kind"], previous["text"],
                   **{k: v for k, v in previous.items() if k not in ("session", "kind", "text")})
            if notice_ids:
                _prune_delivered(session, notice_ids)

        if replies is not None and previous:
            matched = card_answered(previous, replies, reply_at, renewed, again(took), renewed_at)
            if not matched:
                return partial
            notice_ids = set(notice_question_ids(previous))
            remaining = [q for q in questions(previous) if q not in matched]
            if remaining:
                matched_keys = {question_key(q) for q in matched}
                waited(session, {"asked_at": {k: v for k, v in (previous.get("asked_at") or {}).items()
                                             if k in matched_keys}}, at)
                previous.update(text=ALSO.join(remaining), questions=remaining)
                for field in ("asked_at", "question_times", "question_ids", "card_times"):
                    if field in previous:
                        previous[field] = {k: v for k, v in (previous.get(field) or {}).items()
                                           if k not in matched_keys}
                record_answer()
                return True
        if replies is not None and typed is not None and not previous:
            return partial      # a reply read again from the conversation: its question is gone
        # the needs you he answered has its card retired now, before a retry can take this lock
        card = _card_read(session)
        if not previous:
            if card.get("word") == "needs you" and not _queue_card_open(session, card):
                if at > card["since"]:
                    _retire(card)
                _card_write(session, {**card, "answered_at": at})
            return partial
        previous["answered_at"] = at
        if not resolved(previous):
            return
        if at > card.get("since", math.inf) and not _queue_card_open(session, card):
            _retire(card)
        waited(session, previous, at)
        record_answer()
    watch.forget(session, acknowledge=False)    # after the notice lock: forget takes the state lock
    return True


def replied(replies, question, card):
    """Does a native card's reply name that question: by its card's id (`question_ids`), or,
    asked on none, by its words, alone or followed by exactly the choices that card showed
    with them, however the seat listed those; first words alone are another question's."""
    if card:
        return card in replies
    from .questions import words
    cards = [[reply] if isinstance(reply, str) else reply for reply in replies]
    # each way a seat lists the choices, with or without its closing stop; a choice's own
    # punctuation stays its words
    said = {title for title, *_ in cards} | {
        f"{title} Options: {sep.join(shown)}{end}" for title, *shown in cards if shown
        for sep in (", ", "; ", " · ") for end in ("", ".")}
    return words(question).casefold() in {words(text).casefold() for text in said}


def card_answered(notice, replies, at, renewed, before=-math.inf, renewed_at=None):
    """The questions that notice asks which a native card's `replies` answer, each said before
    `at`: by its own card, or the newer card of its words kept back since (`renewed`); and each
    said `before`, whose place a kept question they answer took (`again`)."""
    notice_ids = notice.get("question_ids") or {}
    said = notice.get("question_times") or notice.get("asked_at") or {}
    cards = {**said, **(notice.get("card_times") or {})}
    ids = dict(notice_ids)
    for k, qid in renewed.items():
        if qid and (not notice_ids.get(k) or (renewed_at or {}).get(k, math.inf) > cards.get(k, -math.inf)):
            ids[k] = qid
            if renewed_at and k in renewed_at:
                cards[k] = renewed_at[k]
    return [q for q in questions(notice) if replied(replies, q, ids.get(question_key(q)))
            and cards.get(question_key(q), notice["time"]) < at
            or said.get(question_key(q), notice.get("time", math.inf)) < before]


def again(kept):
    """The latest moment their seat was reopened told to ask again before one of those kept was
    said (`watch.asking_again`), else -inf: whatever it said before, they take the place of."""
    return max((q["asked_again"] for q in kept if "asked_again" in q), default=-math.inf)


def spoken_at(notice):
    """The latest moment any question that notice asks was said: when the seat said one it kept
    back for its turn's end, else when it was asked."""
    return notice.get("said_at", notice["time"])


def asked_at(session):
    """When what the owner would answer in that seat was said: its own question standing, else
    a needs you only the screen said, unanswered; None where neither stands."""
    from . import watch
    notice = last(session)
    if notice:
        return (spoken_at(notice) if watch.owner_question(notice)
                and isinstance(notice.get("time"), (int, float)) else None)
    card = _card_read(session)
    return (card["since"] if card.get("word") == "needs you" and not _queue_settled(card)
            and (card.get("answered_at") or 0) <= card["since"] else None)


PROMPT_WRITTEN = 2     # seconds a prompt's own message is given to reach the seat's conversation
# seconds between looks for it, the last repeating: it lands within tens of milliseconds as a rule
WRITTEN_STEPS = (0.02, 0.03, 0.05, 0.08, 0.12, 0.2)


def reply_at(name, since, seat=None):
    """When the owner last wrote after the question, excluding replies to specific cards."""
    if since is not None:
        return max((m["at"] for m in owner_messages(name, seat)
                    if "replies" not in m and m["at"] > since), default=None)


def answer_written(name, at=None, wait=0):
    """A message of the owner's in that seat's conversation, written after what it asked them,
    answers it now, by the path their prompt takes (`answered`), whoever asked it.  Their prompt
    hook cannot say so: a harness hands it the turns it begins itself -- a scheduled check-in,
    another session's message, a notice that one was refused -- as it hands the owner's, and
    only its conversation marks them nobody's words (`owner_said`, which also leaves ak's own
    lines out).  `wait` gives a prompt's own message that long to arrive: a harness may write it
    only after its prompt hook returns.  Read only while something asked stands; a question kept
    back whose turn's end is on record is asked first, as `answered` asks it, and one whose turn
    still runs waits for the look that asks it, which dates it.  None where the seat's harness
    cannot say whose its messages are, and only its hook can."""
    from . import watch
    seat = None
    native_answered = False
    if last(name) or watch.seat_read(name).get("unasked"):
        seat = conversation_of(name)
        if seat and seat[3] and seat[0].reads_messages:
            for message in owner_messages(name, seat):
                if "replies" in message:
                    native_answered = bool(answered(name, at or time.time(), typed=message["at"],
                                                   replies=message["replies"])) or native_answered
    if watch.seat_read(name).get("unasked"):
        with session_lock(name) as locked:
            ask_kept(locked, ended=True)
    since, kept = asked_at(name), watch.seat_read(name).get("unasked")
    if since is None:
        return native_answered
    seat = seat or conversation_of(name)
    if seat is None or not seat[3] or not seat[0].reads_messages:
        return None
    deadline = time.monotonic() + wait
    steps = itertools.chain(WRITTEN_STEPS, itertools.repeat(WRITTEN_STEPS[-1]))
    while since is not None and not kept:
        typed = reply_at(name, since, seat)
        if typed is not None:
            return answered(name, at or time.time(), typed=typed)
        now = time.monotonic()
        if now >= deadline:
            break
        time.sleep(min(next(steps), deadline - now))
        since, kept = asked_at(name), watch.seat_read(name).get("unasked")
    return native_answered


def answer_typed(log=print):
    """A message the owner typed while a seat's turn ran went into that turn, and no prompt hook
    heard it: it answers by the conversation (`answer_written`)."""
    for name in config.session_records():
        if answer_written(name):
            log(f"{name}: its question was answered in the turn it was asked in")


def waited(name, notice, at):
    """Each question that notice asks the owner is answered at `at`: one wait apiece, from when
    it was last asked (`_said` dates them)."""
    for asked in (notice.get("asked_at") or {}).values():
        history.owner_time("answered", at, at - asked, session=name)


def opened(session, capture):
    """Record the first interactive open of this notice, including its output baseline.  A
    watcher's alert gets none while a login keeps refusing that seat's runs: output after an
    open answers nothing there."""
    from . import watch    # here, not at the top: watch imports this module
    with session_lock(session) as session:
        previous = dict(last(session) or {})      # its own: an old notice is dated below
        if not previous or previous.get("opened_at") is not None:
            return                 # two quick opens must not erase progress between them
        if previous.get("watcher") is True and watch.login_refusing(session):
            return
        pane = capture()
        stamp = previous.get("time")
        if (not isinstance(stamp, (int, float)) or isinstance(stamp, bool)
                or not math.isfinite(stamp)):
            # Old notices had no timestamp. Migrate at the open, keeping the question
            # pending until output after this baseline proves the seat has moved on.
            previous["time"] = time.time()
        record(session, previous["kind"], previous["text"],
               **{k: v for k, v in previous.items() if k not in ("session", "kind", "text")},
               opened_at=max(time.time(), previous["time"]), opened_pane=pane)


ALSO = " Also: "      # between the questions a notice asks


def question_key(question):
    """A question's identity and date share a key; its stored words stay untouched."""
    return " ".join(question.split())


def questions(notice):
    """The questions a needs notice asks, in the order asked: its own, or the several a seat
    asked before its owner answered (`_said`)."""
    listed = notice.get("questions")
    if isinstance(listed, list) and listed and all(isinstance(q, str) for q in listed):
        return listed
    text = notice.get("text")
    return [text] if isinstance(text, str) else []


def typed_since(session, since):
    """The lines ak typed into that seat at `since` or after, by its typing receipts
    (`watch._send_line` writes one before each line): ak's own, never the owner's words it
    relays (`source` owner).  A question's answer is never one of them."""
    return [sent for sent in harness.entries(config.seat_file("input", session))
            if sent.get("source") != "owner" and isinstance(sent.get("at"), (int, float))
            and not isinstance(sent.get("at"), bool) and sent["at"] >= since]


def ak_prompt(session, said, notice):
    """The prompt is a line ak typed, rather than the owner's answer to that notice: one typed
    since its question -- a hand-back, a wait notice -- or the one that put the question to the
    seat, which carries its words and is typed before the question is recorded
    (`watch.ask_inbox`); heard before the record, it predates the question and answers nothing
    anyway (`resolved`).

    The window starts at the question on purpose: ak types only at a quiet prompt, so its line
    is heard before the seat can ask, and every other way of matching typing receipts to prompts
    met a new order of hooks or clocks in review.  A result queued into the conversation
    directly is no line typed: its receipt's `message_id`, not its words, tells it from the
    owner's identical prompt (`Harness.user_messages`).
    """
    since = (notice or {}).get("time")
    if not isinstance(since, (int, float)) or not said:
        return False
    # by its key: asked again in other spelling, a question keeps its first words (`_said`)
    asking = any(question_key(q).casefold() in question_key(said).casefold() for q in questions(notice))
    return any(sent.get("text") == said and "message_id" not in sent and (asking or sent["at"] >= since)
               for sent in typed_since(session, 0))


def answer_context(session, said):
    """The open questions this prompt may answer, read before its background look answers them.

    Read without the notice lock: a sender holds it while typing a prompt and waiting for
    this hook. Each question keeps its own last-asked date, or an older notice's timestamp.
    """
    from . import watch
    notice = last(session)
    if not watch.owner_question(notice) or ak_prompt(session, said, notice):
        return ""
    dated = notice.get("asked_at") or {}
    context = []
    for question in questions(notice):
        asked = dated.get(question_key(question), notice["time"])
        stamp = datetime.fromtimestamp(asked, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        context.append(f"Asked {stamp}:\n{question}")
    return "Questions you asked the owner that this prompt may answer:\n\n" + "\n\n".join(context)


def progress(session, capture, seat_harness):
    """Persist new output after an open; Discord and the row use the same resolved fact.

    Capture under the notice lock: output sampled before an open or a newer notify cannot
    resolve it. Empty captures and viewport resizing are not evidence of resumed work, and
    neither is output once ak has typed a line of its own into the seat since the open -- a
    hand-back, a wait's end: the seat's turn, not the owner's answer, which its harness's prompt
    hook then reports.  A line typed before the open is history, and so is one typed where no
    prompt hook reports anything: there this output is the only answer.
    Nor is any output the answer to the seat's own question where `seat_harness`, its harness
    (None for a seat ak has no record of), reports the owner's prompts or reads their messages:
    a seat asks with `ak notify needs` and works on, so its screen moves whether they answered,
    only looked or ak told it something, and their prompt (`answered`) or message
    (`answer_written`) is what answers it.
    """
    with session_lock(session) as session:
        previous = last(session)
        if not previous or previous.get("opened_at") is None:
            return
        plugin = harness.load(seat_harness) if seat_harness else None
        if (plugin and previous.get("watcher") is not True
                and (plugin.prompt_hook is not None or plugin.reads_messages)):
            return
        if any(isinstance(sent.get("harness"), str)
               and harness.load(sent["harness"]).prompt_hook is not None
               for sent in typed_since(session, previous["opened_at"])):
            return
        pane = capture()
        baseline = previous.get("opened_pane", "")
        if not pane or (baseline and (pane in baseline or pane.endswith(baseline))):
            return
        extra = {k: v for k, v in previous.items() if k not in ("session", "kind", "text")}
        if not baseline:
            extra["opened_pane"] = pane  # failed initial capture: establish a baseline first
        else:
            extra["last_progress_at"] = max(time.time(), math.nextafter(previous["opened_at"],
                                                                        math.inf))
        record(session, previous["kind"], previous["text"], **extra)
        if resolved(extra):
            waited(session, extra, extra["last_progress_at"])
            return True


def clear(session, *, notice=None, prefix=None, wait=True):
    """Retire a conversation's notice and the question it kept back for its turn's end, or
    retract only the watcher's matching alert. With `prefix`, retire only those questions,
    standing or kept back; every other question keeps its words and dates. A hook's
    `wait=False` leaves retirement for the next lock holder if this one is busy."""
    if prefix is not None and not wait:
        outbox().mkdir(parents=True, exist_ok=True)
        config._write_json(outbox() / f"{secrets.token_hex(16)}.clear",
                           {"session": session, "prefix": prefix})
    with session_lock(session, wait=wait) as session:
        if session is None:
            return
        if notice is None:
            from . import watch    # here, not at the top: watch imports this module
            if prefix is None:
                watch.seat_write(session, unasked=None)
            else:
                with watch.seat_lock(session):
                    data = watch.seat_read(session)
                    kept = watch.questions_kept(data.get("unasked"))
                    remaining = [q for q in kept if not q["text"].startswith(prefix)]
                    if remaining != kept:
                        watch._seat_put(session, data, {"unasked": watch._kept(remaining)})
        previous = dict(last(session, include_seen=True) or {})
        if not previous or previous.get("seen"):
            return
        if notice is not None and previous["text"] != notice:
            return
        if prefix is not None:
            remaining = [q for q in questions(previous) if not q.startswith(prefix)]
            if remaining == questions(previous):
                return
            if remaining:
                keys = {question_key(q) for q in remaining}
                previous.update(text=ALSO.join(remaining), questions=remaining)
                for field in ("asked_at", "question_times", "question_ids", "card_times"):
                    if field in previous:
                        previous[field] = {k: v for k, v in previous[field].items() if k in keys}
                record(session, previous["kind"], previous["text"],
                       **{k: v for k, v in previous.items() if k not in ("session", "kind", "text")})
                return
        # its episode ends here, as an answer's does, so a question asked before the next
        # tick gets a card of its own (`needs_transition`)
        card = _card_read(session)
        if not _queue_card_open(session, card):
            _retire(card)
            if card.get("word") == "needs you":
                _card_write(session, {**card, "answered_at": time.time()})
        record(session, previous["kind"], previous["text"],
               **{k: v for k, v in previous.items() if k not in ("session", "kind", "text", "seen")},
               seen=True)


def settled():
    """`ak notify settled`: the seat it runs in takes back every question it asks, standing or
    kept back for its turn's end, as the owner's stop ends them (`clear`); a watcher's alert
    is no question of the seat's, and with none asked it stays.  Only the seat's own word: a
    question over without the owner is the asker's to know."""
    from . import questions
    if worker_blocked("settled"):
        return 0
    name = config.current_session()
    if not name:
        raise config.Error("notify settled takes back the questions of the seat it runs in: "
                           "run it inside that seat")
    with session_lock(name) as name:
        taken = questions.pending(name)
        if taken:
            clear(name)
    for question in taken:
        print(f"{name}: took back {question}")
    if not taken:
        print(f"{name}: asks no question")
    return 0


def outbox():
    return config.STATE / "notification-outbox"


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def outbox_lock():
    """Session lock first, then this lock, for enqueue, retry and receipt updates alike."""
    config.ensure_dirs()
    outbox().mkdir(mode=0o700, exist_ok=True)
    _sync_dir(config.STATE)
    _sync_dir(config.HOME)
    _sync_dir(config.HOME.parent)
    with (outbox() / ".lock").open("a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def _write_event(event):
    """One atomic, fsynced card record never includes the webhook URL."""
    path = outbox() / f"{event['id']}.json"
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(event, fh)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)
        _sync_dir(outbox())
    finally:
        tmp.unlink(missing_ok=True)


def _read_event(event_id):
    try:
        return json.loads((outbox() / f"{event_id}.json").read_text())
    except FileNotFoundError:
        return None


def _attempt(event, *, session=None, after=None, log=print):
    """Return success only for a delivered, disabled, or durably retryable event."""
    if event["status"] in ("delivered", "disabled"):
        return 0
    testing = sink() is not None
    if bool(event.get("sink")) != testing:
        # A queued event outlives the environment that made it, so the destination it was
        # queued for is the only one it may ever reach: a test's event is dropped rather than
        # delivered to the owner once the marker is gone, and the owner's own -- including
        # every event queued before there was a marker at all, which is nobody's test -- waits
        # instead of being drained into a suite's sink or disabled by it.
        if event.get("sink"):
            diverted(f"event {event['id']} was queued under {SINK_ENV}; it is dropped, never "
                     "delivered to the configured webhook")
            event.update(status="disabled", error=f"queued under {SINK_ENV}", next_attempt=None)
            _write_event(event)
        else:
            print(f"notify: event {event['id']} was queued for the configured webhook; "
                  f"{SINK_ENV} is set, so it waits", file=sys.stderr)
        return 0
    try:
        url = webhook() or ""
    except config.Error:
        url = None

    def current():
        return _dropped(event, session, wait_only=True) is False

    # Even a failed lookup can outlive the wait that authorized it.
    guarded = event.get("wait_origin")
    if guarded and not current():
        return 0
    if url is None:
        event.update(status="blocked", error="cannot read the configured webhook", next_attempt=None)
        event.pop("webhook", None)
        _write_event(event)
        print("notify: cannot read the configured webhook; event retained", file=sys.stderr)
        return 1
    fingerprint = hashlib.sha256(url.encode()).hexdigest()
    if not url and event.get("webhook") and event["webhook"] != fingerprint:
        # A cron process may lack a caller's environment override. Missing configuration
        # there must not discard an event that was queued with a configured destination.
        event.update(status="blocked", webhook=fingerprint,
                     error="no webhook configured for queued event", next_attempt=None)
        _write_event(event)
    if event.get("webhook") == fingerprint:
        if event["status"] == "blocked":
            print(f"notify: event {event['id']} blocked ({event['error']}); fix the webhook configuration",
                  file=sys.stderr)
            return 1
        if time.time() < event["next_attempt"]:
            return 0
    delay = RETRY_BACKOFF[min(event["attempts"], len(RETRY_BACKOFF) - 1)]
    attempt = dict(status="pending", webhook=fingerprint, attempts=event["attempts"] + 1,
                   next_attempt=time.time() + delay)
    # A killed sender leaves a scheduled event, even if it dies inside urlopen.
    _write_event({**event, **attempt})
    # The wait can change during fsync. A skipped POST costs no attempt or backoff.
    dropped = _dropped(event, session, log, wait_only=True)
    if dropped is not False:
        if dropped is None:
            _write_event(event)
        return 0
    event.update(attempt)
    receipt = {}
    try:
        if guarded:
            _post(url, event["payload"], event["message"], receipt, current=current, report=testing)
            if not receipt:
                return 0
        else:
            post(event["payload"], [], event["message"], receipt)
        _finish_attempt(event, receipt, delay, session, after)
    finally:
        # A stalled log must not delay the receipt, nor a failed save hide the attempt.
        if line := receipt.get("diversion"):
            diverted(line)
    if line := receipt.get("diagnostic"):
        print(line, file=sys.stderr)
    if event["status"] == "pending":
        print(f"notify: event {event['id']} queued; retry after {event['next_attempt']:.0f}",
              file=sys.stderr)
    return 1 if event["status"] == "blocked" else 0


def _finish_attempt(event, receipt, delay, session, after):
    event["status"] = receipt["status"]
    paged_at = time.time() if event["status"] == "delivered" else None
    event["receipt"] = {k: receipt[k] for k in ("message_id", "webhook") if k in receipt}
    if receipt.get("error"):
        event["error"] = receipt["error"]
    else:
        event.pop("error", None)
    if event["status"] == "pending":
        event["next_attempt"] = time.time() + max(delay, receipt.get("retry_after", 0))
    else:
        event["next_attempt"] = None
    _write_event(event)
    if paged_at is not None:
        # Persist the receipt first (and defer past outbox_lock when asked) so a history lookup
        # waiting on a harness lock cannot leave a delivered event pending on disk.
        if after is not None:
            after(history.owner_time, "paged", paged_at, session=session)
        else:
            history.owner_time("paged", paged_at, session=session)


def _remember(event):
    """A late-delivered event's notice, which the outbound event alone carried."""
    session = event["session"]
    if not session:
        return
    source = event.get("source")
    record(session, event["kind"], event["text"], **event.get("receipt", {}),
           time=event["created_at"], source=source, watcher=_watcher_source(source))


def _remember_retry(event, session):
    """A late receipt never reopens an acknowledged menu row, and a card's never changes the
    session's notice: a card is the word's, and once out it is never edited."""
    if not session or str(event.get("source") or "").startswith("card:"):
        return
    previous = last(session, include_seen=True)
    if not previous or previous.get("time", 0) < event["created_at"]:
        _remember({**event, "session": session})


def _unsendable(event, session):
    """Why a queued event may no longer go out, or "".

    A retry is a card sent late, and the rules for sending hold for it too: nothing queued
    before the agentkit running now was installed, and nothing about a seat the owner has
    closed himself since.  A question that is over had its card retired then (`_retire`).
    """
    if event.get("created_at", 0) < installed_at():
        return "queued before the agentkit running now was installed"
    if session:
        from . import watch
        if watch.seat_closed_by_owner(session):
            return "its seat was closed by the owner"
    return ""


def _seat_read_strict(session):
    """The seat's live state, {} when missing, or None when null, malformed or unreadable."""
    try:
        data = config._load_json(config.seat_state_path(session), False)
        if not isinstance(data, dict):
            return None
        wait = data.get("wait")
        if wait is not None and not (
                isinstance(wait, dict) and isinstance(wait.get("on"), str) and wait["on"].strip()
                and isinstance(wait.get("at"), (int, float))
                and not isinstance(wait.get("at"), bool) and math.isfinite(wait["at"])):
            return None
        return data
    except FileNotFoundError:
        return {}
    except (OSError, OverflowError, config.Error):
        return None


def _wait_unsendable(event, session):
    """Why a wait event may no longer go out, "" if still its wait, or None if unreadable."""
    origin = event.get("wait_origin")
    if not origin or not session:
        return ""
    seat = _seat_read_strict(session)
    if seat is None:
        return None
    from . import watch
    return "" if watch.same_wait(seat.get("wait"), origin) else "its wait was cleared or replaced"


def _dropped(event, session, log=print, *, wait_only=False):
    """Whether a queued event may not go out now: True if dropped unsent, None if a wait event's
    seat cannot be read (leave pending), False to proceed."""
    if event["status"] in ("delivered", "disabled"):
        return False
    why = "" if wait_only else _unsendable(event, session)
    if not why:
        why = _wait_unsendable(event, session)
        if why is None:
            return None
    if why:
        event.update(status="disabled", error=why, next_attempt=None)
        _write_event(event)
        log(f"notification {event['id']} dropped unsent: {why}")
    return bool(why)


def _retryable(event):
    """Whether an outbox event is still due for `retry_pending`.

    A hold is released by a run ending, never by a retry; a page of what stands is retried by
    asking for it again (`page`).
    """
    return bool(event and event["status"] not in ("delivered", "disabled", "held")
                and (event["session"] or event.get("happened")))


def retry_pending(dry_run=False, log=print):
    """The existing watcher drains the outbox even when GitHub or the original seat is gone."""
    from . import watch
    for path in sorted(outbox().glob("*.json")):
        try:
            event = _read_event(path.stem)
            if not _retryable(event):
                continue
            if dry_run:
                log(f"would retry notification {event['id']} ({event['status']})")
                continue
            session = config.resolve_session(event["session"]) if event["session"] else None
            with (session_lock(session) if session else nullcontext(session) as session,
                  ExitStack() as after):
                # A sole SQLite question's card decision reads the database: off outbox_lock.
                # Whatever it raises is no decision: only this card waits, and only once the
                # rules dropping a late card have kept it.
                try:
                    answer = watch.session_state(session, card=True) if _sole_question(event) else None
                except Exception:
                    answer = None
                with outbox_lock():
                    event = _read_event(path.stem)
                    if not _retryable(event) or _dropped(event, session, log) is not False:
                        continue
                    asked = _asked(session, event, answer)
                    if asked is False or asked is None and (
                            session and event.get("episode") and event["kind"] == "needs"
                            and watch.session_state(session)["word"] != "needs you"):
                        continue    # no longer needing you (working, or a result awaiting delivery)
                    _attempt(event, session=session, after=after.callback, log=log)
                    _remember_retry(event, session)
        except (OSError, ValueError, config.Error) as exc:
            log(f"WARN notification {path.stem} could not be retried ({type(exc).__name__})")


def _card_read(session):
    # One episode lives in card-<session>.json, shared by notify and the watch tick.
    try:
        data = json.loads(config.card_path(session).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return data if isinstance(data, dict) else {}


def _card_write(session, data):
    path = config.card_path(session)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as fh:
        json.dump(data, fh)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(path)
    _sync_dir(config.STATE)


def install_stamp():
    """What install.sh's first run on this server stamped, or 0 where there is none."""
    try:
        return float((config.STATE / "installed-at").read_text())
    except (OSError, ValueError):
        return 0


def installed_at():
    """When the agentkit running now was put in place, or 0 where no install says so.

    install.sh stamps `installed-at` once, where there is none, and a landing stamps nothing, so
    the newest write among the modules counts too: a landing that keeps them (`versions.keep_times`)
    moves neither.  A home no install stamped -- a test's sandbox -- has no install to be older
    than.
    """
    stamp = install_stamp()
    return stamp and max(stamp, config.code_written() / 1e9)


def _last_input(session, seat):
    """When he last typed into the seat or opened it, or 0 where its server cannot say.

    Ask the seat's own server for the session's activity: every key a client sends it and every
    attach move it, and it stays when he leaves, as a client's own activity does not.  Neither
    the seat's output nor a line ak types (`send-keys`) moves it.
    """
    from . import orch
    rc, output = orch.tmux_out("display-message", "-p", "-t", f"={session}:",
                               "#{session_activity}", socket=orch.seat_socket(seat))
    try:
        return int(output.strip()) if not rc else 0
    except ValueError:
        return 0


def _card_key(episode):
    """The outbox id of an episode's one card."""
    return hashlib.sha256(json.dumps(["card", episode, sink() is not None]).encode()).hexdigest()


RETIRED_ERROR = "the question it asked is over"


def _retire(card):
    """A question's episode ends: its card, if Discord has not taken it yet, never goes out, and
    one it took stays as it went.  Called under the seat's lock, which a retry takes too, so a
    late card goes out only while its question stands.  An unsent card is looked up too:
    `_send_card` queues its event before it marks the card sent.  Returns its event where
    Discord actually took it, else {}."""
    if card.get("word") != "needs you":
        return {}
    with outbox_lock():
        event = _read_event(_card_key(card["episode"]))
        if event and event["status"] not in ("delivered", "disabled"):
            event.update(status="disabled", error=RETIRED_ERROR, next_attempt=None)
            _write_event(event)
    return event if event and event["status"] == "delivered" else {}


QUEUED_RULE = "asking.queued"
QUEUED_TITLE = "• Queued follow-up inputs"


def notice_question_ids(notice):
    """Unresolved native request ids on a needs notice, in the order asked."""
    notice = _normalize_notice(notice) if isinstance(notice, dict) and not resolved(notice) else None
    ids = notice.get("question_ids") if notice else None
    return list(dict.fromkeys(
        qid for q in questions(notice) if isinstance(qid := ids.get(question_key(q)), str) and qid
    )) if isinstance(ids, dict) else []


class _PendingIds(list):
    """Keep the record that supplied the ids. A later turn can reuse the same ids."""

    def __init__(self, ids, record):
        super().__init__(ids)
        self.record = record

    def single_from(self, session):
        """Which calls could supply a draw of fewer than these ids. Named for its first case,
        one drawn, under which delivered cards record it. Skips leave the ids kept for Stop."""
        from . import watch
        unasked = self.record.get("unasked")
        try:
            skipped = sorted(_skipped(config.session_record(session), unasked))
        except BlockingIOError:
            return None     # a writer may be changing the receipt
        except (OSError, ValueError, RecursionError, config.Error):
            skipped = None  # a damaged receipt must not hold back the first alert
        origins = [[q.get("native_turn", q.get("prompted_at")), q.get("at")]
                   for q in watch.questions_kept(unasked) if q["id"] in self]
        return {"ids": list(self), "origins": origins, "skipped": skipped}

    def identity(self, ids=None):
        """`[id, origin, at]` for each kept question matching `ids`, or [] if incomplete."""
        from . import watch
        wanted = set(self if ids is None else ids)
        if not wanted:
            return []
        seen = [item for q in watch.questions_kept(self.record.get("unasked"))
                if q["id"] in wanted
                and ((item := [q["id"], q.get("native_turn", q.get("prompted_at")), q.get("at")])[1] is not None
                     or item[2] is not None)]
        return seen if {item[0] for item in seen} == wanted else []


def _pending_question_ids(session):
    """Native ids of the questions the seat's record keeps, in the order asked."""
    from . import watch
    record = watch.seat_read(session)
    return _PendingIds(dict.fromkeys(
        qid for q in watch.questions_kept(record.get("unasked"))
        if isinstance(qid := q.get("id"), str) and qid), record)


def _skipped(record, unasked):
    from .harness import _plugins, strictly
    with strictly():
        return {qid for plugin in _plugins("skipped")
                for qid in plugin.skipped(record, unasked, blocking=False)}


def _queue_asked(session, event, *, retry=True):
    """Does the seat or its unresolved Stop notice still ask one of the queue's ids?
    Skipped ids stay kept for Stop, so only retries consult the launch receipt.
    Return None for other events. An unreadable file raises config.Error so a later read decides."""
    if (event["status"] not in ("pending", "blocked") or event.get("question_rule") != QUEUED_RULE
            or not event.get("question_ids")):
        return None
    from . import watch
    seat = config._read_json(config.seat_state_path(session))     # read whole (`watch.seat_read`)
    unasked = seat.get("unasked") if isinstance(seat, dict) else None
    notice = config._read_json(config.notify_path(session), shared=True)
    ids = set(event["question_ids"])
    if ids.intersection(notice_question_ids(notice)):
        return True
    kept = watch.questions_kept(unasked)
    ids.intersection_update(q["id"] for q in kept if isinstance(q["id"], str))
    if retry and ids and (record := config.session_record(session)):
        try:
            ids.difference_update(_skipped(record, unasked))
        except (OSError, ValueError, RecursionError) as exc:
            raise config.Error(str(exc)) from exc
    return bool(ids)


def _asked(session, event, answer):
    """Does what an event asks still stand, read under `outbox_lock` before it goes out late?
    A sole legacy SQLite question (`sole_question`) while the card decision `answer`, read off
    that lock, names that sole question too: not where it names another or none was read.
    Native forms (`form_ids`) while their conversation's list holds one: not while none is
    published, and OSError where it cannot be read, so a later retry reads it again.
    A queue's as `_queue_asked` reads it."""
    if sole := _sole_question(event):
        return _sole_question(answer) == sole
    if not event.get("form_ids"):
        return _queue_asked(session, event)
    seat = conversation_of(session)
    return any(isinstance(form, dict) and form.get("id") in event["form_ids"]
               for form in (seat and seat[0].forms(*seat[1:])) or ())


def _queue_settled(card):
    return isinstance(ep := card.get("episode"), str) and bool(ep) and card.get("settled_episode") == ep


def _queue_event_ids(card, statuses):
    if card.get("word") != "needs you" or not isinstance(card.get("episode"), str) or not card["episode"] or _queue_settled(card):
        return []
    event = _read_event(_card_key(card["episode"]))
    ids = event.get("question_ids") if isinstance(event, dict) else None
    return ([q for q in ids if isinstance(q, str) and q]
            if isinstance(ids, list) and event.get("kind") == "needs"
            and event.get("status") in statuses and event.get("question_rule") == QUEUED_RULE else [])


def _queue_card_open(session, card, *, notice=None):
    """Whether `card` holds a confirmed queue event with an id still in `unasked` or `notice`."""
    ids = _queue_event_ids(card, ("pending", "blocked", "delivered"))
    return bool(ids) and not set(ids).isdisjoint([*_pending_question_ids(session), *notice_question_ids(notice)])


def _queue_notice_open(session, card):
    """Whether `card` holds a pending/blocked confirmed queue event whose native ids still stand on
    the Stop notice; raises config.Error on an unreadable notice so transition defers retirement."""
    ids = _queue_event_ids(card, ("pending", "blocked"))
    if not ids:
        return False
    notice = config._read_json(config.notify_path(session), shared=True)
    return not set(ids).isdisjoint(notice_question_ids(notice))


# Keep each kind of delivery separately.
DELIVERED = {"current_question": "delivered_question", "current_form": "delivered_form",
             "single_from": "delivered_single_from"}


def _covered(current, delivered):
    """Match exactly, except a group of forms covers any left open and old partial draws ignore `drawn`."""
    if isinstance(delivered, list) and delivered and isinstance(delivered[0], list):
        pairs = current if isinstance(current[0], list) else [current]
        return all(pair in delivered for pair in pairs)
    if isinstance(current, dict) and isinstance(delivered, dict):
        return current == {k: v for k, v in delivered.items() if k != "drawn"}
    return current == delivered


def _carry_card(session, card):
    """Retire `card` and return the fields that survive into the next episode."""
    carried = {"completed": card["completed"]} if card.get("completed") else {}
    went = {} if _queue_settled(card) else _retire(card)
    seen = [q for ids in (card.get("delivered_question_ids"), went.get("question_ids")) if isinstance(ids, list)
            for q in ids if isinstance(q, str) and q]
    if seen:
        open_ids = {*_pending_question_ids(session), *notice_question_ids(last(session))}
        if kept := list(dict.fromkeys(q for q in seen if q in open_ids)):
            carried["delivered_question_ids"] = kept
    if isinstance(terminal := card.get("terminal_queue"), list):
        if kept := [item for item in _pending_question_ids(session).identity() if item in terminal]:
            carried["terminal_queue"] = kept
    for current, delivered in DELIVERED.items():
        if question := went.get(current) or card.get(delivered):
            carried[delivered] = question
    # A forwarded skip can go unrecorded while the receipt is unreadable.
    if (single := carried.get("delivered_single_from")) and (
            single.get("skipped") is None or single.get("ids") != _pending_question_ids(session)):
        del carried["delivered_single_from"]
    elif isinstance(single, dict) and "drawn" in single:
        carried["delivered_single_from"] = {k: v for k, v in single.items() if k != "drawn"}
    # A partial delivery supersedes a group, but a sole receipt stands while its id is still confirmed.
    if (ids := went.get("form_ids")) and not went.get("current_form"):
        prior = carried.get("delivered_form")
        if prior and (isinstance(prior[0], list) or prior[0] not in ids):
            del carried["delivered_form"]
    return carried


def _visible_queued(captured, evidence):
    """Exact queued Codex question count proven by the matched control, or None."""
    from . import watch
    if match := re.match(r"^\? (\d+) questions?(?:\b|$)", evidence):
        return int(match.group(1)) or None
    if not evidence.startswith("enter"):
        return None
    raws = [line.rstrip() for line in captured.splitlines() if watch.strip_sgr(line).strip()]
    # A single question leads back to the main prompt and at most forward to queued
    # messages. A shortcut alone with an ellipsis could lead to another question.
    tail = watch.strip_sgr(" ".join(raws[-2:]))
    back, _, forward = tail.rpartition("shift+→")[2].partition("shift+←")
    if back.startswith(" main") and (not forward or forward.startswith(" queued")):
        return 1
    styled = "\x1b[" in captured
    dims = watch.dim_rows(raws) if styled else ()
    i = len(raws) - 1
    while i > 0 and watch.strip_sgr(raws[i - 1]).startswith("  "):
        i -= 1
    # A narrow pane wraps the queue title onto 2-space continuation rows before progress.
    if i > 0 and QUEUED_TITLE.startswith(head := watch.strip_sgr(raws[i - 1]).rstrip()):
        rest, k = QUEUED_TITLE[len(head):].lstrip(" "), i
        while rest and k < len(raws):
            part = watch.strip_sgr(raws[k]).rstrip()
            if not part.startswith("  ") or not rest.startswith(part[2:]):
                break
            rest, k = rest[len(part) - 2:].lstrip(" "), k + 1
        if not rest:
            i = k
    for j in range(i, len(raws)):
        plain = watch.strip_sgr(raws[j]).rstrip()
        if plain.startswith(("  └ ", "  ↳ ", "    ")):
            continue
        if ((not styled or dims[j])
                and (m := re.match(r"^  (\d+) of (\d+)(?: · \d+s)?$", plain))
                and 1 <= int(m[1]) <= int(m[2]) >= 2):
            return int(m[2])
        break
    return None


def _confirmed_question_ids(session, answer, *, recheck=False):
    """Return ids to record and ids whose prior delivery would cover the whole card, or None
    where `recheck` cannot confirm the queue (`_launch_queue`)."""
    source = answer.get("question_source")
    if source == "chat":
        ids = list(answer.get("question_ids") or ())
        notice = last(session)
        by_key = notice.get("question_ids") if isinstance((notice or {}).get("question_ids"), dict) else {}
        all_ids = [by_key.get(question_key(q)) for q in questions(notice)] if notice else []
        complete = (all_ids and all(isinstance(q, str) and q for q in all_ids)
                    and set(all_ids) <= set(ids))
        return ids, ids if complete else []
    if source == "clipped" and answer.get("question_rule") == QUEUED_RULE:
        ids = [qid for qid in dict.fromkeys(answer.get("question_ids") or ())
               if isinstance(qid, str) and qid]
        if recheck and ids and (identity := _pending_question_ids(session).identity(ids)):
            answer["terminal_queue"] = identity
        return ids, ids
    queue = _launch_queue(session, answer, recheck=recheck)
    return queue and queue[:2]


def _launch_queue(session, answer, *, before_capture=None, recheck=False):
    """(ids to record, pending ids, questions drawn) of the queue on the decided seat's launch pane.

    Confirm live queued controls there without holding a seat lock over tmux, requiring
    identical pending ids before and after the capture.  With `recheck`, return None unless a
    fresh capture still draws queued controls (and, for prior ids, on the launch pane with an id
    still pending); without ids or a launch pane, an unconfirmed recheck confirms controls only.
    """
    seat_harness, decided_seat = answer.get("question_harness"), answer.get("question_seat")
    if answer.get("question_source") != "screen" or answer.get("question_rule") != QUEUED_RULE:
        return [], [], 0
    unconfirmed = None if recheck else ([], [], 0)
    if not seat_harness or not isinstance(decided_seat, dict):
        return unconfirmed
    from . import orch, watch
    before = _pending_question_ids(session)
    if before and before_capture:
        before_capture(before.record)
    prior = set(answer.get("question_ids") or ()) if recheck else set()
    if prior and prior.isdisjoint(before):
        return None
    pane = orch.launch_pane(session, orch.seat_socket(decided_seat)) if before or recheck else None
    target = ({**decided_seat, "name": session, "pane": pane} if pane
              else {**decided_seat, "name": session} if recheck and not prior else None)
    single = before.single_from(session) if recheck and len(before) > 1 else None
    captured = watch.pane_text(target) if target else ""
    if not watch.strip_sgr(captured or "").strip():
        return unconfirmed
    try:
        state, rule, evidence = watch.screen_state(seat_harness, captured)
    except config.Error:
        return unconfirmed
    if (state, rule) != ("asking", QUEUED_RULE):
        return unconfirmed
    if not pane or not before:
        return [], [], 0
    after = _pending_question_ids(session)
    if prior and prior.isdisjoint(after):
        return None
    if after != before:
        return [], [], 0
    visible = _visible_queued(captured, evidence)
    if not visible or visible > len(before):
        return [], [], 0
    if recheck and visible < len(before):
        # A skip during capture could put the next question's receipt on the old draw.
        if not single or single != after.single_from(session):
            return None
        answer["single_from"] = single
    elif recheck and visible == len(before) and (identity := before.identity()) and identity == after.identity():
        answer["terminal_queue"] = identity
    # A smaller queue could be any subset. Never bind its delivery to a particular id.
    before = list(before)
    return (before if visible == len(before) else []), before, visible


def _form_ids(answer):
    """Ids of the native forms a hook decision confirmed; other decisions name their `question_source`."""
    return [] if "question_source" in answer else answer.get("question_ids") or []


def _sole_question(data):
    """[db, conversation, call_id] for a sole running legacy SQLite question, else None."""
    if not isinstance(data, dict) or "question_source" in data:
        return None
    sole = data.get("sole_question")
    return (sole if isinstance(sole, list) and len(sole) == 3
            and all(isinstance(part, str) and part for part in sole) else None)


def _question_at(data):
    """Finite timestamp from `current_question[1]`, or None."""
    current = data.get("current_question") if isinstance(data, dict) else None
    when = current[1] if isinstance(current, list) and len(current) == 2 else None
    return (when if isinstance(when, (int, float)) and not isinstance(when, bool)
            and math.isfinite(when) else None)


def _replaced(session, card, answer, *, pending_sole=True):
    """Do the forms, sole legacy SQLite question or queue asking now share no question with
    those `card` was queued for?

    Forms count by the ids their event recorded (`form_ids`), whatever became of it: a card not
    out yet goes out only while one of them is asked (`_asked`), and one retired or dropped
    while the card kept pointing at it, or an enqueue cut short before the card was marked
    sent, must not hold back the next forms' own.
    A sole legacy SQLite question (`sole_question`) gives way only to a different sole native
    call id on the same database and conversation: unconditionally once delivered, and during
    a normal card poll (`pending_sole`) for a question begun in the current installation
    (`current_question[1] >= installed_at()`) when the previous event is pending, blocked or
    already disabled for its episode ending.
    A sent queue's delivery says it came from one by its rule: a Stop notice may hold the same ids.
    One not out yet gives way only once none of its ids is asked (`_queue_asked`).
    The pane is read only where the kept ids leave none of the delivered ones.
    """
    event = _read_event(_card_key(card["episode"])) or {}
    if event.get("form_ids") and (forms := _form_ids(answer)):
        return set(event["form_ids"]).isdisjoint(forms)
    if (prev := _sole_question(event)) and (cur := _sole_question(answer)):
        if prev[:2] != cur[:2] or prev[2] == cur[2]:
            return False
        status = event.get("status")
        if status == "delivered":
            return True
        if pending_sole and (
                status in ("pending", "blocked")
                or status == "disabled" and event.get("error") == RETIRED_ERROR):
            when = _question_at(answer)
            return when is not None and when >= installed_at()
        return False
    if (not card.get("sent") or not answer.get("question_rule") == event.get("question_rule") == QUEUED_RULE
            or event["status"] != "delivered" and _queue_asked(session, event, retry=False) is not False):
        return False
    delivered = set(event["question_ids"])
    ids = (_confirmed_question_ids(session, answer)[0]
           if delivered.isdisjoint(_pending_question_ids(session)) else [])
    return bool(ids) and delivered.isdisjoint(ids)


def _send_card(session, kind, card, answer, completion=None, *, hold=False, recheck=False):
    """Queue once under the session lock; the outbox owns any further attempts.  A done
    covers `completion`.  With `recheck`, a first needs waits while its queue cannot be confirmed."""
    key = _card_key(card["episode"])
    asking = kind == "needs" and _read_event(key) is None
    # A crash can leave an event queued before the card is marked sent. Never delay its retry.
    if asking and hold:
        return 0
    previous = last(session, include_seen=True)
    text = answer["reason"]
    # the seat's word shows its notice on one line; the card carries the notice as written
    if previous and " ".join(str(previous["text"]).split()) == text:
        text = previous["text"]
    payload = card_payload(kind, session)
    # Confirm native request ids only when a fresh needs event will be written, off outbox_lock.
    answer = {k: v for k, v in answer.items() if k != "terminal_queue"}
    confirmed = _confirmed_question_ids(session, answer, recheck=recheck) if asking else ([], [])
    if confirmed is None:
        return 0
    question_ids, candidates = confirmed
    terminal_queue = answer.get("terminal_queue") if asking and recheck and question_ids else None
    delivered = card.get("delivered_question_ids")
    # A current question Discord already took (`_carry_card`), found again after a gap, is no news.
    if (candidates and isinstance(delivered, list)
            and set(candidates) <= {qid for qid in delivered if isinstance(qid, str) and qid}
            or asking and any(answer.get(current) and _covered(answer[current], card.get(field))
                              for current, field in DELIVERED.items())):
        return 0
    with ExitStack() as after, outbox_lock():
        event = _read_event(key)
        fresh = event is None
        if fresh:
            event = {"id": key, "source": "card:" + card["episode"], "episode": card["episode"],
                     "session": session, "kind": kind, "text": text, "files": [],
                     "payload": payload, "message": f"{TITLES[kind]} · {session}: {text}",
                     "created_at": time.time(), "sink": sink() is not None,
                     "status": "pending", "attempts": 0, "next_attempt": 0}
            if kind == "done" and completion:
                event["completion"] = completion
            if question_ids:
                event["question_ids"] = question_ids
                if "question_rule" in answer:       # confirmed on screen, not in the chat
                    event["question_rule"] = answer["question_rule"]
            if forms := _form_ids(answer):     # apart: `question_ids` drive a queue's retries
                event["form_ids"] = forms
            if sole := _sole_question(answer):
                event["sole_question"] = sole
            for field in ("wait_origin", *DELIVERED):
                if field in answer:
                    event[field] = answer[field]
            _write_event(event)
        card["sent"] = True
        if kind == "done" and event.get("completion"):
            card["completed"] = event["completion"]
        _card_write(session, card)
        if fresh and event.get("wait_origin"):
            if _dropped(event, session, wait_only=True) is not False:
                return 0
            terminal_notice(session, event["message"],
                            current=lambda: _wait_unsendable(event, session) == "")
            if _dropped(event, session, wait_only=True) is not False:
                return 0
        elif fresh:
            prior = card.get("terminal_queue")
            if not (terminal_queue and isinstance(prior, list) and all(item in prior for item in terminal_queue)):
                if terminal_notice(session, event["message"]) is True and terminal_queue:
                    card["terminal_queue"] = terminal_queue
                    with suppress(OSError):
                        _card_write(session, card)
        elif _dropped(event, session) is not False or _asked(session, event, answer) is False:
            return 0
        return _attempt(event, session=session, after=after.callback)


def page(key, about, text, line=None, owed=False, mention=True, happened=False):
    """Page the owner about no seat, once per `key` however often it is asked: the outbox
    keeps the event, so no later tick or restart queues it again. One the webhook did not
    take is tried again on a card's schedule and rules only when asked again, so a caller
    asking while the page is still due never has it sent once it is not: 0 once it is out
    or never will be, 1 while it waits to be asked again.  An install since it was queued
    drops it unless the caller says it is `owed` still.  One of what `happened`, which no
    caller asks for again, is retried as a card is (`retry_pending`).
    It reads as a seat's question does, `about` standing where the seat's name would, or as
    `line` where given, pinging the owner if `mention`."""
    payload = card_payload("needs", about, line, mention)
    key = _page_id(key)
    with ExitStack() as after, outbox_lock():
        event = _read_event(key)
        if event is None:
            event = {"id": key, "session": None, "kind": "needs", "text": text,
                     "payload": payload, "message": text, "created_at": time.time(),
                     "sink": sink() is not None, "status": "pending", "attempts": 0,
                     "next_attempt": 0, "happened": happened}
            _write_event(event)
        elif event["status"] not in ("delivered", "disabled"):
            if not owed and _dropped(event, None):
                return 0
            event.update(text=text, payload=payload, message=text)     # what is true now, until out
        _attempt(event, after=after.callback)
        return 0 if event["status"] in ("delivered", "disabled") else 1


def paged(key):
    """Whether the page asked for under `key` is out."""
    event = _read_event(_page_id(key))
    return bool(event) and event["status"] == "delivered"


def _page_id(key):
    """The outbox id of the page asked for under `key`."""
    return hashlib.sha256(json.dumps(["page", key, sink() is not None]).encode()).hexdigest()


def _history(card):
    """Did that episode begin before the agentkit running now was installed?

    Then it is history: an upgrade finds every word already standing, and none of them is
    news, whether the tick that reads it is the first to or had opened it and not sent yet.
    """
    return card.get("began", card.get("since", 0)) < installed_at()


def _went_at(name):
    """When a seat nobody is in went, at the latest, or inf where nothing says.

    Its record's `exited_since` is when the first tick saw its pane dead, and it stays when
    tmux loses the pane as well.  Without one there is only the last time it was seen alive,
    which a live seat's record renews every SEEN_EVERY at the next tick after: it went
    within two of those.
    """
    from . import orch
    record = config.session_records().get(name) or {}
    for key, late in (("exited_since", 0), ("seen", 2 * orch.SEEN_EVERY)):
        stamp = record.get(key)
        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
            return stamp + late
    return math.inf


def _done_events(session):
    """Recorded completions of this seat, including its earlier names."""
    for path in outbox().glob("*.json"):
        try:
            event = json.loads(path.read_text())
            if (event.get("kind") == "done" and event.get("session")
                    and config.resolve_session(event["session"]) == session):
                yield event
        except (OSError, ValueError, AttributeError, TypeError, config.Error):
            continue


def _carded(session, completion):
    """The existing done receipt covering this work, if any.

    Recorded identities compare the checked work through later handbacks and renames.
    """
    return next((event for event in _done_events(session)
                 if event.get("completion") == completion), None)


def _update_displayed(card, answer, now, *, disjoint_only=False):
    """Update `card["displayed"]` from `answer`'s ids; a wholly new group starts `replaced_at`."""
    displayed = card.get("displayed") if isinstance(card.get("displayed"), dict) else {}
    ids = [current] if (current := answer.get("current_question")) else answer.get("question_ids")
    prior = displayed.get("ids")
    if not ids or ids == prior:
        return card
    disjoint = isinstance(prior, list) and bool(prior) and not any(q in prior for q in ids)
    if disjoint_only and not disjoint:
        return card
    return dict(card, displayed={**displayed, "ids": ids, **({"replaced_at": now} if disjoint else {})})


def observe_displayed(session, ids):
    """Record a published lone queue replacement on an existing unsent needs-you card."""
    if (os.environ.get("AK_RUN_ROLE") == "worker"
            or not (isinstance(ids, list) and len(ids) == 1 and isinstance(ids[0], str) and ids[0])):
        return
    from . import watch
    try:
        # Never drain deferred clears from a read/publish path: only update `displayed`.
        with _session_lock(session, wait=False, drain=False) as name:
            if not name:
                return
            pending = _pending_question_ids(name)
            live, card = pending.record, _card_read(name)
            if (live.get("closed_by_owner") or live.get("word") != "needs you"
                    or watch._lone_queue(live) != ids or pending != ids
                    or card.get("word") != "needs you" or card.get("sent")
                    or not (isinstance(card.get("episode"), str) and card["episode"])
                    or _read_event(_card_key(card["episode"])) is not None):
                return
            updated = _update_displayed(card, {"question_ids": ids}, time.time(), disjoint_only=True)
            if updated is not card:
                _card_write(name, updated)
    except (OSError, ValueError, TypeError, config.Error):
        return


def needs_transition(session, card, answer, now, seat=None, wait=CARD_WAIT, *, poll=True):
    """One amber card once needs you has stood `wait`, the owner has typed nothing into the seat
    for as long and, for a question, been out of it a minute or `READING` without a key, which
    stays `Needs you` for as long as the seat does.

    Never for an episode that is history, nor for a seat the owner closed himself -- `x`,
    `ak orch stop` or a pause script: its row says so and its number reopens it, and nobody
    in it is asking him anything.
    """
    declared = last(session, include_seen=True) or {}
    # A newer notice carries the answer to the one it replaced (`shaped`).
    answered_at = max(card.get("answered_at") or 0, declared.get("earlier_answer_at") or 0,
                      (declared.get("answered_at") or 0) if resolved(declared) else 0)
    standing = declared.get("kind") == "needs" and not resolved(declared)
    answered_after = answered_at > card["since"]
    answered_here = ((_queue_settled(card) and not standing) or answered_after) and not _queue_card_open(session, card, notice=declared)
    asked = standing and declared.get("watcher") is not True
    # A card that is out stays as it went: input there is him looking, at a dialog as at a
    # question the seat asked, and his answer or the word changing (`transition`) ends its
    # episode.
    previous = card
    if answered_here:
        carried = _carry_card(session, card)
        # The answer ends the needs you it answered, its card left as it went out: one still
        # read now came after it -- a dialog, or the seat waiting again -- and is an episode
        # of its own, though no tick saw the seat work in between.  Its minute counts from
        # now, no earlier than its current question: an older callback can still be
        # publishing. It began after the answer, which an upgrade since makes history, and
        # after a newer `ak notify` asking again, which is never history; a watcher's notice
        # is dated by the word.
        card = {"word": "needs you", "since": max(
                    now, declared.get("time", 0) if asked else 0), "began": max(
                    answered_at if answered_after else now, 0 if declared.get("source") else declared.get("time", 0)),
                "episode": secrets.token_hex(16), "sent": False, **carried}
    elif _replaced(session, card, answer, pending_sole=poll and wait > 0):
        # The old forms, sole question or queue were answered and others drawn between two looks:
        # an episode of its own from this look on, held below as any other is.
        card = {"word": "needs you", "since": now, "began": now,
                "episode": secrets.token_hex(16), "sent": False, **_carry_card(session, card)}
    elif card.get("sent"):
        return 0
    card = _update_displayed(card, answer, now)
    if card is not previous:
        _card_write(session, card)
    if answered_here:
        return 0
    # His keys hold back a card that is not out yet, and a client in the seat holds back a
    # question's for as long as he is there: a seat works on with its question standing, so a
    # glance at it must not answer it.  The minute counts from his last key, though he left
    # between two ticks, and from the first look that found him gone, as tmux keeps no time
    # he left: not the seat, or not the terminal he left open on it.  A login or a failure is
    # no question: he may be in the seat without seeing it.
    if seat is None:
        from . import orch
        seat = orch.find(session) or {}
    quiet = now - max(card["since"], _last_input(session, seat))
    present = bool(answer.get("question") and seat.get("attached") and quiet < READING)
    if bool(card.get("present")) != present:
        card.update(present=present, left=now)
        _card_write(session, card)
    if present or now - card.get("left", 0) < CARD_WAIT or quiet < wait:
        return 0
    from . import watch
    if _history(card) or watch.seat_closed_by_owner(session):
        return 0
    displayed = card.get("displayed") or {}
    hold = wait > 0 and (answer.get("unconfirmed")
                         or "replaced_at" in displayed and now - displayed["replaced_at"] < wait)
    # A screen can put its queue away between a look and this tick: no page for what is gone.
    return _send_card(session, "needs", card, answer, hold=hold, recheck=wait > 0)


def done_transition(session, card, answer, now, completion):
    """One completion when the state function says done.

    Never for an episode that is history, a seat the owner closed himself, or work already
    carded -- which latches this episode as sent, so the outbox is read once.  A done that
    covers none of the seat's verified work (`completion`: its plan holds only
    what runs delivered, or the seat has no creation stamp) cards nothing: its first pass ends
    the owner's intent.
    """
    from . import watch
    if card.get("sent") or _history(card) or watch.seat_closed_by_owner(session):
        return 0
    if not completion and card.get("closed") == "Done":
        return 0        # read already: its first pass is on record
    card["closed"] = "Done"
    if not completion:
        _intent(session, now)
        _card_write(session, card)
        return 0
    receipt = _carded(session, completion)
    if card.get("completed") == completion or receipt:
        card["sent"] = True
        card["completed"] = completion
        _card_write(session, card)
        return 0
    _intent(session, now)     # work the plan proved
    return _send_card(session, "done", card, answer, completion)


def transition(session, answer=None, now=None, dry_run=False, log=print, seat=None,
               began=None, wait=CARD_WAIT):
    """The command and tick share a session lock, the decision and the episode file.

    `began` is an explicit command's own moment: the episode it lands in, unless its card
    already went out, begins there, so `ak notify` is never history.  `wait` is how long the
    word and the owner's last key hold its card: a notice is asked on purpose and waits for
    neither.
    """
    if os.environ.get("AK_RUN_ROLE") == "worker" or dry_run:
        return 0
    # A legacy seat is another program's session: the tick never cards it, while an
    # explicit `ak notify --session` still may -- it names its subject on purpose.
    if seat is not None and seat.get("legacy"):
        return 0
    from . import watch, menu, orch
    try:
        with session_lock(session) as name:
            at = time.time() if now is None else now
            card = _card_read(name)
            records = menu.run_records()
            declared = last(name, include_seen=True)
            previous = watch.seat_read(name)
            # A screen may have observed an intervening episode since our last tick.
            if card and (previous.get("word_since") or 0) <= card.get("since", 0):
                previous = {"word": card["word"], "word_since": card["since"]}
            current = watch.session_state(name, now=time.time() if answer is not None else at,
                                          session=seat, records=records,
                                          previous=previous, card=True)
            # A newer notice or run can outrank the answer shaped read before this
            # lock. An unchanged word keeps its observed beginning, including the explicit
            # question's clock before shaped advances the hold.
            if answer is not None and answer["word"] == current["word"]:
                current["since"] = answer.get("since")
            elif answer is not None:
                began = None
            poll, answer = answer is None, current
            since = answer.get("since")
            since = since if isinstance(since, (int, float)) and math.isfinite(since) else at
            word = answer["word"]
            # An older command's clock cannot make input before the current question its
            # answer, or make that question history across an install.
            asked = (declared.get("time") if watch.owner_question(declared)
                     and not resolved(declared) else None)
            if word == "needs you" and isinstance(asked, (int, float)) and math.isfinite(asked):
                since = max(since, asked)
                if began is not None:
                    began = max(began, asked)
            # a done covers the seat's verified work now
            completion = _completion(name) if word == "done" else None
            # A needs you whose question still stands keeps its episode through a turn a run's
            # result opens, paused or not: the same question, asked again at that turn's stop, is
            # no news.
            kept = (card.get("word") == "needs you" and word in ("working", "paused")
                    and asked is not None)
            if (poll and not kept and card.get("word") == "needs you"
                    and word not in ("needs you", "done")
                    and not watch.seat_closed_by_owner(name)):
                kept = _queue_notice_open(name, card)
            if card.get("word") != word and not kept or (
                    word == "done" and completion and card.get("completed") and card.get("sent")
                    and card.get("completed") != completion):
                card = {"word": word, "since": since, "began": since,
                        "episode": secrets.token_hex(16), "sent": False,
                        **_carry_card(name, card)}
                if seat is not None and any(seat.get(key) for key in orch.CLOSED):
                    # a seat nobody is in began its word when it went, whichever tick reads it
                    card["began"] = min(since, _went_at(name))
                _card_write(name, card)
            if began is not None and not card.get("sent") and card.get("began") != began:
                card["began"] = began
                _card_write(name, card)
            if word == "needs you":
                return needs_transition(name, card, answer, at, seat, wait, poll=poll)
            if word == "done":
                return done_transition(name, card, answer, at, completion)
        return 0
    except (OSError, ValueError, config.Error) as exc:
        log(f"WARN card transition for {session} failed ({type(exc).__name__}); retry required")
        return 1


def tick_cards(dry_run=False, log=print):
    """Every session, including saved seats without a tmux pane, on every watch tick.

    A card whose session is neither a seat nor a saved record any more has nobody left to
    answer it: its open needs are closed the way an answered one is, and it goes.  One
    reading of the process table answers the whole pass.
    """
    from . import orch
    with orch.one_reading():
        seats = orch.listing(reconcile=False)
        for seat in seats:
            transition(seat["name"], seat=seat, dry_run=dry_run, log=log)
        if os.environ.get("AK_RUN_ROLE") == "worker" or dry_run:
            return
        known = {seat["name"] for seat in seats} | set(config.session_records())
        for name, _ in config.seat_files("card"):
            if name not in known and orch.seatless(name):
                forget_card(name, log)


def forget_card(name, log=lambda _: None):
    """Drop a gone session's card, retiring it where Discord has not taken it yet; what went
    out stays as it went.

    The notify lock stays: a writer may hold it or wait on it, and one that opened a new file in
    its place would wait for neither.  A card that is a link, a hard link or not this user's is
    not this seat's to read or remove, the way retention leaves it too.
    """
    path = config.card_path(name)
    if not retention.safe(path.parent.resolve() / path.name):
        return
    try:
        with session_lock(name) as session:
            if session != name:
                return        # an old name that leads to a renamed seat: its card is not this
            _retire(_card_read(name))
            config.card_path(name).unlink(missing_ok=True)
        log(f"closed the card of {name}: no seat holds it any more")
    except (OSError, ValueError, config.Error) as exc:
        log(f"WARN the card of {name} was not closed ({type(exc).__name__}); retry required")


def _completion(session):
    """Verified plan work, beside the work earlier Done cards covered: a receipt remembers its
    distinct outcomes after plan cleanup."""
    from . import plan
    created = (config.session_records().get(session) or {}).get("created")
    if created is None:
        return None

    def outcomes(value):
        if not isinstance(value, dict) or value.get("created") != created:
            return set()
        return {tuple(outcome) for outcome in value["outcomes"]}

    covered = outcomes(_card_read(session).get("completed"))
    for event in _done_events(session):
        covered.update(outcomes(event.get("completion")))
    work = set(plan.outcomes(session))
    if not work:
        return None
    return {"created": created, "outcomes": [list(outcome) for outcome in sorted(work | covered)]}


def asks_first(text):
    """Refuse a question whose "?" is not within its first ASK_CAP characters."""
    asked, mark, _ = " ".join(text.split()).partition("?")
    if not mark or len(asked) >= ASK_CAP:
        raise config.Error(f'put the question first, its "?" within {ASK_CAP} characters: '
                           "the status bar and the menu show a question's start; context "
                           "goes after it")


def keep_back(name, text, question_id=None):
    """Keep the seat's question back for its turn's end, after any it kept already, in the
    seat's record, which `ask_kept` asks once that turn has ended.  The seat's newer word ends its `ak wait` here as `shaped`
    does.  No notice lock is taken, so the stop hook keeps one without waiting on it."""
    from . import watch
    asks_first(text)
    return watch.keep(name, text, question_id=question_id)


def shaped(kind, text, paths=(), session=None, dry_run=False, event_id=None, wait_origin=None,
           ask_origin=None, *, before_publish=None, on_temp_write_error=None):
    """Record a line or a batch of validated (question, id) pairs, then evaluate the latch.

    A question the seat itself asks waits for its turn's end where `watch.keeps_back` says so:
    nothing is recorded here but the question, in the seat's record, which `ask_kept` turns
    into this notice when that turn has ended."""
    if worker_blocked(kind, dry_run):
        if before_publish is not None:
            before_publish()
        return 0
    if paths:
        raise config.Error("--file was removed: notification cards carry no attachments")
    name = config.resolve_session(session) if session else config.current_session()
    if dry_run:
        print(json.dumps(card_payload(kind, name), indent=2))
        terminal_notice(name, f"{TITLES[kind]} · {name or 'agentkit'}: {text}", dry_run=True)
        return 0
    if not name:
        raise config.Error("notify needs a session: use --session NAME")
    from . import orch, watch
    try:
        own = name == config.current_session()      # the seat's own word
        if kind == "needs" and own and event_id is None and watch.keeps_back(name):
            kept = (watch.keep_questions(name, text, ask_origin) if isinstance(text, list)
                    else keep_back(name, text))
            return 0 if kept else 1
        ids = None
        if isinstance(text, list):
            ids = {question_key(q): qid for q, qid in text}
            text = [q for q, _ in text]
        with session_lock(name) as name:
            _said(name, kind, text, event_id, question_ids=ids, wait_origin=wait_origin,
                  before_publish=before_publish, on_temp_write_error=on_temp_write_error)
            if event_id is None:
                # the seat's newer word ends its `ak wait`; a question it kept back waits for
                # its own turn's end, and is asked beside this one then (`ask_kept`)
                watch.seat_write(name, wait=None)
            # A command is the visible start of the episode. Decide from now's facts, waiting
            # for no earlier key, so the recorder's own question is not left waiting for the
            # three-minute watcher tick; the owner in the seat, or there within the minute,
            # still holds it. A repeated watcher event re-records nothing, but the latch is
            # still evaluated: the first attempt may have recorded without ever queueing the card.
            # A live seat on ak's own server publishes that word now, its record and bar moving
            # with the command; under this lock, so no rename between brings a retired name's
            # record back.  Any other seat, or a publish that failed, waits for the next look.
            stamp, answer = time.time(), None
            try:
                seat = orch.find(name)
                if (seat and orch.on_own_server(seat)
                        and not any(seat.get(key) for key in orch.CLOSED)):
                    answer = watch.announce_state(seat, now=stamp)
            except (config.Error, OSError, ValueError):
                pass
        answer = answer or watch.session_state(name, now=stamp)
        if answer["word"] == "needs you":
            since = answer.get("since")
            if not (isinstance(since, (int, float)) and math.isfinite(since)
                    and since <= stamp):
                answer["since"] = stamp
        # `ak notify` itself begins its episode at the command, however long the word it
        # lands on has stood; a watcher's own notice is dated by the word.
        return transition(name, answer=answer, now=stamp, wait=0,
                          began=stamp if event_id is None else None)
    except _PublishAborted:
        return 0
    except _BeforePublishError as exc:
        raise exc.__cause__
    except (OSError, ValueError, config.Error) as exc:
        print(f"notify: record could not be persisted ({type(exc).__name__}); retry required", file=sys.stderr)
        return 1


def _said(name, kind, text, event_id=None, at=None, said_at=None, question_times=None,
          question_ids=None, replaces=-math.inf, since=None, wait_origin=None, *,
          before_publish=None, on_temp_write_error=None):
    """Record what that session said, under its notice lock, which the caller holds; the
    notice it replaced, or None.  A watcher's repeated event re-records nothing, nor does its
    alert while the seat's own question stands unanswered.  A question -- `text` one, or the
    several a turn kept back -- is asked beside every one still standing unanswered, each once
    (asked again, it is dated anew), and the owner's one prompt after it answers them all
    (`answered`).  `at` dates it where it was said before now, never before those it is asked
    beside.  `said_at` is when the seat said what it kept back for its turn's end: the notice
    keeps the latest moment any question it asks was said (`answer_typed`).  Those standing
    said before `replaces` leave it to the first of `text`, dated theirs or `since` (`again`)."""
    from . import watch
    previous = last(name, include_seen=True)
    # Two waits started at the same instant share an event id even on different targets.
    if (event_id and previous and previous.get("source") == event_id
            and (wait_origin is None or watch.same_wait(wait_origin, previous.get("wait_origin")))):
        _run_before_publish(before_publish)
        return previous
    extra = {"source": event_id, "watcher": _watcher_source(event_id)}
    if extra["watcher"] and watch.owner_question(previous) and not resolved(previous):
        # The seat's own question outranks a watcher's alert: its owner is asked already, and
        # the seat's screen says what the alert would.  Taken in its place, the question was
        # lost once the alert was retracted, though nobody had answered it.
        _run_before_publish(before_publish)
        return previous
    if wait_origin is not None:
        extra["wait_origin"] = wait_origin
    fresh = []     # when this notice asks the owner each question it asks for the first time
    if kind == "needs":
        standing = (questions(previous) if watch.owner_question(previous)
                    and not resolved(previous) else [])
        if standing and at is not None:
            at = max(at, previous["time"])
        asked, seen = list(standing), {question_key(q) for q in standing}
        dated = dict(previous.get("asked_at") or {}) if standing else {}
        said_dates = dict(previous.get("question_times") or dated) if standing else {}
        ids = dict(previous.get("question_ids") or {}) if standing else {}
        card_dates = (dict(previous.get("card_times")
                           or {k: v for k, v in said_dates.items() if ids.get(k)}) if standing else {})
        undated = (previous or {}).get("time", math.inf)     # an old notice is said before none
        gone = {words for words in seen if said_dates.get(words, undated) < replaces}
        first = min((dated.get(words, undated) for words in gone), default=since)
        for words in gone:
            dated.pop(words, None), said_dates.pop(words, None), ids.pop(words, None), card_dates.pop(words, None)
        standing = [q for q in standing if question_key(q) not in gone]
        asked, seen = list(standing), seen - gone
        incoming_ids = {k for k, v in (question_ids or {}).items() if v}
        plain = {key.casefold(): key for q in reversed(standing)
                 if not ids.get(key := question_key(q)) and key not in incoming_ids}
        listed = [text] if isinstance(text, str) else text
        took = {} if first is None else {question_key(listed[0]): first}
        for question in listed:
            words = question_key(question)
            qid = (question_ids or {}).get(words) or None
            target = words if words in seen else (None if qid else plain.get(words.casefold()))
            if target is None:
                target = words
                seen.add(target)
                asked.append(question)
            dated[target] = took.get(target, took.get(words, time.time() if at is None else at))
            original = (question_times or {}).get(words, dated[target])
            cur_id = ids.get(target)
            if question_times is None or original > said_dates.get(target, -math.inf):
                said_dates[target] = original
            # Keep the native card's own ask time apart from plain repeats so late replies and
            # newer native cards are judged against the card while reopen cutoffs use said_dates.
            if qid:
                if not cur_id or question_times is None or original > card_dates.get(target, -math.inf):
                    card_dates[target], ids[target] = original, qid
                if plain.get(target.casefold()) == target:
                    plain.pop(target.casefold(), None)
            elif not cur_id:
                ids[target] = None
                plain.setdefault(target.casefold(), target)
        text = ALSO.join(asked)
        if len(asked) > 1:
            extra["questions"] = asked
        if not extra["watcher"]:
            fresh = [dated[question_key(q)] for q in asked[len(standing):]   # asked, if they stood
                     if not (gone and question_key(q) in took)]
            extra["asked_at"] = dated
            extra["question_times"] = said_dates
            extra["question_ids"] = ids
            if card_dates:
                extra["card_times"] = card_dates
        if said_at is not None:
            extra["said_at"] = max([said_at, *([spoken_at(previous)] if standing else [])])
    earlier = previous and previous.get("answered_at", previous.get("earlier_answer_at"))
    if earlier:
        # The answer ends its card's episode at the next tick; the newer notice carries it
        # there, in a field of its own: it answered only the one replaced.
        extra["earlier_answer_at"] = earlier
    if at is not None:
        extra["time"] = at
    record(name, kind, text, _before_publish=before_publish,
           _on_temp_write_error=on_temp_write_error, **extra)
    for moment in fresh:
        history.owner_time("asked", moment, session=name)
    return previous


def conversation_of(name, proof=None):
    """That seat's (harness plugin, record, checkout, conversation), or None where it has no
    record or its harness cannot say which conversation is its.  Given a list `proof`, the
    conversation its harness claims, the proof that it is the seat's not made, and each file
    that proof reads added to `proof` (`Harness.claim`)."""
    from . import orch
    record = config.session_records().get(name)
    if not record:
        return None
    plugin, cwd = orch.seat_plugin(record), record.get("cwd")
    try:
        if proof is None:
            return plugin, record, cwd, plugin.conversation(record, cwd)
        conversation, files = plugin.claim(record, cwd)
        proof.extend(files)
        return plugin, record, cwd, conversation
    except (OSError, ValueError) as exc:
        harness.unread(exc)
        return None


def left(record, harness, conversation):
    """That seat record's `left` with `conversation`, of `harness`, added last, beside the account
    and directory it was written under and the file its harness reads it from, where it names
    one: its harness reads it by those, and the record's own go on to name the seat's next ones.
    An entry kept without an account and directory, as /clear once kept its, takes the record's,
    the ones it was read under until now."""
    from . import orch
    then = {"account": record.get("account"), "cwd": record.get("cwd")}
    kept = orch.harness_plugin(harness).transcript(record, record.get("cwd"), conversation)
    return [*({**then, **was} for was in record.get("left", [])),
            {"harness": harness, "conversation": conversation, **then,
             **({"transcript": kept} if kept else {})}]


def conversations_of(name, proof=None):
    """Each conversation that seat had, oldest first, as `conversation_of` gives its current
    one with `proof`, which comes last once its harness names it (one may name none before its
    first prompt): before it, each one the seat left, as its record keeps them (`left`), and
    each once, where it was last: one resumed since it was left is still there.  No
    conversation where `conversation_of` gives no seat."""
    from . import orch
    seat = conversation_of(name, proof=proof)
    if seat is None:
        return []
    record = seat[1]
    # each read under the record as it was then: none of the current launch's evidence, which
    # names the conversation it is on now (a harness may read one through its launch's receipt)
    then = {key: value for key, value in record.items() if key not in harness.LAUNCH_KEYS}
    gone = [{**then, **was} for was in record.get("left", [])]
    every = [*((orch.harness_plugin(was["harness"]), was, was.get("cwd"), was["conversation"])
               for was in gone), *([seat] if seat[3] else [])]
    named = [(plugin.name, conversation) for plugin, _, _, conversation in every]
    return [one for at, one in enumerate(every) if named[at] not in named[at + 1:]]


def owner_said(name, seat=None):
    """When the owner wrote each of their messages in that seat's conversation, oldest first:
    `user_messages` leaves ak's own lines out; none where it cannot be read."""
    return [message["at"] for message in owner_messages(name, seat)]


def owner_messages(name, seat=None):
    """The owner's messages, including which questions a native reply answers: none where the
    record cannot be read (`harness.unread`)."""
    seat = seat or conversation_of(name)
    if seat is None or not seat[3]:
        return []
    plugin, record, cwd, conversation = seat
    try:
        return plugin.user_messages(record, cwd, conversation, seat=name)
    except (OSError, ValueError) as exc:
        harness.unread(exc)
        return []


def _intent(name, done_at):
    """Record the done on the finishing conversation. Across the conversations the done
    checker reads, the first owner message after the latest done starts this delivery.
    Each conversation must have an owner message by now or we may miss an earlier start.
    Even a done with an unknown start or unchanged work bounds the next delivery."""
    from . import menu, plan

    def key(seat):
        return f"{seat[0].name}:{seat[3]}"

    current = conversation_of(name)
    if current is None or not current[3]:
        return
    # The sample can change even under the seat lock. Losing the finishing conversation
    # costs us the start, but the done still belongs to it.
    receipt = key(current)
    asked = {key(seat): [at for at in owner_said(name, seat) if at <= done_at]
             for seat in conversations_of(name)}
    records = menu.run_records()
    merged = sorted(directory.name for directory, state in records
                    if state.get("merged") and transitions.launched_session(state) == name)
    # every line ticked, a fix run's too, as each done's `work` has been read
    ticked = plan.outcomes(name, runs=False)
    work = hashlib.sha256(json.dumps([ticked, merged]).encode()).hexdigest()
    began = None
    if receipt in asked and all(asked.values()):
        known = [history.last_done(conversation) for conversation in asked]
        if None in known:
            return
        last, since, then = max(known, key=lambda row: (row[0] is not None, row[0]))
        times = itertools.chain.from_iterable(asked.values())
        began = min((at for at in times if last is None or at > last), default=None)
        if work == then or (last is None and began < since):
            began = None
    # the runs the seat started for it, whose going live is the intent's
    runs = [] if began is None else [
        directory.name for directory, state in records
        if transitions.launched_session(state) == name
        and began <= (state.get("started_at") or 0) <= done_at]
    history.done(receipt, done_at, began, runs, work=work)


def ask_kept(name, ended=False, *, observed=None):
    """The turn that seat asked in has ended: the questions it kept back become its notice,
    as the command would have recorded them, dated at that end (`watch.turn_ended`).

    The caller holds `session_lock(name)`.  An ended prefix always goes first and alone.
    With `ended`, only questions marked ended can be asked.  A look can still ask the
    prefix it observed if writing the markers failed.  Another reader may have taken
    that prefix already, leaving only the next turn's questions.

    The tick's card pass sends the card.  One the owner skipped is dropped unasked
    (`questions.unskipped`), and where none is left no notice is made.
    """
    from . import questions, watch
    kept = watch.questions_kept(watch.seat_read(name).get("unasked"))
    if ended or kept and "ended" in kept[0]:
        kept = list(itertools.takewhile(lambda question: "ended" in question, kept))
    elif observed is not None:
        for i, question in enumerate(kept):
            if i == len(observed) or question != observed[i]:
                kept = kept[:i]
                break
    if not kept:
        return False
    asking = questions.unskipped(name, kept)
    if not asking:
        watch.kept_asked(name, kept)
        return False
    stamps = [question.get("ended") for question in asking]
    spoken = [question.get("at") for question in asking]
    before = again(asking)
    took = [q for q in asking if q.get("asked_again", -math.inf) < before]     # one takes their place
    active = [q for q in asking if q not in took]
    times, ids = {}, {}
    for q in active:
        key, qid = question_key(q["text"]), q.get("id") or None
        if (qid and (not ids.get(key) or q.get("at", math.inf) >= times.get(key, -math.inf))
                or not qid and not ids.get(key)):
            ids[key] = qid
            if "at" in q:
                times[key] = q["at"]
    _said(name, "needs", [q["text"] for q in active],
          at=None if None in stamps else max(stamps),
          said_at=None if None in spoken else max(spoken),
          question_times=times, question_ids=ids, replaces=before,
          since=min((q["at"] for q in took if "at" in q), default=None))
    watch.kept_asked(name, kept)
    return True


def check():
    """Prove the webhook is live without posting: Discord answers a GET with the hook object.

    0 on 200, 1 on anything else, and 2 -- via config.Error -- only when none is configured.
    """
    url = _secret(WEBHOOK_ENV, "discord_webhook")
    if not url:
        raise config.Error("--check: no webhook configured; put one in "
                           f"{config.SECRETS / 'discord_webhook'} or ${WEBHOOK_ENV}")
    if not url.startswith(("https://", "http://")):
        # exit 2 means "nothing configured"; a webhook that is configured but unusable is a
        # failed check like any other, and the caller has to tell those two apart
        print("notify: fail (the configured webhook is not an http(s) URL)", file=sys.stderr)
        return 1
    try:
        _check_url(url)
    except ValueError as exc:
        # Exception text can quote a malformed port or host slice that _scrub() does not match.
        print(f"notify: fail (no response: {type(exc).__name__})", file=sys.stderr)
        return 1
    from http.client import HTTPException
    import urllib.request
    try:
        # inside the try: Request() itself rejects a URL urlopen would never reach, and that is
        # a failed check like any other, not a traceback
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=15) as resp:
            code = resp.status
            resp.read()
    except urllib.error.HTTPError as exc:
        code = exc.code           # a 401/404 is the webhook answering: report the code, not a crash
    except (urllib.error.URLError, OSError, ValueError, HTTPException) as exc:
        # HTTPException/ValueError text can carry raw status bytes (with CRLF) or URL slices.
        detail = (type(exc).__name__ if isinstance(exc, (ValueError, HTTPException))
                  else _scrub(exc, url))
        print(f"notify: fail (no response: {detail})", file=sys.stderr)
        return 1
    print(f"notify: {'ok' if code == 200 else 'fail'} ({code})")
    return 0 if code == 200 else 1


def main(argv):
    if command_help.show("notify", argv):
        return 0
    if argv == ["--check"]:
        return check()
    if argv == ["settled"]:
        return settled()
    kind = argv[0] if argv[:1] == ["needs"] else None
    rest, session, dry_run, i = [], None, False, 1 if kind else 0
    while i < len(argv):
        arg = argv[i]
        if kind and arg == "--session":
            # for a caller that speaks for a seat it is not in: `ak watch` speaks for `inbox`
            if i + 1 >= len(argv):
                raise config.Error("--session needs a session name")
            session, i = argv[i + 1], i + 2
        elif kind and arg == "--dry-run":
            dry_run, i = True, i + 1
        elif kind and arg == "--file":
            raise config.Error("--file was removed: notification cards carry no attachments")
        else:
            rest.append(arg)
            i += 1
    if not kind or len(rest) != 1 or rest[0].startswith("-") or not rest[0].strip():
        raise config.Error(USAGE)
    if worker_blocked(kind, dry_run):
        return 0                          # before the question's shape: a worker asks nothing
    asks_first(rest[0])
    own = config.current_session()
    if own and (session is None or config.resolve_session(session) == own):
        from .stop import question_refused
        refused = question_refused(own)     # as its question prompt is
        if refused:
            raise config.Error(refused)
    return shaped(kind, rest[0].strip(), session=session, dry_run=dry_run)
