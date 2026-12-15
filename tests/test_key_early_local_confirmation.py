"""One local turn runs the named retry before the second piece."""

import json
import unittest

from fixtures.akline import Line


class EarlyLocalConfirmation(unittest.TestCase):
    def test_passing_alone_still_owes_the_whole_piece_after_its_sibling(self):
        fail_once = 'mkdir "$(git rev-parse --git-common-dir)/failed" 2>/dev/null && exit 1\nexit 0\n'
        line = Line({"t/a": fail_once, "t/b": "true\n"})
        self.addCleanup(line.close)
        line.member({"fix.txt": "x\n"})
        readings = {"cpus": 1, "load": 0, "free_mb": 500, "mem_total_mb": 500}
        done = line.home.ak("run", "--lander", line.line, timeout=600,
                            env={"AK_MAX_RUNS": "", "AK_HOST_READINGS": json.dumps(readings)})
        self.assertEqual(done.code, 0, done.err)
        self.assertIn("land", line.verdict(1))
        self.assertEqual(line.runs(), [("piece", "1/2", ""), ("alone", ""),
                                       ("piece", "2/2", ""), ("piece", "1/2", "")])


if __name__ == "__main__":
    unittest.main()
