"""Live session selection for the apply panel across folding, refreshes, renames, and Enter."""

import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import apply_panel, config, session_rosters, terminal
from test_session_rosters import make_cfg, make_sessions


class ApplySessionSelection(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        raw, _ = make_sessions()
        self.records = {name: {**rec, "created": i} for i, (name, rec) in enumerate(raw.items(), 1)}
        self.labels = session_rosters.model_labels(self.cfg)
        self.fable = {"s01", "s02", "s03", "s04", "s05", "fable", "s07", "s08", "s09", "s10"}
        self.enterContext(patch.object(terminal, "colour_depth", return_value=0))
        self.enterContext(patch.object(terminal, "utf8", return_value=True))

    def panel(self, records, checked, expanded=True):
        return apply_panel.render(
            self.cfg, {"executor"}, records, checked, len(checked), expanded,
            labels=self.labels, width=100)

    def test_only_fable_untick_fold_reopen_rename_replace_refresh_and_enter(self):
        cfg_before = copy.deepcopy(self.cfg)
        records_before = copy.deepcopy(self.records)
        selection = apply_panel.SessionSelection()
        aliases = Mock(return_value={})
        with patch.object(config, "session_aliases", aliases):
            selection.refresh(self.records)
            self.assertEqual(aliases.call_count, 0)
            self.assertEqual(selection.checked, set(self.records))

            _, _, targets = self.panel(self.records, selection.checked, expanded=True)
            self.assertTrue(selection.mark(("only", ("model", "fable")), targets))
            self.assertEqual(selection.checked, self.fable)
            self.assertTrue(selection.mark(("session", "s02"), targets))
            want = self.fable - {"s02"}
            self.assertEqual(selection.checked, want)

            # Folding and reopening preserve exact choices; non-selection targets are ignored.
            folded, _, folded_targets = self.panel(self.records, selection.checked, expanded=False)
            self.assertFalse(selection.mark(("choose",), folded_targets))
            self.assertFalse(selection.mark(("role", "executor"), folded_targets))
            self.assertEqual(selection.checked, want)
            self.assertIn("9 of 16 selected", "\n".join(folded))
            reopened, _, _ = self.panel(self.records, selection.checked, expanded=True)
            text = "\n".join(reopened)
            self.assertIn("□ s02", text)
            self.assertIn("■ fable", text)
            self.assertIn("■ s01", text)
            self.assertIn("□ s11", text)

            # Rename unticked s02 -> s02-renamed and ticked s03 -> s03-renamed; replace unticked s11.
            refreshed = dict(self.records)
            refreshed["s02-renamed"] = refreshed.pop("s02")
            refreshed["s03-renamed"] = refreshed.pop("s03")
            refreshed["s11"] = {**self.records["s11"], "created": 999}
            aliases.reset_mock()
            aliases.return_value = {"s02": "s02-renamed", "s03": "s03-renamed"}
            here = selection.refresh(refreshed, here=("session", "s02"))
            self.assertEqual(here, ("session", "s02-renamed"))
            self.assertEqual(aliases.call_count, 1)
            expected_after_refresh = (want - {"s03"}) | {"s03-renamed", "s11"}
            self.assertEqual(selection.checked, expected_after_refresh)
            self.assertNotIn("s02-renamed", selection.checked)

            # Before Enter: rename ticked fable, replace ticked s04, add unseen new arrival s-new.
            live = dict(refreshed)
            live["fable-renamed"] = {**live.pop("fable"), "reviewers": ["crux"]}
            live["s04"] = {**live["s04"], "created": 1000}
            live["s-new"] = {"orchestrator": "fable", "workers": ["astra"], "created": 1001}
            aliases.reset_mock()
            aliases.return_value = {"s02": "s02-renamed", "s03": "s03-renamed", "fable": "fable-renamed"}
            chosen = selection.selected(live)
            self.assertEqual(aliases.call_count, 1)
            expected_names = ["s01", "s05", "fable-renamed", "s07", "s08", "s09", "s10", "s11", "s03-renamed"]
            self.assertEqual(chosen, [(name, live[name]) for name in expected_names])
            self.assertNotIn("s-new", dict(chosen))
            self.assertNotIn("s04", dict(chosen))
            self.assertNotIn("s02-renamed", dict(chosen))

        self.assertEqual(self.cfg, cfg_before)
        self.assertEqual(self.records, records_before)

    def test_stale_only_selects_displayed_members_including_fallback_and_model_named_seat(self):
        selection = apply_panel.SessionSelection(self.records)
        _, _, targets = self.panel(self.records, selection.checked, expanded=True)
        # s01 is a temporary fallback (back_to=astra) displayed under Fable, fable is named after a model,
        # corrupt-seat is under ("unreadable",), and real-odd is under ("model", "unreadable").
        self.assertEqual(session_rosters.members(targets, ("model", "fable")), self.fable)
        self.assertIn("s01", self.fable)
        self.assertIn("fable", self.fable)

        # Simulate stale click after s01 returns to back_to=astra and corrupt-seat is repaired to fable.
        updated = {**self.records,
                   "s01": {**self.records["s01"], "orchestrator": "astra"},
                   "corrupt-seat": {**self.records["corrupt-seat"], "orchestrator": "fable", "workers": ["bolt"]}}
        self.assertTrue(selection.mark(("only", ("model", "fable")), targets))
        self.assertEqual(selection.checked, self.fable)
        with patch.object(config, "session_aliases", side_effect=AssertionError("unexpected alias scan")):
            selection.refresh(updated)
        self.assertEqual(selection.checked, self.fable)
        self.assertNotIn("corrupt-seat", selection.checked)

        # Stale Only on the unreadable fallback picks only corrupt-seat, not real-odd.
        self.assertTrue(selection.mark(("only", ("unreadable",)), targets))
        self.assertEqual(selection.checked, {"corrupt-seat"})
        # Marking the session named "fable" toggles only that seat.
        self.assertTrue(selection.mark(("session", "fable"), targets))
        self.assertEqual(selection.checked, {"corrupt-seat", "fable"})

    def test_group_all_empty_selection_and_fallback_token(self):
        seats = {
            "alpha": {"orchestrator": "fable", "workers": ["astra"], "cwd": "/x/a", "session_title": "A"},
            "beta": {"orchestrator": "fable", "workers": ["astra"], "cwd": "/x/b", "session_title": "B"},
            "gamma": {"orchestrator": "astra", "workers": ["fable"], "created": 3},
        }
        selection = apply_panel.SessionSelection(seats)
        _, _, targets = self.panel(seats, selection.checked, expanded=True)

        # Group toggle: all ticked -> untick group; partial -> tick whole group.
        self.assertTrue(selection.mark(("group", ("model", "fable")), targets))
        self.assertEqual(selection.checked, {"gamma"})
        self.assertTrue(selection.mark(("session", "alpha"), targets))
        self.assertEqual(selection.checked, {"alpha", "gamma"})
        self.assertTrue(selection.mark(("group", ("model", "fable")), targets))
        self.assertEqual(selection.checked, {"alpha", "beta", "gamma"})

        # All toggle: all ticked -> empty selection.
        self.assertTrue(selection.mark(("all",), targets))
        self.assertEqual(selection.checked, set())
        self.assertEqual(selection.selected(), [])
        live_with_new = {**seats, "delta": {"orchestrator": "fable", "workers": ["astra"], "created": 4}}
        with patch.object(config, "session_aliases", side_effect=AssertionError("empty selection")):
            self.assertEqual(selection.selected(live_with_new), [])
        lines, _, _ = self.panel(seats, selection.checked, expanded=False)
        self.assertEqual([line.strip() for line in lines[-2:]],
                         ["▸ Choose sessions  None selected", "Choose sessions"])

        # Fallback (cwd, session_title) token: unticked alpha stays unticked renamed, replaced beta starts ticked.
        renamed = {
            "alpha-2": seats["alpha"],
            "beta": {**seats["beta"], "cwd": "/x/b-new"},
            "gamma": seats["gamma"],
        }
        aliases = Mock(return_value={"alpha": "alpha-2"})
        with patch.object(config, "session_aliases", aliases):
            selection.refresh(renamed)
            self.assertEqual(aliases.call_count, 1)
            self.assertEqual(selection.checked, {"beta"})
            # Replacement of ticked beta before Enter is excluded; empty live returns [].
            self.assertEqual(selection.selected({**renamed, "beta": {**renamed["beta"], "session_title": "B2"}}), [])
            self.assertEqual(selection.selected({}), [])

        # All toggle from partial ticks everything.
        _, _, targets2 = self.panel(renamed, selection.checked, expanded=True)
        self.assertTrue(selection.mark(("all",), targets2))
        self.assertEqual(selection.checked, set(renamed))


if __name__ == "__main__":
    unittest.main()
