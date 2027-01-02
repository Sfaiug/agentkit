"""`ak orch check SEAT`: does the seat's work hold everything its owner said to it?

Turns of a model of each of two labs (`checkers`), as `ak worker` runs one, in a workspace
of the check's own holding what the seat was asked and what it did: each message its owner wrote it
(`notify.owner_messages`, ak's own lines left out) and each answer they gave on its question
cards beside the question and choices it wrote (`answers`), oldest first, one file each, in
each conversation it had, those it left included (`notify.conversations_of`); each of those
conversations as its harness keeps it (`said`), so a "yes" reads against what the seat proposed
and a question against the seat's reply; its plan; each run it launched; the finished code those
came to, for it to run and to see its screens in (`finished_code`); and each picture it kept
with `ak orch look` (`look`) of what no checkout shows, such as the drawing its owner picked.
One turn lists what the owner asked for (`asks`); then one of each, or over a long list several,
answers each line of it (`asks.unanswered`) from what it ran or saw in that code.  The model
hands in each gap as a finding quoting the owner, and a second turn, shown it, may call it none
(`WEIGH`).  A quote that is not word for word in one message or answer of the owner's is refused,
whatever the model wrote in its workspace, the seat's replies, questions and choices
included: `ak hand-in` decides that, not the model.  Exit 1 with a gap, 0 with none, and 2 (an Error)
where nothing could be checked; each exit 0 or 1 is a row of the history's `done_checks`, for the
owner to compare orchestrators by.

It lives as long as its seat, not as long as the command that asked for it, whose harness may end
it sooner: 14 of 54 checks were lost so and made again (23-25 Dec 2026).  Any ask meanwhile waits
for the one going, and gaps nobody was there to be given are the next ask's (`ask`).

A check that finds no gap keeps what it read (`keep`), and one that finds a gap forgets it.
Later words alone leave the checked plan done (`owed`).  Either keeps what it left of each line, and
the next looks only at what is open, new or reworded (`asks.again`): while each looked at everything
anew, half of the gaps were rare faults and missing pictures no check before had named (246 checks,
25 Dec 2026).
"""

import base64
import fcntl
import hashlib
import itertools
import json
import locale
import math
import os
import re
import shutil
import struct
import sys
import tempfile
import threading
import time
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime
from functools import cache, partial
from pathlib import Path

from . import (asks, behind, command_help, config, hand_in, harness, history, macbridge, notify, owner,
               plan, record, review_space, seat_tokens, staffing, transitions, usage, worker)
from .look import one_look
from .turns import shell_foreground_note

# A fault a turn brought about is no gap: over three asks of one live monitor the strictest model's
# finds fell so from ten, seven of them replies it had slowed, refused or put out of step itself, to
# three, each on record as happening (26 Dec 2026).  Nor is what the owner knew of and went on with, or
# never asked for: these were 60 of the 68 it had against one long seat's work the same day.
GAP = """\
A gap is what they themselves would call missing or wrong as they use it. What the seat said was
still to come is one until it is there. It is none where the seat told them it would be so and they
agreed or went on, nor where it asks for more than they did: a fuller answer to a question they had
answered, a case or a measure they never named. A fault you had to bring about (a reply you slowed
or refused, a race, an odd state) is none unless the record or the live product shows it happening,
as each change's own review looks for those. An aim ("as fast as can be") holds once all that was
agreed for it is there and works.
"""
RECORD = """\
{workspace} holds the seat's record:
- asks.md: everything the owner asked for that has to hold, one line each, written before you.
- owner/: each message its owner wrote to it, and each answer they gave on its question
  cards after the question and choices it wrote, a file each, oldest first from 1.md. A line
  starting `ak: sent/` at its end is ak's: a file they named, as ak could fetch it.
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
  establish a requested user journey. `whole_suite` is there while the project's whole suite
  has not passed since that merge, with when it last failed and the tests history holds as
  failed then: run those yourself, as what fails there now may be this work's.
- overlap.jsonl: one shared path and its runs per line, within a repository across distinct
  PRs and merge commits. History's `task_files` lists are partial build-side observations.
  They can come from an earlier head, even before a rebase, and differ from what merged.
  Use overlap as a hint to inspect. Neither overlap nor its absence proves a gap or
  shows the work is complete.
- the finished code of each project its runs merged into, as it is now, in a checkout of yours:
{code}
  Read there what was built and run what the owner would use, on test data, start to finish
  where several runs built it. `git show MERGE_SHA` is what one run changed. Never run a
  project's whole suite: ak does, mostly after the merge, and repairs what fails there.
- pictures/: each picture of a screen it kept with `ak orch look`, an image or a text capture
  of a terminal screen, as the screen was then, oldest first:
{pictures}

"""
ASK = """\
# Does seat {name}'s work hold everything its owner asked of it?

""" + RECORD + """\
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
open: only there is a missing picture a gap, and say what kept you from opening it. Every session
shares one browser: open a tab of your own in it, never the page already there, and close it.

{opening}asks.md in the workspace holds everything they asked for, a line each, written down before you:
`owner/M.md | their words | what has to hold`. Go through asks.md line by line, {mine},
and look at each in the finished code: run or open it as the owner would. Where a line says less
than their words, the words count, and they reach every place there is: each screen and width, each
message, mail and state. Find all of a line's places first, look at each, and name them in your
answer: the one that comes to mind first is mostly right, what is missing is in the others. A test
of the project's that passes shows nothing.
- It holds: add `N | what you ran or saw` to {holds}, N its line number in asks.md.
- It does not: `ak hand-in finding asks.md:N "what is missing" "why it matters"`, each difference
  they did not agree to, the small ones too. One cause behind several lines is one gap: hand it
  in once, and add `N | gap at line M` to {holds} for the others.
- They dropped it, or never asked for it: add `N | dropped: their words` to {holds}.
A line you did not look at has no answer, and `ak hand-in done` is refused while one has none.
{others}{beyond}
""" + GAP + """
Hand in each gap separately, even when one quote covers several requests. For one that stands on
no line use
`ak hand-in finding owner/N.md:LINE "what is missing" "why it matters" --quote "the owner's words"`.
Copy the words exactly from the owner's message or answer. Finish with `ak hand-in done` even if
you found no gaps.
"""
# What a turn calls missing goes back only where a second, shown it, lets it stand.  Of 30 gaps one model
# named in one page's work a second let 9 stand, a third 17, and had for each of the others what its owner
# was told, chose later or never named: a strict model's list alone kept a seat at work (26 Dec 2026).
NONE = "no gap:"       # how an answer that calls one none begins: any other leaves it
WEIGH = """\
# Which of these would the owner of seat {name} call missing or wrong?

""" + RECORD + """\
Another model went through all of it and calls this missing or wrong, a line each:
`[N, "owner/M.md | their words | what has to hold", "what is missing", "why"]`.
{gaps}

What stands goes back to the seat, which works on it until a check finds it gone: that takes hours,
and its owner waits. What does not stand is not looked at again. So decide each as its owner would,
with their words, what the seat told them and the finished work before you. One that is a gap stands,
small or large.
""" + GAP + """
Open or run the finished work where reading does not settle it: the other model may be mistaken.

Add a line for each to {holds}: `N | stands: what shows it` or `N | no gap: why`. Then `ak hand-in done`.
"""
OTHERS = "Other turns take the other lines at the same time. "
# How a look at everything opens, and what is a gap beside the lines.  Then a look at what is open.
FIRST = ("""\
Nobody looks again before the owner is told that all of it is done, so find everything now.
""", """\
What is missing or wrong and stands on no line is a gap too. Try the work as its owner uses
it, with what really reaches it.""")
AGAIN = ("""\
A check went through asks.md before you. Look for changes since these commits:
{code}
Answer the lines left open, new or reworded. These were the last known commits when each gap
was found unless marked otherwise:
{gaps}
Read in conversation.md what the seat did and said about each since. One that it or the owner showed
to be none is answered with `N | no gap: what shows it`.

""", """\
Held in that check: {held}. One of these is a gap now only where a change since then (`git log`)
has undone it, so try each that such a change touches. What that check did not name on a line it
found gaps on is one now only where the owner would meet it on an ordinary day.""")

# Lines of asks.md a turn takes, and turns at once: one over 156 lines stopped looking and called
# three right that one over 39 found wrong; four are as heavy as four runs' reviews (25 Dec 2026).
LINES, TURNS = 40, 4

# what a seat owes while its plan's every line is done and no check found that it holds
# everything its owner said, as `stop.owed_line` names it
OWED = "a check of its finished plan against what its owner said"
GAPS, FAILED = 1, 2     # what `ak orch check` exits with on a gap, and where it could not check
FOLLOW = 0.2            # seconds between two reads of what a check going on says
MISSING = "missing"     # a check read owner words here, but none remain


def owed(name, text, *, automatic=False):
    """Whether the seat, its plan `text` holding lines and every one done, owes a done check:
    the owner wrote a message or answered a question card in one of its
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


def checkers(cfg, name):
    """For each of two labs, or the one that can run, the seat's reviewers in the order they stand
    in for one another: first one of another lab than its orchestrator's, then one of another than
    that.  Of 181 asks a model of one lab found 22 gaps and one of another 29, 14 the same
    (26 Dec 2026).  A seat with no reviewers is checked by its orchestrator."""
    marks = config.selection(cfg, name)
    reviewers = marks.get("reviewers", marks["workers"])
    if not reviewers:
        return [[marks["orchestrator"]]]
    ready = partial(staffing.ready_order, cfg, staffing.collect_usage(cfg), reviewers,
                    role="reviewer", quiet=True)

    def line(other=None, head=()):
        """Eligible reviewers not of `other`'s lab, taking one at a time without those already
        picked so a failed subscription leaves room for pay-as-you-go overflow."""
        team = list(head)
        banned = {m for m in reviewers if other and staffing.pair_tier(cfg, other, m) == 1}
        while more := ready(skip=banned | set(team)):
            team.append(more[0])
        return team

    order = [*dict.fromkeys([*line(marks.get("orchestrator")), *line()])]
    if not order:
        raise config.Error(f"none of {name}'s reviewers can run now")
    # a default model may be of the lab of any other its harness runs: where two others can look, it
    # only stands in, wherever it is marked
    first, other = next(((m, far) for m in order if (far := line(m))), (order[0], []))
    teams = [line(other[0], [first]), other] if other else [order]
    rest = [m for m in order if not any(m in team for team in teams)]
    return [team + rest for team in teams]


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


def _at(project, commit):
    return f"{run_field(project)} at {commit}"


def finished_code(merged, branches, *, cancelled=None):
    """Pin each project's default branch on the main thread (it handles SIGTERM), then
    give each attempted turn its own clean checkouts.  A project long gone must not keep
    a seat from being done.  Keep settings and Git diagnostics out of the prompt."""
    commits, checkouts, missing = {}, {}, []
    sizes = Counter()
    for project in filter(None, dict.fromkeys(record.text(run, "project", "repo") for run in merged)):
        try:
            branch = plan.default_branch(Path(project))
            commits[project], _, checkout = branches.enter_context(branch)
        except (config.Error, OSError, ValueError):
            missing.append(f"  - {run_field(project)}: default branch unavailable")
            continue
        try:
            sizes.update(checkout.blob_sizes())
        except (config.Error, OSError, ValueError):
            missing.append(f"  - {run_field(project)}: could not estimate checkout size")
        else:
            checkouts[project] = checkout

    # Git reads sibling worktree registrations even while another add or remove is changing them.
    worktrees = threading.Lock()

    def check_stop():
        if cancelled is not None and cancelled.is_set():
            raise SystemExit     # no fallback model on shutdown

    def log(message):
        print(f"ak orch check: {message}", file=sys.stderr)

    @contextmanager
    def for_turn():
        check_stop()
        if not checkouts:
            yield "\n".join(missing) or "  none merged", {}
            return
        shown, trees, stack = missing.copy(), {}, ExitStack()
        try:
            with review_space.for_trees(sizes, log, check_stop):
                for project, checkout in checkouts.items():
                    try:
                        with worktrees:
                            check_stop()
                            trees[project] = stack.enter_context(checkout())
                    except (config.Error, OSError, ValueError):
                        shown.append(f"  - {run_field(project)}: checkout failed")
                    else:
                        shown.append(f"  - {trees[project]}: {_at(project, commits[project])}")
            check_stop()
            yield "\n".join(shown), trees
        finally:
            with worktrees:
                stack.close()

    return commits, for_turn


def at_once(turns, stop):
    """Each of `turns` run, at most TURNS going: their futures, all ended.  A check told to end
    meanwhile stops them and waits for each to release its checkouts."""
    with ThreadPoolExecutor(TURNS) as pool:
        going = []
        try:
            for turn in turns:
                going.append(pool.submit(turn))
            for turn in going:
                turn.exception()
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            while True:
                stop()      # again, as a turn still starting has no process to end yet
                if all(turn.done() for turn in going):
                    break
                time.sleep(FOLLOW)
            raise
    return going


def first_of(team, turn):
    """What `turn(model)` gives for the first of `team` whose turn comes to something: resumed after
    a refusal of their provider's, 376 of 677 turns were refused again (12-22 Dec 2026)."""
    whys = []
    for model in dict.fromkeys(team):
        try:
            return turn(model)
        except Exception as exc:        # whatever stopped this one, the next may come to something
            whys.append(f"{model} {exc}")
    raise config.Error("; ".join(whys))


def spent(outs):
    """The input, cache write, cache read and output tokens the turns in `outs` reported, their
    models summed: each None where one reported none, as a part is no whole, or where that is not
    four counts SQLite can hold, whatever its harness's reader raises, as no check fails for its
    usage.  Each of `outs` is `(harness, folder)`."""
    try:
        rows = [c for name, out in outs for c in harness.load(name).turn_usage(out)[2].values()]
        counts = tuple(map(sum, zip(*rows)))
        struct.pack("4q", *counts)
        return counts
    except Exception:
        return (None,) * 4


def owner_files(workspace, owner):
    """Each message `owner` holds as a file, its words alone, and by its name each copy ak has of a
    file of theirs, with the number of the first message naming it.  Every copy under every message
    naming it: only the reader can tell by the times which was meant, as the Mac can answer days
    later, after another message named the same path."""
    from . import gc
    cutoff = time.time() - gc.RUN_DIR_AGE
    folder = workspace / "sent"
    named = {path for _, words, *_ in owner for path in macbridge.pasted(words)}
    held = cache(partial(macbridge.held, named=named))
    files, said, sent = {}, {}, {}
    for n, (at, words, text, *_) in enumerate(owner, 1):
        lines = []
        for path in macbridge.pasted(words):
            for fetched, copy in held(path):
                if fetched <= cutoff:
                    continue
                if copy.name not in sent:
                    folder.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(copy, folder / copy.name)    # a recording can outgrow memory
                    sent[copy.name] = n
                # with their offsets: a clock set back shows an hour twice
                there, here = (datetime.fromtimestamp(moment).astimezone() for moment in (fetched, at))
                lines.append(f"ak: sent/{copy.name} is {path} as fetched on {there}, and this message is of "
                             f"{here}. Open it to see what they meant.")
        relative = f"{hand_in.OWNER_DIR}/{n}.md"
        files[relative] = text + "\n\n" + "\n".join(lines) if lines else text
        said[relative] = words
    return files, said, sent


def gaps(cfg, name, launch, *, asks_only=False):
    """What its owner asked that this check found not in the work, one a line of the list: (their words,
    what is missing, whether an earlier check left it open), the checker with what its turns `spent`, and
    the fingerprint of what it read.  Where no turn on a line ended in its `done`, the gaps the others
    found are left; with none found nothing was checked.
    Only a check that found no gap counts towards a done (`keep`).  With `asks_only` it ends once
    the list holds all the owner said."""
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
        teams = checkers(cfg, name)
        print(f"ak orch check: {' and '.join(team[0] for team in teams)} read what {name} was asked and did",
              file=sys.stderr)
        config.ensure_dirs()
        with (tempfile.TemporaryDirectory(prefix=f"check-{name}-", dir=config.TMP) as tmp,
              ExitStack() as branches):
            workspace = Path(tmp, "workspace")
            files, said, sent = owner_files(workspace, owner)
            if asks_only and (kept := asks.since(name, owner, pictures, sent)) and not any(kept[1:]):
                return [], None, None
            files["conversation.md"] = conversation
            shown = []
            for n, picture in enumerate(pictures, 1):
                kept = asks.picture_path(n, picture)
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
            # A check can last hours. Don't pin the whole archive through its turns.
            for directory, state in record.sweep_records():
                launched = transitions.launched_at(state)
                if (transitions.launched_session(state) == name
                        and not (dated and launched is not None and launched < created)):
                    included.append((directory, state))
                    runs[directory.name] = state
            merged = {run: sha for run, state in runs.items() if (sha := _merge_sha(state))}
            overlap_ids = _overlap_runs(runs)
            proven, task_files = history.run_evidence(
                merged, overlap_ids if len(overlap_ids) >= 2 else (), now=time.time())
            with one_look():    # one read: a suite that passes meanwhile clears all its merges or none
                suites = {run: suite_since(run, state) for run, state in runs.items()}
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
                    + suites[run] +
                    f"PR: {state.get('pr') or 'none'}\n\n"
                    + (task.read_text(errors="replace") if task.is_file() else ""))
            files["overlap.jsonl"] = overlaps(runs, task_files=task_files)
            def write(subset):
                for relative, text in subset.items():
                    (workspace / relative).parent.mkdir(parents=True, exist_ok=True)
                    (workspace / relative).write_bytes(text if isinstance(text, bytes) else text.encode())
            write({k: files[k] for k in list_keys})
            # below the run's this check is in, if any, whose end ends its turns too
            marker = (f"{os.environ.get(worker.RUN_MARKER) or worker.run_marker('worker')}/"
                      f"{Path(tmp).name}")
            pictures_text, outs = "\n".join(shown) or "  none kept", []
            names = map("turn-{}".format, itertools.count(1))

            def run_turn(model, out, prompt, asked, places=(), hidden=(), **checks):
                """What a turn handed in.  What it was `asked` goes in a file: one variable
                holds 128 KB, and a log the owner pasted can be longer."""
                # an existing role: the reviewer's of a workspace, whose hand-in takes findings
                # and refuses a quote its file does not hold.  On the account a run's turn
                # takes: its provider's usual login may be signed out or spent while another of
                # its accounts has room
                account = usage.account(cfg, config.model(cfg, model)["provider"], model=model)[0]
                given = out.with_suffix(".json")
                given.write_text(json.dumps(asked), encoding="utf-8")
                env = {**({} if account is None else config.account_env(account)), worker.RUN_MARKER: marker,
                       hand_in.CHECKS_ENV: json.dumps({**checks, "asks": str(given)})}
                if locale.getencoding() != "UTF-8":
                    # Python's UTF-8 mode works in the C locale even without C.UTF-8 installed.
                    env.update(LC_ALL="C", PYTHONUTF8="1")
                try:
                    worker.turn(cfg, model, f"{prompt}\n{shell_foreground_note()}\n", workspace, out,
                                role="reviewer-scratch", env=env, limit=60 * record.SILENCE_MINUTES,
                                places=places, hidden=hidden)
                except worker.LoginExpired:     # a login can end once the turn has closed too
                    if not ((review := hand_in.read(out / hand_in.FILE)) and review.done):
                        raise
                finally:
                    if out.exists():
                        outs.append((model, out))
                        seat_tokens.checked(cfg, launch, model, out)
                return hand_in.read(out / hand_in.FILE)

            def check_lines(ask, lines, look, model, kind=""):
                """The model, gaps, answers and projects available to a turn that handed in its done."""
                # hidden: what each other look, and a model this one stands in for, wrote
                peers = [path for path in (*look.parent.iterdir(), *look.iterdir()) if path != look]
                out = look / (next(names) + kind)
                asked = {**lines, "holds": str(out / "holds.md"), "words": said}
                with for_turn() as (code, trees):
                    prompt = ask(**shown, code=code, holds=asked["holds"])
                    review = run_turn(model, out, prompt, asked, list(trees.values()), peers,
                                      shared_quote_dir=hand_in.OWNER_DIR)
                if not review or not review.done:
                    raise config.Error(f"could not check {name}: its turn did not end in "
                                       "`ak hand-in done`")
                rows = review.records[:-1]
                if any(row["kind"] != "finding" or not row["evidence"].get("quote", "").strip()
                       for row in rows):
                    raise config.Error(f"could not check {name}: each gap must be a "
                                       "finding with an owner quote")
                replies = asks.said(asked)
                for row in rows:
                    if row["path"] == asks.FILE:    # settled here, as another turn has gaps on that line too
                        row["also"] = [n for n, at in asks.goes_with(replies).items() if at == row["line"]]
                return model, rows, replies, set(trees)

            def weighed(team, others, look, ask, lines):
                """The gaps a turn of `team` found, less each that a second turn, shown it, calls none:
                a line with none left has that for an answer.  The second is the first that comes to
                something: of another lab than the model that found them, another model of its lab, that
                model itself.  Whatever fails there, each gap stands."""
                finder, rows, replies, projects = first_of(team, partial(check_lines, ask, lines, look))
                if not rows:
                    return rows, replies, projects
                on = [ask_lines[row["line"] - 1] if row["path"] == asks.FILE else
                      f'{row["path"]} | {row["evidence"]["quote"]} | that' for row in rows]
                told = "\n".join(json.dumps([n, line, row["what"], row["why"]], ensure_ascii=False)
                                 for n, (line, row) in enumerate(zip(on, rows), 1))
                stand, none = [], {}
                try:
                    order = sorted([*others, *team], key=lambda model: (
                        staffing.same_model(cfg, finder, model), staffing.pair_tier(cfg, finder, model)))
                    # it answers for gaps, not lines of the list; its folder says so, which names its usage
                    gaps = {"lines": [], "mine": [*range(1, len(on) + 1)]}
                    _, _, words, second = first_of(order, partial(
                        check_lines, partial(WEIGH.format, gaps=told), gaps, look, kind="-second"))
                except Exception as exc:
                    print(f"ak orch check: {exc}", file=sys.stderr)
                    return rows, replies, projects
                for n, row in enumerate(rows, 1):
                    if not words.get(n, "").lower().startswith(NONE):
                        stand.append(row)
                    elif row["path"] == asks.FILE:
                        for line in {row["line"], *row["also"]}:
                            none.setdefault(line, []).append(words[n])
                replies.update({line: "\n".join(why) for line, why in none.items()})
                return stand, replies, projects & second

            ask_lines = first_of(itertools.chain(*teams), lambda model: asks.listed(
                name, launch, owner, pictures, sent, workspace, pictures_text,
                partial(run_turn, model, Path(tmp, next(names)))))
            if asks_only:
                return [], None, None
            before, ask_lines, left = asks.again(name, ask_lines, said)
            todo = list(range(1, len(ask_lines) + 1)) if left is None else left
            held = [n for n in range(1, len(ask_lines) + 1) if n not in todo]
            quotes = [asks.quote(line, said) for line in ask_lines]
            write({asks.FILE: "".join(line + "\n" for line in ask_lines),
                   **{k: v for k, v in files.items() if k not in list_keys}})
            count, turns = max(1, math.ceil(len(todo) / LINES)), []
            # each lab takes every line, and weighs the other's gaps
            looks = [(team, others, n) for n in range(count) for team, others in zip(teams, teams[::-1])]
            folders = [Path(tmp, "looks", str(look)) for look in range(len(looks))]
            for folder in folders:      # all before the first turn, whose box hides only what is there
                folder.mkdir(parents=True)
            cancelled = threading.Event()

            def stop():
                cancelled.set()     # a turn waiting for room has no process to kill
                worker.kill_marked(marker)

            pinned, for_turn = finished_code([runs[run] for run in merged], branches, cancelled=cancelled)
            shown = {"name": name, "workspace": workspace, "pictures": pictures_text}
            for (team, others, n), look in zip(looks, folders):
                mine, checked = (numbers[len(numbers) * n // count:len(numbers) * (n + 1) // count]
                                 for numbers in (todo, held))
                opening, beyond = AGAIN if before else FIRST
                if before:
                    missing = []
                    for number in mine:
                        for what, why, at in before["gaps"].get(ask_lines[number - 1], ()):
                            gap = f"- {asks.FILE}:{number}: {what}\n  {why}"
                            if at != before["code"]:
                                gap += "\n  Last known commits: " + (", ".join(
                                    _at(*pair) for pair in at.items()) or "no merged project")
                            missing.append(gap)
                    # a project first merged into since, or whose fetch failed each time
                    unseen = [f"- {run_field(project)}: no check had its code yet, so try each held line "
                              "on it as if it were open" for project in pinned if project not in before["code"]]
                    opening = opening.format(gaps="\n".join(missing) or "- none", code="\n".join(
                        [f"- {_at(*pair)}" for pair in before["code"].items()] + unseen) or "- none merged")
                    beyond = beyond.format(held=asks.spans(checked) or "none")
                ask = partial(ASK.format, mine=asks.spans(mine) or "none open", opening=opening,
                              beyond=beyond, others=OTHERS if count > 1 else "")
                turns.append(partial(weighed, team, others, look, ask, {"lines": quotes, "mine": mine}))
            ended = at_once(turns, stop)
            ran = {model: config.model(cfg, model) for model in dict(sorted(outs))}
            models = [config.model_id(entry) for entry in ran.values()]
            identity = (", ".join(ran) or None,
                        ", ".join(entry["harness"] for entry in ran.values()) or None,
                        ", ".join(model or config.DEFAULT_MODEL for model in models)
                        if any(models) or models[1:] else None,
                        *spent([(ran[model]["harness"], out) for model, out in outs]))
        completed = [turn.result() for turn in ended if not turn.exception()]
        failed = [exc for turn in ended if (exc := turn.exception())]
        found, seen = [], set()
        for row in (row for rows, _, _ in completed for row in rows):
            key = row["path"] in said and (row["path"], row["evidence"]["quote"], row["what"], row["why"])
            if not key or key not in seen:
                found.append(row)
            seen.add(key)
        # what both labs found on a line, side by side
        found.sort(key=lambda row: row["line"] if row["path"] == asks.FILE else math.inf)
        # A failed fetch keeps that project's last commit. A failed turn leaves changes since
        # the older commits to look at, even where other turns found gaps at the newer ones, and
        # a project no check had code of as unseen as it was.
        previous = before["code"] if before else {}
        # "Seen in" applies to every answer, so only name projects all those turns could see.
        fetched = {p: commit for p, commit in pinned.items() if all(p in projects for _, _, projects in completed)}
        commits = previous | fetched
        replies = [reply for _, given, _ in completed for reply in given.items()]
        answers = asks.answered(ask_lines, replies, found, said, before, commits, fetched)
        # where one lab's turn came to nothing the other's word stands, as where only one can run
        incomplete = not found and (answers["gaps"] or not completed or {*todo} - {n for n, _ in replies})
        answers["code"] = previous if before and (failed or incomplete) else commits
        if completed:
            keep(name, json.dumps(answers), launch, "answers")
        if incomplete:
            raise config.Error("; ".join(map(str, failed)) or f"{name} has an ask left with no answer")
        for exc in failed:
            print(f"ak orch check: {exc}", file=sys.stderr)
        digest = fingerprint(owner, planned)
        if not found:
            clean = digest
        missing = {}
        for row in found:
            quote, whats, again = missing.get(row["first"], (row["evidence"]["quote"], {}, False))
            missing[row["first"]] = (quote, {**whats, row["what"]: None}, again or row["again"])
        return [missing[n] for n in sorted(missing)], identity, digest if saved is not None else None
    finally:
        if not asks_only:
            keep(name, clean, launch)


def listing(name, wait=True, suffix=".lock"):
    """Held by the process that brings `name`'s list up to date (`list_asks`)."""
    return config.seat_file_lock(config.seat_file("asks", name).with_suffix(suffix), wait)


def list_asks(name, launch):
    """Bring the list of what seat `name`'s owner asked up to date: one process at a time, and one
    more that waits for it and then reads what was said meanwhile."""
    with ExitStack() as held:
        with listing(name, wait=False, suffix=".next") as in_line:
            if not in_line:
                return
            held.enter_context(listing(name))
        gaps(config.load(), name, launch, asks_only=True)


def check(name, launch):
    """Make the check: what `ak orch check` exits with and prints."""
    started = time.monotonic()
    try:
        with listing(name, wait=False) as free:
            pass
        if not free:
            print(f"ak orch check: waiting for the list of what {name}'s owner asked", file=sys.stderr)
            with listing(name):
                pass        # it saves this check a turn of its own
        missing, identity, digest = gaps(config.load(), name, launch)
    except config.Error as exc:
        return FAILED, str(exc)
    except (OSError, ValueError) as exc:    # a record ak cannot read leaves the seat unchecked
        return FAILED, f"could not check {name}: {exc}"
    history.done_check(name, time.time(), len(missing), checker=identity,
                       seconds=time.monotonic() - started, fingerprint=digest,
                       seat=history.seat_key(launch), asks_once=True)
    if not missing:
        return 0, f"{name}: its work holds everything its owner asked"
    lines = [f"{name}: {len(missing)} thing{'s' if len(missing) > 1 else ''} its owner asked "
             "not in its work"]
    for quote, whats, again in missing:
        words = f'the owner: "{quote}"' + ", open since an earlier check" * again
        lines.append("- " + "\n".join([*whats, words]).replace("\n", "\n  "))
    return GAPS, "\n".join(lines)


def detach(said, work):
    """`work` in a process of its own, forked twice into a session of its own: neither a signal
    to this command's group nor a harness ending its children reaches it, while it stays in the
    seat's scope and ends with it.  It writes to `said` what it says as it goes."""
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
            work()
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


def suite_since(run, state):
    """A line on the whole suite that follows a merge, for a run it has not passed for yet; "" for others."""
    owed = behind.for_run(run, state) or ()
    failed = [(at, line) for line, merge in owed if record.finite_number(at := merge.get("failed_at"))
              and merge["at"] <= at <= time.time()]
    last = ""
    if failed:
        at, line = max(failed)
        last = f", last failed {stamp(at)}"
        if tests := history.suite_reds(line, run, at):
            last += f" in {json.dumps(tests[:10])}" + (f" and {len(tests) - 10} more" if tests[10:] else "")
    return f"whole_suite: not passed since the merge{last}\n" if owed else ""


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
                def work():     # its result after a NUL, which tells it from what it said as it went
                    result = json.dumps(check(name, launch))
                    sys.stderr.flush()
                    said.write(f"\0{result}\n".encode())
                with said, lock:
                    detach(said, work)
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


def asks_line(name, *, start=False):
    """What `ak plan` says of seat `name`'s list (`asks.pointer`).  With `start` it is brought up to
    date in a process of its own, where ak has a conversation of the seat's to read.  A seat ak has
    no record of made none: one kept under its name is of a seat before it."""
    looking = False
    with suppress(OSError, ValueError, config.Error):
        name, launch = config.followed_session(name)
        if not launch:
            return None
        if start and any(names is None or any(map(os.path.exists, names)) for names in (
                plugin.read_by(*seat) for plugin, *seat in notify.conversations_of(name, proof=[]))):
            with open(os.devnull, "wb") as said:
                detach(said, partial(list_asks, name, launch))
            looking = True
    return asks.pointer(name, looking)


def main(argv):
    if len(argv) != 1:
        raise config.Error("usage: ak orch check SEAT")
    name, launch = config.followed_session(config.typed_session(argv[0]))
    try:
        return ask(name, launch)
    except OSError as exc:      # uncaught it would exit 1, which says a gap
        raise config.Error(f"could not check {name}: {exc}") from None
