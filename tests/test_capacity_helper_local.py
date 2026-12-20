"""Only the helper's own complete store can stand in for history a parcel leaves out."""

import os
import subprocess
import unittest
from unittest.mock import patch

import test_suite_helper as fixture
from agentkit import helper


class HelperLocal(unittest.TestCase):
    git, prepare = fixture.HelperMac.git, fixture.HelperMac.prepare

    def setUp(self):
        fixture.HelperMac.setUp(self)
        (self.fake / f"has-{fixture.NEW}").touch()
        self.mirror = self.root / "mirrors" / "acme"
        self.objects = self.mirror / "objects"
        repo = ("-C", str(self.repo))
        (self.repo / "fixture").write_text("old contents\n")
        self.git(*repo, "add", "fixture")
        self.git(*repo, "commit", "-qm", "add fixture")
        self.git(*repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.base = self.git(*repo, "rev-parse", "HEAD")
        self.assertEqual(self.prepare("first"), (0, []))
        self.assertEqual(helper._known("acme-mac", "acme"), [self.base])
        self.git(*repo, "rm", "fixture")
        self.git(*repo, "commit", "-qm", "remove fixture")

    def refused(self):
        answer = helper._remote("acme-mac", "known", "acme", text=True)
        prepared = self.prepare("second", known=[self.base])
        self.assertEqual((answer.returncode, answer.stdout, prepared),
                         (helper.BROKEN, "", (helper.BROKEN, [self.base])))

    def loose_fixture(self):
        packs = (self.objects / "pack").rename(self.fake / "packs")
        (self.objects / "pack").mkdir()
        for pack in packs.glob("*.pack"):
            with pack.open("rb") as stream:
                subprocess.run(["git", "unpack-objects"], cwd=self.mirror, stdin=stream, check=True)
        blob = self.git("-C", str(self.mirror), "rev-parse", "refs/known/base:fixture")
        return self.objects / blob[:2] / blob[2:]

    def test_hard_link(self):
        (self.fake / "outside").hardlink_to(self.loose_fixture())
        self.refused()

    def test_promisor_pack(self):
        next(self.objects.glob("pack/*.pack")).with_suffix(".promisor").touch()
        self.refused()

    def test_borrowed_fixture(self):
        blob = self.loose_fixture()
        borrowed = self.fake / "borrowed"
        (borrowed / blob.parent.name).mkdir(parents=True)
        blob.rename(borrowed / blob.parent.name / blob.name)
        with patch.dict(os.environ, GIT_ALTERNATE_OBJECT_DIRECTORIES=str(borrowed)):
            self.assertEqual(self.git("-C", str(self.mirror), "show", "refs/known/base:fixture"),
                             "old contents")
            self.refused()

    def test_alternates_file(self):
        (self.objects / "info/alternates").write_text(f"{self.repo / '.git/objects'}\n")
        self.refused()

    def test_object_directory(self):
        # Only the helper inherits the override. The sender still builds its own parcel.
        ssh = self.fake / "ssh"
        ssh.write_text('#!/bin/bash\nexport GIT_OBJECT_DIRECTORY="$FAKE/elsewhere"\n'
                       'exec bash -c "$2"\n')
        self.objects.rename(self.fake / "elsewhere")
        self.objects.mkdir()
        self.refused()

    def test_links(self):
        for path in (self.objects / "pack", self.objects, self.mirror):
            outside = path.rename(self.fake / "outside")
            path.symlink_to(outside)
            with self.subTest(path=path):
                self.refused()
            path.unlink()
            outside.rename(path)

    def mounted(self, mount):
        self.objects.rename(self.fake / "shared")
        self.objects.mkdir()
        (self.fake / "ssh").write_text(f"""#!/bin/bash
exec unshare --user --map-current-user --mount --keep-caps bash -c '
  mirror="$FAKE/.agentkit-helper/mirrors/acme"
  {mount} || exit 1
  bash -c "$2"
  code=$?
  git -C "$mirror" cat-file -e refs/known/base:fixture || exit 1
  exit "$code"
' _ "$@"
""")
        self.refused()
        # Another copy can still prepare, without expiry deleting the mounted objects.
        os.utime(self.mirror, (0, 0))
        self.assertEqual(self.prepare("other", "other", known=[]), (0, []))

    def test_mounted_volume(self):
        self.mounted('mount -t tmpfs -o size=16m tmpfs "$mirror/objects" && '
                     'cp -R "$FAKE/shared/." "$mirror/objects/"')

    def test_bind_mount(self):
        for name, body in {"uname": "echo Linux", "nproc": "echo 8", "uptime": "echo 0 0 0",
                           "docker": "exit 0"}.items():
            tool = self.fake / name
            tool.write_text(f"#!/bin/bash\n{body}\n")
            tool.chmod(0o755)
        self.mounted('mount --bind "$FAKE/shared" "$mirror/objects"')

    def test_shallow(self):
        (self.mirror / "shallow").write_text(self.base + "\n")
        os.utime(self.mirror, (0, 0))
        self.refused()

    def test_partial_clone(self):
        for key, value in (("remote.acme.promisor", "true"), ("extensions.partialClone", "acme"),
                           ("remote.acme.partialCloneFilter", "blob:none")):
            self.git("-C", str(self.mirror), "config", key, value)
            with self.subTest(key=key):
                self.refused()
            self.git("-C", str(self.mirror), "config", "--unset", key)

    def test_failed_inventory(self):
        find = self.fake / "find"
        find.write_text('#!/bin/bash\nexit 1\n')
        find.chmod(0o755)
        self.refused()

    def test_known_holds_off_expiry(self):
        os.utime(self.mirror, (0, 0))
        # Expiry has already found the old copy. Try to take it just as known marks it in use.
        touch = self.fake / "touch"
        touch.write_text('#!/bin/bash\n'
                         'flock -n "$MIRRORS/acme.lock" mv "$MIRRORS/acme" "$FAKE/expired"\n'
                         'exec /usr/bin/touch "$@"\n')
        touch.chmod(0o755)
        known = helper._known("acme-mac", "acme")
        touch.unlink()
        self.assertEqual(known, [self.base])
        self.assertEqual(self.prepare("second", known=known), (0, known))

    def test_collected(self):
        self.git("-C", str(self.mirror), "gc")
        self.assertEqual(self.prepare("second"), (0, [self.base]))
        self.assertEqual(self.git("-C", str(self.mirror), "show", "refs/known/base:fixture"),
                         "old contents")

    def test_prepare_keeps_its_own_old_copy(self):
        os.utime(self.mirror, (0, 0))
        self.assertEqual(self.prepare("second", known=[self.base]), (0, [self.base]))


if __name__ == "__main__":
    unittest.main()
