"""On `c`, Machines, Space alone flips the home's `builds` and `tests` marks, Enter
leaves config.toml's `work` as it was and the key line names no Enter; on a stand-in's word, the
key line reads `⏎ make home`, and `⏎ stay home` once it is to be the home."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal

TOLD, LATER, AT = "1789000000 50000 acme-boot-1", "1789000180 50180 acme-boot-1", 1789000000 - 60


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheMachinesPagesKeysDoWhatTheGuideSays(unittest.TestCase):
    def test_a_row_s_marks_and_word_follow_the_guide(self):
        reading = lambda name: {"checks": [[AT, True]], "said": {"at": AT, "name": name,
            "cores": 4, "battery": False, "memory_mb": 8192, "free_mb": 4096, "load": 1}}
        key_line = lambda s: next(line for line in reversed(s.splitlines()) if line.strip())
        on_list = lambda s: "config · machines" in s and "+ add a machine" in s
        with Home() as home:
            fakeadapter.install(home, claude="pass")
            akconfig.write(home, ["fable"], settings={"work": ["turns"]},
                           extra="[machines.acme-box]\n")
            home.write(".agentkit/state/machines.json", {
                "this one": reading("acme-home"), "acme-box": reading("acme-vm")})
            home.env["AK_NOW"] = TOLD
            for host, takes in (("acme-vm", "yes"), ("acme-mini", "back")):
                began = home.ak("standby", "--began")
                done = home.ak("standby", "--copied", host, *began.out.split(), takes)
                self.assertEqual((began.code, done.code), (0, 0), began.err + done.err)

            term = Terminal(home, size=(160, 40), env={"NO_COLOR": "1", "AK_NOW": LATER})
            term.open("Machines")
            term.wait(on_list)

            # The home's marks: Enter leaves work as it was, and the key line names no Enter.
            for row in ("■ builds [□ tests]", "[■ builds] □ tests"):
                term.keys("Left")
                term.wait(lambda s, row=row: row in " ".join(s.split())
                          and "␣ mark" in key_line(s) and "⏎" not in key_line(s))
                term.keys("Enter")

            # A stand-in's word (listed and apart): `⏎ make home` and `⏎ stay home`.
            for name, keys in (("acme-box", ("Down", *["Right"] * 3)), ("acme-mini", ("Down",))):
                term.keys(*keys)
                for want in ("make home", "stay home"):
                    term.wait(lambda s, name=name, want=want: f"› {name} " in s
                              and f"[{want}]" in s and f"⏎ {want} " in key_line(s))
                    term.keys("Enter")
                term.wait("[make home]")
                self.assertEqual(akconfig.read(home)["work"], ["turns"])

            term.keys("Escape", "Escape", "Escape")
            self.assertEqual((term.exit_code(), home.calls("ssh")), (0, []))


if __name__ == "__main__":
    unittest.main()
