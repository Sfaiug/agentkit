"""A goal Codex stopped for a spent login goes on as its seat reopens; its owner's pause stands."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_codex_guard_launch import make_remote


class GoalAfterUsage(unittest.TestCase):
    def test_only_a_goal_stopped_for_usage_is_active_before_the_screen_opens(self):
        seat = make_remote()
        seat.setUp()
        self.addCleanup(seat.doCleanups)
        seat.stop(*seat.start()[:2])
        goal = seat.root / 'goal.json'
        for left, found in (({'status': 'usageLimited'}, {'status': 'active', 'open': False}),
                            ({'status': 'paused'}, {'status': 'paused'})):
            goal.write_text(json.dumps(left))
            seat.stop(*seat.start('acme-thread')[:2])
            self.assertEqual(json.loads(goal.read_text()), found)


if __name__ == '__main__':
    unittest.main()
