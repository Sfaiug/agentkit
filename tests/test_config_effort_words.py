"""`c` draws each role's marked efforts (`role_choices.marked`) in its visible cells. Offline."""

from contextlib import redirect_stdout
import copy, io, re, sys, unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, menu, orch, role_choices, terminal
from agentkit.role_choices import FIELD
from fixtures.sandbox import Sandbox
from test_config_matrix import CHILD, DOWN, RIGHT, Screen

ROLES = tuple(config.ROLE_EFFORTS)
SHAPES = [(width, utf8) for width in (120, 40) for utf8 in (True, False)]
EVERY = ["low", "medium", "high", "xhigh", "max"]


class ConfigEffortWords(Sandbox):
    def draw(self, selected, width, utf8, scope=None):
        moves = []
        with patch.object(terminal, "layout_width", return_value=width), \
                patch.object(terminal, "utf8", return_value=utf8), \
                patch.object(role_choices, "marked", wraps=role_choices.marked) as marked:
            lines, places = menu.config_body(self.cfg, ("model", "opus"), 0, selected,
                                             moves=moves, scope=scope, rows=())
        self.assertEqual(marked.call_count, len(ROLES) if selected else 0)
        self.assertTrue(all(terminal.cells(line) <= width for line in lines), lines)
        rows, cells = {}, {}
        for line, ((_, name), spans) in places.items():
            drawn = terminal.plain(lines[line], True)
            rows.setdefault(name, []).append(drawn)
            for first, last, number in spans:
                cells[name, number] = drawn[first - 1:last].strip()
        labels = {drawn[0][2:].split("  ")[0] for drawn in rows.values()}
        self.assertEqual(len(labels), len({config.model_name(self.cfg, name) for name in rows}))
        for drawn in rows.values():
            self.assertNotEqual(drawn[0][2], "…", drawn)
            roles = drawn[1:-1] if len(drawn) in (2, 5) else drawn[1:]
            heads = [part.split()[0] for part in roles]
            self.assertIn(len(heads), (0, len(orch.ROLE_HEADS)), drawn)
            self.assertTrue(all(head[0] != "…" and role.startswith(head.rstrip("…"))
                                for role, head in zip(orch.ROLE_HEADS, heads)), drawn)
        marks = {(n, num): g for _, (k, n, num), g, *_ in moves if k == "mark"}
        return (lines, places), rows, cells, marks

    def shapes(self, record, scope=None):
        drawn = []
        for width, utf8 in SHAPES:
            before = copy.deepcopy(record)
            page, *rest = self.draw(record, width, utf8, scope)
            self.assertEqual(self.draw(record, width, utf8, scope)[0], page, (width, utf8))
            self.assertEqual(record, before)
            drawn.append((width, utf8, page, *rest))
        return drawn

    def has_note(self, page, name, word="in use"):
        lines, places = page
        mine = [line for line, (row, _) in places.items() if row == ("model", name)]
        last = terminal.plain(lines[mine[-1]], True)
        if len(mine) in (2, 5):
            return (not places[mine[-1]][1] and last.startswith("    ")
                    and word in last[4:].split(" · "))
        return word in last.rsplit("  ", 1)[-1].split(" · ")

    def single(self, name, word, width, utf8):
        levels = menu.effort_levels(self.cfg["models"][name], self.cfg)
        with patch.object(terminal, "utf8", return_value=utf8):
            bar = terminal.plain("".join(terminal.effort_cells(
                len(levels), levels.index(word) + 1 if word in levels else 0)), True)
        return [bar, word] if width > 40 else [word]

    def test_one_model_takes_two_efforts_in_every_role_at_once(self):
        record = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["opus"],
                  FIELD: {role: {"opus": ["high", "xhigh"]} for role in ROLES}}
        self.assertEqual(menu.config_columns(self.cfg, record, "opus"), menu.CONFIG_ORDER)
        for width, utf8, _, rows, cells, _ in self.shapes(record):
            for number in (3, 4, 5):
                self.assertEqual(cells["opus", number], "high + xhigh", (width, utf8))
            self.assertEqual(len(rows["opus"]), 4 if width == 40 else 1)

    def test_each_role_draws_its_own_and_a_lone_scalar_keeps_its_bar(self):
        record = {"orchestrator": "opus", "workers": ["opus", "astra"], "reviewers": ["astra"],
                  "efforts": {"astra": {"effort": "xhigh", "review_effort": "low"}},
                  FIELD: {"orchestrator": {"opus": ["max"]},
                          "executor": {"opus": EVERY, "astra": ["high", "xhigh"]}}}
        for width, utf8, _, _, cells, _ in self.shapes(record):
            shape = width, utf8
            self.assertEqual(cells["opus", 3].split(), self.single("opus", "max", *shape))
            self.assertEqual(cells["opus", 4],
                             " + ".join(EVERY) if width > 40 else "5 efforts", shape)
            self.assertEqual(cells["astra", 4], "high + xhigh", shape)
            self.assertEqual(cells["astra", 5].split(), self.single("astra", "low", *shape))
            self.assertNotIn(("astra", 3), cells)

    def test_wide_efforts_and_lone_model_keep_distinct_names_and_heads(self):
        self.cfg["models"]["fable-new"] = {**self.cfg["models"]["fable"], "model": "claude-fable-5-2"}
        for record in ({"orchestrator": "opus", "workers": ["opus"],
                        FIELD: {"executor": {"opus": ["high", "xhigh"]}}},
                       {"orchestrator": "spark", "workers": ["spark"], "reviewers": ["spark"],
                        FIELD: {"executor": {"spark": ["minimal", "medium", "low", "xhigh"]}}}):
            self.shapes(record)
        self.cfg["models"] = {"opus": dict(self.cfg["models"]["opus"], effort="xhigh")}
        lone = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["opus"],
                FIELD: {"executor": {"opus": ["high", "xhigh"]}}}
        for width, utf8, _, rows, cells, _ in self.shapes(lone):
            self.assertEqual(cells["opus", 3].split(), self.single("opus", "xhigh", width, utf8))
            self.assertEqual(cells["opus", 4], "high + xhigh", (width, utf8))
            self.assertEqual(cells["opus", 5].split(), self.single("opus", "xhigh", width, utf8))
            if width == 40:
                self.assertEqual((len(rows["opus"]), rows["opus"][0][2:]), (4, "Opus 5.5"))

    def test_a_lone_word_too_wide_for_even_a_fold_says_how_many(self):
        word = "adaptive-extended-reasoning-mode"
        self.cfg["models"]["opus"]["exec_effort"] = word
        marked = {"orchestrator": "opus", "workers": ["opus"], FIELD: {"executor": {"opus": [word]}}}
        for record, folded in ((marked, "1 effort"), (None, word)):
            for width, _, _, _, cells, _ in self.shapes(record):
                self.assertEqual(cells["opus", 4].split()[-1] if width > 40 else cells["opus", 4],
                                 word if width > 40 else folded)

    def test_bar_level_clicks_count_only_visible_levels_and_combinations_or_counts_step(self):
        wide = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["opus"],
                FIELD: {"executor": {"opus": ["high", "xhigh"]}}}
        compact = {"orchestrator": "opus", "workers": ["opus"], FIELD: {"executor": {"opus": EVERY}}}
        cases = ((120, wide, 3, 0, "effort", "low"),
                 (120, wide, 3, 5, "effort", "max"),
                 (120, wide, 4, 0, "exec_effort", "max"),
                 (40, compact, 4, 0, "exec_effort", "max"))
        for width, record, col, offset, key, want in cases:
            with self.subTest(width=width, col=col, offset=offset), \
                    patch.object(terminal, "layout_width", return_value=width), \
                    patch.object(terminal, "height", return_value=40), \
                    patch.object(terminal, "utf8", return_value=True), \
                    patch.object(menu, "config_meters", return_value=([], {})):
                _, places = menu.config_body(self.cfg, selected=record, rows=())
                line, first = next((ln, start) for ln, (row, cells) in places.items()
                                   if row == ("model", "opus")
                                   for start, _, number in cells if number == col)
                picked = copy.deepcopy(record)
                keys = [terminal.Key("click", row=line + 3, col=first + offset),
                        terminal.Key("esc")]
                with patch.object(terminal, "read_key", side_effect=keys), \
                        redirect_stdout(io.StringIO()):
                    menu.config_matrix(self.cfg, None, "abc1234", selected=picked, born=True)
                self.assertEqual(picked["efforts"]["opus"][key], want)

    def test_a_row_too_wide_for_its_words_and_multiword_click(self):
        record = {"orchestrator": "astra", "back_to": "opus", "workers": ["astra"],
                  FIELD: {role: {"astra": [*EVERY, "ultra"]} for role in ROLES[1:]}}
        for width, utf8, page, rows, cells, _ in self.shapes(record):
            self.assertTrue(self.has_note(page, "astra"), (width, utf8))
            if width > 40:
                self.assertEqual(len(rows["astra"]), 2)
                self.assertFalse(rows["astra"][0].endswith("in use"))
                self.assertEqual(cells["astra", 5], " + ".join([*EVERY, "ultra"]))
        child = CHILD.replace("usage.collect =", "if session:\n    config.update_session(session, "
                              "role_choices={'executor': {'opus': ['high', 'xhigh']}})\n"
                              "usage.collect =", 1)
        screen = Screen(self, workers=["opus"], child=child, cols=40, rows=100)
        number, line = next((n, ln) for n, ln in enumerate(screen.frame(), 1) if "high + xhigh" in ln)
        col = line.index("high + xhigh") + 1
        screen.through(f"\x1b[<0;{col};{number}M\x1b[<0;{col};{number}m".encode())
        screen.leave()
        self.assertEqual(screen.record()["efforts"]["opus"]["exec_effort"], "max")

    def test_wrapped_status_is_reachable_on_one_line_page_and_bar_click_survives_resize(self):
        one_line = CHILD.replace(
            "usage.collect =", "from agentkit import watch\n"
            "watch.token_standing = lambda: 'claude worker token expires 2027-01-03 (in 18 days)'\n"
            "config.update_session(session, orchestrator='fable', back_to='opus', "
            "reviewers=['fable'], role_choices={'reviewer': {'fable': "
            f"{EVERY!r}}}}})\nusage.collect =", 1)
        screen = Screen(self, workers=["opus"], child=one_line, cols=65, rows=10)
        frames = [screen.frame(), *(screen.through(RIGHT) for _ in range(5)), screen.through(DOWN)]
        after = screen.through(DOWN)
        screen.leave()
        self.assertTrue(any("in use" in line for line in frames[-1]), frames[-1])
        self.assertTrue(any("Opus" in line for line in after), after)

        word = "adaptive-extended-reasoning-mode"
        resized = CHILD.replace("usage.collect =", f"""
import fcntl, struct, termios
config.update_session(session, reviewers=[], efforts={{"opus": {{"effort": "xhigh", "exec_effort": {word!r}}}}})
read_key = terminal.read_key
def resize_after_click(*args, **kwargs):
    pressed = read_key(*args, **kwargs)
    if pressed and pressed.name == "click":
        fcntl.ioctl(sys.stdin.fileno(), termios.TIOCSWINSZ, struct.pack("HHHH", 50, 40, 0, 0))
    return pressed
terminal.read_key = resize_after_click
usage.collect =""", 1)
        screen = Screen(self, workers=["opus"], child=resized, cols=120, rows=50)
        number, line = next((n, ln) for n, ln in enumerate(screen.frame(), 1) if word in ln)
        bar = re.search(r"[━─]+(?= +" + word + ")", line)
        col = bar.start() + 2
        screen.through(f"\x1b[<0;{col};{number}M\x1b[<0;{col};{number}m".encode())
        screen.leave()
        self.assertEqual(screen.record()["efforts"]["opus"]["exec_effort"], "medium")


if __name__ == "__main__":
    unittest.main(verbosity=2)
