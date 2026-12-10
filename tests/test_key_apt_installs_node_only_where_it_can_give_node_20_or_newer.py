"""An install lets apt install node only when apt itself can satisfy node 20+ and npm.

Black-box: install.sh runs a server install in a Home made the account's own; a fake sudo hands
package-installing apt-get calls to real `apt-get -s` against an offline index and records other
apt-get calls without running them, and a fake curl serves a NodeSource script adding node 22.
"""

import json, os, re, shlex, shutil, subprocess, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import LOG, SYSTEM, Home

REAL_APT = shutil.which("apt-get", path=os.pathsep.join(SYSTEM))
REAL_DPKG = shutil.which("dpkg", path=os.pathsep.join(SYSTEM))
NPM_VER, NS_VER = "9.2.0-1", "22.14.0-1nodesource1"
INSTALL_CMDS = {"install", "satisfy", "upgrade", "dist-upgrade", "full-upgrade", "build-dep"}
FAKE_CURL = LOG + 'for a do [ "$a" = https://deb.nodesource.com/setup_22.x ] && exec cat {setup}; done; exit 1\n'


def _fake_sudo(events_path, apt_conf, bindir, *argv):
    args = list(argv[1:] if argv[:1] == ("-E",) else argv)
    if args == ["bash", "-"]:
        return subprocess.call(["bash", "-"])
    if args[:1] != ["apt-get"]:
        return 1
    apt_args, i = args[1:], 0
    while i < len(apt_args) and apt_args[i].startswith("-"):
        i += 2 if apt_args[i] in ("-o", "-c", "-t") else 1
    installed, rc = [], 0
    if (apt_args[i] if i < len(apt_args) else "") in INSTALL_CMDS:
        env = {**os.environ, "LC_ALL": "C", "APT_CONFIG": apt_conf}
        proc = subprocess.run([REAL_APT, "-s", *apt_args], capture_output=True, text=True, env=env)
        rc = proc.returncode
        installed = re.findall(r"^Inst (\S+) (?:\[[^\]]+\] )?\((\S+)", proc.stdout, re.M)
        for pkg, ver in (installed if rc == 0 else ()):
            name = pkg.split(":", 1)[0]
            if name in ("nodejs", "npm"):
                p = Path(bindir) / ("node" if name == "nodejs" else "npm")
                p.write_text(f"#!/bin/sh\necho v{ver}\n" if name == "nodejs" else "#!/bin/sh\nexit 0\n")
                p.chmod(0o755)
    with Path(events_path).open("a") as fh:
        fh.write(json.dumps({"event": "apt-get", "args": apt_args, "rc": rc, "installed": installed}) + "\n")
    return rc


def _stanza(pkg, ver, arch):
    return f"Package: {pkg}\nVersion: {ver}\nArchitecture: {arch}\nFilename: ./{pkg}.deb\nSize: 1\nDescription: test\n\n"


def _indexes(apt_conf):
    env = {"PATH": os.pathsep.join(SYSTEM), "LC_ALL": "C", "APT_CONFIG": str(apt_conf)}
    out = subprocess.check_output([REAL_APT, "--print-uris", "update"], env=env, text=True)
    return [line.rsplit(None, 2)[1] for line in out.splitlines() if line.rsplit(None, 2)[1].endswith("_Packages")]


def _installed(events, ok_only=False):
    return [(p, v) for ev in events
            if ev["event"] == "apt-get" and (not ok_only or ev["rc"] == 0)
            for p, v in ev["installed"]]


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class AptInstallsNodeOnlyWhere20OrNewer(unittest.TestCase):
    def _run_install(self, distro_node, existing_node=None):
        home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        installer.own_home(home)
        installer.without(home, "node", "npm")
        if existing_node:
            home.fake("node", f"#!/bin/sh\necho {existing_node}\n")

        arch = subprocess.check_output([REAL_DPKG, "--print-architecture"], text=True).strip()
        apt = home.root / "apt"
        for name in ("distro", "nodesource", "lists", "sources.list.d", "empty"):
            (apt / name).mkdir(parents=True)
        (apt / "sources.list").write_text(f"deb [trusted=yes] {(apt / 'distro').as_uri()} ./\n")
        (apt / "status").touch()
        apt_conf = apt / "apt.conf"
        apt_conf.write_text("".join(f'{k} "{v}";\n' for k, v in {
            "Dir::Etc::main": "-", "Dir::Etc::parts": apt / "empty",
            "Dir::Etc::sourcelist": apt / "sources.list", "Dir::Etc::sourceparts": apt / "sources.list.d",
            "Dir::Etc::preferences": "-", "Dir::Etc::preferencesparts": apt / "empty",
            "Dir::State::status": apt / "status", "Dir::State::lists": apt / "lists",
            "Dir::Cache::pkgcache": "", "Dir::Cache::srcpkgcache": "", "APT::Architecture": arch,
        }.items()))

        distro_idx = _indexes(apt_conf)[0]
        (apt / "lists" / distro_idx).write_text(_stanza("nodejs", distro_node, arch) + _stanza("npm", NPM_VER, arch))
        ns_list, ns_source = apt / "sources.list.d" / "nodesource.list", f"deb [trusted=yes] {(apt / 'nodesource').as_uri()} ./"
        ns_list.write_text(ns_source + "\n")
        ns_idx = next(idx for idx in _indexes(apt_conf) if idx != distro_idx)
        ns_list.unlink()
        (apt / "nodesource.packages").write_text(_stanza("nodejs", NS_VER, arch))

        events_log, ns_script = home.root / "events.jsonl", apt / "nodesource.sh"
        ns_script.write_text(
            f"printf '%s\\n' {shlex.quote(ns_source)} > {shlex.quote(str(ns_list))}\n"
            f"cp {shlex.quote(str(apt / 'nodesource.packages'))} {shlex.quote(str(apt / 'lists' / ns_idx))}\n"
            f"printf '{{\"event\":\"nodesource\"}}\\n' >> {shlex.quote(str(events_log))}\n")
        sudo_cmd = shlex.join([sys.executable, str(Path(__file__).resolve()), "_sudo",
                               str(events_log), str(apt_conf), str(home.bin)])
        home.fake("sudo", f'#!/bin/sh\nexec {sudo_cmd} "$@"\n')
        home.refuse("curl", FAKE_CURL, setup=shlex.quote(str(ns_script)))

        done = installer.run(home, "--server")
        events = [json.loads(line) for line in events_log.read_text().splitlines()] if events_log.exists() else []
        return done, events, home.calls("curl")

    def test_older_apt_node_is_skipped_and_nodesource_installs_node_22(self):
        for distro_node, existing in (("12.22.9~dfsg-1ubuntu3", None), ("18.19.1+dfsg-6ubuntu5", None),
                                      ("18.19.1+dfsg-6ubuntu5", "v18.19.1")):
            with self.subTest(distro_node=distro_node, existing=existing):
                done, events, _ = self._run_install(distro_node, existing)
                self.assertEqual(done.code, 0, done.out + done.err)
                self.assertNotIn(("nodejs", distro_node), _installed(events), events)
                self.assertNotIn(("npm", NPM_VER), _installed(events), events)
                ns_at = [i for i, ev in enumerate(events) if ev["event"] == "nodesource"]
                self.assertEqual(len(ns_at), 1, events)
                self.assertIn(("nodejs", NS_VER), _installed(events[ns_at[0] + 1:], ok_only=True), events)

    def test_apt_node_20_is_installed_without_fetching_nodesource(self):
        done, events, curls = self._run_install("20.19.2+dfsg-1")
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertIn(("nodejs", "20.19.2+dfsg-1"), _installed(events, ok_only=True), events)
        self.assertIn(("npm", NPM_VER), _installed(events, ok_only=True), events)
        self.assertFalse(any(ev["event"] == "nodesource" for ev in events), events)
        self.assertFalse(any("nodesource" in " ".join(c) for c in curls), curls)

    def test_existing_node_22_asks_neither_apt_nor_nodesource(self):
        done, events, curls = self._run_install("20.19.2+dfsg-1", existing_node="v22.14.0")
        self.assertEqual(done.code, 0, done.out + done.err)
        apt_calls = [ev for ev in events if ev["event"] == "apt-get"]
        self.assertFalse(any("nodejs" in " ".join(ev["args"]) or "npm" in " ".join(ev["args"]) for ev in apt_calls), apt_calls)
        self.assertFalse(any(ev["event"] == "nodesource" for ev in events), events)
        self.assertFalse(any("nodesource" in " ".join(c) for c in curls), curls)


if __name__ == "__main__":
    sys.exit(_fake_sudo(*sys.argv[2:])) if sys.argv[1:2] == ["_sudo"] else unittest.main()
