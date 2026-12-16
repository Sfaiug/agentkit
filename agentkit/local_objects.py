"""Read local Git objects even on Git versions that ignore GIT_NO_LAZY_FETCH.

A private bare repository borrows only the checkout's object store (including its
alternates). With no inherited configuration, refs or remotes, Git has no promisor
to ask for a missing object.
"""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import tempfile

from . import gitcall, retention


@contextmanager
def reader(checkout, algorithm):
    if not checkout:
        raise ValueError("missing checkout")
    checkout = Path(checkout).resolve(strict=True)
    common = retention.common_directory(checkout)
    # HEAD belongs to the individual worktree, even when refs and objects are shared.
    if not (retention.git_directory(checkout) / "HEAD").is_file() or not (common / "refs").is_dir():
        raise ValueError("incomplete Git checkout")
    objects = (common / "objects").resolve(strict=True)
    # Each line names one alternate. Never turn a checkout name into a second store.
    path = os.fsencode(objects)
    if b"\n" in path or b"\r" in path or not objects.is_dir():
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

        def matches_format():
            # Read the format as data, without loading the checkout's settings or includes.
            result = git("config", "--file", str(common / "config"), "--no-includes",
                         "--default", "sha1", "--get", "extensions.objectFormat")
            return not result.returncode and result.stdout.strip() == algorithm.encode()

        yield git, matches_format
