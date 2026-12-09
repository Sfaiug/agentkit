"""A laptop install gives a client command that runs as pasted from any folder.

After README.md's install line, a laptop install names the running install.sh by its shell-quoted
absolute path with `--client NAME` and explains what replaces NAME, with no shell syntax left
unquoted.  Black-box: a laptop install made as tests/test_key_install_says_what_this_machine_is.py
does, with its client line taken from stdout, NAME replaced by `acme-vm`, and run by `bash -c`
from another folder against a recorder in place of install.sh, for both a plain checkout path and
one holding a space.
"""

from pathlib import Path
import shlex
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import LOG, Home
from test_key_install_says_what_this_machine_is import ANSWER, INSTALL_LINE, NEW_TERMINAL, README

PROMPT = "then here, with what you type after ssh to reach that machine in place of NAME:"


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class LaptopClientCommand(unittest.TestCase):
    def check_checkout(self, folder, mode=0o755):
        with Home() as home:
            installer.prepare(home)
            installer.own_home(home)
            home.env["AK_LIMA_CIDATA"] = str(home.root / "lima-cidata")

            checkout = home.root / folder
            script = installer.copy(checkout)
            script.chmod(mode)
            (checkout / "README.md").write_text(README)
            (checkout / "tools" / "machine.sh").write_text(ANSWER.format(battery=1))

            # Invoked relatively from the checkout so a non-absolute printed path fails below.
            done = home.run("bash", "./install.sh", "--server", cwd=checkout)
            self.assertEqual(done.code, 0, done.out + done.err)

            lines = done.out.removesuffix(NEW_TERMINAL).splitlines()
            self.assertGreaterEqual(len(lines), 3, done.out)
            self.assertEqual(lines[-3], f"  {INSTALL_LINE}", done.out)
            self.assertEqual(lines[-2], PROMPT, done.out)
            client_line = lines[-1]
            self.assertTrue(client_line.startswith("  "), client_line)
            self.assertTrue(client_line.endswith(" --client NAME"), client_line)
            want = (["bash"] if mode == 0o644 else []) + [str(script), "--client", "NAME"]
            self.assertEqual(shlex.split(client_line), want, client_line)

            script.write_text(LOG.format(
                python=shlex.quote(sys.executable),
                log=shlex.quote(str(home.log("install"))),
            ))
            script.chmod(mode)

            elsewhere = home.root / "elsewhere"
            elsewhere.mkdir()
            pasted = client_line.removesuffix("NAME") + "acme-vm"
            ran = home.run("bash", "-c", pasted, cwd=elsewhere)
            self.assertEqual(ran.code, 0, f"{pasted!r}: {ran.out}{ran.err}")
            self.assertEqual(home.calls("install"), [["--client", "acme-vm"]])

    def test_client_command_runs_from_another_folder_for_plain_and_spaced_checkout(self):
        for folder, mode in (("checkout", 0o755), ("acme checkout", 0o755),
                             ("acme checkout", 0o644)):
            with self.subTest(folder=folder, mode=oct(mode)):
                self.check_checkout(folder, mode)


if __name__ == "__main__":
    unittest.main()
