"""A product file outside a recovery helper's owner may not from-import it, however it names it,
nor import its owner under a name the boundary rules do not count by, nor reach it through the
owner past the boundary maxima: the real import check, tests/every_file.py, and the real boundary
rules, tests/test_boundaries.py, reading a small temporary checkout."""

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from every_file import import_errors
import test_boundaries as boundaries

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
# Lines reaching a helper through its owner, in calls, callbacks and values, including names Python
# normalizes and a script in another encoding.
QUALIFIED = {
    "agentkit/pool.py": "from . import job as jobs, watch, worktrees\n"
                        "pool.submit(jobs.job_start_task, cfg)\n"
                        "done = watch.wait_mark\n"
                        "jobs.save_job(job_dir, jobs.read_job(job_dir)) or watch.wait_over(run)\n"
                        "cleanup = (worktrees\n"
                        "           .preserve_checkout)\n"
                        "jobs.spawn_job_bg(job_dir) or jobs.run_job_loop(cfg, job_dir, job)\n",
    "agentkit/menu.py": "import agentkit.job, agentkit.w\u00aatch\n"
                        "from . import watch as _w\u00aatch\n"
                        "ready = _w\u00aatch.wait_over(run_dir)\n"
                        "marks = [agentkit.w\u00aatch.wait_mark]\n"
                        "result = (agentkit.job\n"
                        "          .cmd_job_resume(argv))\n"
                        "late = _watch.w\u00aait_over\n",
    "agentkit/watch.py": "watch.wait_mark(run_dir)\njobs.spawn_job_bg(job_dir, relaunch=job)\n",
    "bin/acme": "#!/usr/bin/env python3\n# coding: utf-7\nfrom agentkit import job\n"
                "job.run_job_lo+AG8-p(cfg, job_dir, run)\n",
    # Git greps this one's index and skips the next one as binary.
    "tools/acme_sweep.py": "from agentkit import worktrees\nworktrees.preserve_checkout(run_dir)\n",
    "agentkit/acme.py": "worktrees.run_repo_cleanup(repo, run_dir)\n",
    ".gitattributes": "agentkit/acme.py -diff\n",
    # Controls: owners, other receivers, readers, words that only look like one, and a test.
    "agentkit/job.py": "jobs.save_job(job_dir, job)\njob.spawn_job_bg(job_dir)\n",
    "agentkit/worktrees.py": "worktrees.run_repo_cleanup(repo, run_dir)\n",
    "agentkit/export.py": "from agentkit import w\u00aatch\nw\u00aatch.wait_mark\n"
                          "exporter.save_job(job)\nself.jobs.save_job(job)\njobs.read_job(job_dir)\n"
                          "# jobs.save_job(job_dir, job)\nNOTE = 'watch.wait_mark'\n",
    "tests/test_acme.py": "jobs.save_job(job_dir, job)\n",
}
REFERENCES = {
    "job recovery helpers": ["agentkit/menu.py:6", "agentkit/pool.py:2", "agentkit/pool.py:4",
                             "agentkit/pool.py:7", "agentkit/watch.py:2", "bin/acme:4"],
    "watch recovery helpers": ["agentkit/export.py:2", "agentkit/menu.py:3", "agentkit/menu.py:4",
                               "agentkit/menu.py:7", "agentkit/pool.py:3", "agentkit/pool.py:4"],
    "worktree recovery helpers": ["agentkit/acme.py:1", "agentkit/pool.py:6",
                                  "tools/acme_sweep.py:3"],
}


def write(root, tree):
    for name, text in tree.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def counts():
    count = boundaries.counter(boundaries.RULES)
    return {rule["name"]: count(rule) for rule in boundaries.RULES}


def track(root, skipped):
    """Everything under `root` added to a new repository, whose Git reads `skipped` from its
    index, whatever the disk holds."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    for args in (["init", "-q"], ["add", "."], ["update-index", "--skip-worktree", skipped]):
        subprocess.run(["git", *args], cwd=root, env=env, check=True)


class Recovery(unittest.TestCase):
    def test_each_line_importing_a_helper_outside_its_owner_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, TREE)
            self.assertEqual(import_errors(root), FOUND)
            # The check reads the files on disk, whatever Git's index says of them.
            track(root, "agentkit/panel.py")
            self.assertEqual(import_errors(root), FOUND)
            (root / "agentkit/panel.py").write_text("pass\n")
            self.assertEqual(import_errors(root), FOUND[:1] + FOUND[2:])

    def test_only_names_the_rules_count_even_through_another_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, {
                "agentkit/pool.py": "from . import job as scheduler, watch as _watch, "
                                    "worktrees as checkouts\n"
                                    "import agentkit.watch as watcher, agentkit.job as jobs, "
                                    "agentkit as ak\n",
                "agentkit/run.py": "from . import job as jobs, watch, worktrees\n",
                "agentkit/lease.py": "def watch(): pass\ndef read():\n    from . import watch\n",
                "agentkit/view/__init__.py": "from ..run import watch as _watch\n",
                "tools/acme.py": "import agentkit as agentkit\n"
                                 "from agentkit.lease import watch as observe\n"
                                 "from agentkit.run import watch as _watch, jobs as job\n"
                                 "from agentkit.run import watch as watcher, jobs as scheduler, "
                                 "worktrees as checkouts\n"
                                 "from agentkit.view import _watch as observe\n",
            })
            self.assertCountEqual(import_errors(root), [
                f"{what}, a name no boundary counts its helpers by" for what in (
                    "agentkit/pool.py:1: calls agentkit.job scheduler",
                    "agentkit/pool.py:1: calls agentkit.worktrees checkouts",
                    "agentkit/pool.py:2: calls agentkit.watch watcher",
                    "agentkit/pool.py:2: calls agentkit ak",
                    "tools/acme.py:4: calls agentkit.run.watch watcher",
                    "tools/acme.py:4: calls agentkit.run.jobs scheduler",
                    "tools/acme.py:4: calls agentkit.run.worktrees checkouts",
                    "tools/acme.py:5: calls agentkit.view._watch observe")])

    def test_recovery_modules_passed_on_by_tools(self):
        common = "from agentkit import watch, job as jobs, worktrees\n"
        modules = ("tools.acme_common", "tools.api", "tools.lazy", "tools.exports")
        aliases = {"watch": "watcher", "jobs": "scheduler", "worktrees": "checkouts"}
        names = ", ".join(f"{name} as {alias}" for name, alias in aliases.items())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, {
                "tools/acme_common.py": common,
                "tools/api.py": "from .acme_common import *\n",
                "tools/lazy.py": f"def load():\n    global watch, jobs, worktrees\n    {common}load()\n",
                "tools/exports.py": "import agentkit.watch, agentkit.job, agentkit.worktrees\n"
                                    "watch = agentkit.watch\njobs = agentkit.job\n"
                                    "worktrees = agentkit.worktrees\n",
                "tools/acme.py": "".join(f"from {module} import {names}\n"
                                         for module in ("acme_common", *modules[1:])),
                "agentkit/__init__.py": "",
            })
            self.assertCountEqual(import_errors(root), [
                f"tools/acme.py:{line}: calls {module}.{name} {alias}, "
                "a name no boundary counts its helpers by"
                for line, module in enumerate(modules, 1) for name, alias in aliases.items()])

    def test_importers_see_the_exported_function(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, {
                "agentkit/__init__.py": "",
                "tools/report.py": 'def job(name): return {"name": name}\n'
                                   'if __name__ == "__main__":\n    from agentkit import job\n',
                "tools/read.py": "from agentkit import job\njob = job.read_job\n",
                "tools/acme.py": "from tools.report import job as build\n"
                                 "from tools.read import job as read\n",
            })
            self.assertEqual(import_errors(root), [])

    def test_qualified_references(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, QUALIFIED)
            track(root, "tools/acme_sweep.py")
            self.assertEqual(import_errors(root), [])
            with patch.object(boundaries, "REPO", root):
                found = [counts()]
                # The rules read the disk's line 3, where Git still greps the index's line 2.
                write(root, {"tools/acme_sweep.py": "from agentkit import worktrees\npass\n"
                                                    "worktrees.run_repo_cleanup(repo, run_dir)\n"})
                found.append(counts())
        edited = dict.fromkeys(found[1], []) | REFERENCES
        sweep = "worktree recovery helpers"
        self.assertEqual(found, [edited | {sweep: edited[sweep][:-1] + ["tools/acme_sweep.py:2"]},
                                 edited])

    def finds(self, rule, lines, others):
        """In a module outside its home, `rule` counts each of `lines`, a wrapped one as one, and
        none of `others`."""
        with tempfile.TemporaryDirectory() as tmp, patch.object(boundaries, "REPO", Path(tmp)):
            write(Path(tmp), {"agentkit/acme.py": "\n".join((*lines, *others)), "skipped": ""})
            track(tmp, "skipped")
            self.assertEqual([line.split(":", 2)[2] for line in counts()[rule]],
                             [re.sub(r"\n\s*", " ", line) for line in lines])

    def test_kept_checkout(self):
        self.finds("kept checkout", (
            "state.update(checkout_kept=False)", 'if state.pop("checkout_kept", None): pass'), (
            """log(f"{label.replace('cleanup.log', 'log')}: checkout kept")""",))

    def test_job_receipt_write(self):
        self.finds("job receipt path", (
            "staged.replace(jobs.receipt_path(job_dir))", "path = receipt_path(job_dir)",
            'with open(str(jobs.receipt_path(job_dir)), "w") as fh:'), (
            "receipt_path = Path(raw)", "jobs.read_job(job_dir)"))

    def test_wait_completion(self):
        self.finds("how a wait ended", (
            "wait['told'] = now", 'seat["wait"].update(over=reason)', "ended = dict(wait, told=now)",
            "watch.seat_write(name, wait=ended)", 'watch._seat_put(name, data, {"wait": ended})',
            "watch.seat_write(name, stopped_at=None,\n                 wait=ended)",
            "ended = dict(\n    wait,\n    told=now)"), (
            "watch.seat_write(name, usage_wait=wait_until)", "wait = None", "seen['told'] = now",
            "with lock(name, wait=False): over = wait()"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
