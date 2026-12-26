"""A goal Codex stopped for a spent login goes on as its seat reopens, and one a safety check stopped
where ak goes on after those; its owner's pause stands.
A seat moved off Codex hands its goal over: its conversation held 4 of one goal's 22 sentences."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_codex_guard_launch import make_remote
from agentkit import config, harness, orch
from agentkit.harness import codex


class GoalAfterUsage(unittest.TestCase):
    def setUp(self):
        self.seat = seat = make_remote()
        seat.setUp()
        self.addCleanup(seat.doCleanups)
        seat.stop(*seat.start()[:2])

    def test_a_goal_stopped_for_usage_or_a_safety_check_is_active_before_the_screen_opens(self):
        seat, goal, ended = self.seat, self.seat.root / 'goal.json', 1798276886
        switched = config.HOME / 'config.toml'
        rollout, = config.STATE.glob('codex-remote-*/sessions/rollout-acme-thread.jsonl')

        def turns(*ends, header=rollout.read_text()):
            rollout.write_text(header + ''.join(json.dumps({
                'timestamp': f'2026-12-26T09:21:{at}Z', 'type': 'event_msg',
                'payload': {'type': 'task_complete', **error}}) + '\n' for at, error in ends))
        refusal = '26.004', {'error': {'message': 'Declined.', 'codex_error_info': 'cyber_policy'}}
        turns(refusal)
        refused, by_model = ({'status': 'blocked', 'updatedAt': at} for at in (ended, ended + 60))
        for left, switch, paused, goes_on in (({'status': 'usageLimited'}, 'false', False, True),
                                              ({'status': 'paused'}, 'true', False, False),
                                              (refused, 'true', False, True),
                                              (refused, 'false', False, False),
                                              (refused, 'true', True, False),
                                              (by_model, 'true', False, False)):
            switched.write_text(f'continue_safety_pause = {switch}\n')
            config.set_seat_paused('acme-seat', paused)
            goal.write_text(json.dumps(left))
            seat.stop(*seat.start('acme-thread')[:2])
            self.assertEqual(json.loads(goal.read_text()), {
                **left, **({'status': 'active', 'open': False} if goes_on else {})}, (left, switch, paused))

        # What changes while ak reads the rollout stands.
        running, read = seat.start('acme-thread')[:2], harness.last_entry
        sock = codex.connection_socket(config.session_records()['acme-seat'])

        def reopened(meanwhile=bool):
            config.set_seat_paused('acme-seat', False)
            switched.write_text('continue_safety_pause = true\n')
            goal.write_text(json.dumps(refused))
            with patch.object(harness, 'last_entry', lambda *args: (read(*args), meanwhile())[0]):
                codex.goal_goes_on(sock, 'acme-seat', 'acme-thread', sys.stderr)
            return json.loads(goal.read_text())['status']
        for change, status in (
                (lambda: config.set_seat_paused('acme-seat', True), 'blocked'),
                (lambda: switched.write_text('continue_safety_pause = false\n'), 'blocked'),
                (lambda: goal.write_text(json.dumps({**refused, 'status': 'paused'})), 'paused'),
                (lambda: goal.write_text(json.dumps(by_model)), 'blocked'),
                (lambda: orch.mark_owner_closed('acme-seat'), 'blocked')):
            self.assertEqual(reopened(change), status)
        self.assertEqual(reopened(), 'active')      # a stop before this launch holds nothing
        turns(('26.001', {}), refusal)      # blocked by the turn before the refused one
        self.assertEqual(reopened(), 'blocked')
        turns(refusal)
        self.assertEqual(reopened(lambda: codex.prepare('acme-seat', seat.cwd, None)), 'blocked')
        seat.stop(*running)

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
