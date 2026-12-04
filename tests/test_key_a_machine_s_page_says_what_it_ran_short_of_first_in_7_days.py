"""Each machine's page (`c`, Machines) shows `short of first` directly under `runs at once`, from
its last 168 hours of readings, read once on open. Black-box: AK_BIN with state/readings files."""

import json, socket, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal

H, TENTH = 3600, 360_000_000
LINUX = {"system": "Linux", "processor": "arm64", "cores": 4, "memory_mb": 8192, "free_mb": 4096,
         "disk_free_mb": 102400, "battery": 0, "power": 1}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMachinesPageSaysWhatItRanShortOfFirstIn7Days(unittest.TestCase):
    def test_page_says_what_each_machine_ran_short_of_first_in_7_days(self):
        with Home() as home:
            now, this = time.time(), {"home": socket.gethostname()}
            fakeadapter.install(home, claude="pass")
            cfg = akconfig.write(home, ["fable"], extra="".join(
                f"[machines.{n}]\n" for n in ("acme-mem", "acme-one", "acme-calm", "acme-empty")))
            (folder := home.path / ".agentkit/state/readings").mkdir(parents=True, exist_ok=True)

            def add(who, loads=(), mems=()):
                for offset, load, stall in [*((o, ld, None) for o, ld in loads),
                                            *(r for o in mems for r in ((o + 1800, 2.0, 0), (o + 1200, 2.0, TENTH)))]:
                    at = now - offset
                    row = {"at": at, **who, **LINUX, "load": load, **({} if stall is None else {"memory_stall_us": stall})}
                    with (folder / time.strftime("%Y-%m-%d.jsonl", time.gmtime(at))).open("ab") as f:
                        f.write(("\n" + json.dumps(row) + "\n").encode())

            add(this, [(170 * H + 1800, 8.0)])       # older than 7 days -> ignored
            add({"machine": "acme-mem"}, [(H + 1800, 6.0)], (50 * H, 30 * H))
            add({"machine": "acme-one"}, mems=(30 * H,))
            add({"machine": "acme-calm"}, [(40 * H + 1800, 2.0), (H + 1800, 2.0)])
            add({"machine": "acme-empty"}, [(170 * H + 1800, 8.0)])

            term = Terminal(home, "attach", "--overlay", size=(120, 40), env={"NO_COLOR": "1"})
            for wait, keys in (("esc leave", ("c",)), (lambda s: "Machines" in s and "esc back" in s, ("Down",) * 5),
                               ("› Machines", ("Enter",))):
                term.wait(wait)
                term.keys(*keys)
            on_list = lambda s: "config · machines" in s and "+ add a machine" in s

            def check(title, want, leave=True):
                term.wait(on_list)
                if title != "this one":
                    term.keys("Down")
                    term.wait(f"› {title}")
                term.keys("Enter")
                screen = term.wait(lambda s: f"config · machines · {title}" in s and "last 7 days" in s and "esc back" in s)
                rows = [" ".join(line.replace("›", "").split()) for line in screen.splitlines() if line.strip()]
                at = next(i for i, line in enumerate(rows) if line.startswith("runs at once"))
                self.assertEqual(rows[at + 1], f"short of first {want}", rows)
                if leave:
                    term.keys("Escape")

            # Home: empty (>7d ignored), never short (1 hour), mem > cpu (>24h), read once, no keys, tie -> cpu.
            check("this one", "no readings yet")
            add(this, [(96 * H + 1800, 2.0)])
            check("this one", "nothing in 1 hour")
            add(this, [(48 * H + 1800, 6.0)], (72 * H, 2 * H))
            before = cfg.read_bytes()
            check("this one", "memory in 2 of 4 hours · processors in 1", leave=False)
            add(this, [(12 * H + 1800, 6.0)])        # kept while open -> shown only on reopen
            term.keys("Down", "Down", "Down")
            on_row = term.wait("› short of first")
            self.assertIn("short of first memory in 2 of 4 hours · processors in 1", " ".join(on_row.split()))
            keys = next(line for line in reversed(on_row.splitlines()) if line.strip())
            self.assertTrue("⏎" not in keys and "␣" not in keys, keys)
            term.keys("Enter", "Space", "Escape")
            check("this one", "processors in 2 of 5 hours · memory in 2")
            self.assertEqual(cfg.read_bytes(), before)
            for name, want in (("acme-mem", "memory in 2 of 3 hours · processors in 1"),
                               ("acme-one", "memory in 1 of 1 hour"),
                               ("acme-calm", "nothing in 2 hours"), ("acme-empty", "no readings yet")):
                check(name, want)
            term.wait(on_list)
            term.keys("Escape", "Escape", "Escape")
            self.assertEqual((term.exit_code(), home.calls("ssh")), (0, []))


if __name__ == "__main__":
    unittest.main()
