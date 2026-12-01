"""Antigravity 1.5.18 keeps its composer open during a footerless working turn."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, watch  # noqa: E402
from test_antigravity_seat_states import pane

RULE = "─" * 120
SPINNER = "⣾  Running command..."


def composer(row=">"):
    return f"{RULE}\n{row}\n{RULE}"


class AgySeatStates(unittest.TestCase):
    def test_live_working_capture_keeps_the_seat_busy(self):
        tail = watch.pane_tail(pane("1.5-working"))
        expected = ("working", "working.spinner", "⣷  Running command... 2s")
        self.assertEqual(watch.screen_state("antigravity", tail), expected)
        found = watch.classify("antigravity", tail, None, None, {}, 10000.0)
        self.assertEqual((found["state"], found["rule"], found["evidence"]), expected)
        self.assertFalse(watch._free("antigravity", found))

    def test_footerless_turns_with_tips_queue_background_commands_and_drafts(self):
        tip = "└ Tip: Press ctrl+o to expand tool details."
        tray = f"● [12:08:46] sleep 45 running\n  ↓ 1 more\n{RULE}"
        for spinner, rows in (
                ("⣯  Generating...", [composer()]),
                ("⠋  Loading...", [tip, composer()]),
                (SPINNER, ["▸ queued message", composer()]),
                (SPINNER, ["▸ queued message", tip, composer()]),
                (SPINNER, [tip, "  or collapse them.", "▸ first message", "  continued",
                           "▸ next message", composer(), tray]),
                (SPINNER, [composer("> unsent draft")]),
                (SPINNER, [composer("> first line\n  second line")])):
            with self.subTest(spinner=spinner, rows=rows):
                tail = watch.pane_tail("\n".join([spinner, *rows]))
                self.assertEqual(watch.screen_state("antigravity", tail),
                                 ("working", "working.spinner", spinner))

    def test_a_spinner_over_a_tall_queue_or_draft_is_read_up_the_whole_capture(self):
        queue = [f"▸ queued note {n}" for n in range(1, 15)]
        draft = composer("\n".join(["> tell me more", *(f"  acme row {n}" for n in range(20))]))
        for rows in ([SPINNER, *queue, composer()], [SPINNER, draft]):
            with self.subTest(rows=rows[1]):
                pane = "\n".join(rows)
                self.assertEqual(watch.screen_state("antigravity", pane),
                                 ("working", "working.spinner", SPINNER))
                # a caller handing over only a tail has that tail read
                self.assertNotEqual(watch.screen_state("antigravity", watch.pane_tail(pane))[0],
                                    "working")
        with self.assertRaises(config.Error):
            watch._rule({"state": "working", "whole": True}, "adapters/acme.toml")

    def test_a_tall_draft_reads_draft_not_free_with_tail_evidence(self):
        rows = [f"  acme row {n}" for n in range(20)]
        tail_evidence = " ".join(f"acme row {n}" for n in range(6, 20))[:160]
        for label, screen in (
                ("text on mark", composer("\n".join(["> tell me more", *rows]))),
                ("bare mark", composer("\n".join([">", "  later text", *rows])))):
            with self.subTest(label=label):
                found = watch.classify("antigravity", screen, None, None, {}, 10000.0)
                self.assertEqual((found["state"], found["rule"], found["evidence"]),
                                 ("draft", "draft.typed", tail_evidence))
                self.assertFalse(watch._free("antigravity", found))
        # older ruled prompt (bare or marked) and 200-row captures with no closing rule
        for label, screen, expected in (
                ("old bare prompt",
                 "\n".join([composer(">\n  old"), *(f"  reply {n}" for n in range(20)), composer()]),
                 ("at_prompt", "prompt.composer")),
                ("200-row unclosed bare mark",
                 "\n".join([RULE, ">", *(f"  acme row {n}" for n in range(198))]),
                 (None, ""))):
            with self.subTest(label=label):
                self.assertEqual(watch.screen_state("antigravity", screen)[:2], expected)

    def test_a_whole_rule_reads_every_content_row_and_binds_a_composer_rule_too(self):
        middle = ["middle"] * 15
        for bottom in ([">", "● tray"], ["● tray", ">"]):
            rows = r"^start\n(?:middle\n){15}" + r"\n".join(bottom) + r"\Z"
            manifest = {"screen": {"composer": "^>$", "tray": "● .+"}, "rule": [
                {"id": "working.acme", "state": "working", "lines": 1, "whole": True,
                 "rows": rows}]}
            with self.subTest(bottom=bottom), patch.object(watch.config, "manifest",
                                                           return_value=manifest):
                screen = "\n".join(["start", *middle, *bottom])
                self.assertEqual(watch.screen_state("acme", screen),
                                 ("working", "working.acme", "start"))
        for name, state, bottom in (
                ("prompt.draft", "draft", "❯ draft"),
                ("prompt.suggestion", "at_prompt", "❯ \x1b[2msuggestion\x1b[0m")):
            # without `whole`, a composer rule reads its composer alone, as it always has
            for whole, first, expected in ((True, "start", state), (True, "different", None),
                                           (False, "different", state)):
                manifest = {"rule": [{"id": name, "state": state, "lines": 1, "whole": whole,
                                      "rows": r"^start\n(?:middle\n){15}"}]}
                with self.subTest(name=name, whole=whole, first=first), patch.object(
                        watch.config, "manifest", return_value=manifest):
                    screen = "\n".join([first, *middle, bottom])
                    self.assertEqual(watch.screen_state("acme", screen)[0], expected)

    def test_idle_muted_hint_is_an_empty_prompt(self):
        hint = "Auto mode: edits & safe commands auto-approved (shift+tab to cycle)"
        for footer in ("", "\n? for shortcuts"):
            with self.subTest(footer=footer):
                tail = composer(f"\x1b[38;5;111m>\x1b[39m \x1b[38;5;103m{hint}\x1b[39m") + footer
                self.assertEqual(watch.screen_state("antigravity", tail)[:2],
                                 ("at_prompt", "prompt.composer"))
                self.assertEqual(watch.composer_draft("antigravity", tail), "")

    def test_only_a_spinner_above_the_live_footerless_composer_counts(self):
        idle = ("at_prompt", "prompt.composer")
        for rows, expected in (
                (["  " + SPINNER, composer()], idle),
                ([composer("> " + SPINNER)], ("draft", "draft.typed")),
                ([SPINNER, composer("> earlier turn"), composer()], idle),
                ([SPINNER, composer(), "? for shortcuts"], idle)):
            with self.subTest(rows=rows):
                self.assertEqual(watch.screen_state("antigravity", "\n".join(rows))[:2], expected)

    def test_spinner_rule_precedence(self):
        ids = [rule["id"] for rule in watch.screen("antigravity")["rules"]]
        spinner = ids.index("working.spinner")
        asking = [name for name in ids if name.startswith("asking.")]
        for name in (*asking, "draft.chooser", "working.cancel"):
            self.assertIn(name, ids[:spinner])
        for name in ("draft.typed", "prompt.composer"):
            self.assertIn(name, ids[spinner + 1:])

        tail = f"{SPINNER}\n{composer()}\nesc to cancel"
        self.assertEqual(watch.screen_state("antigravity", tail)[:2], ("working", "working.cancel"))

        for name, expected in (("permission", ("asking", "asking.permission")),
                               ("question", ("asking", "asking.question")),
                               ("chooser", ("draft", "draft.chooser"))):
            with self.subTest(name=name):
                controls = watch.pane_tail(pane(name)).splitlines()[-8:]
                tail = "\n".join([SPINNER, *controls])
                self.assertEqual(watch.screen_state("antigravity", tail)[:2], expected)

    def test_footerless_held_reads_the_composer_and_background_list_at_the_bottom(self):
        hint = "Auto mode: edits & safe commands auto-approved (shift+tab to cycle)"
        running = [f"  ● [14:54:4{n}] sleep 900 running" for n in range(5)]
        tray3 = "\n".join([*running[:3], RULE])
        tray12 = "\n".join([*running, "  ↓ 7 more", RULE])
        quoted = "\n".join([composer("> quoted"), "  ● [12:00:00] fake running", RULE])
        ruled = composer("> first line\n  ────────\n  second line")
        for label, screen, expected in (
                ("empty composer", f"  STARTED\n{composer()}", []),
                ("muted hint", composer(f"\x1b[38;5;111m>\x1b[39m \x1b[38;5;103m{hint}\x1b[39m"),
                 []),
                ("single-line draft", composer("> unsent draft"), []),
                ("multi-line draft", composer("> first line\n  second line"), []),
                ("rule-shaped continuation", ruled, []),
                ("rule-shaped continuation with running", f"{ruled}\n{running[0]}\n{RULE}",
                 ["shell"]),
                ("bare mark multi-line draft", composer(">\n  later text"), []),
                ("three running", f"  STARTED\n{composer()}\n{tray3}", ["shell"] * 3),
                ("five running and overflow", f"  STARTED\n{composer()}\n{tray12}", ["shell"] * 6),
                ("more-background-draft capture", pane("more-background-draft"), ["shell"] * 5),
                ("1.5-working capture", pane("1.5-working"), []),
                ("quoted list above empty composer", f"{quoted}\n  STARTED\n{composer()}", []),
                ("quoted list above running composer",
                 f"{quoted}\n  STARTED\n{composer()}\n{running[0]}\n{RULE}", ["shell"]),
                # other last rows are unread
                ("no composer box", f"  STARTED\n{RULE}\n{running[0]}\n{RULE}", None),
                ("non-running status", f"{composer()}\n  ● [14:54:48] sleep 900 done\n{RULE}", None),
                ("overflow without running row", f"{composer()}\n  ↓ 7 more\n{RULE}", None),
                ("two overflow rows", f"{composer()}\n{running[0]}\n  ↓ 7 more\n  ↓ 1 more\n{RULE}",
                 None),
                ("unclosed list", f"{composer()}\n{running[0]}", None),
                ("scrolled-off tall draft", "\n".join([*(f"  acme row {n}" for n in range(20)), RULE]),
                 None),
                ("footerless chooser", "\n".join(pane("chooser").rstrip().splitlines()[:-1]), None),
                ("footerless trust dialog", "\n".join(pane("dialog").rstrip().splitlines()[:-1]), None),
                # agy 1.3.5 footered screens still read as on main
                ("1.3.5 background", pane("background"), ["shell"]),
                ("1.3.5 background draft", pane("background-draft"), ["shell"]),
                ("1.3.5 idle", pane("bracketed-label"), []),
                ("1.3.5 tall draft", pane("tall-line"), []),
                ("1.3.5 narrow", pane("narrow"), None),
                ("1.3.5 working", pane("working"), None)):
            with self.subTest(label=label):
                self.assertEqual(watch.screen_holds("antigravity", watch.pane_tail(screen)),
                                 expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
