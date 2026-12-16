"""A suite helper hands back what each piece's box used on the `finish` that clears the suite's tree
there: piece.sh's own lines, from the kills for memory counted before the command's launch to the
piece's end, run under fixture cgroup readings and a fixture /out; mac.sh's `finish` through a fake
ssh that runs it under a HOME of its own; helper.finish counting it in CPU seconds and MiB rounded
up, only for a known shard whose box's limit was the MiB the suite was given. Nothing of it reaches
a piece's output or exit, and the tree goes whatever was there.
"""

import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import helper, machines

LAUNCH = re.search(r"^before=(?s:.*)", (helper.TOOLS / "piece.sh").read_text(), re.M).group(0)
# A box given 6560 MiB, whose piece took 657.7 CPU seconds and 562 MiB at most.
READINGS = {"cpu.stat": "usage_usec 657713178\nuser_usec 600000000\nsystem_usec 57713178\n",
            "memory.peak": "589156352\n", "memory.max": "6878658560\n",
            "memory.events": "oom_kill 0\n"}
LINE, USED = "657713178 589156352 6878658560\n", (657.713178, 562)


class HelperCost(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ak-test-helper-cost-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = self.tmp / ".agentkit-helper"
        # a reply file stands for a helper ak does not know, which says it and exits its code
        ssh, home = self.tmp / "ssh", shlex.quote(str(self.tmp))
        ssh.write_text(f'#!/bin/bash\n[ ! -f {home}/reply ] || {{ cat {home}/reply; exit 1; }}\n'
                       f'exec env HOME={home} bash -c "$2"\n')
        ssh.chmod(0o755)
        replaced = patch.object(machines, "ssh", lambda alias: [str(ssh), alias])
        replaced.start()
        self.addCleanup(replaced.stop)
        self.away = helper.Away("acme-box", "k1", "acme", "img", 2, 2, 6560, 2, "", "main", "")

    def out(self, shard, key="k1", name=None):
        out = self.root / key / f"ak-{name or key}-{shard}.out"
        out.mkdir(parents=True)
        return out

    def piece(self, shard, command="true", **readings):
        """piece.sh's lines ending `command` as piece `shard` of k1, its box's readings READINGS
        but those `readings` replace (None: absent): (exit, stdout, stderr, what /out holds)."""
        out, cgroup = self.out(shard), self.tmp / f"cgroup-{shard}"
        cgroup.mkdir()
        for name, text in {**READINGS, **readings}.items():
            if text is not None:
                (cgroup / name).write_text(text)
        script = re.sub(r"(?<![\w.-])/(out|sys/fs/cgroup)\b",
                        lambda found: str(out if found[1] == "out" else cgroup), LAUNCH)
        proc = subprocess.run(["bash", "-c", f"command={shlex.quote(command)}\n{script}"],
                              env={**os.environ, "OUT": str(out), "CGROUP": str(cgroup)},
                              capture_output=True, text=True, timeout=60)
        return proc.returncode, proc.stdout, proc.stderr, sorted(os.listdir(out))

    def test_a_piece_keeps_its_exit_and_output_beside_the_record_of_its_box(self):
        self.assertEqual(self.piece("1-3", "echo ran"), (0, "ran\n", "", ["cost"]))
        self.assertEqual(self.piece("2-3", "echo red >&2; exit 1"), (1, "", "red\n", ["cost"]))
        oom = 'echo "oom_kill 1" >"$CGROUP/memory.events"'
        self.assertEqual(self.piece("3-3", oom),
                         (254, "", "ak helper: the VM ran out of memory\n", ["cost"]))
        self.assertEqual((self.root / "k1/ak-k1-1-3.out/cost").read_text(), LINE)
        self.assertEqual(helper.finish(self.away), {"1/3": USED, "2/3": USED, "3/3": USED})
        self.assertFalse((self.root / "k1").exists())

    def test_a_box_without_its_own_bounded_readings_counts_nothing(self):
        for shard, readings in {
                "1-7": {"memory.peak": None},                           # a kernel before 5.19
                "2-7": {"memory.max": None, "memory.peak": None},       # the host's own group
                "3-7": {"cpu.stat": None, "memory.peak": None, "memory.max": None},   # no v2
                "4-7": {"cpu.stat": "nr_periods 0\n"}}.items():
            self.assertEqual(self.piece(shard, "echo ran", **readings), (0, "ran\n", "", []))
        for shard, limit in {"5-7": "max\n", "6-7": "4294967296\n", "7-7": "0\n"}.items():
            self.assertEqual(self.piece(shard, "exit 3", **{"memory.max": limit})[0], 3)
        self.assertEqual(helper.finish(self.away), {})
        self.assertFalse((self.root / "k1").exists())

    def test_what_the_command_left_at_the_record_s_place_stays_as_it_was(self):
        elsewhere, folder = self.tmp / "elsewhere", self.tmp / "folder"
        elsewhere.write_text("theirs\n")
        folder.mkdir()
        for shard, command in {"1-5": 'mkfifo "$OUT/cost"', "2-5": 'echo mine >"$OUT/cost"',
                               "3-5": f'ln -s {elsewhere} "$OUT/cost"', "4-5": 'mkdir "$OUT/cost"',
                               "5-5": f'ln -s {folder} "$OUT/cost"'}.items():
            self.assertEqual(self.piece(shard, command)[:3], (0, "", ""))
        self.assertEqual((self.root / "k1/ak-k1-2-5.out/cost").read_text(), "mine\n")
        self.assertEqual(elsewhere.read_text(), "theirs\n")
        self.assertEqual([*folder.iterdir(), *(self.root / "k1/ak-k1-4-5.out/cost").iterdir()], [])
        self.assertEqual(helper.finish(self.away), {})
        self.assertFalse((self.root / "k1").exists())

    def test_finish_says_only_whole_lines_of_digits_from_this_suite_s_own_records(self):
        records = {"1-9": LINE, "3-9": LINE.strip(), "4-9": "657713178 589156352\n",
                   "5-9": LINE * 2, "6-9": "9" * 64, "10-9": LINE, "0-9": LINE,
                   "01-9": LINE, "1-3": "657713178 589156352 4294967296\n",
                   "2-3": "657713178 6878658561 6878658560\n", "3-3": "1 2 max\n",
                   "4-3": "0 589156352 6878658560\n", "5-3": "x\n"}
        for shard, text in records.items():
            (self.out(shard) / "cost").write_text(text)
        (self.root / "k1/ak-k1-5-3.out/cost").chmod(0)
        self.out("2-9")                                   # a peer that left no readings
        os.mkfifo(self.out("1-5") / "cost")
        (self.out("2-5") / "cost").symlink_to(self.root / "k1/ak-k1-1-9.out/cost")
        (self.out("3-5") / "cost").mkdir()
        (self.out("1-2", name="k2") / "cost").write_text(LINE)    # another suite's, in this one
        (self.out("1-2", key="k2") / "cost").write_text(LINE)     # and in its own
        remote, replies = helper._remote, []

        def told(*args, **kwargs):
            replies.append(remote(*args, **kwargs))
            return replies[-1]

        with patch.object(helper, "_remote", told):
            self.assertEqual(helper.finish(self.away), {"1/9": USED})
        line = LINE.strip()
        self.assertEqual(sorted(replies[0].stdout.splitlines()), sorted([
            f"1-9 {line}", "4-9 657713178 589156352", f"10-9 {line}", f"0-9 {line}",
            f"01-9 {line}", "1-3 657713178 589156352 4294967296",
            "2-3 657713178 6878658561 6878658560", "4-3 0 589156352 6878658560"]))
        self.assertFalse((self.root / "k1").exists())
        self.assertTrue((self.root / "k2/ak-k2-1-2.out/cost").exists())

    def test_a_reply_that_failed_names_a_shard_twice_or_is_not_digits_counts_nothing_of_it(self):
        (self.out("2-2") / "cost").write_text(LINE)
        for reply, code, used in ((f"1-2 {LINE}1-2 {LINE}2-2 {LINE}", 0, {"2/2": USED}),
                                  (f"1-2 {LINE}", 1, {}), ("", 255, {}),
                                  (f"１-2 {LINE}1-2 +657713178 589156352 6878658560\n", 0, {})):
            with self.subTest(reply=reply, code=code), patch.object(
                    helper, "_remote", return_value=subprocess.CompletedProcess([], code, reply)):
                self.assertEqual(helper.finish(self.away), used)
        (self.tmp / "reply").write_text(f"1-2 {LINE}")    # a helper that said it and failed
        self.assertEqual(helper.finish(self.away), {})
        (self.tmp / "reply").unlink()
        self.assertTrue((self.root / "k1").exists())
        self.assertEqual(helper.finish(self.away), {"2/2": USED})

    def test_a_turn_s_or_an_empty_suite_s_finish_clears_its_tree_and_counts_nothing(self):
        (self.root / "k1/out").mkdir(parents=True)        # a turn's out dir, not a piece's
        (self.root / "k1/out/cost").write_text(LINE)
        (self.root / "k1/lent").write_text("")
        reply = helper._remote("acme-box", "finish", "k1", text=True)
        self.assertEqual((reply.returncode, reply.stdout), (0, ""))
        self.assertFalse((self.root / "k1").exists())
        self.assertEqual(helper.finish(self.away), {})


if __name__ == "__main__":
    unittest.main()
