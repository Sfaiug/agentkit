"""A seat's status bar is two lines: what the seat is, then its tasks.

Line one: its word as a chip, on its colour in the text that reads on it, bold for `! needs you`
-- the seat's name in bold, and its progress line.  Line two: how many tasks are at each stage,
then what needs you that no chat shows (an expired login, a parked run), its buttons at its
right end, their signs dim, their words muted.  Both, and tmux's message line and prompt, stand
on the terminal's own colours; tmux's selection is in the theme, each in the one in force as the
bar is written.
A question is the chat's last message or card, so line two never repeats it.
The height is two on every write, so a seat dressed with one line gets its second at its next
redraw and no pane resizes after; the bar is statusbar.py's alone, and no `@ak_runs` tally is
left.  Offline: a temporary HOME, `orch.tmux_out` patched; no tmux runs.
"""

import os
import re
import subprocess
import unittest
from unittest.mock import patch

from fixtures.sandbox import REPO, Sandbox
from agentkit import config, menu, notify, orch, run, statusbar, terminal, themes, watch
from agentkit.guard import commands  # noqa: E402
from agentkit import record

NOW = 1_800_000_000
MUTED = themes.ROLES["muted"][themes.BLACK]     # a home that kept no light answer draws black


def drawn(value):
    """An option's text as tmux draws it: styles dropped, the doubled `#` single."""
    return re.sub(r"#\[[^\]]*\]", "", value).replace("##", "#")


class TwoLines(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        (config.CODE / "acme" / ".git").mkdir(parents=True)
        self.repo = str(config.CODE / "acme")
        self.seat = {"name": "fix-api", "repo": self.repo, "path": self.repo, "created": NOW,
                     "attached": False, "exited": False, "legacy": False, "resumable": False}
        config.save_session(self.cfg, "fix-api", "fable", ["astra"],
                            {"repo": self.repo, "cwd": self.repo})
        self.options, self.calls = {}, []
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=self.tmux))
        self.stack.enter_context(patch.object(orch, "sessions", return_value=[self.seat]))
        self.stack.enter_context(patch.object(watch, "seat_model",
                                              return_value=("claude", "anthropic")))
        self.stack.enter_context(patch.object(watch, "pane_text", return_value="$ "))
        self.stack.enter_context(patch.object(menu.time, "time", return_value=NOW))

    def tmux(self, *args, socket=None, **_kw):
        self.calls.append((args, socket))
        for command in commands(args):
            if command[0] == "set-option" and "-t" in command:
                self.options[command[command.index("-t") + 2]] = command[-1]
        return 0, ""

    def plan(self, done, total):
        config.plan_path("fix-api").write_text(
            "".join(["- [x] done\n"] * done + ["- [ ] todo\n"] * (total - done)))

    def going(self):
        directory = config.RUNS / "20260101-0900-going"
        directory.mkdir(parents=True)
        record.save_state(directory, {"run_id": directory.name, "title": "Task", "state": "running",
                                      "verdict": None, "launched_session": "fix-api",
                                      "reported": False, "repo": self.repo, "executor": "opus",
                                      "reviewer": "astra", "rounds": 2, "round_summaries": [],
                                      "finished_at": None, "started_at": NOW - 600})

    def test_a_dressing_a_seat_gives_it_two_lines_in_its_theme(self):
        statusbar.dress("fix-api")
        self.assertEqual(self.options["status"], "2")
        for style in ("status-style", "message-style", "message-command-style"):
            self.assertEqual(self.options[style], "default")     # the terminal's, never green
        self.assertEqual(self.options["mode-style"], "fg=#e2e8ef,bg=#08305d")
        self.assertEqual(self.options["set-titles"], "on")
        self.assertEqual(self.options["status-format[0]"], statusbar.FORMATS[0])
        self.assertEqual(self.options["status-format[1]"], statusbar.FORMATS[1])
        top = self.options[statusbar.TOP]
        self.assertEqual(drawn(top), " fix-api")
        self.assertIn("#[bold]fix-api#[nobold]", top)
        self.assertEqual(drawn(self.options[statusbar.WHY]), "")
        self.assertEqual(self.options[statusbar.KEY],
                         f"#[fg=#868d97]Ctrl-b m#[fg=#{MUTED}]  menu #[default]")
        self.assertEqual(self.options["set-titles-string"], "fix-api")
        # ak's own server and this seat's own options, never the server's or another's
        for args, socket in self.calls:
            self.assertEqual(socket, "agentkit-test")
            # beside the read of the other seats it counts, and the clicks on what it says
            if args[0] not in ("bind-key", "list-sessions"):
                self.assertEqual(args[:3], ("set-option", "-t", "=fix-api:"))

    def test_a1_a_theme_chosen_since_is_the_next_write_s(self):
        statusbar.dress("fix-api")
        config.STATE.mkdir(parents=True, exist_ok=True)
        (config.STATE / terminal.KEPT).write_text("light\n")     # a menu's terminal's answer
        statusbar.dress("fix-api")
        self.assertEqual(self.options["status-style"], "default")
        self.assertEqual(self.options["mode-style"], "fg=#181c22,bg=#dcecff")
        for option in (statusbar.KEY, statusbar.OPTIONS):
            self.assertIn("#[fg=#535962]", self.options[option])

    def test_b_a_working_seat_draws_its_word_its_line_and_its_tasks(self):
        self.plan(2, 5)
        self.going()
        self.assertEqual(watch.announce_state(self.seat, cfg=self.cfg)["word"], "working")
        top = self.options[statusbar.TOP]
        self.assertTrue(top.startswith(" #[fg=#000000,bg=#4da3ff] ● working #[default]"
                                       "        #[bold]fix-api"), top)
        # two of five done: the line in working's colour, then its count
        bar = menu.last_column("working", 2, 5, statusbar.BARS[0], tmux=True)
        self.assertTrue(top.endswith(f"fix-api#[nobold]   {bar}"), top)
        self.assertEqual(drawn(top), f"  ● working         fix-api   {drawn(bar)}")
        # one building, never its name: right under that line, and from the left edge
        self.assertEqual(drawn(self.options[statusbar.UNDER]), f"{' ' * 30} 1 {'─' * 22}")
        self.assertEqual(drawn(self.options[statusbar.WHY]), f"  1 {'─' * 22}")
        self.assertEqual(drawn(self.options[statusbar.KEY]), "Ctrl-b m  menu ")
        self.assertEqual(self.options["set-titles-string"], "fix-api · working")

    def test_c_a_seat_that_needs_you_says_so_loud_and_its_question_stays_on_its_screen(self):
        notify.record("fix-api", "needs", "Merge 50% of #75 first?")
        self.assertEqual(watch.announce_state(self.seat, cfg=self.cfg)["word"], "needs you")
        top, why = self.options[statusbar.TOP], self.options[statusbar.WHY]
        self.assertIn("#[fg=#000000,bg=#d79200,bold] ! needs you #[default]   ", top)
        self.assertEqual(drawn(top), "  ! needs you       fix-api")
        self.assertEqual(drawn(why), "")
        self.assertNotIn("Merge", "".join(self.options.values()))
        self.assertEqual(drawn(self.options[statusbar.KEY]), "Ctrl-b m  menu ")

    def test_c1_what_needs_you_outside_the_chat_stands_after_the_squares(self):
        reason = "GitHub is logged out: run `gh auth login -p https -w`"
        said = {"word": "needs you", "reason": reason}
        statusbar.redress(self.seat, said)
        # no task in flight: the reason at every width, so the narrowest client still cuts it
        self.assertEqual([drawn(self.options[option]) for option in statusbar.WHYS],
                         [f"  {reason}"] * len(statusbar.WHYS))
        self.going()
        statusbar.redress(self.seat, said)
        self.assertEqual([drawn(self.options[option]) for option in statusbar.WHYS],
                         [f"{' ' * 30} 1 {'─' * 22}   {reason}", f"  1 {'─' * 22}   {reason}", f"  1 {'─' * 20}"])

    def test_a_display_failure_is_harmless_and_a_stop_still_reaches_the_caller(self):
        self.going()
        with patch.object(statusbar, "counts", side_effect=[RuntimeError, record.StopRequested]):
            statusbar.redress(self.seat, {"word": "working"})
            with self.assertRaises(record.StopRequested):
                statusbar.redress(self.seat, {"word": "working"})
        with patch.object(orch, "tmux_out", side_effect=[RuntimeError, record.StopRequested]):
            statusbar.retell(self.seat, news=True)
            with self.assertRaises(record.StopRequested):
                statusbar.retell(self.seat, news=True)

    def test_c2_a_seat_waiting_to_land_keeps_its_line(self):
        self.plan(2, 5)
        statusbar.redress(self.seat, {"word": "working",
                                      "reason": "waiting · 3rd in line to land on main"})
        bar = menu.last_column("working", 2, 5, statusbar.BARS[0], tmux=True)
        self.assertTrue(self.options[statusbar.TOP].endswith(f"fix-api#[nobold]   {bar}"))

    def test_d_a_done_seat_offers_the_menu_key(self):
        top, why, key, title = statusbar.lines("fix-api", "done", "", "astra builds")
        self.assertIn("#[fg=#000000,bg=#33b65f] ✓ done    #[default]     ", top)
        self.assertEqual(drawn(why), "  astra builds")
        self.assertEqual(drawn(key), "Ctrl-b m  menu ")
        self.assertEqual(title, "fix-api · done")

    def test_e_a_client_short_of_room_keeps_its_tasks(self):
        versions = statusbar.whys({"tasks": [(0, "moving")] * 101})
        self.assertEqual(len(versions), len(statusbar.WHYS))
        self.assertTrue(all("101" in drawn(version) for version in versions), versions)
        # from the left edge, which fits beside the key on a client 40 columns wide
        self.assertEqual(drawn(versions[-1]), f" 101 {'─' * 18}")
        self.assertLessEqual(len(drawn(statusbar._indent(versions[-1]))) + statusbar._KEY_CELLS + 1, 40)

    def test_f_a_seat_dressed_with_one_line_gets_two_and_a_legacy_seat_is_never_written(self):
        watch.announce_state(self.seat, cfg=self.cfg)
        self.assertEqual(self.options["status"], "2")     # the height dress sets, never another
        self.assertEqual(self.options["status-format[1]"], statusbar.FORMATS[1])
        self.calls.clear()
        watch.announce_state(dict(self.seat, legacy=True), cfg=self.cfg)
        self.assertEqual([args for args, _ in self.calls if args[0] == "set-option"], [])

    def test_g_each_line_is_cut_on_the_client_drawing_it_and_menu_stays_whole(self):
        statusbar.dress("fix-api")
        top, bottom = statusbar.FORMATS
        self.assertIn("client_width", top)
        left = self.options[statusbar.LEFT]
        self.assertIn(f"…:{statusbar.WHYS[-1]}}}", left)
        # the options read as formats are ak's own picks; each text is drawn as it is
        self.assertNotRegex(top + left, "E[:;]")
        self.assertEqual(set(re.findall(r"E:(@\w+)", bottom)), {statusbar.LEFT, statusbar.ANSWERS})
        self.assertLess(len(bottom), 1000)      # short enough to read

    def test_h_the_bar_has_one_home_and_no_run_tally(self):
        for module, name in ((orch, "bar"), (orch, "dress"), (orch, "set_runs"),
                             (orch, "RUNS_OPTION"), (menu, "redress"), (menu, "bar_tally"),
                             (run, "refresh_seat_tally"), (watch, "announce")):
            self.assertFalse(hasattr(module, name), f"{module.__name__}.{name}")
        found = subprocess.run(["git", "-C", str(REPO), "grep", "-n", "@ak_runs", "--",
                                "agentkit", "bin", "hooks", "install.sh"],
                               capture_output=True, text=True).stdout
        self.assertEqual(found, "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
