"""Linux package install and cron/ssh service helpers via tools/pkg.sh."""

import os, subprocess, tempfile, unittest
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "tools/pkg.sh"
ENV = '#!/bin/sh\nwhile case "$1" in *=*) true ;; *) false ;; esac; do export "$1"; shift; done\nexec "$@"\n'
REC = lambda n: f'#!/bin/sh\nprintf "%s|df=%s" "{n}" "${{DEBIAN_FRONTEND:-}}" >> "$LOG"; for a in "$@"; do printf "|%s" "$a" >> "$LOG"; done; printf "\\n" >> "$LOG"\n'
ARGV = 'for a in "$@"; do printf "|%s" "$a" >> "$LOG"; done; printf "\\n" >> "$LOG"\n'
WRAP = f'#!/bin/sh\nprintf "w" >> "$LOG"; {ARGV}exec "$@"\n'


class PkgInstallAndServices(unittest.TestCase):
    def make_bin(self, files):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-pkg-"); self.addCleanup(tmp.cleanup); root = Path(tmp.name)
        for name, spec in files.items():
            body, mode = spec if isinstance(spec, tuple) else (spec, 0o755); p = root / name; p.write_text(body); p.chmod(mode)
        return root, root / "log"

    def cli(self, path, *args, env=None, cwd=None): return subprocess.run([str(PKG), *args], env={"PATH": str(path), **(env or {})}, cwd=cwd, capture_output=True, text=True, timeout=15)
    def src(self, path, code, *args, env=None): return subprocess.run(["/bin/bash", "-c", f'set -euo pipefail; source "{PKG}"; {code}', *args], env={"PATH": str(path), **(env or {})}, capture_output=True, text=True, timeout=15)
    def check(self, r, log, rc, want, msg=None): self.assertEqual((r.returncode, log.read_text().splitlines()), (rc, want), msg or r.stderr)

    def test_install_managers_no_update_and_edge_cases(self):
        for cmd, extra, want in (
            ("apt-get", {"env": ENV}, ["apt-get|df=noninteractive|update|-y", "apt-get|df=noninteractive|install|-y|--|nodejs|npm|bubblewrap|cron"]),
            ("dnf", {}, ["dnf|df=|install|-y|--|nodejs|npm|bubblewrap|cronie"]), ("pacman", {}, ["pacman|df=|-Syu|--noconfirm|--needed|--|nodejs|npm|bubblewrap|cronie"]),
            ("zypper", {}, ["zypper|df=|--non-interactive|install|--|nodejs|npm|bubblewrap|cronie"]),
        ):
            b, log = self.make_bin({cmd: REC(cmd), **extra})
            self.check(self.cli(b, "install", "nodejs", "npm", "bwrap", "bubblewrap", "cron", env={"LOG": str(log), "AK_PKG_SUDO": ""}), log, 0, want, cmd)
        b, log = self.make_bin({"apt-get": REC("apt-get"), "env": ENV})
        self.check(self.cli(b, "install", "acme", env={"LOG": str(log), "AK_PKG_SUDO": "", "AK_PKG_NO_UPDATE": "1"}), log, 0, ["apt-get|df=noninteractive|install|-y|--|acme"])
        self.assertEqual((self.cli(b, "install", env={"LOG": str(log), "AK_PKG_SUDO": ""}).returncode, len(log.read_text().splitlines())), (0, 1))
        bf, lf = self.make_bin({"apt-get": REC("apt-get") + '[ "$1" = update ] && exit 7\n', "env": ENV})
        self.check(self.cli(bf, "install", "acme", env={"LOG": str(lf), "AK_PKG_SUDO": ""}), lf, 7, ["apt-get|df=noninteractive|update|-y"])
        bd, ld = self.make_bin({"dnf": REC("dnf")})
        self.check(self.src(bd, "shopt -s nocasematch; pkg_install acme ACME", env={"LOG": str(ld), "AK_PKG_SUDO": ""}), ld, 0, ["dnf|df=|install|-y|--|acme|ACME"])
        empty, _ = self.make_bin({}); self.assertEqual((self.cli(empty, "install").returncode, self.cli(empty, "install", "acme").returncode), (0, 1))

    def test_install_sudo_wrapper_secure_path_and_uid(self):
        b, log = self.make_bin({"apt-get": "#!/bin/sh\nexit 99\n", "wrap-sudo": f'#!/bin/sh\nprintf "s" >> "$LOG"; {ARGV}'})
        self.check(self.cli(b, "install", "acme", env={"LOG": str(log), "AK_PKG_SUDO": "wrap-sudo --tag"}), log, 0,
                   ["s|--tag|env|DEBIAN_FRONTEND=noninteractive|apt-get|update|-y", "s|--tag|env|DEBIAN_FRONTEND=noninteractive|apt-get|install|-y|--|acme"])
        secure, slog = self.make_bin({"env": ENV, "apt-get": REC("secure-apt")})
        user, _ = self.make_bin({"apt-get": "#!/bin/sh\nexit 99\n", "id": "#!/bin/sh\necho 1000\n", "sudo": f'#!/bin/sh\n[ "$1" = -E ] || exit 88\nshift\nPATH="{secure}" exec "$@"\n'})
        self.check(self.cli(user, "install", "acme", env={"LOG": str(slog)}), slog, 0, ["secure-apt|df=noninteractive|update|-y", "secure-apt|df=noninteractive|install|-y|--|acme"])
        for uid, extra in (("0", {}), ("1000", {"AK_PKG_SUDO": ""}), ("1000", {"AK_PKG_SUDO": "command"})):
            b, log = self.make_bin({"dnf": REC("dnf"), "id": f"#!/bin/sh\necho {uid}\n", "sudo": "#!/bin/sh\nexit 99\n", "command": "#!/bin/sh\nexit 91\n"})
            self.check(self.cli(b, "install", "acme", env={"LOG": str(log), **extra}), log, 0, ["dnf|df=|install|-y|--|acme"], (uid, extra))

    def test_install_refuses_invalid_names_and_hash_fifo(self):
        b, log = self.make_bin({"apt-get": REC("apt-get"), "env": ENV}); (b / "acme-hit").write_text("")
        for args in (("-flag",), ("acme-",), ("acme/release",), ("!acme",), ("acme=1.0",), ("acme:amd64",), ("acme bar",), ("",), ("   ",), ("acme*",), ("acme", "-flag")):
            r = self.cli(b, "install", *args, env={"LOG": str(log), "AK_PKG_SUDO": ""}, cwd=b); self.assertEqual((r.returncode, log.exists()), (1, False), (args, r.stderr))
        self.check(self.cli(b, "install", "a", "docker.io", "xorg-x11-server-Xvfb", "acme_pkg+1", env={"LOG": str(log), "AK_PKG_SUDO": "", "AK_PKG_NO_UPDATE": "1"}),
                   log, 0, ["apt-get|df=noninteractive|install|-y|--|a|docker.io|xorg-x11-server-Xvfb|acme_pkg+1"])
        for cached, late_bins, call, sudo, want in (
            ("env", {"env": ENV, "apt-get": REC("apt-get")}, "pkg_install acme", "", ["apt-get|df=noninteractive|install|-y|--|acme"]),
            ("dnf", {"dnf": REC("dnf")}, "pkg_install acme", "", ["dnf|df=|install|-y|--|acme"]),
            ("systemctl", {"systemctl": f'#!/bin/sh\n[ "$*" = "is-active -q ssh" ] && exit 0; printf "sc" >> "$LOG"; {ARGV}', "wrap-sudo": WRAP}, "pkg_reload_ssh", "wrap-sudo", ["w|systemctl|reload|ssh", "sc|reload|ssh"]),
        ):
            early, _ = self.make_bin({cached: "#!/bin/sh\nexit 99\n"}); late, log = self.make_bin(late_bins); env = {"LOG": str(log), "AK_PKG_NO_UPDATE": "1", "AK_PKG_SUDO": sudo}
            self.check(self.src(f"{early}:{late}", 'hash "$1"; /bin/rm "$2"; ' + call, "acme", cached, str(early / cached), env=env), log, 0, want, f"rm:{cached}")
            fifo = early / "acme-fifo"; os.mkfifo(fifo, 0o755); fd = os.open(fifo, os.O_RDWR | os.O_NONBLOCK); self.addCleanup(os.close, fd); os.write(fd, b"\0" * 64); log.unlink()
            self.check(self.src(f"{early}:{late}", 'hash "$1"; /bin/mv "$2" "$3"; ' + call, "acme", cached, str(fifo), str(early / cached), env=env), log, 0, want, f"shadow:{cached}")
            log.unlink(); first, _ = self.make_bin({}); second, _ = self.make_bin({cached: "#!/bin/sh\nexit 99\n"})
            self.check(self.src(f"{first}:{second}:{late}", 'hash "$1"; /bin/mv "$2" "$3"; /bin/mv "$4" "$5"; ' + call, "acme", cached, str(late / cached), str(first / cached), str(early / cached), str(second / cached), env=env), log, 0, want, f"replace:{cached}")

    def test_start_cron_and_reload_ssh(self):
        sc_c = f'#!/bin/sh\nprintf "sc" >> "$LOG"; {ARGV}[ "$1" = start ] && [ "$2" = "$OK" ]\n'
        sv_c = f'#!/bin/sh\nprintf "sv" >> "$LOG"; {ARGV}[ "$2" = start ] && [ "$1" = "$OK" ]\n'
        for bins, ok, rc, want in (
            ({"systemctl": sc_c, "service": sv_c}, "cron", 0, ["sc|start|cron"]), ({"systemctl": sc_c, "service": sv_c}, "crond", 0, ["sc|start|cron", "sc|start|crond"]),
            ({"systemctl": sc_c, "service": sv_c}, "none", 1, ["sc|start|cron", "sc|start|crond"]), ({"service": sv_c}, "cron", 0, ["sv|cron|start"]),
            ({"service": sv_c}, "crond", 0, ["sv|cron|start", "sv|crond|start"]), ({"service": sv_c}, "none", 1, ["sv|cron|start", "sv|crond|start"]),
            ({"systemctl": ("#!/bin/sh\nexit 0\n", 0o644), "service": sv_c}, "cron", 0, ["sv|cron|start"]),
        ):
            b, log = self.make_bin(bins); self.check(self.cli(b, "start-cron", env={"LOG": str(log), "OK": ok, "AK_PKG_SUDO": ""}), log, rc, want)
        self.assertEqual(self.cli(self.make_bin({})[0], "start-cron", env={"AK_PKG_SUDO": ""}).returncode, 1)
        b, log = self.make_bin({"service": sv_c, "wrap-sudo": WRAP}); fn = 'systemctl() { printf "fn|%s|%s\\n" "$1" "$2" >> "$LOG"; [ "$2" = crond ]; }'
        self.check(self.src(b, f"{fn}; pkg_start_cron", env={"LOG": str(log), "AK_PKG_SUDO": ""}), log, 0, ["fn|start|cron", "fn|start|crond"])
        for code, sudo, want in ((f"{fn}; pkg_start_cron", "wrap-sudo", ["w|service|cron|start", "sv|cron|start"]), ("shopt -s expand_aliases; alias systemctl='/bin/false'; pkg_start_cron", "", ["sv|cron|start"])):
            log.unlink(); self.check(self.src(b, code, env={"LOG": str(log), "OK": "cron", "AK_PKG_SUDO": sudo}), log, 0, want)
        sc_s = f'#!/bin/sh\nprintf "sc" >> "$LOG"; {ARGV}case "$1" in is-active) [ "$2" = -q ] && [ "$3" = "$ACT" ] ;; reload) exit "${{RRC:-0}}" ;; start) [ "$2" = "$SOK" ] ;; esac\n'
        self.assertEqual(self.cli(self.make_bin({"service": "#!/bin/sh\nexit 0\n"})[0], "reload-ssh", env={"AK_PKG_SUDO": ""}).returncode, 1)
        for extra, rc, want in (
            ({"ACT": "ssh"}, 0, ["sc|is-active|-q|ssh", "sc|reload|ssh"]), ({"ACT": "sshd"}, 0, ["sc|is-active|-q|ssh", "sc|is-active|-q|sshd", "sc|reload|sshd"]),
            ({"ACT": "sshd", "RRC": "6"}, 6, ["sc|is-active|-q|ssh", "sc|is-active|-q|sshd", "sc|reload|sshd"]), ({"ACT": "", "SOK": "ssh"}, 0, ["sc|is-active|-q|ssh", "sc|is-active|-q|sshd", "sc|start|ssh"]),
            ({"ACT": "", "SOK": "sshd"}, 0, ["sc|is-active|-q|ssh", "sc|is-active|-q|sshd", "sc|start|ssh", "sc|start|sshd"]), ({"ACT": "", "SOK": "none"}, 1, ["sc|is-active|-q|ssh", "sc|is-active|-q|sshd", "sc|start|ssh", "sc|start|sshd"]),
        ):
            b, log = self.make_bin({"systemctl": sc_s}); self.check(self.cli(b, "reload-ssh", env={"LOG": str(log), "AK_PKG_SUDO": "", **extra}), log, rc, want)
        b, log = self.make_bin({"systemctl": sc_s, "wrap-sudo": WRAP}); self.check(self.cli(b, "reload-ssh", env={"LOG": str(log), "ACT": "ssh", "AK_PKG_SUDO": "wrap-sudo"}), log, 0, ["sc|is-active|-q|ssh", "w|systemctl|reload|ssh", "sc|reload|ssh"])


if __name__ == "__main__":
    unittest.main()
