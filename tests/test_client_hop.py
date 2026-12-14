"""The Windows client's local files, ssh lookup and standby hops."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import client_hop as hop


class ClientHop(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_only_whole_lists(self):
        takers = self.home / ".agentkit/tmp/takers"
        for bad in (b"a\n-oX", b"a\n\n", b"a\r\n", b"a" * 65, b"a\n" * 32769):
            hop.write_takers(b"a\nb", self.home)
            hop.write_takers(bad, self.home)
            self.assertEqual(hop.read_takers(self.home), ["a", "b"])
            takers.write_bytes(bad)
            self.assertEqual(hop.read_takers(self.home), [])
        if hasattr(os, "mkfifo"):
            takers.unlink()
            os.mkfifo(takers)
            with patch.object(os, "open", side_effect=AssertionError):
                self.assertEqual(hop.read_takers(self.home), [])

    def test_descriptor_closed_even_when_fstat_fails(self):
        hop.write_takers(b"a", self.home)
        with patch.object(os, "fstat", side_effect=[self.home.stat(), OSError]), \
                patch.object(os, "close", wraps=os.close) as close:
            self.assertEqual(hop.read_takers(self.home), [])
            self.assertEqual(hop.read_takers(self.home), [])
            self.assertEqual(close.call_count, 2)

    def test_collision_never_removes_anothers_file(self):
        with patch.object(os, "open", side_effect=FileExistsError), \
                patch.object(Path, "unlink") as unlink, self.assertRaises(FileExistsError):
            hop.write_takers(b"a", self.home)
        unlink.assert_not_called()

    def test_only_absolute_windows_executables(self):
        with patch.object(os, "name", "nt"), patch.object(os, "pathsep", ";"), \
                patch.object(os.path, "isfile", return_value=True) as check:
            for entry in (r"C:\tools", "C:/tools", r"\\acme\share\tools"):
                with patch.dict(os.environ, PATH=rf';.;tools;\tools;C:tools;"{entry}"'):
                    self.assertEqual(hop._ssh(), entry + r"\ssh.exe")
                    check.assert_called_with(entry + r"\ssh.exe")

    @patch.object(hop, "_ssh", return_value="ssh")
    @patch.object(subprocess, "run")
    def test_only_home_refreshes_then_standbys_in_order(self, run, ssh):
        run.side_effect = [Mock(returncode=7), Mock(returncode=0, stdout=b"a\nb\nc"),
                           Mock(returncode=255), Mock(returncode=255), Mock(returncode=3)]
        self.assertEqual(hop.client_menu("acme", home=self.home), 7)
        self.assertEqual(hop.client_menu("acme", home=self.home), 3)
        opts = ["-o", "ConnectTimeout=10"]
        self.assertEqual(run.call_args_list, [
            call(["ssh", "-t", "acme", "ak", "--client"]),
            call(["ssh", "-o", "BatchMode=yes", *opts, "acme", '"$HOME"/.local/bin/ak standby --takers'],
                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10),
            *[call(["ssh", *opts, "-t", name, "ak", "--client"]) for name in ("acme", "a", "b")]])


if __name__ == "__main__":
    unittest.main()
