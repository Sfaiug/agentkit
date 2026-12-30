"""A draw repeats no work an earlier one did: each character's width is looked up once a
process.

The owner's report (18 Oct 2026): every key should answer within a tenth of a second.  A main
screen draw looked up the width of thousands of characters, the same few dozen each time.
Offline: a temporary HOME, fake seats, no terminal; the work is counted, not timed.
"""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import stat
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import (config, handback, land, look, menu, motion, open_runs, orch, parsed,
                      record, status, terminal, transitions)  # noqa: E402

REAL_DEPTH = terminal.colour_depth


class NoWorkTwice(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        self.stack.enter_context(patch.object(terminal, "colour_depth", return_value=24))
        row = {"word": "working", "reason": "", "since": None}
        self.stack.enter_context(patch.object(menu, "seat_row_state",
                                              side_effect=lambda *_a, **_kw: dict(row)))
        self.seats = [{"name": name, "repo": "", "path": "", "created": 9000}
                      for name in ("acme-api", "acme-docs")]
        for name in ("acme-api", "acme-docs"):
            config.save_session(self.cfg, name, "opus", ["astra"])
            config.plan_path(name).write_text("- [x] a\n- [ ] b — étapes ━ 準備\n")

    def draw(self):
        with patch.object(terminal, "width", return_value=100), \
                patch.object(terminal, "height", return_value=30), \
                redirect_stdout(io.StringIO()) as out:
            menu.draw(self.cfg, self.seats, menu.KEYS, 0, "acme-api", {}, look=False, records=[])
        return out.getvalue()

    def test_a_second_draw_looks_up_no_character_s_width(self):
        first = self.draw()
        widths = self.stack.enter_context(patch.object(
            terminal.unicodedata, "east_asian_width", wraps=terminal.unicodedata.east_asian_width))
        self.assertEqual(self.draw(), first)
        self.assertEqual(widths.call_count, 0)
        texts = ("ab", "\033[1mab\033[0m", "━ é 準", "e\u0301")     # a wide one, a mark
        self.assertEqual([terminal.cells(text) for text in texts], [2, 2, 6, 1])

    def test_a_draw_checks_the_kept_theme_once(self):
        with patch.object(terminal, "THEME", None), \
                patch.object(terminal, "_kept", wraps=terminal._kept) as asked:
            self.draw()
            self.assertEqual(asked.call_count, 1)
            self.draw()
            self.assertEqual(asked.call_count, 2)

    def test_a_draw_checks_colour_depth_once(self):
        with patch.object(terminal, "colour_depth", REAL_DEPTH), \
                patch.object(terminal, "_colour_depth", return_value=24) as asked:
            self.draw()
            self.assertEqual(asked.call_count, 1)
            self.draw()
            self.assertEqual(asked.call_count, 2)

    def test_a_second_draw_lists_no_adapters(self):
        with patch.object(parsed, "FRESH", 0), \
                patch.object(config, "_manifest_stems", wraps=config._manifest_stems) as listed:
            self.draw()
            self.assertEqual(listed.call_count, 1)
            self.draw()
            self.assertEqual(listed.call_count, 1)

    def test_a_draw_after_lines_have_grown_calls_grow_line_no_more(self):
        clock = motion.Clock()
        with patch.object(terminal, "width", return_value=100), \
                patch.object(terminal, "height", return_value=30), \
                redirect_stdout(io.StringIO()):
            with patch.object(motion, "moment", return_value=10.0):
                menu.draw(self.cfg, self.seats, menu.KEYS, 0, "acme-api", {}, look=False,
                          records=[], clock=clock)
            with patch.object(motion, "moment",
                              return_value=10.0 + motion.GROW + motion.STAGGER + 1.0), \
                    patch.object(menu, "grow_line", wraps=menu.grow_line) as grew:
                menu.draw(self.cfg, self.seats, menu.KEYS, 0, "acme-api", {}, look=False,
                          records=[], clock=clock)
                self.assertEqual(grew.call_count, 0)
                self.assertEqual(clock.grows, {})

    def test_ensure_dirs_leaves_settled_directories_unstamped(self):
        config.ensure_dirs()
        with patch.object(os, "chmod", wraps=os.chmod) as chmods:
            config.ensure_dirs()
            self.assertEqual(chmods.call_count, 0)
        os.chmod(config.RUNS, 0o755)
        config.ensure_dirs()
        self.assertEqual(stat.S_IMODE(os.stat(config.RUNS).st_mode), 0o700)

    def test_look_reuses_unchanged_gone_seats_and_skips_row_layout(self):
        found = [
            {"name": "acme-api", "repo": "", "path": "", "created": 9000},
            {"name": "acme-docs", "repo": "", "path": "", "created": 9001, "resumable": True},
        ]
        live = menu.Live(self.cfg)
        self.addCleanup(live.close)
        live.read_from = found, []
        live.met = {session["name"] for session in found}
        now = [100.0]
        seen = []

        def announce(_cfg, session, **_kw):
            seen.append(session["name"])
            return {"word": "idle", "reason": "", "since": None}

        with patch.object(menu, "seat_row_state", side_effect=announce), \
                patch.object(menu, "v5o_seat_info", side_effect=AssertionError("no row layout")), \
                patch.object(menu.time, "monotonic", side_effect=lambda: now[0]):
            live.passing.acquire()
            live._look(found, [], {"acme-api": ("a1",), "acme-docs": ("d1",)})
            self.assertEqual(seen, ["acme-api", "acme-docs"])
            seen.clear()
            now[0] += 10.0
            live.passing.acquire()
            live._look(found, [], {"acme-api": ("a1",), "acme-docs": ("d1",)})
            self.assertEqual(seen, ["acme-api"])
            seen.clear()
            now[0] += 5.0
            live.passing.acquire()
            live._look(found, [], {"acme-api": ("a1",), "acme-docs": ("d2",)})
            self.assertEqual(seen, ["acme-api", "acme-docs"])
            seen.clear()
            now[0] += open_runs.CEILING
            live.passing.acquire()
            live._look(found, [], {"acme-api": ("a1",), "acme-docs": ("d2",)})
            self.assertEqual(seen, ["acme-api", "acme-docs"])
            # A focused pass skips unrelated seats and keeps unchanged gone seats cached.
            seen.clear()
            now[0] += 5.0
            live.passing.acquire()
            live._look(found, [], {"acme-api": ("a1",), "acme-docs": ("d2",)},
                       only=frozenset({"acme-api"}))
            self.assertEqual(seen, ["acme-api"])
            seen.clear()
            live.passing.acquire()
            live._look(found, [], {"acme-api": ("a1",), "acme-docs": ("d2",)})
            self.assertEqual(seen, ["acme-api"])

    def test_landing_ordinal_and_other_going_scan_once_per_pass(self):
        wait = {"state": "waiting", "merged": False,
                "waiting_on": {"line": ".merge-acme.lock", "joined": 1}}
        runs = [(config.RUNS / "r1", {**wait, "run_id": "r1", "launched_session": "acme-api"}),
                (config.RUNS / "r2", {**wait, "run_id": "r2", "launched_session": "acme-docs"}),
                (config.RUNS / "r3", {"run_id": "r3", "state": "pass", "merged": True,
                                      "launched_session": "acme-api"})]
        ended = [{"run_id": "e1", "launched_session": "acme-api", "state": "pass"},
                 {"run_id": "e2", "launched_session": "acme-docs", "state": "pass"}]
        with look.one_look(), \
                patch.object(record, "runs", return_value=runs) as read_runs, \
                patch.object(land, "line", wraps=land.line) as lined:
            self.assertIn("1st in line", status._landing_ordinal(runs[0][1], "r1", ".merge-acme.lock"))
            self.assertIn("2nd in line", status._landing_ordinal(runs[1][1], "r2", ".merge-acme.lock"))
            self.assertEqual(lined.call_count, 1)
            self.assertEqual(len(handback._other_going(ended[0])), 1)
            self.assertEqual(len(handback._other_going(ended[1])), 1)
            self.assertEqual(read_runs.call_count, 2)  # once for land.line, once for _other_going
        # A recordless seat renamed mid-pass still sees its running work under its new name.
        active_dir = config.RUNS / "active"
        active_dir.mkdir(parents=True, exist_ok=True)
        record.save_state(active_dir, {"run_id": "active", "state": "running",
                                       "launched_session": "legacy"})
        finished = {"run_id": "done", "state": "pass", "merged": True, "launched_session": "legacy"}
        with look.one_look():
            self.assertEqual(len(handback._other_going(dict(finished, run_id="prev"))), 1)
            with look.aside():
                config.rename_session("legacy", "ship")
            self.assertEqual(len(handback._other_going(finished)), 1)

    def test_session_aliases_resolves_direct_pointers_without_rewalking(self):
        for old, target in (("old", "acme-api"), ("older", "old"), ("dangling", "missing"),
                            ("loop-a", "loop-b"), ("loop-b", "loop-a")):
            config._write_json(config.session_path(old), {"renamed": target}, prepare=False)
        with look.one_look(), \
                patch.object(config, "followed_session", wraps=config.followed_session) as walked:
            self.assertEqual(config.session_aliases(), {
                "old": "acme-api", "older": "acme-api", "dangling": "missing",
                "loop-a": "loop-a", "loop-b": "loop-b"})
            self.assertNotIn("old", [call.args[0] for call in walked.call_args_list])
        # Outside a pass, a concurrent rename during the scan is still followed on disk.
        config.save_session(self.cfg, "zulu", "opus", ["opus"])
        real_read = config._session_read

        def during_scan(path):
            if Path(path) == config.session_path("zulu"):
                with patch.object(config, "_session_read", real_read):
                    config.rename_session("acme-api", "ship")
            return real_read(path)

        with patch.object(config, "_session_read", during_scan), \
                patch.object(orch, "listing", return_value=[{"name": "ship"}]), \
                patch.object(orch, "held_names", return_value={"ship"}):
            with self.assertRaises(config.Error):
                orch.refuse_name("old")

    def test_by_project_resolves_each_repo_once(self):
        infos = [{"name": f"s{n}", "repo": "/tmp/acme"} for n in range(10)]
        with patch.object(orch, "checkout_of", return_value=None) as resolved:
            menu.by_project(infos, {})
            self.assertEqual(resolved.call_count, 1)


if __name__ == "__main__":
    unittest.main()
