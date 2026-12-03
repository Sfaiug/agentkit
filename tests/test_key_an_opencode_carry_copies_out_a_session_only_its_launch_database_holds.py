"""An OpenCode carry copies out a session only its launch database holds before deleting above it.
Black-box: `adapters/opencode.sh` with the fake `opencode` of
`tests/test_key_a_launch_carries_its_opencode_sessions_newest_copy_losing_none.py`."""

import json, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_a_launch_carries_its_opencode_sessions_newest_copy_losing_none import CHILD, GRAND, ROOT, CarryHarness


class OpenCodeCarryCopiesOutLaunchOnlySession(CarryHarness):
    def _seed_launch_only_grandchild(self, second_extra=()):
        self.seed_pair(
            second_rows=[(ROOT, None, "/gone/old", 100, 2000, "new root"),
                         (CHILD, ROOT, "/gone/old", 110, 2000, "new child"), *second_extra],
            launch_rows=[(ROOT, None, "/gone/a", 100, 1000, "old root"),
                         (CHILD, ROOT, "/gone/a", 110, 1000, "old child"),
                         (GRAND, CHILD, "/gone/a", 120, 1000, "only grand")],
        )

    def test_launch_only_grandchild_is_copied_to_source_then_carried_and_run(self):
        self._seed_launch_only_grandchild()
        proc = self.run_turn()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.dump("opencode-second.db"), {
            ROOT: (None, "/gone/old", 100, [(101, 101, "new root")]),
            CHILD: (ROOT, "/gone/old", 110, [(111, 111, "new child")]),
            GRAND: (CHILD, str(self.ws), 120, [(121, 121, "only grand")]),
        })
        self.assertEqual(self.dump("opencode.db"), {
            ROOT: (None, str(self.ws), 100, [(101, 101, "new root")]),
            CHILD: (ROOT, str(self.ws), 110, [(111, 111, "new child")]),
            GRAND: (CHILD, str(self.ws), 120, [(121, 121, "only grand")]),
        })
        self.assertEqual(self.last_run(), {"db": "opencode.db", "sid": ROOT, "cwd": str(self.ws), "msgs": ["new root"]})
        self.assertTrue(any(json.loads(ln).get("type") == "text" and json.loads(ln).get("sessionID") == ROOT
                            for ln in (self.out / "events.jsonl").read_text(encoding="utf-8").splitlines()))

    def test_launch_only_child_and_grandchild_copy_parent_before_child(self):
        self.seed_pair(
            second_rows=[(ROOT, None, "/gone/old", 100, 2000, "new root")],
            launch_rows=[(ROOT, None, "/gone/a", 100, 1000, "old root"),
                         (CHILD, ROOT, "/gone/a", 110, 1000, "only child"),
                         (GRAND, CHILD, "/gone/a", 120, 1000, "only grand")],
        )
        proc = self.run_turn()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.dump("opencode-second.db"), {
            ROOT: (None, "/gone/old", 100, [(101, 101, "new root")]),
            CHILD: (ROOT, str(self.ws), 110, [(111, 111, "only child")]),
            GRAND: (CHILD, str(self.ws), 120, [(121, 121, "only grand")]),
        })
        self.assertEqual(self.dump("opencode.db"), {
            ROOT: (None, str(self.ws), 100, [(101, 101, "new root")]),
            CHILD: (ROOT, str(self.ws), 110, [(111, 111, "only child")]),
            GRAND: (CHILD, str(self.ws), 120, [(121, 121, "only grand")]),
        })
        self.assertEqual(self.last_run(), {"db": "opencode.db", "sid": ROOT, "cwd": str(self.ws), "msgs": ["new root"]})

    def test_older_grandchild_in_source_refuses_without_deleting(self):
        self._seed_launch_only_grandchild(second_extra=[(GRAND, CHILD, "/gone/old", 120, 500, "older grand")])
        before_launch, before_second = self.dump("opencode.db", True), self.dump("opencode-second.db", True)
        proc = self.run_turn()
        self.assertEqual(
            (proc.returncode, GRAND in proc.stderr, self.run_log.exists(), self.outputs_clean(),
             self.dump("opencode.db", True), self.dump("opencode-second.db", True)),
            (1, True, False, True, before_launch, before_second),
        )

    def test_failed_or_missing_grandchild_import_into_source_refuses_without_deleting(self):
        for var in ("FAKE_FAIL_IMPORT", "FAKE_DROP_IMPORT"):
            with self.subTest(var=var):
                self._seed_launch_only_grandchild()
                before_launch, before_second = self.dump("opencode.db", True), self.dump("opencode-second.db", True)
                proc = self.run_turn(env={var: f"opencode-second.db:{GRAND}"})
                self.assertEqual(
                    (proc.returncode, GRAND in proc.stderr, self.run_log.exists(), self.outputs_clean(),
                     self.dump("opencode.db", True), self.dump("opencode-second.db", True)),
                    (1, True, False, True, before_launch, before_second),
                )


if __name__ == "__main__":
    unittest.main()
