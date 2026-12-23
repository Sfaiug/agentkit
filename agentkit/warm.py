"""`Ctrl-b m`'s menu, warm: its first frame drawn by a process that was up before the key.

A cold `ak attach --overlay` starts Python, imports the menu and reads every seat, run and plan
before it draws: a second or more on a busy host.  `serve` is up with the imports done, one per
HOME and checkout, and beside it a reader keeps the last read of the seats (`menu.rows`), read
again within POLL of what a read reads changing (`live_sync.ChangeTracker`), at most DUTY of
one core.  The popup's `client`, Python without its site or agentkit, hands the server the
popup's terminal, directory, environment and words over a socket in STATE; the server forks a
menu onto that terminal under a fork that waits for it and hands the client its code.  The menu
draws the last read at once and reads again behind it, as a menu back from a seat does
(`menu.Live.back`), where the popup's environment is the reader's in what a seat's is made of
(`orch.seat_env`), or a read begun after, where what it reads moved since that one began
(`_prime_fresh`).  A menu started from a shell asks the server for that last read over the same
socket (`latest`), under the same checkout and environment rule and only for its own code, drawing
it at once and reading again behind it too.  An open screen subscribes over that socket as well
(`subscribe`), under the same rule, and hears a byte at each new read, to ask `latest` for it rather
than poll.  `stop_seat` stops a seat through that socket, under the same rule, in a fork with the
imports done.  The menu leads a session of its own, which takes the terminal once the client lets it
go (`_take_terminal`): what the menu runs, a login, opens /dev/tty and hears the terminal's
signals, a resize, a hang-up, a Ctrl-C, as on a terminal of its own; the client forwards to the
menu's process group whatever signal still reaches it.  The reader parses the runs before it
forks the looker (`looker`), so both reuse the same parse of each unchanged run.json (`parsed`).

Anything amiss goes cold: with no server, or one silent for WAIT, the client runs `bin/ak`.  It,
or a menu from a shell, then starts a server where an install is stamped -- only there can one
tell its code is old (`update.outdated`).  A server leaves once the install is newer than its
code, starting the next, or once its socket is not its own or its checkout is gone: an update
never serves old code, and a dead server costs one slow open, never a broken one.  It stays one
thread, so each fork is a whole copy of it: the reads, whose feature switches run in threads of
their own, are the reader's, a process apart.  And it stays in memory (`_resident`): a server idle
for hours is what a busy host swaps out first, and a menu forked from it read it back page by
page before its first frame, most of a second.  This file is the client too, run as a script, so
nothing above `serve` imports agentkit.  To swap popups without exiting, a menu uses
`claim_release`, `can_release`, `release_client`, `reattach`, `set_client`, `hand_popup` and `finish`.
"""

import os
import sys
import time

WAIT = 1.0      # how long a client waits on the server before it goes cold
CHUNK = 1 << 20  # how much of its memory the server reads back at a time (`_resident`)
# The owner, 13 Dec 2026, chose to keep this 50 ms four-stat check (plus the popup's instant
# nudge pipe) and drop OS-level inotify/kqueue watching: ~0.1 ms per check, identical on Linux
# and macOS, without ctypes/symlink-TOCTOU/kqueue complexity.
POLL = 0.05     # how often the reader looks for news: four stats (`live_sync.ChangeTracker`)
FULL_EVERY = 1.0   # ... and how often every file's: a change within a stamp's grain moves none
LIST_EVERY = 5.0   # ... and the longest between reads: tmux's sessions move no file of ak's
DUTY = 0.25     # the reader's share of one core at most: a read's CPU / DUTY before the next
NICE = 10       # ... and it gives way to the rest of the host meanwhile
FRESH_WAIT = 0.35   # how long a popup waits for a read begun after what it found moved
MAX_SUBSCRIBERS = 64   # the most screens a server wakes (`subscribe`): the oldest goes for another
# What the terminal signals the process in its session, the client, and the menu has to hear.
FORWARDED = ("SIGWINCH", "SIGHUP", "SIGTERM", "SIGINT", "SIGQUIT", "SIGTSTP", "SIGCONT")
_PRIMED = None  # in a forked menu: the reader's last read, for its first frame
_RELEASE_FD = _CLIENT_CONN = None  # popup release pipe / current reattached client socket
MARK = "AK_OWNER"   # what an `ak` command marks all it starts with (`owner`): the client's too
TMUX_OWNER = "AK_TMUX_OWNER"   # the seat that tagged a side session (`guard`), no start of ak's
READ = "AK_MENU_READ"   # the descriptor a menu starting itself again leaves its last read on
COLD = "AK_WARM_COLD"   # set by `cold` so a popup fallen back from the server never waits again
POPUP_SWAP_ENV, POPUP_REATTACH_ENV, RELEASE_ENV, CLIENT_FD_ENV = (
    "AGENTKIT_POPUP_SWAP", "AGENTKIT_POPUP_REATTACH", "AK_POPUP_RELEASE_FD", "AK_POPUP_CLIENT_FD")
_STRIP = (MARK, TMUX_OWNER, COLD, POPUP_SWAP_ENV, POPUP_REATTACH_ENV, RELEASE_ENV, CLIENT_FD_ENV)


def place(repo):
    """STATE, spelled from $HOME as config spells it, since the client imports no config, and
    the name checkout `repo`'s socket, lock and log share in it."""
    import zlib
    return (os.path.join(os.path.expanduser("~"), ".agentkit", "state"),
            "menu-%08x" % zlib.crc32(os.fsencode(repo)))


def hook_name(base):
    # A looker from an earlier install can still wake and unlink base + ".look".
    return base + "-hook.look"


def _forward(pid):
    import _signal
    def forward(number, _frame):
        try:
            os.kill(-pid, number)   # the menu's group: it and what it runs
        except OSError:
            pass                 # it has ended: its code is on the way
    for signame in FORWARDED:
        _signal.signal(getattr(_signal, signame), forward)


def _let_terminal_go():
    """The terminal on 0 no longer this process's controlling terminal, nor its session's where
    it leads that session, as a popup's command does (`orch.popup_command`): one a menu's own
    session can take (`_take_terminal`).  A leader letting it go hangs up its foreground group,
    itself alone here, which ignores that."""
    import _signal
    hup = _signal.signal(_signal.SIGHUP, _signal.SIG_IGN)
    try:
        import fcntl, termios
        fcntl.ioctl(0, termios.TIOCNOTTY)
    except (AttributeError, OSError):
        pass                     # not its controlling terminal: none to let go
    finally:
        _signal.signal(_signal.SIGHUP, hup)


def _take_terminal():
    """The terminal on 0 the controlling terminal of the session this process leads, where no
    other session holds it (`_let_terminal_go`)."""
    try:
        import fcntl, termios
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    except (AttributeError, OSError):
        pass                     # held still, by the session of a shell the client runs
                                 # under: it forwards the terminal's signals (`_forward`)


def client(repo, argv, sock=None):
    """The popup's command: `ak <argv>` from the warm server, else from `bin/ak` (`cold`)."""
    import _socket
    folder, target = os.path.split(sock) if sock is not None else place(repo)
    target = target if sock is not None else target + ".sock"
    here = conn = None
    try:
        here = os.open(".", getattr(os, "O_PATH", getattr(os, "O_SEARCH", os.O_RDONLY)))
        if folder:
            os.chdir(folder)         # the socket by its name: a sandbox's path is past 108 bytes
        conn = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        conn.settimeout(WAIT)
        conn.connect(target)
        # NUL is in no argument and no variable
        data = b"\0".join([os.fsencode(repo), b"%d" % len(argv), *map(os.fsencode, argv),
                           *(key + b"=" + value for key, value in os.environb.items())])
        data = len(data).to_bytes(4, "big") + data
        fds = b"".join(fd.to_bytes(4, sys.byteorder) for fd in (0, 1, 2, here))   # C ints
        sent = conn.sendmsg([data], [(_socket.SOL_SOCKET, _socket.SCM_RIGHTS, fds)])
        conn.sendall(data[sent:])
        ready = _exactly(conn, 5)
        if ready[:1] != b"R":
            raise OSError("refused")
        pid = int.from_bytes(ready[1:], "big")
        if pid <= 1 or pid >= 1 << 31 or pid == os.getpgrp():
            raise OSError("bad pid")
        _let_terminal_go()
        _forward(pid)
        conn.sendall(b"G")       # the terminal is the menu's from here: nothing goes cold after
    except OSError:
        if sock is not None:
            os._exit(1)
        if hasattr(conn, "close"):
            conn.close()
        if here is not None:
            os.fchdir(here)
            os.close(here)
        cold(repo, argv, folder)
    conn.settimeout(None)
    try:
        code = conn.recv(1)
    except OSError:
        code = b""
    os._exit(code[0] if code else 1)   # none: the server went before its menu ended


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


def _wait_code(pid):
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    return (code if code >= 0 else 128 - code) & 0xFF


def cold(repo, argv, state):
    """`bin/ak <argv>` here, as the popup ran it before there was a server, and a server for the
    next popup where an install is stamped, in a session of its own.  Never returns."""
    if os.path.exists(os.path.join(state, "installed-at")):
        _start(repo)
    os.environ[COLD] = "1"   # the popup already waited on the server: no second wait in `latest`
    cmd = [sys.executable, os.path.join(repo, "bin", "ak"), *argv]
    if POPUP_SWAP_ENV not in os.environ:
        _take_terminal()         # back, where `client` let it go to a server that then failed
        os.execv(sys.executable, cmd)
    _let_terminal_go()
    import _signal
    sigs = [getattr(_signal, name) for name in FORWARDED]
    swap_r, swap_w = os.pipe()
    old_mask = _signal.pthread_sigmask(_signal.SIG_BLOCK, sigs)
    old_chld = _signal.signal(_signal.SIGCHLD, _signal.SIG_DFL)
    pid = os.fork()
    if pid == 0:
        os.close(swap_r)
        os.setsid()              # own session & pgrp so releasing this popup leaves the menu up
        _take_terminal()
        os.write(swap_w, b"R")
        _signal.signal(_signal.SIGCHLD, old_chld)
        _signal.pthread_sigmask(_signal.SIG_SETMASK, old_mask)
        os.set_inheritable(swap_w, True)
        os.environ[RELEASE_ENV] = str(swap_w)
        os.execv(sys.executable, cmd)
    os.close(swap_w)
    ready = os.read(swap_r, 1)   # wait for setsid() before forwarding signals to -pid
    _forward(pid)
    _signal.pthread_sigmask(_signal.SIG_SETMASK, old_mask)
    swap = os.read(swap_r, 1) if ready == b"R" else b""
    os.close(swap_r)
    os._exit(0 if swap == b"S" else _wait_code(pid))


def _start(repo):
    """A server, unmarked: it outlives whatever `ak` started it.  Beside another it ends at once."""
    try:
        os.posix_spawn(sys.executable,
                       [sys.executable, os.path.join(repo, "agentkit", "warm.py"), "serve"],
                       {key: value for key, value in os.environ.items() if key not in _STRIP},
                       setsid=True,
                       file_actions=[(os.POSIX_SPAWN_OPEN, fd, os.devnull, os.O_RDWR, 0)
                                     for fd in (0, 1, 2)])
    except (OSError, NotImplementedError):
        pass             # the menu opens all the same, and the next one starts one


def _send_code(conn, code):
    try:
        try:
            conn.sendall(bytes([(code if code >= 0 else 128 - code) & 0xFF]))
        finally:
            conn.close()
    except OSError:
        pass


def claim_release():
    """Claim `RELEASE_ENV` / `CLIENT_FD_ENV` from a swap popup or exec with O_CLOEXEC."""
    global _RELEASE_FD, _CLIENT_CONN
    try:
        fd = int(os.environ.pop(RELEASE_ENV))
        if fd >= 0:
            os.set_inheritable(fd, False)
            _RELEASE_FD = fd
    except (KeyError, ValueError, OSError):
        pass
    try:
        fd = int(os.environ.pop(CLIENT_FD_ENV))
        if fd >= 0:
            import socket
            os.set_inheritable(fd, False)
            _CLIENT_CONN = socket.socket(fileno=fd)
    except (KeyError, ValueError, OSError):
        pass


def hand_popup():
    """Env additions marking `_RELEASE_FD` and `_CLIENT_CONN` inheritable across `os.execve`."""
    out = {}
    for key, fd in ((RELEASE_ENV, _RELEASE_FD),
                    (CLIENT_FD_ENV, _CLIENT_CONN.fileno() if _CLIENT_CONN is not None else -1)):
        if fd is not None and fd >= 0:
            try:
                os.set_inheritable(fd, True)
                out[key] = str(fd)
            except OSError:
                pass
    return out


def can_release():
    """Whether this menu has a popup client to let go (`claim_release`, `set_client`)."""
    return _RELEASE_FD is not None or _CLIENT_CONN is not None


def set_client(conn):
    """Record the current reattached popup client socket to close on swap or exit."""
    global _CLIENT_CONN
    _CLIENT_CONN = conn


def finish(code):
    """Send exit `code` to the current reattached popup client, if any, and close it."""
    global _CLIENT_CONN
    conn, _CLIENT_CONN = _CLIENT_CONN, None
    if conn is not None:
        _send_code(conn, code)


def release_client():
    """Release the current popup client with exit 0 while keeping this menu process alive."""
    global _RELEASE_FD
    finish(0)
    fd, _RELEASE_FD = _RELEASE_FD, None
    if fd is not None:
        try:
            try:
                os.write(fd, b"S")
            finally:
                os.close(fd)
        except OSError:
            pass


def primed():
    """The reader's last read, once, in a menu the server forked; None in any other."""
    global _PRIMED
    taken, _PRIMED = _PRIMED, None
    return taken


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


def serve(lock):
    """The warm server, holding `lock`, its checkout's, until it leaves (see above)."""
    import selectors
    import signal
    import socket
    # the menu, and what `menu.main` and its fork (`_menu`) import on the way to its first frame
    from . import config, macbridge, menu, notify, orch, record, terminal, update, watch  # noqa: F401
    import math, pickle, pkgutil, runpy, struct  # noqa: E401, F401
    config.load()                      # what it parses with, imported once here
    for name in (config.SESSION_ENV, "TMUX", "TMUX_PANE", terminal.PAD_ENV, orch.MENU_ENV, *_STRIP):
        os.environ.pop(name, None)     # the popup's that started it: no seat is the reader's
    # each `ak` marks itself (`MARK`) and drops any seat's tag (`TMUX_OWNER`), so neither is the
    # reader's to match
    names = sorted(set(orch.seat_env("", "")) - {config.SESSION_ENV, MARK, TMUX_OWNER})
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
    nudge_r, nudge_w = os.pipe()       # a popup's nudge (`_prime_fresh`), never one waited on
    os.set_blocking(nudge_r, False)
    os.set_blocking(nudge_w, False)
    server = os.getpid()               # before the fork: a reader orphaned at once would take 1
    reader = os.fork()
    if reader == 0:
        listener.close()
        os.close(lock)
        os.close(reads)
        os.close(nudge_w)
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
                os.close(nudge_r)
                from . import looker
                looker.serve(hook, hook_ino, reader, server)
            hook.close()
        _read(written, server, stamped=True, nudge=nudge_r, with_stamp=True, looker=looker_pid)
    if hook is not None:
        hook.close()
    os.close(written)
    os.close(nudge_r)
    # Made after the reader's fork so only the server and its menus hold them. A menu hands
    # the server each subscriber it lets in (`_menu`).
    sub_rx, sub_tx = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    subscribers = []                   # oldest first
    watched = selectors.DefaultSelector()   # no FD_SETSIZE cap on its descriptors, as select has
    for each in (listener, reads, sub_rx):
        watched.register(each, selectors.EVENT_READ)

    def drop(subscriber):
        subscribers.remove(subscriber)
        watched.unregister(subscriber)
        subscriber.close()

    signal.signal(signal.SIGCHLD, signal.SIG_IGN)   # each menu's fork reaped as it ends
    latest, read_at, latest_stamp, heard, moved = None, None, None, b"", False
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
                # when it began, what it began on, sized, and the read (`_read`): else no read
                stamp, size = struct.unpack("!dI", body[:12]) if len(body) >= 12 else (math.nan, 0)
                if not math.isfinite(stamp) or not 0 < size < len(body) - 12:
                    continue
                try:
                    began_on = pickle.loads(body[12:12 + size])
                except Exception:      # bytes that are no stamp can raise anything out of pickle
                    continue
                read_at, latest_stamp, latest = stamp, began_on, body[12 + size:]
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
                _menu(conn, latest, names, own, sub_tx, read_at=read_at,
                      latest_stamp=latest_stamp, nudge_w=nudge_w)
            conn.close()
    try:
        if os.stat(sock).st_ino == ino:
            os.unlink(sock)            # the next popup goes cold rather than wait on this one
    except OSError:
        pass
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
    os.close(nudge_w)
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


def _read(out, server=None, stamped=False, nudge=None, with_stamp=False, looker=None):
    """The reader, forked from `server`: each read framed onto `out` as it lands, `stamped` with
    when it began and `with_stamp` with what it began on (`live_sync.quick_stamp`), under a mark
    of its own, as the server is unmarked, until the server or its pipe is gone.  A byte on
    `nudge` wakes it to read at once, its share's wait aside (`_prime_fresh`).  Its child `looker`
    is reaped once gone, alone: what a read runs is that read's to wait on."""
    import pickle
    import selectors
    import struct
    from . import config, live_sync, menu, owner
    owner.mark("menu reader")
    os.nice(NICE)
    server = os.getppid() if server is None else server
    tracker, kept = live_sync.ChangeTracker(), {}   # `kept`: each seat's row a read reuses
    dirty, due, last_read, last_full, seen = True, 0.0, 0.0, 0.0, None
    while os.getppid() == server:
        urgent = nudge is not None and _drain_nudge(nudge)
        if full := urgent or time.monotonic() - last_full >= FULL_EVERY:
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
        dirty = dirty or urgent or moved or switches != seen or now - last_read >= LIST_EVERY
        if dirty and (urgent or now >= due):
            began = sum(os.times()[:4])    # its CPU, its ended children's with it
            try:
                # when the read begins: a stamp never later than what it sees
                stamp = struct.pack("!d", time.monotonic()) if stamped else b""
                if with_stamp:
                    began_on = pickle.dumps(live_sync.quick_stamp())
                    stamp += len(began_on).to_bytes(4, "big") + began_on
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
        if nudge is None:
            time.sleep(POLL)
            continue
        try:        # no FD_SETSIZE cap on its descriptor, as select has
            with selectors.DefaultSelector() as waits:
                waits.register(nudge, selectors.EVENT_READ)
                waits.select(POLL)
        except (OSError, ValueError):
            time.sleep(POLL)
    os._exit(0)


def _drain_nudge(nudge):
    """Whether a popup nudged the reader since it last looked, the nudges waiting read."""
    try:
        return bool(os.read(nudge, 4096))
    except OSError:
        return False            # BlockingIOError: none


def _environ(items):
    return {key: value for key, sep, value in (item.partition(b"=") for item in items)
            if key and sep}


def _same_env(environ, names, own):
    return [os.fsdecode(environ[key]) if (key := os.fsencode(name)) in environ else None
            for name in names] == own


def _menu(conn, latest, names, own, subs=None, read_at=None, latest_stamp=None, nudge_w=None):
    """In a fork of the server: answer a shell menu's `read` with `latest`, and its
    `read_stamped` with `read_at`, when that read began, before it, where this checkout and its
    compared environment (`names`, `own`) match; hand a screen's `subscribe` to the server
    on `subs` where they do and its code is this one's; stop a seat for `stop` where they do,
    once its client says go (`_stop`); else run the popup's menu in a fork of
    this one, on the client's terminal, its first frame `latest` under the same rule or fresher
    (`_prime_fresh`), while this one waits and tells the client its code.  Never returns."""
    import math
    import runpy
    import signal
    import socket
    import struct
    from . import config, menu as menu_mod
    global _PRIMED, _RELEASE_FD
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)   # the menu waited on, and what it starts
    try:
        conn.settimeout(WAIT)
        head, fds, _, _ = socket.recv_fds(conn, 4, 4)   # the descriptors come with its first
        head += _exactly(conn, 4 - len(head))            # byte, its length in its first four
        fields = _exactly(conn, int.from_bytes(head, "big")).split(b"\0")
        if len(fds) != 4 and nudge_w is not None:
            os.close(nudge_w)       # only a popup's menu nudges the reader (`_prime_fresh`)
        if os.fsdecode(fields[0]) != str(config.REPO):
            raise OSError("not this checkout's")
        if not fds and fields[1] in (b"read", b"read_stamped"):
            stamped = fields[1] == b"read_stamped"
            if (latest and (not stamped or read_at is not None and math.isfinite(read_at))
                    and _same_uid(conn) and _same_env(_environ(fields[2:]), names, own)):
                stamp = struct.pack("!d", read_at) if stamped else b""
                frame = os.fsencode(menu_mod.CODE) + b"\0" + stamp + latest
                conn.sendall(len(frame).to_bytes(4, "big") + frame)
            os._exit(0)
        if not fds and fields[1] == b"subscribe":
            if (_same_uid(conn) and len(fields) >= 3 and os.fsdecode(fields[2]) == menu_mod.CODE
                    and _same_env(_environ(fields[3:]), names, own)):
                socket.send_fds(subs, [b"S"], [conn.fileno()])
            os._exit(0)
        if not fds and fields[1] == b"stop":
            # a dry run prints what it would stop, which nobody behind the popup reads
            if (_same_uid(conn) and len(fields) >= 4 and fields[2] and fields[3] == b"0"
                    and _same_env(_environ(fields[4:]), names, own)):
                # where a cold stop runs (`menu.stop_behind`), a PATH's relative entries with it:
                # gone, the client goes cold before any go
                os.chdir(config.REPO)
                conn.sendall(b"R")
                conn.settimeout(None)   # its go or its end: one given up on as it said go is lost
                if _exactly(conn, 1) == b"G":
                    _stop(conn, os.fsdecode(fields[2]), _environ(fields[4:]))
            os._exit(0)
        count = int(fields[1])
        if len(fds) != 4:
            raise OSError("not this checkout's")
        go, went = os.pipe()
        swap_r, swap_w = os.pipe()
        menu = os.fork()
        if menu:
            os.close(go)
            os.close(swap_w)
            if os.read(swap_r, 1) != b"R":   # its own session, before the client signals it
                raise OSError("no menu")
            conn.sendall(b"R" + menu.to_bytes(4, "big"))
            if _exactly(conn, 1) != b"G":
                raise OSError("not taken")
            os.write(went, b"G")
            os.close(went)
    except (OSError, ValueError, IndexError):
        os._exit(1)        # the client goes cold, and a menu not told to go ends unseen
    if menu:
        for fd in (*fds, nudge_w):
            os.close(fd)   # the terminal is the menu's, and so is the reader's nudge
        swap = os.read(swap_r, 1)
        os.close(swap_r)
        _send_code(conn, 0 if swap == b"S" else _wait_code(menu))
        if swap == b"S":
            os.waitpid(menu, 0)
        os._exit(0)
    os.setsid()            # a session of its own, to take the terminal (`_take_terminal`)
    os.write(swap_w, b"R")
    conn.close()
    os.close(went)
    os.close(swap_r)
    if os.read(go, 1) != b"G":
        os._exit(1)
    os.close(go)
    _RELEASE_FD = swap_w
    for number, fd in enumerate(fds[:3]):
        os.dup2(fd, number)
    _take_terminal()
    try:
        os.fchdir(fds[3])
    except OSError:
        pass
    for fd in fds:
        os.close(fd)
    environ = _environ(fields[2 + count:])
    environ.pop(os.fsencode(RELEASE_ENV), None)
    environ.pop(os.fsencode(CLIENT_FD_ENV), None)
    os.environb.clear()
    os.environb.update(environ)
    sys.argv = [str(config.REPO / "bin" / "ak"), *map(os.fsdecode, fields[2:2 + count])]
    if latest and _same_env(environ, names, own):
        _PRIMED = _prime_fresh(latest, latest_stamp, nudge_w, menu_mod.CODE)
    else:
        os.close(nudge_w)
    sys.stdout.reconfigure(line_buffering=True)   # a terminal's now, as a cold menu's is
    try:
        runpy.run_path(sys.argv[0], run_name="__main__")
        code = 0
    except SystemExit as exc:
        code = 0 if exc.code is None else exc.code if isinstance(exc.code, int) else 1
    except BaseException:
        sys.excepthook(*sys.exc_info())
        code = 1
    try:
        sys.stdout.flush()
    except (OSError, ValueError):
        pass               # the terminal went with the popup
    finish(code)
    os._exit(code)         # Python's teardown would go over all the server holds, for nothing


def _prime_fresh(latest, latest_stamp, nudge_w, code):
    """A popup menu's first frame once its client said go: `latest`, begun on `latest_stamp`,
    where nothing it reads moved since (`live_sync.quick_stamp`); else the first read begun after
    this saw that, the reader nudged on `nudge_w` for one, where it lands within FRESH_WAIT."""
    import pickle
    import selectors
    from . import live_sync
    try:
        if latest_stamp is None or live_sync.quick_stamp() == latest_stamp:
            return pickle.loads(latest)
        deadline = time.monotonic() + FRESH_WAIT
        sub = subscribe(code, wait=FRESH_WAIT)    # before the nudge: the read it makes wakes it
        need_after = time.monotonic()             # a read begun later sees what moved
        try:
            os.write(nudge_w, b"!")
        except OSError:
            pass                # a full pipe holds a nudge already
    finally:
        os.close(nudge_w)
    try:        # the clock read after each step that can block: none left, the wait is over
        while (left := deadline - time.monotonic()) > 0:
            got = latest_stamped(code, wait=left)
            if time.monotonic() >= deadline:
                break                   # landed too late to draw
            if got is not None and got[1] >= need_after:
                return got[0]
            if sub is None:
                break
            with selectors.DefaultSelector() as waits:   # no FD_SETSIZE cap, as select has
                waits.register(sub, selectors.EVENT_READ)
                if (left := deadline - time.monotonic()) <= 0:
                    break
                woken = waits.select(left)
            if woken and time.monotonic() < deadline and not sub.recv(4096):
                break                   # let go: no wake will come
    except (OSError, ValueError):
        pass                    # a wait cut short: the last read it is
    finally:
        if sub is not None:
            sub.close()
    return pickle.loads(latest)


def _stop(conn, name, environ):
    """In a fork of the server, once `conn`'s client said go: seat `name` stopped as
    `menu.teardown`'s process stops it, under the client's `environ`, in a session of its own.
    Never returns."""
    from . import config, menu, orch, owner
    conn.close()
    os.setsid()
    # the popup's own seat, named, would make the stop of any other a seat's, refused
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
    # NUL is in no variable, as in `client`
    data = b"\0".join([os.fsencode(repo), *words, *(os.fsencode(key) + b"=" + os.fsencode(value)
                                                    for key, value in environ.items())])
    if deadline is not None:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("timed out")
        conn.settimeout(left)
    conn.sendall(len(data).to_bytes(4, "big") + data)
    return deadline


def latest(code, wait=None):
    """The warm server's last read, where this checkout, its compared environment, this user and
    `code` match and the server answers within `_limit(wait)`; else None, and the live checkout
    starts one."""
    if os.environ.pop(COLD, None):
        return None
    got = _last(code, wait, b"read")
    if got:
        return got[0]
    from . import config, notify, update
    if notify.installed_at() and update.publishes():
        _start(str(config.REPO))
    return None


def latest_stamped(code, wait=None):
    """`latest`'s (read, read_at): read_at when the server's reader began that read, on this
    host's monotonic clock, for a menu to keep the newer of it and its own read; else None.  A
    popup's fallback (`COLD`) stays, for the `latest` its menu asks first."""
    return None if os.environ.get(COLD) else _last(code, wait, b"read_stamped")


def _last(code, wait, word):
    """The warm server's answer to `word`, `read` for `latest` or `read_stamped` for
    `latest_stamped`, as (read, read_at), read_at None for `read`, under `latest`'s rule; else
    None."""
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
    if (not isinstance(code, str) or "\0" in code or os.environ.get(COLD)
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
    # a dry run prints what it would stop, which nobody behind the popup reads; NUL would end the
    # name the server stops and start the environment
    if (dry_run or not isinstance(name, str) or not name or "\0" in name or os.environ.get(COLD)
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
    if sys.argv[1:] == ["serve"]:
        import fcntl
        state, base = place(REPO)
        try:
            lock = os.open(os.path.join(state, base + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            sys.exit(0)                # one is up already
        sys.path[0] = REPO             # the package, not this directory's modules by bare names
        from agentkit import warm
        warm.serve(lock)
    if sys.argv[1:] == ["reattach"]:
        client(REPO, [], sock=os.environ.get(POPUP_REATTACH_ENV, ""))
    client(REPO, sys.argv[1:])
