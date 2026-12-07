"""An OpenCode carry deletes an older copy of its session only where that copy still reads as it did when it was compared.
Black-box: `adapters/opencode.sh` with the fake `opencode` of
`tests/test_key_a_launch_carries_its_opencode_sessions_newest_copy_losing_none.py`."""

import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_a_launch_carries_its_opencode_sessions_newest_copy_losing_none import CHILD, GRAND, ROOT, CarryHarness

REFUSED = "not deleting older copy; it changed while it was carried"


class OpenCodeCarryDeletesOnlyTheCopyItCompared(CarryHarness):
    def _seed_with_launch_only_grandchild(self):
        self.seed_pair(
            second_rows=[(ROOT, None, "/gone/old", 100, 2000, "new root"),
                         (CHILD, ROOT, "/gone/old", 110, 2000, "new child")],
            launch_rows=[(ROOT, None, "/gone/a", 100, 1000, "old root"),
                         (CHILD, ROOT, "/gone/a", 110, 1000, "old child"),
                         (GRAND, CHILD, "/gone/a", 120, 1000, "only grand")],
        )

    def test_writer_saving_a_turn_before_delete_refuses_and_keeps_turn(self):
        self._seed_with_launch_only_grandchild()
        sql = (f"UPDATE session_v2 SET time_updated = 3000 WHERE id = '{ROOT}';"
               f"INSERT INTO session_message VALUES ('msg_late', '{ROOT}', 'user', 2, 102, 102, '{{\"text\": \"late turn\"}}');")
        proc = self.run_turn(env={"FAKE_ON_EXPORT": f"opencode.db:{GRAND}", "FAKE_ON_EXPORT_SQL": sql})
        self.assertEqual(
            (proc.returncode, REFUSED in proc.stderr, any(a[:2] == ["session", "delete"] for a in self.calls()),
             self.run_log.exists(), self.outputs_clean()),
            (1, True, False, False, True),
            proc.stderr,
        )
        self.assertEqual(self.dump("opencode.db", True), {
            ROOT: (None, "/gone/a", 100, 3000, [(101, 101, "old root"), (102, 102, "late turn")]),
            CHILD: (ROOT, "/gone/a", 110, 1000, [(111, 111, "old child")]),
            GRAND: (CHILD, "/gone/a", 120, 1000, [(121, 121, "only grand")]),
        })

    def test_parent_id_change_added_row_or_reread_failure_refuses_without_deleting(self):
        cases = (
            ("parent", f"UPDATE session_v2 SET parent_id = '{ROOT}' WHERE id = '{GRAND}';", True),
            ("new-row", f"INSERT INTO session_v2 VALUES ('ses_acmeLate04', '{ROOT}', '/gone/a', 130, 1000);", True),
            ("bad-id", f"INSERT INTO session_v2 VALUES ('bad-id', '{ROOT}', '/gone/a', 130, 1000);", True),
            ("read-error", "DROP TABLE session_v2;", False),
        )
        for name, sql, keep_rows in cases:
            with self.subTest(case=name):
                self._seed_with_launch_only_grandchild()
                proc = self.run_turn(env={"FAKE_ON_EXPORT": f"opencode.db:{GRAND}", "FAKE_ON_EXPORT_SQL": sql})
                self.assertEqual(
                    (proc.returncode, REFUSED in proc.stderr, any(a[:2] == ["session", "delete"] for a in self.calls()),
                     self.run_log.exists(), self.outputs_clean()),
                    (1, True, False, False, True),
                    proc.stderr,
                )
                if keep_rows:
                    self.assertTrue({ROOT, CHILD, GRAND}.issubset(self.dump("opencode.db")))

    def test_unchanged_copy_deletes_and_carries_source_session(self):
        self._seed_with_launch_only_grandchild()
        proc = self.run_turn()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(any(a[:2] == ["session", "delete"] for a in self.calls()))
        self.assertEqual(self.dump("opencode.db"), {
            ROOT: (None, str(self.ws), 100, [(101, 101, "new root")]),
            CHILD: (ROOT, str(self.ws), 110, [(111, 111, "new child")]),
            GRAND: (CHILD, str(self.ws), 120, [(121, 121, "only grand")]),
        })
        self.assertEqual(self.last_run(), {"db": "opencode.db", "sid": ROOT, "cwd": str(self.ws), "msgs": ["new root"]})


if __name__ == "__main__":
    unittest.main()
