"""Controller for `Ctrl-b m` floating popup swaps (`orch.FLOAT`).

Hides the swap loop, session `mouse` refcounting/lock (`ak-mouse<S>`), tmux quoting (`tmux_word`,
`tmux_literal`), and linked-session client-switch retry so a popup that does not swap spawns no
controller and makes no extra tmux calls.  Runs bare under `python3 -S -I`.
"""

import os, secrets, stat, subprocess, sys

SWAP_ENV, REATTACH_ENV, RETRY_LIMIT = "AGENTKIT_POPUP_SWAP", "AGENTKIT_POPUP_REATTACH", 5


def tmux_word(text):
    """One word of a tmux config line: single-quoted unless `'`, else double-quoted."""
    if "'" not in text: return f"'{text}'"
    for ch in ("\\", '"', "$", "#"): text = text.replace(ch, "\\" + ch)
    return f'"{text}"'


def tmux_literal(word):
    """Escape a trailing `;` so tmux CLI does not treat it as a command separator."""
    return word[:-1] + "\\;" if word.endswith(";") else word


def _run(tmux, *args):
    return subprocess.run([tmux, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL)


def _client_session(tmux, client):
    p = _run(tmux, "list-clients", "-F", "#{session_id}\t#{client_name}")
    return next((s for l in (p.stdout.splitlines() if p.returncode == 0 else ())
                 for s, sep, n in (l.partition("\t"),) if sep and s and n == client), None)


def _mouse(tmux, session, client=None):
    """Hold session `mouse off` (`client` set) or release one ref (`client=None`) under lock."""
    lock = f"ak-mouse{session}"
    if _run(tmux, "wait-for", "-L", lock).returncode != 0: return False
    opt = lambda k: (p.stdout.strip() if (p := _run(tmux, "show-options", "-qv", "-t", session, k)).returncode == 0 else None)
    s, u = (lambda *a: ("set-option", "-t", session, *a)), (lambda k: ("set-option", "-qu", "-t", session, k))
    try:
        if client is not None and _client_session(tmux, client) != session: return None
        if (cur := opt("@ak_mouse_off")) is None: return False
        n = int(cur) if cur.isdigit() else (0 if client is not None else 1)
        if client is not None:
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
            if held[0] is not None: _mouse(tmux, held[0]); held[0] = None
            if (got := _mouse(tmux, target, client)) is None: continue
            if not got: return False
            held[0] = target
        nonce = f"ak-swap-{secrets.token_hex(8)}"
        if nonce in _run(tmux, "if-shell", "-F", "-t", held[0], cond, popup, f"display-message -p {nonce}").stdout.splitlines():
            _mouse(tmux, held[0]); held[0] = None; continue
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
                if held[0] is not None: _mouse(tmux, held[0]); held[0] = None
                _run(tmux, "display-popup", *(tmux_literal(w) for w in (*flags, "-c", client, "-t", pane, "-e", f"{REATTACH_ENV}={sock}", reattach_cmd)))
            else: break
    finally:
        _unlink(swap_file)
        if held[0] is not None: _mouse(tmux, held[0])
    return 0

if __name__ == "__main__": raise SystemExit(main())
