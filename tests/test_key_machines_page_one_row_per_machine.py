"""Each machine's row on `config · machines` says how full its processor and memory are and what
storage it has left, or why it takes no work, what holds it back in the warning colour, then has
two marks (`■`/`□` under UTF-8, `#`/`-` under ASCII): `builds` on where `machines.work` holds
`turns` and `tests` where it holds `tests`, in the light's accent or dim.  A stand-in that is not a
listed machine has no marks.  The light moves no row, and on a
narrower screen columns go, never a name or its marks.  Under the table stands the history of the
machine the light last stayed on, for a day, a week or a month.
←→ or a click light a lit row's mark, and Space or a click then turns it; Enter does nothing there.
`rename` takes its name in its row, and `remove` asks there before it goes from config.toml.
`+ add a machine` opens on the machines the Tailscale network has and a field for an address.
The pointer on a column of the charts, or ←→ in them, says what that moment was, and when.

Black-box: AK_BIN under a terminal in a temporary HOME with invented machines and recorded
readings, the home's clocks from AK_NOW (`wall seconds-since-boot boot`).  No machine is asked
while drawing.
"""

from pathlib import Path
import json
import os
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
import test_key_a_machine_that_ran_the_line_is_added_by_itself as ran

TOLD = "1789000000 50000 acme-boot-1"      # the home's clocks at the stand-in's request
LATER = "1789000180 50180 acme-boot-1"     # three minutes on, as the page is drawn
AT = 1789000000 - 60                       # the tick that last read each machine
ASCII = {"LANG": "C", "LC_ALL": "C", "NO_COLOR": "1"}
TABLE = """\
            processor         memory           storage free  a test takes
this one    ━━━━━━━━━━  124%  ━━━━━─────  48%        111 GB         0.9 s  ■ builds  ■ tests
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
            "acme-linux": reading("Linux", 8, 16, 1, 0.96, 9, name="acme-l1"),
            "10.0.0.5": reading("Linux", 8, 16, 1, 0.96, 9, name="acme-l1"),
            "acme-mac": reading("macOS", 4, 8, 6, 1.0, 50, False, lid_closed=1)})
        home.write(".agentkit/state/your-runs.json", {
            "tests": {socket.gethostname(): 0.94, "acme-linux": 360.4}})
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

    def leave(self, depth=2):
        self.term.keys(*(["Escape"] * depth))
        self.assertEqual(self.term.exit_code(), 0)
        self.assertEqual(self.home.calls("ssh"), [])

    def table(self, screen, words=""):
        """The page's first six lines as TABLE has them, without the light, and without `words`,
        which the lit one ends in."""
        lines = [line.rstrip() for line in screen.splitlines()[4:10]]
        lit = next((at for at, line in enumerate(lines) if line[:1] in ("›", ">")), None)
        if words:
            self.assertEqual(lines[lit][-len(words):], words)
            lines[lit] = lines[lit][:-len(words)].rstrip()
        return "".join(f"{line[2:]}\n" for line in lines)

    def test_each_machine_says_what_it_has_left_and_ends_in_its_two_marks_aligned(self):
        before = self.config.read_bytes()
        screen = self.open_page()
        self.assertEqual(self.table(screen, "[rename]"), TABLE)
        # Its `rename` lit, Space does nothing and the key line does not name it.
        self.term.keys("Down")
        on_linux = self.term.wait("› acme-linux")
        self.assertEqual(self.table(on_linux, "[rename] remove"), TABLE)    # the light moves no row
        keys = next(line for line in reversed(on_linux.splitlines()) if line.strip())
        self.assertIn("⏎ rename", keys)
        self.assertNotIn("␣", keys)
        self.term.keys("Space", "Down")
        self.term.wait("› acme-mac")
        self.assertEqual(self.config.read_bytes(), before)
        self.leave()

    def test_marks_are_accent_or_dim_with_an_ascii_fallback(self):
        self.open_page(env={"TERM": "xterm-256color"})
        shown = settled(self.term, "› this one")
        self.assertEqual([ink(look(shown, mark, on="acme-linux")) for mark in "■□"],
                         [ink(look(shown, "›")) - {"1"}, ink(look(shown, "a test takes"))])
        inks = [ink(look(shown, text)) for text in (
            "124%", "━" * 10, "94%", " 9 GB", "48%", "12%", "50 GB", "111 GB")]
        self.assertEqual([one == inks[0] for one in inks], [True] * 4 + [False] * 4)
        self.leave()

        # Without UTF-8, the marks are `#` and `-`.
        self.assertEqual(self.table(self.open_page(env=ASCII), "[rename]"),
                         TABLE.translate(str.maketrans("━╸─■□–", "=--#--")))
        self.leave()

    def test_narrow_screen_with_long_name_keeps_both_marks_in_two_aligned_columns(self):
        host = "acme-mini-long-example"
        akconfig.write(self.home, ["fable"], extra=f'[machines."{host}"]\nwork = ["tests"]\n')
        self.term = Terminal(self.home, size=(40, 40), env={"NO_COLOR": "1", "AK_NOW": LATER})
        self.term.open("Machines")
        for width, heads in ((40, ""), (60, ""), (75, "processor"), (90, "processor memory"),
                             (110, "processor memory storage free")):
            self.term.resize(width, 40)
            name = host[:6] + "…" if width == 40 else host
            screen = self.term.wait(lambda s: "config · machines" in s and name in s
                                    and " ".join(s.splitlines()[4].split()) == heads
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
    setUp, open_page = OneTable.setUp, OneTable.open_page
    leave, table = OneTable.leave, OneTable.table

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

    def test_up_and_down_stay_in_the_column_of_marks_they_are_in(self):
        self.open_page()
        row = lambda s: s.partition("\n› ")[2].partition("\n")[0]
        for keys, name, lit in (("Left Left Down", "acme-linux", "[■ builds]"),
                                ("Down", "acme-mac", "[□ builds]"), ("Right Up", "acme-linux", "[□ tests]"),
                                ("Down Down Down Up", "acme-idle", "[rename]")):    # a row with no mark ends it
            self.term.keys(*keys.split())
            self.term.wait(lambda s: row(s).startswith(name) and lit in row(s))
        self.leave()

    def test_a_name_is_typed_in_its_row_and_no_row_moves(self):
        names = lambda: akconfig.read(self.home).get("machine_names")
        self.open_page()
        self.term.keys("Down", "Enter")
        self.term.wait("⏎ save")
        for typed, begins in ("acme-机", "acme-机     ━─────────"), (
                "4  work  1", "acme-机4  work  1     "):    # no half of a bar beside it
            self.term.type(typed)
            screen = self.term.wait(f"› {begins}")
            self.assertEqual(self.table(screen), TABLE.replace("acme-linux  ━─────────", begins))
        self.term.keys("Enter")
        saved = self.term.wait(lambda s: "› acme-机4  work  1  ━" in s and "⏎ rename" in s)
        self.assertEqual(names(), {"acme-l1": "acme-机4  work  1"})
        self.term.keys("Enter")     # nor where a character of it is two cells wide
        self.assertEqual(self.table(self.term.wait("⏎ save")), self.table(saved, "[rename] remove"))
        self.term.type("x  y")
        self.term.wait("› x  y" + " " * 15 + "━")    # none of the old name left
        self.term.keys("Escape", "Enter", "Space", "Enter")     # emptied, its own name
        self.term.wait("› acme-linux  ━")
        self.assertIsNone(names())
        for changed, said in (     # elsewhere, as its name is typed
                (lambda: self.home.write(".agentkit/state/machines.json", {
                    "acme-linux": reading("Linux", 8, 16, 1, 0.96, 9, name="acme-l2")}),
                 "acme-linux is another machine now"),
                (lambda: akconfig.write(self.home, ["fable"]), "acme-linux is no longer listed")):
            self.term.keys("Enter")
            self.term.wait("⏎ save")
            changed()
            self.term.keys("x", "Enter")
            self.term.wait(said)
            self.assertIsNone(names())
        self.leave()

    def test_a_name_refused_moves_its_row_no_more_when_the_field_opens_again(self):
        at = lambda screen: [line[:1] for line in screen.splitlines()].index("›")
        self.open_page()
        self.term.keys("Down", "Down", "Down")
        self.term.wait("› acme-idle")
        self.term.resize(40, 8)
        self.term.keys("Enter", "x", "Enter")
        said = self.term.wait(lambda s: "has not answered yet" in " ".join(s.split()) and "⏎ rename" in s)
        self.term.keys("Enter")
        self.assertEqual(at(self.term.wait("⏎ save")), at(said))

    def test_an_arrow_leads_to_the_words_without_room_and_the_rows_below_are_counted(self):
        self.open_page()
        before = self.config.read_bytes()
        self.term.resize(80, 10)
        self.term.keys("Down")
        for arrow, ends in ("", "[rename] →"), ("→", "← [remove]"), ("←", "[rename] →"):
            if arrow:
                lit = screen.partition("\n›")[0].count("\n") + 2
                time.sleep(0.6)     # sooner, it may be meant for what stood there (terminal.MEANT)
                self.term.type(click(screen.splitlines()[lit - 1].index(arrow) + 1, lit))
            screen = self.term.wait(f"{ends}\n  acme-mac")
            self.assertIn("\n  ↓ 5 more\n  ↑↓←→ move", screen)
        self.assertEqual(self.config.read_bytes(), before)
        self.term.resize(80, 8)         # the names of the columns out of view are no row
        self.term.wait("\n  ↑ more  ↓ 6 more\n  ↑↓←→ move")
        self.leave()


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RemovedFromItsRow(unittest.TestCase):
    setUp, open_page, leave = OneTable.setUp, OneTable.open_page, OneTable.leave

    def lit(self, *keys, then):
        """The lit row, its words one space apart, once `keys` pressed it ends in `then`."""
        self.term.keys(*keys)
        row = lambda s: " ".join(s.partition("\n›")[2].partition("\n")[0].split())
        return row(self.term.wait(lambda s: row(s).endswith(then)))

    def test_a_question_stays_about_the_machine_it_was_asked_on(self):
        self.open_page()
        before = self.config.read_bytes()
        self.lit("Down", "Right", "Enter", then="remove it? yes [no]")
        self.home.write(".agentkit/state/machines.json", {
            "acme-linux": reading("Linux", 8, 16, 1, 0.96, 9, name="acme-l2")})
        self.lit("Left", then="remove it? [yes] no")
        self.term.keys("Enter")
        self.term.wait("acme-linux is another machine now")
        self.assertEqual(self.config.read_bytes(), before)
        self.lit("Enter", "Left", then="remove it? [yes] no")
        akconfig.write(self.home, ["fable"])
        self.term.wait("acme-linux is no longer listed")
        self.leave()

    def test_remove_asks_in_the_row_and_only_yes_takes_the_machine_out(self):
        akconfig.write(self.home, ["fable"], settings={"suite_helper": "acme-linux"}, extra=(
            '[machines.acme-linux]\n[machines."10.0.0.5"]\n[machines.acme-idle]\n'
            '[machine_names]\nacme-l1 = "acme-pi"\n'))      # one machine by two addresses
        held = lambda: {key: value for key, value in akconfig.read(self.home).items()
                        if "machine" in key or key == "suite_helper"}
        self.open_page()
        self.term.resize(40, 40)        # read whole where the marks would leave it no room
        self.assertNotIn("remove", self.lit("Right", then="[rename]"))      # never the home
        self.lit("Down", "Right", "Enter", then="remove it? yes [no]")
        self.lit("Escape", then="[remove]")
        self.lit("Enter", "Enter", then="[remove]")
        self.lit("Enter", "Down", "Up", then="[rename] →")    # another row lit leaves the question
        self.lit("Right", "Enter", "y", "Space", "Left", "Left", then="remove it? [yes] no")
        self.assertEqual(held()["suite_helper"], "acme-linux")
        self.lit("Enter", then="■ tests [rename] →")    # on the row that took its place
        self.assertEqual(held(), {"machines": {"10.0.0.5": {}, "acme-idle": {}},
                                  "machine_names": {"acme-l1": "acme-pi"}})
        self.term.resize(120, 40)
        self.lit("Right", "Enter", then="remove it? yes [no]")
        lines = self.term.screen().splitlines()
        row = next(at for at, line in enumerate(lines, 1) if line[:1] == "›")
        time.sleep(0.6)         # sooner, it may be meant for what stood there (terminal.MEANT)
        self.term.type(click(lines[row - 1].index("remove it?") + 1, row))
        self.lit("Left", then="remove it? [yes] no")        # `it?` only explains
        self.term.type(point(1, 1) + click(lines[row - 1].index("yes") + 1, row))
        self.term.wait(lambda s: "acme-pi" not in s and "› acme-idle" in s)
        self.assertEqual(held(), {"machines": {"acme-idle": {}}})
        self.assertNotIn("remove", self.lit("Down", then="[make home]"))    # nor one not listed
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
        self.term.resize(120, 22)       # too short for all three: on the ranges the page scrolls
        self.term.keys(*["Down"] * 4)
        self.term.wait(lambda s: "storage free" not in s and " now\n" in s and "› acme-mac" in s)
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
        self.assertEqual(ends("\n  this one"), whole)
        self.term.resize(40, 14)        # too short for the charts as well: the ranges are in view
        self.term.keys(*["Down"] * 6)
        self.term.wait(lambda s: any("›" in line and "7 days" in line for line in s.splitlines()))
        self.term.keys("Down", "Down", "Down")  # and from them over the charts to their last line
        # The time under the charts is in view with the ranges, but is not the ranges.
        self.term.wait(lambda s: re.search(r"storage +▆+ +60 GB\n +\w+ \d\d:\d\d\n  ↑ 7 more\n", s))
        self.leave()

    leave = OneTable.leave


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class EachMoment(unittest.TestCase):
    open_page, leave, table = OneTable.open_page, OneTable.leave, OneTable.table

    def setUp(self):
        OneTable.setUp(self)
        self.now = int(time.time())
        for ago, load, free, disk in (2.1, 12, 2, 98), (40.1, 2, 6, 50):     # columns ago
            at = self.now - ago * 7 * 86400 / 98
            self.home.write(time.strftime(".agentkit/state/readings/%Y-%m-%d.jsonl", time.gmtime(at)),
                            json.dumps({**reading("Linux", 4, 8, free, load, disk)["said"],
                                        "home": socket.gethostname(), "at": at}))

    def said(self, *values, back=None, days=7, form="%a %H:%M"):
        """The charts' first line and the line under them, once they say `values`, and under the
        column `back` from the last when it began, or as far right as that has room, else `now`."""
        begun = {"now"} if back is None else {
            time.strftime(form, time.gmtime(tick * 180 - (back + 1) * days * 86400 / 98))
            for tick in range(self.now // 180, int(time.time()) // 180 + 2)}

        def there(screen):
            lines = screen.splitlines()
            charts = [at for at, line in enumerate(lines)
                      if re.match("  (processor|memory|storage) ", line)]
            under = lines[charts[-1] + 1] if charts else ""
            return ([lines[at][112:].strip() for at in charts] == [*values] and any(
                under[14 + min(97 if back is None else 97 - back, 98 - len(word)):] == word
                for word in begun)) and (charts[0], under)
        return there(self.term.wait(there))

    def test_the_keys_go_back_in_time_from_the_last_column(self):
        self.open_page(env={"COLORTERM": "truecolor"})
        self.said("124%", "48%", "111 GB")
        self.term.keys(*["Down"] * 7)           # past the other machines, still the home's
        top, _ = self.said("away", "", "", back=0)
        self.assertIn("↑↓ move   ←→ back in time   tab next tab   + add   ", self.term.screen())
        self.term.keys("Right", "Left", "Left")         # no further than the last
        self.said("300%", "75%", "98 GB", back=2)
        shown = settled(self.term, "300%")      # bright in all three, but not what is over full
        self.assertEqual([ink(shown[top + n][109][1]) == ink(shown[top + n][71][1])
                          for n in (0, 3, 6)], [False] * 3)
        self.assertEqual(ink(shown[top - 2][109][1]), ink(look(shown, "124%")))
        self.term.keys("Up")
        self.said("124%", "48%", "111 GB")
        self.term.keys("Down")          # narrowed past the picked column: ← moves from the last
        self.term.wait(" away\n")
        self.term.resize(80, 40)
        self.term.wait(lambda s: all(len(line) <= 80 for line in s.splitlines()) and " away\n" in s)
        self.term.keys("Left")
        self.term.wait(" 300%\n")
        self.leave()

    def test_the_pointer_picks_a_column_and_off_them_the_table_s_words_are_back(self):
        self.open_page()
        saved, (top, _) = self.config.read_bytes(), self.said("124%", "48%", "111 GB")
        self.term.type("z".join(point(5, row) for row in range(6, 11))   # past the others, not by
                       + point(15 + 57, top + 4))       # one move, on memory's: all three's
        self.said("50%", "25%", "50 GB", back=40)
        self.assertEqual(self.table(self.term.screen()), TABLE)
        self.term.type(click(15 + 5, top + 1))      # where the range's own begin has no room
        self.assertEqual(len(self.said("away", "", "", back=92)[1].split()), 2)
        self.term.type(point(1, 1))
        self.said("124%", "48%", "111 GB")
        self.term.keys("Up", "Right", "Right", "Down")      # a month's
        self.said("300%", "75%", "98 GB", back=0, days=30, form="%-d %b")
        self.assertEqual(self.config.read_bytes(), saved)
        self.leave()


@unittest.skipUnless(REAL_TMUX and ran.REAL_SSH, "no tmux or ssh installed")
class AddedInItsLine(unittest.TestCase):
    OFF, LOOKING = "  + add a machine", "› Looking on your network  [type its address]"
    FOUND = "› Found on your network   acme-box   studio  [type its address]"
    let_in = ran.AMachineThatRanTheLineIsAddedByItself.let_in

    def setUp(self):        # two machines on the network ran the line; answers once `go` is there
        ran.AMachineThatRanTheLineIsAddedByItself.setUp(self)
        peers = ran.NEW, ("studio", True, "linux", 1)
        self.status.write_text(ran.status(*peers))
        self.let_in(*peers)
        self.go, self.looked, self.pid = (self.home.root / name for name in ("go", "looked", "pid"))
        self.addCleanup(self.go.touch)
        self.home.fake("tailscale", f"#!/bin/sh\necho $$ >{self.pid}\necho >>{self.looked}\n"
                       f"until [ -e {self.go} ]; do sleep 0.1; done\nexec cat {self.status}\n")
        self.term = Terminal(self.home, size=(120, 40), env={"NO_COLOR": "1"})
        self.term.open("Machines")
        self.above = self.over(self.OFF, "+ add")
        self.assertFalse(self.looked.exists())      # never as the page itself opens

    def over(self, last, key):      # how each line over `last` begins, once the key line has `key`
        lines = self.term.wait(lambda s: last in map(str.rstrip, s.splitlines())
                               and key in s.rpartition(" move")[2]).splitlines()
        return [line[1:50] for line in lines[1:[*map(str.rstrip, lines)].index(last)]]

    def click(self, text):
        row, line = next((at, l) for at, l in enumerate(self.term.screen().splitlines(), 1)
                         if text in l)
        self.term.type(click(line.index(text) + 2, row))

    def test_it_looks_beside_the_page_once_an_opening_and_adds_the_one_picked(self):
        self.click("+ add   esc")
        for last, key, then in ((self.LOOKING, "⏎ add", "Escape"),
                                ("›" + self.OFF[1:], "⏎ open", "Enter"),
                                (self.LOOKING, "⏎ add", "Up"), (self.OFF, "+ add", "+")):
            self.assertEqual(self.over(last, key), self.above)
            self.term.keys(then)
        self.assertEqual(self.over(self.LOOKING, "⏎ add"), self.above)
        self.go.touch()
        self.assertEqual(self.over(self.FOUND, "⏎ add"), self.above)     # lit as it was
        self.assertIn("\n  A new machine runs this first:\n    /bin/sh -c ", self.term.screen())
        self.assertEqual(len(self.looked.read_text()), 3)
        self.term.keys("Left", "Enter")
        self.over(self.OFF, "⏎ rename")
        self.assertIn("\n› studio ", self.term.screen())
        self.assertEqual(akconfig.read(self.home)["machines"],
                         {"acme-known": {}, f"ak@studio.{ran.NET}": {}})
        self.go.unlink()
        self.pid.unlink()
        self.term.keys("+")
        self.over(self.LOOKING, "⏎ add")
        self.term.wait(lambda _: self.pid.exists() and self.pid.read_text().strip())
        self.term.keys("Escape", "Escape", "Escape", "Escape")
        self.assertEqual(self.term.exit_code(), 0)
        os.kill(int(self.pid.read_text()), 0)   # left without waiting for the network look-up

    def test_a_click_opens_it_and_adds_one_and_its_address_is_typed_where_it_stands(self):
        self.go.touch()
        self.click("+ add a machine")
        self.over(self.FOUND, "⏎ add")
        self.click("type its address")
        self.term.wait(lambda s: "   studio   type its address" in s and "⏎ save" in s)
        self.term.type("a" * 60 + "-end")
        self.term.resize(40, 15)        # the end of what is typed stays in sight, as the top does
        self.term.wait(lambda s: re.search(
            r"^agentkit.*\n.*\n  Found .*\n.*\n.*aaa-end\n\n  A new .*\n"
            r"    /bin/sh (.*\n){3}.{30,39}…\n\n  ⏎ save", s))
        self.term.keys("Escape")        # too short for all of the line to run: what fits under it
        self.term.wait(lambda s: re.search(r"^agentkit.*\n.*\n› Found .*\n.*\n\n  A new .*\n"
                                           r"    /bin/sh (.*\n){4}.{30,39}…\n  ↑ 2 more\n  ↑", s))
        for size, first, second in (((60, 22), self.FOUND[:44], "   [type its address]"),
                                    ((40, 25), self.FOUND[:35], "    studio  [type its address]")):
            self.term.resize(*size)     # none cut, nor the line to run
            tall = self.term.wait(lambda s: f"\n{first.rstrip()}\n{second}\n" in s and "ak'\n" in s)
        rows = tall.rstrip().splitlines()
        need = 2 + len(rows) - next(n for n, l in enumerate(rows) if "Found on" in l)
        self.term.resize(40, need + 2)  # room for all of it at 40 cols: command stands whole
        self.term.wait(lambda s: s.splitlines()[2].rstrip() == self.FOUND[:35].rstrip() and "ak'\n" in s)
        new = (path := self.home.path / ".agentkit/config.toml").with_name("new")
        new.write_text(path.read_text() + f'\n[machines."ak@studio.{ran.NET}"]\n')
        new.replace(path)       # as another ak saves it
        self.term.wait(f"\n{self.FOUND[:34]}\n   [type its address]\n")
        self.click("acme-box")
        self.over(self.OFF, "⏎ rename")
        self.assertIn(f"ak@acme-box.{ran.NET}", akconfig.read(self.home)["machines"])


if __name__ == "__main__":
    unittest.main()
