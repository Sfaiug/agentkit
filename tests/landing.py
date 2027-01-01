"""Run the static checks in the first share, then both landing parts together with the gate's
contract in the first share, keeping progress live and outputs separate. Each test that fails is
named in the file AK_FAILED names; with AK_ONLY set only the tests its file lists run, whatever
the share (suite_shares.listed), each named in the file AK_RAN names, smoke.sh's blocks as
`tests/smoke.sh#<check>`, or in AK_NOT_THERE's where its file is none of the suite's."""

import contextlib
import errno
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from suite_shares import SMOKE, STATIC_CHECKS, asked_for, listed, name_failed, shard, smoke_share

CONTRACT = "tests/gate_contract.py"

# A landing runs no live check (tests/live.sh does), whatever mode it was started in.
os.environ.pop("AGENTKIT_SMOKE_LIVE", None)
only = listed()
if only is not None:
    # A listed smoke.sh runs whole: it would otherwise run only this share.
    os.environ["AK_SHARD"] = "1/1"
    # A file no part here runs, as a helper made of a test file, reads as red in every round
    # until ak is told that it is not there (gate.run_done_when).
    mine = {SMOKE, CONTRACT, "tests/every_file.py", *map(str, Path("tests").glob("test_*.py"))}
    name_failed([test for test in only if test.split("#")[0] not in mine], "AK_NOT_THERE")
# smoke.sh names in these the block each of its parts starts (suite_shares.smoke_source) and the
# block of each check that fails (acceptance.sh's `no`).
started = tempfile.NamedTemporaryFile(prefix="ak-smoke-started-")
os.environ["AK_SMOKE_STARTED"] = started.name
blocks = tempfile.NamedTemporaryFile(prefix="ak-smoke-failed-")
os.environ["AK_SMOKE_FAILED"] = blocks.name


def part(*command):
    """`command`, whose last word is its test's ID, or one that runs nothing when AK_ONLY lists
    tests and neither that one nor a block of it."""
    if only is not None and command[-1] in only:
        name_failed([command[-1]], "AK_STARTED")
    return (command if only is None or any(test.split("#")[0] == command[-1] for test in only)
            else (sys.executable, "-c", ""))


def name_ran(tests, failed=()):
    """Name the handed `tests` in AK_RAN once their process has ended, after naming in AK_FAILED
    what `failed` of them: a second go leaves out a test named as run and not as failed
    (gate.run_done_when), so a script that ends between the two must not have named it as run."""
    name_failed(failed)
    if only is not None:
        name_failed([test for test in tests if test in only], "AK_RAN")


@contextlib.contextmanager
def run_contract(enabled):
    """Run CONTRACT in a Popen with its own buffered output when `enabled`, timing it to its exit
    and naming it once waited for, even on unwind: failed if it did."""
    if not enabled:
        yield None, None, None
        return
    proc, took = None, []

    def wait():
        code = proc.wait()
        elapsed = time.monotonic() - began
        # A file beside the contract can hang before its buffered output is drained.
        name_ran([CONTRACT], [CONTRACT] if code else ())
        took.append(elapsed)

    with tempfile.NamedTemporaryFile() as checked:
        try:
            began = time.monotonic()
            with subprocess.Popen(part(sys.executable, CONTRACT), stdout=checked,
                                  stderr=subprocess.STDOUT) as proc:
                watcher = threading.Thread(target=wait, daemon=True)
                watcher.start()
                yield proc, checked.name, lambda: (watcher.join(), took[0])[1]
        finally:
            if proc is not None and proc.returncode is not None:
                watcher.join()


def status(code):
    """The exit a shell gives `code`, a part's: one a signal ended exits 128 + its number, so a
    piece the kernel killed for memory is run again, never a red (gate._SuiteMeasure.starved)."""
    return 128 - code if code < 0 else code


def write_stdout(data, ignore_all=False):
    """Write `data` directly to stdout, ignoring a closed stdout (`None`, `EPIPE`, `EBADF`) so it
    ends nothing early and leaves nothing buffered in `sys.stdout` for shutdown; with `ignore_all`,
    any write error is ignored so a timing line never skips a check or hides its exit."""
    if sys.stdout is None:
        return False
    try:
        while data and (wrote := os.write(sys.stdout.fileno(), data)):
            data = data[wrote:]
    except OSError as exc:
        if not ignore_all and exc.errno not in (errno.EPIPE, errno.EBADF):
            raise
        return False
    return True


def drain(stream):
    """Copy whatever `stream` has ready to stdout, stopping on a closed stdout."""
    while chunk := stream.read(65536):
        if not write_stdout(chunk):
            break


def report_passed(check, code, took):
    """Print `PASS  <check> (<took>s)` on its own line (`suite_times.PASSED`) when `check` ran as
    itself and passed; a write error ends nothing early."""
    if code == 0 and (only is None or check in only):
        # Leading newline starts PASS on its own line without piping the check.
        write_stdout(f"\nPASS  {check} ({took:.1f}s)\n".encode(), ignore_all=True)


def run_static(check):
    began = time.monotonic()
    code = subprocess.call(part(sys.executable, check), stderr=subprocess.STDOUT)
    took = time.monotonic() - began
    name_ran([check], [check] if code else ())
    report_passed(check, code, took)
    return code


# The static checks read the whole checkout, so every share would find the same: the first runs
# them alone, as does a run of listed tests, one share (the owner, 1 Dec 2026, "One piece only":
# run by every share, they took 1.5% of each check's machine time).  A red one ends its share in
# seconds, not after its whole run and the re-run alone; the other shares run on.  All of them
# run, so one landing names every one that fails.
first = shard()[0] == 1
codes = {check: run_static(check)
         for check in (f"tests/{name}.py" for name in STATIC_CHECKS) if first}
if failed := [check for check, code in codes.items() if code]:
    sys.exit(status(codes[failed[0]]))

# every_file.py re-runs a failed file with nothing of this piece beside it: it waits for the
# end of its standard input, closed below once smoke.sh and any contract have ended, and by
# `files` itself, before it waits for the runner, when an error ends this script early.
# The contract exercises every share of its own stand-in suite, so only the first share (or a
# listed run naming it) runs it; later shares never start or wait for it.
with tempfile.NamedTemporaryFile() as output, \
        run_contract(first and (only is None or CONTRACT in only)) as (
            contract, checked, contract_took), \
        subprocess.Popen([sys.executable, "tests/every_file.py", ".", "0"],
                         stdin=subprocess.PIPE, stdout=output, stderr=subprocess.STDOUT) as files:
    smoke_began = time.monotonic()
    smoke = subprocess.call(part("bash", SMOKE), stderr=subprocess.STDOUT)
    smoke_took = time.monotonic() - smoke_began
    # smoke.sh's exit alone says it is red, whatever made it so: it is named by each block a check
    # failed in and the block it ended in, once, each by the tests it runs for, and ended in a
    # block, listed whole, by itself, as it ran none after that one; where neither is, by each
    # listed block that started, or with none listed by each block of its share, so its run alone
    # is that share again, not every share's; or else as itself.  A listed block is named as run
    # where it started itself or failed, not where only a block run for it started.
    unnamed = None
    try:
        asked = only or set()
        parts = Path(started.name).read_text().splitlines()
        cut = [block for block in parts[-1:] if block and smoke]
        begun = [block for block in parts if block in asked]
        named = [test for block in Path(blocks.name).read_text().splitlines() + cut
                 for test in asked_for(block, asked, Path(SMOKE))]
        named += [SMOKE] if cut and SMOKE in asked else []
        failed = () if not smoke else (
            list(dict.fromkeys(named))
            or (begun if only is not None else smoke_share(Path(SMOKE))) or [SMOKE])
        name_ran(list(dict.fromkeys([*begun, *failed, SMOKE])), failed)
    except Exception as error:
        # An error here, as reading the share of a smoke.sh without its shared setup, ends this
        # script only once what the other two printed is shown; an interrupt waits for neither.
        unnamed = error
    report_passed(SMOKE, smoke, smoke_took)
    # Separate handles keep the reader's position from moving the writer's.
    with open(output.name, "rb") as buffered:
        while True:
            code = files.poll()
            # The contract may outlast smoke.sh: the files' progress streams meanwhile.
            if contract is None or contract.poll() is not None:
                files.stdin.close()
            drain(buffered)
            # Read after observing exit so the final bytes cannot race the last drain.
            if code is not None:
                break
            time.sleep(0.1)
    if contract is not None:
        with open(checked, "rb") as contract_output:
            contract.wait()
            drain(contract_output)
        report_passed(CONTRACT, contract.returncode, contract_took())
    if unnamed is not None:
        raise unnamed
# every_file.py named its own failed files before it ended.
sys.exit(status(code or smoke or (contract.returncode if contract is not None else 0)))
