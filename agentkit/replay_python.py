"""Whether a project's isolated Python installation still holds what it held before.

Hidden here: how a tree is walked and read, which entries count as evidence, what an ordinary
linked `.venv` looks like, and how much work one comparison may cost.  Times and sizes alone are
no evidence: a write through a shared memory map, or a second one within a clock tick, can leave
them as they were, so every file is read.  The host's Python and standard library are host
dependencies; the interpreter is never run.
"""

import hashlib
import os
import stat

# A real installation held 915 MiB in 19,505 files: room for two of them.  A larger one declines.
_MAX_BYTES = 2 * 1024**3
_MAX_ENTRIES = 100_000
_CHUNK = 1024 * 1024
_CFG_MAX = 64 * 1024
# What setuptools installs, whole: any other byte could add a path or run other code.
_SETUPTOOLS_PTH = (b"import os; var = 'SETUPTOOLS_USE_DISTUTILS'; "
                   b"enabled = os.environ.get(var, 'local') == 'local'; "
                   b"enabled and __import__('_distutils_hack').add_shim(); \n")
# Native executable headers (ELF and Mach-O): declines empty files and wrapper scripts.
_BINARY_MAGIC = (b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",
                 b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca")


def _need(held):
    if not held:
        raise OSError("no evidence of what this tree holds")


def _root(venv):
    path = os.fspath(venv)
    return path.rstrip(os.sep) or os.sep if len(path) > 1 else path


def _fields(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _open(path, fields):
    # One swapped for a pipe since must not block.
    file = open(path, "rb", buffering=0, opener=lambda name, flags: os.open(
        name, flags | os.O_NONBLOCK | os.O_NOCTTY))
    try:
        _need(_fields(os.fstat(file.fileno())) == fields)
    except BaseException:
        file.close()
        raise
    return file


def _read(path, fields, limit, whole=True):
    """Up to `limit` bytes of `fields`, declining if more exist when `whole`."""
    with _open(path, fields) as file:
        need = limit + 1 if whole else limit
        data = bytearray()
        while len(data) < need:
            chunk = file.read(min(need - len(data), _CHUNK))
            if not chunk:
                break
            data.extend(chunk)
        _need((not whole or len(data) <= limit) and _fields(os.fstat(file.fileno())) == fields)
    return bytes(data)


def _digest(path, fields, size):
    """The digest of the regular file `fields` describes, if it stays that file while read."""
    with _open(path, fields) as file:
        digest = hashlib.sha256()
        while size:
            chunk = file.read(min(size, _CHUNK))
            _need(chunk)
            size -= len(chunk)
            digest.update(chunk)
        # A kernel file says it is empty and is not.
        _need(file.read(1) == b"" and _fields(os.fstat(file.fileno())) == fields)
    return digest.digest()


def _check_setup(root):
    """Verify an ordinary linked `.venv` layout and `pyvenv.cfg` before walking the tree."""
    bin_dir, cfg = os.path.join(root, "bin"), os.path.join(root, "pyvenv.cfg")
    _need(stat.S_ISDIR(os.lstat(root).st_mode) and stat.S_ISDIR(os.lstat(bin_dir).st_mode))
    _need(not os.path.lexists(os.path.join(bin_dir, "pyvenv.cfg")))     # Python reads that first
    cfg_info = os.lstat(cfg)
    _need(stat.S_ISREG(cfg_info.st_mode) and cfg_info.st_size <= _CFG_MAX)
    cfg_fields = _fields(cfg_info)
    raw = _read(cfg, cfg_fields, _CFG_MAX)
    _need(b"\x00" not in raw and not raw.startswith(b"\xef\xbb\xbf"))
    settings = {}
    for line in raw.decode("utf-8").replace("\r", "\n").split("\n"):
        if line.strip():
            key, sep, value = line.partition("=")
            key, value = key.strip().lower(), value.strip()
            _need(sep and key and key not in settings)
            settings[key] = value
    _need(settings.get("include-system-site-packages", "").lower() == "false")

    python = os.path.join(bin_dir, "python")
    _need(stat.S_ISLNK(os.lstat(python).st_mode))       # linked installation, not a copy
    real = os.path.realpath(python, strict=True)
    real_info = os.lstat(real)
    real_fields = _fields(real_info)
    _need(stat.S_ISREG(real_info.st_mode) and os.access(real, os.X_OK))
    _need(_read(real, real_fields, 4, whole=False) in _BINARY_MAGIC)
    # Python 3.11+ also loads a ._pth file beside the resolved base interpreter.
    _need(not os.path.lexists(real + "._pth"))

    home = settings.get("home", "")
    _need(os.path.isabs(home) and stat.S_ISDIR(os.stat(home).st_mode))
    real_root, real_home = os.path.realpath(root, strict=True), os.path.realpath(home, strict=True)
    _need(os.path.commonpath([real_root, real_home]) != real_root)
    _need(os.path.samefile(real_home, os.path.dirname(real)))
    if "executable" in settings:
        exe = settings["executable"]
        _need(os.path.isabs(exe) and os.path.realpath(exe, strict=True) == real)
    return (cfg_fields, hashlib.sha256(raw).digest(), real, real_fields, real_home)


def _startup(folder, name, path, target, info, fields, bin_cfg):
    """Decline startup hooks and verify the one standard setuptools `.pth` file by exact bytes."""
    lower = name.lower()
    _need(path != bin_cfg and not lower.endswith(("._pth", ".start")))
    _need(lower.partition(".")[0] not in ("sitecustomize", "usercustomize"))
    if os.path.basename(folder) in ("site-packages", "dist-packages") and lower.endswith(".pth"):
        _need(name == "distutils-precedence.pth" and target is None
              and stat.S_ISREG(info.st_mode) and info.st_size == len(_SETUPTOOLS_PTH))
        raw = _read(path, fields, len(_SETUPTOOLS_PTH))
        _need(raw == _SETUPTOOLS_PTH)
        return raw
    return None


def _walk(venv, setup=None):
    whole = hashlib.sha256()
    left, entries = _MAX_BYTES, 0
    digests = {}        # by file, as many names can lead to one
    try:
        if setup:
            cfg_fields, cfg_digest, real_python, real_fields, real_home = setup
            cfg_path, bin_dir = os.path.join(venv, "pyvenv.cfg"), os.path.join(venv, "bin")
            python_path, bin_cfg = os.path.join(bin_dir, "python"), os.path.join(bin_dir, "pyvenv.cfg")
            saw_cfg = saw_python = False
            whole.update(repr(real_home).encode())
        info = os.lstat(venv)
        _need(stat.S_ISDIR(info.st_mode))
        whole.update(repr(_fields(info)).encode())
        # A list, not recursion: the system's own path limit then ends a tree too deep.
        pending = [(venv, _fields(info))]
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
                raw = _startup(folder, name, path, target, info, fields, bin_cfg) if setup else None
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
                        _need(target == "lib" and path == os.path.join(venv, "lib64"))
                else:
                    _need(stat.S_ISREG(info.st_mode))
                    if fields not in digests:
                        left -= info.st_size
                        _need(left >= 0)
                        digests[fields] = _digest(path, fields, info.st_size)
                    seen.append(digests[fields])
                    if setup:
                        if path == cfg_path:
                            _need(target is None and fields == cfg_fields
                                  and digests[fields] == cfg_digest)
                            saw_cfg = True
                        elif path == python_path:
                            _need(target is not None and real == real_python
                                  and fields == real_fields)
                            saw_python = True
                        if folder == bin_dir and real is not None:
                            _need(not os.path.lexists(real + "._pth"))
                whole.update(repr(seen).encode())
        if setup:
            _need(saw_cfg and saw_python)
        return whole.hexdigest()
    except OSError:     # anything else, such as a stop, goes on up
        return None


def contents(venv):
    """A fingerprint of everything installed in the directory `venv`, or None where any of it
    cannot be known.  Two equal ones mean the tree held the same both times."""
    return _walk(_root(venv))


def stamp(venv):
    """A fingerprint of an ordinary isolated `.venv` at `venv`, or None when unsupported or
    unreadable.  Two equal ones mean the installation held the same both times."""
    try:
        root = _root(venv)
        setup = _check_setup(root)
    except (OSError, UnicodeDecodeError):       # anything else, such as a stop, goes on up
        return None
    return _walk(root, setup)
