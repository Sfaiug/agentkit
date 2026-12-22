"""A failed write to ~/.agentkit/state/tmux.conf leaves the previous config intact.

If writing ak's own tmux config fails mid-write (such as hitting a file-size limit), the
previously usable tmux.conf stays whole for concurrent or subsequent tmux server starts and
no temporary file is left behind in state/.  Black-box: the program `AK_BIN` names runs
from outside through tests/fixtures/akbin.py, and this test fails against `/bin/false`.
"""

import shlex
import shutil
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home

CONF = ".agentkit/state/tmux.conf"
PRLIMIT = shutil.which("prlimit")


@unittest.skipUnless(REAL_TMUX and PRLIMIT, "requires tmux and prlimit")
class FailedTmuxConfWrite(unittest.TestCase):
    def test_failed_write_preserves_previous_tmux_conf_and_cleans_temp_files(self):
        old = "set -g remain-on-exit on\n"
        home = Home()
        self.addCleanup(home.close)
        conf = home.write(CONF, old)
        # A file-size limit on ak from when the adapter composes the seat's command line with
        # `jq`: of what ak writes after that, the config alone is larger.
        pid = home.path / "ak.pid"
        home.fake("jq", (
            "#!/bin/sh\n"
            'case "$*" in *claude-status*)\n'
            f'  {shlex.quote(PRLIMIT)} --fsize=4096:4096 --pid="$(cat {shlex.quote(str(pid))})" || exit 1;;\n'
            'esac\n'
            f'exec {shlex.quote(shutil.which("jq"))} "$@"\n'
        ))
        cwd = home.path / "code" / "acme"
        cwd.mkdir(parents=True)
        done = home.run("/bin/bash", "-c", 'echo $$ > "$0"; trap "" XFSZ; exec "$@"', str(pid),
                        home.program, "orch", "acme", "--model", "opus", "--workers", "opus",
                        tty=True, cwd=cwd)
        self.assertNotEqual(done.code, 0, done)
        self.assertIn("cannot write the tmux config", done.err)
        self.assertEqual(conf.read_text(), old)
        self.assertEqual([item.name for item in conf.parent.iterdir() if "tmux.conf" in item.name],
                         ["tmux.conf"])


if __name__ == "__main__":
    unittest.main()
