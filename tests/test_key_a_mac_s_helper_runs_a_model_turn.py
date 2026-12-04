"""A Mac's helper runs a model turn in Apple's `container`: turn.sh in a VM with a network, as the
volumes' owner, under caffeinate, both logs streamed whole (including a mid-turn cut, a read cut
short, and final bytes), collected without `._` metadata and finished; on battery `turn` exits 251.
"""
import io, json, os, select, shlex, signal, subprocess, sys, tarfile, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akmac
from fixtures.akbin import Home

REPO = Path(__file__).resolve().parents[1]
SCRIPT = "".join((REPO / p).read_text() for p in
                 ("tools/machine.sh", "tools/helper/linux.sh", "tools/helper/mac.sh"))
IMAGE = "ak-helper-acme:0123456789ab"
TURN = ('exec 2>"$1/stderr.log"; { acme-harness; echo "0123456789-long-before-cut"; }'
        ' >>"$1/events.jsonl"; echo begun >&2; echo made >made.txt;'
        ' mkdir -p "$HOME/.acme" && echo saved >"$HOME/.acme/note";'
        ' until [ -e "$2" ]; do sleep 0.05; done; printf "cut\\n" >"$1/events.jsonl";'
        ' until [ -e "$3" ]; do sleep 0.05; done; printf end >>"$1/events.jsonl"; printf ended >&2')


def drain(proc, streams, stop, timeout=30):
    deadline = time.monotonic() + timeout
    fds = {s.fileno(): i for i, s in enumerate((proc.stdout, proc.stderr))}
    while fds and not stop():
        left = deadline - time.monotonic()
        if left <= 0: raise TimeoutError(f"timed out waiting on helper: {streams!r}")
        for fd in select.select(list(fds), [], [], min(left, 0.2))[0]:
            chunk = os.read(fd, 65536)
            if chunk: streams[fds[fd]] += chunk
            else: del fds[fd]


def kill_group(proc):
    """End every process the helper started, the fake VM's among them."""
    for s in (proc.stdin, proc.stdout, proc.stderr):
        if s: s.close()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try: os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError: break
        if proc.poll() is None: proc.wait(timeout=max(0.1, deadline - time.monotonic()))
        else: time.sleep(0.02)
    proc.wait(timeout=max(0.1, deadline - time.monotonic()))


class AMacSHelperRunsAModelTurn(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(Home())
        self.mac = akmac.install(self.home)
        self.root = self.mac / "home/.agentkit-helper"
        place = self.root / "harness/acme-harness/1.0.0"; place.mkdir(parents=True)
        (program := place / "acme-harness").write_text("#!/bin/sh\necho from-harness\n")
        program.chmod(0o755)
        self.repo = self.home.root / "acme"; self.repo.mkdir()
        self.git("init", "-q"); self.git("commit", "-q", "--allow-empty", "-m", "start")

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, "-c", "user.name=a", "-c", "user.email=a@a",
                               *args], capture_output=True, check=True, timeout=30).stdout

    def helper(self, *verb, **kwargs):
        proc = subprocess.Popen([self.home.bin / "ssh", "acme-mac", shlex.join(
            ["bash", "-c", SCRIPT, "mac.sh", *map(str, verb)])], stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, start_new_session=True, **kwargs)
        self.addCleanup(kill_group, proc)
        return proc

    def prepare(self, key, events=b"pre\n"):
        parcel = io.BytesIO()
        with tarfile.open(fileobj=parcel, mode="w") as tar:
            for name, data in {
                    "image/Containerfile": b"FROM acme/base\n", "paths": b"",
                    "heads": self.git("rev-parse", "HEAD", "HEAD").replace(b"\n", b" ", 1),
                    "repo.bundle": self.git("bundle", "create", "-", "HEAD"),
                    "turn.sh": (REPO / "tools/helper/turn.sh").read_bytes(),
                    "harness": b"acme-harness/1.0.0/acme-harness", "lent": b".cred\0",
                    "home/.cred": b"secret", "env": f"HOME={self.home.path}\0".encode(),
                    "out/events.jsonl": events}.items():
                info = tarfile.TarInfo(name); info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        run = self.helper("prepare", key, IMAGE, "acme", stdin=subprocess.PIPE)
        run.communicate(parcel.getvalue(), timeout=30)
        return run.returncode

    def turn(self, key, *cmd, **kwargs):
        out, work = self.home.root / "out", self.home.root / "work"
        return self.helper("turn", key, IMAGE, "2048", "acme", f"home:{self.home.path}",
                           f"work:{work}", f"out:{out}", "--", work, REPO, "", "main", *cmd, **kwargs)

    def test_a_turn_runs_in_a_vm_and_streams_and_collects(self):
        self.assertEqual(self.prepare("k"), 0)
        out, work, gate1, gate2 = (self.home.root / n for n in ("out", "work", "gate1", "gate2"))
        turn = self.turn("k", "bash", "-c", TURN, "acme-turn", out, gate1, gate2, stdin=subprocess.PIPE)
        streams, first = [b"", b""], b"pre\nfrom-harness\n0123456789-long-before-cut\n"
        drain(turn, streams, lambda: streams[0] == first and streams[1] == b"begun\n")
        self.assertIsNone(turn.poll()); gate1.touch()
        drain(turn, streams, lambda: streams[0] == first + b"cut\n")
        self.assertIsNone(turn.poll()); gate2.touch()
        drain(turn, streams, lambda: False); turn.stdin.close()
        self.assertEqual((turn.wait(timeout=30), streams, (self.root / "k/home/.cred").exists()),
                         (0, [first + b"cut\nend", b"begun\nended"], False))
        run, = map(json.loads, (self.mac / "container/runs.jsonl").read_text().splitlines())
        caff = sorted(line.split()[1:3] for line in (self.mac / "caffeinate").read_text().splitlines())
        self.assertEqual((run["flags"], run["image"], caff), ({
            "--rm": True, "--init": True, "--progress": "none", "--kernel-arg": "psi=1",
            "--masked-path": "NONE", "--read-only-path": "NONE",
            "--user": f"{os.getuid()}:{os.getgid()}", "--memory": "2048m", "--name": "ak-k-turn"},
            f"{IMAGE}-{os.getuid()}-{os.getgid()}", [["-is", "container"], ["-is", "sh"]]))
        self.assertEqual(set(run["links"]), {"/in", "/mirror", "/harness", str(self.home.path), str(work), str(out)})
        self.assertTrue(all(p.startswith(f"{self.root}/") for p in run["links"].values()))
        collect = self.helper("collect", "k", ".acme")
        back, err = collect.communicate(timeout=30); self.assertEqual(collect.returncode, 0, err)
        with tarfile.open(fileobj=io.BytesIO(back)) as tar:
            files = {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}
        self.assertFalse(any(p.startswith("._") for n in files for p in n.split("/")))
        self.assertEqual({k: files[k] for k in ("code", "out/events.jsonl", "out/stderr.log", "home/.acme/note")},
                         {"code": b"0\n", "out/events.jsonl": b"cut\nend",
                          "out/stderr.log": b"begun\nended", "home/.acme/note": b"saved\n"})
        (self.repo / "back.bundle").write_bytes(files["back.bundle"])
        self.git("fetch", "-q", "back.bundle", "refs/ak/left")
        finish = self.helper("finish", "k"); finish.communicate(timeout=30)
        self.assertEqual((self.git("show", "FETCH_HEAD:made.txt"), finish.returncode, (self.root / "k").exists()),
                         (b"made\n", 0, False))

    def test_a_read_cut_short_sends_what_is_written_after(self):
        self.assertEqual(self.prepare("c", events=b"x" * 100), 0)
        tail, real, done = self.mac / "bin/tail", self.mac / "bin/tail.real", self.home.root / "cut"
        tail.rename(real)
        tail.write_text(f'#!/bin/sh\nif [ ! -e "{done}" ] && [ "${{3##*/}}" = events.jsonl ]; then'
                        f'\n  printf "%050d" 0 >"$3"\n  "{real}" "$@"; code=$?; : >"{done}"'
                        f'\n  exit "$code"\nfi\nexec "{real}" "$@"\n'); tail.chmod(0o755)
        cmd = 'until [ -e "$2" ]; do sleep 0.05; done; printf "%060d%s\\n" 0 after >>"$1/events.jsonl"'
        turn = self.turn("c", "bash", "-c", cmd, "acme-turn", self.home.root / "out", done)
        got, err = turn.communicate(timeout=30)
        self.assertEqual((turn.returncode, got), (0, b"0" * 50 + b"0" * 60 + b"after\n"), err)

    def test_on_battery_turn_exits_251_without_starting_a_vm(self):
        self.assertEqual(self.prepare("b"), 0)
        (self.mac / "battery").touch()
        turn = self.turn("b", "true"); turn.communicate(timeout=30)
        self.assertEqual((turn.returncode, (self.mac / "container/runs.jsonl").exists(),
                          (self.mac / "caffeinate").exists(), (self.root / "b/home/.cred").exists()),
                         (251, False, False, False))

if __name__ == "__main__": unittest.main()
