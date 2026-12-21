"""A fresh wait alert must still be current at each terminal and at the webhook."""

import os
import unittest
from unittest.mock import patch

from test_wait import SEAT
from test_wait_alert_origin import ORIGIN, START, WaitAlertOrigin
from agentkit import config, notify, watch
from agentkit.notify import terminal_notice


class WaitTerminalIdentity(WaitAlertOrigin):
    def setUp(self):
        super().setUp()
        self.clients = []
        for _ in range(2):
            master, slave = os.openpty()
            self.addCleanup(os.close, master)
            self.addCleanup(os.close, slave)
            self.clients.append((master, slave))
        self.targets = [(os.ttyname(slave), False) for _, slave in self.clients]
        self.choose = self.stack.enter_context(patch.object(notify, "terminal_targets",
                                                            return_value=self.targets))

        def terminal(*args, **kw):
            self.sent = terminal_notice(*args, **kw)
            return self.sent

        notify.terminal_notice.side_effect = terminal

    def output(self, master, slave):
        # A marker follows even a delayed write through the pty.
        os.write(slave, b"\0")
        data = b""
        while not data.endswith(b"\0"):
            data += os.read(master, 8192)
        return data[:-1]

    def check_delivery(self, count, status):
        card = notify._card_read(SEAT)
        event = notify._read_event(notify._card_key(card["episode"]))
        notice = f"\033]9;{event['message']}\007".encode()
        for index, pair in enumerate(self.clients):
            self.assertEqual(self.output(*pair), notice if index < count else b"")
        self.assertEqual(self.sent, count > 0)
        self.assertTrue(card["sent"])
        self.assertEqual(event["wait_origin"], ORIGIN)
        self.assertEqual(event["status"], status)
        self.assertEqual(event["next_attempt"], 0 if status == "pending" else None)
        self.assertEqual(self.posts, [notify.title("needs", SEAT)] if status == "delivered" else [])
        self.assertEqual(event["attempts"], len(self.posts))

    def test_same_target_replaced_while_choosing_clients(self):
        newer = {**ORIGIN, "at": START + 1, "kind": "run"}

        def choose(session):
            watch.seat_write(session, wait=newer)
            return self.targets

        self.choose.side_effect = choose
        self.fail_reopen()
        self.check_delivery(0, "disabled")
        self.assertEqual(watch.seat_read(SEAT)["wait"], newer)

    def clear_after_write(self, client):
        def write(fd, data, real=os.write):
            written = real(fd, data)
            if data.startswith(b"\033]9;") and os.ttyname(fd) == self.targets[client][0]:
                watch.seat_write(SEAT, wait=None)
            return written

        with patch.object(os, "write", write):
            self.fail_reopen()

    def test_cleared_after_first_write(self):
        self.clear_after_write(0)
        self.check_delivery(1, "disabled")

    def test_cleared_after_last_write_stops_the_webhook(self):
        self.clear_after_write(1)
        self.check_delivery(2, "disabled")

    def test_unreadable_as_the_first_tty_is_verified(self):
        def isatty(fd, real=os.isatty):
            tty = real(fd)
            if tty and os.ttyname(fd) == self.targets[0][0]:
                config.seat_state_path(SEAT).write_text("null\n")
            return tty

        with patch.object(os, "isatty", isatty):
            self.fail_reopen()
        self.check_delivery(0, "pending")

    def test_unchanged_wait_reaches_both_clients_and_the_webhook(self):
        self.fail_reopen()
        self.check_delivery(2, "delivered")

    def test_no_clients_still_allows_the_webhook(self):
        self.choose.return_value = []
        self.fail_reopen()
        self.check_delivery(0, "delivered")


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(WaitTerminalIdentity(n) for n in loader.getTestCaseNames(WaitTerminalIdentity)
                              if n in vars(WaitTerminalIdentity))


if __name__ == "__main__":
    unittest.main(verbosity=2)
