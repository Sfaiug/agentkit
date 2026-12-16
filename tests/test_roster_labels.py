"""A model alias can share a grid label while its Only button selects a different group."""

import unittest
from test_session_rosters import _spans, make_cfg, session_rosters, terminal


class RosterLabels(unittest.TestCase):
    def test_only_buttons_name_their_own_alias(self):
        cfg = make_cfg()
        cfg["models"]["second"] = cfg["models"]["fable"]
        labels = session_rosters.model_labels(cfg)
        aliases = {key: labels[key] for key in ("fable", "second")}
        long = "Enterprise Reasoning Model 12.5 Preview"
        for names in (aliases, {**aliases, "third": "Fable [fable]"},
                      {"fable east": "Fable", "fable  east": "Fable"},
                      {"fable": f"Fable {long}", "second": f"Fable  {long}"}):
            seats = {n: {"orchestrator": n, "workers": []} for n in names}
            for width in (40, 100):
                with self.subTest(names=names, width=width):
                    lines, places, _ = session_rosters.render(cfg, seats, seats, labels=names, width=width)
                    parts = {}
                    for row, lo, hi, _, target in _spans(places):
                        if target[0] == "only":
                            parts.setdefault(target[1][1], []).append(terminal.plain(lines[row], True)[lo - 1:hi])
                    buttons = {key: terminal.plain(" ".join(text)) for key, text in parts.items()}
                    self.assertEqual(buttons.keys(), names.keys())
                    self.assertEqual(len(set(buttons.values())), len(names), buttons)
                    if names == aliases:
                        self.assertEqual(buttons, {n: f"Only Fable [{n}]" for n in seats})
                    for key in names:
                        self.assertIn(f"[{terminal.plain(key)}]" if key != "third" else "[fable]", buttons[key])


if __name__ == "__main__":
    unittest.main()
