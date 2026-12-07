"""One machine added on `c` → Machines comes up where it lands, by itself, in `motion.FADE`: its
row and whatever lines it brings with it; the header, the rule and every row that was there stand
at rest from the first draw back, the highlight where the page puts it, and past FADE the page is
the one Machines opened afresh on that home shows.  At 8 colours nothing moves.
The owner, 24 Nov 2026: "a removed row fades out and a new one comes up, on every list"; 6 Dec
2026: "A single change animates and a batch lands at once ... It works the same way on every list."

Black-box: `AK_BIN` in colour on a held `AK_MOTION_CLOCK`, over the home, fake ssh and helpers of
tests/test_key_a_machine_just_added_comes_up.py, on a home with one machine listed already.  Every
write is piped from tmux so the very first synchronized update back is replayed whole, never
skipped past a transient draw; a clock never moved since the field opened tells a row coming up by
itself from a page coming up anew, whose header writes itself out again and whose existing rows
start in the background's ink.
"""

from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import looks, plain, settled
from fixtures.akterm import SERVER, Terminal
import test_key_a_machine_just_added_comes_up as machines
from test_key_a_seat_gone_fades_out_on_the_ak_screen import CSI, UPDATE

added = machines.added
FIRST = added.ANSWERING[0]
SECOND, SECOND_LABEL = added.ANSWERING[1], "acme-mini"
WAIT_MARKS = set(" \t\r\n─-▖▘▝▗|/\\")   # glyphs a wait's spinner or gliding rule writes alone


def timeless(screen):
    """The screen's looks, the header's HH:MM digits normalized while keeping every cell's colour
    and attributes, so a minute tick never flakes and a header colour change never hides."""
    end = len(plain(screen[0]).rstrip())
    head = [(("0" if char.isdigit() else char), look) if end - 5 <= col < end else (char, look)
            for col, (char, look) in enumerate(screen[0])]
    return [head, *screen[1:]]


def without(screen, rows):
    """Every row of `timeless(screen)` but the indices in `rows`."""
    kept = timeless(screen)
    return [line for number, line in enumerate(kept) if number not in rows]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMachineAddedComesUpByItself(unittest.TestCase):
    add, leave = machines.AMachineJustAddedComesUp.add, machines.AMachineJustAddedComesUp.leave
    at, when = machines.AMachineJustAddedComesUp.at, machines.AMachineJustAddedComesUp.when

    def open_with_one(self, *, size=(120, 40), env=None):
        """Machines up on a home with `FIRST` already listed and settled, highlight on `LIT`,
        every write to the pane piped into `self.raw` from the start."""
        real, self.size = machines.Terminal, size

        def terminal(home, *args, env=None, **kw):
            kw["size"] = size
            term = real(home, *args, **kw, env={**(env or {}), **(extra or {})})
            self.raw = home.root / "raw"
            piped = home.tmux("pipe-pane", "-O", "-t", term.pane, f"cat >>{self.raw}",
                              server=SERVER)
            self.assertEqual(piped.code, 0, piped.err)
            return term

        extra = env
        with mock.patch.object(machines, "Terminal", terminal):
            machines.AMachineJustAddedComesUp.setUp(self)
        self.add(FIRST, f"{FIRST} {added.SIZE}")
        self.at(self.now + machines.PAST)
        if not env:
            self.when(lambda rows: all(
                ink != back
                for row in range(machines.row_of(rows, FIRST), machines.row_of(rows, machines.LIT))
                for ink, back in map(machines.inked, rows[row])))
        settled(self.term, machines.LIT)

    def _at_after(self, *need):
        """Character offset at the end of the last synchronized update carrying every word in
        `need`, or None before then."""
        text = self.raw.read_bytes().decode("utf-8", "surrogateescape")
        found = [update.end() for update in UPDATE.finditer(text)
                 if all(word in CSI.sub("", update[1]) for word in need)]
        return found[-1] if found else None

    def first_back(self, since):
        """Bytes written up to the end of the first synchronized update after `since` that is not
        the open field or a wait screen (`asking` / `saving config` or its spinner/rule frame), or
        None before then."""
        text = self.raw.read_bytes().decode("utf-8", "surrogateescape")
        for update in UPDATE.finditer(text, since):
            shown = CSI.sub("", update[1])
            if (any(wait in shown for wait in ("asking ", "saving config", "⏎ save"))
                    or set(shown) <= WAIT_MARKS):
                continue
            return text[:update.end()].encode("utf-8", "surrogateescape")
        return None

    def replay(self, data):
        """The looks of a terminal of `self.size` after writing `data` byte for byte."""
        kept = self.home.root / "first"
        kept.write_bytes(data)
        again = Terminal(self.home, "-c", 'stty -opost -echo; cat "$0"; printf "\\033]2;kept\\a"',
                         str(kept), program="sh", size=self.size)
        again.wait(lambda _: self.home.tmux("display-message", "-p", "-t", again.pane,
                                            "#{pane_title}", server=SERVER).out.strip() == "kept")
        return looks(again.screen(colours=True))

    def add_first(self, address):
        """Submit `address` into `+ add a machine` and return the looks of the very first
        synchronized update back on the Machines page."""
        self.term.keys("Enter")
        self.term.wait("its ssh address")
        self.term.type(address)
        self.term.wait(address)
        self.term.wait(lambda _: self._at_after(address) is not None)
        since = self._at_after(address)
        self.term.keys("Enter")
        self.term.wait(lambda _: self.first_back(since) is not None)
        return self.replay(self.first_back(since))

    def afresh(self):
        """Machines opened afresh on this home, highlight settled on `LIT` past the three rows."""
        self.term.keys("Escape")
        self.term.wait(lambda screen: "› Machines" in screen and added.ADD not in screen)
        self.term.keys("Enter")
        self.term.wait(added.ADD)
        self.term.keys("Down", "Down", "Down")   # past this one, FIRST and SECOND
        self.term.wait(machines.LIT)
        self.at(self.now + machines.PAST)
        return settled(self.term, machines.LIT)

    def check_comes_up_by_itself(self, *, min_lines=1):
        first = self.add_first(SECOND)
        start = machines.row_of(first, SECOND_LABEL)
        end = machines.row_of(first, added.ADD)
        new_rows = range(start, end)
        self.assertGreaterEqual(len(new_rows), min_lines)
        self.assertIn(f"{SECOND_LABEL} {added.SIZE}",
                      " ".join(" ".join(plain(first[row]) for row in new_rows).split()))

        def cells(screen):
            return [cell for row in new_rows for cell in screen[row]]

        # on the first draw back, the new machine's row is in the background's ink
        self.assertTrue(all(ink == back for ink, back in map(machines.inked, cells(first))),
                        "new machine drawn as it is")
        self.at(self.now + machines.FADE / 2)
        mid = self.when(lambda rows: len(rows) >= end and all(
            ink != back for ink, back in map(machines.inked, cells(rows))))
        self.at(self.now + machines.PAST)
        self.when(lambda rows: len(rows) >= end and all(
            cell != was for cell, was in zip(cells(rows), cells(mid))))
        past = settled(self.term, machines.LIT)

        # header, rule, every row that was there and `+ add a machine` stood at rest throughout
        self.assertEqual(without(first, new_rows), without(past, new_rows),
                         "existing page did not stand at rest on first draw back")
        self.assertEqual(without(mid, new_rows), without(past, new_rows),
                         "existing page moved half way through fade")
        # the new row alone kept its resting text and moved between background and rest at FADE/2
        for row in new_rows:
            self.assertEqual({plain(first[row]), plain(mid[row])}, {plain(past[row])})
        for (ink, back), (rest, _) in zip(map(machines.inked, cells(mid)),
                                          map(machines.inked, cells(past))):
            self.assertTrue(ink not in (rest, back) and all(
                min(one) <= own <= max(one) for own, *one in zip(ink, rest, back)), (ink, rest))
        # past FADE, the page matches Machines opened afresh
        self.assertEqual(timeless(self.afresh()), timeless(past))

    def test_one_machine_added_comes_up_by_itself(self):
        self.open_with_one()
        self.check_comes_up_by_itself()
        self.leave()

    def test_a_wrapped_machine_row_brings_all_its_lines_up_by_itself(self):
        self.open_with_one(size=(60, 40))
        self.check_comes_up_by_itself(min_lines=2)
        self.leave()

    def test_nothing_moves_at_eight_colours(self):
        self.open_with_one(env={"TERM": "xterm", "COLORTERM": ""})
        first = self.add_first(SECOND)
        self.assertEqual(timeless(self.afresh()), timeless(first))
        self.leave()

    def test_a_stand_in_drawn_behind_the_field_stays_at_rest_and_does_not_mask_a_save(self):
        def invisible(rows, text):
            row = machines.row_of(rows, text)
            return all(ink == back for ink, back in map(machines.inked, rows[row]))

        for action, address, check, expected in (
                ("cancel", machines.REFUSED, "acme-standby", False),
                ("refuse", machines.REFUSED, "acme-standby", False),
                ("save", SECOND, SECOND_LABEL, True)):
            with self.subTest(action=action):
                self.open_with_one()
                self.term.keys("Enter")
                self.term.wait("its ssh address")
                self.home.write(".agentkit/tmp/copies/acme-standby",
                                "1789000000 50000 acme-boot-1\nyes\n")
                self.term.type(address)
                self.term.wait(lambda screen: address in screen
                               and "acme-standby stand-in" in " ".join(screen.split()))
                self.assertFalse(invisible(looks(self.term.screen(colours=True)), "acme-standby"))
                self.term.wait(lambda _: self._at_after(address) is not None)
                since = self._at_after(address)
                self.term.keys("Escape" if action == "cancel" else "Enter")
                self.term.wait(lambda _: self.first_back(since) is not None)
                first = self.replay(self.first_back(since))
                self.assertEqual(invisible(first, check), expected)
                if action == "save":
                    self.assertFalse(invisible(first, "acme-standby"))
                self.at(self.now + machines.PAST)
                self.leave()
                self.doCleanups()


if __name__ == "__main__":
    unittest.main(verbosity=2)
