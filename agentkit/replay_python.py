"""Whether a project's installed tree still holds exactly what it held before.

Hidden here: how a tree is walked and read, which entries count as evidence, and how much work
one comparison may cost.  Times and sizes alone are no evidence: a write through a shared memory
map, or a second one within a clock tick, can leave them as they were, so every file is read.
`contents` assumes nothing about what files do; `stamp` recognizes an ordinary linked `.venv`
without running its interpreter, treating the host's Python and standard library as host deps.
"""

import hashlib
import os
import re
import stat
import struct

# A real installation held 915 MiB in 19,505 files: room for two of them.  A larger one declines.
_MAX_BYTES = 2 * 1024**3
_MAX_ENTRIES = 100_000
_CHUNK = 1024 * 1024
_CFG_MAX = 64 * 1024
# What setuptools installs, whole: any other byte could add a path or run other code.
_SETUPTOOLS_PTH = (b"import os; var = 'SETUPTOOLS_USE_DISTUTILS'; "
                   b"enabled = os.environ.get(var, 'local') == 'local'; "
                   b"enabled and __import__('_distutils_hack').add_shim(); \n")
_MACHO = {b"\xfe\xed\xfa\xce": (">", 28), b"\xce\xfa\xed\xfe": ("<", 28),
          b"\xfe\xed\xfa\xcf": (">", 32), b"\xcf\xfa\xed\xfe": ("<", 32)}


def _need(held):
    if not held:
        raise OSError("no evidence of what this tree holds")


def _fields(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _digest(path, fields, size):
    """The digest of the regular file `fields` describes, if it stays that file while read."""
    # One swapped for a pipe since must not block.
    with open(path, "rb", buffering=0, opener=lambda name, flags: os.open(
            name, flags | os.O_NONBLOCK | os.O_NOCTTY)) as file:
        _need(_fields(os.fstat(file.fileno())) == fields)
        digest = hashlib.sha256()
        while size:
            chunk = file.read(min(size, _CHUNK))
            _need(chunk)
            size -= len(chunk)
            digest.update(chunk)
        # A kernel file says it is empty and is not.
        _need(file.read(1) == b"" and _fields(os.fstat(file.fileno())) == fields)
    return digest.digest()


def _read(path, fields, limit, whole=True):
    """Up to `limit` bytes of `fields`, declining if more exist when `whole`."""
    with open(path, "rb", buffering=0, opener=lambda name, flags: os.open(
            name, flags | os.O_NONBLOCK | os.O_NOCTTY)) as file:
        _need(_fields(os.fstat(file.fileno())) == fields)
        need, data = limit + (1 if whole else 0), bytearray()
        while len(data) < need and (chunk := file.read(need - len(data))):
            data.extend(chunk)
        _need((not whole or len(data) <= limit) and _fields(os.fstat(file.fileno())) == fields)
    return bytes(data)


def _absent(path):
    """Fail unless `path` is confirmed missing, never turning I/O errors into absence."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return
    raise OSError("unexpected startup override")


def _is_binary(head, size):
    """Whether `head` (up to 64 bytes) and `size` match a complete native executable header."""
    magic = head[:4]
    if (magic == b"\x7fELF" and len(head) >= 52 and head[4] in (1, 2) and head[5] in (1, 2)
            and head[6] == 1 and len(head) >= (eh := 64 if head[4] == 2 else 52)):
        end, is64 = "<" if head[5] == 1 else ">", head[4] == 2
        e_type = struct.unpack(end + "H", head[16:18])[0]
        phoff, shoff = struct.unpack(end + ("QQ" if is64 else "II"), head[32:48] if is64 else head[28:36])
        ehs, phent, phnum, shent, shnum = struct.unpack(end + "HHHHH", head[52:62] if is64 else head[40:50])
        return (e_type in (2, 3) and ehs == eh and phent > 0 and phnum > 0 and phoff >= eh
                and phoff + phent * phnum <= size and (shnum == 0 or (shent > 0 and shoff + shent * shnum <= size)))
    if magic in _MACHO and len(head) >= (hdr := _MACHO[magic][1]):
        ftype, ncmds, cmds = struct.unpack(_MACHO[magic][0] + "3I", head[12:24])
        return ftype == 2 and ncmds > 0 and cmds > 0 and hdr + cmds <= size
    if magic in (b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca") and len(head) >= 28:
        end = ">" if magic == b"\xca\xfe\xba\xbe" else "<"
        end_at = 8 + 20 * (nfat := struct.unpack(end + "I", head[4:8])[0])
        return nfat > 0 and end_at <= len(head) and all(
            off >= end_at and fsize >= 28 and off + fsize <= size
            for off, fsize in (struct.unpack(end + "II", head[i + 8:i + 16]) for i in range(8, end_at, 20)))
    return False


def _follow_python(python, real_root):
    cur, external = python, []
    for _ in range(40):
        if not stat.S_ISLNK((info := os.lstat(cur)).st_mode):
            real = os.path.realpath(cur, strict=True)
            _need(external and os.path.commonpath([real_root, real]) != real_root)
            return real, info, external
        link = os.readlink(cur)
        cur = link if os.path.isabs(link) else os.path.join(os.path.dirname(cur), link)
        if os.path.commonpath([real_root, parent := os.path.realpath(os.path.dirname(cur), strict=True)]) != real_root:
            external.append(os.path.join(parent, os.path.basename(cur)))
    raise OSError("too many symbolic links")


def _check_setup(root):
    """Verify an ordinary linked `.venv` layout and `pyvenv.cfg` before walking the tree."""
    bin_dir, cfg = os.path.join(root, "bin"), os.path.join(root, "pyvenv.cfg")
    _need(stat.S_ISDIR(os.lstat(root).st_mode) and stat.S_ISDIR(os.lstat(bin_dir).st_mode))
    _absent(os.path.join(bin_dir, "pyvenv.cfg"))        # Python reads that first
    _need(stat.S_ISREG((cfg_info := os.lstat(cfg)).st_mode) and cfg_info.st_size <= _CFG_MAX)
    raw = _read(cfg, cfg_fields := _fields(cfg_info), _CFG_MAX)
    _need(b"\x00" not in raw and not raw.startswith(b"\xef\xbb\xbf"))
    settings = {}
    for line in raw.decode("utf-8").replace("\r", "\n").split("\n"):
        if line.strip():
            key, sep, value = line.partition("=")
            _need(sep and (key := key.strip().lower()) and key not in settings)
            settings[key] = value.strip()
    _need(settings.get("include-system-site-packages", "").lower() == "false")
    ver = re.fullmatch(r"(\d{1,3})\.(\d{1,3})\.(\d{1,3})", settings.get("version", ""))
    _need(ver and (int(ver[1]), int(ver[2])) >= (3, 11))

    real_root = os.path.realpath(root, strict=True)
    real, real_info, external = _follow_python(os.path.join(bin_dir, "python"), real_root)
    nv = re.fullmatch(r"python(?:(\d{1,3})(?:\.(\d{1,3}))?[a-z]*)?", os.path.basename(real).lower())
    _need(nv and (nv[1] is None or int(nv[1]) == int(ver[1])) and (nv[2] is None or int(nv[2]) == int(ver[2])))
    _need(stat.S_ISREG(real_info.st_mode) and os.access(real, os.X_OK))
    _need(_is_binary(_read(real, real_fields := _fields(real_info), 128, whole=False), real_info.st_size))
    for step in external:
        _absent(step + "._pth")

    home = settings.get("home", "")
    _need(os.path.isabs(home) and stat.S_ISDIR(os.stat(home).st_mode))
    real_home = os.path.realpath(home, strict=True)
    _need(os.path.commonpath([real_root, real_home]) != real_root and any(os.path.samefile(real_home, os.path.dirname(s)) for s in external))
    if "executable" in settings:
        _need(os.path.isabs(settings["executable"]) and os.path.realpath(settings["executable"], strict=True) == real)
    return (cfg_fields, hashlib.sha256(raw).digest(), real, real_fields, real_home)


def _startup(folder, name, path, target, info, fields, bin_cfg):
    lower = name.lower()
    _need(path != bin_cfg and not lower.endswith(("._pth", ".start")))
    _need(lower.partition(".")[0] not in ("sitecustomize", "usercustomize"))
    if os.path.basename(folder) in ("site-packages", "dist-packages") and lower.endswith(".pth"):
        _need(name == "distutils-precedence.pth" and target is None
              and stat.S_ISREG(info.st_mode) and info.st_size == len(_SETUPTOOLS_PTH))
        _need((raw := _read(path, fields, len(_SETUPTOOLS_PTH))) == _SETUPTOOLS_PTH)
        return raw
    return None


def contents(venv, _setup=None):
    """A fingerprint of everything installed in the directory `venv`, or None where any of it
    cannot be known.  Two equal ones mean the tree held the same both times."""
    whole = hashlib.sha256()
    left, entries = _MAX_BYTES, 0
    digests = {}        # by file, as many names can lead to one
    try:
        if _setup:
            cfg_fields, cfg_digest, real_python, real_fields, real_home = _setup
            cfg_path, bin_dir = os.path.join(venv, "pyvenv.cfg"), os.path.join(venv, "bin")
            py_path, bin_cfg = os.path.join(bin_dir, "python"), os.path.join(bin_dir, "pyvenv.cfg")
            saw_cfg = saw_py = False
            whole.update(repr(real_home).encode())
        info = os.lstat(venv)
        _need(stat.S_ISDIR(info.st_mode))
        whole.update(repr(_fields(info)).encode())
        # A list, not recursion: the system's own path limit then ends a tree too deep.
        pending = [(os.fspath(venv), _fields(info))]
        while pending:
            folder, listed = pending.pop()
            names = []
            with os.scandir(folder) as found:
                for entry in found:
                    entries += 1
                    _need(entries <= _MAX_ENTRIES)
                    names.append(entry.name)
            _need(_fields(os.lstat(folder)) == listed)
            for name in sorted(names):
                path = os.path.join(folder, name)
                info = os.lstat(path)
                seen = [path, _fields(info)]
                target = real = None
                if stat.S_ISLNK(info.st_mode):
                    target = os.readlink(path)
                    info = os.stat(path)
                    real = os.path.realpath(path, strict=True)
                    seen += [target, real, _fields(info)]
                fields = _fields(info)
                raw = _startup(folder, name, path, target, info, fields, bin_cfg) if _setup else None
                if raw is not None and fields not in digests:
                    left -= info.st_size
                    _need(left >= 0)
                    digests[fields] = hashlib.sha256(raw).digest()
                if stat.S_ISDIR(info.st_mode):
                    if target is None:
                        pending.append((path, fields))
                    else:
                        # The one directory link environments have.  The walk takes lib itself, and
                        # declines it where it is a link too.
                        lib = b"lib" if isinstance(venv, bytes) else "lib"
                        _need(target == lib and path == os.path.join(venv, lib + (b"64" if isinstance(venv, bytes) else "64")))
                else:
                    _need(stat.S_ISREG(info.st_mode))
                    if fields not in digests:
                        left -= info.st_size
                        _need(left >= 0)
                        digests[fields] = _digest(path, fields, info.st_size)
                    seen.append(digests[fields])
                    if _setup:
                        if path == cfg_path:
                            _need(target is None and fields == cfg_fields and digests[fields] == cfg_digest)
                            saw_cfg = True
                        elif path == py_path:
                            _need(target is not None and real == real_python and fields == real_fields)
                            saw_py = True
                        if folder == bin_dir and real is not None:
                            _absent(real + "._pth")
                whole.update(repr(seen).encode())
        _need(not _setup or (saw_cfg and saw_py))
        return whole.hexdigest()
    except OSError:     # anything else, such as a stop, goes on up
        return None


def stamp(venv):
    """A fingerprint of an ordinary isolated `.venv` at `venv`, or None when unsupported or
    unreadable.  Two equal ones mean the installation held the same both times."""
    try:
        root = (r := os.fsdecode(venv)).rstrip(os.sep) or r[:1]
        setup = _check_setup(root)
    except (OSError, UnicodeDecodeError):       # anything else, such as a stop, goes on up
        return None
    return contents(root, _setup=setup)
