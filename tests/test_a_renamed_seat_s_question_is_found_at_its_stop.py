"""A renamed seat's Stop finds the question it still has to repeat in chat (`turn_end.asked_as`)."""

from unittest import main
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, questions, turn_end


class ARenamedSeatsQuestion(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(config.load(), "acme", "opus", ["opus"])
        config.rename_session("acme", "build")
        config.write_latch(config.stop_path("acme"), {"session": "acme", "turn": 9000, "blocks": 0})
        turn_end.keep("build", "Which parser?")

    def reminded(self):
        self.assertIn("Which parser?", turn_end.judge("acme", '{"hook_event_name":"Stop"}', []))

    def test_whose_record_cannot_be_read(self):
        config.session_path("build").write_text("{")
        self.reminded()

    def test_renamed_again_as_its_questions_are_read(self):
        def renamed(name, pending=questions.pending):
            found = pending(name)
            if name == "build":
                config.rename_session("build", "fix-api")
            return found

        with patch.object(questions, "pending", side_effect=renamed):
            self.reminded()


if __name__ == "__main__":
    main()
