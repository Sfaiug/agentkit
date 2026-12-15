"""The native Windows client reaches the menu over ssh without loading the POSIX server."""

import ntpath
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys

HOST = r"[A-Za-z0-9][A-Za-z0-9.-]{0,63}"
TAKERS = re.compile(rf"(?:{HOST}(?:\n|\Z))*".encode())
LIMIT = 64 * 1024
BINARY = getattr(os, "O_BINARY", 0)
TIMEOUT = 10
CONNECT = ["-o", f"ConnectTimeout={TIMEOUT}"]
SETUP = "set a valid server alias with install.ps1 --client ALIAS"
USAGE = "usage: ak [attach] [--dry-run] [-h|--help]"


def _valid_host(value):
    return isinstance(value, str) and bool(re.fullmatch(HOST, value))


def _record(home, name):
    home = home or os.path.expanduser("~")
    return Path(home, ".agentkit", name) if home and home != "~" else None


def _read_regular(path):
    """Read the whole record or nothing. A pipe could block even the open."""
    try:
        if path is None or not stat.S_ISREG(os.lstat(path).st_mode):
            return b""
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | BINARY)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > LIMIT:
                return b""
            data = bytearray()
            while len(data) < st.st_size and (chunk := os.read(fd, LIMIT - len(data))):
                data.extend(chunk)
            end = os.fstat(fd)
            stable = end.st_size == st.st_size == len(data) and end.st_mtime_ns == st.st_mtime_ns
            return bytes(data) if stable else b""
        finally:
            os.close(fd)
    except OSError:
        return b""


def server_alias(home=None):
    alias = _read_regular(_record(home, "state/server")).decode("utf-8", "replace").strip()
    return alias if _valid_host(alias) else None


def read_takers(home=None):
    data = _read_regular(_record(home, "tmp/takers"))
    return data.decode().split() if TAKERS.fullmatch(data) else []


def write_takers(printed, home=None):
    path = _record(home, "tmp/takers")
    if (path is None or not isinstance(printed, bytes) or len(printed) > LIMIT
            or not TAKERS.fullmatch(printed)):
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stage = path.with_suffix("." + os.urandom(8).hex())
    created = False
    try:
        fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | BINARY, 0o600)
        created = True
        with os.fdopen(fd, "wb") as out:
            out.write(printed)
        os.replace(stage, path)
        created = False
    finally:
        if created:
            stage.unlink(missing_ok=True)


def _ssh():
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if os.name == "nt":
            entry = entry.strip('"')
            drive, tail = ntpath.splitdrive(entry)
            if drive and tail.startswith(("\\", "/")):
                ssh = ntpath.join(entry, "ssh.exe")
                if os.path.isfile(ssh):
                    return ssh
        elif os.path.isabs(entry):
            ssh = os.path.join(entry, "ssh")
            if os.path.isfile(ssh) and os.access(ssh, os.X_OK):
                return ssh


def _error(message):
    print(f"ak: {message}", file=sys.stderr)
    return 2


def run_client(alias, dry_run=False, hops=1, options=()):
    if not _valid_host(alias):
        return _error(SETUP)
    ssh = "ssh" if dry_run else _ssh()
    if not ssh:
        return _error("ssh not found on PATH")
    cmd = [ssh, *options, "-t", alias, "ak", *["--client"] * hops]
    if dry_run:
        print(f"would run {shlex.join(cmd)}")
        return 0
    try:
        return subprocess.run(cmd).returncode
    except OSError as exc:
        return _error(f"cannot run ssh: {exc}")


def client_menu(home_alias, *, dry_run=False, home=None):
    if not _valid_host(home_alias):
        return _error(SETUP)
    names = read_takers(home)
    options = CONNECT if names else []
    code = run_client(home_alias, dry_run=dry_run, hops=1, options=options)
    if dry_run:
        return 0
    if code == 255:
        for name in names:
            if (code := run_client(name, options=options)) != 255:
                break
    elif ssh := _ssh():
        try:
            # -T: an alias's RequestTTY force would print the list's LF as CRLF, refused as no list
            asked = subprocess.run([ssh, "-o", "BatchMode=yes", *CONNECT, "-T", home_alias,
                                    '"$HOME"/.local/bin/ak standby --takers'],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, timeout=TIMEOUT)
            if asked.returncode == 0:
                write_takers(asked.stdout, home)
        except (OSError, subprocess.TimeoutExpired, KeyboardInterrupt):
            pass     # Keep the last list and the menu's exit code.
    return code


def cli(argv):
    sub, rest = ("attach", argv) if not argv or argv[0].startswith("-") else (argv[0], argv[1:])
    if sub != "attach":
        return _error("use install.ps1 --client ALIAS on Windows or run the server in WSL2")
    if rest in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    if rest not in ([], ["--dry-run"]):
        return _error(USAGE)
    home = os.environ.get("AK_CLIENT_HOME") or None
    return client_menu(server_alias(home), dry_run=bool(rest), home=home)
