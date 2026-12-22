"""`stop` on the lit row stops its seat after the Keep or Stop card, and `close` a done one at once.
A lit seat that ends by itself or is renamed leaves the highlight in its place.
"""

import unittest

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
        self.lit("done-docs", "close", "⏎ stop")
        self.menu.send(pty.ENTER)
        self.menu.saw("<closed done-docs>")
        self.rests("acme-api")
        self.assertNotIn("<opened", self.menu.text())

    def test_the_highlight_goes_to_the_next_seat_even_past_a_page_or_a_cards_fold(self):
        lines = self.open([f"done-{n:02}" for n in range(30)], rows=14)
        page = [line.split()[-6] for line in lines if "✓ done" in line]
        self.menu.send(pty.DOWN * (len(page) - 1) + TO_STOP)
        self.lit(page[-1], "close", "⏎ stop")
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

    def test_the_highlight_keeps_its_place_when_its_seat_is_renamed_or_ends(self):
        names = [f"done-{n:02}" for n in range(30)]
        self.open(names, rows=14)
        self.menu.send(pty.DOWN * 20)
        self.rests("done-20")
        for there, lit in ((["docs"] + names[21:], "docs"), (names[21:], "done-21"), ([], "done-19")):
            self.menu.set_seats(names[:20] + there)
            self.rests(lit)


if __name__ == "__main__":
    unittest.main()
