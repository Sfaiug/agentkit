"""A machine has the name its owner gives it in `[machine_names]`, keyed by its probe host name."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal
from fixtures.sandbox import Sandbox
from agentkit import back, config, gate, machines, notify, orch, standby, update, watch

AT, BOX, OTHER = 1789000000 - 60, "ak@acme-box.example.ts.net", "ak@acme-other.example.ts.net"
_reading = lambda h: {"checks": [[AT, True]], "said": {"at": AT, "name": h, "system": "Linux",
    "processor": "arm64", "cores": 4, "memory_mb": 8192, "free_mb": 4096, "load": 1.0,
    "disk_free_mb": 102400, "battery": False, "power": 1}}


class AMachineHasTheNameItsOwnerGivesIt(Sandbox):
    def setUp(self):
        super().setUp()
        self.cfg, self.rec = config.HOME / config.CONFIG_NAME, config.STATE / "machines.json"
        self.cfg.write_text(f'[machines."{BOX}"]\nwork = ["turns", "tests"]\n[machines."{OTHER}"]\n')
        self.rec.write_text(json.dumps({
            machines.HERE: _reading("acme-home"), BOX: _reading("acme-mini"), OTHER: _reading("acme-other")}))
        (copies := config.TMP / standby.COPIES).mkdir(parents=True, exist_ok=True)
        (copies / "acme-vm").write_text("1789000000 50000 acme-boot-1\nyes\n")
        self.stack.enter_context(patch.object(socket, "gethostname", return_value="acme-home"))

    def test_rename_persists_by_host_follows_machine_and_clears_when_empty(self):
        pair = ["ak@dup.one.ts.net", "ak@dup.two.ts.net"]
        self.assertEqual([machines.label(x) for x in (machines.HERE, BOX, "10.0.0.5", "ak@10.0.0.6")],
                         ["this one", "acme-box", "10.0.0.5", "10.0.0.6"])
        self.assertEqual((machines.label(pair[0], pair), machines.label(BOX, [BOX], taken={"acme-box"})), (pair[0], BOX))
        self.assertEqual((machines.rename(BOX, "Mac mini"), os.stat(self.cfg).st_mode & 0o777), ("", 0o600))
        loaded = config.load()
        self.assertEqual((loaded["machine_names"], loaded["machines"][BOX]["work"]),
                         ({"acme-mini": "Mac mini"}, ["turns", "tests"]))
        self.assertEqual((machines.label(BOX), machines.ssh(BOX)[-1]), ("Mac mini", BOX))
        self.rec.write_text(json.dumps({**json.loads(self.rec.read_text()),
                                        "user@10.0.0.9": _reading("acme-mini"), pair[1]: _reading("acme-mini")}))
        self.assertEqual((machines.label("user@10.0.0.9"), machines.label(pair[0], pair),
                          machines.label(pair[1], pair)), ("Mac mini", "dup", "Mac mini"))
        with patch.object(socket, "gethostname", return_value="acme-mini"):
            self.assertEqual(machines.label(machines.HERE), "Mac mini")
        self.assertEqual((machines.rename(BOX, "mac mini"), machines.label(BOX), machines.rename(BOX, "")),
                         ("", "mac mini", ""))
        self.assertEqual(("machine_names" in config.load(), machines.label(BOX)), (False, "acme-box"))

    def test_refusals_in_rename_and_hand_edited_config(self):
        self.assertEqual((machines.rename(BOX, "x" * 24), machines.rename(BOX, "Mac mini")), ("", ""))
        before = self.cfg.read_bytes()
        for bad in ("Mac mini", "mac mini", "acme-box", BOX, "acme-vm", "this one", "   ", "x" * 25, "a\nb"):
            why = machines.rename(OTHER, bad)
            self.assertTrue(isinstance(why, str) and len(why.split()) >= 3 and self.cfg.read_bytes() == before, (bad, why))
        self.cfg.write_text(self.cfg.read_text() + "[machines.acme-new]\n")
        self.assertIn("not answered", machines.rename("acme-new", "Fresh"))
        base, long_name = self.cfg.read_text(), "z" * 25
        for extra in ('machine_names = "bad"\n', '[machine_names]\nacme-mini = ""\n',
                      f'[machine_names]\nacme-mini = "{long_name}"\n',
                      '[machine_names]\nacme-mini = "Dup"\nacme-other = "dup"\n',
                      '[machine_names]\nacme-mini = "acme-other"\n'):
            self.cfg.write_text(extra + base)
            self.assertRaises(config.Error, config.load)

    def test_doctor_run_status_notices_standby_and_clients_use_given_names(self):
        pages, seen, out, shown = [], [], io.StringIO(), io.StringIO()
        self.stack.enter_context(patch.object(notify, "page", side_effect=lambda *a, **kw: pages.append(kw["line"]) or 0))
        with patch.object(gate, "_run_readings", return_value={"cpus": 8, "free_mb": 4096, "mem_total_mb": 16384}), \
                patch.object(watch, "tick_health", return_value=("lock free", False)), \
                patch.object(config, "catalog", return_value=[]), \
                patch.dict(os.environ, {"AK_NOW": "1789004000 54000 acme-boot-1"}), redirect_stdout(out):
            self.assertTrue(gate.host_status_line().startswith("host: 8 cpus"))
            for who, to in ((machines.HERE, "Home Studio"), (BOX, "Mac mini"), ("acme-vm", "Backup Box")):
                self.assertEqual(machines.rename(who, to), "")
            self.assertTrue(gate.host_status_line().startswith("host: Home Studio · 8 cpus"))
            watch.doctor([])
            standby._copies()
            standby._takers()
            standby.tell()
        self.assertTrue(all(s in out.getvalue() for s in ("machine  Home Studio:", "machine  Mac mini:",
                        "machine  acme-other:", "Backup Box copies this machine:", "\nacme-vm\n")))
        (config.STATE / "server").write_text("home-ssh\n")
        (folder := config.TMP / standby.FOLDER).mkdir(parents=True, exist_ok=True)
        stamp = "1789000000.0 50000.0 b1"
        (folder / standby.COPIED).write_text(f"{stamp}\nhome-ssh\n")
        (folder / standby.FAILING).write_text(f"{stamp}\n{stamp}\n")
        with patch.object(socket, "gethostname", return_value="acme-vm"), \
                patch.dict(os.environ, {"AK_NOW": "1789002000 52000 b1"}), redirect_stdout(shown), \
                patch.object(back, "put_back", side_effect=lambda why, wait=0: seen.append(why) or 0):
            standby._shown()
            standby._page("home-ssh", "ssh refused")
            standby._took_over(machines.label("home-ssh"), b"abc123")
            back.main(["--when-broken"])
            watch.main([])
            update.main(["--dry-run"])
            self.assertRaisesRegex(config.Error, "client of Home Studio", orch.main, [])
        self.assertTrue(all(s in shown.getvalue() for s in ("this machine copies Home Studio:",
                        "client of Home Studio", "Home Studio's client")) and len(pages) == 3
                        and all("Home Studio" in p for p in pages) and "Home Studio" in seen[0]
                        and "Backup Box" in pages[0] and "Backup Box" in pages[2])

    @unittest.skipUnless(REAL_TMUX, "no tmux installed")
    def test_machines_screen_shows_given_names_and_keeps_address_keys(self):
        with Home() as home:
            fakeadapter.install(home, claude="pass")
            here = os.uname().nodename
            akconfig.write(home, ["fable"], extra=f'[machines."{BOX}"]\n\n[machine_names]\n'
                           f'{config._toml_key(here)} = "Home Studio"\nacme-mini = "Mac mini"\nacme-vm = "Backup Box"\n')
            home.write(".agentkit/state/machines.json", {machines.HERE: _reading(here), BOX: _reading("acme-mini")})
            home.env["AK_NOW"] = "1789000000 50000 acme-boot-1"
            self.assertEqual(home.ak("standby", "--copied", "acme-vm", *home.ak("standby", "--began").out.split(), "yes").code, 0)
            term = Terminal(home, size=(140, 40), env={"NO_COLOR": "1", "AK_NOW": "1789000180 50180 acme-boot-1"})
            step = lambda wait, *keys: (got := term.wait(wait), keys and term.keys(*keys))[0]
            step("esc leave", "c")
            step(lambda s: "agentkit · config " in s and "Machines" in s, *(["Down"] * 5), "Enter")
            screen = step(lambda s: "config · machines" in s and "+ add a machine" in s, "Down", "Enter")
            self.assertTrue(all(n in screen for n in ("Home Studio", "Mac mini", "Backup Box")) and BOX not in screen)
            step(lambda s: "config · machines · Mac mini" in s and "builds and reviews" in s, "Space")
            step("○ off", *(["Escape"] * 4))
            self.assertEqual((akconfig.read(home)["machines"][BOX]["work"], term.exit_code()), (["tests"], 0))
            home.write(".agentkit/state/server", "acme-mini\n")
            self.assertIn("client of Mac mini", home.ak("run", "status").err)


if __name__ == "__main__":
    unittest.main()
