"""Unread input in a pane's own tty holds every ak line, however empty its screen looks.

A real pty pair, a fake tmux naming its slave tty, and fixtures.seats' throwaway seats: no tmux
server or real harness. Reading the slave is the program taking its input, never a repaint.
"""

import errno
import os
import select
import tty
import unittest
from unittest.mock import Mock, patch

from fixtures.seats import LINE, NOW, REPO, SEAT, Seats, reads_cursor
from agentkit import config, orch, watch


class UnreadPane(Seats):
    def setUp(self):
        super().setUp()
        self.master, self.slave = os.openpty()
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, self.slave)
        tty.setraw(self.slave)
        os.set_blocking(self.slave, False)
        self.tty_reply = (0, os.ttyname(self.slave))
        self.frozen, self.keys = False, []

    def put(self, text):
        self.assertEqual(os.write(self.master, text), len(text))
        self.assertEqual(select.select([self.slave], [], [], 5)[0], [self.slave])

    def read_input(self, size=None):
        data = b""
        while size is None or len(data) < size:
            self.assertEqual(select.select([self.slave], [], [], 5)[0], [self.slave])
            data += os.read(self.slave, size - len(data) if size is not None else 65536)
            if size is None:
                break
        return data

    def tmux(self, *args, **kwargs):
        if args[0] == "list-buffers":
            return 0, ""      # no text ak's editor keeps
        if args[-1] in (orch.PANE_OPTION, "#{pane_id}", "#{pane_id}\t#{pane_pid}"):
            return 1, ""      # no pane named: keys go to the seat's current one
        self.assertEqual(args[args.index("-t") + 1], f"={self.seat['name']}:")
        if reads_cursor(args) or args[0] == "capture-pane":
            return super().tmux(*args, **kwargs)
        if args[0] == "display-message":
            self.assertEqual(args, ("display-message", "-p", "-t",
                                    f"={self.seat['name']}:",
                                    "#{pane_tty}\t#{" + orch.INPUT_TTY_OPTION + "}"))
            self.assertEqual(kwargs.get("socket"), orch.seat_socket(self.seat))
            self.assertIsNotNone(kwargs.get("timeout"))
            return self.tty_reply
        self.assertEqual(args[0], "send-keys")
        self.keys.append(args)
        text = args[-1].encode() if "-l" in args else b"\r"
        self.put(text)
        if self.frozen:
            if "-l" in args:
                self.typed.append(args[-1])
            return 0, ""
        self.assertEqual(self.read_input(len(text)), text)
        return super().tmux(*args, **kwargs)

    def test_an_ak_line_stays_untyped_until_the_pane_reads_its_input(self):
        self.frozen = True
        self.put(b"The owner's unread draft")
        self.wait_line()
        for _ in range(3):
            self.tick()
        self.assertEqual(self.keys, [])
        self.assertFalse(self.told())
        self.assertEqual(self.receipts(), [])
        self.assertEqual(self.read_input(), b"The owner's unread draft")
        self.frozen = False
        for _ in range(3):
            self.tick()
        self.assertEqual(self.typed, [LINE])
        self.assertTrue(self.told())

    def test_a_send_left_unread_is_never_retyped_while_the_screen_stands_still(self):
        self.frozen = True
        self.wait_line()
        for _ in range(3):
            self.tick()
        line = LINE
        self.assertEqual(self.typed, [line])
        self.assertEqual(len(self.keys), 1)
        self.assertEqual(len(self.receipts()), 1)
        self.assertFalse(self.told())
        self.assertEqual(self.read_input(), line.encode())
        self.pane = self.base.replace(self.empty, "❯ " + line + "\n")
        self.frozen = False
        for _ in range(3):
            self.tick()
        self.assertEqual(self.typed, [line])
        self.assertEqual(self.keys[-1][-1], "Enter")
        self.assertTrue(self.told())

    def test_reboot_and_account_notices_keep_their_tries_while_input_is_unread(self):
        for accounts in (False, True):
            with self.subTest(accounts=accounts):
                self.frozen = True
                self.put(b"prior unread input")
                line = watch.ACCOUNT_LINE if accounts else watch.MIDTURN_LINE
                mark = {"boot": watch.boot_id(), "at": NOW - 100, "name": SEAT,
                        "tries": watch.MIDTURN_TRIES - 1}
                if accounts:
                    mark.update(line=line, account=True)
                watch.seat_write(SEAT, midturn=mark)
                before = list(self.keys)
                for _ in range(watch.MIDTURN_TRIES + 1):
                    watch.continue_turns(self.cfg, lambda _: None, accounts=accounts)
                self.assertEqual(watch.seat_read(SEAT).get("midturn"), mark)
                self.assertEqual(self.keys, before)
                self.assertEqual(self.read_input(), b"prior unread input")
                self.frozen = False
                for _ in range(3):
                    watch.continue_turns(self.cfg, lambda _: None, accounts=accounts)
                self.assertEqual(self.typed.count(line), 1)
                self.assertEqual(self.keys[-1][-1], "Enter")
                self.assertIsNone(watch.seat_read(SEAT).get("midturn"))

    def test_stop_nudges_finish_the_line_that_began_before_the_terminal_froze(self):
        config.plan_path(SEAT).write_text("- [ ] the parser parses · check: `false` · acme · written 2026-10-09 12:00\n")        # the seat owes work: the nudge is due
        for harness, model, empty, drawn in (
                ("muse", "spark", "\n❯\n", "\n❯ continue\n"),
                ("opencode", "mimo", '┃  Ask anything… "What is the tech stack of this project?"',
                 "┃  continue")):
            with self.subTest(harness=harness):
                config.save_session(self.cfg, SEAT, model, ["astra"], {
                    "cwd": str(self.root), "created": 10})
                self.pane = (REPO / f"tests/fixtures/{harness}-prompt-pane.txt").read_text()
                self.frozen = True
                self.keys.clear()
                watch.seat_write(SEAT, state="at_prompt", turn_began=NOW - 7200,
                                 stop_said_at=NOW - 3600, stop_nudged=None,
                                 stop_said=watch.progress_output(harness, watch.pane_tail(self.pane)))
                watch.stop_nudge(self.seat, harness, self.pane, None, [], False, lambda _: None)
                # A frozen screen never shows the line alone in its composer, so no Enter goes
                # in blind; once the harness takes its input and draws it, the tick's own-line
                # pass sends it.  No pending draft or extra receipt state is needed on recovery.
                self.assertEqual(self.read_input(), b"continue")
                self.frozen = False
                self.pane = self.pane.replace(empty, drawn)
                watch.finish_own_lines(self.cfg, lambda _: None)
                self.pane = (REPO / f"tests/fixtures/{harness}-working-pane.txt").read_text()
                for tick in range(1, 4):
                    with patch.object(watch.time, "time", return_value=NOW + tick * watch.STALL_WAIT * 2):
                        watch.stop_nudge(self.seat, harness, self.pane, None, [], False, lambda _: None)
                self.assertEqual([args[-1] for args in self.keys], ["continue", "Enter"])

    def test_notices_and_nudges_share_the_line_guard(self):
        self.put(b"unread")
        typed = Mock()
        for legacy in (False, True):
            self.seat["legacy"] = legacy
            self.assertFalse(watch.type_at_prompt(self.seat, "Run finished.", lambda _: None))
            self.assertIsNone(watch.type_into(self.seat, "continue", lambda _: None))
            self.assertIsNone(watch._send_line(self.seat, "Run finished.", lambda _: None, typed))
        typed.assert_not_called()
        self.assertEqual(self.keys, [])
        self.assertEqual(self.receipts(), [])
        self.assertEqual(self.read_input(), b"unread")

    def test_a_terminal_that_cannot_be_asked_keeps_typing_as_before(self):
        ordinary = self.root / "ordinary-file"
        ordinary.write_text("not a tty")
        for reply in ((1, "no pane"), (0, ""), (0, str(self.root / "missing-tty")),
                      (0, str(ordinary)), (124, "")):
            with self.subTest(reply=reply):
                self.tty_reply = reply
                self.assertTrue(watch._send_line(self.seat, "Run finished.", lambda _: None))
                self.assertTrue(watch._send_enter(self.seat, lambda _: None))
                self.assertEqual(self.typed[-1], "Run finished.")

    def test_receipt_line(self):
        path = config.seat_file("input", SEAT)
        prior = (b'{"at": 1, "text": "prior", "source": "ak", "harness": "claude",'
                 b' "conversation": "thread", "after": 0}')

        for accept in (False, True):
            with self.subTest(accept=accept):
                path.write_bytes(prior)
                seen, typed = [], Mock()

                def put():
                    seen.extend(row["text"] for row in self.receipts())
                    return accept

                self.assertIs(watch._send_line(self.seat, "Run finished.", lambda _: None,
                                               typed, put=put), accept)
                self.assertEqual(seen, ["prior", "Run finished."])
                if accept:
                    typed.assert_called_once_with()
                    self.assertEqual([row["text"] for row in self.receipts()],
                                     ["prior", "Run finished."])
                else:
                    typed.assert_not_called()
                    self.assertEqual(path.read_bytes(), prior)
                    self.assertEqual([row["text"] for row in self.receipts()], ["prior"])

        # An uncertain send keeps its receipt so the line is not later mistaken for owner text.
        path.write_bytes(prior)
        typed = Mock()
        with self.assertRaisesRegex(RuntimeError, "uncertain"):
            watch._send_line(self.seat, "Run finished.", lambda _: None, typed,
                             put=lambda: (_ for _ in ()).throw(RuntimeError("uncertain")))
        typed.assert_not_called()
        self.assertEqual([row["text"] for row in self.receipts()], ["prior", "Run finished."])

        # Failed and short appends undo partial bytes without sending, using the saved offset
        # directly even if a fresh stat would fail, and surviving one transient truncate error.
        real_open, real_fstat, real_write, real_ftruncate = (
            os.open, os.fstat, os.write, os.ftruncate)
        for mode in ("short", "error", "refuse"):
            with self.subTest(mode=mode):
                path.write_bytes(prior)
                receipt_fd, stats, truncates = [], [0], [0]

                def fake_open(target, flags, *args, **kwargs):
                    fd = real_open(target, flags, *args, **kwargs)
                    if os.fspath(target) == os.fspath(path) and (flags & os.O_RDWR):
                        receipt_fd.append(fd)
                    return fd

                def fake_fstat(fd):
                    if receipt_fd and fd == receipt_fd[-1]:
                        stats[0] += 1
                        if stats[0] > 1:
                            raise OSError(errno.EIO, "stat failed")
                    return real_fstat(fd)

                def fake_write(fd, data):
                    if receipt_fd and fd == receipt_fd[-1] and mode != "refuse":
                        partial = real_write(fd, data[:5])
                        if mode == "error":
                            raise OSError(errno.ENOSPC, "no space")
                        return partial
                    return real_write(fd, data)

                def fake_ftruncate(fd, length):
                    if receipt_fd and fd == receipt_fd[-1]:
                        truncates[0] += 1
                        if truncates[0] == 1:
                            raise OSError(errno.EINTR, "transient truncate failure")
                    return real_ftruncate(fd, length)

                put, typed = Mock(return_value=False), Mock()
                with patch.object(os, "open", side_effect=fake_open), \
                        patch.object(os, "fstat", side_effect=fake_fstat), \
                        patch.object(os, "write", side_effect=fake_write), \
                        patch.object(os, "ftruncate", side_effect=fake_ftruncate):
                    if mode == "refuse":
                        self.assertFalse(watch._send_line(self.seat, "Run finished.",
                                                          lambda _: None, typed, put=put))
                        put.assert_called_once_with()
                    else:
                        with self.assertRaises(OSError):
                            watch._send_line(self.seat, "Run finished.",
                                             lambda _: None, typed, put=put)
                        put.assert_not_called()
                typed.assert_not_called()
                self.assertEqual(truncates[0], 2)
                self.assertEqual(path.read_bytes(), prior)

        # Refusal rolls back the original open descriptor without touching a replacement file.
        path.write_bytes(prior)
        replacement = b'{"text": "replacement"}\n'
        original = os.open(path, os.O_RDONLY)
        self.addCleanup(os.close, original)

        def replace_and_refuse():
            temp = path.with_suffix(".tmp")
            temp.write_bytes(replacement)
            temp.replace(path)
            return False

        self.assertFalse(watch._send_line(self.seat, "Run finished.", lambda _: None,
                                          put=replace_and_refuse))
        self.assertEqual(path.read_bytes(), replacement)
        self.assertEqual(os.pread(original, 4096, 0), prior)

        # A FIFO at the receipt path fails immediately without blocking or sending.
        path.unlink()
        os.mkfifo(path)
        self.addCleanup(path.unlink, missing_ok=True)
        put = Mock(return_value=True)
        with self.assertRaises(OSError):
            watch._send_line(self.seat, "Run finished.", lambda _: None, put=put)
        put.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
