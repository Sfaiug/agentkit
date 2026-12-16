"""Narrow config grids fold roles before cutting loses a model name or collapses distinct names. Offline."""

import copy
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import unicodedata
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from agentkit import config, menu, terminal
from fixtures.sandbox import Sandbox
from test_config_matrix import Screen


def cell_slice(line, first, last):
    """Text occupying 1-based terminal display columns `first`..`last` on `line`."""
    plain = terminal.plain(line, True)
    col, out = 1, []
    for ch in plain:
        w = terminal.cells(ch)
        if w:
            if first <= col <= last:
                out.append(ch)
            col += w
        elif out:
            out.append(ch)
    return "".join(out)


def check_click_cells(case, lines, places, utf8, efforts, bare=False):
    """Every recorded click target sits on its expected mark or effort text."""
    marks = set("●○■□▒" if utf8 else "*.x.%")
    for line, (_, cells) in places.items():
        for first, last, number in cells:
            text = cell_slice(lines[line], first, last).strip()
            if number >= 3:
                case.assertIn(text.split()[-1], efforts, (line, first, last, lines[line]))
            else:
                case.assertFalse(bare)
                case.assertIn(text, marks, (line, first, last, lines[line]))


def model_lines(lines, places, name):
    return [terminal.plain(lines[n], True) for n, (row, _) in places.items()
            if row == ("model", name)]


def model_cols(places, name):
    return [cell[2] for row, cells in places.values() if row == ("model", name) for cell in cells]


SINGLE_OPUS_TOML = """
[defaults]
orchestrator = "opus"
workers = ["opus"]

[models.opus]
harness = "claude"
model = "claude-opus-5-5"
effort = "xhigh"
exec_effort = "experimental"
provider = "anthropic"

[providers.anthropic]
mode = "subscription"
"""


class ConfigLabelFolding(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(config, "harness_present", return_value=True))

    def _draw(self, cfg, selected, width, utf8, rows=()):
        with patch.object(terminal, "layout_width", return_value=width), \
                patch.object(terminal, "utf8", return_value=utf8):
            lines, places = menu.config_body(cfg, selected=selected, rows=rows)
        self.assertTrue(all(terminal.cells(line) <= width for line in lines), (width, utf8, lines))
        return lines, places

    def test_single_model_ellipsis_cut_folds_in_both_terminal_modes(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["models"] = {"opus": dict(cfg["models"]["opus"], exec_effort="experimental")}
        config.save(cfg, {"orchestrator": "opus", "workers": ["opus"]})
        loaded = config.load()
        efforts = {*menu.EFFORT_RANK, "experimental"}
        for utf8 in (True, False):
            with self.subTest(utf8=utf8):
                lines, places = self._draw(loaded, loaded["defaults"], 40, utf8)
                shown = model_lines(lines, places, "opus")
                self.assertEqual(len(shown), 4, shown)
                self.assertEqual(shown[0].strip(), "Opus 5.5")
                self.assertEqual([part.split()[0] for part in shown[1:]],
                                 ["orch", "builds", "reviews"])
                self.assertIn("experimental", shown[2])
                self.assertEqual(model_cols(places, "opus"), [3, 1, 4, 2, 5])
                check_click_cells(self, lines, places, utf8, efforts)

    def test_real_page_folds_at_40_columns_in_utf8_and_ascii(self):
        modes = (
            ("utf8", {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}, "●"),
            ("ascii", {"LANG": "C", "LC_ALL": "C"}, "*"),
        )
        for name, env, orch_mark in modes:
            with self.subTest(mode=name):
                screen = Screen(self, text=SINGLE_OPUS_TOML, session=None,
                                rows=24, cols=40, env=env)
                lines = screen.frame()
                self.assertTrue(all(terminal.cells(line) <= 40 for line in lines), lines)
                opus_at = next(i for i, line in enumerate(lines) if "Opus 5.5" in line)
                role_lines = lines[opus_at + 1:opus_at + 4]
                self.assertEqual([line.split()[0] for line in role_lines],
                                 ["orch", "builds", "reviews"])
                self.assertIn(orch_mark, role_lines[0])
                self.assertIn("experimental", role_lines[1])
                # Clicking the folded effort word steps it and saves; shorter effort then fits inline.
                builds_row = opus_at + 3          # 1-based terminal row
                col = role_lines[1].index("experimental") + 1
                after = screen.click(col, builds_row,
                                     lambda shown: any("Opus 5.5" in line and "low" in line
                                                       for line in shown))
                self.assertTrue(all(terminal.cells(line) <= 40 for line in after), after)
                self.assertEqual(screen.saved()["models"]["opus"]["exec_effort"], "low")
                screen.leave()
        # Non-interactive / dry-run `show_config` at 40 columns in both UTF-8 and ASCII modes.
        cfg = copy.deepcopy(self.cfg)
        cfg["models"] = {"opus": dict(cfg["models"]["opus"], exec_effort="experimental")}
        config.save(cfg, {"orchestrator": "opus", "workers": ["opus"]})
        for utf8 in (True, False):
            buf = io.StringIO()
            with self.subTest(dry_run=True, utf8=utf8), \
                    patch.object(terminal, "layout_width", return_value=40), \
                    patch.object(terminal, "utf8", return_value=utf8), \
                    patch.object(menu, "config_meters", return_value=([], {})), \
                    patch.object(menu.update, "agentkit_version", return_value="test"), \
                    redirect_stdout(buf):
                menu.show_config(dry_run=True)
            drawn = [terminal.plain(line, True).rstrip() for line in buf.getvalue().splitlines()]
            self.assertTrue(all(terminal.cells(line) <= 40 for line in drawn), drawn)
            opus_at = next(i for i, line in enumerate(drawn) if "Opus 5.5" in line)
            self.assertEqual([line.split()[0] for line in drawn[opus_at + 1:opus_at + 4]],
                             ["orch", "builds", "reviews"])

    def test_two_fable_versions_sharing_cut_prefix_fold_while_aliases_stay_inline(self):
        cfg = copy.deepcopy(self.cfg)
        fable = dict(cfg["models"]["fable"], effort="xhigh")
        cfg["models"] = {
            "fable51": dict(fable, model="claude-fable-5-1"),
            "fable52": dict(fable, model="claude-fable-5-2"),
        }
        selected = {"orchestrator": "fable51", "workers": ["fable51"], "reviewers": ["fable52"]}
        for utf8 in (True, False):
            with self.subTest(utf8=utf8, width=40):
                lines, places = self._draw(cfg, selected, 40, utf8)
                for key, full in (("fable51", "Fable 5.1"), ("fable52", "Fable 5.2")):
                    shown = model_lines(lines, places, key)
                    self.assertEqual(len(shown), 4, shown)
                    self.assertEqual(shown[0].strip(), full)
                    self.assertEqual([part.split()[0] for part in shown[1:]],
                                     ["orch", "builds", "reviews"])
                check_click_cells(self, lines, places, utf8, set(menu.EFFORT_RANK))
            with self.subTest(utf8=utf8, width=41):
                lines, places = self._draw(cfg, selected, 41, utf8)
                self.assertEqual(lines[0].split(), ["orch", "builds", "reviews"])
                self.assertEqual(len(model_lines(lines, places, "fable51")), 1)
                self.assertEqual(len(model_lines(lines, places, "fable52")), 1)
        # Identical uncut aliases are not formerly distinct, so cutting to `Fable…` stays inline.
        alias_cfg = copy.deepcopy(cfg)
        alias_cfg["models"]["fable52"] = dict(alias_cfg["models"]["fable51"])
        for utf8 in (True, False):
            lines, places = self._draw(alias_cfg, selected, 40, utf8)
            self.assertEqual(lines[0].split(), ["orch", "builds", "reviews"])
            self.assertEqual(len(model_lines(lines, places, "fable51")), 1)
            self.assertEqual(len(model_lines(lines, places, "fable52")), 1)
        # Canonically equivalent NFC/NFD spellings follow the same distinctness rule.
        for labels, ids, expect in (
                (("Café Nova 5.1", "Cafe\u0301 Nova 5.2"), ("acme-cafe-5-1", "acme-cafe-5-2"), 4),
                (("Agent Café 5.1", "Agent Cafe\u0301 5.1"), ("acme-cafe-5-1", "acme-cafe-5-1"), 1)):
            uni_cfg = copy.deepcopy(cfg)
            uni_cfg["models"] = {
                key: dict(fable, model=mid, label=lbl)
                for key, mid, lbl in zip(("fable51", "fable52"), ids, labels)
            }
            for utf8 in (True, False):
                with self.subTest(labels=labels, utf8=utf8):
                    lines, places = self._draw(uni_cfg, selected, 40, utf8)
                    self.assertEqual(len(model_lines(lines, places, "fable51")), expect)
                    self.assertEqual(len(model_lines(lines, places, "fable52")), expect)
        # An NFD alias cutting to a different prefix must not mask a collision between distinct versions.
        ko_cfg = copy.deepcopy(cfg)
        ko_cfg["models"] = {
            "fable51": dict(fable, model="acme-ko-5-1", label="한국어 5.1"),
            "alias": dict(fable, model="acme-ko-5-1", label=unicodedata.normalize("NFD", "한국어 5.1")),
            "fable52": dict(fable, model="acme-ko-5-2", label="한국어 5.2"),
        }
        for utf8 in (True, False):
            with self.subTest(korean_alias=True, utf8=utf8):
                lines, places = self._draw(ko_cfg, selected, 40, utf8)
                for key in ("fable51", "alias", "fable52"):
                    self.assertEqual(len(model_lines(lines, places, key)), 4)

    def test_wide_initial_glyph_folds_at_2_cells_and_fits_inline_at_3_cells(self):
        cfg = copy.deepcopy(self.cfg)
        # Roles need 6 + (3+5) + (3+11) + (3+5) = 36 cells -> 2 cells left at 40, 3 at 41.
        cfg["models"] = {
            "han": {**cfg["models"]["opus"], "model": "claude-han-1",
                    "label": "漢Alpha", "effort": "xhigh", "exec_effort": "extra-high!"}
        }
        selected = {"orchestrator": "han", "workers": ["han"], "reviewers": ["han"]}
        efforts = {*menu.EFFORT_RANK, "extra-high!"}
        for utf8 in (True, False):
            with self.subTest(utf8=utf8, width=40):
                lines, places = self._draw(cfg, selected, 40, utf8)
                shown = model_lines(lines, places, "han")
                self.assertEqual(len(shown), 4, shown)
                self.assertEqual(shown[0].strip(), "漢Alpha")
                self.assertEqual([part.split()[0] for part in shown[1:]],
                                 ["orch", "builds", "reviews"])
                check_click_cells(self, lines, places, utf8, efforts)
            with self.subTest(utf8=utf8, width=41):
                lines, places = self._draw(cfg, selected, 41, utf8)
                self.assertEqual(lines[0].split(), ["orch", "builds", "reviews"])
                shown = model_lines(lines, places, "han")
                self.assertEqual(len(shown), 1, shown)
                self.assertTrue(shown[0].lstrip().startswith("漢…"), shown)
                self.assertEqual(model_cols(places, "han"), [3, 1, 4, 2, 5])
                check_click_cells(self, lines, places, utf8, efforts)

    def test_identifiable_cut_stays_inline_and_bare_grid_behaves_consistently(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["models"] = {k: dict(cfg["models"][k], effort="xhigh") for k in ("fable", "opus")}
        selected = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["fable"]}
        for utf8 in (True, False):
            for width, fable_cut in ((40, "Fable…"), (34, "F…")):
                with self.subTest(utf8=utf8, width=width):
                    lines, places = self._draw(cfg, selected, width, utf8)
                    self.assertEqual(lines[0].split(), ["orch", "builds", "reviews"])
                    self.assertEqual(len(model_lines(lines, places, "fable")), 1)
                    self.assertIn(fable_cut, model_lines(lines, places, "fable")[0])
                    check_click_cells(self, lines, places, utf8, set(menu.EFFORT_RANK))
        # Bare grid (selected=None): keeps effort-only [3, 4, 5] cells inline and folded.
        bare_cfg = copy.deepcopy(self.cfg)
        bare_cfg["models"] = {"opus": dict(bare_cfg["models"]["opus"], exec_effort="experimental")}
        efforts = {*menu.EFFORT_RANK, "experimental"}
        for utf8 in (True, False):
            # Roles need 6 + 5 + 12 + 7 = 30 cells -> 1 cell at 33 (fold), 2 cells at 34 (inline).
            lines, places = self._draw(bare_cfg, None, 33, utf8)
            shown = model_lines(lines, places, "opus")
            self.assertEqual(len(shown), 4, shown)
            self.assertEqual(shown[0].strip(), "Opus 5.5")
            self.assertEqual(model_cols(places, "opus"), [3, 4, 5])
            check_click_cells(self, lines, places, utf8, efforts, bare=True)

            lines, places = self._draw(bare_cfg, None, 34, utf8)
            self.assertEqual(lines[0].split(), ["orch", "builds", "reviews"])
            shown = model_lines(lines, places, "opus")
            self.assertEqual(len(shown), 1, shown)
            self.assertTrue(shown[0].lstrip().startswith("O…"), shown)
            self.assertEqual(model_cols(places, "opus"), [3, 4, 5])
            check_click_cells(self, lines, places, utf8, efforts, bare=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
