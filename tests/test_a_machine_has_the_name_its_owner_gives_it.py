"""A machine has the name its owner gives it in `[machine_names]`, keyed by its probe host name."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal
from fixtures.sandbox import Sandbox
from agentkit import (back, config, gate, gitcall, helper, look, machines, notify, orch, record,
                      standby, update, watch)

AT, BOX, OTHER = 1789000000 - 60, "ak@acme-box.example.ts.net", "ak@acme-other.example.ts.net"


def _reading(host):
    return {"checks": [[AT, True]], "said": {
        "at": AT, "name": host, "system": "Linux", "processor": "arm64", "cores": 4,
        "memory_mb": 8192, "free_mb": 4096, "load": 1.0, "disk_free_mb": 102400,
        "battery": False, "power": 1}}


class AMachineHasTheNameItsOwnerGivesIt(Sandbox):
    def setUp(self):
        super().setUp()
        self.cfg, self.rec = config.HOME / config.CONFIG_NAME, config.STATE / "machines.json"
        self.cfg.write_text(f'[machines."{BOX}"]\nwork = ["turns", "tests"]\n[machines."{OTHER}"]\n')
        self.rec.write_text(json.dumps({
            machines.HERE: _reading("acme-home"), BOX: _reading("acme-mini"),
            OTHER: _reading("acme-other")}))
        (copies := config.TMP / standby.COPIES).mkdir(parents=True, exist_ok=True)
        (copies / "acme-vm").write_text("1789000000 50000 acme-boot-1\nyes\n")
        self.stack.enter_context(patch.object(socket, "gethostname", return_value="acme-home"))

    def test_rename_persists_by_host_follows_machine_and_clears_when_empty(self):
        pair = ["ak@dup.one.ts.net", "ak@dup.two.ts.net"]
        self.assertEqual([machines.label(x) for x in (machines.HERE, BOX, "10.0.0.5", "ak@10.0.0.6")],
                         ["this one", "acme-box", "10.0.0.5", "10.0.0.6"])
        self.assertEqual((machines.label(pair[0], pair), machines.label(BOX, [BOX], taken={"acme-box"})),
                         (pair[0], BOX))
        self.assertEqual((machines.rename(BOX, "Mac mini"), os.stat(self.cfg).st_mode & 0o777), ("", 0o600))
        loaded = config.load()
        self.assertEqual((loaded["machine_names"], loaded["machines"][BOX]["work"]),
                         ({"acme-mini": "Mac mini"}, ["turns", "tests"]))
        self.assertEqual((machines.label(BOX), machines.ssh(BOX)[-1]), ("Mac mini", BOX))
        self.rec.write_text(json.dumps({**json.loads(self.rec.read_text()),
                                        "user@10.0.0.9": _reading("acme-mini"),
                                        pair[1]: _reading("acme-mini")}))
        self.assertEqual((machines.label("user@10.0.0.9"), machines.label(pair[0], pair),
                          machines.label(pair[1], pair)), ("Mac mini", "dup", "Mac mini"))
        with patch.object(socket, "gethostname", return_value="acme-mini"):
            self.assertEqual(machines.label(machines.HERE), "Mac mini")
        self.assertEqual((machines.rename(BOX, "mac mini"), machines.label(BOX), machines.rename(BOX, "")),
                         ("", "mac mini", ""))
        self.assertEqual(("machine_names" in config.load(), machines.label(BOX)), (False, "acme-box"))

    def test_a_row_names_and_removes_only_the_machine_it_was_drawn_from(self):
        self.assertEqual(machines.rename(BOX, "Studio"), "")
        drawn = next(machine for machine in machines.known() if machine.name == BOX)
        self.rec.write_text(json.dumps({BOX: _reading("acme-other")}))      # its address is another's
        before, cfg, why = self.cfg.read_bytes(), config.load(), f"{BOX} is another machine now"
        self.assertEqual((machines.rename(BOX, "Mini", drawn), machines.unlist(cfg, drawn)), (why, why))
        self.assertEqual((self.cfg.read_bytes(), cfg), (before, config.load()))
        self.rec.write_text("{}")       # one not read since is still it
        self.assertEqual(machines.rename(BOX, "Mini", drawn), "")
        cfg = config.load()
        self.assertEqual(cfg["machine_names"], {"acme-mini": "Mini"})
        self.assertEqual((machines.unlist(cfg, drawn), cfg["machines"], "machine_names" in cfg),
                         ("", {OTHER: {}}, False))

    def test_refusals_in_rename_and_config_load_independence_from_probe_record(self):
        self.assertEqual((machines.rename(BOX, "x" * 24), machines.rename(BOX, "Mac mini")), ("", ""))
        before = self.cfg.read_bytes()
        for bad in ("Mac mini", "mac mini", "acme-box", BOX, "acme-vm", "this one", "   ", "x" * 25, "a\nb"):
            why = machines.rename(OTHER, bad)
            self.assertTrue(isinstance(why, str) and len(why.split()) >= 3 and self.cfg.read_bytes() == before,
                            (bad, why))
        self.cfg.write_text(self.cfg.read_text() + "[machines.acme-new]\n")
        self.assertIn("not answered", machines.rename("acme-new", "Fresh"))
        # Unusable probe or target hosts (surrogates, blank, control chars) refuse cleanly without touching config.
        before = self.cfg.read_bytes()
        tmp = self.cfg.with_suffix(".tmp")
        for bad_host in ("acme" + chr(0xd800), "   ", "acme\nmini"):
            self.rec.write_text(json.dumps({BOX: _reading(bad_host)}))
            why = machines.rename(BOX, "Studio")
            self.assertTrue(why and len(why.split()) >= 3 and why.isprintable() and why.encode("utf-8")
                            and self.cfg.read_bytes() == before and not tmp.exists(), (bad_host, why))
            self.assertEqual((machines.rename(BOX, ""), self.cfg.read_bytes()), ("", before))
        why = machines.rename("acme" + chr(0xd800), "Studio")
        self.assertTrue(why and len(why.split()) >= 3 and why.isprintable() and why.encode("utf-8")
                        and self.cfg.read_bytes() == before and not tmp.exists(), why)
        loaded = config.load()
        for bad_cfg in ({**loaded, "machine_names": {"acme" + chr(0xd800): "Studio"}},
                        {**loaded, "machine_names": {"acme-mini": "Studio" + chr(0xd800)}}):
            self.assertRaises(config.Error, config.save, bad_cfg)
            self.assertTrue(self.cfg.read_bytes() == before and not tmp.exists())
        # A name matching a machine's own short address stays loadable if its host name changes or
        # machines.json disappears, and can still be changed or cleared through rename().
        studio = "ak@studio.example.ts.net"
        self.cfg.write_text(f'[machines."{studio}"]\n[machines."{OTHER}"]\n[machines.plain]\n')
        self.rec.write_text(json.dumps({studio: _reading("acme-mini"), OTHER: _reading("acme-other"),
                                        "plain": _reading("acme-plain")}))
        self.assertEqual(machines.rename(studio, "Studio"), "")
        self.rec.write_text(json.dumps({studio: _reading("acme-mini.local")}))
        self.assertEqual((config.load()["machine_names"], machines.label(studio)),
                         ({"acme-mini": "Studio"}, "studio"))
        self.rec.unlink()
        self.assertEqual((config.load()["machine_names"], machines.label(studio)),
                         ({"acme-mini": "Studio"}, "studio"))
        self.assertEqual((machines.rename("acme-mini", ""), "machine_names" in config.load()), ("", False))
        # Hand-edited address collisions load cleanly and never cause two machines to share a label.
        self.rec.write_text(json.dumps({studio: _reading("acme-mini"), OTHER: _reading("acme-other"),
                                        "plain": _reading("acme-plain")}))
        base, long_name = self.cfg.read_text(), "z" * 25
        self.cfg.write_text(base + '\n[machine_names]\nacme-mini = "acme-other"\n')
        config.load()
        self.assertEqual((machines.label(studio), machines.label(OTHER)), ("acme-other", OTHER))
        self.cfg.write_text(base + '\n[machine_names]\nacme-mini = "plain"\n')
        config.load()
        self.assertEqual((machines.label(studio), machines.label("plain")), ("studio", "plain"))
        for toml in ('machine_names = "bad"\n' + base, base + '\n[machine_names]\nacme-mini = ""\n',
                     base + f'\n[machine_names]\nacme-mini = "{long_name}"\n',
                     base + '\n[machine_names]\nacme-mini = "this one"\n',
                     base + '\n[machine_names]\nacme-mini = "Dup"\nacme-other = "dup"\n'):
            self.cfg.write_text(toml)
            self.assertRaises(config.Error, config.load)

    def test_commands_notices_helpers_and_standby_use_given_names(self):
        pages, seen, out, shown = [], [], io.StringIO(), io.StringIO()
        self.stack.enter_context(patch.object(
            notify, "page", side_effect=lambda *a, **kw: pages.append(kw["line"]) or 0))
        with patch.object(gate, "_run_readings",
                          return_value={"cpus": 8, "free_mb": 4096, "mem_total_mb": 16384}), \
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
        self.assertEqual(machines.add(BOX), "Mac mini is a machine already")
        self.assertEqual(standby._elsewhere(BOX), ["this machine is not a client of Mac mini"])
        repo = self.root / "repo"
        (repo / "tools/helper").mkdir(parents=True)
        (repo / "tools/helper/Containerfile").write_text("FROM scratch\n")
        for cmd in (["init", "-q"], ["add", "."],
                    ["-c", "user.name=a", "-c", "user.email=a@example.com", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", str(repo), *cmd], check=True)
        gone = subprocess.CompletedProcess([], 255, "", "")
        with patch.object(helper, "_remote", return_value=gone), \
                patch.object(helper, "piece", return_value=["ssh", "x"]):
            _, why = helper.start(1, 500, repo, lambda _: None, "true")
        self.assertTrue("helper Mac mini did not answer" in why and BOX not in why, why)
        away = helper.Away(BOX, "k1", "img", "repo", 1, 2, 500, 1, "main", "main", ())
        logs = []
        with patch.object(helper, "start", return_value=(away, "")), \
                patch.object(helper, "piece", return_value=["true"]), \
                patch.object(helper, "reports", return_value=(b"",) * 4), \
                patch.object(helper, "finish"), \
                patch.object(gate.worker, "limited", return_value=(0, "", False)):
            ok, text = gate.run_round(
                ["true"], repo, self.root / "dw.log", self.root / "art", 30, logs.append, 60, None)
        self.assertTrue(ok and "done-when on the suite helper Mac mini" in logs[0]
                        and "On the suite helper Mac mini" in text and BOX not in logs[0] + text)
        (config.STATE / "server").write_text("home-ssh\n")
        (folder := config.TMP / standby.FOLDER).mkdir(parents=True, exist_ok=True)
        stamp = "1789000000.0 50000.0 b1"
        (folder / standby.COPIED).write_text(f"{stamp}\nhome-ssh\n")
        (folder / standby.FAILING).write_text(f"{stamp}\n{stamp}\n")
        with patch.object(socket, "gethostname", return_value="acme-vm"), \
                patch.dict(os.environ, {"AK_NOW": "1789002000 52000 b1"}), redirect_stdout(shown), \
                patch.object(back, "put_back",
                             side_effect=lambda why, wait=0, **_kw: seen.append(why) or 0):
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
            self.assertEqual(home.ak("standby", "--copied", "acme-vm",
                                     *home.ak("standby", "--began").out.split(), "yes").code, 0)
            term = Terminal(home, size=(140, 40), env={"NO_COLOR": "1", "AK_NOW": "1789000180 50180 acme-boot-1"})
            step = lambda wait, *keys: (got := term.wait(wait), keys and term.keys(*keys))[0]
            step("esc leave", "c")
            cfg_screen = term.wait(lambda s: "agentkit · config " in s and "Machines" in s and "esc back" in s)
            for _ in range(12):
                if "› Machines" in cfg_screen:
                    break
                cur = next(line for line in cfg_screen.splitlines() if "›" in line)
                term.keys("Down")
                cfg_screen = term.wait(lambda s, prev=cur: any("›" in line and line != prev
                                                               for line in s.splitlines()))
            self.assertIn("› Machines", cfg_screen)
            term.keys("Enter")
            screen = step(lambda s: "config · machines" in s and "+ add a machine" in s,
                          "Down", "Left", "Left", "Space")      # its builds mark, on its row
            self.assertTrue(all(n in screen for n in ("Home Studio", "Mac mini", "Backup Box")) and BOX not in screen)
            step(lambda s: "› Mac mini" in s and "□ builds" in s.split("› Mac mini")[1],
                 *["Escape"] * 3)
            self.assertEqual((akconfig.read(home)["machines"][BOX]["work"], term.exit_code()), (["tests"], 0))
            home.write(".agentkit/state/server", "acme-mini\n")
            self.assertIn("client of Mac mini", home.ak("run", "status").err)

    def test_single_machine_label_matches_machines_across_stand_ins_and_removed_aliases(self):
        copies = config.TMP / standby.COPIES
        stamp = "1789000000 50000 acme-boot-1\nyes\n"
        # A separate stand-in with the same short name forces the listed helper to its full address;
        # a joined stand-in (same probe host) or colliding stand-in pair does not.
        (copies / "acme-box").write_text(stamp)
        self.assertEqual(machines.label(BOX), BOX)
        (copies / "acme-box").unlink()
        (copies / "acme-mini").write_text(stamp)
        self.assertEqual(machines.label(BOX), "acme-box")
        (copies / "acme-box.one").write_text(stamp)
        (copies / "acme-box.two").write_text(stamp)
        self.assertEqual(machines.label(BOX), "acme-box")
        (copies / "acme-box.one").unlink()
        (copies / "acme-box.two").unlink()
        self.cfg.write_text(self.cfg.read_text() + '\n[machine_names]\nacme-vm = "Acme-Box"\n')
        self.assertEqual(machines.label(BOX), BOX)
        self.assertEqual(machines.rename("acme-vm", ""), "")

        # A removed alias with the same probe host keeps the visible machine's, home's, or
        # separate stand-in's name (including custom labels).
        runner, west = "runner", "ak@runner.west.test"
        self.cfg.write_text(f'[machines."{west}"]\n[machines."{OTHER}"]\n')
        self.rec.write_text(json.dumps({
            machines.HERE: _reading("acme-home"), runner: _reading("acme-mini"),
            west: _reading("acme-west"), OTHER: _reading("acme-other"),
            "old-home": _reading("acme-home"), "old-west": _reading("acme-west")}))
        self.assertEqual((machines.label("old-home"), machines.label("old-west"),
                          machines.label(runner)), ("this one", "runner", "acme-mini"))
        self.assertEqual((machines.rename(machines.HERE, "Home Box"),
                          machines.rename("acme-mini", "Backup Box")), ("", ""))
        self.assertEqual((machines.label("old-home"), machines.label(runner)),
                         ("Home Box", "Backup Box"))
        cfg = {"machines": {"old-home": {}}, "machine_names": {"acme-home": "Home Box"}}
        drawn = machines.Machine("old-home", [], _reading("acme-home")["said"])
        self.assertEqual(machines.unlist(cfg, drawn), "")       # an address of the home's own
        self.assertEqual(cfg, {"machine_names": {"acme-home": "Home Box"}})

        # Without a matching stand-in, a removed different machine never steals a listed label:
        # a non-bare alias uses its full address; a bare alias prefers its distinct host, else a
        # clearly separate label, while keeping its custom name or bare alias when uncontested.
        (copies / "acme-mini").unlink()
        self.assertEqual(machines.label(runner), "Backup Box")
        self.assertEqual(machines.rename("acme-mini", ""), "")
        self.assertEqual(machines.label(runner), "acme-mini")
        self.assertEqual(machines.label("ak@runner.east.test"), "ak@runner.east.test")
        self.assertEqual(machines.label("uncontested"), "uncontested")
        self.rec.write_text(json.dumps({
            west: _reading("acme-west"), OTHER: _reading("acme-second"),
            runner: _reading("acme-other"), "ak@studio.old.test": _reading("acme-studio")}))
        self.cfg.write_text(f'[machines."{west}"]\n[machines."{OTHER}"]\n'
                            '[machine_names]\nacme-studio = "runner"\n')
        self.assertEqual((machines.label("ak@studio.old.test"), machines.label(runner)),
                         ("studio", "runner (acme-other)"))
        self.rec.write_text(json.dumps({west: _reading("acme-west"), runner: _reading("runner")}))
        self.assertEqual(machines.label(runner), "runner (removed)")
        for bad_host in ("acme-" + chr(0xd800), "acme\nmini"):
            self.rec.write_text(json.dumps({west: _reading("acme-west"), runner: _reading(bad_host)}))
            self.assertEqual(machines.label(runner), "runner (removed)")
        self.rec.unlink()
        self.assertEqual(machines.label(runner), "runner (removed)")
        # Unusable probe text neither merges unrelated machines nor corrupts rename() identity,
        # and owner names validate after stripping whitespace such as trailing NBSP.
        self.cfg.write_text(f'[machines."{west}"]\n[machine_names]\nrunner = "West\xa0"\n')
        self.rec.write_text(json.dumps({west: _reading("runner"), runner: _reading("acme-mini\n")}))
        self.assertEqual((machines.label(west), machines.label(runner), machines.rename(runner, ""),
                          machines.label(west)), ("West", "runner", "", "West"))
        self.rec.write_text(json.dumps({west: _reading(" "), "ak@builder.east.test": _reading(" ")}))
        self.assertEqual((machines.label(west), machines.label("ak@builder.east.test")),
                         ("runner", "builder"))
        # A removed alias matching a stand-in host cannot rename that stand-in peer for Machines.
        self.cfg.write_text(f'[machines."{west}"]\n[machine_names]\noldhost = "Studio"\n')
        self.rec.write_text(json.dumps({
            west: _reading("build"), "runner.east": _reading("oldhost"),
            "old-west": _reading("runner.west")}))
        for shost in ("runner.east", "runner.west"):
            (copies / shost).write_text(stamp)
        self.assertEqual((machines.label(west), machines.label("old-west")),
                         ("runner", "runner.west"))
        # Explicit names/taken/cfg/record/host callers keep their contract without reading stand-ins.
        with patch.object(standby, "copies", side_effect=AssertionError("unexpected copies read")):
            self.assertEqual((machines.label(BOX, [BOX], cfg={}, record={}),
                              machines.label("acme-vm", host="acme-vm", cfg={}, record={}),
                              machines.label(west, taken={"runner"}, host="acme-west", cfg={}, record={})),
                             ("acme-box", "acme-vm", west))

    def test_label_fails_softly_reuses_within_look_pass_keeps_writes_live_and_propagates_stops(self):
        self.assertEqual(machines.rename(BOX, "Studio"), "")
        self.assertEqual(machines.label(BOX), "Studio")
        # Non-regular machines.json (FIFO) or config.toml never blocks waiting for a writer.
        self.rec.unlink()
        os.mkfifo(self.rec)
        old = signal.signal(signal.SIGALRM, lambda *a: (_ for _ in ()).throw(TimeoutError("blocked")))
        signal.alarm(3)
        try:
            self.assertEqual(machines.label(BOX), "acme-box")
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)
        self.rec.unlink()
        self.rec.write_text(json.dumps({BOX: _reading("acme-mini"), OTHER: _reading("acme-other")}))
        with patch.object(json, "loads", side_effect=RecursionError("deep")):
            self.assertEqual(machines.label(BOX), "acme-box")
            self.assertRaises(RecursionError, machines._write, lambda r: None)
        with patch.object(standby, "copies", side_effect=config.Error("unreadable")):
            self.assertEqual(machines.label(BOX), "Studio")
        # Non-string explicit host or malformed said.name is treated as unknown, not hashed.
        self.assertEqual(machines.rename(machines.HERE, "Home Studio"), "")
        for bad in (["acme-mini"], {"name": "acme-mini"}, 123, ""):
            self.assertEqual((machines.label(BOX, host=bad), machines.label(machines.HERE, host=bad),
                              machines.label("acme-vm", host=bad)),
                             ("acme-box", machines.HERE, "acme-vm"))
        self.rec.write_text(json.dumps({BOX: _reading(["acme-mini"])}))
        doctor_out = io.StringIO()
        with patch.object(watch.orch, "slice_line", return_value="test"), \
                patch.object(watch, "tick_health", return_value=("ok", False)), \
                patch.object(config, "catalog", return_value=[]), \
                patch.object(config, "catalog_now"), redirect_stdout(doctor_out):
            self.assertEqual(watch.doctor([]), 0)
        self.assertTrue("machine  Home Studio:" in doctor_out.getvalue()
                        and "machine  acme-box:" in doctor_out.getvalue()
                        and "effort  " in doctor_out.getvalue(), doctor_out.getvalue())
        self.assertEqual(machines.rename(machines.HERE, ""), "")
        self.rec.write_text(json.dumps({BOX: _reading("acme-mini"), OTHER: _reading("acme-other")}))

        # Within one look pass, config, record and stand-ins are read once; next pass reads fresh,
        # and writes under their lock never read stale cached data.
        reads = {"cfg": 0, "rec": 0, "copies": 0}
        count = lambda k, fn: lambda *a, **kw: (reads.__setitem__(k, reads[k] + 1), fn(*a, **kw))[1]
        with (patch.object(config, "_read_toml", side_effect=count("cfg", config._read_toml)),
              patch.object(machines, "_record", side_effect=count("rec", machines._record)),
              patch.object(standby, "copies", side_effect=count("copies", standby.copies))):
            with look.one_look():
                self.assertEqual((machines.label(BOX), machines.label(OTHER), machines.label("gone")),
                                 ("Studio", "acme-other", "gone"))
                self.assertEqual(reads, {"cfg": 1, "rec": 1, "copies": 1})
                # External disk writes after the pass started are preserved by _write and rename.
                self.rec.write_text(json.dumps({BOX: _reading("acme-mini"), OTHER: _reading("acme-other"),
                                                "ext": _reading("acme-ext")}))
                machines._write(lambda r: r.setdefault("new", _reading("acme-new")))
                saved = json.loads(self.rec.read_text())
                self.assertTrue("ext" in saved and "new" in saved)
                self.cfg.write_text(self.cfg.read_text() + '[machines."ak@ext.example.ts.net"]\n')
                self.assertEqual(machines.rename(BOX, "Mini"), "")
                self.assertIn("ak@ext.example.ts.net", config.load()["machines"])
                self.assertEqual(machines.label(BOX), "Mini")
            self.assertEqual(machines.label(BOX), "Mini")
            self.assertGreater(reads["rec"], 1)

        # Stops must never be swallowed by soft-failure display readers or rename.
        for stop in (gitcall.Stopped("stop"), record.StopRequested("stop")):
            with patch.object(config, "_read_toml", side_effect=stop):
                self.assertRaises(type(stop), machines.label, BOX)
            with patch.object(machines, "_record", side_effect=stop):
                self.assertRaises(type(stop), machines.label, BOX)
            with patch.object(standby, "copies", side_effect=stop):
                self.assertRaises(type(stop), machines.label, BOX)
                self.assertRaises(type(stop), machines.rename, BOX, "Renamed")


if __name__ == "__main__":
    unittest.main()
