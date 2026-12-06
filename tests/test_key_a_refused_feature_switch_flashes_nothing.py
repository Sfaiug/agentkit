"""A press on a feature switch blinks nothing until its `set` answers with another mark than the
switch had on screen when pressed; a refused press only shakes, and one answering the mark it
already had blinks nothing (the owner, 28 Nov 2026).

Black-box: on tests/test_key_a_press_on_a_feature_switch_blinks_its_mark.py's home in tmux with
AK_MOTION_CLOCK, every terminal write captured through `pipe-pane` so no transient blink escapes.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
from fixtures.akterm import SERVER
import test_key_a_press_on_a_feature_switch_blinks_its_mark as switch_blinks
import test_key_features_screen as features_screen

# `list` prints every row; `set` holds while `hold` exists, refuses on `refuse`, answers the row
# unchanged on `keep`, and otherwise flips the requested switch.
FAKE = """#!{python}
import json, sys, time
from pathlib import Path
here = Path(__file__).parent
with open(here / "calls.log", "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
rows = json.loads((here / "features.json").read_text())
if sys.argv[1] == "list":
    print(json.dumps(rows))
else:
    while (here / "hold").exists():
        time.sleep(0.01)
    if (here / "refuse").exists():
        print((here / "refuse").read_text().strip(), file=sys.stderr)
        sys.exit(1)
    feature, who, value = sys.argv[2:]
    row = next(row for row in rows if row["id"] == feature)
    if not (here / "keep").exists():
        row[who] = value == "on"
        (here / "features.json").write_text(json.dumps(rows))
    print(json.dumps(row))
"""


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ARefusedFeatureSwitchFlashesNothing(unittest.TestCase):
    at = switch_blinks.APressOnAFeatureSwitchBlinksItsMark.at
    shows = switch_blinks.APressOnAFeatureSwitchBlinksItsMark.shows
    blinks = switch_blinks.APressOnAFeatureSwitchBlinksItsMark.blinks
    opened = switch_blinks.APressOnAFeatureSwitchBlinksItsMark.opened
    settled = switch_blinks.APressOnAFeatureSwitchBlinksItsMark.settled
    lit = switch_blinks.APressOnAFeatureSwitchBlinksItsMark.lit

    @classmethod
    def setUpClass(cls):
        switch_blinks.APressOnAFeatureSwitchBlinksItsMark.setUpClass.__func__(cls)
        fake = cls.home.write("acme-features/features.py", FAKE.format(python=sys.executable))
        fake.chmod(0o755)

    def setUp(self):
        switch_blinks.APressOnAFeatureSwitchBlinksItsMark.setUp(self)
        for name in ("refuse", "keep"):
            self.home.path.joinpath("acme-features", name).unlink(missing_ok=True)

    def _raw_since(self, raw, mark):
        return raw.read_bytes()[mark:].decode("utf-8", "replace")

    def test_a_switch_blinks_only_once_its_set_changes_its_mark(self):
        self.term = self.opened()
        first = self.settled()
        mark = next(row[0][1] for row in first if plain(row).startswith("›"))
        self.accent = next("48" + part[2:] for part in mark if part.startswith("38;"))
        head = plain(first[2])
        you = range(head.index("you"), head.index("you") + len("you"))
        dark = next(n for n, row in enumerate(first) if "Dark mode" in plain(row))
        mark_col = plain(first[dark]).index("○", you.start)

        raw = self.home.root / "raw"
        raw.write_bytes(b"")
        self.home.tmux("pipe-pane", "-t", self.term.pane, f"cat >{raw}", server=SERVER)

        # 1. Held: no frame blinks its cell while `set` runs; released refusing: shakes, no blink.
        hold = self.home.write("acme-features/hold", "")
        refuse = self.home.write("acme-features/refuse", "only the owner may switch dark\n")
        raw_mark = len(raw.read_bytes())
        self.term.keys("Space")
        self.shows(lambda _: ["set", "dark", "you", "on"]
                   in features_screen.FeaturesScreen.calls(self))
        self.at(self.now + 0.25)        # past WAIT: the rule glides while `set` is held
        self.shows(lambda rows: len({look for _, look in rows[1]}) > 1)
        self.shows(lambda _: len(raw.read_bytes()) > raw_mark)
        self.assertNotIn(self.accent, self._raw_since(raw, raw_mark),
                         "switch blinked while set was still held")

        hold.unlink()
        shake_start = self.now
        self.shows(lambda rows: "only the owner may switch dark" in "\n".join(map(plain, rows))
                   and plain(rows[dark]).index("○") == mark_col - 1)
        self.at(shake_start + 0.07)
        self.shows(lambda rows: plain(rows[dark]).index("○") == mark_col + 1)
        self.at(shake_start + 0.13)
        self.shows(lambda rows: plain(rows[dark]).index("○") == mark_col - 1)
        self.at(shake_start + 0.25)
        self.shows(lambda rows: plain(rows[dark]).index("○") == mark_col
                   and len({look for _, look in rows[1]}) == 1)
        self.shows(lambda _: "only the owner may switch dark" in self._raw_since(raw, raw_mark))
        self.assertNotIn(self.accent, self._raw_since(raw, raw_mark),
                         "refused switch blinked")

        # 2. Released answering the mark it already had: no frame blinks its cell.
        refuse.unlink()
        keep = self.home.write("acme-features/keep", "")
        hold = self.home.write("acme-features/hold", "")
        calls_before = len(features_screen.FeaturesScreen.calls(self))
        raw_mark = len(raw.read_bytes())
        self.term.keys("Space")
        self.shows(lambda _: ["set", "dark", "you", "on"]
                   in features_screen.FeaturesScreen.calls(self)[calls_before:])
        self.at(self.now + 0.25)
        self.shows(lambda rows: len({look for _, look in rows[1]}) > 1)
        self.shows(lambda _: len(raw.read_bytes()) > raw_mark)
        self.assertNotIn(self.accent, self._raw_since(raw, raw_mark),
                         "switch blinked while unchanged set was held")

        after_hold = len(raw.read_bytes())
        hold.unlink()
        self.shows(lambda rows: len({look for _, look in rows[1]}) == 1)
        self.shows(lambda _: len(raw.read_bytes()) > after_hold)
        after_keep = self.settled()
        self.assertEqual(plain(after_keep[dark])[mark_col], "○")
        self.assertNotIn(self.accent, self._raw_since(raw, raw_mark),
                         "unchanged switch blinked")

        # 3. Released changing the mark: blinks once `set` answers, then flips.
        keep.unlink()
        hold = self.home.write("acme-features/hold", "")
        calls_before = len(features_screen.FeaturesScreen.calls(self))
        raw_mark = len(raw.read_bytes())
        self.term.keys("Space")
        self.shows(lambda _: ["set", "dark", "you", "on"]
                   in features_screen.FeaturesScreen.calls(self)[calls_before:])
        self.assertNotIn(self.accent, self._raw_since(raw, raw_mark),
                         "switch blinked before changing set answered")

        hold.unlink()
        self.blinks(after_keep, dark, you)
        self.shows(lambda _: self.accent in self._raw_since(raw, raw_mark))
        self.at(self.now + 0.5)
        self.shows(lambda rows: "●" in plain(rows[dark])[you.start:you.stop]
                   and all(self.accent not in look for _, look in rows[dark]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
