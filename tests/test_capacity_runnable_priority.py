"""cpu_room counts a migrating thread once across siblings yielding on both sides of a look."""

import os, shutil, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
from fixtures.clock import Clock  # noqa: E402
from agentkit import host  # noqa: E402

MANAGER = f"user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service"
HELD = (MANAGER, "systemd")    # under the manager in the unified row, or only in a hybrid's systemd row
ROW = f"1:name=systemd:/{MANAGER}/acme.slice/run.scope\n"


class RunnablePriority(unittest.TestCase):
    def group(self, path, weight, thread=None):
        (path / "worker").mkdir(parents=True, exist_ok=True)
        (path / "cpu.weight").write_text(f"{weight}\n")
        if thread:
            (path / "worker/cgroup.threads").write_text(f"{thread}\n")
            task = self.proc / str(thread) / "task" / str(thread)
            task.mkdir(parents=True, exist_ok=True)
            (task / "stat").write_text(f"{thread} (acme) R 1 " + "0 " * 26 + "0\n")

    def room(self, held=MANAGER, running=8, **changes):
        """Each hook fires once. The last_ hooks start with the fifth procs_running read."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.proc, self.cg = root / "proc", root / "cg"
        acme = self.cg / (held or "system.slice") / "acme.slice"
        rows = ROW if held == "systemd" else ""
        self.member = lambda scope, extra=rows: (root / "cgroup").write_text(
            f"{extra}0::/{(acme / scope).relative_to(self.cg)}\n")
        self.member("run.scope")
        for name, weight, thread in (("run", 10000, None), ("peer", 100, 4242), ("check", 10000, 4343)):
            self.group(acme / f"{name}.scope", weight, thread)
        count = Mock(side_effect=lambda: step("count", running))
        ready, iterdir = host._ready, Path.iterdir
        weight, member = host._cpu_weight, host._cgroup_text
        sleeps = []

        def step(point, value=None):
            if change := changes.pop(f"last_{point}" if count.call_count == 5 else point, None):
                change(acme)
            return value

        step("setup")
        env = {"AK_CGROUP_FILE": str(root / "cgroup"), "AK_CGROUP_ROOT": str(self.cg)}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(host, "PROC", self.proc), patch.object(host, "cpu_count", return_value=8), \
                patch.object(host, "_procs_running", count), \
                patch.object(host, "_ready", lambda scope, *a: step(
                    {"peer": "ready", "seats": "waiting"}.get(scope.stem), ready(scope, *a))), \
                patch.object(host, "_cpu_weight", lambda g, *a, **kw: step(g.stem, weight(g, *a, **kw))), \
                patch.object(host, "_cgroup_text", lambda *a, **kw: step("member", member(*a, **kw))), \
                patch.object(Path, "iterdir", lambda path: step("list") or iter(sorted(iterdir(path)))), \
                patch.object(host, "time", Clock(lambda seconds: (sleeps.append(seconds), step("sleep")))):
            room = host.cpu_room()
        self.assertEqual(changes, {})
        if room is not None:
            self.assertEqual((count.call_count, sleeps), (5, [0.25] * 4))
        return room

    def replace(self, acme, weight=100):
        (acme / "peer.scope").rename(self.cg / "retired")
        self.group(acme / "peer.scope", weight, 4545)

    def test_a_sibling_gives_its_thread_back_from_the_look_it_yields_on_both_sides_of(self):
        promote = lambda acme: self.group(acme / "peer.scope", 10000)
        demote = lambda acme: self.group(acme / "check.scope", 100)
        new = lambda acme: self.group(acme / "late.scope", 50, 4545)
        legacy = lambda acme: self.member("run.scope", "5:memory:/acme\n")    # no CPU row
        for changes, room in (({}, 1), ({"sleep": promote}, 0.2), ({"count": promote}, 0),
                              ({"ready": promote}, 0), ({"sleep": demote}, 1.8), ({"sleep": new}, 1.8),
                              ({"run": legacy}, 1)):
            with self.subTest(changes=changes):
                self.assertEqual(self.room(**changes), room)
        self.assertEqual(self.room(running=0), 8)

    def test_a_thread_counts_once_through_any_sibling_yielding_on_both_sides(self):
        def migrate(acme):
            (acme / "peer.scope/worker/cgroup.threads").write_text("")
            self.group(acme / "spare.scope", 100, 4242)
            self.group(acme / "peer.scope", weight)

        self.assertEqual(self.room(setup=lambda acme: self.group(acme / "spare.scope", 100, 4242)), 1)
        for weight in (100, 10000):
            self.assertEqual(self.room(setup=lambda acme: self.group(acme / "spare.scope", 100),
                                       ready=migrate), 1)

    def beside(self, acme, weight=10, threads=range(5001, 5006)):
        (acme / "cpu.weight").write_text("40\n")
        self.group(acme.parent / "seats.slice", weight)
        for thread in threads:
            self.group(acme.parent / f"seats.slice/{thread}.scope", 100, thread)

    def test_a_group_the_parent_outweighs_counts_only_the_cores_its_weight_gets_it(self):
        # 8 threads want a core: one yields, five are the seats', whose weight gets them 1.6 of 8
        for weight, room in ((10, 4.4), (0, 6), (40, 1), (100, 1)):
            with self.subTest(weight=weight):
                self.assertAlmostEqual(self.room(setup=lambda acme: self.beside(acme, weight)), room)

    def test_outweighed_groups_share_the_cores_by_weight(self):
        def batch(acme, weight, threads):
            self.beside(acme)
            self.group(acme.parent / "batch.slice", weight)
            for thread in range(5101, 5101 + threads):
                self.group(acme.parent / f"batch.slice/{thread}.scope", 100, thread)

        # One of the other two threads yields. What batch leaves of its share the others split.
        for weight, threads, room in ((35, 5, 8 * 40 / 85 - 1), (35, 1, 7 * 40 / 50 - 1),
                                      (0, 5, 8 * 40 / 50 - 1)):
            with self.subTest(weight=weight, threads=threads):
                self.assertAlmostEqual(self.room(
                    running=7 + threads, setup=lambda acme: batch(acme, weight, threads)), room)

    def test_an_outweighed_group_lends_within_the_cpus_each_may_use(self):
        def limit(acme, name, runs, seats):
            self.beside(acme)
            (acme / name).write_text(runs)
            (acme.parent / "seats.slice" / name).write_text(seats)

        # Eight threads: one yields, five are the seats'. Runs short of a CPU are lent none.
        for name, runs, seats, room in (
                ("cpuset.cpus.effective", "0-7\n", "0-7\n", 4.4),
                ("cpuset.cpus.effective", "0-7\n", "7\n", 5),
                ("cpuset.cpus.effective", "0-3\n", "0-3\n", 1),
                ("cpuset.cpus.effective", "0-3\n", "4-7\n", 1),
                ("cpu.max", "max 100000\n", "100000 100000\n", 5),
                ("cpu.max", "400000 100000\n", "max 100000\n", 1)):
            with self.subTest(name=name, runs=runs, seats=seats):
                self.assertAlmostEqual(
                    self.room(setup=lambda acme: limit(acme, name, runs, seats)), room)

    def test_an_outweighed_group_lends_only_what_it_holds_on_both_sides_of_a_look(self):
        def replace(acme):
            (acme.parent / "seats.slice").rename(self.cg / "retired.slice")
            self.beside(acme)

        def migrate(acme):
            (acme / "peer.scope/worker/cgroup.threads").write_text("")
            self.group(acme.parent / "seats.slice/new.scope", 100, 4242)

        # Four looks at 4.4 and a last without the seats' 3.4; a peer's thread that moves counts once.
        for name, change, room in (
                ("weight", {"last_count": lambda acme: self.beside(acme, 40)}, 3.72),
                ("parent", {"last_count": lambda acme: (acme / "cpu.weight").write_text("10\n")}, 3.72),
                ("replaced", {"last_count": replace}, 3.72),
                ("closing", {"last_waiting": lambda acme: self.beside(acme, 40)}, 3.72),
                ("torn", {"last_count": lambda acme: self.beside(acme, 40),
                          "last_acme": lambda acme: (self.beside(acme),
                                                     (acme / "cpu.weight").write_text("10\n"))}, 3.72),
                ("migrated", {"last_ready": migrate}, 4.4)):
            with self.subTest(name):
                self.assertAlmostEqual(self.room(setup=self.beside, **change), room)
        self.assertAlmostEqual(self.room(setup=lambda acme: self.beside(acme, threads=()),
                                         last_count=self.beside), 1)

    def test_a_sibling_replaced_in_a_look_gives_back_no_thread_in_that_look(self):
        for at in ("count", "ready"):
            for weight, room in ((10000, 0), (100, 0.8)):
                with self.subTest(at=at, weight=weight):
                    self.assertEqual(self.room(**{at: lambda acme, w=weight: self.replace(acme, w)}), room)
        # Put back before the look ends, it lends no thread its stand-in held.
        restore = lambda acme: (shutil.rmtree(acme / "peer.scope"),
                                (self.cg / "retired").rename(acme / "peer.scope"))
        self.assertEqual(self.room(count=self.replace, ready=restore), 0.8)

    def test_the_hierarchy_root_has_no_siblings(self):
        def at_root(acme):
            self.group(self.cg, 10000)
            self.group(self.cg.parent / "outside", 100, 4545)
            (self.cg.parent / "cgroup").write_text("0::/\n")

        self.assertEqual(self.room(setup=at_root), 0)

    def test_only_the_hierarchy_root_can_be_a_link(self):
        def link(path, target=None):
            moved = path.rename(self.cg.parent / "moved")
            path.symlink_to(target or moved)

        def restore(path):
            path.unlink()
            (self.cg.parent / "moved").rename(path)

        self.assertEqual(self.room(count=lambda acme: link(self.cg)), 1)
        self.assertEqual(self.room(count=link), 0)
        self.assertEqual(self.room(last_ready=lambda acme: link(acme.parent)), 0.8)
        self.assertEqual(self.room(count=link, ready=restore), 0.8)
        peer_link = lambda acme: link(acme / "peer.scope")
        self.assertEqual(self.room(ready=peer_link), 0)
        self.assertEqual(self.room(setup=link, run=restore), 0.8)
        restore_peer = lambda acme: restore(acme / "peer.scope")
        self.assertEqual(self.room(last_ready=peer_link, last_peer=restore_peer), 0.8)
        for suffix in ("", "cpu.weight"):
            redirect = lambda acme: link(acme / "run.scope" / suffix, acme / "peer.scope" / suffix)
            self.assertEqual(self.room(last_ready=redirect), 0.8)

    def demote(self, acme):
        self.group(acme / "run.scope", 100)

    def test_only_lf_ends_a_membership_row(self):
        for sep in ("\u2028", "\v", "\r"):
            with self.subTest(sep=sep):
                name = f"{MANAGER}{sep}batch"
                self.assertEqual(self.room(held=name), 1)
                legacy = lambda acme: self.member("run.scope", f"1:name=systemd:/{name}\n")
                self.assertEqual(self.room(held=False, last_count=self.demote, last_run=legacy), 0.8)

    def test_losing_the_top_weight_is_none_under_a_user_manager_on_any_row(self):
        hide = lambda acme: acme.chmod(0o300)
        for held in (*HELD, False):
            for at, room in (("sleep", 0.2), ("last_count", 0.8), ("last_peer", 0.8)):
                with self.subTest(held=held, at=at):
                    self.assertEqual(self.room(held=held, **{at: self.demote}), None if held else room)
            self.assertEqual(self.room(held=held, setup=hide), None if held else 0)
        enter = lambda acme: self.member("run.scope", ROW)
        self.assertIsNone(self.room(held=False, setup=hide, last_list=enter))

    def test_a_move_lends_no_old_sibling_s_thread_and_leaves_a_demotion_it_hides_unresolved(self):
        move, back = lambda acme: self.member("check.scope"), lambda acme: self.member("run.scope")

        def leave(weight, under="system.slice", row=""):
            def to(acme):
                self.group(self.cg / under / "other.scope", weight)
                self.member(self.cg / under / "other.scope", row)
            return to
        stay = lambda acme: (self.member("run.scope", ROW), self.group(acme / "run.scope", 10000))
        for held in (*HELD, False):
            with self.subTest(held=held):
                for change in ({"count": move}, {"peer": move}, {"peer": move, "count": back},
                               {"run": move, "peer": back}, {"last_peer": move}, {"last_run": move},
                               {"count": lambda acme: (move(acme), self.demote(acme))}):
                    self.assertEqual(self.room(held=held, **change), 0.8)
                # Only a separate manager row can leave the old scope's demotion ambiguous.
                for then, room in ((leave(10000), 0.8), (leave(10000, MANAGER), 0.8),
                                   (leave(10000, row=ROW), None), (stay, None)):
                    self.assertEqual(self.room(held=held, last_count=self.demote, last_run=then),
                                     None if held else room)
                self.assertEqual(self.room(held=held, member=leave(100)), 0)


if __name__ == "__main__":
    unittest.main()
