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
    specs = {"fable": ("Fable", {"effort": "high", "exec_effort": "high", "review_effort": "medium"}),
             "astra": ("Astra", {"effort": "high", "exec_effort": "high", "review_effort": "low"}),
             "bolt": ("Bolt", {"effort": "medium"}), "crux": ("Crux", {"effort": "high", "review_effort": "xhigh"}),
             "horizon": ("Horizon Enterprise Longform 7.2", {"effort": "medium"}), "unreadable": ("Unreadable", {"effort": "low"})}
    return {"providers": {f"p_{n}": {"mode": "subscription"} for n in specs}, "defaults": {"orchestrator": "fable", "workers": ["astra", "bolt"]},
            "models": {n: {"harness": f"h_{n}", "model": n, "label": label, "provider": f"p_{n}", **eff} for n, (label, eff) in specs.items()}}


def make_sessions():
    # 16 sessions: 10 on Fable (2 rosters, 1 continued from Astra with another orch pool, 1 named "fable"),
    # 3 on Astra (2 running efforts + differing build efforts), 1 long label, 1 real "unreadable",
    # 1 naming "unreadable" that the config reader rejects.
    multi = {role_choices.FIELD: {"executor": {"astra": ["xhigh", "high"]}}}
    fable_a = {"orchestrator": "fable", "workers": ["astra", "bolt"], **multi}
    continued = {"orchestrator": "fable", "back_to": "astra", "workers": ["astra", "bolt"],
                 "efforts": {"fable": {"effort": "high"}, "astra": {"effort": "low"}},
                 role_choices.FIELD: {"orchestrator": {"astra": ["low"], "bolt": ["medium"]}, "executor": {"astra": ["high", "xhigh"]}}}
    fable_b = {**fable_a, "reviewers": []}
    astra = lambda oe, be: {"orchestrator": "astra", "efforts": {"astra": {"effort": oe}}, "workers": ["fable"],
                            "reviewers": ["crux"], role_choices.FIELD: {"executor": {"fable": be}}}
    return ({"s01": continued, "s02": fable_a, "s03": fable_a, "s04": fable_a, "s05": fable_a, "fable": fable_a,
             "s07": fable_b, "s08": fable_b, "s09": fable_b, "s10": fable_b, "s11": astra("high", ["high"]),
             "s12": astra("xhigh", ["high"]), "s13": astra("xhigh", ["medium", "high"]),
             "fix-very-long-webhook-reconciliation-timeout-path": {"orchestrator": "horizon", "workers": ["bolt"]},
             "real-odd": {"orchestrator": "unreadable", "workers": ["bolt"]}, "corrupt-seat": {"orchestrator": "unreadable", "workers": "bolt"}},
            {"s01", "s02", "s03", "s04", "s05", "fable", "s11", "s12", "s13", "real-odd", "gone"})


def _spans(places):
    return [(ln, f, l, c, own[0] if own else row) for ln, (row, cells, *_) in places.items() for f, l, c, *own in cells]


def _click(spots, row, col):
    return terminal.under(terminal.Key("click", col=col, row=row), spots)


def _no_toml_stats():
    stat, tomls = Path.stat, []
    return tomls, patch.object(Path, "stat", lambda p, *a, **kw: (tomls.append(p.name) if p.suffix == ".toml" else None, stat(p, *a, **kw))[1])


class SessionRostersTest(unittest.TestCase):
    def test_render_and_hit_spans_at_40_and_100(self):
        cfg, (sessions, checked), by_width = make_cfg(), make_sessions(), {}
        labels = session_rosters.model_labels(cfg)
        self.assertEqual(len(sessions), 16)
        toml_stats, track = _no_toml_stats()
        with track, patch.object(terminal, "colour_depth", return_value=0), \
                patch.object(config, "load", side_effect=AssertionError("disk read")), \
                patch.object(config, "session_records", side_effect=AssertionError("seat read")), \
                patch.object(config, "catalog_held", side_effect=AssertionError("catalog read")):
            for cols in (100, 40):
                lines, places, targets = session_rosters.render(cfg, sessions, checked, labels=labels, at=("session", "fable"), width=cols)
                by_width[cols] = (lines, places, targets)
                self.assertTrue(all("\n" not in r and terminal.cells(r) <= cols and r == r.rstrip() for r in lines))
                self.assertEqual((len(targets), targets[0], {t[1] for t in targets if t[0] == "session"}), (len(set(targets)), ("all",), set(sessions)))
                self.assertTrue({("group", ("model", "fable")), ("only", ("model", "fable")), ("session", "fable"), ("group", ("model", "unreadable")), ("group", ("unreadable",))} <= set(targets))
                seen = set()
                with patch.object(terminal, "width", return_value=cols), patch.object(terminal, "height", return_value=12):
                    for target in targets:
                        placed = menu.page_places(places, *menu.matrix_page(lines, places, target, 0, [], "esc back"))
                        spots, hits = {3 + ln: p for ln, p in placed.items()}, [(3 + ln, f, l) for ln, f, l, c, t in _spans(placed) if t == target and c == 0]
                        self.assertTrue(hits and all((_click(spots, row, col).what, _click(spots, row, col).cell) == (target, 0)
                                                     for row, f, l in hits for col in (f, (f + l) // 2, l)), f"unreachable at {cols}: {target!r}")
                    full = {3 + ln: p for ln, p in menu.page_places(places, 0, len(lines)).items()}
                    for ln in range(len(lines)):
                        prev = 0
                        for _, f, l, c, own in _spans({ln: places[ln]} if ln in places else {}):
                            self.assertTrue(prev < f <= l <= cols and c == 0)
                            self.assertIsNone(_click(full, 3 + ln, prev + 1).what if prev else None)
                            prev, _ = l, seen.add(own)
                        self.assertIsNone(_click(full, 3 + ln, 1 if ln in places else 5).what)
                self.assertEqual(seen, set(targets))
        self.assertEqual((toml_stats, by_width[100][2]), ([], by_width[40][2]))
        plain100 = [terminal.plain(line, spaced=True) for line in by_width[100][0]]
        for want in ("  − All (16)  Current orchestrator", "  − Fable high (6 of 10)  Only Fable", "  ■ Astra (3)  Only Astra",
                     "    builds: Astra high + xhigh, Bolt medium · reviews: Astra low, Bolt medium", "    builds: Astra high + xhigh, Bolt medium · reviews: none",
                     "    effort: high · builds: Fable high · reviews: Crux xhigh", "    effort: xhigh · builds: Fable high · reviews: Crux xhigh",
                     "    effort: xhigh · builds: Fable medium + high · reviews: Crux xhigh", "  ■ Unreadable low (1)  Only Unreadable",
                     "  □ Unreadable record (1)  Only Unreadable record", "    ■ real-odd", "    □ corrupt-seat"):
            self.assertIn(want, plain100)
        self.assertTrue(any("■ s01" in ln and "■ fable" in ln for ln in plain100) and any("□ s07" in ln and "□ s10" in ln for ln in plain100))
        lines100, places100, targets100 = by_width[100]
        self.assertEqual([session_rosters.members(targets100, key) for key in (("model", "unreadable"), ("unreadable",))],
                         [{"real-odd"}, {"corrupt-seat"}])
        row, col = next((3 + ln, f) for ln, f, _, _, t in _spans(places100) if t == ("only", ("model", "fable")))
        with patch.object(terminal, "width", return_value=100), patch.object(terminal, "height", return_value=30), \
                patch.object(terminal, "read_key", return_value=terminal.Key("click", col=col, row=row)), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(menu.matrix_key("config", lines100, places100, targets100, ("all",), 0, "", "esc back")[:3],
                             ("space", ("only", ("model", "fable")), 0))

    def test_wrapped_scroll_newlines_and_ascii(self):
        cfg, long_name = make_cfg(), "fix-webhook-reconciliation-timeout-queue"
        labels = session_rosters.model_labels(cfg)
        lines, places, targets = session_rosters.render(
            cfg, {long_name: {"orchestrator": "fable", "workers": ["fable"]}}, {long_name}, labels=labels, width=40)
        only, seat, over = targets[-2], targets[-1], ["  config"] * 5
        with patch.object(terminal, "width", return_value=40), patch.object(terminal, "height", return_value=12), \
                patch.object(terminal, "read_key", return_value=terminal.Key("down")), redirect_stdout(io.StringIO()):
            _, here, _, top = menu.matrix_key("config", lines, places, targets, only, 0, "", "esc back", over=over)
            first = menu.matrix_page(lines, places, here, top, [], "esc back", over)[0]
            _, here, _, top = menu.matrix_key("config", lines, places, targets, here, first, "", "esc back", over=over)
            self.assertTrue(here == seat and menu.matrix_page(lines, places, here, top, [], "esc back", over)[0] > first)
        for alone, over, below in (("fix-mobile-notification-badges", "dashboard", "web-client"),
                                   ("fix-mobile-notification-badges-and-tone", "dashboard", "jobs-feed")):
            names = ("api", "dashboard", alone, "jobs-feed", "web-client")     # one alone on its line or two
            _, places, targets = session_rosters.render(
                cfg, {name: {"orchestrator": "fable"} for name in names}, names, labels=labels, width=40)
            self.assertEqual([terminal.moved(("session", alone), targets, places.values(), step)[1]
                              for step in (-1, 1)], [over, below])
        for extra, other in (({"astra": {"effort": "high", "exec_effort": "high\n"}}, False),
                             ({"astra": {"effort": "high", "review_effort": "high\n"}}, False),
                             ({"fable": {"effort": "high\nxhigh"}}, False), ({"fable": {"effort": "high\nxhigh"}}, True)):
            recs = {"fix-api": {"orchestrator": "fable", "workers": ["astra"], "efforts": extra},
                    **({"fix-cache": {"orchestrator": "fable", "workers": ["astra"]}} if other else {})}
            ls, pl, _ = session_rosters.render(cfg, recs, {"fix-api"}, labels=labels, width=100)
            row = next(i for i, ln in enumerate(ls) if "fix-api" in ln)
            self.assertTrue(all("\n" not in ln for ln in ls) and _click(
                {3 + i: p for i, p in menu.page_places(pl, 0, len(ls)).items()}, 3 + row, 7).what == ("session", "fix-api"))
        with patch.object(terminal, "utf8", return_value=False):
            ls, pl, ts = session_rosters.render(cfg, [], [], labels=labels, width=40)
            self.assertEqual(([terminal.plain(ln, spaced=True) for ln in ls], ts, pl),
                             (["  . All (0)"], [("all",)], {0: (("all",), [(3, 11, 0, ("all",))])}))
            ls2, _, targets2 = session_rosters.render(cfg, iter([("a", {"orchestrator": "fable", "workers": [], "reviewers": []}),
                                                                 ("b", {"orchestrator": "fable", "workers": [], "reviewers": []})]), ["a"], labels=labels, width=40)
            self.assertEqual([terminal.plain(ln, spaced=True) for ln in ls2],
                             ["  - All (2)  Current orchestrator", "  - Fable high (1 of 2)  Only Fable", "    builds: none  reviews: none", "    # a  . b"])
            self.assertEqual(targets2, [("all",), ("group", ("model", "fable")), ("only", ("model", "fable")), ("session", "a"), ("session", "b")])
        with patch.object(terminal, "colour_depth", return_value=24):
            lit_lines, lit_places, _ = session_rosters.render(
                cfg, {"a": {"orchestrator": "fable", "workers": [], "reviewers": []}}, {"a"}, labels=labels, at=("only", ("model", "fable")), width=40)
            self.assertTrue("\033[" in lit_lines[1] and terminal.cells(lit_lines[1]) <= 40)
            self.assertEqual(lit_places[1][1][1][3], ("only", ("model", "fable")))
        shipped = config.shipped()
        canon = {m: config.model_name(shipped, m) for m in ("fable", "astra", "opus")}
        labels = session_rosters.model_labels(shipped)
        seat = {"fix-api": {"orchestrator": "fable", "workers": ["astra"], "reviewers": ["opus"]}}
        tomls, track = _no_toml_stats()
        with track, patch.object(terminal, "colour_depth", return_value=0):
            n40, w100 = (session_rosters.render(shipped, seat, seat, labels=labels, width=w)[0] for w in (40, 100))
        self.assertEqual(tomls, [])
        self.assertTrue(all(any(w in r for r in w100) for w in (f"Only {canon['fable']}", f"builds: {canon['astra']}", f"reviews: {canon['opus']}"))
                        and any(f"{canon['fable']} xhigh (1)" in r and f"Only {canon['fable']}" in r for r in n40))

    def test_focus_shows_without_colour(self):
        cfg = {"models": {"fable": {"label": "Fable", "effort": "high"}}}
        seats = {name: {"orchestrator": "fable", "workers": [], "reviewers": []} for name in ("fix-api", "fix-cache")}
        with patch.object(terminal, "colour_depth", return_value=0):
            for width in (40, 100):
                lines, _, targets = session_rosters.render(cfg, seats, {"fix-api"}, width=width)
                for target in targets:
                    self.assertNotEqual(session_rosters.render(cfg, seats, {"fix-api"}, at=target, width=width)[0], lines, (width, target))


if __name__ == "__main__":
    unittest.main(verbosity=2)
