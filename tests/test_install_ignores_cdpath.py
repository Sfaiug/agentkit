"""An exported CDPATH changes nothing about where install.sh finds its checkout.

With CDPATH set, bash's cd of a relative path that CDPATH resolves prints where it went, so every
`$(cd ... && pwd)` gets two lines.  Black-box: install.sh copied into `checkout/`, run as
`bash checkout/install.sh` from its parent with CDPATH=. and a throwaway HOME, sources the
checkout's tools/linux-machine.sh, here a stub that says so and exits.
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

INSTALL = Path(__file__).resolve().parent.parent / "install.sh"


class InstallIgnoresCdpath(unittest.TestCase):
    def test_a_relative_invocation_finds_its_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp, "checkout")
            (checkout / "tools").mkdir(parents=True)
            shutil.copyfile(INSTALL, checkout / "install.sh")
            (checkout / "tools/linux-machine.sh").write_text("echo loaded\nexit 0\n")
            run = subprocess.run(["bash", "checkout/install.sh", "--server"], cwd=tmp, text=True,
                                 capture_output=True, env={**os.environ, "HOME": tmp, "CDPATH": "."})
            self.assertEqual((run.returncode, run.stdout), (0, "loaded\n"), run.stderr)


if __name__ == "__main__":
    unittest.main()
