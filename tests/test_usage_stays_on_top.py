"""The usage stays at the top of the ak screen and the keys at its bottom, whatever the seats.

The owner's words (14 Oct 2026): "usage always seen, also menu at the bottom always seen".  Every
page has the usage under the header and, with the keyboard, the key line on the bottom row but
the two every draw keeps.  A screen too short for the block and a few rows under it folds it to
each subscription's reading, whole -- a label gives way, never its share -- and only one too
short for a seat under its heading even then cuts them, saying so.  What the pointer opens
under the grid fits the screen and says what the grid was drawn from.  Offline: a temporary HOME,
fake seats, no tmux.
"""

from contextlib import redirect_stdout
import io
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, menu, terminal, watch  # noqa: E402

WEEK = 604800
# the longest key line the menu draws: a stopped seat's `p past` on it, the keyboard its own
LONG_KEYS = "↑↓←→ move   ⏎ open   n new   p past   c config   esc leave"


class UsageStaysOnTop(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        self.stack.enter_context(patch("agentkit.watch.live_state", side_effect=lambda seat, *a, **kw:
                                      {"state": "at_prompt", "since": 9100, "began": 9100}))
        # two draws compared are of one minute
        self.stack.enter_context(patch.object(menu.time, "strftime", return_value="12:34"))
        acme = config.CODE / "acme"
        acme.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(acme)], check=True)
        self.seats = [{"name": f"acme-{n:02d}", "repo": str(acme), "path": str(acme),
                       "created": 9000 + n} for n in range(14)]
        for seat in self.seats:
            config.save_session(self.cfg, seat["name"], "fable", ["opus"], {"repo": str(acme)})
        self.meters = {**{n: {"meters": [{"name": "weekly", "used": 50, "window_secs": WEEK}]}
                          for n in self.cfg["providers"]},
                       "anthropic": {"meters": [{"name": "weekly_all", "used": 79}]},
                       "openai": {"meters": [{"name": "weekly", "used": 31, "window_secs": WEEK}]}}

    def draw(self, width, height, seats=14, cursor=None, keys=None, piped=False, ask=None):
        (config.STATE / "usage.json").write_text(json.dumps({"fetched_at": 10000,
                                                             "providers": self.meters}))
        drawn = {}
        with patch.object(terminal, "width", return_value=width), \
                patch.object(terminal, "height", return_value=height), \
                redirect_stdout(io.StringIO()) as out:
            menu.draw(self.cfg, self.seats[:seats], keys or terminal.keys(menu.KEYS, enter="open"),
                      0, cursor, None if piped else drawn, ask, look=False)
        return terminal.ANSI.sub("", out.getvalue().replace("\033[K", "")).split("\n")[:-1], drawn

    def point(self, width, height, label, rows=None):
        """The screen with one seat and the pointer's move onto `label`'s cell of the grid
        answered, its usage read from `rows` when they are handed in, one reading a call."""
        _, drawn = self.draw(width, height, seats=1)
        mine = {terminal.plain(row[1]): menu.subscription(row) for row in menu.usage_rows(self.cfg)}
        row, column = next((row, first) for row, (_, places, *_) in drawn["spots"].items()
                           for first, _, cell, *_ in places if cell == ("usage", mine[label]))
        key = terminal.Key("point", "", column, row)
        with patch.multiple(terminal, _POINTER=key, _POINTED=terminal.under(key, drawn["spots"])), \
                patch.object(menu, "usage_rows", side_effect=rows or menu.usage_rows):
            return self.draw(width, height, seats=1)[0]

    def test_the_grid_fills_the_width_and_every_share_ends_at_its_cell_s_edge(self):
        labels = ["Claude I", "Claude II", "ChatGPT", "Muse", "MiMo"]
        readings = [(9, "9% left"), (100, "100% left"), (0, "empty until Sat 22:59"),
                    (97, "97% left"), (50, "50% left")]
        found = [(label, label, *reading) for label, reading in zip(labels, readings)]
        for width in range(40, 131):
            layout = terminal.layout_width(width)
            columns = 1 if layout < 70 else 2 if layout < 105 else 3
            for shown in (found[2:3], found[:1], found[:3], found):
                with self.subTest(width=width, subscriptions=len(shown)):
                    rows = [(label, label, {}, None) for label, *_ in shown]
                    lines = [terminal.ANSI.sub("", line) for line in menu.usage_lines(
                        self.cfg, layout, rows=rows, ending=[(None, None, None)] * len(shown),
                        cells=shown)]
                    spots = menu.meter_spots(layout, rows, 0)
                    self.assertEqual(len(lines), -(-len(shown) // columns))
                    bars, starts, sizes = set(), set(), set()
                    for at, line in enumerate(lines):
                        cells = [menu.usage_cell(layout, n) for n in range(columns)]
                        self.assertEqual((cells[0][0], cells[-1][1]), (3, layout))
                        self.assertTrue(all(last + 2 < first for (_, last), (first, _)
                                            in zip(cells, cells[1:])), cells)
                        mine = shown[at * columns:(at + 1) * columns]
                        self.assertEqual([spot[:2] for spot in spots[at][1]], cells[:len(mine)])
                        for (first, last), (_, label, _, said) in zip(cells, mine):
                            text = line[first - 1:last]
                            sizes.add(last - first)
                            self.assertTrue(text.startswith(label + " "), line)
                            place = re.search(r"[━╸─]+|empty", text)
                            starts.add(place.start())
                            if said.endswith("% left"):
                                self.assertEqual(len(text), last - first + 1)
                                self.assertTrue(text.endswith("  " + said), line)
                                bars.add(len(place[0]))
                                self.assertEqual(place.end() + 2 + 9, len(text))
                            else:
                                self.assertTrue(text.rstrip().endswith(said), line)
                        # a full line ends at the edge, any other at its last word
                        self.assertEqual(len(line), layout if len(mine) == columns
                                         else len(line.rstrip()))
                        # nothing is drawn between the cells
                        for first, last in cells:
                            line = line[:first - 1] + " " * (last - first + 1) + line[last:]
                        self.assertEqual(line.strip(), "")
                    self.assertEqual((len(starts), len(sizes)), (1, 1))
                    self.assertLessEqual(len(bars), 1)
                    if layout == 120 and len(shown) > 1:
                        self.assertEqual(bars, {16})

    def test_a_week_running_out_moves_nothing_of_the_other_meters(self):
        rows = [(label, label, {}, None) for label in ("Claude", "ChatGPT", "Acme Coding Plan")]
        for width in range(40, 131):
            columns, drawn = menu.usage_columns(width), {}
            for left, said in ((3, "3% left"), (None, "empty until Sat 22:59"),
                               (0, "CAD 100.25 credits left")):
                readings = (60, "60% left"), (left, said), (50, "50% left")
                lines = [terminal.ANSI.sub("", line).ljust(width) for line in menu.usage_lines(
                    self.cfg, width, rows=rows, ending=[(None, None, None)] * 3,
                    cells=[(*row[:2], *reading) for row, reading in zip(rows, readings)])]
                drawn[said] = [lines[n // columns][first - 1:last] for n in range(3)
                               for first, last in [menu.usage_cell(width, n % columns)]]
            one, _, other = drawn.pop("3% left")
            self.assertRegex(one, "^Claude +[━╸]+─+  +60% left$")
            self.assertRegex(other, "^Acme .+  [━╸]+─+  +50% left$")
            for said, cells in drawn.items():
                self.assertEqual((cells[0], cells[2]), (one, other), (width, said))
                # whole where the bars start, or as much earlier as its cell lacks room for it
                start = min(re.search("[━╸]", one).start(), len(one) - len(said))
                self.assertRegex(cells[1][:start], "^ChatGPT +$|^Chat[GP]*… +$")
                self.assertEqual(cells[1][start:].rstrip(), said, width)

    def test_a_balance_read_while_its_week_lasts_moves_no_meter(self):
        for width in (40, 70, 105, 120):
            drawn = []
            for extra in ({}, {"credits": 100.25, "currency": "CAD"}):
                week = {"meters": [{"name": "weekly", "used": 97, "window_secs": WEEK}]}
                rows = [("anthropic", "Claude I", week, "default"),
                        ("anthropic", "Claude II", {**week, **extra}, "two")]
                drawn.append(menu.usage_lines(self.cfg, width, rows=rows,
                                              ending=[(None, None, None)] * 2))
            self.assertEqual(*drawn, width)
            self.assertIn("3% left", terminal.plain(drawn[0][-1]))

    def test_a_lit_meter_speaks_in_the_two_lines_a_row_does(self):
        email, later = "docs-team@acme.example", int(time.time()) + 86400
        (config.STATE / "logins.json").write_text(json.dumps(
            {"anthropic": {"default": {"email": email}}}))
        for provider in ("anthropic", "openai"):
            self.meters[provider]["meters"][0]["resets_at"] = later
        self.meters["anthropic"]["resets"] = 1
        week = "resets " + time.strftime("%a %H:%M", time.localtime(later))     # `setUp`'s clock
        said = {"Claude": (email, f"{week} · 1 reset in hand"), "ChatGPT": (week, "")}
        for width, note in ((width, note) for width in range(40, 131)
                            for note in ("", "  worker login ends in 2 days")):
            def screen(cursor=None):
                return [line.rstrip() for line in self.draw(width, 40, 1, cursor)[0]][1:]
            with self.subTest(width=width, note=note), patch(
                    "agentkit.watch.token_standing", return_value=note.strip()):
                with patch.object(terminal, "away", return_value=True):
                    rest = screen()
                row, top = screen("acme-00"), rest.index("acme") - 3
                self.assertEqual(rest[top - 1:top + 3], [note, "", "", ""])
                for meter in menu.usage_rows(self.cfg)[:2]:
                    one, two = said[label := terminal.plain(meter[1])]
                    lines = screen(("usage", menu.subscription(meter)))
                    at = lines[top].index(one)
                    if width >= 80:             # where the lit row says who builds
                        self.assertEqual(at, row[top].index("build"))
                    self.assertEqual(lines[top][:at].split(), [label])
                    self.assertEqual(lines[top][at:], one)
                    whole = at + len(two) <= terminal.layout_width(width)
                    self.assertEqual(lines[top + 1], (" " * at + (
                        two if whole else two.split(" · ")[0])).rstrip())
                    lines[top:top + 2] = "", ""
                    self.assertEqual(lines, rest)       # nothing else says it, and nothing moves
        # a wider session column never hides a meter's second line of limits
        long = "acme-billing-export-2026"
        self.seats[0]["name"] = long
        config.save_session(self.cfg, long, "spark", ["opus"])
        self.meters["anthropic"]["meters"].append(
            {"name": "session", "used": 100, "window_secs": 18000, "resets_at": int(time.time()) + 3600})
        self.assertIn("5h spent until", "\n".join(self.point(40, 40, "Claude")))
        self.meters["anthropic"]["meters"].pop()
        self.assertIn("1 reset in hand", "\n".join(self.point(56, 40, "Claude")))

    def test_every_page_has_the_usage_on_top_and_the_keys_on_the_bottom_row(self):
        _, drawn = self.draw(100, 24)
        self.assertGreater(len(drawn["turns"]), 1)
        for first in drawn["turns"]:
            lines, _ = self.draw(100, 24, cursor=first)
            self.assertRegex(lines[2], r"Claude +[━╸─]+ +21% left")       # under the rule
            self.assertEqual(len(lines), 22, lines)
            self.assertIn("esc leave", lines[-1])
        lines, _ = self.draw(80, 24, seats=1)      # one seat: the keys still on the bottom row
        self.assertEqual((len(lines), "esc leave" in lines[-1]), (22, True), lines)

    def test_a_question_takes_the_lines_under_its_row_and_only_what_lacks_from_above(self):
        card = ["", "  Stop it?", "", "  ✓ Keep", "  × Stop", ""]
        for height, number in itertools.product((20, 24, 43), range(1, 15)):
            seat = f"acme-{number - 1:02d}"
            before, after = (self.draw(100, height, cursor=seat, ask=ask)[0]
                             for ask in (None, (seat, card)))
            top, at = before.index("acme"), after.index(card[1])
            row = next(n for n, line in enumerate(before) if re.search(rf" {number} +{seat}", line))
            up = row + 2 - at
            with self.subTest(height=height, number=number, screen="\n".join(after)):
                self.assertEqual(after[:at], before[:top] + before[top + up:row + 1] + [""])
                self.assertTrue(up == 0 or up > 0 and after[at + 4:] == ["", "", after[-1]])

    def test_a_question_never_turns_the_page_nor_scrolls_the_screen(self):
        """As `stop` asks, its own shorter key line in the page's place and its card wrapped, also
        with rows of two lines, a name as long as a phone is wide and news under the usage."""
        long = self.seats[12]["name"] = "acme-12-a-rather-long-name-for-the-phone"
        config.save_session(self.cfg, long, "fable", ["opus"], {"repo": self.seats[12]["repo"]})
        for seat in ("acme-00", "acme-01", "acme-02", long):
            watch.seat_write(seat, word="working")
        shown = lambda screen: [m[0] for line in screen if "Stop" not in line
                                for m in [re.search(r"acme-\d\d", line)] if m]
        for width, height, past, news in (
                (40, 12, False, ""), (40, 13, False, ""), (40, 14, False, "Opus 5.5  newer: Opus 5.6"),
                (40, 15, False, ""), (60, 11, False, ""), (40, 22, False, ""), (40, 23, False, ""),
                (46, 22, False, ""), (50, 20, False, ""), (60, 28, True, ""), (70, 24, False, ""),
                (70, 24, True, "")):
            wrap = lambda said: [f"  {line}" for line in terminal.wrap(said, width - 2)]
            for seat in ("acme-01", "acme-02", "acme-04", "acme-10", "acme-11", long):
                card = ["", *wrap(menu.STOP_ASK.format(seat)), *wrap(menu.stop_means(2)),
                        "  ✓ Keep", "  × Stop", ""]
                keys = terminal.keys("esc back", enter="keep")
                with patch.object(menu, "past_offered", return_value=past), \
                        patch.object(menu, "release_notice", return_value=news):
                    before, menus = self.draw(width, height, cursor=seat)
                    after, asks = self.draw(width, height, cursor=seat, keys=keys, ask=(seat, card))
                was, at = (next(n for n, line in enumerate(screen)
                                if re.search(rf"\d +{seat[:7]}", line))
                           for screen in (before, after))
                foot = terminal.ANSI.sub("", "\n".join(terminal.key_line(keys, width))).split("\n")
                with self.subTest(width=width, height=height, past=past, seat=seat,
                                  screen="\n".join(after)):
                    self.assertEqual(asks["turns"], menus["turns"])      # the pages as they were
                    self.assertLessEqual(set(shown(after)), set(shown(before)))
                    self.assertLessEqual(at, was)
                    # the keys stay where they were, a line lower only where the row, its card and
                    # both lines of readings have no room without; one more would scroll
                    least = 1 + len(card) + len(foot)
                    self.assertEqual(len(after), height - 2 + (least + 2 > height - 2))
                    if height > 12:
                        self.assertIn("Claude 21%", re.sub(r" +[━╸─]+ +", " ", "\n".join(after)))
                    for above, line in zip([""] + after, after):    # no progress without its name
                        if "no plan yet" in line:
                            self.assertRegex(above, r"acme-\d\d")
                    self.assertEqual(after[-len(foot):], foot)
                    # the blank above the keys goes only where the usage's last line would
                    self.assertIn("\n".join(card if least + 1 < height else card[:-1]),
                                  "\n".join(after))
                    if at < was and after[0].startswith("agentkit") and height > 20:
                        end = after.index("  × Stop") + 1
                        self.assertLessEqual(len(after) - len(foot) - end, 2)   # no line stands free

    def test_a_short_screen_keeps_every_reading_whole(self):
        labels = [terminal.plain(label) for _, label, _, _ in menu.usage_rows(self.cfg)]
        for width, height, seats, keys in ((100, 14, 14, None), (40, 14, 14, None),
                                           (30, 14, 1, None), (30, 20, 14, None),
                                           (30, 11, 1, None), (38, 10, 1, LONG_KEYS),
                                           (28, 13, 1, LONG_KEYS),
                                           (38, 10, 14, LONG_KEYS),
                                           (40, 15, 0, None), (100, 11, 0, None)):
            lines, _ = self.draw(width, height, seats, keys=keys)
            text = "\n".join(lines)
            self.assertLessEqual(len(lines), height - 2, text)
            self.assertNotIn("% left", text)                           # not the grid
            self.assertNotIn("…", text.split("\nacme")[0])
            for label in labels:
                self.assertRegex(text, rf"{re.escape(label)} \d+%", (width, height, label))
            self.assertIn("ChatGPT 69%", text)

    def test_a_release_s_news_costs_the_usage_its_own_line_and_no_other(self):
        forms = lambda news: [(text.startswith("agentkit"), "━" in text)
                              for width in (60, 80, 120) for height in range(14, 26)
                              for text in ["\n".join(self.draw(width, height + news)[0])]]
        plain = forms(0)
        with patch.object(menu, "release_notice", return_value="Opus 5.5  newer: Opus 5.6"):
            self.assertEqual(forms(1), plain)

    def test_a_pipe_folds_the_usage_before_it_turns_a_page(self):
        for news in ("", "Opus 5.5  newer: Opus 5.6"):
            with self.subTest(news=news), patch.object(menu, "release_notice", return_value=news):
                lines, _ = self.draw(80, 16 + 2 * bool(news), seats=3, keys=menu.KEYS, piped=True)
                self.assertEqual(sum("build and review:" in line for line in lines), 3, lines)

    def test_unsent_text_takes_all_the_room_of_its_page_not_only_what_each_keeps(self):
        self.meters = {name: self.meters[name] for name in ("anthropic", "openai")}
        self.seats[1].update(repo=None, path="/")
        config.save_session(self.cfg, "acme-01", "fable", ["opus"])
        text = "Can you check the deployment logs from this morning and tell me what changed?"
        for name, unsent in (("acme-00", text), ("acme-01", "Deploy when green")):
            watch.seat_write(name, word="idle", unsent=unsent, reason="")
        shown = " ".join(" ".join(self.draw(40, 20, seats=2, cursor="acme-00")[0]).split())
        self.assertIn("1 / 2", shown)
        self.assertIn(f"¶ {text}", shown)

    def test_a_short_empty_screen_keeps_readings_without_reserving_page_keys(self):
        for width, height in ((30, 8), (28, 9)):
            for piped in (False, True):
                with self.subTest(width=width, height=height, piped=piped):
                    lines, _ = self.draw(width, height, seats=0, keys=LONG_KEYS,
                                         piped=piped)
                    self.assertIn("Claude 21%", lines[0])
                    self.assertIn("  no sessions; n starts one", lines)
                    self.assertIn("esc leave", lines[-1])
                    self.assertLessEqual(len(lines), height - 2, lines)
                    self.assertTrue(all(terminal.cells(line) <= width for line in lines), lines)

    def test_a_spent_week_says_its_credits_and_a_long_label_gives_way_first(self):
        self.meters["openai"] = {"meters": [{"name": "weekly", "used": 100, "window_secs": WEEK}],
                                 "credits": 62469.67}
        self.cfg["providers"]["acme_subscription_provider"] = dict(self.cfg["providers"]["openai"])
        self.meters["acme_subscription_provider"] = {
            "meters": [{"name": "weekly", "used": 17, "window_secs": WEEK}]}
        text = "\n".join(self.draw(30, 20)[0])
        self.assertIn("ChatGPT 62,469 credits left", text)
        self.assertRegex(text, r"Acme_Sub\S*… 83%")
        self.assertRegex("\n".join(self.draw(28, 30, seats=1)[0]),
                         r"  MiMo +[━╸─]+ +50% left")                 # the grid's too
        self.meters["openai"]["currency"] = "CHF"      # its label gives way, the line fits
        lines, _ = self.draw(28, 20, seats=1)
        self.assertIn("  CHF 62,469.67 credits left", lines)
        self.assertIn("  CHF 62,469.67 credits left", self.draw(28, 30, seats=1)[0])   # no grid
        self.assertEqual([line for line in lines if terminal.cells(line) > 28], [])

    def test_only_a_screen_with_no_room_for_a_seat_cuts_the_readings_and_says_so(self):
        lines, _ = self.draw(30, 9, keys=LONG_KEYS)
        self.assertLessEqual(len(lines), 7, lines)
        self.assertTrue(lines[0].endswith(" · …"), lines)
        self.assertTrue(any(re.match(r"[›> ] +\d+ +", line) for line in lines), lines)
        # a first reading as wide as the line keeps what it has left, its label giving way
        self.meters["anthropic"] = {"meters": [{"name": "weekly_all", "used": 100}],
                                    "credits": 62469.67}
        self.assertRegex(self.draw(30, 9, keys=LONG_KEYS)[0][0],
                         r"^  \S+… 62,469 credits left · …$")
        self.cfg["providers"] = {"acme_subscription_provider": dict(self.cfg["providers"]["openai"]),
                                 **self.cfg["providers"]}
        self.meters["acme_subscription_provider"] = {
            "meters": [{"name": "weekly", "used": 17, "window_secs": WEEK}]}
        self.assertRegex(self.draw(30, 9, keys=LONG_KEYS)[0][0],
                         r"^  Acme_Sub\S*… 83% · …$")

    def test_the_line_under_the_pointer_fits_and_reads_the_grid_it_lights(self):
        long = "acme_subscription_for_research_and_testing"
        self.cfg["providers"][long] = dict(self.cfg["providers"]["openai"])
        self.meters[long] = {"meters": [{"name": "weekly", "used": 50, "window_secs": WEEK}]}
        lines = self.point(40, 30, long.title())
        self.assertIn("  Acme_Subscription_For_Research_And_…",           # its label gives way
                      [line.rstrip() for line in lines])
        self.assertEqual([line for line in lines if terminal.cells(line) > 40], [])
        # a reading that would fold the grid lands mid-draw: the draw is the grid it read
        old = menu.usage_rows(self.cfg)
        self.meters["openai"] = {"meters": [{"name": "weekly", "used": 100, "window_secs": WEEK}],
                                 "credits": 62469.67, "currency": "CHF"}
        self.draw(28, 30, seats=1)
        new = menu.usage_rows(self.cfg)
        self.meters["openai"] = {"meters": [{"name": "weekly", "used": 31, "window_secs": WEEK}]}
        lines = self.point(28, 30, "ChatGPT", [old] + [new] * 5)
        self.assertTrue(any(re.match(r"  ChatGPT +━", line) for line in lines), lines)
        self.assertTrue(any(re.match("[ ›]  1   acme", line) for line in lines), lines)


if __name__ == "__main__":
    unittest.main()
