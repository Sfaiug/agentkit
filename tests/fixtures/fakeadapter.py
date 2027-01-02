"""A harness adapter with no model behind it: each turn does and hands in what the test scripts.

`install` puts `<harness>.sh` and `<harness>.toml` in `<root>/adapters` and names that directory
in the Home's AGENTKIT_ADAPTER_DIR, so every ak the test runs from then on calls these and no
real harness.  The toml is the shipped manifest with the directory, and the one holding the ak
under test, as its `[worker] state`, the places a worker's box lets a turn reach beside its
workspace, and of the shipped `[worker]` only its `sessions` and `lent_for`.  The script runs a
copy of this file there: a worker's box empties the temporary directories, where a test's copy
of the checkout, and the ak it holds, may sit.

A harness's script is a list of steps, one per `run` call in order, the last repeated.  A step
is a word, which acts by the turn's role as its prompt's first line names it:

    word        executor             fixer                reviewer
    work        writes and commits   as executor          hand-in done
                retry.txt, done
    pass        hand-in done, no change
    fail        as work              as work              hand-in finding retry.txt:1, done
    dispute     as work              hand-in dispute      hand-in done
                                     retry.txt:1, done
    uphold      hand-in uphold retry.txt:1, done (review only)
    concede     hand-in concede retry.txt:1, done (review only)
    blocked     hand-in blocked "the fixture needs the owner", in any role (a review
                turn refuses it)
    not-needed  hand-in not-needed "the fixture found nothing to do", as blocked
    silent      an empty final.md, no hand-in, exit 0
    flaky       final.md 'API Error: 500 {"type":"error"}', exit 1
    dead        final.md 'You have hit your usage limit.', exit 1

or a dict of what to do, in this order: `write` {path: text} (a relative path is in the
workspace), `sh` (a command run there), `commit` (a message for all of it), `hand_in` (a list
of argument lists for `ak hand-in`), `final` (final.md's text, where `{in N}` is the moment N
seconds after the turn, as a refusal names when to come back), `session` (the id handed back:
the one resumed, else `sid-<harness>-<n>`), `stderr` (what the harness says on its
diagnostics, such as its logout words), `events` (what it streams), `exit` (0; negative, as a
returncode says it, the turn dies of that signal with nothing of it left).  A hand-in goes
through the ak build under test, the one AK_BIN names; a `done` refused over lines of a done
check's asks.md that the script left without an answer says they hold, and is handed in again.  Every other verb answers as `answer` set
it, or as a harness that is logged in with no meter to read, its `lend` placing a login of the
call's account lasting a day or `lasts(seconds)` (`place`): `lent(account)` at LENT under the
home named.  An `sh` reads its turn's prompt file as `$1`.

Each harness's Adapter: `n` counts its `run` calls, `runs()` and `calls(verb)` read its log,
`behave(*steps)` scripts its next turns, `answer(verb, out, code, given, account)` sets what
another verb prints, and `dir`, `script` and `manifest` are its files.  A file in `dir` is one a
turn and the test both see, such as a release a step's `sh` waits for.

    from fixtures.akbin import Home
    from fixtures import fakeadapter
    with Home() as home:
        fakes = fakeadapter.install(home, claude="work", codex=["fail", "pass"])
        home.ak("run", "task.md", "--no-merge")
        assert fakes["codex"].n == 2
        assert fakes["codex"].runs()[0]["hand_ins"][0]["code"] == 0
"""

import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[2]
IDENTITY = {"GIT_AUTHOR_NAME": "acme", "GIT_AUTHOR_EMAIL": "acme@example.com",
            "GIT_COMMITTER_NAME": "acme", "GIT_COMMITTER_EMAIL": "acme@example.com"}
WORK = {"write": {"retry.txt": "hello\n"}, "commit": "add retry.txt",
        "final": "## Summary\nwrote retry.txt", "hand_in": [["done"]]}
PASS = {"final": "Handed in.", "hand_in": [["done"]]}
FAIL = {"final": "Found one.", "hand_in": [
    ["finding", "retry.txt:1", "fixture defect", "the fixture says so", "--run",
     "test ! -f retry.txt"], ["done"]]}
DISPUTE = {"final": "Disputed.", "hand_in": [
    ["dispute", "retry.txt:1", "not a defect", "--run", "true"], ["done"]]}
CONCEDE = {"final": "Conceded.", "hand_in": [
    ["concede", "retry.txt:1", "The task requires this file."], ["done"]]}
LENT = ".fake/login.json"


def uphold(path, *more):
    return {"final": "Upheld.", "hand_in": [["uphold", f"{path}:1", "Required"], *more, ["done"]]}


def missing_receipt(ak, request, checked=None):
    quote = shlex.quote(request)
    copy = f"cp conversation.md {shlex.quote(str(checked))}; " if checked is not None else ""
    # Only the original owner messages can support --quote.
    source = f"$(grep -rlF -- {quote} owner | head -n 1):1"
    return {"sh": f'{copy}{shlex.quote(ak)} hand-in finding "{source}" '
                  f"'no receipt email' 'the owner asked for it' --quote {quote}",
            "final": "Checked.", "hand_in": [["done"]]}


def lent(account):
    return {"token": f"fixture-token-for-{account or 'usual'}"}


def place(home, path, ends, login):
    """An adapter's `lend`, as every shipped one does it: the login at <home>/<path>, 0600, and
    the second it lapses printed.  2, writing nothing, where <home> is this HOME, whose own login
    the copy would stand in for, or anything is at <path> already."""
    dest = Path(home, path)
    if Path(home).resolve() == Path(os.environ["HOME"]).resolve():
        print(f"lend: {home} is this HOME; lend into another", file=sys.stderr)
        return 2
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        print(f"lend: {dest} is there already; lend into a HOME holding no login", file=sys.stderr)
        return 2
    with os.fdopen(fd, "w") as out:
        json.dump(login, out)
    print(ends, flush=True)
    return 0


def _every(step):
    return {"executor": step, "fixer": step, "reviewer": step}


WORDS = {"work": {**_every(WORK), "reviewer": PASS}, "pass": _every(PASS),
         "fail": {**_every(WORK), "reviewer": FAIL},
         "dispute": {"executor": WORK, "fixer": DISPUTE, "reviewer": PASS},
         "uphold": _every(uphold("retry.txt")),
         "concede": _every(CONCEDE),
         "blocked": _every({"final": "Blocked.",
                            "hand_in": [["blocked", "the fixture needs the owner"]]}),
         "not-needed": _every({"final": "Not needed.",
                               "hand_in": [["not-needed", "the fixture found nothing to do"]]}),
         "silent": _every({}),
         "flaky": _every({"final": 'API Error: 500 {"type":"error"}', "exit": 1}),
         "dead": _every({"final": "You have hit your usage limit.", "exit": 1})}
ANSWERS = {"usage": '{"meters": [], "error": "unknown: fake"}', "auth": "the fake needs no login",
           "interactive": "sleep 600", "login-end": '{"email": null, "ends": null}',
           "models": ""}


class Adapter:
    def __init__(self, directory, harness):
        self.harness, self.dir = harness, directory
        self.script = directory / f"{harness}.sh"
        self.manifest = directory / f"{harness}.toml"

    def behave(self, *steps, asks=False, weighs=False):
        """Script the turns from the next `run` call on."""
        self._put("beh", json.dumps({"from": self.n, "steps": list(steps), "asks": asks, "weighs": weighs}))

    def lasts(self, seconds):
        self._put("lasts", json.dumps(seconds))

    def answer(self, verb, out, code=0, given=(), account=None, provider=None):
        """What a verb other than `run` prints, and its exit status, from now on: for its calls
        whose arguments end in `given`, every call when it is empty, on the login `account`
        (AGENTKIT_ACCOUNT, `"default"` for the usual login) and `provider` (AGENTKIT_PROVIDER)
        alone where named.  A `code` of None waits for a line on its terminal, then exits 0; ^C
        there ends it with 130."""
        answers = self._json("answers") or {}
        key = (" ".join([verb, *given]) + (f" @{account}" if account else "")
               + (f" :{provider}" if provider is not None else ""))
        self._put("answers", json.dumps({**answers, key: [out, code]}))

    @property
    def n(self):
        """`run` calls so far, finished or not."""
        return self._json("n") or 0

    def calls(self, verb=None):
        """Each finished call, oldest first: its `verb`, `argv`, `cwd` and the AK_* and
        AGENTKIT_* part of its `env`; a `run` also has its `n`, `role`, `step` and `hand_ins`,
        each with its `argv`, `code`, `out` and `err`."""
        try:
            rows = [json.loads(line) for line in self._file("calls").read_text().splitlines()]
        except FileNotFoundError:
            return []
        return [row for row in rows if verb in (None, row["verb"])]

    def runs(self):
        return self.calls("run")

    def _file(self, kind):
        return self.dir / f"{self.harness}.{kind}"

    def _put(self, kind, text):
        """A file the test and a turn both read, replaced whole: a reader never sees it empty."""
        part = self._file(kind).with_name(f"{self._file(kind).name}.{os.getpid()}")
        part.write_text(text)
        part.replace(self._file(kind))

    def _json(self, kind):
        try:
            return json.loads(self._file(kind).read_text())
        except FileNotFoundError:
            return None


def toml(value):
    """`value`, a string or list of them, as TOML writes it: all ASCII, past it TOML's own
    escape.  TOML refuses JSON's for a character past U+FFFF and a bare DEL, and the locale's
    encoding would write the rest as TOML cannot read."""
    return re.sub(r"[^ -~]", lambda c: f"\\U{ord(c[0]):08x}", json.dumps(value, ensure_ascii=False))


def install(home, **harnesses):
    """A fresh fake for each harness named, scripted with a step or a list of them; the
    Adapters by harness."""
    import shutil
    from .akbin import AK    # here: a turn runs this file as a script, outside the package
    directory = home.root / "adapters"
    directory.mkdir(exist_ok=True)
    home.env["AGENTKIT_ADAPTER_DIR"] = str(directory)
    shutil.copy(Path(__file__), directory)
    fakes = {}
    for harness, steps in harnesses.items():
        fake = fakes[harness] = Adapter(directory, harness)
        for kind in ("n", "calls", "answers"):
            fake._file(kind).unlink(missing_ok=True)
        fake.behave(*(steps if isinstance(steps, list) else [steps]))
        fake.script.write_text("#!/bin/sh\nexec " + shlex.join(
            [sys.executable, "-IS", str(directory / Path(__file__).name), str(directory), harness,
             AK]) + ' "$@"\n')
        fake.script.chmod(0o755)
        shipped = REPO / "adapters" / f"{harness}.toml"
        text = shipped.read_text() if shipped.exists() else ""
        kept = "".join(re.findall(r"(?m)^(?:sessions|lent_for) = .*\n", text))
        text = re.sub(r"(?ms)^\[worker\]\n.*?(?=^\[|\Z)", "", text).rstrip()
        # read back as templates (`config.manifest_paths`), where `$$` is a dollar as written
        state = toml([str(path).replace("$", "$$")
                      for path in (directory, Path(AK).parent)])     # a turn hands in through AK
        fake.manifest.write_text(f"{text}\n\n[worker]\nstate = {state}\n{kept}")
    return fakes


def main(directory, harness, ak, verb="", *args):
    fake = Adapter(Path(directory), harness)
    call = {"verb": verb, "argv": list(args), "cwd": os.getcwd(),
            "env": {k: v for k, v in os.environ.items() if k.startswith(("AK_", "AGENTKIT_"))}}
    if verb == "run":
        if (code := turn(fake, ak, call, *args)) is None:
            return 0
    else:
        # the answer set for the most of the arguments this call ends in, login and provider first
        answers = fake._json("answers") or {}
        login, prov = os.environ.get("AGENTKIT_ACCOUNT"), os.environ.get("AGENTKIT_PROVIDER")
        tags = tuple(a + p for a in (f" @{login or 'default'}", "")
                     for p in ((f" :{prov}", "") if prov is not None else ("",)))
        answer = next((answers[tail + tag] for tail in (" ".join([verb, *args[i:]])
                                                        for i in range(len(args) + 1))
                       for tag in tags if tail + tag in answers), None)
        if verb == "lend" and answer is None:
            code = place(*(*args, LENT)[:2], int(time.time()) + (fake._json("lasts") or 86400),
                         lent(login))
        else:
            out, code = answer or [ANSWERS.get(verb, f"fake {harness}: {verb}"), 0]
            print(out, flush=True)
            if code is None:    # a sign-in waiting on a code typed at its terminal, keys not taken
                try:
                    input()
                    code = 0
                except KeyboardInterrupt:
                    code = 130
    with fake._file("calls").open("a") as log:
        log.write(json.dumps(call) + "\n")
    return code


def hand_in(ak, argv, workspace, prompt):
    def once(args):
        return subprocess.run([ak, "hand-in", *args], cwd=workspace, capture_output=True, text=True)
    done, retried = once(argv), []
    if argv == ["done"] and done.returncode and (channel := os.getenv("AK_HAND_IN")):
        with open(channel) as records:
            checks = json.loads(records.readline()).get("checks", {})
        if checks.get("real_users"):
            retried.append(["done", "none", "fixture"])
            done = once(retried[-1])
    holds = re.search(r"(?:saw` to|for each to) (\S+)[,:]", Path(prompt).read_text())
    if argv == ["done"] and done.returncode and holds:
        with open(holds[1], "a") as answers:
            answers.writelines(f"{n} | fixture\n" for n in re.findall(
                r"\d+", re.sub(r"(?s).*no answer for |\n.*", "", done.stderr)))
        retried.append(argv)
        done = once(argv)
    return done, retried


def turn(fake, ak, call, model, effort, workspace, prompt, out, session=None):
    script, question = fake._json("beh"), "\n" + Path(prompt).read_text()
    if "\n# Which of these would the owner of seat " in question and not script.get("weighs"):
        call["verb"] = "weigh"
        return hand_in(ak, ["done"], workspace, prompt)[0].returncode      # each gap it was shown stands
    listing = "\n# What did the owner of seat " in question
    if listing and not script.get("asks"):
        Path(out).mkdir(parents=True, exist_ok=True)
        (Path(out) / "final.md").write_text("Listed.\n")
        files = sorted(Path(workspace, "owner").glob("*.md"), key=lambda p: int(p.stem))
        Path(workspace, "asks.md").write_text("".join(f"owner/{p.name} | nothing | fixture\n" for p in files))
        code = subprocess.run([ak, "hand-in", "done"], cwd=workspace, capture_output=True).returncode
        return None if code == 0 else code
    # turns at once each take a number of their own
    with fake._file("lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        n = fake.n + 1
        fake._put("n", str(n))
    first = question.split("\n", 2)[1]
    role = ("asks" if listing else "reviewer" if first.startswith("You are the reviewer") else
            "fixer" if first.startswith("You are the executor, continuing") else "executor")
    step = script["steps"][min(n - script["from"], len(script["steps"])) - 1]
    todo = WORDS[step]["reviewer" if role == "asks" else role] if isinstance(step, str) else step
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "stderr.log").write_text(f"fake {fake.harness} adapter, call {n}\n"
                                    + todo.get("stderr", ""))
    (out / "session_id").write_text(todo.get("session", session or f"sid-{fake.harness}-{n}"))
    if "events" in todo:
        (out / "events.jsonl").write_text(todo["events"])
    for relative, text in todo.get("write", {}).items():
        path = Path(workspace, relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git = {**os.environ, **IDENTITY}
    if "sh" in todo:
        # A process it leaves behind must not hold this turn's output open.
        subprocess.run(["sh", "-c", todo["sh"], "sh", prompt], cwd=workspace, env=git,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    if "commit" in todo:
        subprocess.run(["git", "add", "-A"], cwd=workspace, env=git, capture_output=True)
        subprocess.run(["git", "commit", "-qm", todo["commit"]], cwd=workspace, env=git,
                       capture_output=True)
    call.update(n=n, role=role, step=step, hand_ins=[])
    for argv in todo.get("hand_in", ()):
        done, retried = hand_in(ak, argv, workspace, prompt)
        call["hand_ins"].append({"argv": argv, "code": done.returncode, "out": done.stdout,
                                 "err": done.stderr, **({"retried": retried} if retried else {})})
    # counted from the turn: a moment fixed before the run could pass before a slow run gets here
    final = re.sub(r"\{in (\d+)\}", lambda m: time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + int(m[1]))), todo.get("final", ""))
    (out / "final.md").write_text(final + "\n" if final else "")
    return todo.get("exit", 0)


if __name__ == "__main__":
    exit_code = main(*sys.argv[1:])
    if exit_code < 0:
        signal.raise_signal(-exit_code)
    sys.exit(exit_code)
