"""Each machine's row on `config · machines` says how full its processor and memory are and what
storage it has left, or why it takes no work, what holds it back in the warning colour, then has
two marks (`■`/`□` under UTF-8, `#`/`-` under ASCII): `builds` on where `machines.work` holds
`turns` and `tests` where it holds `tests`, in the light's accent or dim.  A stand-in that is not a
listed machine has no marks.  The light moves no row, and on a
narrower screen columns go, never a name or its marks.  Under the table stands the lit machine's
history, for a day, a week or a month.
←→ or a click light a lit row's mark, and Space or a click then turns it; Enter does nothing there.

Black-box: AK_BIN under a terminal in a temporary HOME with invented machines and recorded
readings, the home's clocks from AK_NOW (`wall seconds-since-boot boot`).  No machine is asked
while drawing.
"""

from pathlib import Path
import json
import re
import socket
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import ink, look, plain, settled
from fixtures.akterm import Terminal
from test_key_one_highlight import click, point

TOLD = "1789000000 50000 acme-boot-1"      # the home's clocks at the stand-in's request
LATER = "1789000180 50180 acme-boot-1"     # three minutes on, as the page is drawn
AT = 1789000000 - 60                       # the tick that last read each machine
ASCII = {"LANG": "C", "LC_ALL": "C", "NO_COLOR": "1"}
TABLE = """\
            processor         memory           storage free  a test takes
this one    ━━━━━━━━━━  124%  ━━━━━─────  48%        111 GB        11 min  ■ builds  ■ tests
acme-linux  ━─────────   12%  ━━━━━━━━━╸  94%          9 GB         6 min  ■ builds  □ tests
acme-mac    not answering since 10 Sep 00:25          50 GB             –  □ builds  ■ tests
acme-idle   never answered                                              –  □ builds  □ tests
acme-vm     stand-in · copy 3m old · takes over when this one stops
"""


def reading(system, cores, memory, free, load, disk, answered=True, **said):
    """A machine's record: two checks a minute apart, the first answered."""
    return {"checks": [[AT - 60, True], [AT, answered]], "said": {
        "at": AT, "system": system, "processor": "arm64", "cores": cores,
        "memory_mb": memory * 1024, "free_mb": free * 1024, "load": load,
        "disk_free_mb": disk * 1024, "disk_mb": 102400, "battery": system == "macOS", "power": 1,
        **said}}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class OneTable(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass")
        self.config = akconfig.write(
            home, ["fable"],
            extra='[machines.acme-linux]\nwork = ["turns"]\n'
                  '[machines.acme-mac]\nwork = ["tests"]\n'
                  '[machines.acme-idle]\nwork = []\n')
        home.write(".agentkit/state/machines.json", {
            "this one": reading("Linux", 18, 40, 20.8, 22.32, 150, host_free_mb=111 * 1024),
            "acme-linux": reading("Linux", 8, 16, 1, 0.96, 9),
            "acme-mac": reading("macOS", 4, 8, 6, 1.0, 50, False, lid_closed=1)})
        home.write(".agentkit/state/your-runs.json", {
            "tests": {socket.gethostname(): 660, "acme-linux": 360.4}})
        home.env["AK_NOW"] = TOLD
        began = home.ak("standby", "--began")
        self.assertEqual(began.code, 0, began.out + began.err)
        done = home.ak("standby", "--copied", "acme-vm", *began.out.split(), "yes")
        self.assertEqual(done.code, 0, done.out + done.err)

    def open_page(self, *, env=None):
        """Open `config · machines` and wait until all rows are drawn."""
        sep = " - " if env and env.get("LC_ALL") == "C" else " · "
        self.term = Terminal(self.home, size=(120, 40),
                             env={"AK_NOW": LATER, **(env or {"NO_COLOR": "1"})})
        self.term.open("Machines")
        return self.term.wait(lambda screen: f"config{sep}machines" in screen
                              and "+ add a machine" in screen and "esc back" in screen
                              and "acme-idle" in screen)

    def leave(self, depth=3):
        self.term.keys(*(["Escape"] * depth))
        self.assertEqual(self.term.exit_code(), 0)
        self.assertEqual(self.home.calls("ssh"), [])

    def table(self, screen):
        """The page's first six lines as TABLE has them, without the light."""
        return "".join(f"{line[2:].rstrip()}\n" for line in screen.splitlines()[2:8])

    def test_each_machine_says_what_it_has_left_and_ends_in_its_two_marks_aligned(self):
        before = self.config.read_bytes()
        screen = self.open_page()
        self.assertEqual(self.table(screen), TABLE)
        # Nothing on it lit yet, Space and Enter do nothing and the key line names neither.
        self.term.keys("Down")
        on_linux = self.term.wait("› acme-linux")
        self.assertEqual(self.table(on_linux), TABLE)       # the light moves no row
        keys = next(line for line in reversed(on_linux.splitlines()) if line.strip())
        self.assertNotRegex(keys, "[⏎␣]")
        self.term.keys("Space", "Enter", "Down")
        self.term.wait("› acme-mac")
        self.assertEqual(self.config.read_bytes(), before)
        self.leave()

    def test_marks_are_accent_or_dim_with_an_ascii_fallback(self):
        self.open_page(env={"TERM": "xterm-256color"})
        # `this one` stays lit, so `acme-linux` is drawn unlit with both ■ and □.
        shown = settled(self.term, "› this one")
        self.assertEqual([ink(look(shown, mark, on="acme-linux")) for mark in "■□"],
                         [ink(look(shown, "›")) - {"1"}, ink(look(shown, "a test takes"))])
        inks = [ink(look(shown, text)) for text in (
            "124%", "━" * 10, "94%", " 9 GB", "48%", "12%", "50 GB", "111 GB")]
        self.assertEqual([one == inks[0] for one in inks], [True] * 4 + [False] * 4)
        self.leave()

        # Without UTF-8, the marks are `#` and `-`.
        self.assertEqual(self.table(self.open_page(env=ASCII)),
                         TABLE.translate(str.maketrans("━╸─■□–", "=--#--")))
        self.leave()

    def test_narrow_screen_with_long_name_keeps_both_marks_in_two_aligned_columns(self):
        host = "acme-mini-long-example"
        akconfig.write(self.home, ["fable"], extra=f'[machines."{host}"]\nwork = ["tests"]\n')
        self.term = Terminal(self.home, size=(40, 40), env={"NO_COLOR": "1", "AK_NOW": LATER})
        self.term.open("Machines")
        for width, heads in ((40, ""), (75, "processor"), (90, "processor memory"),
                             (110, "processor memory storage free")):
            self.term.resize(width, 40)
            screen = self.term.wait(lambda s: "config · machines" in s and host[:6] in s
                                    and " ".join(s.splitlines()[2].split()) == heads
                                    and "+ add a machine" in s and "esc back" in s)
            self.assertTrue(all(len(line) <= width for line in screen.splitlines()), screen)
            columns = [(runs.start(), tests.start())
                       for line in screen.splitlines()
                       if (runs := re.search(r"[■□] builds\b", line))
                       and (tests := re.search(r"[■□] tests\b", line))]
            self.assertEqual(len(columns), 2, screen)
            self.assertEqual(len(set(columns)), 1, screen)
        self.leave()


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ChangedOnItsRow(unittest.TestCase):
    setUp, open_page, leave = OneTable.setUp, OneTable.open_page, OneTable.leave

    def test_a_click_on_a_mark_lights_its_row_and_only_there_turns_it(self):
        lines = self.open_page().splitlines()
        row = next(at for at, line in enumerate(lines, 1) if "acme-linux" in line)
        press, before = click(lines[row - 1].index("□") + 1, row), self.config.read_bytes()
        self.term.type(press)
        self.term.wait("› acme-linux")
        self.assertEqual(self.config.read_bytes(), before)
        time.sleep(0.6)         # sooner, it may be meant for what stood there (terminal.MEANT)
        self.term.type(press)
        self.term.wait("■ builds [■ tests]")
        self.assertEqual(akconfig.read(self.home)["machines"]["acme-linux"], {
            "work": ["turns", "tests"]})
        self.leave()


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class HistoryUnderTheTable(unittest.TestCase):
    open_page = OneTable.open_page

    def setUp(self):
        OneTable.setUp(self)
        self.now = int(time.time())      # of the last 11 hours alone, at 150%
        self.home.write(time.strftime(".agentkit/state/readings/%Y-%m-%d.jsonl"), "".join(json.dumps({
            **reading("Linux", 4, 8, 7.9, 6, 60)["said"], "home": socket.gethostname(),
            "at": at}) + "\n" for at in range(self.now - 40000, self.now, 180)))

    def history(self, shown):
        """The lines under the rule, words one space apart in the last, once the page has `shown`."""
        lines = self.term.wait(lambda s: re.search(f"(?s){shown}.* now\n", s)).splitlines()
        lines = lines[next(at for at, line in enumerate(lines) if "+ add" in line) + 3:][:13]
        return [*lines[:-1], " ".join(lines[-1].split())]

    def begins(self, days, form):
        """With checks long stopped, any tick from setup through the draw can end the range."""
        return {time.strftime(f"{form} now", time.gmtime(tick * 180 - days * 86400))
                for tick in range(self.now // 180, int(time.time()) // 180 + 1)}

    def test_the_lit_machine_s_history_stands_under_the_table_a_day_a_week_or_a_month(self):
        self.open_page(env={"COLORTERM": "truecolor"})
        head, *_, when = self.history("› this one")
        self.assertEqual(" ".join(head.split()), "this one 18 cores 40 GB memory 100 GB storage home "
                                                 "24 hours 7 days 30 days")
        self.assertIn(when, self.begins(7, "%a %H:%M"))
        self.term.type(point(1, 1) + click(head.index("30 days") + 1,
                                           self.term.screen().splitlines().index(head) + 1))
        self.assertIn(self.history(r"\n +\d+ [A-Z]\w+")[-1], self.begins(30, "%-d %b"))
        self.term.keys("Left", "Left")      # on the line of ranges, ← takes the week, then the day
        _, _, *charts, _ = self.history("full +█{22}.*▆{22}")
        full, least, most = "█" * 22, "▁" * 22, "▆" * 22       # the last 22 columns, none before
        self.assertEqual([" ".join((line[:60] + line[90:]).split()) for line in charts], [
            "", full, f"full {full}", f"processor {full} 124%", "",
            "", f"memory {least} 48%", "", "", f"storage {most} 111 GB"])
        shown = settled(self.term, "› this one")        # past full in the warning colour
        row = next(at for at, line in enumerate(shown) if plain(line).startswith("  processor"))
        self.assertEqual([ink(shown[at][100][1]) for at in (row - 2, row - 1)],
                         [ink(look(shown, "124%")), ink(shown[row][100][1])])
        self.term.keys("Up")            # the machine and the range stay as the light goes up
        self.assertEqual(self.history(r"› \+ add")[0].split()[:2], ["this", "one"])
        self.term.keys("Up", "Up", "Up")
        head, why, *charts, when = self.history("› acme-mac.*no readings yet")
        self.assertIn(when, self.begins(1, "%a %H:%M"))
        self.assertEqual((" ".join(head.split()), why, charts[3].split()[1:]), (
            "acme-mac 4 cores 8 GB memory 100 GB storage 24 hours 7 days 30 days",
            "  not answering since 10 Sep 00:25", ["no", "readings", "yet"]))
        self.term.resize(120, 20)       # too short for all three: on the ranges the page scrolls
        self.term.keys(*["Down"] * 4)
        self.term.wait(lambda s: "storage free" not in s and " now\n" in s and "› acme-idle" in s)
        self.term.resize(80, 24)        # the charts in view in part: pointing turns no page
        self.term.keys(*["Up"] * 6)
        lines = [plain(line) for line in settled(self.term, "› this")]
        at = next(at for at, line in enumerate(lines) if "24 hours" in line)
        self.term.type(point(lines[at].index("24 hours") + 1, at + 1))
        self.assertEqual(plain(settled(self.term, "←→ range")[at])[2:], lines[at][2:])
        self.term.resize(40, 40)        # what its row cannot say, said whole
        self.term.keys(*["Up"] * 4)
        ends = lambda shown: [line.endswith(" now") for line in self.term.wait(
            lambda s: shown in s and " now\n" in s).splitlines()].index(True)
        whole = ends("\n  not answering since 10 Sep 00:25\n")
        self.term.keys("Up", "Up")      # the home's history as long, that line blank
        self.assertEqual(ends("› this"), whole)
        self.term.resize(40, 14)        # too short for the charts as well: the ranges are in view
        self.term.keys(*["Down"] * 6)
        self.term.wait(lambda s: any("›" in line and "7 days" in line for line in s.splitlines()))
        self.term.keys("Down", "Down")          # and from them the page goes on to its last line
        self.term.wait(" now\n")
        self.leave()

    leave = OneTable.leave


if __name__ == "__main__":
    unittest.main()
