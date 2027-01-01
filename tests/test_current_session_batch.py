"""The inline count and Apply share one set of changes to the listed records."""

import copy
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import audit, config, current_roles


class CurrentSessionBatch(Sandbox):
    def test_legacy_seat_inherits_model_effort_even_with_an_unreadable_audit(self):
        record = {"orchestrator": "opus", "workers": ["opus"]}
        config.session_path("weekly").write_text("{")
        for name, contents in ((audit.NAME, "{"), ("weekly", '{"renamed": "weekly"}')):
            config.session_path(audit.NAME).write_text(contents)
            selected = config.session_selections(self.cfg, {"healthy": record, name: record})
            self.assertEqual(selected["healthy"], {**record, "efforts": {"opus": {"effort": "xhigh"}}})
            self.assertEqual(selected[name], record)
            self.assertNotIn("efforts", record)

    def test_only_checked_records_are_read_and_only_bad_records_are_refused(self):
        self.cfg["models"]["Unreadable"] = {**self.cfg["models"]["opus"], "label": "Unreadable"}
        original = {"orchestrator": "Unreadable", "workers": ["opus"]}
        draft = {**original, "workers": ["opus", "astra"]}
        records = {
            "bad-table": {**original, "efforts": 7},
            "healthy": {**original, "workers": ["retired"]},
            "unticked": original,
            "blank": {**original, "orchestrator": ""},
            "current": draft,
            "bad-entry": {**original, "efforts": {"Unreadable": "low"}},
            "unchecked-bad": {**original, "efforts": {"opus": {}}},
        }
        before = copy.deepcopy(records)
        checked = ["current", "bad-entry", "gone", "healthy", "blank", "bad-table"]
        with patch.object(config, "session_selections", wraps=config.session_selections) as read, \
                patch.object(config, "load_session", side_effect=AssertionError("reopened a seat")):
            proposed, refused = current_roles.batch(self.cfg, records, checked, original, draft, {"executor"})
        read.assert_called_once_with(self.cfg, {n: records[n] for n in checked if n in records})
        self.assertEqual(list(proposed), ["healthy"])
        # Implicit reviewers already follow the reader's fallback for the retired builder.
        self.assertEqual(list(proposed["healthy"].preserve_reviewers), config.offered(self.cfg)[:1])
        self.assertEqual(refused, ["bad-table", "blank", "bad-entry"])
        self.assertEqual(records, before)
        self.assertEqual(current_roles.batch(self.cfg, records, checked, original, draft, ()), ({}, []))

    def test_selected_orchestrator_needs_a_pool_even_without_readable_seats(self):
        original = {"orchestrator": "opus", "workers": ["opus"]}
        records = {"healthy": original, "damaged": {**original, "efforts": 7}}
        for checked in (set(records), {"damaged"}, {"gone"}, set()):
            with self.subTest(checked=checked), self.assertRaisesRegex(config.Error, "orchestrator pool"):
                current_roles.batch(self.cfg, records, checked, original, {}, {"orchestrator"})
        self.assertNotIn("orchestrator", current_roles.unticked(self.cfg, records, original, {}, {"executor"}))

    def test_marks_of_their_own_are_named_once_nothing_changes(self):
        draft = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["astra"], "given": []}
        records = {
            "fallbacks": {**draft, "continue_with": {"workers": ["gemini"], "orchestrator": ["astra"]}},
            # named, not shown: one marked too, one gone from config.toml
            "same": {**draft, "continue_with": {"workers": ["opus", "retired"]}},
            "pool": {**draft, "role_choices": {"orchestrator": {"opus": ["xhigh"], "astra": ["high"]}}},
            "moved": {**draft, "orchestrator": "astra", "back_to": "opus"},
            "behind": {**draft, "workers": ["opus", "gemini"], "reviewers": []},
            "both": {**draft, "reviewers": ["gemini"]},     # takes the draft's and keeps its own
            "damaged": {**draft, "efforts": 7}}
        self.assertEqual(current_roles.own_marks(self.cfg, records, draft, draft, ["reviewer"]), {
            ("orchestrator", "executor"): ["fallbacks"], ("orchestrator",): ["pool", "moved"],
            ("executor",): ["behind"], ("reviewer",): ["both"], (): ["damaged"]})

        draft = {**draft, "continue_with": {"workers": ["gemini"]}, "efforts": {"gemini": {"effort": "high"}}}
        records = {word: {**draft, "efforts": {"gemini": {"effort": word}}} for word in ("low", "high")}
        self.assertEqual(current_roles.own_marks(self.cfg, records, draft, draft, []), {("executor",): ["low"]})

    def test_only_running_fable_includes_a_fallback(self):
        original = {"orchestrator": "astra", "workers": ["opus"]}
        records = {
            "temporary": {**original, "orchestrator": "fable", "back_to": "astra"},
            "elsewhere": {**original, "back_to": "fable"},
            "main": {**original, "orchestrator": "fable"},
        }
        proposed, refused = current_roles.batch(self.cfg, records, set(records), original, original, {"orchestrator"})
        self.assertEqual((proposed, refused), ({
            "elsewhere": current_roles.SessionChanges(drop_back_to=True),
            "main": current_roles.SessionChanges(switch_orchestrator=True),
        }, []))

    def test_adding_neon_changes_thirteen_of_sixteen_and_keeps_extras(self):
        self.cfg["models"]["neon"] = {**self.cfg["models"]["gemini"], "model": "gemini-4-neon", "effort": "high"}
        original = {"orchestrator": "opus", "workers": ["opus"]}
        draft = {**original, "workers": ["opus", "neon"]}
        records = {f"acme-{i}": dict(draft if i < 3 else original) for i in range(16)}
        records["acme-3"].update(workers=["opus", "spark"], given=[])       # marked on its own page
        checked = set(records)

        def batch(edited):
            return current_roles.batch(self.cfg, records, checked, original, edited, {"executor"})

        proposed, refused = batch(draft)
        self.assertEqual((len(proposed), refused), (13, []))
        self.assertEqual(list(proposed), list(records)[3:])
        self.assertEqual(proposed["acme-3"], current_roles.SessionChanges(
            {"executor": {"opus": ["xhigh"], "spark": ["xhigh"], "neon": ["high"]}},
            preserve_reviewers={"opus": ["xhigh"], "spark": ["xhigh"]}))
        checked.remove("acme-3")
        self.assertEqual(list(batch(draft)[0]), list(records)[4:])
        # Nothing edited: Neon still leaves the three that new seats' settings once gave it.
        proposed, refused = batch(original)
        self.assertEqual(({name: change.roles for name, change in proposed.items()}, refused),
                         ({name: {"executor": {"opus": ["xhigh"]}} for name in list(records)[:3]}, []))


if __name__ == "__main__":
    unittest.main(verbosity=2)
