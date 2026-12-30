"""The warm reader's first read keeps equal text once across its records, and no container."""

from contextlib import suppress
import gc
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import test_capacity_warm_archive as archive
from agentkit import record

DETAIL = {"steps": [["built", ["tested", {"note": "built"}]]], "note": "tested"}


def parts(value):
    """`value`, then every key and value within it."""
    yield value
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from parts(item)
    elif isinstance(value, list):
        for item in value:
            yield from parts(item)


def serve():
    """The archive's server, its reader telling what its first read's records share."""
    from agentkit import menu
    log = os.open(Path.home() / "events", os.O_WRONLY | os.O_APPEND)

    def first(*, cache=True, rest_may_lag=False, original=menu.run_records):
        records = original(cache=cache, rest_may_lag=rest_may_lag)
        if not cache and not rest_may_lag:
            found = [part for _, state in records for part in parts(state)]
            texts = [part for part in found if isinstance(part, str)]
            containers = [part for part in found if isinstance(part, (dict, list))]
            if len(records) == 2 and len(set(map(id, texts))) == len(set(texts)):
                os.write(log, f"{os.getpid()} equal text once\n".encode())
            if len(set(map(id, containers))) == len(containers):
                os.write(log, f"{os.getpid()} no container twice\n".encode())
        return records

    menu.run_records = first
    archive.serve()


class SharedText(archive.WarmProcesses):
    script = __file__

    def setUp(self):
        super().setUp()
        self.write("other", self.archive.with_name("20261221-0200-fix-web"), "review_rounds")

    def write(self, title, run=None, limit="rounds"):   # the first under the name a read migrates
        run = run or self.archive
        run.mkdir(exist_ok=True)
        new = run / "next.json"
        new.write_text(json.dumps({"state": "pass", "title": title, "repo": str(self.archive),
                                   "detail": DETAIL, "policy": {limit: 1}}))
        new.replace(run / "run.json")

    def test_first_read_keeps_equal_text_once_and_a_change_reads_anew(self):
        self.shared()
        self.assertEqual(self.pids("equal text once", "no container twice"), [self.reader] * 2)
        self.write("second")
        self.assertEqual(self.heard("reader second"), self.reader)
        self.assertEqual(self.heard("looker second"), self.looker)


def shared():
    first, second = (record._parsed('{"note": [["built the api"]]}')["note"][0][0] for _ in "ab")
    return first is second


class Pool(unittest.TestCase):
    def test_the_pool_lasts_only_its_read_and_only_on_its_thread(self):
        gc.disable()        # a pool kept in a cycle would let go of its text only at a collection
        self.addCleanup(gc.enable)
        plain = record._parsed('{"note": "built the api"}')["note"]
        self.assertFalse(shared())
        for fail in (False, True):
            with suppress(KeyError), record.share_strings():
                self.assertTrue(shared())
                note = record._parsed('{"note": "built the api"}')["note"]
                elsewhere = []
                thread = threading.Thread(target=lambda: elsewhere.append(shared()))
                thread.start()
                thread.join()
                self.assertEqual(elsewhere, [False])
                if fail:
                    raise KeyError
            self.assertFalse(shared())
            self.assertEqual(sys.getrefcount(note), sys.getrefcount(plain))

    def test_a_record_as_deep_as_a_plain_parse_reads_while_sharing(self):
        def nested(depth):
            return '{"steps": ' + "[" * depth + "]" * depth + "}"

        def plain(text):    # in a frame of its own, as `record._parsed` parses
            return json.loads(text)

        low, high = 1, 100_000     # a depth a plain parse reaches, and one it may not
        while high - low > 1:
            middle = (low + high) // 2
            try:
                plain(nested(middle))
                low = middle
            except RecursionError:
                high = middle
        self.assertIsInstance(record._parsed(nested(low)), dict)
        with record.share_strings():
            self.assertIsInstance(record._parsed(nested(low)), dict)

    def test_a_shared_read_can_reach_as_deep_as_a_private_read(self):
        with tempfile.TemporaryDirectory() as folder, record.share_strings():
            path = Path(folder) / "run.json"

            def readable(depth, shared):
                path.write_text('{"extra":' + "[" * depth + "1" + "]" * depth + "}")
                return record.read_state(path.parent, shared=shared) is not None

            low, high = 1, 100_000
            while high - low > 1:
                middle = (low + high) // 2
                if readable(middle, False):
                    low = middle
                else:
                    high = middle
            self.assertTrue(readable(low, True))
            # Some JSON decoders have a depth limit independent of Python's call stack.
            with patch.object(record.parsed, "read", side_effect=RecursionError):
                self.assertTrue(readable(low, True))
                self.assertIsNone(record.read_state(path.parent, nonblocking=True))


if __name__ == "__main__":
    if sys.argv[1:] == ["serve"]:
        serve()
    unittest.main()
