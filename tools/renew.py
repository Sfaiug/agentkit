"""Keep the adapter's login lock while the CLI renews, even if the adapter times out."""

import os
import signal
import subprocess
import sys


if __name__ == "__main__":
    os.setsid()  # config._end leaves this session alone
    with subprocess.Popen(sys.argv[2:], process_group=0) as cli:
        try:
            cli.wait(timeout=int(sys.argv[1]))
        except subprocess.TimeoutExpired:
            # A launcher may be waiting for the program that actually writes the login.
            os.killpg(cli.pid, signal.SIGKILL)
