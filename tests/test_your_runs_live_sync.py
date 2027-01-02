"""`config · your runs` follows the warm server (`menu._HubWake`): its word draws the page again
over config.toml as it then reads, the last read kept while it will not
read, a mark pressed on the page staying as pressed, every other following what was read, and
the highlight on its model, nothing written; a new kept count is read with marks and highlight
kept, typed prices show at once, and moves or history writes recount nothing.  In-process."""

import os
import re
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from test_your_runs_opens_on_the_kept_count import sample_count  # noqa: E402
from agentkit import config, history, kept_count, matrix, menu, terminal, warm  # noqa: E402

DOWN, SPACE, ESC = (terminal.Key(name) for name in ("down", "space", "esc"))


class YourRunsLiveSync(Sandbox):
    def setUp(self):
        super().setUp()
        config.save(self.cfg)
        self.ours, self.theirs = socket.socketpair()     # ours: the page's hub closes it
        self.ours.setblocking(False)
        self.addCleanup(self.theirs.close)
        self.frames, self.wakes, self.counts = [], [], []
        self.teams = [{**sample_count(self.cfg)[2][0], **dict.fromkeys(("orchestrator", "executor", "reviewer"), {
            **{k: self.cfg["models"][n][k] for k in ("harness", "model")}, "name": n, "effort": "xhigh", "reviewed": True})}
            for n in ("fable", "opus", "astra")]

    def counted(self, _cfg, with_own=False):
        self.counts.append(self.teams)
        return None, None, {}, self.teams, {}, []

    def opened(self, *steps):
        """The page read off `steps`, each what read_key answers, Esc after."""
        steps = iter([*steps, lambda: ESC])

        def read_key(_timeout=None, wake=None):
            self.wakes.append(wake)
            return next(steps)()

        def frame(_title, body=(), *_a, **_kw):
            self.frames.append(list(body))
            return {}
        with patch.object(matrix, "counted", self.counted), \
                patch.object(warm, "subscribe", return_value=self.ours), \
                patch.object(terminal, "read_key", read_key), \
                patch.object(terminal, "frame", frame), \
                patch.object(terminal, "on_screen", return_value=[]), \
                patch.object(terminal, "height", return_value=40), \
                patch.object(menu, "blink"), \
                patch.dict(os.environ, {"COLUMNS": "100", "LINES": "24", "LANG": "C.UTF-8",
                                        "LC_ALL": "C.UTF-8"}):
            menu.your_runs_page.show(self.cfg)

    def woken(self, then=lambda: None):
        """A step: `then` done, the server's word sent, the wait ended on it."""
        def step():
            then()
            self.theirs.send(b".")
        return step

    def table(self, frame, heading):
        """The rows under `heading` on `frame` on one line, their columns one space apart, the
        highlighted one as `> row`."""
        at = next(n for n, line in enumerate(frame) if terminal.plain(line).startswith(heading))
        return ", ".join(" ".join(terminal.plain(row).replace("›", ">").split())
                         for row in [*frame, ""][at + 1:[*frame, ""].index("", at)])

    def test_a_selection_changed_elsewhere_redraws_at_once_over_the_marks_pressed_here(self):
        path = config.HOME / config.CONFIG_NAME
        before = path.read_text()
        config.save(self.cfg, {"orchestrator": "opus", "workers": ["fable", "opus", "astra"]})
        marked = path.read_text()
        path.write_text(before)
        # astra unmarked here as a builder; then config.toml will not read; then fable marked in it
        self.opened(*[lambda: DOWN] * 4, lambda: SPACE,
                    self.woken(lambda: path.write_text("[")),
                    self.woken(lambda: path.write_text(marked)))
        fable, opus, astra = "Fable 5.1 xhigh", "Opus 5.5 xhigh", "6 Astra xhigh"
        rows = lambda f, h: re.findall(r"(?:> )?[●○■□] .*? xhigh \d+", self.table(f, h))
        self.assertEqual([[rows(f, h) for h in ("builds", "reviews")] for f in self.frames[-2:]], [
            [[f"■ {opus} 20", f"> □ {astra} 20", f"□ {fable} 20"], [f"■ {opus} 20", f"■ {astra} 20", f"□ {fable} 20"]],
            [[f"■ {fable} 20", f"■ {opus} 20", f"> □ {astra} 20"], [f"■ {fable} 20", f"■ {opus} 20", f"■ {astra} 20"]]])
        self.assertEqual(path.read_text(), marked)
        self.assertIs(self.wakes[0], self.ours)
        self.assertEqual(len(self.counts), 1)

    def test_a_pool_reordered_elsewhere_reorders_its_rows(self):
        path = config.HOME / config.CONFIG_NAME
        text, pool = path.read_text(), ['opus = ["xhigh"]', 'astra = ["xhigh"]']

        def held(pool):
            path.write_text(f"{text}\n[defaults.role_choices]\norchestrator = {{ {', '.join(pool)} }}\n")
        held(pool)
        self.opened(self.woken(lambda: held(pool[::-1])))
        self.assertEqual([re.findall(r"(?:> )?[●○] .*? xhigh \d+", self.table(f, "orchestrates")) for f in self.frames], [
            ["> ● Opus 5.5 xhigh 20", "● 6 Astra xhigh 20", "○ Fable 5.1 xhigh 20"],
            ["● 6 Astra xhigh 20", "> ● Opus 5.5 xhigh 20", "○ Fable 5.1 xhigh 20"]])

    def test_unmarking_the_builder_hides_the_usage_note_without_moving_the_tables(self):
        kept_count.write(*sample_count(self.cfg)[1:])
        self.opened(lambda: DOWN, lambda: SPACE)
        self.assertEqual([any("* Usage" in line for line in frame)
                          for frame in self.frames], [True, True, False])
        self.assertEqual(len({n for frame in self.frames for n, line in enumerate(frame)
                              if "orchestrates " in line}), 1)

    def test_new_kept_count_and_typed_price_redraw_without_recounting_on_moves(self):
        provider, plans, teams, worked = sample_count(self.cfg, 20, 100)
        kept_count.write(plans, teams, worked)
        path, wal = config.HOME / config.CONFIG_NAME, Path(f"{history.path()}-wal")
        priced = path.read_text() + f"\n[money.paid.USD.{provider}]\npro = 260\n"
        self.opened(lambda: DOWN, lambda: SPACE,
                    self.woken(lambda: (config.runs_moved_path().touch(), wal.write_bytes(b"run"))),
                    self.woken(lambda: path.write_text(priced)),
                    self.woken(lambda: kept_count.write(*sample_count(self.cfg, 25, 100)[1:])),
                    self.woken(lambda: kept_count.path().write_text("{bad")))
        self.assertEqual((len(self.counts), hasattr(menu, "runs_mark")), (0, False))
        self.assertIn("$3.00", self.table(self.frames[4], "builds"))
        for frame in self.frames[-2:]:
            self.assertTrue(all(w in self.table(frame, "builds") for w in ("25", "$2.40", "> □ Opus 5.5 xhigh")))


if __name__ == "__main__":
    unittest.main()
