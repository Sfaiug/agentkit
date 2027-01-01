"""Choose the declared suite's checks for its mode and divide them, and name those that failed,
without changing a check or keeping shared timing state."""

from fractions import Fraction
from math import ceil
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


def shard(value=None):
    value = os.environ.get("AK_SHARD", "") if value is None else value
    if not value:
        return 1, 1
    if re.fullmatch(r"[1-9][0-9]*/[1-9][0-9]*", value):
        number, total = map(int, value.split("/"))
        if number <= total:
            return number, total
    raise ValueError("AK_SHARD must be k/N with 1 <= k <= N")


def listed():
    """The test IDs, checkout-relative paths, in the file AK_ONLY names, one per line: the only
    tests to run, whatever the share. None when AK_ONLY is unset: every test runs."""
    path = os.environ.get("AK_ONLY", "")
    return {line.strip() for line in Path(path).read_text().splitlines()} - {""} if path else None


def name_failed(tests, file="AK_FAILED"):
    """Append the failed tests' IDs to the file AK_FAILED names, one per line, if it names one;
    with `file` "AK_RAN", the IDs of the tests it runs, every_file.py's whole run each as it starts
    it: a run of AK_ONLY's tests counts for none it does not name, as an ID it does not know runs
    nothing; and with "AK_FLAKY", those that failed, then passed on a re-run."""
    if os.environ.get(file):
        with open(os.environ[file], "a") as fh:
            fh.writelines(f"{test}\n" for test in tests)


def shares(costs, total, *, early=()):
    """Longest first keeps an expensive check or file from lining up with the others.
    The names in `early`, where they are some but not all of `costs`, have the first pieces to
    themselves: as many as their part of the work, or more where the rest fit into fewer pieces
    no longer than the longest otherwise. Costs that cannot say how many leave it unused."""
    loads, owners = [0] * min(total, len(costs)), {}
    for name in sorted(costs, key=lambda name: (-costs[name], name)):
        piece = min(range(len(loads)), key=lambda piece: (loads[piece], piece))
        owners[name] = piece + 1
        loads[piece] += costs[name]
    pieces, ahead = len(loads), costs.keys() & set(early)
    if pieces < 2 or not ahead or len(ahead) == len(costs) or min(costs.values()) < 0:
        return owners
    try:
        # Exact decimals: a float sum's last digit, which its order changes, could add a piece.
        exact = {name: Fraction(str(cost)) for name, cost in costs.items()}
        loads = [0] * pieces
        for name, piece in owners.items():
            loads[piece - 1] += exact[name]
        first = {name: exact.pop(name) for name in ahead}
        work, rest = sum(first.values()), sum(exact.values())
        count = max(ceil(pieces * work / (work + rest)), pieces - ceil(rest / max(loads)))
    except (ValueError, ZeroDivisionError):
        return owners
    count = min(max(count, 1, pieces - len(exact)), len(first), pieces - 1)
    later = shares(exact, pieces - count)
    return shares(first, count) | {name: count + piece for name, piece in later.items()}


SMOKE = "tests/smoke.sh"
SETUP = "# --- shared setup ----------------------------------------------------------\n"
HEADERS = re.compile(r"^# --- (?:(\w+):)?[^\n]*\n", re.MULTILINE)
# These blocks read fixtures, shell variables or functions made by an earlier block.
DEPENDENCIES = (
    ("retry_start", "9"),
    ("1", "2", "3", "3a", "4", "4b", "4c", "4d", "5", "6", "6b", "6d", "6h", "31d"),
    ("6f", "6g"), ("7", "7b"), ("12", "12b"), ("16", "33"),
    ("20", "20b", "20c", "20d", "20e", "20f", "20g", "35"),
    ("21", "22"), ("23", "23b"), ("25", "25b"),
)
# The checks that need the outside world: real models, GitHub, Discord, live meters, the shared
# browser, user systemd and docker.  The live mode (tests/live.sh) runs them and nothing else,
# after installing main, before following `live`, and on harness upgrades. Landing runs every other
# check and reaches nothing beyond loopback.  Their offline twins run at landing: 19 the delivery
# path, 41 and 8a-8f the meters, 20e and 20f the seats, 31b and 31c the MCP wiring.
LIVE_CHECKS = {"1", "2", "3", "3a", "4", "4b", "4c", "4d", "5", "6", "6b", "6d", "6f", "6g",
               "6h", "31a", "31d", "52"}
# The live checks that may start a model turn, or read the run one made (4b, 4c, 4d): a harness
# call, an `ak run`, or an `ak usage` (1) or a seat's pick (6, 6b, 6d), which reads meters some
# harnesses read with a turn, as Muse's is once its reading has run out.  Asked with
# AK_LIVE_NO_MODEL_CALLS=1, a run leaves them out, so a host checks new code without its logins
# paying turns for it.
MODEL_CALLS = {"1", "3", "3a", "4", "4b", "4c", "4d", "6", "6b", "6d", "6h", "31d"}
# The checks that read the checkout alone and take seconds: tests/landing.py runs them first in
# its first share and stops there when one fails; every_file.py leaves them to it.
STATIC_CHECKS = ("test_dead_code", "test_boundaries", "test_modules_say_what_they_are", "test_docs",
                 "test_keys_run_ak_from_outside")


def smoke_blocks(source):
    source = source[source.index(SETUP):]
    headers = list(HEADERS.finditer(source))
    # Check 0 must stop every piece before any unsafe tmux command can run.
    return [(None if header[1] == "0" else header[1],
             source[header.start():headers[i + 1].start()
                    if i + 1 < len(headers) else len(source)])
            for i, header in enumerate(headers)]


def smoke_owners(blocks, root, total, live=False, offline=False, left=()):
    """Each block's share, of those its mode runs and the run does not leave out (`left`, their
    IDs): the shares are cut from what runs."""
    groups = {name: group[0] for group in DEPENDENCIES for name in group}
    costs = {}
    mine = [(name, body) for name, body in blocks if name is not None
            and (name in LIVE_CHECKS) == live and f"{SMOKE}#{name}" not in left]
    for name, body in mine:
        # Source size estimates the work for new checks too; named test files contribute
        # their size, rather than counting a ten-case file like a hundred-case file.
        # Integer units keep independent processes identical even at equal loads.
        cost = len(body.splitlines()) * 20
        for test in set(re.findall(r"\btest_\w+", body)):
            path = root / "tests" / (test + ".py")
            if path.is_file():
                cost += len(path.read_text().splitlines()) * 3
        if name.startswith("offline_") != offline:
            cost = 0
        group = groups.get(name, name)
        costs[group] = costs.get(group, 0) + cost
    owners = shares(costs, total)
    return {name: owners[groups.get(name, name)] for name, _ in mine}


def smoke_source(source, root, piece, live=False, offline=False, left=()):
    blocks = smoke_blocks(source)
    number, total = piece
    owners = smoke_owners(blocks, root, total, live, offline, left)
    only = listed()
    if only is not None and SMOKE not in only:
        # AK_ONLY's blocks run whatever the share, each with its group (DEPENDENCIES).
        chosen = {test.removeprefix(f"{SMOKE}#") for test in only}
        chosen.update(*(group for group in DEPENDENCIES if chosen & set(group)))
        owners = {name: number for name in owners if name in chosen}
    # Each block starts by setting its ID, a shared one none, and naming it in the file
    # AK_SMOKE_STARTED names, a shared one as an empty line: acceptance.sh's `no` names the block
    # a check fails in, and the last line the block smoke.sh ended in, if any (tests/landing.py).
    # A colon leaves an enclosing offline guard valid when this piece owns none of it.
    started = 'echo "$SMOKE_BLOCK" >>"${AK_SMOKE_STARTED:-/dev/null}"\n'
    if only is not None and os.environ.get("AK_STARTED"):
        started += 'echo "$SMOKE_BLOCK" >>"$AK_STARTED"\n'
    return "".join(f"SMOKE_BLOCK=\n{started}{body}" if name is None
                   else f"SMOKE_BLOCK='{SMOKE}#{name}'\n{started}{body}"
                   if owners.get(name) == number else ":\n" for name, body in blocks)


def asked_for(block, only, path):
    """The tests of `only`, AK_ONLY's, that smoke.sh's block `block` (its ID) runs for, by which
    a failure in it is named: itself where it or smoke.sh whole is listed, or else the listed
    blocks of its group, which alone run it then (smoke_source), that the smoke.sh at `path` has,
    as one it lacks never ran, or else itself."""
    if block in only or SMOKE in only:
        return [block]
    name = block.removeprefix(f"{SMOKE}#")
    group = next((group for group in DEPENDENCIES if name in group), ())
    has = {other for other, _ in smoke_blocks(path.read_text())}
    return [f"{SMOKE}#{other}" for other in group
            if other in has and f"{SMOKE}#{other}" in only] or [block]


def smoke_mode():
    """smoke_owners' `live` and `offline`, as AGENTKIT_SMOKE_LIVE and AGENTKIT_SMOKE_OFFLINE set."""
    return (os.environ.get("AGENTKIT_SMOKE_LIVE", "0") == "1",
            os.environ.get("AGENTKIT_SMOKE_OFFLINE", "0") == "1")


def smoke_share(path):
    """The IDs of the blocks of the smoke.sh at `path` that this run's share (AK_SHARD) owns, in
    its mode: listed in AK_ONLY, they run that share again, and nothing else."""
    number, total = shard()
    owners = smoke_owners(smoke_blocks(path.read_text()), path.resolve().parents[1], total,
                          *smoke_mode())
    return [f"{SMOKE}#{name}" for name, owner in owners.items() if owner == number]


def docker_answers():
    """Whether `docker` and `timeout` are on PATH and `timeout -k 5 20 docker info` exits 0:
    check 52 installs this commit in docker."""
    if not (shutil.which("docker") and shutil.which("timeout")):
        return False
    try:
        return subprocess.run(["timeout", "-k", "5", "20", "docker", "info"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 0
    except OSError:     # one that cannot be run
        return False


def main():
    try:
        piece = shard()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    root = path.resolve().parents[1]
    live, offline = smoke_mode()
    # AK_LIVE_NO_MODEL_CALLS=1 leaves MODEL_CALLS out of any run, and a live run where docker does
    # not answer leaves out 52, so a host without docker still takes new code.
    left = set()
    if os.environ.get("AK_LIVE_NO_MODEL_CALLS") == "1":
        left |= {f"{SMOKE}#{name}" for name in MODEL_CALLS}
    if live and not docker_answers():
        left.add(f"{SMOKE}#52")
    print(smoke_source(path.read_text(), root, piece, live, offline, left), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
