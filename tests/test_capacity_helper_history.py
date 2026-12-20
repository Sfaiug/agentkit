"""A helper must still have the old fixture when it accepts an incremental parcel."""

import json
import os
import subprocess
import tarfile
import unittest
from unittest.mock import patch

import test_capacity_helper_local as fixture
from agentkit import helper


class HelperHistory(unittest.TestCase):
    setUp = fixture.HelperLocal.setUp
    git, prepare = fixture.HelperLocal.git, fixture.HelperLocal.prepare
    refused = fixture.HelperLocal.refused

    def test_collected(self):
        self.git("-C", str(self.mirror), "gc", "--prune=now")
        self.assertEqual(self.prepare("second"), (0, [self.base]))
        self.assertEqual(self.git("-C", str(self.mirror), "show", "refs/known/base:fixture"),
                         "old contents")

    def traced(self, key):
        """`prepare` under Git's trace: its result, then for each fsck whether it only walked."""
        trace = self.fake / "trace"
        with patch.dict(os.environ, GIT_TRACE2_EVENT=str(trace)):
            prepared = self.prepare(key)
        return prepared, ["--connectivity-only" in event["argv"]
                          for event in map(json.loads, trace.read_text().splitlines())
                          if event["event"] == "start" and "fsck" in event["argv"]]

    def test_unchanged(self):
        self.git("-C", str(self.repo), "checkout", "-q", "--detach", self.base)
        self.assertEqual(self.traced("second"), ((0, None), []))

    def test_incremental(self):
        (self.repo / "next").write_text("next\n")
        self.git("-C", str(self.repo), "add", "next")
        self.git("-C", str(self.repo), "commit", "-qm", "add next")
        self.assertEqual(self.traced("second"), ((0, [self.base]), [True]))

    def deliver(self, tree):
        """`prepare` of a commit on HEAD whose tree is the raw `tree`, one Git never writes."""
        repo = ("-C", str(self.repo))
        tree = subprocess.run(["git", *repo, "hash-object", "-t", "tree", "-w", "--stdin",
                               "--literally"], input=tree, capture_output=True, check=True)
        self.git(*repo, "update-ref", "HEAD", self.git(
            *repo, "commit-tree", tree.stdout.decode().strip(), "-p", "HEAD", "-m", "odd tree"))
        return self.prepare("second")

    def test_invalid_tree(self):
        # two entries of one name: git show and a checkout read different blobs, an fsck error
        blob = bytes.fromhex(self.git("-C", str(self.repo), "rev-parse", f"{self.base}:fixture"))
        prepared = self.deliver(2 * (b"100644 fixture\0" + blob))
        answer = helper._remote("acme-mac", "known", "acme", text=True)
        self.assertEqual((prepared, answer.returncode, answer.stdout),
                         ((helper.BROKEN, [self.base]), helper.BROKEN, ""))

    def test_warned_tree(self):
        # a zero-padded mode, as some old histories hold: git fsck only warns
        tree = bytes.fromhex(self.git("-C", str(self.repo), "rev-parse", f"{self.base}^{{tree}}"))
        self.assertEqual((self.deliver(b"040000 old\0" + tree),
                          [*self.mirror.glob("objects/pack/tmp_*")]), ((0, [self.base]), []))

    def damage(self, size):
        path = fixture.HelperLocal.loose_fixture(self)
        self.assertEqual(helper._known("acme-mac", "acme"), [self.base])
        if size is None:
            path.unlink()
        else:
            path.chmod(0o600)
            os.truncate(path, size)
        self.refused()

    def test_deleted(self):
        self.damage(None)

    def test_empty(self):
        self.damage(0)

    def test_truncated(self):
        self.damage(5)

    def test_unreadable_inventory(self):
        # A checksum tool can produce output even if one of its inputs failed.
        checksum = self.fake / "cksum"
        checksum.write_text('#!/bin/bash\n/usr/bin/cksum "$@"\n[ "$#" = 0 ]\n')
        checksum.chmod(0o755)
        self.refused()

    def test_partial_during_import(self):
        # The store passes the local check on entry but changes as Git pins the new tip.
        hook = self.mirror / "hooks/reference-transaction"
        hook.write_text("#!/bin/bash\ntouch objects/pack/new.promisor\n")
        hook.chmod(0o755)
        self.assertEqual(self.prepare("second"), (helper.BROKEN, [self.base]))

    def test_damaged_bundle(self):
        # Git refuses a bundle of a version it does not know, however whole its pack
        parcel = helper._parcel

        def damaged(cwd, default, known, files, stream):
            parcel(cwd, default, known, files, stream)
            stream.seek(0)
            with tarfile.open(fileobj=stream) as tar:
                stream.seek(tar.getmember("repo.bundle").offset_data)
                stream.write(b"# v9")

        with patch.object(helper, "_parcel", damaged):
            self.assertEqual(self.prepare("second"), (helper.LACKS, [self.base]))
        self.assertEqual(helper._known("acme-mac", "acme"), [self.base])


if __name__ == "__main__":
    unittest.main()
