"""A model alias can share a grid label while its Only button selects a different group."""

import unittest
from test_session_rosters import _spans, make_cfg, session_rosters, terminal


class RosterLabels(unittest.TestCase):
    def test_only_buttons_name_their_own_alias(self):
        cfg = make_cfg()
        cfg["models"]["second"] = cfg["models"]["fable"]
        seats = {n: {"orchestrator": n, "workers": []} for n in ("fable", "second")}
        labels = session_rosters.model_labels(cfg)
        for width in (40, 100):
            lines, places, _ = session_rosters.render(cfg, seats, seats, labels=labels, width=width)
            self.assertEqual({key[1][1]: terminal.plain(lines[row], True)[lo - 1:hi]
                              for row, lo, hi, _, key in _spans(places) if key[0] == "only"},
                             {n: f"Only Fable [{n}]" for n in seats})


if __name__ == "__main__":
    unittest.main()
