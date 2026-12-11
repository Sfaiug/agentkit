"""`ak models --json` asks no board and ranks no model, and `--refresh` is gone.

In a temporary home with no stored board, `bin/ak models --json` exits 0 without touching any
address a board is asked at (`AK_AA_URL` or the proxy variables), and its JSON holds none of
`orchestrate`, `execute` or `review`.  `bin/ak models --refresh` exits non-zero and prints the
usage line.

Black-box: the program `AK_BIN` names (tests/fixtures/akbin.py) with a local server standing in
for every board address.  Fails against /bin/false and against a build that asks the boards.
"""

import http.server
import json
from pathlib import Path
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home


class Trap(http.server.BaseHTTPRequestHandler):
    def _record(self):
        self.server.asked.append((self.command, self.path))
        self.send_response(404)
        self.end_headers()

    do_GET = do_POST = do_HEAD = do_CONNECT = _record

    def log_message(self, *_args):
        pass


class Server(http.server.ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Trap)
        self.asked = []
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self):
        self.shutdown()
        self.server_close()


class AkModelsAsksNoBoard(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass")
        akconfig.write(self.home, {"mid": {"harness": "claude", "model": "acme-mid-5",
                                           "effort": "low"}})
        self.server = Server()
        self.addCleanup(self.server.close)
        url = f"http://127.0.0.1:{self.server.server_port}"
        self.env = {
            "NO_COLOR": "1", "TZ": "UTC", "AK_AA_URL": url,
            **dict.fromkeys(("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"), url),
        }

    def test_models_json_asks_no_board_and_ranks_no_model(self):
        done = self.home.ak("models", "--json", env=self.env)
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual(self.server.asked, [], f"boards asked: {self.server.asked}")
        found = json.loads(done.out)
        for role in ("orchestrate", "execute", "review"):
            self.assertNotIn(role, found)

    def test_models_refresh_is_refused_with_the_usage_line(self):
        for args in (("--refresh",), ("--json", "--refresh")):
            with self.subTest(args=args):
                done = self.home.ak("models", *args, env=self.env)
                self.assertNotEqual(done.code, 0, done.out + done.err)
                self.assertIn("usage: ak models [--json]", done.out + done.err)
                self.assertNotIn("[--refresh]", done.out + done.err)
        self.assertEqual(self.server.asked, [], f"boards asked: {self.server.asked}")


if __name__ == "__main__":
    unittest.main()
