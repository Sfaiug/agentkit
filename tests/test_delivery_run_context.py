"""The done checker sees each attempt's own record, even after its checkout changes."""

import json
import os
import shlex
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akseat import Seat
from fixtures.gitrig import Rig
from fixtures.hookdrive import conversation


class DeliveryRunContext(unittest.TestCase):
    def test_recorded_projects_and_revisions_reach_the_checker(self):
        with Home() as home:
            akconfig.write(home, ["opus"], extra='[done_check]\nmodel = "opus"')
            seat = Seat(home, alive=False)
            home.write(conversation(home, seat), json.dumps(
                {"type": "user", "timestamp": "2026-11-05T10:00:00Z",
                 "message": {"role": "user", "content": "Send and archive weekly reports."}}) + "\n")
            fake = fakeadapter.install(home, claude="pass")["claude"]
            fake.behave({**fakeadapter.PASS,
                         "sh": f'cp -r "$1" plan.md runs {shlex.quote(str(fake.dir))}'})

            reports = Rig(home, "reports")
            root = reports.head()
            sent = reports.commit({"weekly": ""}, "Send reports")
            archived = reports.commit({"archive": ""}, "Archive reports")
            project = str(reports.path)
            when = "written 2026-11-05 10:01"
            plan = (f"- [x] Send · check: `test -f weekly` · ~/code/reports#{root[:12]} · "
                    f"{when} on {root[:12]} · done {sent[:12]} Send reports\n"
                    f"- [x] Archive · check: `test -f archive` · ~/code/reports#{root[:12]} · "
                    f"{when} on {root[:12]} · done {archived[:12]} Archive reports\n")
            home.write(f".agentkit/state/plan-{seat.name}.md", plan)
            other = Rig(home, r"reports-caf\udce9", files={"invoice": ""})
            revision = other.head()
            linked = home.path / ".agentkit/wt/reports"
            other.git("worktree", "add", "-q", "--detach", str(linked))

            def run(name, **fields):
                home.write(f".agentkit/runs/{name}/run.json",
                           {"run_id": name, "title": name, "launched_session": seat.name,
                            "state": "pass", "merged": True, **fields})

            run("send", project=project, repo=str(linked), plan_line=f"Send · {when}",
                merge_sha=sent, merge_commit=root, merge_commit_sha=archived)
            run("archive", project=project, plan_line=f"Archive · {when}",
                merge_sha=" ", merge_commit=f" {archived} ", merge_commit_sha=root)
            run("linked", project=None, repo=str(linked), merge_commit=42, merge_commit_sha=revision)
            run("missing", pr="https://github.com/acme/reports/pull/7")
            run("retry", repo=project, plan_line=f"Send · {when}", state="fail", merged=False,
                base_sha=sent)
            old = reports.path.rename(reports.path.with_name(os.fsdecode(b"reports-caf\xe9")))
            reports.path.symlink_to(other.path)
            for key in ("project", "repo"):
                run(f"old-{key}", **{key: str(old)}, merge_sha=archived)
                run(f"literal-{key}", **{key: str(other.path)}, merge_sha=revision)

            done = home.ak("orch", "check", seat.name)
            self.assertEqual(done.code, 0, done.out + done.err)
            self.assertEqual(home.calls("gh"), [])
            self.assertEqual((fake.dir / "plan.md").read_text(), plan)

            def check(name, path, line, sha, *extra):
                lines = (fake.dir / f"runs/{name}.md").read_text().splitlines()
                for field in (f"project: {path}", f"plan_line: {line}", f"merge_sha: {sha}", *extra):
                    self.assertIn(field, lines)

            check("send", project, f"Send · {when}", sent)
            check("archive", project, f"Archive · {when}", archived)
            check("linked", linked, "unknown", revision)
            check("missing", "unknown", "unknown", "unknown")
            check("retry", project, f"Send · {when}", "unknown", "state: fail", "merged: no")
            for key in ("project", "repo"):
                check(f"old-{key}", json.dumps(str(old)), "unknown", archived)
                check(f"literal-{key}", json.dumps(str(other.path)), "unknown", revision)
            prompt = " ".join((fake.dir / "prompt.md").read_text().split())
            self.assertIn("Match `plan_line` to the outcome and `written` time", prompt)
            self.assertIn("Compare `merge_sha` with the possibly abbreviated `done` commit", prompt)
            self.assertIn("same commit of the same project", prompt)


if __name__ == "__main__":
    unittest.main()
