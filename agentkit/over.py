"""What stands over every page of `c`, at one place whichever is up: the meters, then its tabs.
terminal.frame draws it under the rule of any screen, terminal.top counts it, so no page has a line
for it, and menu.matrix_key hands it its keys and clicks.  A press on it is raised (`Pressed`)."""

import time

from . import terminal

KEEPS = 10      # the lines a page keeps under it, which hold a question asked on one whole
TABS = "Models", "Machines", "Settings"


class Pressed(Exception):
    """A press on a meter or a tab, its place the one argument, for the config screen to open."""


class Over:
    """The meters of the config `cfg()`, and the tabs where one of them, `tab`, is open."""
    def __init__(self, cfg, tab=None):
        self.cfg, self.tab, self.at = cfg, tab, None    # `at`: its place lit, None on the page
        self.read = None        # (what for, `drawn`), read once a draw: None once a key is

    def drawn(self):
        """(lines, {line: place}, moves) over the page, its lines counted back from it, -1 the last:
        by the screen's size alone, as on ak's own screen, the tabs where they leave a page KEEPS
        lines, and over them the meters where those do too, else what is left in words, or none."""
        from . import menu
        key = terminal.width(), terminal.height(), self.at, terminal.away(page=False), self.tab
        if self.read is None or self.read[0] != key:
            cfg, moves, most = self.cfg(), [], key[1] - 7 - KEEPS     # 5 a frame's, 2 its keys
            most -= 2 * bool(self.tab)
            lines, spots = menu.config_meters(cfg, None if key[3] else self.at, moves)
            if len(lines) > most:
                lines, spots, moves = menu.usage_summary(
                    cfg, terminal.layout_width(), rows=menu.grid_rows(cfg, time.time())), {}, []
                lines = [*lines, ""] if lines and len(lines) < most else []
            if self.tab and most >= 0:
                line, spots[len(lines)] = self._tabs()
                lines, moves = [*lines, line, ""], [(at - 2, *rest) for at, *rest in moves]
            spots = {line - len(lines): place for line, place in spots.items()}
            if all(cell[3] != self.at for _, cells in spots.values() for cell in cells):
                self.at = None          # its login is gone, or its line
            self.read = (*key[:2], self.at, *key[3:]), (lines, spots, moves)
        return self.read[1]

    def _tabs(self):
        """The tabs' line and place: the one the light is on lit as a cell is, else the open one,
        which without colours is in brackets."""
        lit = not terminal.away(page=False) and self.at and self.at[0] == "tab" and self.at[1]
        line, cells = " ", []
        for tab in TABS:
            first, on, open_ = terminal.cells(line) + 2, tab == (lit or self.tab), tab == self.tab
            name = f"[{tab}]" if open_ and not terminal.colour_depth() else f" {tab} "
            line += (terminal.here() if tab == lit else " ") + terminal.styled(
                name, "bold" if on else "accent" if open_ else "muted")
            cells.append((first, first + len(tab) + 1, ("tab", tab), ("tab", tab)))
            line = terminal.selected(line, *cells[-1][:2]) if on else line
        return line, (None, cells)

    def lit(self):
        """The place the light is on, or None: one no longer drawn has let it go to the page."""
        return self.at and self.drawn() and self.at

    def pressed(self, act):
        """The place the key `act` presses, if any: the tab after the open one, or the lit place."""
        if act == "tab" and self.tab:
            return "tab", TABS[(TABS.index(self.tab) + 1) % len(TABS)]
        return (act == "enter" or act == "space" and self.at and self.at[0] == "tab") and self.at
