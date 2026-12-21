"""An open OpenCode question stays open through one failed read of its forms.json."""

import functools, json, unittest
from unittest.mock import patch

from test_opencode_live_questions import CLIPPED, SEAT, SESSION, OpencodeLiveQuestions
from agentkit import config
from agentkit.harness import opencode


class FormVisibility(OpencodeLiveQuestions):
    def read(self, call, *errors):
        """call's outcome and how often it read forms.json, `_plain` raising errors there in turn."""
        plain, reads = opencode._plain, []

        def flaky(path):
            if path.name == "forms.json":
                reads.append(path)
                if len(reads) <= len(errors):
                    raise errors[len(reads) - 1]
            return plain(path)
        with patch.object(opencode, "_plain", side_effect=flaky):
            try:
                return call(), len(reads)
            except OSError as error:
                return type(error), len(reads)

    def test_a_failed_read_is_read_once_more(self):
        opencode.launched(SEAT, self.root, SESSION)
        record = config.session_record(SEAT)
        forms = opencode.path_for(record) / "forms.json"
        self.write_hook("UserPromptSubmit")
        forms.write_text(json.dumps({SESSION: [{"id": "f_a", "text": "Which size?", "at": self.now}]}))
        first = self.look(CLIPPED)
        self.assertEqual(first["word"], "needs you")
        again, _ = self.read(functools.partial(self.look, CLIPPED), OSError())
        self.assertEqual((again["word"], again["reason"], again["since"]), ("needs you", "Which size?", first["since"]))
        # The second read's outcome is the answer, whatever it is; a missing file is read once.
        forms.write_text(json.dumps({SESSION: []}))
        for read, cleared in ((opencode.card, None), (opencode.forms, [])):
            call = functools.partial(read, record, self.root, SESSION)
            self.assertEqual([self.read(call, *errors) for errors in ((OSError(),), (OSError(),) * 2, (FileNotFoundError(),))],
                             [(cleared, 2), (OSError, 2), (None, 1)])


def load_tests(loader, tests, pattern):
    """Only this file's own cases: the fixture's run from tests/test_opencode_live_questions.py."""
    return unittest.TestSuite(FormVisibility(name) for name in vars(FormVisibility) if name.startswith("test_"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
