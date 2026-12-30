"""A seat lookup asks about all untagged panes if one could match, otherwise runs no ps."""

from concurrent.futures import ThreadPoolExecutor
import itertools
from pathlib import Path
import subprocess
from threading import Event
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, look, orch

SESSIONS = orch.sessions   # the real listing, which the sandbox stands in for
PANES = "#{session_name}\t#{pane_pid}\t#{pane_dead}"


class FindSeat(Sandbox):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(orch, "sessions", SESSIONS))
        self.enterContext(patch.dict(orch._PROCESSES, clear=True))
        self.enterContext(patch.object(orch, "agent_programs", return_value={"acme": {"acme"}}))
        self.enterContext(patch.object(Path, "read_bytes", return_value=b"AK_RUN_ROLE=seat\0"))
        # name: (id, mark, pane pid), on ak's own server (None) and the user's default one ("")
        self.servers = {None: {}, "": {}}
        self.table = {}
        self.start("fix-api", 101, "acme", mark="1")
        self.start("atoll", 102)
        config.save_session(self.cfg, "atoll", "fable", ["opus"], {"cwd": str(self.root)})
        self.start("tagged-shell", 103)
        self.start("acme-watch", 201)
        self.start("old-seat", 401, "acme", socket="", mark="1")
        self.enterContext(patch.object(orch, "tmux_out", self.tmux))
        self.ps = self.enterContext(patch.object(subprocess, "run", side_effect=self.run_ps))
        self.asked = self.enterContext(patch.object(orch, "agentless", wraps=orch.agentless))

    def start(self, name, pid, program="bash", socket=None, mark=""):
        self.servers[socket][name] = (f"${pid}", mark, pid)
        self.table[pid] = program

    def close(self, name):
        _, _, pid = self.servers[None].pop(name)
        del self.table[pid]

    def run_ps(self, argv, **_kw):
        self.assertEqual(argv[0], "ps")
        out = "\n".join(f"{pid} 1 {program}" for pid, program in self.table.items())
        return subprocess.CompletedProcess(argv, 0, out)

    def tmux(self, *args, socket=None, **_kw):
        held = self.servers[socket]
        if args[0] == "list-sessions":
            return 0, "\n".join(f"{name}\t{self.root}\t100\t0\t{mark}\t{sid}"
                                for name, (sid, mark, _) in held.items())
        if args[0] == "source-file":
            return 0, "$103 owned"
        if args[:3] == ("list-panes", "-a", "-F"):
            return 0, "\n".join(f"{name}\t{pid}\t0" if args[3] == PANES else f"{name}\t0"
                                for name, (_, _, pid) in held.items())
        raise AssertionError(f"unexpected tmux {args}")

    def where(self, seat):
        return seat and (seat["name"], seat["legacy"])

    def test_no_candidate_runs_no_ps(self):
        self.start(" other-name ", 202, "acme")   # the dashed fallback must match literally
        cases = {"fix-api": ("fix-api", False), "fix api": ("fix-api", False),
                 "atoll": ("atoll", False), "old-seat": ("old-seat", True),
                 "tagged-shell": None, "absent": None, "other name": None}
        for name, seat in cases.items():
            with self.subTest(name=name):
                self.assertEqual(self.where(orch.find(name)), seat)
        self.ps.assert_not_called()
        self.asked.assert_not_called()
        orch.sessions()
        self.asked.assert_called_once_with(None, {"acme-watch", " other-name "})
        self.ps.assert_called_once()

    def test_only_a_possible_match_or_a_shared_reading_needs_the_records(self):
        with orch.one_reading(), patch.object(config, "session_records", wraps=config.session_records) as records:
            for name in ("fix-api", " fix  api "):
                self.assertEqual(self.where(orch.find(name)), ("fix-api", False))
            self.assertEqual(self.where(orch.find("old-seat")), ("old-seat", True))
            self.assertIsNone(orch.find("absent"))
            records.assert_not_called()
            self.assertEqual(self.where(orch.find(" atoll ")), ("atoll", False))
            records.assert_called_once()
            self.assertIn("atoll", {s["name"] for s in orch.sessions()})
            records.reset_mock()
            orch.processes()
            orch.find("fix-api")
            records.assert_called_once()

        with look.one_look():
            orch.find("fix-api")
            config.session_path("atoll").unlink()
            self.assertEqual(self.where(orch.find("atoll")), ("atoll", False))
        self.assertIsNone(orch.find("atoll"))

    def test_only_a_possible_match_or_a_kept_reading_needs_owner_tags(self):
        def asks():
            return sum(call.args[0] == "source-file" for call in tmux.call_args_list)

        with orch.one_reading(), patch.object(orch, "tmux_out", wraps=self.tmux) as tmux:
            cases = {"fix-api": ("fix-api", False), "fix api": ("fix-api", False),
                     "atoll": ("atoll", False), "old-seat": ("old-seat", True), "absent": None}
            for name, seat in cases.items():
                self.assertEqual(self.where(orch.find(name)), seat)
            self.assertEqual(asks(), 0)
            self.assertIsNone(orch.find("tagged-shell"))
            self.assertEqual(asks(), 1)
            orch.processes()
            self.start("new-watch", 302)
            self.assertEqual(self.where(orch.find("atoll")), ("atoll", False))
            self.assertEqual(asks(), 2)
            orch.processes()
            self.assertEqual(self.ps.call_count, 2)

    def test_a_possible_match_asks_about_every_untagged_session(self):
        self.start("by-hand", 301, "acme")
        self.start("by-hand", 402, "acme", socket="", mark="1")
        self.start("acme-watch", 403, "acme", socket="", mark="1")
        self.start(" fix  api ", 302, "acme")   # normalized match beats the marked fallback
        cases = {"by-hand": ("by-hand", False), " By\thand ": ("by-hand", False),
                 "acme-watch": ("acme-watch", True), "acme watch": ("acme-watch", True),
                 "fix\tapi": (" fix  api ", False)}
        for name, seat in cases.items():
            with self.subTest(name=name), orch.one_reading():
                self.asked.reset_mock()
                self.ps.reset_mock()
                self.assertEqual(self.where(orch.find(name)), seat)
                self.asked.assert_called_once_with(None, {"acme-watch", "by-hand", " fix  api "})
                self.ps.assert_called_once()

    def test_a_new_pane_refreshes_any_kept_reading_only_when_needed(self):
        self.start("acme-watch", 403, "acme", socket="", mark="1")
        lookups = {
            "listing": (lambda: next(s for s in orch.sessions() if s["name"] == "acme-watch"),
                        ("acme-watch", False), 1),
            "needed": (lambda: orch.find("acme-watch"), ("acme-watch", False), 1),
            "marked": (lambda: orch.find("fix-api"), ("fix-api", False), 0),
            "recorded": (lambda: orch.find("atoll"), ("atoll", False), 0),
            "tagged": (lambda: orch.find("tagged-shell"), None, 0),
            "absent": (lambda: orch.find("absent"), None, 0)}
        kept = {"held": orch.one_reading,
                "recent": lambda: patch.object(orch.time, "monotonic", return_value=100)}
        for (how, (look, seat, reads)), (reading, keep) in itertools.product(lookups.items(),
                                                                             kept.items()):
            with self.subTest(how=how, reading=reading), patch.dict(orch._PROCESSES), keep():
                self.table[201] = "bash"
                orch.processes()
                self.table[201] = "acme"
                self.start("other-watch", 202)
                self.ps.reset_mock()
                self.assertEqual(self.where(look()), seat)
                self.assertEqual(self.ps.call_count, reads)
                self.close("other-watch")
                self.assertEqual(self.where(orch.find("acme-watch")), ("acme-watch", False))
                self.assertEqual(self.ps.call_count, 1)

    def test_even_an_empty_reading_can_miss_a_new_pane(self):
        with orch.one_reading():
            with patch.dict(self.table, clear=True):
                self.assertEqual(len(orch.processes()), 0)
            orch.find("fix-api")
            self.ps.assert_called_once()
            self.assertIn(201, orch.processes())

    def test_two_requests_sharing_a_reading_refresh_it_only_once(self):
        read = orch.processes

        def meanwhile():
            table = read()
            with patch.object(orch, "processes", read):
                orch.processes_of([302])
            return table

        with orch.one_reading():
            orch.processes()
            self.start("by-hand", 301, "acme")
            self.start("other-watch", 302)
            with patch.object(orch, "processes", meanwhile):
                self.assertEqual(self.where(orch.find("by-hand")), ("by-hand", False))
            self.assertEqual(self.ps.call_count, 2)

    def test_a_delayed_lookup_cannot_discard_a_refresh_or_undo_its_invalidation(self):
        self.start("by-hand", 301)
        panes = orch.live_panes
        for second in (False, True):
            seen, resume = Event(), Event()

            def delayed(socket, names):
                result = panes(socket, names)
                if not seen.is_set():
                    seen.set()
                    self.assertTrue(resume.wait(5))
                return result

            with self.subTest(second=second), orch.one_reading(), ThreadPoolExecutor(1) as pool:
                self.table[301] = "bash"
                self.ps.reset_mock()
                orch.processes()
                self.start("first-watch", 202)
                with patch.object(orch, "live_panes", delayed):
                    pending = pool.submit(orch.find, "fix-api")
                    try:
                        self.assertTrue(seen.wait(5))
                        self.assertIsNone(orch.find("by-hand"))   # refresh sees the shell
                        self.close("first-watch")
                        self.table[301] = "acme"
                        if second:
                            self.start("second-watch", 203)
                            orch.find("old-seat")
                            self.close("second-watch")
                    finally:
                        resume.set()
                    self.assertEqual(self.where(pending.result()), ("fix-api", False))
                self.assertEqual(self.ps.call_count, 2)
                expected = ("by-hand", False) if second else None
                self.assertEqual(self.where(orch.find("by-hand")), expected)
                self.assertEqual(self.ps.call_count, 3 if second else 2)

    def test_a_kept_reading_invalidated_while_it_answers_still_answers(self):
        def invalidate():
            orch._PROCESSES.pop("table", None)
            return 100

        with patch.object(orch.time, "monotonic", return_value=100) as clock:
            table = orch.processes()
            clock.side_effect = invalidate
            self.assertIs(orch.processes(), table)

    def test_a_listing_inside_a_lookup_is_whole(self):
        self.start("by-hand", 301, "acme")
        inner = []

        def nested(*args, **kwargs):
            if not inner:
                with patch.object(orch, "tmux_out", self.tmux):
                    inner.extend([orch.sessions(), orch.find("by hand")])
            return self.tmux(*args, **kwargs)

        with patch.object(orch, "tmux_out", nested):
            self.assertEqual(self.where(orch.find("fix-api")), ("fix-api", False))
        self.assertIn("by-hand", [s["name"] for s in inner[0]])
        self.assertEqual(self.where(inner[1]), ("by-hand", False))
        self.assertIn("by-hand", [s["name"] for s in orch.sessions()])

    def test_a_listing_beside_a_lookup_is_whole(self):
        self.start("by-hand", 301, "acme")

        def alongside():
            with ThreadPoolExecutor(1) as pool:
                beside = pool.submit(SESSIONS).result()
            self.assertIn("by-hand", [s["name"] for s in beside])
            return SESSIONS()

        with patch.object(orch, "sessions", alongside):
            self.assertEqual(self.where(orch.find("fix-api")), ("fix-api", False))
        self.asked.assert_called_once_with(None, {"acme-watch", "by-hand"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
