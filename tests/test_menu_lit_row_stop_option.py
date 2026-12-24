"""`stop` on the lit row stops its seat after the Keep or Stop card, and `close` a done one at once.
The highlight follows a lit seat that is renamed, and stays in the place of one that ends.
"""

import unittest
from unittest.mock import patch

import test_menu_keys as pty
from agentkit import seat_options
from test_menu_lit_row_options import LitRow
from test_pages_turn import RIGHT

TO_STOP = RIGHT * seat_options.ALONG.index("stop")


class StopOption(LitRow):
    def card(self):
        self.menu.send(pty.ENTER)
        lines = self.menu.frame(lambda lines: "⏎ keep" in lines[-1], tip="⏎ keep")
        self.assertIn("  Stop acme-api and everything it runs?", [line.rstrip() for line in lines])

    def rests(self, name):
        """The menu once the highlight is on `name`'s row, on none of its options."""
        self.menu.frame(lambda lines: "⏎ open" in lines[-1] and any(
            line.startswith("›") and name in line for line in lines))   # none as a lit row fades

    def test_it_asks_first_unless_the_seat_is_done_and_the_highlight_goes_on(self):
        self.open(["acme-api", "done-docs"])
        self.menu.send(TO_STOP)
        before = self.lit("acme-api", "stop", "⏎ stop")
        self.card()
        asked = len(self.menu.text())
        self.menu.send(pty.ESC)
        self.menu.frame(lambda lines: lines[1:] == before[1:], after=asked)     # all but the clock
        self.assertNotIn("<closed", self.menu.text())
        self.card()
        self.menu.send(pty.DOWN + pty.ENTER)
        self.menu.saw("<closed acme-api>")
        self.rests("done-docs")
        self.menu.send(TO_STOP)
        self.lit("done-docs", "close", "⏎ close")
        self.menu.send(pty.ENTER)
        self.menu.saw("<closed done-docs>")
        self.rests("acme-api")
        self.assertNotIn("<opened", self.menu.text())

    def test_the_highlight_goes_to_the_next_seat_even_past_a_page_or_a_cards_fold(self):
        lines = self.open([f"done-{n:02}" for n in range(30)], rows=14)
        page = [line.split()[-6] for line in lines if "✓ done" in line]
        self.menu.send(pty.DOWN * (len(page) - 1) + TO_STOP)
        self.lit(page[-1], "close", "⏎ close")
        self.menu.send(pty.ENTER)
        self.menu.saw(f"<closed {page[-1]}>")
        self.rests(f"done-{len(page):02}")

    def test_stop_on_a_card_that_folds_the_page_still_lights_the_seat_below(self):
        self.open([f"seat-{n:02}" for n in range(8)], rows=22)
        self.menu.send(pty.DOWN * 5 + TO_STOP)
        self.lit("seat-05", "stop", "⏎ stop")
        self.menu.send(pty.ENTER)
        self.menu.frame(lambda lines: "⏎ keep" in lines[-1], tip="⏎ keep")
        self.menu.send(pty.DOWN + pty.ENTER)
        self.menu.saw("<closed seat-05>")
        self.rests("seat-06")

    def test_the_highlight_keeps_its_place_when_its_seat_ends(self):
        names = [f"done-{n:02}" for n in range(30)]
        self.open(names, rows=14)
        self.menu.send(pty.DOWN * 20)
        self.rests("done-20")
        for there, lit in ((names[21:], "done-21"), ([], "done-19")):
            self.menu.set_seats(names[:20] + there)
            self.rests(lit)

    def test_the_highlight_follows_its_seat_renamed_while_open_as_one_above_ends(self):
        self.open(["seat-a", "seat-b", "seat-c", "seat-d"], tick=0.2, session_reads=True)
        self.menu.send(pty.DOWN * 2)
        self.rests("seat-c")
        self.menu.send(pty.ENTER)
        self.menu.saw("<opened seat-c>")        # where no read lands: all below is in one
        state = self.menu.seats.parent / ".agentkit/state"
        (state / "session-seat-c.json").rename(state / "session-docs.json")
        (state / "session-seat-c.json").write_text('{"renamed": "docs"}')
        self.menu.set_seats(["seat-b", "docs", "seat-d"])
        self.menu.send(b"x\n")                  # and back on the menu
        self.rests("docs")
        (state / "session-docs.json").write_text("damaged")     # says no new name: it ended
        self.menu.set_seats(["seat-b", "seat-d"])
        self.rests("seat-d")

    def test_the_highlight_finds_its_seat_renamed_before_it_was_ever_listed(self):
        """As a new seat is that names itself while the owner is in it."""
        renamed = "config.rename_session('new', 'docs')\nsys.exit(menu.loop"
        with patch.object(pty, "CHILD", pty.CHILD.replace("sys.exit(menu.loop", renamed)), \
                patch.dict("os.environ", AK_MENU_CURSOR='"new"'):
            self.open(["seat-a", "docs"])
        self.rests("docs")


if __name__ == "__main__":
    unittest.main()
