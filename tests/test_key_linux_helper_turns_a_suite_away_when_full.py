"""A Linux suite helper admits a suite at its `prepare` while a quarter of the machine is spare,
counting half of it for each suite admitted whose first piece does not run yet. Idle cores can
return before the minute average falls. One image's build holds up no other's.

Black-box, as tests/test_key_helper_on_linux.py: tools/helper's script runs here as ak sends it,
in a HOME of its own, with the machine's programs first on PATH: four CPUs, each counting twice
as a piece holds half what it is given, 64 GiB, a fake docker and the last minute's load.
"""

import fcntl
import io
import os
from pathlib import Path
import select
import subprocess
import tarfile
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools" / "helper"
IMAGE = "ak-helper-acme:0123456789ab"
OTHER = "ak-helper-widgets:ba9876543210"

# docker, as tools/helper/linux.sh asks it: images and containers are files under the machine's
# `docker`, a container's holding the CPUs and bytes it was given; one `run` leaves `asked`,
# starts once `starting` is gone and runs while `live`; with `together`, a build ends once another
# has started.
DOCKER = r"""#!/bin/bash
cd "$(dirname "$0")/../docker" || exit 1
case $1 in
info) echo info >>calls ;;
build)    # build -q -t IMAGE -f RECIPE CONTEXT
  : >"started-$4"
  while [ -e together ] && [ "$(ls started-* | wc -l)" -lt 2 ]; do sleep 0.1; done
  touch "images/$4" ;;
image) [ "$2" != inspect ] || [ -e "images/$3" ] ;;
run) : >asked; while [ -e starting ]; do sleep 0.1; done
  if [ -e live ]; then
    while [ "$#" -gt 0 ]; do
      case $1 in --name) name=$2 ;; --cpus) cpus=$2 ;; --memory) mib=${2%m} ;; esac
      shift
    done
    echo "${cpus}000000000 $((mib * 1048576))" >"containers/$name"
    while [ -e live ]; do sleep 0.1; done
    rm "containers/$name"
  fi ;;
ps) echo ps >>calls
  ls containers
  if [ -x on-ps ]; then mv on-ps on-ps.ran && ./on-ps.ran; fi ;;
inspect)    # inspect --format FORMAT NAME...: an unknown container fails it, as docker's does
  echo inspect >>calls
  if [ -x on-inspect ]; then mv on-inspect on-inspect.ran && ./on-inspect.ran; fi
  if [ -f reply ]; then
    cat reply
    [ ! -e failed ]
    exit
  fi
  for name in "${@:4}"; do
    if [[ -f ending && $name == old-* ]]; then rm "containers/$name"; exit 1; fi
    read -r cpus bytes <"containers/$name" || exit 1
    if [ -f NanoCpus ]; then cpus=$(cat NanoCpus); fi
    if [ -f Memory ]; then bytes=$(cat Memory); fi
    case $3 in
      '{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}') echo "$cpus $bytes" ;;
      '{{.HostConfig.NanoCpus}}') echo "$cpus" ;;
      '{{.HostConfig.Memory}}') echo "$bytes" ;;
      '{{.State.Running}}') echo true ;;
      *) exit 1 ;;
    esac
  done
  if [ -x after-inspect ]; then mv after-inspect after-inspect.ran && ./after-inspect.ran; fi ;;
esac
"""

# its last minute's load, as `uptime` says it, is the machine's `load` file
MACHINE = {"docker": DOCKER, "nproc": "#!/bin/sh\necho 4\n",
           "free": "#!/bin/sh\nprintf '%s\\n' '  total used' 'Mem: 65536 1024'\n",
           "uptime": '#!/bin/sh\necho " 05:00:00 up 1 day,  load average: $(cat "${0%/*}/../load")"\n'}


def stat(user=100, idle=100, wait=0, running=2, cpus=(0, 1, 2, 3)):
    return (f"cpu  {user} 0 0 {idle} {wait} 0 0 0 0 0\n"
            + "".join(f"cpu{i} 25 0 0 25 0 0 0 0 0 0\n" for i in cpus)
            + f"intr 123 0 0\nprocs_running {running}\nprocs_blocked 0\n")


class LinuxHelperTurnsASuiteAway(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-linux-helper-")
        self.addCleanup(tmp.cleanup)
        self.machine = Path(tmp.name)
        self.root = self.machine / "home/.agentkit-helper"
        for directory in ("home", "bin", "docker/images", "docker/containers", "repo"):
            (self.machine / directory).mkdir(parents=True)
        for name, text in MACHINE.items():
            (self.machine / "bin" / name).write_text(text)
            (self.machine / "bin" / name).chmod(0o755)
        (self.machine / "load").write_text("0.00, 0.00, 0.00")
        repo = self.machine / "repo"
        git = ["env", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_NOSYSTEM=1", "git", "-C",
               str(repo), "-c", "user.name=acme", "-c", "user.email=a@acme.test"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "start"], check=True)
        subprocess.run([*git, "bundle", "create", "-q", "repo.bundle", "HEAD"], check=True)
        self.parcel = io.BytesIO()
        with tarfile.open(fileobj=self.parcel, mode="w") as tar:
            for name, data in (("image/Containerfile", b"FROM docker.io/library/alpine:3.20\n"),
                               ("heads", subprocess.run([*git, "rev-parse", "HEAD"], check=True,
                                                        capture_output=True).stdout),
                               ("repo.bundle", (repo / "repo.bundle").read_bytes())):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))

    def helper(self, verb, *args):
        script = ((TOOLS.parent / "machine.sh").read_text()
                  + (TOOLS / "linux.sh").read_text() + (TOOLS / "mac.sh").read_text())
        script = script.replace("/sys/class/power_supply", str(self.machine / "power_supply"))
        script = script.replace("/proc/stat", str(self.machine / "stat"))
        return subprocess.run(
            ["bash", "-c", script, "mac.sh", verb, *args], input=self.parcel.getvalue(),
            capture_output=True, timeout=60,
            env={"HOME": str(self.machine / "home"),
                 "PATH": f"{self.machine / 'bin'}:/usr/bin:/bin"})

    def readings(self):
        probe = self.helper("probe")
        self.assertEqual(probe.returncode, 0, probe.stderr)
        return dict(line.split() for line in probe.stdout.decode().splitlines())

    def probe(self):
        """(CPUs spare for a suite, the most one gets), as `probe` answers."""
        readings = self.readings()
        return float(readings["cpus"]) - float(readings["load"]), float(readings["cpus"])

    def offer(self):
        readings = self.readings()
        return float(readings["cpus"]) - float(readings["load"]), int(readings["room_mb"])

    def prepare(self, key, *reservation):
        return self.helper("prepare", key, IMAGE, "acme", *reservation).returncode

    def running(self, name, cpus, gib=1):
        """A piece of another suite runs there, given `cpus` CPUs and `gib` GiB."""
        (self.machine / "docker/containers" / name).write_text(f"{cpus}000000000 {gib << 30}\n")

    def arm(self, hook, script):
        path = self.machine / "docker" / hook
        path.write_text("#!/bin/bash\n" + script)
        path.chmod(0o755)

    def interval(self, before=stat(), after=stat(140, 460)):
        (self.machine / "stat").write_text(before)
        (self.machine / "next").write_text(after)
        self.arm("on-ps", "mv ../next ../stat\n")

    def test_two_suites_keep_memory_for_their_first_pieces(self):
        def together(second):
            with ThreadPoolExecutor() as pool:
                suites = [pool.submit(self.prepare, key, "", "", mib)
                          for key, mib in (("a", "32768"), ("b", second))]
                return [suite.result() for suite in suites]

        codes = together("32768")
        self.assertCountEqual(codes, [0, 252])
        winner, loser = ("a", "b") if codes[0] == 0 else ("b", "a")
        self.assertFalse((self.root / loser / "heads").exists())
        self.assertEqual(self.readings()["room_mb"], "26214")
        self.assertEqual(self.prepare(winner, "", "", "32768"), 0)
        self.assertEqual(self.readings()["room_mb"], "26214")
        self.assertEqual(self.helper("finish", winner).returncode, 0)
        self.assertEqual(self.readings()["room_mb"], "58982")
        self.assertEqual(together("24576"), [0, 0])
        self.assertEqual(self.readings()["room_mb"], "1638")
        for key in ("a", "b"):
            os.utime(self.root / key / "reserved", (0, 0))
        self.assertEqual(self.readings()["room_mb"], "58982")

    def piece(self, key):
        return self.helper("run", key, IMAGE, f"ak-{key}-1-1", "2", "32768", "acme")

    def test_a_suite_can_finish_as_its_reservation_is_read(self):
        self.assertEqual(self.prepare("a", "1", "", "1024"), 0)
        # A tree goes between find listing its reservation and the reader opening it.
        awk = self.machine / "bin/awk"
        awk.write_text('#!/bin/bash\nfor path; do\n'
                       '  if [ "$path" = "$ROOT/b/reserved" ]; then rm -rf "$ROOT/b"; fi\n'
                       'done\nexec /usr/bin/awk "$@"\n')
        awk.chmod(0o755)
        for verb, call, expected in (
                ("probe", lambda: self.readings()["room_mb"], "57958"),
                ("prepare", lambda: self.prepare("c", "1", "", "1024"), 0),
                ("run", lambda: self.piece("a").returncode, 0)):
            with self.subTest(verb=verb):
                self.assertEqual(self.prepare("b", "1", "", "32768"), 0)
                self.assertEqual(call(), expected)
                self.assertFalse((self.root / "b").exists())

    def test_only_a_suites_own_regular_file_reserves_room(self):
        self.assertEqual(self.prepare("a", "1", "", "32768"), 0)
        claim = self.root / "a/reserved"
        (self.root / "b").mkdir()
        (self.root / "b/reserved").symlink_to(claim)
        (self.root / "linked").symlink_to(claim.parent)
        (self.root / "a/image/reserved").write_bytes(claim.read_bytes())
        self.assertEqual(self.readings()["room_mb"], "26214")
        self.assertEqual(self.prepare("c", "", "", "24576"), 0)

    def test_an_inaccessible_sibling_does_not_hide_other_reservations(self):
        self.assertEqual(self.prepare("a", "5", "", "32768"), 0)
        busy = self.root / "busy"
        busy.mkdir(mode=0)
        self.addCleanup(busy.chmod, 0o700)
        self.assertEqual(self.probe(), (3, 4))
        self.assertEqual(self.readings()["room_mb"], "26214")
        self.assertEqual(self.prepare("b", "4"), 252)
        self.assertEqual(self.prepare("b", "2", "", "32768"), 252)
        self.assertEqual(self.prepare("b", "2", "", "24576"), 0)

    def test_an_unlistable_root_still_answers_but_cannot_quote_memory(self):
        self.assertEqual(self.prepare("a", "1", "", "32768"), 0)
        self.root.chmod(0o300)
        self.addCleanup(self.root.chmod, 0o700)
        self.assertEqual(self.helper("probe").returncode, 0)
        self.assertEqual(self.prepare("b", "1"), 0)
        self.assertEqual(self.prepare("c", "1", "", "32768"), 253)

    def test_a_failed_memory_reading_neither_reserves_nor_starts_a_piece(self):
        self.assertEqual(self.prepare("a", "", "", "1024"), 0)
        self.running("other", 1)
        (self.machine / "docker/Memory").write_text("?\n")
        self.assertEqual(self.prepare("b", "", "", "1024"), 253)
        self.assertEqual(self.piece("a").returncode, 253)
        (self.machine / "docker/Memory").unlink()
        self.assertEqual(self.readings()["room_mb"], "56934")

    def test_only_the_owner_can_spend_its_quote(self):
        self.assertEqual(self.prepare("a", "3", "quote", "32768"), 0)
        self.assertEqual(self.prepare("b", "1"), 0)
        self.assertEqual(self.piece("b").returncode, 252)
        self.assertEqual(self.piece("a").returncode, 0)
        self.assertEqual(self.readings()["room_mb"], "58982")
        self.assertEqual(self.piece("b").returncode, 0)

    def test_prepare_prices_a_starting_piece_at_its_actual_limit(self):
        self.assertEqual(self.prepare("a", "2", "", "1024"), 0)
        state = self.machine / "docker"
        (state / "starting").touch()
        (state / "live").touch()
        with ThreadPoolExecutor() as pool:
            run = pool.submit(self.piece, "a")
            try:
                deadline = time.monotonic() + 30
                while not (state / "asked").exists():
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)
                # Let Docker publish the container as the new prepare waits for its launch.
                flock = self.machine / "bin/flock"
                flock.write_text('#!/bin/sh\n[ "$1" != "$ROOT/vms.lock" ] || '
                                 'rm -f "$HOME/../docker/starting"\nexec /usr/bin/flock "$@"\n')
                flock.chmod(0o755)
                self.assertEqual(self.readings()["room_mb"], "57958")
                self.assertTrue((state / "starting").exists())
                self.assertEqual(self.prepare("b", "", "", "32768"), 252)
                self.assertEqual(self.readings()["room_mb"], "26214")
                self.assertEqual(self.prepare("b", "", "", "24576"), 0)
                self.assertEqual(self.readings()["room_mb"], "1638")
            finally:
                (state / "starting").unlink(missing_ok=True)
                (state / "live").unlink()
            self.assertEqual(run.result().returncode, 0)

    def inventory_calls(self, expected):
        calls = self.machine / "docker/calls"
        self.assertEqual(calls.read_text().split(), expected.split())
        calls.unlink()

    def test_a_probe_checks_docker_through_its_inventory(self):
        self.assertEqual(self.offer(), (4, 58982))
        self.inventory_calls("ps")
        self.arm("on-ps", "exit 1\n")
        failed = self.helper("probe")
        self.assertEqual((failed.returncode, failed.stdout), (253, b""))
        self.inventory_calls("ps")

    def test_both_prices_use_one_inventory(self):
        self.running("first", 2, 48)
        self.arm("after-inspect", 'rm containers/first\n'
                                  'echo "7000000000 1073741824" >containers/next\n')
        self.assertEqual(self.offer(), (4, 9830))
        self.inventory_calls("ps inspect")
        self.assertEqual(self.offer(), (1, 57958))
        self.inventory_calls("ps inspect")

    def test_prepare_uses_one_inventory_for_both_reservations(self):
        state = self.machine / "docker"
        containers = state / "containers"

        def reset():
            for path in (*containers.iterdir(), *self.root.glob("*/reserved"),
                         *state.glob("after-*"), state / "ending", state / "reply",
                         state / "Memory", state / "calls"):
                path.unlink(missing_ok=True)
            (self.machine / "load").write_text("0.00, 0.00, 0.00")

        with self.subTest("empty helper"):
            self.assertEqual(self.prepare("empty", "3", "", "32768"), 0)
            self.assertEqual((self.root / "empty/reserved").read_text(), "3 32768\n")
            self.inventory_calls("ps")

        with self.subTest("single piece, claim handoff and retry"):
            reset()
            self.assertEqual(self.prepare("first", "", "", "32768"), 0)
            self.inventory_calls("ps")
            self.running("ak-first-1-2", 2, 1)    # replaces first's claim for both prices
            self.assertEqual(self.prepare("later", "3", "", "32768"), 0)
            self.assertEqual((self.root / "later/reserved").read_text(), "3 32768\n")
            self.inventory_calls("ps inspect")
            self.assertEqual(self.prepare("sibling", "1", "", "1024"), 0)
            self.inventory_calls("ps inspect")
            # Retry replaces only later's quote while keeping sibling's intact.
            self.assertEqual(self.prepare("later", "3", "", "32768"), 0)
            self.inventory_calls("ps inspect")
            self.assertEqual((self.root / "later/reserved").read_text(), "3 32768\n")
            self.assertEqual((self.root / "sibling/reserved").read_text(), "1 1024\n")
            self.assertEqual(self.prepare("later", "3", "", "57000"), 252)
            self.inventory_calls("ps inspect")
            self.assertFalse((self.root / "later/reserved").exists())
            self.assertEqual((self.root / "sibling/reserved").read_text(), "1 1024\n")

        with self.subTest("split inventory change"):
            reset()
            self.running("first", 2, 48)
            self.arm("after-inspect", 'rm containers/first\n'
                                      'echo "7000000000 1073741824" >containers/next\n')
            self.assertEqual(self.prepare("later", "3", "", "32768"), 252)
            self.assertFalse((self.root / "later/reserved").exists())
            self.inventory_calls("ps inspect")
            self.assertEqual(self.prepare("later", "3", "", "32768"), 252)
            self.assertFalse((self.root / "later/reserved").exists())
            self.inventory_calls("ps inspect")

        with self.subTest("hold rules with one inventory"):
            reset()
            self.running("first", 1, 1)
            self.assertEqual(self.prepare("half", "", "", "32768"), 0)
            self.assertEqual((self.root / "half/reserved").read_text(), "4 32768\n")
            self.inventory_calls("ps inspect")
            (self.root / "half/reserved").unlink()
            (self.machine / "load").write_text("2.55, 0.00, 0.00")    # 2.9 spare >= quarter 2
            self.assertEqual(self.prepare("quoted", "3", "quote", "1024"), 0)
            self.assertEqual((self.root / "quoted/reserved").read_text(), "3 1024\n")
            self.inventory_calls("ps inspect")
            (self.root / "quoted/reserved").unlink()
            (self.machine / "load").write_text("0.00, 0.00, 0.00")
            head = (self.root / "half/heads").read_text().strip()
            warm = io.BytesIO()
            with tarfile.open(fileobj=warm, mode="w") as tar:
                for name, data in (("image/Containerfile", b"FROM docker.io/library/alpine:3.20\n"),
                                   ("heads", f"{head} {head}\n".encode())):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            saved, self.parcel = self.parcel, warm
            try:
                self.assertEqual(self.prepare("warm", "2", "warm", "1024"), 0)
            finally:
                self.parcel = saved
            self.assertEqual((self.root / "warm/reserved").read_text(), "2 1024\n")
            self.inventory_calls("ps inspect")

        with self.subTest("ending pieces retry and bad inventory leaves no promise"):
            reset()
            self.running("kept", 5, 3)
            (state / "ending").touch()
            for n in range(2):
                self.running(f"old-{n}", 1, 7)
            self.assertEqual(self.prepare("retry", "3", "", "32768"), 0)
            self.assertEqual((self.root / "retry/reserved").read_text(), "3 32768\n")
            self.inventory_calls("ps inspect " * 3)
            (state / "ending").unlink()
            for reply in ("5000000000\n", "5000000000 ?\n"):
                (state / "reply").write_text(reply)
                self.assertEqual(self.prepare("bad", "1", "", "1024"), 253)
                self.assertFalse((self.root / "bad/reserved").exists())
                self.inventory_calls("ps inspect")

        with self.subTest("cpu-only path does not require memory"):
            reset()
            self.running("other", 1, 1)
            (state / "Memory").write_text("?\n")
            (self.machine / "bin/free").write_text("#!/bin/sh\nexit 1\n")
            self.assertEqual(self.prepare("turn", "2"), 0)
            self.assertEqual((self.root / "turn/reserved").read_text(), "2\n")
            self.inventory_calls("ps inspect")
            self.assertEqual(self.prepare("need-mem", "2", "", "1024"), 253)
            self.assertFalse((self.root / "need-mem/reserved").exists())
            self.inventory_calls("ps inspect")
            (state / "Memory").unlink()
            self.assertEqual(self.prepare("free-bad", "2", "", "1024"), 253)
            self.assertFalse((self.root / "free-bad/reserved").exists())
            self.inventory_calls("ps inspect")

    def test_pieces_ending_one_after_another_leave_the_probe_the_rest(self):
        state = self.machine / "docker"
        self.running("kept", 5, 3)
        (state / "ending").touch()
        for n in range(3):
            self.running(f"old-{n}", 1, 7)
        self.assertEqual(self.offer(), (3, 55910))
        self.inventory_calls("ps inspect " * 4)

    def test_a_probe_totals_every_container_or_offers_no_room(self):
        state = self.machine / "docker"
        with self.subTest(containers=0):
            self.assertEqual(self.offer(), (4, 58982))
            self.inventory_calls("ps")
        self.running("one", 2, 3)
        self.running("two", 3, 1)
        good = "2 3\n4 5\n"
        for reply in ("", "2 3\n", good + "6 7\n", good + "\n", "2 3\n4\n", "2 3\n4 5 6\n",
                      "2 3\n? 5\n", "2 3\n4 ?\n", "2 3\n-1 5\n", "2 3\n4 -1\n", good):
            with self.subTest(reply=reply):
                (state / "reply").write_text(reply)
                if reply == good:
                    (state / "failed").touch()
                probe = self.helper("probe")
                self.assertEqual(probe.returncode, 253)
                self.assertEqual(probe.stdout, b"")
                self.inventory_calls("ps inspect ps" if reply == good else "ps inspect")
        (state / "reply").unlink()
        (state / "failed").unlink()
        self.assertEqual(self.offer(), (3, 54886))
        self.inventory_calls("ps inspect")

    def test_two_suites_fill_an_empty_machine_until_one_starts_a_piece(self):
        self.assertEqual(self.probe(), (4, 4))
        self.assertEqual((self.prepare("a"), self.prepare("b")), (0, 0))
        self.assertEqual(self.probe(), (0, 4))
        state = self.machine / "docker"
        (state / "starting").touch()
        with ThreadPoolExecutor() as pool:
            run = pool.submit(self.helper, "run", "a", IMAGE, "ak-a-1-1", "2", "1024", "acme",
                              "1/1", "", "", "", "true")
            deadline = time.monotonic() + 30
            while not (state / "asked").exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(self.prepare("c"), 252)    # a's piece starts: a holds its half
            (state / "starting").unlink()
            self.assertEqual(run.result().returncode, 0, run.result().stderr)
        self.assertEqual(self.prepare("c"), 0)
        self.assertEqual(self.prepare("d"), 252)

    def test_one_image_s_build_holds_up_no_other_image_s(self):
        (self.machine / "docker/together").touch()
        with ThreadPoolExecutor() as pool:
            suites = [pool.submit(self.helper, "prepare", key, image, name)
                      for key, image, name in (("a", IMAGE, "acme"), ("b", OTHER, "widgets"))]
            self.assertEqual([suite.result().returncode for suite in suites], [0, 0])
        self.assertEqual(sorted(path.name for path in (self.machine / "docker/images").iterdir()),
                         [IMAGE, OTHER])

    def test_a_running_piece_counts_the_whole_memory_it_was_given(self):
        self.running("ak-other-1-2", 1, 40)    # the machine holds 1 GiB: the piece may grow to 40
        self.assertEqual(self.readings()["room_mb"], "18022")

    def test_a_suite_that_starts_no_piece_holds_nothing_two_minutes_on(self):
        self.assertEqual((self.prepare("a"), self.prepare("b"), self.prepare("c")), (0, 0, 252))
        then = time.time() - 180
        for path in (self.machine / "home").rglob("*"):
            os.utime(path, (then, then), follow_symlinks=False)
        self.assertEqual(self.prepare("c"), 0)

    def test_an_idle_helper_recovers_before_the_minute_average(self):
        (self.machine / "load").write_text("8.50, 1.00, 0.50")
        self.assertEqual(self.probe(), (0, 4))
        self.interval()
        self.assertEqual(self.probe(), (3.2, 4))
        self.interval()
        self.assertEqual(self.prepare("a", "2"), 0)
        self.interval()
        self.assertAlmostEqual(self.probe()[0], 1.2)
        self.interval()
        self.assertEqual(self.prepare("b", "2"), 252)
        self.running("ak-a-1-1", 7)    # replaces a's claim, leaving just one CPU
        self.interval()
        self.assertEqual(self.probe(), (1, 4))
        self.interval()
        self.assertEqual(self.prepare("b", "2"), 252)
        # Rounding to six digits would give away two whole CPUs.
        nano = self.machine / "docker/NanoCpus"
        nano.write_text("6000000001\n")
        self.interval()
        self.assertLess(self.probe()[0], 2)
        self.interval()
        self.assertEqual(self.prepare("b", "2"), 252)
        nano.write_text("?\n")
        self.interval()
        self.assertEqual(self.helper("probe").returncode, 253)
        self.interval()
        self.assertEqual(self.prepare("b", "1"), 253)

    def test_only_idle_ticks_buy_extra_room(self):
        self.running("ak-a-turn", 0)
        (self.machine / "load").write_text("8.50, 1.00, 0.50")
        for after in (stat(500), stat(140, wait=360), stat(460, 140)):
            with self.subTest(after=after):
                self.interval(after=after)
                self.assertEqual(self.probe(), (0, 4))
                self.interval(after=after)
                self.assertEqual(self.prepare("a", "2"), 252)
        # All eight fields advance. The last two repeat guest time already in user and nice.
        self.interval(after=stat().replace("100 0 0 100 0 0 0 0 0 0", "120 10 2 460 2 2 2 2 20 10"))
        self.assertEqual(self.probe(), (3.2, 4))
        (self.machine / "load").write_text("2.00, 1.00, 0.50")
        self.interval(after=stat(500))
        self.assertEqual(self.probe(), (4, 4))

    def test_an_exact_fit_after_the_idle_reserve_and_a_claim(self):
        (self.machine / "bin/nproc").write_text("#!/bin/sh\necho 96\n")
        self.assertEqual(self.prepare("a", "54", "quote"), 0)
        (self.machine / "load").write_text("100.00, 1.00, 0.50")
        # 328 idle ticks out of 480 leave exactly 56 CPUs after the 9.6 reserve.
        before, after = stat(cpus=range(96)), stat(252, 428, cpus=range(96))
        self.interval(before, after)
        self.assertEqual(self.probe(), (2, 96))
        self.interval(before, after)
        self.assertEqual(self.prepare("b", "2"), 0)

    def test_thin_or_broken_readings_leave_the_minute_quote_alone(self):
        (self.machine / "load").write_text("3.50, 1.00, 0.50")
        self.assertEqual(self.probe(), (1, 4))
        for bad in ("", stat(running=5), stat(running="?"), stat(cpus=(0, 1, 2)),
                    stat(idle="\0" + "100"), stat(running="\0" + "2"),
                    stat(cpus=(0, 1, 1, 3)), stat(cpus=(0, 1, 2, 4)),
                    stat(running=1).split("\nprocs_blocked")[0],
                    stat() + "  procs_running 12\n", stat() + "  cpu4 25 0 0 25 0 0 0 0 0 0\n",
                    stat().split("procs_running")[0], stat() + "procs_running 2\n",
                    stat().replace("100 0 0", "100 ? 0"), stat().replace(" 0 0 0 0 0 0", ""),
                    stat().replace("cpu0 25", "cpu0 ?"), stat().split("\n", 1)[1]):
            for before, after in ((bad, stat(idle=500)), (stat(idle=0), bad)):
                with self.subTest(before=before, after=after):
                    self.interval(before, after)
                    self.assertEqual(self.probe(), (1, 4))

        def shifted(wait):
            # A missing nice field in both aggregate rows shifts iowait into idle.
            return stat(wait=wait).replace(" 0 0 100 ", " 0 100 ", 1)

        for before, after in ((stat(), stat()), (stat(), stat(idle=107)), (stat(), stat(99, 500)),
                              (shifted(0), shifted(360)), (stat(), stat(idle=2**64)),
                              (stat(wait=2**53 + 1), stat(140, 460, wait=2**53)),
                              (stat(idle=2**53), stat(idle=2**53 + 7))):
            with self.subTest(before=before, after=after):
                self.interval(before, after)
                self.assertEqual(self.probe(), (1, 4))
        cpus = (0, 2, 4, 6)
        self.interval(stat(running=4, cpus=cpus), stat(idle=108, running=4, cpus=cpus))
        self.assertEqual(self.probe(), (3.6, 4))

    def test_cores_the_last_minute_kept_busy_are_not_spare(self):
        (self.machine / "load").write_text("3.50, 1.00, 0.50")    # a turn's tests, given nothing
        self.assertEqual(self.probe(), (1, 4))
        self.assertEqual(self.prepare("a"), 252)
        (self.machine / "load").write_text("2.00, 3.50, 1.00")
        self.assertEqual(self.prepare("a"), 0)
        self.assertEqual(self.probe(), (0, 4))    # a holds the 4 the last minute left idle

    def test_one_place_holds_its_quote_but_needs_at_most_a_quarter(self):
        (self.machine / "load").write_text("3.01, 0.00, 0.00")    # just below a quarter
        self.assertEqual(self.prepare("a", "3", "quote"), 252)
        (self.machine / "load").write_text("2.55, 0.00, 0.00")    # 2.9 spare
        self.assertEqual(self.prepare("a", "3"), 252)    # a turn or stack probe needs all 3
        self.assertEqual(self.prepare("a", "3", "quote"), 0)
        (self.machine / "load").write_text("2.00, 0.00, 0.00")
        self.assertEqual(self.probe(), (1, 4))    # 4 spare less the full quote

    def test_a_quote_below_a_quarter_must_still_fit(self):
        (self.machine / "bin/nproc").write_text("#!/bin/sh\necho 8\n")
        self.running("other", 14)    # 2 spare, a quarter is 4
        self.assertEqual(self.prepare("a", "3", "quote"), 252)
        self.running("other", 13)
        self.assertEqual(self.prepare("a", "3", "quote"), 0)

    def test_running_containers_hold_the_cpus_they_were_given(self):
        self.running("ak-other-1-2", 3)
        self.assertEqual(self.probe(), (4, 4))
        self.running("ak-other-2-2", 3)
        self.assertEqual(self.probe(), (2, 4))
        self.assertEqual((self.prepare("a"), self.prepare("b")), (0, 252))

    def test_a_starting_suite_holds_its_cpus_once(self):
        state = self.machine / "docker"
        containers = state / "containers"

        def reset():
            for path in (*containers.iterdir(), *self.root.glob("*/reserved"),
                         *state.glob("on-*")):
                path.unlink()

        handoff = ('echo "4000000000 1073741824" >containers/ak-first-1-2\n'
                   'rm -f "$ROOT/first/reserved"\n')

        with self.subTest("container visible before reservation leaves"):
            self.assertEqual((self.prepare("first", "", "", "32768"),
                              self.prepare("second", "2", "", "1024")), (0, 0))
            self.assertEqual(self.probe(), (2, 4))
            self.running("ak-first-1-2", 4)
            self.assertEqual(self.probe(), (2, 4))
            self.assertEqual(self.readings()["room_mb"], "56934")
            self.assertEqual(self.prepare("third", "3"), 252)
            (self.root / "first/reserved").unlink()
            self.assertEqual(self.probe(), (2, 4))
            self.assertEqual(self.readings()["room_mb"], "56934")

        with self.subTest("handoff during docker ps"):
            reset()
            self.assertEqual((self.prepare("first", "", "", "32768"),
                              self.prepare("second", "2", "", "1024")), (0, 0))
            self.arm("on-ps", handoff)
            self.assertEqual(self.offer(), (2, 25190))
            self.assertTrue((containers / "ak-first-1-2").exists())
            self.assertFalse((self.root / "first/reserved").exists())
            self.assertEqual(self.offer(), (2, 56934))
            reset()
            self.assertEqual((self.prepare("first"), self.prepare("second", "2")), (0, 0))
            self.arm("on-ps", handoff)
            self.assertEqual(self.prepare("third", "3"), 252)

        with self.subTest("quota replaces reservation and multiple pieces add"):
            reset()
            self.assertEqual((self.prepare("first"), self.prepare("second", "2")), (0, 0))
            self.running("ak-first-1-2", 2)
            self.assertEqual(self.probe(), (4, 4))
            self.running("ak-first-2-2", 3)
            self.assertEqual(self.probe(), (1, 4))

        with self.subTest("exact keys with prefixes and hyphens"):
            reset()
            for key in ("first", "first-1", "first-extra"):
                self.assertEqual(self.prepare(key, "2"), 0)
            self.assertEqual(self.probe(), (2, 4))
            for container in ("ak-first-1-2", "ak-first-1-1-2", "ak-first-extra-1-2"):
                self.running(container, 3)
                self.assertEqual(self.probe(), (1, 4))
                (containers / container).unlink()

        with self.subTest("turns and uncounted pieces keep their reservations"):
            reset()
            self.assertEqual((self.prepare("turn-a", "3"), self.prepare("second", "2")), (0, 0))
            self.running("ak-turn-a-turn", 0)
            self.assertEqual(self.probe(), (3, 4))
            (self.root / "turn-a/reserved").unlink()
            self.assertEqual(self.probe(), (4, 4))
            reset()
            self.assertEqual((self.prepare("first"), self.prepare("second", "2")), (0, 0))
            self.running("ak-first-1-2", 4)
            self.arm("on-inspect", 'rm -f containers/ak-first-1-2\n')
            self.assertEqual(self.probe(), (2, 4))

        with self.subTest("failed reservation read fails probe and admission"):
            reset()
            self.assertEqual(self.prepare("first"), 0)
            (self.root / "first/reserved").write_text("bad\n")
            self.assertEqual(self.helper("probe").returncode, 253)
            self.assertEqual(self.prepare("second", "1"), 253)

    def test_admit_notice_separates_start_from_binary_output_and_refusals(self):
        self.assertEqual(self.prepare("a", "2", "", "1024"), 0)
        state = self.machine / "docker"
        docker = self.machine / "bin/docker"
        docker.write_text(docker.read_text().replace(
            "run) : >asked;",
            r'run) printf "test\000output\377\n"; printf "err\n" >&2; : >asked;'
            ' [ ! -f exit_code ] || exit "$(cat exit_code)";'))
        script = ((TOOLS.parent / "machine.sh").read_text()
                  + (TOOLS / "linux.sh").read_text() + (TOOLS / "mac.sh").read_text())
        script = script.replace("/sys/class/power_supply", str(self.machine / "power_supply"))
        script = script.replace("/proc/stat", str(self.machine / "stat"))
        env = {"HOME": str(self.machine / "home"),
               "PATH": f"{self.machine / 'bin'}:/usr/bin:/bin"}
        token = "0123456789abcdef"
        cmd = lambda key, slot, mem, body=":": [
            "bash", "-c", script, "mac.sh", "run", key, slot, f"ak-{key}-1-1",
            "2", str(mem), "acme", "1/1", "", "", "", body]

        (state / "live").touch()
        with (self.root / "vms.lock").open("a") as hold:
            fcntl.flock(hold, fcntl.LOCK_EX)
            p = subprocess.Popen(cmd("a", f"admit={token}", 820),
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
            try:
                deadline = time.monotonic() + 25
                while not any((self.root / "a").glob("*.admit")):
                    self.assertIsNone(p.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)
                self.assertFalse(select.select([p.stdout], [], [], 0)[0])
                self.assertFalse((state / "asked").exists())
                fcntl.flock(hold, fcntl.LOCK_UN)
                while not any((state / "containers").iterdir()):
                    self.assertIsNone(p.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)
                self.assertTrue(select.select([p.stdout], [], [], 2)[0])
                notice = p.stdout.read1(1024)
            finally:
                fcntl.flock(hold, fcntl.LOCK_UN)
                (state / "live").unlink()
                out, err = p.communicate(timeout=20)
        self.assertEqual((p.returncode, notice, out, err),
                         (0, b"\0" + f"{token}\n".encode(), b"", b"test\x00output\xff\nerr\n"))

        # Refusals emit nothing on stdout: FULL, BATTERY, and missing suite (BROKEN).
        (state / "asked").unlink(missing_ok=True)
        full = subprocess.run(cmd("a", f"admit={token}", 999999), capture_output=True,
                              timeout=20, env=env)
        self.assertEqual((full.returncode, full.stdout, (state / "asked").exists()),
                         (252, b"", False))
        bat = self.machine / "power_supply/BAT0"
        bat.mkdir(parents=True)
        (bat / "type").write_text("Battery\n")
        (bat / "status").write_text("Discharging\n")
        battery = subprocess.run(cmd("a", f"admit={token}", 820), capture_output=True,
                                 timeout=20, env=env)
        self.assertEqual((battery.returncode, battery.stdout), (251, b""))
        (bat / "status").write_text("Charging\n")
        broken = subprocess.run(cmd("missing", f"admit={token}", 820), capture_output=True,
                                timeout=20, env=env)
        self.assertEqual((broken.returncode, broken.stdout), (253, b""))

        # A closed notice pipe or DEVNULL never disturbs dispatch, exit code or stderr output.
        for code in (0, 7):
            (state / "exit_code").write_text(f"{code}\n")
            for mode in ("devnull", "closed"):
                with self.subTest(code=code, mode=mode), (self.root / "vms.lock").open("a") as hold:
                    if mode == "closed":
                        fcntl.flock(hold, fcntl.LOCK_EX)
                    p = subprocess.Popen(
                        cmd("a", f"admit={token}", 820),
                        stdout=subprocess.DEVNULL if mode == "devnull" else subprocess.PIPE,
                        stderr=subprocess.PIPE, env=env)
                    try:
                        if mode == "closed":
                            p.stdout.close()
                            deadline = time.monotonic() + 25
                            while not any((self.root / "a").glob("*.admit")):
                                self.assertLess(time.monotonic(), deadline)
                                time.sleep(0.05)
                    finally:
                        if mode == "closed":
                            fcntl.flock(hold, fcntl.LOCK_UN)
                    err = p.stderr.read()
                    p.stderr.close()
                    self.assertEqual((p.wait(timeout=20), err), (code, b"test\x00output\xff\nerr\n"))
        (state / "exit_code").unlink()

        # Ordinary `run` stays untouched even with protocol-like args, empty/invalid `admit=`
        # slots, or inherited `notice` env.
        for slot in (IMAGE, "admit=", "admit=NOTHEX"):
            with self.subTest(slot=slot):
                regular = subprocess.run(cmd("a", slot, 820, f"admit={token}"),
                                         capture_output=True, timeout=20,
                                         env={**env, "notice": token})
                self.assertEqual((regular.returncode, regular.stdout, regular.stderr),
                                 (0, b"test\x00output\xff\n", b"err\n"))


if __name__ == "__main__":
    unittest.main()
