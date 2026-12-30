"""A list's next command reuses the suite tree a helper prepared, with its history: `keep` marks
both in use, or refuses one an expiry chose or that lacks what a piece reads, and makes neither
anew. Offline: test_suite_helper.py's fake Mac, or Linux, with real trees and Git.
"""

from concurrent.futures import ThreadPoolExecutor
import fcntl
import os
import shlex
import shutil
import subprocess
import time
import unittest
from unittest.mock import patch

import test_suite_helper as fixture
from agentkit import gate, helper

# What a gate piece's parcel holds beside the recipe: its tests' times and those it runs alone.
PINNED = {name: (0o644, text.encode())
          for name, text in gate.pinned("true", "t.sh 1\n", only=["t.sh"])[1].items()}


class KeptThere(unittest.TestCase):
    git, prepare = fixture.HelperMac.git, fixture.HelperMac.prepare

    def setUp(self):
        fixture.HelperMac.setUp(self)
        (self.fake / "uname").write_text('#!/bin/bash\necho "${FAKE_UNAME:-Darwin}"\n')
        (self.fake / f"has-{fixture.NEW}").touch()
        # A historical fixture on origin/main, then a topic two commits past it.
        (self.repo / "fixture").write_text("old contents\n")
        self.git("-C", str(self.repo), "add", "fixture")
        self.git("-C", str(self.repo), "commit", "-q", "-m", "fixture")
        self.git("-C", str(self.repo), "update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("-C", str(self.repo), "rm", "-q", "fixture")
        (self.repo / "t.sh").write_text("false\n")
        self.git("-C", str(self.repo), "add", "t.sh")
        self.git("-C", str(self.repo), "commit", "-q", "-m", "parent")
        (self.repo / "t.sh").write_text("true\n")
        self.git("-C", str(self.repo), "commit", "-q", "-am", "test")
        parcel = helper._parcel
        self.enterContext(patch.object(helper, "_parcel", lambda *args, **kw: parcel(
            *args[:3], {**args[3], **PINNED}, *args[4:], **kw)))
        self.assertEqual(self.prepare("kept")[0], 0)
        (self.fake / "keep").write_text(shlex.join(helper._remote("acme-mac", "keep", "kept", "acme")))

    def keep(self, kind="Darwin"):
        return subprocess.run(["bash", self.fake / "keep"], stderr=subprocess.DEVNULL,
                              env={**os.environ, "FAKE_UNAME": kind}, timeout=30).returncode

    def test_keep_marks_the_tree_and_its_history_in_use(self):
        old = time.time() - 9 * 86400
        for kind in ("Darwin", "Linux"):
            with self.subTest(kind=kind):
                for path in ("kept", "mirrors/acme"):
                    os.utime(self.root / path, (old, old))
                self.assertEqual(self.keep(kind), 0)
                # Another suite's `prepare` expires what is unused, and these were used.
                self.assertEqual(self.prepare(f"other-{kind}", "other")[0], 0)
                self.assertEqual(self.keep(kind), 0)

    def test_keep_refuses_a_tree_or_history_an_expiry_chose_and_makes_neither_anew(self):
        # Another suite's `prepare` has chosen it to expire and is deleting it: `keep`, asked
        # then, refuses at once: the deletion holds no lock `keep` waits for, which ends it 124.
        rm = shutil.which("rm")
        for gone in ("kept", "mirrors/acme"):
            with self.subTest(gone=gone):
                self.assertEqual(self.prepare("kept")[0], 0)
                (self.root / gone / "expiring").touch()
                os.utime(self.root / gone, (time.time() - 9 * 86400,) * 2)
                (self.fake / "rm").write_text(
                    f'#!/bin/bash\nfor arg; do [ ! -e "$arg/expiring" ] ||\n'
                    f'  {{ for k in Darwin Linux; do FAKE_UNAME=$k timeout 30 bash "$FAKE/keep"'
                    f' 2>/dev/null; echo $?; done >"$FAKE/kept"; }}\n'
                    f'done\nexec {rm} "$@"\n')
                (self.fake / "rm").chmod(0o755)
                self.assertEqual(self.prepare(f"other-{gone[:4]}", "other")[0], 0)
                self.assertEqual((self.fake / "kept").read_text(), f"{helper.BROKEN}\n" * 2)
                self.assertEqual((self.keep(), os.path.lexists(self.root / gone)), (helper.BROKEN, False))
                (self.fake / "rm").unlink()

    def test_keep_refuses_a_tree_without_what_a_piece_reads(self):
        # An older ak deletes a tree in place, unlocked, any of its files first, and one may be
        # cut short, heads to the commit alone. What went stays as it was left.
        cuts = {"emptied": lambda data: b"", "halved": lambda data: data[:len(data) // 2],
                "without its base": lambda data: data.split()[0] + b"\n"}
        for part, how in [("image", "gone"), ("heads", "without its base"),
                          *((part, how) for part in ("heads", "piece.sh", "image/name",
                                                     "AK_TIMES", "AK_ONLY", "seal")
                            for how in ("gone", "emptied", "halved"))]:
            with self.subTest(part=part, how=how):
                self.assertEqual(self.prepare("kept")[0], 0)
                path = self.root / "kept" / part
                left = how != "gone" and cuts[how](path.read_bytes())
                if left is False:
                    shutil.rmtree(path) if path.is_dir() else path.unlink()
                else:
                    path.write_bytes(left)
                self.assertEqual((self.keep(), path.read_bytes() if path.is_file()
                                  else path.exists()), (helper.BROKEN, left))
        # Symlinked inputs and FIFOs are refused promptly before reading.
        out = self.fake / "outside-piece.sh"
        for part, make in (("piece.sh", lambda p: (p.rename(out), p.symlink_to(out))),
                           ("AK_TIMES", lambda p: (p.unlink(), os.mkfifo(p)))):
            with self.subTest(part=part, how="special"):
                self.assertEqual(self.prepare("kept")[0], 0)
                make(self.root / "kept" / part)
                self.assertEqual(self.keep("Linux"), helper.BROKEN)
                (self.root / "kept" / part).unlink()

    def test_keep_refuses_a_history_without_the_suite_s_commits(self):
        # An expired history comes back empty, or with another suite's refs alone, whose next
        # collection may drop the tree's commits; or loses any object the commits reach, or
        # any blob on the topic or origin/main is cut short. What went stays as it was left.
        mirror, rev = self.root / "mirrors/acme", lambda spec: self.git(
            "-C", str(self.repo), "rev-parse", spec)

        def gone(path):
            shutil.rmtree(path)
            return path, False

        def replaced(by):
            gone(mirror)
            by()
            return mirror / "refs/suites/kept", False

        def borrow(ref):
            self.assertEqual(self.prepare("donor")[0], 0)
            pin = f"refs/suites/kept/{ref}"
            self.git("-C", str(mirror), "symbolic-ref", pin, f"refs/suites/donor/{ref}")
            return mirror / pin, (mirror / pin).read_bytes()

        def lose(spec, cut=None):
            # Its packs unpacked, one object goes, a commit-graph still naming every commit.
            for pack in (mirror / "objects/pack").glob("*.pack"):
                data = pack.read_bytes()
                for part in pack.parent.glob(f"{pack.stem}.*"):
                    part.unlink()
                subprocess.run(["git", "-C", str(mirror), "unpack-objects", "-q"], input=data,
                               check=True)
            self.git("-C", str(mirror), "commit-graph", "write", "--reachable")
            path = mirror / "objects" / rev(spec)[:2] / rev(spec)[2:]
            left = bool(cut) and cut(path.read_bytes())
            path.unlink()
            if cut:
                path.write_bytes(left)
            return path, left

        half, empty = lambda data: data[:len(data) // 2], lambda _data: b""
        for case, damage in {
                "empty": lambda: replaced(lambda: self.git("init", "-q", "--bare", str(mirror))),
                "another suite's": lambda: replaced(lambda: self.assertEqual(self.prepare("other")[0], 0)),
                **{f"borrowed {r}": lambda r=r: borrow(r) for r in ("tree", "base")},
                "no objects": lambda: gone(mirror / "objects"),
                **{spec: lambda spec=spec: lose(spec) for spec in (
                    "HEAD^{tree}", "HEAD:t.sh", "HEAD~1", "HEAD~1^{tree}", "HEAD~1:t.sh",
                    "origin/main:fixture")},
                **{f"{spec} {how}": lambda s=spec, c=cut: lose(s, c)
                   for spec in ("HEAD:t.sh", "HEAD~1:t.sh", "origin/main:fixture")
                   for how, cut in (("halved", half), ("emptied", empty))}}.items():
            with self.subTest(case):
                shutil.rmtree(mirror, ignore_errors=True)
                self.assertEqual(self.prepare("kept")[0], 0)
                self.assertEqual(self.keep(), 0)
                path, left = damage()
                self.assertEqual((self.keep(), path.read_bytes() if path.is_file()
                                  else path.exists()), (helper.BROKEN, left))

    def test_keep_accepts_a_healthy_collected_history(self):
        mirror = self.root / "mirrors/acme"
        self.git("-C", str(mirror), "gc", "-q", "--prune=now")
        self.assertEqual((self.keep(), self.keep()), (0, 0))
        self.assertEqual(self.git("-C", str(mirror), "show", "refs/suites/kept/base:fixture"),
                         "old contents")

    def test_keep_refuses_inputs_that_vanish_at_renewal(self):
        # An older helper deletes an expired tree unlocked during `touch -c` or `cksum`.
        touch, cksum = shutil.which("touch"), shlex.quote(shutil.which("cksum"))
        pairs = (("kept", "kept"), ("kept", "kept/image"), ("kept", "kept/piece.sh"),
                 ("kept", "kept/heads"), ("mirrors/acme", "mirrors/acme"),
                 ("mirrors/acme", "mirrors/acme/objects"), ("mirrors/acme", "kept/image/name"))
        hooks = [(vanish, "touch", f'for arg; do [ "$arg" != {shlex.quote(str(self.root / hit))} ]'
                  f' || rm -rf {shlex.quote(str(self.root / vanish))}; done\nexec {touch} "$@"')
                 for hit, vanish in pairs] + [
            ("kept/image/name", "cksum", f'{cksum} "$@" || exit\n'
             '[ "$PWD" != "$ROOT/kept" ] || rm -f "$ROOT/kept/image/name"'),
            ("kept/image/name", "cksum",
             f'if [ "$PWD" = "$ROOT/kept" ] && [ -e "$FAKE/once" ]; then\n'
             f'  {cksum} "$1" "$2" "$3" || exit; rm -f image/name; shift 3\n'
             f'elif [ "$PWD" = "$ROOT/kept" ]; then : >"$FAKE/once"; fi\nexec {cksum} "$@"')]
        for vanish, tool, body in hooks:
            with self.subTest(vanish=vanish, tool=tool):
                (self.fake / "once").unlink(missing_ok=True)
                shutil.rmtree(self.root / "mirrors/acme", ignore_errors=True)
                self.assertEqual(self.prepare("kept")[0], 0)
                (self.fake / tool).write_text(f"#!/bin/bash\n{body}\n")
                (self.fake / tool).chmod(0o755)
                self.assertEqual((self.keep(), os.path.lexists(self.root / vanish)),
                                 (helper.BROKEN, False))
                (self.fake / tool).unlink()

    def test_keep_refuses_busy_locks_and_does_not_delay_an_unrelated_prepare(self):
        # A held expiry or mirror lock refuses at once without touching the suite tree; a renewal
        # paused inside mirror verification leaves an unrelated `prepare` free to finish.
        os.utime(self.root / "kept", (0, 0))
        for lock_name in (".expiring-kept.lock", "mirrors/acme.lock"):
            with self.subTest(lock=lock_name), (self.root / lock_name).open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertEqual([self.keep(k) for k in ("Darwin", "Linux")], [helper.BROKEN] * 2)
                if lock_name == ".expiring-kept.lock":
                    self.assertEqual(int((self.root / "kept").stat().st_mtime), 0)
        (self.root / ".expiring-kept.lock").unlink()
        (self.fake / "touch").write_text(
            f'#!/bin/bash\n[ "${{!#}}" != "$MIRRORS/acme" ] || '
            f'{{ : >"$FAKE/in-mirror"; flock "$FAKE/pause" true; }}\nexec {shutil.which("touch")} "$@"\n')
        (self.fake / "touch").chmod(0o755)
        self.addCleanup(lambda: (self.fake / "touch").unlink(missing_ok=True))
        with ThreadPoolExecutor(2) as pool, (self.fake / "pause").open("a") as pause:
            fcntl.flock(pause, fcntl.LOCK_EX)
            renew = pool.submit(self.keep, "Linux")
            while not (self.fake / "in-mirror").exists() and not renew.done():
                time.sleep(0.01)
            self.assertTrue((self.fake / "in-mirror").exists())
            self.assertEqual(pool.submit(self.prepare, "unrelated", "other").result(30)[0], 0)
        self.assertEqual(renew.result(30), 0)

    def test_a_piece_on_a_kept_tree_exits_as_it_ran_not_as_one_lost_before_it(self):
        (self.root / "kept/ak-kept-1-2.lost").write_text(f"{helper.BROKEN}\n")
        run = subprocess.Popen(helper._remote("acme-mac", "run", "kept", "ak-helper:new",
                                              "ak-kept-1-2", 1, 512, "acme"),
                               stdout=subprocess.DEVNULL)
        vm, deadline = self.fake / "vm-ak-kept-1-2", time.monotonic() + 30
        while not vm.exists():
            self.assertLess(time.monotonic(), deadline, "its VM never came up")
            time.sleep(0.1)
        vm.unlink()
        self.assertEqual(run.wait(30), 0)


if __name__ == "__main__":
    unittest.main()
