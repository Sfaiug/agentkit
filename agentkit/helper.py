"""A machine that runs a sharded suite's pieces beside this one: `suite_helper` in config.toml
names it by ssh alias. A Mac runs each piece in a Linux VM of Apple's `container` while it is awake
and on power; a Linux machine with docker (on Debian, its packages `docker.io`, `docker-cli`, `curl`,
the ssh user in group `docker`), which holds nothing but ak's work and gives it all its memory but
a tenth, in a container. Its image is built from the recipe the repository's `suite_image:` names,
else its tools/helper/Containerfile (ak's own), with only the tree under test and its repository's
history mounted, read-only, and nothing beyond loopback: the machine's own files, keys and logins
never reach it. A repository with neither runs its suite here. The machine keeps each repository's
history between suites, so a suite sends only the commits it lacks. A piece the machine lost -- a
Mac left its charger or slept, the connection, the VM or the container broke -- returns a helper
failure code.
"""

from collections import Counter, namedtuple
import fcntl
import hashlib
import io
import os
import re
import secrets
import shlex
import subprocess
import tarfile
import tempfile
import time

from . import config, gitcall, machines, orch, piece_activity, turns, verification_delta, worker

LOST = 255            # ssh's own failure
LACKS = 3             # mac.sh's `prepare`: the helper lacks an image or history we counted on
SHORT = 254           # piece.sh: the kernel killed a process of the piece for memory
BATTERY, FULL, BROKEN = 251, 252, 253   # mac.sh: off power or lid closed, no room, could not run
GONE = (LOST, SHORT, BATTERY, BROKEN)   # a piece's exit when the helper lost it
TOOLS = config.REPO / "tools" / "helper"
RECIPE = "tools/helper/Containerfile"     # a repository's recipe when `suite_image:` names none
# Linux's MAX_ARG_STRLEN, the most one argument holds, its closing NUL counted: ssh is given a
# piece's whole line as one, and the machine's shell gets it as one, the piece's command in it.
MAX_ARG_STRLEN = 128 * 1024
VM_CPUS = 2     # the least a piece's VM gets (`room`)
LARGER = 24 * 3600    # the seconds VMs that ran out of memory are followed by larger ones (`short`)


# A suite on the helper: `key` names its directory there and its VMs, `repo` the history it
# keeps there, `image` its pieces' image, `most` the VMs it fits empty, `default` the branch
# origin/HEAD names, `programs` the harness programs this host has, stand-ins there, `only` the
# `AK_ONLY` text its tree holds, None for none.
Away = namedtuple("Away", "alias key repo image count cpus memory_mb most branch default "
                          "programs only", defaults=(None,))


def _discover_env(env):
    """A child finding its own repository inherits neither the caller's nor our checkout."""
    return {key: value for key, value in os.environ.items() if key not in env}


def _remote(alias, verb, *args, checkout=None, **kwargs):
    argv = [*machines.ssh(alias), _line(verb, *args)]
    if not kwargs:
        return argv
    if checkout is None:
        checkout = gitcall.base_env(".")
    return subprocess.run(argv, capture_output=True, env=_discover_env(checkout), **kwargs)


def _line(verb, *args):
    # Every kind of machine is sent every kind's functions, and picks its own by `uname`.
    script = (machines.PROBE.read_text() + (TOOLS / "linux.sh").read_text()
              + (TOOLS / "mac.sh").read_text())
    return shlex.join(["bash", "-c", script, "mac.sh", verb, *map(str, args)])


def _call(argv):
    """(verb, args) of a command `_remote` built, off the words a process table shows of it
    (or after a fake ssh execs straight into the remote bash); None for any other."""
    if not argv:
        return None
    if os.path.basename(str(argv[0])) == "ssh":
        if "--" not in argv:
            return None
        tail = argv[argv.index("--") + 1:]
        if len(tail) != 2:
            return None
        try:
            words = shlex.split(tail[1])
        except ValueError:
            return None
    else:
        words = argv
    if (len(words) < 5 or os.path.basename(str(words[0])) != "bash"
            or words[1] != "-c" or words[3] != "mac.sh"):
        return None
    return words[4], words[5:]


def _git_out(cwd, *args, env):
    """`(returncode, stdout bytes)` of git in `cwd`, keeping raw bytes and propagating stops."""
    code, out, err = gitcall.tool_run(["git", "-C", str(cwd), *args], env=env, decode=bytes)
    if gitcall.stopped(code, err):
        raise gitcall.Stopped(gitcall.shown(
            f"git {' '.join(args)} stopped in {cwd}: {err.strip()}"))
    return code, out


def _exact_commit(cwd, ref, env):
    """Exact commit OID of `ref` (`HEAD` or full `refs/...`), never falling back to another
    namespace or following local replacement refs; `""` if missing or not a commit."""
    code, raw = _git_out(cwd, "show-ref", "--verify", "--hash", ref, env=env)
    target = raw.removesuffix(b"\n").decode("ascii", "replace")
    if code or not target or "\ufffd" in target or "\n" in target:
        return ""
    code, kind = _git_out(cwd, "--no-replace-objects", "cat-file", "-t", target, env=env)
    return target if not code and kind == b"commit\n" else ""


def _target(cwd, ref, env):
    """Commit OID for explicit `ref` (peeled to a commit), or actual `HEAD` when `ref` is
    omitted; `""` if missing or not a commit."""
    if not ref:
        # Exact HEAD only: `rev-parse HEAD` falls back to a tag or branch named HEAD on an
        # unborn branch, and peeling HEAD would follow a local replacement ref.
        return _exact_commit(cwd, "HEAD", env)
    code, raw = _git_out(cwd, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}",
                         env=env)
    target = raw.removesuffix(b"\n").decode("ascii", "replace")
    return "" if code or not target or "\ufffd" in target or "\n" in target else target


def _decode_ref(raw):
    """Lossless filesystem-string form of a raw ref name, or None if unrepresentable."""
    if b"\0" in raw or b"\n" in raw:
        return None
    try:
        name = os.fsdecode(raw)
        return name if os.fsencode(name) == raw else None
    except UnicodeError:
        return None


def _revision(cwd, commit, env):
    """((commit_id, branch, default), reason): the handoff's revision identity, read losslessly.
    `commit_id` resolves explicit `commit` or actual `HEAD` as `_recipe` does; `branch` is
    omitted for explicit commits and detached HEAD; `default` is the exact branch
    `refs/remotes/origin/HEAD` names."""
    target = _target(cwd, commit, env)
    if not target:
        return None, f"cannot read commit {commit}" if commit else "cannot read HEAD"
    if commit:
        branch = ""
    else:
        code, raw = _git_out(cwd, "symbolic-ref", "-q", "HEAD", env=env)
        raw = raw.removesuffix(b"\n")
        if code not in (0, 1) or (code == 0) != bool(raw):
            return None, "cannot read current branch"
        if code == 0 and raw.startswith(b"refs/heads/"):
            branch = _decode_ref(raw.removeprefix(b"refs/heads/"))
            if branch is None:
                return None, "cannot represent current branch"
        else:
            branch = ""
    # Full refname: short `origin/HEAD` prints empty stdout with exit 0 if a local branch shares it.
    code, raw = _git_out(
        cwd, "for-each-ref", "--format=%(refname)%00%(symref)%00%(objecttype)",
        "refs/remotes/origin/HEAD", env=env)
    if code:
        return None, "cannot read origin's default branch"
    line = raw.removesuffix(b"\n")
    ref, symref, kind = (line.split(b"\0")
                         if b"\n" not in line and line.count(b"\0") == 2 else (b"", b"", b""))
    if (ref == b"refs/remotes/origin/HEAD" and kind == b"commit"
            and symref.startswith(b"refs/remotes/origin/")):
        default = _decode_ref(symref.removeprefix(b"refs/remotes/origin/"))
        if default is None:
            return None, "cannot represent origin's default branch"
    else:
        default = ""
    return (target, branch, default), ""


def _recipe(cwd, repo, ref=None, *, resolved=False, env=None):
    """(image, {name in the parcel: (mode, bytes)}) the suite's pieces run in, or None: the
    repository has no recipe. The recipe, `image/Containerfile`, is the file `suite_image:` names,
    else RECIPE; its build's context, under `context/`, each file it copies, as `ref` has them.
    Tagged by their hash, so a changed recipe or copied file builds anew and the image it
    replaces goes. ValueError: ak cannot read the recipe or send what it copies."""
    env = gitcall.base_env(cwd) if env is None else env.copy()

    def git(*args, decode=None):
        try:
            return gitcall.git(cwd, *args, env=env, decode=decode)
        except gitcall.Stopped:
            raise
        except config.Error as exc:
            raise ValueError(str(exc)) from exc

    commit = ref if resolved else _target(cwd, ref, env)
    if not commit:
        raise ValueError(f"cannot read commit {ref}" if ref else "cannot read HEAD")
    # Local replacement refs do not travel in the bundle.
    env.update(gitcall.EXACT_PATHS, GIT_NO_REPLACE_OBJECTS="1")

    def tracked(path, optional=False):
        entry = git("--literal-pathspecs", "ls-tree", "-z", "--full-tree", commit, "--", path,
                    decode=os.fsdecode)
        if not entry and optional:
            return None
        info, _, name = entry.partition("\t")
        mode, _, blob = info.partition(" blob ")
        if name != os.path.normpath(path) + "\0" or mode not in ("100644", "100755"):
            raise ValueError(f"{path} is not a file {ref or 'HEAD'} tracks")
        return int(mode[3:], 8), git("cat-file", "blob", blob, decode=bytes)

    rules = tracked("AGENTS.md", optional=True)
    text = re.sub(r"\r\n?", "\n", rules[1].decode(errors="replace")) if rules else ""
    path = gitcall.front_value(text, "suite_image")
    recipe = tracked(path or RECIPE, optional=not path)
    if recipe is None:
        return None
    files = {"image/Containerfile": recipe}
    for line in re.sub(r"\\\n", " ", recipe[1].decode()).splitlines():
        words = line.split()
        if not words or words[0].upper() not in ("COPY", "ADD"):
            continue
        sources = [word for word in words[1:-1] if not word.startswith(("--chown=", "--chmod="))]
        if words[0].upper() == "ADD" or not sources or any(
                word.startswith(("-", "/", "[")) or set(word) & set("*?[$<") or
                ".." in word.split("/") for word in sources):
            raise ValueError(f"`{line.strip()}` copies something other than tracked files")
        files.update((f"context/{source}", tracked(source)) for source in sources)
    digest = hashlib.sha256()
    for name in sorted(files):
        mode, data = files[name]
        digest.update(f"{name}\0{mode}\0{len(data)}\0".encode() + data)
    return f"ak-helper-{repo}:{digest.hexdigest()[:12]}", files


def room(alias, piece_cpus, piece_mem_mb, least_mb=0, turns=False, *, checkout=None):
    """((pieces, CPUs each, MiB each, most pieces), reason): a fit, or (None, why it cannot run
    there). With `turns`, only a machine whose probe says `turns 1` fits. Its CPUs less its
    load, split equally, as VMs time-share them; the memory ak's VMs
    may still be given there (`left`), beside other suites' VMs. A VM gets two CPUs or more, as a
    one-CPU VM's kernel hands a terminal's bytes over late and the suite's terminal tests read
    them at once, and `each_mb`. The most pieces are its CPUs' fit with no load."""
    try:
        probe = _remote(alias, "probe", checkout=checkout, text=True, timeout=30)
        if probe.returncode:
            return None, failure(probe.returncode)
        readings = {key: float(value) for key, value in
                    (line.split(None, 1) for line in probe.stdout.splitlines() if " " in line)}
        if turns and readings.get("turns") != 1:
            return None, "takes no model turns"
        cpus, room_mb = readings["cpus"], readings["room_mb"]
        spare, each_cpus = cpus - readings["load"], max(piece_cpus, VM_CPUS)
        mb = each_mb(piece_mem_mb, least_mb)
        count = min(int(spare // each_cpus), int(room_mb // mb))
    except (OSError, subprocess.TimeoutExpired, KeyError, ValueError, OverflowError):
        return None, "did not answer (asleep or away)"
    if count < 1:
        return None, f"has no room ({spare:g} spare CPUs and {room_mb:g} MiB)"
    return (count, int(spare // count), mb, int(cpus // each_cpus)), ""


def each_mb(piece_mem_mb, least_mb):
    """The MiB a piece's VM gets: twice the piece's, as it holds its own kernel, page cache and
    clone too, or `least_mb` where that is more."""
    return int(max(2 * piece_mem_mb, least_mb))


def failure(code):
    """The helper's reason, decided from its exit, never its diagnostic output."""
    return {LOST: "did not answer (asleep or away)", BATTERY: "is on battery or has its lid closed",
            FULL: "has no room", BROKEN: "could not prepare or run the container",
            SHORT: "ran out of memory"}.get(
                code, f"failed (exit {code})")


def _known(alias, repo, *, checkout=None):
    """The commits the helper's copy of the repository has history up to; None: no answer."""
    try:
        reply = _remote(alias, "known", repo, checkout=checkout, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return None if reply.returncode else reply.stdout.split()


def _parcel(cwd, default, known, files, parcel, turn=None, commit=None, warm=False, *, env=None):
    """Writes to the file `parcel` `files`, {name: (mode, bytes)}, the recipe's and those each
    piece reads (`start`), the piece's script, `heads` (`commit` or HEAD, then the origin branch
    the suite compares against) and a bundle of their history the helper lacks: the whole history
    the first time, which can outgrow memory; `turn(tar)` adds a turn's own. With `warm` (`start`)
    there is no bundle. Returns the recorded `heads`."""
    if env is None:
        env = gitcall.base_env(cwd)
    clean = _discover_env(env)
    clean.pop("GIT_ATTR_SOURCE", None)
    child = {**clean, "GIT_DIR": env["GIT_DIR"]}
    revs = ["HEAD", *([f"refs/remotes/origin/{default}"] if default else [])]
    heads = [_target(cwd, commit, env), *(_exact_commit(cwd, rev, env) for rev in revs[1:])]
    if not all(heads):
        raise subprocess.CalledProcessError(1, ["git", "-C", str(cwd), "show-ref", *revs])
    with tarfile.open(fileobj=parcel, mode="w") as tar, tempfile.TemporaryFile() as bundle:
        tar.add(TOOLS / "piece.sh", "piece.sh")
        for name, (mode, data) in [*files.items(),
                                   ("heads", (0o644, (" ".join(heads) + "\n").encode()))]:
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            tar.addfile(info, io.BytesIO(data))
        if turn:
            turn(tar)
        if warm:
            return heads
        have = [sha for sha in known
                if not gitcall.git_out(cwd, "cat-file", "-e", sha + "^{commit}", env=env)[0]]

        def partial(git, env):
            pattern = r"^(extensions\.partialclone|remote\..*\.(promisor|partialclonefilter))$"
            return not subprocess.run([*git, "config", "--get-regexp", pattern],
                                      stdout=subprocess.DEVNULL, env=env).returncode

        # pack-objects batches missing blobs. Keep the fetch in the checkout for conditional
        # config and relative remotes. Even without delta search, reading attributes from
        # another tree can fetch one .gitattributes per directory before the batch.
        git = ["git", "-c", "attr.tree="]
        checkout = [*git, "-C", str(cwd), "--no-replace-objects"]
        if partial(checkout, child):
            if have:
                # Sparse walks skip unchanged subtrees in `have`, fetching and packing copied blobs.
                git.extend(["-c", "pack.useSparse=false"])
                checkout.extend(["-c", "pack.useSparse=false"])
            subprocess.run([*checkout, "pack-objects", "--revs", "--stdout",
                            "--window=0", "--compression=0", "-q"],
                           input="\n".join([*heads, "--not", *have, ""]).encode(),
                           stdout=subprocess.DEVNULL, check=True, env=child)
        # Git bundles named refs. Give the recorded commits their own names while ours can move.
        with tempfile.TemporaryDirectory() as source:
            fmt, _, objects = subprocess.run(
                ["git", "-C", str(cwd), "rev-parse", "--show-object-format", "--path-format=absolute",
                 "--git-path", "objects"], capture_output=True, check=True, env=child
            ).stdout.removesuffix(b"\n").partition(b"\n")
            subprocess.run(["git", "init", "--bare", "-q", "--template=",
                            f"--object-format={fmt.decode()}", source], check=True, env=clean)
            # Another alternate can exceed Git's depth limit on a chain of shared clones.
            clean["GIT_OBJECT_DIRECTORY"] = os.fsdecode(objects)
            git.append(f"--git-dir={source}")
            for ref, sha in zip(revs, heads):
                subprocess.run([*git, "update-ref", "--no-deref", ref, sha], check=True, env=clean)
            # A promisor inherited by the bare view can fetch excluded blobs as delta bases.
            if have and partial(git, clean):
                git.extend(["-c", "pack.window=0"])
            # Git refuses an empty bundle. Without prerequisites a bundle is mandatory.
            if not subprocess.run([*git, "bundle", "create", "-", *revs, "--not", *have],
                                  stdout=bundle, stderr=subprocess.DEVNULL, env=clean,
                                  check=not have).returncode:
                bundle.seek(0)
                tar.addfile(tar.gettarinfo(arcname="repo.bundle", fileobj=bundle), bundle)
    return heads


def start(piece_cpus, piece_mem_mb, cwd, log, command, turn=None, one=False, files=None,
          prepared=None, useful=None, trees=None, commit=None, warm=False, retire=None):
    """(the suite sent to a helper that takes it, reason): an Away, or (None, why it runs here).
    `command` is what each of its pieces runs there (`piece`): one whose line is longer than one
    argument holds keeps the suite here; `files`, {variable: text}, go in the parcel, of any
    length, each piece reading one from the file piece.sh names in its variable. With `turn`, a
    model turn's (agentkit/machine_turn.py), it goes to a machine that takes turns, holding
    `piece_cpus` of it until it starts, not half, `turn(tar)` adding its own files to the parcel.
    A new suite reserves memory for its first VM. When only one piece fits, prepare also
    holds its CPU quote. With `one` (land._probe), the piece needs all its CPUs free so the
    other probes of its round can share the machine.
    A running suite asks `useful(alias)` after probing, just before sending its tree.
    `prepared`, a list's, gets the seconds to send and prepare it, by the key all its pieces
    share, and by (alias, image) what broke there: until when no suite of the list is prepared
    there again, and how many times in a row it broke. Selected groups also remember which
    helpers prepared this revision, to try their own files there without sending history.
    `trees`, {alias: Away}, are those a list's commands of one checkout and `files` share: the
    tree one prepared on a machine serves the next there, each asking for room anew, unless it
    holds another's `AK_ONLY`, which every piece of a tree reads; the list finishes them, those
    of a machine that had no room or role for a command too.
    `retire` takes over finishing a replaced tree, whose pieces may still be running.
    `warm` is for an optional probe that must take seconds: `one` piece of `commit`, a full commit
    ID, sent only where the image, that commit and origin's default branch's are already. It
    declines rather than build an image or send any history."""
    if warm and (not one or turn or trees is not None or set(files or ()) - {"AK_ONLY"}):
        return None, "a warm probe is one fresh piece with no file but AK_ONLY"
    work = "turns" if turn else "tests"
    broke = {} if prepared is None or turn or warm else prepared
    try:
        aliases = _takers(work)
    except config.Error:  # a config.toml mid-edit fails no run's suite: it runs here
        aliases = []
    if not aliases:
        return None, "no suite helper set up"
    env = gitcall.base_env(cwd)
    revision, why = _revision(cwd, commit, env)
    if revision is None:
        return None, why
    target, branch, default = revision
    repo = gitcall.repository_id(cwd, env=env)
    try:
        image, recipe = _recipe(cwd, repo, target, resolved=True, env=env) or (None, None)
    except ValueError as exc:
        log(f"WARN the suite helper cannot build suite_image: {exc}; the suite runs here")
        return None, f"the suite helper cannot build suite_image: {exc}"
    if not image:
        return None, "no recipe for the suite helper"
    programs = {program for names in orch.agent_programs().values() for program in names
                if config.harness_binary(program)}
    wide = 2 ** 64 - 1    # the shard, CPUs and MiB, unknown before the probe, at their widest
    fresh = Away("", secrets.token_hex(6), repo, image, wide, wide, wide, wide,
                 branch, default, " ".join(sorted(programs)), (files or {}).get("AK_ONLY"))
    # Only exact commits: a name could move, and a tag's own ID is none the helper looks for.
    if warm and (not commit or not fresh.default or target != commit):
        return None, "a warm probe needs a full commit ID and origin's default branch"
    selected = (prepared is not None and trees is None and one and not turn and not warm
                and default and fresh.only is not None)
    trees = {} if trees is None else trees

    def too_long(tree):
        """Why `tree`'s pieces cannot go, or ""."""
        size = piece_activity.arg_bytes(
            piece(tree._replace(cpus=wide, memory_mb=wide), f"{wide}/{wide}", command))
        return (f"a piece's line to the suite helper would take {size} bytes, more than one "
                f"argument holds ({MAX_ARG_STRLEN}, Linux's MAX_ARG_STRLEN)"
                if size >= MAX_ARG_STRLEN else "")
    # A list's tree keeps the branches its parcel holds; one whose line cannot take this command
    # gives way to a fresh one there that can.
    longs = {tree: too_long(tree) for tree in {fresh, *map(trees.get, aliases)} if tree}
    aliases = [alias for alias in aliases if not longs[fresh] or not longs[trees.get(alias, fresh)]]
    if not aliases:
        return None, longs[fresh]
    rooms = {alias: room(alias, piece_cpus, piece_mem_mb, _least(repo), bool(turn), checkout=env)
             for alias in aliases}
    handed = {name: (0o644, text.encode()) for name, text in (files or {}).items()}

    # A suite splits into as many pieces as fit, so most room first; a turn takes one place and
    # is as fast on a busy machine, so least first, leaving the most room to a suite. On to the
    # next where that refuses: its room can go between the probe and `prepare`, and 40 checks in
    # two hours then ran here on a host out of CPU (30 Oct 2026).
    for alias in sorted(filter(lambda alias: rooms[alias][0], aliases),
                        key=lambda alias: rooms[alias][0][0] * (1 if turn else -1)):
        if useful and not useful(alias):
            rooms[alias] = None, "was left out"
            continue
        fit = rooms[alias][0]
        # A machine whose role went is sent nothing more, nor granted what it answers after.
        sent, kept, prepared_any = None, trees.get(alias), False
        hint = (alias, repo, image, revision) if selected else None
        # One that cannot take this command, or would hand it another's tests, is replaced afresh.
        if kept and (longs[kept] or kept.only != fresh.only):
            kept = None
        if kept and alias in _takers(work):
            try:
                sent = _remote(alias, "keep", kept.key, repo, checkout=env, timeout=30).returncode
            except (OSError, subprocess.SubprocessError):
                sent = LOST
            if sent == BROKEN:    # it expired there: a fresh one replaces it
                sent, kept = None, None
        away = (kept or fresh)._replace(alias=alias, count=fit[0], cpus=fit[1], memory_mb=fit[2],
                                        most=fit[3])
        if why := longs[kept or fresh]:
            rooms[alias] = None, why
            continue
        elapsed = 0.0
        if not kept and alias in _takers(work):
            began = time.monotonic()
            until, times = broke.get((alias, image), (began, 0))
            if began < until:
                rooms[alias] = None, failure(BROKEN)
                continue

            def cleanup():
                nonlocal prepared_any
                if prepared_any:
                    prepared_any = False
                    finish(away)

            def stale():
                try:
                    if selected and useful and not useful(alias):
                        return "group no longer waiting"
                    return ("" if _revision(cwd, commit, env)[0] == revision
                            else "checkout changed during suite helper setup")
                except OSError:
                    return "cannot verify checkout during suite helper setup"
                except BaseException:
                    cleanup()
                    raise

            reuse = hint is not None and hint in prepared
            known = [] if warm or reuse else None
            if turn:
                holds = [piece_cpus]
            else:
                cpus, kind = "", ""
                if one:
                    cpus, kind = away.cpus, "warm" if warm else ""
                elif away.count == 1:
                    cpus, kind = away.cpus, "quote"
                holds = [cpus, kind, away.memory_mb]
            try:
                while True:
                    sent = None
                    if why := stale():
                        cleanup()
                        return None, why
                    if known is None:
                        if alias not in _takers(work):
                            break
                        known = _known(alias, repo, checkout=env)
                        if known is None:
                            sent = LOST
                            break
                    if alias not in _takers(work):
                        break
                    with tempfile.TemporaryFile() as parcel:
                        heads = _parcel(cwd, away.default, known, {**recipe, **handed}, parcel,
                                        turn, commit=commit, warm=warm or reuse, env=env)
                        # Confirm the parcel and live checkout still match the outset recipe and names.
                        if len(heads) != 1 + bool(away.default) or heads[0] != target:
                            cleanup()
                            return None, "checkout changed during suite helper setup"
                        if why := stale():
                            cleanup()
                            return None, why
                        parcel.seek(0)
                        if alias not in _takers(work):
                            break
                        prepared_any = True
                        price = (away.cpus, "reuse", away.memory_mb) if reuse else holds
                        # a new recipe's build fetches packages, a first suite sends the whole history
                        sent = _remote(alias, "prepare", away.key, image, repo, *price,
                                       checkout=env, stdin=parcel, timeout=1800).returncode
                    # A missed hint goes to discovery. A copy lost since discovery gets
                    # the whole history once. A warm probe never sends history.
                    if sent != LACKS or not (reuse or known):
                        break
                    known = None if reuse else []
                    reuse = False
            except (OSError, subprocess.SubprocessError):
                if why := stale():
                    cleanup()
                    return None, why
                sent = LOST
            except BaseException:
                cleanup()
                raise
            elapsed = time.monotonic() - began
            if sent == BROKEN:
                until = began + elapsed + turns.transient_delay(times + 1)
                broke[alias, image] = until, times + 1
            elif sent == 0:
                broke.pop((alias, image), None)
            # The checkout may have changed during known or prepare even if we skip packing.
            if sent in (None, 0) and (why := stale()):
                cleanup()
                return None, why
        if sent == 0 and not kept and alias in trees and alias in _takers(work):
            (retire or finish)(trees.pop(alias))
        if sent == 0 and alias in _takers(work):
            if prepared is not None and not kept:
                prepared[away.key] = elapsed
                if hint is not None and not reuse:
                    prepared[hint] = True
            trees[alias] = away
            log(f"suite on {machines.label(alias)}: {fit[0]} pieces, {fit[1]} CPUs and {fit[2]} MiB each")
            return away, ""
        if prepared_any:
            finish(away)
        rooms[alias] = None, failure(sent) if sent else f"takes no {work}"   # its room is gone
    return None, " · ".join(f"helper {machines.label(alias)} {reason}" for alias, (_, reason) in rooms.items())


def _takers(work):
    """The machines that take `work`, none while a config.toml is mid-edit."""
    try:
        return [alias for alias in machines.helpers() if work in machines.work(alias)]
    except config.Error:
        return []


def places(piece_cpus, piece_mem_mb, cwd):
    """How many pieces the machines that take tests fit now, as `start` weighs each: a red stack's
    narrowing sends as many probes in a round (land._round). 0 where the repository has no
    recipe, as `start` then sends nothing."""
    try:
        aliases = _takers("tests")
        if not aliases:
            return 0
        env = gitcall.base_env(cwd)
        repo = gitcall.repository_id(cwd, env=env)
        if not _recipe(cwd, repo, env=env):
            return 0
    except (config.Error, ValueError):
        return 0
    return sum(fit[0] for fit, _ in (room(alias, piece_cpus, piece_mem_mb, _least(repo), checkout=env)
                                     for alias in aliases) if fit)


def _least(repo):
    """The MiB each VM of the repository's suites gets at least, more than one ran out of in the
    last LARGER seconds.  Kept for good, one bad day in November still gave 6,560 MiB each to
    pieces that use 334 at most, so a machine with room for four ran one or two (25 Dec 2026).
    Asked anew each day, a repository that does need more loses a piece or two a day finding
    out, and each runs here."""
    path = config.STATE / f"helper-memory-{repo}"
    try:
        return int(path.read_text()) if time.time() - path.stat().st_mtime < LARGER else 0
    except (OSError, ValueError):
        return 0


def piece_request(away):
    """A sibling may have run short since this suite took its places."""
    least = _least(away.repo)
    return away._replace(memory_mb=least) if least > away.memory_mb else away


def short(away):
    """A VM of the suite ran out of memory (`SHORT`): its repository's next ones each get twice
    as much; the MiB they get. Measured here, a piece's memory is its share of all the pieces' peak; there, each VM
    holds its own piece's peak."""
    least = 2 * away.memory_mb
    path = config.STATE / f"helper-memory-{away.repo}"
    # Suites of one repository's stacks end at once: each reads, raises and replaces it whole.
    with path.with_name(f".{path.name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        least = max(least, _least(away.repo))
        temp = path.with_name(f".{path.name}.tmp")
        temp.write_text(f"{least}\n")
        temp.replace(path)
    return least


def _vm(away, shard):
    return f"ak-{away.key}-{shard.replace('/', '-')}"


def piece(away, shard, command):
    """The argv of one piece on the helper: it exits as the piece did, or a helper failure."""
    tail = (_vm(away, shard), away.cpus, away.memory_mb, away.repo, shard, away.branch,
            away.default, away.programs, command)
    return piece_activity.piece(
        lambda slot: _remote(away.alias, "run", away.key, slot, *tail),
        away.image, tail)


def failed(away, shard, named="failed"):
    """The tests the ended piece of `shard` named as failed there (`AK_FAILED`), or with `named`
    "flaky" as failed, then passed (`AK_FLAKY`), "ran" as run (`AK_RAN`), or "not-there" as not
    there (`AK_NOT_THERE`), from the file piece.sh gives it, never from what it printed, each as
    written (`worker.parse_names`), "ran" with repeats; None where the helper does not answer."""
    try:
        reply = _remote(away.alias, "failed", away.key, _vm(away, shard), named, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return None if reply.returncode else worker.parse_names(reply.stdout, named == "ran")


def reports(away, shard):
    """An ended piece's original ran, failed, flaky and not-there bytes.
    A missing file is empty. A missing piece or any unreadable or malformed report gives None.
    """
    limit = verification_delta.LIMIT
    try:
        reply = _remote(away.alias, "reports", away.key, _vm(away, shard), limit + 1, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if reply.returncode or not isinstance(reply.stdout, bytes):
        return None
    parts = reply.stdout.split(b"\0", 4)
    if len(parts) != 5 or parts[-1] or any(len(part) > limit for part in parts):
        return None
    return tuple(parts[:-1])


def report_names(away, shard, keys):
    """A selected piece's lists in the order requested, None for each unread list."""
    raw = reports(away, shard)
    if raw is None:
        # A complete list may be too large for the bounded reply.
        return {key: failed(away, shard, "not-there" if key == "absent" else key)
                for key in keys}
    files = dict(zip(("ran", "failed", "flaky", "absent"), raw))
    return {key: worker.parse_names(files[key], key == "ran") for key in keys}


def finish(away, *, limits=None):
    """The suite's tree leaves the helper; one that does not answer clears it a day later. What
    its pieces' boxes used, checkout included (piece.sh), {shard: (CPU seconds, peak MiB rounded
    up)}, to look at alone: it decides no result and no room. A piece counts only where its
    box's limit was the MiB it was given (`limits` by shard on a shared tree) and the reply
    ended well, naming its shard on one whole line alone."""
    try:
        reply = _remote(away.alias, "finish", away.key, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    parts = [] if reply.returncode else reply.stdout.decode("latin-1").split("\n")
    shards = Counter(part.split(" ")[0] for part in parts)    # a cut last line names one too
    digits = "([1-9][0-9]{0,18})"    # under 2 ** 63, so each converts
    costs = (re.fullmatch(f"{digits}-{digits} {digits} {digits} {digits}", line)
             for line in parts[:-1] if shards[line.split(" ")[0]] == 1)
    return {f"{index}/{total}": (int(usec) / 1e6, -(-int(peak) // 2 ** 20))
            for index, total, usec, peak, limit in (cost.groups() for cost in costs if cost)
            if int(index) <= int(total) and int(limit) == 2 ** 20 * (
                away.memory_mb if limits is None else limits.get(f"{index}/{total}", 0))}
