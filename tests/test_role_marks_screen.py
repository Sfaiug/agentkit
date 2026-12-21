"""The role marks stay independent, save atomically, and refuse only what no run could start from. Offline."""

import copy
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tomllib
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, menu, orch, role_choices, staffing, terminal, usage
from fixtures.sandbox import Sandbox
from test_config_matrix import Screen as ConfigScreen, row
from test_new_session_screen import (Screen, RIGHT, LEFT, DOWN, ENTER, SPACE, SPENT,
                                     EVERYTHING_SPENT, highlighted, marks)


class RoleMarks(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AGENTKIT_SESSION": "", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))

    def test_without_a_session_no_marks_are_drawn_and_nothing_is_written(self):
        config.save(self.cfg)
        path = config.HOME / config.CONFIG_NAME
        before = path.read_bytes()
        with patch.object(terminal, "layout_width", return_value=80):
            lines, places = menu.config_body(self.cfg)
        self.assertEqual(lines[0].split(), ["orch", "builds", "reviews"])
        for number, (model, cells) in places.items():
            if model[0] == "model":
                self.assertEqual(marks(lines[number]), "")
                self.assertEqual([cell[2] for cell in cells], [3, 4, 5])     # no label: efforts
        self.assertEqual(path.read_bytes(), before)
        self.assertNotIn("reviewers", self.cfg["defaults"])

    def test_only_a_pair_no_run_could_start_from_is_refused(self):
        # Nothing runnable refuses, without touching the groups.
        down = usage.Readings({})
        down.harnesses = {"claude": "claude is not logged in",
                          "codex": "codex is not logged in"}
        selected = {"orchestrator": "opus", "workers": ["opus"],
                    "reviewers": ["opus", "astra"]}
        harness = config.harness_name(self.cfg["models"]["opus"]["harness"])
        kept, note = orch.role_mark(self.cfg, selected, "astra", 2, down)
        self.assertEqual(note, f"Opus 5.5 cannot build or review: {harness} is not logged in")
        self.assertEqual(kept, selected)

    def test_pair_check_matches_launch_for_aliases_and_only_refuses_the_unrunnable(self):
        self.cfg["models"]["copy"] = dict(self.cfg["models"]["opus"])
        self.cfg["models"]["fable"]["reviews_own_provider"] = False  # a stale key, ignored
        selected = {"orchestrator": "opus", "workers": ["opus"]}
        for reviewer in ("opus", "copy", "fable", "astra"):
            selected["reviewers"] = [reviewer]
            self.assertEqual(orch.role_refusal(self.cfg, selected, {}), "")
            self.assertIsNone(staffing.pair_refusal(self.cfg, {}, ["opus"], reviewers=[reviewer]))
        self.cfg["models"]["fable"]["reviews_own_provider"] = True
        selected["reviewers"] = ["fable"]
        self.assertEqual(orch.role_refusal(self.cfg, selected, {}), "")
        # Nothing runnable refuses, on the screens as on the launch.
        down = usage.Readings({})
        down.harnesses = {"claude": "claude is not logged in",
                          "codex": "codex is not logged in"}
        harness = config.harness_name(self.cfg["models"]["opus"]["harness"])
        for reviewer, expected in (
                ("opus", f"Opus 5.5 cannot build or review: {harness} is not logged in"),
                ("astra", f"no marked models can build or review: {harness} is not logged in and 1 more")):
            selected["reviewers"] = [reviewer]
            self.assertEqual(orch.role_refusal(self.cfg, selected, down), expected)
            self.assertTrue(staffing.pair_refusal(self.cfg, down, ["opus"], reviewers=[reviewer]))

    def test_create_records_the_screen_reviewers_and_they_are_what_n_starts_from(self):
        self.cfg["defaults"]["reviewers"] = ["astra"]
        before = copy.deepcopy(self.cfg)
        with patch.object(orch, "fresh_command", return_value=(["fake"], None)), \
                patch.object(config, "harness_present", return_value=True), \
                patch.object(orch, "launch"), patch.object(orch.shutil, "which", return_value="fake"), \
                patch.object(orch, "refuse_held"), patch.object(orch, "alias_names", return_value=set()):
            orch.create(self.cfg, "fix-api", self.root, unnamed=True,
                        selection=({}, ("opus", "selected", ["opus"], ["fable"])))
        self.assertEqual(config.load_session(self.cfg, "fix-api")["reviewers"], ["fable"])
        self.assertEqual(config.load()["defaults"],
                         {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["fable"]})
        self.assertEqual(self.cfg, before)

    def test_a_creation_keeps_what_a_file_from_before_the_models_set(self):
        path = config.HOME / config.CONFIG_NAME
        path.write_text("max_runs = 3\nmax_gates = 2\nrun_memory_max_mb = 512\n")
        with patch.object(orch, "fresh_command", return_value=(["fake"], None)), \
                patch.object(config, "harness_present", return_value=True), \
                patch.object(orch, "launch"), patch.object(orch.shutil, "which", return_value="fake"), \
                patch.object(orch, "refuse_held"), patch.object(orch, "alias_names", return_value=set()):
            orch.create(config.load(), "fix-api", self.root, unnamed=True,
                        selection=({}, ("opus", "selected", ["opus"], ["fable"])))
        saved = tomllib.loads(path.read_text())
        self.assertEqual((saved["max_runs"], saved["max_gates"], saved["run_memory_max_mb"]),
                         (3, 2, 512))
        self.assertEqual(saved["defaults"],
                         {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["fable"]})

    def test_a_seat_ensure_starts_is_what_n_starts_from_too(self):
        with patch.object(orch, "select", return_value=("astra", "opus is spent", ["fable"])), \
                patch.object(config, "harness_present", return_value=True), \
                patch.object(orch, "fresh_command", return_value=(["fake"], None)), \
                patch.object(orch, "launch"), patch.object(orch, "refuse_held"), \
                patch.object(orch.usage, "collect", return_value={}), \
                patch.object(orch, "find", return_value=None):
            self.assertTrue(orch.ensure(self.cfg, "watcher", log=lambda line: None))
        self.assertEqual(config.load()["defaults"], {"orchestrator": "astra", "workers": ["fable"]})

    def test_ascii_and_phone_keep_three_columns_and_click_targets(self):
        selected = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["astra"]}
        second = ("model", config.offered(self.cfg)[1])
        with patch.object(terminal, "utf8", return_value=False), \
                patch.object(terminal, "layout_width", return_value=40):
            lines, places = menu.config_body(self.cfg, second, 2, selected, rows=())
        self.assertEqual(lines[0].split(), ["orch", "builds", "reviews"])
        self.assertTrue(all(terminal.cells(line) <= 40 for line in lines))
        for row, cells in places.values():
            want = {1} if row == ("model", selected["orchestrator"]) else {0, 1}
            if not staffing.barred_reviewer(self.cfg, row[1]):
                want.add(2)
            self.assertLessEqual(want, {cell[2] for cell in cells})
            if staffing.barred_reviewer(self.cfg, row[1]):
                self.assertNotIn(2, {cell[2] for cell in cells})
        self.assertIn("[.]", next(lines[line] for line, (row, _) in places.items()
                                  if row == second))

    def test_a_record_of_no_pool_draws_its_one_main_and_each_role_s_one_effort(self):
        legacy = {"orchestrator": "astra", "back_to": "opus", "workers": ["opus"], "reviewers": [],
                  "efforts": {"opus": {"effort": "high", "exec_effort": "turbo"}},
                  "continue_with": {"workers": ["mimo"]}}
        unused = {**legacy, role_choices.FIELD: {"orchestrator": {"gone": ["max", "low"]},
                                                 "executor": {"mimo": ["low", "high"]},
                                                 "reviewer": {"opus": ["low", "max"]}}}
        with patch.object(terminal, "layout_width", return_value=120), \
                patch.object(terminal, "utf8", return_value=True):
            lines, places = menu.config_body(self.cfg, selected=legacy, rows=())
            self.assertEqual(menu.config_body(self.cfg, selected=unused, rows=()), (lines, places))
        rows = {r[1]: terminal.plain(lines[ln], True).split() for ln, (r, _) in places.items()}
        self.assertEqual(rows["opus"], ["Opus", "5.5", "●", "━━━──", "high", "■", "─────", "turbo", "□"])
        self.assertEqual(rows["astra"], ["6", "Astra", "▒", "━━━━──", "xhigh", "□", "□", "in", "use"])
        self.assertEqual(rows["mimo"], ["MiMo", "V2.6", "Pro", "○", "▒", "━━", "high", "□"])
        self.assertEqual(rows["fable"], ["Fable", "5.1", "○", "□", "□"])

    def test_roles_the_label_cannot_make_fit_fold_under_it_on_every_narrow_width(self):
        selected = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["astra"]}
        here = ("model", "opus")
        shapes = {}
        for room in range(16, 41):
            for chosen in (selected, None):
                moves = []
                with patch.object(terminal, "layout_width", return_value=room), \
                        patch.object(terminal, "utf8", return_value=True):
                    lines, places = menu.config_body(self.cfg, here, -1, chosen, moves=moves,
                                                     scope="fix-api", rows=())
                self.assertTrue(all(terminal.cells(line) <= room for line in lines), (room, lines))
                for line, (_, cells) in places.items():     # each cell is where a click reads it
                    drawn = terminal.plain(lines[line], True)
                    for first, last, number in cells:
                        text = drawn[first - 1:last]
                        if number >= 3:
                            self.assertIn(text.split()[-1], menu.EFFORT_RANK, (room, drawn))
                        elif number >= 0:
                            self.assertIn(text.strip(), list("●○■□"), (room, drawn))
                for line, key, *_ in moves:                 # and each move finds its cell's line
                    if key[0] in ("mark", "effort"):
                        self.assertEqual(places[line][0], ("model", key[1]))
                        if chosen and key == ("mark", chosen["orchestrator"], 0):
                            self.assertNotIn(key[2], [cell[2] for cell in places[line][1]])
                        else:
                            self.assertIn(key[2], [cell[2] for cell in places[line][1]])
                mine = [line for line, (row, _) in places.items() if row == here]
                shapes[room, chosen is None] = [terminal.plain(lines[line], True) for line in mine]
        folds = [room for room in range(16, 41) if len(shapes[room, False]) > 1]
        self.assertEqual(folds, list(range(16, folds[-1] + 1)))     # every width under the first
        above = shapes[folds[-1] + 1, False]
        self.assertEqual(len(above), 1)                 # one column more: the label still gives way
        self.assertTrue(above[0].split()[1].endswith("…"), above)
        last = shapes[folds[-1], False]
        self.assertEqual(last[0].split()[1:], ["Opus", "5.5"])      # folded, the name is whole
        self.assertEqual([part.split()[:2] for part in last[1:]],
                         [["orch", "●"], ["builds", "■"], ["reviews", "□"]])
        self.assertEqual([part[0] for part in last], ["›", " ", " ", " "])    # one row, one mark
        bare = [room for room in range(16, 41) if len(shapes[room, True]) > 1]      # no marks
        self.assertEqual(bare, list(range(16, bare[-1] + 1)))
        self.assertEqual([part.split()[0] for part in shapes[bare[-1], True][1:]],
                         ["orch", "builds", "reviews"])

    def test_new_session_and_config_share_model_names_and_harness_headings(self):
        self.cfg["models"]["gpt-sol"] = {**self.cfg["models"]["astra"], "model": "gpt-6.1-sol"}
        self.cfg["providers"]["acme-cloud"] = {}
        self.cfg["models"]["keep-Case"] = {**self.cfg["models"]["opus"], "provider": "acme-cloud"}
        names = config.offered(self.cfg)
        selected = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["astra"]}
        with patch.object(terminal, "layout_width", return_value=80):
            matrix, places = menu.config_body(self.cfg, selected=selected, rows=())
        full = [config.model_name(self.cfg, name) for name in names]     # each by its full name
        self.assertEqual([terminal.ANSI.sub("", matrix[line]).strip().split("  ")[0]
                          for line, (hit, _) in places.items() if hit[0] == "model"], full)
        headings = [terminal.plain(line) for line in matrix
                    if line and not terminal.ANSI.sub("", line).startswith(" ")]
        # Acme Cloud's model under Claude Code, the harness that runs it
        self.assertEqual(headings, ["Claude Code", "Codex", "Muse Code", "Grok Build", "Antigravity", "OpenCode"])

    def test_click_chooses_its_column_instead_of_the_previous_column(self):
        selected = {"orchestrator": "opus", "workers": ["opus", "astra"],
                    "reviewers": ["opus", "astra"]}
        with patch.object(terminal, "layout_width", return_value=80), \
                patch.object(menu, "config_meters", return_value=([], {})):
            lines, places = menu.config_body(self.cfg, selected=selected, rows=())
            for name, column, before, expected in (
                    ("fable", 0, 2, ("fable", ["opus", "astra"], ["opus", "astra"])),
                    ("opus", 1, 0, ("opus", ["astra"], ["opus", "astra"])),
                    ("astra", 2, 0, ("opus", ["opus", "astra"], ["opus"]))):
                line, cells = next((line, cells) for line, (row, cells) in places.items()
                                   if row == ("model", name))
                first, last = next(cell[:2] for cell in cells if cell[2] == column)
                for col in range(first, last + 1):     # its mark is its column, all of it lit
                    click = terminal.Key("click", row=line + 3, col=col)
                    keys = [*[terminal.Key("right")] * before, click, terminal.Key("esc")]
                    picked = copy.deepcopy(selected)
                    with self.subTest(column=column, col=col), \
                            patch.object(terminal, "read_key", side_effect=keys), \
                            redirect_stdout(io.StringIO()):
                        self.assertFalse(menu.config_matrix(self.cfg, None, "abc1234",
                                                            selected=picked, born=True))
                    self.assertEqual(tuple(picked.values()), expected)

    def test_born_keeps_each_groups_marks_even_when_spent_or_empty(self):
        for workers, reviewers, providers in (
                (["opus", "astra"], ["fable", "spark"], SPENT),
                (["opus"], ["astra"], SPENT),
                (["astra"], ["opus"], SPENT),
                (["opus"], ["fable"], EVERYTHING_SPENT),
                (["opus"], [], EVERYTHING_SPENT),
                (["opus"], [], {})):
            self.cfg["defaults"].update(workers=workers.copy(), reviewers=reviewers.copy())
            with self.subTest(workers=workers, reviewers=reviewers, spent=list(providers)), \
                    patch.object(config, "load", return_value=self.cfg), \
                    patch.object(usage, "collect", return_value=providers), \
                    patch.object(orch, "choose", return_value=("astra", "selected")), \
                    patch.object(orch, "held_names", set):
                self.assertEqual(menu.born([])["selected"],
                                 {"orchestrator": "astra", "workers": workers, "reviewers": reviewers})

    def test_born_keeps_both_groups_when_no_mark_can_run_here(self):
        self.cfg["defaults"].update(workers=["opus", "astra"], reviewers=["opus", "astra"])
        for present, providers in (({"muse"}, {}),
                                   ({"codex", "muse"}, {"openai": EVERYTHING_SPENT["openai"]})):
            with self.subTest(present=present), \
                    patch.object(config, "load", return_value=self.cfg), \
                    patch.object(usage, "collect", return_value=providers), \
                    patch.object(config, "harness_present",
                                 side_effect=lambda h, *_a, **_kw: h in present) as check, \
                    patch.object(orch, "held_names", set):
                self.assertEqual(menu.born([])["selected"],
                                 {"orchestrator": "opus", "workers": ["opus", "astra"],
                                  "reviewers": ["opus", "astra"]})
                check.assert_not_called()

    def test_born_asks_no_login_about_a_model_nobody_marked(self):
        def week(cap):
            return {"meters": [{"name": name, "used": used, "exhausted": used == 100,
                                "window_secs": 604800, "resets_at": 10000 + 86400}
                               for name, used in (("weekly_all", 35), ("weekly_scoped", cap))]}

        # `n` in a seat running Opus on the usual login, where Fable's cap alone is full
        logins = {"default": week(100), "spare": week(35)}
        self.cfg["providers"]["anthropic"]["accounts"] = list(logins)
        with patch.object(config, "load", return_value=self.cfg), \
                patch.object(usage, "collect", return_value={
                    "anthropic": {**logins["default"], "accounts": logins}}), \
                patch.object(config, "active_session",
                             return_value={"orchestrator": "opus", "account": "default"}), \
                patch.object(usage.worker, "auth_ok") as asked, \
                patch.object(orch, "held_names", set):
            self.assertEqual(menu.born([])["selected"]["orchestrator"], "opus")
        asked.assert_not_called()

    def test_tab_then_esc_on_the_new_row_keeps_its_picks_spent_ones_too(self):
        picked = {"orchestrator": "opus", "workers": ["opus", "astra"],
                  "reviewers": ["opus", "astra"]}
        born = {"cfg": self.cfg, "providers": SPENT, "selected": copy.deepcopy(picked)}
        with patch.object(terminal, "read_key", side_effect=[terminal.Key("esc")]), \
                redirect_stdout(io.StringIO()):
            self.assertFalse(menu.born_models(born, None))
        self.assertEqual(born["selected"], picked)
        # what its last Enter said and which login it found to open its seat were of the row
        # before: this screen changes its marks, and signs a login in from a meter
        born.update(said="Claude Code login did not finish; no session was started",
                    opens={"opus": "spare"})
        with patch.object(terminal, "read_key", side_effect=[terminal.Key("esc")]), \
                redirect_stdout(io.StringIO()):
            self.assertFalse(menu.born_models(born, None))
        self.assertEqual((born["said"], born["opens"]), ("", {}))

    def test_with_two_logins_the_new_row_warns_of_the_one_its_seat_opens_on(self):
        def week(used):
            return {"meters": [{"name": "weekly_all", "used": used, "exhausted": used == 100,
                                "window_secs": 604800, "resets_at": 10000 + 86400}]}

        def warned(default, spare, seats):
            """Whether the row marking Opus warns once its logins have answered, and which of
            them two draws asked, where those in `seats` can open a seat."""
            logins = {"default": week(default), "spare": week(spare)}
            providers = {"anthropic": {**logins["spare"], "accounts": logins}}
            born = {"cfg": self.cfg, "providers": providers, "opens": {},
                    "selected": {"orchestrator": "opus"}}
            plugin = Mock(seat_auth=Mock(side_effect=lambda login, _provider: (login in seats, "")))
            with patch.object(staffing, "_cached_providers", return_value=providers), \
                    patch.object(orch, "harness_plugin", return_value=plugin):
                rows = menu.usage_rows(self.cfg)
                _, waits = menu.born_warning(born, rows, 10000)
                if waits:               # slower than a draw waits for them
                    waits.join()
                said, waits = menu.born_warning(born, rows, 10000)
            self.assertIsNone(waits)
            self.assertIn(said, ("", f"{config.model_name(self.cfg, 'opus')} is used up; "
                                     "this session starts on it anyway"))
            return bool(said), [call.args[0] for call in plugin.seat_auth.call_args_list]

        self.cfg["providers"]["anthropic"]["accounts"] = ["default", "spare"]
        # the login with room opens the seat wherever it can: asked once, for both draws
        self.assertEqual(warned(100, 35, {"default", "spare"}), (False, ["spare"]))
        self.assertEqual(warned(100, 35, {"default"}), (True, ["spare", "default"]))
        # logins that agree are asked nothing: whichever opens it, the row says the same
        self.assertEqual(warned(100, 100, {"default"}), (True, []))
        self.assertEqual(warned(35, 35, {"default"}), (False, []))

    def test_the_new_row_s_models_page_neither_asks_the_terminal_its_colour_nor_takes_it(self):
        born = {"cfg": self.cfg, "providers": {}, "selected": {
            "orchestrator": "opus", "workers": ["opus"], "reviewers": ["astra"]}}
        white = b"rgb:ffff/ffff/ffff"       # an answer to the ak screen's last question
        with patch.object(terminal, "_POPUP", False), patch.object(terminal, "_ANSWERED", True), \
                patch.object(terminal, "_ASKED_AT", 0.0), patch.object(terminal, "_NOTED", white), \
                patch.object(terminal, "THEME", terminal.BLACK), patch.object(terminal, "LOOK", None), \
                patch.object(terminal, "_BACKGROUND", ""), patch.object(terminal, "_keep"), \
                patch.object(terminal.time, "monotonic", return_value=terminal.TICK + 1), \
                patch.object(terminal.os, "write") as write, \
                patch.object(terminal, "read_key", side_effect=[terminal.Key("esc")]), \
                redirect_stdout(Mock(encoding="utf-8")):    # a fileno, so a question reaches os.write
            self.assertFalse(menu.born_models(born, None))
            # the answer left for the screen it goes back to
            self.assertEqual((terminal.theme(), terminal._NOTED), (terminal.BLACK, white))
        self.assertNotIn(terminal._OSC11, [call.args[1] for call in write.call_args_list])

    def test_a_click_on_a_meter_over_the_new_row_s_models_opens_it_and_starts_nothing(self):
        born = {"cfg": self.cfg, "providers": {}, "selected": {
            "orchestrator": "opus", "workers": ["opus"], "reviewers": ["astra"]}}
        meter = (["  Claude", ""], {0: (None, [(3, 25, ("usage", 1), ("usage", 1))])})
        keys = [terminal.Key("click", row=3, col=5), terminal.Key("esc")]
        with patch.object(menu, "config_meters", return_value=meter), \
                patch.object(menu, "config_subscriptions", return_value="") as opened, \
                patch.object(terminal, "read_key", side_effect=keys), \
                redirect_stdout(io.StringIO()):
            self.assertFalse(menu.born_models(born, None))
        opened.assert_called_once_with(self.cfg, None, 1)


class RoleMarksScreen(unittest.TestCase):
    def test_scrolling_reaches_the_last_model_and_clicks_use_the_scrolled_row(self):
        screen = Screen(self, rows=12, cols=40)
        screen.menu()
        screen.models()
        screen.picker()
        screen.send(DOWN * 20)
        lines = screen.picker(lambda lines: "MiMo" in highlighted(lines))
        self.assertLessEqual(len(lines), 12)
        self.assertTrue(all(terminal.cells(line) <= 40 for line in lines))
        row = lines.index(highlighted(lines)) + 1
        col = [at for at, char in enumerate(highlighted(lines)) if marks(char)][2] + 1
        # `esc back` where the key line draws it: once the mark is clicked the pointer rests on
        # it, and the key line says what that mark is
        back = next((number, line.index("esc back") + 1) for number, line in enumerate(lines, 1)
                    if "esc back" in line)
        screen.send(f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode())
        screen.picker(lambda lines: "MiMo" in highlighted(lines)
                      and marks(highlighted(lines)) == "○□■")
        row, col = back
        mark = len(screen.text())
        screen.send(f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode())
        screen.born(after=mark)                # the picks back on the row, where Enter starts
        screen.send(ENTER)
        screen.saw("<created new opus opus,astra opus,astra,mimo>")
        screen.leave()

    def test_config_reviewer_click_saves_self_pair_and_the_last_one_goes(self):
        # tall enough for Astra's row over the For line and the lines the longest full name's
        # line takes
        screen = ConfigScreen(self, workers=["opus"], cols=40, rows=27)
        lines = screen.frame()
        number, line = row(lines, "astra")
        first = next(line for line in lines if line.split()[:1] == ["orch"]).index("review") + 1
        mark = first + len(line[first - 1:]) - len(line[first - 1:].lstrip())   # its review mark
        lines = screen.click(mark, number,
                             lambda lines: marks(row(lines, "astra")[1]) == "○□■")
        self.assertEqual(screen.record()["reviewers"], ["opus", "astra"])
        # Opus reviewing itself could start, so removing Astra saves.
        lines = screen.click(mark, number,
                             lambda lines: marks(row(lines, "astra")[1]) == "○□□")
        self.assertEqual(screen.record()["reviewers"], ["opus"])
        self.assertFalse(any("no allowed" in line for line in lines))
        number, line = row(lines, "opus")
        screen.click(mark, number, lambda lines: marks(row(lines, "opus")[1]) == "●■□")
        self.assertEqual(screen.record()["reviewers"], [])
        screen.leave()

    def test_new_session_copies_explicit_defaults_and_creates_with_changed_reviewers(self):
        screen = Screen(self, reviewers=["astra"])
        screen.menu()
        screen.models()
        screen.picker()
        screen.send(DOWN + RIGHT * 4 + SPACE)   # past Opus's efforts: Opus joins reviewers
        lines = screen.picker(lambda lines: marks(highlighted(lines)) == "●■■")
        number = next(number for number, line in enumerate(lines, 1) if "6 Astra" in line)
        col = lines[2].index("review") + 2
        screen.send(LEFT * 4)                  # the click must move from orch to review
        screen.send(f"\x1b[<0;{col};{number}M\x1b[<0;{col};{number}m".encode())
        screen.picker(lambda lines: "6 Astra" in highlighted(lines)
                      and marks(highlighted(lines)) == "○■□")
        screen.send(LEFT * 2 + SPACE)          # past its build effort: Opus reviewing itself could
                                               # start, so it goes
        lines = screen.picker(lambda lines: "6 Astra" in highlighted(lines)
                              and marks(highlighted(lines)) == "○□□")
        self.assertFalse(any("no allowed" in line for line in lines))
        screen.start()
        screen.saw("<created new opus opus opus>")
        record = json.loads((screen.home / ".agentkit/state/session-new.json").read_text())
        self.assertEqual(record["reviewers"], ["opus"])
        screen.leave()


if __name__ == "__main__":
    unittest.main(verbosity=2)
