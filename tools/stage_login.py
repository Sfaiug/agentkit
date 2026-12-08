"""Stage-login verification and atomic commit helper."""

import base64, json, math, os, stat, sys, tempfile
from pathlib import Path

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
        email = extract(load_json(Path(path).read_bytes()))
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

def atomic_write(directory, name, data):
    fd, tmp = tempfile.mkstemp(prefix=".stage-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            os.fchmod(fd, 0o600)
            fh.write(data)
        os.replace(tmp, os.path.join(directory, name))
    except BaseException:
        try: os.unlink(tmp)
        except OSError: pass
        raise

def ensure_parent(parent):
    cur, missing = parent or ".", []
    while True:
        try:
            st = os.stat(cur)
            break
        except FileNotFoundError:
            head, tail = os.path.split(cur)
            if tail == "..": raise ValueError("'..' in missing parent")
            if not tail or head == cur: raise
            missing.append((cur, tail))
            cur = head or "."
    if not stat.S_ISDIR(st.st_mode):
        raise NotADirectoryError(cur)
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

def main(argv):
    cmd, a = (argv[1], argv[2:]) if len(argv) > 1 else ("", [])
    if cmd == "check" and len(a) == 2: return check(*a)
    if cmd == "check-jwt" and len(a) == 4: return check_file(a[0], a[1], lambda d: jwt_claim(d, a[2], a[3]))
    if cmd == "check-json" and len(a) == 3: return check_file(a[0], a[1], lambda d: follow(d, a[2]))
    if cmd == "check-entry" and len(a) == 3: return check_file(a[0], a[1], lambda d: entry_email(d, a[2]))
    if cmd == "commit" and len(a) == 2: return commit(*a)
    return fail("stage_login", "usage: check|check-jwt|check-json|check-entry|commit ...") + 1

if __name__ == "__main__":
    sys.exit(main(sys.argv))
