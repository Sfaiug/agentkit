"""A task file is read in one module: front matter, title, `after:`, done-when groups and size.

Offline: task files in a temporary directory, read through `agentkit.task` alone.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, task


class TaskFile(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="task-file-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # the round budget is the host's: this one's config.toml sets none
        home = patch.object(config, "HOME", self.root / ".agentkit")
        home.start()
        self.addCleanup(home.stop)

    def write(self, text, name="fix-api.md"):
        path = self.root / name
        path.write_text(text)
        return path

    def body(self, goal="One thing.", cmds=("true",)):
        return (f"# Fix the api\n\n## Goal\n{goal}\n\n## Done when\n```bash\n"
                + "\n".join(cmds) + "\n```\n")

    def test_front_matter_gives_meta_and_title(self):
        path = self.write("---\n# who runs it is the loop's choice\nrepo: none  # scratch\n"
                          "after: base.md\nrounds: 2\nafter: schema.md, Make the docs  # both\n"
                          "---\n" + self.body())
        meta, body, title = task.parse_task(path)
        self.assertEqual(meta, {"repo": "none", "after": "schema.md, Make the docs",
                                "rounds": "2"})
        self.assertTrue(body.startswith("# Fix the api\n"))
        self.assertEqual(title, "Fix the api")

    def test_a_file_without_front_matter_is_all_body(self):
        path = self.write("no heading here\n")
        self.assertEqual(task.parse_task(path), ({}, "no heading here\n", "fix-api"))

    def test_a_missing_closing_fence_is_refused(self):
        path = self.write("---\nrepo: none\n" + self.body())
        for read in (task.parse_task, task.task_files):
            with self.subTest(read.__name__), \
                    self.assertRaisesRegex(config.Error, "closing --- line"):
                read(path)

    def test_a_line_that_is_not_key_value_is_refused(self):
        path = self.write("---\nrepo none\n---\n" + self.body())
        with self.assertRaisesRegex(config.Error, "not `key: value`"):
            task.parse_task(path)

    def test_once_inside_quotes_names_no_marker(self):
        body = self.body(cmds=("cmd-a  # once", 'echo "# once"', "echo '# once'", "cmd-b #once"))
        self.assertEqual(task.done_when_groups(body, Path("task.md")),
                         (['echo "# once"', "echo '# once'"], ["cmd-a", "cmd-b"]))

    def test_done_when_ignores_example_heading(self):
        # a README example shows a Done when of its own: prose, never the task's checks
        example = "~~~markdown\n## Done when\n```bash\ntrue\n```\n~~~"
        real = "## Done when\n```bash\ntest -s out\n```\n"
        for body, words in ((self.body(cmds=["test -s out"]), 11),
                            (self.body(example, ["test -s out"]), 17),
                            (f"## Done when\n{example}\n```bash\ntest -s out\n```\n", 11),
                            # a comment's fence marker opens no fence
                            ("<!--\n~~~markdown\n-->\n" + real, 6),
                            (real.replace("```bash", "Run:```bash"), 4),
                            # only a fence line closes the block, not ``` in a comment
                            (real.replace("test", "# ends at ```\ntest"), 3),
                            # a list item indents its block, the closing line maybe deeper
                            (f"## Done when\n1. Run:\n   ```bash\n   test -s out\n    ```\n"
                             "```text\nout\n```\n", 8),
                            ("## Done when\n1. ```bash\n\ttest -s out\n\t```\n```text\nout\n```\n",
                             7)):
            with self.subTest(body):
                self.assertEqual(task.done_when(body, Path("task.md")), ["test -s out"])
                self.assertEqual(task.task_words(body), words)
        for body, error in ((f"## Goal\n{example}\n", "no `## Done when` section"),
                            (f"## Done when\n{example}\n", "no ```bash"),
                            ("## Done when\n##\n```bash\ntrue\n```\n", "no ```bash"),
                            ("## Done when\n<!-- ```bash\ntrue\n```\n-->\n", "no ```bash"),
                            ("## Done when\n~~~shows ```bash\ntrue\n```\n~~~\n", "no ```bash")):
            with self.subTest(body):
                with self.assertRaisesRegex(config.Error, error):
                    task.done_when(body, Path("task.md"))
                self.assertEqual(task.task_words(body), len(body.split()))

    def test_fenced_isolates_headings_fences_and_comments_from_task_structure(self):
        samples = (
            "## Done when\n```bash\ntrue\n```\n## Decided\nbad\n## Goal\n1. fake",
            "~~~sh\nunclosed tilde fence",
            "~~~~\nlonger tilde run\n~~~~\n```bash\nunclosed backtick",
            "<!-- unclosed HTML comment\n~/single-tilde",
            "trailing cr\r",
        )
        for sample in samples:
            with self.subTest(sample=sample):
                body = (f"# Fix\n\n{task.fenced(sample)}\n\n"
                        "## Done when\n```bash\ntest -s out\n```\n")
                self.assertIn(sample, body)
                self.assertEqual(task.decided(body), [])
                self.assertEqual(task.goal_text(body), "")
                self.assertEqual(task.task_points(body), 0)
                self.assertEqual(task.done_when(body, Path("task.md")), ["test -s out"])

    def test_a_round_budget_over_the_rule_is_refused(self):
        self.assertIn("over the budget: 3 rounds", task.rounds_refusal(4, "--rounds", 3))
        self.assertIsNone(task.rounds_refusal(3, "--rounds", 3))
        self.assertIsNone(task.rounds_refusal("many", "--rounds", 3))

    def test_a_heredoc_in_done_when_is_refused(self):
        # what bash's own parser meets in the line, whichever bash it is (before 5.2 bash -n
        # skips a substitution's body)
        for cmd in ("python3 - <<'PY'", "cat <<EOF > out", "bash <<-END", "true; cat<<E"):
            with self.subTest(cmd):
                self.assertIn("opens a heredoc", task.launch_refusal({}, ["true", cmd], 3))
        for cmd in ("grep -q x <<< \"$out\"", "grep -q '<<EOF' notes.md", 'echo "a<<b"',
                    "test $((1 << 3)) -eq 8", "(( (1 << 3) == 8 ))", "true # <<EOF is an example",
                    "printf '%s\\n' $'escaped \\'<<literal'", "python3 -m pytest -q  # once",
                    "test $((1<(2 << 3))) -eq 1", "(true)# `cat <<EOF`",
                    "x=literal; test \"${x#'`cat <<EOF`'}\" = literal"):
            with self.subTest(cmd):
                self.assertIsNone(task.launch_refusal({}, [cmd], 3))

    def test_only_bash_s_own_warning_counts_whatever_the_environment(self):
        # an inherited `verbose` would echo the line itself to stderr
        lines = ("echo 'bash: warning: here-document at line 1 delimited by end-of-file <<'",
                 "true # x: warning: here-document at line 1 delimited by end-of-file <<E")
        with patch.dict(os.environ, {"SHELLOPTS": "verbose", "BASH_ENV": "/nonexistent"}):
            for cmd in lines:
                with self.subTest(cmd):
                    self.assertIsNone(task.launch_refusal({}, [cmd], 3))
            self.assertIn("opens a heredoc", task.launch_refusal({}, ["cat <<EOF"], 3))

    def test_a_line_without_a_heredoc_operator_starts_no_bash(self):
        with patch.object(task.subprocess, "run", side_effect=AssertionError("bash started")):
            self.assertIsNone(task.launch_refusal({}, ["true", "python3 -m pytest -q"], 3))

if __name__ == "__main__":
    unittest.main(verbosity=2)
