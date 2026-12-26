"""The top-level `work` words in config.toml place the home's builds and reviews: lacking `turns`,
a turn that may leave goes to a listed machine with room though the home has room; with that
machine full, the turn runs here.  With no top-level `work`, the turn stays home.  A listed table
for this host does not override the top-level `work`.  An unknown top-level `work` word is refused
as a listed machine's is, and a saved config keeps `work` in the top order beside `max_runs`.

Black-box, on the machine of tests/fixtures/akmachine.py, marked for turns under `[machines]`.
"""

import json
from pathlib import Path
import socket
import sys
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, akmachine, fakeadapter, taskfile
from fixtures.akbin import Home, REAL_TMUX
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig

ADAPTERS = Path(__file__).resolve().parent / "fixtures" / "adapters"
WHERE = 'echo "${container:-here}" >"${AK_HAND_IN%/*}/where"'
CALM = json.dumps({"cpus": 4, "load": 0, "free_mb": 16000, "mem_total_mb": 32000})


class TheHomesWorkWordsPlaceTurns(unittest.TestCase):
    def where(self, *, settings=None, cpus=2, self_work=None):
        """Where a task's executor and reviewer ran on a calm home with a machine of `cpus` CPUs."""
        home = Home()
        self.addCleanup(home.close)
        rig = Rig(home, "widgets", files={
            "AGENTS.md": "---\nhealth: none\ntests: true\n---\n# widgets\n",
            "tools/helper/Containerfile": "FROM acme\n"})
        GitHub(home).grant(rig.slug, "WRITE")
        extra = '[machines.acme-linux]\nwork = ["turns"]\n'
        if self_work is not None:
            extra += f'[machines.acme-self]\nwork = {json.dumps(self_work)}\n'
            home.write(".agentkit/state/machines.json", {
                "acme-self": {"checks": [[1, True]], "said": {"name": socket.gethostname()}}})
        akconfig.write(home, ["opus", "astra"], settings=settings, extra=extra)
        fakeadapter.install(home, claude={"sh": f"{WHERE}; echo x >x.txt",
                                          "final": "## Summary\nedited", "hand_in": [["done"]]},
                            codex={"sh": WHERE, "final": "Handed in.", "hand_in": [["done"]]})
        machine = akmachine.install(home, cpus=cpus)
        for harness, version in (("claude", "1.2.3"), ("codex", "4.5.6")):
            home.fake(harness, f"#!/bin/sh\necho {version}\n")
            place = machine / "home/.agentkit-helper/harness" / harness / version
            place.mkdir(parents=True)
            (place / harness).touch(0o755)
        task = taskfile.write(home, rig.path, done_when=("test -f x.txt",))
        done = home.ak("run", str(task), env={"AK_HOST_READINGS": CALM}, timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        return [path.read_text().strip() for path in taskfile.only_run(home).rglob("where")]

    def test_home_without_turns_sends_turns_to_a_machine_with_room(self):
        self.assertEqual(self.where(settings={"work": ["tests"]}), ["docker"] * 2)

    def test_home_without_turns_runs_turns_here_when_the_machine_is_full(self):
        self.assertEqual(self.where(settings={"work": ["tests"]}, cpus=1), ["here"] * 2)

    def test_no_top_work_keeps_turns_home_while_home_has_room(self):
        self.assertEqual(self.where(), ["here"] * 2)

    def test_a_listed_self_table_does_not_override_the_top_work(self):
        self.assertEqual(self.where(self_work=["tests"]), ["here"] * 2)
        self.assertEqual(self.where(settings={"work": ["tests"]}, self_work=["turns"]),
                         ["docker"] * 2)

    def test_invalid_top_work_is_refused_as_a_listed_machine_s_is(self):
        home = Home()
        self.addCleanup(home.close)
        for raw in ('["builds"]', '"tests"', f"[0x{'f' * 4000}]"):
            with self.subTest(work=raw[:20]):
                path = akconfig.write(home, ["opus"])
                path.write_text(f"work = {raw}\n" + path.read_text())
                done = home.ak("models", "--json")
                self.assertEqual(done.code, 2, done.out + done.err)
                self.assertIn(": work must list only turns and tests", done.err)

    @unittest.skipUnless(REAL_TMUX, "no tmux installed")
    def test_top_work_is_saved_in_the_top_order_beside_max_gates(self):
        home = Home()
        self.addCleanup(home.close)
        home.env["AGENTKIT_ADAPTER_DIR"] = str(ADAPTERS)
        path = akconfig.write(home, {"one": "echo", "two": "echo"},
                              settings={"acme_knob": "on", "max_gates": 3, "work": ["turns"]})
        (home.path / "code").mkdir()
        done = home.ak("orch", "demo", "--model", "two", "--workers", "one", tty=True,
                       cwd=home.path / "code")
        self.assertEqual(done.code, 0, done.out + done.err)
        text = path.read_text()
        self.assertEqual(tomllib.loads(text)["work"], ["turns"])
        top = [line.split(" = ", 1)[0]
               for line in text.split("\n[", 1)[0].splitlines() if " = " in line]
        self.assertEqual(abs(top.index("work") - top.index("max_gates")), 1, top)
        self.assertLess(top.index("work"), top.index("acme_knob"), top)


if __name__ == "__main__":
    unittest.main()
