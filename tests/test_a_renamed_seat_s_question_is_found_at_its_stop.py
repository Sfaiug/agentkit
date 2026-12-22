"""A renamed seat's Stop finds the question it still has to repeat in chat (`turn_end.asked_as`)."""

from unittest import main
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, notify, turn_end, watch
from agentkit.harness import codex


class ARenamedSeatsQuestion(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(config.load(), "acme", "opus", ["opus"])
        self.receipt = codex.prepare("acme", self.root, None)
        config.rename_session("acme", "build")
        config.write_latch(config.stop_path("acme"), {"session": "acme", "turn": 9000, "blocks": 0})

    def stop(self):
        return turn_end.judge("acme", '{"hook_event_name":"Stop","last_assistant_message":"Done."}', [])

    def damage(self):
        config.session_path("build").write_text("{")

    def test_whose_record_cannot_be_read(self):
        turn_end.keep("build", "Which parser?")
        self.damage()
        self.assertIn("Which parser?", self.stop())

    def test_whose_record_cannot_be_read_beside_a_third_stops_notice(self):
        notify.record("build", "needs", f"{turn_end.STUCK} Done.")
        turn_end.keep("build", "Which parser?")
        whole = config.session_path("build").read_text()
        self.damage()
        self.assertIn("Which parser?", self.stop())
        config.session_path("build").write_text(whole)
        with notify.session_lock("build"):
            self.assertIsNone(notify.last("build"))     # taken down once the record reads

    def test_a_card_the_owner_skipped_stays_skipped_where_the_record_names_no_launch(self):
        skipped, asked = (codex.question_id("call-1", n) for n in range(2))
        turn_end.keep("build", "Which parser?", question_id=skipped)
        turn_end.keep("build", "Which format?", question_id=asked)
        with codex._locked_receipt(self.receipt) as data:
            data["skipped_questions"] = [skipped]
        for damage in (lambda: config.update_session("build", codex_launch="truncated"),
                       lambda: config.update_session("build", codex_launch=None), self.damage):
            damage()
            with patch.object(codex, "fcntl", None):    # no lock another seat's writer may hold
                self.assertEqual(turn_end.asked_as("acme"), ("build", ["Which format?"]))

    def test_as_its_new_name_is_published(self):
        for ask in (turn_end.keep, lambda name, text: notify.record(name, "needs", text)):
            old = config.resolve_session("acme")
            ask(old, "Which parser?")
            said = []
            config.rename_session(old, f"{old}-api", publish=lambda: said.append(self.stop()))
            self.assertIn("Which parser?", said[0])
            notify.clear(f"{old}-api")

    def test_no_rename_moves_its_files_as_they_are_read(self):
        turn_end.keep("build", "Which parser?")
        held = []

        def probed(real):
            def probe(*args):
                try:
                    with config._record_lock(config.session_path("build"), wait=False):
                        held.append(False)
                except config.RecordBusy:
                    held.append(True)
                return real(*args)
            return probe

        with patch.object(watch, "seat_read", probed(watch.seat_read)):
            turn_end.asked_as("acme")
        with patch.object(config, "seat_file", probed(config.seat_file)):
            config.rename_session("build", "fix-api")
        self.assertGreater(len(held), 2)
        self.assertTrue(all(held))


if __name__ == "__main__":
    main()
