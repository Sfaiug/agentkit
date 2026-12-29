"""A Linux suite helper admits a suite at its `prepare` while a quarter of the machine is spare,
counting half of it for each suite admitted whose first piece does not run yet, and no more than
twice the cores the last minute left idle, and gives one suite at most half of it; one image's
build holds up no other's.

Black-box, as tests/test_key_helper_on_linux.py: tools/helper's script runs here as ak sends it,
in a HOME of its own, with the machine's programs first on PATH: four CPUs, each counting twice
as a piece holds half what it is given, 64 GiB, a fake docker and the last minute's load.
"""

import io
import os
from pathlib import Path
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
ps) ls containers
  if [ -x on-ps ]; then mv on-ps on-ps.ran && ./on-ps.ran; fi ;;
inspect)    # inspect --format FORMAT NAME...: an unknown container fails it, as docker's does
  : >inspected
  if [ -x on-inspect ]; then mv on-inspect on-inspect.ran && ./on-inspect.ran; fi
  if [[ -f ending && $3 == *"$(cat ending)"* ]]; then
    for old in containers/old-*; do
      if [ -f "$old" ]; then rm "$old"; break; fi
    done
  fi
  for field in NanoCpus Memory; do
    if [[ -f $field && $3 == *"$field"* ]]; then
      cat "$field"
      [ ! -e failed ]
      exit
    fi
  done
  for name in "${@:4}"; do
    read -r cpus bytes <"containers/$name" || exit 1
    case $3 in *NanoCpus*) echo "$cpus" ;; *Memory*) echo "$bytes" ;; *) echo true ;; esac
  done ;;
esac
"""

# its last minute's load, as `uptime` says it, is the machine's `load` file
MACHINE = {"docker": DOCKER, "nproc": "#!/bin/sh\necho 4\n",
           "free": "#!/bin/sh\nprintf '%s\\n' '  total used' 'Mem: 65536 1024'\n",
           "uptime": '#!/bin/sh\necho " 05:00:00 up 1 day,  load average: $(cat "${0%/*}/../load")"\n'}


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

    def prepare(self, key, *reservation):
        return self.helper("prepare", key, IMAGE, "acme", *reservation).returncode

    def running(self, name, cpus, gib=1):
        """A piece of another suite runs there, given `cpus` CPUs and `gib` GiB."""
        (self.machine / "docker/containers" / name).write_text(f"{cpus}000000000 {gib << 30}\n")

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

    def test_pieces_ending_one_after_another_leave_the_probe_the_rest(self):
        state = self.machine / "docker"
        self.running("kept", 5, 3)
        for field in ("NanoCpus", "Memory"):
            with self.subTest(field=field):
                (state / "ending").write_text(field)
                for n in range(3):
                    self.running(f"old-{n}", 1, 7)
                reading = self.readings()
                if field == "NanoCpus":
                    self.assertEqual(float(reading["cpus"]) - float(reading["load"]), 3)
                else:
                    self.assertEqual(int(reading["room_mb"]), int(65536 * 0.9) - 3072)

    def test_a_probe_totals_every_container_or_offers_no_room(self):
        state = self.machine / "docker"
        with self.subTest(containers=0):
            self.assertEqual(self.probe(), (4, 4))
            self.assertFalse((state / "inspected").exists())
        self.running("one", 2, 3)
        self.running("two", 3, 1)
        for field in ("NanoCpus", "Memory"):
            for reply, failed in (("", False), ("2\n", False), ("2\n3\n", True),
                                  ("2\n?\n", False), ("2\n-1\n", False), ("2\n3\n4\n", False)):
                with self.subTest(field=field, reply=reply, failed=failed):
                    (state / field).write_text(reply)
                    if failed:
                        (state / "failed").touch()
                    self.assertEqual(self.helper("probe").returncode, 253)
                (state / "failed").unlink(missing_ok=True)
            (state / field).unlink()
        self.assertEqual(self.probe(), (3, 4))
        self.assertEqual(int(self.readings()["room_mb"]), int(65536 * 0.9) - 4096)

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

        def arm(hook, script):
            path = state / hook
            path.write_text("#!/bin/bash\n" + script)
            path.chmod(0o755)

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
            self.assertEqual((self.prepare("first"), self.prepare("second", "2")), (0, 0))
            arm("on-ps", handoff)
            self.assertEqual(self.probe(), (2, 4))
            self.assertTrue((containers / "ak-first-1-2").exists())
            self.assertFalse((self.root / "first/reserved").exists())
            self.assertEqual(self.probe(), (2, 4))
            reset()
            self.assertEqual((self.prepare("first"), self.prepare("second", "2")), (0, 0))
            arm("on-ps", handoff)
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
            arm("on-inspect", 'rm -f containers/ak-first-1-2\n')
            self.assertEqual(self.probe(), (2, 4))

        with self.subTest("failed reservation read fails probe and admission"):
            reset()
            self.assertEqual(self.prepare("first"), 0)
            (self.root / "first/reserved").write_text("bad\n")
            self.assertEqual(self.helper("probe").returncode, 253)
            self.assertEqual(self.prepare("second", "1"), 253)


if __name__ == "__main__":
    unittest.main()
