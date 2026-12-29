"""A Codex composer drawn as a shaded block ends where its background colour ends.

Codex 0.179.0 draws its composer either between two `────` rules or on a background of its own
(`48;5;235`) with the status and key-hint rows on the default background below it.
"""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import watch

SHADE = "\x1b[38;5;189m\x1b[48;5;235m"
PAD = " " * 20
SHADE_EMPTY = ["", SHADE + PAD,
               f"\x1b[1m›\x1b[0m{SHADE} \x1b[2mAsk Codex to do anything\x1b[0m{SHADE}{PAD}", PAD]
STATUS_PAIRS = (
    ("persistent-warning", [
        "\x1b[39m\x1b[49m  \x1b[38;5;216mContext 94% used",
        "\x1b[39m  \x1b[1m\x1b[38;5;189m←\x1b[0m\x1b[38;5;103m for agents · "
        "\x1b[1m\x1b[38;5;189m?\x1b[0m\x1b[38;5;103m for shortcuts\x1b[39m" + PAD +
        "\x1b[38;5;5m∞ Persistent (77h 47m 58s)\x1b[38;5;103m · ⚠ \x1b[38;5;179m1 warning"
        "\x1b[38;5;103m · \x1b[1m\x1b[38;5;189mf2\x1b[0m\x1b[38;5;103m to view",
    ]),
    ("stalled-main", [
        "\x1b[39m\x1b[49m  \x1b[38;5;216mContext 82% used · Main [default]",
        "\x1b[39m  ↑ previous · ↓ next · enter expand · esc back" + PAD +
        "Goal stalled (/goal resume)",
    ]),
    ("agent-mode", [
        "\x1b[39m\x1b[49m  \x1b[38;5;216mContext 60% used · Agent",
        "\x1b[39m  enter/esc latest · ? shortcuts",
    ]),
)
DRAFT = (
    "Four of the runs launched earlier are stuck and will never recover by retrying. Cause: the",
    "config briefly had the option on, so each worker ended at launch.",
    "The cause is fixed: new launches work.",
)
DRAFT_TEXT = "".join(DRAFT).replace(" ", "")
RULE = "─" * 40
SCROLLED = PAD + "\x1b[2m{}\x1b[0m" + SHADE     # drawn at the right edge of a draft's row


def composer(*rows, footer=(), scrolled=""):
    """A shaded composer as tmux captures it, blank cells cut off the capture's end."""
    first = rows[0] + (SCROLLED.format(scrolled) if scrolled else PAD)
    return "\n".join([SHADE + PAD, f"\x1b[1m›\x1b[0m{SHADE} {first}",
                      *(f"  {row}{PAD}" for row in rows[1:]), PAD, *footer]).strip()


class CodexShadedComposer(unittest.TestCase):
    def test_empty_shaded_composer_reads_empty_under_each_status_and_hint_pair(self):
        for name, footer in STATUS_PAIRS:
            with self.subTest(footer=name):
                self.assertEqual(watch.composer_draft("codex", "\n".join(SHADE_EMPTY + footer)), "")

    def test_no_status_row_under_a_shaded_composer_is_read_as_its_draft(self):
        hints = STATUS_PAIRS[0][1][1]
        for status in ("gpt-6.1 medium · /home/acme/fix-api", "gpt-6.1 persistent · /home/acme/fix-api",
                       "Context 94% used", "gpt-6.1 persistent · /home/\n  acme/fix-api"):
            footer = [f"\x1b[39m\x1b[49m  {status}", hints]
            with self.subTest(status=status):
                self.assertEqual(watch.screen_state("codex", "\n".join(SHADE_EMPTY + footer))[:2],
                                 ("at_prompt", "prompt.suggestion"))
                self.assertEqual(watch.screen_state("codex", composer("Fix the", "login", footer=footer)),
                                 ("draft", "prompt.draft", "Fix the login"))

    def test_several_row_shaded_draft_reads_whole_without_status_or_hints(self):
        pane = "\n".join(["", SHADE + PAD, f"\x1b[1m›\x1b[0m{SHADE} {DRAFT[0]}{PAD}",
                          f"  {DRAFT[1]}{PAD}", PAD, f"  {DRAFT[2]}{PAD}", PAD, *STATUS_PAIRS[1][1]])
        self.assertEqual(watch.composer_draft("codex", pane), DRAFT_TEXT)
        self.assertEqual(watch._composer_rows("codex", pane, exact=True), list(DRAFT))

    def test_status_or_hint_words_inside_a_shaded_draft_stay_draft_text(self):
        pane = "\n".join([SHADE + PAD, f"\x1b[1m›\x1b[0m{SHADE} Check this footer:",
                          "  ? for shortcuts", "  Context 82% used · Main [default]",
                          PAD, *STATUS_PAIRS[1][1]])
        self.assertEqual(watch.composer_draft("codex", pane),
                         "Checkthisfooter:?forshortcutsContext82%used·Main[default]")

    def test_bright_draft_starting_like_placeholder_stays_a_draft(self):
        text = "Ask Codex whether the report is finished"
        block = [SHADE + PAD, f"\x1b[1m›\x1b[0m{SHADE} {text}{PAD}", PAD]
        footer = ["\x1b[39m\x1b[49m  \x1b[38;5;216mContext 82% used", "\x1b[39m  tab to queue message"]
        for exact, rows in (([text], block + footer), (None, block)):
            pane = "\n".join(rows)
            self.assertEqual(watch.composer_draft("codex", pane), text.replace(" ", ""))
            self.assertEqual(watch._composer_rows("codex", pane, exact=True), exact)
            with (patch.object(watch, "pane_text", return_value=pane),
                  patch.object(watch.config, "resolve_session", return_value="acme"),
                  patch.object(watch.orch, "harness_pane", return_value=None),
                  patch.object(watch, "_send_line", return_value=False) as send):
                self.assertIsNone(watch.type_checked({"name": "acme"}, "/goal resume", print, "codex"))
                self.assertFalse(send.called)

    def test_a_shaded_draft_scrolled_past_its_pane_is_unreadable_and_nothing_is_typed(self):
        for name, pane in (
                ("blank tail", composer("", "", "", "")),
                ("blank tail, marked", composer("", "", scrolled="↑")),
                ("last rows", composer("line 15", "line 16", scrolled="↑")),
                ("first row", composer("line 01", scrolled="↓")),
                ("prompt row cut off", "\n".join([f"{SHADE}  beta{PAD}", f"  › gamma{PAD}", PAD,
                                                 *STATUS_PAIRS[1][1]]))):
            with (self.subTest(name), patch.object(watch, "pane_text", return_value=pane),
                  patch.object(watch.config, "resolve_session", return_value="acme"),
                  patch.object(watch.orch, "harness_pane", return_value=None),
                  patch.object(watch, "_send_line", return_value=False) as send):
                self.assertIsNone(watch.composer_draft("codex", pane))
                self.assertIsNone(watch._composer_rows("codex", pane, exact=True))
                self.assertIsNone(watch.type_checked({"name": "acme"}, "/goal resume", print, "codex"))
                self.assertFalse(send.called)

    def test_a_stray_space_or_newline_wholly_on_screen_reads_empty(self):
        for rows in ((" ",), ("", "")):
            with self.subTest(rows=rows):
                pane = composer(*rows, footer=STATUS_PAIRS[1][1])
                self.assertEqual(watch.composer_draft("codex", pane), "")
                self.assertEqual(watch._composer_rows("codex", pane, exact=True), [])

    def test_a_shaded_draft_taller_than_the_tail_reads_whole(self):
        rows = [f"line number {at:02}" for at in range(1, 31)]
        pane = composer(*rows, footer=STATUS_PAIRS[1][1])
        self.assertEqual(watch.composer_draft("codex", pane), "".join(rows).replace(" ", ""))
        self.assertEqual(watch._composer_rows("codex", pane, exact=True), rows)

    def test_nothing_typed_on_the_shade_ends_the_composer(self):
        for rows in (("", "---", "title: Draft"), ("One", "tab to queue message", "Two"),
                     ("One", RULE, "› Two", "", "? for shortcuts")):
            for footer in ((), STATUS_PAIRS[1][1]):
                with self.subTest(rows=rows, footer=bool(footer)):
                    self.assertEqual(watch.composer_draft("codex", composer(*rows, footer=footer)),
                                     "".join(rows).replace(" ", ""))

    def test_ak_s_line_is_held_alone_or_by_its_end_where_it_is_scrolled(self):
        line = "Summarize the report and leave these notes here"
        for pane, holds in ((composer("Summarize the report", "and leave these notes here"), "line"),
                            (composer("and leave", "these notes here", scrolled="↑"), "line"),
                            (composer("", "", scrolled="↑"), "other"),
                            (composer(line, "tab to queue message"), "other")):
            with (self.subTest(pane=pane), patch.object(watch, "asking", return_value=False),
                  patch.object(watch, "_joined", return_value=[]),
                  patch.object(watch.config, "resolve_session", return_value="acme")):
                self.assertEqual(watch.composer_holds("acme", {"name": "acme"}, line,
                                                      harness="codex", pane=pane), holds)

    def test_a_shaded_placeholder_left_far_above_newer_output_is_no_composer(self):
        pane = "\n".join(SHADE_EMPTY + ["\x1b[0m$ ls", *["acme.txt"] * watch.PANE_LINES])
        self.assertIsNone(watch.composer_draft("codex", pane))

    def test_dim_past_shaded_prompt_without_a_composer_never_reads_empty(self):
        pane = "\n".join(["\x1b[48;5;8m", "\x1b[1;2m› \x1b[0m\x1b[48;5;8mReply with ok.",
                          "\x1b[49m", "\x1b[2m• \x1b[0mok"])
        self.assertNotEqual(watch.composer_draft("codex", pane), "")

    def test_ruled_empty_composer_and_draft_read_as_before(self):
        empty = "\n".join([RULE, "\x1b[1m›\x1b[0m \x1b[2mAsk Codex to do anything\x1b[0m",
                           RULE, *STATUS_PAIRS[0][1]])
        ruled_ask = "\n".join([RULE, "\x1b[1m›\x1b[0m Ask Codex whether the report is finished",
                               RULE, *STATUS_PAIRS[0][1]])
        draft = "\n".join([RULE, f"\x1b[1m›\x1b[0m {DRAFT[0]}", f"  {DRAFT[1]}", "",
                           f"  {DRAFT[2]}", RULE, *STATUS_PAIRS[1][1]])
        self.assertEqual(watch.composer_draft("codex", empty), "")
        self.assertEqual((watch.composer_draft("codex", ruled_ask),
                          watch._composer_rows("codex", ruled_ask, exact=True)), ("", None))
        self.assertEqual(watch.composer_draft("codex", draft), DRAFT_TEXT)


if __name__ == "__main__":
    unittest.main(verbosity=2)
