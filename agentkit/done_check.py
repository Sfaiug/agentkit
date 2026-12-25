"""`ak orch check SEAT`: does the seat's work hold everything its owner said to it?

One model's one turn, as `ak worker` runs one, under the reviewer's scratch role, in a workspace
of its own holding what the seat was asked and what it did: each message its owner wrote it
(`notify.owner_messages`, ak's own lines left out) and each answer they gave on its question
cards beside the question and choices it wrote (`answers`), oldest first, one file each, in
each conversation it had, those it left included (`notify.conversations_of`); each of those
conversations as its harness keeps it (`said`), so a "yes" reads against what the seat proposed
and a question against the seat's reply; its plan; each run it launched; the finished code those
came to, for it to run and to see its screens in (`finished_code`); and each picture it kept
with `ak orch look` (`look`) of what no checkout shows, such as the drawing its owner picked.
The model
hands in each gap as a finding quoting the owner.  A quote that is not word for word in one
message or answer of the owner's is no gap, whatever the model wrote in its workspace, the seat's
replies, questions and choices included: that is decided here, not by the model.  Exit 1 with a
gap, 0 with none, and 2 (an Error) where nothing could be checked; each exit 0 or 1 is a row
of the history's `done_checks`, for the owner to compare orchestrators by.

It lives as long as its seat, not as long as the command that asked for it, whose harness may end
it sooner: 14 of 54 checks were lost so and made again (23-25 Dec 2026).  Any ask meanwhile waits
for the one going, and gaps nobody was there to be given are the next ask's (`ask`).

A check that finds no gap keeps what it read (`keep`), and one that finds a gap forgets it.
Later words alone leave the checked plan done (`owed`).
"""

import base64
import fcntl
import hashlib
import itertools
import json
import locale
import os
import re
import struct
import sys
import tempfile
import threading
import time
import traceback
from contextlib import ExitStack
from pathlib import Path

from . import (asks, command_help, config, hand_in, harness, history, notify, owner, plan,
               record, staffing, transitions, usage, worker)

ASK = """\
# Does seat {name}'s work hold everything its owner asked of it?

{workspace} holds the seat's record:
- asks.md: everything the owner asked for that has to hold, one line each, written before you.
- owner/: each message its owner wrote to it, and each answer they gave on its question
  cards after the question and choices it wrote, a file each, oldest first from 1.md.
- conversation.md: each conversation it had as its harness keeps it, oldest first, a `---`
  line where one was left for the next. The user side holds ak's lines as well as the owner's:
  only owner/ says which words are the owner's.
- plan.md: its plan, `- [x]` a line done and `- [ ]` one open. A passing check proves its
  result only on the commit after `done`.
- runs/: each run it launched, with its title, state, whether it merged, its PR and its task.
  Read quoted values of `project`, `plan_line` and `merge_sha` as JSON strings.
  Match `plan_line` to the outcome and `written` time in plan.md. Keep retries separate.
  `project` shows the recorded path, falling back to `repo`. Compare full paths, never
  just basenames. In plan.md, `~` means home and `#` marks the root commit.
  Compare `merge_sha` with the possibly abbreviated `done` commit. Only checks that passed
  on the same commit of the same project show the work was verified together.
  `live_at` is the reported live receipt from `run.json` in Unix seconds; `verified_live_at`
  is when a passing health check in history verified that run and exact `merge_sha` live, or
  `unknown` without matching evidence. A merge alone cannot prove a change is live. An
  unknown time proves neither success nor failure, and deployment health alone does not
  establish a requested user journey.
- overlap.jsonl: one shared path and its runs per line, within a repository across distinct
  PRs and merge commits. History's `task_files` lists are partial build-side observations.
  They can come from an earlier head, even before a rebase, and differ from what merged.
  Use overlap as a hint to inspect. Neither overlap nor its absence proves a gap or
  shows the work is complete.
- the finished code of each project its runs merged into, as it is now, in a checkout of yours:
{code}
  Read there what was built and run what the owner would use, on test data, start to finish
  where several runs built it. `git show MERGE_SHA` is what one run changed. Every merge
  passed its project's own suite, so never run that whole again.
- pictures/: each picture of a screen it kept with `ak orch look`, an image or a text capture
  of a terminal screen, as the screen was then, oldest first:
{pictures}

Read each message of the owner's where it stands in the conversation: a "yes" or "the second
one" takes what the seat proposed just before. Only the owner can drop or revise an ask.
A later revision replaces the earlier ask. Assess the combined outcome of done plan lines
and merged runs against the latest request. Look for later changes that undid work the
owner still wants.

Report a gap when the combined work leaves a requested change missing, or when the seat never
answered a question or a request for an explanation. Anything they asked for that does not
work in the finished code, alone or with the rest, is a gap too: say what you ran and what it
showed. Look at each screen the work changed as the owner will see it, opened from the finished
code. What is wrong on it is a gap. A picture in pictures/ stands in for a screen you cannot
open: only there is a missing picture a gap, and say what kept you from opening it.

Nobody looks again before the owner is told that all of it is done, so find everything now.
Go through asks.md line by line: it holds everything they asked for, written down before you, as
`owner/M.md | their words | what has to hold`. Look at each in the finished code: run or open it
as the owner would. Where a line says less than their words, the words count, and "everywhere"
means each place there is. End your closing words with an answer for every line: `N holds: what
you ran or saw`, or `N gap`. What is missing or wrong and stands on no line is a gap too.
Hand in every difference they did not agree to, the small ones too.

Hand in each gap separately, even when one quote covers several requests. Use
`ak hand-in finding owner/N.md:LINE "what is missing" "why it matters" --quote "the owner's words"`.
Copy the words exactly from the owner's message or answer. Finish with `ak hand-in done` even if
you found no gaps.
"""

# what a seat owes while its plan's every line is done and no check found that it holds
# everything its owner said, as `stop.owed_line` names it
OWED = "a check of its finished plan against what its owner said"
GAPS, FAILED = 1, 2     # what `ak orch check` exits with on a gap, and where it could not check
FOLLOW = 0.2            # seconds between two reads of what a check going on says
MISSING = "missing"     # a check read owner words here, but none remain


def on(cfg):
    """`[done_check] on`, true unless written false: off, a finished plan owes no check.  It
    reads `on` alone, so a `model` the config no longer has never holds a seat the check is off
    for."""
    table = cfg.get("done_check")
    return not (isinstance(table, dict) and table.get("on") is False)


def setting(cfg):
    """`[done_check]` as `c`'s `Done check` page and `checker` read it: `on` (on) and `model`,
    the model that makes the check, None for the seat's reviewer.  A value config.toml holds that
    neither can take is an Error naming it, so the page and `ak orch check` say the same."""
    table = cfg.get("done_check", {})
    if not isinstance(table, dict):
        raise config.Error(f"~/.agentkit/{config.CONFIG_NAME}: [done_check] must be a table")
    if not isinstance(table.get("on", True), bool):
        raise config.Error(f"~/.agentkit/{config.CONFIG_NAME}: [done_check].on must be true or "
                           f"false (got {table['on']!r})")
    named = table.get("model")
    if named is not None:
        if not isinstance(named, str):
            raise config.Error(f"~/.agentkit/{config.CONFIG_NAME}: [done_check].model must be a "
                               f"model name (got {named!r})")
        config.model(cfg, named)
    return {"on": on(cfg), "model": named}


def owed(name, text, *, automatic=False):
    """Whether the seat, its plan `text` holding lines and every one done, owes a done check:
    one is on, the owner wrote a message or answered a question card in one of its
    conversations, and no check that found no gap covers this plan and the start of their
    words (`covers`).  A record ak cannot read holds the seat.  Their words are read, and
    the seat's conversation proven its, only for such a plan, and only where what an answer was
    kept from changed since (`asked`): ak asks for every seat it draws.  Nothing here makes a
    check."""
    if not any(plan.BOX.match(line) for line in text) or any(plan.is_open(line) for line in text):
        return False
    answer = comparison(name, text)
    # Hold the seat, but an automatic check of nothing would erase the receipt
    # needed when the owner's words return.
    return not automatic if answer == MISSING else answer


def comparison(name, text):
    """Whether a check is due, or MISSING, cached alike for status and `ak plan`."""
    try:
        if not on(config.load()):
            return False
        with harness.strictly():
            proof = []      # the files proving the conversation claimed, read on a miss alone
            claimed = notify.conversations_of(name, proof=proof)
            kept = receipt(name)
            read, path = asked(name, claimed, proof, text, kept), config.seat_file("owed", name)
            if (was := answered(path, read)) is not None:
                return was
            seats = notify.conversations_of(name)
            owner = owner_words(name, seats)
    except (OSError, ValueError, config.Error):
        return True
    if owner:
        answer = not kept or not covers(kept, owner, text)
    else:
        answer = MISSING if kept else False
    # kept only for the seats `read` claimed: a record, or a conversation not proven its, that
    # differs from those read now is no input the key holds, and its answer no kept one
    if read and seats == claimed:
        # whole, by a name of this ask's own: of two asks at once, either may stand
        fresh = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}")
        try:
            fresh.write_text(json.dumps({"read": read, "owed": answer}) + "\n", encoding="utf-8")
            fresh.replace(path)
        except OSError:
            pass        # a state ak cannot write here: the next ask reads again
    return answer


def receipt(name):
    """A check can finish writing after removal. A manual tmux seat with no record
    inherits nothing from that file, even if the file is unreadable."""
    launch = config.resolved_record(name)
    if launch is None:
        return None
    try:
        with config.seat_file("checked", name).open(encoding="utf-8") as checked:
            kept = checked.read().strip()
            modified = os.fstat(checked.fileno()).st_mtime
    except FileNotFoundError:
        return None
    created = launch.get("created")
    return None if type(created) in (int, float) and modified < created else kept


def asked(name, seats, proof, text, kept):
    """What `owed` answers from, short of the owner's words, as a digest: the plan's `text`, what
    a check `kept`, the seat's conversations `seats` as their harnesses claim them and the file
    each is read from, by each of its names, with its identity, size and modification time, and
    so each file a proof of those claims reads (`proof`), the seat's typing receipts, which tell
    ak's lines in it from the owner's, and the directories of the code that reads them, which an
    update of ak replaces.  Taken before their words are read, so a file written meanwhile reads
    changed next time.  None where a conversation's harness keeps it in no file of its own
    (`Harness.read_by`): that one is read every time."""
    files = [config.seat_file("input", config.resolve_session(name)), Path(__file__).parent,
             Path(harness.__file__).parent, *proof]
    conversations = []
    for plugin, *seat in seats:
        names = plugin.read_by(*seat)
        if names is None:
            return None
        conversations.append([plugin.name, seat[-1]])
        files += names
    stamps = []
    for path in files:
        try:
            info = os.stat(path)
            stamps.append([str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns])
        except FileNotFoundError:
            stamps.append([str(path), None])
    return hashlib.sha256(json.dumps([text, kept, conversations, stamps]).encode()).hexdigest()


def answered(path, read):
    """The answer an ask of `owed` that `read` the same (`asked`) kept there, None for none."""
    try:
        was = json.loads(path.read_text(encoding="utf-8")) if read else None
    except (OSError, ValueError):
        return None
    if isinstance(was, dict) and was.get("read") == read:
        answer = was.get("owed")
        if isinstance(answer, bool) or answer == MISSING:
            return answer


def owner_words(name, seats):
    """The owner's words to seat `name` in its conversations `seats`, oldest first, as (when, the
    words, the file showing them, the one of `seats` they were said in): each message they wrote
    it and each answer they gave on its question cards.  A message that replies to a card
    (`replies`) counts only as those answers: its text repeats the seat's question as if the
    owner had said it."""
    return sorted([*((message["at"], message["text"], message["text"], seat)
                     for seat in seats for message in notify.owner_messages(name, seat)
                     if "replies" not in message),
                   *((answer["at"], answer["answer"], card(answer), seat)
                     for seat in seats for answer in seat[0].answers(*seat[1:]))],
                  key=lambda said: said[0])


def normalized(text):
    """The plan's lines without the proof stamp a renewed one changes."""
    return [plan.undone(line.strip(), found) if (found := plan.LINE.match(line.strip()))
            else line.strip() for line in text if plan.BOX.match(line)]


def fingerprint(owner, text):
    """What a check read: each word of the owner's with when it was said, and the plan."""
    read = [[[at, words] for at, words, *_ in owner], normalized(text)]
    return hashlib.sha256(json.dumps(read).encode()).hexdigest()


def covers(kept, owner, text):
    """Does `kept` match `fingerprint` for this plan and a nonempty prefix of the owner's words?"""
    full = hashlib.sha256(b"[[")
    end = b"], " + json.dumps(normalized(text)).encode() + b"]"
    for _, group in itertools.groupby(owner, key=lambda row: row[0]):
        # owner_words puts tied prompts before answers, even a prompt added later. Each
        # prompt prefix can take the answers, but only the whole group carries forward.
        prefixes = [full]
        for at, words, shown, *_ in group:
            if words == shown:      # a card shows its question too
                prefixes.append(full.copy())
                active = (full,)
            else:
                active = prefixes
            word = json.dumps([at, words]).encode()
            for prefix in active:
                prefix.update(word)
                candidate = prefix.copy()
                candidate.update(end)
                if candidate.hexdigest() == kept:
                    return True
                prefix.update(b", ")
    return False


def keep(name, read, launch, kind="checked"):
    """Keep or clear the receipt only for the launch checked. Renames and fresh starts
    take the same lock, so the last check to finish for that launch wins at its current name."""
    from . import look
    with notify.session_lock(name) as current, look.aside():
        try:
            # A removed name with spaces can resolve to a different seat as user input.
            now = config.resolved_record(name)
        except config.Error:
            return
        if (not isinstance(launch, dict) or now is None
                or now.get("created") != launch.get("created")):
            return
        path = config.seat_file(kind, current)
        if read is None:
            path.unlink(missing_ok=True)
            return
        fresh = path.with_name(path.name + ".new")
        fresh.write_text(read + "\n", encoding="utf-8")
        fresh.replace(path)


def look(argv):
    """`ak orch look FILE`: keep a picture of what the seat's done check cannot open for its done
    check, as the file is now and beside every one kept before, a later one of the same file
    included.  The seat's, as its plan is: under its lock, which a rename takes too, so under the
    name it goes by now, and no conversation's."""
    if len(argv) != 1:
        raise config.Error(command_help.COMMANDS["orch look"][0])
    seat = config.current_session()
    if not seat:
        raise config.Error("ak orch look belongs to a session; run it inside one")
    path = Path(argv[0])
    try:
        kept = json.dumps({"at": time.time(), "name": path.name,
                           "data": base64.b64encode(path.read_bytes()).decode()}) + "\n"
        with notify.session_lock(config.resolve_session(seat)) as current:
            # written whole beside the pictures, then in their place: a write cut short leaves
            # them as they were, never a torn line the next one is appended to
            pictures = config.seat_file("pictures", current)
            fresh = pictures.with_name(pictures.name + ".new")
            fresh.write_bytes((pictures.read_bytes() if pictures.exists() else b"") + kept.encode())
            fresh.replace(pictures)
    except OSError as exc:
        raise config.Error(f"cannot keep {argv[0]}: {exc.strerror}") from None
    print(f"{current}'s done check will see {path.name} as it is now")
    return 0


def checker(cfg, name):
    """`[done_check] model` (setting), else the first of that seat's reviewers, as marked, that
    can run now, or its orchestrator when its record leaves reviewers empty: the check is no
    run, so it has no draw (`usage.pick_order`)."""
    named = setting(cfg)["model"]
    if named:
        return named
    marks = config.selection(cfg, name)
    reviewers = marks.get("reviewers", marks["workers"])
    if not reviewers:
        return marks["orchestrator"]
    order = staffing.ready_order(cfg, staffing.collect_usage(cfg),
                                 reviewers, role="reviewer", quiet=True)
    if not order:
        raise config.Error(f"none of {name}'s reviewers can run now")
    return order[0]


def card(answer):
    """An answer's file: the question and choices the seat wrote, then the owner's answer."""
    return "".join([f"The seat asked on its question card: {answer['question']}\n",
                    *(f"- {choice['label']}"
                      + (f": {choice['description']}" if choice["description"] else "") + "\n"
                      for choice in answer["choices"]),
                    f"\nThe owner answered:\n{answer['answer']}\n"])


def run_field(value):
    """Keep the field on one line and literal backslashes distinct from escaped path bytes."""
    if value is None:
        return "unknown"
    if not value.isprintable() or "\\" in value or value.startswith('"') or value == "unknown":
        return json.dumps(value)
    return value


def _merge_sha(state):
    if state.get("merged") is not True:
        return None
    sha = (record.merge_sha(state) or "").lower()
    return sha if sha.strip("0") and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha) else None


def _overlap_runs(runs):
    merged = {}
    for run, state in runs.items():
        key = transitions.pr_key(state.get("pr"))
        if key and (sha := _merge_sha(state)):
            merged[run] = ("/".join(key[:2]), key[2], sha)
    return merged


def overlaps(runs, *, task_files=None):
    """Each listed run shares the path with a different PR at a different merge commit."""
    merged = _overlap_runs(runs)
    if len(merged) < 2:
        return ""
    shared = {}
    rows = history.task_files(merged) if task_files is None else (
        (run, task_files[run]) for run in merged if run in task_files)
    for run, paths in rows:
        repo, pr, sha = merged[run]
        for path in paths:
            shared.setdefault((repo, path), {})[run] = (pr, sha)
    lines = []
    for (repo, path), edits in sorted(shared.items()):
        names = sorted(run for run, (pr, sha) in edits.items()
                       if any(p != pr and s != sha for p, s in edits.values()))
        if names:
            lines.append(json.dumps({"repo": repo, "path": path, "runs": names}) + "\n")
    return "".join(lines)


def finished_code(merged, checkouts):
    """The prompt's lines on each project the runs `merged` name, and a checkout of the check's
    own of each until `checkouts` closes (`plan.default_branch`): records cannot show that the
    parts work together.  With the code there 6 checks of 6 ran the product, without it none of 4
    (23 Dec 2026).  A project that gives none is said to, as one long gone must not keep a seat
    from being done.  Its settings (`config.repo_env`) stay out, as they can hold live keys."""
    shown, trees = [], []
    for project in filter(None, dict.fromkeys(record.text(run, "project", "repo") for run in merged)):
        try:
            commit, _, checkout = checkouts.enter_context(plan.default_branch(Path(project)))
            trees.append(checkouts.enter_context(checkout()))
            shown.append(f"  - {trees[-1]}: {run_field(project)} at {commit}")
        except (config.Error, OSError, ValueError) as exc:
            shown.append(f"  - {run_field(f'{project}: {exc}')}")
    return "\n".join(shown) or "  none merged", trees


def spent(harness_name, *outs):
    """The input, cache write, cache read and output tokens the turn in `out` reported, its
    models summed: each None where that is not four counts SQLite can hold, whatever its harness's
    reader raises, as no check fails for its usage."""
    try:
        rows = [c for out in outs if (got := harness.load(harness_name).turn_usage(out)) for c in got[2].values()]
        counts = tuple(map(sum, zip(*rows)))
        struct.pack("4q", *counts)
        return counts
    except Exception:
        return (None,) * 4


def gaps(cfg, name, launch):
    """The findings that quote the owner, the checker with what its turn `spent`, and the
    fingerprint of what it read.
    Only a check that found no gap counts towards a done (`keep`)."""
    clean = None
    try:
        with harness.strictly():
            seats = notify.conversations_of(name)
            if not seats:
                raise config.Error(f"no seat named {name} whose conversation ak can read")
            owner = owner_words(name, seats)
            pictures = [*harness.entries(config.seat_file("pictures", name))]
            if not owner:
                return [], None, None       # asked nothing, so no checking turn
            conversation = "---\n\n".join(
                "".join(f"**{turn['who']}:** {turn['text']}\n\n"
                        for turn in seat[0].said(*seat[1:]) or []) for seat in seats)
        # A missing plan counts as empty for the turn and its invalidation, unknown for history.
        saved = plan.saved_lines(name)
        planned = saved or []
        model = checker(cfg, name)
        print(f"ak orch check: {model} reads what {name} was asked and did", file=sys.stderr)
        config.ensure_dirs()
        with (tempfile.TemporaryDirectory(prefix=f"check-{name}-", dir=config.TMP) as tmp,
              ExitStack() as checkouts):
            workspace, out = Path(tmp, "workspace"), Path(tmp, "out")
            files, said = {"conversation.md": conversation}, {}
            for n, (_, words, text, *_) in enumerate(owner, 1):
                path = f"{hand_in.OWNER_DIR}/{n}.md"
                files[path] = text
                said[path] = words
            shown = []
            for n, picture in enumerate(pictures, 1):
                # numbered, never named: a name the filesystem took leaves no room for more;
                # its type stays for the reader, the name itself in the list
                kept = f"pictures/{n}{Path(picture['name']).suffix[:16]}"
                files[kept] = base64.b64decode(picture["data"])
                shown.append(f"  - {kept}: {picture['name']}, kept "
                             + stamp(picture["at"]))
            list_keys = set(files)
            files["plan.md"] = "".join(line + "\n" for line in planned)
            # A run launched before this seat was made is a gone seat's whose name it took; where
            # the run or the seat holds no time, nothing proves that, so the run stays.
            created = launch.get("created") if isinstance(launch, dict) else None
            dated = type(created) in (int, float)
            included, runs = [], {}
            for directory, state in record.runs():
                launched = transitions.launched_at(state)
                if (transitions.launched_session(state) == name
                        and not (dated and launched is not None and launched < created)):
                    included.append((directory, state))
                    runs[directory.name] = state
            merged = {run: sha for run, state in runs.items() if (sha := _merge_sha(state))}
            overlap_ids = _overlap_runs(runs)
            proven, task_files = history.run_evidence(
                merged, overlap_ids if len(overlap_ids) >= 2 else (), now=time.time())
            for directory, state in included:
                run = directory.name
                task = directory / "task.md"
                hit = proven.get(run)
                verified = hit[1] if hit and hit[0].lower() == merged.get(run) else None
                files[f"runs/{run}.md"] = (
                    f"title: {state.get('title')}\nstate: {state.get('state')}\n"
                    f"project: {run_field(record.text(state, 'project', 'repo'))}\n"
                    f"plan_line: {run_field(record.text(state, 'plan_line'))}\n"
                    f"merged: {'yes' if state.get('merged') else 'no'}\n"
                    f"merge_sha: {run_field(record.merge_sha(state))}\n"
                    f"live_at: {state.get('live_at') or 'unknown'}\n"
                    f"verified_live_at: {'unknown' if verified is None else verified}\n"
                    f"PR: {state.get('pr') or 'none'}\n\n"
                    + (task.read_text(errors="replace") if task.is_file() else ""))
            files["overlap.jsonl"] = overlaps(runs, task_files=task_files)
            def write(subset):
                for relative, text in subset.items():
                    (workspace / relative).parent.mkdir(parents=True, exist_ok=True)
                    (workspace / relative).write_bytes(text if isinstance(text, bytes) else text.encode())
            write({k: files[k] for k in list_keys})
            try:
                # an existing role: the reviewer's of a workspace, whose hand-in takes findings
                # and refuses a quote its file does not hold.  On the account a run's turn
                # takes: its provider's usual login may be signed out or spent while another of
                # its accounts has room
                entry = config.model(cfg, model)
                identity = model, entry["harness"], config.model_id(entry)
                account = usage.account(cfg, entry["provider"], model=model)[0]
                env = {} if account is None else config.account_env(account)
                if locale.getencoding() != "UTF-8":
                    # Python's UTF-8 mode works in the C locale even without C.UTF-8 installed.
                    env.update(LC_ALL="C", PYTHONUTF8="1")
                pictures_text, outs = "\n".join(shown) or "  none kept", []

                def run_turn(prompt, turn_out, checks, places=()):
                    worker.turn(cfg, model, prompt, workspace, turn_out, role="reviewer-scratch",
                                env={**env, hand_in.CHECKS_ENV: json.dumps(checks)}, places=places)
                    outs.append(turn_out)
                    return hand_in.read(turn_out / hand_in.FILE)

                ask_lines = asks.listed(name, launch, owner, workspace, pictures_text,
                                        lambda p, c: run_turn(p, Path(tmp, "asks"), c))
                write({asks.FILE: "".join(line + "\n" for line in ask_lines),
                       **{k: v for k, v in files.items() if k not in list_keys}})
                code, trees = finished_code([runs[run] for run in merged], checkouts)
                review = run_turn(ASK.format(name=name, workspace=workspace, code=code, pictures=pictures_text),
                                  out, {"shared_quote_dir": hand_in.OWNER_DIR}, places=trees)
            except worker.LoginExpired as expired:
                raise config.Error(str(expired)) from None
            identity += spent(entry["harness"], *outs)
        if not review or not review.done:
            raise config.Error(f"{model} could not check {name}: its turn did not end in "
                               "`ak hand-in done`")
        found, seen = [], set()
        for row in review.records[:-1]:
            if row["kind"] != "finding" or not row["evidence"].get("quote", "").strip():
                raise config.Error(f"{model} could not check {name}: each gap must be a finding "
                                   "with an owner quote")
            path, quote = row["path"], row["evidence"]["quote"]
            # Only an owner file identifies one message or answer, whatever line was cited.
            if path in said:
                key = path, quote, row["what"], row["why"]
                if quote not in said[path] or key in seen:
                    continue
                seen.add(key)
            elif not any(quote in words for words in said.values()):
                continue
            found.append(row)
        digest = fingerprint(owner, planned)
        if not found:
            clean = digest
        return found, identity, digest if saved is not None else None
    finally:
        keep(name, clean, launch)


def check(name, launch):
    """Make the check: what `ak orch check` exits with and prints."""
    started = time.monotonic()
    try:
        found, identity, digest = gaps(config.load(), name, launch)
    except config.Error as exc:
        return FAILED, str(exc)
    except (OSError, ValueError) as exc:    # a record ak cannot read leaves the seat unchecked
        return FAILED, f"could not check {name}: {exc}"
    history.done_check(name, time.time(), len(found), checker=identity,
                       seconds=time.monotonic() - started, fingerprint=digest,
                       seat=history.seat_key(launch))
    if not found:
        return 0, f"{name}: its work holds everything its owner asked"
    lines = [f"{name}: {len(found)} thing{'s' if len(found) > 1 else ''} its owner asked "
             "not in its work"]
    for row in found:
        quote = row["evidence"]["quote"].replace("\n", "\n  ")
        lines.append(f'- {row["what"]}\n  the owner: "{quote}"')
    return GAPS, "\n".join(lines)


def detach(said, name, launch):
    """`check` in a process of its own, forked twice into a session of its own: neither a signal
    to this command's group nor a harness ending its children reaches it, while it stays in the
    seat's scope and ends with it.  It writes to `said` what it says as it goes, then a NUL and
    its result."""
    sys.stdout.flush()      # what this command printed is its own to say
    child = os.fork()
    if child:
        os.waitpid(child, 0)
        return
    try:
        os.setsid()
        if os.fork() == 0:
            os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
            for stream in (1, 2):       # the command's own would keep its reader waiting
                os.dup2(said.fileno(), stream)
            sys.stdout = sys.stderr = open(2, "w", buffering=1, encoding="utf-8",
                                           errors="backslashreplace", closefd=False)
            owner.mark("ak orch check")
            result = json.dumps(check(name, launch))
            sys.stderr.flush()
            said.write(f"\0{result}\n".encode())
    except BaseException:
        traceback.print_exc()
    finally:
        os._exit(0)


def going(view):
    """Whether the check writing the file open as `view` lives: it holds that file locked."""
    try:
        fcntl.flock(view, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True


def stamp(at):
    return time.strftime(plan.STAMP, time.localtime(at))


def split(written):
    """What a check said as it went, and its result, None while it wrote none whole."""
    words, _, result = written.partition(b"\0")
    return words, json.loads(result) if result.endswith(b"\n") else None


def follow(view):
    """The result of the check writing `view`, what it says meanwhile on stderr; None where it
    died without one."""
    written = b""
    while True:
        live = going(view)      # asked first, so the read after its end holds all it wrote
        written += view.read()
        words, result = split(written)
        whole = words.rfind(b"\n") + 1
        sys.stderr.write(words[:whole].decode(errors="replace"))
        sys.stderr.flush()
        if result or not live:
            return result
        written = written[whole:]
        time.sleep(FOLLOW)


def ask(name, launch):
    """What the seat's check exits with, its words printed: the one going, else the gaps of one
    that ended with nobody waiting, else a new one.

    The seat's `check` file is there while a check goes on or its gaps are nobody's yet.  Every
    ask reads and replaces it under the seat's lock, which a rename moving it takes too, and a
    new check has a new file, so who follows an earlier one still reads that one's result."""
    said = late = None
    with notify.session_lock(name) as current:
        path = config.seat_file("check", current)
        try:
            view = path.open("rb")
        except FileNotFoundError:
            view = None
        if view and not going(view):
            _, late = split(view.read())
            if not late or late[0] != GAPS:     # died, or left nothing that is still news
                view = late = None
        if not view:
            path.unlink(missing_ok=True)
            said = path.open("xb", buffering=0)
            # apart from `said`, which all the check starts may inherit: this ends with it alone
            lock = path.open("rb")
            fcntl.flock(lock, fcntl.LOCK_EX)
            said.write(f"{time.time()}\n".encode())
            view = path.open("rb")
    with view:
        if late:
            print(f"{name}: found {stamp(os.fstat(view.fileno()).st_mtime)} by a check no command "
                  "waited for")
        else:
            began = float(view.readline())
            if said:
                with said, lock:
                    detach(said, name, launch)
            else:
                print(f"ak orch check: waiting for the check of {name} going since "
                      f"{stamp(began)}", file=sys.stderr)
        result = late or follow(view)
        if not result:
            if said:
                raise config.Error(f"the check of {name} ended without a result; ask again")
            return ask(name, launch)
        code, words = result
        if code != FAILED:
            encoding = sys.stdout.encoding or "utf-8"
            print(words.encode(encoding, "backslashreplace").decode(encoding), flush=True)
        # given only now: a command ended before it printed leaves the gaps to the next
        with notify.session_lock(name) as current:
            path = config.seat_file("check", current)
            if path.exists() and os.path.samestat(path.stat(), os.fstat(view.fileno())):
                path.unlink()
    if code == FAILED:
        raise config.Error(words)
    return code


def main(argv):
    if len(argv) != 1:
        raise config.Error("usage: ak orch check SEAT")
    name, launch = config.followed_session(config.typed_session(argv[0]))
    try:
        return ask(name, launch)
    except OSError as exc:      # uncaught it would exit 1, which says a gap
        raise config.Error(f"could not check {name}: {exc}") from None
