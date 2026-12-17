"""`c` draws each role's marked efforts (`role_choices.marked`) in its visible cells. Offline."""

from contextlib import redirect_stdout
import copy, io, re, sys, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, menu, orch, role_choices, terminal
from agentkit.role_choices import FIELD
from fixtures.sandbox import Sandbox
from test_config_matrix import CHILD, DOWN, RIGHT, SPACE, Screen

ROLES = tuple(config.ROLE_EFFORTS)
SHAPES = [(width, utf8) for width in (120, 40) for utf8 in (True, False)]
EVERY = ["low", "medium", "high", "xhigh", "max"]


def with_token_notice(**record):
    return CHILD.replace("usage.collect =", f"""
from agentkit import watch
watch.token_standing = lambda: "claude worker token expires 2027-01-03 (in 18 days)"
config.update_session(session, **{record!r})
usage.collect =""", 1)


class ConfigBodyHelpers(Sandbox):
    def draw(self, selected, width, utf8, scope=None, providers=None, moves=None):
        with patch.object(terminal, "layout_width", return_value=width), \
                patch.object(terminal, "utf8", return_value=utf8), \
                patch.object(role_choices, "marked", wraps=role_choices.marked) as marked:
            lines, places = menu.config_body(self.cfg, ("model", "opus"), 0, selected,
                                             providers=providers, moves=moves, scope=scope, rows=())
        self.assertEqual(marked.call_count, len(ROLES) if selected else 0)
        self.assertTrue(all(terminal.cells(line) <= width for line in lines), lines)
        rows, cells, row_lines = {}, {}, {}
        for line, ((_, name), spans) in places.items():
            drawn = terminal.plain(lines[line], True)
            rows.setdefault(name, []).append(drawn)
            row_lines.setdefault(name, []).append(line)
            for first, last, number in spans:
                cells[name, number] = drawn[first - 1:last].strip()
        self.assertEqual(len({drawn[0][2:].split("  ")[0] for drawn in rows.values()}),
                         len({config.model_name(self.cfg, name) for name in rows}))
        for name, drawn in rows.items():
            self.assertNotEqual(drawn[0][2], "…", drawn)
            mine = row_lines[name]
            folded = len(mine) > 1 and not places[mine[0]][1]
            heads = [part.split()[0] for part in (drawn[1:4] if folded else ())]
            self.assertEqual(len(heads), len(orch.ROLE_HEADS) if folded else 0, drawn)
            self.assertTrue(all(head[0] != "…" and role.startswith(head.rstrip("…"))
                                for role, head in zip(orch.ROLE_HEADS, heads)), drawn)
            self.assertTrue(all(not places[ln][1] for ln in mine[4 if folded else 1:]), drawn)
        return (lines, places), rows, cells

    def shapes(self, record, scope=None, providers=None):
        drawn = []
        for width, utf8 in SHAPES:
            before = copy.deepcopy(record)
            page, *rest = self.draw(record, width, utf8, scope, providers)
            self.assertEqual((self.draw(record, width, utf8, scope, providers)[0], record),
                             (page, before), (width, utf8))
            drawn.append((width, utf8, page, *rest))
        return drawn

    def has_note(self, page, name, word="in use"):
        lines, places = page
        mine = [line for line, (row, _) in places.items() if row == ("model", name)]
        folded = len(mine) > 1 and not places[mine[0]][1]
        words = [w for i in (range(4) if folded else (0,))
                 for w in terminal.plain(lines[mine[i]], True).rsplit("  ", 1)[-1].split(" · ")]
        for line in mine[4 if folded else 1:]:
            text = terminal.plain(lines[line], True)
            self.assertTrue(not places[line][1] and text.startswith("    "), text)
            words.extend(text[4:].split(" · "))
        return word in words

    def single(self, name, word, width, utf8):
        levels = menu.effort_levels(self.cfg["models"][name], self.cfg)
        with patch.object(terminal, "utf8", return_value=utf8):
            bar = terminal.plain("".join(terminal.effort_cells(
                len(levels), levels.index(word) + 1 if word in levels else 0)), True)
        return [bar, word] if width > 40 else [word]


class ConfigEffortWords(ConfigBodyHelpers):

    def test_one_model_takes_two_efforts_in_every_role_at_once(self):
        record = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["opus"],
                  FIELD: {role: {"opus": ["high", "xhigh"]} for role in ROLES}}
        self.assertEqual(menu.config_columns(self.cfg, record, "opus"), menu.CONFIG_ORDER)
        for width, utf8, _, rows, cells in self.shapes(record):
            for number in (3, 4, 5):
                self.assertEqual(cells["opus", number], "high + xhigh", (width, utf8))
            self.assertEqual(len(rows["opus"]), 4 if width == 40 else 1)

    def test_each_role_draws_its_own_and_a_lone_scalar_keeps_its_bar(self):
        record = {"orchestrator": "opus", "workers": ["opus", "astra"], "reviewers": ["astra"],
                  "efforts": {"astra": {"effort": "xhigh", "review_effort": "low"}},
                  FIELD: {"orchestrator": {"opus": ["max"]},
                          "executor": {"opus": EVERY, "astra": ["high", "xhigh"]}}}
        for width, utf8, _, _, cells in self.shapes(record):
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
        for width, utf8, _, rows, cells in self.shapes(lone):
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
            for width, _, _, _, cells in self.shapes(record):
                self.assertEqual(cells["opus", 4].split()[-1] if width > 40 else cells["opus", 4],
                                 word if width > 40 else folded)

    def test_bar_level_clicks_count_only_visible_levels_and_combinations_or_counts_step(self):
        wide = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["opus"],
                FIELD: {"executor": {"opus": ["high", "xhigh"]}}}
        compact = {"orchestrator": "opus", "workers": ["opus"], FIELD: {"executor": {"opus": EVERY}}}
        for width, record, col, offset, key, want in (
                (120, wide, 3, 0, "effort", "low"), (120, wide, 3, 5, "effort", "max"),
                (120, wide, 4, 0, "exec_effort", "max"), (40, compact, 4, 0, "exec_effort", "max")):
            picked = copy.deepcopy(record)
            with self.subTest(width=width, col=col, offset=offset), \
                    patch.object(terminal, "layout_width", return_value=width), \
                    patch.object(terminal, "height", return_value=40), \
                    patch.object(terminal, "utf8", return_value=True), \
                    patch.object(menu, "config_meters", return_value=([], {})):
                _, places = menu.config_body(self.cfg, selected=record, rows=())
                line, first = next((ln, s) for ln, (r, cs) in places.items()
                                   if r == ("model", "opus") for s, _, n in cs if n == col)
                keys = [terminal.Key("click", row=line + 3, col=first + offset), terminal.Key("esc")]
                with patch.object(terminal, "read_key", side_effect=keys), redirect_stdout(io.StringIO()):
                    menu.config_matrix(self.cfg, None, "abc1234", selected=picked, born=True)
            self.assertEqual(picked["efforts"]["opus"][key], want)

    def test_a_row_too_wide_for_its_words_and_multiword_click(self):
        record = {"orchestrator": "astra", "back_to": "opus", "workers": ["astra"],
                  FIELD: {role: {"astra": [*EVERY, "ultra"]} for role in ROLES[1:]}}
        for width, utf8, page, rows, cells in self.shapes(record):
            self.assertTrue(self.has_note(page, "astra"), (width, utf8))
            if width > 40:
                self.assertEqual((len(rows["astra"]), rows["astra"][0].endswith("in use")), (2, False))
                self.assertEqual(cells["astra", 5], " + ".join([*EVERY, "ultra"]))
        child = CHILD.replace("usage.collect =", "if session:\n    config.update_session(session, "
                              "role_choices={'executor': {'opus': ['high', 'xhigh']}})\nusage.collect =", 1)
        screen = Screen(self, workers=["opus"], child=child, cols=40, rows=100)
        number, line = next((n, ln) for n, ln in enumerate(screen.frame(), 1) if "high + xhigh" in ln)
        col = line.index("high + xhigh") + 1
        screen.through(f"\x1b[<0;{col};{number}M\x1b[<0;{col};{number}m".encode())
        screen.leave()
        self.assertEqual(screen.record()["efforts"]["opus"]["exec_effort"], "max")

    def test_wrapped_status_paging_hides_offscreen_edits_and_bar_click_survives_resize(self):
        wide = {"orchestrator": {"opus": ["xhigh"], "fable": EVERY}, "executor": {"fable": EVERY}}
        for cols, rows, workers, seq, downs, extra in (
                (40, 11, ["opus"], RIGHT, (), {}), (40, 12, ["opus"], RIGHT * 5, (1,), {}),
                (65, 10, ["opus"], RIGHT * 5, (1,), {}),
                (48, 11, ["opus", "fable"], RIGHT * 3, (1, 2), {}),
                (48, 11, ["opus", "fable"], RIGHT * 3, (1, 2), wide)):
            child = with_token_notice(orchestrator="fable", back_to="opus", reviewers=["fable"],
                                      role_choices={"reviewer": {"fable": EVERY}, **extra})
            for count in downs or (0,):
                screen = Screen(self, workers=workers, child=child, cols=cols, rows=rows)
                screen.frame()
                shown = screen.through(seq)
                if not downs:
                    self.assertTrue(any("Fab" in line and "xhigh" in line for line in shown), shown)
                    screen.leave()
                    continue
                if cols == 48:
                    self.assertEqual(shown.lit[1], "max" if extra else "xhigh")
                frame = screen.through(DOWN * count)
                self.assertTrue(frame.lit is None and "step" not in frame[-1])
                self.assertTrue(count != downs[-1] or any("in use" in line for line in frame), frame)
                screen.through(SPACE + b"w")
                after = screen.through(DOWN) if cols == 65 else ()
                screen.leave()
                fable = screen.record()["efforts"]["fable"]
                self.assertEqual((fable.get("exec_effort", fable["effort"]), "review_effort" in fable,
                                  "continue_with" in screen.record()), ("xhigh", False, False))
                self.assertTrue(cols != 65 or any("Opus" in line for line in after), after)
        word = "adaptive-extended-reasoning-mode"
        resized = CHILD.replace("usage.collect =", (
            f"import fcntl, struct, termios\nconfig.update_session(session, reviewers=[], "
            f"efforts={{'opus': {{'effort': 'xhigh', 'exec_effort': {word!r}}}}})\n"
            "read_key = terminal.read_key\nterminal.read_key = lambda *a, **k: ((p := read_key(*a, **k)), "
            "p and p.name == 'click' and fcntl.ioctl(sys.stdin.fileno(), termios.TIOCSWINSZ, "
            "struct.pack('HHHH', 50, 40, 0, 0)))[0]\nusage.collect ="), 1)
        screen = Screen(self, workers=["opus"], child=resized, cols=120, rows=50)
        number, line = next((n, ln) for n, ln in enumerate(screen.frame(), 1) if word in ln)
        col = re.search(r"[━─]+(?= +" + word + ")", line).start() + 2
        screen.through(f"\x1b[<0;{col};{number}M\x1b[<0;{col};{number}m".encode())
        screen.leave()
        self.assertEqual(screen.record()["efforts"]["opus"]["exec_effort"], "medium")


if __name__ == "__main__":
    unittest.main(verbosity=2)
