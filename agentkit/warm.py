"""The menu's first frame, warm: a read of the seats made by a process that was up before it.

A cold menu reads every seat, run and plan before it draws: a second or more on a busy host.
`serve` is up with the imports done, one per HOME and checkout, and beside it a reader keeps the
last read of the seats (`menu.rows`), read again within POLL of what a read reads changing
(`live_sync.ChangeTracker`), at most DUTY of one core.  A menu asks the server for that last read
over a socket in STATE (`latest`), where its checkout, its code and what its environment makes a
seat's of (`orch.seat_env`) are the server's, and draws it at once, reading again behind it as a
menu back from a seat does (`menu.Live.back`).  An open screen subscribes over that socket as well
(`subscribe`), under the same rule, and hears a byte at each new read, to ask `latest` for it rather
than poll.  `stop_seat` stops a seat through that socket, under the same rule, in a fork with the
imports done.  The reader parses the runs before it forks the looker (`looker`), so both reuse
the same parse of each unchanged run.json (`parsed`).  A tick starts a looker alone, where there
are seats: a look runs in its client's environment, but a read in its server's, which only a menu
can give the menus'.  A server up later binds the hook socket in that looker's place.

Anything amiss goes cold: with no server, or one silent for WAIT, a menu reads for itself, and
starts a server behind its first frame (`start`) where an install is stamped -- only there can one
tell its code is old (`update.outdated`).  A server leaves once the install is newer than its
code, starting the next, or once its socket is not its own or its checkout is gone, or as a menu
opens outside any seat in another environment, as where a seat's menu started it, and so starts
the next in its own: an update never serves old code, and a dead server or another environment
costs one slow open, never a broken one.  It stays one
thread, so each fork is a whole copy of it: the reads, whose feature switches run in threads of
their own, are the reader's, a process apart.  And it stays in memory (`_resident`): a server idle
for hours is what a busy host swaps out first, and a fork of it read it back page by page before
it answered, most of a second.  The looker's client imports this file by its bare name, so
nothing it takes from here imports agentkit.
"""

import os
import sys
import time

WAIT = 1.0      # how long a menu waits on the server before it goes cold
CHUNK = 1 << 20  # how much of its memory the server reads back at a time (`_resident`)
# The owner, 13 Dec 2026, chose to keep this 50 ms four-stat check and drop OS-level
# inotify/kqueue watching: ~0.1 ms per check, identical on Linux and macOS, without
# ctypes/symlink-TOCTOU/kqueue complexity.
POLL = 0.05     # how often the reader looks for news: four stats (`live_sync.ChangeTracker`)
FULL_EVERY = 1.0   # ... and how often every file's: a change within a stamp's grain moves none
LIST_EVERY = 5.0   # ... and the longest between reads: tmux's sessions move no file of ak's
DUTY = 0.25     # the reader's share of one core at most: a read's CPU / DUTY before the next
NICE = 10       # ... and it gives way to the rest of the host meanwhile
MAX_SUBSCRIBERS = 64   # the most screens a server wakes (`subscribe`): the oldest goes for another
MARK = "AK_OWNER"   # what an `ak` command marks all it starts with (`owner`): the menu's too
TMUX_OWNER = "AK_TMUX_OWNER"   # the seat that tagged a side session (`guard`), no start of ak's
READ = "AK_MENU_READ"   # the descriptor a menu starting itself again leaves its last read on
_STRIP = (MARK, TMUX_OWNER)


def place(repo):
    """STATE, spelled from $HOME as config spells it, since the looker's client imports no config,
    and the name checkout `repo`'s socket, lock and log share in it."""
    import zlib
    return (os.path.join(os.path.expanduser("~"), ".agentkit", "state"),
            "menu-%08x" % zlib.crc32(os.fsencode(repo)))


def hook_name(base):
    # A looker from an earlier install can still wake and unlink base + ".look".
    return base + "-hook.look"


def _exactly(conn, size, deadline=None):
    data = b""
    while len(data) < size:
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("timed out")
            conn.settimeout(left)
        chunk = conn.recv(size - len(data))
        if not chunk:
            raise OSError("closed")
        data += chunk
    return data


def _start(repo, what="serve"):
    """A server, or for `look` a looker alone, unmarked: it outlives whatever `ak` started it.
    Beside another it ends at once, a server once that one's socket is up."""
    import subprocess
    try:
        subprocess.Popen([sys.executable, os.path.join(repo, "agentkit", "warm.py"), what],
                         env={key: value for key, value in os.environ.items() if key not in _STRIP},
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass             # the menu opens all the same, and the next one starts one


def start(what="serve"):
    """A server for the menus to come, or for `look` a looker alone for the seats' events, by the
    live checkout alone and where an install is stamped."""
    from . import config, notify, update
    if notify.installed_at() and update.publishes():
        _start(str(config.REPO), what)


def cross(variable, data):
    """What to add to the environment for `crossed` to find `data`, bytes, past an exec: a file no
    name reaches, on a descriptor the exec keeps.  What crosses only spares a wait, so nothing here
    may stop the restart: {} then."""
    import tempfile
    try:
        fd, path = tempfile.mkstemp()
        os.unlink(path)
        while data:
            data = data[os.write(fd, data):]
        os.lseek(fd, 0, os.SEEK_SET)
        os.set_inheritable(fd, True)
    except Exception:
        return {}
    return {variable: str(fd)}


def crossed(variable):
    """The bytes `cross` left under `variable`, else None.  The variable and the descriptor go
    either way, so nothing this program starts meets them."""
    try:
        with os.fdopen(int(os.environ.pop(variable)), "rb") as file:
            return file.read()
    except (KeyError, ValueError, OSError):
        return None


def hand_on(last, code):
    """What to add to the environment for `handed` to find `last`, a menu's last read made by
    `code`, past an exec; a read not handed on is only a cold start."""
    import pickle
    try:
        return cross(READ, pickle.dumps([code, *last]))
    except Exception:
        return {}


def handed(code):
    """The read `hand_on` left this program where `code` made it, else None."""
    import pickle
    try:
        made, *read = pickle.loads(crossed(READ))
    except Exception:     # bytes that are no read can raise anything out of pickle
        return None
    return read if made == code else None


def _bind(name):
    """Replace a dead server's socket under the server lock, before any fork."""
    import socket
    if os.path.lexists(name):
        os.unlink(name)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        listener.bind(name)
        return listener, os.stat(name).st_ino
    except OSError:
        listener.close()
        raise


def _unbind(name, ino):
    """The socket `name` gone, where it is still the one bound as `ino`."""
    try:
        if os.stat(name).st_ino == ino:
            os.unlink(name)
    except OSError:
        pass


def serve(lock):
    """The warm server, holding `lock`, its checkout's, until it leaves (see above)."""
    import selectors
    import signal
    import socket
    # the menu, and what its reads and a seat's stop (`_stop`) import on their way
    from . import config, menu, notify, orch, record, update, watch  # noqa: F401
    import math
    import struct
    config.load()                      # what it parses with, imported once here
    for name in (config.SESSION_ENV, "TMUX", "TMUX_PANE", orch.MENU_ENV, *_STRIP):
        os.environ.pop(name, None)     # the menu's that started it: no seat is the reader's
    # each `ak` marks itself (`MARK`), drops any seat's tag (`TMUX_OWNER`) and sets the harnesses'
    # switches (`config.PINS`), which a server started by one from before them lacks: none of
    # these is the reader's to match
    names = sorted(set(orch.seat_env("", "")) - {config.SESSION_ENV, MARK, TMUX_OWNER, *config.PINS})
    own = [os.environ.get(name) for name in names]
    state, base = place(str(config.REPO))
    os.chdir(state)                    # never made here: a HOME taken away stays away
    sock = base + ".sock"
    out = os.open(base + ".log", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    for fd in (1, 2):
        os.dup2(out, fd)
    os.close(out)
    listener, ino = _bind(sock)
    listener.listen(16)
    try:
        hook, hook_ino = _bind(hook_name(base))
    except OSError:
        hook = None                    # hooks go cold, the menu still serves
    reads, written = os.pipe()
    server = os.getpid()               # before the fork: a reader orphaned at once would take 1
    reader = os.fork()
    if reader == 0:
        listener.close()
        os.close(lock)
        os.close(reads)
        try:
            # share the parses, and their equal text, without taking SQLite across a fork
            with record.share_strings():
                menu.run_records(cache=False)
        except (config.Error, OSError, ValueError, TypeError, KeyError):
            pass                       # each reads for itself all the same
        if os.getppid() != server:
            os._exit(0)                # its server went as it primed: no looker
        looker_pid = None
        if hook is not None:
            reader = os.getpid()       # before the fork, as `server` is
            looker_pid = os.fork()
            if looker_pid == 0:
                os.close(written)
                from . import looker
                looker.serve(hook, hook_ino, reader, server)
            hook.close()
        _read(written, server, stamped=True, looker=looker_pid)
    if hook is not None:
        hook.close()
    os.close(written)
    # Made after the reader's fork so only the server and its forks hold them. A fork hands
    # the server each subscriber it lets in (`_answer`).
    sub_rx, sub_tx = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    subscribers = []                   # oldest first
    watched = selectors.DefaultSelector()   # no FD_SETSIZE cap on its descriptors, as select has
    for each in (listener, reads, sub_rx):
        watched.register(each, selectors.EVENT_READ)

    def drop(subscriber):
        subscribers.remove(subscriber)
        watched.unregister(subscriber)
        subscriber.close()

    signal.signal(signal.SIGCHLD, signal.SIG_IGN)   # each fork reaped as it ends
    latest, read_at, heard, moved = None, None, b"", False
    while True:
        _resident()
        ready = {key.fileobj for key, _ in watched.select(menu.STIR)}
        try:
            moved = update.outdated()
            if moved or os.stat(sock).st_ino != ino or not os.path.exists(__file__):
                break
        except OSError:
            break
        for subscriber in [each for each in subscribers if each in ready]:
            drop(subscriber)           # gone, or saying what nothing here reads
        if reads in ready:
            chunk = os.read(reads, 1 << 16)
            if not chunk:
                break                  # the reader is gone
            heard += chunk             # each read framed by its length (`_read`)
            while len(heard) >= 4 and len(heard) >= 4 + int.from_bytes(heard[:4], "big"):
                end = 4 + int.from_bytes(heard[:4], "big")
                body, heard = heard[4:end], heard[end:]
                # when it began, and the read (`_read`): else no read
                stamp = struct.unpack("!d", body[:8])[0] if len(body) > 8 else math.nan
                if not math.isfinite(stamp):
                    continue
                read_at, latest = stamp, body[8:]
                for subscriber in subscribers[:]:
                    try:
                        subscriber.send(b".")
                    except BlockingIOError:
                        pass           # a wake it has yet to read says as much
                    except OSError:
                        drop(subscriber)
        if sub_rx in ready:
            for fd in socket.recv_fds(sub_rx, 1, 1)[1]:
                try:
                    subscriber = socket.socket(fileno=fd)   # refuses, unwritten, what is no socket
                except OSError:
                    os.close(fd)
                    continue
                try:            # before any eviction: one never heard or watched evicts nobody
                    subscriber.setblocking(False)
                    subscriber.send(b"S")
                    watched.register(subscriber, selectors.EVENT_READ)
                except OSError:
                    subscriber.close()
                    continue
                if len(subscribers) >= MAX_SUBSCRIBERS:
                    drop(subscribers[0])
                subscribers.append(subscriber)
        if listener in ready:
            try:
                conn, _ = listener.accept()
            except OSError:
                continue
            if os.fork() == 0:
                for each in (listener, sub_rx, *subscribers):
                    each.close()       # each subscriber the server's alone to let go
                os.close(lock)
                os.close(reads)
                _answer(conn, latest, names, own, sub_tx, read_at=read_at, ino=ino)
            conn.close()
    _unbind(sock, ino)                 # the next menu goes cold rather than wait on this one
    listener.close()
    for subscriber in subscribers:
        subscriber.close()             # each screen hears at once that no wake will come
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)   # the reader waited on: gone before the lock
    try:
        os.kill(reader, signal.SIGTERM)
        os.waitpid(reader, 0)
    except OSError:
        pass                           # gone already
    os.close(lock)
    # the new code's, but for an install stamped ahead of the clock: the next would be as stale
    # as this one, and start another
    if moved and notify.installed_at() <= time.time():
        _start(str(config.REPO))
    os._exit(0)


def _resident():
    """Whatever of the server's memory the host swapped out, back in RAM, read through
    /proc/self/mem: each mapping /proc/self/smaps has anything of in swap, whatever its
    permissions, as a fork shares them.  With nothing swapped it reads its status alone, at each
    wake (`serve`)."""
    try:
        with open("/proc/self/status", "rb") as status:
            if not any(line.startswith(b"VmSwap:") and line.split()[1] != b"0" for line in status):
                return
        spans = []
        with open("/proc/self/smaps", "rb") as smaps:
            for line in smaps:
                field = line.split()
                if not field[0].endswith(b":"):
                    span = field[0]            # a mapping's first line: its addresses
                elif field[0] == b"Swap:" and field[1] != b"0":
                    spans.append(span)
        mem = os.open("/proc/self/mem", os.O_RDONLY)
    except OSError:
        return            # no /proc here: nothing to read it back by
    try:
        for span in spans:
            start, end = (int(edge, 16) for edge in span.split(b"-"))
            try:
                for at in range(start, end, CHUNK):
                    os.pread(mem, min(CHUNK, end - at), at)
            except OSError:
                pass  # gone since the list was read: the rest comes back all the same
    finally:
        os.close(mem)


def _read(out, server=None, stamped=False, looker=None):
    """The reader, forked from `server`: each read framed onto `out` as it lands, `stamped` with
    when it began, under a mark of its own, as the server is unmarked, until the server or its
    pipe is gone.  Its child `looker` is reaped once gone, alone: what a read runs is that
    read's to wait on."""
    import pickle
    import struct
    from . import config, live_sync, menu, owner
    owner.mark("menu reader")
    os.nice(NICE)
    server = os.getppid() if server is None else server
    tracker, kept = live_sync.ChangeTracker(), {}   # `kept`: each seat's row a read reuses
    dirty, due, last_read, last_full, seen = True, 0.0, 0.0, 0.0, None
    while os.getppid() == server:
        if full := time.monotonic() - last_full >= FULL_EVERY:
            last_full = time.monotonic()
            if looker:
                try:
                    if os.waitpid(looker, os.WNOHANG)[0]:
                        looker = None
                except ChildProcessError:
                    looker = None      # already gone (e.g. SIGCHLD ignored): nothing to reap
        moved = tracker.poll(full=full) is not None   # each time, so a read starts after its poll
        with menu._SWITCHES_LOCK:       # a project's feature switches landing, as `Live.recorded`
            switches = [(key, entry["rows"], entry["error"],
                         entry["asked"] if menu.switches_due(entry) else None)
                        for key, entry in menu._SWITCHES.items()]
        now = time.monotonic()          # after the poll: a slow one's time counts toward both waits
        dirty = dirty or moved or switches != seen or now - last_read >= LIST_EVERY
        if dirty and now >= due:
            began = sum(os.times()[:4])    # its CPU, its ended children's with it
            try:
                # when the read begins: a stamp never later than what it sees
                stamp = struct.pack("!d", time.monotonic()) if stamped else b""
                found, _, groups = menu.rows(config.load(), kept=kept)
                frame = stamp + pickle.dumps([found, groups])
            except (config.Error, OSError, ValueError, TypeError, KeyError):
                pass    # as a menu's read: what cannot be read now stays dirty, for later
            else:
                frame = len(frame).to_bytes(4, "big") + frame
                try:
                    while frame:
                        frame = frame[os.write(out, frame):]
                except OSError:
                    os._exit(0)             # the server's end is gone: nobody to read for
                dirty, last_read, seen = False, now, switches
            due = time.monotonic() + (sum(os.times()[:4]) - began) / DUTY
        time.sleep(POLL)
    os._exit(0)


def _environ(items):
    return {key: value for key, sep, value in (item.partition(b"=") for item in items)
            if key and sep}


def _same_env(environ, names, own):
    return [os.fsdecode(environ[key]) if (key := os.fsencode(name)) in environ else None
            for name in names] == own


def _answer(conn, latest, names, own, subs=None, read_at=None, ino=None):
    """In a fork of the server: answer a menu's `read` with `latest`, and its `read_stamped` with
    `read_at`, when that read began, before it, where this checkout and its compared environment
    (`names`, `own`) match, else have the server leave, its socket (`ino`) gone, for a menu that
    opens (`read`) in no seat; hand a screen's `subscribe` to the server on `subs` where they do and
    its code is this one's; stop a seat for `stop` where they do, once its client says go
    (`_stop`).  Never returns."""
    import math
    import signal
    import socket
    import struct
    from . import config, menu
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)   # what a stop starts is waited on
    try:
        conn.settimeout(WAIT)
        fields = _exactly(conn, int.from_bytes(_exactly(conn, 4), "big")).split(b"\0")
        if os.fsdecode(fields[0]) != str(config.REPO):
            raise OSError("not this checkout's")
        if fields[1] in (b"read", b"read_stamped"):
            stamped, environ = fields[1] == b"read_stamped", _environ(fields[2:])
            if not _same_uid(conn):
                pass
            elif not _same_env(environ, names, own):
                if not stamped and not environ.get(os.fsencode(config.SESSION_ENV)):
                    # before the menu hears: the server it starts then waits for this one's lock
                    _unbind(place(str(config.REPO))[1] + ".sock", ino)
                    subs.send(b"L")     # wakes the server, to find it gone
            elif latest and (not stamped or read_at is not None and math.isfinite(read_at)):
                stamp = struct.pack("!d", read_at) if stamped else b""
                frame = os.fsencode(menu.CODE) + b"\0" + stamp + latest
                conn.sendall(len(frame).to_bytes(4, "big") + frame)
        elif fields[1] == b"subscribe":
            if (_same_uid(conn) and len(fields) >= 3 and os.fsdecode(fields[2]) == menu.CODE
                    and _same_env(_environ(fields[3:]), names, own)):
                socket.send_fds(subs, [b"S"], [conn.fileno()])
        elif fields[1] == b"stop":
            # a dry run prints what it would stop, which nobody behind the menu reads
            if (_same_uid(conn) and len(fields) >= 4 and fields[2] and fields[3] == b"0"
                    and _same_env(_environ(fields[4:]), names, own)):
                # where a cold stop runs (`menu.stop_behind`), a PATH's relative entries with it:
                # gone, the client goes cold before any go
                os.chdir(config.REPO)
                conn.sendall(b"R")
                conn.settimeout(None)   # its go or its end: one given up on as it said go is lost
                if _exactly(conn, 1) == b"G":
                    _stop(conn, os.fsdecode(fields[2]), _environ(fields[4:]))
    except (OSError, ValueError, IndexError):
        os._exit(1)        # the client goes cold
    os._exit(0)


def _stop(conn, name, environ):
    """In a fork of the server, once `conn`'s client said go: seat `name` stopped as
    `menu.teardown`'s process stops it, under the client's `environ`, in a session of its own.
    Never returns."""
    from . import config, menu, orch, owner
    conn.close()
    os.setsid()
    # a seat the menu was started in, named, would make the stop of any other a seat's, refused
    # (`config.owner_env`)
    for key in (*_STRIP, config.SESSION_ENV):
        environ.pop(os.fsencode(key), None)
    os.environb.clear()
    os.environb.update(environ)
    owner.mark("seat stop")
    try:
        menu.close_seat(name, False, refused=orch.leave_notice)
    except BaseException:
        sys.excepthook(*sys.exc_info())     # into the server's log, as a cold stop's to nowhere
    os._exit(0)            # Python's teardown would go over all the server holds, for nothing


def _at(act, state, sock):
    """`act`, a socket's `connect` or `bind`, on `state`/`sock`, whatever `state`'s path length,
    without moving cwd or requiring read permission on cwd."""
    target = os.path.join(state, sock)
    if len(os.fsencode(target)) < 100:
        act(target)
        return
    if os.path.isdir("/proc/self/fd"):
        # a descriptor's path under /proc stays short without touching the process's cwd
        dirfd = os.open(state, getattr(os, "O_PATH", os.O_RDONLY) | getattr(os, "O_DIRECTORY", 0))
        try:
            act(f"/proc/self/fd/{dirfd}/{sock}")
        finally:
            os.close(dirfd)
        return
    here = os.open(".", getattr(os, "O_PATH", getattr(os, "O_SEARCH", os.O_RDONLY)))
    try:
        os.chdir(state)
        act(sock)
    finally:
        os.fchdir(here)
        os.close(here)


def _same_uid(conn):
    """Whether `conn`'s peer runs as this effective user: a foreign peer never receives the
    environment or supplies bytes to unpickle."""
    import socket
    import struct
    try:
        if hasattr(socket, "SO_PEERCRED"):
            _, uid, _ = struct.unpack("iII", conn.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII")))
            return uid == os.geteuid()
        if hasattr(socket, "LOCAL_PEERCRED"):
            # Darwin/BSD struct xucred: cr_version (0), cr_uid, cr_ngroups, pad, cr_groups[16]
            version, uid = struct.unpack_from("II", conn.getsockopt(
                getattr(socket, "SOL_LOCAL", 0), socket.LOCAL_PEERCRED,
                struct.calcsize("IIh2x16I")))
            return version == 0 and uid == os.geteuid()
        if sys.platform == "darwin":
            import ctypes
            uid, gid = ctypes.c_uint(), ctypes.c_uint()
            if ctypes.CDLL(None).getpeereid(
                    conn.fileno(), ctypes.byref(uid), ctypes.byref(gid)) == 0:
                return uid.value == os.geteuid()
    except (OSError, AttributeError, struct.error):
        return False
    return False


def _limit(wait):
    """How long a call waits on the server: WAIT, or `wait` where shorter, as a foreground screen
    asks; None, unbounded.  A NaN either side is the limit, for the caller to refuse: `min` keeps
    one only where it comes first, and no wait is shorter than a NaN WAIT.  Comparisons alone,
    as `min`'s: an int past a float's range compares exactly where a conversion would overflow."""
    if wait is None or WAIT is None:
        return WAIT if wait is None else wait
    return wait if wait != wait or wait < WAIT else WAIT


def _ask(conn, *words, environ=os.environb, wait=None):
    """`conn` connected to this checkout's warm server, and `words` sent it with `environ`, this
    process's unless given, once the server runs as this user, within `_limit(wait)`: the
    deadline for its answer (None with no limit); else OSError."""
    from . import config
    limit = _limit(wait)
    if limit is not None and not (limit > 0):
        raise TimeoutError("timed out")
    deadline = None if limit is None else time.monotonic() + limit
    repo = str(config.REPO)
    state, name = place(repo)
    conn.settimeout(limit)
    _at(conn.connect, state, name + ".sock")
    if not _same_uid(conn):
        raise PermissionError("not this user's")
    # NUL is in no variable
    data = b"\0".join([os.fsencode(repo), *words, *(os.fsencode(key) + b"=" + os.fsencode(value)
                                                    for key, value in environ.items())])
    if deadline is not None:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("timed out")
        conn.settimeout(left)
    conn.sendall(len(data).to_bytes(4, "big") + data)
    return deadline


def latest(code, wait=None, dry_run=False):
    """The warm server's last read, where this checkout, its compared environment, this user and
    `code` match and the server answers within `_limit(wait)`; else None, and a server of another
    environment may leave (`_answer`), but for a `dry_run`, which starts none in its place."""
    got = _last(code, wait, b"read_stamped" if dry_run else b"read")
    return got[0] if got else None


def latest_stamped(code, wait=None):
    """`latest`'s (read, read_at): read_at when the server's reader began that read, on this
    host's monotonic clock, for a menu to keep the newer of it and its own read; else None."""
    return _last(code, wait, b"read_stamped")


def _last(code, wait, word):
    """The warm server's answer to `word`, `read` or `read_stamped`, as (read, read_at), read_at
    None for `read`, under `latest`'s rule; else None."""
    import math
    import pickle
    import socket
    import struct
    limit = _limit(wait)
    if limit is not None and not (limit > 0):
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            deadline = _ask(conn, word, wait=limit)
            size = int.from_bytes(_exactly(conn, 4, deadline), "big")
            made, sep, body = _exactly(conn, size, deadline).partition(b"\0")
            if not sep or made != os.fsencode(code):
                return None
            read_at = None
            if word == b"read_stamped":
                read_at, body = struct.unpack("!d", body[:8])[0], body[8:]
                if not math.isfinite(read_at):
                    return None
            read = pickle.loads(body)
    # no server, silent, other checkout/env/user, or bytes that are no stamp or read
    except Exception:
        return None
    return (read, read_at) if isinstance(read, list) and len(read) == 2 else None


def subscribe(code, wait=None):
    """A non-blocking socket the warm server sends b"." on at each new read, for `latest`, where
    this checkout, its compared environment, this user and `code` match and the server answers
    within `_limit(wait)`; else None.  The server lets it go, and it reads EOF, once the server
    leaves or MAX_SUBSCRIBERS newer ones came."""
    import socket
    limit = _limit(wait)
    # NUL would end the code the server compares and start the environment
    if (not isinstance(code, str) or "\0" in code
            or (limit is not None and not (limit > 0))):
        return None
    conn, keep = None, False
    try:
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if _exactly(conn, 1, _ask(conn, b"subscribe", os.fsencode(code), wait=limit)) != b"S":
            return None
        conn.setblocking(False)
        keep = True
        return conn
    # no server, silent, other checkout/env/user/code, no descriptor left, or a code no bytes spell
    except (OSError, ValueError):
        return None
    finally:
        if conn and not keep:
            conn.close()


def stop_seat(name, dry_run=False, wait=None):
    """Seat `name` stopped by a fork of the warm server, its imports done, as `menu.teardown`'s
    process stops it, where this checkout, its compared environment and this user match and the
    server is ready within `_limit(wait)`: True once that fork is told to go; else False, nothing
    stopped there, for the caller to stop it cold."""
    import socket
    from . import config, owner
    limit = _limit(wait)
    # a dry run prints what it would stop, which nobody behind the menu reads; NUL would end the
    # name the server stops and start the environment
    if (dry_run or not isinstance(name, str) or not name or "\0" in name
            or (limit is not None and not (limit > 0))):
        return False
    went = False
    try:
        # as `menu.stop_behind` starts its process, before any connection: a manifest that fails
        # it is left to the cold stop, never met after go
        environ = owner.unmarked(config.owner_env())
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            deadline = _ask(conn, b"stop", os.fsencode(name), b"0", environ=environ, wait=limit)
            if _exactly(conn, 1, deadline) == b"R":
                conn.sendall(b"G")
                went = True     # the stop is the fork's from here: nothing goes cold after
    # a manifest of any shape, no server, silent, other checkout/env/user, a name no bytes spell,
    # or a close failing once the fork has its go
    except Exception:
        pass
    return went


if __name__ == "__main__":
    REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    if sys.argv[1:] in (["serve"], ["look"]):
        import fcntl
        state, base = place(REPO)
        alone = sys.argv[1] == "look"
        try:
            os.chdir(state)
            if alone:                  # until it leaves: a POSIX lock, which no look it forks holds
                mine = os.open(base + "-hook.lock", os.O_RDWR | os.O_CREAT, 0o600)
                fcntl.lockf(mine, fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock = os.open(base + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    # held with no socket: by one leaving, whose place this takes, or coming up
                    if alone or os.path.lexists(base + ".sock"):
                        raise
                time.sleep(POLL)
        except OSError:
            sys.exit(0)                # one is up already
        sys.path[0] = REPO             # the package, not this directory's modules by bare names
        if alone:
            hook, ino = _bind(hook_name(base))
            os.close(lock)             # the server's, held only to bind: a menu's may come up
            from agentkit import looker
            looker.serve(hook, ino, reader=0)
        from agentkit import warm
        warm.serve(lock)
