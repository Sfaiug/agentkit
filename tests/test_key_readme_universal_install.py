"""README's pasteable commands and the one install.sh offers on another machine."""

from pathlib import Path
import shutil
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home
from test_key_install_says_what_this_machine_is import ANSWER, NEW_TERMINAL, laptop_lines

README_WORDS = 300
SITE_LINE = "curl -fsSL https://agorsy.com/install | sh"
WINDOWS_LINE = "irm https://agorsy.com/install.ps1 | iex"
LEGACY = "git clone https://example.com/acme/agentkit && ./agentkit/install.sh"


class UniversalInstall(unittest.TestCase):
    def test_readme(self):
        text = (installer.CHECKOUT / "README.md").read_text()
        self.assertLess(len(text.split()), README_WORDS)
        self.assertNotIn("github.com", text.lower())
        for line in (SITE_LINE, WINDOWS_LINE):
            self.assertEqual(text.splitlines().count(line), 1)
        for phrase in ("You talk. It ships.", "Type `ak`, press `n` and say what you want",
                       "[What it is for](AGENTS.md#what-ak-is-for)"):
            self.assertIn(phrase, text)

    @unittest.skipUnless(sys.platform.startswith("linux"), "a Linux server install")
    def test_laptop_prefers_one_exact_site_line_then_one_legacy_line(self):
        with Home() as home:
            installer.prepare(home)
            installer.own_home(home)
            home.env["AK_LIMA_CIDATA"] = str(home.root / "lima-cidata")
            script = installer.copy(home.root / "checkout")
            (script.parent / "tools/machine.sh").write_text(ANSWER.format(battery=1))
            prose = f"Try {SITE_LINE} on Linux."
            for readme, expected in (
                (f"{prose}\n{LEGACY}\n \t{SITE_LINE}\t ", SITE_LINE),
                (f"{SITE_LINE}\n\t{SITE_LINE}\n{LEGACY}", None),
                (f"{prose}\n{WINDOWS_LINE}", None),
                (f"{prose}\n{LEGACY}", LEGACY),
                (f"Example: {LEGACY}", f"Example: {LEGACY}"),
                (f"{LEGACY}\n{LEGACY} --server", None),
            ):
                with self.subTest(readme):
                    (script.parent / "README.md").write_text(readme + "\n")
                    done = home.run("bash", str(script), "--server")
                    self.assertEqual(done.code, 0, done.err)
                    out = done.out.removesuffix(NEW_TERMINAL)
                    self.assertTrue(out.endswith(laptop_lines(expected, script)), out)

    @unittest.skipUnless(sys.platform.startswith("linux"), "a Linux server install")
    def test_fedora_root_replaces_only_a_legacy_apt_get_command(self):
        with Home() as home:
            installer.prepare(home)
            installer.own_home(home, 0)
            installer.without(home, "apt-get", "sudo")
            home.refuse("dnf")
            shutil.rmtree(home.path / ".agentkit")
            script = installer.copy(home.root / "checkout")
            for prefix, expected in (("", LEGACY), ("apt-get install -y git && ", SITE_LINE)):
                (script.parent / "README.md").write_text(prefix + LEGACY + "\n")
                done = home.run("bash", str(script), "--server")
                self.assertEqual(done.code, 1, done.err)
                self.assertIn("dnf install -y sudo", done.err)
                self.assertEqual(done.err.splitlines()[-1], "  " + expected)


if __name__ == "__main__":
    unittest.main()
