"""A hook's look finds its own live seat in one tmux ask, never by listing every seat."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, orch  # noqa: E402

HERE = "/tmp/tmux-1000/agentkit-test"     # the suite's own server, `AGENTKIT_TMUX_SOCKET`
OWNER = "#{socket_path}\t#{session_name}"
WHOLE = OWNER + "\t#{session_path}\t#{session_created}\t#{session_attached}\t#{pane_dead}"


class FastHookLookup(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, "acme", "opus", ["opus"],
                            {"cwd": "/code/acme", "repo": "/code/acme", "created": 500})
        self.answers, self.asked = {}, []
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=self.tmux))
        self.listed = {"name": "acme", "exited": True, "legacy": False}
        self.listing = self.stack.enter_context(patch.object(
            orch, "listing", return_value=[{"name": "fix-api"}, self.listed]))

    def tmux(self, *args, socket=None, **_kw):
        self.asked.append((args[-1], socket))
        return self.answers.get(args[-1], (1, "no such pane"))

    def look(self, name="acme", here=HERE):
        return orch.live_seat(name, here, "%7")

    def test_a_live_pane_is_answered_from_one_ask(self):
        self.answers[WHOLE] = 0, f"{HERE}\tacme\t/code/acme-wt\t900\t1\t0"
        self.assertEqual(self.look(" acme "), (None, {
            "name": "acme", "path": "/code/acme-wt", "created": 900, "attached": True,
            "exited": False, "legacy": False, "resumable": False, "repo": "/code/acme"}))
        self.assertEqual(self.asked, [(WHOLE, "agentkit-test")])
        self.listing.assert_not_called()

    def test_a_pane_gone_moved_or_unanswered_is_no_seat_and_lists_nothing(self):
        for answer in ((1, ""), (0, f"{HERE}\tfix-api\t/code\t900\t0\t0"),
                       (0, f"/tmp/other\tacme\t/code\t900\t0\t0"), (0, f"{HERE}\tacme\t/code")):
            with self.subTest(answer=answer):
                self.answers[WHOLE] = answer
                self.assertEqual(self.look(), (None, None))
        self.listing.assert_not_called()

    def test_an_exited_pane_is_numbered_as_the_listing_has_it(self):
        self.answers[WHOLE] = 0, f"{HERE}\tacme\t/code/acme\t900\t0\t1"
        self.assertEqual(self.look(), (None, None))       # the pane is not the seat's
        self.answers[OWNER] = 0, f"{HERE}\tacme"
        self.assertEqual(self.look(), (2, self.listed))

    def test_an_unrecorded_seat_or_another_server_is_found_in_the_listing(self):
        self.answers[OWNER] = 0, f"{HERE}\tfix-api"
        self.assertEqual(self.look("fix-api"), (1, {"name": "fix-api"}))
        self.answers[OWNER] = 0, "/tmp/tmux-1000/default\tacme"
        self.assertEqual(self.look(here="/tmp/tmux-1000/default"), (2, self.listed))
        self.assertNotIn(WHOLE, [asked for asked, _ in self.asked])

    def test_a_tmux_answering_only_who_holds_the_pane_has_the_record_say_the_rest(self):
        seat = {"name": "acme", "path": "/code/acme", "created": 500,
                "attached": False, "exited": False, "legacy": False, "resumable": False,
                "repo": "/code/acme"}
        for whole in (f"{HERE}\tacme", ""):
            with self.subTest(whole=whole):
                self.answers.update({WHOLE: (0, whole), OWNER: (0, f"{HERE}\tacme")})
                self.assertEqual(self.look(), (None, seat))
        self.answers[OWNER] = 0, f"{HERE}\tfix-api"
        self.assertEqual(self.look(), (None, None))
        self.listing.assert_not_called()


if __name__ == "__main__":
    unittest.main()
