"""Role refusals name the stuck model and exact reason, fit 40x12 phones, and refuse adding
reviewers whose manifest has a malformed workspace entry, and no others. Offline."""

import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, menu, orch, staffing, terminal, usage
from fixtures.sandbox import Sandbox


def make_cfg(extra_barred=0, long_names=False):
    manifests = {
        "anvil": {"name": "Anvil Studio", "instructions": {}},
        "beacon": {"name": ("Beacon " + "Extremely Long Harness " * 3).strip() if long_names else "Beacon CLI",
                   "instructions": {"workspace": "AGENTS.md"}},
        "cobalt": {"name": "Cobalt Runner", "instructions": {}},
    }
    models = {
        "alpha": {"harness": "anvil", "provider": "acme", "model": "acme-alpha-1", "label": "Alpha One", "effort": "high"},
        "beta": {"harness": "beacon", "provider": "bravo", "model": "bravo-beta-2",
                 "label": ("Beta " + "Very Long Model Name " * 3).strip() if long_names else "Beta Two", "effort": "high"},
        "gamma": {"harness": "cobalt", "provider": "charlie", "model": "charlie-gamma-3", "label": "Gamma Three", "effort": "high"},
    }
    for idx in range(extra_barred):
        h = f"barred{idx}"
        manifests[h] = {"name": f"Barred Harness {idx} {'Long ' * (6 if long_names else 0)}".strip(),
                        "instructions": {"workspace": "AGENTS.md"}}
        models[f"rev{idx}"] = {"harness": h, "provider": f"prov{idx}", "model": f"m-{idx}", "label": f"Model {idx}", "effort": "high"}
    return {
        "defaults": {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["alpha"]},
        "models": models,
        "providers": {e["provider"]: {"kind": "subscription"} for e in models.values()},
    }, manifests


class RoleRefusalSaysWhy(Sandbox):
    def setUp(self):
        super().setUp()
        self.cfg, self.manifests = make_cfg()
        self.stack.enter_context(patch.object(config, "manifest", side_effect=lambda h, *a, **kw: self.manifests.get(h, {})))
        self.stack.enter_context(patch.object(config, "harness_present", return_value=True))
        config.save(self.cfg)

    def _broken_beacon(self):
        return patch.object(config, "manifest", side_effect=lambda h, *a, **kw:
                            (_ for _ in ()).throw(config.Error("bad")) if h == "beacon" else self.manifests.get(h, {}))

    def test_adding_barred_reviewer_refused_and_removing_legacy_allowed(self):
        selected = {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["alpha"]}
        expected = "Beta Two cannot review: Beacon CLI's manifest has a malformed workspace entry"
        legacy = {**selected, "reviewers": ["alpha", "beta"]}
        with self._broken_beacon():
            after, note = orch.role_mark(self.cfg, legacy, "beta", 2, {})
        self.assertEqual((note, after["reviewers"]), ("", ["alpha"]))
        config.save_session(self.cfg, "fix-api", "alpha", ["alpha"], {"reviewers": ["alpha"]})
        for session in (None, "fix-api"):
            seat_sel = copy.deepcopy(selected)
            note = menu.continue_mark(self.cfg, session, seat_sel, "beta", 2, {})
            self.assertIsInstance(note, orch.RoleRefusal)
            self.assertEqual(note, expected)
            self.assertNotIn("continue_with", seat_sel)
        self.assertNotIn("continue_with", config.load_session(self.cfg, "fix-api"))
        config.update_session("fix-api", continue_with={"reviewers": ["beta"]})
        seat_sel["continue_with"] = {"reviewers": ["beta"]}
        with self._broken_beacon():
            self.assertEqual(menu.continue_mark(self.cfg, "fix-api", seat_sel, "beta", 2, {}), "")
        self.assertEqual(config.load_session(self.cfg, "fix-api")["continue_with"]["reviewers"], [])

    def test_clearing_one_of_two_barred_reviewers_is_allowed(self):
        cfg, manifests = make_cfg(extra_barred=1)
        with patch.object(config, "manifest", side_effect=lambda h, *a, **kw: manifests.get(h, {})):
            selected = {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["beta", "rev0"]}
            after, note = orch.role_mark(cfg, selected, "beta", 2, {})
            self.assertEqual((note, after["reviewers"], selected["reviewers"]),
                             ("", ["rev0"], ["beta", "rev0"]))
            cleared, note = orch.role_mark(cfg, after, "rev0", 2, {})
            self.assertEqual((note, cleared["reviewers"]), ("", []))
            # Legacy record without explicit reviewers copies workers before clearing a barred mark.
            implicit = {"orchestrator": "alpha", "workers": ["beta", "rev0"]}
            after, note = orch.role_mark(cfg, implicit, "beta", 2, {})
            self.assertEqual((note, after["workers"], after["reviewers"]),
                             ("", ["beta", "rev0"], ["rev0"]))
            # Removing a non-barred reviewer leaving only a barred one stays refused.
            mixed = {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["alpha", "beta"]}
            kept, note = orch.role_mark(cfg, mixed, "alpha", 2, {})
            self.assertEqual(kept, mixed)
            self.assertEqual(note, "Beta Two cannot review: Beacon CLI's manifest has a malformed workspace entry")
            # A remaining model removed from config still refuses clearing a barred mark.
            stale = {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["beta", "ghost"]}
            kept, note = orch.role_mark(cfg, stale, "beta", 2, {})
            self.assertEqual(kept, stale)
            self.assertIn("unknown model 'ghost'", note)
            # Clearing a barred reviewer when the other reviewer is unready works, not vice versa.
            down = usage.Readings({})
            down.harnesses = {"cobalt": "cobalt is not logged in"}
            unready_pair = {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["gamma", "beta"]}
            after, note = orch.role_mark(cfg, unready_pair, "beta", 2, down)
            self.assertEqual((note, after["reviewers"]), ("", ["gamma"]))
            kept, note = orch.role_mark(cfg, unready_pair, "gamma", 2, down)
            self.assertEqual(kept, unready_pair)
            self.assertEqual(note, "Beta Two cannot review: Beacon CLI's manifest has a malformed workspace entry")
            # A stale shown mark whose saved record has implicit reviewers never binds an explicit list.
            implicit_saved = {"orchestrator": "alpha", "workers": ["rev0"]}
            kept, note = orch.role_mark(cfg, implicit_saved, "beta", 2, {}, shown=selected)
            self.assertEqual(kept, implicit_saved)
            self.assertNotIn("reviewers", kept)
            self.assertEqual(note, "Model 0 cannot review: Barred Harness 0's manifest has a malformed workspace entry")
        # A manifest validation error on the remaining reviewer is never suppressed by clearing a barred mark.
        def bad_remaining(h, *a, **kw):
            if h == "barred0":
                raise config.Error("barred0.toml: bad syntax")
            return manifests.get(h, {})
        with patch.object(config, "manifest", side_effect=bad_remaining):
            kept, note = orch.role_mark(cfg, selected, "beta", 2, {})
            self.assertEqual(kept, selected)
            self.assertEqual(note, "barred0.toml: bad syntax")

    def test_only_a_malformed_workspace_entry_bars_review_and_says_so(self):
        good = {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["alpha"]}
        self.manifests["beacon"]["instructions"] = {"workspace": ["AGENTS.md"]}
        after, note = orch.role_mark(self.cfg, good, "beta", 2, {})
        self.assertEqual((note, after["reviewers"]), ("", ["alpha", "beta"]))
        self.assertEqual(orch.role_refusal(self.cfg, {**good, "reviewers": ["beta"]}, {}), "")
        expected = "Beta Two cannot review: Beacon CLI's manifest has a malformed workspace entry"
        for bad in ({"workspace": True}, {"workspace": False}, {"workspace": "AGENTS.md"},
                    {"workspace": ["AGENTS.md", 17]}, {"workspace": [""]}, True):
            self.manifests["beacon"]["instructions"] = bad
            with self.subTest(bad=bad):
                self.assertEqual(orch.role_mark(self.cfg, good, "beta", 2, {}), (good, expected))
                self.assertEqual(orch.role_refusal(self.cfg, {**good, "reviewers": ["beta"]}, {}), expected)
                legacy = {**good, "reviewers": ["alpha", "beta"]}
                after, note = orch.role_mark(self.cfg, legacy, "alpha", 1, {})
                self.assertEqual((note, after["workers"]), ("", []))

    def test_new_row_keeps_its_only_reviewer_and_says_why_it_cannot_run(self):
        self.cfg["defaults"]["reviewers"] = ["gamma"]
        down = usage.Readings({})
        down.harnesses = {"cobalt": "cobalt is not installed"}
        with patch.object(config, "load", return_value=self.cfg), \
                patch.object(usage, "collect", return_value=down), \
                patch.object(orch, "held_names", set):
            row = menu.born([])
        self.assertEqual(row["selected"]["reviewers"], ["gamma"])
        self.assertEqual(menu.born_refusal(row), "Gamma Three cannot review: Cobalt Runner is not installed")

    def test_role_refusal_names_stuck_model_and_reason(self):
        down = usage.Readings({})
        down.harnesses = {"anvil": "anvil is not logged in"}
        self.assertEqual(orch.role_refusal(self.cfg, {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["gamma"]}, down),
                         "Alpha One cannot build: Anvil Studio is not logged in")
        down.harnesses = {"anvil": "anvil is not installed"}
        self.assertEqual(orch.role_refusal(self.cfg, {"orchestrator": "alpha", "workers": [], "reviewers": ["alpha"]}, down),
                         "Alpha One cannot review: Anvil Studio is not installed")
        cfg = copy.deepcopy(self.cfg)
        cfg["models"][""] = {"harness": "anvil", "provider": "acme", "model": "acme-empty-1", "label": "Empty One", "effort": "high"}
        self.assertEqual(orch.role_refusal(cfg, {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": [""]}, {}),
                         "Empty One cannot review: its config.toml key is empty")
        born = {"typed": "", "taken": set(), "cfg": self.cfg,
                "selected": {"workers": ["alpha"], "reviewers": ["beta"]}, "providers": {}}
        for after in (lambda *a: None, lambda *a: (_ for _ in ()).throw(config.Error("bad")),
                      lambda *a: (_ for _ in ()).throw(TypeError("bad"))):
            yes = lambda *a: "malformed"
            calls = iter([yes, yes, after])
            with patch.object(staffing, "barred_reviewer", side_effect=lambda *a: next(calls, after)(*a)):
                note = menu.born_refusal(born)
            self.assertEqual(note, "marked models cannot run here")
            self.assertNotIn("beta", note)

    def test_phone_40x12_c_and_n_fit_with_the_reason_visible(self):
        for extra in (0, 6, 13):
            cfg, manifests = make_cfg(extra_barred=extra, long_names=True)
            barred = ["beta", *(f"rev{i}" for i in range(extra))]
            selected = {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": barred}
            with patch.object(config, "manifest", side_effect=lambda h, *a, **kw: manifests.get(h, {})), \
                    patch.object(terminal, "width", return_value=40), patch.object(terminal, "height", return_value=12), \
                    patch.object(terminal, "utf8", return_value=True), patch.object(terminal, "taken", return_value=True), \
                    patch.object(menu, "usage_rows", return_value=[]):
                born = {"cfg": cfg, "typed": "", "name": "fives", "taken": set(), "selected": selected,
                        "providers": {}, "said": "", "default": "alpha", "reason": ""}
                groups = ([{"name": "not assigned yet", "checkout": None, "seats": [{
                    "number": "1", "name": menu.BORN, "orchestrator": "alpha", "count": "new", "word": "new",
                    "crew": (["alpha"], barred), "tasks": [], "sentence": "", "repo": None, "born": born}]}],
                    [{"name": menu.BORN, "word": "new", "born": born}], 0, {})
                shown = []
                with patch.object(terminal, "written", side_effect=lambda lines, *a, **kw: shown.append(lines)):
                    menu.draw(cfg, {}, keys=menu.BORN_KEYS, cursor=menu.BORN, drawn={}, groups=groups)
                    note = orch.role_refusal(cfg, selected, {})
                    self.assertIsInstance(note, orch.RoleRefusal)
                    with patch.object(terminal, "read_key", side_effect=map(terminal.Key, ("space", "esc"))), \
                            patch.object(menu, "flip_mark", return_value=note), \
                            patch.object(terminal, "follow", return_value=False):
                        menu._config_matrix(cfg, None, None,
                                            {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["alpha"]},
                                            {}, True, menu._HubWake())
                for lines, cap in ((shown[0], 12), (shown[-1], 11)):
                    self.assertLessEqual(len(lines), cap, (extra, lines))
                    self.assertTrue(all(terminal.cells(line) <= 40 for line in lines), lines)
                    self.assertIn("malformed", " ".join(terminal.plain(line) for line in lines))

    def test_the_new_row_shortens_the_names_only_where_the_warning_has_no_room(self):
        born = {"cfg": self.cfg, "typed": "", "name": "fives", "taken": set(), "providers": {},
                "selected": {"orchestrator": "alpha", "workers": ["alpha"], "reviewers": ["beta"]}}
        why = menu.born_refusal(born)
        # the row's second line, its state, gives way first
        for height, state, said in ((6, "", "Be… cannot review: Be…'s manifest has a malformed workspace entry"),
                                    (7, "", why), (8, "new ", why), (10, "new ", why), (24, "new ", why)):
            with self.subTest(height=height), \
                    patch.multiple(terminal, width=lambda: 40, height=lambda: height,
                                   utf8=lambda: True), \
                    patch.object(terminal, "written") as written:
                menu.draw(self.cfg, [], menu.BORN_KEYS, cursor=menu.BORN, drawn={},
                          groups=menu.born_groups(([], [], 0, {}), born))
                rows = " ".join(map(terminal.plain, written.call_args.args[0]))
                self.assertIn(f"▏fives Alpha One high {state}{said} ", rows)


if __name__ == "__main__":
    unittest.main()
