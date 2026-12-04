"""On `c`, Machines, Space alone flips the home's `builds and reviews` and `tests` marks, Enter
leaves config.toml's `work` as it was and the key line names no Enter; on a stand-in's page, the
key line reads `⏎ pick` on `make this the home` and `⏎ take back` on `becoming the home`."""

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
    def test_machines_pages_keys_follow_the_guide(self):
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

            term = Terminal(home, "attach", "--overlay", size=(160, 40),
                            env={"NO_COLOR": "1", "AK_NOW": LATER})
            for want, pressed in (("esc leave", ("c",)),
                                  (lambda s: "Machines" in s and "esc back" in s, ("Down",) * 5),
                                  ("› Machines", ("Enter",))):
                term.wait(want)
                term.keys(*pressed)
            term.wait(on_list)

            # Home's page: Enter leaves work as it was, and the key line names no Enter.
            term.keys("Enter")
            for row, after in (("builds and reviews ● on", "tests ○ off"),
                               ("tests ○ off", "runs at once")):
                keys = key_line(term.wait(lambda s, row=row: "config · machines · this one" in s
                                          and f"› {row}" in " ".join(s.split()) and "esc back" in s))
                self.assertTrue("␣ mark" in keys and "⏎" not in keys, keys)
                term.keys("Enter", "Down")
                term.wait(lambda s, row=after: f"› {row}" in " ".join(s.split()))
                self.assertEqual(akconfig.read(home)["work"], ["turns"])
            term.keys("Escape")
            term.wait(on_list)

            # Stand-in's pages (listed and apart): `⏎ pick` and `⏎ take back`.
            for title, downs in (("acme-box", 6), ("acme-mini", 0)):
                term.keys("Down", "Enter")
                term.wait(lambda s, title=title: f"config · machines · {title}" in s
                          and "make this the home" in s and "esc back" in s)
                if downs:
                    term.keys(*(["Down"] * downs))
                for want, key, act in (("› make this the home", "⏎ pick", ("Enter",)),
                                       ("› becoming the home", "⏎ take back", ("Enter",)),
                                       ("› make this the home", "⏎ pick", ("Escape",))):
                    self.assertIn(key, key_line(term.wait(want)))
                    term.keys(*act)
                term.wait(on_list)

            term.keys("Escape", "Escape", "Escape")
            self.assertEqual((term.exit_code(), home.calls("ssh")), (0, []))


if __name__ == "__main__":
    unittest.main()
