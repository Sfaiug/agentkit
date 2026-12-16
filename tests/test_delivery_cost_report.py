"""Only a usable timing report from one whole passing check supplies a cost for test maintenance."""

from contextlib import closing
import copy
from decimal import Decimal
import hashlib
import json
import math
import sqlite3
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import history, landing_history, suite_times

REPO, CMD = "abc123ffe456", "python3 tests/landing.py"
SUITE = hashlib.sha256(CMD.encode()).hexdigest()
TREE, HEAD, A, B = "e" * 40, "f" * 40, "a" * 40, "b" * 40
# Siblings that sort between a file and a name inside it, a blob on two paths, and names
# Git takes although Unicode case folding would read .gıt and .GİT as .git.
FILES = [["a", A, 30.0], ["a-", B, 20.5], ["a0/item", A, 9.25], [".github/ci.py", B, 1.0],
         [".gıt/slow.py", B, 0.1], ["tests/.GİT/slow.py", A, 0.2]]
# More than its files add up to: the suite timed others too.
REPORT = {"repository_id": REPO, "suite": SUITE, "total": 75.5, "pieces": 3, "files": FILES}
EXPECTED = ({path: (blob, seconds) for path, blob, seconds in FILES}, 75.5, 3)
RAW = json.dumps(REPORT, ensure_ascii=False).encode()
# (total, *times): the total suite_times.inventory makes of these times, which a report listing
# them all may not undercut by a float. Its one math.fsum rounds their exact sum once, whatever
# float `+` in any order or grouping, or the decimals a log shows, would give. Big integers and
# subnormals, where nothing rounds.
WRITTEN = ((30.5, 10.1, 10.2, 10.2), (math.fsum([10.1] * 11), *[10.1] * 11),
           (100.0, 28.9, 34.2, 36.9), (15.1, 3.7, 5.6, 5.8), (42.300000000000004, 10.1, 32.2),
           (0.8999999999999999, 0.2, 0.7), (2.0**52 + 1, 2.0**52, 0.5000000000000001),
           (2.0**54 + 12, 2.0**54, 4.0, 4.0, 4.0), (30.0, 30.0), (30.0, 30.0, 1e-300, 1e-300, 1e-300),
           (1.5e-323, 5e-324, 5e-324, 5e-324))
# Totals inventory never makes of these times: float `+`'s, a loose bound on its rounding past
# ten times, and the decimals'.
UNWRITTEN = ((30.499999999999996, 10.1, 10.2, 10.2), (111.09999999999995, *[10.1] * 11),
             (42.3, 10.1, 32.2))


def parse(report, encoding="utf-8", tree=TREE, head=HEAD):
    raw = report if type(report) is not dict else json.dumps(report, ensure_ascii=False).encode(encoding)
    return landing_history._parse_maintenance(raw, encoding, REPO, SUITE, tree, head)


def changed(*where, base=REPORT):
    """`base` with the one part at `where` set to the last argument."""
    *keys, last, value = where
    report = copy.deepcopy(base)
    target = report
    for key in keys:
        target = target[key]
    target[last] = value
    return report


def costs(total, *times):
    return changed("files", [[f"t{n}", A, seconds] for n, seconds in enumerate(times)],
                   base=changed("total", total))


class CostReport(Sandbox):
    def written(self, *times):
        """The total inventory takes from two separate piece logs printing t0, t1, ... in turn."""
        lines = [f"PASS  t{n} ({Decimal(repr(seconds)):f}s)\n" for n, seconds in enumerate(times)]
        logs = [self.root / "1.log", self.root / "2.log"]
        for start, log in enumerate(logs):
            log.write_text("".join(lines[start::2]))
        unique, _, total, pieces = suite_times.inventory(logs)
        self.assertEqual((unique, pieces), ({f"t{n}": seconds for n, seconds in enumerate(times)}, 2))
        return total

    def receipt(self, encoding):
        """The report a real passing check stored, read back from a history in `encoding`."""
        path = self.root / f"{encoding}.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(f"PRAGMA encoding='{encoding}'")
            db.execute(landing_history.SCHEMA)
        with patch.object(history, "path", return_value=path):
            history.start_run("fix-api", repo="acme")
            with landing_history.check(self.root / "fix-api", {"waiting_on": {"line": "main"}},
                                       {"tree_sha": TREE, "head_sha": HEAD}, "check",
                                       (["fix-api"], 1), collect=True) as attempt:
                with closing(sqlite3.connect(path)) as db, db:
                    db.executemany("INSERT INTO checks (run_id, kind) VALUES ('fix-api', 'landing')",
                                   [()] * REPORT["pieces"])
                attempt.outcome, attempt.marks, attempt.maintenance = "pass", [0, 0, 0], REPORT
        with closing(sqlite3.connect(path)) as db:
            (stored,), = db.execute("PRAGMA encoding")
            row = db.execute("SELECT CAST(maintenance AS BLOB), tree_sha, head_sha, "
                             "through_check - after_check FROM landing_decisions").fetchone()
        self.assertEqual(row[3], REPORT["pieces"])
        return landing_history._parse_maintenance(row[0], stored, REPO, SUITE, *row[1:3])

    def test_a_real_checks_receipt_reads_as_reported_in_utf8_and_utf16(self):
        for encoding in ("UTF-8", "UTF-16le", "UTF-16be"):
            with self.subTest(encoding):
                self.assertEqual(self.receipt(encoding), EXPECTED)
        for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
            self.assertEqual(parse(REPORT, encoding), EXPECTED)

    def test_a_usable_report_may_list_nothing_use_sha256_ids_any_split_or_some_of_the_times(self):
        self.assertEqual(parse(changed("files", [])), ({}, 75.5, 3))
        self.assertEqual(parse(changed("pieces", 10**30))[2], 10**30)
        wide = changed("files", [[path, blob[0] * 64, seconds] for path, blob, seconds in FILES])
        self.assertEqual(parse(wide, tree="e" * 64, head="f" * 64),
                         ({path: (blob[0] * 64, seconds) for path, (blob, seconds) in EXPECTED[0].items()},
                          75.5, 3))
        for total, *times in WRITTEN:
            with self.subTest(times=times[:4]):
                self.assertEqual(self.written(*times), total)
                self.assertEqual(parse(costs(total, *times)),
                                 ({f"t{n}": (A, seconds) for n, seconds in enumerate(times)}, total, 3))
                self.assertEqual(parse(costs(total, *times[:-1]))[1], total)

    def test_one_unusable_part_rejects_a_report_otherwise_whole(self):
        self.assertEqual(parse(REPORT), EXPECTED)
        # Git takes a\u00a0b, but no PASS line carries it whole.
        names = ("", ".", "..", "/a", "a/", "a//b", "a/../b", "a::t", "a#x", "a\nb", "a b", "a\u00a0b",
                 "a\x7f", "\ufffd", "\udc80", ".git", ".GIT/x", "tests/.Git", "tests/.git/x", None, 1)
        oids = ("0" * 40, A.upper(), A[1:], "c" * 64, TREE, HEAD, None)
        # An int, even a whole number of seconds, is no float the writer prints.
        times = (True, 30, 0.0, -0.0, -1.0, "30", None, 10**400, math.inf, math.nan, 5e-324 * -1)
        entries = (["a", A], ["a", A, 30.0, 1], {"0": "a", "1": A, "2": 30.0}, "a")
        for where in (("repository_id", "fed987654321"), ("suite", SUITE.upper()),
                      ("suite", hashlib.sha256(f"{CMD} --fast".encode()).hexdigest()), ("extra", None),
                      *(("total", value) for value in (*times, 75, 61.0)),
                      *(("pieces", value) for value in (1, 0, 2.0, True, "3", None)),
                      *(("files", value) for value in ({}, None, "a")),
                      *(("files", 0, entry) for entry in entries),
                      *(("files", 0, 0, name) for name in names),
                      ("files", 1, 0, "a"), ("files", 1, 0, "a0"), ("files", 2, 0, "a/item"),
                      *(("files", 0, 1, oid) for oid in oids),
                      *(("files", 0, 2, seconds) for seconds in (*times, 46.0))):
            with self.subTest(where):
                report = changed(*where)
                raw = json.dumps(report).encode()   # a lone surrogate has no UTF-8 of its own
                self.assertIsNone(parse(raw))
        self.assertIsNone(parse({key: value for key, value in REPORT.items() if key != "pieces"}))
        for total, *times in (*((math.nextafter(total, 0), *times) for total, *times in WRITTEN),
                              *UNWRITTEN):
            self.assertIsNone(parse(costs(total, *times)), (total, times[:4]))
        for tree, head in ((TREE, TREE), (A, HEAD), (TREE, B), ("0" * 40, HEAD), (TREE.upper(), HEAD),
                           (TREE, "f" * 64), (TREE, None)):
            self.assertIsNone(parse(REPORT, tree=tree, head=head), (tree, head))
        # Two finite times whose sum overflows, in a report whose total could hold either.
        big = changed("files", 0, 2, 1e308, base=changed("total", 1.5e308))
        self.assertEqual(parse(big)[0]["a"], (A, 1e308))
        self.assertIsNone(parse(changed("files", 1, 2, 1e308, base=big)))

    def test_bytes_that_are_not_one_json_report_are_unusable(self):
        for raw, encoding in ((None, "utf-8"), (RAW.decode(), "utf-8"), (b"", "utf-8"), (RAW[:-1], "utf-8"),
                              (b"\xff" + RAW, "utf-8"), (RAW, "utf-16-le"), (RAW, "no-such-codec"),
                              (RAW, "base64"), (RAW.replace(b"75.5", b"1e400"), "utf-8"),
                              (RAW[:-1] + b', "pieces": 3}', "utf-8"), (b"[" * 100000, "utf-8")):
            with self.subTest(raw=raw[:40] if raw else raw, encoding=encoding):
                self.assertIsNone(parse(raw, encoding))


if __name__ == "__main__":
    unittest.main()
