"""Helper expiry leaves admission and builds free, and keeps uncertain trees in place."""

from concurrent.futures import ThreadPoolExecutor
import fcntl
import os
import time
import unittest

import test_suite_helper as fixture


def age(path):
    os.utime(path, (0, 0))


class Expiry(unittest.TestCase):
    git, prepare = fixture.HelperMac.git, fixture.HelperMac.prepare

    def setUp(self):
        fixture.HelperMac.setUp(self)
        (self.fake / f"has-{fixture.NEW}").touch()
        self.suite = self.root / "stale"
        self.other = self.root / "mirrors/other"

    def tool(self, name, body):
        path = self.fake / name
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)

    def linux(self):
        for name, body in {"uname": "echo Linux", "nproc": "echo 64", "uptime": "echo 0 0 0",
                           "docker": "exit 0"}.items():
            self.tool(name, body)

    def overlap(self):
        self.tool("rm", """
case ${!#} in "$ROOT/stale"|"$MIRRORS/other")
  touch "$FAKE/removing"
  flock "$FAKE/pause" true ;;
esac
exec /bin/rm "$@"
""")
        removing = self.fake / "removing"
        for path, sweep, keylock in ((self.suite, ".sweep.lock", ".expiring-stale.lock"),
                                     (self.other, ".mirrors.lock", "mirrors/other.lock")):
            path.mkdir(parents=True)
            age(path)
            with self.subTest(path=path), ThreadPoolExecutor(2) as pool, \
                    (self.fake / "pause").open("a") as pause:
                fcntl.flock(pause, fcntl.LOCK_EX)
                slow = pool.submit(self.prepare, "slow")
                while not removing.exists() and not slow.done():
                    time.sleep(0.01)
                self.assertTrue(removing.exists())
                for name in ("suites.lock", "build.lock"):
                    with (self.root / name).open("a") as lock:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                for name in (sweep, keylock):
                    with (self.root / name).open() as lock, self.assertRaises(BlockingIOError):
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                late = path.with_name("late")
                late.mkdir()
                age(late)
                fast = pool.submit(self.prepare, "fast")
                self.assertEqual(fast.result(timeout=30)[0], 0)
                self.assertTrue(late.is_dir())
            self.assertEqual(slow.result()[0], 0)
            self.assertFalse(path.exists())
            self.assertFalse((self.root / ".expiring-stale.lock").exists())
            removing.unlink()
            late.rmdir()

    def test_overlap_on_mac(self):
        self.overlap()

    def test_overlap_on_linux(self):
        self.linux()
        self.overlap()

    def test_busy_mirror(self):
        self.other.mkdir(parents=True)
        age(self.other)
        with ThreadPoolExecutor(1) as pool, self.other.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(pool.submit(self.prepare, "now").result(timeout=30)[0], 0)
        self.assertTrue(self.other.is_dir())

    def test_tags_go_under_the_mirror_lock_before_the_mirror(self):
        self.other.mkdir(parents=True)
        age(self.other)
        self.tool("lockf", """
if [ "$4" = "$ROOT/build.lock" ] && [ -d "$MIRRORS/other" ] &&
  ! flock -n "$MIRRORS/other.lock" true; then
  touch "$FAKE/collecting"
  [ ! -e "$FAKE/older" ] || { exec 9>>"$4"; flock 9; }    # an older mac.sh holds it
fi
""" + fixture.MAC_TOOLS["lockf"])
        (self.fake / "older").touch()
        self.assertEqual(self.prepare("busy")[0], 0)
        self.assertEqual((self.fake / "deleted").read_text(), "ak-helper:old\n")
        self.assertTrue(self.other.is_dir())
        (self.fake / "older").unlink()
        self.assertEqual(self.prepare("now")[0], 0)
        self.assertTrue((self.fake / "collecting").exists())
        self.assertEqual((self.fake / "deleted").read_text(),
                         "ak-helper:old\nak-helper-other:old\n")
        self.assertFalse(self.other.exists())

    def test_refreshed_after_listing(self):
        self.pinned()
        self.tool("find", """
if [ "$2 $3" = "-maxdepth 0" ]; then
  case "$1" in
    "$ROOT/stale") lock="$ROOT/suites.lock" ;;
    "$MIRRORS/other") lock="$1.lock" ;;
  esac
  if [ -n "$lock" ] && ! flock -n "$lock" true; then touch "$1"; fi
fi
exec /usr/bin/find "$@"
""")
        self.check_pins("refreshed")
        for path in (self.suite, self.other):
            self.assertGreater(path.stat().st_mtime, 0)

    def pinned(self, pins="ak-helper:old\n"):
        self.assertEqual(self.prepare("stale")[0], 0)
        self.assertEqual(self.prepare("lost", "other")[0], 0)
        self.pins = pins
        (self.suite / "image/name").write_text(pins)
        (self.fake / "deleted").unlink()
        for path in (self.suite, self.other):
            (path / "nested/empty").mkdir(parents=True)
            age(path)

    def check_pins(self, key):
        self.assertEqual(self.prepare(key)[0], 0)
        self.assertEqual((self.suite / "image/name").read_text(), self.pins)
        self.assertFalse((self.fake / "deleted").exists())
        for repo, suite in (("acme", "stale"), ("other", "lost")):
            self.git("-C", str(self.root / "mirrors" / repo), "cat-file", "-e",
                     f"refs/suites/{suite}/tree")

    def test_inaccessible_directories(self):
        self.pinned()
        (self.root / ".expiring-stale.lock").touch()    # a read-only root could not make it
        nested = [p / "nested/empty" for p in (self.suite, self.other)]
        for mode, closed in [(0o555, [self.root, self.other.parent]),
                             *((mode, nested) for mode in (0o555, 0o300, 0o600, 0))]:
            for path in closed:
                path.chmod(mode)
            self.check_pins("lost")
            for path in closed:
                self.assertEqual(path.stat().st_mode & 0o777, mode)
                path.chmod(0o700)

    def test_failed_walk(self):
        self.pinned()
        self.tool("find", """
/usr/bin/find "$@" || exit 1
case "$1 $*" in "$ROOT/stale "*-print0*|"$MIRRORS/other "*-print0*) exit 1 ;; esac
""")
        self.check_pins("partial")

    def test_interrupted_removal_retries_in_place(self):
        self.pinned("ak-helper:old\nak-helper-other:old\n")    # tags go before the mirror
        self.tool("rm", """
case ${!#} in "$ROOT/stale"|"$MIRRORS/other")
  path=${!#}
  touch "$FAKE/stopped-${path##*/}"
  kill -TERM $$ ;;
esac
exec /bin/rm "$@"
""")
        self.check_pins("interrupted")
        for name in ("stale", "other"):
            self.assertTrue((self.fake / f"stopped-{name}").exists())
        (self.fake / "rm").unlink()
        self.assertEqual(self.prepare("retry")[0], 0)
        self.assertFalse(self.suite.exists())
        self.assertFalse(self.other.exists())
        self.assertEqual((self.fake / "deleted").read_text(),
                         "ak-helper:old\nak-helper-other:old\n")

    def test_names_and_exclusions(self):
        for parent in (self.root, self.other.parent):
            (parent / "fresh").mkdir(parents=True)
            for name in ("fresh\nsecond", " leading ", "cut\udcc3"):
                (parent / name).mkdir()
                age(parent / name)
        (self.root / "harness").mkdir()
        age(self.root / "harness")
        age(self.other.parent)
        self.assertEqual(self.prepare("now", known=[])[0], 0)
        self.assertTrue((self.root / "harness").is_dir())
        for parent in (self.root, self.other.parent):
            self.assertTrue((parent / "fresh").is_dir())
            for name in ("fresh\nsecond", " leading ", "cut\udcc3"):
                self.assertFalse((parent / name).exists())

    def mounted(self, mount):
        self.tool("ssh", f"""
exec unshare --user --map-current-user --mount --keep-caps bash -ec '
  root="$FAKE/.agentkit-helper"
  for dir in "$root/top" "$root/deep/sub/mount" "$root/mirrors/other/sub/mount"; do
    mkdir -p "$dir"
    {mount}
    touch "$dir/keep"
  done
  touch -d @0 "$root/top" "$root/deep" "$root/mirrors/other"
  bash -c "$2"
  for path in top deep/sub/mount mirrors/other/sub/mount; do test -f "$root/$path/keep"; done
' _ "$@"
""")
        self.assertEqual(self.prepare("current", known=[]), (0, []))

    def test_volumes(self):
        self.mounted('mount -t tmpfs tmpfs "$dir"')

    def test_bind_mounts(self):
        self.linux()
        (self.fake / "shared").mkdir()
        self.mounted('mount --bind "$FAKE/shared" "$dir"')


if __name__ == "__main__":
    unittest.main()
