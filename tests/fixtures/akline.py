"""A landing line waiting for its lander, checked once by `ak run --lander`, black-box.

`Line` makes a project in a throwaway Home (tests/fixtures/akbin.py) with a bare origin
(tests/fixtures/gitrig.py) whose `tests:` line is a fake sharded suite, `suite.sh`: each test
`t/<name>` in the share `AK_SHARD` names, or those `AK_ONLY` lists, named as run (`AK_RAN`) and,
failing, as failed (`AK_FAILED`), one listed that the tree does not hold as not there
(`AK_NOT_THERE`), with the words after `suite.sh` given to every test, each run logged where a
boxed check may write, in the project's Git storage (`Line.runs`).  Each
member is a reviewed branch off main and a run directory (`run.json`, `task.md`) parked in the
line, in join order, numbered with the members of every line in its Home.  Host readings are
injected (`AK_HOST_READINGS`), and a woken member's resume refuses at once (a worker's worker's
run), so a verdict stays on its record to be read.  A `tests:` line the project starts with that
names `AK_SHARD` has passed here before (`Line.proven`), so its checks are an established split's;
`proven` records that for a project whose own `ak run` makes the line.

    from fixtures.akline import Line
    line = Line({"t/ok.sh": "true\\n"})
    line.member({"api.txt": "x\\n"})
    assert line.land().code == 0 and "land" in line.verdict(1)
    line.close()
"""

from contextlib import closing
import hashlib
import json
import os
import re
import sqlite3
import uuid

from fixtures.akbin import Home
from fixtures.gitrig import Rig
from test_key_history_db import ORIGINAL

READINGS = json.dumps({"cpus": 4, "load": 0, "free_mb": 16000})
SUITE = ': "$AK_SHARD"; sh suite.sh'
RUNNER = """share=${AK_SHARD:-1/1}; k=${share%/*}; n=${share#*/}
log="$(git rev-parse --git-common-dir)/suite.log"
if [ -n "${AK_ONLY:-}" ]; then echo "alone $*" >>"$log"; tests=$(cat "$AK_ONLY")
else echo "piece $share $*" >>"$log"; tests=; i=0
  for t in $(ls t); do [ $((i % n + 1)) = "$k" ] && tests="$tests $t"; i=$((i + 1)); done; fi
code=0
for t in $tests; do
  [ -f "t/$t" ] || { echo "$t" >>"${AK_NOT_THERE:-/dev/null}"; continue; }
  echo "$t" >>"${AK_RAN:-/dev/null}"
  sh "t/$t" "$@" || { echo "FAIL $t"; echo "$t" >>"${AK_FAILED:-/dev/null}"; code=1; }
done
exit $code
"""


def rules(suite):
    """An AGENTS.md declaring `suite` as the `tests:` line."""
    return f"---\ntests: {suite}\nhealth: none\n---\n# acme\n"


def declared(text):
    """The suite an AGENTS.md declares: the first `tests:` value in its closed front matter, or ""."""
    front = re.match(r"---\n(|.*?\n)---", text.replace("\r\n", "\n"), re.S)
    suite = front and re.search(r"^[ \t]*tests[ \t]*:[ \t]*(\S.*)", front[1], re.M)
    return suite[1].strip() if suite else ""


def started(home, *runs):
    """The rows the starts of `runs` left in the Home's history.db: a run with none keeps no checks."""
    with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS runs (%s, suite_repository_id TEXT)"
                   % ", ".join(map(" ".join, ORIGINAL)))
        db.executemany("INSERT INTO runs (run_id) VALUES (?)", [(run,) for run in runs])


def proven(rig, command, line=None):
    """Put on record, as an older ak left it, that the split `command` passed whole on `line`, by
    default the one ak lands the rig's `main` in, in two pieces, for the repository the clone's
    config names now."""
    line = line or ".merge-%s.lock" % hashlib.sha256(
        os.fsencode(rig.bare) + b"\norigin/main").hexdigest()
    tag = uuid.uuid4().hex[:24]
    run, head, tree = f"passed-{tag}", "a" * 40, "b" * 40
    repository = hashlib.sha256(os.fsencode(rig.path.resolve())).hexdigest()[:12]
    # a suite's own name counts only beside a repository's, as in a clone ak makes for a check
    for name in ("ak.repository", "ak.suiteRepository"):
        told = rig.git("config", "--local", "--default", "", "--get", name)
        if not re.fullmatch("[0-9a-f]{12}", told):
            break
        repository = told
    seal = json.dumps({"v": 1, "base": "c" * 40, "tree": tree,
                       "commands": hashlib.sha256(json.dumps([command]).encode()).hexdigest()})
    started(rig.home, run)
    with closing(sqlite3.connect(rig.home.path / ".agentkit/history.db")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS checks (run_id TEXT, round INTEGER, kind TEXT, "
                   "command TEXT, tree TEXT, place TEXT, exit INTEGER, requested_at REAL, "
                   "started_at REAL, finished_at REAL, rerun INTEGER, narrow INTEGER, "
                   "repository_id TEXT, split_id TEXT)")
        db.execute("CREATE INDEX IF NOT EXISTS checks_run_id ON checks(run_id)")
        db.execute("CREATE TABLE IF NOT EXISTS landing_decisions (line TEXT, run_id TEXT, "
                   "tree_sha TEXT, head_sha TEXT, members TEXT, batch_size INTEGER, "
                   "decision TEXT, started_at REAL, finished_at REAL, outcome TEXT, "
                   "after_check INTEGER, through_check INTEGER, verification_shadow TEXT)")
        for k in (1, 2):
            last = db.execute(
                "INSERT INTO checks (run_id, kind, command, tree, place, exit, requested_at, "
                "started_at, finished_at, rerun, narrow, repository_id, split_id) "
                "VALUES (?, 'landing', ?, ?, 'here', 0, 0.2, 0.2, 0.3, 0, 0, ?, ?)",
                (run, f"AK_SHARD={k}/2 {command}", head, repository, tag)).lastrowid
        db.execute(
            "INSERT INTO landing_decisions (line, run_id, tree_sha, head_sha, members, "
            "batch_size, decision, started_at, finished_at, outcome, after_check, "
            "through_check, verification_shadow) "
            "VALUES (?, ?, ?, ?, ?, 1, 'check', 0.1, 0.4, 'pass', ?, ?, ?)",
            (line, run, tree, head, json.dumps([run]), last - 2, last, seal))


class Line:
    def __init__(self, tests, home=None, name="acme"):
        """`tests`, path -> text, are the target's tests (`t/<name>`) and any other files; a
        `home` holding another line, which closes it, holds this one's project `name` too."""
        self.home = home or Home()
        files = {"AGENTS.md": rules(SUITE), "suite.sh": RUNNER, **tests}
        self.rig = Rig(self.home, name, files=files)
        self.line = f".merge-{name}.lock"
        self.base = self.rig.head()
        self.members = []
        suite = declared(files["AGENTS.md"])
        if re.search(r"\bAK_SHARD\b", suite):
            self.proven(suite)

    def proven(self, command):
        """`command` passed whole on this line before, as `proven` records it."""
        proven(self.rig, command, self.line)

    def close(self):
        self.home.close()

    def member(self, files):
        """Park the next member, its branch adding `files`, behind those before it."""
        n = len(list((self.home.path / ".agentkit" / "runs").glob("fix-*"))) + 1
        name = f"fix-{n}"
        head = self.rig.branch(f"ak/{name}", files)
        directory = self.home.path / ".agentkit" / "runs" / name
        directory.mkdir(parents=True)
        (directory / "task.md").write_text(f"# {name}\n\n## Done when\n```bash\ntrue\n```\n")
        tree = self.rig.git("rev-parse", f"{head}^{{tree}}")
        (directory / "run.json").write_text(json.dumps({
            "run_id": name, "state": "waiting", "rounds": 3, "scope": "none", "run_depth": 2,
            "repo": str(self.rig.path), "worktree": str(self.rig.path), "branch": f"ak/{name}",
            "base": "origin/main", "target": "main", "base_sha": self.base,
            "merge_method": "squash",
            "review": {"verdict": "PASS", "done_when": True, "passed_head_sha": head,
                       "head_sha": head, "tree_sha": tree},
            "waiting_on": {"line": self.line, "joined": n}}))
        self.members.append(directory)

    @property
    def cost(self):
        """The suite's `cost_of`."""
        return self.cost_of(SUITE)

    def cost_of(self, command):
        """Where ak keeps `command`'s cost: `suite-<key>.json` in the Home's state."""
        key = hashlib.sha256(f"{self.rig.path}\n{command}".encode()).hexdigest()
        return self.home.path / ".agentkit" / "state" / f"suite-{key}.json"

    def measured(self, seconds):
        """Put on record that the suite's last green check took `seconds`."""
        self.home.write(self.cost.relative_to(self.home.path), {"green_seconds": seconds})

    def land(self, timeout=600):
        """One lander pass over the line."""
        return self.home.ak("run", "--lander", self.line, timeout=timeout,
                            env={"AK_HOST_READINGS": READINGS})

    def verdict(self, n):
        """What the lander left member `n` (1-based) waiting on."""
        return json.loads((self.members[n - 1] / "run.json").read_text())["waiting_on"]

    def runs(self):
        """Every suite run, oldest first: ("piece", share, words) for a piece, or ("alone",
        words) for named tests alone, the words those after `suite.sh`."""
        try:
            lines = (self.rig.path / ".git" / "suite.log").read_text().splitlines()
        except FileNotFoundError:
            return []
        return [tuple(line.split(" ", 2 if line.startswith("piece") else 1)) for line in lines]

    def whole(self, words=""):
        """How many times the suite with `words`, the target's with none, ran whole: each whole
        run starts piece 1 once, and a red piece that names its failed tests runs just those
        again."""
        return sum(run[0] == "piece" and run[1].startswith("1/") and run[2] == words
                   for run in self.runs())
