"""Only the cross-login launch answers Claude Code's copy cards, then names and continues the copy."""
import json
import os
import shlex
import sys
import time
import tty
import unittest
from pathlib import Path

from fixtures.akbin import AK
from fixtures.akseat import PANE, Seat
from test_key_a_waiting_seat_continues_on_another_login import ACCOUNT_LINE, WaitingSeats

LOGIN = "dana@acme.example"
COPY = f"Copy to {LOGIN} and continue"
EXIT = "Exit Claude Code"
FIRST = f"This session belongs to another account\n  Started as    another account\n  Logged in as  {LOGIN}"
CONFIRM = (f"Copy this session to {LOGIN}?\n  Continuing this conversation in a new account shares "
           "its history, including the files that Claude read, with that account.")
DOWN, UP = b"\x1b[B", b"\x1b[A"


def fake():
    name = os.environ["AGENTKIT_SESSION"]
    panes = Path.home().parent / "panes"
    typed = panes / f"{name}.typed"
    rows = [EXIT, "Change login"]
    if name != "no-copy":
        rows.insert(0 if name == "default-after" else len(rows), COPY)
    tty.setraw(0)
    cards = [(FIRST, rows, EXIT, COPY), (CONFIRM, ["Continue", "Go Back"], "Go Back", "Continue")]
    for header, choices, start, want in (cards[1:] if name == "owner-confirm" else cards):
        selected = choices.index(start)
        hint = "enter to confirm · esc to " + ("exit" if header == FIRST else "cancel")
        while True:
            options = [("  ❯ " if i == selected else "    ") + row for i, row in enumerate(choices)]
            frame = "\r\n".join(["  " + header.replace("\n", "\r\n"), *options, "  " + hint])
            os.write(1, ("\x1b[H\x1b[2J" + frame).encode())
            key = b""
            with typed.open("ab", buffering=0) as out:
                while key in (b"", b"\x1b", b"\x1b[") and (byte := os.read(0, 1)):
                    out.write(byte)
                    key += byte
            if key == b"\r" and choices[selected] == want:
                break
            if key not in (UP, DOWN):
                return
            selected = (selected + (1 if key == DOWN else -1)) % len(choices)
    os.execv(sys.executable, [sys.executable, str(PANE), str(panes / f"{name}.txt"), str(typed)])


class CopiesOnMove(WaitingSeats):
    def test_only_the_launch_selects_the_offered_copy(self):
        wrapper = Path(AK).resolve().parents[1] / "tools/idle-compact.py"
        command = shlex.join([sys.executable, str(wrapper), "--", sys.executable,
                              str(Path(__file__).resolve()), "fake"])
        self.claude.answer("interactive", command)
        missing = self.seat("no-copy", ["acme-two"], time.time())
        owners = [Seat(self.home, name, model="acme-two", alive=False, record={"account": "default"})
                  for name in ("owner", "owner-confirm")]
        for seat in owners:
            opened = self.home.ak("orch", seat.name)
            self.assertEqual(opened.code, 0, opened.err)
        done = self.home.tick()
        self.assertEqual(done.code, 0, done.out + done.err)
        for name, arrows in (("moves", DOWN * 2), ("default-after", UP)):
            seat = self.seats[name]
            title = f"/rename {name}"
            self.assertEqual(seat.wait_lines(2), [title, ACCOUNT_LINE])
            self.assertEqual(seat.typed(), (arrows + b"\r" + UP + b"\r").decode()
                             + title + "\r" + ACCOUNT_LINE + "\r")
        self.assertIn(FIRST.splitlines()[0], missing.capture())
        done = self.home.tick()
        self.assertEqual(done.code, 0, done.out + done.err)
        for seat in [missing, *owners]:
            self.assertEqual(json.loads(seat.state_file.read_text())["word"], "needs you")
            self.assertEqual(seat.typed(), "")


if __name__ == "__main__":
    if sys.argv[1:] == ["fake"]:
        fake()
    else:
        unittest.main()
