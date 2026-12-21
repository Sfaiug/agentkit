"""A product file outside a recovery helper's owner may not from-import it, however it names it:
the real import check, tests/every_file.py, reading a small temporary checkout."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from every_file import import_errors

TREE = {
    "tools/acme_sweep.py": "from agentkit.watch import wait_over; "
                           "from agentkit.worktrees import run_repo_cleanup as sweep\n",
    "agentkit/job": "#!/usr/bin/env python3\n"
                    "from agentkit.job import save_job; from agentkit.job import spawn_job_bg\n",
    "agentkit/panel.py": "import os\nfrom .watch import wait_mark\nwait_mark = os.getpid\n",
    "agentkit/view/rows.py": "from ..job import (\n    load_job,\n    save_job,\n"
                             "    run_job_loop as loop, spawn_job_bg,\n)\n",
    # Controls: a sibling job module, the owner itself, readers going through the owner, words
    # that only look like an import, and a test.
    "agentkit/view/job.py": "def save_job():\n    pass\n",
    "agentkit/view/sibling.py": "from .job import save_job\n",
    "agentkit/job.py": "from .job import cmd_job_resume\n",
    "agentkit/reader.py": "from . import job, watch\nfrom .job import load_job\n"
                          "# from .watch import wait_mark\nNOTE = 'from ..job import save_job'\n"
                          "job.save_job(watch.wait_over)\n",
    "tests/test_acme.py": "from agentkit.watch import wait_mark\n",
}
FOUND = [f"{where}: from-imports a recovery helper owned by {owners}" for where, owners in (
    ("agentkit/job:2", "agentkit.job"),
    ("agentkit/panel.py:2", "agentkit.watch"),
    ("agentkit/view/rows.py:3", "agentkit.job"),
    ("agentkit/view/rows.py:4", "agentkit.job"),
    ("tools/acme_sweep.py:1", "agentkit.watch and agentkit.worktrees"),
)]


class Recovery(unittest.TestCase):
    def test_each_line_importing_a_helper_outside_its_owner_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, text in TREE.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text)
            self.assertEqual(import_errors(root), FOUND)
            # The check reads the files on disk, whatever Git's index says of them.
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            for args in (["init", "-q"], ["add", "."],
                         ["update-index", "--skip-worktree", "agentkit/panel.py"]):
                subprocess.run(["git", *args], cwd=root, env=env, check=True)
            self.assertEqual(import_errors(root), FOUND)
            (root / "agentkit/panel.py").write_text("pass\n")
            self.assertEqual(import_errors(root), FOUND[:1] + FOUND[2:])


if __name__ == "__main__":
    unittest.main(verbosity=2)
