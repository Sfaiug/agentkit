"""Stage-login verification and atomic commit helper."""

import base64, fcntl, json, math, os, re, signal, stat, subprocess, sys, tempfile
from pathlib import Path

if hasattr(sys, "set_int_max_str_digits"): sys.set_int_max_str_digits(0)

def load_json(raw):
    def strict_float(s):
        v = float(s)
        if not math.isfinite(v):
            raise ValueError(s)
        return v
    return json.loads(raw.decode("utf-8"),
                      parse_constant=lambda s: (_ for _ in ()).throw(ValueError(s)),
                      parse_float=strict_float)

def follow(obj, dotpath):
    for key in (dotpath.split(".") if dotpath else ()):
        if not isinstance(obj, dict) or key not in obj:
            return None
        obj = obj[key]
    return obj if dotpath else None

def b64url_decode(seg):
    if not seg or not seg.isascii() or ("=" in seg and len(seg) % 4 != 0) or len(seg) % 4 == 1:
        raise ValueError("bad base64url")
    padded = seg if "=" in seg else seg + "=" * (-len(seg) % 4)
    raw = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
    if base64.urlsafe_b64encode(raw).decode("ascii") != padded:
        raise ValueError("non-canonical base64url")
    return raw

def fail(prefix, msg="cannot verify login email"):
    print(f"{prefix}: {msg}", file=sys.stderr)
    return 1

def check(prefix, email):
    email = email.strip()
    if not email:
        return fail(prefix)
    needle = email.casefold()
    # Split only on LF so Unicode line separators cannot smuggle extra entries.
    for line in os.environ.get("AGENTKIT_FORBID_EMAILS", "").split("\n"):
        other, _, label = line.partition("\t")
        if other.strip().casefold() == needle:
            where = f"as {label.strip()}" if label.strip() else "on another subscription"
            return fail(prefix, f"{email} is already added {where}")
    return 0

def check_file(prefix, path, extract):
    try:
        email = extract(load_json(read_reg_mode(path)[0]))
        return check(prefix, email) if isinstance(email, str) else fail(prefix)
    except (OSError, UnicodeDecodeError, ValueError):
        return fail(prefix)

def jwt_claim(data, dotpath, claim):
    token = follow(data, dotpath)
    parts = token.split(".") if isinstance(token, str) else ()
    if len(parts) != 3 or not parts[0] or not parts[1]:
        return None
    payload = load_json(b64url_decode(parts[1]))
    return payload.get(claim) if isinstance(payload, dict) else None

def entry_email(data, field):
    items = data if isinstance(data, list) else data.values() if isinstance(data, dict) else ()
    for item in items:
        val = item.get(field) if isinstance(item, dict) else None
        if isinstance(val, str) and "@" in val:
            return val
    return None

def read_reg_mode(path, follow_links=True, missing_ok=False):
    try: fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | (0 if follow_links else os.O_NOFOLLOW))
    except FileNotFoundError:
        if missing_ok: return None, None
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode): raise OSError(f"not a regular file: {path}")
        fh = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with fh:
        return fh.read(), stat.S_IMODE(st.st_mode)

def required(raw, dotpath):
    val = follow(load_json(raw), dotpath)
    if not isinstance(val, str) or not val.strip(): raise ValueError(f"missing {dotpath}")
    return raw

def has_json(read, dotpath):
    try:
        required(read(), dotpath)
        return 0
    except (OSError, UnicodeDecodeError, ValueError):
        return 1

def unlink_quiet(*paths):
    for p in paths:
        try: os.unlink(p)
        except OSError: pass

def write_temp(directory, data, track=None, mode=0o600):
    fd, tmp = tempfile.mkstemp(prefix=".stage-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fchmod(fd, mode)   # after the write, which clears a setuid or setgid bit
        if track is not None: track.append(tmp)
        return tmp
    except BaseException:
        unlink_quiet(tmp)
        raise

def atomic_write(directory, name, data):
    tmp = write_temp(directory, data)
    try: os.replace(tmp, os.path.join(directory, name))
    except BaseException:
        unlink_quiet(tmp)
        raise

def ensure_parent(parent, create=True):
    cur, missing = parent.rstrip("/") or ("/" if parent.startswith("/") else "."), []   # "a/" splits off no name
    while True:
        try:
            st = os.stat(cur)
            break
        except FileNotFoundError:
            if os.path.islink(cur): raise OSError(f"dangling symlink: {cur}")
            head, tail = os.path.split(cur)
            if tail == "..": raise ValueError("'..' in missing parent")
            if not tail or head == cur: raise
            missing.append((cur, tail))
            cur = head or "."
    if not stat.S_ISDIR(st.st_mode):
        raise NotADirectoryError(cur)
    if not create:
        return os.path.join(os.path.realpath(cur, strict=True), *(t for _, t in reversed(missing) if t != "."))
    # Create one directory at a time and chmod 0700 immediately so restrictive umasks work.
    for path, tail in reversed(missing):
        if tail != ".":
            os.mkdir(path, 0o700)
            os.chmod(path, 0o700)
    if not stat.S_ISDIR(os.stat(parent or ".").st_mode):
        raise NotADirectoryError(parent or ".")
    return os.path.realpath(parent or ".", strict=True)

def commit(src, dst):
    if not dst or dst.endswith("/") or os.path.basename(dst) in ("", ".", ".."):
        return fail("stage_login", f"invalid destination: {dst!r}")
    try:
        data = read_reg_mode(src)[0]
        try:
            st = os.stat(dst)
        except FileNotFoundError:
            if os.path.islink(dst):
                fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    if not stat.S_ISREG(os.fstat(fd).st_mode): raise OSError("not a regular file")
                    os.fchmod(fd, 0o600)
                    fh.write(data)
                return 0
            atomic_write(ensure_parent(os.path.dirname(dst)), os.path.basename(dst), data)
            return 0
        if not stat.S_ISREG(st.st_mode):
            raise OSError("not a regular file")
        target = os.path.realpath(dst, strict=True)
        atomic_write(os.path.dirname(target), os.path.basename(target), data)
        return 0
    except (OSError, ValueError) as exc:
        return fail("stage_login", f"cannot commit {dst}: {exc}")

def plan_dst(dst):
    if not dst or dst.endswith("/") or os.path.basename(dst) in ("", ".", ".."):
        raise ValueError(f"invalid destination: {dst!r}")
    try: st = os.stat(dst)
    except FileNotFoundError:
        if os.path.islink(dst): raise OSError(f"dangling symlink: {dst}")
        return os.path.join(ensure_parent(os.path.dirname(dst), create=False), os.path.basename(dst))
    if not stat.S_ISREG(st.st_mode): raise OSError(f"not a regular file: {dst}")
    return os.path.realpath(dst, strict=True)

def file_ids(paths, read=os.stat):
    """(device, inode) of each path that exists: one file under two names has one id."""
    ids = []
    for path in paths:
        try: st = read(path)
        except FileNotFoundError: continue
        ids.append((st.st_dev, st.st_ino))
    return ids

def _pair_tx(prepare, src_b, dst_b, merge_key):
    """Checks every path before creating or opening any, then runs swap locked with signals blocked;
    when it fails, each change swap recorded in undo is put back on its own, in the order recorded."""
    try:
        sources, target_a, lock_dir, swap = prepare()
        src_b_data = load_json(read_reg_mode(src_b)[0])
        if not isinstance(src_b_data, dict) or not merge_key or merge_key not in src_b_data:
            raise ValueError(f"missing {merge_key}")
        targets = [t for t in (target_a, plan_dst(dst_b)) if t]
        lock_path = os.path.join(ensure_parent(lock_dir, create=False), ".stage-pair.lock")
        # each file written is its own, never another one written or a source; sources may share one
        paths, ids = targets + [lock_path], file_ids(targets) + file_ids([lock_path], os.lstat)
        if (len(set(paths)) < len(paths) or any(Path(x) in Path(y).parents for x in paths for y in paths)
                or len(set(ids)) < len(ids) or set(ids) & set(file_ids(sources + [src_b]))):
            raise ValueError("invalid destination pair")
        for path in paths: ensure_parent(os.path.dirname(path))
        target_b = targets[-1]
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            st = os.fstat(lock_fd)
            # a lock linked to a destination since the check would hand it the lock's mode
            if not stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino) in file_ids(targets):
                raise OSError(f"not a lock of its own: {lock_path}")
            os.fchmod(lock_fd, 0o600)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            raw_b, mode_b = read_reg_mode(target_b, False, True)
            existing_b = {} if raw_b is None else load_json(raw_b)
            if not isinstance(existing_b, dict): raise ValueError(f"{dst_b} is not a JSON object")
            merged_b = json.dumps({**existing_b, merge_key: src_b_data[merge_key]},
                                  indent=2, allow_nan=False).encode("utf-8") + b"\n"
            temps, undo, old_mask = [], [], None
            try:
                tmp_b = write_temp(os.path.dirname(target_b), merged_b, temps)
                old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals())
                swap(undo, temps, target_b, tmp_b, raw_b, mode_b)
            except BaseException:
                for back in undo:
                    try: back()
                    except Exception: pass   # one that cannot go back holds back no other
                raise
            finally:
                try: unlink_quiet(*temps)
                finally:
                    if old_mask is not None: signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
        finally:
            os.close(lock_fd)
        return 0
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return fail("stage_login", f"cannot commit pair: {exc}")

def backup(target, old, mode, temps):
    """What puts target back: old copied beside it in its mode, or its removal when it was new."""
    if old is None: return lambda: Path(target).unlink(missing_ok=True)
    bak = write_temp(os.path.dirname(target), old, temps, mode)
    return lambda: (temps.remove(bak), os.replace(bak, target))   # a copy that cannot go back stays

def commit_pair(src_a, dst_a, req_dotpath, src_b, dst_b, merge_key, svc=None, acct=None):
    def prepare():
        if acct is not None and (not svc or not acct): raise ValueError("empty Keychain service or account")
        raw_a, target_a = required(read_reg_mode(src_a)[0], req_dotpath), plan_dst(dst_a)
        def swap(undo, temps, target_b, tmp_b, raw_b, mode_b):
            # read under the lock, so what goes back is what was deleted, and its way back must fit first
            had_kc, kc_acct, kc_val = _kc_read(svc, acct) if svc else (False, None, None)
            if acct is not None: kc_acct = acct
            if had_kc: _kc_cmd(svc, kc_acct, kc_val)
            tmp_a = write_temp(os.path.dirname(target_a), raw_a, temps)
            back_a = backup(target_a, *read_reg_mode(target_a, False, True), temps)
            # only the Keychain delete comes after target_b's replace, so only it needs target_b's copy
            back_b = backup(target_b, raw_b, mode_b, temps) if had_kc else None
            os.replace(tmp_a, target_a)
            undo.append(back_a)
            os.replace(tmp_b, target_b)
            if had_kc:   # the Keychain goes back last, so a stalled security call holds back no file
                undo += [back_b, lambda: _kc_write(svc, kc_acct, kc_val)]
                _kc_delete(svc, kc_acct)
        return [src_a], target_a, os.path.dirname(target_a), swap
    return _pair_tx(prepare, src_b, dst_b, merge_key)

def _kc_quote(s):
    # security -i reads one line and splits it at whitespace outside double quotes
    if any(not ch.isprintable() or (ch.isspace() and ch != " ") for ch in s):
        raise ValueError("Keychain text holds a character security -i cannot quote")
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'

def _kc_cmd(svc, acct, payload):
    if not svc or not acct: raise ValueError("empty Keychain service or account")
    # printable text, empty too, goes as itself: -X's hex would double it toward the line limit
    secret = (f"-w {_kc_quote(payload.decode('ascii'))}" if all(32 <= b <= 126 for b in payload)
              else f"-X {payload.hex()}")
    cmd = f"add-generic-password -U -s {_kc_quote(svc)} -a {_kc_quote(acct)} {secret}\n".encode()
    if len(cmd) > 4095: raise OSError("Keychain payload exceeds security -i limit")
    return cmd

def _kc_item(verb, svc, acct, *flags):
    """security's verb on one item, None when there is none; its stdin is never open to a prompt."""
    p = subprocess.run(["security", verb, "-s", svc, *(() if acct is None else ("-a", acct)), *flags],
                       stdin=subprocess.DEVNULL, capture_output=True)
    if p.returncode and (p.returncode == 44 or b"could not be found" in p.stderr.lower()): return None
    if p.returncode: raise OSError(f"security {verb} exited {p.returncode}")   # a denied Keychain is no absence
    return p

def _kc_field(out, key, empty):
    """key's value as -g prints it: "text" when every byte is printable, else 0x<HEX> then text to ignore,
    or empty; -w would print text deadbeef and bytes DE AD BE EF alike."""
    m = re.search(rb"^ *" + key + rb'(?:"([ -~]*)"|0x((?:[0-9A-Fa-f]{2})+)(?: .*)?|' + empty + rb")$", out, re.M)
    if m is None: raise OSError("unreadable Keychain item")
    return m[1] if m[1] is not None else bytes.fromhex(m[2].decode()) if m[2] else b""

def _kc_read(svc, acct=None):
    p = _kc_item("find-generic-password", svc, acct, "-g")
    if p is None: return False, None, None
    return True, _kc_field(p.stdout, rb'"acct"<blob>=', rb"<NULL>").decode(), _kc_field(p.stderr, rb"password: ?", b"")

def _kc_write(svc, acct, payload):
    # on stdin, as every process can read another's argv
    p = subprocess.run(["security", "-i"], input=_kc_cmd(svc, acct, payload), capture_output=True)
    if p.returncode: raise OSError(f"security -i exited {p.returncode}")
    found, _, val = _kc_read(svc, acct)
    if not found or val != payload: raise OSError(f"Keychain item {svc} did not take the write")

def _kc_delete(svc, acct=None): _kc_item("delete-generic-password", svc, acct)

def keychain_read(svc, acct=None):
    if not svc or (acct is not None and not acct): return 1
    try: found, _, payload = _kc_read(svc, acct)
    except (OSError, UnicodeDecodeError, ValueError): return 1
    if not found: return 1
    sys.stdout.buffer.write(payload)
    return 0

def commit_keychain(stage_svc, target_svc, account, lock_dir, req_dotpath, src_b, dst_b, merge_key):
    def prepare():
        if stage_svc == target_svc: raise ValueError("stage and target Keychain service are one")
        found, _, payload = _kc_read(stage_svc, account)
        if not found: found, _, payload = _kc_read(stage_svc)
        if not found: raise ValueError(f"no Keychain item {stage_svc}")
        _kc_cmd(target_svc, account, required(payload, req_dotpath))
        def swap(undo, temps, target_b, tmp_b, *_):
            had_old, _, old_val = _kc_read(target_svc, account)
            # a read by service alone, as its reader does, could then find either account's item
            if not had_old and _kc_read(target_svc)[0]: raise ValueError(f"another account holds {target_svc}")
            if had_old: _kc_cmd(target_svc, account, old_val)   # its way back must fit before anything changes
            undo.append(lambda: _kc_write(target_svc, account, old_val) if had_old else _kc_delete(target_svc, account))
            _kc_write(target_svc, account, payload)
            os.replace(tmp_b, target_b)
        return [], None, lock_dir, swap
    return _pair_tx(prepare, src_b, dst_b, merge_key)

def main(argv):
    cmd, a = (argv[1], argv[2:]) if len(argv) > 1 else ("", [])
    if cmd == "check" and len(a) == 2: return check(*a)
    if cmd == "check-jwt" and len(a) == 4: return check_file(a[0], a[1], lambda d: jwt_claim(d, a[2], a[3]))
    if cmd == "check-json" and len(a) == 3: return check_file(a[0], a[1], lambda d: follow(d, a[2]))
    if cmd == "check-entry" and len(a) == 3: return check_file(a[0], a[1], lambda d: entry_email(d, a[2]))
    if cmd == "has-json" and len(a) == 2: return has_json(lambda: read_reg_mode(a[0])[0], a[1])
    if cmd == "has-json-stdin" and len(a) == 1: return has_json(sys.stdin.buffer.read, a[0])
    if cmd == "keychain-read" and len(a) in (1, 2): return keychain_read(*a)
    if cmd == "commit" and len(a) == 2: return commit(*a)
    if cmd == "commit-pair" and (len(a) == 6 or (len(a) in (8, 10) and a[6] == "--delete-keychain" and a[7]
            and (len(a) == 8 or (a[8] == "--delete-keychain-acct" and a[9])))):
        return commit_pair(*a[:6], *a[7::2])
    if cmd == "commit-keychain" and len(a) == 8: return commit_keychain(*a)
    return fail("stage_login", "usage: check[-jwt|-json|-entry]|has-json[-stdin]|keychain-read|commit[-pair|-keychain] ...") + 1

if __name__ == "__main__":
    sys.exit(main(sys.argv))
