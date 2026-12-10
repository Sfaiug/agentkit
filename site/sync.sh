#!/usr/bin/env python3
"""Publish present agorsy.com static files and a dumb-HTTP bare git mirror of main and live."""
import os, shutil, subprocess, sys, tempfile
from pathlib import Path
FILES = (("site/index.html", "index.html"), ("get.sh", "get.sh"), ("install.ps1", "install.ps1"), ("tools/join.sh", "join.sh"))
ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
def git(repo, *args, check=True): return subprocess.run(["git", "-C", str(repo), *args], env=ENV, check=check, capture_output=True)
def ref_for(src, b):
    for r in (f"refs/heads/{b}", f"refs/remotes/origin/{b}"):
        if git(src, "rev-parse", "--verify", "--quiet", f"{r}^{{commit}}", check=False).returncode == 0: return r
    sys.exit(f"sync.sh: missing commit for {b}")
def main():
    if len(sys.argv) not in (2, 3) or not sys.argv[1] or (len(sys.argv) == 3 and not sys.argv[2]): sys.exit("usage: sync.sh <src> [root]")
    os.umask(0o022); src, root = Path(sys.argv[1]).resolve(), Path(sys.argv[2] if len(sys.argv) == 3 else "/var/www/agorsy").resolve()
    specs = [f"+{ref_for(src, b)}:refs/heads/{b}" for b in ("main", "live")]
    root.mkdir(parents=True, exist_ok=True); mirror = root / "agentkit.git"
    if not (mirror / "objects").is_dir(): git(root, "-c", "init.defaultRefFormat=files", "init", "--bare", "--template=", "-q", "--", str(mirror))
    git(mirror, "fetch", "-q", "--no-tags", "--", str(src), *specs); git(mirror, "symbolic-ref", "HEAD", "refs/heads/main"); git(mirror, "update-server-info")
    for rel, dst in FILES:
        if (src / rel).is_file():
            fd, tmp = tempfile.mkstemp(prefix=f".{dst}.", dir=root)
            try: os.close(fd); shutil.copyfile(src / rel, tmp); os.chmod(tmp, 0o644); os.replace(tmp, root / dst)
            except BaseException: Path(tmp).unlink(missing_ok=True); raise
if __name__ == "__main__": main()
