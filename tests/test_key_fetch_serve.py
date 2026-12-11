"""The Mac reads its numbered requests as ID<TAB>PATH lines after a heartbeat."""

import json
import re
import select
import subprocess
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import AK, Home

MAC = r"""
import json, subprocess, sys
ak, steps = sys.argv[1], sys.argv[2:]
serve = subprocess.Popen([ak, "fetch", "--serve"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
seen = {"lines": []}
for step in steps:
    if step == "read":
        seen["lines"].append(serve.stdout.readline())
    elif step == "hold":
        serve.wait()
    else:
        serve.stdin.write(step)
        serve.stdin.flush()
out, err = serve.communicate()
seen.update(code=serve.returncode, out=out, err=err)
print(json.dumps(seen))
"""
REQUESTS = ".agentkit/macbridge/requests"
ASKED = {"path": "/Users/acme/x.pdf", "basename": "x.pdf"}
LINE = "0123456789abcdef\t/Users/acme/x.pdf\n"


class Bridge(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.requests = self.home.path / REQUESTS

    def connect(self, *steps):
        """What `ak fetch --serve` printed to the Mac given those steps, and how it ended."""
        done = self.home.run(sys.executable, "-c", MAC, AK, *steps, timeout=90)
        self.assertEqual(done.code, 0, done.err)
        return json.loads(done.out)

    def start(self, *args):
        proc = subprocess.Popen([AK, "fetch", *args], env=self.home.env, cwd=self.home.path,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        self.addCleanup(proc.communicate)
        self.addCleanup(proc.kill)
        return proc

    def request_id(self, proc, path):
        self.assertTrue(select.select([proc.stdout], [], [], 10)[0], "waiting for request line")
        line = proc.stdout.readline()
        self.assertRegex(line, rf"^[0-9a-f]{{16}}\t{re.escape(path)}\n\Z")
        return line[:16]

    def ask(self, ident, request=ASKED):
        self.home.write(f"{REQUESTS}/.{ident}.tmp", request).replace(self.requests / ident)

    def mac(self, number):
        # A handoff proves the connection holds its number and has received a heartbeat.
        ident = f"{number:016x}"
        self.ask(ident, {**ASKED, "connection": number})
        mac = self.start("--serve")
        mac.stdin.write("heartbeat\n")
        mac.stdin.flush()
        self.assertEqual(self.request_id(mac, ASKED["path"]), ident)
        return mac

    def left(self):
        return sorted(path.name for path in self.requests.iterdir())


class Serve(Bridge):
    def test_a_pending_request_is_relayed_as_its_id_and_path_once_the_mac_beats(self):
        self.ask("0123456789abcdef")
        self.ask("bad-name", {})
        seen = self.connect("heartbeat\n", "read")
        self.assertEqual(seen["lines"], [LINE])
        self.assertEqual((seen["code"], seen["out"], seen["err"]), (0, "", ""))
        # Handed off: the next connection must not send it again.
        self.assertEqual(self.left(), ["bad-name"])

    def test_nothing_is_relayed_to_a_connection_that_never_sent_a_whole_heartbeat(self):
        self.ask("0123456789abcdef")
        for said in ("hello\n", "heartbeat"):
            with self.subTest(said=said):
                seen = self.connect(said)
                self.assertEqual((seen["lines"], seen["code"], seen["out"], seen["err"]),
                                 ([], 0, "", ""))
                self.assertEqual(self.left(), ["0123456789abcdef"])

    def test_a_request_it_cannot_send_is_dropped_and_named_and_the_rest_still_go(self):
        self.ask("0000000000000000", {"basename": "x.pdf"})
        self.ask("0000000000000001", {"path": "/Users/acme/a\tb.pdf", "basename": "a_b.pdf"})
        self.ask("0123456789abcdef")
        seen = self.connect("heartbeat\n", "read")
        self.assertEqual((seen["lines"], seen["code"], seen["out"]), ([LINE], 0, ""))
        for ident in ("0000000000000000", "0000000000000001"):
            self.assertIn(ident, seen["err"])
        self.assertEqual(self.left(), [])

    def test_each_connection_hands_out_its_own_requests(self):
        for mac in (self.mac(0), self.mac(1)):
            self.assertEqual(mac.communicate(timeout=10), ("", ""))
            self.assertEqual(mac.returncode, 0)
        self.ask("fedcba9876543210", {"path": "/Users/acme/y.pdf", "basename": "y.pdf"})
        seen = self.connect("heartbeat\n", "read")
        self.assertEqual(seen["lines"], ["fedcba9876543210\t/Users/acme/y.pdf\n"])

    def test_a_connection_that_stops_beating_ends_by_itself(self):
        # sshd may keep a sleeping Mac's connection open, and the queue must not stay held.
        self.ask("0123456789abcdef")
        seen = self.connect("heartbeat\n", "read", "hold")
        self.assertEqual(seen["lines"], [LINE])
        self.assertEqual((seen["code"], seen["out"], seen["err"]), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
