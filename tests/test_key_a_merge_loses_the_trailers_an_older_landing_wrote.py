"""A squash or merge message loses the trailers an older landing wrote.

A branch may carry a commit an older ak landed, picked from a target, and GitHub's default body
for its squash or merge then repeats what that landing wrote under it: `Suite-Passed-Tree: <tree>`,
or the `Looks-Alone-Tree: <tree>` of a lane ak no longer has, the tree by its full name.  ak drops
each such line, wherever in that body it stands, before it adds its own.  A line that only starts
with one of those names, as where a commit's message says what they mean, is its author's prose:
that dropping leaves it.  Black-box: the program `AK_BIN` names runs from outside through
tests/fixtures/akbin.py, against the bare origin of gitrig.py and the GitHub of fakegh.py, with
scripted harnesses from fakeadapter.py.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig

# How ak's question for a merge's default body starts: fakegh scripts an answer by that.
ASKED = ("api graphql -f query=query($owner:String!,$name:String!,$number:Int!,"
         "$method:PullRequestMergeMethod!)")
# A tree's full name is sha1's 40 hex digits, or sha256's 64.
LANDED = f"Looks-Alone-Tree: {'1' * 40}\nSuite-Passed-Tree: {'2' * 64}\n"
# The body GitHub is scripted to give either merge, as it writes a squash of two commits: `{}` is
# where the landing of the first, picked from a target, wrote, and the second's own message says
# what each trailer names.
BODY = ("* add retry.txt\n\nCo-authored-by: Acme <acme@example.com>\n{}\n"
        "* say what each trailer names\n\n```text\n"
        "Looks-Alone-Tree: the tree a lane ak no longer has let through\n"
        "Suite-Passed-Tree: the tree the suite passed on\n```\n\n"
        "Co-authored-by: Acme <acme@example.com>")


class GitHubRepeatsAnOlderLanding(unittest.TestCase):
    def test_a_squash_or_merge_drops_the_older_trailers_and_keeps_the_prose(self):
        for method in ("squash", "merge"):
            with self.subTest(method=method), Home() as home:
                rig, github = Rig(home, "widgets"), GitHub(home)
                github.grant(rig.slug, "WRITE")
                github.reply(ASKED, json.dumps(BODY.format(LANDED)))
                akconfig.write(home, ["opus", "astra"])
                fakeadapter.install(home, claude="work", codex="pass")
                task = taskfile.write(home, rig.path, front={"merge": method})
                done = home.ak("run", str(task), timeout=300)
                self.assertEqual(done.code, 0, done.out + done.err)
                tree = rig.origin("rev-parse", "main^{tree}")
                self.assertEqual(rig.origin("log", "-1", "--format=%b", "main"),
                                 f"{BODY.format('')}\nSuite-Passed-Tree: {tree}")


if __name__ == "__main__":
    unittest.main()
