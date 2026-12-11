"""Standalone PTY session-leader helper runnable under `python3 -I -S`."""
import fcntl, os, signal, sys, termios

def _safe(call, *args):
    try: return call(*args)
    except (OSError, termios.error): return None
def _retried(call, *args):
    while True:
        try: return call(*args)
        except InterruptedError: pass

def encode_env(env):
    out = []
    for k, v in env.items():
        kb, vb = os.fsencode(k), os.fsencode(v)
        if b"\0" in kb or b"\0" in vb: raise ValueError("embedded null byte")
        if not kb or b"=" in kb: raise ValueError("invalid environment key")
        out.append(kb + b"=" + vb + b"\0")
    return b"".join(out)
def decode_env(raw):
    parts = raw.split(b"\0")
    if parts and not parts[-1]: parts.pop()
    env = {}
    for entry in parts:
        k, sep, v = entry.partition(b"=")
        if not sep or not k: raise ValueError("invalid environment entry")
        env[os.fsdecode(k)] = os.fsdecode(v)
    return env

def lead(info_w, env_r, argv):
    # Read env from env_r so CPython `-I` locale coercion cannot mutate child_env.
    chunks = []
    while chunk := _retried(os.read, env_r, 65536): chunks.append(chunk)
    os.close(env_r); child_env = decode_env(b"".join(chunks))
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    r, w = os.pipe(); pid = os.fork()
    if pid == 0:
        os.close(w); os.close(info_w); os.setpgid(0, 0)
        if _retried(os.read, r, 1) != b"G": os._exit(1)  # a leader killed before its go: EOF, no exec
        os.close(r)
        for sig in (signal.SIGPIPE, signal.SIGXFSZ): signal.signal(sig, signal.SIG_DFL)
        try: os.execvpe(argv[0], argv, child_env)
        except OSError as exc: _safe(os.write, 2, os.fsencode(f"{argv[0]}: {exc.strerror}\n")); os._exit(127)
    os.close(r); signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGTTOU): signal.signal(sig, signal.SIG_IGN)
    _safe(os.setpgid, pid, pid); _safe(os.tcsetpgrp, 0, pid)
    _safe(os.write, info_w, f"{pid}\n".encode()); _safe(os.write, w, b"G"); os.close(w)
    status = _retried(os.waitpid, pid, 0)[1]
    # Capture fg before reclaiming foreground so leader exit does not SIGHUP the child group.
    fg = _safe(os.tcgetpgrp, 0) or 0; _safe(os.tcsetpgrp, 0, os.getpid())
    _safe(os.write, info_w, f"{os.waitstatus_to_exitcode(status)} {fg}\n".encode())
    _safe(os.close, info_w); os._exit(0)

if __name__ == "__main__": lead(int(sys.argv[1]), int(sys.argv[2]), sys.argv[3:])
