"""A Linux suite helper gives each suite piece a fresh anonymous Docker volume at /home/ak
alongside --rm, leaving user, limits, isolation, bind mounts, failure handling and turn containers
unchanged.

Black-box through agentkit.helper and tools/helper/{linux,mac,piece,turn}.sh on
tests/fixtures/akmachine.py, spying on the actual docker argv emitted.
"""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, helper, machines
from fixtures import akmachine
from fixtures.akbin import Home
from fixtures.gitrig import Rig

DOCKER_SPY = """#!{python}
import json, os, sys
with open({log!r}, "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
os.execv({real!r}, sys.argv)
"""


def parse_docker_run(argv):
    """Parse an emitted `docker run` argv into (bools, values, volumes, image, cmd)."""
    assert argv[:1] == ["run"], argv
    bools, values, volumes = set(), {}, []
    it = iter(argv[1:])
    image, cmd = None, []
    for token in it:
        if token == "--":
            image, cmd = next(it), list(it)
            break
        if not token.startswith("-") or token == "-":
            image, cmd = token, list(it)
            break
        flag, eq, val = token.partition("=")
        if flag in ("--rm", "--init"):
            assert not eq or val in ("true", "false"), token
            if not eq or val == "true":
                bools.add(flag)
            continue
        if not eq:
            val = next(it)
        if flag in ("-v", "--volume"):
            volumes.append(val)
        else:
            values.setdefault(flag, []).append(val)
    return bools, values, volumes, image, cmd


class DeliverySuiteVolume(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.rig = Rig(self.home, "acme", files={
            "tools/helper/Containerfile": "FROM docker.io/library/alpine:3.20\n",
            "api.txt": "ok\n",
        })
        self.machine = akmachine.install(self.home, cpus=4)
        self.log = self.machine / "docker-argv.jsonl"
        real = self.machine / "bin/docker.real"
        (self.machine / "bin/docker").rename(real)
        (self.machine / "bin/docker").write_text(
            DOCKER_SPY.format(python=sys.executable, log=str(self.log), real=str(real)))
        (self.machine / "bin/docker").chmod(0o755)
        state = self.home.path / ".agentkit/state"
        state.mkdir(parents=True, exist_ok=True)
        for target, attr, value in (
            (machines, "ssh", lambda alias, *opts: [str(self.home.bin / "ssh"), alias]),
            (machines, "helpers", lambda: ["acme-linux"]),
            (machines, "work", lambda alias: {"tests", "turns"}),
            (config, "STATE", state),
        ):
            p = patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)

    def run_argvs(self):
        if not self.log.exists():
            return []
        return [argv for line in self.log.read_text().splitlines()
                if (argv := json.loads(line))[:1] == ["run"]]

    def start_suite(self, command="true", turn=None):
        away, reason = helper.start(2, 512, self.rig.path, lambda _: None, command, turn=turn)
        self.assertIsNotNone(away, reason)
        self.addCleanup(helper.finish, away)
        return away

    def test_suite_pieces_get_a_fresh_anonymous_home_volume_and_keep_mounts_and_isolation(self):
        cmd = ('test -w "$HOME" && test -w "$PWD" && test ! -e "$HOME/sentinel" && '
               'test ! -e "$PWD/dirty" && echo "$AK_SHARD" >"$HOME/sentinel" && '
               'echo dirty >"$PWD/dirty" && test -f "$HOME/sentinel"')
        away = self.start_suite(cmd)
        for shard in ("1/2", "2/2", "1/2"):
            proc = subprocess.run(helper.piece(away, shard, cmd), capture_output=True, text=True,
                                  timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        root = self.machine / "home/.agentkit-helper"
        suite_dir, mirror_dir = root / away.key, root / "mirrors" / away.repo
        helper.finish(away)
        self.assertFalse(suite_dir.exists())

        runs = self.run_argvs()
        self.assertEqual(len(runs), 3)
        expected_names = [f"ak-{away.key}-1-2", f"ak-{away.key}-2-2", f"ak-{away.key}-1-2"]
        for argv, name in zip(runs, expected_names):
            bools, values, volumes, image, container_cmd = parse_docker_run(argv)
            self.assertEqual(bools, {"--rm", "--init"})
            self.assertEqual(values["--name"], [name])
            self.assertEqual(values["--network"], ["none"])
            self.assertEqual(values["--cpus"], [str(away.cpus)])
            self.assertEqual(values["--memory"], [f"{away.memory_mb}m"])
            self.assertEqual(values["--memory-swap"], [f"{away.memory_mb}m"])
            self.assertEqual(values["--security-opt"],
                             ["seccomp=unconfined", "apparmor=unconfined",
                              "systempaths=unconfined"])
            self.assertNotIn("--user", values)
            self.assertEqual(image, away.image)
            self.assertEqual(container_cmd[:2], ["/bin/bash", "/in/piece.sh"])
            anon = [v for v in volumes if ":" not in v]
            binds = [v for v in volumes if ":" in v]
            self.assertEqual(anon, ["/home/ak"])
            self.assertEqual(set(binds), {
                f"{suite_dir}:/in:ro",
                f"{mirror_dir}:/mirror:ro",
                f"{suite_dir}/{name}.out:/out",
            })

    def test_failing_piece_and_broken_sandbox_keep_their_exits(self):
        away = self.start_suite("exit 1")
        failed = subprocess.run(helper.piece(away, "1/2", 'echo x >"$HOME/f"; exit 1'),
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(failed.returncode, 1, failed.stdout + failed.stderr)

        unshare = self.machine / "bin/unshare"
        original = unshare.read_text()
        self.addCleanup(unshare.write_text, original)
        unshare.write_text("#!/bin/sh\nexit 1\n")
        broken = subprocess.run(helper.piece(away, "2/2", "true"),
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(broken.returncode, helper.BROKEN, broken.stdout + broken.stderr)

    def test_linux_turn_does_not_gain_anonymous_home_volume(self):
        harness = self.machine / "home/.agentkit-helper/harness/acme/1.0"
        harness.mkdir(parents=True)
        (harness / "acme").write_text("#!/bin/sh\nexit 0\n")
        (harness / "acme").chmod(0o755)

        def add_turn(tar):
            tar.add(helper.TOOLS / "turn.sh", "turn.sh")
            for name, data in (("harness", b"acme/1.0/acme\n"), ("lent", b""),
                               ("paths", b""), ("env", b"")):
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(data), 0o644
                tar.addfile(info, io.BytesIO(data))

        away = self.start_suite("true", turn=add_turn)
        turn_home = self.home.root / "turn-home"
        turn_work = self.home.root / "turn-work"
        turn_out = self.home.root / "turn-out"
        for d in (turn_home, turn_work, turn_out):
            d.mkdir()
        proc = subprocess.run(
            helper._remote(away.alias, "turn", away.key, away.image, away.memory_mb, away.repo,
                           f"home:{turn_home}", f"work:{turn_work}", f"out:{turn_out}", "--",
                           str(turn_work), str(config.REPO), away.branch, away.default, "true"),
            input=b"", capture_output=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        helper.finish(away)

        runs = self.run_argvs()
        self.assertEqual(len(runs), 1)
        bools, values, volumes, image, container_cmd = parse_docker_run(runs[0])
        self.assertEqual(bools, {"--rm", "--init"})
        self.assertEqual(values["--user"], [f"{os.getuid()}:{os.getgid()}"])
        self.assertNotIn("--network", values)
        self.assertEqual(image, away.image)
        self.assertEqual(container_cmd[:2], ["/bin/bash", "/in/turn.sh"])
        self.assertEqual([v for v in volumes if ":" not in v], [])
        self.assertNotIn("/home/ak", [v.split(":")[1] for v in volumes])

    def test_docker_fake_parses_anonymous_volume_forms_and_rejects_invalid(self):
        docker = str(self.machine / "bin/docker.real")
        (self.machine / "docker/images/acme:1").write_text("{}\n")
        in_dir = self.home.root / "in"
        in_dir.mkdir()
        (in_dir / "check.sh").write_text(
            'test ! -e /home/ak/left && echo ok >/home/ak/left && test -f "$HOME/left"\n')
        base = ["--rm", "--init", "--name", "ak-k-1-1", "--memory", "256m",
                "--volume", f"{in_dir}:/in:ro"]
        for vol_args in (["--volume", "/home/ak"], ["--volume=/home/ak"],
                         ["-v", "/home/ak"], ["-v=/home/ak"]):
            with self.subTest(vol_args=vol_args):
                res = subprocess.run([docker, "run", *base, *vol_args, "acme:1",
                                      "/bin/bash", "/in/check.sh"],
                                     capture_output=True, text=True, timeout=30)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        for bad in (["--volume", "relative/path"], ["--volume", "/"],
                    ["--volume", "/home/ak", "--volume", "/home/ak"]):
            with self.subTest(bad=bad):
                res = subprocess.run([docker, "run", *base, *bad, "acme:1",
                                      "/bin/bash", "/in/check.sh"],
                                     capture_output=True, text=True, timeout=30)
                self.assertEqual(res.returncode, 125)


if __name__ == "__main__":
    unittest.main()
