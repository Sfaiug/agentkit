"""A suite piece on a helper holds as many unread notes on a unix datagram socket as a host
does (`net.unix.max_dgram_qlen`): what the namespace it starts in holds, and 512 at least.  A
helper's container is a new network namespace holding the kernel's 10, and piece.sh's sandbox is
another.  A sandbox that does not hold them, as under a /proc/sys mounted read-only, runs no
command and ends 253, the helper's code for a piece it could not run, which ak runs on its own
host: at piece.sh's preflight, or at the command's launch where /proc/sys turned read-only after
it; a command that starts ends its sandbox as it ends itself.
"""

import re
import subprocess
import unittest
from pathlib import Path

HELD = "/proc/sys/net/unix/max_dgram_qlen"
NETWORK = "unshare --user --map-current-user --net --keep-caps"
PIECE = (Path(__file__).resolve().parents[1] / "tools/helper/piece.sh").read_text()
# piece.sh's own lines: from the sandbox's size to its preflight, and the command's launch.
SANDBOX, LAUNCH = (re.search(lines, PIECE, re.M).group(0) for lines in (
    r'^notes=(?s:.*?)^"\$@" sh -c :.*\n', r'^"\$@" bash -c "\$command"\n'))
# Of /proc/sys/net: remounting a bind of /proc/sys leaves a mount at /proc/sys/net writable.
# Recursive: the kernel refuses a user namespace a plain bind with an inherited mount under it.
READ_ONLY = "mount --rbind /proc/sys/net /proc/sys/net && mount -o remount,bind,ro /proc/sys/net"


def piece(outside, start="", launch=""):
    # A busy host can take a minute to create a network. Run piece.sh's unshare once for
    # the file, resetting its loopback and queue before each preflight and launch. Each
    # case has its own mounts so a read-only /proc/sys/net stays local to that case.
    setup, sandbox = SANDBOX.split("set -- " + NETWORK)
    return f"""fresh() {{
    ip link set lo down || exit 1
    if [ -w {HELD} ]; then echo 10 >{HELD} || exit 1; fi
    grep -qx 10 {HELD} || exit 1
}}
echo {outside} >{HELD} || exit 1
{start}
command='cat {HELD}; exit 42'
{setup}fresh
set --{sandbox}
echo launching
fresh
{launch}
{LAUNCH}"""


class AHelperPieceHoldsAHostsUnreadNotes(unittest.TestCase):
    def test_the_sandbox_copies_the_queue_or_refuses_to_launch(self):
        cases = [
            (piece(10), ["launching", "512", "42"]),
            (piece(600), ["launching", "600", "42"]),
            (piece(10, start=READ_ONLY), ["253"]),
            (piece(10, launch=READ_ONLY), ["launching", "253"]),
        ]
        proc = subprocess.run(
            [*NETWORK.split(), "bash", "-c", r"""
for script do
    unshare --mount bash -c "$script"
    printf '%s\0' "$?"
done
""", "pieces", *(script for script, _ in cases)], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        results = proc.stdout.removesuffix("\0").split("\0")
        for result, (_, expected) in zip(results, cases, strict=True):
            with self.subTest(expected=expected):
                self.assertEqual(result.split(), expected, proc.stderr)


if __name__ == "__main__":
    unittest.main()
