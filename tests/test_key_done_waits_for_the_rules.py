"""Done refuses the workspace's scope and rule failures, then takes a fix in the same turn."""

import json
from pathlib import Path
import shlex
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import AK, Home
from fixtures.gitrig import Rig

WORK = """\
import json, os, subprocess
from pathlib import Path
out = Path(os.environ['AK_HAND_IN']).parent
def git(*args):
    return subprocess.check_output(['git', *args], text=True)
before = Path(os.environ['AK_HAND_IN']).read_bytes()
head, index = git('rev-parse', 'HEAD'), git('ls-files', '--stage')
attempts = []
for n in range(2):
    result = subprocess.run([AK, 'hand-in', 'done'], capture_output=True, text=True)
    attempts.append([result.returncode, result.stdout + result.stderr])
    if n == 0:
        unchanged = before == Path(os.environ['AK_HAND_IN']).read_bytes()
        exec(REPAIR)
(out / 'attempts.json').write_text(json.dumps({
    'attempts': attempts, 'unchanged': unchanged,
    'head': head == git('rev-parse', 'HEAD'), 'index': index == git('ls-files', '--stage'),
    'dirty': git('status', '--porcelain')}))
"""


class DoneWaitsForTheRules(unittest.TestCase):
    def run_turn(self, write, repair, refusal, front=None, *, committed=False, fixer=False):
        home = Home()
        self.addCleanup(home.close)
        rig = Rig(home, "widgets", files={"docs/guide.md": "Acme.\n"})
        akconfig.write(home, ["opus", "astra"])
        script = f"AK = {AK!r}\nREPAIR = {repair!r}\n" + WORK
        command = ("git add -A && git commit -qm work && " if committed else "")
        worker = {"write": write, "sh": command + "python3 -c " + shlex.quote(script),
                  "final": "## Summary\nFixed the work."}
        fakes = fakeadapter.install(home, claude=["work", worker] if fixer else worker,
                                   codex=["fail", "pass"] if fixer else "pass")
        task = taskfile.write(home, rig.path, front=front, done_when=("test -f .keep",))
        done = home.ak("run", str(task), "--no-merge", timeout=300)
        run_dir = taskfile.only_run(home)
        turn = Path(fakes["claude"].runs()[-1]["argv"][4])
        evidence = json.loads((turn / "attempts.json").read_text())
        self.assertEqual([item[0] for item in evidence["attempts"]], [2, 0], evidence)
        self.assertIn(refusal, evidence["attempts"][0][1])
        for name in ("unchanged", "head", "index"):
            self.assertTrue(evidence[name], evidence)
        self.assertTrue(evidence["dirty"], evidence)
        rows = [json.loads(line) for line in (turn / "hand-in.jsonl").read_text().splitlines()]
        self.assertEqual(rows[1:], [{"kind": "done"}])
        self.assertEqual(rows[0]["checks"]["base"], rig.head())
        self.assertEqual(rows[0]["checks"]["upstream"], "origin/main")
        self.assertEqual(rows[0]["checks"]["files"], [front["files"]] if front else [])
        self.assertFalse(rows[0]["checks"]["scratch"])
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual([call["role"] for call in fakes["claude"].runs()],
                         ["executor", "fixer"] if fixer else ["executor"])
        state = json.loads((run_dir / "run.json").read_text())
        self.assertEqual(state["state"], "pass")
        self.assertEqual(state["round_summaries"][0]["done_when"], True)

    def test_committed_work_is_judged_against_the_runs_base(self):
        self.run_turn({"docs/guide.md": "Acme guide.\n"},
            "Path('docs/guide.md').write_text('')",
            "docs/guide.md grows from 1 to 2 words;", committed=True)

    def test_a_fixer_is_held_to_the_same_rules(self):
        self.run_turn({"docs/guide.md": "Acme guide.\n"},
            "Path('retry.txt').unlink(); Path('docs/guide.md').write_text('')",
            "docs/guide.md grows from 1 to 2 words;", fixer=True)

    def test_a_path_outside_files_is_refused_until_removed(self):
        self.run_turn({"outside.txt": "outside\n"},
            "Path('outside.txt').unlink(); Path('docs/new.txt').write_text('inside\\n')",
            "outside files: outside.txt", {"files": "docs/"})

    def test_prose_growth_is_refused_with_the_rules_own_sentence(self):
        self.run_turn({"docs/guide.md": "Acme guide.\n"},
            "Path('docs/guide.md').write_text('')",
            "docs/guide.md grows from 1 to 2 words; prose outside the project's `content:` "
            "only shrinks. Move what this adds into a test, a check or a comment at the code "
            "it is about; words that are the product itself need the base's `content:` to "
            "name them first.")

    def workspace_done(self, home, rig, base, files=(), **extra):
        turn = home.root / "hand-in.jsonl"
        checks = {"base": base, "files": files, "scratch": False, "commands": [], **extra}
        turn.write_text(json.dumps({"kind": "turn", "workspace": str(rig.path),
                                   "role": "executor", "checks": checks}) + "\n")
        before = rig.git("rev-parse", "HEAD"), rig.git("ls-files", "--stage")
        result = home.ak("hand-in", "done", cwd=rig.path, env={"AK_HAND_IN": str(turn)})
        self.assertEqual((rig.git("rev-parse", "HEAD"), rig.git("ls-files", "--stage")), before)
        return result

    def test_integrated_target_changes_are_not_the_workers_change(self):
        for integration, target in (("rebase", "main"), ("merge", "main"), ("rebase", "release")):
            with self.subTest(integration=integration, target=target), Home() as home:
                rig = Rig(home, files={"docs/change.txt": "before\n"})
                base = rig.head()
                rig.branch("fix-api", {"docs/change.txt": "after\n"}, push=False)
                rig.git("checkout", "-q", "-B", target)
                rig.commit({"notes.md": "upstream prose\n"})
                rig.git("checkout", "-q", "fix-api")
                rig.git(integration, "-q", f"origin/{target}")
                targets = [{"upstream": f"origin/{target}"}]
                if target == "main":
                    targets.append({})
                for extra in targets:
                    result = self.workspace_done(home, rig, base, ["docs/"], **extra)
                    self.assertEqual(result.code, 0, result.out + result.err)

    def test_attribute_filters_match_the_index_and_workspace_after_the_turn(self):
        for mode in ("committed", "staged", "generated"):
            with self.subTest(mode=mode), Home() as home:
                files = {"AGENTS.md": "Acme.\n"}
                if mode != "staged":
                    files[".gitattributes"] = "AGENTS.md filter=old\n" if mode == "committed" else "# Base\n"
                rig = Rig(home, files=files)
                base = rig.head()
                attrs = rig.path / ".gitattributes"
                attrs.write_text("AGENTS.md filter=old\n")
                artifacts = [".gitattributes"] if mode == "generated" else []
                if mode == "staged":
                    rig.git("add", ".gitattributes")
                    attrs.unlink()
                (rig.path / "AGENTS.md").write_text("Acme rules.\n")
                refused = self.workspace_done(home, rig, base, artifacts=artifacts)
                self.assertEqual(refused.code, 2, refused.out + refused.err)
                self.assertIn("AGENTS.md must not go through a Git filter", refused.err)
                rig.git("reset", "-q", "HEAD", "--", ".gitattributes")
                attrs.unlink(missing_ok=True)
                result = self.workspace_done(home, rig, base, artifacts=artifacts)
                self.assertEqual(result.code, 0, result.out + result.err)


if __name__ == "__main__":
    unittest.main()
