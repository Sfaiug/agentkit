"""An exported CDPATH changes nothing about where install.sh finds its checkout.

bash's cd looks a relative path up in CDPATH first, printing where it went, so a lookup by
`$(cd ... && pwd)` could get two lines or another folder's checkout, and a CDPATH that Bash startup
made read-only cannot be unset.  Black-box: install.sh copied into `checkout/`, run as
`bash checkout/install.sh` from its parent with a throwaway HOME and a read-only CDPATH naming a
folder that holds a decoy `checkout/`, sources the real checkout's tools/linux-machine.sh, here a
stub that says so and exits.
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
            for folder, says in (("checkout", "loaded"), ("decoy/checkout", "decoy")):
                (Path(tmp, folder) / "tools").mkdir(parents=True)
                shutil.copyfile(INSTALL, Path(tmp, folder, "install.sh"))
                Path(tmp, folder, "tools/linux-machine.sh").write_text(f"echo {says}\nexit 0\n")
            Path(tmp, "startup").write_text("readonly CDPATH\n")
            env = {**os.environ, "HOME": tmp, "CDPATH": str(Path(tmp, "decoy")),
                   "BASH_ENV": str(Path(tmp, "startup"))}
            run = subprocess.run(["bash", "checkout/install.sh", "--server"], cwd=tmp, text=True,
                                 capture_output=True, env=env)
            self.assertEqual((run.returncode, run.stdout), (0, "loaded\n"), run.stderr)


if __name__ == "__main__":
    unittest.main()
