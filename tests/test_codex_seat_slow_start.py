"""Codex seats wait for their own server and recover an interrupted backfill; offline."""
from contextlib import closing, ExitStack
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]

FAKE = '''import os
from pathlib import Path
import socket
import sqlite3
import sys
import time

home = Path(os.environ['CODEX_HOME'])
args = sys.argv[1:]
if '--remote' in args:
    with socket.socket(socket.AF_UNIX) as client:
        client.connect(args[args.index('--remote') + 1].removeprefix('unix://'))
    (home / 'tui-started').touch()
    sys.exit(0)
assert args[0] == 'app-server'
if os.environ.get('FAKE_ERROR'):
    print('acme server failed to load config', file=sys.stderr, flush=True)
    sys.exit(23)
identity = home / 'installation_id'
if not identity.exists():
    identity.write_text('acme-seat-installation')
with sqlite3.connect(home / 'state_5.sqlite') as db:
    db.execute('CREATE TABLE IF NOT EXISTS backfill_state ('
               'id INTEGER PRIMARY KEY CHECK (id = 1), status TEXT NOT NULL, '
               'last_watermark TEXT, last_success_at INTEGER, updated_at INTEGER NOT NULL)')
    db.execute("INSERT OR IGNORE INTO backfill_state VALUES (1, 'pending', 'acme-rollout', NULL, 123)")
    status = db.execute('SELECT status FROM backfill_state').fetchone()[0]
    if status == 'running':
        print('timed out waiting for state db backfill', file=sys.stderr, flush=True)
        sys.exit(24)
    if status != 'complete':
        db.execute("UPDATE backfill_state SET status = 'running'")
    db.execute('CREATE TABLE IF NOT EXISTS threads (id TEXT PRIMARY KEY)')
    db.execute("INSERT OR IGNORE INTO threads VALUES ('acme-thread')")
if status != 'complete':
    (home / 'backfill-started').touch()
    (home / 'imported').write_text(str(sum(1 for name in ('sessions', 'archived_sessions')
                                           for _ in (home / name).rglob('*.jsonl'))))
    time.sleep(float(os.environ.get('FAKE_DELAY', '0')))
    with sqlite3.connect(home / 'state_5.sqlite') as db:
        db.execute("UPDATE backfill_state SET status = 'complete'")
with socket.socket(socket.AF_UNIX) as server:
    server.bind(args[args.index('--listen') + 1].removeprefix('unix://'))
    time.sleep(.5)      # its path is there and refuses the TUI, which tries once
    server.listen()
    while True:
        client, _ = server.accept()
        client.close()
'''


class SlowStart(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        directory = self.stack.enter_context(tempfile.TemporaryDirectory(
            prefix='.ak-test-codex-start-', dir=REPO))
        self.root = Path(directory)
        self.source = self.root / 'source'
        self.source.mkdir()
        (self.source / 'installation_id').write_text('acme-owner-installation')
        (self.source / 'state_5.sqlite').write_bytes(b'acme-owner-database')
        env = {k: v for k, v in os.environ.items() if not k.startswith(('AK_', 'AGENTKIT_'))
               and k not in ('CODEX_HOME', 'CODEX_SQLITE_HOME', 'FAKE_ERROR', 'FAKE_DELAY')}
        env.update(HOME=str(self.root), CODEX_HOME=str(self.source))
        self.stack.enter_context(patch.dict(os.environ, env, clear=True))
        self.api = runpy.run_path(str(REPO / 'tools/codex-seat.py'))['connected'].__globals__
        state = self.root / 'state'
        state.mkdir()
        self.stack.enter_context(patch.object(self.api['config'], 'STATE', state))
        receipt = self.root / 'receipt.json'
        receipt.write_text(json.dumps({'remote': 'acme-seat'}))
        self.home = self.api['seat_home'](receipt)
        self.fake = self.root / 'codex'
        self.fake.write_text(f'#!{sys.executable}\n' + FAKE)
        self.fake.chmod(0o755)
        client = Mock()
        client.call.return_value = {'status': 'disabled'}
        self.stack.enter_context(patch.dict(self.api, Client=lambda _path: client))

    def start(self, wanted=lambda: True):
        handlers = {sig: signal.getsignal(sig) for sig in
                    (signal.SIGHUP, signal.SIGTERM, signal.SIGINT)}
        try:
            return self.api['connected']([str(self.fake)], self.home, wanted, 'a' * 32)
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)

    def backfill(self):
        with closing(sqlite3.connect(self.home / 'state_5.sqlite')) as db:
            return db.execute('SELECT * FROM backfill_state').fetchone()

    def test_socket_after_16_seconds_starts_seat(self):
        started = time.monotonic()
        with patch.dict(os.environ, FAKE_DELAY='16'):
            self.assertEqual(self.start(), 0)
        self.assertGreaterEqual(time.monotonic() - started, 16)
        self.assertTrue((self.home / 'tui-started').exists())

    def test_server_exit_fails_start_with_its_log(self):
        with patch.dict(os.environ, FAKE_ERROR='1'):
            with self.assertRaisesRegex(self.api['config'].Error,
                                        'Codex seat server did not start; see .*server.log'):
                self.start()
        self.assertIn('acme server failed to load config', (self.home / 'server.log').read_text())
        self.assertFalse((self.home / 'tui-started').exists())

    def test_closed_during_backfill_starts_next_try_and_keeps_private_state(self):
        with patch.dict(os.environ, FAKE_DELAY='16'):
            self.assertEqual(self.start(lambda: not (self.home / 'backfill-started').exists()), 0)
        with closing(sqlite3.connect(self.home / 'state_5.sqlite')) as db, db:
            db.execute("INSERT INTO threads VALUES ('acme-older-thread')")
            db.execute("UPDATE backfill_state SET last_watermark = 'acme-checkpoint'")
        (self.home / 'installation_id').write_text('acme-existing-seat')
        before = self.backfill()
        self.assertEqual(before[1], 'running')
        self.assertFalse((self.home / 'tui-started').exists())
        identity = (self.home / 'installation_id').read_bytes()
        self.assertEqual(self.start(), 0)
        self.assertTrue((self.home / 'tui-started').exists())
        after = self.backfill()
        self.assertEqual(after[1], 'complete')
        self.assertEqual(after[2:], before[2:])
        self.assertEqual((self.home / 'installation_id').read_bytes(), identity)
        self.assertFalse((self.home / 'state_5.sqlite').is_symlink())
        self.assertFalse((self.home / 'installation_id').is_symlink())
        with closing(sqlite3.connect(self.home / 'state_5.sqlite')) as db:
            self.assertEqual(db.execute('SELECT id FROM threads ORDER BY id').fetchall(),
                             [('acme-older-thread',), ('acme-thread',)])
        self.assertEqual((self.source / 'state_5.sqlite').read_bytes(), b'acme-owner-database')
        self.assertEqual((self.source / 'installation_id').read_text(), 'acme-owner-installation')

    def test_new_seat_imports_none_of_the_owners_conversations(self):
        owners = [self.source / name / '2026' / 'rollout-acme.jsonl'
                  for name in ('sessions', 'archived_sessions')]
        for rollout in owners:
            rollout.parent.mkdir(parents=True, exist_ok=True)
            rollout.write_text('{"type":"session_meta"}\n')
        self.home = self.api['seat_home'](self.root / 'receipt.json')
        self.assertEqual(self.start(), 0)
        self.assertTrue((self.home / 'tui-started').exists())
        self.assertEqual((self.home / 'imported').read_text(), '0')
        for rollout in owners:
            self.assertEqual(rollout.read_text(), '{"type":"session_meta"}\n')

    def test_a_seats_conversations_outlive_its_home(self):
        rollout = self.home / 'sessions' / '2026' / 'rollout-acme-seat.jsonl'
        rollout.parent.mkdir(parents=True)
        rollout.write_text('{"type":"session_meta"}\n')
        self.api['remove_home'](self.home)
        self.assertFalse(self.home.exists())
        kept = list((self.root / '.codex').rglob('rollout-acme-seat.jsonl'))
        self.assertEqual([path.read_text() for path in kept], ['{"type":"session_meta"}\n'])

    def test_a_seats_conversations_stay_in_one_place_whichever_login_it_runs_on(self):
        rollout = self.home / 'sessions' / '2026' / 'rollout-acme-seat.jsonl'
        rollout.parent.mkdir(parents=True)
        rollout.write_text('{"type":"session_meta"}\n')
        kept = self.root / '.codex' / 'agentkit-seats' / 'acme-seat'
        self.assertEqual(rollout.resolve(), kept / 'sessions' / '2026' / 'rollout-acme-seat.jsonl')
        # its subscription runs out and it moves to another login's Codex home: same place,
        # and no empty one made beside that login's
        other = self.root / '.codex-acme'
        other.mkdir()
        with patch.dict(os.environ, CODEX_HOME=str(other)):
            self.assertEqual(self.api['seat_home'](self.root / 'receipt.json'), self.home)
        self.assertEqual(rollout.resolve(), kept / 'sessions' / '2026' / 'rollout-acme-seat.jsonl')
        self.assertEqual(list(other.rglob('agentkit-seats')), [])

    def test_a_home_that_came_without_its_conversations_keeps_the_next(self):
        shutil.rmtree(self.root / '.codex' / 'agentkit-seats')      # as on a machine ak moved to
        self.api['seat_home'](self.root / 'receipt.json')
        for name in ('sessions', 'archived_sessions'):
            (self.home / name / '2026').mkdir()

    def test_the_handover_reads_a_removed_seats_last_exchange(self):
        from agentkit.harness import codex
        rollout = self.home / 'sessions' / '2026' / 'rollout-acme-seat.jsonl'
        rollout.parent.mkdir(parents=True)
        rollout.write_text('{"type":"session_meta"}\n')
        record = {'codex_launch': 'a' * 32}
        codex.path_for(record).write_text(json.dumps(
            {'launch': 'a' * 32, 'event': {'transcript_path': str(rollout)}}))
        handed = codex.transcript(record, None, 'acme-thread')   # read as a switch reads it
        self.api['remove_home'](self.home)                       # then the old seat goes
        self.assertEqual(Path(handed).read_text(), '{"type":"session_meta"}\n')

    def test_seat_from_before_keeps_its_conversations_in_the_shared_sessions(self):
        rollout = self.source / 'sessions' / 'rollout-acme-older.jsonl'
        rollout.parent.mkdir(exist_ok=True)
        rollout.write_text('{"type":"session_meta"}\n')
        (self.home / 'sessions').unlink()       # as a seat home made before linked it
        (self.home / 'sessions').symlink_to(self.source / 'sessions', target_is_directory=True)
        self.home = self.api['seat_home'](self.root / 'receipt.json')
        self.assertEqual((self.home / 'sessions' / rollout.name).read_text(),
                         '{"type":"session_meta"}\n')

    def test_completed_backfill_is_kept_on_resume(self):
        self.assertEqual(self.start(), 0)
        before = self.backfill()
        (self.home / 'backfill-started').unlink()
        self.assertEqual(self.start(), 0)
        self.assertEqual(self.backfill(), before)
        self.assertFalse((self.home / 'backfill-started').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
