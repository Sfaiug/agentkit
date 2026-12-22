"""`c` adds no mark to a release with a newer one listed, as `newer:` reads it; a mark stands."""

import copy
import json
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu

LINE = "Fable 5.2 is out: add it on Models"
MARK = "Fable 5.2 is out: mark it instead"
SEE = "Fable 5.2 is out: see its row"


class ASupersededReleaseTakesNoNewMark(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(config, "harness_present", return_value=True))
        self.stack.enter_context(patch.object(menu.handback, "redress_seat"))
        self.listing = config._kept("claude") / f"{config.DEFAULT_ACCOUNT}.json"
        self.listing.parent.mkdir(parents=True)
        self.listing.write_text(json.dumps({"models": [{"id": model} for model in (
            "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5")]}))
        config.save(self.cfg)

    def press(self, model, column, seat=None, selected=None, key="space", born=False):
        selected = copy.deepcopy(self.cfg["defaults"]) if selected is None else selected
        if key == "w":
            return menu.continue_mark(self.cfg, seat, selected, model, column, {}), selected
        return menu.flip_mark(self.cfg, seat, selected, {}, model, column, {}, None, born), selected

    def test_no_role_of_new_sessions_or_the_born_row_takes_it(self):
        before, saved = copy.deepcopy(self.cfg["defaults"]), config.load()["defaults"]
        for column in (0, 1, 2):
            for key, born in (("space", False), ("space", True), ("w", False)):
                self.assertEqual(self.press("fable", column, key=key, born=born), (LINE, before))
        self.assertEqual(config.load()["defaults"], saved)

    def test_nor_a_main_mark_where_it_is_marked_for_later_nor_the_reverse(self):
        for column, role in enumerate(("orchestrator", "workers", "reviewers")):
            later = {**self.cfg["defaults"], "reviewers": [], "continue_with": {role: ["fable"]}}
            self.assertEqual(self.press("fable", column, selected=copy.deepcopy(later)), (LINE, later))
        main = {"orchestrator": "opus", "workers": ["fable"], "reviewers": ["fable"]}
        for column in (1, 2):
            self.assertEqual(self.press("fable", column, selected=copy.deepcopy(main), key="w"), (LINE, main))

    def test_nor_a_seat_s_builders_as_drawn_or_as_another_window_saved_them(self):
        config.save_session(self.cfg, "fix-api", "opus", ["opus"])
        for page, other in ((["fable"], []), ([], ["fable"])):     # its fallbacks
            config.update_session("fix-api", continue_with={"workers": page})
            drawn = config.load_session(self.cfg, "fix-api")
            config.update_session("fix-api", continue_with={"workers": other})
            saved = config.load_session(self.cfg, "fix-api")
            for key in ("space", "w"):
                self.assertEqual(self.press("fable", 1, "fix-api", copy.deepcopy(drawn), key), (LINE, drawn))
            self.assertEqual(config.load_session(self.cfg, "fix-api"), saved)

    def test_w_still_names_the_new_release_when_the_seat_now_uses_the_old_one(self):
        config.save_session(self.cfg, "fix-api", "opus", ["opus"])
        drawn = config.load_session(self.cfg, "fix-api")
        path = config.session_path("fix-api")
        for main, back in (("fable", None), ("fable", "opus"), ("opus", "fable")):
            with self.subTest(orchestrator=main, back_to=back):
                config.update_session("fix-api", orchestrator=main, back_to=back)
                before = path.read_bytes()
                self.assertEqual(menu.continue_mark(self.cfg, "fix-api", drawn, "fable", 0, {}), LINE)
                self.assertEqual(path.read_bytes(), before)

    def test_a_standing_mark_comes_off_and_the_newest_release_goes_on(self):
        pool = {"orchestrator": {"astra": ["xhigh"], "fable": ["xhigh"]}}       # both drawn ●
        self.cfg["defaults"] = {"orchestrator": "astra", "workers": ["astra", "fable"],
                                "reviewers": ["astra"], "continue_with": {"reviewers": ["fable"]},
                                "role_choices": pool}
        config.save(self.cfg)
        note, selected = self.press("fable", 1)
        self.assertEqual((note, selected["workers"]), ("", ["astra"]))
        note, selected = self.press("fable", 2, selected=selected, key="w")
        self.assertEqual((note, selected["continue_with"]["reviewers"]), ("", []))
        note, selected = self.press("opus", 1, selected=selected)
        self.assertEqual((note, selected["workers"]), ("", ["astra", "opus"]))
        note, selected = self.press("fable", 0, selected=selected)     # a ● is selected
        self.assertEqual((note, selected["orchestrator"]), ("", "fable"))
        self.assertEqual(config.load()["defaults"]["workers"], ["astra", "opus"])

    def newest_on_models(self):
        self.cfg["models"]["fable-2"] = {**self.cfg["models"]["fable"], "model": "claude-fable-5-2"}
        config.save(self.cfg)

    def says(self, line, column, seat=None, selected=None):
        for key in ("space", "w"):
            with self.subTest(column=column, key=key):
                self.assertEqual(self.press("fable", column, seat, copy.deepcopy(selected), key)[0], line)

    def test_with_the_newest_on_models_too_it_says_to_mark_that_one(self):
        self.newest_on_models()
        clean = copy.deepcopy(self.cfg["defaults"])
        for column in (0, 1, 2):
            self.says(MARK, column, selected=clean)
            for key in ("space", "w"):      # which marks it: the press again could unmark it
                note, selected = self.press("fable-2", column, selected=copy.deepcopy(clean), key=key)
                self.assertEqual(note, "")
                self.says(SEE, column, selected=selected)
        self.cfg["models"]["fable-2"]["label"] = "Fable 5.2 Preview"        # as its row names it
        self.says("Fable 5.2 Preview is out: mark it instead", 1, selected=clean)

    def test_nor_does_it_say_to_mark_one_whose_cell_takes_no_mark(self):
        self.newest_on_models()
        with patch.object(menu, "_review_barred", return_value=True):
            self.says(SEE, 2)
        config.save_session(self.cfg, "fix-api", "fable-2", ["opus"], {"back_to": "opus"})   # runs it
        self.says(SEE, 0, "fix-api", config.load_session(self.cfg, "fix-api"))

    def test_nor_one_another_window_has_marked_since_the_draw(self):
        self.newest_on_models()
        config.save_session(self.cfg, "fix-api", "opus", ["opus"])
        drawn = config.load_session(self.cfg, "fix-api")
        self.says(MARK, 1, "fix-api", drawn)
        config.update_session("fix-api", workers=["opus", "fable-2"])
        self.says(SEE, 1, "fix-api", drawn)
        other = config.load()       # new seats' marks, on the config the page holds
        for key in ("space", "w"):
            other["defaults"]["workers"] = ["opus"]
            config.save(other, other["defaults"])
            with patch.object(menu, "_held", (self.cfg, menu.config_mark())):
                other["defaults"]["workers"] = ["opus", "fable-2"]
                config.save(other, other["defaults"])
                self.assertEqual(self.press("fable", 1, key=key)[0], SEE)

    def test_another_model_shown_by_the_newest_s_name_is_not_it(self):
        for name in ("fable", "astra"):     # its own row, then another harness's
            with self.subTest(name), patch.dict(self.cfg["models"][name], label="Fable 5.2"):
                for key in ("space", "w"):
                    self.assertEqual(self.press("fable", 1, key=key)[0], LINE)

    def test_with_no_listing_kept_it_marks_as_today(self):
        self.listing.unlink()
        self.assertEqual(self.press("fable", 1)[0], "")
        self.assertEqual(config.load()["defaults"]["workers"], ["opus", "astra", "fable"])

    def test_the_press_refuses_what_the_notice_names(self):
        offered = config.offered(self.cfg)
        self.cfg["defaults"]["continue_with"] = {"orchestrator": offered}     # all marked: ▒
        named = {name for name in offered if config.model_id(entry := self.cfg["models"][name])
                 in menu.marked_releases(self.cfg, entry["harness"])}
        with patch.object(menu, "defaults_mark", return_value=""):
            refused = {name for name in offered if self.press(name, 1)[0]}
        self.assertEqual((named, refused), ({"fable"}, {"fable"}))
        self.assertEqual(menu.release_notice(self.cfg), "Fable 5.1  newer: Fable 5.2  c then Models")


if __name__ == "__main__":
    unittest.main()
