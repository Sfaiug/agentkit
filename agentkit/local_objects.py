"""Read local Git objects even on Git versions that ignore GIT_NO_LAZY_FETCH.

A private bare repository borrows only the checkout's object store (including its
alternates). With no inherited configuration, refs or remotes, Git has no promisor
to ask for a missing object.
"""

from collections.abc import Iterable, Mapping
from contextlib import contextmanager, suppress
import os
from pathlib import Path
import re
import select, signal, stat, struct, time
import subprocess
import tempfile
import zlib

from . import config, gitcall, plan, retention

_HEX = re.compile(r"[0-9a-f]+")
_IDX_V2 = b"\xfftOc\x00\x00\x00\x02"
_BIG_FILE = ("-c", "core.bigFileThreshold=1m")
_STREAM_CHUNK = 65536


def _oid(value, width=None):
    return (isinstance(value, str) and (len(value) in (40, 64) if width is None else len(value) == width)
            and _HEX.fullmatch(value) is not None and bool(value.strip("0")))


def _valid_head(head):
    # Git recognizes a checkout from the HEAD prefix alone. Even a legacy symlink
    # can name an unborn branch, so never follow the ref to validate it.
    if head.is_symlink():
        return os.readlink(head).startswith("refs/")
    if not head.is_file():
        return False
    with head.open("rb") as stream:
        return re.match(rb"ref:[ \t\r\n]*refs/|[0-9a-fA-F]{40}", stream.read(255)) is not None


@contextmanager
def reader(checkout, algorithm, shallow=()):
    checkout = retention.resolved_directory(checkout)
    # Reading objects can follow a directory link that retention cannot claim as owned.
    own = retention.git_directory(checkout, follow_links=True)
    common = retention.shared_directory(own)
    # HEAD belongs to the individual worktree, even when refs and objects are shared.
    if not _valid_head(own / "HEAD") or not (common / "refs").is_dir():
        raise ValueError("incomplete Git checkout")
    # Git accepts C-quoted alternates. A newline in a path must stay in that one store's name.
    path = os.fsencode(retention.resolved_directory(common / "objects"))
    quoted = path.replace(b'\\', b'\\\\').replace(b'"', b'\\"').replace(b'\n', b'\\n').replace(b'\r', b'\\r')

    with tempfile.TemporaryDirectory() as scratch:
        repo = Path(scratch)
        (repo / "HEAD").write_bytes(b"ref: refs/heads/main\n")
        (repo / "refs").mkdir()
        (repo / "objects/info").mkdir(parents=True)
        (repo / "objects/info/alternates").write_bytes(b'"' + quoted + b'"\n')
        # Git reads none of a shallow commit's parents, so a walk ends there even where they
        # are absent. Even an empty file would make Git treat every read as shallow.
        if shallow:
            (repo / "shallow").write_text("".join(f"{oid}\n" for oid in shallow))
        # Disable commit-graph so a damaged cache never masks intact local objects.
        (repo / "config").write_bytes(b"[core]\ncommitGraph = false\n" + (b"repositoryformatversion = 1\n[extensions]\nobjectformat = sha256\n" if algorithm == "sha256" else b""))

        env = {k: v for k, v in gitcall.tool_env().items() if not k.startswith("GIT_")}
        env.update(GIT_DIR=".", GIT_CONFIG_NOSYSTEM="1", HOME=scratch, XDG_CONFIG_HOME=scratch,
                   GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1")

        def git(*args, input=b"", stdout=subprocess.PIPE):
            return subprocess.run(["git", *args], cwd=repo, env=env, input=input,
                                  stdout=stdout, stderr=subprocess.PIPE, timeout=gitcall.local_cap())

        git._context = (repo, env)

        def matches_format():
            # Only Git holds its format rules (versions, repeats, unknown extensions). Asked in this
            # checkout's own Git directory, not the primary checkout's, it answers as it would here;
            # an explicit --git-dir needs no safe.directory, which this env's lack of global config
            # could not supply.
            result = git("--git-dir", str(own), "rev-parse", "--show-object-format")
            return not result.returncode and result.stdout == f"{algorithm}\n".encode()

        yield git, matches_format


def _idx_oids(path, expected, width):
    # Pack index v2 stores sorted raw OIDs right after the 8-byte header and 256-entry fanout.
    size = width // 2
    with path.open("rb") as stream:
        header = stream.read(1032)
        if len(header) != 1032 or header[:8] != _IDX_V2 or struct.unpack(">I", header[-4:])[0] != len(expected):
            return False
        table = stream.read(len(expected) * size)
    return (len(table) == len(expected) * size
            and {table[i:i + size].hex() for i in range(0, len(table), size)} == expected)


def _walk(repo, env, tip, targets, width):
    remaining, child, emitted, unseen = set(targets), {}, set(), set()
    deadline = time.monotonic() + gitcall.local_cap()
    args = ("git", "-c", "core.commitGraph=false", "rev-list", "--parents", "--missing=print", tip, "--")
    # Stream lines so recent ancestors stop rev-list before buffering all history,
    # keeping stderr in scratch so it can never fill a pipe and block stdout.
    with tempfile.TemporaryFile(dir=repo) as errfile:
        proc = subprocess.Popen(args, cwd=repo, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=errfile)
        eof = terminated = killed = False
        poll = select.poll()
        poll.register(proc.stdout, select.POLLIN)
        try:
            pending = b""
            while remaining:
                wait = deadline - time.monotonic()
                if wait <= 0 or not poll.poll(wait * 1000):
                    raise subprocess.TimeoutExpired(args, gitcall.local_cap())
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    eof = not pending
                    break
                *parts, pending = (pending + chunk).split(b"\n")
                for raw in parts:
                    # A missing parent ends that path. Only an explicit report can
                    # account for it at EOF, and it never counts as a visited commit.
                    if raw.startswith(b"?"):
                        missing = raw[1:].decode("ascii")
                        if missing not in unseen:
                            return None
                        unseen.remove(missing)
                        continue
                    tokens = raw.decode("ascii").split(" ")
                    if not tokens or not all(_oid(t, width) for t in tokens):
                        return None
                    commit, *parents = tokens
                    if commit in emitted or (commit != tip if not emitted else commit not in child):
                        return None
                    emitted.add(commit)
                    unseen.discard(commit)
                    for p in parents:
                        if p not in emitted:
                            unseen.add(p)
                            child.setdefault(p, commit)
                    remaining.discard(commit)
                    if not remaining:
                        break
        finally:
            if eof:
                with suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=max(0.0, deadline - time.monotonic()))
                eof = proc.poll() is not None
            if proc.poll() is None:
                terminated = True
                proc.terminate()
                with suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=gitcall.TOOL_GRACE)
                if proc.poll() is None:
                    killed = True
                    proc.kill()
                    proc.wait()
            proc.stdout.close()
        if errfile.seek(0, os.SEEK_END) or not emitted or (not eof and remaining):
            return None
        ok = (proc.returncode == 0 and not unseen if eof else
              proc.returncode == 0 or (terminated and proc.returncode == -signal.SIGTERM)
              or (killed and proc.returncode == -signal.SIGKILL))
        return (set(targets) - remaining, child) if ok else None


def _alternates(repo, env):
    # A failed pack-objects (e.g. during walk_safe) can leave tmp_pack_* in repo/objects/pack,
    # which makes count-objects warn on stderr; inspect alternates from a clean object dir.
    with tempfile.TemporaryDirectory(dir=repo, prefix="alt-") as tmp:
        alt_dir = Path(tmp)
        (alt_dir / "info").mkdir()
        (alt_dir / "info/alternates").write_bytes((repo / "objects/info/alternates").read_bytes())
        out = subprocess.run(["git", "count-objects", "-v"], cwd=repo,
                             env={**env, "GIT_OBJECT_DIRECTORY": str(alt_dir)},
                             capture_output=True, timeout=gitcall.local_cap())
    if out.returncode or out.stderr or not out.stdout.endswith(b"\n"):
        return None
    stores = []
    try:
        for line in out.stdout[:-1].split(b"\n"):
            if line.startswith(b"alternate: "):
                raw = line[11:]
                if not raw:
                    return None
                store = Path(plan._alternate(raw))
                if not store.is_absolute() or not store.is_dir():
                    return None
                stores.append(store)
    except (config.Error, OSError, ValueError):
        return None
    return tuple(dict.fromkeys(stores)) if stores else None


def _stat_sig(path, deadline):
    if time.monotonic() >= deadline:
        raise subprocess.TimeoutExpired(["git"], gitcall.local_cap())
    try:
        info = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired(["git"], gitcall.local_cap())
        return None
    if time.monotonic() >= deadline:
        raise subprocess.TimeoutExpired(["git"], gitcall.local_cap())
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _loose_sig(path, deadline):
    # core.bigFileThreshold streams large loose blobs and stops at zlib EOF without
    # checking trailing bytes; verify any loose file holds one exact zlib stream and
    # return its stat signature (None if absent, False if invalid).
    if time.monotonic() >= deadline:
        raise subprocess.TimeoutExpired(["git"], gitcall.local_cap())
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except (FileNotFoundError, NotADirectoryError):
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired(["git"], gitcall.local_cap())
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return False
        sig = (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        decomp = zlib.decompressobj()
        with os.fdopen(fd, "rb") as stream:
            fd = None
            while chunk := stream.read(_STREAM_CHUNK):
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(["git"], gitcall.local_cap())
                if decomp.eof:
                    return False
                decomp.decompress(chunk, _STREAM_CHUNK)
                while not decomp.eof and decomp.unconsumed_tail:
                    if time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(["git"], gitcall.local_cap())
                    decomp.decompress(decomp.unconsumed_tail, _STREAM_CHUNK)
                if decomp.unused_data:
                    return False
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(["git"], gitcall.local_cap())
            return sig if (decomp.eof and not decomp.unused_data) else False
    except zlib.error:
        return False
    finally:
        if fd is not None:
            os.close(fd)


def _prove(git, tip, claims, inspect=None):
    """(found, inspected) on a verified pack, (set(), None) when none reach tip, (found, None) on dep failure, or None."""
    ctx = getattr(git, "_context", None)
    if ctx is None or not _oid(tip) or not isinstance(claims, Mapping):
        return None
    repo, env = ctx
    width, valid = len(tip), {}
    for merge, cited in claims.items():
        if _oid(merge, width) and not isinstance(cited, (str, bytes, bytearray)) and isinstance(cited, Iterable):
            deps = tuple(cited)
            if all(_oid(oid, width) for oid in deps):
                valid[merge] = deps
    if not valid:
        return set(), None

    stores = None

    def loose_snapshot(deps):
        nonlocal stores
        if not deps:
            return ()
        if stores is None and (stores := _alternates(repo, env)) is None:
            return None
        deadline = time.monotonic() + gitcall.local_cap()
        entries = [(alt := store / "info/alternates", _stat_sig(alt, deadline)) for store in stores]
        for oid in deps:
            for store in stores:
                path = store / oid[:2] / oid[2:]
                sig = _loose_sig(path, deadline)
                if sig is False:
                    return None
                entries.append((path, sig))
        return entries

    def loose_unchanged(snapshot):
        if not snapshot:
            return True
        # An alternate added between enumeration and the first stat escapes the file checks.
        if _alternates(repo, env) != stores:
            return False
        deadline = time.monotonic() + gitcall.local_cap()
        return all(_stat_sig(path, deadline) == sig for path, sig in snapshot)

    def pack_verify(needed, witness, check=None):
        if (snapshot := loose_snapshot(sorted(needed - witness))) is None:
            return None
        with tempfile.TemporaryDirectory(dir=repo, prefix="proof-") as tmp:
            pack_dir = Path(tmp)
            (pack_dir / "pack").mkdir()
            prefix = f"{pack_dir.name}/pack/proof"
            pack = git(*_BIG_FILE, "pack-objects", "--window=0", "--threads=1", "--no-reuse-delta", prefix,
                       input="".join(f"{oid}\n" for oid in sorted(needed)).encode("ascii"))
            digest = pack.stdout[:-1].decode("ascii") if pack.stdout.endswith(b"\n") else ""
            if pack.returncode or pack.stderr or not _oid(digest, width):
                return None
            stem = f"{prefix}-{digest}"
            verify = git(*_BIG_FILE, "index-pack", "--threads=1", "--verify", "--fsck-objects", f"{stem}.pack")
            if (verify.returncode or verify.stdout or verify.stderr
                    or not _idx_oids(repo / f"{stem}.idx", needed, width)
                    or not loose_unchanged(snapshot)):
                return None
            # Re-read witness parents solely from the verified pack (no alternates).
            pack_env = {**env, "GIT_OBJECT_DIRECTORY": str(pack_dir)}
            pack_git = lambda *args, input=b"": subprocess.run(
                ["git", *args], cwd=repo, env=pack_env, input=input, capture_output=True, timeout=gitcall.local_cap())
            recheck = pack_git("-c", "core.commitGraph=false", "rev-list", "--no-walk=unsorted", "--parents", "--stdin",
                               input="".join(f"{oid}\n" for oid in sorted(witness)).encode("ascii"))
            if recheck.returncode or recheck.stderr or not recheck.stdout.endswith(b"\n"):
                return None
            parents = {}
            for raw in recheck.stdout[:-1].split(b"\n"):
                tokens = raw.decode("ascii").split(" ")
                if not tokens or not all(_oid(t, width) for t in tokens) or tokens[0] in parents:
                    return None
                parents[tokens[0]] = set(tokens[1:])
            return None if parents.keys() != witness else (parents if check is None else check(pack_git, parents))

    def walk_safe(targets):
        # Fsck-verified BFS skips corrupt/malformed parents and stops once every target is settled.
        deadline = time.monotonic() + gitcall.local_cap()
        def verified(oids):
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(["git"], gitcall.local_cap())
            return got if (got := pack_verify(set(oids), set(oids))) is not None else (
                {} if len(oids) == 1 else verified(oids[:len(oids) // 2]) | verified(oids[len(oids) // 2:]))
        remaining, child, visited, frontier = set(targets), {}, set(), [tip]
        while frontier and remaining:
            got, nxt = verified(frontier), []
            for commit in frontier:
                remaining.discard(commit)
                if commit in got:
                    visited.add(commit)
                    for parent in got[commit]:
                        if parent not in visited and parent not in child:
                            child[parent] = commit; nxt.append(parent)
                if not remaining:
                    break
            frontier = nxt
        return (set(targets) & visited, child) if tip in visited else None
    def verify_walk(found, child):
        witness = {tip}
        for node in found:
            while node not in witness:
                witness.add(node); node = child[node]
        check = lambda pg, ps: (None if not all(n in ps[child[n]] for n in witness if n != tip)
                                else (found, None) if inspect is None else (None if (g := inspect(pg, found)) is None else (found, g)))
        return witness, pack_verify(witness.union(*(valid[m] for m in found)), witness, check)
    try:
        walked = _walk(repo, env, tip, valid, width)
        if walked is None and inspect is not None: walked = walk_safe(valid)
        if not walked or not walked[0]: return None if walked is None else (set(), None)
        witness, result = verify_walk(*walked)
        if result is not None or inspect is None: return result
        if pack_verify(witness, witness) is None:
            if not (walked := walk_safe(walked[0])) or not walked[0]: return None if walked is None else (set(), None)
            if (result := verify_walk(*walked)[1]) is not None: return result
        return walked[0], None
    except subprocess.TimeoutExpired:
        raise
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def proven(git, tip, claims):
    """Claimed merge IDs backed by intact local Git objects and a real parent chain to tip."""
    try:
        return (proved := _prove(git, tip, claims)) and proved[0] or set()
    except subprocess.TimeoutExpired:
        return set()
