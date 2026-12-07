"""The Stop card's count test holds even when ak's output reaches the terminal a piece at a time.

tmux ignores synchronized updates, so a slow terminal reads the card's first draw half written
as a matter of course: with the card's question already on screen while the menu's `esc leave`
still sits at the bottom.  This key runs `CountMovesTheRule` from
tests/test_key_the_stop_cards_count_moves_the_rule.py with ak's menu behind a pacing relay
between ak and the pane: a pty of its own at the pane's size, keys passed raw, and ak's output
written 80 bytes at a time with a hundredth-of-a-second pause between.
"""

import errno
import fcntl
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import termios
import time
import tty
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import AK
from fixtures.akterm import Terminal
import test_key_the_stop_cards_count_moves_the_rule as count_moves_the_rule

# About 800 bytes sit between the card's text and its key line clearing `esc leave`.  At 80 bytes
# every 0.01 s (~100 ms across that gap), a 50 ms poll always catches the card half written, while
# each pause stays well inside a frame (0.05 s) so steady output never looks settled mid-draw.
CHUNK = 80      # bytes per write to the pane
PAUSE = 0.01    # seconds between writes


def copy_size(source, target):
    """Give `target` the terminal size of `source`."""
    size = fcntl.ioctl(source, termios.TIOCGWINSZ, b"\0" * 8)
    fcntl.ioctl(target, termios.TIOCSWINSZ, size)


def write_all(fd, data):
    """Write every byte of `data` to `fd`."""
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def relay(argv):
    """Run `argv` in a pty of its own at the pane's size, keys passed raw and output paced."""
    master, slave = os.openpty()
    try:
        copy_size(0, slave)
        proc = subprocess.Popen(
            argv, stdin=slave, stdout=slave, stderr=slave,
            start_new_session=True,
            preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0))
    finally:
        os.close(slave)

    def resize(*_args):
        try:
            copy_size(0, master)
        except OSError:
            pass

    signal.signal(signal.SIGWINCH, resize)
    saved = termios.tcgetattr(0)
    tty.setraw(0)
    next_write = 0.0
    try:
        while True:
            wait = max(0.0, next_write - time.monotonic())
            readers = [0, master] if wait == 0 else [0]
            try:
                ready, _, _ = select.select(readers, [], [], wait or None)
            except InterruptedError:
                continue
            if 0 in ready:
                try:
                    typed = os.read(0, 4096)
                except OSError:
                    typed = b""
                if not typed:
                    break
                try:
                    write_all(master, typed)
                except OSError:
                    break
            if master in ready:
                try:
                    chunk = os.read(master, CHUNK)
                except OSError as exc:
                    if exc.errno == errno.EIO:
                        break
                    raise
                if not chunk:
                    break
                try:
                    write_all(1, chunk)
                except OSError:
                    break
                now = time.monotonic()
                next_write = next_write + PAUSE if now - next_write < PAUSE else now + PAUSE
    finally:
        try:
            termios.tcsetattr(0, termios.TCSADRAIN, saved)
        except OSError:
            pass
        os.close(master)
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    return proc.wait()


def slow_terminal(home, *args, program=AK, **kwargs):
    """A `Terminal` whose program runs behind this file's pacing relay."""
    return Terminal(home, str(Path(__file__).resolve()), "relay", program, *args,
                    program=sys.executable, **kwargs)


class CountHoldsThroughASlowTerminal(count_moves_the_rule.CountMovesTheRule):
    def setUp(self):
        with patch.object(count_moves_the_rule, "Terminal", slow_terminal):
            super().setUp()


if __name__ == "__main__":
    if sys.argv[1:2] == ["relay"]:
        sys.exit(relay(sys.argv[2:]))
    unittest.main()
