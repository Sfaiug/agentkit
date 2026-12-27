"""The inline apply controls through the config screen's real key and pointer mapping."""

from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import apply_panel, menu, session_rosters, terminal
from test_session_rosters import make_cfg


TARGETS = [("role", "orchestrator"), ("role", "executor"), ("role", "reviewer"), ("choose",)]
LONG = "fix-webhook-reconciliation-timeout-while-reloading-the-queue"
SEATS = [f"acme-{i}" for i in range(15)] + [LONG]


class ApplyPanel(unittest.TestCase):
    def test_layouts(self):
        for width in (40, 41, 100):
            for utf8 in (True, False):
                with self.subTest(width=width, utf8=utf8), \
                        patch.object(terminal, "width", return_value=width), \
                        patch.object(terminal, "height", return_value=20), \
                        patch.object(terminal, "utf8", return_value=utf8), \
                        patch.object(terminal, "colour_depth", return_value=0):
                    self.controls_and_hits(width, utf8)
                    self.summary_and_status(width, utf8)
                    self.colour_keeps_the_same_places()

    def draw(self, roles, seats, checked, changes, expanded=False, **kwargs):
        cfg = make_cfg()
        records = dict.fromkeys(seats, cfg["defaults"])
        with patch.object(session_rosters, "render", return_value=(["roster"], {}, [])):
            lines, places, targets = apply_panel.render(
                cfg, roles, records, checked, changes, expanded, labels={}, **kwargs)
        if expanded:
            self.assertEqual(lines.pop(-2), "roster")
        self.assertEqual(targets, TARGETS)
        for line in lines:
            self.assertLessEqual(terminal.cells(line), terminal.width(), line)
            self.assertEqual(line, line.rstrip())
            if not terminal.utf8():
                self.assertTrue(line.isascii())
        return lines, places, targets

    def controls_and_hits(self, width, utf8):
        controls = (["□ orchestrates", "■ builds", "□ reviews", "▸ Choose sessions"] if utf8 else
                    [". orchestrates", "# builds", ". reviews", "> Choose sessions"])
        title = "  Apply to current sessions"
        ticks = "    " + "   ".join(controls[:3])
        if width == 40:
            body = [title, "    " + "   ".join(controls[:2]), "    " + controls[2]]
        else:
            body = [title, ticks] if width == 41 else [title + ticks]
        body += [f"  {controls[-1]}  All 16 selected", "  13 of 16 sessions will change"]
        args = {"executor"}, SEATS, SEATS, 13
        lines, places, targets = self.draw(*args)
        self.assertEqual(lines, body)
        spots = {}

        def press(key, here):
            with patch.object(terminal, "read_key", return_value=key), redirect_stdout(io.StringIO()):
                return menu.matrix_key("config", lines, places, targets, here, 0, "",
                                       "esc back", placed=spots)[:3]

        expected = {}
        for i, (text, target) in enumerate(zip(controls, TARGETS)):
            row = next(n for n, line in enumerate(lines) if text in line)
            first = lines[row].index(text) + 1
            for col in range(first, first + len(text)):
                expected[3 + row, col] = target
            focused, same, _ = self.draw(*args, at=target)
            self.assertEqual(same, places)
            self.assertEqual(focused[row][first - 3:first - 1], "› " if utf8 else "> ")
            if i:      # ↓ to the next line, → to what is beside it
                key = terminal.Key("right" if controls[i - 1] in lines[row] else "down")
                self.assertEqual(press(key, TARGETS[i - 1])[1], target)
            click = terminal.Key("click", row=3 + row, col=first)
            self.assertEqual(press(click, TARGETS[i - 1]), ("space", target, 0))

        for expanded in (False, True):
            lines, places, targets = self.draw(*args, expanded)
            click = terminal.Key("click", row=3 + max(places), col=3)
            self.assertEqual(press(click, TARGETS[0]), ("space", ("choose",), 0))
            for row in range(3, 3 + len(lines)):
                for col in range(1, width + 1):
                    hit = terminal.under(terminal.Key("click", row=row, col=col), spots)
                    target = expected.get((row, col))
                    self.assertEqual((hit.what, hit.cell), (target, 0 if target else None), (row, col))

    def summary_and_status(self, width, utf8):
        included = {"orchestrator", "reviewer"}
        cases = [
            (set(), [], 0, "None selected", "Choose sessions"),
            (included, [], 0, "None selected", "Choose sessions"),
            (set(), SEATS, 0, "All 16 selected", "Select a role"),
            (included, SEATS, 0, "All 16 selected", "Already up to date"),
            (included, SEATS[:10], 1, "10 of 16 selected", "1 of 10 sessions will change"),
            (included, {LONG}, 1, LONG, "1 session will change"),
        ]
        for roles, checked, changes, summary, status in cases:
            for expanded in (False, True):
                lines, places, _ = self.draw(roles, SEATS, checked, changes, expanded, width=width)
                arrow = ("▸↓" if utf8 else ">v")[expanded]
                disclosure = max(places)
                label = f"{arrow} Choose sessions"
                rest = "".join(line.strip() for line in lines[disclosure:-1])
                self.assertTrue(rest.startswith(label))
                self.assertEqual(rest.removeprefix(label).strip(), summary)
                self.assertTrue(all(line.strip() for line in lines[disclosure:-1]))
                self.assertEqual(lines[-1].strip(), status)
                if roles:
                    self.assertIn("■ orchestrates □ builds ■ reviews" if utf8 else
                                  "# orchestrates . builds # reviews", terminal.plain(" ".join(lines[:disclosure])))

    def colour_keeps_the_same_places(self):
        args = {"executor"}, {"fix-api"}, {"fix-api"}, 1
        plain, places, _ = self.draw(*args)
        self.assertIn("fix-api", plain[-2])
        with patch.object(terminal, "colour_depth", return_value=24):
            for target in TARGETS:
                lines, same, _ = self.draw(*args, at=target)
                self.assertEqual(places, same)
                self.assertEqual(sum("\033[48;" in line for line in lines), 1)


if __name__ == "__main__":
    unittest.main()
