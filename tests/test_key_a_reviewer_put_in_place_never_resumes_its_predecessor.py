"""A reviewer put in place mid-review never resumes its predecessor's conversation.

Each of the three picks inside `roundloop._review` -- the self-review pick, the lab pick and
`fall_back` -- saves the handover (`review_pending["handed"] = True`) alongside the new reviewer
and cleared `review_session`.  A run interrupted after that save and before the new reviewer's
first turn exists restarts in `reviewer-<model>` instead of its predecessor's directory, calling
the new reviewer fresh with no session, and the review passes.  A later interruption once the new
reviewer's own turn has started still resumes its own conversation.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, on a
project from gitrig.py, with scripted harnesses from fakeadapter.py.
"""

from contextlib import contextmanager
import json
import os
import shutil
import signal
import sys
import threading
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home, _strays
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig
from test_key_writer_reviews_only_without_room import OFFLINE, WEEK, meter, record

DAY = 86400
# Three-provider layout: alpha and seat share one lab (claude / prov-a); beta is on codex (prov-b);
# gamma is on muse (prov-c).  None is named in --review.
MODELS = {
    "alpha": {"harness": "claude", "model": "alpha", "provider": "prov-a"},
    "seat": {"harness": "claude", "model": "seat", "provider": "prov-a"},
    "beta": {"harness": "codex", "model": "beta", "provider": "prov-b"},
    "gamma": {"harness": "muse", "model": "gamma", "provider": "prov-c"},
}
# Deterministic draw ordering gamma before beta for the usage-fallback case.
FALLBACK_DRAW = "44"


def _kill_strays(home):
    while strays := _strays(home.root, home.tmux_dir):
        for pid in strays:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


@contextmanager
def _interrupted(home, *args, env=None):
    """`ak` with `args` in a thread, everything it runs killed when the block ends."""
    run = threading.Thread(target=home.ak, args=args, kwargs={"env": env, "timeout": 180})
    run.start()
    try:
        yield run
    finally:
        _kill_strays(home)
        run.join(timeout=30)


def _until_marked(run, marker):
    """Wait for `marker` from the `home.ak` thread `run`, whose own timeout is the only deadline: a
    second clock on part of the same run fails on a busy host."""
    while run.is_alive() and not marker.exists():
        run.join(timeout=0.1)
    assert marker.exists(), f"the run ended without {marker.name!r}"


def _refill(home, fake, provider):
    """Move `provider`'s cached meter past its reset so the next probe reads a fresh window."""
    now = time.time()
    fake.answer("usage", json.dumps({"meters": [meter(0, now + WEEK)], "error": None}))
    snapshot = home.path / ".agentkit/state/usage.json"
    blob = json.loads(snapshot.read_text())
    for held in blob["providers"][provider]["meters"]:
        held["resets_at"] = now - 1
    snapshot.write_text(json.dumps(blob))
    home.write(f".agentkit/state/{provider}-probe.lock", "0")


def _stage(case, reviewers, *, beta_used=10, files=None, **turns):
    home = Home()
    case.addCleanup(home.close)
    home.env.update(OFFLINE)
    rig = Rig(home, "widgets", **({"files": files} if files else {}))
    akconfig.write(home, MODELS, workers=["alpha"], reviewers=reviewers)
    fakes = fakeadapter.install(home, **turns)
    now = time.time()
    for harness, used in (("claude", 10), ("codex", beta_used), ("muse", 10)):
        if harness in fakes:
            fakes[harness].answer("usage", json.dumps({
                "meters": [meter(used, now + DAY)], "error": None}))
    return home, rig, fakes


class ReviewerPutInPlaceMidReview(unittest.TestCase):
    def _run_re_review_handover(self, predecessor):
        """Self-review (`alpha`) or same-lab (`seat`) pick on a landing fix's re-review."""
        suite = "test ! -f bad.txt"
        work = {**fakeadapter.WORK, "write": {"retry.txt": "hello\n", "bad.txt": "stale\n"}}
        home, rig, fakes = _stage(
            self, [predecessor, "beta"], beta_used=100,
            files={"AGENTS.md": f"---\nhealth: none\ntests: {suite}\n---\n# widgets\n"},
            claude=[work, "pass"], codex="pass")
        GitHub(home).grant(rig.slug, "WRITE")
        fixing = fakes["claude"].dir / "fixing"
        go = fakes["claude"].dir / "go"
        picked = fakes["codex"].dir / "picked"
        fix = {"sh": f"touch {fixing}; until [ -f {go} ]; do sleep 0.05; done; git rm -q bad.txt",
               "commit": "remove bad.txt", "final": "## Summary\nremoved bad.txt",
               "hand_in": [["done"]]}
        fakes["claude"].behave(work, "pass", fix)
        fakes["codex"].behave({"sh": f"touch {picked}; sleep 60"})
        task = taskfile.write(home, rig.path)
        with _interrupted(home, "run", str(task)) as proc:
            _until_marked(proc, fixing)
            run_dir = taskfile.only_run(home)
            # Close the earlier review as a harness that handed in `done` with no final text does.
            (run_dir / "round-1/reviewer/final.md").unlink()
            _refill(home, fakes["codex"], "prov-b")
            go.touch()
            _until_marked(proc, picked)

        # Simulate interruption right after lp.save() and before beta's first turn folder exists.
        shutil.rmtree(run_dir / "round-1/reviewer-beta")
        state = record(run_dir)
        self.assertEqual((state["reviewer"], state["review_session"]), ("beta", None))
        self.assertTrue(state["review_pending"].get("handed"))
        fakes["codex"].behave("pass")
        done = home.ak("run", "resume", run_dir.name, timeout=180)
        self.assertEqual(done.code, 0, done.out + done.err)
        codex_runs = fakes["codex"].runs()
        self.assertEqual(len(codex_runs), 1, codex_runs)
        self.assertEqual((codex_runs[0]["role"], codex_runs[0]["argv"][5:]), ("reviewer", []))
        after = record(run_dir)
        self.assertEqual((after["state"], after["verdict"], after["reviewer"]),
                         ("pass", "PASS", "beta"))

    def test_self_review_pick_restart_calls_new_reviewer_fresh(self):
        self._run_re_review_handover("alpha")

    def test_same_lab_pick_restart_calls_new_reviewer_fresh(self):
        self._run_re_review_handover("seat")

    def test_usage_fallback_restart_calls_new_reviewer_fresh_and_resumes_own_turn(self):
        home, rig, fakes = _stage(
            self, ["gamma", "beta"], claude="work", muse="dead", codex="pass")
        picked = fakes["codex"].dir / "picked"
        fakes["codex"].behave({"sh": f"touch {picked}; sleep 60"})
        task = taskfile.write(home, rig.path)
        # Ensure gamma is drawn ahead of beta so gamma reviews first and falls back to beta.
        env = {"AK_PICK_DRAW": FALLBACK_DRAW}
        with _interrupted(home, "run", str(task), "--no-merge", env=env) as proc:
            _until_marked(proc, picked)
        run_dir = taskfile.only_run(home)
        self.assertEqual([r["role"] for r in fakes["muse"].runs()], ["reviewer"])

        # First interruption: right after fall_back saved beta, before reviewer-beta exists.
        shutil.rmtree(run_dir / "round-1/reviewer-beta")
        state = record(run_dir)
        self.assertEqual((state["reviewer"], state["review_session"]), ("beta", None))
        self.assertTrue(state["review_pending"].get("handed"))

        # Second interruption: once beta starts its own turn, a restart resumes beta's own session.
        # No explicit session is scripted: fakeadapter writes the resumed session when given one,
        # else mints sid-codex-<n>, so sid-codex-2 proves beta started with no session.
        picked2 = fakes["codex"].dir / "picked2"
        fakes["codex"].behave({"sh": f"touch {picked2}; sleep 60"})
        with _interrupted(home, "run", "resume", run_dir.name, env=env) as proc:
            _until_marked(proc, picked2)
        beta_sid = (run_dir / "round-1/reviewer-beta/session_id").read_text().strip()
        self.assertEqual(beta_sid, "sid-codex-2")

        fakes["codex"].behave("pass")
        done = home.ak("run", "resume", run_dir.name, env=env, timeout=180)
        self.assertEqual(done.code, 0, done.out + done.err)
        codex_runs = fakes["codex"].runs()
        self.assertEqual(len(codex_runs), 1, codex_runs)
        self.assertEqual((codex_runs[0]["role"], codex_runs[0]["argv"][5:]),
                         ("reviewer", [beta_sid]))
        after = record(run_dir)
        self.assertEqual((after["state"], after["verdict"], after["reviewer"]),
                         ("pass", "PASS", "beta"))


if __name__ == "__main__":
    unittest.main()
