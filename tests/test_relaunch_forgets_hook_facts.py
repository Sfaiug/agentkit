"""A seat started again forgets what the harness before it was doing.

The hook facts are the last harness's: a seat that went mid-turn, or with a question up, read
`working` or `needs you` until its new harness's first Stop.  `orch.launch` drops them before the
new harness starts, and puts them back where it never did.  Offline: fake HOME, no tmux.
"""

import json
import os
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, gc, orch, retention

SEAT = "acme-api"
FACT = {"session": SEAT, "event": "UserPromptSubmit", "kind": "", "text": "", "at": 9000.0}


class RelaunchForgetsHookFacts(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, SEAT, "opus", ["astra"], {"cwd": str(self.root)})
        config.hook_facts_path(SEAT).write_text(json.dumps(FACT))

    def test_a_started_seat_has_no_fact_from_the_harness_before(self):
        facts = config.hook_facts_path(SEAT)
        last = facts.with_suffix(".last")

        def start(_name, _cwd, _cmd, _model, started):
            seen.append(facts.exists())
            started()

        for interrupted_restore in (False, True):
            with self.subTest(interrupted_restore=interrupted_restore):
                seen = []
                facts.write_text(json.dumps(FACT))
                if interrupted_restore:
                    last.hardlink_to(facts)
                with patch.object(orch, "start", side_effect=start):
                    orch.launch(SEAT, "opus", self.root, ["fake-harness"], "acme-conversation")
                self.assertEqual(seen, [False])
                self.assertFalse(facts.exists())
                self.assertFalse(last.exists())

    def test_a_fact_the_new_harness_wrote_stays(self):
        def start(*_args, **_kw):
            config.hook_facts_path(SEAT).write_text(json.dumps(dict(FACT, at=9100.0)))

        with patch.object(orch, "start", side_effect=start):
            orch.launch(SEAT, "opus", self.root, ["fake-harness"], "acme-conversation")
        self.assertEqual(json.loads(config.hook_facts_path(SEAT).read_text())["at"], 9100.0)

    def test_a_start_that_failed_keeps_the_running_harnesss_fact(self):
        with patch.object(orch, "start", side_effect=config.Error("no tmux")):
            with self.assertRaises(config.Error):
                orch.launch(SEAT, "opus", self.root, ["fake-harness"], "acme-conversation")
        self.assertEqual(json.loads(config.hook_facts_path(SEAT).read_text()), FACT)

    def test_launch_backup(self):
        facts = config.hook_facts_path(SEAT)
        last = facts.with_suffix(".last")

        def fail(*_args, **_kw):
            update.side_effect = OSError("session unwritable")
            raise config.Error("no tmux")

        with self.subTest("session rollback fails"):
            with patch.object(config, "update_session", wraps=config.update_session) as update, \
                    patch.object(orch, "start", side_effect=fail):
                with self.assertRaisesRegex(OSError, "session unwritable"):
                    orch.launch(SEAT, "opus", self.root, ["fake-harness"], "acme-conversation")
            self.assertEqual(json.loads(facts.read_text()), FACT)
            self.assertFalse(last.exists())

        with self.subTest("veto before moving any facts"):
            facts.unlink(missing_ok=True)
            last.write_text(json.dumps(FACT))   # abandoned by an earlier launch
            with patch.object(orch, "tmux_out", return_value=(0, "")):
                with self.assertRaises(orch.Kept):
                    orch.launch(SEAT, "opus", self.root, ["fake-harness"], "acme-conversation",
                                session={"pane": "%7"}, still=lambda pane: False)
            self.assertFalse(facts.exists())
            self.assertEqual(json.loads(last.read_text()), FACT)

    def test_a_failed_restore_leaves_the_backup_with_its_seat(self):
        with patch.object(orch, "start", side_effect=config.Error("no tmux")), \
                patch.object(os, "link", side_effect=OSError("cannot restore")) as link:
            with self.assertRaisesRegex(OSError, "cannot restore"):
                orch.launch(SEAT, "opus", self.root, ["fake-harness"], "acme-conversation")
        backup = link.call_args.args[0]
        self.assertEqual(json.loads(backup.read_text()), FACT)
        later = backup.stat().st_mtime + 2 * retention.EPHEMERAL_AGE
        self.assertIsNone(gc.collect_seat_file(backup, later))

    def test_a_fact_the_running_harness_wrote_meanwhile_outlives_a_failed_start(self):
        # its hooks publish by rename, holding none of ak's locks: one landing just before the
        # move, or just before the put-back, is the one kept
        facts, stop = config.hook_facts_path(SEAT), dict(FACT, event="Stop", at=9200.0)
        replace = os.replace
        for gap in ("replace", "link"):
            with self.subTest(gap=gap):
                facts.write_text(json.dumps(FACT))
                real, pending = getattr(os, gap), [True]

                def hook_first(*args, **kw):
                    if pending:
                        pending.clear()
                        facts.with_name("hook.tmp").write_text(json.dumps(stop))
                        replace(facts.with_name("hook.tmp"), facts)
                    return real(*args, **kw)

                with patch.object(os, gap, hook_first), \
                        patch.object(orch, "start", side_effect=config.Error("no tmux")):
                    with self.assertRaises(config.Error):
                        orch.launch(SEAT, "opus", self.root, ["fake-harness"], "acme-conversation")
                self.assertEqual(json.loads(facts.read_text()), stop)


if __name__ == "__main__":
    unittest.main()
