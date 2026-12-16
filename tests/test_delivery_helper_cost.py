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
import shutil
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
        ssh.write_text(f'#!/bin/bash\n[ ! -f {home}/reply ] || '
                       f'{{ cat {home}/reply; exit "$(cat {home}/code)"; }}\n'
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

    def piece(self, shard, command="true", programs=(), errexit=False, **readings):
        """piece.sh's lines ending `command` as piece `shard` of k1, in an image whose umask is
        077 and whose SHELLOPTS carry errexit if `errexit`, its box's readings READINGS but those
        `readings` replace (None: absent), `programs` stand-ins by name and body: (exit, stdout,
        stderr, what /out holds)."""
        out, cgroup, bin = self.out(shard), self.tmp / f"cgroup-{shard}", self.tmp / f"bin-{shard}"
        cgroup.mkdir()
        bin.mkdir()
        for name, text in {**READINGS, **readings}.items():
            if text is not None:
                (cgroup / name).write_text(text)
        for name, body in dict(programs).items():
            (bin / name).write_text(f"#!/bin/bash\n{body}\n")
            (bin / name).chmod(0o755)
        script = re.sub(r"(?<![\w.-])/(out|sys/fs/cgroup)\b",
                        lambda found: str(out if found[1] == "out" else cgroup), LAUNCH)
        script = f"umask 077\ncommand={shlex.quote(command)}\n{script}"
        proc = subprocess.run(["bash", "-c", script],
                              env={**os.environ, "OUT": str(out), "CGROUP": str(cgroup),
                                   "PATH": f"{bin}:{os.environ['PATH']}",
                                   **({"SHELLOPTS": "errexit"} if errexit else {})},
                              capture_output=True, text=True, timeout=60)
        return proc.returncode, proc.stdout, proc.stderr, sorted(os.listdir(out))

    def said(self, reply, code=0):
        """What helper.finish counts of a helper ak does not know saying `reply` with `code`."""
        (self.tmp / "reply").write_bytes(reply)
        (self.tmp / "code").write_text(f"{code}\n")
        try:
            return helper.finish(self.away)
        finally:
            (self.tmp / "reply").unlink()

    def test_a_piece_keeps_its_exit_and_output_beside_the_record_of_its_box(self):
        self.assertEqual(self.piece("1-5", "echo ran"), (0, "ran\n", "", ["cost"]))
        self.assertEqual(self.piece("2-5", "echo red >&2; exit 1"), (1, "", "red\n", ["cost"]))
        oom = 'echo "oom_kill 1" >"$CGROUP/memory.events"'
        ran_out = (254, "", "ak helper: the VM ran out of memory\n", ["cost"])
        self.assertEqual(self.piece("3-5", oom), ran_out)
        # the record's own writer killed for memory is no kill of the piece's, nor ends it under
        # errexit; nor does a count killed after the command, which still reads as one
        self.assertEqual(self.piece("4-5", programs={"dd": f"{oom}; kill -KILL $$"},
                                    errexit=True), (0, "", "", []))
        awk = f'[ ! -e "$CGROUP/ended" ] || kill -KILL $$; exec {shutil.which("awk")} "$@"'
        self.assertEqual(self.piece("5-5", 'touch "$CGROUP/ended"', programs={"awk": awk},
                                    errexit=True), ran_out)
        self.assertEqual((self.root / "k1/ak-k1-1-5.out/cost").read_text(), LINE)
        self.assertEqual((self.root / "k1/ak-k1-1-5.out/cost").stat().st_mode & 0o777, 0o644)
        self.assertEqual(helper.finish(self.away),
                         {"1/5": USED, "2/5": USED, "3/5": USED, "5/5": USED})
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
                   "5-9": LINE * 2, "6-9": "9" * 64, "7-9": LINE.replace("7713", "77\0" "13"),
                   "8-9": LINE + "\0" * 4096, "9-9": f"{'9' * 40} 589156352 6878658560\n",
                   "10-9": LINE, "0-9": LINE, "01-9": LINE,
                   "1-3": "657713178 589156352 4294967296\n",
                   "2-3": "657713178 6878662656 6878658560\n",    # a page over, as Linux allows
                   "3-3": "1 2 max\n", "4-3": "0 589156352 6878658560\n", "5-3": "x\n",
                   "1-2 657713178": "589156352 6878658560\n"}
        for shard, text in records.items():
            (self.out(shard) / "cost").write_text(text)
        (self.root / "k1/ak-k1-5-3.out/cost").chmod(0)
        self.out("2-9")                                   # a peer that left no readings
        os.mkfifo(self.out("1-5") / "cost")
        (self.out("2-5") / "cost").symlink_to(self.root / "k1/ak-k1-1-9.out/cost")
        (self.out("3-5") / "cost").mkdir()
        (self.out("1-2", name="k2") / "cost").write_text(LINE)    # another suite's, in this one
        (self.out("1-2", key="k2") / "cost").write_text("1 2 3\n")    # and in its own, linked
        (self.root / "k1/ak-k1-4-5.out").symlink_to(self.root / "k2/ak-k2-1-2.out")
        (self.root / "k1/ak-k1-1-9.out.cost").symlink_to(self.root / "k2/ak-k2-1-2.out")
        remote, replies = helper._remote, []

        def told(*args, **kwargs):
            replies.append(remote(*args, **kwargs))
            return replies[-1]

        with patch.object(helper, "_remote", told):
            self.assertEqual(helper.finish(self.away),
                             {"1/9": USED, "2/3": (657.713178, 6561)})
        line = LINE.strip()
        self.assertEqual(sorted(replies[0].stdout.decode().splitlines()), sorted([
            f"1-9 {line}", "4-9 657713178 589156352", f"10-9 {line}", f"0-9 {line}",
            f"01-9 {line}", f"9-9 {'9' * 40} 589156352 6878658560",
            "1-3 657713178 589156352 4294967296", "2-3 657713178 6878662656 6878658560",
            "4-3 0 589156352 6878658560"]))
        self.assertFalse((self.root / "k1").exists())
        self.assertEqual(os.listdir(self.root / "k2/ak-k2-1-2.out"), ["cost"])
        self.assertEqual((self.root / "k2/ak-k2-1-2.out/cost").read_text(), "1 2 3\n")

    def test_a_reply_that_failed_is_cut_or_names_a_shard_twice_counts_nothing_of_it(self):
        (self.out("2-2") / "cost").write_text(LINE)
        line, peer = LINE.encode(), b"2-2 " + LINE.encode()
        for reply, code, used in (
                (b"1-2 " + line + b"1-2 " + line + peer, 0, {"2/2": USED}),
                (b"1-2 " + line + b"1-2 657713178 589156352\n" + peer, 0, {"2/2": USED}),
                (b"1-2 " + line + peer + b"1-2 " + line.strip(), 0, {"2/2": USED}),
                (b"1-2 " + b"9" * 309 + b" 589156352 6878658560\n" + peer, 0, {"2/2": USED}),
                (b"1-" + b"9" * 5000 + b" " + line + peer, 0, {"2/2": USED}),
                (b"1-2 " + line.strip(), 0, {}),
                (b"1-2 " + line.strip() + b"\v" + peer.strip() + b"\r\n", 0, {}),
                ("１-2 ".encode() + line + b"1-2 +657713178 589156352 6878658560\n", 0, {}),
                (b"1-2 " + line, 1, {}), (peer, 255, {})):
            with self.subTest(reply=reply[:40], code=code):
                self.assertEqual(self.said(reply, code), used)
        self.assertEqual(helper.finish(self.away), {"2/2": USED})    # the tree was still there
        self.assertFalse((self.root / "k1").exists())

    def test_a_record_that_turns_into_a_pipe_once_checked_is_skipped_and_the_tree_goes(self):
        (self.out("1-2") / "cost").write_text(LINE)
        # a piece still ending swaps it for a pipe between the checks and the move
        (self.tmp / "mv").write_text(
            f'#!/bin/bash\nrm "$1" && mkfifo "$1" && exec {shutil.which("mv")} "$@"\n')
        (self.tmp / "mv").chmod(0o755)
        with patch.dict(os.environ, {"PATH": f"{self.tmp}:{os.environ['PATH']}"}):
            self.assertEqual(helper.finish(self.away), {})
        self.assertFalse((self.root / "k1").exists())

    def test_a_turn_s_an_empty_or_a_linked_suite_s_finish_clears_as_before_counting_nothing(self):
        (self.root / "k1/out").mkdir(parents=True)        # a turn's out dir, not a piece's
        (self.root / "k1/out/cost").write_text(LINE)
        (self.root / "k1/lent").write_text("")
        reply = helper._remote("acme-box", "finish", "k1", timeout=30)
        self.assertEqual((reply.returncode, reply.stdout), (0, b""))
        self.assertFalse((self.root / "k1").exists())
        self.assertEqual(helper.finish(self.away), {})
        (self.out("2-2", key="k2", name="k1") / "cost").write_text(LINE)
        (self.root / "k2/lent").write_bytes(b"fixture\0")
        (self.root / "k1").symlink_to(self.root / "k2")
        self.assertEqual(helper.finish(self.away), {})
        self.assertEqual(sorted(os.listdir(self.root)), ["k2", "lent.lock"])
        self.assertEqual((self.root / "k2/lent").read_bytes(), b"fixture\0")
        # a tree that would not go says so, and nothing it held
        (self.out("1-1") / "cost").write_text(LINE)
        (self.tmp / "rm").write_text(
            f'#!/bin/bash\n[ "$1" != -rf ] || exit 23\nexec {shutil.which("rm")} "$@"\n')
        (self.tmp / "rm").chmod(0o755)
        with patch.dict(os.environ, {"PATH": f"{self.tmp}:{os.environ['PATH']}"}):
            reply = helper._remote("acme-box", "finish", "k1", timeout=30)
        self.assertEqual((reply.returncode, reply.stdout), (23, b""))
        self.assertTrue((self.root / "k1").exists())


if __name__ == "__main__":
    unittest.main()
