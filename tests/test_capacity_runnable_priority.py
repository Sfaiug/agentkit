"""Each of cpu_room's five counts deducts each runnable thread once across direct siblings
yielding to the same caller before and after the count. Offline with temporary cgroups and /proc.
"""

import os, shutil, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.clock import Clock  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentkit import host  # noqa: E402

MANAGER = f"user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service"
HELD = (MANAGER, "systemd")    # under the manager in the unified row, or only in a hybrid's systemd row
ROW = f"1:name=systemd:/{MANAGER}/acme.slice/run.scope\n"


class RunnablePriority(unittest.TestCase):
    def group(self, path, weight, thread=None):
        """The cgroup at `path` showing `weight`, with `thread` runnable in its child cgroup."""
        (path / "worker").mkdir(parents=True, exist_ok=True)
        (path / "cpu.weight").write_text(f"{weight}\n")
        if thread:
            (path / "worker/cgroup.threads").write_text(f"{thread}\n")
            task = self.proc / str(thread) / "task" / str(thread)
            task.mkdir(parents=True, exist_ok=True)
            (task / "stat").write_text(f"{thread} (acme) R 1 " + "0 " * 26 + "0\n")

    def room(self, held=MANAGER, running=8, **changes):
        """`cpu_room` on 8 cores from run.scope (10000) beside peer.scope (100, thread 4242) and
        check.scope (10000, 4343), under a user manager as `held` says; each of `changes` fires
        once at setup, sleep, count, member (after a membership read), list (before siblings are listed),
        ready (after peer.scope's walk) or after a scope's weight is read, by its stem, with `last_`
        from the fifth count on."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.proc, self.cg = root / "proc", root / "cg"
        acme = self.cg / (held or "system.slice") / "acme.slice"
        rows = ROW if held == "systemd" else ""
        self.member = lambda scope, extra=rows: (root / "cgroup").write_text(
            f"{extra}0::/{(acme / scope).relative_to(self.cg)}\n")
        self.member("run.scope")
        for name, weight, thread in (("run", 10000, None), ("peer", 100, 4242), ("check", 10000, 4343)):
            self.group(acme / f"{name}.scope", weight, thread)
        (self.proc / "stat").write_text(f"procs_running {running}\n")
        real = {name: getattr(host, name)
                for name in ("_procs_running", "_ready", "_cpu_weight", "_cgroup_text")}
        counts, sleeps, iterdir = 0, [], Path.iterdir

        def step(point, value=None):
            nonlocal counts
            if point == "count":
                counts += 1
            if change := changes.pop(f"last_{point}" if counts == 5 else point, None):
                change(acme)
            return value

        step("setup")
        env = {"AK_CGROUP_FILE": str(root / "cgroup"), "AK_CGROUP_ROOT": str(self.cg)}
        with patch.dict(os.environ, env), \
                patch.object(host, "PROC", self.proc), patch.object(host, "cpu_count", return_value=8), \
                patch.object(host, "_procs_running", lambda: step("count", real["_procs_running"]())), \
                patch.object(host, "_ready", lambda scope, *a: step(
                    "ready" if scope.name == "peer.scope" else None, real["_ready"](scope, *a))), \
                patch.object(host, "_cpu_weight", lambda group, *a, **kw: step(
                    group.stem, real["_cpu_weight"](group, *a, **kw))), \
                patch.object(host, "_cgroup_text", lambda *a, **kw: step(
                    "member", real["_cgroup_text"](*a, **kw))), \
                patch.object(Path, "iterdir", lambda path: step("list") or iter(sorted(iterdir(path)))), \
                patch.object(host, "time", Clock(lambda seconds: (sleeps.append(seconds), step("sleep")))):
            os.environ.pop("AK_HOST_READINGS", None)
            room = host.cpu_room()
        self.assertEqual(changes, {})
        if room is not None:
            self.assertEqual((counts, sleeps), (5, [0.25] * 4))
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
        def migrate(acme, promote):
            (acme / "peer.scope/worker/cgroup.threads").write_text("")
            (acme / "spare.scope/worker/cgroup.threads").write_text("4242\n")
            if promote:
                self.group(acme / "peer.scope", 10000)

        self.assertEqual(self.room(setup=lambda acme: self.group(acme / "spare.scope", 100, 4242)), 1)
        for promote in (False, True):
            with self.subTest(promote=promote):
                self.assertEqual(self.room(setup=lambda acme: self.group(acme / "spare.scope", 100),
                                           ready=lambda acme, p=promote: migrate(acme, p)), 1)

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
        def link(path):
            path.symlink_to(path.rename(path.with_name("moved")))

        self.assertEqual(self.room(count=lambda acme: link(self.cg)), 1)
        self.assertEqual(self.room(count=link), 0)
        self.assertEqual(self.room(last_ready=lambda acme: link(acme.parent)), 0.8)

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
            # Siblings it cannot list may hold any it yields to.
            self.assertEqual(self.room(held=held, setup=hide), None if held else 0)
        # So may a manager that holds it by the time it looks again.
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
                # The scope it left lowered is not its own weight; one read as it moves may be.
                for change in ({"count": move}, {"peer": move}, {"peer": move, "count": back},
                               {"run": move, "peer": back}, {"last_peer": move}, {"last_run": move},
                               {"count": lambda acme: (move(acme), self.demote(acme))}):
                    self.assertEqual(self.room(held=held, **change), 0.8)
                # Read just after a lowered weight, a manager may have held it on any row but the
                # unified one naming where it went; `stay` is on top again when it looks next.
                for then, room in ((leave(10000), 0.8), (leave(10000, MANAGER), 0.8),
                                   (leave(10000, row=ROW), None), (stay, None)):
                    self.assertEqual(self.room(held=held, last_count=self.demote, last_run=then),
                                     None if held else room)
                # Left for a lowered scope outside the manager before its weight is read.
                self.assertEqual(self.room(held=held, member=leave(100)), 0)


if __name__ == "__main__":
    unittest.main()
