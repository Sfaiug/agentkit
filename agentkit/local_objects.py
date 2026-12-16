"""Read local Git objects even on Git versions that ignore GIT_NO_LAZY_FETCH.

A private bare repository borrows only the checkout's object store (including its
alternates). With no inherited configuration, refs or remotes, Git has no promisor
to ask for a missing object.
"""

from collections.abc import Iterable, Mapping
from contextlib import contextmanager
import os
from pathlib import Path
import re
import selectors, signal, struct, time
import subprocess
import tempfile

from . import gitcall, retention

_HEX = re.compile(r"[0-9a-f]+")
_IDX_V2 = b"\xfftOc\x00\x00\x00\x02"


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
def reader(checkout, algorithm):
    checkout = retention.resolved_directory(checkout)
    common = retention.common_directory(checkout)
    # HEAD belongs to the individual worktree, even when refs and objects are shared.
    if not _valid_head(retention.git_directory(checkout) / "HEAD") or not (common / "refs").is_dir():
        raise ValueError("incomplete Git checkout")
    # Each line names one alternate. Never turn a checkout name into a second store.
    path = os.fsencode(retention.resolved_directory(common / "objects"))
    if b"\n" in path or b"\r" in path:
        raise ValueError("invalid Git object directory")

    with tempfile.TemporaryDirectory() as scratch:
        repo = Path(scratch)
        (repo / "HEAD").write_bytes(b"ref: refs/heads/main\n")
        (repo / "refs").mkdir()
        (repo / "objects/info").mkdir(parents=True)
        (repo / "objects/info/alternates").write_bytes(path + b"\n")
        if algorithm == "sha256":
            (repo / "config").write_bytes(b"[core]\nrepositoryformatversion = 1\n"
                                          b"[extensions]\nobjectformat = sha256\n")

        env = {k: v for k, v in gitcall.tool_env().items() if not k.startswith("GIT_")}
        env.update(GIT_DIR=".", GIT_CONFIG_NOSYSTEM="1", HOME=scratch, XDG_CONFIG_HOME=scratch,
                   GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1")

        def git(*args, input=b""):
            return subprocess.run(["git", *args], cwd=repo, env=env, input=input,
                                  capture_output=True, timeout=gitcall.local_cap())

        git._context = (repo, env)

        def matches_format():
            # Read the format as data, without loading the checkout's settings or includes.
            result = git("config", "--file", str(common / "config"), "--no-includes",
                         "--default", "sha1", "--get", "extensions.objectFormat")
            return not result.returncode and result.stdout.strip() == algorithm.encode()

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
    remaining, found, child, emitted, unseen = set(targets), set(), {}, set(), set()
    deadline = time.monotonic() + gitcall.local_cap()
    args = ("git", "-c", "core.commitGraph=false", "rev-list", "--parents", tip, "--")
    # Stream lines so recent ancestors stop rev-list before buffering all history,
    # keeping stderr in scratch so it can never fill a pipe and block stdout.
    with tempfile.TemporaryFile(dir=repo) as errfile, selectors.DefaultSelector() as selector:
        proc = subprocess.Popen(args, cwd=repo, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=errfile)
        eof = terminated = killed = False
        fd = proc.stdout.fileno()
        selector.register(fd, selectors.EVENT_READ)
        try:
            pending = b""
            while remaining:
                wait = deadline - time.monotonic()
                if wait <= 0 or not selector.select(wait):
                    return None
                chunk = os.read(fd, 65536)
                if not chunk:
                    eof = not pending
                    break
                *parts, pending = (pending + chunk).split(b"\n")
                for raw in parts:
                    tokens = raw.decode("ascii").split(" ")
                    if not tokens or not all(_oid(token, width) for token in tokens):
                        return None
                    commit, *parents = tokens
                    if commit in emitted or (commit != tip if not emitted else commit not in child):
                        return None
                    emitted.add(commit)
                    unseen.discard(commit)
                    for parent in parents:
                        if parent not in emitted:
                            unseen.add(parent)
                        if parent != tip:
                            child.setdefault(parent, commit)
                    if commit in remaining:
                        remaining.remove(commit)
                        found.add(commit)
                        if not remaining:
                            break
        finally:
            selector.unregister(fd)
            if eof:
                proc.stdout.close()
                try:
                    proc.wait(timeout=max(0.0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    eof = False
            if proc.poll() is None:
                terminated = True
                proc.terminate()
                try:
                    proc.wait(timeout=gitcall.TOOL_GRACE)
                except subprocess.TimeoutExpired:
                    killed = True
                    proc.kill()
                    proc.wait()
            proc.stdout.close()
        if errfile.seek(0, os.SEEK_END) or not emitted:
            return None
        if eof:
            return (found, child) if proc.returncode == 0 and not unseen else None
        if remaining:
            return None
        ok = (proc.returncode == 0
              or (terminated and proc.returncode == -signal.SIGTERM)
              or (killed and proc.returncode == -signal.SIGKILL))
        return (found, child) if ok else None


def _verified_edges(repo, env, pack_dir, tip, witness, child, width):
    # Re-read witness parent edges solely from the verified pack (no alternates) so a
    # concurrent repair between rev-list and pack-objects cannot admit a forged edge.
    result = subprocess.run(
        ["git", "-c", "core.commitGraph=false", "rev-list", "--no-walk=unsorted", "--parents", "--stdin"],
        cwd=repo, env={**env, "GIT_OBJECT_DIRECTORY": str(pack_dir)},
        input="".join(f"{oid}\n" for oid in sorted(witness)).encode("ascii"),
        capture_output=True, timeout=gitcall.local_cap(),
    )
    if result.returncode or result.stderr or not result.stdout.endswith(b"\n"):
        return False
    parents = {}
    for raw in result.stdout[:-1].split(b"\n"):
        tokens = raw.decode("ascii").split(" ")
        if not tokens or not all(_oid(token, width) for token in tokens) or tokens[0] in parents:
            return False
        parents[tokens[0]] = set(tokens[1:])
    return parents.keys() == witness and all(node in parents[child[node]] for node in witness if node != tip)


def proven(git, tip, claims):
    """Claimed merge IDs backed by intact local Git objects and a real parent chain to tip."""
    ctx = getattr(git, "_context", None)
    if ctx is None or not _oid(tip) or not isinstance(claims, Mapping):
        return set()
    repo, env = ctx
    width, valid = len(tip), {}
    for merge, cited in claims.items():
        if _oid(merge, width) and not isinstance(cited, (str, bytes, bytearray)) and isinstance(cited, Iterable):
            deps = tuple(cited)
            if all(_oid(oid, width) for oid in deps):
                valid[merge] = deps
    if not valid:
        return set()

    try:
        walked = _walk(repo, env, tip, valid, width)
        if not walked or not walked[0]:
            return set()
        found, child = walked
        witness = {tip}
        for merge in found:
            node, step = merge, set()
            while node not in witness:
                if node in step or node not in child:
                    return set()
                step.add(node)
                node = child[node]
            witness.update(step)
        needed = set(witness)
        needed.update(*(valid[merge] for merge in found))

        with tempfile.TemporaryDirectory(dir=repo, prefix="proof-") as pack_tmp:
            pack_dir = Path(pack_tmp)
            (pack_dir / "pack").mkdir()
            prefix = f"{pack_dir.name}/pack/proof"
            pack = git("pack-objects", "--window=0", "--threads=1", "--no-reuse-delta", prefix,
                       input="".join(f"{oid}\n" for oid in sorted(needed)).encode("ascii"))
            digest = pack.stdout[:-1].decode("ascii") if pack.stdout.endswith(b"\n") else ""
            if pack.returncode or pack.stderr or not _oid(digest, width):
                return set()
            stem = f"{prefix}-{digest}"
            verify = git("index-pack", "--threads=1", "--verify", "--fsck-objects", f"{stem}.pack")
            if (verify.returncode or verify.stdout or verify.stderr
                    or not _idx_oids(repo / f"{stem}.idx", needed, width)
                    or not _verified_edges(repo, env, pack_dir, tip, witness, child, width)):
                return set()
            return found
    except (OSError, subprocess.SubprocessError, ValueError):
        return set()
