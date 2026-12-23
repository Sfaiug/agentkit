"""Only a temporary failure to follow a seat's renames can preserve earlier ownership."""

from contextlib import contextmanager, nullcontext
import errno
import itertools
import os
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import Sandbox
from agentkit import config, look, orch, parsed, plan


@contextmanager
def fail_on(owner, call, target, when):
    original = getattr(owner, call)
    disk = OSError(errno.EIO, "disk")
    attempts = 0

    def flaky(path, *args, **kwargs):
        nonlocal attempts
        if path == target:
            attempts += 1
            if when(attempts):
                raise disk
        return original(path, *args, **kwargs)

    with patch.object(owner, call, flaky):
        yield disk
    assert attempts, f"{call} never reached {target}"


class AliasRead(Sandbox):
    def setUp(self):
        super().setUp()
        for launched, task, now in (("old", "Send receipts", "current"), ("spare", "Ship invoices", "repaired")):
            config.save_session(self.cfg, launched, "opus", ["opus"])
            config.plan_path(launched).write_text(f"- [ ] {task}\n")
            config.rename_session(launched, now)
        config.session_path("first").write_text('{"renamed":"old"}')
        self.end, self.pointer = config.session_path("current"), config.session_path("old")
        self.repaired = config.followed_session("repaired")

    def failure(self, name="first", *, raw=False):
        with self.assertRaises(config.Error) as caught:
            (config.resolved_record if raw else config.followed_session)(name)
        return caught.exception.__cause__

    def test_only_a_proven_absence_ends_a_historical_chain(self):
        self.assertEqual(config.followed_session("first")[0], "current")
        self.end.unlink()
        self.assertEqual(config.followed_session("first"), ("current", None))
        self.end.symlink_to("gone")
        self.assertIsNone(self.failure())
        with patch.object(os, "lstat", side_effect=OSError(errno.EIO, "disk")):
            self.assertIsNone(self.failure())
            self.assertEqual(config.resolve_session("first"), "current")
        with fail_on(os, "stat", self.end, lambda n: n % 2):
            self.assertIsNone(self.failure())
        # lstat sees the link, then fails: damage, which a retry failing on the disk cannot hide
        with fail_on(os, "stat", self.end, lambda n: n != 2), fail_on(os, "lstat", self.end, lambda n: n == 2):
            self.assertIsNone(self.failure())

    def test_the_disk_error_after_a_repair_supersedes_cached_damage(self):
        saved = self.pointer.read_bytes()
        self.pointer.write_text("null")
        with look.one_look():
            self.assertIsNone(config.session_record("old"))
            self.pointer.write_bytes(saved)
            parsed.forget(self.end, config._json)
            with fail_on(config, "read_regular", self.end, lambda n: True) as disk:
                self.assertIs(self.failure(), disk)

    def test_one_lstat_proves_an_absence_that_a_disk_error_left_open(self):
        self.end.unlink()
        with fail_on(os, "stat", self.end, lambda n: n % 2), \
                fail_on(os, "lstat", self.end, lambda n: n > 1):
            self.assertEqual(config.followed_session("first"), ("current", None))
        stat = os.stat

        def flaky(path, *args, **kwargs):   # the pointer's stats fail in the order given, in turn
            if path == self.pointer:
                raise next(errors)
            return stat(path, *args, **kwargs)

        disk, gone, damage = OSError(errno.EIO, "disk"), FileNotFoundError(), OSError(errno.ENOTDIR, "path")
        # lstat cannot look, finds the regular file a stat just missed, or finds the path damaged:
        # none proves the end of the chain
        for order, inspect, cause in (
                ([disk, gone], patch.object(os, "lstat", side_effect=disk), OSError),
                ([disk, disk, gone, disk], nullcontext(), OSError),
                ([disk, gone], patch.object(os, "lstat", side_effect=damage), type(None))):
            errors = itertools.cycle(order)
            with self.subTest(order=order, cause=cause), patch.object(os, "stat", flaky), inspect:
                self.assertIsInstance(self.failure(), cause)
                self.assertRaises(config.Error, config.resolve_session, "first")

    def test_a_pass_reads_once_but_sees_a_seat_installed_where_it_found_none(self):
        record = config.followed_session("current")[1]
        with look.one_look():
            self.assertEqual(config.followed_session("later"), ("later", None))
            with patch.object(parsed, "read", side_effect=AssertionError("read again in the pass")):
                self.assertEqual(config.resolve_session("later"), "later")
            with look.aside():
                config.rename_session("current", "later")
            self.assertEqual(config.followed_session("first"), ("later", record))
            self.assertEqual(plan.path("first"), config.plan_path("later"))

    def test_a_file_that_appears_before_lstat_restarts_the_walk(self):
        current = config.followed_session("first")
        target = self.end.with_suffix(".record")
        saved = self.end.read_bytes()
        lstat = os.lstat

        def appear(path, *args, **kwargs):
            if path == self.end:
                (target if linked else self.end).write_bytes(b'{"launched":1}' if repoint else saved)
                if repoint:     # another seat takes the name, as a rename leads an earlier one elsewhere
                    config._write_json(self.pointer, {"renamed": "repaired"})
            return lstat(path, *args, **kwargs)

        # stat finds no file, the disk fails before it, or a link's target is gone; then the
        # stat after lstat fails
        for (linked, failing), repoint, scope, raw in itertools.product(
                ((False, 0), (False, 1), (True, 0), (True, 2)), (False, True),
                (nullcontext, look.one_look), (False, True)):
            self.pointer.write_text('{"renamed":"current"}')
            self.end.unlink()
            if linked:
                self.end.symlink_to(target.name)
            want = self.repaired if repoint else current
            with self.subTest(linked=linked, failing=failing, repoint=repoint, scope=scope, raw=raw), \
                    patch.object(os, "lstat", appear), fail_on(os, "stat", self.end, lambda n: n == failing), \
                    scope():
                if raw:
                    self.assertEqual(config.resolved_record("first"), want[1])
                else:
                    self.assertEqual(config.followed_session("first"), want)
                    self.assertEqual(plan.path("first"), config.plan_path(want[0]))
            target.unlink(missing_ok=True)

    def test_a_repointed_alias_leads_past_a_cached_malformed_end(self):
        read = parsed.read

        def walked(path, *args, **kwargs):
            if path == failing and not look.passing():      # the retry steps out of the pass
                raise OSError(errno.EIO, "disk")
            found = read(path, *args, **kwargs)
            if repoint and path == self.pointer and look.passing():
                config._write_json(self.pointer, {"renamed": "repaired"})
            return found

        for (repoint, failing), raw in itertools.product(
                ((True, None), (True, self.end), (True, self.pointer), (False, self.end)), (False, True)):
            self.pointer.write_text('{"renamed":"current"}')
            self.end.write_text("null")
            found = repoint and failing != self.pointer
            with self.subTest(repoint=repoint, failing=failing, raw=raw):
                with look.one_look():
                    self.assertIsNone(config.session_record("current"))
                    self.end.write_text('{"launched":1}')       # another seat takes the name
                    with patch.object(parsed, "read", walked):
                        if found:
                            self.assertEqual(
                                config.resolved_record("first") if raw else config.followed_session("first"),
                                self.repaired[1] if raw else self.repaired)
                        else:
                            self.assertIsNone(self.failure(raw=raw))
                if found and not raw:
                    self.assertEqual(plan.path("first").read_text(), "- [ ] Ship invoices\n")

    def test_only_a_typed_name_is_slugged(self):
        config.save_session(self.cfg, "fix-api", "opus", ["opus"])
        self.assertIsNone(config.resolved_record("fix api"))
        self.assertEqual(config.followed_session("fix api"), ("fix api", None))
        self.assertEqual(config.typed_session("fix api"), "fix-api")
        with patch.object(orch, "sessions", return_value=[{"name": "fix  api"}, {"name": "fix-api"}]):
            self.assertEqual(config.typed_session("fix api"), "fix api")   # made by hand: no file
            self.assertEqual(config.typed_session("Fix api"), "fix-api")

    def test_a_rename_back_between_pointer_reads_is_not_a_loop(self):
        record = config.resolved_record("old")
        read = config._strict_session_json

        def rename_back(path):
            data = read(path)
            if path == self.pointer and config._rename_pointer(data):
                with patch.object(config, "_strict_session_json", read):
                    config.rename_session("current", "old")
            return data

        with patch.object(config, "_strict_session_json", rename_back):
            self.assertEqual(config.resolved_record("old"), record)
        self.assertEqual(config.followed_session("current"), ("old", record))
        self.pointer.write_text('{"renamed":"current"}')
        with self.assertRaisesRegex(config.Error, "rename chain loops"):
            config.resolved_record("old")

    def test_damage_on_disk_survives_a_later_disk_failure(self):
        for contents in ("null", "[]", "{", '{"renamed":"first"}', '{"renamed":1}'):
            self.end.write_text(contents)
            for scope, cached in ((nullcontext, False), (look.one_look, False), (look.one_look, True)):
                with self.subTest(contents=contents, scope=scope, cached=cached), scope():
                    if cached:
                        config.session_record("first")
                    with fail_on(os, "stat", self.end, lambda n: n > 1), \
                            patch.object(os, "lstat", side_effect=FileNotFoundError):
                        self.assertIsNone(self.failure())

    def test_a_structural_failure_on_either_stat_is_final(self):
        disk = OSError(errno.EIO, "disk")
        for code in (errno.ELOOP, errno.ENOTDIR, errno.EISDIR, errno.ENAMETOOLONG):
            damage = OSError(code, "path")
            for errors in ([disk, damage], [damage, disk]):
                with self.subTest(errors=errors), patch.object(os, "stat", side_effect=errors):
                    self.assertIsNone(self.failure("current"))

    def test_a_temporary_failure_can_hide_a_nonregular_file(self):
        with socket.socket() as sock:
            for info in (config.STATE.stat(), os.fstat(sock.fileno())):
                with self.subTest(mode=info.st_mode), patch.object(
                        os, "stat", side_effect=[OSError(errno.EIO, "disk"), info]):
                    self.assertIsNone(self.failure("current"))

    def test_an_unresolved_read_or_stat_failure_keeps_its_cause(self):
        for owner, call in ((config, "read_regular"), (os, "stat")):
            with self.subTest(call=call):
                parsed.forget(self.end, config._json)
                disk = OSError(errno.EIO, "disk")
                with patch.object(owner, call, side_effect=disk):
                    self.assertIs(self.failure("current"), disk)

    def test_the_plan_opens_after_a_temporary_failure_at_either_name(self):
        parsed.forget(self.pointer, config._json)
        for owner, call, target in ((config, "read_regular", self.pointer), (os, "lstat", self.end)):
            if target == self.end:
                self.end.unlink()
            with self.subTest(call=call), fail_on(owner, call, target, lambda n: n == 1):
                found = plan.path("old")
                self.assertEqual(found, config.plan_path("current"))
                self.assertEqual(found.read_text(), "- [ ] Send receipts\n")


if __name__ == "__main__":
    unittest.main()
