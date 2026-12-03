"""A change to Python brings no answer key: on a base holding a tests/test_key_*.py, done takes
Python changed outside tests/, committed or not, with no key beside it."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home
from fixtures.gitrig import Rig


class APythonChangeNeedsNoKey(unittest.TestCase):
    def test_done_takes_python_with_no_key(self):
        with Home() as home:
            rig = Rig(home, files={"widget.py": "VALUE = 1\n",
                                   "tests/test_key_widget.py": "# the base's answer key\n"})
            base = rig.head()
            rig.git("checkout", "-q", "-b", "fix-api")
            rig.commit({"widget.py": "VALUE = 2\n"}, push=False)
            (rig.path / "new.py").write_text("VALUE = 3\n")
            turn = home.root / "hand-in.jsonl"
            checks = {"base": base, "files": [], "scratch": False, "commands": []}
            turn.write_text(json.dumps({"kind": "turn", "workspace": str(rig.path),
                                        "role": "executor", "checks": checks}) + "\n")
            done = home.ak("hand-in", "done", cwd=rig.path, env={"AK_HAND_IN": str(turn)})
            self.assertEqual(done.code, 0, done.out + done.err)


if __name__ == "__main__":
    unittest.main()
