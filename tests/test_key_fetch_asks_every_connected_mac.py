"""One fetch over two real Mac connections, including a Mac joining during the wait."""

import unittest

from test_key_fetch_inbox import publish
from test_key_fetch_serve import ASKED, Bridge

PATH = "/Users/acme/Desktop/screenshot.png"


class Fetch(Bridge):
    def exchange(self, reply, late=False):
        self.home.env["AK_FETCH_TIMEOUT"] = "300"
        inbox = self.requests.parent / "inbox"
        first = self.mac(0)
        second = None if late else self.mac(1)
        fetch = self.start(PATH)
        first_id = self.request_id(first, PATH)
        second = second or self.mac(1)
        (inbox / f"{first_id}.missing").touch()
        self.ask("0000000000000002")
        self.assertEqual(self.request_id(first, ASKED["path"]), "0000000000000002")
        second_id = self.request_id(second, PATH)
        self.assertNotEqual(first_id, second_id)
        if reply == "file":
            dest = inbox / f"{second_id}.png"
            publish(inbox, dest.name, "from the second Mac")
            self.assertEqual(fetch.communicate(timeout=10), (f"{dest}\n", ""))
            self.assertEqual(fetch.returncode, 0)
            self.assertEqual(dest.read_bytes(), b"from the second Mac")
            self.assertEqual(list(inbox.iterdir()), [dest])
        else:
            if reply == "missing":
                (inbox / f"{second_id}.missing").touch()
            else:
                second.communicate(timeout=10)
            self.assertEqual(fetch.communicate(timeout=10),
                             ("", f"ak fetch: no connected Mac has that file: {PATH}\n"))
            self.assertEqual(fetch.returncode, 1)
            self.assertEqual(list(inbox.iterdir()), [])
        self.assertEqual(self.left(), [])

    def test_second_mac_delivers(self):
        self.exchange("file")

    def test_both_missing(self):
        self.exchange("missing")

    def test_unanswered_mac_hangs_up(self):
        self.exchange("hangup")

    def test_mac_connects_during_fetch(self):
        self.exchange("file", late=True)


if __name__ == "__main__":
    unittest.main()
