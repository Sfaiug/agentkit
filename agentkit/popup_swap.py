"""Controller for `Ctrl-b m` floating popup swaps (`orch.FLOAT`).

Hides the swap loop, session `mouse` refcounting/lock (`ak-mouse<S>`), tmux quoting (`tmux_word`,
`tmux_literal`), and linked-session client-switch retry so a popup that does not swap spawns no
controller and makes no extra tmux calls.  Runs bare under `python3 -S -I`, so agentkit is
imported only by the menu's side, `plain`.
"""

import contextlib, os, secrets, stat, subprocess, sys

SWAP_ENV, REATTACH_ENV, RETRY_LIMIT = "AGENTKIT_POPUP_SWAP", "AGENTKIT_POPUP_REATTACH", 5
HANDOFF_WAIT = 10.0  # how long a menu waits for the popup it asked for to reattach
_PLAIN = False       # a `plain` is open: one inside it is already plain
_CODE = sys._getframe().f_code


def tmux_word(text):
    """One word of a tmux config line: single-quoted unless `'`, else double-quoted."""
    if "'" not in text: return f"'{text}'"
    for ch in ("\\", '"', "$", "#"): text = text.replace(ch, "\\" + ch)
    return f'"{text}"'


def tmux_literal(word):
    """Escape a trailing `;` so tmux CLI does not treat it as a command separator."""
    return word[:-1] + "\\;" if word.endswith(";") else word


def _run(tmux, *args, env=None):
    return subprocess.run([tmux, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env)


def _client_session(tmux, client, key="client_name", env=None):
    if not client: return None
    p = _run(tmux, "list-clients", "-F", f"#{{session_id}}\t#{{{key}}}", env=env)
    return next((s for l in (p.stdout.splitlines() if p.returncode == 0 else ())
                 for s, sep, n in (l.partition("\t"),) if sep and s and n == client), None)


def _mouse(tmux, session, off=True, client=None):
    """Hold session `mouse off` (`off`) or release one ref under lock; with `client`, None
    unless that client is on `session`."""
    lock = f"ak-mouse{session}"
    if _run(tmux, "wait-for", "-L", lock).returncode != 0: return False
    opt = lambda k: (p.stdout.strip() if (p := _run(tmux, "show-options", "-qv", "-t", session, k)).returncode == 0 else None)
    s, u = (lambda *a: ("set-option", "-t", session, *a)), (lambda k: ("set-option", "-qu", "-t", session, k))
    try:
        if client is not None and _client_session(tmux, client) != session: return None
        if (cur := opt("@ak_mouse_off")) is None: return False
        n = int(cur) if cur.isdigit() else (0 if off else 1)
        if off:
            if n == 0 and (prior := opt("mouse")) is None: return False
            save = ((*s("@ak_was_mouse", prior), ";") if prior else (*u("@ak_was_mouse"), ";")) if n == 0 else ()
            return _run(tmux, *save, *s("mouse", "off"), ";", *s("@ak_mouse_off", str(n + 1))).returncode == 0
        if n > 1: return _run(tmux, *s("@ak_mouse_off", str(n - 1))).returncode == 0
        was = opt("@ak_was_mouse")
        put = (*s("mouse", was), ";", *u("@ak_was_mouse")) if was else u("mouse")
        return _run(tmux, *put, ";", *u("@ak_mouse_off")).returncode == 0
    finally: _run(tmux, "wait-for", "-U", lock)


def _unlink(path):
    try: os.unlink(path)
    except OSError: pass


def _read_request(path):
    try: fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError: return None
    try: data = os.read(fd, 65536).decode("utf-8", "surrogateescape") if stat.S_ISREG(os.fstat(fd).st_mode) else ""
    finally: os.close(fd)
    if not data: return None
    _unlink(path)
    mode, sep, rest = data.partition("\n")
    sock = rest.partition("\n")[0]
    return (mode, sock) if sep and mode and sock and "\x00" not in mode and "\x00" not in sock else None


def _open_plain(tmux, pane, client, swap_file, sock, reattach_cmd, held):
    popup = " ".join(tmux_word(w) for w in ("display-popup", "-E", "-w", "100%", "-h", "100%", "-B", "-s", "fg=terminal,bg=terminal",
        "-c", client, "-t", pane, "-e", f"{SWAP_ENV}={swap_file}", "-e", f"{REATTACH_ENV}={sock}", reattach_cmd))
    pat = "".join("\\" + c if c in "\\*?[]" else c for c in client).replace("#", "##").replace(",", "#,").replace("}", "#}")
    cond = f"#{{m:*#,{pat}#,*,#,#{{session_attached_list}}#,}}"
    for _ in range(RETRY_LIMIT):
        if not (target := _client_session(tmux, client)): return False
        if held[0] != target:
            if held[0] is not None: _mouse(tmux, held[0], off=False); held[0] = None
            if (got := _mouse(tmux, target, client=client)) is None: continue
            if not got: return False
            held[0] = target
        nonce = f"ak-swap-{secrets.token_hex(8)}"
        if nonce in _run(tmux, "if-shell", "-F", "-t", held[0], cond, popup, f"display-message -p {nonce}").stdout.splitlines():
            _mouse(tmux, held[0], off=False); held[0] = None; continue
        return True
    return False


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if len(args) < 6 or args[5] != "--": return 1
    tmux, pane, client, swap_file, reattach_cmd, flags, held = *args[:5], args[6:], [None]
    try:
        while req := _read_request(swap_file):
            mode, sock = req
            if mode == "plain":
                if not _open_plain(tmux, pane, client, swap_file, sock, reattach_cmd, held): break
            elif mode == "menu":
                if held[0] is not None: _mouse(tmux, held[0], off=False); held[0] = None
                _run(tmux, "display-popup", *(tmux_literal(w) for w in (*flags, "-c", client, "-t", pane, "-e", f"{REATTACH_ENV}={sock}", reattach_cmd)))
            else: break
    finally:
        _unlink(swap_file)
        if held[0] is not None: _mouse(tmux, held[0], off=False)
    return 0


def hold(tmux, session):
    """Hold session `mouse off` until stdin EOF, signalling readiness with one byte on stdout."""
    if not _mouse(tmux, session): return 1
    try:
        sys.stdout.buffer.write(b"1"); sys.stdout.buffer.flush()
        sys.stdin.buffer.read()
    finally: _mouse(tmux, session, off=False)
    return 0


def _handoff(mode, srv, sock, warm):
    """Ask the controller for the `mode` popup, let this one go, and take the terminal of the
    popup that reattaches on `srv`; OSError where none does within HANDOFF_WAIT."""
    import signal, socket, tempfile
    sys.stdout.flush(); sys.stderr.flush()   # all the popup is owed, before it is asked down
    swap = os.environ[SWAP_ENV]
    with open(os.devnull, "r+b", buffering=0) as null:
        fd, part = tempfile.mkstemp(dir=os.path.dirname(swap))   # whole or absent to the controller
        try:
            with os.fdopen(fd, "wb") as out: out.write(os.fsencode(f"{mode}\n{sock}\n"))
            os.replace(part, swap)
            for fd in (0, 1, 2): os.dup2(null.fileno(), fd)   # nothing more for the popup going down
        except BaseException: _unlink(part); _unlink(swap); raise   # no request for a popup kept
    # the popup going down hangs up its terminal, this menu's session's, which ends no menu here:
    # the controller opens the next popup only once that one is closed, so hung up
    hup, conn, fds = signal.signal(signal.SIGHUP, signal.SIG_IGN), None, []
    try:
        warm.release_client()   # its popup ends, and the controller reads the request
        srv.settimeout(HANDOFF_WAIT)
        conn = srv.accept()[0]
        conn.settimeout(HANDOFF_WAIT)
        head, fds, _, _ = socket.recv_fds(conn, 4, 4)
        warm._exactly(conn, int.from_bytes(head + warm._exactly(conn, 4 - len(head)), "big"))
        if len(fds) != 4 or not warm._same_uid(conn): raise OSError("not this user's popup")
        conn.sendall(b"R" + os.getpgrp().to_bytes(4, "big"))
        if warm._exactly(conn, 1) != b"G": raise OSError("not taken")
        for number, fd in enumerate(fds[:3]): os.dup2(fd, number)
        warm._take_terminal()
    except BaseException:
        if conn is not None: conn.close()
        raise
    finally:
        signal.signal(signal.SIGHUP, hup)
        for fd in fds: os.close(fd)
    warm.set_client(conn)


@contextlib.contextmanager
def plain():
    """The menu's popup, for the body, the whole screen with no border, mouse or padding, so a
    link it prints is the terminal's to click; then the floating popup again.  Warm or cold, the
    menu lets its popup go and is reattached (`warm`) to the one the controller opens; on a tmux
    older than FLOATS, whose popup cannot swap, the popup stays and its session's mouse goes."""
    global _PLAIN
    from . import guard, terminal, warm
    if _PLAIN or not terminal._POPUP or not (sys.stdin.isatty() and sys.stdout.isatty()):
        yield
        return
    _PLAIN = True
    try:
        warm.claim_release()
        if os.environ.get(SWAP_ENV) and warm.can_release():
            import socket, tempfile
            folder = tempfile.mkdtemp()
            if "\n" in folder:   # the request is lines
                os.rmdir(folder); folder = tempfile.mkdtemp(dir="/tmp")
            sock = os.path.join(folder, "menu.sock")
            try:
                with socket.socket(socket.AF_UNIX) as srv:
                    warm._at(srv.bind, folder, "menu.sock")
                    srv.listen(1)
                    _handoff("plain", srv, sock, warm)
                    pad, terminal._PAD, terminal._PLAIN, done = terminal._PAD, 0, True, False
                    try:
                        yield
                        done = True
                    finally:
                        terminal._PAD, terminal._PLAIN = pad, False
                        try: _handoff("menu", srv, sock, warm)
                        except OSError:
                            if done: raise
            finally:
                _unlink(sock); os.rmdir(folder)
        elif (idx := os.environ.get("TMUX", "").rpartition(",")[2]).isdigit():
            # the session the popup's client (handed in by ak's key) is on now, as a seat picked
            # in the popup may move it; else the popup's own, whose id ends $TMUX: no other's
            import marshal, zlib
            tmux = guard.real("tmux")
            env = {k: v for k in ("TMUX", "TMUX_TMPDIR", "PATH", "HOME", "LD_LIBRARY_PATH") if (v := os.environ.get(k)) is not None}
            session = _client_session(tmux, os.environ.get(terminal.PID_ENV), "client_pid", env=env) or f"${idx}"
            raw = zlib.compress(marshal.dumps(_CODE))
            run = f"import marshal,sys,zlib;ns={{'__name__':''}};exec(marshal.loads(zlib.decompress(sys.stdin.buffer.read({len(raw)}))),ns);raise SystemExit(ns['hold'](sys.argv[1],sys.argv[2]))"
            proc = subprocess.Popen([sys.executable, "-S", "-I", "-c", run, tmux, session],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True, env=env)
            try:
                try: proc.stdin.write(raw); proc.stdin.flush()
                except OSError: pass
                ready = proc.stdout.read(1); proc.stdout.close()
                if ready != b"1": raise OSError("popup mouse-off helper failed")
                terminal._PLAIN = True
                yield
            finally:
                terminal._PLAIN = False
                for s in (proc.stdin, proc.stdout):
                    try: s.close()
                    except OSError: pass
                proc.wait()
        else: yield
    finally: _PLAIN = False

if __name__ == "__main__": raise SystemExit(main())
