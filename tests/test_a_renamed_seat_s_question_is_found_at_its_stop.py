"""A renamed seat's Stop asks for each question the seat keeps (`turn_end.asked_as`)."""

from unittest import main
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, notify, questions, turn_end


class ARenamedSeatsQuestion(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(config.load(), "acme", "opus", ["opus"])
        config.rename_session("acme", "build")
        config.write_latch(config.stop_path("acme"), {"session": "acme", "turn": 9000, "blocks": 0})
        turn_end.keep("build", "Which parser?")

    def asked(self):
        self.assertIn("Which parser?", turn_end.judge(
            "acme", '{"hook_event_name":"Stop","last_assistant_message":"Done."}', []))

    def test_where_its_record_cannot_be_read(self):
        config.session_path("build").write_text("{")
        self.asked()

    def test_where_its_record_cannot_be_read_and_a_third_stop_asked_the_owner(self):
        notify.record("build", "needs", f"{turn_end.STUCK} Done.")
        config.session_path("build").write_text("{")
        self.asked()

    def test_as_its_new_name_is_published(self):
        config.rename_session("build", "fix-api", publish=self.asked)

    def test_as_it_is_renamed_before_its_questions_are_read(self):
        real = questions.pending

        def pending(name, *_):
            with patch.object(questions, "pending", real):
                if config.resolve_session("acme") == "build":
                    config.rename_session("build", "fix-api")
            return real(name)

        with patch.object(questions, "pending", pending):
            self.asked()

    def test_as_its_files_move(self):
        real = config._move_seat_files

        def move(*names):
            for name in ("build", "fix-api"):       # a Stop waits for either
                with self.assertRaises(config.RecordBusy), \
                        config._record_lock(config.session_path(name), wait=False):
                    pass
            real(*names)

        with patch.object(config, "_move_seat_files", move):
            config.rename_session("build", "fix-api")
        self.asked()


if __name__ == "__main__":
    main()
