"""`c` tells the orchestrators marked, the one a tick moved a seat to and its fallbacks apart. Offline."""

from pathlib import Path
import sys, time, unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import menu
from agentkit.role_choices import FIELD
from test_config_effort_words import ConfigBodyHelpers


class MarkedCells(ConfigBodyHelpers):
    def draw(self, selected, width, utf8, scope=None, providers=None, moves=None):
        moves = [] if moves is None else moves
        page, rows, cells = super().draw(selected, width, utf8, scope, providers, moves)
        return page, rows, cells, {(n, num): g for _, (k, n, num), g, *_ in moves if k == "mark"}

    def test_every_orchestrator_marked_for_new_seats_reads_marked(self):
        """A mark wins over continue with, as a builder's does, whichever was started last."""
        for last in ("opus", "fable", "astra"):
            record = {"orchestrator": last, "workers": ["opus"], "continue_with": {"orchestrator": ["fable", "spark"]},
                      FIELD: {"orchestrator": {"opus": ["high", "xhigh"], "fable": ["max"]}}}
            for width, utf8, _, rows, cells, marks in self.shapes(record, menu.NEW_SEATS):
                *_, on, off, later, _ = menu.ROLE_MARKS[not utf8]
                self.assertEqual({name: marks[name, 0] for name in rows},
                                 {**dict.fromkeys(rows, off), "opus": on, "fable": on, "spark": later})
                self.assertEqual((cells["opus", 3], cells["fable", 3].split()),
                                 ("high + xhigh", self.single("fable", "max", width, utf8)))
                self.assertNotRegex(" ".join(sum(rows.values(), [])), r"\buse|pool|select|fallback")
        # `w` is not offered on a seat's marked orchestrator, nor saved on new seats' last one, while
        # an unmarked one toggles.
        record = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["opus"],
                  FIELD: {"orchestrator": {"opus": ["xhigh"], "fable": ["max"]}}}
        for name, col, acts in (("opus", 0, False), ("fable", 0, False), ("fable", 3, False),
                                ("spark", 0, True)):
            self.assertEqual(menu.cell_acts(self.cfg, record, record, name, col, "w"), acts, (name, col))
        alone = {**record, FIELD: {"orchestrator": {"fable": ["max"]}}}
        self.assertIsNone(menu.continue_mark(self.cfg, None, alone, "fable", 0, {}))
        self.assertNotIn("continue_with", alone)
        self.assertEqual(menu.continue_mark(self.cfg, None, record, "spark", 0, {}), "")
        self.assertEqual(record["continue_with"]["orchestrator"], ["spark"])
        self.assertEqual(menu.continue_mark(self.cfg, None, record, "spark", 0, {}), "")
        self.assertEqual(record["continue_with"]["orchestrator"], [])

    def test_only_a_moved_seat_says_what_it_runs_and_why_not_its_main(self):
        reset = time.time() + 2 * 86400
        spent = {"openai": {"meters": [
            {"name": "weekly", "used": 100, "window_secs": 604800, "resets_at": reset}]}}
        for back, listed, providers in ((back, listed, providers) for back in ({"back_to": "astra"}, {})
                                        for listed in ([], ["fable"], ["fable", "astra"]) for providers in (None, spent)):
            record = {"orchestrator": "fable", "workers": ["opus"], "continue_with": {"orchestrator": listed}, **back}
            for width, utf8, page, rows, _, marks in self.shapes(record, "fix-api", providers):
                on, off, *_, later, _ = menu.ROLE_MARKS[not utf8]
                with self.subTest(back=back, listed=listed, spent=bool(providers), width=width, utf8=utf8):
                    self.assertEqual((marks["fable", 0], marks["astra", 0]),
                                     (later, on) if back else (on, later if "astra" in listed else off))
                    why = ("out of usage", f"back {menu.back_at(reset)}")
                    self.assertEqual([self.has_note(page, "fable"), *(self.has_note(page, "astra", w) for w in why)],
                                     [bool(back), *[bool(back and providers)] * 2])
                    self.assertEqual("·" in " ".join(rows["astra"]), bool(utf8 and back and providers))
        moved = {"orchestrator": "fable", "back_to": "astra", "workers": ["opus"]}
        for utf8 in (True, False):
            _, rows, _, _ = self.draw(moved, 32, utf8, "fix-api", spent)
            shown = " ".join(part.strip() for part in rows["astra"])
            self.assertIn("out of usage", shown)
            self.assertIn(f"back {menu.back_at(reset)}", shown)


if __name__ == "__main__":
    unittest.main(verbosity=2)
