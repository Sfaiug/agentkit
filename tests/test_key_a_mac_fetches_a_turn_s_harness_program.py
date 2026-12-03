"""A Mac with Apple silicon fetches a turn's harness program: `prepare` asks for `aarch64` where
`uname -m` says `arm64`, works with macOS's `mv`, replaces a version folder left without its
program, and refuses a directory at the program's path whether brought by a package or left before.
"""
import io, os, shlex, subprocess, sys, tarfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akmac
from fixtures.akbin import Home

REPO = Path(__file__).resolve().parents[1]
SCRIPT = "".join((REPO / p).read_text() for p in
                 ("tools/machine.sh", "tools/helper/linux.sh", "tools/helper/mac.sh"))
IMAGE = "ak-helper-acme:0123456789ab"
PKG, PLAIN, BAD, FAIL = (f"https://acme.test/{n}" for n in (
    "acme-pkg-aarch64.tar.gz", "acme-plain-aarch64", "acme-bad-aarch64.tar.gz", "fail-aarch64"))


def write_tar(path, entries):
    with tarfile.open(path, "w:gz") as tar:
        for name, data, mode in entries:
            info = tarfile.TarInfo(name); info.mode = mode
            if data is None: info.type = tarfile.DIRTYPE; tar.addfile(info)
            else: info.size = len(data); tar.addfile(info, io.BytesIO(data))


class AMacFetchesATurnSHarnessProgram(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(Home())
        self.mac = akmac.install(self.home)
        self.root, self.urls = self.mac / "home/.agentkit-helper", self.mac / "urls"
        write_tar(self.mac / "pkg.tar.gz", (
            ("bin/acme-pkg", b"#!/bin/sh\necho pkg\n", 0o755),
            ("bin/acme-side", b"#!/bin/sh\n", 0o755), ("meta.json", b"{}\n", 0o644)))
        write_tar(self.mac / "bad.tar.gz", (
            ("acme-bad", None, 0o755), ("acme-bad/note", b"not a program\n", 0o644)))
        curl = self.mac / "bin/curl"
        curl.write_text(f'#!/bin/bash\nurl=${{@: -1}}\necho "$url" >>{self.urls}\n'
                        f'case "$url" in {PKG}) cat {self.mac}/pkg.tar.gz ;;'
                        f' {BAD}) cat {self.mac}/bad.tar.gz ;;'
                        f' {PLAIN}) printf "#!/bin/sh\\necho plain\\n" ;; *) exit 22 ;; esac\n')
        curl.chmod(0o755)
        self.repo = self.home.root / "acme"; self.repo.mkdir()
        self.git("init", "-q"); self.git("commit", "-q", "--allow-empty", "-m", "start")

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, "-c", "user.name=a", "-c", "user.email=a@a",
                               *args], capture_output=True, check=True, timeout=30).stdout

    def prepare(self, key, harness, url):
        parcel = io.BytesIO()
        with tarfile.open(fileobj=parcel, mode="w") as tar:
            for name, data in {
                    "image/Containerfile": b"FROM acme/base\n", "paths": b"",
                    "heads": self.git("rev-parse", "HEAD", "HEAD").replace(b"\n", b" ", 1),
                    "repo.bundle": self.git("bundle", "create", "-", "HEAD"),
                    "harness": harness.encode(), "fetch/aarch64": url.encode(),
                    "fetch/x86_64": b"https://acme.test/wrong-x86_64"}.items():
                info = tarfile.TarInfo(name); info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return subprocess.run([self.home.bin / "ssh", "acme-mac", shlex.join(
            ["bash", "-c", SCRIPT, "mac.sh", "prepare", key, IMAGE, "acme"])],
            input=parcel.getvalue(), capture_output=True, timeout=30).returncode

    def test_fetches_aarch64_package_and_plain_program(self):
        self.assertEqual(self.prepare("k1", "acme-pkg/1.0.0/acme-pkg", PKG), 0)
        self.assertEqual(self.prepare("k2", "acme-plain/2.0.0/acme-plain", PLAIN), 0)
        self.assertEqual(self.prepare("k3", "acme-pkg/1.0.0/acme-pkg", PKG), 0)
        self.assertEqual(self.urls.read_text().splitlines(), [PKG, PLAIN])
        pkg = self.root / "harness/acme-pkg/1.0.0/acme-pkg"
        plain = self.root / "harness/acme-plain/2.0.0/acme-plain"
        self.assertTrue(pkg.is_file() and os.access(pkg, os.X_OK) and (pkg.parent / "acme-side").is_file())
        self.assertTrue(plain.is_file() and os.access(plain, os.X_OK))

    def test_replaces_a_version_folder_without_its_program(self):
        empty = self.root / "harness/acme-pkg/1.0.0"; empty.mkdir(parents=True)
        self.assertEqual(self.prepare("k1", "acme-pkg/1.0.0/acme-pkg", PKG), 0)
        self.assertTrue((empty / "acme-pkg").is_file() and os.access(empty / "acme-pkg", os.X_OK))
        self.assertFalse((empty / "1.0.0.part").exists())
        bad = self.root / "harness/acme-plain/2.0.0/acme-plain"; bad.mkdir(parents=True)
        self.assertEqual(self.prepare("k2", "acme-plain/2.0.0/acme-plain", FAIL), 253)
        self.assertEqual(self.prepare("k3", "acme-plain/2.0.0/acme-plain", PLAIN), 0)
        self.assertTrue(bad.is_file() and os.access(bad, os.X_OK))

    def test_package_whose_program_is_a_directory_fails_prepare(self):
        self.assertEqual(self.prepare("k1", "acme-bad/1.0.0/acme-bad", BAD), 253)
        self.assertEqual(self.urls.read_text().splitlines(), [BAD])
        self.assertFalse((self.root / "harness/acme-bad/1.0.0").exists())
        self.assertFalse((self.root / "harness/acme-bad/1.0.0.part").exists())


if __name__ == "__main__": unittest.main()
