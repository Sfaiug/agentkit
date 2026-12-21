"""The warm server's reader and looker share one parse of each run (`agentkit/warm.py`).

Both read every run as they start and keep what they read all day.  The reader parses each
run.json before it forks the looker, so both first reads find it parsed, unchanged since, and keep
one copy between them.  A real server, as `test_warm_menu.py` runs one, notes here each run.json it
parses and each read the two keep (`rest_may_lag`), by the module asking: one parse for both, a
replacement read by both, the popup as ever, and a looker gone reaped by the reader.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

from test_warm_menu import UNHURRIED, Home

# before the server's own script: a run.json written just now is kept as an archive's is
# (`parsed.FRESH`), and each parse and each read noted, a line each, in ACME_HEARD
PROBE = """import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(sys.argv[1]))))
from agentkit import menu, parsed, record
parsed.FRESH = 0
heard = os.open(os.environ["ACME_HEARD"], os.O_WRONLY | os.O_APPEND)

def note(**event):
    os.write(heard, json.dumps({"pid": os.getpid(), **event}).encode() + b"\\n")

def parse(text, parse=record._parsed):
    state = parse(text)
    note(parsed=state.get("title"))
    return state

def run_records(*, rest_may_lag=False, read=menu.run_records, **kw):
    records = read(rest_may_lag=rest_may_lag, **kw)
    if rest_may_lag:
        note(read=[state.get("title") for _, state in records],
             by=sys._getframe(1).f_globals["__name__"])
    return records

record._parsed, menu.run_records = parse, run_records
"""
READERS = {"agentkit.menu", "agentkit.looker"}   # the reader's `menu.rows`, `looker.serve`


class SharedArchive(unittest.TestCase):
    def test_one_parse_serves_reader_and_looker_and_a_replacement_reaches_both(self):
        home = Home(self)
        log = home.root / "heard"
        log.touch()
        home.env["ACME_HEARD"] = str(log)
        run = home.root / ".agentkit" / "runs" / "20261221-0100-fix-api"
        run.mkdir(parents=True)

        def write(title):       # replaced whole, as ak writes a record
            (run / "next.json").write_text(json.dumps({"state": "pass", "title": title,
                                                       "repo": str(run)}))
            os.replace(run / "next.json", run / "run.json")

        def read_by_both(title):
            """What the server noted, once the reader and the looker each read the run as
            `title`."""
            while True:
                events = [json.loads(line) for line in log.read_text().splitlines()]
                if {event.get("by") for event in events if event.get("read") == [title]} >= READERS:
                    return events
                time.sleep(0.02)

        write("first")
        home.started.append(subprocess.Popen(
            [sys.executable, "-c", PROBE + UNHURRIED, str(home.warm), "serve"], env=home.env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True))
        home.up()
        events = read_by_both("first")
        self.assertEqual([event["parsed"] for event in events if "parsed" in event], ["first"],
                         "the reader's and the looker's first reads share one parse of the run")

        write("second")
        events = read_by_both("second")

        client, master = home.popup()
        # drawn by the server's fork: a cold popup would be `bin/ak` by now
        self.assertIn(str(home.warm).encode(),
                      Path(f"/proc/{client.pid}/cmdline").read_bytes().split(b"\0"))
        os.write(master, b"\x1b")
        self.assertEqual(client.wait(), 0)

        looker = next(event["pid"] for event in events if event.get("by") == "agentkit.looker")
        (home.state / (home.socket.stem + ".look")).unlink()    # not its own: it leaves
        while Path(f"/proc/{looker}").exists():
            time.sleep(0.02)                    # a zombie until its parent, the reader, reaps it


if __name__ == "__main__":
    unittest.main()
