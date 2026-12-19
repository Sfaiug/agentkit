"""Open one exact local commit in a private checkout under AgentKit's own scratch space."""

from contextlib import ExitStack, contextmanager, suppress
import hashlib, os, re, stat, subprocess
from pathlib import Path

from . import config, gitcall, local_objects, record, retention


def _git(args, cwd, env):
    try:
        return gitcall.run_capped(["git", *args], timeout=gitcall.local_cap(),
                                  cwd=cwd, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        raise gitcall.Stopped(f"git {' '.join(args[:2])} stopped in {cwd}") from exc


def _ok(args, cwd, env, expected=None):
    res = _git(args, cwd, env)
    return not res.returncode and (expected is None or res.stdout == expected)


def _writable(path):
    # Restore directory modes without following links so cleanup survives read-only trees.
    with suppress(OSError):
        if not path.is_symlink() and stat.S_ISDIR(mode := path.lstat().st_mode):
            if mode & 0o700 != 0o700:
                path.chmod(mode | 0o700)
            for child in path.iterdir():
                _writable(child)


def _repository_ids(checkout, common, algorithm, env):
    # Match gitcall.repository_ids(repo, strict=True) in our clean Git env so ambient
    # ~/.gitconfig, XDG config or /etc/gitconfig cannot interfere.
    src = {**env, "GIT_DIR": str(checkout / ".git")}
    out = _git(["rev-parse", "--show-object-format", "--show-toplevel", "--verify", "HEAD"], checkout, src)
    fmt, s1, rest = out.stdout.removesuffix(b"\n").partition(b"\n")
    top, s2, raw_head = rest.rpartition(b"\n")
    head, line = raw_head.decode("ascii", "replace"), raw_head + b"\n"
    if (out.returncode or not (s1 and s2) or fmt != algorithm.encode()
            or top != os.fsencode(checkout) or not local_objects._oid(head)
            or not all(_ok(cmd, checkout, src, line) for cmd in (
                ["rev-parse", f"--disambiguate={head}"],
                ["show-ref", "--verify", "--hash", "HEAD"],
                ["rev-parse", "--verify", f"{head}^{{commit}}"]))):
        return None

    def configured(name):
        res = _git(["config", "--local", "--get", name], checkout, src)
        if not res.returncode:
            val = res.stdout.decode("utf-8", "replace").strip()
            return val if re.fullmatch("[0-9a-f]{12}", val) else None
        if (res.returncode, res.stdout, res.stderr) != (1, b"", b""):
            raise ValueError("unreadable local config")

    if key := configured("ak.repository"):
        return key, configured("ak.suiteRepository") or key
    from . import update, versions
    base, sep = ((update.agentkit_dir(), None) if common == versions.repository().resolve()
                 else (common.parent, common if common.name != ".git" else None))
    key = hashlib.sha256(os.fsencode(base)).hexdigest()[:12]
    return key, hashlib.sha256(b"gitdir\0" + os.fsencode(sep)).hexdigest()[:12] if sep else key


def _prepare(stack, repo, commit, target):
    if not (isinstance(repo, (str, os.PathLike)) and local_objects._oid(commit)
            and isinstance(target, str) and target.startswith("origin/")
            and isinstance(config.TMP, (str, os.PathLike)) and os.path.isdir(config.TMP)):
        return None
    branch = target.removeprefix("origin/")
    if not branch or branch == "HEAD" or branch.startswith("HEAD/") or "\0" in branch:
        return None
    try:
        checkout = retention.resolved_directory(repo)
        own, common = retention.git_directory(checkout), retention.common_directory(checkout)
        if not local_objects._valid_head(own / "HEAD") or not (common / "refs").is_dir():
            return None
        objects = retention.resolved_directory(common / "objects")
        folder = Path(stack.enter_context(record.scratch(config.TMP)))
        stack.callback(_writable, folder)
        wd, tmp, home = folder / "checkout", folder / "tmp", folder / "home"
        tmp.mkdir(); home.mkdir()
        env = {k: v for k, v in gitcall.tool_env().items()
               if not k.startswith("GIT_") and k not in ("TMPDIR", "TEMP", "TMP")}
        env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                   GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1",
                   HOME=str(home), XDG_CONFIG_HOME=str(home), TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp))
        algorithm = "sha1" if len(commit) == 40 else "sha256"
        if (not _ok(["check-ref-format", "--branch", branch], home, env, os.fsencode(branch) + b"\n")
                or (ids := _repository_ids(checkout, common, algorithm, env)) is None
                or not _ok(["init", "-q", "--template=", f"--object-format={algorithm}", str(wd)], home, env)):
            return None
        key, suite = ids
        alt = wd / ".git/objects/info/alternates"
        alt.parent.mkdir(parents=True, exist_ok=True)
        # C-quote every byte so any path (even one with newlines or quotes) is one unambiguous entry.
        alt.write_bytes(b'"' + b"".join(b"\\%03o" % byte for byte in os.fsencode(objects)) + b'"\n')
        wd_env = {**env, "GIT_DIR": str(wd / ".git"), "GIT_WORK_TREE": str(wd)}
        ref = f"refs/remotes/origin/{branch}"
        steps = ((["cat-file", "-t", commit], b"commit\n"),
                 (["checkout", "--quiet", "--detach", commit], None),
                 (["update-ref", ref, commit], None),
                 (["symbolic-ref", "refs/remotes/origin/HEAD", ref], None),
                 (["config", "--local", "ak.repository", key], None),
                 *(((["config", "--local", "ak.suiteRepository", suite], None),) if suite != key else ()))
        return wd if all(_ok(cmd, wd, wd_env, want) for cmd, want in steps) else None
    except (OSError, ValueError):
        return None


@contextmanager
def opened(repo, commit, target):
    """Yield a private detached checkout at `commit` under config.TMP, or None if unavailable."""
    with ExitStack() as stack:
        wd = _prepare(stack, repo, commit, target)
        if wd is None:
            stack.close()
        yield wd
