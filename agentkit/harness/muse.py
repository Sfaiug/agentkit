"""Muse Code: a channel installer beside its launcher, and a usage probe of its own.

Its screen, its stall words and its `[update]`/`[usage]` facts are data -- adapters/muse.toml.
What needs Python is what reads a file: the build its launcher installed, the snapshot an
upgrade is put back from (its channel installer deletes the build it replaces), the probe
response muse_usage.py beside it cached, the quota a refused run recorded, whether a config.toml
entry is that probe's to run, the session store a turn's tokens are written to, and which
session a seat owns.

Its TUI rejects `--session-id`, so a seat's session is learned rather than issued, as OpenCode's
is: every launch gets a receipt, a directory named in its environment, and the SessionStart hook
that launch's line carries (`adapters/muse.sh hook`) links into it the id Muse reported.  The
first stands: a link never replaces one, a stale launch writes only into its own receipt, and a
receipt this launch replaced is gone.  The receipt's token is kept in the seat's record, so no
other seat -- not one in the same directory -- reads or writes it.  Muse's `/new` fires no hook,
but each turn's end names the session it ran in, and the seat follows its own Muse there or
keeps that session (`follow`).

No title hooks: 1.4.0-R4302.1 refuses /rename before and after a completed turn and
mid-turn ("naming is unavailable"), and rejects --name at launch. See the title fixtures;
a cleared composer is no receipt, and a command.invoked record is no custom name.
"""

import contextlib
from decimal import Decimal, InvalidOperation
import fcntl
import fnmatch
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile
import uuid

from .. import config

RECEIPT_ENV = "AGENTKIT_MUSE_RECEIPT"
SESSION = re.compile(r"[\w-]+")     # a session's folder name, never a path
SOURCE = "muse-hook"    # `id_source`: a session the seat's own Muse completed a turn in (`follow`)
# The owner, 8 Dec 2026: "on the way back the main resumes its own original conversation".
# `muse resume <id>` opens the logged session with the current launch's rulebook.
REOPENS = True


def identity(text, argv):
    """Muse's release label plus the build its launcher actually installed.

    The label alone does not identify a build: the launcher records that beside itself, so a
    frozen installed release can still be told from the next one.
    """
    launcher = config.harness_binary(argv[0])
    try:
        build = (Path(launcher).resolve(strict=True).parent / ".muse-version").read_text().strip()
    except (OSError, RuntimeError, TypeError):
        build = ""
    return f"{text} (installed build {build})" if build and build not in text else text


def install_lock(directory, *, remove_stale=False):
    """Refuse live/unknown writers; reclaim only a lock with a demonstrably dead PID."""
    lock = directory / ".muse-update-lock"
    try:
        info = lock.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise config.Error(f"unsafe Muse installer lock at {lock}; inspect it before retrying")
    pidfile = lock / "pid"
    try:
        pidinfo = pidfile.lstat()
        if (not stat.S_ISREG(pidinfo.st_mode) or pidinfo.st_uid != os.geteuid()
                or pidinfo.st_nlink != 1):
            raise ValueError("unsafe pid file")
        text = pidfile.read_text().strip()
        if not text.isascii() or not text.isdecimal() or not 0 < int(text) < 2**31:
            raise ValueError("invalid pid")
        pid = int(text)
    except (OSError, ValueError) as exc:
        raise config.Error(f"cannot identify the writer of Muse installer lock {lock}: {exc}; "
                           "inspect the lock and remove it only if no installer is running") from exc
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        pass
    except PermissionError as exc:
        raise config.Error(f"cannot inspect pid {pid} holding Muse installer lock {lock}") from exc
    else:
        raise config.Error(f"Muse installer lock {lock} is held by running pid {pid}; retry after it exits")
    if remove_stale:
        # Do not traverse or recursively delete an unexpected replacement lock.
        def identity(value):
            return value.st_dev, value.st_ino, value.st_mode, value.st_size, value.st_mtime_ns, value.st_ctime_ns
        if (identity(lock.lstat()) != identity(info) or identity(pidfile.lstat()) != identity(pidinfo)
                or pidfile.read_text().strip() != text or set(lock.iterdir()) != {pidfile}):
            raise config.Error(f"Muse installer lock {lock} changed during its stale-lock check")
        pidfile.unlink()
        lock.rmdir()
        print(f"update: removed stale Muse installer lock {lock} (dead pid {pid})", flush=True)


class Snapshot:
    """A local rollback for the launcher's adjacent muse-bin-<build> layout.

    Muse's channel installer deletes the build it replaces and offers no versioned reinstall,
    so this is the only way back from an upgrade.  Unknown layouts fail closed. Copies are verified and restore files are staged on each
    destination filesystem before any harness upgrades. Only failed-restore copies stay
    protected from automatic retention; a verified rollback releases its snapshot immediately.
    """

    metadata = (".muse-version", ".muse-release-info.json", ".muse-update-checked-at",
                ".muse-update-notice")

    def __init__(self, harness, identity, version):
        self.harness, self.identity, self.version = harness, identity, version
        self.path = None
        self.staged, self.parents, self.stage_ids = {}, {}, {}
        self.lock = None

    @staticmethod
    def describe(path):
        info = path.lstat()
        mode = stat.S_IMODE(info.st_mode)
        if info.st_uid != os.geteuid():
            raise config.Error(f"Muse file is not owned by this account: {path}")
        if stat.S_ISLNK(info.st_mode):
            return {"link": os.readlink(path), "mode": mode}
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise config.Error(f"Muse snapshot needs a regular file or symlink: {path}")
        with path.open("rb") as fh:
            digest = hashlib.file_digest(fh, "sha256").hexdigest()
        return {"sha256": digest, "mode": mode}

    @staticmethod
    def parent_identity(parent):
        # Do not follow a replaced parent during restore, even if the final file is a link.
        info = parent.stat()
        if (parent.resolve(strict=True) != parent or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid() or info.st_mode & 0o300 != 0o300
                or not os.access(parent, os.W_OK | os.X_OK)):
            raise config.Error(f"Muse restore needs an owned, writable directory without symlink parents: {parent}")
        return info.st_dev, info.st_ino, stat.S_IMODE(info.st_mode)

    def launch_paths(self, path, *, in_install=False):
        paths = []
        while True:
            if path in paths or (in_install and path.parent != self.directory):
                raise config.Error(f"Muse has a cyclic or external build link: {path}")
            self.parent_identity(path.parent)
            paths.append(path)
            if not path.is_symlink():
                self.describe(path)
                return paths
            path = Path(os.path.abspath(path.parent / os.readlink(path)))

    def managed_paths(self):
        paths = {self.directory / name for name in self.metadata}
        paths.add(self.directory / "muse-bin")
        paths.update(self.directory.glob("muse-bin-*"))
        return {p for p in paths if p.exists() or p.is_symlink()}

    @staticmethod
    def copy(source, target):
        shutil.copy2(source, target, follow_symlinks=False)
        if not target.is_symlink():
            with target.open("rb") as fh:
                os.fsync(fh.fileno())

    def __enter__(self):
        try:
            self.lock = (config.TMP / "muse-update.lock").open("a")
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            command = config.harness_binary(self.harness["version"][0])
            if not command:
                raise config.Error("Muse launcher is not installed here")
            self.entry = Path(os.path.abspath(command))
            paths = set(self.launch_paths(self.entry))
            self.launcher = self.entry.resolve(strict=True)
            self.directory = self.launcher.parent
            install_lock(self.directory)
            build = (self.directory / ".muse-version").read_text().strip()
            if not re.fullmatch(r"\d+\.\d+\.\d+-R\d+(?:\.\d+)?", build):
                raise config.Error("Muse has an unsupported installed build layout")
            binary = self.directory / f"muse-bin-{build}"
            if not os.access(binary, os.X_OK) or not os.access(self.launcher, os.X_OK):
                raise config.Error("Muse's launcher or active binary is not executable")
            release = json.loads((self.directory / ".muse-release-info.json").read_text())
            if not isinstance(release, dict) or release.get("version") != build:
                raise config.Error("Muse release metadata does not identify the installed build")
            managed = self.managed_paths()
            for path in managed:
                paths.update(self.launch_paths(path, in_install=True))
            self.entries = {p: self.describe(p) for p in sorted(paths)}
            self.path = Path(tempfile.mkdtemp(prefix="muse-snapshot-", dir=config.TMP))
            self.saved = {}
            for i, (path, entry) in enumerate(self.entries.items()):
                parent = path.parent
                if parent not in self.parents:
                    self.parents[parent] = self.parent_identity(parent)
                    self.staged[parent] = Path(tempfile.mkdtemp(prefix=".ak-muse-restore-", dir=parent))
                    self.stage_ids[parent] = self.parent_identity(self.staged[parent])
                saved = self.path / str(i)
                self.copy(path, saved)
                self.copy(saved, self.staged[parent] / path.name)
                self.saved[path] = saved
                if self.describe(saved) != entry:
                    raise config.Error(f"Muse snapshot copy could not be verified: {path}")
            manifest = {"identity": self.identity, "launcher": str(self.launcher),
                        "entry": str(self.entry), "files": [
                            {"path": str(p), "saved": self.saved[p].name, **entry}
                            for p, entry in self.entries.items()]}
            with (self.path / "manifest.json").open("w") as fh:
                json.dump(manifest, fh, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            self.check_restore()
            if self.version(self.harness) != self.identity:
                raise config.Error("Muse's installed identity changed during snapshot preflight")
            if (self.managed_paths() != managed
                    or any(self.describe(p) != entry for p, entry in self.entries.items())):
                raise config.Error("Muse changed while its snapshot was being taken")
            install_lock(self.directory, remove_stale=True)
            return self
        except (OSError, RuntimeError, ValueError, config.Error) as exc:
            self.__exit__(None, None, None)
            if self.path:
                shutil.rmtree(self.path, ignore_errors=True)
            raise config.Error(f"cannot assure a complete Muse snapshot and safe restore: {exc}") from exc

    def check_restore(self):
        for parent, identity in self.parents.items():
            if self.parent_identity(parent) != identity:
                raise config.Error(f"Muse restore directory changed: {parent}")
            if self.parent_identity(self.staged[parent]) != self.stage_ids[parent]:
                raise config.Error(f"Muse staged restore directory changed: {self.staged[parent]}")
        install_lock(self.directory)
        for path, entry in self.entries.items():
            if (self.describe(self.saved[path]) != entry
                    or self.describe(self.staged[path.parent] / path.name) != entry):
                raise config.Error(f"Muse restore copy changed: {path}")

    def restore(self):
        self.check_restore()
        install_lock(self.directory, remove_stale=True)
        extras = self.managed_paths() - self.entries.keys()
        # Destination ownership/link count describe the failed installation, not the saved
        # build. Replace those entries without opening their contents or following links.
        # A directory cannot be overwritten by a file: move it aside on the same filesystem
        # first, and let staging cleanup remove it after the restored version is verified.
        for path in set(self.entries) | extras:
            try:
                directory = stat.S_ISDIR(path.lstat().st_mode)
            except FileNotFoundError:
                continue
            if directory:
                displaced = Path(tempfile.mkdtemp(prefix=".displaced-", dir=self.staged[path.parent]))
                os.replace(path, displaced / "entry")
        # Restore the binaries/metadata before publishing the launcher and its launch links.
        launch = set(self.launch_paths_from_snapshot())
        for path in sorted(self.entries, key=lambda p: p in launch):
            os.replace(self.staged[path.parent] / path.name, path)
        for path in extras:
            path.unlink(missing_ok=True)
        if any(self.describe(p) != entry for p, entry in self.entries.items()):
            raise config.Error("Muse restore bytes, links or modes did not match the snapshot")
        if self.version(self.harness) != self.identity:
            raise config.Error("restored Muse failed its pinned version check")
        self.discard()

    def discard(self):
        """Only verified/unused backups may be deleted or handed to routine retention."""
        try:
            shutil.rmtree(self.path)
        except OSError as exc:
            # A cleanup error must neither misreport a verified restore nor strand another
            # permanent binary copy. Failed restores never reach this registration path.
            from .. import retention   # here: the usage probe imports this module without it
            retention.begin(self.path, "update")
            retention.finish(self.path)
            print(f"update: snapshot cleanup failed at {self.path}: {exc}", flush=True)

    def launch_paths_from_snapshot(self):
        path = self.entry
        while True:
            yield path
            entry = self.entries[path]
            if "link" not in entry:
                break
            path = Path(os.path.abspath(path.parent / entry["link"]))

    def __exit__(self, *exc):
        for directory in self.staged.values():
            # A changed install parent must not redirect even cleanup outside its old home.
            try:
                if self.parent_identity(directory.parent) == self.parents[directory.parent]:
                    shutil.rmtree(directory)
            except (OSError, RuntimeError, config.Error) as cleanup_error:
                print(f"update: restore staging cleanup failed at {directory}: {cleanup_error}",
                      flush=True)
        if self.lock:
            self.lock.close()


snapshot = Snapshot


def _stem(account):
    """What one login's quota record and probe cache are named after: an account's are its own."""
    return f"usage-meta.{account}" if account else "usage-meta"


def record_turn(out, state_dir, account):
    """Keep a refused turn's quota without letting the box write ak's other records."""
    report = out / "quota.json"
    try:
        data = json.loads(report.read_text())
    except (OSError, ValueError):
        return
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / f"{_stem(account)}.json").write_text(json.dumps(data) + "\n")
    # A retry whose box cannot start must not date an earlier refusal as new.
    report.unlink()


def signed_in(state_dir, account):
    """Drop the login before's quota record and probe cache, which the adapter answers from first."""
    for kept in (f"{_stem(account)}.json", f"{_stem(account)}-probe.json"):
        (state_dir / kept).unlink(missing_ok=True)


def usage_extra(out, data, state_dir):
    """Muse's adapter answers from its cache and its quota record, so the ask's time is not its
    age: the answer says when it was measured, and one that does not stays unmeasured.

    `out["fetched_at"]` is already None -- `[usage] strips_timestamp`.  The date travels in the
    answer itself, as files read after it may already hold a newer one.
    """
    from .. import usage   # here, not at the top: usage is what calls this
    out["fetched_at"] = usage._number(data.get("measured_at"))


def usage_recorded(state_dir, now):
    """The quota imported from a refused turn's adapter report, for as long as it stands.

    Each meter is trusted for at most its own window, as the adapter's `usage` verb trusts it.
    Where `[providers.meta]` lists accounts every login has a record of its own, and nothing
    here says which row is being read: none is applied, and each reaches its own row through
    that account's `usage` verb, which answers with it first.
    """
    try:
        if config.accounts(config.load(), "meta"):
            return []
    except config.Error:
        pass
    path = state_dir / "usage-meta.json"
    try:
        age = now - path.stat().st_mtime
        return [meter for meter in json.loads(path.read_text())["meters"]
                if meter["resets_at"] > now and meter["window_secs"] > age]
    except (OSError, ValueError, TypeError, KeyError):
        return []


def usage_policy(entry, effort):
    """The probe uses a config.toml model key and effort of this harness, with no fallback."""
    return (isinstance(entry.get("model"), str) and bool(entry["model"])
            and isinstance(effort, str) and bool(effort))


def sessions():
    """~/.local/share/muse/sessions, or $XDG_DATA_HOME's: every session's folder, under
    YYYY/MM/DD/<session>/, and the views Muse caches of them, under .msp-view-*/<session>/."""
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "muse/sessions"


def session_logs(session):
    """Where Muse logs that session: its session.jsonl, in its folder."""
    return sorted(sessions().glob(f"*/*/*/{session}/session.jsonl"))


def conversation_stores():
    """Each session's folder: Muse ends none (in 1.4.11 a `session_retention_days` of 1 left a
    session five days old, and no command removes one)."""
    return [{"root": sessions(), "pattern": "[0-9]*/[0-9]*/[0-9]*/*/", "id": re.compile("(.+)")}]


def end_conversation(path, ends):
    """The session's row in session-index.db, then the views cached of it, then its folder:
    a pass cut short finds the folder again, and nothing of it is left once that goes.  Asked
    once Muse's writers wait on the index, as a session resumed meanwhile has written or cached."""
    folder = Path(path)
    root = folder.parents[3]
    index = (root.parent / "session-index.db").as_uri() + "?mode=rw"
    try:
        with contextlib.closing(sqlite3.connect(index, uri=True, timeout=30)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            views = sorted(root.glob(f".msp-view-*/{folder.name}"))
            if not ends(*views):
                return
            db.execute("DELETE FROM sessions WHERE session_dir = ?", (str(folder),))
    except sqlite3.Error as exc:
        raise OSError(f"Muse's session index: {exc}") from exc
    for view in views:
        shutil.rmtree(view)
    shutil.rmtree(folder)


def path_for(record):
    token = record.get("muse_launch")
    if isinstance(token, str) and re.fullmatch(r"[0-9a-f]{32}", token):
        return config.STATE / f"muse-launch-{token}"
    return None


def conversation(record, cwd=None):
    """The session the seat's own Muse last completed a turn in (`follow`), else the one its
    launch reported (`owned`), or None where neither names one yet: never one the record kept
    from another harness the seat moved here from."""
    session = record.get("conversation")
    if session and record.get("id_source") == SOURCE:
        # Older OpenCode launches kept Muse's hook source. On return, the move has just
        # recorded whose session that id was in the last entry of `left`.
        left = record.get("left")
        if not left or left[-1].get("conversation") != session or left[-1].get("harness") == "muse":
            return session
    return owned(record)


def owned(record):
    """The session that record's launch reported into its receipt, or None: no receipt, or none
    reported yet."""
    return _named(path_for(record), "session")


def reported(record):
    """The session that launch reported, which the line it opened on went into, or None where it
    reported none yet.  A receipt Muse's registry moved on, before a seat followed its Stops
    instead, keeps that one as `reported` and the one it moved to as its session."""
    path = path_for(record)
    return _named(path, "reported") or _named(path, "session")


def _named(receipt, name):
    """The session that receipt's file `name` names, or None: no receipt, no file, no session."""
    from . import unread
    try:
        sid = (receipt / name).read_text(encoding="utf-8") if receipt else ""
    except OSError as exc:
        unread(exc)
        return None
    return sid if SESSION.fullmatch(sid) else None


def started(receipt, event):
    """A SessionStart into that launch's receipt: the session Muse reported, linked, so the first
    stands; a receipt gone takes nothing."""
    sid = event.get("session_id") if isinstance(event, dict) else None
    if not isinstance(sid, str) or not SESSION.fullmatch(sid):
        return
    with contextlib.suppress(OSError):
        fd, tmp = tempfile.mkstemp(dir=receipt, prefix=".session.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(sid)
            os.link(tmp, Path(receipt) / "session")
        finally:
            os.unlink(tmp)


def follow(launched, payload, pid):
    """`/new` fires no hook, but a turn's end or a question dialog names the session it ran in.
    A Stop or StopFailure the seat's own Muse fires moves the seat there (`claim`) and drops any
    earlier question-card session: Muse waits on each, so they come in turn order.  A
    `question_prompt` Notification keeps the session it names beside the seat's (`left`) and
    marks it for `card` without moving the durable conversation, so an Esc before any Stop still
    reopens on the last completed session while late answers read the open card's log.  An
    Interrupt keeps the session it names beside the seat's, and moves nothing: Muse runs it only
    alongside the turn (adapters/muse.sh `interactive`), so it may land after a later turn's
    Stop.  Only a session with a log in Muse's own store, which its words are read from."""
    from .. import lifecycle
    from . import claim
    if not isinstance(payload, dict) or lifecycle.subagent(payload):
        return
    event = payload.get("hook_event_name")
    question = event == "Notification" and payload.get("notification_type") == "question_prompt"
    if event not in ("Stop", "StopFailure", "Interrupt") and not question:
        return
    sid = payload.get("session_id")
    log = session_log(sid)
    claim(launched, "muse", sid, log and str(log),
          lambda record, session: session_log(session), pid, is_process,
          keep=event == "Interrupt" or question, id_source=SOURCE,
          **({"muse_card": None} if event in ("Stop", "StopFailure") else {}))
    if event != "Interrupt":
        _note_card(launched, sid, log, pid, sid if question else None)


def _note_card(launched, sid, log, pid, mark):
    """Record or clear the live question-card session (`muse_card`) for this launch without
    moving `conversation`: set when a question opens in a `/new` session before its first Stop,
    cleared on a question or Stop back in the durable conversation."""
    from .. import orch
    from . import claims, named_elsewhere
    if (os.environ.get("AK_RUN_ROLE") == "worker" or not isinstance(sid, str)
            or not SESSION.fullmatch(sid) or sid.startswith("-") or not log):
        return
    record = config.session_records().get(config.resolve_session(launched), {})
    want = sid if mark and conversation(record) != sid else None
    if not record or record.get("muse_card") == want:
        return
    with claims():
        name = config.resolve_session(launched)
        records = config.session_records()
        record = records.get(name, {})
        if orch.seat_harness(record) != "muse" or not record.get("cwd"):
            return
        want = sid if mark and conversation(record) != sid else None
        if record.get("muse_card") == want:
            return
        if want and sid in named_elsewhere(records, name):
            return
        if not session_log(sid):
            return
        session = orch.find(name)
        if not session or not orch.owns_hook(session, pid, is_process):
            return
        while (config.update_session(name, muse_card=want) is None
               and config.resolve_session(name) != name):
            name = config.resolve_session(name)


def is_process(words):
    """The seat's Muse: its launcher, or the build that launcher execs (`orch.agent_programs`)."""
    from .. import orch
    return any(fnmatch.fnmatchcase(orch.program(words), name)
               for name in orch.agent_programs()["muse"])


def reconcile(record):
    """Nothing to drop: a session the record names is read only where the seat's own Muse
    moved it there (`conversation`)."""
    return {}


def resumable(record, cwd, conversation):
    """The receipt or the record is the whole answer: the launcher never issues a Muse id."""
    return bool(conversation)


def forget(record):
    """Remove that launch's receipt, moved aside first: a hook writing into it then finds no
    directory to land in."""
    path = path_for(record)
    if path:
        gone = path.with_name(f"{path.name}.gone")
        try:
            path.rename(gone)
        except OSError:
            return
        shutil.rmtree(gone, ignore_errors=True)


retire = forget   # the receipt is all a seat's launch keeps


def launched(name, cwd, conversation):
    """A receipt of this launch's own; a resumed session is in it from the start.  A resume
    opens on the session the seat is in, whichever names it, so the record is left as it is: a
    launch that replaces a live harness refuses itself on a record changed meanwhile
    (`watch.between_turns`).  A new session drops the one the record followed to (`follow`)."""
    token = uuid.uuid4().hex
    path = path_for({"muse_launch": token})
    path.mkdir(mode=0o700)
    if conversation:
        (path / "session").write_text(conversation, encoding="utf-8")
    config.update_session(name, muse_launch=token, muse_card=None,
                          **({} if conversation else {"conversation": None}))
    return {RECEIPT_ENV: str(path)}


def seat_token_sources(record, session=None):
    """The seat's session logs, no child's: a parent's log attributes each request of its
    reminder children, the one record every child's request has, and a child keeping a log of
    its own completes that request there too, which would count it twice.  The model a child's
    completion names is given up for it, as its parent's line names none: left so by the owner,
    21 Nov 2026."""
    session = conversation(record) if session is None else session
    return session_logs(session) if isinstance(session, str) and SESSION.fullmatch(session) else []


def seat_token_usage(entry, cursor):
    """A request the log's own session asks, whatever asks it, is filed from the
    `model_completed` Muse writes right after attributing it, the one line naming its model
    beside its counts, so its attribution is no row.  Any other provider attribution -- a
    parent's log attributes its reminder children's requests, and completes none -- is filed
    by itself, its counts and no model, as it names none."""
    completed = run_event(entry, "model_completed")
    if isinstance(completed.get("usage"), dict):
        model, counts = completed.get("model"), by_type(completed["usage"])
        return (entry["recorded_at"] / 1_000_000, entry.get("id"), sum(counts),
                model if isinstance(model, str) else None, counts)
    record = run_event(entry, "goal_usage_attribution").get("record") or {}
    session = (entry.get("stream") or {}).get("id")
    own = session is not None and (record.get("owner") or {}).get("session_id") == session
    if provider_tokens(record) is not None and not own:
        counts = by_type(record["quantity"])
        return entry["recorded_at"] / 1_000_000, entry.get("id"), sum(counts), None, counts


def by_type(quantity):
    """A Muse record's counts in `TOKEN_TYPES` order, a count it leaves out 0.  Its input holds
    its cached prefix, which it says apart as `cached_tokens` where it does, and its output its
    reasoning; Muse reports no cache write."""
    spent_in, spent_out, hit = (
        value if type(value := quantity.get(key)) is int and value >= 0 else 0
        for key in ("input_tokens", "output_tokens", "cached_tokens"))
    hit = min(hit, spent_in)
    return [spent_in - hit, 0, hit, spent_out]


def provider_tokens(record):
    quantity = record.get("quantity") or {}
    if record.get("usage_family") != "provider" or quantity.get("reported") is False:
        return None
    counts = [quantity.get(key) for key in ("input_tokens", "output_tokens")]
    counts = [value for value in counts if type(value) is int and value >= 0]
    if counts:
        return sum(counts)


def said(record, cwd, conversation):
    from . import turns
    return turns(session_log(conversation), *_shown())


def compacted(record, cwd, conversation):
    """Muse 1.4.28 logs a compaction's summary as it installs it.  The candidate event before
    it, which can hold the same text, is no compaction of its own: one may never install."""
    from . import last_compaction

    def summary(entry):
        event, at = run_event(entry, "context_compaction_installed"), entry.get("recorded_at")
        if not event:
            return None
        replacement = event.get("replacement")
        return (replacement.get("text") if isinstance(replacement, dict) else None,
                at / 1_000_000 if type(at) is int else None)
    return last_compaction(read_by(record, cwd, conversation), *_shown(), summary)


def _shown():
    """What reads the user side's words and the model's from a session's lines, for one pass over
    them in order.  Each run of the session starts with the prompt it was given and commits every
    answer it showed as an event of its own; its reasoning, tool batches and reminders are other
    events, and a child session is a log of its own.  Its chat shows a run's first final answer,
    one with no `phase`, to its prompt or a steer, and none after it: Muse 1.4.12 logs a later one
    its own end-of-turn reminder asked for that no screen of it ever displays."""
    answered = set()        # runs whose prompt or latest steer a shown final answered

    def run(entry):
        named = entry["payload"].get("run_id")
        return named if isinstance(named, str) else None

    def asked(entry):
        text = typed(entry)
        if text:
            answered.discard(run(entry))
        return text

    def shown(entry):
        event = run_event(entry, "assistant_message_committed")
        final = run(entry) if event and not event.get("phase") else None
        if final in answered:
            return None
        if final:
            answered.add(final)
        return event.get("text")
    return asked, shown


def _dated(record, cwd, conversation):
    """Session entries in log order, with Muse's integer microseconds in epoch seconds."""
    from . import entries
    for entry in entries(read_by(record, cwd, conversation)):
        at = entry.get("recorded_at")
        if type(at) is int:
            yield at / 1_000_000, entry


def calls(record, cwd, conversation, after=None):
    """Only the committed batch holds the calls' inputs. Later events report their results."""
    def number(text):
        # Keep the original arguments if the handover would change a number's value.
        value = float(text)
        if Decimal(json.dumps(value, allow_nan=False)) != Decimal(text):
            raise ValueError(text)
        return value

    made = []
    for at, entry in _dated(record, cwd, conversation):
        if after is not None and at <= after:
            continue
        batch = run_event(entry, "assistant_tool_calls_committed").get("tool_calls")
        if not isinstance(batch, list):
            continue
        for call in batch:
            if not isinstance(call, dict):
                continue
            name, args = call.get("name"), call.get("args")
            if isinstance(name, str) and isinstance(args, str):
                with contextlib.suppress(ValueError, InvalidOperation, RecursionError):
                    args = json.loads(args, parse_float=number, parse_constant=number)
                made.append((name, args))
    return made


def user_messages(record, cwd, conversation):
    """What `typed` reads, dated when Muse recorded it."""
    from . import user_message
    for at, entry in _dated(record, cwd, conversation):
        kept = user_message(at, typed(entry))
        if kept:
            yield kept


def answers(record, cwd, conversation):
    """What the owner answered on a card that settled `answered`, beside the question and options
    its request asked with, dated when Muse recorded the settling: a `request_user_input` card
    named by its prompt and tool call, as `card` names one.  Muse 1.5.1 records one label, a
    multi-select's list of them, or `None of the above` as free text, and any note beside it.
    An Esc's settling answers none."""
    from . import entries
    asked = {}
    for entry in entries(read_by(record, cwd, conversation)):
        request = run_event(entry, "user_input_prompt_requested")
        done = run_event(entry, "user_input_prompt_settled")
        at = entry.get("recorded_at")
        try:    # a line of any other shape answers nothing
            named = request.get("prompt_id"), request.get("tool_call_id")
            if (request.get("tool_name") == "request_user_input"
                    and all(isinstance(name, str) for name in named)):
                asked[named] = {question["id"]: question for question in request["questions"]
                                if isinstance(question["id"], str)
                                and isinstance(question["options"], list)}
            if done.get("outcome") != "answered" or type(at) is not int:
                continue
            questions = asked[done["prompt_id"], done["tool_call_id"]]
            given = list(done["answers"])
        except (AttributeError, KeyError, TypeError):
            continue
        for picked in given:
            # an answer in two shapes at once, or with any part not text, is not the owner's words
            with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
                question, note = questions[picked["id"]], picked.get("note", "")
                shape, = picked.keys() & {"selected_label", "selected_labels", "free_text"}
                words = picked[shape] if shape == "selected_labels" else [picked[shape]]
                yield {"at": at / 1_000_000, "question": question["question"],
                       "answer": "\n".join(words + [note] * (note != "")),
                       "choices": [{"label": option["label"],
                                    "description": option.get("description", "")}
                                   for option in question["options"]]}


def card(record, cwd, conversation):
    """Muse's own question card in that session, as the fact its hooks write for it (adapters/
    muse.toml), dated when Muse recorded it; or None where it asked none.  Muse logs each card
    going up and its settling -- answered, or Esc's `interrupted` -- as run events naming its
    prompt and tool call, hooks or none (`/new` leaves a launch's behind): the newest card is
    up until a settling of that same card follows it, and then down from that moment."""
    from . import last_entry
    settled, prompted = {}, []

    def named(event):
        return event.get("prompt_id"), event.get("tool_call_id")

    def asked(entry):
        if run_event(entry, "started"):     # read newest first: a prompt after what follows
            prompted.append(entry)
        done = run_event(entry, "user_input_prompt_settled")
        if done:
            settled.setdefault(named(done), (entry.get("recorded_at"), done.get("outcome"),
                                             bool(prompted)))
        return bool(run_event(entry, "user_input_prompt_requested"))
    session = (record.get("muse_card") if isinstance(record, dict) else None) or conversation
    path = session_log(session)
    entry = last_entry(path, asked) if path else None
    event = run_event(entry or {}, "user_input_prompt_requested")
    if not isinstance(event.get("prompt_id"), str):
        return None
    at, outcome, since = settled.get(named(event), (entry.get("recorded_at"), None, False))
    if type(at) is not int:
        return None
    if outcome == "answered":
        return {"event": "PostToolBatch", "kind": "request_user_input", "text": "", "at": at / 1e6}
    if outcome:
        # An Esc ends the turn, resting the seat until its next prompt, which Muse reports by no
        # hook: from that prompt on, the turn the Esc ended is just over.
        return {"event": "Stop" if since else "Interrupt", "kind": "", "text": "", "at": at / 1e6}
    first = next(iter(event.get("questions") or ()), None)
    text = first.get("question") if isinstance(first, dict) else None
    return {"event": "Notification", "kind": "question_prompt",
            "text": text if isinstance(text, str) else "", "at": at / 1e6}


def called(conversation):
    """The model and effort of that session's latest model call, as its PreLLMCall hook kept them
    (`adapters/muse.sh call`), at the moment that hook began, which names the report; or None."""
    if not isinstance(conversation, str) or not SESSION.fullmatch(conversation):
        return None
    reports = sorted(config.STATE.glob(f"model-{conversation}.*.json"))
    try:
        report = json.loads(reports[-1].read_text())
        return report["model"], report["effort"], int(reports[-1].name.split(".")[1]) / 1_000_000
    except (IndexError, OSError, ValueError, TypeError, KeyError):
        return None     # none, or one a later call's report replaced once it was listed


def last_request(record, cwd, conversation):
    """The moment `called` gives for that conversation, or None where it gives none."""
    # A long turn whose login was parked while it ran is "judged by when its last request was
    # sent" ("Keep building", owner, 22 Nov 2026), and unparking applies to every harness:
    # "I want you to also apply to every other harness. All should work the same way with ak."
    # (owner, 26 Nov 2026).  `called` already keeps the moment each PreLLMCall hook began.
    report = called(conversation)
    return report[2] if report else None


def running(record, cwd, conversation):
    """The model of that session's latest completed answer or completed /model change (Muse
    1.4.14), at its time: only the seat's own calls are logged as its answers, while its
    PreLLMCall hook also fires under its session id for Muse's side calls, as a memory reminder
    child's on Spark at high (1.4.28).  Neither records effort: `reminder_roster`'s are its
    reminder subagents', and settings.json holds whatever any session picked last, so the seat
    keeps the effort its record holds -- unless the latest call's report (`called`) names that
    same model and no /model change is newer, when the report gives its effort and time.  That
    report stands alone only while the log holds neither."""
    from . import last_entry
    reconfigured = "runtime.model_reconfigure.completed"

    def model(entry):
        if entry.get("payload_type") != reconfigured:
            return run_event(entry, "model_completed").get("model")
        named = entry.get("payload")
        for key in ("record", "effective", "model_id"):
            named = named.get(key) if isinstance(named, dict) else None
        return named

    path = session_log(conversation)
    entry = path and last_entry(path, lambda each: isinstance(model(each), str)
                               and type(each.get("recorded_at")) is int)
    effort = ((record.get("efforts") or {}).get(record.get("orchestrator")) or {}).get("effort")
    latest = entry and (model(entry), effort, entry["recorded_at"] / 1_000_000)
    report = called(conversation)
    if report and not (latest and (latest[0] != report[0] or latest[2] > report[2]
                                   and entry.get("payload_type") == reconfigured)):
        return report
    return latest


def read_by(record, cwd, conversation):
    """The log its messages and answers are read from."""
    return session_log(conversation)


def session_log(conversation):
    """That session's log, or None where it has none or no such name."""
    if not isinstance(conversation, str) or not SESSION.fullmatch(conversation):
        return None
    logs = session_logs(conversation)
    return logs[0] if logs else None


def opened(cwd, conversation, account=None):
    """Muse shares one session store across directories and logins."""
    path = session_log(conversation)
    return path is not None and path.is_file()


BACKGROUND = {"tool.bash": "shell", "workflow.agent.native": "subagent",
              "workflow.run.native": "workflow"}     # a task's kind in Claude's terms (1.4.12)


def background(session):
    """The work that session's log has running in the background, as Claude's Stop hands it
    over (`background_tasks`), or None where there is no log to read.  1.4.12 links a terminal,
    a sub-agent or a workflow `background` as it starts and logs its end: the task's own, or a
    sub-agent's result.  A sub-agent its process took down ends in no such record: 1.4.13
    names it lost once the session is resumed (`recovery_available`), and a send to it starts
    a task of its own.  The agents a workflow starts are its own work, not the seat's."""
    from . import entries
    log = session_log(session)
    if log is None:
        return None
    linked, kinds, gone = [], {}, set()
    try:
        for entry in entries(log):
            payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
            event = payload.get("event") or payload.get("record")
            if not isinstance(event, dict):
                continue
            ref = event.get("attempt_ref") or event.get("lost_attempt_ref")
            task = ref.get("task_id") if isinstance(ref, dict) else event.get("task_id")
            if not isinstance(task, str):
                continue
            said = event.get("kind")
            if said == "task_stream_linked" and event.get("execution_mode") == "background":
                linked.append(task)
            elif said == "proposed":
                kinds[task] = event.get("task_kind")
            elif said in ("completed", "failed", "cancelled", "rejected", "result_ready",
                          "workflow_child_lifecycle", "recovery_available"):
                gone.add(task)
    except OSError:
        return None
    return [{"id": task, "type": BACKGROUND[kinds[task]]} for task in dict.fromkeys(linked)
            if task not in gone and kinds.get(task) in BACKGROUND]


def typed(entry):
    """What the user side typed that one session.jsonl line holds: a run's prompt, or a line
    steered into a running turn as the run drains it.  A steer that opens a run of its own is
    that run's prompt; background tasks' notices are drained from another source."""
    steer = run_event(entry, "inbox_item_drained").get("delivery_snapshot")
    if not isinstance(steer, dict) or steer.get("source") != {"source": "user_steer"}:
        steer = {}
    text = run_event(entry, "started").get("prompt") or steer.get("body")
    return text if isinstance(text, str) else None


def run_event(entry, kind):
    """One session.jsonl line's run event of that kind, or {}."""
    payload = entry.get("payload")
    run = isinstance(payload, dict) and payload.get("kind") == "run"
    event = payload.get("event") if run else None
    return event if isinstance(event, dict) and event.get("kind") == kind else {}


def tokens(out):
    """What the turn in `out` spent, its records' input and output (`_records`), or None."""
    records = _records(out)
    return sum(map(provider_tokens, records)) if records else None


def turn_usage(out):
    """The turn's own counts, the sum of its records' (`_records`, `by_type`), under the model
    the worker launched it with (`launched_model`), as `Harness.turn_usage` gives them: none
    where it has no record."""
    from . import launched_model
    records = _records(out)
    if not records:
        return None
    counts = zip(*(by_type(record["quantity"]) for record in records))
    return None, False, {launched_model(out): tuple(map(sum, counts))}


def _records(out):
    """The provider usage records Muse's own session store holds for the turn in `out`, each
    one `provider_tokens` counts; None where its stream names no session or run.

    `muse exec --json` streams no usage at all.  The stream names the session and the run the
    turn opened; the session's log (`session_logs`) records a provider usage for every model
    request, owned by that run -- earlier turns of a resumed session are other runs.
    """
    session, runs = None, set()
    try:
        with (out / "events.jsonl").open(errors="replace") as source:
            for line in source:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                stream = event.get("stream") if isinstance(event, dict) else None
                if isinstance(stream, dict) and stream.get("kind") == "session":
                    session = session or stream.get("id")
                payload = event.get("payload") if isinstance(event, dict) else None
                linked = payload.get("run_stream") if isinstance(payload, dict) else None
                if isinstance(linked, dict) and isinstance(linked.get("id"), str):
                    runs.add(linked["id"])
    except OSError:
        return None
    if not isinstance(session, str) or not SESSION.fullmatch(session) or not runs:
        return None
    records = []
    for path in session_logs(session):
        try:
            with path.open(errors="replace") as source:
                for line in source:
                    if "goal_usage_attribution" not in line:
                        continue
                    try:
                        payload = json.loads(line).get("payload") or {}
                        record = payload["event"]["record"]
                        if (record["owner"].get("run_id") in runs
                                and provider_tokens(record) is not None):
                            records.append(record)
                    except (ValueError, TypeError, KeyError, AttributeError):
                        continue
        except OSError:
            continue
    return records
