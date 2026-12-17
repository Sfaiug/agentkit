"""A model alias can share a grid label while its Only button selects a different group."""

import unittest
from unicodedata import normalize
from unittest.mock import patch
from test_session_rosters import _spans, make_cfg, session_rosters, terminal


class RosterLabels(unittest.TestCase):
    def test_ascii_removed_orchestrator_headings(self):
        cfg = make_cfg()
        labels = session_rosters.model_labels(cfg)
        seats = {}
        with patch.object(terminal, "utf8", return_value=False):
            for name, model in (("fix-api", "café"), ("fix-web", r"caf\xe9")):
                seats[name] = {"orchestrator": model, "workers": ["astra"]}
                for width in (40, 100):
                    lines, places, targets = session_rosters.render(cfg, seats, seats, labels=labels, width=width)
                    self.assertTrue("".join(lines).isascii())
                    self.assertEqual(session_rosters.members(targets, ("model", model)), {name})
                    for kind in ("group", "only"):
                        captions = {terminal.plain(terminal.columns(lines[row], lo, hi))
                                    for row, lo, hi, _, target in _spans(places) if target[0] == kind}
                        self.assertEqual(len(captions), len(seats))
                        self.assertTrue(all(r"caf\xe9" in caption for caption in captions))

    def test_group_and_only_buttons_name_their_own_alias(self):
        cfg = make_cfg()
        cfg["models"]["second"] = cfg["models"]["fable"]
        cfg["models"]["other"] = {**cfg["models"]["fable"], "effort": "none"}
        labels = session_rosters.model_labels(cfg)
        aliases = {key: labels[key] for key in ("fable", "second")}
        long = "Enterprise Reasoning Model 12.5 Preview"
        for names in (aliases, {**aliases, "third": "Fable [fable]"},
                      {"fable": "Nova", "other": "Nova high"},
                      {"fable": "Café", "second": "Cafe\u0301"},
                      {"fable east": "Fable", "fable  east": "Fable"},
                      {"fable": f"Fable {long}", "second": f"Fable  {long}"}):
            seats = {n: {"orchestrator": n, "workers": [], "reviewers": []} for n in names}
            for width in (40, 100):
                with self.subTest(names=names, width=width):
                    lines, places, _ = session_rosters.render(cfg, seats, seats, labels=names, width=width)
                    parts = {"group": {}, "only": {}}
                    for row, lo, hi, _, target in _spans(places):
                        if target[0] in parts:
                            kind, (source, key) = target
                            self.assertEqual(source, "model")
                            parts[kind].setdefault(key, []).append(terminal.columns(lines[row], lo, hi))
                    for kind, by_model in parts.items():
                        buttons = {key: normalize("NFC", terminal.plain(" ".join(text)))
                                   for key, text in by_model.items()}
                        self.assertEqual(buttons.keys(), names.keys())
                        self.assertEqual(len(set(buttons.values())), len(names), buttons)
                        if names == aliases and kind == "only":
                            self.assertEqual(buttons, {n: f"Only Fable [{n}]" for n in seats})
                        for key in names:
                            self.assertIn(f"[{terminal.plain(key)}]" if key != "third" else "[fable]", buttons[key])


if __name__ == "__main__":
    unittest.main()
