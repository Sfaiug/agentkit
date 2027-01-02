"""A piece red on the helper runs its failed tests alone here: failing twice,
it is red; passing, the piece runs whole here, and passing that too, the suite passes with a
flake note naming the helper. One that names none runs whole here. Offline: the fake `ssh` of test_suite_helper, whose piece 2/6 fails there.
"""

import io
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_suite_helper as fixture
from agentkit import gate, helper, worker

# Only piece 2/6 has names, read separately as for an oversized report.
FAKE_SSH = fixture.FAKE_SSH.replace("reports)", '''failed) cat "$here/$8" 2>/dev/null ;;
reports) [[ $7 != *-2-6 ]] &&''')

# The whole piece, or the tests AK_ONLY lists, failing with ACME_RED.
SUITE = ('[ -n "$AK_ONLY" ] || { printf "piece %s\\n" "$AK_SHARD"; exit; }; '
         'printf "listed [%s]\\n" "$(cat "$AK_ONLY")"; '
         '[ -z "$ACME_RED" ] || { cat "$AK_ONLY" >>"$AK_FAILED"; exit 1; }')


class MacFailureRerunsItsFiles(unittest.TestCase):
    turn = fixture.SuiteHelper.turn

    def setUp(self):
        fixture.SuiteHelper.setUp(self)
        (self.fake / "ssh").write_text(FAKE_SSH)
        (self.fake / "code-2").write_text("1")

    def suite(self, named="", flaky=None, **env):
        (self.fake / "failed").write_text(named)
        with patch.dict(os.environ, env):
            code, text, _ = gate.run_suite(SUITE, 30, cwd=self.repo,
                                           activity=self.root / "live.log", output=io.BytesIO(),
                                           log=lambda _line: None, stderr=subprocess.STDOUT,
                                           flaky=flaky)
        return code, text

    def test_what_a_piece_there_names_flaky_is_flaky(self):
        (self.fake / "flaky").write_text("tests/test_b.py\n")
        flaky = []
        self.assertEqual(self.suite(flaky=flaky)[0], 0)
        self.assertIn("tests/test_b.py", flaky)

    def test_its_failed_tests_alone_passing_here_run_it_whole_a_flake_of_the_helper(self):
        boxed, busy = worker.boxed, []

        def once_busy(*args, only=None, **kw):   # its turn goes back; its tests run after
            if only and not busy:
                busy.append(only)
                return gate.SUITE_BUSY, "", False
            return boxed(*args, only=only, **kw)
        for first in (boxed, once_busy):
            with self.subTest(first=first.__name__), patch.object(worker, "boxed", first), \
                    patch.object(gate, "busy_turn", return_value=0):
                code, text = self.suite("tests/test_a.py\n")
                self.assertEqual(code, 0, text)
                self.assertIn("--- AK_SHARD=2/6 ---\n[exit 0]\npiece 2/6\n", text)
                self.assertIn(f"flaky: {SUITE} (AK_SHARD=2/6) failed on the suite helper "
                              "acme-mac, then passed on its re-run", text)
        self.assertEqual(busy, [["tests/test_a.py"]])

    def test_its_failed_tests_failing_here_keep_it_red(self):
        code, text = self.suite("tests/test_a.py\n", ACME_RED="1")
        self.assertEqual(code, 1, text)
        self.assertIn("--- AK_SHARD=2/6 ---\n[exit 1]\n"
                      "its failed tests failed again, run alone\n"
                      "listed [tests/test_a.py]", text)
        self.assertNotIn("flaky:", text)

    def test_a_piece_that_named_no_test_runs_whole_here(self):
        code, text = self.suite()
        self.assertEqual(code, 0, text)
        self.assertIn("--- AK_SHARD=2/6 ---\n[exit 0]\npiece 2/6", text)
        self.assertNotIn("listed", text)

    def test_a_helper_piece_with_only_malformed_failed_bytes_runs_whole_here(self):
        (self.fake / "failed").write_bytes(b"test_\xff.py\n")
        code, text, _ = gate.run_suite(SUITE, 30, cwd=self.repo,
                                       activity=self.root / "live.log", output=io.BytesIO(),
                                       log=lambda _line: None, stderr=subprocess.STDOUT)
        self.assertEqual(code, 0, text)
        self.assertIn("--- AK_SHARD=2/6 ---\n[exit 0]\npiece 2/6", text)
        self.assertNotIn("listed", text)

    def test_an_interrupted_piece_on_the_helper_runs_whole_here(self):
        for stop in ("143", "124"):
            with self.subTest(stop=stop):
                (self.fake / "code-2").write_text(stop)
                code, text = self.suite("tests/test_a.py\n", ACME_RED="1")
                self.assertEqual(code, 0, text)
                self.assertIn("--- AK_SHARD=2/6 ---\n[exit 0]\npiece 2/6", text)
                self.assertNotIn("listed", text)

    def test_an_interrupted_named_retry_does_not_settle_later_helper_reds(self):
        (self.fake / "code-3").write_text("1")
        names = {"2/6": ["tests/test_a.py"], "3/6": ["tests/test_b.py"]}
        original = worker.boxed
        for stop in (143, 124):
            with self.subTest(stop=stop):
                retries = []

                def boxed(*args, only=None, failed=None, **kw):
                    if only:
                        retries.extend(only)
                        failed.extend(only)
                        return (stop if only == names["2/6"] else 1), "", False
                    return original(*args, only=only, failed=failed, **kw)

                with patch.object(helper, "reports", side_effect=lambda _, shard: (
                        b"", "\n".join(names.get(shard, [])).encode(), b"", b"")), \
                        patch.object(worker, "boxed", side_effect=boxed):
                    self.suite()
                self.assertEqual(retries, ["tests/test_a.py", *["tests/test_b.py"] * 2])


class MacHandsBackTheNames(unittest.TestCase):
    setUp, git = fixture.HelperMac.setUp, fixture.HelperMac.git

    def test_separate_reads_cannot_replace_a_lost_piece_with_empty_lists(self):
        away = helper.Away("acme-mac", "key", "acme", "ak-helper:new", 1, 2, 512, 1, "", "", "")
        job = self.root / "key"
        out = job / "ak-key-1-1.out"
        out.mkdir(parents=True)

        def lists():
            return helper.report_names(away, "1/1", ("ran", "failed"))

        self.assertEqual(lists(), {"ran": [], "failed": []})
        (out / "failed").write_text("tax\n")
        self.assertEqual(lists(), {"ran": [], "failed": ["tax"]})
        (out / "ran").write_text("tax\ntax\n")     # a test run twice is no clean run of it
        self.assertEqual(lists(), {"ran": ["tax", "tax"], "failed": ["tax"]})
        lost = {"ran": None, "failed": None}
        saved = out.rename(self.root / "previous")
        self.assertEqual(lists(), lost)
        out.symlink_to(saved, target_is_directory=True)
        self.assertEqual(lists(), lost)
        out.unlink()
        saved.rename(out)
        moved = job.rename(self.root / "moved")
        job.symlink_to(moved, target_is_directory=True)
        self.assertEqual(lists(), lost)

    def test_failed_reads_what_the_piece_named_never_through_a_link(self):
        away = helper.Away("acme-mac", "key", "acme", "ak-helper:new", 1, 2, 512, 1, "", "", "")
        named = self.root / "key" / "ak-key-1-1.out" / "failed"
        named.parent.mkdir(parents=True)
        named.write_text("tests/test_a.py\n\ntests/test_a.py\n")
        self.assertEqual(helper.failed(away, "1/1"), ["tests/test_a.py"])
        named.with_name("flaky").write_text("tests/test_b.py\n")
        self.assertEqual(helper.failed(away, "1/1", "flaky"), ["tests/test_b.py"])
        named.unlink()
        named.symlink_to(self.fake / "sysctl")    # a file of the Mac's own
        self.assertEqual(helper.failed(away, "1/1"), [])

    def test_read_error_cannot_supply_a_test_list(self):
        away = helper.Away("acme-mac", "key", "acme", "ak-helper:new", 1, 2, 512, 1, "", "", "")
        out = self.root / "key" / "ak-key-1-1.out"
        out.mkdir(parents=True)
        real_cat = shutil.which("cat")
        self.assertIsNotNone(real_cat)
        cat = self.fake / "cat"
        cat.write_text(
            "#!/bin/bash\n"
            'case "$1" in\n'
            '  */flaky) exit 1 ;;\n'
            '  */failed) printf "partial\\n"; exit 1 ;;\n'
            f'  *) exec {shlex.quote(real_cat)} "$@" ;;\n'
            "esac\n"
        )
        cat.chmod(0o755)
        (out / "flaky").write_text("tests/test_b.py\n")
        (out / "failed").write_text("tests/test_a.py\n")
        (out / "ran").write_text("tests/test_a.py\n\ntests/test_a.py\n")
        self.assertIsNone(helper.failed(away, "1/1", "flaky"))
        self.assertIsNone(helper.failed(away, "1/1"))
        self.assertEqual(helper.failed(away, "1/1", "ran"), ["tests/test_a.py"] * 2)
        (out / "ran").write_text("")
        self.assertEqual(helper.failed(away, "1/1", "ran"), [])
        self.assertEqual(helper.failed(away, "1/1", "not-there"), [])
        (out / "flaky").unlink()
        (out / "flaky").symlink_to(self.fake / "sysctl")
        self.assertEqual(helper.failed(away, "1/1", "flaky"), [])

    def test_each_piece_starts_with_no_names_and_a_folder_the_vm_writes(self):
        away = helper.Away("acme-mac", "key", "acme", "ak-helper:new", 1, 2, 512, 1, "", "", "")
        for path in ("mirrors/acme", "key/image"):
            (self.root / path).mkdir(parents=True)
        (self.root / "key/image/name").write_text(f"{fixture.NEW}\n")
        named = self.root / "key" / "ak-key-1-1.out" / "failed"
        named.parent.mkdir(parents=True)
        named.write_text("tests/test_a.py\n")    # what an earlier command's piece named
        run = subprocess.Popen(helper._remote("acme-mac", "run", "key", "ak-helper:new",
                                              "ak-key-1-1", 1, 512, "acme"),
                               stdout=subprocess.DEVNULL)
        vm, deadline = self.fake / "vm-ak-key-1-1", time.monotonic() + 30
        while not vm.exists():
            self.assertLess(time.monotonic(), deadline, "the VM never came up")
            time.sleep(0.1)
        vm.unlink()
        self.assertEqual(run.wait(30), 0)
        self.assertEqual(helper.failed(away, "1/1"), [])
        self.assertEqual(named.parent.stat().st_mode & 0o777, 0o777)


if __name__ == "__main__":
    unittest.main()
