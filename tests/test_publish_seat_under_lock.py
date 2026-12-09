"""A run's bar redress (`handback.publish_seat`) announces its seat under the seat's lock, which
a rename takes too: a rename landing between finding the seat and announcing it would write the
seat file back under the name it retired.  A seat renamed before is announced by its new name.
"""

import sys
import threading
from pathlib import Path
from unittest.mock import patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import config, handback, notify, orch, watch


class PublishSeatUnderLock(Sandbox):
    def published(self, seats, name="fix-api"):
        """The seats announced for `name` among `seats`, each with whether a rename could have
        taken its lock then."""
        announced = []

        def rename(seat, free):
            with notify.session_lock(seat, wait=False) as got:
                free.append(got)

        def announce(seat, **_kw):
            free = []      # a rename takes the seat's lock: it must find it held
            other = threading.Thread(target=rename, args=(seat["name"], free))
            other.start()
            other.join(15)
            announced.append((seat["name"], free))

        with patch.object(orch, "sessions", return_value=seats), \
                patch.object(watch, "announce_state", side_effect=announce):
            handback.publish_seat(name)
        return announced

    def test_a_seat_is_announced_under_its_lock(self):
        self.assertEqual(self.published([{"name": "fix-api"}]), [("fix-api", [None])])

    def test_a_renamed_seat_is_announced_by_its_new_name_alone(self):
        config.session_path("fix-api").write_text("{}\n")
        config.rename_session("fix-api", "parse-api")
        self.assertEqual(self.published([{"name": "parse-api"}]), [("parse-api", [None])])
        self.assertFalse(config.seat_state_path("fix-api").exists())

    def test_a_seat_reached_only_by_finds_slug_fallback_is_left_alone(self):
        # its lock is the spaced name's, not the slugged seat's
        config.session_path("fix api").write_text("{}\n")
        self.assertEqual(self.published([{"name": "fix-api"}], name="fix api"), [])


if __name__ == "__main__":
    unittest.main()
