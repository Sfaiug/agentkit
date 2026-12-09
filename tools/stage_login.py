"""Stage-login verification and atomic commit helper."""

import base64, fcntl, json, math, os, signal, stat, subprocess, sys, tempfile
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
        email = extract(load_json(read_reg(path)))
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

def read_reg(path, follow_links=True, missing_ok=False):
    try: fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | (0 if follow_links else os.O_NOFOLLOW))
    except FileNotFoundError:
        if missing_ok: return None
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode): raise OSError(f"not a regular file: {path}")
        fh = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with fh:
        return fh.read()

def has_json_bytes(raw, dotpath):
    val = follow(load_json(raw), dotpath)
    return 0 if isinstance(val, str) and val.strip() else 1

def has_json(path, dotpath):
    try: return has_json_bytes(read_reg(path), dotpath)
    except (OSError, UnicodeDecodeError, ValueError): return 1

def has_json_stdin(dotpath):
    try: return has_json_bytes(sys.stdin.buffer.read(), dotpath)
    except (OSError, UnicodeDecodeError, ValueError): return 1

def unlink_quiet(*paths):
    for p in paths:
        try: os.unlink(p)
        except OSError: pass

def write_temp(directory, data, track=None):
    fd, tmp = tempfile.mkstemp(prefix=".stage-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            os.fchmod(fd, 0o600)
            fh.write(data)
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
    cur, missing = parent or ".", []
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
        data = Path(src).read_bytes()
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
        return os.path.join(ensure_parent(os.path.dirname(dst), create=False), os.path.basename(dst)), False
    if not stat.S_ISREG(st.st_mode): raise OSError(f"not a regular file: {dst}")
    return os.path.realpath(dst, strict=True), True

def commit_pair(src_a, dst_a, req_dotpath, src_b, dst_b, merge_key):
    try:
        raw_a = read_reg(src_a)
        val_a = follow(load_json(raw_a), req_dotpath)
        if not isinstance(val_a, str) or not val_a.strip(): raise ValueError(f"missing {req_dotpath}")
        src_b_data = load_json(read_reg(src_b))
        if not isinstance(src_b_data, dict) or not merge_key or merge_key not in src_b_data:
            raise ValueError(f"missing {merge_key}")
        (target_a, ex_a), (target_b, ex_b) = plan_dst(dst_a), plan_dst(dst_b)
        if target_a == target_b or os.path.join(os.path.dirname(target_a), ".stage-pair.lock") in (target_a, target_b):
            raise ValueError("invalid destination pair")
        if not ex_a: target_a = os.path.join(ensure_parent(os.path.dirname(dst_a)), os.path.basename(dst_a))
        if not ex_b: target_b = os.path.join(ensure_parent(os.path.dirname(dst_b)), os.path.basename(dst_b))
        dir_a, dir_b = os.path.dirname(target_a), os.path.dirname(target_b)
        lock_path = os.path.join(dir_a, ".stage-pair.lock")
        if target_a == target_b or lock_path in (target_a, target_b): raise ValueError("invalid destination pair")
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(lock_fd).st_mode): raise OSError(f"not a regular file: {lock_path}")
            os.fchmod(lock_fd, 0o600)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            old_a, raw_b = read_reg(target_a, False, True), read_reg(target_b, False, True)
            existing_b = {} if raw_b is None else load_json(raw_b)
            if not isinstance(existing_b, dict): raise ValueError(f"{dst_b} is not a JSON object")
            merged_b = json.dumps({**existing_b, merge_key: src_b_data[merge_key]},
                                  indent=2, allow_nan=False).encode("utf-8") + b"\n"
            temps, old_mask = [], None
            try:
                tmp_a = write_temp(dir_a, raw_a, temps)
                tmp_b = write_temp(dir_b, merged_b, temps)
                bak_a = write_temp(dir_a, old_a, temps) if old_a is not None else None
                old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals())
                os.replace(tmp_a, target_a)
                temps.remove(tmp_a)
                try:
                    os.replace(tmp_b, target_b)
                    temps.remove(tmp_b)
                except BaseException:
                    if bak_a is not None:
                        temps.remove(bak_a)
                        os.replace(bak_a, target_a)
                    else:
                        Path(target_a).unlink(missing_ok=True)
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

def keychain_read(service):
    res = subprocess.run(["security", "find-generic-password", "-s", service, "-w"],
                         stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    return res.stdout.rstrip(b"\r\n") if res.returncode == 0 else None

def keychain_account():
    try:
        import pwd
        name = pwd.getpwuid(os.getuid()).pw_name
    except (ImportError, KeyError):
        name = os.environ.get("USER") or str(os.getuid())
    if not name or any(c in name for c in '\r\n"\\'):
        raise ValueError("invalid keychain account name")
    return name

def keychain_write(service, raw):
    if not service or any(c in service for c in '\r\n"\\'):
        raise ValueError(f"invalid keychain service: {service!r}")
    acct = keychain_account()
    cmd = f'add-generic-password -U -a "{acct}" -s "{service}" -X {raw.hex()}\n'.encode("utf-8")
    res = subprocess.run(["security", "-i"], input=cmd, capture_output=True, timeout=10)
    if res.returncode != 0 or keychain_read(service) != raw:
        raise OSError(f"cannot write keychain service {service!r}")

def keychain_delete(service):
    subprocess.run(["security", "delete-generic-password", "-s", service],
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=10)

def commit_keychain(stage_svc, target_svc, lock_dir, req_dotpath, src_b, dst_b, merge_key):
    try:
        raw_a = keychain_read(stage_svc)
        if raw_a is None: raise ValueError(f"missing keychain service {stage_svc!r}")
        val_a = follow(load_json(raw_a), req_dotpath)
        if not isinstance(val_a, str) or not val_a.strip(): raise ValueError(f"missing {req_dotpath}")
        src_b_data = load_json(read_reg(src_b))
        if not isinstance(src_b_data, dict) or not merge_key or merge_key not in src_b_data:
            raise ValueError(f"missing {merge_key}")
        target_b, ex_b = plan_dst(dst_b)
        planned_lock_dir = ensure_parent(lock_dir, create=False)
        if os.path.join(planned_lock_dir, ".stage-pair.lock") == target_b:
            raise ValueError("invalid destination pair")
        if ex_b:
            existing_check = read_reg(target_b, False, True)
            if existing_check is not None and not isinstance(load_json(existing_check), dict):
                raise ValueError(f"{dst_b} is not a JSON object")
        dir_a = ensure_parent(lock_dir)
        if not ex_b: target_b = os.path.join(ensure_parent(os.path.dirname(dst_b)), os.path.basename(dst_b))
        dir_b = os.path.dirname(target_b)
        lock_path = os.path.join(dir_a, ".stage-pair.lock")
        if lock_path == target_b: raise ValueError("invalid destination pair")
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(lock_fd).st_mode): raise OSError(f"not a regular file: {lock_path}")
            os.fchmod(lock_fd, 0o600)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            raw_b = read_reg(target_b, False, True)
            existing_b = {} if raw_b is None else load_json(raw_b)
            if not isinstance(existing_b, dict): raise ValueError(f"{dst_b} is not a JSON object")
            merged_b = json.dumps({**existing_b, merge_key: src_b_data[merge_key]},
                                  indent=2, allow_nan=False).encode("utf-8") + b"\n"
            old_kc = keychain_read(target_svc)
            temps, old_mask = [], None
            try:
                tmp_b = write_temp(dir_b, merged_b, temps)
                old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals())
                keychain_write(target_svc, raw_a)
                try:
                    os.replace(tmp_b, target_b)
                    temps.remove(tmp_b)
                except BaseException:
                    try:
                        if old_kc is not None: keychain_write(target_svc, old_kc)
                        else: keychain_delete(target_svc)
                    except (OSError, ValueError, subprocess.SubprocessError): pass
                    raise
            finally:
                try: unlink_quiet(*temps)
                finally:
                    if old_mask is not None: signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
        finally:
            os.close(lock_fd)
        return 0
    except (OSError, UnicodeDecodeError, ValueError, subprocess.SubprocessError) as exc:
        return fail("stage_login", f"cannot commit keychain: {exc}")

def main(argv):
    cmd, a = (argv[1], argv[2:]) if len(argv) > 1 else ("", [])
    if cmd == "check" and len(a) == 2: return check(*a)
    if cmd == "check-jwt" and len(a) == 4: return check_file(a[0], a[1], lambda d: jwt_claim(d, a[2], a[3]))
    if cmd == "check-json" and len(a) == 3: return check_file(a[0], a[1], lambda d: follow(d, a[2]))
    if cmd == "check-entry" and len(a) == 3: return check_file(a[0], a[1], lambda d: entry_email(d, a[2]))
    if cmd == "has-json" and len(a) == 2: return has_json(*a)
    if cmd == "has-json-stdin" and len(a) == 1: return has_json_stdin(*a)
    if cmd == "commit" and len(a) == 2: return commit(*a)
    if cmd == "commit-pair" and len(a) == 6: return commit_pair(*a)
    if cmd == "commit-keychain" and len(a) == 7: return commit_keychain(*a)
    return fail("stage_login", "usage: check|check-jwt|check-json|check-entry|has-json|has-json-stdin|commit|commit-pair|commit-keychain ...") + 1

if __name__ == "__main__":
    sys.exit(main(sys.argv))
