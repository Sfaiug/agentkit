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


class CodexShadedComposer(unittest.TestCase):
    def test_empty_shaded_composer_reads_empty_under_each_status_and_hint_pair(self):
        for name, footer in STATUS_PAIRS:
            with self.subTest(footer=name):
                self.assertEqual(watch.composer_draft("codex", "\n".join(SHADE_EMPTY + footer)), "")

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
                  patch.object(watch, "_send_line", return_value=False) as send):
                self.assertIsNone(watch.type_checked({"name": "acme"}, "/goal resume", print, "codex"))
                self.assertFalse(send.called)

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
