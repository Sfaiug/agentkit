"""A seat's plan and last prompt follow its current owner, whatever its pass read before."""

from collections import Counter
from contextlib import nullcontext
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))
from fixtures.sandbox import Sandbox
from agentkit import config, live_sync, look, plan


def seat(name, turn, leads=None, link=None):
    path = config.session_path(name)
    path.symlink_to(link) if link else config._write_json(path, {"renamed": leads} if leads else {"created": 1}, prepare=False)
    config.plan_path(name).write_text(f"- [ ] Ship {name}\n")
    os.utime(config.plan_path(name), (turn, turn))
    config._write_json(config.stop_path(name), {"turn": turn}, prepare=False)


def child_writes(state, *writes):
    code = ("import json, sys; from pathlib import Path; from agentkit import config; "
            "config.STATE = Path(sys.argv[1]); "
            "[config._write_json(config.session_path(n), d, prepare=False) for n, d in json.loads(sys.argv[2])]")
    subprocess.run([sys.executable, "-c", code, str(state), json.dumps(writes)],
                   check=True, env={**os.environ, "PYTHONPATH": str(REPO)})


class PlanOwnership(Sandbox):
    def setUp(self):
        super().setUp()
        for each in (("acme-api", 10), ("acme-web", 10), ("acme-was", 20, "acme-api")):
            seat(*each)
        self.pointer, self.stat = config.session_path("acme-was"), os.stat

    def test_repointed_alias_gives_plan_only_to_new_owner_and_keeps_snapshot(self):
        end, web, steady = map(config.session_path, ("acme-api", "acme-web", "acme-steady"))
        for name in ("acme-api", "acme-web"):
            config.plan_path(name).unlink()
        for before, exists in ((None, True), ("null", True), ("{", True), ('{"created":1}', False), ('{"created":1}', True)):
            for order in (("acme-api", "acme-web"), ("acme-web", "acme-api")):
                with self.subTest(before=before, exists=exists, order=order):
                    config._write_json(steady, {"repo": "/acme"}, prepare=False)
                    config._write_json(self.pointer, {"renamed": "acme-api"}, prepare=False)
                    end.unlink(missing_ok=True) if before is None else end.write_text(before)
                    config._write_json(web, {"created": 1}, prepare=False) if exists else web.unlink(missing_ok=True)
                    with look.one_look():
                        self.assertEqual((config.session_records()["acme-steady"]["repo"], plan.names("acme-web")),
                                         ("/acme", ["acme-web"]))
                        exists or config._write_json(web, {"created": 1}, prepare=False)
                        config._write_json(self.pointer, {"renamed": "acme-web"}, prepare=False)
                        config._write_json(end, {"created": 2}, prepare=False)
                        config.update_session("acme-steady", repo="/elsewhere")
                        self.assertEqual(({n: plan.path(n).name for n in order}, plan.names("acme-api"),
                                          "acme-was" in plan.names("acme-web"), config.session_records()["acme-steady"]["repo"]),
                                         ({"acme-api": "plan-acme-api.md", "acme-web": "plan-acme-was.md"}, ["acme-api"], True, "/acme"))
                    self.assertEqual(config.session_records()["acme-steady"]["repo"], "/elsewhere")

    def test_recordless_legacy_slug_and_mid_lookup_rename(self):
        seat("acme api", 30)
        config.session_path("acme api").unlink()
        for scope in (nullcontext, look.one_look):
            with scope():
                self.assertEqual((plan.saved_lines("acme-api"), plan.prompted("acme-api")),
                                 (["- [ ] Ship acme-was"], (20, "acme-was")))
        real_follow = config.followed_session
        for check in (lambda: self.assertEqual(plan.prompted("acme-api"), (20, "acme-was")),
                      lambda: self.assertIn("acme-was", plan.names("acme-api"))):
            moved = []
            def rename_once(name):
                result = real_follow(name)
                if name == "acme-api" and not moved:
                    moved.append(True)
                    config.rename_session("acme-api", "acme-later")
                return result
            with look.one_look(), patch.object(config, "followed_session", rename_once):
                check()
            self.assertTrue(moved)
            config.rename_session("acme-later", "acme-api")

    def test_failed_scan_fallback_and_in_place_pointer_rechecks(self):
        with look.one_look():
            self.pointer.write_text("null")
            self.assertEqual(plan.names("acme-web"), ["acme-web"])
            self.pointer.write_text('{"renamed":"acme-api"}')
            self.assertEqual(plan.prompted("acme-api"), (20, "acme-was"))
            with patch.object(config, "destination", side_effect=AssertionError):
                self.assertEqual(plan.names("acme-web"), ["acme-web"])
            self.pointer.write_text('{"renamed":"acme-web"}')
            self.assertEqual(plan.prompted("acme-api"), (10, "acme-api"))
        config._write_json(self.pointer, {"renamed": "acme-api"}, prepare=False)
        seat("acme api", 30, leads="acme-api")
        def unlisted(path, *a, **k):
            if str(path) == str(config.STATE):
                raise OSError(errno.EIO, "disk")
            return self.stat(path, *a, **k)
        with look.one_look():
            self.assertEqual(config.session_aliases(), {"acme api": "acme-api", "acme-was": "acme-api"})
            config.session_path("acme api").unlink()
            with patch.object(os, "stat", unlisted):
                self.assertEqual(plan.prompted("acme-api"), (20, "acme-was"))
            config.rename_session("acme-web", "acme-cli")
            self.assertEqual(plan.names("acme-cli"), ["acme-cli", "acme-web"])
            with patch.object(os, "scandir", side_effect=OSError(errno.EIO, "disk")):
                self.assertEqual(plan.prompted("acme-cli"), (10, "acme-web"))

    def test_moved_while_stamping_and_unchanged_rows_limit_stats_and_scans(self):
        rows, archived = ["acme-api", "acme-web", *(f"acme-row-{n}" for n in range(8))], [f"acme-past-{n}" for n in range(15)]
        for each in [*((n, 10) for n in rows[2:] + archived), *((f"{n}-was", 30, n) for n in archived)]:
            seat(*each)
        watched = {str(config.session_path(n)) for each in archived for n in (each, f"{each}-was")}
        counts, scans, moved, real_scandir = Counter(), [], [], os.scandir
        def counted(path, *a, **k):
            if not moved and str(path) == str(config.plan_path("acme-was")):
                moved.append(config._write_json(self.pointer, {"renamed": "acme-web"}, prepare=False) or True)
            counts[str(path)] += str(path) in watched
            return self.stat(path, *a, **k)
        scan = lambda p=".": (scans.append(str(p) == str(config.STATE)), real_scandir(p))[1]
        with patch.object(os, "stat", counted), patch.object(os, "scandir", scan), look.one_look():
            config.session_records()
            self.assertEqual(plan.prompted("acme-api"), (20, "acme-was"))
            for name in rows:
                owner, turn = ("acme-was", 20) if name == "acme-web" else (name, 10)
                self.assertEqual((plan.path(name), plan.prompted(name)), (config.plan_path(owner), (turn, owner)))
        self.assertTrue(moved)
        self.assertLessEqual(max(counts[p] for p in watched), 2)
        self.assertLessEqual(sum(scans), 2)

    def test_child_double_replacement_chain_and_marker_error(self):
        seat("acme-prior", 30, leads="acme-was")
        frozen = self.stat(config.STATE)
        freeze = lambda p, *a, **k: frozen if str(p) == str(config.STATE) else self.stat(p, *a, **k)
        with patch.object(os, "stat", freeze), look.one_look():
            self.assertEqual((plan.prompted("acme-api"), plan.names("acme-web")), ((30, "acme-prior"), ["acme-web"]))
            child_writes(config.STATE, ("acme-was", {"renamed": "acme-tmp"}), ("acme-was", {"renamed": "acme-web"}))
            self.assertEqual((plan.prompted("acme-web"), plan.prompted("acme-api")), ((30, "acme-prior"), (10, "acme-api")))
            child_writes(config.STATE, ("acme-was", {"created": 1}), ("acme-was", {"created": 2}))
            self.assertEqual((plan.prompted("acme-was"), plan.prompted("acme-web")), ((30, "acme-prior"), (10, "acme-web")))
        marker = live_sync.seats_moved_path()
        marker.unlink(missing_ok=True)
        marker.mkdir()
        with look.one_look():
            self.assertEqual(plan.prompted("acme-was"), (30, "acme-prior"))
            config._write_json(self.pointer, {"renamed": "acme-api"}, prepare=False)
            self.assertEqual((json.loads(self.pointer.read_text()), plan.prompted("acme-api")),
                             ({"renamed": "acme-api"}, (30, "acme-prior")))
            self.pointer.write_text('{"created":3}')        # marker blocked + same inode: reconfirms prior
            self.assertEqual((plan.prompted("acme-was"), plan.prompted("acme-api")), ((30, "acme-prior"), (10, "acme-api")))

    def test_linked_pointers_follow_target_changes_outside_state(self):
        ptr, rec = self.root / "ptr.json", self.root / "rec.json"
        for p, text, name, turn in ((ptr, '{"renamed":"acme-api"}', "acme-link", 25), (rec, '{"created":1}', "acme-turn", 30)):
            p.write_text(text)
            seat(name, turn, link=p)
        with look.one_look():
            self.assertEqual((plan.prompted("acme-api"), plan.prompted("acme-web")), ((25, "acme-link"), (10, "acme-web")))
            for p in (ptr, rec):
                p.write_text('{"renamed":"acme-web"}')
            self.assertEqual((plan.prompted("acme-api"), plan.path("acme-web"), plan.prompted("acme-web"), set(plan.names("acme-web"))),
                             ((20, "acme-was"), config.plan_path("acme-turn"), (30, "acme-turn"), {"acme-web", "acme-link", "acme-turn"}))


if __name__ == "__main__":
    unittest.main()
