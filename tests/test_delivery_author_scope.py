"""Task authors see the check budget and an example that proves the requested behaviour."""

from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import command_help, config, task


class TaskScope(unittest.TestCase):
    def test_example_checks_the_export(self):
        path = REPO / "templates/task.md"
        _, body, _ = task.parse_task(path)
        (check,), _ = task.done_when_groups(body, path)
        # A check must notice a bad row, missing row, wrong order or late error.
        with tempfile.TemporaryDirectory() as directory:
            for output, passes in (
                ('echo "${1%:*}" "${3%:*}"', True),
                ('printf "%s %s" "${1%:*}" "${3%:*}"', True),
                ('echo "${1%:*}" "${3%:*}"; echo "${2%:*}"', False),
                ('echo "${1%:*}" "${2%:*}" "${3%:*}"', False),
                ('echo "${1%:*}"', False),
                ('echo "${3%:*}" "${1%:*}"', False),
                ('printf "%s\\n" "${1%:*}" "${3%:*}" | LC_ALL=C sort | paste -sd " " -', False),
                ('echo "${1%:*}" "${3%:*}"; exit 1', False),
            ):
                with self.subTest(output=output):
                    Path(directory, "export.sh").write_text(
                        '[[ $1 == *:active && $2 == *:archived && $3 == *:active ]] || exit 2\n'
                        + output)
                    result = subprocess.run(["bash", "-c", check], cwd=directory, capture_output=True)
                    self.assertEqual(result.returncode == 0, passes, result)
        example = shlex.split(command_help.COMMANDS["plan"][2])
        self.assertEqual(example[example.index("--check") + 1:], [check])

    def test_writing_a_task(self):
        for path in ("orchestrator.md", "templates/task.md"):
            with self.subTest(path=path):
                text = config.in_force((REPO / path).read_text(), {"orchestrator_lines": 12})
                budget = f"at most {task.MAX_CHECKS} checks per round"
                self.assertIn(budget, text)
                self.assertIsNone(task.checks_refusal(["true"] * task.MAX_CHECKS))
                self.assertTrue(task.checks_refusal(["true"] * (task.MAX_CHECKS + 1)))
                if path == "orchestrator.md":
                    self.assertIn("at most 12 added lines", text)
                    self.assertIn("Delegate risky or multi-part work", text)
                    self.assertIn("Keep tests and normal formatting", text)


if __name__ == "__main__":
    unittest.main()
