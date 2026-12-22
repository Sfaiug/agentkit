"""Open one exact local commit under AgentKit's own scratch space: a private checkout, or only what a
suite helper's parcel needs of it."""

from contextlib import ExitStack, contextmanager, suppress
import hashlib, os, re, stat, subprocess
from pathlib import Path

from . import config, gitcall, local_objects, record, retention, update, verification_history, versions


def _git(args, cwd, env):
    try:
        return gitcall.run_capped(["git", *args], timeout=gitcall.local_cap(),
                                  cwd=cwd, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        raise gitcall.Stopped(f"git {' '.join(args[:2])} stopped in {cwd}") from exc


def _ok(args, cwd, env, want=None):
    r = _git(args, cwd, env)
    return not r.returncode and (want is None or r.stdout == want)


def _clear(root):
    # Iteratively unlock and empty scratch without following links so deep or read-only trees
    # never hit Python 3.11's recursion limit in TemporaryDirectory cleanup.
    stack = [(root, False)]
    while stack:
        path, done = stack.pop()
        with suppress(OSError):
            if done:
                path != root and path.rmdir()
            elif path.is_symlink() or not stat.S_ISDIR(mode := path.lstat().st_mode):
                path.unlink()
            else:
                mode & 0o700 != 0o700 and path.chmod(mode | 0o700)
                stack.append((path, True))
                with os.scandir(path) as entries:
                    stack.extend((Path(e.path), False) for e in entries)


def _repository_ids(checkout, common, algorithm, env, wd, wd_env):
    # Match gitcall.repository_ids(repo, strict=True) in our clean Git env and verify HEAD's
    # commit object inside the remote-free private checkout so a partial source never fetches.
    src = {**env, "GIT_DIR": str(checkout / ".git")}
    out = _git(["rev-parse", "--show-object-format", "--show-toplevel", "--verify", "HEAD"], checkout, src)
    fmt, s1, rest = out.stdout.removesuffix(b"\n").partition(b"\n")
    top, s2, raw_head = rest.rpartition(b"\n")
    head, line = raw_head.decode("ascii", "replace"), raw_head + b"\n"
    if (out.returncode or not (s1 and s2) or fmt != algorithm.encode()
            or top != os.fsencode(checkout) or not local_objects._oid(head)
            or not _ok(["cat-file", "-t", head], wd, wd_env, b"commit\n")
            or not _ok(["cat-file", "commit", head], wd, wd_env)
            or not _ok(["show-ref", "--verify", "--hash", "HEAD"], checkout, src, line)):
        return None

    def configured(name):
        res = _git(["config", "--local", "--get", name], checkout, src)
        if not res.returncode:
            return val if re.fullmatch("[0-9a-f]{12}", val := res.stdout.decode("utf-8", "replace").strip()) else None
        if (res.returncode, res.stdout, res.stderr) != (1, b"", b""):
            raise ValueError("unreadable local config")

    if key := configured("ak.repository"):
        return key, configured("ak.suiteRepository") or key
    base, sep = ((update.agentkit_dir(), None) if common == versions.repository().resolve()
                 else (common.parent, common if common.name != ".git" else None))
    key = hashlib.sha256(os.fsencode(base)).hexdigest()[:12]
    return key, hashlib.sha256(b"gitdir\0" + os.fsencode(sep)).hexdigest()[:12] if sep else key


def _prepare(stack, repo, commit, target, base, fill):
    if not (isinstance(repo, (str, os.PathLike)) and local_objects._oid(commit) and local_objects._oid(base)
            and isinstance(target, str) and target.startswith("origin/")
            and (branch := target.removeprefix("origin/")) and branch != "HEAD"
            and not branch.startswith("HEAD/") and "\0" not in branch
            and isinstance(config.TMP, (str, os.PathLike)) and os.path.isdir(config.TMP)):
        return None
    try:
        checkout = retention.resolved_directory(repo)
        own, common = retention.git_directory(checkout), retention.common_directory(checkout)
        if not local_objects._valid_head(own / "HEAD") or not (common / "refs").is_dir():
            return None
        objects = retention.resolved_directory(common / "objects")
        if not (before := gitcall.checkout_layout(checkout)):
            return None
        dot, _, common_in = before[4]
        if (before[:3] != (checkout, own, common) or before[3][3] != objects
                or dot[0] == "link" or (dot[0] == "file" and dot[1][0][:2] != dot[1][1][:2])
                or (common_in is not None and common_in[0][:2] != common_in[1][:2])):
            return None
        folder = Path(stack.enter_context(record.scratch(config.TMP)))
        stack.callback(_clear, folder)
        wd, tmp, home = folder / "checkout", folder / "tmp", folder / "home"
        tmp.mkdir(); home.mkdir()
        env = {k: v for k, v in gitcall.tool_env().items()
               if not k.startswith("GIT_") and k not in ("TMPDIR", "TEMP", "TMP")} | dict(
            GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
            GIT_ATTR_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1",
            GIT_NO_REPLACE_OBJECTS="1", HOME=str(home), XDG_CONFIG_HOME=str(home),
            TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp))
        algorithm = "sha1" if len(commit) == 40 else "sha256"
        if (not _ok(["check-ref-format", "--branch", branch], home, env, os.fsencode(branch) + b"\n")
                or not _ok(["init", "-q", "--template=", f"--object-format={algorithm}", str(wd)], home, env)):
            return None
        (alt := wd / ".git/objects/info/alternates").parent.mkdir(parents=True, exist_ok=True)
        # C-quote every byte so any path (even one with newlines or quotes) is one unambiguous entry.
        alt.write_bytes(b'"' + b"".join(b"\\%03o" % b for b in os.fsencode(objects)) + b'"\n')
        wd_env = {**env, "GIT_DIR": str(wd / ".git"), "GIT_WORK_TREE": str(wd)}
        # Check HEAD at source object depth (no extra alternate hop) inside remote-free wd.
        if not (ids := _repository_ids(checkout, common, algorithm, env, wd, {**wd_env, "GIT_OBJECT_DIRECTORY": str(objects)})):
            return None
        key, suite, ref = *ids, f"refs/remotes/origin/{branch}"
        steps = ((["cat-file", "-t", commit], b"commit\n"), (["update-ref", ref, base], None),
                 (["symbolic-ref", "refs/remotes/origin/HEAD", ref], None), (["config", "--local", "ak.repository", key], None),
                 *(((["config", "--local", "ak.suiteRepository", suite], None),) if suite != key else ()))
        if (not all(_ok(cmd, wd, wd_env, want) for cmd, want in steps) or not fill(checkout, wd, wd_env)
                or gitcall.checkout_layout(checkout) != before):
            return None
        # A linked worktree also has to be the one its registration names, and still this one then.
        return (wd if common_in is None or (gitcall.registered_checkout(checkout)
                and gitcall.checkout_layout(checkout) == before) else None)
    except (OSError, ValueError):
        return None


@contextmanager
def _private(*args):
    with ExitStack() as stack:
        if (wd := _prepare(stack, *args)) is None:
            stack.close()
        yield wd


def opened(repo, commit, target, source=None, paths=()):
    """Yield a private detached checkout at `commit` under config.TMP, `paths` laid over as
    `source` holds them (removed where it has none), or None if unavailable."""
    def fill(_checkout, wd, env):
        steps = ((["checkout", "--quiet", "--detach", commit], None), (["status", "--porcelain"], b""))
        if paths:
            # Laid over in this checkout's own environment, so each file is made as `commit`'s are.
            (listed := Path(env["TMPDIR"], "paths")).write_bytes(b"\0".join(b":(literal)" + os.fsencode(p) for p in paths))
            steps += ((["restore", f"--source={source}", "--staged", "--worktree",
                        f"--pathspec-from-file={listed}", "--pathspec-file-nul"], None),)
        return all(_ok(cmd, wd, env, want) for cmd, want in steps)
    return _private(repo, commit, target, commit, fill)


def packing(repo, commit, target, base):
    """Yield what a suite helper's parcel is packed from, never a tree to run: a private
    directory of Git objects with HEAD at `commit`, its default branch `target` at `base`, and
    `commit`'s AGENTS.md alone. None if unavailable or the two commits' rules differ."""
    def fill(checkout, wd, env):
        # Read from the source, as an alternate of an alternate Git may refuse one hop deeper.
        tip, start = (verification_history.subject(checkout, oid) for oid in (commit, base))
        if not tip or not start or tip[1:] != start[1:]:
            return False
        rules = _git(["cat-file", "blob", tip[1]], wd, env)
        (wd / "AGENTS.md").write_bytes(rules.stdout)
        return not rules.returncode and _ok(["update-ref", "--no-deref", "HEAD", commit], wd, env)
    return _private(repo, commit, target, base, fill)
