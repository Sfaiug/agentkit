"""`config · machines` lists each machine by its short name, and titles its page with it.

The short name is the part of the listed name after the last `@`, cut at its first `.` where that
part begins with a letter (`ak@acme-box.example.ts.net` shows as `acme-box`; `10.0.0.5` and
`acme-mac` stay whole).  Where two listed machines would show the same short name, each shows its
listed name.  Config.toml keeps the listed name as its key.

Black-box: AK_BIN under a terminal in a temporary HOME with invented machines and recorded
readings.  No machine is asked while drawing.
"""

from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal

MINUTE = 60


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMachineIsListedByItsShortName(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.at = time.time() - MINUTE
        fakeadapter.install(self.home, claude="pass")

    def reading(self, system="Linux", cores=8, memory=16, free=8, load=2.0):
        return {"checks": [[self.at - MINUTE, True], [self.at, True]], "said": {
            "at": self.at, "system": system, "processor": "arm64", "cores": cores,
            "memory_mb": memory * 1024, "free_mb": free * 1024, "load": load,
            "disk_free_mb": 102400, "battery": system == "macOS", "power": 1}}

    def write_machines(self, *names):
        self.config = akconfig.write(
            self.home, ["fable"],
            extra="".join(f'[machines."{name}"]\n' for name in names))
        self.home.write(".agentkit/state/machines.json", {
            "this one": self.reading(),
            **{name: self.reading() for name in names}})

    def open_page(self, width=140, env=None):
        self.term = Terminal(self.home, "attach", "--overlay", size=(width, 40),
                             env={"NO_COLOR": "1", **(env or {})})
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait(lambda screen: "agentkit · config " in screen
                       and "Machines" in screen and "esc back" in screen)
        self.term.keys(*(["Down"] * 5))       # one model, then the fifth config row
        self.term.wait("› Machines")
        self.term.keys("Enter")
        return self.term.wait(lambda screen: "config · machines" in screen
                              and "this one ● runs ● tests home" in " ".join(screen.split())
                              and "+ add a machine" in screen and "esc back" in screen)

    def row_of(self, screen, label):
        matches = [line for line in screen.splitlines()
                   if line.lstrip("› ").startswith(f"{label} ")]
        self.assertEqual(len(matches), 1, (label, screen))
        return matches[0]

    def leave(self, depth=3):
        self.term.keys(*(["Escape"] * depth))
        self.assertEqual(self.term.exit_code(), 0)
        self.assertEqual(self.home.calls("ssh"), [])

    def test_short_name_ipv4_and_page_title_keep_config_key(self):
        tailscale = "ak@acme-box.example.ts.net"
        ipv4 = "10.0.0.5"
        user_ipv4 = "ak@10.0.0.6"
        alias = "acme-mac"
        self.write_machines(tailscale, ipv4, user_ipv4, alias)
        screen = self.open_page()
        self.assertNotIn(tailscale, screen)
        self.assertNotIn(user_ipv4, screen)
        for label in ("acme-box", "10.0.0.5", "10.0.0.6", "acme-mac"):
            self.assertIn("● runs ● tests new", " ".join(self.row_of(screen, label).split()))

        # Enter opens the machine's page titled with its short name, and saves under its listed key.
        self.term.keys("Down")
        self.term.wait("› acme-box")
        self.term.keys("Enter")
        page = self.term.wait(lambda s: "config · machines · acme-box" in s
                              and "builds and reviews" in s and "esc back" in s)
        self.assertNotIn(tailscale, page)
        self.term.keys("Space")
        self.term.wait("○ off")
        cfg = akconfig.read(self.home)
        self.assertEqual(set(cfg["machines"]), {tailscale, ipv4, user_ipv4, alias})
        self.assertEqual(cfg["machines"][tailscale]["work"], ["tests"])
        self.leave(4)

    def test_two_machines_with_the_same_short_name_show_their_listed_names(self):
        first = "ak@acme-box.one.ts.net"
        second = "ak@acme-box.two.ts.net"
        plain = "acme-mac"
        other = "ak@acme-mac.example.ts.net"
        self.write_machines(first, second, plain, other)
        screen = self.open_page()
        for label in (first, second, plain, other):
            self.assertIn("● runs ● tests new", " ".join(self.row_of(screen, label).split()))

        # Enter on a colliding row titles its page with its listed name.
        self.term.keys("Down")
        self.term.wait(f"› {first}")
        self.term.keys("Enter")
        self.term.wait(lambda s: f"config · machines · {first}" in s
                       and "builds and reviews" in s and "esc back" in s)
        self.leave(4)

    def test_adding_a_colliding_machine_keeps_the_highlight_on_the_same_row(self):
        address = "ak@acme-box.example.ts.net"
        self.write_machines(address)
        self.open_page()
        self.term.keys("Down")
        self.term.wait("› acme-box")
        self.term.keys("Enter")
        self.term.wait(lambda s: "config · machines · acme-box" in s
                       and "builds and reviews" in s and "esc back" in s)
        self.write_machines(address, "acme-box")
        self.term.keys("Escape")
        screen = self.term.wait(lambda s: "config · machines" in s
                                and "+ add a machine" in s and address in s)
        self.assertTrue(self.row_of(screen, address).lstrip().startswith(f"› {address} "), screen)
        self.leave()

    def test_an_unjoined_stand_in_keeps_its_name_and_the_listed_machine_shows_its_address(self):
        address = "ak@acme-box.example.ts.net"
        self.write_machines(address)
        self.home.env["AK_NOW"] = "1789000000 50000 acme-boot-1"
        began = self.home.ak("standby", "--began")
        self.assertEqual(began.code, 0, began.out + began.err)
        copied = self.home.ak("standby", "--copied", "acme-box", *began.out.split(), "yes")
        self.assertEqual(copied.code, 0, copied.out + copied.err)
        screen = self.open_page(env={"AK_NOW": "1789000180 50180 acme-boot-1"})
        self.assertIn("● runs ● tests new", " ".join(self.row_of(screen, address).split()))
        self.assertIn("stand-in · copy 3m old", " ".join(self.row_of(screen, "acme-box").split()))
        self.term.keys("Down")
        self.term.wait(f"› {address}")
        self.term.keys("Enter")
        self.term.wait(lambda s: f"config · machines · {address}" in s
                       and "builds and reviews" in s and "esc back" in s)
        self.leave(4)


if __name__ == "__main__":
    unittest.main()
