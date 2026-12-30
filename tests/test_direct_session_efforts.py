"""Direct session read/write validation for role_choices, offline."""

import copy
import json
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, pair_clock
from agentkit.role_choices import FIELD, marked

PAIR = {"one": ["high", "xhigh"]}
OTHER = {"two": ["balanced", "deep"]}


class DirectSessionEfforts(Sandbox):
    def setUp(self):
        super().setUp()
        self.path = config.HOME / config.CONFIG_NAME
        self.seat = config.session_path("fix-api")
        self.marks = {"orchestrator": "one", "workers": ["one", "two"]}
        self.cfg = {"defaults": self.marks, "providers": {"acme": {}}, "models": {
            name: dict(harness="echo", model=f"acme-{name}", effort="high", provider="acme")
            for name in ("one", "two", "three")}}
        self.listing = config._kept("echo") / f"{config.DEFAULT_ACCOUNT}.json"
        self.listing.parent.mkdir(parents=True)
        self.list_models(["high", "xhigh"])
        self.stack.enter_context(patch.object(config, "catalog", side_effect=AssertionError))

    def list_models(self, efforts):
        self.listing.write_text(json.dumps({"models": [
            {"id": "acme-one", "efforts": efforts},
            {"id": "acme-two", "efforts": OTHER["two"]}]}))

    def save_seat(self, name="fix-api", workers=None, **extra):
        return config.save_session(self.cfg, name, "one", self.marks["workers"] if workers is None else workers, extra)

    def files(self):
        return [path.read_bytes() if path.exists() else None for path in (self.path, self.seat)]

    def refused(self, operation, *args, message=FIELD, **kwargs):
        before = self.files()
        with self.assertRaisesRegex(config.Error, message):
            operation(*args, **kwargs)
        self.assertEqual(self.files(), before)


class DirectSessionWrites(DirectSessionEfforts):
    def test_invalid_choices_refused_on_creation_and_direct_edits(self):
        bad = {"executor": {"one": ["high", "xhgih"]}}
        for table in (bad, [], {"fixer": {}}, {"executor": []}, {"executor": {"one": ["high", "high"]}},
                      {"executor": {"one": ["high", " "]}}, {"orchestrator": {"gone": ["high"]}},
                      {"executor": {"two": ["xhigh"]}}, {"reviewer": {"three": ["high", "xhigh"]}}):
            with self.subTest(table=table):
                self.refused(config.new_session, self.cfg, "fix-api", "one", self.marks["workers"], {FIELD: table})
                self.refused(self.save_seat, role_choices=table)
        self.assertFalse(self.seat.exists())
        self.refused(self.save_seat, reviewers=["two"], role_choices={"reviewer": PAIR})
        # Implicit reviewers inherit workers; returned lists are independent of caller input.
        given = {"reviewer": {"one": ["high", "xhigh"]}}
        config.save(self.cfg)
        self.save_seat(role_choices=given)[FIELD]["reviewer"]["one"].clear()
        self.assertEqual(given["reviewer"]["one"], ["high", "xhigh"])
        for table in (bad, [], {"fixer": {}}, {"reviewer": {"three": ["high", "xhigh"]}}):
            self.refused(config.update_session, "fix-api", role_choices=table)
            self.refused(config.update_session, "fix-api", lambda _, t=table: {FIELD: t})
            self.refused(config.change_session, "fix-api", lambda r, _, t=table: r | {FIELD: t})

    def test_catalog_change_checks_only_added_words_for_that_model_and_role(self):
        both = {"one": ["high", "xhigh"]}
        table = {"executor": both}
        config.save(dict(self.cfg, defaults=dict(self.marks, role_choices=table)))
        self.save_seat(role_choices=table)
        self.list_models(["high"])
        with patch.object(config, "catalog_held", side_effect=AssertionError):
            before, cfg = self.files(), config.load()
            self.assertEqual((config.load_session(cfg, "fix-api")[FIELD], self.files()), (table, before))
            self.assertEqual(config.update_session("fix-api", role_choices=table)[FIELD], table)
            self.assertEqual((config.change_session("fix-api", lambda r, _: copy.deepcopy(r))[FIELD], self.files()),
                             (table, before))
        self.refused(config.save_session, cfg, "fix-api", "one", ["one"], {FIELD: table}, message="xhigh")
        with self.assertRaisesRegex(config.Error, "xhigh"):
            config.save_session(cfg, "new", "one", ["one"], {FIELD: table})
        self.assertFalse(config.session_path("new").exists())
        for bad in ({"executor": {"one": ["high", "xhigh", "xhgih"]}}, {"reviewer": both},
                    {"executor": {**both, "two": ["balanced", "xhigh"]}}):
            self.refused(config.update_session, "fix-api", role_choices=bad)
            self.refused(config.change_session, "fix-api", lambda r, _, b=bad: r | {FIELD: b})
        more = {**both, "two": OTHER["two"]}
        config.update_session("fix-api", role_choices={"executor": more})
        config.update_session("fix-api", note="keep")
        seat = config.load_session(cfg, "fix-api")
        self.assertEqual((seat["note"], marked(cfg, seat, "executor")), ("keep", more))
        self.list_models(["high", "deep"])
        choices = {"executor": {**more, "one": ["xhigh", "deep"]}}
        config.save(cfg, {FIELD: choices})
        self.assertEqual(config.update_session("fix-api", role_choices=choices)[FIELD], choices)
        cfg = config.load()
        self.assertEqual((cfg["defaults"][FIELD], config.load_session(cfg, "fix-api")[FIELD],
                          json.loads(self.seat.read_text())[FIELD]), (choices, choices, choices))

    def test_explicit_patches_and_full_record_callbacks_keep_dormant_and_untouched_roles(self):
        table = {"reviewer": PAIR}
        config.save(self.cfg, dict(self.marks, reviewers=["two"]))
        self.save_seat(reviewers=["one"], role_choices=table)
        config.update_session("fix-api", reviewers=["two"])
        self.list_models(["high"])
        cfg = config.load()
        self.refused(config.update_session, "fix-api", role_choices=table)
        self.refused(config.update_session, "fix-api", role_choices=table, note="keep")
        self.refused(config.update_session, "fix-api", role_choices={**table, "executor": OTHER})
        raw_table = {"executor": {}, **table}
        self.seat.write_text(json.dumps(json.loads(self.seat.read_text()) | {FIELD: raw_table}, indent=2) + "\n")
        with patch.object(config, "_config_lock", side_effect=AssertionError):
            with patch.object(config, "catalog_held", side_effect=AssertionError):
                before, selected = self.files(), config.load_session(cfg, "fix-api")
                self.assertEqual((config.change_session("fix-api", lambda r, _: copy.deepcopy(r)), self.files()),
                                 (selected, before))
                for note, cb in (
                        ("copied", lambda r, _: copy.deepcopy(r) | {"note": "copied"}),
                        ("rebuilt", lambda r, _: r | {"note": "rebuilt", FIELD: {"reviewer": {"one": ["high", "xhigh"]}}})):
                    res, on_disk = config.change_session("fix-api", cb), json.loads(self.seat.read_text())
                    self.assertEqual(((res["note"], res[FIELD]), (on_disk["note"], on_disk[FIELD])),
                                     ((note, table), (note, raw_table)))
            self.refused(config.change_session, "fix-api", lambda r, _: r | {FIELD: {"reviewer": {"one": ["high"]}}})
            self.refused(config.change_session, "fix-api", lambda r, _: (r[FIELD]["reviewer"]["one"].pop(), r)[1])
            self.refused(config.update_session, "fix-api",
                         lambda r: (r[FIELD]["reviewer"]["one"].pop(), {FIELD: r[FIELD]})[1])
            sparse = config.update_session("fix-api", role_choices={"executor": OTHER})
            self.assertEqual((sparse[FIELD], json.loads(self.seat.read_text())[FIELD]),
                             ({**table, "executor": OTHER}, {**table, "executor": OTHER}))
            merged = config.change_session("fix-api", lambda r, _: r | {FIELD: {**r[FIELD], "reviewer": PAIR | OTHER}})
            self.assertEqual((merged["note"], merged[FIELD]), ("rebuilt", {"reviewer": PAIR | OTHER, "executor": OTHER}))
            both = {"reviewer": PAIR | OTHER, "executor": OTHER}
            before = self.files()
            for res in (config.update_session("fix-api", role_choices={}),
                        config.update_session("fix-api", lambda _: {FIELD: {}})):
                self.assertEqual((res[FIELD], self.files()), (both, before))
            noted = config.update_session("fix-api", role_choices={}, note="empty-patch")
            self.assertEqual((noted["note"], noted[FIELD], json.loads(self.seat.read_text())[FIELD]),
                             ("empty-patch", both, both))
            cleared = config.update_session("fix-api", role_choices={"executor": {}})
            self.assertEqual((cleared[FIELD], json.loads(self.seat.read_text())[FIELD]),
                             ({"reviewer": PAIR | OTHER}, {"reviewer": PAIR | OTHER}))
            # Ordinary membership edits still persist the new group and record its efforts.
            moved = config.change_session("fix-api", lambda r, _: r | {"reviewers": ["three"]})
            on_disk = json.loads(self.seat.read_text())
            self.assertEqual((moved["reviewers"], on_disk["reviewers"], "three" in on_disk["efforts"], on_disk[FIELD]),
                             (["three"], ["three"], True, {"reviewer": PAIR | OTHER}))
            config.update_session("fix-api", role_choices={"reviewer": {}})
            self.assertNotIn(FIELD, json.loads(self.seat.read_text()))

    def test_role_choices_only_edit_uses_effective_marks_and_preserves_raw_fields(self):
        for kind, edit in (
                ("change_session", lambda name: config.change_session(
                    name, lambda r, _: r | {FIELD: {**r.get(FIELD, {}), "orchestrator": PAIR}})),
                ("update_session", lambda name: config.update_session(
                    name, role_choices={"orchestrator": PAIR}))):
            with self.subTest(kind=kind):
                config.save(self.cfg)
                config.save_session(self.cfg, kind, "one", ["two"], {"reviewers": ["two"], "note": "keep"})
                path = config.session_path(kind)
                path.write_text(json.dumps(json.loads(path.read_text()) | {FIELD: {"reviewer": {}}}, indent=2) + "\n")
                config.save({**self.cfg, "models": {"one": self.cfg["models"]["one"]}})
                with patch.object(config, "_config_lock", side_effect=AssertionError):
                    edit(kind)
                on_disk = json.loads(path.read_text())
                self.assertEqual((on_disk["workers"], on_disk["reviewers"], on_disk["note"], on_disk[FIELD]),
                                 (["two"], ["two"], "keep", {"reviewer": {}, "orchestrator": PAIR}))
                self.assertEqual(config.load_session(config.load(), kind)[FIELD], {"orchestrator": PAIR})
                config.save(self.cfg)
                reopened = config.load_session(config.load(), kind)
                self.assertEqual((reopened["workers"], reopened["reviewers"], reopened[FIELD]),
                                 (["two"], ["two"], {"orchestrator": PAIR}))
        note_edits = (("copied", lambda r, _: copy.deepcopy(r) | {"note": "copied"}),
                      ("rebuilt", lambda r, _: r | {"note": "rebuilt", FIELD: {"reviewer": OTHER}}))
        for note, _ in note_edits:
            config.save_session(self.cfg, note, "one", ["two"], {"reviewers": ["two"], FIELD: {"reviewer": OTHER}})
        config.save({**self.cfg, "models": {"one": self.cfg["models"]["one"]}})
        for note, cb in note_edits:
            path = config.session_path(note)
            raw = json.loads(path.read_text())
            config.change_session(note, cb)
            self.assertEqual(json.loads(path.read_text()), raw | {"note": note})
        config.save(self.cfg)
        for note, _ in note_edits:
            reopened = config.load_session(config.load(), note)
            self.assertEqual((reopened["workers"], reopened["reviewers"]), (["two"], ["two"]))
        for name, extra in (("executor", {"reviewers": ["two"], "note": "keep"}),
                            ("reviewer", {"reviewers": ["two"], "note": "keep"}),
                            ("implicit", {"note": "keep"})):
            config.save_session(self.cfg, name, "one", ["two"], extra)
        config.save({**self.cfg, "models": {"one": self.cfg["models"]["one"]}})
        cfg = config.load()
        for name, role in (("executor", "executor"), ("reviewer", "reviewer"), ("implicit", "reviewer")):
            res = config.update_session(name, role_choices={role: PAIR})
            on_disk = json.loads(config.session_path(name).read_text())
            self.assertEqual((res[FIELD], config.load_session(cfg, name)[FIELD], on_disk["workers"], on_disk["note"]),
                             ({role: PAIR}, {role: PAIR}, ["two"], "keep"))

    def test_read_checks_structure_without_consulting_catalog_or_rewriting(self):
        tables = [[], {"other": {}}, {"reviewer": "one"},
                  *({"executor": {"one": w}} for w in ("high", [], [False], [[]], ["high", " "], ["high", "high"]))]
        with patch.object(config, "catalog_held", side_effect=AssertionError):
            for table in tables:
                self.seat.write_text(json.dumps(dict(self.marks, role_choices=table)))
                with self.subTest(table=table):
                    self.refused(config.load_session, self.cfg, "fix-api")

    def test_only_real_plays_stamp_the_seat_even_at_the_same_wall_time(self):
        config.save(self.cfg)
        self.save_seat()
        with patch.object(config, "_write_json", side_effect=AssertionError):
            self.assertIsNone(config.seat_played(config.set_seat_paused("fix-api", False)))
        for since in (30, 40):
            stamp = pair_clock.Stamp(9900, since, "acme-boot")
            with patch.object(pair_clock, "now", return_value=stamp) as clock:
                config.set_seat_paused("fix-api", True)
                self.assertNotIn("seat_played", json.loads(self.seat.read_text()))
                config.set_seat_paused("fix-api", False)
                saved = json.loads(self.seat.read_text())
                self.assertEqual(saved["seat_played"], stamp.line())
                self.assertEqual(config.seat_played(saved), stamp)
                with patch.object(config, "_write_json", side_effect=AssertionError):
                    config.set_seat_paused("fix-api", False)
                clock.assert_called_once_with()

        self.save_seat(seat_paused=True, seat_played=stamp.line())
        with patch.object(pair_clock, "now", side_effect=OSError):
            config.set_seat_paused("fix-api", False)
        saved = json.loads(self.seat.read_text())
        self.assertFalse(config.seat_paused(saved))
        self.assertEqual(config.seat_paused_at(saved), 10000)
        self.assertNotIn("seat_played", saved)

    def test_play_stamp_must_match_an_unpaused_seat(self):
        seat = dict(seat_paused_at=1, seat_played="1 20 acme-boot")
        self.assertIsNone(config.seat_played(dict(seat, seat_paused=True)))
        for wall in (None, True, 2, 10 ** 400):
            self.assertIsNone(config.seat_played(dict(seat, seat_paused_at=wall)))
        for line in (None, 1, [], {}, "1 20 ", "1 inf boot", "1 -1 boot"):
            self.assertIsNone(config.seat_played(dict(seat, seat_played=line)))

    def test_boolean_repairs_persist_over_numeric_marks(self):
        config.save(self.cfg)
        for bad in (1, 1.0):
            with self.subTest(bad=bad):
                self.save_seat(seat_paused=bad, seat_paused_at=500, seat_first=bad, filed=0)
                self.assertEqual(config.marks("fix-api"), {"paused": False, "first": False})
                with patch.object(config.time, "time", return_value=500):
                    self.assertIs(config.set_seat_paused("fix-api", True)["seat_paused"], True)
                self.assertIs(config.set_seat_first("fix-api", True)["seat_first"], True)
                self.assertEqual(config.marks("fix-api"), {"paused": True, "first": True})
                on_disk = json.loads(self.seat.read_text())
                self.assertIs(on_disk["seat_paused"], True)
                self.assertIs(on_disk["seat_first"], True)
                with patch.object(config, "_write_json", side_effect=AssertionError):
                    self.assertIs(config.set_seat_paused("fix-api", True)["seat_paused"], True)
                    self.assertIs(config.set_seat_first("fix-api", True)["seat_first"], True)
                self.assertIs(config.update_session("fix-api", filed=False)["filed"], False)
                self.assertIs(json.loads(self.seat.read_text())["filed"], False)
                with patch.object(config, "_write_json", side_effect=AssertionError):
                    self.assertIs(config.update_session("fix-api", filed=False)["filed"], False)


if __name__ == "__main__":
    unittest.main()
