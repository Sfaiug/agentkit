"""An executor turn keeps its size refusals through a successful hand-in."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import hand_in
from fixtures.akbin import Home
from fixtures.gitrig import Rig


class HandInSizeMeasurements(unittest.TestCase):
    def test_done_keeps_the_count_and_nearest_miss(self):
        with Home() as home:
            heading = "A table heading long enough to count as moved\n"
            rig = Rig(home, files={"table.txt": heading, ".gitattributes": "built.txt linguist-generated\n"})
            checks = {"base": rig.head(), "lines": 5, "files": ["table.txt"]}
            path = Path(hand_in.start(home.root, rig.path, role="executor", checks=checks))
            header = json.loads(path.read_text())

            def done(lines, count, nearest, *, closes=False):
                (rig.path / "table.txt").write_text("    " + heading + "row\n" * lines)
                result = home.ak("hand-in", "done", cwd=rig.path, env={hand_in.ENV: str(path)})
                self.assertEqual(result.code, 0 if closes else 2, result.err)
                turn, *records = map(json.loads, path.read_text().splitlines())
                self.assertEqual(turn, dict(header, size_refusals=count, min_lines_over=nearest))
                self.assertEqual(records, [{"kind": "done"}] if closes else [])

            done(9, 1, 4)
            built = rig.path / "built.txt"
            built.write_text("generated\n" * 20)
            done(6, 2, 1)    # over the limit and outside files
            done(5, 2, 1)    # outside files alone
            built.unlink()
            done(8, 3, 1)
            done(5, 3, 1, closes=True)


if __name__ == "__main__":
    unittest.main()
