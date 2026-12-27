"""What ak tidies by itself goes to the tick's log, and an open menu stays on its seats: a seat
retired after its week costs the owner no screen to dismiss (the owner, 10 Nov 2026).

Black-box: ak in a person's terminal beside two live seats and the record of a third that tmux last
saw eight days ago.  Opening ak leaves the third where it is; a tick then forgets it while the
menu stands open, its dated line in the tick's log, and `j` moves the highlight, which a notice
standing in front of the menu would have taken instead.  After a reboot the menu brings cut-off
seats back through the same log; a log that cannot take a line leaves it for the owner to read,
and the boot resume goes on.
"""

import os
import re
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from fixtures.akterm import Terminal

BOOT = Path("/proc/sys/kernel/random/boot_id").is_file()
LIVE = ("fix-api", "tidy-docs")
# dated as the tick's own lines are
FORGOT = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d .*forgot the session acme, gone for 8d$",
                    re.MULTILINE)


def seats(home):
    """The two live seats and the week-old record; where that record is."""
    made = int(time.time()) - 600     # rows go in the order their seats were made
    for number, name in enumerate(LIVE):
        Seat(home, name, record={"created": made + number})
    seen = int(time.time()) - 8 * 86400
    Seat(home, "acme", alive=False, record={"created": seen - 86400, "seen": seen})
    return home.path / ".agentkit" / "state" / "session-acme.json"


def require(case, ok, reason):
    """Under AGENTKIT_ACCEPTANCE_REQUIRED=1, a missing prerequisite fails rather than skipping."""
    if not ok:
        if os.environ.get("AGENTKIT_ACCEPTANCE_REQUIRED") == "1":
            case.fail(f"{reason} under AGENTKIT_ACCEPTANCE_REQUIRED=1")
        case.skipTest(reason)


class TidyingIsLogged(unittest.TestCase):
    def test_a_seat_forgotten_by_a_tick_is_logged_and_the_open_menu_stays(self):
        require(self, REAL_TMUX, "no tmux installed")
        require(self, boxable(), "no bwrap able to box a tick here")
        with Home() as home:
            akconfig.write(home, ["opus"])
            home.write(".agentkit/state/gc.json", {"started_at": time.time()})
            record = seats(home)
            log = home.write(".agentkit/tmp/watch.log", "")
            menu = Terminal(home)
            menu.wait(lambda screen: "1   acme" in screen and f"2   {LIVE[0]}" in screen
                      and f"3   {LIVE[1]}" in screen)
            self.assertTrue(record.exists())
            done = home.tick(cron=True)
            self.assertEqual(done.code, 0, done.err)
            self.assertFalse(record.exists())
            menu.wait(lambda screen: f"›  1   {LIVE[0]}" in screen and f"2   {LIVE[1]}" in screen)
            menu.keys("j")
            menu.wait(f"›  2   {LIVE[1]}")
            self.assertRegex(log.read_text(encoding="utf-8"), FORGOT)
            menu.keys("Escape")
            self.assertEqual(menu.exit_code(), 0)

    def test_a_line_the_log_cannot_take_is_the_owners_and_boot_resume_goes_on(self):
        require(self, REAL_TMUX, "no tmux installed")
        require(self, BOOT, "no kernel boot id")
        with Home() as home:
            akconfig.write(home, ["opus"])
            made = int(time.time()) - 600
            for number, name in enumerate(LIVE):
                Seat(home, name, record={"created": made + number})
            for offset, name in enumerate(("acme", "beta")):
                Seat(home, name, alive=False, planned=True,
                     record={"created": made + len(LIVE) + offset})
            home.write(".agentkit/state/watch.json", {"boot_id": "before"})
            (home.path / ".agentkit" / "tmp" / "watch.log").mkdir(parents=True)  # takes no line
            menu = Terminal(home)
            menu.wait(lambda screen: "WARN not logged" in screen
                      and all(f"resumed {name} after reboot" in " ".join(screen.split())
                              for name in ("acme", "beta")))
            for name in ("acme", "beta"):
                self.assertEqual(home.tmux("has-session", "-t", f"={name}").code, 0)
            menu.keys("Escape")       # the notice
            menu.wait(lambda screen: f"›  1   {LIVE[0]}" in screen and f"2   {LIVE[1]}" in screen)
            menu.keys("Escape")
            self.assertEqual(menu.exit_code(), 0)


if __name__ == "__main__":
    unittest.main()
