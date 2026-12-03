"""The header rule's light stays lit through a screen's redraw while a read goes.

The owner, 24 Nov 2026: "Every wait shows the header rule's light"; 28 Nov: "Try the moving light
again".  A screen that reads while it is up redraws every STIR, and every frame drawn past
`motion.WAIT` while the read goes must draw the rule with its light where the light then stands,
a redraw's first frame included.

Black-box: `AK_BIN` in a true-colour terminal over
tests/test_key_a_list_whose_rows_came_or_went_comes_up.py's features home and command, the `list`
held on a FIFO until released, every synchronized update read by `pipe-pane` as
tests/test_key_a_seat_gone_fades_out_on_the_ak_screen.py reads them.
"""

import json
import os
from pathlib import Path
import re
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import looks, settled
from fixtures.akterm import SERVER
import test_key_a_list_whose_rows_came_or_went_comes_up as list_comes_up
import test_key_a_machine_just_added_comes_up as machines
import test_key_a_seat_gone_fades_out_on_the_ak_screen as seat_fades
import test_key_features_screen as features_screen

TOKEN = re.compile(r"\x1b\[([0-?]*[ -/]*[@-~])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\r|\n|.")


def apply_update(update, row2):
    """Apply one synchronized update to `row2` (list of `(char, fg)` cells, mutated in place),
    returning the 1-based columns on row 2 that this update wrote."""
    width = len(row2)
    row = col = 1
    fg = ""
    wrote = set()
    for match in TOKEN.finditer(update):
        csi = match.group(1)
        if csi is not None:
            cmd, params = csi[-1], csi[:-1]
            if cmd in ("H", "f"):
                parts = params.split(";")
                row = int(parts[0] or 1) if parts else 1
                col = int(parts[1] or 1) if len(parts) > 1 else 1
            elif cmd == "m":
                parts = [p or "0" for p in params.split(";")]
                while parts:
                    part = parts.pop(0)
                    if part in ("0", "39"):
                        fg = ""
                    elif part == "38" and parts[:1] in (["2"], ["5"]):
                        size = 4 if parts[0] == "2" else 2
                        fg, parts = ";".join([part, *parts[:size]]), parts[size:]
                    elif part == "48" and parts[:1] in (["2"], ["5"]):
                        parts = parts[4 if parts[0] == "2" else 2:]
                    elif part.isdigit() and (30 <= int(part) <= 37 or 90 <= int(part) <= 97):
                        fg = part
            elif cmd == "K" and row == 2:
                mode = int(params or 0)
                span = (range(col - 1, width) if mode == 0 else
                        range(0, min(col, width)) if mode == 1 else range(width))
                for i in span:
                    row2[i] = (" ", fg)
            elif cmd == "J":
                mode = int(params or 0)
                if mode == 2 or (mode == 0 and (row, col) <= (2, 1)):
                    row2[:] = [(" ", fg)] * width
            continue
        text = match.group(0)
        if text == "\r":
            col = 1
        elif text == "\n":
            row, col = row + 1, 1
        elif not text.startswith("\x1b"):
            if row == 2 and 1 <= col <= width:
                row2[col - 1] = (text, fg)
                wrote.add(col)
            col += 1
    return wrote


def lit_cells(row2, border):
    """{1-based column: fg} for every cell on `row2` whose ink differs from `border`."""
    return {col: fg for col, (_, fg) in enumerate(row2, 1) if fg != border}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheRuleStaysLitThroughARedraw(list_comes_up.ComesUp, unittest.TestCase):
    calls = features_screen.FeaturesScreen.calls
    leave = list_comes_up.FeaturesListComesUp.leave

    @classmethod
    def setUpClass(cls):
        list_comes_up.FeaturesListComesUp.setUpClass.__func__(cls)

    def setUp(self):
        list_comes_up.FeaturesListComesUp.setUp(self)
        self.data = self.home.path / "acme-features" / "features.json"

    def _release(self, rows=None):
        """Replace a held FIFO atomically, then answer any reader that opened it before the swap."""
        if not self.data.exists() or not self.data.is_fifo():
            return
        payload = json.dumps(features_screen.ROWS if rows is None else rows).encode()
        old = self.data.with_suffix(".old")
        old.unlink(missing_ok=True)
        os.link(self.data, old)
        try:
            tmp = self.data.with_suffix(".tmp")
            tmp.write_bytes(payload)
            os.replace(tmp, self.data)
            try:
                fd = os.open(old, os.O_WRONLY | os.O_NONBLOCK)
            except OSError:
                return
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
        finally:
            old.unlink(missing_ok=True)

    def _replay(self, raw, width, border):
        """Replay every synchronized update in `raw`, returning (updates_seen, states) where each
        state is (wrote_whole_rule, chars, lit_dict)."""
        updates = seat_fades.UPDATE.findall(raw.read_bytes().decode("utf-8", "replace"))
        row2 = [("─", border)] * width
        states = []
        for update in updates:
            wrote = apply_update(update, row2)
            states.append((len(wrote) == width, "".join(ch for ch, _ in row2),
                           lit_cells(row2, border)))
        return states

    def _wait_updates(self, raw, width, border, test, why, bound=30):
        deadline = time.monotonic() + bound
        while True:
            states = self._replay(raw, width, border)
            if test(states):
                return states
            self.assertLess(time.monotonic(), deadline, why)
            time.sleep(0.05)

    def test_no_update_past_wait_writes_the_rule_without_its_light_across_redraws(self):
        width = len(self.before[1])
        border = next(part for part in self.before[1][0][1] if part.startswith("38;"))
        self.assertEqual("".join(ch for ch, _ in self.before[1]), "─" * width)

        raw = self.home.root / "raw"
        raw.write_bytes(b"")
        self.home.tmux("pipe-pane", "-t", self.term.pane, f"cat >{raw}", server=SERVER)

        before_calls = len(self.calls())
        self.data.unlink()
        os.mkfifo(self.data)
        self.addCleanup(self._release)

        # Advance past TICK so the features screen starts a fresh `list`, held on the FIFO.
        asked = self.now + machines.PAST
        self.at(asked)
        self.term.wait(lambda _: len(self.calls()) > before_calls)

        # Past motion.WAIT (0.15 s), where the light stands on the rule.
        self.at(asked + 0.5)
        states = self._wait_updates(
            raw, width, border,
            lambda seen: any(lit for _, _, lit in seen),
            "rule never lit past motion.WAIT",
        )
        first_lit = next(n for n, (_, _, lit) in enumerate(states) if lit)
        pos1 = states[first_lit][2]

        # Wait for the first STIR redraw past motion.WAIT.
        states = self._wait_updates(
            raw, width, border,
            lambda seen: sum(1 for redraw, _, _ in seen[first_lit + 1:] if redraw) >= 1,
            "never saw first STIR redraw while list was held",
        )

        # Move near the end of the glide (2.10 s into the read), then wait for a second STIR redraw.
        self.at(asked + 2.10)
        states = self._wait_updates(
            raw, width, border,
            lambda seen: any(lit and lit != pos1 for _, _, lit in seen[first_lit + 1:]),
            "rule light never moved near end of glide",
        )
        moved = next(n for n in range(first_lit + 1, len(states))
                     if states[n][2] and states[n][2] != pos1)
        pos2 = states[moved][2]
        states = self._wait_updates(
            raw, width, border,
            lambda seen: sum(1 for redraw, _, _ in seen[moved + 1:] if redraw) >= 1,
            "never saw second STIR redraw while list was held",
        )

        # Every single update from `first_lit` onward must keep the rule's dashes and its light.
        after_lit = states[first_lit:]
        redraws = [state for state in after_lit if state[0]]
        self.assertGreaterEqual(len(redraws), 2, f"expected >= 2 STIR redraws, got {len(redraws)}")
        unlit = [(idx, redraw, chars) for idx, (redraw, chars, lit) in enumerate(after_lit)
                 if not lit]
        self.assertEqual(unlit, [], f"update(s) wrote the rule without its light: {unlit}")
        for idx, (_, chars, _) in enumerate(after_lit):
            self.assertEqual(chars, "─" * width, f"update {idx} corrupted rule chars: {chars!r}")
        # Redraws after moving the clock draw the light where it then stands.
        redraws_at_pos2 = [lit for redraw, _, lit in states[moved + 1:] if redraw]
        self.assertTrue(redraws_at_pos2, "no redraw after clock moved")
        for lit in redraws_at_pos2:
            self.assertEqual(lit, pos2, "redraw drew the light in the wrong place")

        # Release the held `list` with a renamed row: it lands and the rule returns to plain ink.
        answered = [*features_screen.ROWS[:-1], {**features_screen.ROWS[-1], "name": "Unlocked"}]
        self._release(answered)
        self.term.wait(lambda screen: "Unlocked" in screen
                       and len({shown for _, shown in looks(self.term.screen(colours=True))[1]}) == 1)
        settled(self.term, "Unlocked")
        self.leave(self.term, "3 hidden features")


if __name__ == "__main__":
    unittest.main(verbosity=2)
