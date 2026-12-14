"""Only an unavailable Tailscale command permits a local browser install."""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'browser'))
import bootstrap


class TailscaleIPv4(unittest.TestCase):
    def test_missing_failed_or_unexecutable_command_is_unavailable(self):
        for result in (FileNotFoundError(), PermissionError(),
                       subprocess.CompletedProcess([], 1, '100.64.0.7\n')):
            with self.subTest(result=result), patch.object(bootstrap, 'capture', side_effect=[result]):
                with self.assertRaises(bootstrap.TailscaleUnavailable) as error:
                    bootstrap.tailscale_ipv4()
                self.assertEqual(str(error.exception),
                                 'Tailscale IPv4 is unavailable; run `sudo tailscale up` on this host')

    def test_invalid_successful_output_is_a_plain_value_error(self):
        for value in ('', 'bad address', '192.168.1.2', '100.64.0.7\n100.64.0.8'):
            result = subprocess.CompletedProcess([], 0, value)
            with self.subTest(value=value), patch.object(bootstrap, 'capture', return_value=result):
                with self.assertRaises(ValueError) as error:
                    bootstrap.tailscale_ipv4()
                self.assertIs(type(error.exception), ValueError)


if __name__ == '__main__':
    unittest.main()
