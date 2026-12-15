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

    @patch.object(os, "read", lambda fd, size, read=os.read: read(fd, min(size, 2)))
    def test_only_whole_lists_even_with_short_reads(self):
        takers = self.home / ".agentkit/tmp/takers"
        for bad in (b"a\n-oX", b"a\n\n", b"a\r\n", b"a" * 65, b"a\n" * 32769):
            hop.write_takers(b"ab\nc", self.home)
            hop.write_takers(bad, self.home)
            self.assertEqual(hop.read_takers(self.home), ["ab", "c"])
            before = takers.stat()
            takers.write_bytes(bad)
            self.assertEqual(hop.read_takers(self.home), [])
            with patch.object(os, "fstat", side_effect=[before, takers.stat()]):
                self.assertEqual(hop.read_takers(self.home), [])
        takers.unlink()
        if hasattr(os, "mkfifo"):
            os.mkfifo(takers)
        with patch.object(os, "open", side_effect=AssertionError):
            self.assertFalse(hop._read_regular(self.home))
            self.assertEqual(hop.read_takers(self.home), [])

    def test_unavailable_records(self):
        with patch.object(os.path, "expanduser", return_value="~"), patch.object(sys, "stderr"):
            self.assertEqual(hop.cli(["--dry-run"]), 2)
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
            call(["ssh", "-o", "BatchMode=yes", *opts, "-T", "acme", '"$HOME"/.local/bin/ak standby --takers'],
                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10),
            *[call(["ssh", *opts, "-t", name, "ak", "--client"]) for name in ("acme", "a", "b")]])

    @patch.object(hop, "_ssh", return_value="ssh")
    @patch.object(subprocess, "run")
    def test_cli_uses_ak_client_home_without_changing_home(self, run, _ssh):
        other = Path(self.enterContext(tempfile.TemporaryDirectory()))
        server = self.home / ".agentkit/state/server"
        server.parent.mkdir(parents=True)
        server.write_text("acme\n")
        run.side_effect = [Mock(returncode=0), Mock(returncode=0, stdout=b"acme-b\n")]
        with patch.dict(os.environ, {"HOME": str(other), "AK_CLIENT_HOME": str(self.home)}), \
                patch.object(os.path, "expanduser", return_value=str(other)):
            self.assertEqual(hop.cli([]), 0)
            self.assertEqual(os.environ["HOME"], str(other))
        self.assertEqual(hop.read_takers(self.home), ["acme-b"])
        self.assertEqual(hop.read_takers(other), [])


if __name__ == "__main__":
    unittest.main()
