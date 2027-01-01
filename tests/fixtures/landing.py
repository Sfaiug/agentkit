"""Land one crafted run through its saved line, with no real launches or process cleanup."""

import secrets
import time
from unittest.mock import patch

from agentkit import config, gitcall, history, land, landing_history, record, run, watch
# Job tests install this fixture in place of the handoff itself.
from agentkit.run import join_line


def proven(repo, line, command):
    """Record a clean two-piece pass before the fixture clocks start."""
    if not (repo / ".git").exists():  # Only a commit says which project it is.
        gitcall.git(repo, "init")
        gitcall.git(repo, "-c", "user.name=acme", "-c", "user.email=", "commit", "--allow-empty", "-m", "start")
    # Each run keeps the project key it started with.
    split, head, tree = secrets.token_hex(12), "a" * 40, "b" * 40
    directory = config.RUNS / f"proven-{split}"
    repository = history.suite_repository(repo)
    with patch.object(time, "time", return_value=0.5):
        history.start_run(directory.name, repo=repo)
        with landing_history.check(directory, {"waiting_on": {"line": line}},
                                   {"head_sha": head, "tree_sha": tree}, "check", None,
                                   shadow=("c" * 40, tree, (command,))) as result:
            for k in (1, 2):
                with history.check((directory, None, "landing", head, split),
                                   f"AK_SHARD={k}/2 {command}", time.time()) as piece:
                    piece.update(exit=0, repository_id=repository)
            result.outcome, result.marks = "pass", [0]
            result.evidence = [], [], [[0], [0]]


def landing(lp, deliver=None, *, checked=lambda: None, consume=None):
    """Join, run one lander pass and consume its verdict; a changed target stays queued."""
    (lp.run_dir / "task.md").write_text(
        f"# {lp.state['title']}\n\n## Done when\n```bash\n" + "\n".join(lp.cmds) + "\n```\n")
    with patch.object(land, "start_line"), patch.object(watch, "launch_resume"):
        def act():
            if deliver is None:
                return run.merge(lp)
            upstream = lp.target if lp.target.startswith("origin/") else f"origin/{lp.target}"
            return join_line(lp, upstream, deliver)

        if not (lp.state.get("waiting_on") or {}).get("line"):
            act()
        else:
            lp.state["state"] = "waiting"
            lp.write()
        if (lp.state.get("state") != "waiting"
                or not (lp.state.get("waiting_on") or {}).get("line")):
            return False
        turn = config.RUNS / lp.state["waiting_on"]["line"]
        # Limit checker fakes to the pass: delivery may wait while a job builds its dependant.
        active = record.process_active
        with patch.object(record, "run_paths", return_value=[str(lp.run_dir)]), \
                patch.object(record, "process_active", side_effect=lambda state:
                             False if state.get("run_id") == lp.state.get("run_id") else active(state)):
            land.check_line(turn, lp.log)
        saved = record.read_state(lp.run_dir)
        lp.state.clear()
        lp.state.update(saved)
        checked()
        if not any(key in lp.state["waiting_on"] for key in ("land", "fix")):
            return False
        if consume:
            return consume(lp)
        lp.state["state"] = "running"
        lp.write()
        return act()


def fork_turn(lp, upstream, deliver):
    """The line handoff's stand-in for tests of the integration path retained for forks."""
    return run.land(lp, upstream,
                    lambda: (run.integrate(lp, upstream)
                             and ((lp.state.get("pr") and run.git(lp.wt, "rev-parse", "HEAD")
                                   == lp.state.get("delivery_sha"))
                                  or run.final_check(lp, upstream))), deliver)
