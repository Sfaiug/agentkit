"""A review cell is marked on `c` and `Tab` on `n` whatever its harness says it loads of a checkout.
Where the manifest's `workspace` entry is malformed it draws dim `—` (ASCII `-`) and is skipped,
unless legacy-marked. Offline."""

import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from agentkit import config, menu, orch, staffing, terminal, usage, watch
from fixtures.sandbox import Sandbox
from test_hover import DOWN, ESC, RIGHT, at, highlighted, marked, move, run, texts

UP, LEFT, SPACE, CONTINUE = b"\x1b[A", b"\x1b[D", b" ", b"w"
MANIFEST = config.manifest      # as it reads the files: setUp answers for it


def click(col, row):
    return f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode()


def lit_col(grid, row):
    return next((col for col, cell in enumerate(grid.get(row, []), 1) if cell.lit), None)


def column_bounds(places, model):
    return {cell[2]: cell[:2] for row, cells in places.values()
            if row == ("model", model) for cell in cells}


class BarredReviewerOnC(Sandbox):
    def setUp(self):
        super().setUp()
        self.manifests = {
            "anvil": {"name": "Anvil Studio", "instructions": {}},
            "beacon": {"name": "Beacon CLI", "instructions": {"workspace": "AGENTS.md"}},
            "cobalt": {"name": "Cobalt Runner", "instructions": {}},
        }
        self.cfg = {
            "defaults": {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["alpha"]},
            "models": {
                "alpha": {"harness": "anvil", "provider": "acme", "model": "acme-alpha-1",
                          "label": "Alpha One", "effort": "high"},
                "beta": {"harness": "beacon", "provider": "bravo", "model": "bravo-beta-2",
                         "label": "Beta Two", "effort": "high"},
                "gamma": {"harness": "cobalt", "provider": "charlie", "model": "charlie-gamma-3",
                          "label": "Gamma Three", "effort": "high"},
            },
            "providers": {name: {"kind": "subscription"} for name in ("acme", "bravo", "charlie")},
        }
        self.stack.enter_context(patch.object(
            config, "manifest", side_effect=lambda h, *a, **kw: self.manifests.get(h, {})))
        self.stack.enter_context(patch.object(config, "harness_present", return_value=True))
        self.stack.enter_context(patch.object(menu, "config_meters", return_value=([], {})))
        self.stack.enter_context(patch.object(menu.update, "agentkit_version", return_value="test"))
        self.stack.enter_context(patch.object(menu.handback, "redress_seat"))
        self.stack.enter_context(patch.object(menu, "blink"))
        # `run` counts one frame a key on any host: a save lands at once, where a slow one draws
        # `saving` and lets the next key go (menu._saving), and no second's redraw comes between
        self.stack.enter_context(patch.object(menu, "_saving", lambda work, _doing: work()))
        self.stack.enter_context(patch.object(menu, "STIR", None))
        config.save(self.cfg)

    def _screen(self, selected, born=False, session="fix-api", cfg=None):
        cfg = self.cfg if cfg is None else cfg
        if born:
            born_row = {"cfg": cfg, "selected": selected, "providers": {}}
            return lambda: menu.born_models(born_row, None)
        return lambda: menu.config_matrix(cfg, None, "test", session, selected, {})

    def test_a_harness_naming_what_it_loads_is_marked_and_drawn(self):
        self.manifests["beacon"]["instructions"] = {"workspace": ["AGENTS.md"]}
        alone = {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": []}
        for born, session in ((True, None), (False, None), (False, "fix-api")):
            def screen(selected):
                config.save(self.cfg, defaults=copy.deepcopy(alone))
                config.save_session(self.cfg, "fix-api", "alpha", ["alpha"], {"reviewers": []})
                return self._screen(selected, born, session, config.load())
            _, screens = run(screen(copy.deepcopy(alone)), DOWN + RIGHT * 2, ESC)
            row = at(screens[-1], "Beta Two")[1]
            spot = click(lit_col(screens[-1], row), row)
            # `w` is no key of `n`'s
            for key, mark in ((SPACE, "■"), (spot, "■"), *(() if born else ((CONTINUE, "▒"),))):
                with self.subTest(born=born, session=session, key=key):
                    selected = copy.deepcopy(alone)
                    _, screens = run(screen(selected), DOWN + RIGHT * 2 if key != spot else DOWN,
                                     key, ESC)
                    self.assertIn(mark, texts(screens[-1])[row - 1].split()[-3:])
                    marks = (selected if born else config.load_session(self.cfg, session)
                             if session else config.load()["defaults"])
                    if mark == "▒":
                        marks = marks["continue_with"]
                    self.assertEqual(marks["reviewers"], ["beta"])
                    self.assertEqual(staffing.pick_models(
                        self.cfg, usage.Readings({}), None, None, lambda _: None,
                        workers=["alpha"], reviewers=marks["reviewers"]), ("alpha", "beta"))

    def test_unmarked_barred_reviewer_renders_dim_dash_on_c_and_n_normal_and_40col_folded(self):
        selected = {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["alpha"],
                    "efforts": {"alpha": {"exec_effort": "max"}}}
        folded_selected = {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["alpha"]}
        folded_cfg = copy.deepcopy(self.cfg)
        for entry in folded_cfg["models"].values():
            entry["effort"] = "very-high"
        for rows in (menu.CONFIG_ROWS, ()):
            for utf8, glyph, open_mark in ((True, "—", "□"), (False, "-", ".")):
                for width, cfg, chosen, expect_fold in (
                        (80, self.cfg, selected, False),
                        (40, folded_cfg, folded_selected, True)):
                    moves = []
                    with self.subTest(rows=bool(rows), utf8=utf8, width=width), \
                            patch.object(terminal, "utf8", return_value=utf8), \
                            patch.object(terminal, "layout_width", return_value=width), \
                            patch.object(terminal, "colour_depth", return_value=24):
                        lines, places = menu.config_body(cfg, selected=chosen, moves=moves, rows=rows)
                        self.assertTrue(all(terminal.cells(line) <= width for line in lines))
                        beta_lines = [n for n, (row, _) in places.items() if row == ("model", "beta")]
                        self.assertEqual(len(beta_lines) > 1, expect_fold)
                        # Unbarred alpha keeps col 2 even when per-seat efforts omit "effort".
                        self.assertIn(2, column_bounds(places, "alpha"))
                        self.assertNotIn(2, column_bounds(places, "beta"))
                        self.assertNotIn(("mark", "beta", 2), [key for _, key, *_ in moves])
                        review_line = lines[beta_lines[-1]]
                        self.assertIn(terminal.styled(f" {glyph} ", "dim"), review_line)
                        plain = terminal.plain(review_line, True)
                        self.assertIn(glyph, plain)
                        if expect_fold:
                            self.assertNotIn(open_mark, plain)
                            self.assertEqual(places[beta_lines[-1]][1], [])
                        else:
                            self.assertEqual(plain.split()[-1], glyph)

    def test_arrows_clicks_and_hover_skip_barred_review_cell(self):
        selected = {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["alpha"]}
        config.save_session(self.cfg, "fix-api", "alpha", ["alpha"], {"reviewers": ["alpha"]})
        for born in (False, True):
            with self.subTest(born=born):
                picked = copy.deepcopy(selected)
                _, screens = run(self._screen(picked, born), DOWN, RIGHT, RIGHT, LEFT, ESC)
                beta_row = at(screens[1], "Beta Two")[1]
                orch_col = lit_col(screens[1], beta_row)
                builds_col = lit_col(screens[2], beta_row)
                self.assertGreater(builds_col, orch_col)
                self.assertEqual(lit_col(screens[3], beta_row), builds_col)  # RIGHT skips `—`
                self.assertEqual(lit_col(screens[4], beta_row), orch_col)
                line = texts(screens[1])[beta_row - 1]
                dash_col = line.index("—") + 1
                before = copy.deepcopy(picked)
                _, hover_screens = run(self._screen(picked, born),
                                       move(dash_col, beta_row), click(dash_col, beta_row), ESC)
                self.assertEqual((highlighted(hover_screens[1]), marked(hover_screens[1], "lit")), ([], {}))
                self.assertEqual(picked, before)
                self.assertFalse(any("cannot review" in row for row in texts(hover_screens[-1])))
        self.assertEqual(config.load_session(self.cfg, "fix-api")["reviewers"], ["alpha"])

    def test_vertical_moves_from_reviews_onto_barred_row_land_on_builds_on_c_and_n(self):
        for born in (False, True):
            for workers in (["alpha"], ["alpha", "beta"]):
                with self.subTest(born=born, beta_builds="beta" in workers):
                    selected = {"orchestrator": "alpha", "workers": list(workers), "reviewers": ["alpha"]}
                    config.save_session(self.cfg, "fix-api", "alpha", workers, {"reviewers": ["alpha"]})
                    with patch.object(terminal, "layout_width", return_value=100):
                        _, places = menu.config_body(self.cfg, selected=selected,
                                                     rows=() if born else menu.CONFIG_ROWS)
                    builds_span = column_bounds(places, "beta")[1]
                    # On alpha (col 0,3,1,4,2,5): 4 RIGHTs reach reviews (col 2); DOWN onto beta.
                    _, down_screens = run(self._screen(copy.deepcopy(selected), born),
                                          RIGHT * 4, DOWN, ESC)
                    beta_row = at(down_screens[-1], "Beta Two")[1]
                    self.assertIn("Beta Two", highlighted(down_screens[-1])[0])
                    self.assertTrue(builds_span[0] <= lit_col(down_screens[-1], beta_row) <= builds_span[1])
                    # From gamma (col 0,1,2): 2 RIGHTs reach reviews (col 2); UP onto beta.
                    _, up_screens = run(self._screen(copy.deepcopy(selected), born),
                                        DOWN * 2 + RIGHT * 2, UP, ESC)
                    beta_row = at(up_screens[-1], "Beta Two")[1]
                    self.assertIn("Beta Two", highlighted(up_screens[-1])[0])
                    self.assertTrue(builds_span[0] <= lit_col(up_screens[-1], beta_row) <= builds_span[1])

    def test_legacy_barred_reviewer_in_main_or_continue_with_clears_to_dash(self):
        cases = (
            ("main", {"reviewers": ["alpha", "beta"]}, "■", SPACE,
             lambda rec: rec["reviewers"] == ["alpha"]),
            ("continue_with", {"reviewers": ["alpha"], "continue_with": {"reviewers": ["beta"]}},
             "▒", CONTINUE, lambda rec: rec["continue_with"]["reviewers"] == []),
        )
        for kind, extra, mark, clear_key, cleared in cases:
            with self.subTest(kind=kind):
                selected = {"orchestrator": "alpha", "workers": ["alpha"], **copy.deepcopy(extra)}
                config.save_session(self.cfg, "fix-api", "alpha", ["alpha"], copy.deepcopy(extra))
                self.assertIn(2, menu.config_columns(self.cfg, selected, "beta"))
                self.assertIn(5, menu.config_columns(self.cfg, selected, "beta"))
                _, screens = run(self._screen(selected), DOWN + RIGHT * 2, clear_key, RIGHT, ESC)
                beta_row = at(screens[-3], "Beta Two")[1]
                self.assertEqual(marked(screens[-3], "lit"), {beta_row: mark})
                after = texts(screens[-2])[beta_row - 1]
                self.assertEqual(after.split()[-1], "—")
                self.assertNotIn(mark, after)
                # After clearing, cursor stepped onto builds (col 1) and RIGHT stays there.
                self.assertEqual(marked(screens[-2], "lit"), {beta_row: "□"})
                self.assertEqual(lit_col(screens[-1], beta_row), lit_col(screens[-2], beta_row))
                self.assertTrue(cleared(config.load_session(self.cfg, "fix-api")))

    def test_malformed_manifest_draws_dash_without_crashing(self):
        selected = {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["alpha"]}
        for bad in ({"workspace": True}, {"workspace": [True]}, {"workspace": [""]}, True):
            self.manifests["beacon"] = {"name": "Beacon CLI", "instructions": bad}
            for utf8, glyph in ((True, "—"), (False, "-")):
                with self.subTest(bad=bad, utf8=utf8), patch.object(terminal, "utf8", return_value=utf8), \
                        patch.object(terminal, "layout_width", return_value=80):
                    self.assertEqual(menu.config_columns(self.cfg, selected, "beta"), (0, 1))
                    lines, places = menu.config_body(self.cfg, selected=selected)
                    beta_line = next(n for n, (row, _) in places.items() if row == ("model", "beta"))
                    self.assertEqual(terminal.plain(lines[beta_line], True).split()[-1], glyph)
                    self.assertNotIn(2, column_bounds(places, "beta"))
                    self.assertIn(2, column_bounds(places, "alpha"))
            # A mark made on a frame drawn before the manifest changed is refused as the draw is:
            # Space on c and n (role_mark) and `w` alike, nothing saved and nothing raised.
            with self.subTest(bad=bad, mark=True):
                saved = config.load()["defaults"]
                self.assertTrue(menu.continue_mark(self.cfg, None, selected, "beta", 2, {}))
                self.assertEqual(orch.role_mark(self.cfg, selected, "beta", 2, {})[0], selected)
                self.assertEqual(config.load()["defaults"], saved)
        _, screens = run(self._screen(copy.deepcopy(selected), born=True), ESC)
        beta_row = at(screens[0], "Beta Two")[1]
        self.assertEqual(texts(screens[0])[beta_row - 1].split()[-1], "—")

    def test_a_manifest_that_will_not_parse_draws_dash_and_every_name(self):
        adapters = config.STATE / "adapters"
        adapters.mkdir(parents=True)
        (adapters / "anvil.toml").write_text('family = "Acme"\n')
        (adapters / "beacon.toml").write_text("[instructions]\nworkspace = [\n")
        del self.cfg["models"]["alpha"]["label"]      # named off its id, less its family word
        config.save(self.cfg)
        selected = {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["alpha"]}
        with patch.dict("os.environ", {config.ADAPTER_DIR_ENV: str(adapters)}), \
                patch.object(config, "manifest", MANIFEST):
            for born in (False, True):
                with self.subTest(born=born):
                    _, screens = run(self._screen(copy.deepcopy(selected), born), ESC)
                    lines = texts(screens[0])
                    self.assertEqual(lines[at(screens[0], "Beta Two")[1] - 1].split()[-1], "—")
                    self.assertTrue(any(line.split()[1:3] == ["Alpha", "1"] for line in lines), lines)
            # Only what a screen shows reads past it: a reviewer's lab and the tick still refuse.
            self.assertRaises(config.Error, config.families)
            self.assertRaises(config.Error, watch.poll_worker_token, {})

    def test_manifest_update_mid_frame_never_leaves_keyboard_on_unavailable_dash(self):
        selected = {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["alpha"]}
        self.manifests["beacon"] = {"name": "Beacon CLI", "instructions": {}}
        seen, hold = [], menu.held_over
        def flip_mid_frame(*args):
            if len(seen) == 1:
                self.manifests["beacon"] = {"name": "Beacon CLI", "instructions": {"workspace": "AGENTS.md"}}
            return hold(*args)
        def fake_key(_title, lines, places, _rows, here, top, *_a, keyed, **_kw):
            beta = ("model", "beta")
            line, cells = next((n, c) for n, (row, c) in places.items() if row == beta)
            seen.append((terminal.plain(lines[line], True).split()[-2:], keyed,
                         [c[2] for c in cells]))
            return (None, beta, 2, top) if len(seen) == 1 else (None, here, None, top) if len(seen) == 2 else ("back", here, None, top)
        with patch.object(terminal, "layout_width", return_value=80), \
                patch.object(terminal, "utf8", return_value=True), \
                patch.object(terminal, "colour_depth", return_value=0), \
                patch.object(menu, "held_over", flip_mid_frame), \
                patch.object(menu, "matrix_key", fake_key):
            self._screen(copy.deepcopy(selected), born=True)()
        # Frame 2 keeps the same snapshot as its keyboard columns; frame 3 switches both to `—` + builds.
        self.assertEqual(seen[1], (["□", "[□]"], 3, [0, 1, 2]))
        self.assertEqual(seen[2], (["[□]", "—"], 2, [0, 1]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
