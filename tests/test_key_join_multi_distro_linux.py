"""tools/join.sh sets up Linux machines across apt-get, dnf, pacman and zypper: installs only
missing packages on non-apt distros, generates SSH host keys before sshd -t when absent, starts
docker and ssh/sshd, stays idempotent, and refuses Linux hosts lacking those package managers.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REPO

JOIN = (REPO / "tools/join.sh").read_text()
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAcme ak@acme-home"
SSHD = "MaxStartups 500:30:1000\nPerSourcePenalties no\n"
BWRAP = shutil.which("bwrap")
STANDIN = """#!{python} -I
import json, os, shutil, sys
from pathlib import Path
HOST = "/usr/bin:/bin"
me, words = Path(sys.argv[0]), sys.argv[1:]
root, name = me.parent.parent, me.name
world = json.loads((root / "world.json").read_text())
def sshd_test():
    return 0 if list(Path("/etc/ssh").glob("ssh_host_*_key")) and os.path.isdir("/run/sshd") else 255
def group_idx(g):
    return [n for n, l in enumerate(Path("/etc/group").read_text().splitlines())
            if len(l.split(":")) >= 3 and l.split(":")[0] == g and l.split(":")[2].isdigit()]
def install(pkgs):
    made = {{"docker.io": ["docker", "dockerd"], "moby-engine": ["docker", "dockerd"],
             "docker": ["docker", "dockerd"], "openssh-server": ["sshd", "ssh-keygen"],
             "openssh": ["sshd", "ssh-keygen"]}}
    for pkg in pkgs:
        for prog in made.get(pkg, [pkg]):
            dst = root / "bin" / prog
            if not dst.exists():
                dst.symlink_to(shutil.which(prog, path=HOST) if prog == "jq" else me.resolve())
        if pkg == "docker.io" and "docker:" not in Path("/etc/group").read_text():
            Path("/etc/group").open("a").write("docker:x:999:\\n")
with (root / "log").open("a") as log:
    print(json.dumps({{"run": [name, *words], "fe": os.environ.get("DEBIAN_FRONTEND")}}), file=log)
if name == "mkdir":
    os.execv(shutil.which(name, path=HOST), [name, *words])
elif name == "useradd":
    Path("/etc/passwd").open("a").write(f"{{words[3]}}:x:1001:1001::/home/{{words[3]}}:{{words[2]}}\\n")
    os.mkdir(f"/home/{{words[3]}}")
elif name == "getent" and words[:1] == ["group"]:
    sys.exit(0 if group_idx(words[1]) else 2)
elif name == "groupadd":
    if not ("-f" in words and group_idx(words[-1])):
        Path("/etc/group").open("a").write(f"{{words[-1]}}:x:999:\\n")
elif name == "usermod":
    groups, mine = Path("/etc/group").read_text().splitlines(), group_idx(words[1])
    if not mine:
        sys.exit(f"usermod: group '{{words[1]}}' does not exist")
    *g, held = groups[mine[0]].split(":")
    groups[mine[0]] = ":".join([*g, ",".join(sorted({{*held.split(","), words[2]}} - {{""}}))])
    Path("/etc/group").write_text("\\n".join(groups) + "\\n")
elif name == "apt-get" and words[:1] == ["install"]:
    install(words[2:])
elif name == "apt-cache":
    sys.exit(0)
elif name == "dnf" and words[:2] == ["install", "-qy"]:
    install(words[2:])
elif name == "pacman" and words[:3] == ["-Syu", "--noconfirm", "--needed"]:
    install(words[3:])
elif name == "zypper" and words[:3] == ["--non-interactive", "install", "-y"]:
    install(words[3:])
elif name == "ssh-keygen" and words == ["-A"]:
    Path("/etc/ssh/ssh_host_ed25519_key").write_text("KEY\\n")
elif name == "sshd":
    sys.exit(sshd_test())
elif name == "systemctl" and words[:2] == ["is-active", "-q"]:
    sys.exit(0 if words[2] in world["active"] else 3)
elif name == "systemctl" and words[0] in ("reload", "start"):
    unit = words[1]
    if (unit in ("ssh", "sshd") and sshd_test()) or (words[0] == "reload" and unit not in world["active"]):
        sys.exit(1)
    world["active"] = sorted({{*world["active"], unit}})
    (root / "world.json").write_text(json.dumps(world))
"""
BASE = ("useradd", "usermod", "groupadd", "getent", "chown", "mkdir", "systemctl", "curl")


@unittest.skipUnless(BWRAP, "no bubblewrap here to bind root's files")
class JoinMultiDistroLinux(unittest.TestCase):
    def machine(self, os_release, mgr, preinstalled=(), active=(), host_key=False):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        for path in ("bin", "home", "ssh", "lib", "run"):
            (root / path).mkdir(parents=True)
        (root / "os-release").write_text(os_release)
        (root / "passwd").write_text("root:x:0:0:root:/root:/bin/bash\n")
        (root / "group").write_text("root:x:0:\n")
        (root / "world.json").write_text(json.dumps({"active": list(active)}))
        if host_key:
            (root / "ssh/ssh_host_ed25519_key").write_text("KEY\n")
        standin = root / "standin"
        standin.write_text(STANDIN.format(python=sys.executable))
        standin.chmod(0o755)
        extras = (*((mgr,) if mgr else ()), *("apt-cache",) * (mgr == "apt-get"), *preinstalled)
        for name in (*BASE, *extras):
            (root / "bin" / name).symlink_to(shutil.which("jq") if name == "jq" else standin)
        for name in ("uname", "id", "grep", "sh", "tail", "chmod"):
            (root / "bin" / name).symlink_to(shutil.which(name))
        return root

    def run_on(self, root, *words):
        (root / "log").write_text("")
        binds = [("os-release", Path("/etc/os-release").resolve()), ("passwd", "/etc/passwd"),
                 ("group", "/etc/group"), ("home", "/home"), ("ssh", "/etc/ssh"),
                 ("lib", "/var/lib"), ("run", "/run")]
        ran = subprocess.run(
            [BWRAP, "--ro-bind", "/", "/", "--dev-bind", "/dev", "/dev", "--bind", root, root,
             *(arg for mine, path in binds for arg in ("--bind", root / mine, path)),
             "--unshare-net", "--unshare-uts", "--hostname", "box-1",
             "--", "/bin/bash", "-s", "--", *words],
            input=JOIN, env={"PATH": str(root / "bin")}, umask=0o002, capture_output=True,
            text=True, timeout=120)
        return ran, [json.loads(line) for line in (root / "log").read_text().splitlines()]

    def state(self, root):
        return {str(p.relative_to(root)): os.readlink(p).removeprefix(str(root))
                if p.is_symlink() else p.read_text() if p.is_file() else None
                for p in sorted(root.rglob("*")) if p.name != "log"}

    def test_fedora_arch_and_opensuse_fresh_setups_are_complete_and_idempotent(self):
        distros = [
            ("ID=fedora\n", "dnf", ["dnf", "install", "-qy", "moby-engine", "git", "jq", "openssh-server"]),
            ("ID=arch\n", "pacman", ["pacman", "-Syu", "--noconfirm", "--needed", "docker", "git", "jq", "openssh"]),
            ("ID=opensuse-tumbleweed\n", "zypper", ["zypper", "--non-interactive", "install", "-y", "docker", "git", "jq", "openssh"]),
        ]
        for os_release, mgr, expected_install in distros:
            with self.subTest(mgr=mgr):
                root = self.machine(os_release, mgr)
                ran, log = self.run_on(root, KEY)
                self.assertEqual((ran.returncode, ran.stdout.splitlines()[-1]), (0, "ak@box-1"), ran.stderr)
                runs = [one["run"] for one in log]
                self.assertIn(expected_install, runs)
                self.assertNotIn("curl", [r[0] for r in runs])
                self.assertLess(runs.index(["ssh-keygen", "-A"]),
                                next(i for i, r in enumerate(runs) if r[:2] == ["sshd", "-t"]))
                self.assertIn(["groupadd", "docker"], runs)
                self.assertIn(["systemctl", "start", "docker"], runs)
                self.assertIn(["systemctl", "start", "sshd"], runs)
                self.assertIn("docker:x:999:ak\n", (root / "group").read_text())
                self.assertEqual((root / "home/ak/.ssh/authorized_keys").read_text(), KEY + "\n")
                self.assertEqual((root / "ssh/sshd_config.d/ak.conf").read_text(), SSHD)
                self.assertEqual(json.loads((root / "world.json").read_text())["active"], ["docker", "sshd"])

                before = self.state(root)
                ran2, log2 = self.run_on(root, KEY)
                self.assertEqual((ran2.returncode, ran2.stdout.splitlines()[-1]), (0, "ak@box-1"), ran2.stderr)
                self.assertEqual(self.state(root), before)
                runs2 = [one["run"] for one in log2]
                self.assertEqual([r for r in runs2 if r[0] in (mgr, "groupadd", "ssh-keygen")
                                  or r[:2] == ["systemctl", "start"]], [])
                self.assertIn(["systemctl", "reload", "sshd"], runs2)

    def test_dnf_host_with_docker_present_installs_only_missing_packages(self):
        root = self.machine("ID=rocky\n", "dnf", preinstalled=("dockerd", "docker", "git", "sshd", "ssh-keygen"),
                            active=("sshd",), host_key=True)
        (root / "group").write_text("root:x:0:\ndocker:x:bad:\n")
        ran, log = self.run_on(root, KEY)
        self.assertEqual((ran.returncode, ran.stdout.splitlines()[-1]), (0, "ak@box-1"), ran.stderr)
        runs = [one["run"] for one in log]
        self.assertEqual([r for r in runs if r[0] == "dnf"], [["dnf", "install", "-qy", "jq"]])
        self.assertLess(runs.index(["getent", "group", "docker"]), runs.index(["groupadd", "docker"]))
        self.assertIn("docker:x:999:ak\n", (root / "group").read_text())
        self.assertNotIn("ssh-keygen", [r[0] for r in runs])
        self.assertIn(["systemctl", "start", "docker"], runs)
        self.assertIn(["systemctl", "reload", "sshd"], runs)
        (root / "bin/getent").unlink()
        ran2, log2 = self.run_on(root, KEY)
        self.assertEqual((ran2.returncode, ["groupadd", "-f", "docker"] in [o["run"] for o in log2]),
                         (0, True), ran2.stderr)

    def test_debian_derivative_uses_apt_get_and_reloads_ssh(self):
        root = self.machine("ID=linuxmint\nID_LIKE=ubuntu\n", "apt-get", preinstalled=("sshd",),
                            active=("ssh",), host_key=True)
        ran, log = self.run_on(root, KEY)
        self.assertEqual((ran.returncode, ran.stdout.splitlines()[-1]), (0, "ak@box-1"), ran.stderr)
        runs = [one["run"] for one in log]
        self.assertIn(["apt-get", "update", "-q"], runs)
        self.assertEqual(next(o["fe"] for o in log if o["run"][:2] == ["apt-get", "install"]), "noninteractive")
        self.assertIn(["systemctl", "reload", "ssh"], runs)
        self.assertNotIn(["systemctl", "start", "docker"], runs)

    def test_unsupported_linux_without_known_package_manager_changes_nothing_and_exits_2(self):
        root = self.machine("ID=alpine\n", None)
        before = self.state(root)
        ran, log = self.run_on(root, KEY)
        self.assertEqual(ran.returncode, 2, ran.stdout + ran.stderr)
        self.assertEqual(ran.stderr.strip(),
                         "This sets up Debian, Ubuntu, Fedora, Arch and openSUSE machines only: nothing here changed.")
        self.assertEqual((log, self.state(root)), ([], before))


if __name__ == "__main__":
    unittest.main()
