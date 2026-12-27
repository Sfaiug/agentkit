"""OpenCode: the session a seat's own OpenCode last took a prompt into, kept in its record and
in a receipt of that launch's own.

Everything else about this harness is data -- adapters/opencode.sh and adapters/opencode.toml.
Its TUI cannot be told the id of a session it has not opened yet, so a seat's conversation is
learned rather than issued: the plugin's prompt fact names the session it went into, and the
seat follows it there (`follow`) -- its first, or another the owner opened in the seat's screen
(`/new`, or one from its list).  Every launch also gets a receipt, a directory named in its
environment, and ak alone writes into it the id of the session that seat is in, as the launch
resumes it and as the seat follows a prompt: the session hooks/opencode-seat puts ak's title
on, and the one a seat whose record names none yet comes back to while no other seat's record
names it.  The receipt's token is kept in the seat's record, so it follows a rename, and no
other seat -- not one in the same directory -- reads or writes it.  Nothing here asks which
session of a directory is the latest.

OpenCode ends no session, and keeps each as rows of its database: gc ends a top-level one
nobody updated for 30 days with OpenCode's own delete, which takes its children along.

How MiMo is paid is learned from where OpenCode's own global config sends it: that outranks
whatever mode agentkit's config was given, and anything short of a plain token-plan URL is payg.

A worker turn's tokens by type are its session's totals, which history counts the growth of.
"""

import collections, contextlib, itertools, json, math, os, re, shutil, sqlite3, stat, subprocess, sys, tempfile, time, urllib.parse, uuid
from datetime import datetime, timezone
from pathlib import Path

from .. import config

RECEIPT_ENV = "AGENTKIT_OPENCODE_RECEIPT"
# The owner, 8 Dec 2026: "on the way back the main resumes its own original conversation".
# OpenCode 2.4.6 reopens it with the rulebook of the new launch.
REOPENS = True
SESSION = re.compile(r"ses_[0-9A-Za-z]+")     # OpenCode's own: `ses_` and its id, never a flag
PLAN_HOST = re.compile(r"token-plan[\w-]*\.xiaomimimo\.com")   # MiMo's token plan, per region


def path_for(record):
    token = record.get("opencode_launch")
    if isinstance(token, str) and re.fullmatch(r"[0-9a-f]{32}", token):
        return config.STATE / f"opencode-launch-{token}"
    return None


def _plain(path):
    """That receipt file's bytes; OSError, never a wait, where it is no plain file: what the
    plugin and ak replace whole cannot be a pipe or device a read would hang on."""
    with open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK)) as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError(f"{path}: not a plain file")
        return fh.read()


def _forms_bytes(path):
    """That forms.json's bytes, read once more where a read fails other than as missing: the
    plugin replaces the file whole, so one failure may be a moment's, and `_plain` never waits."""
    try:
        return _plain(path)
    except FileNotFoundError:
        raise
    except OSError:
        return _plain(path)


def conversation(record, cwd=None):
    """The session the seat followed to (`follow`), else the one its launch's receipt names
    while no other seat's record names it, or None where neither names one yet.  A receipt the
    seat plugin wrote before ak alone did may name a session `claim` refused, and no seat's
    claim counts a receipt: the seat's own record is found by the receipt's token."""
    from . import named_elsewhere, unread
    if isinstance(record.get("conversation"), str) and SESSION.fullmatch(record["conversation"]):
        return record["conversation"]
    path = path_for(record)
    try:
        sid = _plain(path / "session").decode("utf-8").strip() if path else ""
    except OSError as exc:
        unread(exc)
        return None
    if not SESSION.fullmatch(sid):
        return None
    records = config.session_records()
    name = next((name for name, kept in records.items() if path_for(kept) == path), None)
    return None if sid in named_elsewhere(records, name) else sid


def resumable(record, cwd, conversation):
    """The receipt or the record is the whole answer: the launcher never issues an OpenCode id."""
    return bool(conversation)


def reconcile(record):
    """Nothing to drop: a session the record names is one the seat's own OpenCode took a prompt
    into (`follow`)."""
    return {}


def follow(launched, payload, pid):
    """A prompt the seat's own OpenCode took into a top-level session moves the seat there
    (`claim`), whoever typed it, its first one too.  opencode.db says which, read as the prompt
    is reported: a subagent's session names the session that started it there, and is never
    followed.  OpenCode keeps every session in that one database, that session's file too.
    2.2.7's TUI runs its server, the plugin reporting the prompt in it, as a child of its own,
    `opencode serve --stdio`: a process whose command starts so, and which an OpenCode started
    straight, is counted from that OpenCode up, so a server started under the seat's own is a
    second, and moves nothing.  Any other OpenCode counts itself: a server whose parent is a
    tool's shell, and a TUI whose `--prompt` names that command.  Under 2.2.6, whose TUI runs
    the plugin itself, a server a tool execs in place of its shell is taken for 2.2.7's own: the
    process table holds nothing that tells the two apart.

    The session the seat is in then goes into its launch's receipt: whole, renamed over the last
    one, and only into the launch's own directory, which a seat stopped since has had removed.
    Only what `claim` left in the record goes there, never a session it refused, and again until
    the receipt names what the record does as it stands after the write: no lock waits on a
    hook that stalls, and a hook whose write lands checks the receipt again."""
    from .. import orch
    from . import claim, rows
    session = payload.get("session_id") if isinstance(payload, dict) else None
    if (isinstance(session, str) and SESSION.fullmatch(session)
            and payload.get("hook_event_name") == "UserPromptSubmit"
            and rows(database(), "SELECT 1 FROM session_v2 WHERE id = ? AND parent_id IS NULL",
                     session)):
        table, opencode = orch.processes() or {}, lambda words: orch.program(words) == "opencode"
        parent, words = table.get(pid, (pid, []))
        if opencode(words) and opencode(table.get(parent, (parent, []))[1]):
            command = words.index(orch.program(words, full=True)) + 1
            if words[command:command + 2] == ["serve", "--stdio"]:
                pid = parent
        claim(launched, "opencode", session, str(database()),
              lambda record, session: database(), pid, opencode)
        # A hook stalled in its write lands an older prompt's session late: by its rename, or
        # into the receipt itself, where another hook that opened the same `session.next` has
        # renamed it already.  Either way the hook that wrote looks again.
        while True:
            record = config.session_records().get(config.resolve_session(launched), {})
            path, current = path_for(record), record.get("conversation")
            if not (path and isinstance(current, str) and SESSION.fullmatch(current)):
                return
            receipt = path / "session"
            try:
                if receipt.is_file() and receipt.read_text(encoding="utf-8") == current:
                    return
                (path / "session.next").write_text(current, encoding="utf-8")
            except OSError:
                return      # the receipt says what it said before
            try:
                (path / "session.next").replace(receipt)
            except FileNotFoundError:
                pass        # another hook renamed it, perhaps after this one's write landed
            except OSError:
                return


def forget(record):
    """Remove that launch's receipt, moved aside first: a write the plugin has in flight then
    finds no directory to land in, and cannot leave one behind half removed."""
    path = path_for(record)
    if path:
        gone = path.with_name(f"{path.name}.gone")
        try:
            path.rename(gone)
        except OSError:
            return
        shutil.rmtree(gone, ignore_errors=True)


retire = forget   # the receipt is all a seat's launch keeps


_SWITCH_BAD = re.compile(r"[\s\ufeff\x00-\x1f\x7f]")
_SWITCH_MODEL = re.compile(r"[^/#]+/[^#]+(?:#.+)?")


def switchable(model, effort):
    """Whether the running TUI can move to `model` at `effort` by `/ak-model`: not where the
    id or effort is one `/ak-model` (hooks/opencode-seat) cannot parse, nor where the variant
    a launch would run -- the id's own `#variant`, else the effort -- is one a launch defines
    itself (adapters/opencode.sh `variants`), which OpenCode reads only as it starts.  An
    answer that cannot be read restarts too: a launch defines whatever it needs."""
    if (not isinstance(model, str) or not isinstance(effort, str) or not effort
            or _SWITCH_BAD.search(model) or _SWITCH_BAD.search(effort)
            or not _SWITCH_MODEL.fullmatch(model)):
        return False
    try:
        done = config.run_adapter([str(config.adapter("opencode")), "variants", model], 10,
                                  env=config.child_env())
        defined = {variant for provider in json.loads(done.stdout)["provider"].values()
                   for entry in provider["models"].values() for variant in entry["variants"]}
    except (config.Error, OSError, subprocess.TimeoutExpired, ValueError, TypeError,
            KeyError, AttributeError):
        return False
    return done.returncode == 0 and (model.partition("#")[2] or effort) not in defined


def launched(name, cwd, conversation):
    """A receipt of this launch's own, which keeps the seat's session (`follow`) for its plugin.

    A resumed session is in it from the start, so a seat that dies again before its next
    turn still comes back to it.  A resume opens on the session the seat is in, whichever
    names it, so its recorded id stays in place: a launch that replaces a live harness refuses
    itself on a record changed meanwhile (`watch.between_turns`).  A new session drops the
    one the record followed to (`follow`).  The receipt of the launch before stays until this
    one starts.
    """
    token = uuid.uuid4().hex
    path = path_for({"opencode_launch": token})
    path.mkdir(mode=0o700)
    if conversation:
        (path / "session").write_text(conversation, encoding="utf-8")
    config.update_session(name, opencode_launch=token, session_title=None, id_source=None,
                          **({} if conversation else {"conversation": None}))
    sync_title(name, {"opencode_launch": token})
    return {RECEIPT_ENV: str(path)}


def sync_title(name, record):
    """Ask this launch's plugin; only its read-back of this request confirms the title.

    OpenCode 2.0.14 stores owner and generated titles in the same field and emits the same
    event for both. There is deliberately no session_title hook: neither can rename a seat.
    """
    path = path_for(record)
    if not path:
        return False
    try:
        request = config._read_json(path / "title-request.json")
        if not isinstance(request, dict) or request.get("title") != name:
            request = {"title": name, "id": uuid.uuid4().hex}
            config._write_json(path / "title-request.json", request, prepare=False)
        applied = config._read_json(path / "title-applied.json")
        sid = conversation(record)
        return bool(sid and applied == {**request, "sessionID": sid})
    except (config.Error, OSError, ValueError):
        return False


def _urls(value):
    """Every endpoint a provider table names anywhere inside it: `baseURL`, and legacy `api`."""
    items = (value.items() if isinstance(value, dict)
             else enumerate(value) if isinstance(value, list) else ())
    for key, item in items:
        if key in ("baseURL", "api"):
            yield item
        else:
            yield from _urls(item)


def _dig(value, *keys):
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def mode(entry):
    """`subscription` where OpenCode sends this MiMo model to a token-plan host, `payg` wherever
    that is not certain, and None for a model of any other provider.

    The endpoint is what the tokens are paid from, so it outranks config.toml's `mode`: a config
    written while MiMo shipped as payg picks it as the plan it runs on, with no edit.  It is read
    from one place, the global `opencode.json` adapters/opencode.sh reads its key from, since the
    adapter launches OpenCode with project config off.  A plan is a plain `https://` token-plan
    URL there, native `providers.mimo.settings.baseURL` or legacy `provider.mimo.options.baseURL`,
    with no other endpoint under either table.  Anything that could send the model elsewhere
    unseen -- OPENCODE_CONFIG set, an `opencode.jsonc` merged over it, a file that is not plain
    JSON or cannot be read, a `{env:}` or `{file:}` substitution, another scheme or a port that
    is no number, a backslash, a user part or a character past ASCII (which OpenCode's own URL
    parser can read as another host than Python's does), a second endpoint -- is payg, which
    never spends money unasked.  OPENCODE_CONFIG_CONTENT is not among them: the adapter unsets
    it before every launch and passes only its own rulebook document, so an OpenCode seat's own
    never reaches a turn, and `ak run` from that seat's shell reads MiMo the way every other
    seat does.
    """
    if str(entry.get("model") or "").partition("/")[0] != "mimo":
        return None
    home = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    folder = Path(os.environ.get("OPENCODE_CONFIG_DIR") or Path(home, "opencode"))
    if os.environ.get("OPENCODE_CONFIG"):
        return "payg"
    try:
        if (folder / "opencode.jsonc").exists():
            return "payg"
        doc = json.loads((folder / "opencode.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "payg"
    url = (_dig(doc, "providers", "mimo", "settings", "baseURL")
           or _dig(doc, "provider", "mimo", "options", "baseURL"))
    urls = [*_urls(_dig(doc, "providers", "mimo")), *_urls(_dig(doc, "provider", "mimo"))]
    if (not isinstance(url, str) or not url.isascii() or "{" in url or "\\" in url
            or any(other != url for other in urls)):
        return "payg"
    try:
        parts = urllib.parse.urlsplit(url)
        parts.port                          # a port that is no number raises here
    except ValueError:
        return "payg"
    plan = (parts.scheme == "https" and "@" not in parts.netloc
            and PLAN_HOST.fullmatch(parts.hostname or ""))
    return "subscription" if plan else "payg"


def _norm(path):
    p = os.path.abspath(path)
    return Path("/" + p.lstrip("/"))


def _data_dir(env=None):
    env = os.environ if env is None else env
    base = env.get("XDG_DATA_HOME") or os.path.join(
        env["HOME"] if "HOME" in env else str(Path.home()), ".local", "share")
    return _norm(os.path.join(base, "opencode"))


def database(env=None):
    """opencode.db, which keeps every session: $OPENCODE_DB, a name under OpenCode's data folder
    or a path of its own, the way OpenCode resolves it (lexical join/resolve, collapsing `..`
    before following symlinks)."""
    env = os.environ if env is None else env
    return _norm(os.path.join(_data_dir(env), env.get("OPENCODE_DB", "opencode.db")))


# OpenCode 2.4 keeps an assistant row's parts as rows of `session_part`, its `content` left `[]`:
# read a row each by its message's rowid, an integer no two share, as bytes no bad UTF-8 can fail.
_PARTS = "LEFT JOIN session_part p ON p.message_id = m.id"
_SESSION_QUERY = ("m.rowid, m.type, m.time_created, m.data, CAST(p.data AS BLOB)",
                  "m.type IN ('user', 'assistant')", "m.seq, m.rowid, p.ordinal", _PARTS)
# One read: the turns as `said` reads them, a copy it cannot read passed over alike, and each
# compaction OpenCode placed and dated in integers, its data as bytes, so one Python cannot read
# is none and stops nothing.
_COMPACTED_QUERY = ("m.rowid, m.type, m.time_created, CASE m.type WHEN 'compaction'"
                    " THEN CAST(m.data AS BLOB) ELSE m.data END, CAST(p.data AS BLOB)",
                    "(m.type IN ('user', 'assistant') OR m.type = 'compaction' AND typeof(m.seq)"
                    " = 'integer' AND typeof(m.time_created) = 'integer')", *_SESSION_QUERY[2:])
# Narrow read for `card`: only the newest turn-advancing row, avoiding history scans and
# preventing a stale running tool part behind a later turn end, prompt, step or compaction.
_CARD_QUERY = (_SESSION_QUERY[0],
               "m.type = 'assistant' AND m.rowid = (SELECT m2.rowid FROM session_message m2"
               " WHERE m2.session_id = ?1 AND m2.type IN ('user', 'assistant', 'idle', 'compaction')"
               " ORDER BY m2.seq DESC, m2.rowid DESC LIMIT 1)",
               *_SESSION_QUERY[2:])
_SUBTREE = ("WITH RECURSIVE t(id) AS (SELECT id FROM session_v2 WHERE id = ? UNION SELECT s.id FROM session_v2 s"
            " JOIN t ON s.parent_id = t.id) SELECT s.id, s.parent_id, s.time_updated FROM session_v2 s JOIN t ON s.id IS t.id")
def _finite(v): return type(v) is int or (isinstance(v, float) and math.isfinite(v))
def _same_file(a, b):
    try: return a == b or os.path.samefile(a, b)
    except OSError:
        try: return a.resolve() == b.resolve()
        except (OSError, RuntimeError): return False
def _part_inactive(part):
    kind, state = part.get("type"), part.get("state")
    if not isinstance(kind, str) or not kind:
        return False
    if "status" in part and part.get("status") not in ("completed", "error"):
        return False
    if kind == "tool":
        return isinstance(state, dict) and state.get("status") in ("completed", "error")
    if "state" in part:
        return isinstance(state, dict) and ("status" not in state or state.get("status") in ("completed", "error"))
    return True


def _held(sql, opened=None):
    """`sql` as the store it is asked of can answer it, looked at in the transaction it is read in
    so neither sees a store changed after the other: one from before 2.4 has no `session_part`.
    When `opened` is given, record the canonical path SQLite itself opened for `main`."""
    def held(db):
        if opened is not None:
            try:
                listed = db.execute("PRAGMA database_list").fetchall()
            except (sqlite3.Error, UnicodeDecodeError):
                listed = ()
            opened.append(next((file for _, name, file in listed
                                if name == "main" and isinstance(file, str) and file), None))
        db.execute("BEGIN")
        kept = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'session_part'").fetchone()
        return sql if kept else sql.replace(_PARTS, "LEFT JOIN (SELECT NULL AS data, NULL AS ordinal) p ON 0")
    return held


def _query(conversation, columns, where, order, joins="", *, pick=False, source=False):
    """Read `columns` of `conversation`'s `session_message` rows from the readable database holding
    its copy updated last (`session_v2.time_updated`), among every `*.db` file in OpenCode's data
    folder and the one `$OPENCODE_DB` names, in one query per database so no delete splits lookup
    from read.  With `pick=True`, return that database's path (or None where none holds it);
    with `source=True`, return `(rows, path)` for the database that answered."""
    if not isinstance(conversation, str) or not SESSION.fullmatch(conversation):
        return (None, None) if source else None
    # A second login on OpenCode ("Build it", owner, 30 Nov 2026; "Obvisouly the account should
    # switch if another has usage remaining. This should happen as fast as possible.", 19 Nov
    # 2026; "All should work the same way with ak.", 26 Nov 2026) is a database of its own.
    # Measured on OpenCode 2.4.3, 1 Dec 2026, with a loopback provider and two API keys: a
    # process sends with its database's active login (two `--standalone` seats on two
    # `OPENCODE_DB` files each sent with their own at once); no flag, env var or config field
    # picks a login per process, and `opencode auth switch` changes it for every process on that
    # database; `opencode session export <id>` into `opencode session import` keeps the id so
    # `--session <id>` resumes it on that database's login (an existing id is refused with
    # "Session already exists", so a fresher copy goes in after `opencode session delete`).
    # Moving a seat therefore leaves copies of one session across databases while only the copy
    # the seat runs on moves on, and readers outside the seat do not have its `$OPENCODE_DB`.
    # Picking by `session_v2.time_updated` uses what OpenCode itself records rather than the
    # seat's recorded account, which names the new login before the seat runs there and would
    # couple readers to the adapter's database naming.
    from . import rows, unread
    named, extra, failed = database(), [], None
    plain = f"SELECT {columns} FROM session_message m {joins} WHERE m.session_id = ?1 AND {where} ORDER BY {order}"
    try:
        with os.scandir(_data_dir()) as entries:
            for entry in entries:
                if not entry.name.endswith(".db"):
                    continue
                try:
                    if not stat.S_ISREG(os.stat(entry.path).st_mode):
                        continue
                except FileNotFoundError:
                    continue
                except OSError:
                    pass
                extra.append(Path(entry.path))
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError as exc:
        try:
            unread(exc)
        except OSError as err:
            failed = err
    def read(path, sql):
        opened = [] if source else None
        found = rows(path, _held(sql, opened), conversation)
        return found, (opened[-1] if found is not None and opened else None)

    candidates = list(dict.fromkeys([named, *sorted(extra)]))
    if not pick and len(candidates) == 1 and failed is None:
        found, db = read(named, plain)
        return (found, db) if source else found
    joined = (f"SELECT s.time_updated, m.session_id, {columns} FROM session_v2 s"
              f" LEFT JOIN session_message m ON m.session_id = s.id AND {where} {joins}"
              f" WHERE s.id = ?1 ORDER BY {order}")
    best = None
    for path in candidates:
        if pick:
            updated, _ = _read_updated(path, conversation, columns, where, joins)
            if _finite(updated) and (best is None or updated > best[0]): best = (updated, path, None)
            continue
        try:
            found, db = read(path, joined)
        except OSError as exc:
            failed = failed or exc
            continue
        if found:
            updated = found[0][0]
            if _finite(updated) and (best is None or updated > best[0]):
                best = (updated, db, [row[2:] for row in found if row[1] is not None])
    if pick: return best[1] if best is not None else None
    if best is not None:
        return (best[2], best[1]) if source else best[2]
    try:
        found, db = read(named, plain)
    except OSError as exc:
        raise failed or exc
    if not found and failed is not None:
        raise failed
    return (found, db) if source else found


def _source(session):
    return _query(session, *_SESSION_QUERY, pick=True)


def transcript(record, cwd, conversation):
    path = _source(conversation)
    return str(path) if path else None


def opened(cwd, conversation, account=None):
    """Any login's database can supply the session to carry into this launch."""
    return _source(conversation) is not None


def _read_db(path, sql, *args, missing_ok=False, stream=False):
    """Read `sql` from SQLite file `path` read-only, decoding text as SQLite gives it."""
    try:
        if not stat.S_ISREG(os.stat(path).st_mode): return None, f"{path} is not a regular file"
        with contextlib.closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as db:
            cur = db.execute(sql(db) if callable(sql) else sql, args)
            if not stream: return cur.fetchall(), None
            first = cur.fetchone()
            for _ in cur: pass
            return (first[0] if first is not None else None), None
    except FileNotFoundError: return ([] if not stream else None, None) if missing_ok else (None, f"{path} not found")
    except (OSError, sqlite3.Error) as exc: return None, str(exc)
def _read_updated(path, session, columns=_SESSION_QUERY[0], where=_SESSION_QUERY[1], joins=_SESSION_QUERY[3]):
    return _read_db(path, _held(f"SELECT s.time_updated, m.session_id, {columns}, m.seq IS NULL FROM session_v2 s"
                    f" LEFT JOIN session_message m ON m.session_id = s.id AND {where} {joins} WHERE s.id = ?"), session, stream=True)
def _read_subtree(path, session, missing_ok=False):
    found, err = _read_db(path, _SUBTREE, session, missing_ok=missing_ok)
    if err is not None: return None, f"could not read {path.name}: {err}"
    bad = [v for sid, pid, _ in found for v in ((sid,) if pid is None else (sid, pid)) if not (isinstance(v, str) and SESSION.fullmatch(v))]
    return (None, f"invalid session id {bad[0]!r} in {path.name}") if bad else (found, None)
def _order_subtree(tree, root):
    children = {}
    for sid, pid, _ in tree:
        if sid != root: children.setdefault(pid, []).append(sid)
    ordered, parent_of, seen, queue = [], {}, {root}, [root]
    while queue:
        cur = queue.pop(0); ordered.append(cur)
        for child in sorted(children.get(cur, ())):
            if child not in seen: seen.add(child); parent_of[child] = cur; queue.append(child)
    return ordered, parent_of
def carry(session, binary, directory=None):
    """Carry `session` and those below it from the database `_query` reads it from into the launch
    database, without ever deleting a copy the source does not hold at least as new."""
    # Second OpenCode login ("Build it", owner, 30 Nov 2026; "Obvisouly the account should switch if another has usage
    # remaining. This should happen as fast as possible.", 19 Nov 2026; "All should work the same way with ak.", 26 Nov
    # 2026) keeps its own `opencode-<account>.db` (2.4.3 help/API, 2 Dec 2026: `opencode auth switch` sets one active
    # login per DB; no `run` flag or `OPENCODE_` var picks another per launch, so sessions are carried).  Measured on
    # OpenCode 2.4.3 in a sealed box, 1 and 2 Dec 2026: `session export <id>` writes one session (`info` with `parentID`
    # and messages, not children), exits 1 if absent, and records its start in the DB it opens (review, 2 Dec 2026:
    # waited 19 s under `BEGIN EXCLUSIVE`, then exited 0); `session import <file>` keeps id, creation and message times,
    # stamps `session_v2.time_updated` now, uses cwd/`--directory`, is atomic (14 killed 30000-message imports left
    # whole or none), exits 1 on missing parent, gone folder or partial export, and exits 0 ("Session already exists")
    # on a held id (API 409); `session delete <id>` deletes the session and all below it (no CLI/API deletes one alone),
    # exiting 1 if absent; `--session <id>` resumes from any folder even without children; host held 21 sessions on
    # 2 Dec 2026 with none below them, so one call per session is fast enough.  Direct SQLite copy was rejected (65
    # migrations by 2.4.3).  Seven attempts reviewed 1 and 2 Dec 2026 found: restoring a launch copy stamped it newer
    # than the newest; source snapshots left logins on disk and locks added failure paths; cutting export short under
    # lock failed valid carries; a separate pick differed from `_query`; post-import time checks and cleanups raced with
    # other writers; deleting an older copy lost a child whose only copy it was when a subtree read failed, missed a row
    # or was cut off; pre-carry stream events were lost before OpenCode started; searching all DBs for children hit
    # conflicting parent trees (cycles, failed parents, unreadable DBs) and reading ids as bytes broke UTF-16 DBs.
    # So we read two DBs alone (source `_query` picks and launch DB), carry the source's subtree via untimed OpenCode
    # calls, and delete the launch copy only when the source holds every session it takes at least as new right before.
    # Three limits stay: older copies are left in the other database (ak reads the newest), what OpenCode's export
    # leaves out (revert state, an unfinished answer's saved output) is not carried, and a carry that returns 1 ends
    # its launch (exit 1) before its turn or TUI starts; asked on 4 Dec 2026 whether to keep trying, the owner:
    # "Leave them".  The second login is live with no feature switch: agentkit is `users: none` and adding a second
    # subscription is the opt-in; asked the same day whether to build the switch offered on 30 Nov, the owner:
    # "Drop the switch".
    def fail(sid, why): print(f"opencode: could not carry {sid}: {why}", file=sys.stderr); return 1
    launch, src = database(), _source(session)
    if src is None or _same_file(src, launch): return 0
    tree, err = _read_subtree(src, session)
    if err is not None: return fail(session, err)
    if not any(sid == session for sid, _, _ in tree): return fail(session, f"session absent in {src.name}")
    ordered, parent_of = _order_subtree(tree, session)
    launch_env = {**{k: v for k, v in os.environ.items() if k != "OPENCODE_CONFIG_CONTENT"},
                  "OPENCODE_DISABLE_AUTOUPDATE": "1", "OPENCODE_DISABLE_PROJECT_CONFIG": "1", "OPENCODE_CONFIG_PROJECT_DISABLE": "1"}
    data, folder = _data_dir(), directory or os.getcwd()
    src_env = {**launch_env, "OPENCODE_DB": src.name if src.parent == data else str(src)}
    def run_oc(args, env=launch_env, out_path=None):
        try:
            with (open(out_path, "wb") if out_path is not None else contextlib.nullcontext()) as out:
                proc = subprocess.run([binary, *args], stdin=subprocess.DEVNULL, stdout=out if out_path is not None else subprocess.PIPE, stderr=subprocess.PIPE, env=env)
            return proc.returncode, (proc.stderr.decode("utf-8", errors="replace").strip() or ("" if out_path else proc.stdout.decode("utf-8", errors="replace").strip()))
        except OSError as exc: return 1, str(exc)
    with tempfile.TemporaryDirectory(prefix="ak-opencode-carry-") as stage:
        failed, exported = set(), {}
        for idx, sid in enumerate(ordered):
            if sid != session and parent_of[sid] in failed: failed.add(sid); continue
            exp = Path(stage) / f"{idx}.json"
            rc, out_err = run_oc(["session", "export", "--standalone", sid], src_env, exp)
            if rc != 0 or not exp.is_file() or exp.stat().st_size == 0:
                fail(sid, f"export from {src.name} failed ({out_err or rc})")
                if sid == session: return 1
                failed.add(sid); continue
            exported[sid] = exp
        taken, err = _read_subtree(launch, session, missing_ok=True)
        if err is not None: return fail(session, err)
        if taken:
            taken_order, taken_parent = _order_subtree(taken, session)
            taken_updated = {}
            for tid, _, tupd in taken:
                prev = taken_updated.get(tid)
                if tid not in taken_updated or not _finite(tupd) or (_finite(prev) and tupd > prev): taken_updated[tid] = tupd
            missing = []
            for tid in taken_order:
                tupd = taken_updated[tid]
                if tid in failed: return fail(session, f"not deleting older copy; {tid} export from {src.name} failed")
                upd, serr = _read_updated(src, tid)
                if serr is not None: return fail(session, f"could not read {src.name}: {serr}")
                if upd is None and tid != session:
                    held, herr = _read_db(src, "SELECT 1 FROM session_v2 WHERE id = ?", tid)
                    if herr is not None: return fail(session, f"could not read {src.name}: {herr}")
                    if not held:
                        if not _finite(tupd): return fail(session, f"not deleting older copy; {tid} has no copy as new in {src.name}")
                        missing.append(tid); continue
                if not (_finite(tupd) and _finite(upd) and upd >= tupd):
                    return fail(session, f"not deleting older copy; {tid} has no copy as new in {src.name}")
            # Copy out any session the delete would take that the source does not hold before deleting: a
            # failed descendant import on a prior carry leaves its only copy in the DB the seat moved from,
            # so moving back would exit 1 and stick the seat off that login ("Build it", owner, 30 Nov 2026;
            # "Obvisouly the account should switch if another has usage remaining. This should happen as fast
            # as possible.", 19 Nov 2026; "All should work the same way with ak.", 26 Nov 2026).  Measured on
            # OpenCode 2.4.3 in a sealed box, 1 and 2 Dec 2026: `session import` keeps id and every message's
            # time, stamps `time_updated` now, exits 1 if the parent is absent, exits 0 if the id is held, and
            # adds the whole session or none.  Exporting, deleting and importing back into the launch DB was
            # rejected: review of 2 Dec 2026 found a launch stopped between the delete and that import loses
            # its only copy; putting it in the source first (parent before child) keeps it whole before delete.
            for idx, tid in enumerate(missing):
                exp = Path(stage) / f"copy-{idx}.json"
                rc, out_err = run_oc(["session", "export", "--standalone", tid], launch_env, exp)
                if rc != 0 or not exp.is_file() or exp.stat().st_size == 0:
                    return fail(session, f"not deleting older copy; {tid} export from {launch.name} failed ({out_err or rc})")
                rc, out_err = run_oc(["session", "import", "--standalone", "--directory", folder, str(exp)], src_env)
                if rc != 0: return fail(session, f"not deleting older copy; {tid} import into {src.name} failed ({out_err or rc})")
                upd, serr = _read_updated(src, tid)
                if serr is not None: return fail(session, f"could not read {src.name}: {serr}")
                if not (_finite(upd) and upd >= taken_updated[tid]):
                    return fail(session, f"not deleting older copy; {tid} has no copy as new in {src.name}")
                if tid not in exported and taken_parent[tid] in exported:
                    ordered.append(tid); parent_of[tid] = taken_parent[tid]; exported[tid] = exp
            # Re-read right before deleting: review of #4630, 4 Dec 2026, found a turn another OpenCode
            # process saved to the launch copy after the first read was deleted with it while `carry`
            # returned 0 and both DBs kept the older turn.  Told on 7 Dec 2026 that this can only be
            # narrowed from outside OpenCode, the owner: "Build all four".  What stays open: a turn
            # saved after this second read while OpenCode's own `session delete` starts can still be
            # lost, as OpenCode honours no external lock.
            again, err = _read_subtree(launch, session)
            if err is not None or collections.Counter(again) != collections.Counter(taken):
                return fail(session, "not deleting older copy; it changed while it was carried")
            rc, out_err = run_oc(["session", "delete", "--standalone", session])
            if rc != 0: return fail(session, f"delete failed ({out_err or rc})")
        for sid in ordered:
            if sid in failed: continue
            if sid != session and parent_of[sid] in failed: failed.add(sid); continue
            rc, out_err = run_oc(["session", "import", "--standalone", "--directory", folder, str(exported[sid])])
            held, herr = _read_db(launch, "SELECT 1 FROM session_v2 WHERE id = ?", sid) if rc == 0 else ([], None)
            if rc != 0 or herr is not None or not held:
                fail(sid, f"import failed ({out_err or (herr if herr is not None else (rc if rc != 0 else 'session absent after import'))})")
                if sid == session: return 1
                failed.add(sid)
    return 0
def _switch_model(session, binary, cmd):
    """Align a resumed session's stored `session_v2.model` with this launch's before the TUI opens."""
    # Measured on OpenCode 2.4.5, 7 Dec 2026 (sealed box, loopback provider, dummy keys): a resumed
    # session runs on `session_v2.model` (`{id, providerID, variant}`, `variant` absent when none,
    # SQL NULL before its first turn); `OPENCODE_CONFIG_CONTENT`'s `model`, `agents.build.model`
    # and `small_model` change nothing, so menu Restart sent the next request to the old model and
    # effort and `watch.follow_model` moved the seat back.  `opencode api session.switchModel
    # --param sessionID=<id> -d '{"model":{...}}' --standalone` changes it with no TUI running
    # (0.3-1.5 s, no request sent, one `model-switched` row, next resume ran on the new model and
    # variant in 2/2 runs; same model and variant is a no-op; no `variant` key stores none,
    # `"variant": null` returns HTTP 400, ak's `none` variant is taken; `OPENCODE_DB` scopes it to
    # that DB; checks nothing and exits 1 on unknown session).  Through menu Restart with a cut-off
    # turn, calling it before the TUI where stored and launch differed sent the first request to
    # the new model (2/2) and same model at the new effort (2/2), kept it across the turn and a
    # tick 20 s later, typed ak's line once, and made no call on same-model reopen.  Owner, 7 Dec
    # 2026: "Fix the OpenCode model switch in this session"; 26 Nov 2026: "All should work the same
    # way with ak."
    if "--" not in cmd: return
    rest = cmd[cmd.index("--") + 1:]
    if not rest or rest[0] != "env": return
    env = dict(os.environ)
    for word in rest[1:]:
        if word == binary or "=" not in word: break
        key, value = word.split("=", 1)
        env[key] = value
    try: tagged = json.loads(env["OPENCODE_CONFIG_CONTENT"])["model"]
    except (KeyError, TypeError, ValueError): return
    if not isinstance(tagged, str): return
    base, _, variant = tagged.partition("#")
    provider, sep, model_id = base.partition("/")
    if not sep or not provider or not model_id: return
    want = (provider, model_id, variant or None)
    found, err = _read_db(database(env), "SELECT model FROM session_v2 WHERE id = ?", session)
    if err is not None or not found: return
    stored, raw = None, found[0][0]
    if isinstance(raw, str):
        try: doc = json.loads(raw)
        except ValueError: doc = None
        if isinstance(doc, dict):
            sv = doc.get("variant")
            stored = (doc.get("providerID"), doc.get("id"), None if sv in (None, "") else sv)
    if stored == want: return
    body = {"providerID": provider, "id": model_id, **({"variant": want[2]} if want[2] else {})}
    try:
        subprocess.run(
            [binary, "api", "session.switchModel", "--param", f"sessionID={session}",
             "-d", json.dumps({"model": body}, separators=(",", ":")), "--standalone"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    except OSError: pass


def _carry_cli(argv):
    session, binary, *rest = argv
    if (rc := carry(session, binary)) != 0 or not rest: return rc
    cmd = rest[1:] if rest[:1] == ["--"] else rest
    _switch_model(session, binary, cmd)
    try: os.execvp(cmd[0], cmd)
    except OSError as exc: print(f"opencode: could not exec {cmd[0]}: {exc}", file=sys.stderr); return 127


def idle_conversations(before):
    """The top-level sessions opencode.db last updated before then, read only."""
    from . import rows
    found = rows(database(), "SELECT id FROM session_v2 WHERE parent_id IS NULL"
                 " AND time_updated < ?", before * 1000)     # OpenCode stamps milliseconds
    return [session for session, in found or ()]


def end_conversation(session, ends):
    """`opencode session delete`, which takes the session with its children and messages.  In
    2.1.1 it asks nothing and exits 1 for a session it cannot find; `--standalone` runs it on
    a private server over the database `idle_conversations` read, never on the background
    service on its one port, which may serve another.  The database is the one part of it ak
    can judge.  OpenCode's only writer lock is SQLite's, which the command takes itself, so
    `ends` is asked right before it starts: a session resumed in that instant, after 30 days
    untouched, may still go, the gap `codex delete` leaves too; closing it would mean deleting
    OpenCode's rows ourselves."""
    if not SESSION.fullmatch(session) or not ends(database()):
        return False
    subprocess.run([config.harness_binary("opencode") or "opencode", "session", "delete",
                    "--standalone", session], stdin=subprocess.DEVNULL, capture_output=True,
                   timeout=60, env=config.child_env(), check=True)
    return True


def _session_rows(conversation, query=_SESSION_QUERY, *, source=False):
    """opencode.db keeps a session's messages as rows in order, a subagent's in its own session:
    each row `query` reads as (its type, when it was written in milliseconds, its data, and
    an assistant row's parts beside it -- text, reasoning, tool calls -- its `content` where that
    holds any, else its rows of `session_part`).  None where there is none."""
    found = _query(conversation, *query, source=source)
    found, db = found if source else (found, None)
    if found is None:
        return (None, None, False) if source else None
    read, complete = [], True
    for _, held in itertools.groupby(found, lambda row: row[0]):    # a row per part of a message
        _, kind, created, data, _ = (held := list(held))[0]
        try:
            message = _part(data) if kind == "compaction" else json.loads(data)
        except (TypeError, ValueError):
            complete = False
            continue
        if not isinstance(message, dict):
            complete = False
            message = {}
        if kind == "assistant":
            inline, table = message.get("content"), [_part(row[4]) for row in held if row[4] is not None]
            parts = inline or table
            kept = [part for part in parts if isinstance(part, dict)] if isinstance(parts, list) else []
            extra = table if inline else ()
            if (not isinstance(parts, list) or len(kept) != len(parts)
                    or any(not (isinstance(part, dict) and _part_inactive(part)) for part in extra)):
                complete = False
        else:
            kept = []
        read.append((kind, created, message, kept))
    return (read, db, complete) if source else read


def _part(stored):
    """That part as `session_part` keeps it, else None: none kept, no UTF-8, nested too deep."""
    try:
        return json.loads(stored)
    except (TypeError, ValueError, RecursionError):
        return None


def messages(conversation, query=_SESSION_QUERY):
    """A user row's `text`, an assistant row's text parts and, where `query` reads compactions
    (OpenCode 2.4.6's `/compact`), a completed one's `summary`, each as (who, when it was written
    in Unix seconds, its text).  None where there is none."""
    found = _session_rows(conversation, query)
    if found is None:
        return None
    said = []
    for kind, created, message, parts in found:
        text = message.get("text") if kind == "user" else "\n".join(
            part["text"] for part in parts
            if part.get("type") == "text" and isinstance(part.get("text"), str))
        if kind == "compaction" and message.get("status") == "completed":
            text = message.get("summary")
        if isinstance(text, str) and text:
            # OpenCode stamps its rows in milliseconds.
            at = created / 1000 if isinstance(created, (int, float)) else None
            said.append(("model" if kind == "assistant" else kind, at, text))
    return said


def said(record, cwd, conversation):
    found = messages(conversation)
    return None if found is None else [{"who": who, "text": text} for who, _, text in found]


def compacted(record, cwd, conversation):
    last, since = None, []
    for who, at, text in messages(conversation, _COMPACTED_QUERY) or ():
        if who == "compaction":
            last, since = (text, at), []
        else:
            since.append({"who": who, "text": text})
    return (*last, since) if last else None


def calls(record, cwd, conversation, after=None):
    """Each tool part of the model's rows, its input a string while OpenCode still streams it.  Its
    time, its row's where it has none, says both whether it follows the owner's last word and its
    place: a step the owner wrote in the middle of goes on in its row, before theirs.  One of their
    very millisecond, or that nothing dates, is kept: one too many harms less than one missing."""
    from . import seconds
    made = []
    for _, written, _, parts in _session_rows(conversation) or ():
        for part in parts:
            if part.get("type") != "tool":
                continue
            state, time = (held if isinstance(held := part.get(key), dict) else {}
                           for key in ("state", "time"))
            at = next((at for ms in (time.get("created"), written)
                       if (at := seconds(ms)) is not None), math.inf)
            if after is None or at >= after:
                made.append((at, (part.get("name"), state.get("input"))))
    return [call for _, call in sorted(made, key=lambda dated: dated[0])]


def user_messages(record, cwd, conversation):
    from . import user_message
    for who, at, text in messages(conversation) or ():
        kept = user_message(at, text) if who == "user" else None
        if kept:
            yield kept


def answers(record, cwd, conversation):
    """Each question the owner answered on a card of OpenCode's `question` tool, which keeps
    their answers in the call's own state, not as a message of theirs: one list per question,
    in the order asked -- the label picked, the words typed instead, or the labels ticked, joined
    as OpenCode's reply to the model joins them -- dated when they submitted the card.  A
    question left unanswered holds an empty list, and a card put down with Esc ends `error`."""
    for *_, parts in _session_rows(conversation) or ():
        for part in parts:
            try:    # a part of any other shape answers nothing
                state, at = part["state"], part["time"]["completed"]
                if (part["type"] != "tool" or part["name"] != "question"
                        or state["status"] != "completed" or not isinstance(at, (int, float))):
                    continue
                for asked, given in zip(state["input"]["questions"], state["metadata"]["answers"]):
                    if isinstance(given, list):
                        yield {"at": at / 1000, "question": asked["question"],
                               "answer": ", ".join(given), "choices": [
                                   {"label": option["label"],
                                    "description": option.get("description", "")}
                                   for option in asked.get("options") or ()]}
            except (AttributeError, KeyError, TypeError):
                continue


def _listed(path, conversation):
    """(the forms the plugin's list at `path` holds open in that session, when ak last could read
    that list again, or 0).  One the plugin could not read (`read: null`) asks nothing until it can.
    A read of ak's that fails, whoever makes it, empties `forms-reread` beside the list and the next
    good one dates it: a look and a tick each know so of a gap only the other met."""
    mark = path.with_name("forms-reread")
    try:
        listed = [form for form in json.loads(_forms_bytes(path)).get(conversation) or []
                  if form.get("read", 0) is not None]
    except (OSError, AttributeError, TypeError, ValueError):
        with contextlib.suppress(OSError):
            if not mark.exists() or mark.stat().st_size:
                mark.write_text("")
        raise
    reread = 0
    with contextlib.suppress(OSError, ValueError):
        if mark.exists() and not (reread := float(mark.read_text() or 0)):
            mark.write_text(str(reread := time.time()))
    return listed, reread


def forms(record, cwd, conversation):
    """The question forms the launch's plugin lists open in that session, as it last replaced its
    whole list (hooks/opencode-seat `publishForms`): [] for none, None where it publishes no list
    -- no receipt, an OpenCode or plugin from before forms, or one in no shape it writes -- and
    OSError where the list there cannot be read."""
    try:
        return _listed(path_for(record) / "forms.json", conversation)[0]
    except (FileNotFoundError, AttributeError, TypeError, ValueError):
        return None


def card(record, cwd, conversation):
    """The question forms open in that session, as the current asking fact adapters/opencode.toml
    declares: the first one's question, when the plugin first saw it, and every open form's id in
    OpenCode's order; or None.  The launch's plugin publishes OpenCode's own list per session
    (`forms`), so a question part opencode.db still shows running after an interrupt is none, and
    so is one in a session it has not read yet.  A launch that publishes no list reads that part,
    in the session's latest turn row (ignoring parts from before `launched`), keeping its native
    call id scoped to the session when supplied, and its database source when it is the row's
    sole running part."""
    forms_path = path / "forms.json" if isinstance(record, dict) and (path := path_for(record)) else None
    no_forms = forms_path is None
    if forms_path is not None:
        try:
            listed, reread = _listed(forms_path, conversation)
            return ({"event": "Question", "kind": "", "text": listed[0]["text"], "at": listed[0]["at"], "reread": reread,
                     "question_ids": [form["id"] for form in listed], "forms": listed} if listed else None)
        except FileNotFoundError:
            no_forms = not os.path.lexists(forms_path)
        except (AttributeError, TypeError, ValueError, LookupError):
            pass    # a list in no shape the plugin writes
    from . import moment, seconds
    launched = moment(record.get("launched")) if isinstance(record, dict) else None
    rows, db, complete = _session_rows(conversation, _CARD_QUERY, source=True)
    for _, written, _, parts in rows or ():
        for idx in range(len(parts) - 1, -1, -1):
            part = parts[idx]
            state = part.get("state")
            if (part.get("type") != "tool" or part.get("name") != "question"
                    or not isinstance(state, dict) or state.get("status") != "running"):
                continue
            timing = part.get("time") if isinstance(part.get("time"), dict) else {}
            at = next((t for ms in (timing.get("ran"), timing.get("created"), written)
                       if (t := seconds(ms)) is not None), None)
            if at is None or (launched is not None and at <= launched):
                continue
            asked = state.get("input", {}).get("questions") if isinstance(state.get("input"), dict) else None
            text = next((q["question"] for q in (asked if isinstance(asked, list) else ())
                         if isinstance(q, dict) and isinstance(q.get("question"), str) and q["question"].strip()), "")
            call = part.get("id")
            sole = (no_forms and complete and db is not None and len(rows) == 1
                    and all(_part_inactive(other) for i, other in enumerate(parts) if i != idx))
            extra = ({"question_ids": [json.dumps(["sqlite", conversation, call])],
                      **({"sole_question": [db, conversation, call]} if sole else {})}
                     if isinstance(call, str) and call else {})
            return {"event": "Question", "kind": "", "text": text, "at": at, **extra}
    return None


def running(record, cwd, conversation):
    """The model and effort of that session's latest answer: OpenCode records them on each
    (`model`, its `variant` the effort, `default` where none was set), so `/model` typed in the
    seat shows at its next answer -- one that failed too, sent to the model just picked."""
    found = _query(conversation, "m.time_created, m.data", "m.type = 'assistant'", "m.seq DESC LIMIT 1")
    try:
        created, data = found[0]
        model = json.loads(data)["model"]
        effort = model.get("variant")
        return (f"{model['providerID']}/{model['id']}",
                None if effort == "default" else effort, created / 1000)
    except (TypeError, IndexError, ValueError, KeyError, AttributeError):
        return None


def last_request(record, cwd, conversation):
    """When the newest model step (`assistant`) of that conversation began (`time_created`, in
    seconds), or None where it has none or the database cannot be read."""
    # A long turn whose login was parked while it ran is "judged by when its last request was
    # sent" ("Keep building", owner, 22 Nov 2026), and every harness works the same way:
    # "All should work the same way with ak." (owner, 26 Nov 2026).  OpenCode writes one
    # `assistant` row into `session_message` of opencode.db as each model step begins,
    # `time_created` in milliseconds (read on 2.4.2, 30 Nov 2026, a turn of one tool call:
    # `user` at 0 ms, `assistant` at 45 ms updated at 22 465 ms when the step ended, `assistant`
    # at 22 490 ms, `idle` at 25 805 ms).
    from . import seconds
    found = _query(conversation, "m.time_created", "m.type = 'assistant'", "m.seq DESC LIMIT 1")
    return seconds(found[0][0]) if found else None


def error(record, cwd, conversation):
    """The error OpenCode recorded as the end of that session's last turn, "" where the turn
    ended otherwise or a prompt came after it, None where opencode.db holds none of the session.

    OpenCode ends every turn in an `idle` row whose `outcome` says how; a failed one holds its own
    error -- the `provider.*` type, the status and the message the seat shows behind `Error: `
    -- which no model's answer is and no terminal width wraps.  One that names its wait
    (`retryAfterMs`, from the row's own stamp: 2.2.3's free limit) says when, as
    `turns.try_again_at` reads it."""
    found = _query(conversation, "m.type, m.time_created, m.data",
                   "m.type IN ('user', 'idle')", "m.seq DESC LIMIT 1")
    if not found:
        return None
    kind, created, data = found[0]
    try:
        ended = json.loads(data)
    except (TypeError, ValueError):
        return ""
    failed = ended.get("error") if kind == "idle" and isinstance(ended, dict) else None
    if not isinstance(failed, dict):
        return ""
    said = "Error: " + " ".join(str(failed[key]) for key in ("type", "status", "message")
                                if failed.get(key) is not None)
    wait = failed.get("retryAfterMs")
    if isinstance(wait, (int, float)) and isinstance(created, (int, float)):
        reset = datetime.fromtimestamp((created + wait) / 1000, timezone.utc)
        said += f" try again at {reset.isoformat(timespec='milliseconds')}"
    return said


def turn_usage(out):
    """The counts the turn's `result` line totals its session with, whatever model ran each turn
    of it, under the model the worker launched it with (`launched_model`), as `Harness.turn_usage`
    gives them: none where it has no such line.  adapters/opencode.sh appends it after the run
    from the session's export, in Anthropic's names, the reasoning in the output."""
    from . import last_entry, launched_model, token_counts
    out = Path(out)
    try:
        result = last_entry(out / "events.jsonl", lambda entry: entry.get("type") == "result")
    except OSError:
        return None
    counts = token_counts((result or {}).get("usage"))
    if counts is not None:
        return result.get("sessionID"), True, {launched_model(out): counts}
