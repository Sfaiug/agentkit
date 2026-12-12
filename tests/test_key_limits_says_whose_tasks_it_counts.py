"""Review rounds names the marked builder and reviewer under its table."""

import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from test_key_limits_tables_count_the_team_in_use import HEADING, MODELS, history, opened, run


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class LimitsSaysWhoseTasksItCounts(unittest.TestCase):
    def test_review_rounds_names_the_marked_models_at_their_efforts(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass", codex="pass")
        builder = "BoltExperimentalLongContextPreviewModel"  # 39 cells leave one for indentation
        models = {**MODELS, "bolt": {**MODELS["bolt"], "label": builder}}
        akconfig.write(home, models, workers=["bolt"], reviewers=["crux"])
        history(home, [run("fix-api", 1)], [("fix-api", 1, "medium")])
        term = opened(self, home, "Review rounds", size=(120, 40))
        shown = term.wait("←→ value")
        note = f"tasks: built by {builder} max, reviewed by Crux medium, whoever planned"
        self.assertIn(f"  {note}", shown.partition(HEADING[0])[2].splitlines())
        term.resize(40, 50)
        term.wait(lambda screen: builder in map(str.strip, screen.splitlines())
                  and note in " ".join(screen.split()))


if __name__ == "__main__":
    unittest.main()
