"""`seat_pass.standing()` reports only askings `take()` would take, without removing them."""

import os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, seat_pass  # noqa: E402


class SeatPassStanding(unittest.TestCase):
    def test_standing_leaves_askings_and_ignores_what_take_cannot_remove(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "STATE", Path(tmp)):
            folder = Path(tmp) / "seat-pass"
            self.assertFalse(seat_pass.standing())
            (folder / "sub").mkdir(parents=True)
            self.assertEqual((seat_pass.standing(), seat_pass.take()), (False, set()))
            seat_pass.ask("acme")
            self.assertTrue(seat_pass.standing() and seat_pass.standing())
            if os.geteuid() != 0:
                folder.chmod(0o500)
                try: self.assertEqual((seat_pass.standing(), seat_pass.take()), (False, set()))
                finally: folder.chmod(0o700)
            self.assertEqual((seat_pass.take(), seat_pass.standing()), ({"acme"}, False))


if __name__ == "__main__":
    unittest.main()
