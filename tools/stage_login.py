"""Stage-login verification and atomic commit helper."""

import base64, ctypes, fcntl, hashlib, json, math, os, re, shutil, signal, stat, subprocess, sys, tempfile, threading, tomllib, unicodedata
from collections import Counter
from contextlib import contextmanager, ExitStack
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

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

PROBE_TIMEOUT = 20

def _roman(n):
    numeral = ""
    for value, digits in ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"),
                          (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"),
                          (4, "IV"), (1, "I")):
        count, n = divmod(n, value)
        numeral += digits * count
    return numeral

def _clean_email(raw):
    if isinstance(raw, str) and raw.isprintable(): return raw.strip(" ") or None

def _probe_env():
    def clean(env):
        return {k: v for k, v in env.items() if not k.startswith("AGENTKIT_GUARD_")
                and k not in ("AGENTKIT_FORBID_EMAILS", "AGENTKIT_LOGIN_HOMES")}
    env = clean(os.environ)
    if "AGENTKIT_LOGIN_HOMES" not in os.environ: return env
    try: homes = load_json(os.environ["AGENTKIT_LOGIN_HOMES"].encode())
    except (ValueError, RecursionError): return None
    if not isinstance(homes, dict) or any("\0" in s for pair in homes.items() for s in pair if isinstance(s, str)):
        return None
    env = {k: v for k, v in env.items() if not k.endswith(("_HOME", "_DIR"))}
    env.update((k, v) for k, v in homes.items() if isinstance(k, str) and isinstance(v, str))
    return clean(env)

def _probe(adapter, provider, acc, base_env) -> tuple[bool, str | None]:
    env = {**base_env, "AGENTKIT_PROVIDER": provider, "AGENTKIT_ACCOUNT": "" if acc == "default" else acc}
    handlers, caught, armed, proc = {}, [], False, None
    def handle(sig, frame):
        caught.append(sig)
        if armed: raise _Signalled(sig)
    try:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
                if signal.getsignal(sig) != signal.SIG_IGN: handlers[sig] = signal.signal(sig, handle)
        # Defer interrupts until we have the process group to kill.
        proc = subprocess.Popen([adapter, "login-end"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=env, start_new_session=True)
        if caught: raise _Signalled(caught[0])
        armed = True
        out, _ = proc.communicate(timeout=PROBE_TIMEOUT)
        armed = False
    except BaseException as exc:
        armed = False
        if proc is not None:
            try: os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            proc.wait()
            proc.stdout.close()
        if not isinstance(exc, (subprocess.TimeoutExpired, OSError, ValueError)): raise
        return False, None
    finally:
        if handlers:
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, handlers)
            try:
                for sig, old in handlers.items(): signal.signal(sig, old)
            finally: signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        if caught: raise _Signalled(caught[0])
    if proc.returncode != 0 or out is None: return False, None
    try: data = load_json(out)
    except (ValueError, RecursionError): return False, None
    if not isinstance(data, dict): return False, None
    raw = data.get("email")
    if raw is None: return True, None
    email = _clean_email(raw)
    return email is not None, email

def _guard_read(path, parse, *keys):
    try:
        if _overlaps_locks([path], file_ids([path]) + file_ids([path], os.lstat)): return None
        data = parse(read_reg_mode(path)[0])
        for key in keys: data = data[key]
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, RecursionError, KeyError, TypeError): return None

def _fresh_forbid() -> dict[str, str]:
    provider, adapter = os.getenv("AGENTKIT_PROVIDER"), os.getenv("AGENTKIT_GUARD_ADAPTER")
    cfg, state = os.getenv("AGENTKIT_GUARD_CONFIG"), os.getenv("AGENTKIT_GUARD_STATE")
    if not (provider and adapter and cfg): return {}
    prov = _guard_read(cfg, lambda raw: tomllib.loads(raw.decode("utf-8")), "providers", provider)
    if prov is None: return {}
    accounts = prov.get("accounts")
    listed = [a for a in (accounts if isinstance(accounts, list) else ()) if isinstance(a, str) and a] or ["default"]
    raw_name = os.getenv("AGENTKIT_GUARD_NAME") or (prov.get("name") if isinstance(prov.get("name"), str) else "") or provider
    name = " ".join(line.strip() for line in raw_name.splitlines() if line.strip()) or provider
    seen = {os.getenv("AGENTKIT_ACCOUNT") or "default"}
    env, cache, taken = _probe_env(), None, {}
    for idx, acc in enumerate(listed, 1):
        if acc in seen: continue
        seen.add(acc)
        ok, email = _probe(adapter, provider, acc, env) if env is not None else (False, None)
        if not ok and state:
            if cache is None: cache = _guard_read(os.path.join(state, "logins.json"), load_json, provider) or {}
            entry = cache.get(acc)
            email = _clean_email(entry.get("email")) if isinstance(entry, dict) else None
        if email is not None:
            taken.setdefault(email.casefold(), name if len(listed) < 2 else f"{name} {_roman(idx)}")
    return taken

def check(prefix, email, fresh=True):
    email = email.strip()
    if not email:
        return fail(prefix)
    needle = email.casefold()
    def duplicate(label):
        where = f"as {label}" if label else "on another subscription"
        return fail(prefix, f"{email} is already added {where}")
    # Split only on LF so Unicode line separators cannot smuggle extra entries.
    for line in os.environ.get("AGENTKIT_FORBID_EMAILS", "").split("\n"):
        other, _, label = line.partition("\t")
        if other.strip().casefold() == needle: return duplicate(label.strip())
    if fresh and (label := _fresh_forbid().get(needle)): return duplicate(label)
    return 0

def _check_data(prefix, data, extract, fresh=True):
    try:
        email = extract(load_json(data))
        return check(prefix, email, fresh=fresh) if isinstance(email, str) else fail(prefix)
    except (UnicodeDecodeError, ValueError):
        return fail(prefix)

def check_file(prefix, path, extract):
    try: return _check_data(prefix, read_reg_mode(path)[0], extract)
    except OSError: return fail(prefix)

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

def commit(src, dst, extract=None):
    if not dst or dst.endswith("/") or os.path.basename(dst) in ("", ".", ".."):
        return fail("stage_login", f"invalid destination: {dst!r}")
    try:
        guard = _provider_guard()
        guard_paths = (_kc_lock_path(*guard),) if guard else ()
        def check_locks(paths, ids=()):
            if (guard or _held_lock_ids()) and _overlaps_locks(paths, ids, guard_paths):
                raise ValueError("destination overlaps locks")
        check_locks([src, dst], file_ids([src, dst]) + file_ids([dst], os.lstat))
        data = read_reg_mode(src)[0]
        if extract is not None and _check_data("stage_login", data, extract, fresh=False): return 1
        with ExitStack() as locks:
            if guard:
                locks.enter_context(_kc_lock(*guard))
                check_locks([src, dst], file_ids([src, dst]) + file_ids([dst], os.lstat))
                data = read_reg_mode(src)[0]
                if extract is not None and _check_data("stage_login", data, extract): return 1
                check_locks([dst], file_ids([dst]) + file_ids([dst], os.lstat))
            try:
                st = os.stat(dst)
            except FileNotFoundError:
                if os.path.islink(dst):
                    check_locks([dst])
                    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_NONBLOCK, 0o600)
                    try:
                        st = os.fstat(fd)
                        if not stat.S_ISREG(st.st_mode): raise OSError("not a regular file")
                        check_locks([dst], [(st.st_dev, st.st_ino)])
                        os.ftruncate(fd, 0)
                        os.fchmod(fd, 0o600)
                        fh = os.fdopen(fd, "wb")
                    except BaseException:
                        os.close(fd)
                        raise
                    with fh: fh.write(data)
                    return 0
                planned = os.path.join(ensure_parent(os.path.dirname(dst), create=False), os.path.basename(dst))
                check_locks([dst, planned])
                parent = ensure_parent(os.path.dirname(dst))
                check_locks([dst, os.path.join(parent, os.path.basename(dst))])
                atomic_write(parent, os.path.basename(dst), data)
                return 0
            if not stat.S_ISREG(st.st_mode):
                raise OSError("not a regular file")
            target = os.path.realpath(dst, strict=True)
            check_locks([dst, target], [(st.st_dev, st.st_ino)] + file_ids([target]))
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

def _kc_lock_dir_path():
    base = "/tmp"
    if sys.platform == "darwin":
        confstr, buf = ctypes.CDLL(None).confstr, ctypes.create_string_buffer(1024)
        while (n := confstr(65537, buf, len(buf))) > len(buf):   # _CS_DARWIN_USER_TEMP_DIR
            buf = ctypes.create_string_buffer(n)
        base = os.fsdecode(buf.value)
        if not n or not os.path.isabs(base): raise OSError("no user temporary directory")
    return os.path.join(base, f"agentkit-kc-locks-{os.geteuid()}")

def _kc_lock_root():
    root = _kc_lock_dir_path()
    try: os.mkdir(root, 0o700)
    except FileExistsError: pass
    st = os.lstat(root)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise OSError(f"unsafe Keychain lock directory: {root}")
    if st.st_mode & 0o700 != 0o700: os.chmod(root, 0o700, follow_symlinks=False)
    return root

def _kc_lock_path(svc, namespace=None):
    if namespace is None:
        exe = shutil.which("security")
        namespace = os.path.realpath(exe) if exe else f"inproc:{os.getpid()}"
    return os.path.join(_kc_lock_dir_path(), hashlib.sha256(f"{namespace}\0{svc}".encode()).hexdigest() + ".lock")

def _kc_lock_open(svc, blocking=True, namespace=None):
    _kc_lock_root()
    fd = os.open(_kc_lock_path(svc, namespace), os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_nlink != 1 or st.st_mode & 0o077:
            raise OSError("unsafe Keychain lock")
        if not st.st_mode & 0o400: os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        if os.fstat(fd).st_nlink != 1: raise OSError("Keychain lock changed")
        return fd
    except BaseException:
        os.close(fd)
        raise

_HELD_KC_LOCKS, _HELD_LOCK = Counter(), threading.Lock()

def _held_lock_ids():
    with _HELD_LOCK: return frozenset(_HELD_KC_LOCKS)

def _provider_guard():
    provider = os.environ.get("AGENTKIT_PROVIDER", "")
    scope = os.environ.get("AGENTKIT_GUARD_CONFIG") or os.environ.get("AGENTKIT_GUARD_STATE", "")
    return (provider, f"provider-guard\0{os.path.realpath(scope)}") if provider and scope else None

def _overlaps_locks(paths, ids=(), lock_paths=()):
    root, id_set = _kc_lock_dir_path(), set(ids)
    return bool(any(Path(norm(p)).is_relative_to(norm(root)) for p in paths for norm in (os.path.abspath, os.path.realpath))
                or _held_lock_ids() & id_set or id_set & set(file_ids(lock_paths, os.lstat)))

@contextmanager
def _kc_lock(svc, namespace=None):
    with os.fdopen(_kc_lock_open(svc, namespace=namespace), "rb") as lock:
        key, = file_ids([lock.fileno()], os.fstat)
        with _HELD_LOCK: _HELD_KC_LOCKS[key] += 1
        try: yield lock.fileno()
        finally:
            with _HELD_LOCK:
                _HELD_KC_LOCKS[key] -= 1
                if not _HELD_KC_LOCKS[key]: del _HELD_KC_LOCKS[key]

def _pair_tx(prepare, src_b, dst_b, merge_key, kc_services=()):
    """Checks every path before creating or opening any, then runs swap locked with signals blocked;
    when it fails, each change swap recorded in undo is put back on its own, in the order recorded."""
    from agentkit import config
    try:
        def read_b():
            data = load_json(read_reg_mode(src_b)[0])
            if not isinstance(data, dict) or not merge_key or merge_key not in data:
                raise ValueError(f"missing {merge_key}")
            return data
        sources, target_a, lock_dir, swap, *originals = prepare()
        src_b_data = read_b()
        lock_path = os.path.join(ensure_parent(lock_dir, create=False), ".stage-pair.lock")
        raw_h_lock = str(config.harness_lock_path(Path(dst_b)))
        guard = _provider_guard()
        check_email = bool(guard or os.environ.get("AGENTKIT_FORBID_EMAILS"))
        lock_paths = tuple(_kc_lock_path(s) for s in kc_services) + ((_kc_lock_path(*guard),) if guard else ())
        def destinations(lock_fd=None, harness_locked=False):
            targets = [t for t in (target_a, plan_dst(dst_b)) if t]
            h_lock = os.path.join(os.path.realpath(os.path.dirname(raw_h_lock)), os.path.basename(raw_h_lock))
            paths = targets + [lock_path, h_lock]
            lock_ids = file_ids([lock_path], os.lstat) if lock_fd is None else file_ids([lock_fd], os.fstat)
            try: h_ids = file_ids([h_lock], os.lstat)
            except PermissionError:
                if harness_locked: raise
                h_ids = []
            ids, source_ids = file_ids(targets) + lock_ids + h_ids, file_ids(sources + [src_b])
            # each file written is its own, never another one written or a source; sources may share one
            if (len(set(paths)) < len(paths) or any(Path(x) in Path(y).parents for x in paths for y in paths)
                    or len(set(ids)) < len(ids) or set(ids) & set(source_ids)):
                raise ValueError("invalid destination pair")
            if (kc_services or guard or _held_lock_ids()) and _overlaps_locks(
                    paths + originals + [dst_b, lock_dir, *sources, src_b], ids + source_ids, lock_paths):
                raise ValueError("destination overlaps Keychain locks")
            return targets
        def bad_email(data, fresh=True):
            if not check_email: return False
            email = follow(data, f"{merge_key}.emailAddress")
            return bool(check("stage_login", email, fresh=fresh) if isinstance(email, str) else fail("stage_login"))
        targets = destinations()
        if bad_email(src_b_data, fresh=False): return 1
        with ExitStack() as locks:
            if guard:
                locks.enter_context(_kc_lock(*guard))
                src_b_data = read_b()
                if bad_email(src_b_data): return 1
                targets = destinations()
            for path in targets + [lock_path]: ensure_parent(os.path.dirname(path))
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            locks.callback(os.close, lock_fd)
            st = os.fstat(lock_fd)
            # a lock linked to a destination since the check would hand it the lock's mode
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or (st.st_dev, st.st_ino) in file_ids(targets):
                raise OSError(f"not a lock of its own: {lock_path}")
            os.fchmod(lock_fd, 0o600)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            for svc in sorted(set(kc_services)): locks.enter_context(_kc_lock(svc))
            # A seat can replace a config symlink while we wait. Resolve and check it under its lock.
            locks.enter_context(config.harness_lock(Path(dst_b)))
            target_b = destinations(lock_fd, harness_locked=True)[-1]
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
                # The CLI must report a completed swap even with a pending interrupt.
                if __name__ == "__main__" and kc_services: old_mask = None
            except BaseException:
                for back in undo:
                    try: back()
                    except Exception: pass   # one that cannot go back holds back no other
                raise
            finally:
                try: unlink_quiet(*temps)
                finally:
                    if old_mask is not None: signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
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
        return [src_a], target_a, os.path.dirname(target_a), swap, dst_a
    return _pair_tx(prepare, src_b, dst_b, merge_key, kc_services=(svc,) if svc else ())

def _kc_quote(s):
    # security -i reads one line and splits it at whitespace outside double quotes
    if any(not ch.isprintable() or (ch.isspace() and ch != " ") for ch in s):
        raise ValueError("Keychain text holds a character security -i cannot quote")
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'

def _kc_cmd(svc, acct, payload, update=True):
    if not svc or not acct: raise ValueError("empty Keychain service or account")
    # printable text, empty too, goes as itself: -X's hex would double it toward the line limit
    secret = (f"-w {_kc_quote(payload.decode('ascii'))}" if all(32 <= b <= 126 for b in payload)
              else f"-X {payload.hex()}")
    cmd = f"add-generic-password{' -U' if update else ''} -s {_kc_quote(svc)} -a {_kc_quote(acct)} {secret}\n".encode()
    if len(cmd) > 4095: raise OSError("Keychain payload exceeds security -i limit")
    return cmd

def _kc_item(verb, svc, acct, *flags):
    """security's verb on one item, None when there is none; its stdin is never open to a prompt."""
    p = subprocess.run(["security", verb, "-s", svc, *(() if acct is None else ("-a", acct)), *flags],
                       stdin=subprocess.DEVNULL, capture_output=True)
    if p.returncode == 44: return None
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

def _kc_write(svc, acct, payload, update=True, on_written=None):
    # on stdin, as every process can read another's argv
    p = subprocess.run(["security", "-i"], input=_kc_cmd(svc, acct, payload, update), capture_output=True)
    if p.returncode: raise OSError(f"security -i exited {p.returncode}")
    if on_written: on_written()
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

def commit_keychain(stage_svc, target_svc, account, lock_dir, req_dotpath, src_b, dst_b, merge_key, clear_file=None):
    def prepare():
        if not stage_svc or not target_svc or not account: raise ValueError("empty Keychain service or account")
        if stage_svc == target_svc: raise ValueError("stage and target Keychain service are one")
        # a file a reader falls back to would still answer with the login the Keychain replaced
        is_link = clear_file is not None and os.path.islink(clear_file)
        target_a = None if clear_file is None else plan_dst(clear_file)
        def swap(undo, temps, target_b, tmp_b, *_):
            found, _, payload = _kc_read(stage_svc, account)
            if not found: raise ValueError(f"no Keychain item {stage_svc}")
            had_old, _, old_val = _kc_read(target_svc, account)
            _kc_cmd(target_svc, account, required(payload, req_dotpath), update=had_old)
            # a read by service alone, as its reader does, could then find either account's item
            if not had_old and _kc_read(target_svc)[0]: raise ValueError(f"another account holds {target_svc}")
            if had_old: _kc_cmd(target_svc, account, old_val)   # its way back must fit before anything changes
            old_a, mode_a = read_reg_mode(target_a, False, True) if target_a else (None, None)
            back_a = None if old_a is None else backup(target_a, old_a, mode_a, temps)
            # a symlink left dangling would send the next write elsewhere
            tmp_a = is_link and back_a and write_temp(os.path.dirname(target_a), b"{}\n", temps, mode_a)
            if had_old:
                undo.append(lambda: _kc_write(target_svc, account, old_val))
                _kc_write(target_svc, account, payload, update=True)
            else:
                _kc_write(target_svc, account, payload, update=False,
                          on_written=lambda: undo.append(lambda: _kc_delete(target_svc, account)))
            if back_a:
                os.replace(tmp_a, target_a) if tmp_a else os.unlink(target_a)
                undo.insert(0, back_a)   # before the Keychain, so a stalled security call holds back no file
            os.replace(tmp_b, target_b)
        return ([], None, lock_dir, swap) if clear_file is None else ([], target_a, os.path.dirname(target_a), swap, clear_file, lock_dir)
    return _pair_tx(prepare, src_b, dst_b, merge_key, kc_services=(stage_svc, target_svc))

def kc_delete(svc, acct):
    if not svc or not acct: return 1
    try:
        with _kc_lock(svc):
            _kc_delete(svc, acct)
            return int(_kc_item("find-generic-password", svc, acct) is not None)
    except (OSError, ValueError): return 1

class _Signalled(BaseException): pass

def kc_exec_locked(prefix, target_svc, cmd):
    if not prefix or not target_svc or not cmd or not cmd[0]: return 1
    signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    saved, armed = {}, False
    def handle(sig, frame):
        if armed: raise _Signalled(sig)
    prev_mask = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
    handlers = {s: h for s in signals if (h := signal.getsignal(s)) != signal.SIG_IGN}
    try:
        for s in handlers: signal.signal(s, handle)
        for _ in range(16):
            stage_dir, fd, held = tempfile.mkdtemp(prefix="stage-login."), None, None
            stage_id = file_ids([stage_dir], os.lstat)
            try:
                os.chmod(stage_dir, 0o700)
                held = os.open(stage_dir, os.O_RDONLY | os.O_DIRECTORY)   # while open, no new dir can reuse its inode
                # resolved once chmod has reached it, and hashed as NFC, so every spelling of one dir is one service
                real_dir = os.path.realpath(stage_dir)
                svc = prefix + hashlib.sha256(unicodedata.normalize("NFC", os.fsencode(real_dir).decode("utf-8")).encode()).hexdigest()[:8]
                if svc == target_svc: continue
                try: fd = _kc_lock_open(svc, blocking=False)
                except BlockingIOError: continue
                armed = True
                signal.pthread_sigmask(signal.SIG_SETMASK, prev_mask)
                occupied = _kc_item("find-generic-password", svc, None)
                signal.pthread_sigmask(signal.SIG_BLOCK, signals)
                armed = False
                if occupied is not None: continue
                os.set_inheritable(fd, True)
                env = dict(AGENTKIT_STAGE_DIR=real_dir, AGENTKIT_STAGE_SVC=svc, AGENTKIT_STAGE_LOCK_FD=str(fd))
                saved = {k: os.environ.get(k) for k in env}
                os.environ.update(env)
                # exec resets caught handlers. Keep ours through the unmask for any queued signal.
                armed = True
                signal.pthread_sigmask(signal.SIG_SETMASK, prev_mask)
                os.execvp(cmd[0], cmd)
                return 1
            finally:
                armed = False   # a signal during SIG_BLOCK must not interrupt cleanup
                signal.pthread_sigmask(signal.SIG_BLOCK, signals)
                try:   # only the empty dir made here: rmdir needs no read of its parent, and a dir put in its place stays
                    if file_ids([stage_dir], os.lstat) == stage_id: os.rmdir(stage_dir)
                except OSError: pass
                if held is not None: os.close(held)
                if fd is not None: os.close(fd)
    except _Signalled as exc: return 128 + exc.args[0]
    except (OSError, ValueError): return 1
    finally:
        for k, v in saved.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v
        for s, handler in handlers.items(): signal.signal(s, handler)
        signal.pthread_sigmask(signal.SIG_SETMASK, prev_mask)
    return 1

def main(argv):
    try: return _dispatch(argv)
    except _Signalled as exc: return 128 + exc.args[0]

def _dispatch(argv):
    cmd, a = (argv[1], argv[2:]) if len(argv) > 1 else ("", [])
    if cmd == "check" and len(a) == 2: return check(*a)
    if cmd == "check-jwt" and len(a) == 4: return check_file(a[0], a[1], lambda d: jwt_claim(d, a[2], a[3]))
    if cmd == "check-json" and len(a) == 3: return check_file(a[0], a[1], lambda d: follow(d, a[2]))
    if cmd == "check-entry" and len(a) == 3: return check_file(a[0], a[1], lambda d: entry_email(d, a[2]))
    if cmd == "has-json" and len(a) == 2: return has_json(lambda: read_reg_mode(a[0])[0], a[1])
    if cmd == "has-json-stdin" and len(a) == 1: return has_json(sys.stdin.buffer.read, a[0])
    if cmd == "keychain-read" and len(a) in (1, 2): return keychain_read(*a)
    if cmd == "kc-delete" and len(a) == 2: return kc_delete(*a)
    if cmd == "kc-exec-locked" and a[2:3] == ["--"]: return kc_exec_locked(*a[:2], a[3:])
    if cmd == "commit":
        if len(a) == 2: return commit(*a)
        if len(a) == 5 and a[2] == "--jwt" and a[3] and a[4]: return commit(a[0], a[1], lambda d: jwt_claim(d, a[3], a[4]))
        if len(a) == 4 and a[2] == "--json" and a[3]: return commit(a[0], a[1], lambda d: follow(d, a[3]))
        if len(a) == 4 and a[2] == "--entry" and a[3]: return commit(a[0], a[1], lambda d: entry_email(d, a[3]))
    if cmd == "commit-pair" and (len(a) == 6 or (len(a) in (8, 10) and a[6] == "--delete-keychain" and a[7]
            and (len(a) == 8 or (a[8] == "--delete-keychain-acct" and a[9])))):
        return commit_pair(*a[:6], *a[7::2])
    if cmd == "commit-keychain" and (len(a) == 8 or (len(a) == 10 and a[8] == "--clear-file" and a[9])):
        return commit_keychain(*a[:8], *a[9:])
    return fail("stage_login", "usage: check[-jwt|-json|-entry]|has-json[-stdin]|keychain-read|kc-exec-locked|kc-delete|commit[-pair|-keychain] ...") + 1

if __name__ == "__main__":
    sys.exit(main(sys.argv))
