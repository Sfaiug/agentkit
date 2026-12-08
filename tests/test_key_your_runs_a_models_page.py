"""Enter (or a click on `⏎ open`) on a row of `config · your runs` opens that model's own page,
every pair of models in the two other roles it worked with side by side over the ledger's window
(ignoring the team now): most tasks first then by the pairs' names, each pair below 20 tasks
showing its tasks alone, an orchestrator's page leaving out the seat columns (`in the end`,
`answers in`, `left out`), a team with no reviewer reading `reviewed by none`, a model with no
task reading `No task yet`; Esc (or a click on `esc back`) returns to `your runs` with the
highlight on that row and config.toml untouched.

Black-box: `AK_BIN` in a terminal in every colour over histories written as
tests/test_key_models_own_tables.py writes its own, with a dead proxy, the highlight read as
tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal
from test_key_models_json_counts_tasks_by_team import FAILED, history, run
from test_key_models_own_tables import reviews
from test_key_your_runs_highlight import COLOURED, read, rested
from test_key_your_runs_screen import KEYS, body_lines, last_line

MODELS = {"nova": {"harness": "claude", "label": "Acme Max"},
          "bolt": {"harness": "codex", "model": "bolt-3", "effort": "max"},
          "crux": {"harness": "codex", "model": "crux-2", "effort": "medium"},
          "echo": {"harness": "codex"}}
# Teams across the ledger window: echo (not in the team now), the team now, unrecorded nova,
# a small pair below 20 tasks with no reviewer, and gale building (not on bolt's page)
TEAMS = [("echo", 30, 21, {"reviewer": "echo"}),
         ("now", 24, 18, {}),
         ("unrecorded", 20, 5, {"orchestrator_effort": None}),
         ("few", 3, 2, {"reviewer": None, "rounds_used": 0, "reviewer_seconds": 0}),
         ("gale", 20, 10, {"executor": "gale", "executor_effort": "high"})]
HEAD = "agentkit · config · your runs · new seats"
BACK = "  esc back"

BOLT_WIDE = [
    f"WHO IT WORKED WITH{' ' * 40}tasks  went live  passed 1st review  reviews    time  usage",
    "orchestrated by Acme Max high, reviewed by Echo medium       30        70%                50%      1.8   3.9 h      -",
    "orchestrated by Acme Max high, reviewed by Crux 2 medium     24        75%                54%      1.7   3.7 h      -",
    "orchestrated by Acme Max, reviewed by Crux 2 medium          20        25%                15%      2.6  11.0 h      -",
    "orchestrated by Acme Max high, reviewed by none               3",
]

def home_of(teams, extra=None, workers=("bolt",)):
    """A Home of MODELS (plus `extra`), nova orchestrating, `workers` building and crux reviewing,
    holding `teams`' tasks."""
    home = Home()
    fakeadapter.install(home, claude="pass", codex="pass")
    akconfig.write(home, {**MODELS, **(extra or {})}, orchestrator="nova",
                   workers=list(workers), reviewers=["crux"])
    runs = [run(f"fix-{name}-{n}", n / 24, **fields, **({} if n < live else FAILED))
            for name, tasks, live, fields in teams for n in range(tasks)]
    reviewed = [review for name, tasks, live, fields in teams if fields.get("reviewer", "crux")
                for n in range(tasks) for review in reviews(f"fix-{name}-{n}", n, n < live)]
    history(home, runs, reviewed)
    return home


def settled(term, rows, body, tail, *keys, head=""):
    """`keys` pressed, `term`'s lines plain once the highlight rests on `rows` over `body` with
    key line `tail` and header starting with `head`."""
    if keys:
        term.keys(*keys)
    reads = []
    term.wait(lambda _: reads.append(read(term.screen(colours=True)))
              or (reads[-1][1], body_lines(reads[-1][0]), last_line(reads[-1][0]))
              == (rows, body, tail) and reads[-1][0][0].startswith(head))
    return reads[-1][0]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsAModelsPage(unittest.TestCase):
    def open(self, home, size=(120, 30)):
        """`Your runs` on `c` over `home`, drawn in every colour on `size`."""
        self.addCleanup(home.close)
        term = Terminal(home, size=size, env=COLOURED)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("agentkit · config")
        term.keys(*["Down"] * 20, "Enter")
        term.wait(lambda screen: "REVIEWER" in screen and "p models" in screen)
        return term

    def test_enter_on_a_builder_shows_its_pairs_and_esc_returns_to_its_row(self):
        home = home_of(TEAMS)
        written = (home.path / ".agentkit/config.toml").read_bytes()
        term = self.open(home)
        shown, _ = read(term.screen(colours=True))
        self.assertEqual(last_line(shown), KEYS)
        bolt = next(line for line in shown if line.startswith("■ Bolt 3 max"))
        rested(term, [bolt], body_lines(shown), "Down", "Down")
        settled(term, [], BOLT_WIDE, BACK, "Enter", head=f"{HEAD} · Bolt 3 max as builder")
        returned = rested(term, [bolt], body_lines(shown), "Escape")
        self.assertEqual(last_line(returned), KEYS)
        # a click on `⏎ open` does what Enter does, and a click on `esc back` returns
        row, col = returned.index(KEYS) + 1, KEYS.index("⏎ open") + 1
        term.type(f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m")
        opened = settled(term, [], BOLT_WIDE, BACK, head=f"{HEAD} · Bolt 3 max as builder")
        back_row, back_col = opened.index(BACK) + 1, BACK.index("esc back") + 1
        term.type(f"\x1b[<0;{back_col};{back_row}M\x1b[<0;{back_col};{back_row}m")
        rested(term, [bolt], body_lines(shown))
        self.assertEqual((home.path / ".agentkit/config.toml").read_bytes(), written)

    def test_an_orchestrator_page_names_its_builders_and_reviewers_without_seat_columns(self):
        # 20 tasks each for `reviewed by none` and `gale`: tied on tasks, ordered by pair name
        teams = [*TEAMS[:2],
                 ("alone", 20, 15, {"reviewer": None, "rounds_used": 0, "reviewer_seconds": 0}),
                 TEAMS[4]]
        home = home_of(teams, extra={"idle": {"harness": "codex", "effort": "high"}},
                       workers=("bolt", "idle"))
        term = self.open(home)
        shown, _ = read(term.screen(colours=True))
        nova = next(line for line in shown if line.startswith("● Acme Max high"))
        rested(term, [nova], body_lines(shown))
        orch_body = [
            f"WHO IT WORKED WITH{' ' * 30}tasks  went live   time  usage",
            "built by Bolt 3 max, reviewed by Echo medium       30        70%  3.9 h      -",
            "built by Bolt 3 max, reviewed by Crux 2 medium     24        75%  3.7 h      -",
            "built by Bolt 3 max, reviewed by none              20        75%  3.0 h      -",
            "built by gale high, reviewed by Crux 2 medium      20        50%  5.5 h      -",
        ]
        opened = settled(term, [], orch_body, BACK, "Enter",
                         head=f"{HEAD} · Acme Max high as orchestrator")
        text = "\n".join(opened)
        for absent in ("in the end", "answers in", "left out"):
            self.assertNotIn(absent, text)
        # Esc returns to nova; opening a model with no task reads `No task yet`
        rested(term, [nova], body_lines(shown), "Escape")
        idle = next(line for line in shown if line.startswith("■ Idle high"))
        rested(term, [idle], body_lines(shown), "Down", "Down")
        settled(term, [], ["No task yet"], BACK, "Enter", head=f"{HEAD} · Idle high as builder")


if __name__ == "__main__":
    unittest.main()
