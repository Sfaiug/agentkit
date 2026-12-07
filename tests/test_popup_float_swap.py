"""Floating `Ctrl-b m` popup swaps (`agentkit/popup_swap.py`, `orch.FLOAT`) on real tmux."""

import fcntl, json, os, pty, re, shlex, shutil, signal, socket, struct, subprocess, sys, tempfile, termios, threading, time, unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]; sys.path[:0] = [str(REPO), str(REPO / "tests")]
from agentkit import config, guard, orch, warm, watch
from test_popup_floats import tmux_words

REAL_TMUX = shutil.which("tmux")
WRAPPER = f"""#!{sys.executable}
import json, os, subprocess, sys
r, s, a = os.environ["WRAP_TMUX"], os.environ["WRAP_SOCK"], sys.argv[1:]
if a == ["-V"]: os.execv(r, [r, "-V"])
if l := os.environ.get("WRAP_LOG"): open(l, "a").write(json.dumps(a) + "\\n")
if (sw := os.environ.get("WRAP_SWITCH")) and a[:1] == ["if-shell"]:
    try: os.replace(sw, sw + ".t"); c, t = open(sw + ".t").read().strip().split("\\t", 1); subprocess.run([r, "-S", s, "switch-client", "-c", c, "-t", t], check=True)
    except FileNotFoundError: pass
os.execv(r, [r, "-S", s, *a])
"""
STANDIN = r"""
import json, os, subprocess, sys, time
from pathlib import Path
root, real, sock, steps, idx = Path(os.environ["SWAP_DIR"]), os.environ["WRAP_TMUX"], os.environ["WRAP_SOCK"], json.loads(os.environ["SWAP_STEPS"]), 0
while True:
    try: os.close(os.open(root / f"c-{idx}", os.O_CREAT | os.O_EXCL)); break
    except FileExistsError: idx += 1
step, opt = steps[idx] if idx < len(steps) else {}, lambda t, k, p=False: subprocess.run([real, "-S", sock, "show-options", "-pqv" if p else "-qv", "-t", t, k], capture_output=True, text=True).stdout.strip()
put, end = (lambda p, s: (p.with_suffix(".part").write_text(s), os.replace(p.with_suffix(".part"), p))), time.monotonic() + 10
while idx == 0 and not opt(os.environ["SWAP_PANE"], "window-style", True) and time.monotonic() < end: time.sleep(0.01)
put(root / f"saw-{idx}.json", json.dumps({"swap": os.environ.get("AGENTKIT_POPUP_SWAP"), "pid": os.getpid(), "reattach": os.environ.get("AGENTKIT_POPUP_REATTACH"),
    "pane": opt(os.environ["SWAP_PANE"], "window-style", True), "sessions": {s: {k: opt(s, k) for k in ("mouse", "@ak_mouse_off", "@ak_was_mouse")} for s in os.environ["SWAP_SIDS"].split(",") if s}}))
if (req := step.get("write")) is not None: put(Path(os.environ["AGENTKIT_POPUP_SWAP"]), req)
if target := step.get("symlink"): os.symlink(target, os.environ["AGENTKIT_POPUP_SWAP"])
while (gate := step.get("wait")) and not os.path.exists(gate): time.sleep(0.01)
if code := step.get("crash"): sys.exit(code)
"""


@unittest.skipUnless(REAL_TMUX and orch.tmux_version() >= orch.FLOATS, "tmux >= 3.3 required")
class PopupFloatSwap(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="pswap-")); self.addCleanup(shutil.rmtree, self.root, True)
        self.sock, self.log, self.wrap, self.standin = (self.root / n for n in ("t.sock", "t.jsonl", "wrap", "s.py"))
        self.wrap.write_text(WRAPPER); self.wrap.chmod(0o755); self.standin.write_text(STANDIN)
        self.env = {k: v for k, v in os.environ.items() if k != "TMUX"} | {"HOME": str(self.root), "TERM": "xterm-256color", "WRAP_TMUX": REAL_TMUX, "WRAP_SOCK": str(self.sock), "WRAP_LOG": str(self.log)}
        self.run_tmux("new-session", "-d", "-s", "s1", "sleep 600"); self.run_tmux("set-option", "-g", "mouse", "on")
        self.addCleanup(subprocess.run, [REAL_TMUX, "-S", str(self.sock), "kill-server"], env=self.env, capture_output=True)
        self.pane, self.sid = self.run_tmux("list-panes", "-t", "s1", "-F", "#{pane_id}"), self.sids()["s1"]

    def run_tmux(self, *args):
        p = subprocess.run([REAL_TMUX, "-S", str(self.sock), *args], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, f"{args}: {p.stderr}"); return p.stdout.strip()

    sids = lambda self: dict(l.split("\t") for l in self.run_tmux("list-sessions", "-F", "#{session_name}\t#{session_id}").splitlines())
    opt = lambda self, t, k, p=False: self.run_tmux("show-options", "-pqv" if p else "-qv", "-t", t, k)

    def attach(self):
        before, (m, s) = set(self.run_tmux("list-clients", "-F", "#{client_name}").splitlines()), pty.openpty()
        fcntl.ioctl(s, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        def drain():
            try:
                while os.read(m, 4096): pass
            except OSError: pass
        threading.Thread(target=drain, daemon=True).start()
        proc = subprocess.Popen([REAL_TMUX, "-S", str(self.sock), "attach-session", "-t", "s1"], stdin=s, stdout=s, stderr=s, env=self.env, preexec_fn=lambda: (os.setsid(), fcntl.ioctl(0, termios.TIOCSCTTY, 0)))
        os.close(s); self.addCleanup(os.close, m); self.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.wait(5)))
        end = time.monotonic() + 10
        while time.monotonic() < end:
            if diff := set(self.run_tmux("list-clients", "-F", "#{client_name}").splitlines()) - before: return next(iter(diff)), str(proc.pid)
            time.sleep(0.02)
        self.fail("client never attached")

    def start(self, client, cpid, steps, *, reattach=True, sids=None, sub="run", extra=None):
        run_dir = self.root / sub; run_dir.mkdir(exist_ok=True)
        cmd = shlex.join(["env", f"SWAP_DIR={run_dir}", f"SWAP_STEPS={json.dumps(steps)}", f"SWAP_PANE={self.pane}", f"SWAP_SIDS={','.join(sids or [self.sid])}", sys.executable, str(self.standin)])
        with patch.dict(os.environ, self.env), patch.multiple(config, HOME=self.root / ".agentkit", STATE=self.root / ".agentkit" / "state", TMP=self.root / "tmp"), \
                patch.object(guard, "real", return_value=str(self.wrap)), patch.object(orch, "popup_command", return_value=cmd), \
                patch.object(orch, "reattach_command", **({"return_value": cmd} if reattach else {"wraps": orch.reattach_command})):
            shell = tmux_words(tmux_words(next(l for l in orch.tmux_conf().read_text().splitlines() if l.startswith("bind-key m ")))[6])[2]
        exp = re.sub(r"##|#\{(pane_id|client_name|q:client_termname|client_pid)\}", lambda m: {"pane_id": self.pane, "client_name": client, "q:client_termname": "xterm-256color", "client_pid": cpid}.get(m[1], "#"), shell)
        job = subprocess.Popen(["sh", "-c", exp], start_new_session=True, env={**self.env, **(extra or {})}, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: job.poll() is None and os.killpg(job.pid, signal.SIGKILL)); return job, run_dir

    def wait_saw(self, run_dir, idx):
        path, end = run_dir / f"saw-{idx}.json", time.monotonic() + 10
        while not path.exists(): self.assertLess(time.monotonic(), end, f"missing {path.name}"); time.sleep(0.02)
        return json.loads(path.read_text())

    def test_swap_lifecycle_reattach_refcount_and_linked_switch(self):
        client, cpid, tricky = *self.attach(), "/tmp/my dir/$var/'q/acme.sock;"
        job, d = self.start(client, cpid, [{"write": f"plain\n{tricky}\n"}, {"write": f"menu\n{tricky}\n"}, {}])
        self.assertEqual(job.wait(15), 0); s0, s1, s2 = (self.wait_saw(d, i) for i in (0, 1, 2))
        self.assertEqual((s1["swap"], s1["reattach"], s2["reattach"], bool(s1["pane"]), Path(s0["swap"]).exists(), s1["sessions"][self.sid], s2["sessions"][self.sid]),
                         (s0["swap"], tricky, tricky, True, False, {"mouse": "off", "@ak_mouse_off": "1", "@ak_was_mouse": ""}, {"mouse": "", "@ak_mouse_off": "", "@ak_was_mouse": ""}))
        calls = [json.loads(l) for l in self.log.read_text().splitlines()]
        self.assertTrue({"-w", "100%", "-h", "100%", "-B", "-s", "fg=terminal,bg=terminal"} <= set(tmux_words(next(c[5] for c in calls if c[:1] == ["if-shell"])))
                        and {"-b", "rounded"} <= set([c for c in calls if c[:1] == ["display-popup"]][-1]))
        strip = {orch.POPUP_SWAP_ENV: "w", orch.POPUP_REATTACH_ENV: "r", warm.RELEASE_ENV: "9"}
        with patch.dict(os.environ, strip): self.assertFalse(strip.keys() & watch._tick_env().keys())
        # warm.py reattach connects to a live Unix socket
        sock_path, srv, tgt = self.root / "menu.sock", socket.socket(socket.AF_UNIX), subprocess.Popen(["sleep", "60"], start_new_session=True)
        srv.bind(str(sock_path)); srv.listen(2); srv.settimeout(10); self.addCleanup(srv.close); self.addCleanup(lambda: (tgt.poll() is None and tgt.kill(), tgt.wait(5)))
        job, _ = self.start(client, cpid, [{"write": f"plain\n{sock_path}\n"}], reattach=False, sub="re")
        conn, _ = srv.accept(); self.addCleanup(conn.close); head, fds, _, _ = socket.recv_fds(conn, 4, 4)
        warm._exactly(conn, int.from_bytes(head + warm._exactly(conn, 4 - len(head)), "big"))
        self.assertEqual((len(fds), self.opt(self.sid, "mouse")), (4, "off")); [os.close(fd) for fd in fds]
        conn.sendall(b"R" + tgt.pid.to_bytes(4, "big")); self.assertEqual(warm._exactly(conn, 1), b"G"); conn.sendall(b"\x00"); conn.close(); self.assertEqual(job.wait(15), 0)
        # incomplete/unknown/symlink requests + crash/kill mid-plain + explicit prior mouse
        linked = self.root / "keep.txt"; linked.write_text("plain\n/tmp/x.sock\n")
        for i, step in enumerate([{"write": "plain\n"}, {"write": "bogus\n/tmp/x.sock\n"}, {"write": "plain\n/tmp/x\x00.sock\n"}, {"symlink": str(linked)}]):
            job, d = self.start(client, cpid, [step, {}], sub=f"bad-{i}")
            self.assertEqual((job.wait(15), (d / "saw-1.json").exists(), os.path.lexists(self.wait_saw(d, 0)["swap"]), linked.read_text(), self.opt(self.sid, "mouse"), self.opt(self.sid, "@ak_mouse_off")),
                             (0, False, False, "plain\n/tmp/x.sock\n", "", ""))
        for prior in ("on", "off"):
            self.run_tmux("set-option", "-t", self.sid, "mouse", prior)
            job, d = self.start(client, cpid, [{"write": "plain\n/tmp/x.sock\n"}, {"crash": 70} if prior == "on" else {"wait": str(self.root / f"g-{prior}")}], sub=f"e-{prior}")
            s1 = self.wait_saw(d, 1); self.assertEqual(s1["sessions"][self.sid], {"mouse": "off", "@ak_mouse_off": "1", "@ak_was_mouse": prior})
            if prior == "off": os.kill(s1["pid"], signal.SIGKILL)
            self.assertEqual((job.wait(15), self.opt(self.sid, "mouse"), self.opt(self.sid, "@ak_mouse_off"), self.opt(self.sid, "@ak_was_mouse"), self.opt(self.pane, "window-style", True)), (0, prior, "", "", ""))
        self.run_tmux("set-option", "-qu", "-t", self.sid, "mouse")
        # concurrent plain popups refcount @ak_mouse_off + linked session switch with after-display-message hook
        (c2, p2), g1, g2 = self.attach(), self.root / "g1", self.root / "g2"
        j1, d1 = self.start(client, cpid, [{"write": "plain\n/tmp/a.sock\n"}, {"wait": str(g1)}], sub="c1")
        j2, d2 = self.start(c2, p2, [{"write": "plain\n/tmp/b.sock\n"}, {"wait": str(g2)}], sub="c2")
        self.wait_saw(d1, 1); self.wait_saw(d2, 1); self.assertEqual((self.opt(self.sid, "mouse"), self.opt(self.sid, "@ak_mouse_off")), ("off", "2"))
        g1.write_text("go"); self.assertEqual((j1.wait(15), self.opt(self.sid, "mouse"), self.opt(self.sid, "@ak_mouse_off")), (0, "off", "1"))
        g2.write_text("go"); self.assertEqual((j2.wait(15), self.opt(self.sid, "mouse"), self.opt(self.sid, "@ak_mouse_off")), (0, "", ""))
        self.run_tmux("new-session", "-d", "-t", "s1", "-s", "s2"); self.run_tmux("set-hook", "-g", "after-display-message", "display-message -p hook-noise")
        s2, sw = self.sids()["s2"], self.root / "sw.once"; sw.write_text(f"{client}\ts2\n")
        job, d = self.start(client, cpid, [{"write": "plain\n/tmp/c.sock\n"}, {}], sids=[self.sid, s2], sub="lk", extra={"WRAP_SWITCH": str(sw)})
        self.assertEqual(job.wait(15), 0); s1 = self.wait_saw(d, 1)
        self.assertEqual((s1["sessions"][self.sid]["mouse"], s1["sessions"][s2], self.opt(s2, "mouse"), self.opt(s2, "@ak_mouse_off")), ("", {"mouse": "off", "@ak_mouse_off": "1", "@ak_was_mouse": ""}, "", ""))

if __name__ == "__main__": unittest.main()
