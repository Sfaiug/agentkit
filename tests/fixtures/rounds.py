"""Offline runs with a scripted model behind the worker's real prompt and hand-in files."""

from contextlib import nullcontext
import os
from pathlib import Path
import time
from unittest.mock import patch

from agentkit import box, config, gate, gitcall, machine_turn, notify, run, stop, worker
from fixtures.hand_in import write
from fixtures.sandbox import Sandbox


def meter(adapter):
    adapter.write_text("""#!/bin/sh
case "$1" in
    usage)
        used=0
        test ! -f "$HOME/meters-full" || used=100
        printf '{"meters":[{"name":"weekly","used":%s}]}\\n' "$used";;
    reset-status) echo '{"available":0}';;
    auth) echo fixture;;
    run) exec "$0.py" "$@";;
    *) exit 2;;
esac
""")
    adapter.chmod(0o755)


def fixture_workers(stack):
    # The fixture has neither host services to copy into each private /run nor logins to probe.
    stack.enter_context(patch.object(box, "_copy_run", lambda *_args: None))
    stack.enter_context(patch.object(worker, "auth_ok", return_value=(True, "fixture")))


def local_adapters(case, adapters, turn):
    # Keep the local worker's launch and session recovery. Only the fake adapter runs here.
    command, limited = box.command, worker.limited

    def local(cmd, env, out_dir=None, *, cwd=None, **kw):
        if cmd[0] in adapters:
            case.assertEqual((cmd[1], cmd[4], cmd[6]), ("run", str(cwd), str(out_dir)))
            return nullcontext((cmd, env, {}))
        return command(cmd, env, out_dir, cwd=cwd, **kw)

    def launch(cmd, limit, **kw):
        if cmd[0] in adapters:
            code, session = turn(cmd, kw["env"])
            (Path(cmd[6]) / "session_id").write_text(session)
            return code, "", False
        return limited(cmd, limit, **kw)

    case.stack.enter_context(patch.object(machine_turn, "call", return_value=None))
    case.stack.enter_context(patch.object(box, "command", local))
    case.stack.enter_context(patch.object(worker, "limited", launch))


class ScriptedRuns(Sandbox):
    def setUp(self, **kwargs):
        now = time.time
        super().setUp(**kwargs)
        enter = self.stack.enter_context
        enter(patch.object(time, "time", now))  # run deadlines need a moving clock
        tools = self.root / "bin"
        tools.mkdir()
        enter(patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            # A scratch run has no repository: without this, Git climbs to ak's own checkout and
            # every gate lists all of it, work that grows with whatever else runs there.
            "GIT_CEILING_DIRECTORIES": str(self.root.parent),
            "PATH": f"{tools}:{os.environ['PATH']}",
            "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "", "AK_RUN_ROLE": "",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "", config.ACCOUNT_ENV: "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AK_PICK_DRAW": "",
            "AGENTKIT_DISCORD_WEBHOOK": "off", "TMUX": "",
            "PYTHONDONTWRITEBYTECODE": "1", config.ADAPTER_DIR_ENV: str(tools)}))
        for tool in ("tmux", "gh", "claude", "codex", "muse"):
            (tools / tool).symlink_to("/bin/false")
        enter(patch.object(gitcall, "gh", side_effect=AssertionError("GitHub call")))
        enter(patch.object(notify, "post", side_effect=AssertionError("Discord")))
        enter(patch.object(worker, "marked_pids", return_value=[]))
        enter(patch.object(worker, "kill_marked", return_value=True))
        enter(patch.object(stop, "marker_pids", return_value=[]))
        enter(patch.object(run.orch, "stop_scope"))
        enter(patch.object(gate, "SLOT_POLL", .01))
        self.models = {entry["model"]: name for name, entry in self.cfg["models"].items()}
        workers = self.cfg["defaults"]["workers"]
        self.executor = workers[0]
        self.reviewer = next(name for name in workers if config.model(self.cfg, name)["provider"] !=
                             config.model(self.cfg, self.executor)["provider"])
        # The picker still reads and caches the meters through the adapter.
        adapters = {str(tools / (entry["harness"] + ".sh")) for entry in self.cfg["models"].values()}
        for adapter in adapters:
            meter(Path(adapter))
        fixture_workers(self.stack)
        boxed = worker.boxed

        def check(cmd, limit, *, cwd, **kw):
            # The scratch task only reads its own deliverable. Proofs still run in a box.
            if cmd == ["bash", "-c", "test -f deliverable"] and not kw.get("first"):
                return int(not (Path(cwd) / "deliverable").is_file()), "", False
            return boxed(cmd, limit, cwd=cwd, **kw)

        enter(patch.object(worker, "boxed", check))
        self.turns = []
        self.responses = {}
        local_adapters(self, adapters, self.turn)

    def calls(self, role=None):
        return [row for row in self.turns if role is None or row["role"] == role]

    def reviews(self, *answers):
        self.responses["reviewer"] = list(answers)

    def answers(self, name, role, prompt):
        return role, self.responses.get(role)

    def role(self, prompt):
        return "reviewer" if prompt.startswith("You are the reviewer") else "executor"

    def turn(self, cmd, env):
        cwd, out = Path(cmd[4]), Path(cmd[6])
        prompt = Path(cmd[5]).read_text()
        role = self.role(prompt)
        name = self.models[cmd[2]]
        self.turns.append({"model": name, "role": role, "prompt": prompt, "session": cmd[7:],
                           "out": str(out), "workspace": str(cwd)})
        key, rows = self.answers(name, role, prompt)
        if not rows:
            rows = ["VERDICT: PASS\n## Findings\n- none" if role == "reviewer" else "## Summary\nFixture work."]
        row = rows.pop(0) if len(rows) > 1 else rows[0]
        if isinstance(row, str):
            row = {"text": row}
        code = row.get("code", 0)
        if role != "reviewer" and not code:
            self.execute(cwd / "deliverable")
        (out / "final.md").write_text(row.get("text", row.get("final", "")))
        (out / "stderr.log").write_text(row.get("stderr", "diagnostic for " + name))
        (out / "events.jsonl").write_text(row.get("events", ""))
        write(out, env)
        return code, row.get("session", "session-" + key)

    def execute(self, deliverable):
        deliverable.write_text("fixture work\n")
