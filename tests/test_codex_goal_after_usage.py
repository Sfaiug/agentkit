"""A goal Codex stopped for a spent login goes on as its seat reopens; its owner's pause stands.
A seat moved off Codex hands its goal over: its conversation held 4 of one goal's 22 sentences."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_codex_guard_launch import make_remote
from agentkit import config, harness, orch


class GoalAfterUsage(unittest.TestCase):
    def setUp(self):
        self.seat = seat = make_remote()
        seat.setUp()
        self.addCleanup(seat.doCleanups)
        seat.stop(*seat.start()[:2])

    def test_only_a_goal_stopped_for_usage_is_active_before_the_screen_opens(self):
        seat, goal = self.seat, self.seat.root / 'goal.json'
        for left, found in (({'status': 'usageLimited'}, {'status': 'active', 'open': False}),
                            ({'status': 'paused'}, {'status': 'paused'})):
            goal.write_text(json.dumps(left))
            seat.stop(*seat.start('acme-thread')[:2])
            self.assertEqual(json.loads(goal.read_text()), found)

    def test_a_seat_moved_off_codex_hands_over_the_goal_its_server_holds(self):
        seat, plugin = self.seat, harness.load('codex')
        running = seat.start('acme-thread')[:2]
        record = config.session_records()['acme-seat']
        for goal, handed in (({'status': 'active', 'objective': 'Checkout answers\nin a second.'},
                              'Its goal:\nactive: Checkout answers\nin a second.\n\n'),
                             (None, None)):      # none, as once its owner cleared it
            (seat.root / 'goal.json').write_text(json.dumps(goal))
            given = ''.join(orch.handover(
                'acme-seat', record, 'astra', plugin, 'acme-thread', [], None) or ())
            self.assertIn(handed, given) if goal else self.assertNotIn('Its goal', given)
        seat.stop(*running)
        self.assertIsNone(plugin.goal(record))      # no server left to ask


if __name__ == '__main__':
    unittest.main()
