"""A move put back (agentkit/back.py) stays put back, and is heard of, whatever fails around it.

A tick that chose its move before the put back looks at it again under the move lock, and goes
nowhere near the commit put back.  A ref git refuses to write puts nothing back, and the next try
does.  One cut off after its exchange is finished by the next, never undone.  A page the webhook
refuses is retried by the watcher, as no caller asks for it again.  The
tick that made a move leaves the keeper's hour alone even when its state cannot be saved.

The Home is tests/test_go_live_retries_install.py's: an offline origin and its clone at
~/agentkit, one commit behind.
"""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import DEFAULT, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_go_live_retries_install as retries
from fixtures.clock import Clock
from fixtures.sink import Sink
from agentkit import back, config, notify, update, versions, watch

QUIET = {"AK_NOTIFY_SINK": "dry-run", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AK_RUN_LOG": "",
         "AK_PARENT_RUN": "", "AGENTKIT_SESSION": ""}


class APutBackHoldsWhateverFailsAroundIt(unittest.TestCase):
    setUp = retries.GoLiveRetriesInstall.setUp

    def head(self):
        return retries.git(self.clone, "rev-parse", "HEAD")

    def move(self, **kw):
        with patch.dict(os.environ, QUIET), redirect_stdout(io.StringIO()):
            return update.update_agentkit(**kw)

    def moved(self):
        """~/agentkit moved to the commit ahead, and the commit it was at."""
        before = self.head()
        self.assertEqual(self.move(), 0)
        self.assertEqual((self.head(), versions.keep_link().is_symlink()), (self.new, True))
        return before

    def advance(self):
        seed = self.root / "seed"
        retries.git(seed, "commit", "--allow-empty", "-m", "third")
        retries.git(seed, "push", "origin", "main")
        self.assertEqual(self.move(), 0)
        return retries.git(seed, "rev-parse", "HEAD")

    def test_a_move_chosen_before_the_put_back_goes_nowhere(self):
        before = self.moved()
        with patch.dict(os.environ, QUIET):
            self.assertEqual(back.main([]), 0)
        self.assertEqual(self.move(pull=self.new), 0)
        self.assertEqual(self.head(), before)

    def test_a_ref_git_refuses_puts_nothing_back_until_it_is_written(self):
        before = self.moved()
        common = Path(self.clone, retries.git(self.clone, "rev-parse", "--git-common-dir"))
        lock = common / "refs" / "release" / "failed" / f"{self.new}.lock"
        lock.parent.mkdir(parents=True)
        lock.touch()
        with patch.dict(os.environ, QUIET):
            self.assertEqual(back.main([]), 1)
            self.assertEqual((self.head(), versions.keep_link().is_symlink()), (self.new, True))
            lock.unlink()
            self.assertEqual(back.main([]), 0)
        self.assertEqual(self.move(), 0)
        self.assertEqual(self.head(), before)

    def test_a_put_back_cut_off_after_its_exchange_is_finished_not_undone(self):
        before, handed = self.moved(), config.TMP / update.PUT_BACK / "handed"

        def cut(module, name, argv):
            step = getattr(module, name)

            def ends(*args, **kw):
                step(*args, **kw)
                raise KeyboardInterrupt

            with patch.object(module, name, ends), self.assertRaises(KeyboardInterrupt):
                back.main(argv)

        with patch.dict(os.environ, QUIET):
            cut(versions, "exchange", [])
            with patch.object(config, "BEGAN", os.stat(self.clone)):
                update.go_live(self.fail)
                versions.final(time.time())
            self.assertEqual(self.head(), before)
            cut(notify, "page", ["--when-broken"])
            cut(update, "put_back_hand_back", ["--when-broken"])
            told = {**json.loads(handed.read_text()), "told": True}
            handed.write_text(json.dumps(told))     # and a seat told meanwhile is told once
            self.assertEqual(back.main(["--when-broken"]), 0)
        self.assertEqual((self.head(), os.path.lexists(versions.keep_link())), (before, False))
        failed = retries.git(self.clone, "for-each-ref", "--format=%(objectname)", update.FAILED)
        self.assertEqual((failed, told["commit"], json.loads(handed.read_text())),
                         (self.new, self.new, told))

    def test_a_keeper_that_swapped_its_own_folder_never_swaps_it_back_on_a_read_error(self):
        before = self.moved()
        retries.git(self.clone, "update-ref", update.FAILED + self.new, self.new)
        versions.exchange(self.clone, versions.kept())
        os.utime(versions.keep_link(), (1, 1), follow_symlinks=False)

        with patch.object(versions, "git", wraps=versions.git) as read:
            read.side_effect = lambda *args: (128, "read error") if read.call_count == 1 else DEFAULT
            self.assertEqual(back.main(["--when-broken"]), 1)
        ref = versions.repository() / (update.FAILED + self.new)
        ref.write_text("truncated\n")
        self.assertEqual(back.main(["--when-broken"]), 1)
        self.assertEqual(self.head(), before)
        ref.write_text(self.new + "\n")
        with patch.dict(os.environ, QUIET):
            self.assertEqual(back.main(["--when-broken"]), 0)
        self.assertEqual((self.head(), update._failed()), (before, {self.new}))

    def test_a_confirmed_regression_holds_even_after_a_manual_put_back_without_a_seat(self):
        before = self.moved()
        with patch.dict(os.environ, QUIET):
            self.assertEqual(back.main([]), 0)
        self.assertIsNone(update._hold())
        update.put_back_hand_back(self.new, "went back", ["FAIL  3: smoke"], config.STATE / "output")
        self.assertIn("FAIL  3: smoke", update._hold()["line"])
        self.advance()
        self.assertEqual(self.head(), before)

    def test_a_later_merge_can_fix_the_restored_installer(self):
        before = self.moved()
        (self.root / "broken").touch()
        with patch.dict(os.environ, QUIET):
            self.assertEqual(back.main([]), 1)
        self.assertEqual(self.head(), before)
        self.assertTrue((config.STATE / update.PENDING).exists())
        (self.root / "broken").unlink()
        self.assertIsNone(versions.relink(self.clone))
        third = self.advance()
        self.assertEqual(self.head(), third)
        self.assertEqual(retries.git(versions.kept(), "rev-parse", "HEAD"), before)

    def test_a_regression_keeps_the_receipt_of_the_line_already_in_the_composer(self):
        def typed(_run, _state, _key, line, _log, receipt, **_kw):
            receipt({"line": line})

        update.put_back_hand_back(self.new, "went back by hand")
        with patch.object(watch, "after_merge_deliver", typed):
            update._tell_put_back(self.fail)
        before = update._handed(config.TMP / update.PUT_BACK)
        update.put_back_hand_back(self.new, "went back", ["FAIL  3: smoke"], config.STATE / "output")
        self.assertEqual(update._handed(config.TMP / update.PUT_BACK), {**before, "regression": True})

    def test_a_kept_version_whose_own_put_back_failed_replaces_a_newer_one(self):
        before = self.moved()
        retries.git(self.clone, "update-ref", update.FAILED + before, before)
        with patch.dict(os.environ, QUIET):
            self.assertEqual(back.main([]), 0)
        self.assertEqual(self.head(), before)

    def test_a_page_the_webhook_refuses_goes_out_later(self):
        self.moved()
        home = SimpleNamespace(env={})
        with Sink(home) as sink, patch.dict(os.environ, home.env):
            sink.script(503)
            self.assertEqual(back.main([]), 0)
            event, = notify.outbox().glob("*.json")
            due = json.loads(event.read_text())
            event.write_text(json.dumps({**due, "next_attempt": 0}))
            notify.retry_pending()
            notify.retry_pending()
            self.assertEqual([json.loads(event.read_text())[key] for key in ("status", "attempts")],
                             ["delivered", 2])

    def test_the_moving_tick_does_not_restart_the_hour_when_its_state_is_not_saved(self):
        ended = time.time() + 40 * 60
        clock = Clock(time.sleep)
        clock.time = lambda: ended

        def move():
            self.move()
            self.began = versions.keep_link().lstat().st_mtime_ns

        (config.STATE / "watch.tmp").mkdir()        # where the state is written whole first
        with patch.object(config, "BEGAN", os.stat(self.clone)), \
                patch.object(watch, "time", clock), \
                patch.object(watch, "local_passes", return_value=[("move", move, False)]), \
                patch.object(watch, "gh_json", return_value=(None, "offline")), \
                patch.dict(os.environ, QUIET), self.assertRaises(IsADirectoryError):
            watch.main([])
        self.assertEqual(self.head(), self.new)
        self.assertEqual(versions.keep_link().lstat().st_mtime_ns, self.began)


if __name__ == "__main__":
    unittest.main()
