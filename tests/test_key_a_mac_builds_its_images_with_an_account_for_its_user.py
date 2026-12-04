"""A Mac builds each suite's image for its user, handed AK_UID and AK_GID as on Linux, and names it
for them with `-UID-GID` after ak's tag, so an image it built before for no user is not used
again; `run` and `turn` use the image their suite's `prepare` recorded, so a suite prepared
before keeps its own.

Black-box, on the fake Mac of tests/fixtures/akmac.py, which holds the suite's image as ak names
it, built before with no build args.
"""
import io, json, os, shlex, subprocess, sys, tarfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akmac
from fixtures.akbin import Home

REPO = Path(__file__).resolve().parents[1]
SCRIPT = "".join((REPO / p).read_text() for p in
                 ("tools/machine.sh", "tools/helper/linux.sh", "tools/helper/mac.sh"))
IMAGE = "ak-helper-acme:0123456789ab"


class AMacBuildsItsImagesWithAnAccountForItsUser(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(Home())
        self.mac = akmac.install(self.home)
        self.root, self.images = self.mac / "home/.agentkit-helper", self.mac / "container/images"
        (self.images / IMAGE).write_text("{}")

    def helper(self, *verb, parcel=b""):
        return subprocess.run([self.home.bin / "ssh", "acme-mac", shlex.join(
            ["bash", "-c", SCRIPT, "mac.sh", *map(str, verb)])], input=parcel,
            capture_output=True, timeout=60)

    def ran(self):
        return [json.loads(line)["image"]
                for line in (self.mac / "container/runs.jsonl").read_text().splitlines()]

    def test_prepare_builds_the_image_for_the_mac_s_user_and_a_turn_runs_on_it(self):
        repo = self.home.root / "acme"
        git = ["git", "-C", repo, "-c", "user.name=a", "-c", "user.email=a@a"]
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "start"], check=True)
        out = lambda *args: subprocess.run([*git, *args], capture_output=True, check=True).stdout
        parcel = io.BytesIO()
        with tarfile.open(fileobj=parcel, mode="w") as tar:
            for name, data in {"image/Containerfile": b"FROM acme/base\n", "turn.sh": b"true\n",
                               "heads": out("rev-parse", "HEAD", "HEAD").replace(b"\n", b" ", 1),
                               "repo.bundle": out("bundle", "create", "-", "HEAD")}.items():
                info = tarfile.TarInfo(name); info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        prepare = self.helper("prepare", "new", IMAGE, "acme", parcel=parcel.getvalue())
        self.assertEqual(prepare.returncode, 0, prepare.stderr)
        ours = f"{IMAGE}-{os.getuid()}-{os.getgid()}"
        self.assertEqual(json.loads((self.images / ours).read_text()),
                         {"AK_UID": str(os.getuid()), "AK_GID": str(os.getgid())})
        turn = self.helper("turn", "new", IMAGE, 512, "acme", "--")
        self.assertEqual((turn.returncode, self.ran()), (0, [ours]), turn.stderr)

    def test_a_piece_of_a_suite_prepared_before_runs_on_the_old_image(self):
        for path in ("old/image", "mirrors/acme"): (self.root / path).mkdir(parents=True)
        (self.root / "old/image/name").write_text(f"{IMAGE}\n")
        (self.root / "old/piece.sh").write_text("true\n")
        run = self.helper("run", "old", IMAGE, "ak-old-1", 2, 512, "acme")
        self.assertEqual((run.returncode, self.ran()), (0, [IMAGE]), run.stderr)


if __name__ == "__main__": unittest.main()
