"""`c` keeps every marked orchestrator, its running model, return target and fallbacks distinct. Offline."""

from pathlib import Path
import sys, time, unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import menu
from agentkit.role_choices import FIELD
from test_config_effort_words import ConfigBodyHelpers, with_token_notice
from test_config_matrix import DOWN, SPACE, UP, Screen


class MarkedCells(ConfigBodyHelpers):
    def draw(self, selected, width, utf8, scope=None, providers=None, moves=None):
        moves = [] if moves is None else moves
        page, rows, cells = super().draw(selected, width, utf8, scope, providers, moves)
        return page, rows, cells, {(n, num): g for _, (k, n, num), g, *_ in moves if k == "mark"}

    def test_every_marked_orchestrator_reads_marked_while_another_runs(self):
        record = {"orchestrator": "astra", "back_to": "opus", "workers": ["astra"],
                  FIELD: {"orchestrator": {"opus": ["high", "xhigh"], "fable": ["max"]}}}
        for width, utf8, page, rows, cells, marks in self.shapes(record):
            on, off, _, _, moved, _ = menu.ROLE_MARKS[not utf8]
            self.assertEqual(([marks[n, 0] for n in ("opus", "fable", "astra")], sum(marks[n, 0] == off for n in rows),
                              cells["opus", 3], cells["fable", 3].split(), cells["astra", 3].split()),
                             ([on, on, moved], len(rows) - 3, "high + xhigh", self.single("fable", "max", width, utf8),
                              self.single("astra", "xhigh", width, utf8)))
            self.assertEqual([self.has_note(page, n) for n in ("opus", "fable", "astra")], [False, False, True])
            self.assertTrue(self.has_note(page, "opus", "return") and self.has_note(page, "opus", "in pool"))
        alone = {k: v for k, v in record.items() if k != "back_to"}
        for scope, later, read, used in (("fix-api", {}, 4, True), (menu.NEW_SEATS, {}, 1, False),
                                         (menu.NEW_SEATS, {"orchestrator": ["astra"]}, 4, False)):
            for width, utf8, page, _, _, marks in self.shapes({**alone, "continue_with": later}, scope):
                self.assertEqual((marks["astra", 0], self.has_note(page, "astra"), self.has_note(page, "astra", "selected")),
                                 (menu.ROLE_MARKS[not utf8][read], used, scope == menu.NEW_SEATS), (scope, width))

    def test_a_pool_distinguishes_running_selected_fallback_and_return_target(self):
        pool = {FIELD: {"orchestrator": {"opus": ["xhigh"], "fable": ["high", "xhigh"]}}, "workers": ["opus"]}
        for scope, word in (("fix-api", "in use"), (menu.NEW_SEATS, "selected")):
            for picked, other in (("opus", "fable"), ("fable", "opus")):
                for width, utf8, page, _, _, marks in self.shapes({**pool, "orchestrator": picked}, scope):
                    on = menu.ROLE_MARKS[not utf8][0]
                    self.assertEqual((marks["opus", 0], marks["fable", 0], self.has_note(page, picked, word),
                                      self.has_note(page, other, word)), (on, on, True, False), (scope, picked, width, utf8))
        fb_only = {"orchestrator": "opus", "workers": ["opus"], "continue_with": {"orchestrator": ["fable"]},
                   FIELD: {"orchestrator": {"opus": ["xhigh"], "astra": ["xhigh"]}}}
        armed = {**pool, "orchestrator": "opus", "continue_with": {"orchestrator": ["fable"]}}
        for rec, in_pool, used, back in ((fb_only, False, False, None), (armed, True, False, None),
                                         ({**armed, "orchestrator": "fable", "back_to": "opus"}, True, True, "opus")):
            for width, utf8, page, _, cells, marks in self.shapes(rec, "fix-api"):
                on, _, _, _, fallback, _ = menu.ROLE_MARKS[not utf8]
                self.assertEqual((marks["opus", 0], marks["fable", 0], self.has_note(page, "fable", "in pool"),
                                  self.has_note(page, "fable")), (on, fallback, in_pool, used), (width, utf8))
                if in_pool:
                    self.assertEqual(cells["fable", 3], "high + xhigh", (width, utf8))
                if back:
                    self.assertEqual((marks[back, 0], self.has_note(page, back, "return"),
                                      self.has_note(page, back, "in pool")), (on, True, True))
        for scope, choices, back, mark_idx, used in (
                ("fix-api", {"opus": ["xhigh"], "fable": ["high", "xhigh"]}, None, 0, True),
                ("fix-api", {"fable": ["high", "xhigh"]}, None, 0, False),
                (menu.NEW_SEATS, {"fable": ["high", "xhigh"]}, None, 0, False),
                ("fix-api", {"opus": ["xhigh"], "astra": ["xhigh"]}, None, 4, True),
                ("fix-api", {"astra": ["xhigh"]}, "astra", 4, True), ("fix-api", {}, "astra", 4, True)):
            for fb in (False, True):
                rec = {"orchestrator": "fable", "workers": ["opus"], "continue_with": {"orchestrator": ["fable"] if fb else []},
                       **({FIELD: {"orchestrator": choices}} if choices else {}), **({"back_to": back} if back else {})}
                for width, utf8, page, _, cells, marks in self.shapes(rec, scope):
                    self.assertEqual((marks["fable", 0], self.has_note(page, "fable", "fallback"), self.has_note(page, "fable")),
                                     (menu.ROLE_MARKS[not utf8][mark_idx], fb, used), (scope, choices, width))
                    if "fable" in choices:
                        self.assertEqual(cells["fable", 3], "high + xhigh", (width, utf8))
        # Four Astra return combinations at the same xhigh effort stay distinct, spent too.
        reset = time.time() + 2 * 86400
        spent = {"openai": {"meters": [
            {"name": "weekly", "used": 100, "window_secs": 604800, "resets_at": reset}]}}
        when = menu.back_at(reset)
        for providers in (None, spent):
            seen = {}
            for in_pool, is_fb in ((False, False), (True, False), (False, True), (True, True)):
                rec = {"orchestrator": "fable", "back_to": "astra", "workers": ["opus"],
                       "continue_with": {"orchestrator": ["fable", *(["astra"] if is_fb else [])]},
                       FIELD: {"orchestrator": {"opus": ["xhigh"], "fable": ["high", "xhigh"],
                                                **({"astra": ["xhigh"]} if in_pool else {})}}}
                for width, utf8, page, rows, cells, marks in self.shapes(rec, "fix-api", providers):
                    on, _, _, _, fallback, _ = menu.ROLE_MARKS[not utf8]
                    if not utf8:
                        for line in rows["astra"] + rows["fable"]:
                            self.assertTrue(line.isascii(), line)
                    self.assertEqual((marks["opus", 0], marks["fable", 0], marks["astra", 0], cells["fable", 3],
                                      cells["astra", 3].split()), (on, fallback, on, "high + xhigh",
                                                                   self.single("astra", "xhigh", width, utf8)))
                    self.assertEqual((self.has_note(page, "fable"), self.has_note(page, "fable", "in pool"),
                                      self.has_note(page, "astra", "return"), self.has_note(page, "astra", "in pool"),
                                      self.has_note(page, "astra", "fallback")), (True, True, True, in_pool, is_fb))
                    self.assertEqual((self.has_note(page, "astra", "out of usage"),
                                      self.has_note(page, "astra", f"back {when}")), (bool(providers), bool(providers)))
                    seen.setdefault((width, utf8), set()).add(tuple(rows["astra"]))
            self.assertTrue(all(len(v) == 4 for v in seen.values()), seen)
        legacy = {"orchestrator": "fable", "back_to": "astra", "workers": ["opus"]}
        saved = {**legacy, "continue_with": {"orchestrator": ["fable"]}}
        for record in (saved, legacy):
            for _, utf8, page, _, _, marks in self.shapes(record, "fix-api"):
                self.assertEqual((marks["fable", 0], self.has_note(page, "fable"),
                                  self.has_note(page, "fable", "fallback")),
                                 (menu.ROLE_MARKS[not utf8][4], True, record == saved))
        for providers in (None, spent):
            for width, utf8, page, _, _, marks in self.shapes(saved, "fix-api", providers):
                self.assertEqual((marks["astra", 0], any(self.has_note(page, "astra", w) for w in ("return", "in pool", "fallback")),
                                  self.has_note(page, "astra", "out of usage"), self.has_note(page, "astra", f"back {when}")),
                                 (menu.ROLE_MARKS[not utf8][0], False, bool(providers), bool(providers)))

    def test_short_pane_keeps_in_use_on_running_row_and_wraps_in_pool(self):
        pool = {"opus": ["xhigh"], "fable": ["high", "xhigh"]}
        child = with_token_notice(orchestrator="fable", back_to="astra",
                                  continue_with={"orchestrator": ["fable"]},
                                  role_choices={"orchestrator": pool})
        screen = Screen(self, workers=["opus"], child=child, cols=70, rows=10)
        shown = screen.frame()
        row_num, fable = next((n, ln) for n, ln in enumerate(shown, 1) if "Fable 5.1" in ln)
        self.assertTrue(any("worker token expires" in ln for ln in shown)
                        and "▒" in fable and "high + xhigh" in fable and "in use" in fable, shown)
        col, wrapped = fable.index("high + xhigh") + 1, screen.through(DOWN)
        self.assertIsNone(wrapped.lit)
        self.assertTrue(any("in pool" in ln and "in use" in ln for ln in wrapped), wrapped)
        screen.through(SPACE + UP + f"\x1b[<0;{col};{row_num}M\x1b[<0;{col};{row_num}m".encode())
        screen.leave()
        self.assertEqual(screen.record()["efforts"]["fable"]["effort"], "max")
        screen = Screen(self, workers=["opus"], child=child, cols=70, rows=11)
        together = screen.frame()
        screen.leave()
        self.assertTrue(any("in pool" in ln for ln in together), together)
        self.assertEqual(" ".join(together).count("in use"), 1, together)


if __name__ == "__main__":
    unittest.main(verbosity=2)
