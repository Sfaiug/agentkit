"""A Codex seat's launch line switches on Codex's background compaction where that Codex lists it."""

from pathlib import Path
import shlex
import sys
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from fixtures.akbin import Home  # noqa: E402

ADAPTER = str(TESTS.parent / "adapters/codex.sh")
ON = "features.async_compaction={enabled=true,model_async_compact_threshold_percent=75}"


class CodexBackgroundCompaction(unittest.TestCase):
    def test_a_seat_has_it_where_codex_lists_it_and_a_worker_never(self):
        with Home() as home:
            home.run(ADAPTER, "run", "acme-model", "high", str(home.path),
                     str(home.write("prompt.md", "Fix the api.\n")), str(home.path / "out"))
            self.assertNotIn(ON, home.calls("codex")[0])
            rules = str(home.write("rules.md", "Follow the owner's task.\n"))
            for listed, count in (("async_compaction", 1), ("async_compaction_root_only", 0)):
                home.fake("codex", f"#!/bin/sh\n[ \"$*\" = 'features list' ] && echo '{listed}  stable  true'\n")
                seat = home.run(ADAPTER, "interactive", "acme-model", "high", env={"AGENTKIT_RULEBOOK": rules})
                words = shlex.split(seat.out)
                self.assertEqual(list(zip(words, words[1:])).count(("-c", ON)), count, seat.out)
                self.assertIs("async_compaction" in seat.out, bool(count), seat.out)


if __name__ == "__main__":
    unittest.main()
