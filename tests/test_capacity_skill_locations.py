"""Codex watches the closest existing parent of each skills directory."""

import shlex
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class SkillLocations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "user home"
        self.home.mkdir()
        self.user = self.home / ".agents"
        self.system = self.root / "etc/codex"
        self.system.parent.mkdir()
        self.log = self.root / "sudo.log"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        (self.bin / "mkdir").symlink_to(shutil.which("mkdir"))
        self.codex = self.bin / "codex"
        self.codex.touch(mode=0o755)
        sudo = self.bin / "sudo"
        sudo.write_text("""#!/bin/sh
echo "$*" >>sudo.log
if [ "$REFUSE" = 1 ]; then echo denied >&2; exit 1; fi
shift
exec "$@"
""")
        sudo.chmod(0o755)

    def install(self, **overrides):
        source = (REPO / "install.sh").read_text()
        helpers = source[source.index("have()"):source.index("note()")]
        body = source[source.index("# (b) Codex"):source.index("# (c) Muse")]
        body = body.replace("/etc/codex", shlex.quote(str(self.system)))
        env = dict(HOME=str(self.home), PATH=str(self.bin), PY3="", ROLE="server",
                   OS="Linux", SANDBOX="0", REFUSE="0")
        result = subprocess.run([shutil.which("bash"), "-euo", "pipefail", "-c", helpers + body],
                                cwd=self.root, env=env | overrides, capture_output=True,
                                text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout + result.stderr, "")

    def test_empty_parents_once(self):
        self.install()
        for path, mode in ((self.user, 0o700), (self.system, 0o755)):
            self.assertTrue(path.is_dir(), path)
            self.assertEqual(list(path.iterdir()), [])
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
            path.chmod(0o750)
        self.install()
        self.assertEqual(self.log.read_text().splitlines(), [f"-n mkdir -m 755 {self.system}"])
        for path in (self.user, self.system):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o750)

    def test_existing_entries_are_left_alone(self):
        self.system.symlink_to("missing")
        self.install()
        self.assertEqual(self.system.readlink(), Path("missing"))
        self.assertFalse(self.log.exists())
        self.assertTrue(self.user.is_dir())
        self.user.rmdir()
        self.user.write_text("keep")
        self.system.unlink()
        self.install()
        self.assertEqual(self.user.read_text(), "keep")
        self.assertTrue(self.system.is_dir())

    def test_either_mkdir_can_fail_quietly(self):
        self.install(REFUSE="1")
        self.assertTrue(self.log.exists())
        self.assertTrue(self.user.is_dir())
        self.assertFalse(self.system.exists())
        # A file in place of HOME makes mkdir fail even as root.
        self.install(HOME=str(self.log))
        self.assertTrue(self.system.is_dir())

    def test_only_on_a_linux_server_with_codex_outside_a_sandbox(self):
        for gate in (dict(ROLE="client"), dict(OS="Darwin"), dict(SANDBOX="1")):
            with self.subTest(gate=gate):
                self.install(**gate)
                self.assertFalse(self.user.exists())
                self.assertFalse(self.system.exists())
                self.assertFalse(self.log.exists())
        self.codex.chmod(0o644)
        self.install()
        self.codex.unlink()
        self.install()
        self.assertFalse(self.user.exists())
        self.assertFalse(self.system.exists())
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
