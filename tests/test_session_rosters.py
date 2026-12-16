"""Inline Choose sessions roster renderer and hit spans at 40 and 100 columns.

Offline: synthetic configs and records, no disk or catalog reads.
"""

from contextlib import redirect_stdout
import io, sys, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentkit import config, menu, role_choices, session_rosters, terminal


def make_cfg():
    specs = {
        "fable": ("Fable", {"effort": "high", "exec_effort": "high", "review_effort": "medium"}),
        "astra": ("Astra", {"effort": "high", "exec_effort": "high", "review_effort": "low"}),
        "bolt": ("Bolt", {"effort": "medium"}),
        "crux": ("Crux", {"effort": "high", "review_effort": "xhigh"}),
        "horizon": ("Horizon Enterprise Longform 7.2", {"effort": "medium"}),
        "unreadable": ("Unreadable", {"effort": "low"}),
    }
    return {
        "providers": {f"p_{n}": {"mode": "subscription"} for n in specs},
        "models": {n: {"harness": f"h_{n}", "model": n, "label": label, "provider": f"p_{n}", **eff}
                   for n, (label, eff) in specs.items()},
        "defaults": {"orchestrator": "fable", "workers": ["astra", "bolt"]},
    }


def make_sessions():
    # 16 sessions: 10 on Fable (2 rosters, 1 continued from Astra with another orch pool,
    # 1 named "fable"), 3 on Astra (2 running efforts + differing build efforts),
    # 1 on long label, 1 on real model "unreadable", and 1 unreadable record.
    multi = {role_choices.FIELD: {"executor": {"astra": ["xhigh", "high"]}}}
    fable_a = {"orchestrator": "fable", "workers": ["astra", "bolt"], **multi}
    continued = {"orchestrator": "fable", "back_to": "astra", "workers": ["astra", "bolt"],
                 "efforts": {"fable": {"effort": "high"}, "astra": {"effort": "low"}},
                 role_choices.FIELD: {"orchestrator": {"astra": ["low"], "bolt": ["medium"]},
                                      "executor": {"astra": ["high", "xhigh"]}}}
    fable_b = {"orchestrator": "fable", "workers": ["astra", "bolt"], "reviewers": [], **multi}
    astra = lambda oe, be: {"orchestrator": "astra", "efforts": {"astra": {"effort": oe}},
                            "workers": ["fable"], "reviewers": ["crux"],
                            role_choices.FIELD: {"executor": {"fable": be}}}
    sessions = {
        "s01": continued, "s02": fable_a, "s03": fable_a, "s04": fable_a, "s05": fable_a,
        "fable": fable_a, "s07": fable_b, "s08": fable_b, "s09": fable_b, "s10": fable_b,
        "s11": astra("high", ["high"]), "s12": astra("xhigh", ["high"]),
        "s13": astra("xhigh", ["medium", "high"]),
        "fix-very-long-webhook-reconciliation-timeout-path": {"orchestrator": "horizon", "workers": ["bolt"]},
        "real-odd": {"orchestrator": "unreadable", "workers": ["bolt"]}, "corrupt-seat": None,
    }
    return sessions, {"s01", "s02", "s03", "s04", "s05", "fable", "s11", "s12", "s13", "real-odd", "gone"}


class SessionRostersTest(unittest.TestCase):
    def test_render_and_hit_spans_at_40_and_100(self):
        cfg, (sessions, checked) = make_cfg(), make_sessions()
        self.assertEqual(len(sessions), 16)
        by_width = {}
        with patch.object(config, "load", side_effect=AssertionError("disk read")), \
                patch.object(config, "session_records", side_effect=AssertionError("seat read")), \
                patch.object(config, "catalog_held", side_effect=AssertionError("catalog read")):
            for cols in (100, 40):
                lines, places, targets = session_rosters.render(
                    cfg, sessions, checked, at=("session", "fable"), width=cols)
                by_width[cols] = (lines, places, targets)
                for raw in lines:
                    self.assertTrue(terminal.cells(raw) <= cols and raw == raw.rstrip())
                self.assertEqual((len(targets), targets[0]), (len(set(targets)), ("all",)))
                self.assertTrue({("group", ("model", "fable")), ("only", ("model", "fable")),
                                 ("session", "fable"), ("group", ("model", "unreadable")),
                                 ("group", ("unreadable",))} <= set(targets))
                self.assertEqual({t[1] for t in targets if t[0] == "session"}, set(sessions))
                seen = set()
                with patch.object(terminal, "width", return_value=cols), \
                        patch.object(terminal, "height", return_value=12):
                    for target in targets:
                        top, room = menu.matrix_page(lines, places, target, 0, [], "esc back")
                        placed = menu.page_places(places, top, room)
                        spots = {3 + ln: p for ln, p in placed.items()}
                        hits = [(3 + ln, f, l) for ln, (_, cells, *_) in placed.items()
                                for f, l, c, own in cells if own == target and c == 0]
                        self.assertTrue(hits, f"unreachable at {cols}: {target!r}")
                        for row, f, l in hits:
                            for col in (f, (f + l) // 2, l):
                                spot = terminal.under(terminal.Key("click", col=col, row=row), spots)
                                self.assertEqual((spot.what, spot.cell), (target, 0))
                    full = {3 + ln: p for ln, p in menu.page_places(places, 0, len(lines)).items()}
                    for ln in range(len(lines)):
                        if ln not in places:
                            self.assertIsNone(terminal.under(terminal.Key("click", col=5, row=3 + ln), full).what)
                            continue
                        prev = 0
                        for f, l, c, own in places[ln][1]:
                            self.assertTrue(prev < f <= l <= cols and c == 0)
                            if prev:
                                self.assertIsNone(terminal.under(
                                    terminal.Key("click", col=prev + 1, row=3 + ln), full).what)
                            prev, _ = l, seen.add(own)
                        self.assertIsNone(terminal.under(terminal.Key("click", col=1, row=3 + ln), full).what)
                self.assertEqual(seen, set(targets))
        self.assertEqual(by_width[100][2], by_width[40][2])

        plain100 = [terminal.plain(line, spaced=True) for line in by_width[100][0]]
        for want in ("  − All (16)", "  − Fable high (10)  Only Fable", "  ■ Astra (3)  Only Astra",
                     "    builds: Astra high + xhigh, Bolt medium · reviews: Astra low, Bolt medium",
                     "    builds: Astra high + xhigh, Bolt medium · reviews: none",
                     "    effort: high · builds: Fable high · reviews: Crux xhigh",
                     "    effort: xhigh · builds: Fable high · reviews: Crux xhigh",
                     "    effort: xhigh · builds: Fable medium + high · reviews: Crux xhigh",
                     "  ■ Unreadable low (1)  Only Unreadable", "  □ Unreadable (1)  Only Unreadable",
                     "    ■ real-odd", "    □ corrupt-seat"):
            self.assertIn(want, plain100)
        self.assertTrue(any("■ s01" in ln and "■ fable" in ln for ln in plain100))
        self.assertTrue(any("□ s07" in ln and "□ s10" in ln for ln in plain100))

        lines100, places100, targets100 = by_width[100]
        row, col = next((3 + ln, f) for ln, (_, cells) in places100.items()
                        for f, _, _, own in cells if own == ("only", ("model", "fable")))
        with patch.object(terminal, "width", return_value=100), patch.object(terminal, "height", return_value=30), \
                patch.object(terminal, "read_key", return_value=terminal.Key("click", col=col, row=row)), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(menu.matrix_key(
                "config", lines100, places100, targets100, ("all",), 0, "", "esc back")[:3],
                ("space", ("only", ("model", "fable")), 0))

    def test_ascii_empty_colour_and_sequence_input(self):
        cfg = make_cfg()
        with patch.object(terminal, "utf8", return_value=False):
            lines, places, targets = session_rosters.render(cfg, [], [], width=40)
            self.assertEqual(([terminal.plain(line, spaced=True) for line in lines], targets, places),
                             (["  . All (0)"], [("all",)], {0: (None, [(3, 11, 0, ("all",))])}))
            lines2, _, targets2 = session_rosters.render(
                cfg, iter([("a", {"orchestrator": "fable", "workers": []}),
                           ("b", {"orchestrator": "fable", "workers": []})]), ["a"], width=40)
            joined = "\n".join(terminal.plain(line, spaced=True) for line in lines2)
            self.assertTrue("- All (2)" in joined and "- Fable high (2)  Only Fable" in joined and "# a  . b" in joined)
            self.assertEqual(targets2, [("all",), ("group", ("model", "fable")),
                                        ("only", ("model", "fable")), ("session", "a"), ("session", "b")])
        with patch.object(terminal, "colour_depth", return_value=24):
            lit_lines, lit_places, _ = session_rosters.render(
                cfg, {"a": {"orchestrator": "fable", "workers": []}}, {"a"},
                at=("only", ("model", "fable")), width=40)
            self.assertTrue("\033[" in lit_lines[1] and terminal.cells(lit_lines[1]) <= 40)
            self.assertEqual(lit_places[1][1][1][3], ("only", ("model", "fable")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
