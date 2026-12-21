"""Image collection retries after a pin or engine failure on either kind of helper."""

import os
import shutil
import unittest
from unittest.mock import patch

import test_suite_helper as fixture

QUALIFIED = "registry.acme.test/library/ak-helper:old"


class ImagePins:
    git, prepare = fixture.HelperMac.git, fixture.HelperMac.prepare
    old = "ak-helper:old"

    def tool(self, name, body):
        path = self.fake / name
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)

    def setUp(self):
        fixture.HelperMac.setUp(self)
        (self.fake / f"has-{fixture.NEW}").touch()
        self.pin = self.root / "busy/image/name"
        self.pin.parent.mkdir(parents=True)
        self.pin.write_text(self.old + "\n")
        self.expired = self.root / "mirrors/other"
        self.expired.mkdir(parents=True)
        os.utime(self.expired, (0, 0))
        self.deleted = self.fake / "deleted"
        self.deleted.touch()

    def deferred(self):
        self.assertEqual(self.prepare("first")[0], 0)
        self.assertEqual(self.deleted.read_text(), "")
        self.assertTrue(self.expired.is_dir())

    def recovered(self):
        self.assertEqual(self.prepare("second")[0], 0)
        self.assertEqual(self.deleted.read_text(), "ak-helper-other:old\n")
        self.assertFalse(self.expired.exists())

    def denied(self, path):
        mode = path.stat().st_mode
        path.chmod(0)
        try:
            self.deferred()
        finally:
            path.chmod(mode)

    def test_unsearchable_suite(self):
        self.denied(self.root / "busy")

    def test_unsearchable_image_directory(self):
        self.denied(self.pin.parent)

    def linked(self, path):
        protected = self.fake / "outer/protected"
        protected.mkdir(parents=True)
        target = path.rename(protected / "target")
        path.symlink_to(target)
        return protected

    def denied_link(self, path):
        self.denied(self.linked(path))
        self.recovered()

    def test_unsearchable_suite_link_target(self):
        self.denied_link(self.root / "busy")

    def test_unsearchable_image_link_target(self):
        self.denied_link(self.pin.parent)

    def test_unsearchable_name_link_target(self):
        self.denied_link(self.pin)

    def test_link_target_becomes_searchable_during_lookup(self):
        self.tool("readlink", '''/usr/bin/readlink "$@" || exit 1
chmod u+x "$FAKE/outer/protected"''')
        protected = self.linked(self.root / "busy")
        protected.chmod(0)
        self.addCleanup(protected.chmod, 0o700)
        # Expiry reads the pins again once access is back; the image never went unpinned.
        self.assertEqual(self.prepare("first")[0], 0)
        self.assertEqual(self.deleted.read_text(), "ak-helper-other:old\n")

    def changed_after(self, test, path, mode):
        """`deferred`, PATH's mode set to MODE each time the helper has run `[ TEST ]`."""
        hook = self.fake / "hook"
        hook.write_text(f'function [ {{ builtin [ "$@"; local s=$?; [[ "$*" != "{test} ]" ]] || '
                        f'chmod {mode:o} "{path}"; return $s; }}\n')
        try:
            with patch.dict(os.environ, BASH_ENV=str(hook)):
                self.deferred()
        finally:
            path.chmod(0o700)

    def test_access_lost_once_a_link_target_was_found(self):
        protected = self.linked(self.root / "busy")
        protected.chmod(0)
        self.addCleanup(protected.chmod, 0o700)
        self.changed_after(f"! -e {protected}", protected.parent, 0)

    def test_access_regained_above_another_unsearchable_directory(self):
        protected = self.linked(self.root / "busy")
        protected.chmod(0)
        protected.parent.chmod(0)
        self.addCleanup(protected.chmod, 0o700)
        self.changed_after(f"! -e {protected.parent}", protected.parent, 0o700)

    def test_unreadable_suites_directory(self):
        mode = self.root.stat().st_mode
        self.root.chmod(0o300)
        try:
            self.deferred()
        finally:
            self.root.chmod(mode)
        self.recovered()

    def test_failed_directory_listing(self):
        real = shutil.which("find")
        for emit in ("", 'printf "%s\\0" "$ROOT/./first"'):
            with self.subTest(partial=bool(emit)):
                self.tool("find", f'''if [ "$1" = "$ROOT/." ]; then
  {emit}
  exit 1
fi
exec {real} "$@"''')
                self.deferred()
        (self.fake / "find").unlink()
        self.recovered()

    def test_dangling_link_repointed_to_its_pin_while_read(self):
        busy = self.root / "busy"
        restored = busy.rename(self.fake / "restored")
        busy.symlink_to(self.fake / "old-target")
        self.tool("readlink", f'''/usr/bin/readlink "$@" || exit 1
[ "$2" != "{busy}" ] || ln -sfn "{restored}" "$2"''')
        self.assertEqual(self.prepare("first")[0], 0)
        self.assertEqual(self.deleted.read_text(), "ak-helper-other:old\n")

    def test_unreadable_name_then_collection(self):
        self.denied(self.pin)
        self.recovered()

    def engine_failure(self, command):
        engine = self.fake / self.engine
        saved = engine.rename(self.fake / "engine")
        self.tool(self.engine, f'''[ "$1 $2" != "image {command}" ] || exit 1
exec "$FAKE/engine" "$@"''')
        self.deferred()
        saved.replace(engine)
        self.recovered()

    def test_failed_image_listing(self):
        self.engine_failure("ls")

    def test_failed_image_deletion(self):
        self.engine_failure(self.delete)

    def test_name_unreadable_once_expiry_holds_the_mirror(self):
        self.tool("flock", '''[[ " $1 $2 " != *" $MIRRORS/other.lock "* ]] ||
  chmod 0 "$ROOT/busy/image/name"
exec /usr/bin/flock "$@"''')
        self.deferred()
        self.pin.chmod(0o644)
        (self.fake / "flock").unlink()
        self.recovered()

    def test_partial_read(self):
        self.tool("cat", '''for path; do
  if [[ $path = */busy/image/name ]]; then head -c 5 "$path"; exit 1; fi
done
exec /bin/cat "$@"''')
        self.deferred()

    def test_linked_suite_and_missing_name(self):
        busy = self.root / "busy"
        occupied = busy.rename(self.fake / "occupied")
        busy.symlink_to(occupied)
        (self.root / "unfinished/image").mkdir(parents=True)
        self.assertEqual(self.prepare("first")[0], 0)
        self.assertEqual(self.deleted.read_text(), "ak-helper-other:old\n")
        self.pin.unlink()
        self.assertEqual(self.prepare("second")[0], 0)
        self.assertEqual(self.deleted.read_text(), "ak-helper-other:old\nak-helper:old\n")

    def test_removed_link_targets_do_not_hold_images(self):
        self.pin.unlink()
        (self.fake / "file").touch()    # nothing can be below these either
        os.mkfifo(self.fake / "pipe")
        os.mkfifo(self.root / "pipe")
        for gone in ("removed", "file", "pipe"):
            for entry in ("suite", "another/image", "finished/image/name"):
                link = self.root / f"{gone}-{entry}"
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(os.path.relpath(self.fake / gone / "target", link.parent))
        self.assertEqual(self.prepare("first")[0], 0)
        self.assertEqual(self.deleted.read_text(), "ak-helper:old\nak-helper-other:old\n")
        self.assertFalse(self.expired.exists())

    @patch.dict(os.environ, SHELLOPTS="pipefail")
    def test_expired_mirror_has_a_pinned_tag(self):
        self.pin.write_text("ak-helper-other:old\n")
        self.assertEqual(self.prepare("first")[0], 0)
        self.assertEqual(self.deleted.read_text(), "ak-helper:old\n")
        self.assertFalse(self.expired.exists())


class Darwin(ImagePins, unittest.TestCase):
    engine, delete = "container", "delete"
    old = QUALIFIED

    def test_a_base_fetched_while_a_pin_is_unreadable_stays_as_the_owner_s(self):
        base = self.fake / f"has-{fixture.BASE_NAME}"
        (self.fake / f"has-{fixture.NEW}").unlink()
        self.denied(self.pin)
        self.assertTrue(base.exists())
        (self.fake / f"has-{fixture.NEW}").unlink()
        self.assertEqual(self.prepare("second")[0], 0)
        self.assertTrue(base.exists())
        self.assertEqual(self.deleted.read_text(), "ak-helper-other:old\n")

    def test_a_volume_mounted_during_collection_keeps_the_mirror(self):
        data = self.expired / "mount/data"
        data.parent.mkdir()
        os.utime(self.expired, (0, 0))
        self.tool("ssh", f'''exec unshare --user --map-current-user --mount --keep-caps bash -c '
bash -c "$1" && {{ [ ! -e "$FAKE/mounted" ] || [ -e "{data}" ]; }}' _ "$2"''')
        (self.fake / "container").rename(self.fake / "container-real")
        self.tool("container", f'''if [ "$1 $2 $3" = "image delete ak-helper-other:old" ]; then
  mount -t tmpfs tmpfs "{data.parent}" && touch "{data}" "$FAKE/mounted" || exit 1
fi
exec "$FAKE/container-real" "$@"''')
        self.assertEqual(self.prepare("first")[0], 0)
        self.assertTrue((self.fake / "mounted").exists())
        self.assertEqual(self.deleted.read_text(), "ak-helper-other:old\n")

    def restored_during_build(self, path):
        (self.fake / f"has-{fixture.NEW}").unlink()
        (self.fake / "container").rename(self.fake / "container-real")
        self.tool("container", '''[ "$1" != build ] || mv "$FAKE/away" "$FAKE/back"
exec "$FAKE/container-real" "$@"''')
        path.rename(self.fake / "away")
        path.symlink_to(self.fake / "back")
        self.assertEqual(self.prepare("first")[0], 0)
        self.assertEqual(self.deleted.read_text(), f"{fixture.BASE}\nak-helper-other:old\n")

    def test_suite_link_target_restored_during_the_build(self):
        self.restored_during_build(self.root / "busy")

    def test_image_link_target_restored_during_the_build(self):
        self.restored_during_build(self.pin.parent)

    def test_name_link_target_restored_during_the_build(self):
        self.restored_during_build(self.pin)


class Linux(ImagePins, unittest.TestCase):
    engine, delete = "docker", "rm"

    def setUp(self):
        super().setUp()
        self.tool("uname", "echo Linux")
        self.tool("nproc", "echo 8")
        self.tool("uptime", "echo 0 0 0")
        self.tool("docker", '''case "$1 $2" in
  "image ls") echo "$5:old" ;;
  "image rm") shift 2; printf '%s\\n' "$@" >>"$FAKE/deleted" ;;
esac''')

    def test_only_exact_tags_match(self):
        self.pin.write_text(QUALIFIED + "\n")
        self.assertEqual(self.prepare("first")[0], 0)
        self.assertEqual(self.deleted.read_text(), "ak-helper:old\nak-helper-other:old\n")


if __name__ == "__main__":
    unittest.main()
