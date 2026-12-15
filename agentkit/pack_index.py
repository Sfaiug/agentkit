"""Bootstrap a repository's first plain multi-pack-index without repacking a busy store.

Hides the staging object directory, pack-set verification, layout checks and atomic
create-if-absent publish from `gc.git_housekeeping`, so busy stores with many packs gain
fast lookups while existing layouts, opt-outs, locks, races or Git failures simply skip.
"""

from contextlib import ExitStack, contextmanager
import fcntl, os, re, stat, subprocess, tempfile
from pathlib import Path
from . import config, gitcall, retention

DEFAULT_PACK_LIMIT = 50         # Git's built-in gc.autoPackLimit default when absent
TIMEOUT = 60                    # bounded foreground cap for local config, write and verify
_PACK = re.compile(r"^(pack-[0-9a-f]{40}(?:[0-9a-f]{24})?)\.(pack|idx|rev|mtimes)$")
_PLAIN_EXT = {"extensions.worktreeconfig", "extensions.relativeworktrees", "extensions.objectformat"}

def _odd(text): return any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in text)
def _plain_path(path): return retention.safe(path) and not _odd(str(path))
def _git(repo, env, *args): return gitcall.tool_run(["git", "-C", str(repo), *args], timeout=TIMEOUT, env=env, once=True)
def _same_dir_time(fd, st): now = os.fstat(fd); return (now.st_mtime_ns, now.st_ctime_ns) == (st.st_mtime_ns, st.st_ctime_ns)

def _exists_at(name, fd):
    try: os.lstat(name, dir_fd=fd); return True
    except FileNotFoundError: return False

def _git_pointer(repo):
    st = os.lstat(Path(repo) / ".git")
    return (("dir", st.st_dev, st.st_ino) if stat.S_ISDIR(st.st_mode) else
            ("file", st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
            if stat.S_ISREG(st.st_mode) else None)

@contextmanager
def _pinned_store(common):
    """Pin common, objects, pack (and objects/info if present) without following symlinks."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        opened, parent = [], None
        for name in (common, "objects", "pack"):
            fd = os.open(name, flags, dir_fd=parent); stack.callback(os.close, fd)
            opened.append((fd, os.fstat(fd))); parent = fd
        (cfd, cst), (ofd, ost), (pfd, pst) = opened
        try: ifd = os.open("info", flags, dir_fd=ofd); stack.callback(os.close, ifd); ist = os.fstat(ifd)
        except FileNotFoundError: ifd, ist = None, None
        ok = (all(st.st_uid == os.getuid() for _, st in opened) and (ist is None or ist.st_uid == os.getuid())
              and len({cst.st_dev, ost.st_dev, pst.st_dev}) == 1 and os.path.samestat(cst, os.lstat(common)))
        yield (cfd, cst, ofd, ost, pfd, pst, ifd, ist) if ok else None

def _plain_layout(cfd, ofd, ifd, ist):
    return (not _exists_at("commondir", cfd) and (not _exists_at("info", ofd) if ifd is None else
            os.path.samestat(ist, os.lstat("info", dir_fd=ofd))
            and not _exists_at("alternates", ifd) and not _exists_at("http-alternates", ifd)))

def _scan_packs(pfd):
    """(sorted ordinary pack stems, full stat map of pack dir entries), or None if disqualified."""
    names = sorted(os.listdir(pfd))
    if not names or any(name.startswith("multi-pack-index") for name in names): return None
    by_ext, files = {"pack": set(), "idx": set(), "rev": set(), "mtimes": set()}, {}
    for name in names:
        match = _PACK.fullmatch(name)
        if not match: return None
        st = os.lstat(name, dir_fd=pfd)
        if not stat.S_ISREG(st.st_mode): return None
        stem, ext = match.groups()
        by_ext[ext].add(stem)
        files[name] = (st.st_dev, st.st_ino, st.st_mode, st.st_nlink, st.st_uid, st.st_gid,
                       st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    packs, mtimes = by_ext["pack"], by_ext["mtimes"]
    # Cruft packs carry .mtimes for expiration; exclude them from staging so Git handles them.
    ordinary = sorted(packs - mtimes)
    if not (ordinary and packs == by_ext["idx"] and by_ext["rev"] <= packs and mtimes <= packs): return None
    return (ordinary, files) if sorted(os.listdir(pfd)) == names else None

def _eligible_config(repo, env, pair_count):
    code, out, _ = _git(repo, env, "config", "--type=int", "--get", "gc.autoPackLimit")
    limit = DEFAULT_PACK_LIMIT if code == 1 else (int(out.strip()) if code == 0 else 0)
    if limit <= 0 or pair_count <= limit: return False
    code, out, _ = _git(repo, env, "config", "--type=bool", "--get", "core.multiPackIndex")
    if code not in (0, 1) or (code == 0 and out.strip() != "true"): return False
    code, out, _ = _git(repo, env, "config", "--get-regexp", r"^extensions\.")
    return code == 1 or (code == 0 and all(line.split(None, 1)[0] in _PLAIN_EXT for line in out.splitlines() if line.strip()))

def _pinned_paths(repo, git_ptr, common, cfd, cst, ofd, ost, pst):
    return (_git_pointer(repo) == git_ptr and _plain_path(common)
            and os.path.samestat(cst, os.lstat(common))
            and os.path.samestat(ost, os.lstat("objects", dir_fd=cfd))
            and os.path.samestat(pst, os.lstat("pack", dir_fd=ofd)))

def _same_repo(repo, git_ptr, env, common, cfd, cst, ofd, ost, pst):
    code, out, _ = _git(repo, env, "rev-parse", "--path-format=absolute", "--git-common-dir", "--git-path", "objects")
    lines = out.removesuffix("\n").split("\n")
    return (code == 0 and len(lines) == 2 and not any(not l or _odd(l) for l in lines)
            and _pinned_paths(repo, git_ptr, common, cfd, cst, ofd, ost, pst)
            and _plain_path(Path(lines[0])) and _plain_path(Path(lines[1]))
            and os.path.samestat(cst, os.lstat(lines[0])) and os.path.samestat(ost, os.lstat(lines[1])))

def bootstrap(repo, common):
    """Bootstrap the first plain multi-pack-index for `repo`'s `common` store; True if created."""
    try:
        common, git_ptr = Path(common), _git_pointer(repo)
        if not _plain_path(common) or _odd(str(repo)) or git_ptr is None: return False
        with _pinned_store(common) as store:    # fast pre-check: 0 Git calls when empty/indexed/unusual
            if store is None or not _plain_layout(store[0], store[2], store[6], store[7]) or not _scan_packs(store[4]): return False
            pre_cst = store[1]
        with gitcall.repository_lock(repo, blocking=False) as (env, locked_common), _pinned_store(common) as store:
            if store is None: return False
            cfd, cst, ofd, ost, pfd, pst, ifd, ist = store
            fcntl.flock(cfd, fcntl.LOCK_SH | fcntl.LOCK_NB)     # bind shared lock to the pinned store inode
            if not os.path.samestat(cst, pre_cst) or not os.path.samestat(cst, os.lstat(locked_common)): return False
            scanned = _scan_packs(pfd) if _plain_layout(cfd, ofd, ifd, ist) else None
            if (not scanned or not _eligible_config(repo, env, len(scanned[0]))
                    or not _same_repo(repo, git_ptr, env, common, cfd, cst, ofd, ost, pst)):
                return False
            with tempfile.TemporaryDirectory(prefix=".ak-midx-", dir=common) as tmp:
                stage_pack = Path(tmp) / "pack"; stage_pack.mkdir(mode=0o700)
                for stem in scanned[0]:
                    for ext in ("idx", "pack"):
                        os.symlink(str(common / "objects" / "pack" / f"{stem}.{ext}"), stage_pack / f"{stem}.{ext}")
                stage_env = {**env, "GIT_OBJECT_DIRECTORY": tmp, "GIT_ALTERNATE_OBJECT_DIRECTORIES": None}
                if any(_git(repo, stage_env, "multi-pack-index", "--object-dir", tmp, sub, "--no-progress")[0] != 0
                       for sub in ("write", "verify")): return False
                staged = stage_pack / "multi-pack-index"; st = staged.lstat()
                if ([n for n in os.listdir(stage_pack) if n.startswith("multi-pack-index")] != ["multi-pack-index"]
                        or not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_dev != pst.st_dev
                        or not _same_repo(repo, git_ptr, env, common, cfd, cst, ofd, ost, pst)
                        or not _plain_layout(cfd, ofd, ifd, ist) or _scan_packs(pfd) != scanned
                        or not _pinned_paths(repo, git_ptr, common, cfd, cst, ofd, ost, pst)
                        or _exists_at("commondir", cfd) or not _same_dir_time(ofd, ost) or not _same_dir_time(pfd, pst)
                        or (ifd is not None and not _same_dir_time(ifd, ist))): return False
                os.link(str(staged), "multi-pack-index", dst_dir_fd=pfd, follow_symlinks=False)
                return True
    except (gitcall.RepositoryBusy, gitcall.Stopped, config.Error, OSError, ValueError, subprocess.SubprocessError):
        return False
