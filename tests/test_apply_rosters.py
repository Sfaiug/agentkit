"""The config grid and inline session controls share one scrolling page."""

import unittest
from unittest.mock import patch

from test_apply_panel import TARGETS
from test_session_rosters import _click, _spans, make_cfg, make_sessions
from agentkit import apply_panel, config, menu, session_rosters, terminal


ONLY = ("only", ("model", "fable"))


class ApplyRosters(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        self.records, _ = make_sessions()
        self.records["corrupt-seat"]["orchestrator"] = "fable"
        self.labels = session_rosters.model_labels(self.cfg)
        self.fable = {"s01", "s02", "s03", "s04", "s05", "fable", "s07", "s08", "s09", "s10"}
        self.enterContext(patch.object(terminal, "colour_depth", return_value=0))
        self.enterContext(patch.object(terminal, "height", return_value=12))
        self.enterContext(patch.object(terminal, "utf8", return_value=True))

    def panel(self, checked, expanded=False, at=None, width=100):
        with patch.object(config, "model_name", side_effect=AssertionError("uncached label")):
            return apply_panel.render(self.cfg, {"executor"}, self.records, checked, 1, expanded,
                                      labels=self.labels, at=at, width=width)

    def test_only_and_fold(self):
        for width in (40, 100):
            for utf8 in (True, False):
                with self.subTest(width=width, utf8=utf8), \
                        patch.object(terminal, "width", return_value=width), \
                        patch.object(terminal, "utf8", return_value=utf8):
                    self.check_panel(width, utf8)

    def check_panel(self, width, utf8):
        lines, places, targets = self.panel(self.fable, True, ONLY, width)
        text = "\n".join(lines)
        self.assertTrue(all(terminal.cells(line) <= width for line in lines))
        if not utf8:
            self.assertTrue(text.isascii())
        role = "□ orch   ■ builds   □ reviews" if utf8 else ". orch   # builds   . reviews"
        summary = "10 of 16 selected" + (" · " if utf8 else "  ") + "Fable only"
        self.assertIn(role, text)
        self.assertIn(summary, text)
        self.assertIn("› Only Fable" if utf8 else "> Only Fable", text)
        self.assertEqual(text.count("builds: Astra high + xhigh"), 2)
        self.assertIn("reviews: Astra low, Bolt medium", text)
        self.assertIn("reviews: none", text)
        self.assertIn("effort: high", text)
        self.assertIn("effort: xhigh", text)
        self.assertEqual(lines[-1], "  1 of 10 sessions will change")

        roster, spans, buttons = session_rosters.render(
            self.cfg, self.records, self.fable, labels=self.labels, at=ONLY, width=width)
        start = lines.index(roster[0])
        self.assertEqual(lines[start:-1], roster)
        self.assertEqual(targets, TARGETS + buttons)
        self.assertEqual({i - start: p for i, p in places.items() if i >= start}, spans)
        self.check_pages(lines, places, targets)

        checked = session_rosters.members(targets, ONLY[1])
        self.assertEqual(checked, self.fable)
        self.assertEqual(session_rosters.members(targets, ("unreadable",)), {"corrupt-seat"})
        with patch.object(session_rosters, "render", side_effect=AssertionError("folded roster")):
            folded, hits, buttons = self.panel(checked, width=width)
        self.assertEqual(checked, self.fable)
        self.assertEqual(buttons, TARGETS)
        self.assertEqual(hits, {i: p for i, p in places.items() if i < start})
        opened, closed = ("↓", "▸") if utf8 else ("v", ">")
        expected = [line.replace(f"{opened} Choose", f"{closed} Choose") for line in lines[:start]]
        self.assertEqual(folded, expected + [lines[-1]])

    def check_pages(self, lines, places, targets):
        grid, rows = menu.config_body(self.cfg, rows=())
        rows.update((len(grid) + i, p) for i, p in places.items())
        top = 0
        for here in targets:
            top, room = menu.matrix_page(grid + lines, rows, here, top, [], "esc back")
            self.assertGreater(top, 0)
            page = menu.page_places(rows, top, room)
            spots = {3 + i: p for i, p in page.items()}
            seen = set()
            for row, first, last, cell, target in _spans(rows):
                if top <= row < top + room:
                    seen.add(target)
                    for col in (first, last):
                        hit = _click(spots, 3 + row - top, col)
                        self.assertEqual((hit.what, hit.cell), (target, cell))
            self.assertIn(here, seen)

    def test_summary_requires_one_whole_unambiguous_model(self):
        records = self.records
        for checked, summary in (
                (self.fable - {"s01"}, "9 of 16 selected"),
                (self.fable | {"corrupt-seat"}, "11 of 16 selected"),
                (self.records, "All 16 selected"),
                ({"real-odd"}, "real-odd · Unreadable only")):
            lines, _, _ = self.panel(checked)
            self.assertEqual(lines[-2].strip(), f"▸ Choose sessions  {summary}")
        self.records = {name: self.records[name] for name in ("s01", "corrupt-seat")}
        self.assertIn("  ▸ Choose sessions  s01 · Fable only", self.panel({"s01"})[0])
        self.records = records
        for label in ("Café", "Unreadable record"):
            self.labels.update(fable=label, astra="Cafe\u0301")
            lines, _, _ = self.panel(self.fable)
            self.assertEqual(lines[-2].strip(), "▸ Choose sessions  10 of 16 selected")

    def test_wrapped_cached_label_above_all(self):
        self.labels["fable"] = "Fable Enterprise Longform 7.2"
        lines, places, _ = self.panel(self.fable, True, width=40)
        first = next(i for i, line in enumerate(lines) if "All (16)" in line)
        self.assertEqual(lines[first - 2:first], ["    10 of 16 selected · Fable Enterprise",
                                                 "    Longform 7.2 only"])
        self.assertEqual(places[first][0], ("all",))
        self.assertNotIn(first - 1, places)
        self.assertNotIn(first - 2, places)

    def test_labels_distinguished_only_on_a_wide_screen(self):
        stem = "Fable-Enterprise-Reasoner-2026-12-17"
        self.labels.update(fable=stem + "Beta", astra=stem + " Beta")
        for expanded, arrow in ((True, "↓"), (False, "▸")):
            lines, _, _ = self.panel(self.fable, expanded, width=40)
            self.assertIn(f"  {arrow} Choose sessions  10 of 16 selected", lines)
            lines, _, _ = self.panel(self.fable, expanded, width=100)
            self.assertIn(f"  {arrow} Choose sessions  10 of 16 selected · {stem}Beta only", lines)

    def test_ascii_removed_model(self):
        self.records = {name: {"orchestrator": model, "workers": ["astra"]} for name, model in
                        (("fix-api", "café"), ("fix-cache", "café"), ("fix-cli", "astra"))}
        checked = {"fix-api", "fix-cache"}
        with patch.object(terminal, "utf8", return_value=False):
            folded, _, _ = self.panel(checked, width=40)
            lines, places, targets = self.panel(checked, True, width=40)
        self.assertTrue("".join(folded + lines).isascii())
        self.assertEqual(folded[-2:], ["  > Choose sessions  2 of 3 selected",
                                      "  1 of 2 sessions will change"])
        key = ("model", "café")
        self.assertEqual(session_rosters.members(targets, key), checked)
        row, first, last = next((i, lo, hi) for i, lo, hi, _, t in _spans(places) if t == ("only", key))
        self.assertEqual(lines[row][first - 1:last], r"Only caf\xe9")

    def test_removed_model_efforts(self):
        seat = {"orchestrator": "café", "workers": ["astra"]}
        self.records = {"fix-api": {**seat, "efforts": {"café": {"effort": "élevé"}, "astra": {"effort": "élevé"}}},
                        "fix-web": seat,
                        "fix-cli": {**seat, "orchestrator": "nova", "efforts": {"nova": {"effort": "élevé"}}}}
        for utf8, effort in ((False, r"\xe9lev\xe9"), (True, "élevé")):
            with patch.object(terminal, "utf8", return_value=utf8):
                lines, _, _ = self.panel(self.records, True, width=40)
            text = "\n".join(lines)
            self.assertEqual(text.isascii(), not utf8)
            self.assertTrue(all(terminal.cells(line) <= 40 for line in lines))
            self.assertIn(f"nova {effort} (1)", text)
            self.assertIn(f"effort: {effort}", text)
            self.assertIn(f"builds: Astra {effort}", text)
            self.assertIn(f"reviews: Astra {effort}", text)

    def test_ascii_labels_collide_after_escaping(self):
        self.labels.update(fable=r"Caf\xe9", astra="Café")
        with patch.object(terminal, "utf8", return_value=False):
            for expanded, arrow in ((False, ">"), (True, "v")):
                lines, _, _ = self.panel(self.fable, expanded)
                self.assertIn(f"  {arrow} Choose sessions  10 of 16 selected", lines)
        for model in ("fable", "astra"):
            self.assertIn(fr"Only Caf\xe9 [{model}]", "\n".join(lines))
        lines, _, _ = self.panel(self.fable)
        self.assertIn(r"10 of 16 selected · Caf\xe9 only", lines[-2])


if __name__ == "__main__":
    unittest.main()
