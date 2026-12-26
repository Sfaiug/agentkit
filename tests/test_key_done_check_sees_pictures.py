"""The done check sees each picture its seat kept with `ak orch look FILE`, as the file was when
kept: a changed screen the check cannot open and no kept picture shows is a gap, and `ak plan`
prints, beside it, how to keep one.

The owner asks for a chart; the seat's plan has every line done.  The model's turn names a gap
quoting that ask unless its workspace holds the seat's picture byte for byte, so the check finds
the gap until the seat keeps the chart, and none after, the file itself deleted.  A picture is
the seat's, as its plan is: it stays through a rename, a later one of the same file stands beside
it, one named as long as the filesystem allows is seen, a look cut off partway loses none kept
after it, and a seat renamed into a gone seat's name sees none of that seat's.  A screenshot the
owner sent from their Mac is there too, beside the message it came with, as it was then, however
large, and one that comes late is read for what it asks.  Black-box: the
program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, on a Claude seat of
tests/fixtures/akseat.py whose transcript the test writes, with a fake harness of fakeadapter.py
for the model.
"""

import hashlib
import json
import os
import re
import resource
import shlex
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import AK, REAL_TMUX, Home
from fixtures.akseat import Seat

CONVERSATION = "9d4b2e71-3a6c-4f18-b5e0-7c1a8f2d6e93"
ASKED = "Add a chart of uploads per day to the dashboard."
PLANNED = "The dashboard has a chart of uploads per day"
CHART = b"\x89PNG\r\n\x1a\n" + bytes(range(256))     # every byte, so a copy is byte for byte


class DoneCheckSeesPictures(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        self.fake = fake = fakeadapter.install(home, claude="pass")["claude"]
        akconfig.write(home, ["opus"])
        self.seat = seat = Seat(home, "acme", alive=False, record={"conversation": CONVERSATION})
        folder = re.sub(r"[^A-Za-z0-9]", "-", str(seat.cwd))
        self.said = home.write(f".claude/projects/{folder}/{CONVERSATION}.jsonl", json.dumps({
            "type": "user", "timestamp": "2026-11-05T10:00:00Z",
            "message": {"role": "user", "content": ASKED}}) + "\n")
        home.write(".agentkit/state/plan-acme.md", f"- [x] {PLANNED} · check: `true` · acme · "
                                                   "written 2026-11-05 10:05 · done 0123456789ab\n")
        shown = fake.dir / "shown.png"      # the chart as the seat kept it, where the turn reads
        shown.write_bytes(CHART)
        fake.behave({"sh": f"find . -type f -exec cmp -s {{}} {shlex.quote(str(shown))} \\; "
                           f"-print | grep -q . || {shlex.quote(AK)} hand-in finding "
                           f"\"$(grep -rlF -- {shlex.quote(ASKED)} . | head -n 1):1\" "
                           f"'no picture shows the chart' 'the owner will see it' "
                           f"--quote {shlex.quote(ASKED)}",
                     "final": "Checked.", "hand_in": [["done"]]})

    def look(self, data, seat="acme", name="chart.png"):
        """The seat keeps `name` holding `data`, then deletes it."""
        chart = self.seat.cwd / name
        chart.write_bytes(data)
        done = self.home.ak("orch", "look", name, env={"AGENTKIT_SESSION": seat},
                            cwd=self.seat.cwd)
        self.assertEqual(done.code, 0, done.out + done.err)
        chart.unlink()

    def sent(self, path, data, n=0, at=None):
        """The copy of the Mac's `path` holding `data`, fetched at `at`, else now."""
        name = f"{hashlib.sha256(path.encode()).hexdigest()[:8]}{n:08x}{Path(path).suffix}"
        copy = self.home.write(f".agentkit/macbridge/inbox/{name}", "")
        copy.write_bytes(data)
        if at:
            os.utime(copy, (at, at))
        return copy

    def test_the_check_finds_the_screen_until_the_seat_keeps_a_picture_of_it(self):
        done = self.home.ak("plan", env={"AGENTKIT_SESSION": "acme"})
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertIn(ASKED, done.out)
        self.assertIn("ak orch look", done.out)
        self.look(CHART)
        done = self.home.ak("orch", "check", "acme")
        self.assertEqual(done.code, 0, done.out + done.err)

    def test_a_screenshot_the_owner_sent_is_there_beside_their_message(self):
        shot, seen = "/Users/acme/shot.png", self.fake.dir / "seen"
        first = self.said.read_text().replace(ASKED, f"{ASKED} Like here: {shot}")
        self.said.write_text(first + first.replace("T10:00", "T11:00"))
        for n, (at, data) in enumerate(((1793872802, CHART), (1793876402, b"redrawn"))):
            self.sent(shot, data, n, at)       # two seconds after each message
        self.fake.behave({"sh": "for n in 1 2; do cat \"$(sed -n 's|^ak: .* is \\(.*\\): open .*|\\1|p' "
                                f"owner/$n.md)\"; done > {shlex.quote(str(seen))}",
                          "hand_in": [["done"]]})
        done = self.home.ak("orch", "check", "acme")
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual(seen.read_bytes(), CHART + b"redrawn")

    def test_a_recording_larger_than_the_check_s_memory_stops_no_check(self):
        recording = "/Users/acme/screen.mov"
        self.said.write_text(self.said.read_text().replace(ASKED, f"{ASKED} See {recording}"))
        with self.sent(recording, b"").open("wb") as file:
            file.truncate(160 << 20)
        self.fake.behave({"sh": "test -s owner/1-1.mov", "hand_in": [["done"]]})
        done = subprocess.run([AK, "orch", "check", "acme"], cwd=self.home.path, env=self.home.env,
                              capture_output=True, text=True, timeout=120, preexec_fn=lambda:
                              resource.setrlimit(resource.RLIMIT_AS, (128 << 20, 128 << 20)))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_screenshot_that_comes_after_a_check_is_read_for_what_it_asks(self):
        shot = "/Users/acme/shot.png"
        self.said.write_text(self.said.read_text().replace(ASKED, f"{ASKED} Like here: {shot}"))
        listed = shlex.quote(str(self.fake.dir / "listed"))
        self.fake.behave({"sh": "if grep -q '^# What did the owner' \"$1\"; then "
                                f"echo \"owner/1.md | {ASKED} | $(ls owner | wc -l)\" > asks.md; "
                                f"else cp asks.md {listed}; fi", "hand_in": [["done"]]}, asks=True)
        for files in (1, 2):
            done = self.home.ak("orch", "check", "acme")
            self.assertEqual(done.code, 0, done.out + done.err)
            self.assertEqual((self.fake.dir / "listed").read_text(),
                             f"owner/1.md | {ASKED} | {files}\n")
            self.sent(shot, CHART)

    def test_a_picture_named_as_long_as_the_filesystem_allows_is_seen(self):
        self.look(CHART, name="s" * 250 + ".png")      # 254 bytes: no room for a prefix
        done = self.home.ak("orch", "check", "acme")
        self.assertEqual(done.code, 0, done.out + done.err)

    def test_a_look_cut_off_partway_loses_no_later_picture(self):
        (self.seat.cwd / "chart.png").write_bytes(CHART * 30)    # more than a 1 KiB write holds
        cut = subprocess.run([AK, "orch", "look", "chart.png"], cwd=self.seat.cwd,
                             env={**self.home.env, "AGENTKIT_SESSION": "acme"}, capture_output=True,
                             preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (1024, 1024)),
                             timeout=120)
        self.assertNotEqual(cut.returncode, 0, cut.stdout + cut.stderr)
        self.look(CHART)
        done = self.home.ak("orch", "check", "acme")
        self.assertEqual(done.code, 0, done.out + done.err)

    @unittest.skipUnless(REAL_TMUX, "no tmux installed")
    def test_a_picture_stays_through_a_rename_beside_a_later_one_of_the_same_file(self):
        self.seat.start()       # only a running seat is renamed
        self.look(CHART)
        self.look(b"a later chart")
        renamed = self.home.ak("orch", "rename", "acme", "quay")
        self.assertEqual(renamed.code, 0, renamed.out + renamed.err)
        done = self.home.ak("orch", "check", "quay")
        self.assertEqual(done.code, 0, done.out + done.err)

    @unittest.skipUnless(REAL_TMUX, "no tmux installed")
    def test_a_seat_renamed_into_a_gone_seat_s_name_sees_none_of_its_pictures(self):
        Seat(self.home, "quay", alive=False)
        self.look(CHART, seat="quay")
        (self.home.path / ".agentkit/state/session-quay.json").unlink()     # quay is gone
        self.seat.start()
        renamed = self.home.ak("orch", "rename", "acme", "quay")
        self.assertEqual(renamed.code, 0, renamed.out + renamed.err)
        done = self.home.ak("orch", "check", "quay")
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertIn(ASKED, done.out)


if __name__ == "__main__":
    unittest.main()
