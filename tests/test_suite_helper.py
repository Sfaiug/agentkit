"""A sharded suite runs its pieces on the suite helper when it has room; what the helper loses
or fails runs again here, and decides. Offline: a fake `ssh` plays the helper, fake Mac tools.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack
import errno
import fcntl
import io
import json
import os
import shutil
from pathlib import Path
import random
import re
import resource
import select
import shlex
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.clock import Clock
from fixtures.sandbox import account_home
from test_capacity_reserve_before_slots import descriptors
from agentkit import (config, delivery_latency, gate, gitcall, helper, history, land, machine_turn,
                      machines, piece_activity, prompts, record, suite_times,
                      verification_delta, verification_worker, worker)

SUITE = 'printf "piece %s\\n" "${AK_SHARD:-all}"'
NEW = f"ak-helper:new-{os.getuid()}-{os.getgid()}"    # the Mac's name for ak's ak-helper:new
BASE_NAME = "python:3.11-slim-trixie"
BASE = f"docker.io/library/{BASE_NAME}"

# The helper: room for three pieces; a piece says it ran there, or exits as its `code-K` says.
FAKE_SSH = r"""#!/bin/bash
here=$(dirname "$0")
eval "set -- $2"
echo "$5" >>"$here/calls"
case $5 in
probe) printf 'cpus 6\nload 0\nroom_mb 524288\n' ;;
prepare) echo "$7" >>"$here/images"; cat >"$here/parcel.tar" ;;
reports) printf '\0\0\0\0' ;;
run) echo "$9 ${10} ${12}" >>"$here/sizes"
  [ -e "$here/code-${12%/*}" ] && { echo "acme broke ${12}"; exit "$(cat "$here/code-${12%/*}")"; }
  echo "helper ran ${12}"; AK_SHARD=${12} exec bash -c "${16}" ;;
esac
"""

# The Mac's own tools, for tools/helper/mac.sh run here: on its charger for the first
# $FAKE_AC_CALLS readings; a build takes half a second, and each `container builder` verb, kept in
# $FAKE/builder, breaks any build still running; an image deleted leaves the listing; a VM comes
# up a second after `container run`, or only after a stop while
# $FAKE/stalls, and runs until stopped,
# listed beside the owner's own VM and an ended one, holding half the memory it was given.
# Linux's `flock` takes `lockf`'s place.
MAC_TOOLS = {
    "uname": "echo Darwin",
    "pmset": 'n=$(( $(cat "$FAKE/readings" 2>/dev/null || echo 0) + 1 )); echo $n >"$FAKE/readings"\n'
             '[ $n -le "$FAKE_AC_CALLS" ] && echo "Now drawing from \'AC Power\'" ||'
             ' echo "Now drawing from \'Battery Power\'"',
    "sysctl": 'case "$2" in hw.ncpu) echo 10;; vm.loadavg) echo "{ 1.00 2.50 3.00 }";;'
              ' hw.memsize) echo 17179869184;; esac',
    "memory_pressure": 'echo "System-wide memory free percentage: 50%"',
    "caffeinate": 'shift; exec "$@"',
    "sleep": f'[ "$1" = 60 ] && exit 0; exec {shutil.which("sleep")} "$@"',
    "container": 'vms() { { echo "acme-db 4096 running"; echo "ak-ended 4096 stopped"\n'
                 '  for vm in "$FAKE"/vm-*; do mb=$(cat "$vm" 2>/dev/null) && echo "${vm##*/vm-} $mb running"\n'
                 '  done; } | jq -R -s \'split("\\n")[:-1] | map(split(" ")\'\\\n'
                 '\' | {id: .[0], mb: (.[1] | tonumber), state: .[2]})\'; }\n'
                 'case "$1 $2" in "system "*) [ ! -e "$FAKE/system-broken" ];;\n'
                 '"builder "*) echo "$2" >>"$FAKE/builder"; rm -f "$FAKE"/building-*;;\n'
                 '"image inspect") [ -e "$FAKE/has-${3##*/}" ];;\n'
                 f'"build "*) touch "$FAKE/has-{BASE_NAME}" "$FAKE/building-$5"; sleep 0.5\n'
                 '  rm "$FAKE/building-$5" && [ ! -e "$FAKE/broken" ] && touch "$FAKE/has-$5";;\n'
                 '"image ls") { printf "NAME TAG DIGEST\\nak-helper old 2\\n'
                 'acme-local unpublished 3\\nak-helper-other old 4\\n"\n'
                 '  ls "$FAKE" | sed -n "s/^has-\\(.*\\):\\(.*\\)/\\1 \\2 5/p"; } |\n'
                 '  awk -v gone="$(cat "$FAKE/deleted" 2>/dev/null)" \'BEGIN {split(gone, names, "\\n")\n'
                 '    for (i in names) out[names[i]]} !(($1 ":" $2) in out)\';;\n'
                 '"image delete") echo "$3" >>"$FAKE/deleted"; rm -f "$FAKE/has-${3##*/}";;\n'
                 '"ls --all") [ ! -e "$FAKE/ls-broken" ] || exit 1; echo "ID IMAGE OS"\n'
                 '  cat "$FAKE/listed" 2>/dev/null; :;;\n'
                 '"list --all") vms | jq \'map({configuration: {id, resources:\'\\\n'
                 '\' {memoryInBytes: (.mb * 1048576)}}, status: {state}})\';;\n'
                 '"stats --no-stream") vms | jq \'map(select(.state == "running")\'\\\n'
                 '\' | {id, memoryUsageBytes: (.mb * 524288)})\';;\n'
                 '"run "*) while [ "$1" != --name ]; do [ "$1" != --memory ] || mb=${2%m}; shift; done\n'
                 '  sleep 1; while [ -e "$FAKE/stalls" ]; do sleep 0.1; done\n'
                 '  echo "$mb" >"$FAKE/.vm-$2"; mv "$FAKE/.vm-$2" "$FAKE/vm-$2"\n'
                 '  while [ -e "$FAKE/vm-$2" ]; do sleep 0.1; done;;\n'
                 '"stop "*) rm -f "$FAKE/stalls"; rm "$FAKE/vm-$2";; esac',
    "ssh": 'umask 077; exec bash -c "$2"',    # the strictest umask a Mac's shell may have
    "lockf": '[ "$1" != -k ] || shift; [ "$1 $2" != "-t 0" ] || { shift 2; set -- -n "$@"; }; '
             'exec flock "$@"',
}
# What tools/helper/linux.sh asks instead, once `uname` says Linux: ten idle CPUs, and docker.
LINUX_TOOLS = {
    "uname": "echo Linux",
    "nproc": "echo 10",
    "uptime": 'echo "load average: 0.00, 0.00, 0.00"',
    "docker": 'case "$1 $2" in "image inspect") [ -e "$FAKE/has-$3" ];;\n'
              '"build -q") touch "$FAKE/has-$4";; "image rm") echo "$3" >>"$FAKE/deleted";; esac',
}


class SuiteHelper(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-suite-helper-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(account_home(self.root))
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AK_CGROUP_FILE": str(self.root / "none"),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        config.ensure_dirs()
        self.stack.enter_context(patch.object(worker, "kill_marked"))
        self.stack.enter_context(patch.object(worker, "ACTIVITY_POLL", 0.01))
        self.repo = self.root / "repo"
        self.git = git = ["git", "-C", str(self.repo), "-c", "user.name=acme",
                          "-c", "user.email=a@acme.test"]
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        (self.repo / helper.RECIPE).parent.mkdir(parents=True)
        (self.repo / helper.RECIPE).write_text("FROM acme/base\n")
        subprocess.run([*git, "add", helper.RECIPE], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "start"], check=True)
        subprocess.run([*git, "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
        subprocess.run([*git, "remote", "set-head", "origin", "main"], check=True)
        self.fake = self.root / "fake"
        self.fake.mkdir()
        (self.fake / "ssh").write_text(FAKE_SSH)
        (self.fake / "ssh").chmod(0o755)
        self.stack.enter_context(patch.object(machines, "ssh",
                                              lambda name: [str(self.fake / "ssh"), name]))
        self.turns, self.waited = [], 0.0
        clock = Clock(time.sleep)
        clock.monotonic = lambda: time.monotonic() + self.waited
        self.stack.enter_context(patch.object(gate, "time", clock))
        self.stack.enter_context(patch.object(gate, "_acquire_gate_turn", side_effect=self.turn))
        (config.HOME / config.CONFIG_NAME).write_text('suite_helper = "acme-mac"\n')
        # A question a suite left the helper ends before the checkout it reads goes.
        self.addCleanup(lambda: [thread.join() for thread in threading.enumerate()
                                 if thread.name == gate.ASKING])

    def turn(self, *args, wait=True, **_kw):
        # None is free at once, and one waited for comes after longer than the suite's ceiling,
        # which no wait is charged to.
        if wait:
            self.turns.append(args)
            self.waited += 60

    def check(self, codes, suite=SUITE, **kwargs):
        for path in [*self.fake.glob("code-*"), self.fake / "calls"]:
            path.unlink(missing_ok=True)
        for piece, code in codes.items():
            (self.fake / f"code-{piece}").write_text(str(code))
        self.turns.clear()
        self.logs = logs = []
        code, text, _ = gate.run_suite(suite, 30, cwd=self.repo, activity=self.root / "live.log",
                                       output=io.BytesIO(), log=logs.append,
                                       stderr=subprocess.STDOUT, **kwargs)
        self.assertEqual(code, 0, text)
        return text, [line for line in logs if "WARN" in line]

    def test_pieces_run_on_the_helper_and_take_no_turn_here(self):
        text, warned = self.check({})
        for shard in (f"{k}/6" for k in range(1, 7)):    # its three VMs take six pieces
            self.assertIn(f"--- AK_SHARD={shard} ---\n[exit 0]\nhelper ran {shard}\npiece {shard}",
                          text)
        self.assertEqual((self.turns, warned), ([], []))
        verbs = (self.fake / "calls").read_text().split()
        self.assertEqual((verbs[:3], verbs.count("run"), verbs[-1]),
                         (["probe", "known", "prepare"], 6, "finish"))
        with tarfile.open(self.fake / "parcel.tar") as tar:
            tar.extractall(self.fake / "parcel")
        heads = subprocess.run(["git", "bundle", "list-heads", "parcel/repo.bundle"], cwd=self.fake,
                               capture_output=True, text=True).stdout.split()
        self.assertEqual(heads[1::2], ["HEAD", "refs/remotes/origin/main"])

    def test_a_plain_prefix_does_not_prepare_a_later_suite_early(self):
        prefix, log = "echo prefix", self.root / "live.log"
        calls, boxed, home = self.fake / "calls", worker.boxed, gate._acquire_gate_turn
        state = {"repo": str(self.repo), "base": "main",
                 "waiting_on": {"joined": 1, "line": ".merge-acme"}}
        commands = [prefix, SUITE]
        gate.write_suite_cost(gate.suite_cost(SUITE, self.repo, None)[0], {"cpus": 4})

        def plain(*args, **kwargs):
            result = boxed(*args, **kwargs)
            self.assertEqual(calls.read_text(), "")
            return (worker.TIMEOUT, "", True) if stopped else result

        for landing, stopped in ((False, False), (False, True), (True, False), (True, True)):
            with self.subTest(landing=landing, stopped=stopped), \
                    patch.object(worker, "boxed", plain):
                calls.write_text("")
                self.turns.clear()
                home.reset_mock()
                if landing:
                    ok, text, _ = land._check(self.root, state, self.repo, commands, log,
                                              lambda _: None, suite=SUITE)
                else:
                    ok, text = gate.run_done_when(commands, self.repo, log, set(), limit=30,
                                                  heavy=True)
                self.assertEqual(ok, not stopped, text)
                self.assertIn("\nprefix\n", text)
                self.assertEqual([turn[3] for turn in self.turns], [prefix])
                self.assertEqual([call.args[3] for call in home.call_args_list],
                                 [prefix] if stopped else commands)
                verbs = calls.read_text().split()
                if stopped:
                    self.assertEqual(verbs, [])
                    continue
                self.assertEqual([v for v in verbs if v in ("prepare", "run", "finish")],
                                 ["prepare", "run", "run", "finish"])
                for shard in ("1/2", "2/2"):
                    self.assertIn(f"helper ran {shard}\npiece {shard}", text)

    def test_commands_sharing_a_tree_size_their_own_vms_and_split(self):
        sizes = self.fake / "sizes"
        commands = [f"{SUITE} # {i}" for i in range(4)]

        def price():
            for command, (cpu, mem) in zip(commands, [(1, 500), (4, 1600), (7, 500), (1, 500)]):
                gate.write_suite_cost(gate.suite_cost(command, self.repo, None)[0],
                                      {"cpus": cpu, "mem_mb": mem})

        def run():
            launches = []
            for command in commands:
                sizes.write_text("")
                self.check({}, command)
                launches.append((len(self.turns), sorted(sizes.read_text().splitlines())))
            return launches

        small = (0, [f"2 1000 {i}/6" for i in range(1, 7)])
        expected = [small, (0, ["6 3200 1/2", "6 3200 2/2"]), (1, []), small]
        price()
        self.assertEqual(run(), expected)
        price()
        with gate.gate_turn(None, self.root / "live.log", None, commands[0], self.repo):
            self.assertEqual(run(), expected)
        self.assertEqual(len((self.fake / "images").read_text().splitlines()), 4)

    def test_what_the_helper_loses_or_fails_runs_here_on_a_turn(self):
        for codes, warn in (({2: helper.LOST}, []), ({2: helper.FULL}, []),
                            ({2: 1}, ["WARN AK_SHARD=2/6"])):
            with self.subTest(codes=codes):
                attempts = []
                text, warned = self.check(codes, split_attempts=attempts)
                passed = [(f"{i}/6", False, set()) for i in range(1, 7)]
                self.assertCountEqual(attempts, passed if codes[2] == helper.FULL else passed + [None])
                self.assertIn("--- AK_SHARD=2/6 ---\n[exit 0]\npiece 2/6", text)
                self.assertIn("helper ran 1/6", text)
                self.assertNotIn("acme broke", text)
                self.assertEqual(len(self.turns), 1)
                self.assertEqual([line[:17] for line in warned], warn)

    def test_helper_reports_can_disqualify_an_attempt_without_changing_the_result(self):
        def reports(away, shard):
            return {"1/6": (b"a", b"a", b"", b""),   # exited zero: red, and again here
                    "2/6": None,                       # unreadable flakes
                    "3/6": (b"b", b"", b"", b""),     # busy after running b
                    "5/6": (b"c", b"", b"c", b"")}.get(shard, (b"",) * 4)

        def failed(away, shard, named="failed"):
            return None if named == "flaky" else []

        attempts, flakes = [], []
        with patch.object(helper, "reports", reports), patch.object(helper, "failed", failed):
            self.check({3: gate.SUITE_BUSY, 4: gate.SUITE_BUSY}, split_attempts=attempts, flaky=flakes)
        self.assertEqual(flakes, ["c"])
        self.assertCountEqual(attempts, [None] * 3 + [("1/6", False, {"a"}), ("1/6", False, set())]
                              + [(f"{i}/6", False, set()) for i in range(3, 7)])

    def test_failed_tests_a_piece_named_there_make_its_exit_zero_red_and_drop_its_times(self):
        run_dir = config.RUNS / "acme"
        run_dir.mkdir()
        history.start_run(run_dir.name, repo=self.repo)
        for test in ("t_tax", "t_price"):
            (self.repo / test).touch()
        passes = ('if [ "$AK_SHARD" = 1/6 ] && [ -z "$AK_FAILED" ]; then echo "PASS  t_tax (3s)"; fi; '
                  'if [ "$AK_SHARD" = 2/6 ]; then echo "PASS  t_price (150s)"; fi; '
                  '[ -z "$AK_ONLY" ] || cp "$AK_ONLY" "$AK_RAN"')
        fails = passes + '; [ -z "$AK_FAILED" ] || echo t_tax >"$AK_FAILED"'
        quits = passes + '; [ "$AK_SHARD" != 1/6 ] || [ -n "$AK_FAILED" ]'    # nonzero there alone
        named = (b"t_tax", b"t_tax", b"", b"")
        red, gone = [("acme-mac", 1)], [("acme-mac", helper.LOST)]
        for name, suite, report, rows, flakes in (
                ("passes again here", passes, named, red + [("here", 0)] * 2, ["t_tax"]),
                ("fails again here", fails, named, red + [("here", 1)] * 2, []),
                ("unread, passes here", passes, None, gone + [("here", 0)], []),
                ("unread, fails here", fails, None, gone + [("here", 1)] * 3, []),
                ("nonzero there", quits, named, red + [("here", 0)] * 2, ["t_tax"]),
                ("nonzero there, unread", quits, None, red + [("here", 0)], [])):
            with self.subTest(name):
                raw, flaky, asked, timings = [], [], [], {}

                def reports(_away, shard):
                    asked.append(shard)
                    return report if shard == "1/6" else (b"",) * 4

                with patch.object(helper, "reports", reports), patch.object(
                        helper, "failed", return_value=None) as separate:
                    ok, text = gate.run_done_when(
                        [suite], self.repo, run_dir / "live.log", None, exits=raw, flaky=flaky,
                        timings=timings, blamed=True, split_attempts=[],
                        checked=(run_dir, name, "landing", "a" * 40))
                self.assertEqual((ok, flaky), (suite != fails, flakes), text)
                self.assertCountEqual(
                    raw, [[0]] * 5 + [[int(suite == quits)] + [0] * (len(rows) - 1)])
                self.assertEqual(timings, {suite: ({"t_price": 150}, 6)} if ok else {})
                self.assertEqual(suite_times.read(suite_times.handed(self.repo)), {"t_price": 150})
                self.assertCountEqual(asked, [f"{index}/6" for index in range(1, 7)])
                self.assertEqual(separate.call_count, 4 if report is None else 0)
                with closing(history._connect(readonly=True)) as db:
                    self.assertEqual([
                        (place if place == "acme-mac" else "here", exit_) for place, exit_ in db.execute(
                            "SELECT place, exit FROM checks WHERE round=? AND command LIKE "
                            "'AK_SHARD=1/6 %' ORDER BY rowid", (name,))], rows)

    def test_the_log_says_which_pieces_the_helper_lost_or_that_every_piece_passed_there(self):
        passed, lost = ("every piece passed on the suite helper acme-mac",
                        "the suite helper acme-mac lost AK_SHARD=2/6; it runs again on the "
                        "first machine with room, this one included")
        for codes, said in (({}, [passed]), ({2: helper.LOST}, [lost]), ({2: 1}, []),
                            ({2: helper.SHORT}, [])):
            with self.subTest(codes=codes):
                self.check(codes)
                self.assertEqual([line for line in self.logs if line in (passed, lost)], said)

    def test_a_piece_failed_there_keeps_what_it_printed_there(self):
        warned = self.check({2: 1})[1]
        kept = re.fullmatch(r"WARN AK_SHARD=2/6 failed on the suite helper; "
                            r"what it printed there: (.+)", warned[0])
        self.assertEqual(Path(kept[1]).read_text(), "acme broke 2/6\n")

    def test_a_vm_that_ran_out_of_memory_runs_its_piece_here_and_the_next_vms_are_larger(self):
        text, warned = self.check({2: helper.SHORT})
        self.assertIn("--- AK_SHARD=2/6 ---\n[exit 0]\npiece 2/6", text)
        self.assertEqual((len(self.turns), warned), (1, []))
        # each VM had twice a piece's 410 MiB; the next ones each get twice as much
        self.assertEqual([path.read_text() for path in config.STATE.glob("helper-memory-*")],
                         ["1640\n"])
        self.check({})
        self.assertIn("suite on acme-mac: 3 pieces, 2 CPUs and 1640 MiB each", self.logs)

    def test_a_selected_helper_piece_that_runs_short_prices_the_next_one(self):
        sizes, calls = self.fake / "sizes", self.fake / "calls"
        code_file = self.fake / "code-1"
        repo = gitcall.repository_id(self.repo)
        floor = config.STATE / f"helper-memory-{repo}"
        empty = {"ran": [], "failed": [], "absent": []}

        def select(cwd=self.repo, command="true", *, code=None, here=False, before_run=None):
            for path in (sizes, calls, code_file):
                path.unlink(missing_ok=True)
            if code is not None:
                code_file.write_text(str(code))
            with gate.selected_piece(cwd, command, ["tests/test_acme.py"], "", (1, 109),
                                     here=here) as (alias, _why, run):
                if before_run:
                    before_run()
                outcome = run(30, {}, cwd=str(cwd), activity=self.root / "live.log",
                              output=io.BytesIO(), stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL)
            sent = sizes.read_text().splitlines() if sizes.exists() else []
            verbs = calls.read_text().split() if calls.exists() else []
            return alias, outcome, sent, verbs

        # First 218 MiB VM runs short -> next fresh offer gets 436 MiB, which if short raises to 872.
        alias, outcome, sent, verbs = select(code=helper.SHORT)
        self.assertEqual((alias, outcome, sent, verbs[-1]),
                         ("acme-mac", (helper.SHORT, False, empty), ["2 218 1/1"], "finish"))
        self.assertEqual(floor.read_text(), "436\n")
        alias, outcome, sent, verbs = select(code=helper.SHORT)
        self.assertEqual((alias, outcome, sent, verbs[-1]),
                         ("acme-mac", (helper.SHORT, False, empty), ["2 436 1/1"], "finish"))
        self.assertEqual(floor.read_text(), "872\n")

        # Cross-machine and ordinary sharded suites share the same per-repository floor.
        (config.HOME / config.CONFIG_NAME).write_text('suite_helper = "acme-box"\n')
        alias, outcome, sent, verbs = select()
        self.assertEqual((alias, outcome, sent, verbs[-1]),
                         ("acme-box", (0, False, empty), ["2 872 1/1"], "finish"))
        (config.HOME / config.CONFIG_NAME).write_text('suite_helper = "acme-mac"\n')
        self.check({})
        self.assertIn("suite on acme-mac: 3 pieces, 2 CPUs and 872 MiB each", self.logs)

        # Another repository stays independent.
        other = self.root / "other"
        git = ["git", "-C", str(other), "-c", "user.name=acme", "-c", "user.email=a@acme.test"]
        subprocess.run(["git", "init", "-q", "-b", "main", str(other)], check=True)
        (other / helper.RECIPE).parent.mkdir(parents=True)
        (other / helper.RECIPE).write_text("FROM acme/base\n")
        subprocess.run([*git, "add", helper.RECIPE], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "start"], check=True)
        subprocess.run([*git, "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
        subprocess.run([*git, "remote", "set-head", "origin", "main"], check=True)
        self.assertEqual(select(other)[2], ["2 218 1/1"])
        self.assertEqual(helper._least(gitcall.repository_id(other)), 0)

        # Expiry returns to 218 MiB; a smaller VM running short never lowers a larger floor.
        os.utime(floor, (0, 0))
        self.assertEqual(select()[2], ["2 218 1/1"])
        floor.unlink(missing_ok=True)
        self.assertEqual(select(code=helper.SHORT,
                                before_run=lambda: floor.write_text("2000\n"))[2], ["2 218 1/1"])
        self.assertEqual(floor.read_text(), "2000\n")

        # False positives never raise the floor: ordinary failure, lost, full, killed, local.
        for label, want_code, how in (
                ("fail", 1, {"code": 1}), ("lost", helper.LOST, {"code": helper.LOST}),
                ("full", helper.FULL, {"code": helper.FULL}),
                ("local", helper.SHORT, {"here": True, "command": f"exit {helper.SHORT}"})):
            with self.subTest(case=label):
                floor.unlink(missing_ok=True)
                _, outcome, _, _ = select(**how)
                self.assertEqual((outcome[:2], floor.exists()), ((want_code, False), False))
        floor.unlink(missing_ok=True)
        with patch.object(worker, "limited", return_value=(helper.SHORT, "", True)):
            _, outcome, _, verbs = select()
        self.assertEqual((outcome, verbs[-1], floor.exists()),
                         ((helper.SHORT, True, empty), "finish", False))

        # Saving the hint failing with an I/O error still returns the original result and cleans up.
        with patch.object(helper, "short", side_effect=OSError("disk full")):
            alias, outcome, sent, verbs = select(code=helper.SHORT)
        self.assertEqual((alias, outcome, sent, verbs[-1], floor.exists()),
                         ("acme-mac", (helper.SHORT, False, empty), ["2 218 1/1"], "finish", False))

    def test_a_prepared_suite_uses_the_larger_floor_on_its_next_piece(self):
        limited, sizes, images = worker.limited, self.fake / "sizes", self.fake / "images"
        floor = config.STATE / f"helper-memory-{gitcall.repository_id(self.repo)}"

        def run(*args, env, **kwargs):
            result = limited(*args, env=env, **kwargs)
            if env["AK_SHARD"] == "1/2":
                helper.short(away)    # a sibling ran out after the first piece
                if expired:
                    os.utime(floor, (0, 0))
            return result

        for code, expired, second, least in (
                (helper.SHORT, False, 1640, 3280), (helper.FULL, False, 1640, 1640),
                (0, False, 1640, 1640), (0, True, 820, 0)):
            with self.subTest(code=code, expired=expired):
                floor.unlink(missing_ok=True)
                sizes.write_text("")
                images.write_text("")
                gate.write_suite_cost(gate.suite_cost(SUITE, self.repo, None)[0], {"cpus": 6})
                with patch.object(worker, "limited", run), \
                        patch.object(helper, "finish", wraps=helper.finish) as finish, \
                        gate.gate_turn(None, self.root / "live.log", None, SUITE, self.repo):
                    away = gate._GATE_HELD.away
                    text, warned = self.check({2: code} if code else {})
                self.assertEqual(sizes.read_text().splitlines(), ["6 820 1/2", f"6 {second} 2/2"])
                self.assertEqual(helper._least(away.repo), least)
                self.assertEqual(images.read_text().splitlines(), [away.image])
                limits = {"1/2": 820}
                if code != helper.FULL:
                    limits["2/2"] = second
                finish.assert_called_once_with(away, limits=limits)
                self.assertEqual(warned, [])
                if code:
                    self.assertEqual(len(self.turns), 1)
                    self.assertIn("--- AK_SHARD=2/2 ---\n[exit 0]\npiece 2/2", text)
                else:
                    self.assertIn("helper ran 2/2", text)
                if code == helper.SHORT:
                    self.assertIn("the suite helper's VMs of 1640 MiB ran out of memory: "
                                  "its next VMs get 3280 MiB", self.logs)

    def test_a_day_after_a_vm_ran_out_of_memory_the_next_vms_are_as_large_as_pieces_need(self):
        self.check({2: helper.SHORT})
        path, = config.STATE.glob("helper-memory-*")
        for hours, mib in ((23, 1640), (25, 820)):
            with self.subTest(hours=hours):
                then = time.time() - hours * 3600
                os.utime(path, (then, then))
                self.logs.clear()
                self.check({})
                self.assertIn(f"suite on acme-mac: 3 pieces, 2 CPUs and {mib} MiB each", self.logs)

    def test_a_vm_that_ran_out_of_memory_counts_when_a_sibling_runs_out_of_time(self):
        ran, lock = [], threading.Lock()

        def limited(argv, _left, on_timeout, **_kw):
            # The first piece to start runs out of memory, whichever it is: a sibling's ceiling
            # cancels every piece not yet started, so a fixed piece may never run.
            with lock:
                ran.append(argv)
                if len(ran) == 1:
                    return helper.SHORT, "", False
            on_timeout("ceiling", 0)
            return worker.TIMEOUT, "", True
        with patch.object(helper, "piece", side_effect=lambda _away, shard, _command: [shard]), \
                patch.object(worker, "limited", side_effect=limited):
            gate.run_suite(SUITE, 30, cwd=self.repo, activity=self.root / "live.log",
                           output=io.BytesIO())
        self.assertEqual([path.read_text() for path in config.STATE.glob("helper-memory-*")],
                         ["1640\n"])

    def test_suites_that_ran_out_of_memory_at_once_never_lower_the_floor(self):
        away = helper.Away("acme-mac", "k", "acme", "img", 3, 2, 1000, 3, "", "", "")
        read, newer = helper._least, threading.Thread(
            target=helper.short, args=(away._replace(memory_mb=2000),))

        def least(repo):
            # the larger suite's floor lands while the smaller one is between read and write
            floor = read(repo)
            if newer.ident is None:
                newer.start()
                newer.join(0.5)
            return floor
        with patch.object(helper, "_least", side_effect=least):
            helper.short(away)
            newer.join()
        self.assertEqual(read("acme"), 4000)

    def test_a_piece_that_changes_its_checkout_there_fails_there(self):
        (self.repo / "tracked").write_text("committed\n")
        subprocess.run([*self.git, "add", "tracked"], check=True)
        subprocess.run([*self.git, "commit", "-qm", "tracked"], check=True)
        warned = self.check({}, SUITE + "; echo altered >>tracked")[1]
        self.assertEqual(sorted(line[:17] for line in warned),
                         [f"WARN AK_SHARD={k}/6" for k in range(1, 7)])

    def test_a_repository_s_own_recipe_builds_its_own_image(self):
        def commit(files):
            for name, text in files.items():
                (self.repo / name).parent.mkdir(exist_ok=True)
                (self.repo / name).write_text(text)
            subprocess.run([*self.git, "add", *files], check=True)
            subprocess.run([*self.git, "commit", "-qm", "recipe"], check=True)
            text, warned = self.check({})
            if "helper ran" not in text:
                return warned
            with tarfile.open(self.fake / "parcel.tar") as tar:
                image = {member.name: (member.mode, tar.extractfile(member).read())
                         for member in tar if member.name.startswith(("image/", "context/"))}
            return (self.fake / "images").read_text().split()[-1], image

        # a repository with no recipe runs its suite here, asking the helper nothing
        subprocess.run([*self.git, "rm", "-q", helper.RECIPE], check=True)
        subprocess.run([*self.git, "commit", "-qm", "no recipe"], check=True)
        text, warned = self.check({})
        self.assertEqual(("helper ran" in text, warned), (False, []))
        self.assertFalse((self.fake / "calls").exists())
        # a copied file named as the recipe is sent beside it, and keeps its mode
        recipe = ("FROM acme/base\nCOPY --chown=ak requirements.txt \\\n  ci/pins.txt /tmp/\n"
                  "COPY Containerfile setup.sh /opt/\n")
        (self.repo / "setup.sh").touch(0o755)
        name, image = commit({"AGENTS.md": "---\nsuite_image: ci/suite.Containerfile\n---\n",
                              "ci/suite.Containerfile": recipe, "requirements.txt": "acme==1\n",
                              "ci/pins.txt": "pin\n", "Containerfile": "FROM acme/app\n",
                              "setup.sh": "true\n"})
        self.assertEqual(image, {"image/Containerfile": (0o644, recipe.encode()),
                                 "context/requirements.txt": (0o644, b"acme==1\n"),
                                 "context/ci/pins.txt": (0o644, b"pin\n"),
                                 "context/Containerfile": (0o644, b"FROM acme/app\n"),
                                 "context/setup.sh": (0o755, b"true\n")})
        self.assertRegex(name, r"^ak-helper-[0-9a-f]{12}:[0-9a-f]{12}$")
        # a changed copied file, or its mode, names a new image of the same repository
        changed = commit({"requirements.txt": "acme==2\n"})[0]
        (self.repo / "setup.sh").chmod(0o644)
        names = [name, changed, commit({"setup.sh": "true\n"})[0]]
        self.assertEqual((len({each.split(":")[0] for each in names}), len(set(names))), (1, 3))
        # what ak cannot send leaves the suite here
        (self.repo / "pins.link").symlink_to("ci/pins.txt")
        subprocess.run([*self.git, "add", "pins.link"], check=True)
        for line in ("COPY . /app", "ADD https://acme.test/x /x", "COPY *.txt /tmp/",
                     "COPY pins.link /tmp/"):
            with self.subTest(line=line):
                warned = commit({"ci/suite.Containerfile": f"FROM acme/base\n{line}\n"})
                self.assertEqual([line[:46] for line in warned],
                                 ["WARN the suite helper cannot build suite_image"])

    def test_recipe_matches_the_parcel_when_replacements_select_another_commit(self):
        def git(*args):
            return gitcall.git(self.repo, *args, env=gitcall.STAMP, decode=bytes)

        def check(ref, image):
            with self.subTest(ref=ref):
                away, why = helper.start(1, 512, self.repo, lambda _: None, "true", commit=ref)
                self.assertIsNotNone(away, why)
                helper.finish(away)
                with tarfile.open(self.fake / "parcel.tar") as tar:
                    tip = tar.extractfile("heads").read().decode().split()[0]
                    sent = tar.extractfile("image/Containerfile").read()
                self.assertEqual(sent, f"FROM acme/{image}\n".encode())
                self.assertEqual(sent, git("--no-replace-objects", "show", f"{tip}:{helper.RECIPE}"))

        os.environ.pop("GIT_NO_REPLACE_OBJECTS", None)
        git("tag", "-am", "release", "release")
        (self.repo / helper.RECIPE).write_text("FROM acme/new\n")
        git("commit", "-qam", "new")
        git("tag", "-am", "updated", "updated")
        git("replace", "release", "updated")
        check("refs/tags/release", "new")
        (self.repo / helper.RECIPE).write_text("FROM acme/current\n")
        git("commit", "-qam", "tip")
        git("replace", "--graft", "HEAD", "HEAD~2")
        check("HEAD^", "base")
        git("replace", "-f", "HEAD", "updated")
        check(None, "current")
        check("HEAD", "new")

    def test_a_line_one_argument_cannot_hold_keeps_the_suite_here(self):
        # the command alone fits in one argument the second time; with the rest of the line, not
        for size, there in ((4096, True), (helper.MAX_ARG_STRLEN * 15 // 16, False)):
            with self.subTest(size=size):
                text = self.check({}, f"{SUITE} #{'x' * size}")[0]
                self.assertEqual(("helper ran" in text, (self.fake / "calls").exists()),
                                 (there, there), text)
                said = "suite runs here: a piece's line to the suite helper would take"
                self.assertEqual(any(line.startswith(said) for line in self.logs), not there,
                                 self.logs)

    def test_no_helper_named_runs_here(self):
        for text in ("", 'suite_helper = "acme-mac\n'):
            with self.subTest(config=text):
                (config.HOME / config.CONFIG_NAME).write_text(text)
                self.assertNotIn("helper ran", self.check({})[0])
                self.assertFalse((self.fake / "calls").exists())

    def test_git_trace_diagnostics_do_not_pollute_start_or_git_out(self):
        base = gitcall.git(self.repo, "rev-parse", "refs/remotes/origin/main")
        gitcall.git(self.repo, "commit", "-qm", "next", "--allow-empty", env=gitcall.STAMP)
        oid = gitcall.git(self.repo, "rev-parse", "HEAD")
        # Ambiguous short refnames must not hide refs/remotes/origin/HEAD or HEAD's branch.
        gitcall.git(self.repo, "branch", "origin/HEAD")
        gitcall.git(self.repo, "branch", "origin/main")
        gitcall.git(self.repo, "tag", "main")
        trace = {"GIT_TRACE": "1", "GIT_TRACE2": "1", "GIT_TRACE_PERFORMANCE": "1"}
        with patch.dict(os.environ, trace):
            self.assertEqual(gitcall.git_out(self.repo, "rev-parse", "HEAD"), (0, oid))
            self.assertEqual(gitcall.git_out(self.repo, "symbolic-ref", "-q", "HEAD"),
                             (0, "refs/heads/main"))
            code, err = gitcall.git_out(self.repo, "rev-parse", "--verify", "missing^{commit}")
            self.assertNotEqual(code, 0)
            self.assertIn("missing^{commit}", err)
            for warm in (False, True):
                with self.subTest(warm=warm):
                    away, why = helper.start(1, 512, self.repo, lambda _: None, "true", one=True,
                                             commit=oid if warm else None, warm=warm)
                    self.assertIsNotNone(away, why)
                    self.assertEqual((away.branch, away.default, why),
                                     ("" if warm else "main", "main", ""))
                    with tarfile.open(self.fake / "parcel.tar") as parcel:
                        self.assertEqual(parcel.extractfile("heads").read().decode().split(),
                                         [oid, base])
                    helper.finish(away)
            # A prefix-matching ref under origin/HEAD/ is not origin/HEAD itself.
            gitcall.git(self.repo, "update-ref", "--no-deref", "-d", "refs/remotes/origin/HEAD")
            gitcall.git(self.repo, "update-ref", "refs/remotes/origin/HEAD/sub", base)
            away, why = helper.start(1, 512, self.repo, lambda _: None, "true", one=True)
            self.assertIsNotNone(away, why)
            self.assertEqual((away.branch, away.default), ("main", ""))
            with tarfile.open(self.fake / "parcel.tar") as parcel:
                self.assertEqual(parcel.extractfile("heads").read().decode().split(), [oid])
            helper.finish(away)
            self.assertIsNone(helper.start(1, 512, self.repo, lambda _: None, "true", one=True,
                                           commit=oid, warm=True)[0])

    def test_start_declines_when_revision_or_branch_moves_during_setup(self):
        git = lambda *a: gitcall.git(self.repo, *a, env=gitcall.STAMP)
        first = git("rev-parse", "HEAD")
        (self.repo / helper.RECIPE).write_text("FROM acme/new\n")
        git("commit", "-qam", "new")
        second = git("rev-parse", "HEAD")
        calls = self.fake / "calls"

        def reset(branch="main", tip=first):
            git("checkout", "-q", "--detach", tip)
            git("branch", "-f", "main", tip)
            git("branch", "-f", "other", tip)
            if branch:
                git("checkout", "-q", branch)
            git("update-ref", "refs/remotes/origin/main", first)
            git("update-ref", "refs/remotes/origin/other", first)
            git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
            calls.unlink(missing_ok=True)

        def verbs():
            return calls.read_text().split() if calls.exists() else []

        cases = (
            ("useful advances detached", None, "useful", lambda: git("checkout", "-q", "--detach", second), {}),
            ("useful switches branch at same commit", "main", "useful", lambda: git("checkout", "-q", "other"), {}),
            ("useful detaches at same commit", "main", "useful", lambda: git("checkout", "-q", "--detach", first), {}),
            ("useful changes origin default", "main", "useful",
             lambda: git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/other"), {}),
            ("useful advances explicit ref", "main", "useful",
             lambda: git("branch", "-f", "other", second), {"commit": "other"}),
            ("known advances head", "main", "known", lambda: git("checkout", "-q", "--detach", second), {}),
            ("known switches branch at same commit", "main", "known", lambda: git("checkout", "-q", "other"), {}),
            ("known drops origin default", "main", "known",
             lambda: git("update-ref", "--no-deref", "-d", "refs/remotes/origin/HEAD"), {}),
            ("known drops origin target", "main", "known",
             lambda: git("update-ref", "-d", "refs/remotes/origin/main"), {}),
            ("recipe advances head and origin", "main", "recipe",
             lambda: (git("checkout", "-q", "--detach", second),
                      git("update-ref", "refs/remotes/origin/main", second)), {}),
            ("room advances head on turn", "main", "room",
             lambda: git("checkout", "-q", "--detach", second), {"turn": lambda _tar: None}),
            ("turn callback advances head", "main", "turn",
             lambda: git("checkout", "-q", "--detach", second), {}),
        )
        for name, branch, when, move, extra in cases:
            with self.subTest(case=name):
                reset(branch=branch)
                kw = dict(extra)
                stack = ExitStack()
                with stack:
                    if when == "useful":
                        kw["useful"] = lambda _a, m=move: (m(), True)[1]
                    elif when == "known":
                        orig = helper._known
                        stack.enter_context(patch.object(
                            helper, "_known", lambda *a, m=move, o=orig, **k: (o(*a, **k), m())[0]))
                    elif when == "recipe":
                        orig = helper._recipe
                        stack.enter_context(patch.object(
                            helper, "_recipe", lambda *a, m=move, o=orig, **k: (o(*a, **k), m())[0]))
                    elif when == "room":
                        stack.enter_context(patch.object(
                            helper, "room", lambda *a, m=move, **_kw: (m(), ((1, 2, 4096, 1), ""))[1]))
                        (config.HOME / config.CONFIG_NAME).write_text(
                            '[machines."acme-mac"]\nwork = ["turns"]\n')
                    elif when == "turn":
                        kw["turn"] = lambda _tar, m=move: m()
                        (config.HOME / config.CONFIG_NAME).write_text(
                            '[machines."acme-mac"]\nwork = ["turns"]\n')
                        stack.enter_context(patch.object(
                            helper, "room", return_value=((1, 2, 4096, 1), "")))
                    away, why = helper.start(1, 512, self.repo, lambda _: None, "true", **kw)
                self.assertIsNone(away)
                self.assertTrue(why)
                self.assertNotIn("prepare", verbs())
                self.assertNotIn("finish", verbs())
                (config.HOME / config.CONFIG_NAME).write_text('suite_helper = "acme-mac"\n')

        # An explicit full commit ID still ships even if HEAD moves, without a local branch.
        reset("main", first)
        away, why = helper.start(1, 512, self.repo, lambda _: None, "true", commit=first,
                                 useful=lambda _a: (git("checkout", "-q", "--detach", second), True)[1])
        self.assertIsNotNone(away, why)
        self.assertEqual(away.branch, "")
        with tarfile.open(self.fake / "parcel.tar") as tar:
            self.assertEqual(tar.extractfile("heads").read().decode().split()[0], first)
        helper.finish(away)

        # A transient spawn error or stop during the post-prepare recheck releases the prepared key.
        for exc, raises in ((BlockingIOError(11, "try again"), False),
                            (gitcall.Stopped("timed out"), True)):
            with self.subTest(exc=type(exc).__name__):
                reset("main", first)
                seen, remote, rev = [], helper._remote, helper._revision

                def observe(alias, verb, *args, **kwargs):
                    reply = remote(alias, verb, *args, **kwargs)
                    if verb == "prepare":
                        seen.append(args[0])
                    return reply

                def fail_after_prepare(*args, _exc=exc):
                    if seen:
                        raise _exc
                    return rev(*args)

                with patch.object(helper, "_remote", side_effect=observe), \
                        patch.object(helper, "_revision", side_effect=fail_after_prepare):
                    if raises:
                        with self.assertRaises(type(exc)):
                            helper.start(1, 512, self.repo, lambda _: None, "true")
                    else:
                        away, why = helper.start(1, 512, self.repo, lambda _: None, "true")
                        self.assertIsNone(away)
                        self.assertTrue(why)
                self.assertEqual(verbs(), ["probe", "known", "prepare", "finish"])

        # Movement during prepare (whether LACKS or exit 0, including turns) declines and finishes.
        for label, code, move, turn_case in (
                ("lacks then advance", helper.LACKS, lambda: git("checkout", "-q", "--detach", second), False),
                ("prepare advances turn", 0, lambda: git("checkout", "-q", "--detach", second), True),
                ("prepare switches branch", 0, lambda: git("checkout", "-q", "other"), False)):
            with self.subTest(case=label):
                reset("main", first)
                remote = helper._remote
                if turn_case:
                    (config.HOME / config.CONFIG_NAME).write_text(
                        '[machines."acme-mac"]\nwork = ["turns"]\n')

                def prepare_then_move(alias, verb, *args, _code=code, _move=move, **kwargs):
                    reply = remote(alias, verb, *args, **kwargs)
                    if verb == "probe" and turn_case:
                        reply.stdout += "turns 1\n"
                    if verb == "prepare":
                        reply.returncode = _code
                        _move()
                    return reply

                with patch.object(helper, "_known", return_value=[first]), \
                        patch.object(helper, "_remote", side_effect=prepare_then_move):
                    away, why = helper.start(1, 512, self.repo, lambda _: None, "true",
                                             turn=(lambda _tar: None) if turn_case else None)
                self.assertIsNone(away)
                self.assertTrue(why)
                self.assertEqual(verbs(), ["probe", "prepare", "finish"])
                (config.HOME / config.CONFIG_NAME).write_text('suite_helper = "acme-mac"\n')

        # A stop while rebuilding the parcel after LACKS releases the prepared key before propagating.
        for ref in ("HEAD", "refs/remotes/origin/main"):
            with self.subTest(stopped_retry=ref):
                reset("main", first)
                seen, remote, run = [], helper._remote, gitcall.tool_run

                def lacks_prepare(alias, verb, *args, **kwargs):
                    reply = remote(alias, verb, *args, **kwargs)
                    if verb == "prepare":
                        reply.returncode = helper.LACKS
                        seen.append(args[0])
                    return reply

                def stop_on_retry(cmd, *args, _ref=ref, **kwargs):
                    if seen and cmd[-1] == _ref and "--verify" in cmd:
                        return None, b"", "timed out"
                    return run(cmd, *args, **kwargs)

                with patch.object(helper, "_known", return_value=[first]), \
                        patch.object(helper, "_remote", side_effect=lacks_prepare), \
                        patch.object(gitcall, "tool_run", side_effect=stop_on_retry):
                    with self.assertRaises(gitcall.Stopped):
                        helper.start(1, 512, self.repo, lambda _: None, "true")
                self.assertEqual(verbs(), ["probe", "prepare", "finish"])

    def test_start_preserves_non_utf8_refs_and_propagates_stops(self):
        git = lambda *a: gitcall.git(self.repo, *a, env=gitcall.STAMP)
        raw_name = b"caf\xe9"
        name = os.fsdecode(raw_name)
        base = git("rev-parse", "refs/remotes/origin/HEAD")
        git("branch", "-m", name)
        git("commit", "-qm", "next", "--allow-empty")
        head = git("rev-parse", "HEAD")
        # Raw byte 0xe9 in branch name, and colliding refs/remotes/origin/caf\ufffd vs caf\xe9.
        for collision in (False, True):
            with self.subTest(collision=collision):
                if collision:
                    ref = f"refs/remotes/origin/{name}"
                    git("update-ref", ref, base)
                    git("symbolic-ref", "refs/remotes/origin/HEAD", ref)
                    git("update-ref", "refs/remotes/origin/caf\ufffd", head)
                away, why = helper.start(1, 512, self.repo, lambda _: None, "true")
                self.assertIsNotNone(away, why)
                try:
                    with tarfile.open(self.fake / "parcel.tar") as parcel:
                        heads = parcel.extractfile("heads").read().decode().split()
                    self.assertEqual((os.fsencode(away.branch), os.fsencode(away.default), heads),
                                     (raw_name, raw_name if collision else b"main", [head, base]))
                finally:
                    helper.finish(away)
        # Unrepresentable ref names decline locally without contacting any helper.
        (self.fake / "calls").unlink(missing_ok=True)
        with patch.object(helper, "_decode_ref", return_value=None):
            away, why = helper.start(1, 512, self.repo, lambda _: None, "true")
        self.assertIsNone(away)
        self.assertTrue(why)
        self.assertFalse((self.fake / "calls").exists())
        # Git stops propagate rather than turning into a refusal or warning.
        with patch.object(gitcall, "tool_run", return_value=(None, b"", "timed out")):
            with self.assertRaises(gitcall.Stopped):
                helper.start(1, 512, self.repo, lambda _: None, "true")

    def test_implicit_head_requires_actual_head_commit_while_explicit_tags_work(self):
        git = lambda *a: gitcall.git(self.repo, *a, env=gitcall.STAMP)
        calls = self.fake / "calls"
        first = git("rev-parse", "HEAD")
        git("tag", "-am", "release", "release", first)
        (self.repo / helper.RECIPE).write_text("FROM acme/second\n")
        git("commit", "-qam", "second")
        second = git("rev-parse", "HEAD")

        # Implicit HEAD ignores a tag named HEAD on a live branch and uses the branch's commit.
        git("tag", "HEAD", first)
        away, why = helper.start(1, 512, self.repo, lambda _: None, "true")
        self.assertIsNotNone(away, why)
        try:
            with tarfile.open(self.fake / "parcel.tar") as tar:
                self.assertEqual((away.branch, tar.extractfile("heads").read().decode().split()[0],
                                  tar.extractfile("image/Containerfile").read()),
                                 ("main", second, b"FROM acme/second\n"))
        finally:
            helper.finish(away)

        # Mid-setup loss of the current branch is detected even if tag HEAD points to the same commit.
        git("tag", "-f", "HEAD", second)
        calls.unlink(missing_ok=True)
        away, why = helper.start(1, 512, self.repo, lambda _: None, "true",
                                 useful=lambda _a: (git("update-ref", "-d", "refs/heads/main"), True)[1])
        self.assertIsNone(away)
        self.assertEqual(why, "checkout changed during suite helper setup")
        self.assertNotIn("prepare", calls.read_text().split() if calls.exists() else [])
        git("update-ref", "refs/heads/main", second)

        # On an unborn branch, colliding tags/branches named HEAD or non-commit HEADs decline.
        git("switch", "--orphan", "fresh")
        tree = git("rev-parse", f"{first}^{{tree}}")
        bad_states = (
            ("lightweight tag HEAD", lambda: git("tag", "-f", "HEAD", first)),
            ("annotated tag HEAD", lambda: git("tag", "-f", "-am", "head", "HEAD", first)),
            ("branch HEAD", lambda: (git("tag", "-d", "HEAD"),
                                     git("update-ref", "refs/heads/HEAD", first))),
            ("HEAD symref to annotated tag", lambda: git("symbolic-ref", "HEAD", "refs/tags/release")),
            ("detached HEAD at tree", lambda: (self.repo / ".git/HEAD").write_text(f"{tree}\n")),
        )
        for label, arrange in bad_states:
            with self.subTest(state=label):
                arrange()
                calls.unlink(missing_ok=True)
                self.assertEqual(helper.start(1, 512, self.repo, lambda _: None, "true"),
                                 (None, "cannot read HEAD"))
                self.assertFalse(calls.exists())
                self.assertEqual(helper.places(1, 512, self.repo), 0)
                with self.assertRaises(ValueError):
                    helper._recipe(self.repo, "acme")
                with self.assertRaises(subprocess.CalledProcessError):
                    helper._parcel(self.repo, "main", [], {}, io.BytesIO())
                git("symbolic-ref", "HEAD", "refs/heads/fresh")

        # Explicit tag requests still work on an unborn branch, with no branch attached.
        git("update-ref", "-d", "refs/heads/HEAD")
        git("tag", "-f", "-am", "head", "HEAD", first)
        for ref in ("release", "refs/tags/release", "HEAD", "refs/tags/HEAD"):
            with self.subTest(explicit_tag=ref):
                away, why = helper.start(1, 512, self.repo, lambda _: None, "true", commit=ref)
                self.assertIsNotNone(away, why)
                try:
                    with tarfile.open(self.fake / "parcel.tar") as tar:
                        self.assertEqual((away.branch, tar.extractfile("heads").read().decode().split()[0],
                                          tar.extractfile("image/Containerfile").read()),
                                         ("", first, b"FROM acme/base\n"))
                finally:
                    helper.finish(away)

    def test_a_round_needs_a_readable_empty_failure_report_to_pass_on_the_helper(self):
        run_dir = config.RUNS / "acme"
        run_dir.mkdir()
        history.start_run(run_dir.name, repo=self.repo)
        log, calls = run_dir / "check.log", self.fake / "calls"
        (self.repo / "test_price.py").touch()
        (self.fake / "ssh").write_text(FAKE_SSH.replace("case $5 in", r"""
export AK_FAILED="$here/failed"
mode=$(cat "$here/mode")
case $5 in
run) : >"$AK_FAILED"; export ON_HELPER=yes ;;
reports) [ "$mode" = together ] || exit 253
  printf '\0'; cat "$AK_FAILED"; printf '\0\0\0'; exit ;;
failed) [ "$8" = failed ] && [ "$mode" = separate ] || exit 255
  cat "$AK_FAILED"; exit ;;
finish) awk 'END{print "1-1 1250000 1048576", $2 * 1048576}' "$here/sizes"; exit ;;
esac
case $5 in"""))
        first = r"printf 'first\n\nflaky: nested check\n\nmore\n'"   # quotes a gate's record
        price = 'echo test_price.py >>"$AK_FAILED"'
        for i, (mode, there, here, expected) in enumerate((
                ("together", price, price, 1),
                ("separate", price, "true", 1),
                ("together", price + "; exit 7", "true", 7),
                ("lost", "true", "true", helper.LOST),
                ("together", "true", "false", 0))):
            with self.subTest(mode=mode, there=there, here=here):
                calls.write_text("")
                (self.fake / "mode").write_text(mode)
                cmd = (f'if [ "$ON_HELPER" = yes ]; then printf "PASS  test_price.py (3s)"; '
                       f'{there}; else {here}; fi')
                cmds = [first, cmd, "echo last"]
                ok, text = gate.run_round(cmds, self.repo, log, set(), 30, None, 30, run_dir,
                                          checked=(run_dir, i, "done-when", "a" * 40))
                self.assertEqual(ok, here != price)
                self.assertEqual(text, log.read_text())
                self.assertIn("\n\n flaky: nested check\n", text)
                state = {}
                prompts.record_flakes(state, text)
                self.assertEqual(state, {})
                verbs = calls.read_text().split()
                read = ["reports"] if mode == "together" else ["reports", "failed"]
                self.assertEqual(verbs[verbs.index("run"):], ["run", *read, "finish"])
                with closing(history._connect(readonly=True)) as db:
                    rows = list(db.execute("SELECT place, exit, command, helper_cpu_seconds "
                                           "FROM checks WHERE round=? ORDER BY rowid", (i,)))
                    reds = list(db.execute("SELECT test FROM test_reds WHERE round=?", (i,)))
                self.assertEqual(rows[0], ("acme-mac", expected, "\n".join(cmds), 1.25))
                local = [(first, 0), (cmd, 0), ("echo last", 0)]
                if here == price:
                    local[1:2] = [(cmd, 1)] * 2
                self.assertEqual(rows[1:], [(history.machine_name(), code, line, None)
                                            for line, code in local] if expected else [])
                if expected in (1, 7):
                    self.assertIn("[named as failed (AK_FAILED): test_price.py]", text)
                    self.assertIn(("test_price.py",), reds)
                if expected == helper.LOST:
                    self.assertIn("[could not read AK_FAILED]", text)
                if expected in (1, helper.LOST):
                    self.assertIn("[raw exit 0]", text)
                self.assertEqual(suite_times.read(suite_times.handed(self.repo)),
                                 {} if expected else {"test_price.py": 3})

    def test_a_round_keeps_its_own_helper_cost(self):
        run_dir = config.RUNS / "fix-api"
        run_dir.mkdir(parents=True)
        history.start_run("fix-api", repo=self.repo)
        checked = (run_dir, 1, "done-when", "tree-a")
        cmds = ["true", "true"]
        log = self.root / "round.log"
        reply = (
            'finish) [ -e "$here/finish_fail" ] && exit 1\n'
            '  mem=$(awk \'END{print $2}\' "$here/sizes" 2>/dev/null || echo 0)\n'
            '  [ -e "$here/finish" ] && sed "s/MEM/$((mem * 1048576))/g;'
            ' s/WRONG/$(((mem + 1) * 1048576))/g" "$here/finish" ;;'
        )
        (self.fake / "ssh").write_text(FAKE_SSH.replace("esac", reply + "\nesac"))
        peak = 73 << 20
        finish_file, fail_file, code_file = (self.fake / name for name in ("finish", "finish_fail", "code-1"))
        calls_file, sizes_file = self.fake / "calls", self.fake / "sizes"

        def rows():
            with closing(sqlite3.connect(history.path())) as db:
                return db.execute(
                    "SELECT place, exit, split_id, repository_id, helper_cpu_seconds, helper_peak_mb, "
                    "cpu_seconds, peak_mb, box_cpu_seconds, started_at, finished_at FROM checks "
                    "WHERE run_id='fix-api' ORDER BY rowid").fetchall()

        def run(reply_text, *, code=None, fail_finish=False, check_arg=checked, seed_mem=None):
            for path in (code_file, fail_file, calls_file, sizes_file):
                path.unlink(missing_ok=True)
            if seed_mem is not None:
                sizes_file.write_text(f"2 {seed_mem} 1/1\n")
            if code is not None:
                code_file.write_text(str(code))
            if fail_finish:
                fail_file.touch()
            finish_file.write_text(reply_text)
            self.turns.clear()
            logs = []
            ok, text = gate.run_round(cmds, self.repo, log, set(), 30, logs.append, 30,
                                      run_dir, checked=check_arg)
            verbs = calls_file.read_text().split()
            self.assertEqual(verbs.count("finish"), 1, verbs)
            return ok, text, logs

        real_limited = worker.limited

        def once_limited(result):
            done = [False]

            def wrapped(*a, **kw):
                if not done[0]:
                    done[0] = True
                    if isinstance(result, BaseException):
                        raise result
                    return result
                return real_limited(*a, **kw)

            return patch.object(worker, "limited", side_effect=wrapped)

        # Green list: captures helper CPU and peak MiB, without charging cleanup to finished_at.
        finish_seen = []
        orig_finish = helper.finish

        def observe_finish(away, **kw):
            before = rows()
            finish_seen.append((before[-1][9], before[-1][10], before[-1][4], before[-1][5]))
            return orig_finish(away, **kw)

        with patch.object(history, "time") as clock, patch.object(helper, "finish", side_effect=observe_finish):
            clock.time.side_effect = (1000.0, 1005.0, 2000.0)
            ok, text, _ = run(f"1-1 1250000 {peak} MEM\n")
        self.assertTrue(ok, text)
        mem = sizes_file.read_text().split()[1]
        self.assertEqual((self.turns, finish_seen), ([], [(1000.0, 1005.0, None, None)]))
        all_rows = rows()
        self.assertEqual(len(all_rows), 1)
        green = all_rows[0]
        self.assertRegex(green[2], r"^[0-9a-f]{24}:1/1$")
        self.assertEqual((green[:2], green[3:]), (("acme-mac", 0), (None, 1.25, 73, None, None, None, 1000.0, 1005.0)))
        self.assertTrue(history.check_passed("fix-api", "done-when", "tree-a"))
        self.assertEqual(list(config.STATE.glob("suite-*.json")) + list(config.STATE.glob("helper-memory-*")), [])
        self.assertEqual(history.suite_pace(gitcall.repository_id(self.repo), "\n".join(cmds), 1), ({}, {}))

        # Ordinary red on helper before local fallback keeps its own measurements; local rows keep NULLs.
        # In a round of its own: the rest of its round would leave that helper out.
        ok, text, _ = run(f"1-1 2500000 {peak} MEM\n", code=1, check_arg=(run_dir, 2, *checked[2:]))
        self.assertTrue(ok, text)
        all_rows = rows()
        self.assertEqual(len(all_rows), 4)
        red = all_rows[1]
        self.assertRegex(red[2], r"^[0-9a-f]{24}:1/1$")
        self.assertNotEqual(red[2], green[2])
        self.assertEqual((red[:2], red[3:9]), (("acme-mac", 1), (None, 2.5, 73, None, None, None)))
        for local in all_rows[2:]:
            self.assertEqual((local[0], local[1], local[2], local[3], local[4], local[5]),
                             (history.machine_name(), 0, None, None, None, None))

        # Disqualified outcomes and bad replies leave NULLs; retakes never inherit earlier values.
        cases = (
            ("lost", f"1-1 3750000 {peak} MEM\n", helper.LOST, helper.LOST, None),
            ("killed", f"1-1 3750000 {peak} MEM\n", None, None, (worker.TIMEOUT, "", True)),
            ("unknown", f"1-2 1250000 {peak} MEM\n", None, 0, None),
            ("wrong-limit", f"1-1 1250000 {peak} WRONG\n", None, 0, None),
            ("duplicate", f"1-1 1250000 {peak} MEM\n1-1 2500000 {peak} MEM\n", None, 0, None),
            ("empty-retake", "", None, 0, None),
            ("finish-error", "", None, 0, None),
        )
        seen_splits = {green[2], red[2]}
        for label, reply_text, code, want_exit, limited_result in cases:
            with self.subTest(case=label):
                before_n = len(rows())
                ctx = once_limited(limited_result) if limited_result is not None else ExitStack()
                with ctx:
                    ok, text, _ = run(reply_text, code=code, fail_finish=(label == "finish-error"),
                                      seed_mem=mem if limited_result is not None else None)
                self.assertTrue(ok, text)
                helper_row = rows()[before_n]
                self.assertRegex(helper_row[2], r"^[0-9a-f]{24}:1/1$")
                self.assertNotIn(helper_row[2], seen_splits)
                seen_splits.add(helper_row[2])
                self.assertEqual((helper_row[:2], helper_row[3:6]), (("acme-mac", want_exit), (None, None, None)))

        # Earlier green and red rows kept their original measurements untouched.
        self.assertEqual((rows()[0][4:6], rows()[1][4:6]), ((1.25, 73), (2.5, 73)))

        # No history, interrupted command, stopped check, never-started check and failed DB write.
        before_n = len(rows())
        ok, text, _ = run(f"1-1 1250000 {peak} MEM\n", check_arg=None)
        self.assertTrue(ok, text)
        self.assertEqual(len(rows()), before_n)

        with once_limited(KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                run(f"1-1 1250000 {peak} MEM\n", seed_mem=mem)
        self.assertEqual(calls_file.read_text().split().count("finish"), 1)
        self.assertEqual((rows()[before_n][1], rows()[before_n][4:6]), (None, (None, None)))

        before_n = len(rows())
        with patch.object(record, "stop_check", side_effect=record.StopRequested("stop")):
            with self.assertRaises(record.StopRequested):
                run(f"1-1 1250000 {peak} MEM\n", seed_mem=mem)
        self.assertEqual((calls_file.read_text().split().count("finish"), len(rows())), (1, before_n))

        with once_limited(OSError(errno.E2BIG, "too long")):
            ok, text, _ = run(f"1-1 1250000 {peak} MEM\n", seed_mem=mem)
        self.assertTrue(ok, text)
        self.assertEqual((rows()[before_n][1], rows()[before_n][4:6]), (None, (None, None)))

        before_n = len(rows())
        write = history._write
        calls_write = [0]

        def fail_cost_write(fn, *a, **kw):
            calls_write[0] += 1
            if calls_write[0] == 3:    # 1: insert, 2: finish check, 3: helper_costs
                return write(lambda _db: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
            return write(fn, *a, **kw)

        with patch.object(history, "_write", side_effect=fail_cost_write):
            ok, text, _ = run(f"1-1 1250000 {peak} MEM\n")
        self.assertTrue(ok, text)
        self.assertEqual((calls_write[0], rows()[before_n][1], rows()[before_n][4:6]),
                         (3, 0, (None, None)))

        # history.helper_costs preserves ambiguity, row-reuse and kind guards for done-when.
        with history.check((*checked, "a" * 24 + ":1/1"), "\n".join(cmds), 1.0, "acme-mac") as amb:
            amb["exit"] = 0
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("INSERT INTO checks (run_id, round, kind, tree, command, place, exit, "
                       "requested_at, started_at, finished_at, rerun, narrow, split_id) "
                       "SELECT run_id, round, kind, tree, command, place, exit, requested_at, "
                       "started_at, finished_at, rerun, narrow, split_id FROM checks WHERE rowid=?",
                       (amb["check"][0],))
        history.helper_costs([(amb, (1.0, 50))])
        with history.check((*checked, "b" * 24 + ":1/1"), "\n".join(cmds), 1.0, "acme-mac") as reused:
            reused["exit"] = 0
        with closing(sqlite3.connect(history.path())) as db, db:
            rid = reused["check"][0]
            db.execute("DELETE FROM checks WHERE rowid=?", (rid,))
            db.execute("INSERT INTO checks (rowid, run_id, round, kind, tree, command, place, exit, "
                       "requested_at, started_at, finished_at, rerun, narrow, split_id) "
                       "VALUES (?, 'fix-api', 1, 'done-when', 'tree-a', ?, 'acme-mac', 0, 1, 9, 10, 0, 0, ?)",
                       (rid, "\n".join(cmds), "b" * 24 + ":1/1"))
        history.helper_costs([(reused, (2.0, 60))])
        with history.check((run_dir, 1, "rules", "tree-a", "c" * 24 + ":1/1"), "rules", 1.0, "acme-mac") as other:
            other["exit"] = 0
        history.helper_costs([(other, (3.0, 70))])
        with closing(sqlite3.connect(history.path())) as db:
            guarded = db.execute(
                "SELECT helper_cpu_seconds, helper_peak_mb FROM checks WHERE split_id IN (?, ?, ?)",
                ("a" * 24 + ":1/1", "b" * 24 + ":1/1", "c" * 24 + ":1/1")).fetchall()
        self.assertEqual(guarded, [(None, None)] * 4)


class HelperMac(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ak-test-helper-mac-")
        self.addCleanup(tmp.cleanup)
        self.fake = Path(tmp.name)
        for name, body in MAC_TOOLS.items():
            (self.fake / name).write_text(f"#!/bin/bash\n{body}\n")
            (self.fake / name).chmod(0o755)
        self.root = self.fake / ".agentkit-helper"
        self.repo = self.fake / "repo"
        self.git("init", "-q", "-b", "main", str(self.repo))
        self.git("-C", str(self.repo), "commit", "-q", "--allow-empty", "-m", "start")
        self.git("-C", str(self.repo), "update-ref", "refs/remotes/origin/main", "HEAD")
        line = helper._line
        for context in (patch.object(helper, "_line", lambda *args:
                                     line(*args).replace("/proc/stat", "/dev/null")),
                        patch.object(machines, "ssh",
                                     lambda name: [str(self.fake / "ssh"), name]), patch.dict(
                os.environ, {"PATH": f"{self.fake}:{os.environ['PATH']}", "HOME": str(self.fake),
                             "FAKE": str(self.fake), "FAKE_AC_CALLS": "99"})):
            context.start()
            self.addCleanup(context.stop)

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=acme", "-c", "user.email=a@acme.test",
                               *args], capture_output=True, text=True, check=True).stdout.strip()

    def prepare(self, key, repo="acme", known=None, holds=()):
        """`prepare` of the repository as `start` sends it, as `repo` there, after `known`'s
        answer (asked now when None), with `holds` its last words: (its exit, the commits its
        bundle needs the Mac to have already, or None when it sends no bundle)."""
        known = helper._known("acme-mac", repo) if known is None else known
        recipe = {"image/Containerfile": (0o644, (helper.TOOLS / "Containerfile").read_bytes()),
                  "context/setup.sh": (0o755, b"true\n")}
        with tempfile.TemporaryFile() as parcel:
            helper._parcel(self.repo, "main", known, recipe, parcel)
            parcel.seek(0)
            with tarfile.open(fileobj=parcel) as tar:
                names = tar.getnames()
                header = (tar.extractfile("repo.bundle").read().split(b"\n\n")[0]
                          if "repo.bundle" in names else None)
            parcel.seek(0)
            code = helper._remote("acme-mac", "prepare", key, "ak-helper:new", repo,
                                  *holds, stdin=parcel).returncode
        needs = None if header is None else [line[1:].split()[0].decode()
                                             for line in header.splitlines() if line[:1] == b"-"]
        return code, needs

    def test_probe_leaves_load_half_the_free_memory_and_battery(self):
        # 10 CPUs less a load of 1, 5 VMs empty; half of 8 GiB free; each VM twice its memory
        self.assertEqual(helper.room("acme-mac", 1.0, 500), ((4, 2, 1000, 5), ""))
        # a small piece still gets two CPUs: 9 spare make 4 VMs, not 9 of one CPU
        self.assertEqual(helper.room("acme-mac", 1.0, 100), ((4, 2, 200, 5), ""))
        self.assertEqual(helper.room("acme-mac", 1.0, 2100),
                         (None, "has no room (9 spare CPUs and 4096 MiB)"))
        # VMs a suite of the repository ran out of memory in: fewer, larger ones
        self.assertEqual(helper.room("acme-mac", 1.0, 500, 1500), ((2, 4, 1500, 5), ""))
        (self.fake / "system-broken").touch()
        self.assertEqual(helper._remote("acme-mac", "probe", text=True).returncode, helper.BROKEN)
        (self.fake / "system-broken").unlink()
        os.environ["FAKE_AC_CALLS"] = "0"
        self.assertEqual(helper.room("acme-mac", 1.0, 500),
                         (None, "is on battery or has its lid closed"))

    def test_mac_sh_alone_as_an_ak_updated_under_a_running_suite_sends_it_runs_the_mac(self):
        probe = subprocess.run([str(self.fake / "ssh"), "acme-mac", shlex.join(
            ["bash", "-c", (helper.TOOLS / "mac.sh").read_text(), "mac.sh", "probe"])],
            capture_output=True, text=True)
        self.assertEqual(probe.stdout, "cpus 10\nload 1.00\nturns 1\nroom_mb 4096\n", probe.stderr)

    def test_suites_prepare_beside_one_another_and_only_their_own_old_image_goes(self):
        prepare = lambda key: self.prepare(key)[0]
        # a failed build keeps the helper's old image and drops the base it fetched
        (self.fake / "broken").touch()
        self.assertEqual(prepare("broken"), helper.BROKEN)
        self.assertEqual((self.fake / "deleted").read_text(), f"{BASE}\n")
        (self.fake / "broken").unlink()
        (self.fake / "deleted").unlink()
        self.assertEqual(prepare("first"), 0)
        self.assertEqual((self.root / "first/context/setup.sh").stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.fake / "deleted").read_text(), f"ak-helper:old\n{BASE}\n")
        self.assertEqual(prepare("second"), 0)
        for key in ("first", "second"):
            self.assertEqual(helper.finish(helper.Away("acme-mac", key, *[None] * 9)), {})
        self.assertEqual(prepare("third"), 0)
        # a base the owner had before the build stays; a piece's box said what it used
        (self.root / "third/ak-third-1-1.out").mkdir()
        (self.root / "third/ak-third-1-1.out/cost").write_text("657713178 589156352 6878658560\n")
        self.assertEqual(helper.finish(helper.Away("acme-mac", "third", *[None] * 9)._replace(
            memory_mb=6560)), {"1/1": (657.713178, 562)})
        self.assertFalse((self.root / "third").exists())
        (self.fake / f"has-{NEW}").unlink()
        (self.fake / f"has-{BASE_NAME}").touch()
        (self.fake / "deleted").unlink()
        self.assertEqual(prepare("fourth"), 0)
        self.assertEqual((self.fake / "deleted").read_text(), "ak-helper:old\n")

    def test_the_mac_keeps_no_build_cache_nor_an_old_image_once_no_suite_names_it(self):
        # a suite that never finished still names the old image as the new one is built
        (self.root / "dead/image").mkdir(parents=True)
        (self.root / "dead/image/name").write_text("ak-helper:old\n")
        self.assertEqual(self.prepare("first")[0], 0)
        self.assertEqual((self.fake / "deleted").read_text(), f"{BASE}\n")
        # its tree goes a day on, and the next prepare, which builds nothing, takes the image
        stale = time.time() - 3 * 86400
        os.utime(self.root / "dead", (stale, stale))
        self.assertEqual(self.prepare("second")[0], 0)
        self.assertEqual((self.fake / "deleted").read_text(), f"{BASE}\nak-helper:old\n")
        self.assertEqual((self.fake / "builder").read_text(), "stop\ndelete\ndelete\n")

    def test_a_pinned_image_stays_under_pipefail_however_many_pins_follow(self):
        # more than a pipe holds, so a reader that stops at the first cuts its writer short
        (self.root / "busy/image").mkdir(parents=True)
        (self.root / "busy/image/name").write_text(
            "ak-helper:old\n" + "".join(f"ak-helper:parallel-{n:08d}\n" for n in range(5000)))
        with patch.dict(os.environ, {"SHELLOPTS": "pipefail"}):
            self.assertEqual(self.prepare("first")[0], 0)
        self.assertEqual((self.fake / "deleted").read_text(), f"{BASE}\n")

    def test_an_image_a_listed_vm_may_use_stays(self):
        # `container ls` names an image with its registry; no listing could be any image
        (self.fake / "listed").write_text("vm registry.acme.test/library/ak-helper:old linux\n")
        self.assertEqual(self.prepare("listed")[0], 0)
        (self.fake / f"has-{NEW}").unlink()
        (self.fake / "ls-broken").touch()
        self.assertEqual(self.prepare("unknown")[0], 0)
        self.assertEqual((self.fake / "deleted").read_text(), f"{BASE}\n")

    def parcel_tips(self, parcel, heads):
        parcel.seek(0)
        with tarfile.open(fileobj=parcel) as tar:
            self.assertEqual(tar.extractfile("heads").read().decode().split(), heads)
            if "repo.bundle" not in tar.getnames():
                return None
            bundle = self.fake / "repo.bundle"
            bundle.write_bytes(tar.extractfile("repo.bundle").read())
        self.git("-C", str(self.repo), "bundle", "verify", str(bundle))
        return self.git("-C", str(self.repo), "bundle", "list-heads", str(bundle)).split()

    def test_a_parcel_keeps_both_tips_when_the_checkout_and_origin_move(self):
        repo = ("-C", str(self.repo))
        default = "refs/remotes/origin/main"
        base = self.git(*repo, "rev-parse", default)
        self.git(*repo, "commit", "-q", "--allow-empty", "-m", "tested")
        tested = self.git(*repo, "rev-parse", "HEAD")
        self.git(*repo, "commit", "-q", "--allow-empty", "-m", "newer")
        newer = self.git(*repo, "rev-parse", "HEAD")

        def advance(tar):
            self.git(*repo, "update-ref", default, newer)
            self.git(*repo, "checkout", "-q", "--detach", newer)

        for known in ([], [tested]):
            self.git(*repo, "checkout", "-q", "--detach", tested)
            self.git(*repo, "update-ref", default, base)
            parcel = io.BytesIO()
            with patch.dict(os.environ, GIT_CONFIG_PARAMETERS="'safe.bareRepository=explicit'"):
                helper._parcel(self.repo, "main", known, {}, parcel, turn=advance)
            self.assertEqual(self.parcel_tips(parcel, [tested, base]),
                             None if known else [tested, "HEAD", base, default])
            self.assertEqual(self.git(*repo, "rev-parse", "HEAD", default).split(), [newer, newer])

    def test_a_shared_clone_without_a_default_sends_only_head(self):
        repo = self.repo
        head = self.git("-C", str(repo), "rev-parse", "HEAD")
        for n in range(6):   # Git follows this many alternates but no more
            clone = self.fake / str(n)
            self.git("clone", "-q", "--shared", str(repo), str(clone))
            repo = clone
        parcel = io.BytesIO()
        with patch.dict(os.environ, {"GIT_DEFAULT_REF_FORMAT": "reftable"}):
            helper._parcel(repo, "", [], {}, parcel)
        self.assertEqual(self.parcel_tips(parcel, [head]), [head, "HEAD"])

    def test_a_blobless_clone_bundles_missing_history(self):
        repo = ("-C", str(self.repo))
        self.git(*repo, "config", "uploadpack.allowFilter", "true")
        (self.repo / ".gitattributes").write_text("file -delta\n")
        (self.repo / "file").write_text("base")
        self.git(*repo, "add", ".gitattributes", "file")
        self.git(*repo, "commit", "-qm", "base")
        base = self.git(*repo, "rev-parse", "HEAD")
        self.git(*repo, "rm", "-q", ".gitattributes")
        for text in ("first", "second", "new"):
            (self.repo / "file").write_text(text)
            self.git(*repo, "add", "file")
            self.git(*repo, "commit", "-qm", text)
        head = self.git(*repo, "rev-parse", "HEAD")
        stale = "1" * len(head)
        for name, known, fetches in (("cold", [], 1), ("incremental", [base], 1), ("inherited", [base], 1),
                                     ("known", [head], 0), ("warm", [stale], 0), ("full", [], 0)):
            clone, trace = self.fake / name, self.fake / f"{name}.json"
            options = [] if name == "full" else ["--filter=blob:none"]
            self.git("clone", "-q", *options, self.repo.as_uri(), str(clone))
            self.git("-C", str(clone), "config", "attr.tree", base)
            self.git("-C", str(clone), "replace", "--graft", head)   # locally hides the old file
            parcel = io.BytesIO()
            env = {"GIT_TRACE2_EVENT": str(trace)}
            if name == "inherited":
                env["GIT_CONFIG_PARAMETERS"] = ("'remote.origin.promisor=true' "
                                                f"'remote.origin.url={self.repo.as_uri()}'")
            with patch.dict(os.environ, env):
                helper._parcel(clone, "main", known, {}, parcel, warm=name == "warm")
            events = map(json.loads, trace.read_text().splitlines())
            self.assertEqual(sum(e["event"] == "child_start" and "fetch" in e["argv"]
                                 for e in events), fetches, name)
            self.assertEqual(self.parcel_tips(parcel, [head, head]),
                             None if name in ("known", "warm") else
                             [head, "HEAD", head, "refs/remotes/origin/main"])
            if name == "cold":
                mirror = self.fake / "mirror"
                self.git("init", "--bare", "-q", str(mirror))
                self.git("-C", str(mirror), "bundle", "unbundle", str(self.fake / "repo.bundle"))
                self.assertEqual(self.git("-C", str(mirror), "show", f"{head}~2:file"), "first")

    def test_an_incremental_sparse_clone_parcel_leaves_known_copied_blobs_out(self):
        repo = ("-C", str(self.repo))
        self.git(*repo, "config", "uploadpack.allowFilter", "true")
        copied = random.Random(274).randbytes(64 * 1024)
        for name, data in (("lib/file", copied), ("new/copy", copied), ("new/copy", b"edited")):
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_bytes(data)
            self.git(*repo, "add", ".")
            self.git(*repo, "commit", "-qm", name)
        base = self.git(*repo, "rev-parse", "HEAD~2")
        head = self.git(*repo, "rev-parse", "HEAD")
        known_blob = self.git(*repo, "rev-parse", f"{base}:lib/file")
        for use_sparse in ("false", "true"):
            with self.subTest(use_sparse=use_sparse):
                clone = self.fake / f"sparse-{use_sparse}"
                mirror = self.fake / f"mirror-{use_sparse}"
                trace = self.fake / f"sparse-{use_sparse}.json"
                self.git("clone", "-q", "--sparse", "--filter=blob:none",
                         self.repo.as_uri(), str(clone))
                self.git("-C", str(clone), "config", "pack.useSparse", use_sparse)
                self.git("init", "--bare", "-q", str(mirror))
                self.git("-C", str(mirror), "fetch", "-q", self.repo.as_uri(), base)
                parcel = io.BytesIO()
                with patch.dict(os.environ, {"GIT_TRACE2_EVENT": str(trace)}):
                    helper._parcel(clone, "main", [base], {}, parcel)
                events = map(json.loads, trace.read_text().splitlines())
                self.assertEqual(sum(e["event"] == "child_start" and "fetch" in e["argv"]
                                     for e in events), 1)
                self.assertEqual(self.parcel_tips(parcel, [head, head]),
                                 [head, "HEAD", head, "refs/remotes/origin/main"])
                bundle = self.fake / "repo.bundle"
                self.assertLess(bundle.stat().st_size, len(copied))
                self.assertNotIn(
                    known_blob,
                    self.git("-C", str(clone), "cat-file", "--batch-all-objects",
                             "--batch-check=%(objectname)").split())
                self.git("-C", str(mirror), "bundle", "unbundle", str(bundle))
                self.assertEqual(self.git("-C", str(mirror), "rev-parse", f"{head}~1:new/copy"),
                                 known_blob)
                self.assertEqual(
                    subprocess.run(["git", "-C", str(mirror), "cat-file", "blob",
                                    f"{head}~1:new/copy"], capture_output=True, check=True).stdout,
                    copied)
                self.assertEqual(self.git("-C", str(mirror), "show", f"{head}:new/copy"), "edited")

    def test_a_cold_parcel_fails_if_git_cannot_pack_its_history(self):
        repo = ("-C", str(self.repo))
        (self.repo / "file").write_text("missing")
        self.git(*repo, "add", "file")
        self.git(*repo, "commit", "-qm", "file")
        blob = self.git(*repo, "rev-parse", "HEAD:file")
        (self.repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
        with self.assertRaises(subprocess.CalledProcessError):
            helper._parcel(self.repo, "main", [], {}, io.BytesIO())

    def test_a_suite_sends_only_the_history_the_mac_lacks(self):
        (self.fake / f"has-{NEW}").touch()
        mirror, other = self.root / "mirrors" / "acme", self.root / "mirrors" / "other"

        def suite(key, known=None):
            code, needs = self.prepare(key, known=known)
            helper.finish(helper.Away("acme-mac", key, *[None] * 9))
            self.assertEqual(code, 0)
            # it has the tree under test, and history up to the origin branch it compares against
            self.git("-C", str(mirror), "cat-file", "-e",
                     self.git("-C", str(self.repo), "rev-parse", "HEAD"))
            self.assertEqual(self.git("-C", str(mirror), "rev-parse", "refs/known/base"),
                             self.git("-C", str(self.repo), "rev-parse", "origin/main"))
            return needs

        start = self.git("-C", str(self.repo), "rev-parse", "HEAD")
        self.assertEqual(suite("first"), [])          # the whole history
        self.git("-C", str(self.repo), "commit", "-q", "--allow-empty", "-m", "merged")
        self.git("-C", str(self.repo), "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertEqual(suite("second"), [start])    # only the commit after what it has
        self.assertIsNone(suite("third"))              # nothing it lacks: no bundle
        # Another repository's history unused for a week goes, its image with it, at a third
        # one's suite; this one's stays from the moment a suite asks what it has.
        self.assertEqual(self.prepare("lost", "other")[0], 0)
        helper.finish(helper.Away("acme-mac", "lost", *[None] * 9))
        for path in (mirror, other):
            os.utime(path, (time.time() - 9 * 86400,) * 2)
        known = helper._known("acme-mac", "acme")
        self.assertEqual(self.prepare("between", "new")[0], 0)
        helper.finish(helper.Away("acme-mac", "between", *[None] * 9))
        self.assertIsNone(suite("fourth", known))
        self.assertEqual(sorted(path.name for path in mirror.parent.iterdir() if path.is_dir()),
                         ["acme", "new"])
        self.assertEqual((self.fake / "deleted").read_text(),
                         "ak-helper:old\nak-helper-other:old\n")
        # A suite's commits outlive a collection while it runs, though origin's branch left
        # them; once it finished, the next suite's collection drops them.
        tested = self.git("-C", str(self.repo), "rev-parse", "HEAD")
        self.git("-C", str(self.repo), "checkout", "-q", "--orphan", "rewritten")
        self.git("-C", str(self.repo), "commit", "-q", "--allow-empty", "-m", "rewritten")
        self.git("-C", str(self.repo), "update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("-C", str(self.repo), "checkout", "-q", "--detach", tested)
        self.assertEqual(self.prepare("fifth")[0], 0)
        self.git("-C", str(mirror), "gc", "-q", "--prune=now")
        self.git("-C", str(mirror), "cat-file", "-e", tested)
        helper.finish(helper.Away("acme-mac", "fifth", *[None] * 9))
        self.git("-C", str(self.repo), "checkout", "-q", "rewritten")
        suite("sixth")
        self.git("-C", str(mirror), "gc", "-q", "--prune=now")
        self.assertNotEqual(subprocess.run(["git", "-C", str(mirror), "cat-file", "-e", tested],
                                           capture_output=True).returncode, 0)

    def startable(self, places):
        """The repository gets what `start` needs to send it, to the Mac with room for `places`."""
        (self.repo / helper.RECIPE).parent.mkdir(parents=True)
        (self.repo / helper.RECIPE).write_text("FROM acme/base\n")
        self.git("-C", str(self.repo), "add", helper.RECIPE)
        self.git("-C", str(self.repo), "commit", "-q", "-m", "recipe")
        self.git("-C", str(self.repo), "symbolic-ref", "refs/remotes/origin/HEAD",
                 "refs/remotes/origin/main")
        (self.fake / config.CONFIG_NAME).write_text('suite_helper = "acme-mac"\n')
        for context in (patch.object(config, "HOME", self.fake),
                        patch.object(config, "STATE", self.fake),
                        patch.object(helper, "room", return_value=((places, 2, 512, places), "")),
                        patch.object(helper.orch, "agent_programs", return_value={})):
            context.start()
            self.addCleanup(context.stop)

    def test_the_helper_gets_the_requested_checkout_even_inside_another(self):
        other = self.fake / "other"
        self.git("clone", "-q", str(self.repo), str(other))
        self.git("-C", str(other), "checkout", "-qb", "other")
        self.git("-C", str(other), "commit", "-q", "--allow-empty", "-m", "other")
        wrong = self.git("-C", str(other), "rev-parse", "HEAD")
        self.git("-C", str(other), "update-ref", "refs/remotes/origin/main", wrong)
        self.git("-C", str(other), "remote", "set-head", "origin", "-d")
        store = other / ".git"
        inherited = {"GIT_DIR": str(store), "GIT_COMMON_DIR": str(store),
                     "GIT_WORK_TREE": str(other), "GIT_INDEX_FILE": str(store / "index"),
                     "GIT_OBJECT_DIRECTORY": str(store / "objects")}

        self.startable(1)
        repo = ("-C", str(self.repo))
        key = gitcall.repository_id(self.repo)
        base = self.git(*repo, "rev-parse", "HEAD")
        self.git(*repo, "update-ref", "refs/remotes/origin/main", base)
        (self.repo / "AGENTS.md").write_text("---\nsuite_image: Containerfile\n---\n")
        recipe = b"FROM acme/base\nCOPY data /tmp/\n"
        (self.repo / "Containerfile").write_bytes(recipe)
        data = b"\xff\0\r\n"
        (self.repo / "data").write_bytes(data)
        self.git(*repo, "add", ".")
        self.git(*repo, "commit", "-qm", "image")
        chosen = self.git(*repo, "rev-parse", "HEAD")
        self.git(*repo, "rm", "-q", "AGENTS.md", "Containerfile")
        (self.repo / helper.RECIPE).write_bytes(recipe)
        (self.repo / "data").write_bytes(b"next")
        self.git(*repo, "commit", "-qam", "next")
        head = self.git(*repo, "rev-parse", "HEAD")

        for commit, known in ((None, []), (chosen, [base, wrong])):
            parcel = io.BytesIO()
            with patch.dict(os.environ, inherited):
                helper._parcel(self.repo, "main", known, {}, parcel, commit=commit)
                self.assertEqual({k: os.environ[k] for k in inherited}, inherited)
            tips = self.parcel_tips(parcel, [commit or head, base])
            self.assertEqual(tips, [chosen, "HEAD"] if known else
                             [head, "HEAD", base, "refs/remotes/origin/main"])

        def send(commit, warm=False):
            return helper.start(1, 512, self.repo, lambda _: None, "true", one=True,
                                commit=commit, warm=warm)

        with patch.dict(os.environ, inherited):
            self.assertEqual(helper.places(1, 512, self.repo), 1)
            self.assertEqual(send(wrong), (None, f"cannot read commit {wrong}"))
            for commit, warm in ((None, False), (chosen, False), (chosen, True)):
                away, why = send(commit, warm)
                self.assertIsNotNone(away, why)
                self.assertEqual((away.repo, away.branch, away.default),
                                 (key, "" if commit else "main", "main"))
                tree = self.root / away.key
                self.assertEqual((tree / "heads").read_text(), f"{commit or head} {base}\n")
                self.assertEqual((tree / "image/Containerfile").read_bytes(), recipe)
                self.assertEqual((tree / "context/data").read_bytes(), data if commit else b"next")
                helper.finish(away)
        self.assertEqual(self.git("-C", str(other), "rev-parse", "origin/main"), wrong)
        self.assertEqual(self.git(*repo, "rev-parse", "HEAD"), head)

    def test_recipe_reads_one_commit_in_a_linked_worktree_without_local_replacements(self):
        self.startable(1)
        repo = ("-C", str(self.repo))
        (self.repo / "AGENTS.md").write_bytes(b"---\r\nsuite_image: Build\r\n---\r\n")
        (self.repo / "Build").write_text("FROM acme/custom\nCOPY data /opt/\n")
        (self.repo / "data").write_bytes(b"\xff\0\r\n")
        self.git(*repo, "add", ".")
        self.git(*repo, "commit", "-qm", "custom")
        original = self.git(*repo, "rev-parse", "HEAD")
        expected = helper._recipe(self.repo, "acme", original)
        self.assertEqual(expected[1]["context/data"], (0o644, b"\xff\0\r\n"))
        linked = self.fake / "linked"
        self.git(*repo, "worktree", "add", "-q", "--detach", str(linked), original)
        (linked / "AGENTS.md").write_text("local edits\n")
        self.git(*repo, "checkout", "-q", "--detach", "HEAD^")
        self.git(*repo, "replace", "main:data", "main:Build")
        self.git(*repo, "replace", original, "HEAD")
        with patch.dict(os.environ, GIT_TRACE="1", GIT_DIR=str(self.repo / ".git")):
            os.environ.pop("GIT_NO_REPLACE_OBJECTS", None)
            for key in ("GIT_ICASE_PATHSPECS", "GIT_GLOB_PATHSPECS"):
                with self.subTest(key=key), patch.dict(os.environ, {key: "1"}):
                    self.assertEqual(helper._recipe(linked, "acme"), expected)
        with self.assertRaises(ValueError):
            helper._recipe(linked, "acme", "missing")

        front_value = gitcall.front_value

        def move(text, key):
            self.git(*repo, "branch", "-f", "main", "HEAD")
            return front_value(text, key)

        with patch.object(gitcall, "front_value", move):
            self.assertEqual(helper._recipe(self.repo, "acme", "main"), expected)
        self.assertNotEqual(self.git(*repo, "rev-parse", "main"), original)

    def test_blobless_clone_reads_older_suite_image_through_caller_url_rewrite(self):
        self.startable(1)
        source = self.fake / "acme's source"
        self.git("init", "-q", "-b", "main", str(source))
        self.git("-C", str(source), "config", "uploadpack.allowFilter", "true")
        (source / helper.RECIPE).parent.mkdir(parents=True)
        (source / helper.RECIPE).write_text("FROM acme/default\n")
        recipe = b"FROM acme/custom\nCOPY data /tmp/\n"
        (source / "Custom").write_bytes(recipe)
        (source / "data").write_text("old\n")
        (source / "AGENTS.md").write_text("---\nsuite_image: Custom\n---\n")
        self.git("-C", str(source), "add", ".")
        self.git("-C", str(source), "commit", "-qm", "custom")
        older = self.git("-C", str(source), "rev-parse", "HEAD")
        (source / "AGENTS.md").write_text("New rules\n")
        self.git("-C", str(source), "rm", "-q", "Custom", "data")
        self.git("-C", str(source), "commit", "-qam", "default")
        missing = str(self.fake / "isn't here")
        key = f"url.{source}.insteadOf"
        rewrites = (
            {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": key, "GIT_CONFIG_VALUE_0": missing},
            {"GIT_CONFIG_PARAMETERS": self.git("rev-parse", "--sq-quote", f"{key}={missing}")},
        )
        for index, rewrite in enumerate(rewrites):
            with self.subTest(rewrite=rewrite):
                direct, warm = self.fake / f"direct-{index}", self.fake / f"warm-{index}"
                for clone in (direct, warm):
                    self.git("clone", "-q", "--filter=blob:none", source.as_uri(), str(clone))
                    self.git("-C", str(clone), "remote", "set-url", "origin", missing)
                with self.assertRaises(ValueError):
                    helper._recipe(direct, "acme", older)
                env = {**rewrite, "GIT_ALLOW_PROTOCOL": "file", "GIT_DIR": str(self.repo / ".git")}
                with patch.dict(os.environ, env):
                    repo_id = gitcall.repository_id(warm, env=gitcall.base_env(warm))
                    image, files = helper._recipe(source, repo_id, older)
                    self.assertEqual(helper._recipe(direct, repo_id, older), (image, files))
                    mirror = self.root / "mirrors" / repo_id
                    self.git("clone", "--bare", "--no-hardlinks", "-q", str(source), str(mirror))
                    (self.fake / f"has-{image}-{os.getuid()}-{os.getgid()}").touch()
                    away, why = helper.start(1, 512, warm, lambda _: None, "true", one=True,
                                             commit=older, warm=True)
                self.assertIsNotNone(away, why)
                self.assertEqual(away.image, image)
                self.assertEqual((self.root / away.key / "image/Containerfile").read_bytes(), recipe)
                self.assertEqual((self.root / away.key / "context/data").read_bytes(), b"old\n")
                helper.finish(away)

    def test_selected_groups_can_prepare_from_the_same_commits(self):
        self.startable(3)
        git = ("-C", str(self.repo))
        groups, keys = {}, set()

        def send(name, prepared=groups, *, full=False):
            command, files = gate.pinned("true", f"{name} 2\n", [name])
            with patch.object(helper, "_remote", wraps=helper._remote) as asked, \
                    patch.object(subprocess, "run", wraps=subprocess.run) as ran:
                away, why = helper.start(1, 512, self.repo, lambda _: None, command,
                                         one=True, files=files, prepared=prepared)
            calls = [call.args for call in asked.call_args_list if call.kwargs]
            verbs = [args[1] for args in calls]
            parcels = [args[2:] for args in calls if args[1] == "prepare"]
            key, image, repo = parcels[0][:3]
            self.assertNotIn(key, keys)
            keys.add(key)
            for attempt in parcels:
                self.assertEqual(attempt[:4], (key, image, repo, 2))
            if full:
                self.assertEqual((away, why), (None, "helper acme-mac has no room"))
                self.assertFalse((self.root / key).exists())
            else:
                self.assertIsNotNone(away, why)
                self.assertEqual(away.key, key)
                tree = self.root / key
                mirror = self.root / "mirrors" / repo
                for path, text in files.items():
                    self.assertEqual((tree / path).read_text(), text)
                self.assertEqual((tree / "reserved").read_text(), "0 512\n")
                for ref, source in (("tree", "HEAD"), ("base", "origin/main")):
                    pinned = self.git("-C", str(mirror), "rev-parse", f"refs/suites/{key}/{ref}")
                    self.assertEqual(pinned, self.git(*git, "rev-parse", source))
                helper.finish(away)
            bundles = sum("bundle" in call.args[0] for call in ran.call_args_list)
            return verbs, bundles

        normal = (["known", "prepare"], 1)
        with patch.object(helper, "room", return_value=((1, 2, 8192, 1), "")):
            self.assertEqual(send("refused", full=True), (["known", "prepare", "finish"], 1))
        self.assertEqual(send("first"), normal)
        self.assertEqual(send("second"), (["prepare"], 0))
        self.assertEqual(send("new-set", {}), normal)
        with patch.object(helper, "room", return_value=((1, 2, 8192, 1), "")):
            self.assertEqual(send("busy", full=True), (["prepare", "finish"], 0))

        shutil.rmtree(self.root / "mirrors")
        self.assertEqual(send("missing"), (["prepare", "known", "prepare"], 1))
        # Lose the image, then the copy just after discovery. Only the last parcel is full.
        image, = self.fake.glob("has-ak-helper-*")
        image.unlink()
        with self.lose_after_known():
            self.assertEqual(send("retry"), (["prepare", "known", "prepare", "prepare"], 2))
        self.git(*git, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertEqual(send("new-base"), (["prepare"], 0))
        base = self.git(*git, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "upstream")
        self.git(*git, "update-ref", "refs/remotes/origin/main", base)
        self.assertEqual(send("missing-base"), (["prepare", "known", "prepare"], 1))
        self.git(*git, "commit", "-q", "--allow-empty", "-m", "next")
        self.assertEqual(send("new-head"), normal)

    def lose_after_known(self):
        known = helper._known

        def gone(alias, repo, **kw):    # another suite deletes the copy once it has answered
            answer = known(alias, repo, **kw)
            shutil.rmtree(self.root / "mirrors" / repo, ignore_errors=True)
            return answer

        return patch.object(helper, "_known", side_effect=gone)

    def test_a_suite_whose_history_there_went_since_known_sends_it_all(self):
        self.startable(1)
        logs = []
        with self.lose_after_known():
            for _ in range(2):
                with patch.object(gitcall, "base_env", wraps=gitcall.base_env) as read:
                    away, reason = helper.start(1, 512, self.repo, logs.append, "true")
                read.assert_called_once_with(self.repo)
                self.assertIsNotNone(away, logs)
                self.assertEqual(reason, "")
                helper.finish(away)
                self.git("-C", str(self.repo), "commit", "-q", "--allow-empty", "-m", "merged")
                self.git("-C", str(self.repo), "update-ref", "refs/remotes/origin/main", "HEAD")

    def test_a_list_prepares_again_only_once_a_broken_preparation_cooled_off(self):
        self.startable(3)
        self.now, book, sent, codes = 1000.0, {}, [], {}
        clock, remote = Clock(time.sleep), helper._remote
        clock.monotonic = lambda: self.now
        self.enterContext(patch.object(helper, "time", clock))
        takers = self.enterContext(patch.object(helper, "_takers", return_value=["acme-mac"]))

        def answer(alias, verb, *args, **kwargs):
            reply = remote(alias, verb, *args, **kwargs)
            if verb in ("prepare", "finish"):
                sent.append((alias, verb))
            if verb == "prepare":
                self.now += 40    # the wait starts as it broke, not as it began
                reply.returncode = codes[alias].pop(0) if codes.get(alias) else 0
            return reply
        self.enterContext(patch.object(helper, "_remote", side_effect=answer))

        def ask(*exits, prepared=book, **how):
            """(who took it, why not, what was sent), `exits` those of acme-mac's preparations."""
            sent.clear()
            codes["acme-mac"] = list(exits)
            away, why = helper.start(2, 512, self.repo, lambda _: None, "true",
                                     prepared=prepared, **how)
            asked = [verb for alias, verb in sent if alias == "acme-mac"]
            if away:
                helper.finish(away)
            return away and away.alias, why, asked

        broken = "helper acme-mac could not prepare or run the container"
        refused, cooling = (None, broken, ["prepare", "finish"]), (None, broken, [])
        took = ("acme-mac", "", ["prepare"])
        # each in a row waits longer, and is tried again the moment its wait ends
        for wait in (60, 300, 900):
            self.assertEqual(ask(helper.BROKEN), refused)
            self.now += wait - 1
            self.assertEqual(ask(), cooling)
            self.now += 1
        # a machine lost or full is asked again at once, and ends no streak
        for code in (helper.LOST, helper.FULL):
            self.assertEqual(ask(code)[2], ["prepare", "finish"])
        self.assertEqual(ask(helper.BROKEN), refused)
        due = self.now + 1800
        # what broke is this list's, this machine's and this recipe's, and no turn's or warm probe's
        self.assertEqual(ask(prepared={}), took)
        self.assertEqual(ask(prepared=None), took)
        self.assertEqual(ask(turn=lambda tar: None), took)
        head = self.git("-C", str(self.repo), "rev-parse", "HEAD")
        self.assertEqual(ask(one=True, warm=True, commit=head)[2], ["prepare"])
        self.now = due - 1
        self.assertEqual(ask(), cooling)
        takers.return_value = ["acme-mac", "acme-box"]
        self.assertEqual(ask(), ("acme-box", "", []))
        takers.return_value = ["acme-mac"]
        self.now = due
        self.assertEqual(ask(), took)
        # a success forgot the streak; the whole history's own failure counts once
        self.git("-C", str(self.repo), "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertEqual(ask(), took)
        self.assertEqual(ask(helper.LACKS, helper.BROKEN),
                         (None, broken, ["prepare", "prepare", "finish"]))
        due = self.now + 60
        (self.repo / helper.RECIPE).write_text("FROM acme/other\n")
        self.git("-C", str(self.repo), "commit", "-qam", "another recipe")
        self.assertEqual(ask(), took)
        self.git("-C", str(self.repo), "reset", "-q", "--hard", "HEAD^")
        self.now = due - 1
        self.assertEqual(ask(), cooling)
        self.now = due
        self.assertEqual(ask(), took)

    def test_a_warm_suite_takes_only_the_image_and_commits_already_there(self):
        def commit():
            self.git("-C", str(self.repo), "commit", "-q", "--allow-empty", "-m", "candidate")
            return self.git("-C", str(self.repo), "rev-parse", "HEAD")

        base, stale = self.git("-C", str(self.repo), "rev-parse", "HEAD"), time.time() - 9 * 86400
        for repo, tools, image, others in (
                ("mac", {}, NEW, ("ak-helper:new", "ak-helper:new-1-1", "ak-helper:other")),
                ("linux", LINUX_TOOLS, "ak-helper:new", (NEW, "ak-helper:other"))):
            for name, body in tools.items():
                (self.fake / name).write_text(f"#!/bin/bash\n{body}\n")
                (self.fake / name).chmod(0o755)
            mirror, has = self.root / "mirrors" / repo, self.fake / f"has-{image}"

            def there():
                """The images, builds and deletions, suites and histories, and this one's refs."""
                return ({path.name: path.read_bytes() for path in self.fake.iterdir()
                         if path.is_file()},
                        sorted([*self.root.glob("*/"), *mirror.parent.glob("*/")]),
                        mirror.exists() and self.git("-C", str(mirror), "for-each-ref"))

            def warm(head, known=None):
                """Its exit, having changed nothing else there and left nothing once finished."""
                before = there()
                code, needs = self.prepare("warm", repo, known or [head, base], (3, "warm"))
                self.assertEqual(needs is None, known is None)
                if code == 0:    # it is in use, though unused for a week before
                    self.assertGreater(mirror.stat().st_mtime, stale + 86400)
                    self.assertEqual((self.root / "warm/heads").read_text(), f"{head} {base}\n")
                    self.assertEqual((self.root / "warm/image/name").read_text(), f"{image}\n")
                    self.assertEqual(helper._remote("acme-mac", "keep", "warm", repo,
                                                    timeout=30).returncode, 0)
                    if tools:
                        self.assertEqual((self.root / "warm/reserved").read_text(), "3\n")
                    for ref, sha in (("tree", head), ("base", base)):
                        self.git("-C", str(mirror), "update-ref", "-d", f"refs/suites/warm/{ref}",
                                 sha)
                helper.finish(helper.Away("acme-mac", "warm", *[None] * 9))
                self.assertEqual(there(), before)
                return code

            with self.subTest(repo=repo):
                head = commit()
                self.root.mkdir(exist_ok=True)
                self.assertEqual(warm(head), helper.BROKEN)    # cold
                self.assertEqual(self.prepare("normal", repo, [])[0], 0)
                helper.finish(helper.Away("acme-mac", "normal", *[None] * 9))
                # what an ordinary suite would sweep stays
                for path in (self.root / "dead", mirror.parent / "unused", mirror):
                    path.mkdir(exist_ok=True)
                    os.utime(path, (stale, stale))
                self.assertEqual(warm(head), 0)
                self.assertEqual(warm(head, [base]), helper.BROKEN)    # a bundle, though not needed
                lost = commit()
                self.assertEqual(warm(lost), helper.BROKEN)
                # a commit there without its parent is refused before a pin breaks the history
                head = commit()
                raw = subprocess.run(["git", "-C", str(self.repo), "cat-file", "commit", head],
                                     capture_output=True, check=True).stdout
                subprocess.run(["git", "-C", str(mirror), "hash-object", "-t", "commit", "-w",
                                "--stdin"], input=raw, capture_output=True, check=True)
                self.assertEqual(warm(head), helper.BROKEN)
                self.assertEqual(self.prepare("next", repo)[0], 0)
                helper.finish(helper.Away("acme-mac", "next", *[None] * 9))
                has.unlink()
                for other in others:
                    (self.fake / f"has-{other}").touch()
                self.assertEqual(warm(head), helper.BROKEN)
                for other in others:
                    (self.fake / f"has-{other}").unlink()
                has.touch()
                self.assertEqual(warm(head), 0)
                shutil.rmtree(mirror)
                self.assertEqual(warm(head), helper.BROKEN)

    def test_a_warm_probe_is_sent_only_where_its_image_and_commits_are(self):
        self.startable(3)
        repo = ("-C", str(self.repo))
        self.git(*repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        base, only = self.git(*repo, "rev-parse", "HEAD"), {"AK_ONLY": "tests/test_acme.py\n"}

        def commit():
            self.git(*repo, "commit", "-q", "--allow-empty", "-m", "candidate")
            return self.git(*repo, "rev-parse", "HEAD")

        def send(commit, **how):
            """(the heads and AK_ONLY it prepared, or None once declined; the helper's verbs)."""
            how = {"one": True, "files": only, "warm": True, **how}
            with patch.object(subprocess, "run", wraps=subprocess.run) as ran, \
                    patch.object(helper, "_remote", wraps=helper._remote) as asked:
                away, reason = helper.start(1, 512, self.repo, lambda _: None, "true",
                                            commit=commit, **how)
                sent = away and [(self.root / away.key / name).read_text()
                                 for name in ("heads", "AK_ONLY")]
                if away:
                    helper.finish(away)
            self.assertEqual(bool(reason), away is None)
            self.assertEqual([*self.root.glob("*/image")], [])    # a refused one leaves nothing
            self.assertEqual(any("bundle" in call.args[0] for call in ran.call_args_list),
                             not how["warm"])
            # without options `_remote` only words the command
            return sent, [call.args[1] for call in asked.call_args_list if call.kwargs]

        head = commit()
        declined, sent = (None, ["prepare", "finish"]), [f"{head} {base}\n", only["AK_ONLY"]]
        self.assertEqual(send(head), declined)    # cold
        self.assertEqual(send(head, warm=False)[0], sent)
        image, = self.fake.glob("has-ak-helper-*")
        unsent = commit()    # and the checkout has moved on from `head`
        self.assertEqual(send(head), (sent, ["prepare", "finish"]))
        # not even the exit that has an ordinary suite send its whole history is tried again
        with patch.object(helper, "LACKS", helper.BROKEN):
            self.assertEqual(send(unsent), declined)
        self.assertEqual(send(unsent, warm=False)[0], [f"{unsent} {base}\n", only["AK_ONLY"]])
        self.assertEqual(send(unsent)[1], ["prepare", "finish"])
        image.unlink()
        self.assertEqual(send(head), declined)
        self.assertFalse(image.exists())
        image.touch()

        # What is no exact commit, or no lone fresh probe, never reaches the helper.
        self.git(*repo, "tag", "-a", "-m", "tag", "tagged", head)
        for name in ("HEAD", "main", head[:12], self.git(*repo, "rev-parse", "tagged"),
                     "0" * 40, None):
            with self.subTest(commit=name):
                self.assertEqual(send(name), (None, []))
        for how in ({"one": False}, {"trees": {}}, {"turn": lambda tar: None},
                    {"files": {**only, "AK_TIMES": ""}}):
            with self.subTest(**how):
                self.assertEqual(send(head, **how), (None, []))
        origin = "refs/remotes/origin/HEAD"
        for change in (("symbolic-ref", origin, "refs/remotes/origin/gone"),
                       ("update-ref", "--no-deref", origin, base),
                       ("update-ref", "--no-deref", "-d", origin)):
            with self.subTest(change=change):
                self.git(*repo, *change)
                self.assertEqual(send(head), (None, []))

    def test_a_sealed_selection_is_measured_once_on_a_warm_helper(self):
        self.startable(3)
        self.enterContext(patch.object(config, "TMP", self.fake))
        repo, suite, only = ("-C", str(self.repo)), 'sh suite.sh "$AK_SHARD"', ["tests/a.py", "b c"]

        def commit(**files):
            for name, text in files.items():
                (self.repo / name.replace("_", ".")).write_text(text)
            self.git(*repo, "add", ".")
            self.git(*repo, "commit", "-qm", "acme")
            return self.git(*repo, "rev-parse", "HEAD")

        other = commit(AGENTS_md="---\ntests: true\n---\n")
        base = commit(AGENTS_md=f"---\ntests: {suite}\n---\n", suite_sh="exit 1\n")
        self.git(*repo, "update-ref", "refs/remotes/origin/main", base)
        # each case's own lines, after a suite that ran just what it was asked
        odd = "o'd $(d)\nS x"
        head = commit(suite_sh='echo "$1" >>"$FAKE/shares"; cp "$AK_ONLY" "$AK_RAN"; . "$FAKE/does"\n',
                      **{odd: ""})
        gate.suite_cost(suite, self.repo, None)[0].write_text('{"cpus": 3, "mem_mb": 900}')
        role, does, shares = (self.fake / name for name in (config.CONFIG_NAME, "does", "shares"))
        takes, send, line = role.read_text(), helper.start, helper.piece
        # piece.sh as the box runs it, but for the container's places and its sandbox, in an image
        # exporting errexit
        opening = (helper.TOOLS / "piece.sh").read_text().split("# A new network namespace")[0]

        def piece(away, shard, command, heads=None):
            if shard != "1/1":    # `start` weighs the line
                return line(away, shard, command)
            there = self.root / away.key
            if heads:
                (there / "heads").write_text(heads)
            (out := there / f"ak-{away.key}-1-1.out").mkdir()
            (out / "cost").write_text(f"1500000 {3 << 20} {away.memory_mb << 20}\n")
            places = {"in": there, "out": out, "mirror": self.root / "mirrors" / away.repo,
                      "home/ak": there / "home"}
            script = re.sub(r"(?<![\w.-])/(in|out|mirror|home/ak)(?=/)",
                            lambda found: str(places[found[1]]), opening)
            script += '\nexport SHELLOPTS; set -e; bash -c "$command"'
            return ["bash", "-c", script, "piece.sh", shard, away.branch, away.default,
                    away.programs, command]

        def measure(lines="", *, ends=1, start=send, piece=piece, **asked):
            """What it gives, once a helper prepared for it has finished `ends` times."""
            does.write_text(lines)
            role.write_text(takes)
            shares.unlink(missing_ok=True)
            asked = {"base": base, "head": head, "target": "origin/main", "only": only, **asked}
            with patch.object(helper, "start", side_effect=start) as sent, \
                    patch.object(helper, "piece", side_effect=piece), \
                    patch.object(helper, "finish", wraps=helper.finish) as finish:
                try:
                    return verification_worker.selected_away(self.repo, **asked)
                finally:
                    self.assertEqual(finish.call_count, ends)
                    self.assertEqual([*self.root.glob("*/image")], [])
                    self.sent = sent.call_count

        def outcome(*args, **kwargs):
            return (measure(*args, **kwargs) or {}).get("outcome")

        self.assertIsNone(measure())    # cold: `start` itself finishes what it could not prepare
        helper.finish(send(1, 512, self.repo, lambda _: None, "true", one=True, commit=head)[0])

        before = {*self.fake.iterdir()}
        got = measure("touch made")
        self.assertEqual(helper.room.call_args.args[1:3], (3, 900))    # as this host measured it
        self.assertEqual(shares.read_text(), "1/1\n")
        self.assertGreater(got.pop("seconds"), 0)
        self.assertEqual(got, {
            **verification_worker.selected_reports(only, (b"tests/a.py\nb c\n", b"", b"", b""), 0, False),
            "rules": self.git(*repo, "rev-parse", f"{head}:AGENTS.md"), "commit": head,
            "tree": self.git(*repo, "rev-parse", f"{head}^{{tree}}"), "place": "helper",
            "command_sha256": got["command_sha256"], "box_cpu_seconds": 1.5, "peak_mb": 3})
        self.assertEqual(got["outcome"], "pass")
        self.assertEqual({*self.fake.iterdir()} - before, {shares, self.fake / ".gitconfig"})    # no state

        red = 'echo tests/a.py | tee "$AK_FAILED" >/dev/null; '
        self.assertEqual(outcome(red + "exit 1"), "fail")
        hidden = (*(f"git update-index --{flag} {shlex.quote(odd)}"
                    for flag in ("assume-unchanged", "skip-worktree")),
                  "git config core.fileMode false; chmod +x suite.sh")

        def after(lines):
            return lambda away, shard, command: piece(away, shard, f"{lines}\n{command}")

        for change in ("echo '# x' >>suite.sh", "git rm -q --cached suite.sh",
                       "git commit -q --allow-empty -m x",
                       "git update-ref refs/remotes/origin/main HEAD",
                       "git symbolic-ref refs/remotes/origin/HEAD refs/remotes/origin/x",
                       "echo x >.git/index", *hidden):
            with self.subTest(change=change):
                self.assertEqual(outcome(f"{red}{change}; exit 1"), "unknown")
                self.assertEqual(outcome(change), "unknown")
        for change in hidden:    # before the suite
            with self.subTest(before=change):
                self.assertEqual(outcome(piece=after(change)), "unknown")
                self.assertFalse(shares.exists())
        for read in ("status", "symbolic-ref", "rev-parse", "ls-files"):    # answers, then fails
            for when, ran in (("!", False), ("", True)):    # before the suite, or only after it
                with self.subTest(read=read, ran=ran):
                    fails = (f'git() {{ command git "$@" || return; case " $* " in *" {read} "*)'
                             f' [ {when} -e "$FAKE/shares" ] && return 75;; esac; return 0; }}')
                    self.assertEqual(outcome(piece=after(fails)), "unknown")
                    self.assertEqual(shares.exists(), ran)
        for heads in (f"{base} {base}\n", f"{head} {head}\n"):    # a box at another revision
            with self.subTest(heads=heads):
                self.assertEqual(outcome(piece=lambda *args: piece(*args, heads)), "unknown")
                self.assertFalse(shares.exists())    # spent nothing on it
        for lines, said in (('echo tests/a.py >"$AK_RAN"', "unknown"),
                            ('echo tests/a.py >"$AK_FLAKY"', "unknown"),
                            ("printf '\\377' >\"$AK_RAN\"", None),
                            (f': >"$FAKE/{role.name}"', None)):    # it takes no tests any more
            with self.subTest(lines=lines):
                self.assertEqual(outcome(lines), said)
        with patch.object(delivery_latency, "TARGETS", (300, 0.5)):
            self.assertEqual(outcome("exec sleep 59"), "unknown")    # late

        def lost(away, shard, command):
            return ["sh", "-c", f"exit {helper.LOST}"] if shard == "1/1" else line(away, shard, command)

        def leaves(*args, **kwargs):
            away = send(*args, **kwargs)
            role.write_text("")
            return away

        self.assertIsNone(measure(piece=lost))
        self.assertIsNone(measure(start=leaves))
        self.assertFalse(shares.exists())
        with patch.object(helper, "reports", side_effect=OSError):
            self.assertIsNone(measure())
        for stop in (gitcall.Stopped, record.StopRequested, KeyboardInterrupt):
            with self.subTest(stop=stop), patch.object(worker, "limited", side_effect=stop), \
                    self.assertRaises(stop):
                measure()

        for asked in ({"only": []}, {"only": ["tests/a.py::case"]}, {"head": "HEAD"},
                      {"head": other, "base": other}, {"base": other}, {"base": None},
                      {"target": "main"}):
            with self.subTest(**asked):
                self.assertIsNone(measure(ends=0, **asked))
                self.assertEqual(self.sent, 0)

    def test_selected_reports_share_one_connection(self):
        away = helper.Away("acme-mac", "key", *[None] * 9)
        out = self.root / "key/ak-key-1-1.out"
        out.mkdir(parents=True)
        # Read together or each alone, only LF and CRLF end a name.
        (out / "ran").write_bytes(b"b\r\na\n \t\nb\n x \r\xff\ncas\xc3\xa9.py\ntest_\xef\xbf\xbd.py\n"
                                  + "c\u2028d\x85e\vf\r".encode())
        ran = ["b", "a", "b", " x \r\udcff", "cas\xe9.py", "test_\ufffd.py", "c\u2028d\x85e\vf\r"]

        def select(code, flaky=False, killed=False, connections=1):
            with patch.object(helper, "start", return_value=(away, "")), \
                    patch.object(helper, "piece"), patch.object(helper, "finish"), \
                    patch.object(worker, "limited", return_value=(code, "", killed)), \
                    gate.selected_piece(self.repo, "true", ["a", "b"], "", (1, 100)) as (_, _, run), \
                    patch.object(machines, "ssh", wraps=machines.ssh) as ssh:
                status, stopped, named = run(30, {}, flaky=flaky)
                self.assertEqual((status, stopped, ssh.call_count), (code, killed, connections))
                return list(named.items())

        self.assertEqual(select(0, flaky=True),
                         [("ran", ran), ("failed", []), ("absent", []), ("flaky", [])])
        (out / "failed").write_bytes(b"a\na")
        (out / "not-there").write_bytes(b"c")
        (out / "flaky").write_bytes(b"d")
        probe = [("ran", ran), ("failed", ["a"]), ("absent", ["c"])]
        chosen = [*probe, ("flaky", ["d"])]
        self.assertEqual(select(1), probe)
        self.assertEqual(select(1, flaky=True), chosen)
        with patch.object(verification_delta, "LIMIT", 4):
            self.assertEqual(select(1, connections=4), probe)
            self.assertEqual(select(0, flaky=True, connections=5), chosen)
        (out / "failed").write_bytes(b"a\na\ntest_\xff.py\n")
        (out / "not-there").write_bytes(b"c\ntest_\xfe.py\n")
        (out / "flaky").write_bytes(b"d\ntest_\xff.py\ntest_\xef\xbf\xbd.py\n")
        probe = [("ran", ran), ("failed", ["a", "test_\udcff.py"]),
                 ("absent", ["c", "test_\udcfe.py"])]
        chosen = [*probe, ("flaky", ["d", "test_\udcff.py", "test_\ufffd.py"])]
        self.assertEqual(select(1), probe)
        self.assertEqual(select(1, flaky=True), chosen)
        with patch.object(verification_delta, "LIMIT", 4):
            self.assertEqual(select(1, connections=4), probe)
            self.assertEqual(select(0, flaky=True, connections=5), chosen)
        select(0, killed=True, connections=0)
        select(helper.LOST, connections=0)

    def test_shadow_verification_gets_four_original_reports_in_one_connection(self):
        away = helper.Away("acme-mac", "key", *[None] * 9)
        out = self.root / "key/ak-key-1-2.out"
        out.mkdir(parents=True)
        ran = b"a\r\na\r\n\xff"
        (out / "ran").write_bytes(ran)
        (out / "failed").write_bytes(b"b")
        (out / "not-there").write_bytes(b"c")
        flaky = out / "flaky"
        with patch.object(verification_delta, "LIMIT", len(ran)):
            with patch.object(machines, "ssh", wraps=machines.ssh) as ssh:
                self.assertEqual(helper.reports(away, "1/2"), (ran, b"b", b"", b"c"))
                ssh.assert_called_once_with(away.alias)
            flaky.write_bytes(ran + b"x")
            self.assertIsNone(helper.reports(away, "1/2"))
        flaky.write_bytes(b"a\0b")
        self.assertIsNone(helper.reports(away, "1/2"))
        flaky.unlink()
        flaky.symlink_to("gone")
        self.assertIsNone(helper.reports(away, "1/2"))
        flaky.unlink()
        flaky.hardlink_to(out / "ran")
        self.assertIsNone(helper.reports(away, "1/2"))
        flaky.unlink()
        os.mkfifo(flaky)
        self.assertIsNone(helper.reports(away, "1/2"))

    def test_a_vm_still_starting_or_up_after_its_charger_went_stops(self):
        for path in ("key/image", "mirrors/acme"):
            (self.root / path).mkdir(parents=True)
        (self.root / "key/image/name").write_text(f"{NEW}\n")
        (self.fake / "stalls").touch()
        os.environ["FAKE_AC_CALLS"] = "1"
        run = helper._remote("acme-mac", "run", "key", "ak-helper:new", "ak-key-1-2", 1, 512,
                             "acme", timeout=30)
        self.assertEqual(run.returncode, helper.BATTERY)
        self.assertEqual(list(self.fake.glob("vm-*")), [])

    def test_piece_observed_works_on_mac_preserves_call_and_budgets_arg_len(self):
        for path in ("key/image", "mirrors/acme"):
            (self.root / path).mkdir(parents=True)
        (self.root / "key/image/name").write_text(f"{NEW}\n")
        container = self.fake / "container"
        container.write_text(container.read_text().replace(
            '"run "*) ',
            '"run "*) printf "mac\\000out\\n"; printf "mac-err\\n" >&2; [ -e "$FAKE/hold" ] || exit 0\n  '))
        away = helper.Away("acme-mac", "key", "acme", "ak-helper-acme:0123456789ab",
                           1, 2, 512, 1, "admit=0123456789abcdef", "", "")
        cmd = helper.piece(away, "1/1", "admit=0123456789abcdef")
        first, sig1 = cmd.observed()
        second, sig2 = cmd.observed()
        self.assertTrue(isinstance(sig1, bytes) and sig1[:1] == b"\0" and sig1.endswith(b"\n"))
        self.assertRegex(sig1[1:-1], rb"^[0-9a-f]{16}$")
        self.assertTrue(sig2[:1] == b"\0" and sig2.endswith(b"\n") and sig1 != sig2)
        self.assertTrue(all(b"\0" not in os.fsencode(arg) for arg in first))
        self.assertLessEqual(len(os.fsencode(first[-1])), len(os.fsencode(cmd[-1])))

        got = subprocess.run(first, capture_output=True, timeout=30)
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, sig1, b"mac\x00out\nmac-err\n"))
        full_cmd, _ = helper.piece(away._replace(memory_mb=999999), "1/1", ":").observed()
        full = subprocess.run(full_cmd, capture_output=True, timeout=30)
        self.assertEqual((full.returncode, full.stdout), (helper.FULL, b""))

        # Ordinary piece runs stay untouched even with a crafted image or protocol-like command.
        crafted = helper.piece(away._replace(image="admit=0123456789abcdef"), "1/1",
                               "admit=0123456789abcdef")
        reg = subprocess.run(crafted, capture_output=True, timeout=30)
        self.assertEqual((reg.returncode, reg.stdout, reg.stderr), (0, b"mac\x00out\n", b"mac-err\n"))

        # `turn` ignores protocol-looking $3 and keeps stdout/stderr separate.
        turn_dir = self.root / "turnkey"
        for sub in ("image", "out", "home"):
            (turn_dir / sub).mkdir(parents=True)
        (turn_dir / "image/name").write_text(f"{NEW}\n")
        (turn_dir / "harness").write_text("acme/1/prog\n")
        (turn_dir / "lent").write_bytes(b"")
        (turn_dir / "out/events.jsonl").write_text("event\n")
        (turn_dir / "out/stderr.log").write_text("diag\n")
        turn = helper._remote("acme-mac", "turn", "turnkey", "admit=0123456789abcdef", 512,
                              "acme", "home:/tmp/h", "--", "/tmp/w", "/opt/ak", "", "",
                              input=b"", timeout=30)
        self.assertEqual((turn.returncode, turn.stdout), (0, b"event\n"))

        # helper._call identification and MAX_ARG_STRLEN budgeting cover `.observed()`.
        with patch.object(machines, "ssh", return_value=[*machines.SSH, "--", "acme-mac"]):
            ssh_cmd = helper.piece(away, "1/1", "true")
            ssh_obs, ssh_sig = ssh_cmd.observed()
        self.assertEqual(helper._call(ssh_cmd)[0], "run")
        obs_call = helper._call(ssh_obs)
        self.assertEqual((obs_call[0], obs_call[1][1]),
                         ("run", f"admit={ssh_sig[1:-1].decode('ascii')}"))
        self.assertEqual(machine_turn.inside(ssh_obs), ssh_obs)

        self.startable(1)
        short_recipe = ("a:1", {"image/Containerfile": (0o644, b"FROM acme/base\n")})
        wide, repo_id = 2 ** 64 - 1, gitcall.repository_id(self.repo)
        sized = helper.Away("", "0" * 12, repo_id, "a:1", wide, wide, wide, wide, "main", "main", "")
        with patch.object(helper, "_recipe", return_value=short_recipe):
            sample = helper.piece(sized, f"{wide}/{wide}", "true #")
            obs_len = len(os.fsencode(sample.observed()[0][-1]))
            too_big = "true #" + "x" * (helper.MAX_ARG_STRLEN - obs_len)
            self.assertLess(len(os.fsencode(helper.piece(sized, f"{wide}/{wide}", too_big)[-1])),
                            helper.MAX_ARG_STRLEN)
            declined, why = helper.start(1, 512, self.repo, lambda _: None, too_big)
            self.assertIsNone(declined)
            self.assertIn("MAX_ARG_STRLEN", why)

        # Ordinary setup budgets without drawing a live notice token, and `.observed()` reuses
        # the script snapshot from `helper.piece()` even if `mac.sh` grows on disk afterward.
        tools = shutil.copytree(helper.TOOLS, self.fake / "tools")
        real_hex = helper.secrets.token_hex
        flaky_hex = lambda size: (_ for _ in ()).throw(OSError("no token")) if size == 8 else real_hex(size)
        with patch.object(helper, "TOOLS", tools), patch.object(helper.secrets, "token_hex", flaky_hex):
            started, why = helper.start(1, 512, self.repo, lambda _: None, "true #")
            self.assertIsNotNone(started, why)
            helper.finish(started)
            base_line = helper.piece(started._replace(cpus=wide, memory_mb=wide),
                                     f"{wide}/{wide}", "true #")[-1]
            near_limit = "true #" + "x" * (helper.MAX_ARG_STRLEN - 1 - len(os.fsencode(base_line)))
            started, why = helper.start(1, 512, self.repo, lambda _: None, near_limit)
            self.assertIsNotNone(started, why)
            helper.finish(started)
            built = helper.piece(started, "1/1", near_limit)
        with (tools / "mac.sh").open("a") as fh:
            fh.write("\n# updated helper documentation\n" * 24)
        obs_after, _ = built.observed()
        self.assertLessEqual(len(os.fsencode(obs_after[-1])), len(os.fsencode(built[-1])))
        self.assertLess(len(os.fsencode(obs_after[-1])), helper.MAX_ARG_STRLEN)

    def test_piece_log_recognizes_fragmented_notice_and_preserves_channels(self):
        away = helper.Away("acme-mac", "key", "acme", NEW, 1, 2, 512, 1, "", "", "")
        cmd = helper.piece(away, "1/1", ":")
        _, notice = cmd.observed()
        read = os.read

        def collect(out, err=b"", *, step=None, interrupts=0, on_child=None, code=0):
            prog = f"import os; os.write(1, {out!r}); os.write(2, {err!r}); os._exit({code})"
            seen, hits = [], [interrupts]

            def flaky_read(fd, size):
                if hits[0] > 0:
                    hits[0] -= 1
                    raise InterruptedError
                return read(fd, min(size, step) if step else size)

            with subprocess.Popen([sys.executable, "-c", prog],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                proc.wait(timeout=10)
                with patch.object(os, "read", flaky_read):
                    logged = b"".join(cmd.log(proc, notice, on_child or seen.append))
                return seen, logged, proc.pid

        banner = b"node-a\x02\x1b[0m" + notice[1:-1]
        for label, out, err, expected, count in (
                ("banner+notice+tail", banner + notice + b"tail", b"err\0" + notice,
                 banner + b"tail" + b"err\0" + notice, 1),
                ("leading bare NUL", b"\0" + notice, b"", b"\0", 1),
                ("one-use notice", notice + notice, b"", notice, 1),
                ("bare NUL only", b"\0", b"", b"\0", 0),
                ("malformed frame", b"\0" + notice[1:6] + b"\n", b"", b"\0" + notice[1:6] + b"\n", 0),
                ("truncated at EOF", b"pre" + notice[:7], b"err", b"pre" + notice[:7] + b"err", 0),
                ("stderr copy only", b"hi", b"\0\xff" + notice, b"hi\0\xff" + notice, 0),
                ("transport rejection", b"", b"ssh: refused\n", b"ssh: refused\n", 0)):
            for step in (None, 3):
                with self.subTest(case=label, step=step):
                    seen, logged, pid = collect(out, err, step=step, interrupts=2 if step else 0,
                                                code=255 if label == "transport rejection" else 0)
                    self.assertEqual((seen, logged), ([pid] if count else [], expected))

        # Split at an unterminated banner: banner logs immediately without waiting for notice or
        # reordering behind stderr; mismatch flushes before EOF; truncated flushes at EOF.
        for mode in ("complete", "mismatch", "truncated"):
            with self.subTest(split=mode):
                prog = (f"import os, sys\n"
                        f"os.write(1, {banner[:6]!r}); sys.stdin.readline()\n"
                        f"os.write(1, {banner[6:] + notice[:5]!r}); sys.stdin.readline()\n"
                        f"os.write(2, b': warn\\n'); sys.stdin.readline()\n"
                        f"if {mode!r} == 'complete': os.write(1, {notice[5:]!r})\n"
                        f"elif {mode!r} == 'mismatch': os.write(1, b'X'); sys.stdin.readline()\n"
                        f"os._exit(0 if {mode!r} == 'complete' else 255)\n")
                seen = []
                with subprocess.Popen([sys.executable, "-c", prog], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                    it = cmd.log(proc, notice, seen.append)
                    self.assertEqual(next(it), banner[:6])
                    proc.stdin.write(b"1\n"); proc.stdin.flush()
                    self.assertEqual(next(it), banner[6:])
                    self.assertEqual(seen, [])
                    proc.stdin.write(b"2\n"); proc.stdin.flush()
                    self.assertEqual(next(it), b": warn\n")
                    self.assertEqual(seen, [])
                    proc.stdin.write(b"3\n"); proc.stdin.flush()
                    if mode == "mismatch":
                        self.assertEqual(next(it), notice[:5] + b"X")
                        proc.stdin.write(b"4\n"); proc.stdin.flush()
                        self.assertEqual(b"".join(it), b"")
                    else:
                        self.assertEqual(b"".join(it), b"" if mode == "complete" else notice[:5])
                    proc.wait(timeout=10)
                    self.assertEqual(seen, [proc.pid] if mode == "complete" else [])

        # Ordinary display callback errors never disrupt the log; stops always propagate.
        hits = []
        def bad_display(pid):
            hits.append(pid)
            raise OSError("display down")
        _, logged, pid = collect(b"pre" + notice + b"post", b"err", on_child=bad_display)
        self.assertEqual((hits, logged), ([pid], b"preposterr"))
        for stop in (record.StopRequested, gitcall.Stopped, KeyboardInterrupt):
            with self.subTest(stop=stop), self.assertRaises(stop):
                collect(notice, on_child=lambda _: (_ for _ in ()).throw(stop("stop")))

        # Closing stderr before stdout still strips the notice on the remaining pipe.
        prog = f"import os; os.close(2); os.write(1, b'pre'+{notice!r}+b'post')"
        with subprocess.Popen([sys.executable, "-c", prog],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            seen = []
            logged = b"".join(cmd.log(proc, notice, seen.append))
            proc.wait(timeout=10)
            self.assertEqual((seen, logged), ([proc.pid], b"prepost"))

    def test_piece_log_polls_high_descriptors_and_retries_transient_poller_errors(self):
        away = helper.Away("acme-mac", "key", "acme", NEW, 1, 2, 512, 1, "", "", "")
        cmd = helper.piece(away, "1/1", ":")
        _, notice = cmd.observed()
        real_poll, real_read = select.poll, os.read

        def flaky_poller(mode, exc=MemoryError):
            left = [1]
            class Flaky:
                def __init__(self):
                    if mode == "create" and left:
                        left.pop()
                        raise exc("create")
                    self._p = real_poll()
                def register(self, *args):
                    if mode == "register" and left:
                        left.pop()
                        raise exc("register")
                    return self._p.register(*args)
                def poll(self, *args):
                    if mode == "wait" and left:
                        left.pop()
                        raise exc("wait")
                    if mode == "intr" and left:
                        left.pop()
                        raise InterruptedError
                    return self._p.poll(*args)
                def __getattr__(self, name):
                    return getattr(self._p, name)
            return Flaky

        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        fds = []
        try:
            if hard == resource.RLIM_INFINITY or hard >= 1100:
                if soft < 1100:
                    resource.setrlimit(resource.RLIMIT_NOFILE, (1100, hard))
                while not fds or fds[-1] < 1024:
                    fds.append(os.open(os.devnull, os.O_RDONLY))
            code = f"import os; os.write(1, b'node-a'+{notice!r}); os.write(2, b'log\\x00'+{notice!r})"
            for mode in ("create", "register", "wait", "intr"):
                with self.subTest(mode=mode), subprocess.Popen(
                        [sys.executable, "-c", code],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                    if fds:
                        self.assertGreater(proc.stdout.fileno(), 1024)
                        self.assertGreater(proc.stderr.fileno(), 1024)
                    proc.wait(timeout=10)
                    seen = []
                    with (patch.object(select, "poll", flaky_poller(mode)),
                          patch.object(select, "select", side_effect=AssertionError("no select")),
                          patch.object(os, "read", lambda fd, n: real_read(fd, min(n, 3)))):
                        logged = b"".join(cmd.log(proc, notice, seen.append))
                    self.assertEqual((seen, logged), ([proc.pid], b"node-alog\x00" + notice))

            # Persistent poller errors and stops never loop forever or get masked.
            for mode in ("create", "register", "wait"):
                for exc in (record.StopRequested, gitcall.Stopped, KeyboardInterrupt):
                    with self.subTest(mode=mode, exc=exc), subprocess.Popen(
                            [sys.executable, "-c", "pass"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                        proc.wait(timeout=10)
                        with patch.object(select, "poll", flaky_poller(mode, exc)), self.assertRaises(exc):
                            b"".join(cmd.log(proc, notice, lambda _: None))
            with subprocess.Popen([sys.executable, "-c", "pass"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                proc.wait(timeout=10)
                with patch.object(select, "poll", side_effect=MemoryError("boom")), \
                        self.assertRaises(MemoryError):
                    b"".join(cmd.log(proc, notice, lambda _: None))
        finally:
            for fd in fds:
                os.close(fd)
            resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
        self.assertEqual(resource.getrlimit(resource.RLIMIT_NOFILE), (soft, hard))

    def _piece(self, memory=512):
        return helper.piece(helper.Away("acme-mac", "key", "acme", NEW, 1, 2, memory, 1, "", "", ""), "1/1", ":")

    def test_worker_limited_announces_on_locked_admission_and_keeps_ordinary_launches(self):
        for path in ("key/image", "mirrors/acme"):
            (self.root / path).mkdir(parents=True)
        (self.root / "key/image/name").write_text(f"{NEW}\n")
        (self.fake / "ssh").write_text('#!/bin/bash\necho $$ >"$FAKE/pid"; umask 077; exec bash -c "$2"\n')
        container = self.fake / "container"
        container.write_text(container.read_text().replace(
            '"run "*) ',
            '"run "*) i=0; while [ ! -e "$FAKE/seen" ] && [ $i -lt 200 ]; do sleep 0.05; i=$((i+1)); done\n'
            '  printf "mac\\000out\\n"; printf "err\\n" >&2; exit 7\n  '))

        def lock(fh, timeout=5):
            deadline = time.monotonic() + timeout
            while True:
                try: fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB); return
                except BlockingIOError:
                    self.assertLess(time.monotonic(), deadline, "vms.lock still held")
                    time.sleep(0.02)

        for memory, code, chosen in ((999999, helper.FULL, False), (512, 7, False),
                                     (999999, helper.FULL, True), (512, 7, True)):
            events, path = [], self.fake / f"chosen-{memory}.log"
            (self.fake / "seen").unlink(missing_ok=True)
            def waiting():
                events.append("waiting")
                if chosen:
                    raise OSError("display unavailable")
            def admitted(pid):
                events.append((pid, os.getpgid(pid))); (self.fake / "seen").touch()
                raise OSError("display unavailable")
            with ((self.root / "vms.lock").open("a") as hold, ThreadPoolExecutor(1) as pool,
                  (path.open("ab", buffering=0) if chosen else io.BytesIO()) as out):
                log = piece_activity.chosen_output(out)
                contents = path.read_bytes if chosen else out.getvalue
                lock(hold)
                job = pool.submit(worker.limited, self._piece(memory), 30, output=log, stderr=subprocess.STDOUT,
                                  on_child=admitted, on_wait=waiting, on_spawn=lambda: events.append("spawn"))
                try:
                    deadline = time.monotonic() + 15
                    while not ("spawn" in events and any((self.root / "key").glob("*.admit"))):
                        if job.done():
                            self.fail(f"exited while locked: {job.result()!r} {contents()!r}")
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.02)
                    before = list(events)
                finally:
                    fcntl.flock(hold, fcntl.LOCK_UN)
                result = job.result(timeout=15)
                self.assertFalse(out.closed)
                self.assertEqual(contents(), b"" if code == helper.FULL else b"mac\x00out\nerr\n")
            pid = int((self.fake / "pid").read_text())
            self.assertEqual((before, result), (["waiting", "spawn"], (code, "", False)))
            self.assertEqual(events, before if code == helper.FULL else [*before, (pid, pid)])

        # Wait for mac.sh's background lock holder to exit before temp cleanup, then check ordinary paths.
        with (self.root / "vms.lock").open("a") as hold:
            lock(hold)
        (self.fake / "ssh").write_text(
            '#!/bin/bash\neval "set -- $2"; printf "%s\\000out\\n" "$7"; printf "err\\n" >&2\n')
        for cmd, want, kw, want_log in (
                (["bash", "-c", "printf ok"], ["child", "spawn"], {"stderr": subprocess.STDOUT}, b"ok"),
                (self._piece(), ["child", "spawn"], {"stderr": subprocess.DEVNULL}, NEW.encode() + b"\x00out\n"),
                (self._piece(), ["spawn"], {"stderr": subprocess.STDOUT}, NEW.encode() + b"\x00out\nerr\n")):
            order, log = [], io.BytesIO()
            cb = (lambda _: order.append("child")) if "child" in want else None
            worker.limited(cmd, 15, output=log, on_child=cb, on_spawn=lambda: order.append("spawn"), **kw)
            self.assertEqual((order, log.getvalue()), (want, want_log))

    def test_chosen_helpers_share_the_ordinary_descriptor_budget(self):
        _, notice = self._piece().observed()
        diagnostic = b"ssh:\xff\0" + notice
        refused, admitted = self.fake / "refused", self.fake / "admitted"
        events = []

        def run(path, out, spawn):
            # The first stdout read can only contain a banner and part of the frame.
            # Even a complete copy on stderr cannot admit the other client.
            start, end = (notice[:5], notice[5:]) if path == admitted else (b"", b"")
            prog = (f"import os, time\n"
                    f"os.write(1, {b'node-a' + start!r})\n"
                    f"while os.stat({str(path)!r}).st_size < 6: time.sleep(.01)\n"
                    f"os.write(2, {diagnostic!r})\n"
                    f"os.write(1, {end!r})\n"
                    f"os._exit({7 if path == admitted else helper.FULL})")
            argv = [sys.executable, "-c", prog]
            cmd = self._piece()
            with patch.object(cmd, "observed", return_value=(argv, notice)):
                return worker.limited(cmd, 15, activity=path, output=piece_activity.chosen_output(out),
                                      stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                                      on_child=lambda _: events.append(path), on_spawn=spawn)

        def fill():
            # Two stdout readers leave four slots from the second launch. Siblings
            # take them all before either client can have its banner logged.
            for _ in range(4):
                files.enter_context(open(os.devnull, "rb"))
            with self.assertRaises(OSError) as exc:
                files.enter_context(open(os.devnull, "rb"))
            self.assertEqual(exc.exception.errno, errno.EMFILE)

        def sibling():
            result = pool.submit(run, admitted, second, fill).result(timeout=20)
            self.assertEqual(result, (7, "", False))

        with (refused.open("ab", buffering=0) as first, admitted.open("ab", buffering=0) as second,
              descriptors(6), ExitStack() as files, ThreadPoolExecutor(1) as pool):
            self.assertEqual(run(refused, first, sibling), (helper.FULL, "", False))
            self.assertFalse(first.closed or second.closed)
        self.assertEqual(events, [admitted])
        for path in (refused, admitted):
            self.assertEqual(path.read_bytes(), b"node-a" + diagnostic)

    def test_worker_limited_ctrl_c_on_either_side_of_fork(self):
        fork = subprocess._fork_exec
        cmd, argv = self._piece(), ["true"]

        def interrupt(*args):
            if before:
                signal.raise_signal(signal.SIGINT)
            pid = fork(*args)
            started.append(pid)
            if not before:
                signal.raise_signal(signal.SIGINT)   # Popen doesn't have the PID yet
            return pid

        # Leave exactly enough descriptors for the launch pipes, including
        # the ordinary fallback when the observed helper needs too many.
        for target, free in ((cmd, 6), (cmd, 4), (argv, 4)):
            for before in (True, False):
                started = []
                with descriptors(free), patch.object(cmd, "observed", return_value=(argv, b"notice")), \
                        patch.object(subprocess, "_fork_exec", interrupt), self.assertRaises(KeyboardInterrupt):
                    worker.limited(target, 10, output=io.BytesIO(), stderr=subprocess.STDOUT,
                                   on_child=lambda _: None)
                for pid in started:
                    with self.assertRaises(ChildProcessError):
                        os.waitpid(pid, 0)
                self.assertEqual(len(started), 0 if before else 1)

    def test_worker_limited_adopting_another_threads_child_does_not_defer_ctrl_c(self):
        resumed = []
        with ThreadPoolExecutor(1) as pool:
            sibling = pool.submit(subprocess.Popen, ["true"]).result()
            self.addCleanup(sibling.wait)

            def interrupt(event, *args):
                if event == "subprocess.Popen":
                    pool.shutdown()
                    signal.raise_signal(signal.SIGINT)
                    resumed.append(event)

            with patch.object(sys, "audit", interrupt), self.assertRaises(KeyboardInterrupt):
                worker.limited(["true"], 10)
        self.assertFalse(resumed)

    def test_worker_limited_reaps_a_child_interrupted_inside_popen(self):
        read = os.read
        handler = signal.getsignal(signal.SIGINT)
        profile = sys.getprofile()
        cmd, sleep = self._piece(), ["sleep", "30"]

        class Interrupt(subprocess.Popen):
            def __init__(self, *args, **kwargs):
                def interrupt(fd, size):
                    data = read(fd, size)
                    if not data and self.pid:   # EOF on the exec-status pipe
                        children.append(self)
                        profiles.append(sys.getprofile())
                        signal.raise_signal(signal.SIGINT)
                    return data

                with patch.object(os, "read", interrupt):
                    super().__init__(*args, **kwargs)

        def launch(*_):
            worker.limited(target, 10, cwd=self.fake if tracing else None, output=io.BytesIO(),
                           stderr=subprocess.STDOUT, on_child=lambda _: None,
                           on_spawn=lambda: self.fail("spawn announced"))

        # A check at a debugger prompt runs inside a trace callback, where
        # CPython suppresses nested profiling events.
        for target, tracing in ((cmd, False), (sleep, False), (cmd, True), (sleep, True)):
            children, profiles = [], []
            try:
                with patch.object(subprocess, "Popen", Interrupt), \
                        patch.object(cmd, "observed", return_value=(sleep, b"notice")), \
                        self.assertRaises(KeyboardInterrupt):
                    if tracing:
                        previous = sys.gettrace()
                        try:
                            sys.settrace(launch)
                            (lambda: None)()
                        finally:
                            sys.settrace(previous)
                    else:
                        launch()
                child, = children
                self.assertIsNotNone(child.returncode)
                self.assertTrue(child.stdout.closed)
                if child.stderr is not None:
                    self.assertTrue(child.stderr.closed)
                self.assertIs(signal.getsignal(signal.SIGINT), handler)
                self.assertEqual(profiles, [profile])
                self.assertIs(sys.getprofile(), profile)
            finally:
                for child in children:
                    child.kill()
                    child.wait()

    def test_worker_limited_fallback_stops_failed_transport_and_no_retry(self):
        cmd = self._piece()
        _, notice = cmd.observed()
        (self.fake / "ssh").write_text(
            '#!/bin/bash\necho run >>"$FAKE/calls"\neval "set -- $2"\necho "$7"; exit 9\n')
        real_pipe, real_open, pipe_n, open_n = os.pipe, io.open, [0], [0]
        def enomem_pipe():
            pipe_n[0] += 1
            if pipe_n[0] == 2: raise OSError(errno.ENOMEM, "no pipe mem")
            return real_pipe()
        def oom_stderr(*a, **kw):
            open_n[0] += 1
            if open_n[0] == 2:
                if a and isinstance(a[0], int): os.close(a[0])
                raise MemoryError("stderr buffer")
            return real_open(*a, **kw)
        for ctx in (patch.object(cmd, "observed", side_effect=OSError("no token")),
                    patch.object(select, "poll", side_effect=MemoryError("poll")),
                    descriptors(4), patch.object(os, "pipe", enomem_pipe),
                    patch.object(io, "open", oom_stderr)):
            pipe_n[0] = open_n[0] = 0
            log, events = io.BytesIO(), []
            (self.fake / "calls").unlink(missing_ok=True)
            with ctx:
                result = worker.limited(cmd, 10, output=log, stderr=subprocess.STDOUT,
                                        on_child=events.append, on_wait=lambda: events.append("waiting"))
            self.assertEqual((result, log.getvalue(), events, (self.fake / "calls").read_text()),
                             ((9, "", False), f"{NEW}\n".encode(), [], "run\n"))

        # Post-fork ENOMEM on Popen's exec-status read propagates without retrying the launched child.
        (self.fake / "calls").unlink(missing_ok=True)
        real_read, post_fork, children, forked_pids = os.read, [], [], []
        class Track(subprocess.Popen):
            def __init__(self, *a, **kw):
                try: super().__init__(*a, **kw)
                except BaseException:
                    if getattr(self, "pid", None): forked_pids.append(self.pid)
                    raise
                children.append(self)
        def errpipe_enomem(fd, n):
            if n == 50000 and not post_fork:
                post_fork.append(fd); raise OSError(errno.ENOMEM, "exec status read")
            return real_read(fd, n)
        with patch.object(subprocess, "Popen", Track), patch.object(os, "read", errpipe_enomem), \
                self.assertRaises(OSError) as err:
            worker.limited(cmd, 10, output=io.BytesIO(), stderr=subprocess.STDOUT, on_child=lambda _: None)
        self.assertEqual((err.exception.errno, len(forked_pids)), (errno.ENOMEM, 1))
        deadline = time.monotonic() + 5
        try:
            while os.waitpid(forked_pids[0], os.WNOHANG)[0] == 0:
                self.assertLess(time.monotonic(), deadline); time.sleep(0.01)
        except ChildProcessError: pass
        self.assertEqual((self.fake / "calls").read_text(), "run\n")

        # Non-pipe launch errors never fall back or retry; failed transport preserves diagnostics.
        with patch.object(subprocess, "Popen", side_effect=FileNotFoundError(errno.ENOENT, "no ssh")) as popen, \
                self.assertRaises(FileNotFoundError):
            worker.limited(cmd, 10, output=io.BytesIO(), stderr=subprocess.STDOUT, on_child=lambda _: None)
        self.assertEqual(popen.call_count, 1)
        err_log = self.fake / "transport.log"
        bad_ssh = [sys.executable, "-c",
                   f"import os, pathlib, time; p = pathlib.Path({str(err_log)!r}); d = time.monotonic() + 5\n"
                   f"os.write(1, b'banner'+{notice[:6]!r})\n"
                   f"while (not p.exists() or p.stat().st_size < 6) and time.monotonic() < d: time.sleep(.01)\n"
                   f"os.write(2, b'ssh: fail\\n')\n"
                   f"while p.stat().st_size < 16 and time.monotonic() < d: time.sleep(.01)\nos._exit(255)\n"]
        events = []
        with err_log.open("wb") as out, patch.object(cmd, "observed", return_value=(bad_ssh, notice)):
            result = worker.limited(cmd, 10, output=out, stderr=subprocess.STDOUT, on_child=events.append)
        self.assertEqual((result, events, err_log.read_bytes()),
                         ((255, "", False), [], b"bannerssh: fail\n" + notice[:6]))
        # Stops before launch propagate without fallback; post-launch errors/stops never retry and reap child + pipes.
        for target in ((cmd, "observed"), (select, "poll")):
            for error in (record.StopRequested, gitcall.Stopped):
                with patch.object(*target, side_effect=error), self.assertRaises(error):
                    worker.limited(cmd, 10, output=io.BytesIO(), stderr=subprocess.STDOUT, on_child=lambda _: None)

        sleep_ssh = [sys.executable, "-c", f"import os, time; os.write(1, {notice!r}); time.sleep(30)"]
        real_poll = select.poll
        def bad_reg(action):
            class BadPoll:
                def __init__(self): self._p = real_poll()
                def register(self, *a): action()
                def __getattr__(self, name): return getattr(self._p, name)
            return patch.object(select, "poll", BadPoll)
        for exc, setup in (
                (record.StopRequested, ExitStack), (gitcall.Stopped, ExitStack),
                (MemoryError, lambda: bad_reg(lambda: (_ for _ in ()).throw(MemoryError("reg")))),
                (KeyboardInterrupt, lambda: bad_reg(lambda: signal.raise_signal(signal.SIGINT)))):
            children.clear()
            on_child = (lambda _p, e=exc: (_ for _ in ()).throw(e("stop"))) if exc in (record.StopRequested, gitcall.Stopped) else (lambda _p: None)
            with patch.object(subprocess, "Popen", Track), \
                    patch.object(cmd, "observed", return_value=(sleep_ssh, notice)), setup(), self.assertRaises(exc):
                worker.limited(cmd, 10, output=io.BytesIO(), stderr=subprocess.STDOUT, on_child=on_child)
            self.assertEqual((len(children), children[0].poll() is not None,
                              children[0].stdout.closed, children[0].stderr.closed), (1, True, True, True))

        # SIGINT on return from piece_activity.launch still kills, reaps and closes pipes.
        def hit_launch(frame, event, _arg):
            if event == "line" and frame.f_globals is vars(helper.piece_activity) and children:
                signal.raise_signal(signal.SIGINT)
            return hit_launch
        for target in (cmd, [sys.executable, "-c", "import time; time.sleep(30)"]):
            children.clear()
            with patch.object(subprocess, "Popen", Track), \
                    patch.object(cmd, "observed", return_value=(sleep_ssh, notice)), \
                    self.assertRaises(KeyboardInterrupt):
                sys.settrace(hit_launch)
                try:
                    worker.limited(target, 10, output=io.BytesIO(), stderr=subprocess.STDOUT, on_child=lambda _: None)
                finally:
                    sys.settrace(None)
            self.assertEqual((len(children), children[0].poll() is not None, children[0].stdout.closed,
                              children[0].stderr is None or children[0].stderr.closed), (1, True, True, True))

    def test_worker_limited_watchdog_counts_banners_and_stops_silent_pieces(self):
        cmd, log, go = self._piece(), self.fake / "log", self.fake / "go"
        _, notice = cmd.observed()
        banner, owner = b"node-a\x02\x1b[0m" + notice[1:-1], threading.current_thread()

        # Silent before admission: watchdog stops ssh without announcing.
        events, reasons, ticks = [], [], [0]
        def silent_clock():
            if threading.current_thread() is not owner:
                ticks[0] += 1
                if ticks[0] > 1: return 20.0
            return 0.0
        with (log.open("wb") as out, patch.object(worker, "ACTIVITY_POLL", 0.01),
              patch.object(worker.time, "monotonic", silent_clock),
              patch.object(cmd, "observed", return_value=([sys.executable, "-c", "import time; time.sleep(30)"], notice))):
            result = worker.limited(cmd, 100, silence=10, activity=log, output=out, stderr=subprocess.STDOUT,
                                    on_child=events.append, on_timeout=lambda why, _pid: reasons.append(why))
        self.assertEqual((result, reasons, events), ((worker.TIMEOUT, "", True), ["silence"], []))

        # Banner resets silence; stripped notice writes nothing so post-admission silence still fires.
        events, reasons, phase = [], [], [0]
        def banner_clock():
            if threading.current_thread() is owner: return 0.0
            if events: return 25.0
            if phase[0] == 0 and log.exists() and log.stat().st_size == len(banner):
                phase[0] = 1; return 8.0
            if phase[0]: go.touch(); return 14.0
            return 8.0
        prog = (f"import os, pathlib, time; os.write(1, {banner!r}); d = time.monotonic() + 10\n"
                f"while not pathlib.Path({str(go)!r}).exists() and time.monotonic() < d: time.sleep(.01)\n"
                f"os.write(1, {notice!r}); time.sleep(30)\n")
        with (log.open("wb") as out, patch.object(worker, "ACTIVITY_POLL", 0.01),
              patch.object(worker.time, "monotonic", banner_clock),
              patch.object(cmd, "observed", return_value=([sys.executable, "-c", prog], notice))):
            result = worker.limited(cmd, 100, silence=10, activity=log, output=out, stderr=subprocess.STDOUT,
                                    on_child=events.append, on_timeout=lambda why, _pid: reasons.append(why))
        self.assertEqual((result, reasons, len(events), log.read_bytes()),
                         ((worker.TIMEOUT, "", True), ["silence"], 1, banner))


if __name__ == "__main__":
    unittest.main()
