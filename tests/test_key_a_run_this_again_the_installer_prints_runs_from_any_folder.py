"""A "run this again" command install.sh prints runs from any folder with the same arguments.

Black-box: an install from a checkout whose path holds a space, started as
`bash ./install.sh --server` inside the checkout.  For a `note:` of a step that did not finish
and a line of the closing list, each printed command runs via `bash -c` from another folder
against a recorder in place of install.sh, checking it was called with `--server`.
"""

import shlex, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import LOG, Home
from test_key_install_lists_only_what_is_missing import listed


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class RerunCommandRunsFromAnyFolder(unittest.TestCase):
    def test_rerun_commands_run_from_another_folder_for_spaced_checkout(self):
        for mode in (0o755, 0o644):
            with Home() as home:
                installer.prepare(home)
                installer.own_home(home)
                core_pattern = home.root / "core_pattern"
                core_pattern.write_text("core\n")
                home.env.update(AK_LIMA_CIDATA=str(home.root / "lima-cidata"),
                                AK_CORE_PATTERN=str(core_pattern))
                script = installer.copy(home.root / "acme checkout")
                script.chmod(mode)

                done = home.run("bash", "./install.sh", "--server", cwd=script.parent)
                self.assertEqual(done.code, 0, done.out + done.err)

                [core_note] = [line for line in done.err.splitlines()
                               if line.startswith("note: core dumps: ") and " and re-run " in line]
                note_cmd = core_note.split(" and re-run ", 1)[1]
                [webhook] = [item for item in listed(done)[1]
                             if item.startswith("  discord webhook -- re-run ")]
                closing_cmd = webhook.removeprefix("  discord webhook -- re-run ").split(
                    " from a terminal", 1)[0]

                script.write_text(LOG.format(python=shlex.quote(sys.executable),
                                             log=shlex.quote(str(home.log("install")))))
                script.chmod(mode)
                elsewhere = home.root / "elsewhere"
                elsewhere.mkdir()
                for label, command in (("note", note_cmd), ("closing", closing_cmd)):
                    with self.subTest(message=label, mode=oct(mode)):
                        home.log("install").unlink(missing_ok=True)
                        ran = home.run("bash", "-c", command, cwd=elsewhere)
                        self.assertEqual(ran.code, 0, f"{command!r}: {ran.out}{ran.err}")
                        self.assertEqual(home.calls("install"), [["--server"]])


if __name__ == "__main__":
    unittest.main()
