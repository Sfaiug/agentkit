"""What stands over every page of `c`, at one place whichever is up: each subscription's meter.
terminal.frame draws it under the rule of any screen, terminal.top counts it, so no page has a line
for it, and menu.matrix_key hands it its keys and clicks.  A press on it is raised (`Pressed`)."""

import time

from . import terminal

KEEPS = 10      # the lines a page keeps under it, which hold a question asked on one whole


class Pressed(Exception):
    """A press on the meter of a login, its one argument, for the config screen to open."""


class Over:
    """The meters of the config `cfg()`."""
    def __init__(self, cfg):
        self.cfg, self.at = cfg, None       # `at`: the meter the light is on, None on the page
        self.read = None        # (what for, `drawn`), read once a draw: None once a key is

    def drawn(self):
        """(lines, {line: place}, moves) over the page, its lines counted back from it, -1 the last:
        by the screen's size alone, as on ak's own screen, the meters where they leave a page
        KEEPS lines, else what is left in words where that does, else none."""
        from . import menu
        key = terminal.width(), terminal.height(), self.at, terminal.away(page=False)
        if self.read is None or self.read[0] != key:
            cfg, moves, most = self.cfg(), [], key[1] - 7 - KEEPS     # 5 a frame's, 2 its keys
            lines, spots = menu.config_meters(cfg, None if key[3] else self.at, moves)
            if len(lines) > most:
                lines, spots, moves = menu.usage_summary(
                    cfg, terminal.layout_width(), rows=menu.grid_rows(cfg, time.time())), {}, []
                lines = [*lines, ""] if lines and len(lines) < most else []
            spots = {line - len(lines): place for line, place in spots.items()}
            if all(cell[3] != self.at for _, cells in spots.values() for cell in cells):
                self.at = None          # its login is gone, or its line
            self.read = (*key[:2], self.at, key[3]), (lines, spots, moves)
        return self.read[1]

    def lit(self):
        """The meter the light is on, or None: one no longer drawn has let it go to the page."""
        return self.at and self.drawn() and self.at
