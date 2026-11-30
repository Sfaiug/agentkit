"""`seat_pass.standing()` ignores unremovable entries; `_follow_asking` runs on error unwinding."""

import os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, seat_pass, watch  # noqa: E402


class SeatPassAndFollow(unittest.TestCase):
    def test_standing_and_follow_on_unwinding(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "STATE", Path(tmp)):
            folder = Path(tmp) / "seat-pass"
            self.assertFalse(seat_pass.standing())
            (folder / "sub").mkdir(parents=True)
            self.assertEqual((seat_pass.standing(), seat_pass.take()), (False, set()))
            seat_pass.ask("acme")
            self.assertTrue(seat_pass.standing() and seat_pass.standing())
            with patch.object(seat_pass, "_mounts", return_value={os.path.join(os.path.realpath(folder), "acme")}):
                self.assertFalse(seat_pass.standing())
            with patch.object(Path, "read_bytes", return_value="1 2 3:4 / /tmp/a\u2028b/acme rw - t t rw\n".encode()):
                self.assertIn("/tmp/a\u2028b/acme", seat_pass._mounts())
            if os.geteuid() != 0:
                folder.chmod(0o500)
                try: self.assertEqual((seat_pass.standing(), seat_pass.take()), (False, set()))
                finally: folder.chmod(0o700)
            seen, held = [], (Path(tmp) / "lock").open("w")
            with patch.object(watch, "start_tick", side_effect=lambda **kw: seen.append((held.closed, kw))):
                with self.assertRaises(RuntimeError), watch._follow_asking(held, False), held: raise RuntimeError()
            self.assertEqual((seen, seat_pass.take(), seat_pass.standing()), ([(True, {"follow": True})], {"acme"}, False))

if __name__ == "__main__": unittest.main()
