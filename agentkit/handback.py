"""What a run hands back and to whom.

The result a run writes and the decision it records, the words of a hand-back
and its verdict, the seat a run speaks for and the notice that seat or the
owner gets, the delivery lock that keeps one ending from being told twice, the
project a run files under, the follow-ups a merged run starts, and the recovery
a run offers after a kill or a memory cap.
"""

import codecs
import fcntl
import locale
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from collections import Counter
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime
from pathlib import Path

from . import config, gitcall, hand_in, host, look, notify, orch, plan, prompts, record as run_record, task as taskfile, terminal, transitions, turns, versions


DECISION_MOST = 399     # under 400 characters: one read tells a seat what it decides
RESULT_NAMES = "launch the fix the result names"
UNSAID = "The result says why."     # a decision line's why where not even its first sentence fits
NOTICE_HEADING = "## Seat notice"
NOTICES = f"\n{NOTICE_HEADING}\n\n"     # where result.md's report ends and its saved notices begin
OPENING_END = re.compile(f"\n\n|(?={re.escape(NOTICES)})")   # its blank line, else the notices a torn opening runs into


QUEUED_GRACE = 30               # old launchers did not record the background child's identity




STALL_RESUME_GRACE = 600        # the tick stopped this loop and its resume is on the way; reap
                            # leaves the record alone until then, and the resume adopts it


def followup_place(text):
    """The review's site, independent of its wording: the path a follow-up begins with
    (`hand_in.item_text`, relative to the checkout), every character of it, and its line, so
    `beta app/api.py:1`, `beta*/api.py:1` and `*alpha/api.py:1` are not `alpha...`'s; a path
    this text cannot carry is refused at hand-in (`hand_in.checked`)."""
    site = re.match(r".+?:\d+\b", text)
    if site:
        return site[0]
    return text.splitlines()[0].strip()


def followup_open(state):
    """Whether this fix run is still on its way: running, about to, or resuming itself -- and a
    FAIL on a conflict with main, which the tick parks and resumes (`parkable_conflict`)."""
    return (state.get("state") == "running"
            or (state.get("state") == "queued"
                and (run_record.process_active(state) or state.get("slot_waiting")))
            or (state.get("state") in ("waiting", "waiting_login", "exhausted", "error")
                and transitions.going(state))
            or (state.get("state") == "interrupted" and transitions.loop_death(state)
                and transitions.tick_resumes(state))
            or (state.get("state") == "fail"
                and transitions.parkable_conflict(state, config.RUNS / str(state.get("run_id")))))


def repair_open(state, tip):
    """Whether this repair run holds its command on the target at `tip`.

    The one answer to both "does this red get a repair" and "do its waiters retry": one
    repair per command per tip at a time.  On its way it does, on any tip.  Ended, it holds
    the tip its launch recorded from the probe that found it failing (`repair_tip`) -- never
    one read off its branch later, which a rebase or an aborted integration moves -- unless
    it merged, which moved the target, or found the command passing there (`not needed`).
    Failed, passed unmerged or blocked, it holds that tip for the retry ladder's step past
    its top, from its end: then another repair may try, so a red no model mends costs a
    repair an hour, and never a line that stands still for good.  A target that moved past
    it is a new red.
    """
    return followup_open(state) or (
        state.get("state") in run_record.ENDED and not transitions.delivered(state)
        and state.get("repair_tip") == tip
        and time.time() - (state.get("finished_at") or 0) < turns.TRANSIENT_HOURLY)


def open_followup(state, text, repair=None, tip=None, split=None, check=None, tidy=None):
    """The open run already fixing `text`, or None.

    A review follow-up is the same `check` in the same repository from the same seat: a run
    whose done-when is that command fixes it, whatever its words; any other follow-up is the
    same site of another run's: this run's own are each another defect (`roundloop`), its run
    open (`followup_open`).  A `repair` is the same repository, target and command from any
    seat, open at the target's `tip`: the target is everybody's.  A suite split holds its line
    forever, and its repository while open; a `tidy` its repository while open.
    """
    def candidate(other):
        if other.get("repo") != state.get("repo"):
            return False
        if split:
            return other.get("split_suite")
        # a tidy run's own green landing check is asked for the next one too
        return (other.get("followup") and (tidy or other.get("run_id") != state.get("run_id"))
                and (repair or run_record.not_ended(other) or other.get("state") in run_record.FAILED))

    for directory, other in run_record.matching(candidate):
        if split:
            if other["split_suite"] == split or followup_open(other):
                return directory.name
            continue
        if tidy:
            if other.get("tidy_suite") and followup_open(other):
                return directory.name
            continue
        if (other.get("repair") == repair
                and (repair.get("revert") or repair_open(other, tip) if repair else
                     transitions.launched_session(other) == transitions.launched_session(state)
                     and ((other["followup"].get("check") or "").strip() == check.strip() if check
                          else followup_place(other["followup"]["text"]) == followup_place(text)
                          and other["followup"].get("run") != state.get("run_id"))
                     and followup_open(other))):
            return directory.name
    return None


def started_by(run_dir, item):
    """The fix run this ending already started for `item`, whatever became of it, or None: a
    handoff cut off before its receipt starts no item twice, not even one stopped since."""
    def child(other):
        followup = other.get("followup")
        return isinstance(followup, dict) and followup.get("run") == run_dir.name

    for directory, other in run_record.matching(child):
        if other["followup"].get("text") == item:
            return directory.name
    return None


def followups_handed(run_dir, state, handed):
    """Write the receipt that this ending's list is handed on: onto the record as it stands,
    so nothing written there meanwhile -- a stop, a delivery's mark -- is put back.  Read and
    written under `delivery_lock` too, taken inside the recovery lock as `reap` takes it: a
    delivery's mark lands before the read or after the write, never between them.  Then into
    the result, the one place that names them: a merge's ending, typed or only recorded
    (`routine_ending`), does not."""
    state.update(handed)
    with run_record.recovery_lock(run_dir), delivery_lock(run_dir), \
            run_record.record(run_dir) as current:
        current.update(handed)
    save_result(run_dir, notices=(followup_report(state),))


def retry_command(state):
    """The one command that finishes a PASS whose delivery failed, or None.

    A run that reviewed its work and then could not push it is not over and not a new run's
    job: `ak run merge` picks up exactly where the delivery stopped.
    """
    if (state.get("state") != "pass" or not state.get("merge_failed") or state.get("scratch")
            or state.get("review_pr") or not state.get("repo")):
        return None
    return f"ak run merge {state['run_id']}"


def final_check_line(state, cmds):
    """The run's `final check:` result.md line: what the once-commands came to, and where, and
    the red landing check it has not got past since, however it ended (`deliver.count_landing`)."""
    record = state.get("final_check") or {}
    if red := state.get("landing_red"):
        passed = (final_check_line({**state, "landing_red": None}, cmds) + "; "
                  if record.get("outcome") == "passed" else "final check: ")
        return f"{passed}failed at landing: {red}"
    if record.get("where") == "behind":     # `deliver.land_from_line`
        return "final check: the whole suite follows the merge"
    if record.get("outcome") in ("passed", "failed") and (
            record.get("sha") or record.get("where") in ("round", "landing")):
        sha = f" on {record['sha']}" if record.get("sha") else ""
        where = record.get("where")
        if where == "round":
            rnd = record.get("round")
            loc = f"in round {rnd}" if rnd else "in round"
            return f"final check: {record['outcome']} {loc}{sha}"
        if where == "landing":
            if record.get("tested") and record["tested"] != record.get("tree_sha"):
                return f"final check: {record['outcome']} at landing on tree {record['tested']}"
            return f"final check: {record['outcome']} at landing{sha}"
        if record.get("sha"):
            return f"final check: {record['outcome']} on {record['sha']}"
    if state.get("landing_reds") and state.get("state") == "fail" and "landing_red" not in state:
        return "final check: failed at landing"     # the line's, its repair failed too, by an ak that kept no name
    if not taskfile.group_commands(cmds)[1]:
        return "final check: none (no once-commands)"
    return "final check: not run"


def result_done_when(cmds, state=None):
    """Commands as result.md shows them, including where each once-command ran."""
    record = (state.get("final_check") or {}) if isinstance(state, dict) else {}
    where = record.get("where") or ("landing" if record.get("outcome") else None)
    rnd = record.get("round")
    if where == "round":
        suffix = f"(once, in round {rnd})" if rnd else "(once, in round)"
    elif where == "landing":
        suffix = "(once, at landing)"
    else:
        suffix = "(once)"
    marked = []
    for cmd in cmds:
        bare, once = taskfile.split_once(cmd)
        if once and "(once" not in bare:
            cmd = f"{bare} {suffix}"
        marked.append(cmd)
    return marked


def _decoded(raw):
    """result.md's text, whatever wrote it, its line ends `\n`; its very end is where a write is torn."""
    text = _utf8(raw, final=False)
    if text is None:            # an older ak in another locale may have added some of its lines
        *lines, last = re.split(rb"\r\n?|\n", raw)
        text = "\n".join([*map(_decoded_line, lines), _decoded_line(last, final=False)])
    return re.sub(r"\r\n?", "\n", text)


def _decoded_line(line, final=True):
    """UTF-8, else the locale's encoding as an older ak wrote it, else UTF-8 with what is not replaced."""
    text = _utf8(line, final)
    if text is None:
        try:
            text = codecs.getincrementaldecoder(locale.getencoding())().decode(line, final)
        except (LookupError, UnicodeDecodeError):
            text = codecs.getincrementaldecoder("utf-8")("replace").decode(line, final)
    return text


def _utf8(raw, final):
    """`raw` as UTF-8, else None. Short of `final`, a character cut short at its end is dropped, unless
    all before it is ASCII and its bytes are strictly one whole character of the locale's encoding, as
    an older ak wrote `Café` in ISO-8859-1: a cut `—` there would read as two wrong characters."""
    with suppress(UnicodeDecodeError):
        text = codecs.getincrementaldecoder("utf-8")().decode(raw, final)
        if text.isascii() and (cut := raw[len(text):]):
            with suppress(LookupError, UnicodeDecodeError):
                if len(whole := cut.decode(locale.getencoding())) == 1:
                    return text + whole
        return text
    return None


def _as_saved(text):
    """`text` as `_decoded` reads it back: a path's undecodable bytes as they read, its line ends `\n`."""
    try:
        raw = text.encode("utf-8", "surrogateescape")
    except UnicodeEncodeError:
        raw = text.encode("utf-8", "replace")   # a lone surrogate a saved record can hold
    return _decoded(raw)


def _read_result(run_dir):
    try:
        return (run_dir / "result.md").read_bytes()
    except FileNotFoundError:
        return b""


def _publish(result, raw, text, added=""):
    """result.md, read as `raw`, made `text` then `added`, in UTF-8 whatever the locale: `added`
    appended, as ever, to a UTF-8 file that already reads as `text`, CRLF or not; else all of it
    replaced at once, so a torn or older locale's file becomes one UTF-8 text, a failed write
    leaving the one before."""
    text = _as_saved(text)
    if re.sub(rb"\r\n?", b"\n", raw) == text.encode():
        with result.open("ab") as fh:
            fh.write(_as_saved(added).encode())
    else:
        orch.replace_file(result, _as_saved(text + added).encode())


def _report_text(text):
    """Only appended notices may mark the boundary, even when a report quotes one.
    A final newline can meet the next notice's leading newline to make a blank line."""
    return re.sub(rf"^{NOTICE_HEADING}(?=\n$)", rf"\\{NOTICE_HEADING}", _as_saved(text), flags=re.M)


def _stale_interruption(run_dir, state):
    """Whether an interrupted snapshot has lost authority to replace result.md.

    Must run under `delivery_lock`. Other states may publish before their final record
    is saved; an interrupted snapshot comes from outside the loop and only replaces
    result.md while a readable record still names the same interrupted attempt.
    """
    if state.get("state") != "interrupted":
        return False
    current = run_record.read_state(run_dir)
    return (current is None
            or current.get("state") != "interrupted"
            or current.get("process_identity") != state.get("process_identity")
            or not same_attempt(state, current))


def save_result(run_dir, text=None, *, notices=(), opening=None):
    """Publish a report or save its full notices without a rebuild losing them.

    Build the report before taking the delivery lock: while git reads its diff, the tick
    can deliver a notice. Read its saved section only at publication, under the same lock.
    """
    with delivery_lock(run_dir):
        raw = _read_result(run_dir)
        saved = _decoded(raw)
        if opening is not None:
            saved = _report_text(opening + "\n\n") + "".join(OPENING_END.split(saved, 1)[1:])
        _, boundary, kept = saved.partition(NOTICES)
        if text is not None:
            _publish(run_dir / "result.md", raw, _report_text(text) + boundary + kept)
        elif missing := [part for part in map(_as_saved, notices) if part and part not in kept]:
            _publish(run_dir / "result.md", raw, saved, NOTICES + "\n\n".join(missing) + "\n")
        elif opening is not None:
            _publish(run_dir / "result.md", raw, saved)


def result_opening(run_dir, state, cfg=None, way=...):
    """The full decision or today's heading, under the delivery lock so a newer NOT LIVE wins;
    `way`, what `_way_on` told its report, if it asked."""
    if state.get("merged"):
        saved = _decoded(_read_result(run_dir))
        if saved.startswith("# NOT LIVE "):
            return OPENING_END.split(saved, 1)[0]
    outcome = transitions.delivery(state, cfg)
    decided = decision_line(state, run_dir, outcome, save=False, report=True, way=way)
    if decided:
        return decided
    heading = "BLOCKED" if state.get("state") == "blocked" else outcome
    return f"# {heading} — {state.get('title') or run_dir.name}"


def findings_sat(state):
    """The result's lines saying where each round's blocking findings sat, as ak weighed them:
    what a failed task is split along, the diff stat's files no line names being the rest."""
    sat = [f"- round {entry['round']}: " + ", ".join(
               f"{path} {count}" for path, count in sorted(entry["files"].items(),
                                                           key=lambda item: (-item[1], item[0])))
           for entry in state.get("round_summaries") or [] if entry.get("files")]
    return ["## Where the findings sat", "", *sat, ""] if sat else []


def write_result(run_dir, state, cmds, log=None, cfg=None, relaunch=None):
    """The full result.md.  `log` carries a stop observed while reporting, if any; `relaunch`,
    the command that starts a stopped run over, is its way on should its worktree be gone.

    The state and exit code stay the delivery's -- a merged run is merged -- but nothing
    about a stop is silent: the diff-stat fallback names it, and its remedy is logged.
    """
    wt = Path(state["worktree"])
    reviewer = "no review" if run_record.no_review(state) else state["reviewer"]
    parts = ["", f"VERDICT: {state['verdict']}",
             "no review" if run_record.no_review(state) else
             f"rounds: {run_record.round_shown(state)} of {state['rounds']}"]
    if state.get("scratch"):
        # no branch, no PR, no merge: the files are where this run's work went
        parts += [f"workspace: {wt}",
                  f"executor: {state['executor']}   reviewer: {reviewer}",
                  "", "## Deliverables", gitcall.links(wt)]
    else:
        try:
            stat = gitcall.git(wt, "diff", "--stat", f"{state['base_sha']}...HEAD", check=False) or "(no changes)"
        except gitcall.Stopped as exc:
            # the report never depends on git working -- and a stop is recorded, not swallowed:
            # the diff-stat section names it, and the remedy goes to the log with everything else
            stat = f"(cannot read the diff: {exc})"
            if log is not None:
                _logged(run_dir, log, f"ERROR {exc}")
        except config.Error as exc:
            stat = f"(cannot read the diff: {exc})"   # the report never depends on git working
        parts += [f"branch: {state['branch']}",
                  f"pr: {state.get('pr') or '(none)'}",
                  f"merged: {'yes' if state.get('merged') else 'no'}"]
        if state.get("merge_note"):
            parts.append(f"merge: {state['merge_note']}")
        retry = retry_command(state)
        if retry:
            parts.append(f"retry delivery: {retry}")
        parts += [f"worktree: {state['worktree']}",
                  f"executor: {state['executor'] or '-'}   reviewer: {reviewer}",
                  "", "## Diff stat", "```", stat, "```"]
    if state.get("blocked"):
        parts += ["", state["blocked"], ""]
    parts += ["", "## Done-when", "```", "\n".join(result_done_when(cmds, state)), "```", ""]
    parts += [final_check_line(state, cmds), ""]
    if prompts.base_proof_line(state):
        parts += [prompts.base_proof_line(state), ""]
    # A model's summary need not repeat a stop; a fix started from this result
    # still needs the diagnostic the gate recorded before ending the children.
    try:
        with (run_dir / "log.txt").open(errors="replace") as progress:
            stopped = [line.rstrip().split("] ", 1)[1] for line in progress
                       if re.match(r"^\[\d\d:\d\d:\d\d\] done-when: stopped ", line)]
    except OSError:
        stopped = []
    if stopped:
        parts += ["## Stopped checks", "", "```", *stopped, "```", ""]
    for entry in state["round_summaries"]:
        dw = {True: "done-when passed", False: "done-when failed"}.get(
            entry["done_when"], "done-when not run")
        parts += [f"## Round {entry['round']} ({entry['verdict']}, {dw})", "",
                  entry["summary"], ""]
    parts += findings_sat(state)
    why = state.get("error") or state.get("interruption_reason") or (state["verdict"] != "PASS" and failed_check(state))
    if why:
        parts += ["## Why this run stopped", "", why, ""]
    if state["verdict"] != "PASS" and prompts.overridden_section(state):
        parts += [prompts.overridden_section(state)]
    if state["verdict"] != "PASS" and state["findings"]:
        parts += ["## Reviewer findings", "", prompts.without_followups(state["findings"]), ""]
        if state.get("findings_file"):
            parts += [f"Every one in full: {state['findings_file']}", ""]
    if followup_report(state):
        parts += [followup_report(state), ""]
    if state.get("notes"):
        parts += ["## Notes", "", *("- " + item.replace("\n", "\n  ") for item in state["notes"]), ""]
    if state.get("disputes"):
        parts += ["## Disputes", "", *("- " + item.replace("\n", "\n  ") for item in state["disputes"]), ""]
    with delivery_lock(run_dir):
        if _stale_interruption(run_dir, state):
            return
        gone = _worktree_gone(state)
        way = _way_on(state, run_dir, gone)
        if gone and relaunch:
            parts += [f"relaunch: {relaunch}", ""]
        elif way and state.get("state") != "fail":      # a FAIL's opening names it, and alone is kept current
            parts += [way, ""]
        save_result(run_dir, result_opening(run_dir, state, cfg, way) + "\n" + "\n".join(parts))


def run_project(state):
    """The checkout a run's work belongs to, or None when it belongs to none.

    A run belongs to the checkout its task's `repo:` names, else to its task folder's
    (`task_project`), never to one it merely inherits from where it was launched.  `project`
    is that answer, settled once by the process that launched the run (`preflight`), where a
    relative `repo:` still means something; so the run votes the same while it waits for a slot
    and once it works, whoever reads it from wherever.  A run launched before the field existed
    is read from its task: an absolute `repo:` is that checkout; a relative one is the checkout
    its record says it works in, once it has started, and no vote before, nobody else knowing
    what `.` meant; no `repo:` is its task folder's.  One with no task to read belongs to the
    repository it works on.
    """
    if "project" in state:
        return orch.checkout_of(state["project"])
    try:
        path = config.RUNS / state["run_id"] / "task.md"
        meta = taskfile.parse_task(path)[0]
    except (KeyError, TypeError, OSError, ValueError, config.Error):
        return task_project(state.get("repo"), state.get("task_file"))
    try:
        named = gitcall.repo_line(meta, path)
    except config.Error:
        # a launch refuses such a line, so only a receipt from before that has one, and it
        # never got as far as a project: it has none rather than breaking everyone who reads it
        return None
    if named and not named.is_absolute():
        return orch.checkout_of(state.get("repo"))
    return task_project(named, state.get("task_file"))


def task_project(repo, task_file):
    """The checkout a task belongs to: the repository it works in, else its task folder's.

    A task with no repository belongs to the checkout its task file's folder is named for: an
    orchestrator files a project's tasks under ~/.agentkit/tasks/<project>/, whatever the task
    works in.
    """
    if repo:
        return orch.checkout_of(repo)
    if not isinstance(task_file, str) or not task_file:
        return None
    try:
        parts = Path(task_file).resolve().relative_to((config.HOME / "tasks").resolve()).parts
    except (OSError, ValueError):
        return None
    if len(parts) < 2:
        return None
    return next((checkout for checkout in orch.checkouts()
                 if checkout.name.lower() == parts[0].lower()), None)


def join_session_project(session, runs=None):
    """File a session under the project most of its runs belong to, again at each launch.

    A session filed by hand (`ak orch project`) keeps that project: its job can be one project
    while most of its runs land in another.  Any other session's launched runs vote, each for
    its `run_project` from the moment it is queued; a run belonging to no checkout has no vote
    (`session_vote`).  A tie or no votes keeps the filing.  Returns the project the session
    has after the count.

    `runs` are run records a draw or a tick has already read, and from them only a session
    that still has no project when its turn at the lock comes is filed: a launch's own count,
    taken from disk, is never overwritten by one read before that launch's run was there.
    """
    if not session:
        return None
    try:
        session = config.resolve_session(session)
    except config.Error:
        return None
    # A launch cannot change a manual filing. Check for clears after reading
    # it so we include any queued while the filing was being written.
    if runs is None:
        with look.aside():
            current = config.session_record(session)
        if current and current.get("filed") and not notify.has_pending_clear(session):
            return current.get("repo")
    # One count at a time per session: a count taken before a later launch's run was on
    # disk must not be written after that launch's, or the minority wins until the next.
    with notify.session_lock(session) as session:
        with look.aside():
            record = config.session_record(session)
        if record is None:
            return None
        repo = record.get("repo")
        if not record.get("filed") and (runs is None or not repo):
            repo = session_vote(session, (run_record.read_state(directory) or {} for directory in run_record.run_dirs())
                                if runs is None else runs, repo)
            if repo != record.get("repo"):
                config.update_session(session, repo=repo)
        return repo


def session_vote(session, states, repo=None, resolved=None):
    """The project most of the runs `session` launched, among `states`, belong to.

    `repo` is the project the session has: a tie keeps it, else goes to the first by name,
    and a session none of whose runs votes keeps it too.
    """
    votes = Counter()
    for state in states:
        try:
            if transitions.launched_session(state, resolved) != session:
                continue
        except config.Error:
            continue
        checkout = run_project(state)
        if checkout is not None:
            votes[str(checkout)] += 1
    if not votes:
        return repo
    most = max(votes.values())
    if votes.get(repo) == most:
        return repo
    return min((voted for voted, count in votes.items() if count == most),
               key=lambda voted: (Path(voted).name, voted))


def stamp_origin(state):
    """Stamp this launch's test origin on a run state going to disk, if it has one.

    A run launched while the sink marker is set records the marker's value in
    run.json, so everything that later counts or resumes the run knows it for a suite's --
    the launching seat may be long gone and the reaping process unmarked.
    A run.json without the record is the owner's run and behaves as today: an
    empty stamp writes nothing.
    """
    marker = (os.environ.get(notify.SINK_ENV) or "").strip()
    if marker:
        state.setdefault("notify_sink", marker)
    return state


def redress_seat(session):
    """Rewrite the bar of the seat that launched a run now, not at the next tick or draw.

    A run's step, round and ending are what the bar names, so each one is published the moment
    it happens, through the one writer the tick uses and from the facts already on record: no
    look at the seat's screen.  The writer waits on the seat's lock and on tmux, so the run
    hands it to a `run-shell -b` job on the seats' own server (`publish_seat`) and waits on
    neither.  The handoff times out after a second; the next tick or step repairs a missed
    update.  The job is the server's, not the run's: the run's exit, the stop of its scope and
    its marker sweep leave it be.  A seat tmux has lost, and a legacy one on the user's own
    server, is no target there, so nothing runs for it; nothing here ever raises into the run.

    Every open menu hears of it first, whatever tmux holds: the run touches the one file they
    watch (`config.runs_moved_path`), which takes no lock, so the seat's row moves with its bar
    though the seat's word stays as it was -- a legacy seat's and a gone seat's rows included.
    """
    if not session:
        return
    try:
        config.runs_moved_path().touch()
    except OSError:
        pass   # the next draw's own read, or the menu's timer, catches up
    try:
        # the live install's, whichever version the run is on: its looker is the one up, and no
        # other code writes a bar (`update.publishes`)
        publish = shlex.join([sys.executable, str(versions.live() / "agentkit/looker.py"), session,
                              "", "publish"])
        # silent and always 0: tmux shows a job's output, or its failure, in the seat's pane
        orch.tmux_out("run-shell", "-b", "-t", f"={session}:",
                      orch.tmux_text(f"{publish} </dev/null >/dev/null 2>&1; true"),
                      socket=orch.socket_name(), timeout=1)
    except Exception:  # noqa: BLE001 - the bar is dressing; the run beneath it is what matters
        pass


def redress_run(run_dir):
    """Rewrite this owned run's launching seat asynchronously, following renames.

    Even handing a bar update to tmux can block. A rename keeps this loop's
    process but changes the name to wake; a resume or stop changes the owner or state.
    """
    def redraw():
        try:
            state = run_record.read_state(run_dir) or {}
            session = run_record.text(state, "launched_session")
            pid = os.getpid()
            stat = host.proc_stat(pid)
            if (session and state.get("run_id") == run_dir.name and state.get("state") in run_record.ACTIVE
                    and stat is not None and not stat.exited
                    and _birth(state) == (pid, host.boot_id(), stat.start)):
                redress_seat(session)
        except run_record.StopRequested:
            raise
        except Exception:
            pass     # display only

    try:
        threading.Thread(target=redraw, daemon=True).start()
    except run_record.StopRequested:
        raise
    except Exception:
        pass


def publish_seat(session, read=None):
    """`redress_seat`'s job: that seat's bar, if tmux still holds it on agentkit's own server.
    The warm looker hands over how it `read`s the runs (`looker.take`): a fresh Python takes
    seconds and half a gigabyte to read them all, and every step of every run sends one here.
    Under the lock of that very name, which a rename of the seat takes: a rename between finding
    the seat and announcing it would write its seat file back under the name it retired.

    A burst of a run's moves sends one job per move, and each would read the seat again in turn.
    Each move empties the name's lock file, its mark of a move nobody has read, and the one
    publisher waiting for the name covers the rest, which leave at once.  It gives up its place
    and marks the file read before reading, so a move during its read or announcement, failed or
    not, takes a turn of its own, and a publisher whose turn finds the mark has nothing to read.
    The line only spares readings: a publisher the disk or its descriptors refuse a step of it
    reads under the name lock alone, as before the line, and a mark it cannot read or write
    costs a reading, never a move.
    The place is no seat lock file (`config.SEAT_LOCK_SUFFIXES`): the collector holds one a
    moment to test it, and a publisher would take that hold for another in line.  So cleanup
    may remove it while held, and the next publisher waits as well; the mark, in a lock nothing
    removes while held or written to in the last day, still leaves one reading.  The place's
    name is the name lock's length, so it fits."""
    from . import watch  # here, not at the top: it reaches run
    session = config.normalize_session(session)
    mark = config.notify_path(session).with_suffix(".lock")    # `notify.name_lock`'s file
    config.ensure_dirs()
    with ExitStack() as held:
        named = False
        try:
            with suppress(FileNotFoundError):     # none yet: the name lock makes it empty
                os.truncate(mark, 0)
            with config.seat_file_lock(mark.with_suffix(".next"), wait=False) as in_line:
                if not in_line:
                    return
                named = held.enter_context(notify.name_lock(session))
        except OSError:
            if not named:       # a place failing to close leaves the name held, and it holds
                held.enter_context(notify.name_lock(session))
        else:
            with suppress(OSError):
                if mark.stat().st_size:
                    return
                mark.write_bytes(b"read\n")
        seat = orch.find(session)
        # that seat alone: `find` falls back to the name's slug, another seat's lock
        if (seat is not None and config.normalize_session(seat["name"]) == session
                and orch.on_own_server(seat)):
            watch.announce_state(seat, read=read)


def seat_tallies(records, now=None):
    """What the runs each seat launched add up to: {seat: (running, needing him, merged)}.

    `running` is the runs still going of their own accord -- `going`, the same test the
    seat row's own reason counts, so `1 running` on the row and `1 running` in this tally can
    never disagree about a run parked on a window; the second figure is the endings still his
    -- menu.v5o_needs_look, again the test the row's reason reads; `merged` the merges of the
    last gc.GC_AGE.  From records already
    read, so the menu draws its rows and lists its runs from one pass over run.json, and
    read-only: nothing here reaps or writes.  A seat that launched nothing is not in the answer
    at all, and a record whose seat cannot be resolved counts for nobody.
    """
    from . import gc  # here, not at the top: it reaches run
    from . import menu
    now = time.time() if now is None else now
    states = list(records)
    index = transitions.supersession_index(states)
    found = {}
    for state in states:
        try:
            seat = transitions.launched_session(state)
        except config.Error:
            continue
        if not seat:
            continue
        counts = found.setdefault(seat, [0, 0, 0])
        if transitions.going(state):
            counts[0] += 1
        elif menu.v5o_needs_look(state, None, index, now):
            counts[1] += 1
        elif state.get("merged"):
            finished = state.get("finished_at") or state.get("started_at")
            if isinstance(finished, (int, float)) and now - gc.GC_AGE <= finished <= now:
                counts[2] += 1
    return {seat: tuple(counts) for seat, counts in found.items()}


def notice_title(state):
    """The run's title for the notice, with every path token dropped.

    A word carrying `/` or `~` is a path, and a path on this line is the worst of both: long
    enough to push the rest off it, and useless on the phone that reads it.  result.md has the
    paths, and `ak run status` names result.md.
    """
    words = (state.get("title") or state.get("run_id") or "agentkit run").split()
    return " ".join(word for word in words if "/" not in word and "~" not in word)


@contextmanager
def launcher_world(session):
    """Look for that seat in either world that may hold it, and act in the one that found it.

    Yields whether anybody is in it.  Finding the seat and typing into it have to happen in
    the same environment: a lookup that only succeeded with the suite's redirect lifted would
    otherwise be followed by a send that puts the redirect back and aims at the wrong server.
    See `launcher_watched` for why the inherited lookup always goes first.  Read-only either
    way: no seat is made, killed or attached, and the environment is always put back.
    """
    if orch.watching(session):
        yield True
        return
    dropped = {}
    for key in (orch.SOCKET_ENV, "TMUX_TMPDIR"):
        if key in os.environ:
            dropped[key] = os.environ.pop(key)
    try:
        yield orch.watching(session)
    finally:
        os.environ.update(dropped)


def launcher_watched(session):
    """Whether the seat that launched this run is still up, in either world that may hold it.

    The run inherits its launcher's environment, and a suite running inside a live seat
    points the seat lookup at servers of the suite's own ($AGENTKIT_TMUX_SOCKET and
    $TMUX_TMPDIR, the isolation check 0 of tests/smoke.sh requires): asking only there
    mistakes a live launcher seat for a gone one, and a run nobody orphaned reports an
    orphan.  But $TMUX_TMPDIR is also legitimately set (orch.job_env keeps it precisely
    so a child reaches the same servers), so the inherited lookup -- which keeps it --
    always goes first and its answer stands: the redirect is lifted for a second lookup
    only when the first already missed, which is exactly the suite's shape.  Read-only
    either way: no seat is made, killed or attached.
    """
    with launcher_world(session) as live:
        return live


def handback_verdict(state, outcome):
    """The words a hand-back line may carry about how a run ended, `outcome` its `transitions.delivery`.

    `PASS merged`, `PASS delivered`, `NOT MERGED`, `DONE`, `FAIL`, `BLOCKED`, `ERROR` -- the delivery outcome, not
    the review verdict, because what the orchestrator decides next turns on where the work
    went and not on what the reviewer thought of it.
    """
    if state.get("state") == "not_needed":
        return "DONE"
    if state.get("state") == "blocked":
        return "BLOCKED"
    if state.get("state") == "error":
        return "ERROR"
    if not outcome.startswith("PASS"):
        return "FAIL"
    return "PASS merged" if state.get("merged") else "PASS delivered" if state.get("scratch") else "NOT MERGED"


def after_rounds(count):
    return f"after {count} round{'' if count == 1 else 's'}"


def handback_reason(state, outcome=None, whole=False):
    """The one line after the verdict: why it ended that way, in the run's own words, from `outcome`,
    its `transitions.delivery`, as the verdict was.  `whole` is `decision_line`'s: uncut, a FAIL's
    first finding alone, and none of what it says itself."""
    most = None if whole else 300
    if state.get("state") == "not_needed":
        return " ".join((outcome or transitions.delivery(state)).split())
    if state.get("state") in ("blocked", "error", "waiting"):
        return " ".join((state.get("error") or "no reason was recorded").split())[:most]
    # A memory-cap death is the whole news: rounds and findings say nothing about a
    # run the kernel stopped before it could finish a turn.
    cap_line = " ".join((state.get("error") or "").split())
    if cap_line.startswith("killed: memory cap"):
        return cap_line[:most]
    if state.get("state") not in run_record.ENDED and transitions.needs_recovery(state):
        # an interruption, or a stop no window will lift: what stopped it is the whole news,
        # and rounds and findings say nothing about a run that never reached its verdict.  A
        # resumed attempt that did reach one is an ending, `recovery_pending` or not, and says
        # what every other ending says.  Its own full stop goes: the line puts one after it.
        return " ".join(transitions.recovery_reason(state).split()).rstrip(".")[:most]
    word = outcome or transitions.delivery(state)
    if word.startswith("PASS, not merged: "):
        reason = word[len("PASS, not merged: "):]
        retry = retry_command(state)
        return f"{reason}; retry delivery: {retry}" if retry and not whole else reason
    if word.startswith("PASS"):
        return state.get("pr") or word[len("PASS, "):]
    # a FAIL hands back what the next step turns on: the rounds it spent and why they did
    # not pass -- the findings themselves, or the check still failing
    spent = len(state.get("round_summaries") or [])
    after = "" if whole else f"{after_rounds(spent)}, "
    review = state.get("review") if isinstance(state.get("review"), dict) else {}
    if review_failed(state):
        rows = hand_in.Review(state["review_records"]).findings
        if whole and rows:
            return f"{rows[0]['path']}:{rows[0]['line']} - {rows[0]['what']}"   # its claim; the result has its proof
        said = " ".join("\n".join("- " + hand_in.item_text(row) for row in rows).split())
        if len(said) <= 600:
            return f"{after_rounds(spent)}, open findings: {said}".rstrip(".")
        # a line cut short must not read as the whole list: a fix of what it shows alone
        # spends the next round on the rest, so it names the reviewer's whole report
        count = f"{len(rows)} open findings" if len(rows) != 1 else "1 open finding"
        where = state.get("findings_file")
        whole = f" (every one in full: {where})" if where else ""
        return f"{after_rounds(spent)}, {count}, cut short here{whole}: {said[:600]}".rstrip(".")
    # else a PASS the loop overrode says why it did, and a check still failing names its line
    why = "; ".join(filter(None, (review.get("overridden"), failed_check(state))))
    if why:
        return f"{after}{why}".rstrip(".")
    return " ".join((state.get("merge_note") or state.get("error")
                     or "no reason was recorded").split())[:most].rstrip(".")


def review_failed(state):
    """Blocking records distinguish a reviewer FAIL from a PASS the loop overrode."""
    return hand_in.Review(state.get("review_records") or []).verdict == "FAIL"


def failed_check(state):
    """The check a FAIL whose review passed still has failing, as the hand-back says it.

    The final check first, by the line `first_failure` read off it, else by the one its gate
    recorded; then the round's own done-when.  None when no check is failing.
    """
    history = state.get("done_when_failure")
    history = history if isinstance(history, dict) else {}

    def first(gate):
        for cmd, said in history.get(gate) or []:
            return f"`{cmd}` \u2014 {said}" if said else f"`{cmd}`"
        return None

    record = state.get("final_check") if isinstance(state.get("final_check"), dict) else {}
    if record.get("outcome") == "failed":
        where = record.get("where")
        if where == "round":
            rnd = record.get("round")
            loc = f"in round {rnd}" if rnd else "in round"
            log = f"see round-{rnd}/once.log" if rnd else "see once.log"
            return (f"the final check failed {loc}: "
                    + (record.get("line") or first("once") or log))
        if where == "landing":
            return ("the final check failed at landing: "
                    + (record.get("line") or first("once") or "see final-check.log"))
        return ("the final check failed: "
                + (record.get("line") or first("once") or "see final-check.log"))
    if first("every"):
        return f"the done-when failed: {first('every')}"
    return None


def planned_followups(state):
    """The review follow-ups a merge of an earlier ak handed to its seat's plan, as the
    ending's sentence about them: those it handed to fix runs, whose deferred lines
    leave the plan at its next verification (`plan.handed_off`), the lines that are the seat's
    own to build, and the lines its plan refused."""
    entries = state.get("followup_plan") or []
    planned = [entry for entry in entries if "refused" not in entry]
    deferred = [entry["outcome"] for entry in planned if entry.get("deferred")]
    owed = [entry["outcome"] for entry in planned if not entry.get("deferred")]
    refused = [f"{entry['outcome']} ({entry['refused']})" for entry in entries
               if "refused" in entry]
    return ((f"Review follow-ups handed to fix runs: {'; '.join(deferred)}. " if deferred else "")
            + (f"Review follow-ups now in your plan, yours to build: {'; '.join(owed)}, each "
               "checked by the reviewer's probe until its fix is on the default branch or "
               "`ak plan check N` puts your own test in its place. " if owed else "")
            + (f"Review follow-ups your plan refused, yours to judge: {'; '.join(refused)}. "
               if refused else ""))


def followup_report(state):
    """Keep everything a compact seat notice refers to in the run's result."""
    parts = []
    if state.get("followups"):
        parts += ["## Follow-ups", "",
                  *("- " + item.replace("\n", "\n  ") for item in state["followups"]), ""]
        if state.get("followup"):      # `start_followups`
            parts += ["A fix run's follow-ups start no run and add no line to your plan.", ""]
    if state.get("followup_plan"):
        parts += ["## Follow-up plan", "", planned_followups(state).strip(), ""]
    if state.get("followup_runs"):
        parts += ["## Fix runs", "", *("- " + name for name in state["followup_runs"]), ""]
    return "\n".join(parts)


def seat_notice(line, state, run_dir, brief, action="Decide the next step.", save=True):
    """A run line that fits stays unchanged; otherwise its files carry the whole news.

    Use the bound of a typed line (`watch.too_long`), including its byte limit, after every addition to the
    line. Never type even the compact form unless that bound accepts it and its full notice
    and follow-ups have been saved in result.md, including for an older pending ending.
    Without `save` the caller leaves that to whoever holds the delivery lock (`look_line`).
    """
    from . import watch  # here, not at the top: it reaches run
    if not watch.too_long(line):
        return line

    result = run_dir / "result.md"
    where = config.tilde(result)
    report = result.name
    parts = [brief, f"Result: {where}."]
    count = len(state.get("followups") or [])
    if count:
        parts.append(f"{count} review follow-ups in full in {report}.")
    parts.append(action)
    if line.endswith(watch.FRESH_NOTE):
        parts.append(watch.FRESH_NOTE.lstrip("; "))
    compact = " ".join(parts)
    refusal = watch.too_long(compact)
    if refusal:
        raise config.Error(refusal)
    if save:
        save_result(run_dir, notices=(line, followup_report(state)))
    return compact


def already_handed_back(state):
    """Whether this ending -- and not an earlier attempt's -- has already been handed back.

    `handed_back` is when the line was typed.  A run that reached its ending after that was a
    later attempt, whose own ending nobody has heard, whatever mark a resume failed to clear
    left behind: `clear_delivery` drops it on every new attempt, and this is the belt under
    that.  An undated mark from an older record is taken at its word.
    """
    said = state.get("handed_back")
    if not isinstance(said, (int, float)) or isinstance(said, bool):
        return bool(said)
    if not run_record.finite_number(said):
        return False
    ended = next(filter(run_record.finite_number,
                        (state.get("finished_at"), state.get("interrupted_at"))), None)
    return ended is None or said >= ended


def undelivered(state):
    """Whether this ending waits for its seat to hear it: deferred and not handed back."""
    return bool(state.get("handback_pending") and not already_handed_back(state))


def waits(state):
    """Whether this ending waits for its seat's next quiet prompt: undelivered, and its line not
    already on its way (`handback_typed`)."""
    return undelivered(state) and not state.get("handback_typed")


def _heard(state):
    return state.get("state") == "stopped" or already_handed_back(state) or state.get("reported")


def owes_ending(state):
    """Whether this ending still has to be said, and nothing has said it.

    `handed_back` is the orchestrator having been told and `reported` is the ending having
    been settled without it -- nothing left of its seat to tell, or the runs list handing
    a gone seat's ending over when he opened it.  An ending with neither has been heard by
    nobody -- a resumed attempt that ended carries no pending flag at all, because `reap`
    leaves an ending to `announce` -- so the tick keeps offering it until one of them is true.
    Which is why no pending flag is consulted here: one is how a delivery says it has not
    happened yet, and having happened is the only thing that stops the offer.

    An acknowledgement is not one of those.  Opening a run in `r` or naming it to `ak run
    status` marks it looked at, which settles it for the menu and for him -- but the owner is
    never the fallback for a run that did not work out, so him having glanced at it cannot be
    what the orchestrator was owed.  The hand-back still goes.

    A `stopped` run owes nothing at all: the stop was deliberate, so there is no ending
    to hand back and no card to send.

    An error the tick will retry owes nothing either: the retry is the next step, and
    saying "decide the next step" every hour for a run that resumes itself is the
    person being needed when they are not.  The stamp going away -- the worktree
    gone, the task unparsable -- is what starts the telling again.
    """
    if state.get("state") == "error" and transitions.going(state):
        return False
    return state.get("state") in run_record.ENDED and not _heard(state)


def clear_delivery(state):
    """Forget what the last attempt's ending said: this one owes an ending of its own.

    A resume and a delivery retry both carry the old record forward, and its delivery marks
    with it.  Left there, a `handed_back` from the attempt before would make every later tick
    skip the new ending as already said; a `recovery_notified` would make the next
    interruption keep quiet because an earlier one had already spoken; and `reported` would
    fold the new ending out of the menu.  Every one of them is the last attempt's word.
    """
    for key in ("handed_back", "handback_pending", "handback_typed", "handback_note",
                "handback_wait_reason", "recovery_notified"):
        state.pop(key, None)
    state["reported"] = False
    return state


@contextmanager
def delivery_lock(run_dir, wait=True, *, create_only=False):
    """The one delivery an ending gets, held from deciding to say it until it is said.

    The loop that finished a run and the `ak watch` tick that found it unheard can both be
    holding a snapshot of the same ending.  Without this they both type the line and then
    write their own snapshot back, one of them over the other's marks, and the seat reads the
    ending twice.  Its own file, apart from the recovery lock: `reap` already holds that one while it
    calls down to here.

    Reentrant within a thread, and counted here because flock is not: `mark_delivery` takes it
    for every write it makes, and `hand_back` holds it across the whole decision the write is
    the end of.  Yields whether it is held: without `wait`, False when another holds it.
    What `run_record.after_release` was given runs once the outermost hold lets go.  With
    `create_only`, fail if another caller already created the lock file.
    """
    held, mine = run_record.held_locks(), f"{run_dir}/{run_record.DELIVERY_LOCK}"
    if mine in held:
        if create_only:
            raise FileExistsError(mine)
        yield True
        return
    finish = None
    try:
        with open(mine, "x" if create_only else "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
                return
            held[mine] = None
            try:
                yield True
            finally:
                finish = held.pop(mine)
    finally:
        if finish:
            finish()


def same_attempt(state, record):
    """Whether these two are the same attempt of a run, and not one either side of a resume.

    A resume keeps the directory and the id and carries the record forward: a new process owns
    it, and the ending it had is cleared.  A snapshot from before that is about an attempt
    nobody is waiting on any more, so nothing it decided may be written to the one running now
    -- an old `handed_back` would silence the new ending for good, and an old `pending_inbox`
    clear would lose the new question.  Whose process it is and when it ended are what tell
    them apart; a record with neither, as an old receipt or a fixture has, is its own attempt.
    """
    return state.get("pid") == record.get("pid") and all(
        run_record.same_timestamp(state.get(key), record.get(key))
        for key in ("finished_at", "interrupted_at"))


def _apply_marks(state, marks):
    for key, value in marks.items():
        if value is None:
            state.pop(key, None)
        else:
            state[key] = value


def mark_delivery(run_dir, state, *, merge_seat=None, only_if=None, **marks):
    """Write what a run still owes somebody onto the record as it stands, and nothing else.

    Never the caller's whole snapshot: two processes can be holding one each, and a whole
    save would put the older one back over the newer's marks -- including the `handed_back`
    that is the only thing stopping a second line.  The read and the write are one stretch
    under the record's write lock, so no write can land between them either, and the record
    has to still be the attempt the caller decided about -- see `same_attempt` -- or nothing
    is written at all.  A mark given as None is removed; `pending_inbox`, the merge question a
    run still owes the inbox, is written the same way and for the same reason.  The caller's
    own copy is updated too, so what it does next reads what the record says.  False when the
    record had moved on and the marks were dropped.  A NOT LIVE notice sent to `merge_seat`
    settles the merge only if that seat launched it, never restoring a lost record.  With
    `only_if`, the write lands only when `only_if(current)` holds under the write lock.
    """
    def onto(current):
        if only_if is not None and not only_if(current):
            return None
        if merge_seat is not None:
            if not current or not current.get("merged") or any(
                    current.get(key) != state.get(key) for key in (
                        "run_id", "process_identity", "pr", "delivery_sha", "merge_sha")):
                return None
            try:
                # The seat can be renamed while its Enter is confirmed.
                seat = config.resolve_session(merge_seat)
                resolved = {merge_seat: seat}
                if (transitions.launched_session(state, resolved) != seat
                        or transitions.launched_session(current, resolved) != seat):
                    return None
            except config.Error:
                return None
        if current is None:
            current = dict(state)
        elif not same_attempt(state, current):
            return None
        _apply_marks(current, marks)
        _apply_marks(state, marks)
        return current

    with delivery_lock(run_dir):
        # Past `save_state`'s guard on purpose: these are endings a stop always
        # refuses, so no stop can race them, and this lock plus that one in this
        # order would invert the order `reap` takes them in.  See `save_state`.
        return run_record._write_state(run_dir, state, run_record.DELIVERY_TEMP, onto=onto)


ROUTINE_NOTE = "routine ending: recorded, not typed"
PRINTED_NOTE = "refused at launch: printed where it was asked, not typed"


def printed_at_launch(run_dir, state, log):
    """A launch refused by the `ak run` its seat typed: that command printed the refusal and
    exited 2 where the seat reads it, so the ending is recorded as handed back -- typed in as
    well, it would open a turn for news the seat already read, and the tick would offer it
    again until it was."""
    if transitions.launched_session(state) and mark_delivery(
            run_dir, state, handed_back=time.time(), reported=True, handback_note=PRINTED_NOTE,
            handback_pending=None, handback_typed=None, handback_wait_reason=None):
        log(f"run {run_dir.name} {PRINTED_NOTE}")


LOOKED_NOTE = "read by its seat's own ak run status or ak wait: printed there, not typed"


def _look_owed(state):
    return (not state.get("handback_typed")
            and (waits(state) or state.get("handback_note") == ROUTINE_NOTE
                 or state.get("live_note") == ROUTINE_NOTE
                 or not state.get("live_typed") and live_owed(state)))


def look_line(run_dir, state):
    """The hand-back line its own seat's `ak run status <id>` prints, as does its `ak wait`
    refused on that ended run, or None.  A long line's full notice is saved to result.md under
    the delivery lock (`seat_notice`), taken here without waiting and released before the look
    prints: one held elsewhere is the tick handing this ending back now, saving that notice
    itself."""
    if not _look_owed(state):
        return None
    try:
        with delivery_lock(run_dir, wait=False) as held:
            return handback_line(state, run_dir, save=held,
                                 live=bool(state.get("merged") and state.get("live_at")
                                           and not state.get("live_typed")))
    except (config.Error, OSError):
        return None     # left waiting: the tick types it at the seat's next quiet prompt


def printed_at_look(run_dir, state):
    """An ending its own seat's `ak run status <id>` or `ak wait` has just printed, the line
    the tick would type: the seat read it there, so it is recorded as handed back, as
    `printed_at_launch` records a refusal -- typed in as well, it would be news the seat had
    already acted on (28 Oct).  A recorded routine ending is read here too.  Only while this
    attempt still owes that look (`_look_owed`).  Never waits for the lock: one held elsewhere
    is the tick typing that ending now, so it is left to it, and the seat may read it twice."""
    with delivery_lock(run_dir, wait=False) as held:
        said = held and run_record.read_state(run_dir)
        if said and same_attempt(state, said) and _look_owed(said):
            live = {}
            # Health can land between printing the snapshot and marking this look.
            if (state.get("merged") and state.get("live_at") == said.get("live_at")
                    and state.get("live_at") and not state.get("live_typed")
                    and not said.get("live_typed")):
                live = {"live_notified": time.time(), "live_note": LOOKED_NOTE}
            mark_delivery(run_dir, said, handed_back=time.time(), reported=True,
                          handback_note=LOOKED_NOTE, handback_pending=None,
                          handback_wait_reason=None, **live)


def seat_owes_nothing(state):
    """Whether the launching seat owes no work (`stop.owed`): then both the delivery and its
    change going live are recorded, never typed.  A seat owing work hears them where a move
    waits on them (`ends_wait`), or in its next prompt's context (`rides`)."""
    from . import stop  # here, not at the top: they reach run
    session = transitions.launched_session(state)
    return not (session and stop.owed(session))


def routine_ending(state, records=None):
    """A delivery recorded, never typed: a repair, a seat owing nothing, or no move waiting
    on it and no prompt context to ride.  Repairs' parked runs retry by themselves; their
    going live may still end a seat's wait.  Delivery already settled its plan checks
    (`settle_delivered_line`), so a check still failing is work the seat owes.  Any ending of
    an ordered job's task is recorded too: the job's one line says it (`job.in_order`), and so
    is a review follow-up's fix run that blocked or failed its rounds, which nothing takes up
    again (`transitions.parkable_conflict`).  Read only."""
    from . import job as jobs  # here, not at the top: it reaches run
    # The owner, 18 Nov 2026: fixing old defects along the way is wanted, but a reviewer must
    # not be "adding task after task and making sessions run forever".  ak started the fix run,
    # never its seat, so a fix that did not land is not the seat's to decide.
    spent = len(state.get("round_summaries") or []) >= (state.get("rounds") or 0)
    if jobs.in_order(state) or (
            transitions.run_kind(state) == "follow-up" and not state.get("tidy_suite") and (
            state.get("state") == "blocked" or (state.get("state") == "fail" and spent))):
        return True
    if not transitions.delivered(state):
        return False
    return (bool(state.get("repair")) or seat_owes_nothing(state)
            or not (_can_ride(state) or ends_wait(state, records)))


def _other_going(state, records=None):
    session = transitions.launched_session(state)
    if records is None:
        # In a pass, filter the frozen run snapshot once; re-resolve its going runs by seat each
        # call so a mid-pass rename of a recordless seat still matches its running work.
        records = (look.once("going runs", lambda: [
            pair for pair in run_record.runs() if transitions.may_be_going(pair[1])])
            if look.passing() else run_record.matching_or_snapshot(transitions.may_be_going))
    else:
        # A supplied census can include every archived run. Resolving a seat reads its record.
        records = (pair for pair in records if transitions.may_be_going(pair[1]))
    return [other for _, other in transitions.runs_by_seat(records).get(session, [])
            if other.get("run_id") != state.get("run_id") and transitions.going(other)]


def _unserved_line(session, going):
    served = {other.get("plan_line") for other in going}
    try:
        for line in plan.lines(session):
            if plan.is_open(line):
                found = plan.LINE.match(line.strip())
                if not found or plan.link(found) not in served:
                    return True
    except config.Error:
        return True     # an unread plan proves no line served
    return False


def _wait_facts(state, run_dir=None):
    return (state.get("run_id") or (run_dir and run_dir.name),
            state.get("pr"), state.get("review_pr"))


def _with_fresh(line, session, state, run_dir):
    from . import watch  # here, not at the top: it reaches run
    if fresh := watch.started_fresh(session, *_wait_facts(state, run_dir)):
        return seat_notice(line.rstrip(".") + fresh, state, run_dir,
                           f"run {run_dir.name} ended.")
    return line


def ends_wait(state, records=None):
    """Whether a delivery or its going live wakes a seat owing work, after its plan checks:
    its `ak wait` names this run or PR, no other run of its is going, or it owes a line none
    of those runs serves.  A missing `plan_line` serves nothing.  Read only, from `records`
    where the caller has a census; this delivery's own older record is never another run."""
    from . import watch  # here, not at the top: it reaches run
    session = transitions.launched_session(state)
    if watch.waited_on(session, *_wait_facts(state)):
        return True
    going = _other_going(state, records)
    return not going or _unserved_line(session, going)


def merge_waits_for_live(state, records=None):
    """Hold a wake for health, except work to launch beside the seat's other going runs.

    A line already in the composer keeps its Enter; merges riding a prompt start no turn.
    """
    from . import watch
    if state.get("handback_typed") or not watch.awaiting_live(state):
        return False
    going = _other_going(state, records)
    return not going or (not _unserved_line(transitions.launched_session(state), going)
                         and ends_wait(state, records))


def _can_ride(state):
    # With prompt context, a delivery either wakes the seat or rides. Only choosing
    # between those needs a census of its other runs.
    record = config.session_records().get(transitions.launched_session(state))
    return bool(record) and orch.seat_plugin(record).prompt_context


def rides(state, records=None):
    """Whether a routine line of this run -- its ending that is typed (`ending_rides`), or its
    change going live, whatever run it is (`watch.after_merge_health`) -- rides on its seat's
    next prompt (`riding`): nothing in it is the seat's to decide, and it does not end the
    seat's wait (`ends_wait`), so it starts no turn and wakes no seat.  Only where the seat's
    harness hands a prompt context at all: elsewhere it is recorded.  Read only: it
    runs nothing."""
    return _can_ride(state) and not ends_wait(state, records)


def ending_rides(state, records=None):
    """Whether this run's ending rides (`rides`): a merge, or a `not needed`, typed today --
    not a routine ending (`routine_ending`), recorded and never typed -- and not a line already
    in the composer for its Enter (`handback_typed`), which is the typed path's."""
    return (transitions.delivered(state) and not routine_ending(state, records)
            and not state.get("handback_typed") and rides(state, records))


def live_owed(state, records=None):
    """Whether its seat still has to hear that this merged change is live, by waking for its
    next move (`ends_wait`) or in its next prompt's context (`rides`); otherwise recorded, as
    is that of an ordered job's task (`job.in_order`)."""
    from . import job as jobs  # here, not at the top: it reaches run
    return bool(state.get("merged") and state.get("live_at") and not state.get("live_notified")
                and not seat_owes_nothing(state) and not jobs.in_order(state)
                and (_can_ride(state) or ends_wait(state, records)))


def carries_live(state, records=None):
    """Whether this run's hand-back carries its change gone live after it, in its one line
    (`hand_back`): its ending is still to be said, and no live notice waits in a composer but
    in that line, whose mark is then both lines' (`live_typed`).  A prompt the line starts
    passes over this run, whose lock the typing holds (`riding`), so a live notice typed alone
    there would reach the seat before its merge."""
    return (owes_ending(state) and live_owed(state, records)
            and state.get("live_typed") == state.get("handback_typed"))


def settle_delivered_line(state, log):
    """A run that delivered -- merged, or found its fix not needed -- runs its seat's plan
    checks once, as it ends (`plan.verify_delivered`), so a line its merge proved ticks before
    the seat hears of it, and a plan it finished reads done (`plan.finished`) with nobody
    declaring it -- unless another process verifies: that one runs again for this delivery
    once it lets go, the lines ticking then, and this ending goes on to its follow-ups."""
    session = transitions.run_session(state)
    if not (session and transitions.delivered(state)):
        return
    try:
        plan.verify_delivered(session)
    except (config.Error, OSError) as exc:
        log(f"WARN could not check {session}'s plan: {exc}")


def finish_typed(session, mark, log, cfg=None):
    """Whether nothing ak typed is left unsent in that seat's composer.

    A routine ending types nothing, but a line an earlier pass typed and never saw sent
    (`mark`, the receipt `watch.type_at_prompt` hands back) gets its Enter as that pass's
    would: left there, it would hold every later line back as the owner's draft.  A seat
    gone, down or reopened since holds no such line.
    """
    from . import watch  # here, not at the top: it reaches run
    if not (isinstance(mark, dict) and mark.get("line")):
        return True
    with launcher_world(session) as live:
        seat = orch.find(session) if live else None
        if not (watch.after_merge_live(seat) and seat.get("created") == mark.get("seat")):
            return True
        return watch.type_at_prompt(seat, mark["line"], log, cfg=cfg, typed=mark)


def _systemctl_fields(unit):
    """(Result, ControlGroup, OOMPolicy) for `unit`, or (None, "", "") when the manager
    cannot be asked.

    A unit it does not have is an empty Result, not a failure to ask: the caller
    tries the other suffix.  The labelled properties are parsed by name because
    `--value` does not promise the order they were requested in.
    """
    # Stopping the scope loses its Result. Give a failed query one more
    # chance within the same deadline before treating the run as interrupted.
    deadline = time.monotonic() + 5
    for _ in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, "", ""
        try:
            proc = subprocess.run(
                ["systemctl", "--user", "show", unit, "-p", "Result", "-p", "ControlGroup",
                 "-p", "LoadState", "-p", "OOMPolicy"],
                capture_output=True, encoding="utf-8", errors="replace",
                env=orch.bus_env(), timeout=remaining)
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0:
            break
    else:
        return None, "", ""
    fields = {}
    for line in proc.stdout.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip()] = value.strip()
    if fields.get("LoadState") == "not-found":
        return "", "", ""
    return fields.get("Result", ""), fields.get("ControlGroup", ""), fields.get("OOMPolicy", "")


def _scope_oom_probe(state):
    """(systemd Result, oom_kill count) for the run's scope.  Either witness is enough.

    A scope that goes on past a kill (OOMPolicy=continue) counts none: the kill ended one
    process, and a loop dead in it later died of something else.
    """
    result, kills = "", 0
    for unit in turns._scope_units(state.get("scope")):
        shown, cgroup, policy = _systemctl_fields(unit)
        if shown is None:
            continue
        if policy != "continue":
            kills = max(kills, host._oom_kill_count(cgroup))
        if shown:
            result = shown
        if result == "oom-kill" or kills:
            return result, kills
    return result, kills


def memory_cap_reason(state, probe=None):
    """The memory-cap line when this scope was ended by its own cap, else None.

    A run that was not given a cap cannot have been killed by one, and a plain
    start has no scope to ask.  `probe` returns the unit Result and the oom_kill
    count so a test never asks the real manager.  Anything unreadable is not a
    memory kill: a dead loop with no witness stays the interruption it always was.
    """
    cap = state.get("memory_cap_mb")
    if type(cap) is not int or cap <= 0 or not turns.scope_is_real(state.get("scope")):
        return None
    probe = _scope_oom_probe if probe is None else probe
    try:
        result, kills = probe(state)
    except (OSError, subprocess.SubprocessError, TypeError, ValueError):
        return None
    if result == "oom-kill" or (type(kills) is int and kills > 0):
        return turns.memory_cap_line(cap)
    return None


def free_run_dir(slug):
    """The run directory this minute's stamp and `slug` name, `-2`, `-3` on where it is taken."""
    name = f"{datetime.now():%Y%m%d-%H%M}-{slug}"
    directory = config.RUNS / name
    number = 1
    while directory.exists():
        number += 1
        directory = config.RUNS / f"{name}-{number}"
    return directory


def launch_line(run_id, title, executor, reviewer, *, self_review=None):
    """The one line a launch from a seat puts on the seat's terminal.

    A review-only run has no executor, so it names its reviewer instead of a pair;
    every other launch names both models.  One builder, every launch path.
    A round reviewed by the executor's own model says `self-reviewed`: the pair says
    it by name, except a review-only run of the seat's own PR, whose caller passes it.
    Callers that know the config pass identity, so an alias marks too.
    """
    if self_review is None:
        self_review = bool(executor and executor == reviewer)
    models = f"{executor}/{reviewer}" if executor else f"{reviewer} review"
    if reviewer is None:
        models = f"{executor}, no review" if executor else "no review"
    if self_review:
        models += ", self-reviewed"
    return (f"run {run_id} launched: {title} ({models}); "
            "it counts on this bar and in the menu; you will be told when it ends")


def park_stalled(run_dir, state, entry):
    """Park a thrice-stalled run in state `stalled`: resumable via `ak run resume <id>`."""
    run_dir = Path(run_dir)
    stalls = list(state.get("stalls") or [])
    stalls.append(entry)
    state.update(state="stalled", stalls=stalls, finished_at=None, stalled_notified=False,
                 error=f"stalled three times at {entry.get('step')}; parked: "
                       f"ak run resume {run_dir.name}")
    run_record.save_state(run_dir, state)
    try:
        _, body, _ = taskfile.parse_task(run_dir / "task.md")
        cmds = taskfile.done_when(body, run_dir / "task.md")
    except (OSError, config.Error):
        cmds = []
    try:
        write_result(run_dir, state, cmds)
    except (OSError, config.Error, ValueError, KeyError, TypeError):
        pass
    return state


def start_followups(state, run_dir, log, cfg=None, repair=None, split=None, tidy=None):
    """A merge hands its follow-ups on, once, under the same lock that closes the seat.

    A review follow-up starts a fix run of its own with its failing command as its done-when;
    anything else on the list (a flaky check's evidence) starts an ordinary run with a
    regression test of its own.  The fix run's record is where a follow-up lives: one no run
    started for -- the session marks no executor, the launch failed, or a stop cut the loop
    short -- is listed in the result (`followup_report`) and nothing more.  The receipt is
    written once the list is handed on: a process cut off before that hands it on again, and
    each item finds the fix run the cut-off one already started, listed even once the session
    marks no executor.  A fix run waits for its slot from its first record on, so one the cut
    left before its launch is a slot wait the tick resumes.  There is no collector or backlog:
    this ending alone gets to hand on its list.

    A target failing a check on its own tip starts one the same way, before any merge:
    `repair` is what `target_fails` saw -- the `command`, its done-when `check` line, the
    tip's `sha`, and `text` naming the tip and what the command printed there -- and its
    run, launched ahead of the queue, makes the target pass that command again.  Its guard
    is an open repair of the same repository, target and command instead of a receipt.
    Returns the repair's run, started, already open, or left queued by a launch that
    raised, or None when none is.  A `flaky` repair's command is a test file the landing line
    saw tests of fail, then pass, `flaky` when it first did, which keys it too, and its `text`
    all it is told: a passing run says nothing there.
    A slow suite's `split` starts the same way, with ak's task and check. Its cost record
    keeps the receipt even after run retention, whatever the run's ending; a
    suite's at its ceiling, that of each `tidy`, one a day, with its `files` (`gate.tidied`).
    """
    from . import gate, run, watch  # here, not at the top: run imports handback; the rest reach run
    session = transitions.launched_session(state)
    # One level deep, whatever model reviews, and no line in the seat's plan, which a seat
    # cannot finish while one is open: a run ak started (its `followup`) hands on none of its
    # own, which its result says (`followup_report`).  The owner, 18 Nov 2026: old defects
    # beside a change are worth fixing along the way, but a reviewer must not be "adding task
    # after task and making sessions run forever".
    handing = state.get("merged") and state.get("followups") and not state.get("followup")
    request = repair or split or tidy
    if (not (request or handing) or not session
            or not state.get("repo") or state.get("scratch")
            or (state.get("review_pr") and not state.get("own_pr"))):
        return None
    with watch.state_lock():
        if not request:
            current = run_record.read_state(run_dir) or state
            if "followup_runs" in current:
                state.update({key: current[key] for key in ("followup_runs", "followup_plan")
                              if key in current})
                return None
            if state.get("state") != "stopped":
                run_record.stop_check(run_dir)   # a stop that landed first ends the ending
        if watch.seat_closed(session):
            return None
        checks = {} if request else state.get("followup_checks") or {}
        items = [request["text"]] if request else state["followups"]
        settled = [] if request else taskfile.settled(run_dir / "task.md")     # holds for its fixes too
        record = config.session_records().get(config.resolve_session(session), {})
        executors = record.get("workers") != []      # a seat that marks none gets no new run
        handed, repo = {"followup_runs": []}, None
        cfg = transitions.report_config(cfg)
        target = (state.get("target") or state["base"]).removeprefix("origin/")
        key = repair and {"target": target, "command": repair["command"],
                          **{kind: repair[kind] for kind in ("flaky", "revert") if kind in repair}}
        for item in items:
            started = None if request else started_by(run_dir, item)
            if started:
                handed["followup_runs"].append(started)
                continue
            if not executors:
                continue
            previous = split and gate.read_suite_cost(Path(split["cost"])).get("split_run")
            if tidy:
                previous = gate.tidied(tidy["cost"])[1]
            if previous:
                return previous
            # found once, for the first run to start: a worktree it names may go meanwhile
            repo = repo or gitcall.main_checkout(Path(state["repo"]))
            source = {**state, "repo": str(repo)}
            opened = open_followup(source, item, key, repair and repair["sha"],
                                   split and split["command"], check=checks.get(item), tidy=tidy)
            if opened and request:
                return opened
            if opened:
                continue
            title = ("Split the slow test suite" if split else
                     "Make a group of tests cheaper" if tidy else
                     f"Revert broken release {repair['sha'][:7]}" if repair and repair.get("revert") else
                     f"Make {repair['command']} deterministic" if repair and repair.get("flaky")
                     else f"Make {target} pass `{repair['command']}` again" if repair
                     else "Fix " + item.splitlines()[0])
            if len(title) > 256:  # GitHub rejects a longer PR title; the item stays whole below
                title = title[:255] + "…"
            directory = free_run_dir(gitcall.slugify(title))
            try:
                directory.mkdir(parents=True)
                check = shlex.quote(str(directory / turns.REGRESSION))
                # raw review or flake evidence may hold headings, fences or comments of its own
                body = item if request else taskfile.fenced(item)
                task = (f"---\nrepo: {repo}\nbase: origin/{target}\ntarget: {target}\n---\n"
                        f"# {title}\n\n{body}\n\n")
                if split or tidy or repair and (repair.get("flaky") or repair.get("revert")):
                    task += f"## Done when\n```bash\n{request['check']}\n```\n"
                elif repair or item in checks:
                    # the check is a given failing command, the target's own for a repair and the
                    # reviewer's for a follow-up, and the run makes it pass: one task for both
                    task += (
                        f"{taskfile.FIX_THE_COMMAND}\n\n"
                        + (f"{taskfile.TAKE_IT_OUT}\n\n" if repair else "") +
                        f"## Done when\n```bash\n{repair['check'] if repair else checks[item]}\n```\n")
                else:
                    task += (
                        "Your checkout starts on the target branch's tip, fetched when this run "
                        "started: first check that this defect still exists there. "
                        f"Inspect {config.RUNS}/*/run.json for another open run of session {session} "
                        f"fixing this site in {repo}; exclude this run ({directory.name}). "
                        "If the defect is gone or another open run is fixing it, run "
                        '`ak hand-in not-needed "<why>"`, with no edits or PR. '
                        "Otherwise fix it with a regression test: show it failing before the fix "
                        "and passing afterwards, and include both outputs in your summary. "
                        f"You may write {directory / turns.REGRESSION} outside the checkout "
                        "to run that test from the checkout; "
                        "the loop runs it as a check. If only the owner can decide, run "
                        '`ak hand-in blocked "<question>"`.\n\n'
                        f"## Done when\n```bash\nbash {check}\n```\n")
                    (directory / turns.REGRESSION.parent).mkdir()
                if settled:
                    task += "\n## Decided\n" + "\n".join(settled) + "\n"
                (directory / "task.md").write_text(task)
                (directory / "log.txt").touch()
                if split:
                    gate.write_suite_cost(Path(split["cost"]), {"split_run": directory.name})
                run.launch_for_seat(directory, state, {
                    # `place` is for an older ak still running a run it admitted, which reads
                    # it; this one reads the site from the text (`open_followup`)
                    "followup": {"run": run_dir.name, "text": item, "place": followup_place(item),
                                 **({"check": checks[item]} if item in checks else {})},
                    # a repair's only check is the target's own, run at landing: its
                    # before is the lander's run of it on the target tip, where it did
                    # not pass, and no round has a check of its own to replay on base
                    **({"repair": key, "repair_tip": repair["sha"],
                        "base_proof": "at landing"} if repair else {}),
                    **({"split_suite": split["command"]} if split else {}),
                    **({"tidy_suite": tidy["command"]} if tidy else {}),
                    # a fix run with no check of the reviewer's is proven by its own
                    # regression.sh (`regression_fails_before`), not by its checks on base
                    **({} if request or item in checks else {"base_proof": "regression.sh"}),
                    "repo": str(repo)}, cfg, opts={"--first": True} if request else {})
            except run_record.StopRequested as exc:
                log(f"follow-up {directory.name} could not start: {exc}")
                break
            except (config.Error, OSError) as exc:
                log(f"follow-up {directory.name} could not start: {exc}")
                if split or tidy:
                    return directory.name
                if repair:
                    # a launch that raised can leave its receipt queued for a slot, and the
                    # tick starts that: it is the repair all the same
                    return directory.name if repair_open(run_record.read_state(directory) or {},
                                                         repair["sha"]) else None
                continue
            finally:
                # one no launch and no tick takes up spends no file
                if tidy and followup_open(run_record.read_state(directory) or {}):
                    gate.write_suite_cost(tidy["cost"], {"tidy_runs": [*gate.tidied(tidy["cost"])[0], {
                        "run": directory.name, "at": time.time(), "files": tidy["files"]}]})
            if request:
                return directory.name
            handed["followup_runs"].append(directory.name)
        if not request:
            return followups_handed(run_dir, state, handed)


def record_decision(run_dir, state, reason, merged=False):
    """Put what the maintainer decided on the run itself, where the menu and result.md read it.

    A PR of ours moving is news for the run that opened it, not for Discord: `waiting for the
    maintainer` becomes what they did, in the one line `ak run status` already shows.
    """
    from . import deliver  # here, not at the top: it imports this module
    state["merge_note"] = note = " ".join(reason.split())
    if merged:
        deliver.mark_merged(state, state.get("worktree"), state.get("delivery_sha"),
                            log=gitcall.logger(run_dir))
    run_record.save_state(run_dir, state)
    if merged:
        transitions.history_finish(state)
        settle_delivered_line(state, gitcall.logger(run_dir))
        start_followups(state, run_dir, gitcall.logger(run_dir))
    result = run_dir / "result.md"
    try:
        if state.get("worktree") and Path(state["worktree"]).is_dir():
            _, body, _ = taskfile.parse_task(run_dir / "task.md")
            write_result(run_dir, state, taskfile.done_when(body, run_dir / "task.md"))
        else:
            # The worktree is gone, so the diff stat cannot be produced again: keep the result
            # as it was written and add what has happened to it since.
            with delivery_lock(run_dir):
                raw = result.read_bytes()
                if _as_saved(note) not in (saved := _decoded(raw)):
                    _publish(result, raw, saved, f"\n## The maintainer decided\n\n{note}\n")
    except (config.Error, OSError, KeyError):
        pass          # the note is on the run; a result we cannot rewrite from here is not news
    return state


def live_sentence(state, run_dir):
    """The full live notice, shared by delivery and the tick's logs."""
    return f"run {run_dir.name} is live: {state['pr']}."


def live_line(state, run_dir):
    """The live notice shared by a prompt's context and the tick's typed delivery."""
    return seat_notice(live_sentence(state, run_dir), state, run_dir,
                       f"run {run_dir.name} is live.")


def decision_reason(run_dir, state, why):
    """Every blocking claim and failing check with first diagnostics, falling back to the last-line history."""
    rows = hand_in.Review(state.get("review_records") or []).findings
    parts = [why]
    for row in rows:
        claim = f"{row['path']}:{row['line']} - {row['what']}"
        if claim == why:
            parts[0] = hand_in.item_text(row)
        else:
            parts.append(hand_in.item_text(row))
    if check := failed_check(state):
        parts.append(check)
    history = state.get("done_when_failure")
    history = history if isinstance(history, dict) else {}
    final = state.get("final_check")
    final = final if isinstance(final, dict) else {}
    every = max(run_dir.glob("round-*/donewhen.log"),
                key=lambda path: int(path.parent.name.removeprefix("round-")),
                default=run_dir / "donewhen.log")
    for gate, path in (("every", every), ("once", Path(final.get("log") or run_dir / "final-check.log"))):
        if not history.get(gate) and not (gate == "once" and final.get("outcome") == "failed"):
            continue
        text = turns.read_answer(path) or (
            re.sub(r"\n+(?=\$ [^\n]*\n\[)", "\n\n", prompts.saved_findings(run_dir, state))
            if gate == "once" and state.get("review_pr") else "")
        failed = [(cmd, said, block) for block in re.split(r"\n\n(?=\$ [^\n]*\n\[)", text)
                  for cmd, said in prompts.failing_checks(block)]
        for cmd, said, block in failed or [(cmd, said, "") for cmd, said in history.get(gate) or []]:
            output = block.partition("\n")[2].partition("\n")[2]
            first = turns.first_lines(output, run_dir if gate == "every" else path.parent)
            parts.append(f"`{cmd}` — {first or said}" if first or said else f"`{cmd}`")
    return " ".join("; ".join(dict.fromkeys(parts)).split())


def decision(run_dir, state, word, why, move, save=True, report=False, current=""):
    """`run <id> <WORD> (<round> of <budget>): <why> Next: <move>. Result: <path>` within DECISION_MOST and
    a typed line's bound (`watch.too_long`): `why` in whole sentences, the move's detail dropped first, then
    UNSAID for `why`, else refused as `seat_notice` refuses.  A line cut short saves its whole, an older
    result maybe lacking it; without `save` the caller handles persistence. `report` returns its uncut opening.
    A changing next step (`current`) lives only in that opening, never in an appended notice."""
    rounds = ("(no review)" if run_record.no_review(state) else
              f"({run_record.round_shown(state)} of {state.get('rounds') or 0})")
    if report or save:
        opening = (f"# {word} {rounds} — {state.get('title') or run_dir.name}\n"
                   f"Why: {decision_reason(run_dir, state, why)}\nNext: {current or ''.join(move)}")
        if current:
            opening += "\nOnly the advice above is current."
        if report:
            return opening
    from . import watch  # here, not at the top: it reaches run
    most = min(DECISION_MOST, watch.longest())
    head = f"run {run_dir.name} {word} {rounds}:"
    end = f". Result: {config.tilde(run_dir / 'result.md')}"
    whole = f"{head} {terminal.sentences(why, len(why) + 1)} Next: {''.join(move)}{end}"
    for step, said in (("".join(move), why), (move[0], why), (move[0], UNSAID)):
        tail = f"Next: {step}{end}"
        said = terminal.sentences(said, most - len(head) - len(tail) - 2)
        line = f"{head} {said} {tail}"
        if said and not watch.too_long(line):
            break
    else:
        raise config.Error(f"run {run_dir.name}'s decision line has no room for a reason in {most:,} characters")
    if save:
        save_result(run_dir, opening=opening,
                    notices=("" if current else whole, followup_report(state)) if line != whole else ())
    return line


def decision_line(state, run_dir, outcome=None, save=True, report=False, way=...):
    """The line an ending its seat decides about is told in, else None: one delivered or stopped on
    purpose leaves nothing to decide, and one going or parked upstream has not ended, but for a provider."""
    outcome = outcome or transitions.delivery(state)
    word = handback_verdict(state, outcome)
    if (word.startswith(("PASS", "DONE")) or transitions.delivered(state) or state.get("state") in ("waiting", "stopped")
            or transitions.going(state) and not transitions.exhausted_wait(state)):
        return None
    if way is ...:
        way = _way_on(state, run_dir)
    move = next_move(state, way)
    # A sibling can spend a FAIL's reviews. On refresh even a split can supersede an old resume.
    current = ""
    if state.get("state") == "fail" and (way or not report):
        current = f"{move[0]}\n{way}" if way else "".join(move)
    return decision(run_dir, state, word, handback_reason(state, outcome, whole=True), move, save, report, current)


def _at_budget(state):
    return (state.get("state") == "fail"
            and (not state.get("review_pr") or state.get("own_pr"))
            and len(state.get("round_summaries") or []) >= (state.get("rounds") or 0) > 0)


def next_move(state, way):
    """The seat's next step from the ending and its detail, from `way`, what `_way_on` said.
    Spent reviews say split: the task was too big, not the worker; a FAIL with some left, rewrite:
    more rounds of the same would not pass.  A budget unread may have rounds left: only a
    rescoped task is known spent."""
    if transitions.exhausted_wait(state):
        return "wait for the provider", ""
    if way is None:
        return ("split the task" if transitions.rescoped(state) else "read the result"), ""
    named = way.removeprefix("continue: ") or retry_command(state)
    if named:
        return RESULT_NAMES, f", `{named}`"
    if transitions.recorded_rescope(state) or (_at_budget(state) and review_failed(state)):
        return "split the task", ""
    branch, failed = state.get("branch"), state.get("state") == "fail"
    if state.get("state") == "blocked" or failed and branch and transitions.change_spent(state):
        # A sibling can spend the last round while this notice waits for its seat.
        return "split or redesign the task", f" (original branch `{branch}`)" if branch else ""
    if failed and not state.get("review_pr") and (branch or failed_check(state)):     # a PR's review has no task
        return "rewrite the task and relaunch it", f" with `from: {branch}`" if branch else ""
    return "read the result", ""


def not_live_line(told, run_dir):
    """The decision line of a merge its target's checks or `health:` broke, its result keeping `told`
    whole: a run cleaned up since gets back the directory that result is in."""
    run_dir.mkdir(parents=True, exist_ok=True)
    state = run_record.read_state(run_dir) or {}
    move = (RESULT_NAMES, "")
    save_result(run_dir, notices=(told,),
                opening=decision(run_dir, state, "NOT LIVE", told, move, save=False, report=True))
    return decision(run_dir, state, "NOT LIVE", told, move, save=False)


def handback_line(state, run_dir, cfg=None, save=True, live=False):
    """The one line a finished run types into the seat that launched it: its `decision_line`, else `run <id>
    finished <verdict>: <why>. Result: <path>. Decide the next step.`, a scratch run naming its workspace."""
    if state.get("merge_handback"):
        gone_live = f" {live_sentence(state, run_dir)}" if live else ""
        return seat_notice(state["merge_handback"] + gone_live, state, run_dir,
                           f"run {run_dir.name}: the maintainer decided on its PR.",
                           "Decide the next step." + gone_live, save)
    outcome = transitions.delivery(state, cfg)
    decided = decision_line(state, run_dir, outcome, save)
    if decided:
        return decided
    workspace = (f" Workspace: {state['worktree']}."
                 if state.get("scratch") and state.get("worktree") else "")
    ending = f"finished {handback_verdict(state, outcome)}"
    action = "Decide the next step."
    line = (f"run {run_dir.name} {ending}: "
            f"{handback_reason(state, outcome)}. Result: {run_dir / 'result.md'}.{workspace} "
            + action)
    if live:
        line += f" {live_sentence(state, run_dir)}"
        action += f" {live_sentence(state, run_dir)}"
    return seat_notice(line, state, run_dir, f"run {run_dir.name} {ending}.", action, save)


def _finish_hand_back(state, run_dir, log, session, *, live=False, offer=None):
    """Under delivery_lock, strike only the offer whose turn we saw, including any
    live notice it carried. A later notice still has to go out on its own."""
    from . import worktrees
    now = time.time()
    marks = dict(handed_back=now, reported=True, handback_pending=None, handback_typed=None,
                 handback_note=None, handback_wait_reason=None)
    if offer is not None:
        def onto(current):
            if (current is None or not same_attempt(state, current)
                    or current.get("handback_typed") != offer):
                return None
            if current.get("live_typed") == offer:
                marks.update(live_notified=now, live_typed=None)
            _apply_marks(current, marks)
            return current

        if not run_record._write_state(run_dir, state, run_record.DELIVERY_TEMP, onto=onto):
            return False
        _apply_marks(state, marks)
    else:
        if live:
            marks.update(live_notified=now, live_typed=None)
        if not mark_delivery(run_dir, state, **marks):
            return False
    log(f"handed run {run_dir.name} back to the {session} seat")
    # The seat was told. It reads result.md, not the checkout.
    worktrees._drop_told(run_record.read_state(run_dir) or state, log, run_dir)
    return True


def hand_back(state, run_dir, log, cfg=None, busy=None, records=None):
    """Give the ending back to the live seat that launched it.  True when it was told.

    A line already queued on its conversation is looked for there first (`watch.offer_arrived`).
    Otherwise typed into the seat's composer through the confirmed send, only while its harness sits
    at its own prompt: a line typed into a turn in flight is swallowed.  Otherwise the record
    keeps `handback_pending` and the `ak watch` tick types it at the next quiet prompt, once,
    unless a prompt starting a turn there carries it first (`riding`);
    the log says so, with what a look at the seat read (`watch.untyped`), as the ending is first
    deferred, on each read at its prompt that took no line, and when the line is in.
    `busy` is the tick's pass: the seats it found not taking a line and what it read of each,
    which this one does not read again -- unless its own line already waits in the composer
    for its Enter.
    Call it inside `launcher_world`, so the seat is found and typed into where it was seen.

    Exactly once, whoever gets here first: the deciding, the typing and the mark are one
    stretch under `delivery_lock`, and whoever arrives second reads the record as it stands,
    sees the line was said and says nothing.
    """
    from . import job as jobs, watch, worktrees  # here, not at the top: they reach run
    with delivery_lock(run_dir):
        said = run_record.read_state(run_dir)
        if said is None:
            return False
        if not same_attempt(state, said):
            # the run was resumed since this ending: nobody is waiting on it any more, and
            # the attempt running now will hand back an ending of its own
            log(f"run {run_dir.name} has moved on since this ending; nothing to hand back")
            return False
        try:
            session = transitions.launched_session(said)
        except (OSError, config.Error):
            return False
        if already_handed_back(said):
            state["handed_back"] = said["handed_back"]
            log(f"run {run_dir.name} was already handed back to the {session} seat")
            return True
        typed = said.get("handback_typed")
        if jobs._direct(typed):
            arrived = session and watch.offer_arrived(session, typed, cfg)
            if arrived is not False:
                return bool(arrived) and _finish_hand_back(state, run_dir, log, session, offer=typed)
            typed = None
        if (said.get("state") in run_record.ENDED and not said.get("handback_pending")
                and watch.is_preexisting(said)):
            mark_delivery(run_dir, state, handed_back=time.time(),
                          handback_note=watch.PREEXISTING_NOTE, handback_pending=None,
                          handback_wait_reason=None)
            log(f"run {run_dir.name} is a {watch.PREEXISTING_NOTE}")
            # The seat is not going to read the tree: the ending is history.
            worktrees._drop_told(run_record.read_state(run_dir) or state, log, run_dir)
            return True
        busy = {} if busy is None else busy
        read = session not in busy or typed
        # A deferred line still saves its full notice, but needs no pane.
        seat = (orch.find(session) if read else None) or {"name": session}
        live = carries_live(said, records)
        # A line already typed into this pane stays as typed, whatever its wait changes to.
        line = (watch.typed_line(seat, typed)
                or _with_fresh(handback_line(state, run_dir, cfg, live=live),
                               session, said, run_dir))
        if read and watch.type_at_prompt(seat, line, log, cfg=cfg, typed=typed,
                                         receipt=lambda mark: mark_delivery(
                                             run_dir, state, handback_typed=mark,
                                             **({"live_typed": mark} if live else {}))):
            return _finish_hand_back(state, run_dir, log, session, live=live)
        first = (not said.get("handback_pending") or state.get("handed_back")
                 or said.get("handback_wait_reason"))      # why it waited for a seat now back
        if first:
            # an ending is either said or waiting to be, never both: a mark the attempt
            # before this one left is neither, and goes with the same write.  Marked before
            # the seat is read for why: a read that fails leaves no ending for the sweep
            mark_delivery(run_dir, state, handback_pending=True, handed_back=None,
                          handback_note=None, handback_wait_reason=None)
        at_prompt = False
        if read:
            busy[session], at_prompt = watch.untyped(seat, cfg)
        if first or at_prompt:
            # Said as the ending is first deferred and not on the tick's later passes: a seat
            # off its prompt for three days put this line in the log 22,000 times for 36 runs
            # (13 Oct).  A seat read at its prompt that took no line contradicts itself, and
            # is said on each pass it does, beside the screen it kept
            log(f"the {session} seat is not at its prompt ({busy[session]}); "
                f"the tick hands run {run_dir.name} back")
    return False


def riding(session, records=None, fits=lambda _text: True):
    """The deferred run notices a prompt starting a turn in `session` carries, told as it does,
    found in `records` where the caller has a census (the warm looker's), each read again under
    its lock before it is told.

    A hand-back waits for a quiet prompt, but a seat can start its next turn first -- the
    owner's message, or another ending typed -- and find the run ended by itself; the line
    typed after that turn was old news, one turn each (19 Oct: 40 minutes late, and a seat
    fed 30 endings a turn at a time).  So every ending still waiting for this seat goes with
    the prompt that does start one, and is told for good, oldest first, as a merge its seat
    was not waiting on is only ever told (`rides`).  A merged change's live notice still owed
    to this seat goes with it too.  One whose lock is held is being typed this moment,
    perhaps as this very prompt, and one whose line waits in the composer for its Enter is the
    typed path's: both are left to it.  The prompt never waits: a held lock is passed over,
    and its checkout goes with the sweep, never here.  A job's line goes with them.  One the
    prompt would not carry whole (`fits`) waits for the next: a longer context is cut.
    """
    from . import job as jobs  # here, not at the top: it reaches run
    head = "Runs you have not been told about yet:\n"

    def room(told, line):
        return fits(head + "\n".join((*(said for _, said in told), line)))

    lines = jobs.riding(session, room)
    # with no census, each record read in its own try: a malformed run is skipped, not all
    for run_dir, state in (records if records is not None
                           else ((run_dir, None) for run_dir in run_record.run_dirs())):
        try:
            state = state or run_record.read_state(run_dir)
            if (not state or transitions.launched_session(state) != session
                    or not (state.get("handback_pending")
                            or state.get("live_at") and not state.get("live_notified"))):
                continue
            with delivery_lock(run_dir, wait=False) as held:
                said = held and run_record.read_state(run_dir)
                if not said or not same_attempt(state, said):
                    continue
                if waits(said) and not merge_waits_for_live(said, records):
                    # Routine context keeps each notice's time; only a wake joins them.
                    live = carries_live(said, records) and ends_wait(said, records)
                    line = _with_fresh(handback_line(said, run_dir, live=live),
                                       session, said, run_dir)
                    if not room(lines, line):
                        continue
                    if mark_delivery(run_dir, said, handed_back=time.time(), reported=True,
                                     handback_pending=None, handback_note=None,
                                     handback_wait_reason=None,
                                     **({"live_notified": time.time()} if live else {})):
                        lines.append((said.get("finished_at"), line))
                if live_owed(said, records) and not said.get("live_typed"):
                    line = live_line(said, run_dir)
                    if room(lines, line) and mark_delivery(run_dir, said, live_notified=time.time()):
                        lines.append((said["live_at"], line))
        except (config.Error, OSError, ValueError, KeyError, TypeError):
            continue        # left waiting: the tick types it at the next quiet prompt
    if not lines:
        return ""
    return head + "\n".join(line for _, line in sorted(
        lines, key=lambda told: told[0] if run_record.finite_number(told[0]) else 0))


def announce_safely(state, run_dir, log, cfg=None):
    """`announce`, for a caller whose own news outranks anything the hand-back can fail on."""
    try:
        announce(state, run_dir, log, cfg)
    except (config.Error, OSError, TypeError, ValueError, AttributeError, KeyError) as exc:
        log(f"WARN the ending was not handed back: {exc}")


def announce(state, run_dir, log, cfg=None, busy=None, records=None):
    """The one message a run sends when it ends: to its orchestrator, brought back to hear it.

    A routine ending (`routine_ending`) -- merged, or not needed, with no move waiting on it
    and no prompt context to ride, or while its seat owes no work
    -- is recorded and never typed: nothing in it is the seat's to decide, so the seat hears
    only an ending that needs its decision, a fail, a blocked, a pass not merged, or the end
    of a wait its turn may have ended on (`ends_wait`), and never a line opening a turn for
    news it can read in `ak run status` and its plan.  Any other merge of a seat owing work
    rides on its next prompt (`ending_rides`): neither typed nor waking it.

    A run under an open seat is handed back to it -- one line into its composer saying how the
    run ended and that the next step is its own -- because the ending is the orchestrator's and
    never the owner's.  A run launched from no seat at all -- by hand, over ssh, from cron,
    from a test -- has nobody to hand back to and nobody to ping: its result is on the terminal
    it was started from and in `ak run status`.  A seat gone on its own is reopened on its saved
    conversation and told to continue, or the ending waits for it (`watch.tell_gone`).  Where
    nothing is left of the seat, nobody is told: the ending stays in the runs list, as those do.

    A run that reached a final state is an ending whatever else its record carries: a resume
    leaves `recovery_pending` behind it, and that is not unfinished work -- there is nothing
    left to resume -- so it hands back like any other ending rather than going round the
    recovery path again.

    A `stopped` run is the exception: the stop was deliberate, so it is handed back
    nowhere and no card goes out for it.  A run parked `waiting` is no ending either: it
    resumes itself after the next merge upstream, exactly as one sitting out a provider
    window, so it is handed back nowhere and nobody is told.  An error the tick will retry
    is the same: its retry is already scheduled, so there is no ending to tell.
    """
    from . import job as jobs, watch, worktrees  # here, not at the top: they reach run
    if state.get("state") == "stopped":
        return
    if transitions.going(state) and state.get("state") == "error":
        return
    session = transitions.launched_session(state)
    if transitions.needs_recovery(state) and state.get("state") not in run_record.ENDED:
        # Inside a job the scheduler owns recovery: a run the job is adopting right now is
        # resumed by the job itself seconds later, and a recovery notice would be per-task
        # noise contradicting what happens next.
        if getattr(jobs._JOB_MUTE, "adopt", None):
            return
        reap(run_dir, state)
        return
    if state.get("state") not in run_record.ENDED:
        return
    if not session:
        return
    if routine_ending(state, records):
        with delivery_lock(run_dir):
            current = run_record.read_state(run_dir) or state
            if not same_attempt(state, current):
                log(f"run {run_dir.name} has moved on since this ending; nothing to record")
                return
            if not finish_typed(session, current.get("handback_typed"), log, cfg):
                log(f"run {run_dir.name}'s line already in the {session} seat waits for its "
                    "Enter; the tick sends it")
                return
            if not already_handed_back(current):
                mark_delivery(run_dir, state, handed_back=time.time(), reported=True,
                              handback_note=ROUTINE_NOTE, handback_pending=None,
                              handback_typed=None, handback_wait_reason=None)
        word = "merged" if state.get("merged") else str(state.get("state")).replace("_", " ")
        log(f"run {run_dir.name} ended {word}: recorded, not typed")
        # The seat reads result.md and its plan, never the checkout: the ending is history.
        worktrees._drop_told(run_record.read_state(run_dir) or state, log, run_dir)
        return
    if ending_rides(state, records):
        if not state.get("handback_pending"):
            mark_delivery(run_dir, state, handback_pending=True)
            log(f"run {run_dir.name} ended {'merged' if state.get('merged') else 'not needed'}: "
                f"rides on the {session} seat's next prompt")
        return
    if merge_waits_for_live(state, records):
        if not state.get("handback_pending"):
            mark_delivery(run_dir, state, handback_pending=True)
        return
    with launcher_world(session) as live:
        if live:
            hand_back(state, run_dir, log, cfg, busy, records)
            return
    if watch.slept(session):
        mark_delivery(run_dir, state, handback_pending=True)   # owed: the tick reopens it first
        return
    if state.get("state") == "not_needed":
        mark_delivery(run_dir, state, reported=True, handback_pending=None,
                      handback_wait_reason=None)
        return
    if getattr(jobs._JOB_MUTE, "depth", 0) or jobs.job_started(state):
        # a job task's ending is the job's own line's to tell, never one of its own -- and the
        # record has to say the ending went somewhere, or the tick, which runs in another
        # process with no thread-local mute of its own, would offer it again on every pass
        mark_delivery(run_dir, state, reported=True, handback_pending=None)
        return
    # Held until told: the loop, the tick and the reopened seat's first prompt (`riding`) race here.
    # Never wait on the seat's lock under it (`watch.say` takes the reverse): the tick offers again.
    with delivery_lock(run_dir), notify.session_lock(session, wait=False) as held:
        current = run_record.read_state(run_dir) or state
        if not same_attempt(state, current):
            log(f"run {run_dir.name} has moved on since this ending; nothing to hand back")
            return
        _apply_marks(state, {k: current.get(k) for k in (
            "handed_back", "handback_pending", "handback_note", "handback_wait_reason",
            "handback_typed", "reported")})
        if not held or not owes_ending(state):
            return
        # History is never replayed, even when the run's own loop meets it directly -- but only
        # when first seen unmarked; a pending mark is the record of having been seen.
        if not state.get("handback_pending") and watch.is_preexisting(state):
            mark_delivery(run_dir, state, handed_back=time.time(),
                          handback_note=watch.PREEXISTING_NOTE, handback_pending=None,
                          handback_wait_reason=None)
            log(f"run {run_dir.name} is a {watch.PREEXISTING_NOTE}")
            return
        task = state.get("title") or state.get("run_id") or run_dir.name
        verdict = "PASS" if transitions.delivery(state, transitions.report_config(cfg)).startswith("PASS") else "FAIL"
        opening = f"run {run_dir.name} finished {verdict}"
        if _tell_gone(state, run_dir, held, f"continue {task}: {opening}, "
                      f"result at {run_dir / 'result.md'}", f"{opening}.", log, busy):
            mark_delivery(run_dir, state, reported=True, handback_pending=None,
                          handback_typed=None, handback_wait_reason=None)


def _tell_gone(state, run_dir, seat, line, opening, log, busy=None):
    """That run's end to a seat nobody is in: `line`, or `opening` where that is too long."""
    from . import watch  # here, not at the top: it reaches run
    return watch.tell_gone(
        "run", state, run_dir, seat, line, log, busy,
        prepare=lambda line: seat_notice(line, state, run_dir, opening),
        waits=lambda why: mark_delivery(run_dir, state, handed_back=False, handback_pending=True,
                                        handback_wait_reason=why, handback_note=None))


def _owes_recovery(state):
    # The tick already reported stalls and the babysitter reported login waits.
    # Runs waiting for a provider window resume on their own.
    return (state.get("state") not in (*run_record.ENDED, "stalled", "waiting_login")
            and not (state.get("state") == "exhausted" and state.get("quota_dry"))
            and not state.get("handed_back") and not state.get("recovery_notified")
            and not state.get("recovery_acknowledged_at") and transitions.needs_recovery(state))


def notify_recovery(run_dir, state):
    """Hand an unfinished run to its seat once, brought back to hear of it where it is gone.

    Only for work that stopped without a verdict.  A run that reached a final state is an
    ending, `recovery_pending` or not, and `announce` owns it: saying it here too would hand
    the same line back twice, and escalate one already delivered to the owner once the seat
    closed.
    """
    from . import job as jobs  # here, not at the top: it reaches run
    if getattr(jobs._JOB_MUTE, "adopt", None):
        return  # the job resumes this run itself; a notice would contradict what happens next
    if os.environ.get("AK_RUN_ROLE") == "worker" or not _owes_recovery(state):
        return
    if not transitions.launched_name(state):
        return                      # a by-hand run has no originating orchestrator
    log = gitcall.logger(run_dir)
    # What the run says is worth reading when it is handed back, so it is written first: an
    # interruption has no result of its own, and a resumed one would otherwise point at the
    # attempt before it.
    record_result(run_dir, state, log)
    # The watcher, unlike reap, has released the lock that excludes acknowledgment.
    with run_record.recovery_lock(run_dir), delivery_lock(run_dir):
        current = run_record.read_state(run_dir)
        if current is None or not same_attempt(state, current):
            return
        # Keep reap's copy current, including marks removed while writing the report.
        state.clear()
        state.update(current)
        if not _owes_recovery(state):
            return
        owner = transitions.launched_session(state)
        if not owner:
            return
        # A PR decision can hold the seat while saving its receipt under delivery_lock.
        # Leave recovery owed for the next reap rather than wait for that seat.
        with notify.session_lock(owner, wait=False) as held:
            if held:
                _deliver_recovery(run_dir, state, held, log)


def _deliver_recovery(run_dir, state, owner, log):
    from . import watch  # here, not at the top: it reaches run
    # A stop nothing will lift is an ending like any other, so the seat that launched it hears
    # the one line every ending uses, at its own prompt, and the owner is never asked instead:
    # a seat mid-turn leaves `handback_pending` for the tick, as a finished run does.
    with launcher_world(owner) as live:
        if live:
            # marked after the hand-back's own mark, or a concurrent reap would find none
            # and say it all over again; a line still pending is tried at the next quiet prompt
            if hand_back(state, run_dir, log):
                mark_delivery(run_dir, state, recovery_notified="orchestrator")
            return
    line = (f"Run {run_dir.name} ({notice_title(state)}) is unfinished: {transitions.recovery_reason(state)} "
            f"Run `ak run status {run_dir.name}` to look and `ak run resume {run_dir.name}` to resume. "
            "Do not automatically rerun it; check for effects from the interrupted attempt.")
    told = _tell_gone(state, run_dir, owner, line, f"run {run_dir.name} is unfinished.", log)
    if told:
        mark_delivery(run_dir, state, recovery_notified=told, handback_pending=None,
                      handback_typed=None, handback_wait_reason=None)


def conclude_memory_cap(run_dir, state, reason):
    """End the run `fail` on its memory cap, and stop the scope that hit it.

    The loop that was inside the scope is already dead, so the reason is written
    from outside: `log.txt`, `result.md`, and the state the hand-back reads.
    Stopping the scope is what returns the memory; the kernel has usually killed
    the processes already, and the stop collects whatever it missed.  It is not
    an interruption: resuming a leak repeats it.
    """
    state.update(state="fail", verdict="FAIL", finished_at=time.time(), error=reason)
    clear_launch(state)
    for key in ("recovery_pending", "interruption_reason", "interrupted_at",
                "waiting_for", "login_resume_at", "login_back_at"):
        state.pop(key, None)
    run_record.save_state(run_dir, state)
    try:
        with (run_dir / "log.txt").open("a") as fh:
            fh.write(f"[{datetime.now():%H:%M:%S}] {reason}\n")
    except OSError:
        pass
    record_result(run_dir, state)
    # The reaper is outside the scope -- the loop is already dead -- so it can
    # wait for the stop.  That is what puts the memory back before the tick
    # moves on, instead of leaving systemctl running uncollected.
    turns.stop_run_tree(state, wait=True)
    transitions.history_finish(state)
    try:
        redress_seat(transitions.launched_session(state))
    except config.Error:
        pass
    return state


def _birth(owner):
    """A process's (pid, boot, ticks) birth when all three are recorded, else None."""
    pid, ident = (owner.get("pid"), owner.get("process_identity")) if isinstance(owner, dict) else (None, None)
    if (type(pid) is int and isinstance(ident, dict)
            and isinstance(ident.get("boot"), str) and ident["boot"] and type(ident.get("ticks")) is int):
        return pid, ident["boot"], ident["ticks"]
    return None


def pending_handoff(state):
    """A running or interrupted launch still owned by its recorded launcher."""
    if state.get("state") not in ("running", "interrupted") or state.get("launch_pending") is not True:
        return False
    owner = state.get("launch_owner")
    if not isinstance(owner, dict) or "process_identity" not in state or "process_identity" not in owner:
        return False
    pid = state.get("pid")
    if type(pid) is not int or pid <= 0 or type(owner.get("pid")) is not int or owner["pid"] != pid:
        return False
    if state["process_identity"] is None and owner["process_identity"] is None:
        return True
    birth = _birth(owner)
    return (birth is not None and birth == _birth(state)
            and bool(birth[1].strip()) and birth[2] >= 0)


def taken_over(state):
    """Whether a process of known identity took the launch over from its latest handoff."""
    owner, current = state.get("launch_owner"), _birth(state)
    return (isinstance(owner, dict) and type(owner.get("pid")) is int
            and (owner.get("process_identity") is None or _birth(owner) is not None)
            and current is not None and _birth(owner) != current)


def clear_launch(state, *, keep_pending=False):
    """Drop handoff evidence on refusal without a child, slot claim or explicit abandonment."""
    for key in ("launch_started_at", "launch_owner", *(() if keep_pending else ("launch_pending",))):
        state.pop(key, None)


def adopt_launch(state, *, keep_clock=True, drop_owner=True):
    """Drop handoff pending status under lock; clear ownership on adoption and retire the clock
    once identified or no longer queued."""
    if state.get("launch_pending"):
        state["launch_pending"] = False
    identified = state.get("state") != "queued" or _birth(state) is not None
    if drop_owner or identified:
        state.pop("launch_owner", None)
    if not keep_clock or identified:
        state.pop("launch_started_at", None)


def launch_grace(state, now):
    """Whether a queued launch is still inside QUEUED_GRACE from its handoff clock, or from its
    queue or legacy start when no usable handoff clock is recorded; False once taken over by a
    known process or ended naming no process."""
    pending, identity = state.get("launch_pending"), state.get("process_identity")
    if (state.get("state") != "queued" or not (pending or not identity) or taken_over(state)
            or (pending is False and state.get("pid") is None)):
        return False
    handoff = state.get("launch_started_at")
    started = (handoff if run_record.finite_number(handoff) and handoff > 0
               else next(filter(run_record.finite_number, (state.get("queued_at"), state.get("started_at"))), None))
    return started is not None and now - started < QUEUED_GRACE


def _tree_stamp(state):
    return [state.get("pid"), state.get("process_identity")]


def settled_ending(state):
    """The tick still counts this run beside its seat's other work. Nothing needs reaping or sending."""
    status = state.get("state")
    return (status in run_record.ENDED and not transitions.needs_recovery(state)
            and not state.get("pending_inbox") and _heard(state)
            and (status in ("stopped", "not_needed") or state.get("tree_stopped") == _tree_stamp(state)))


def reap(run_dir, state, memory_probe=None, dead=None, *, active=None):
    """Keep dead loops and abandoned launch receipts as unfinished, explicitly recoverable work.

    A scope the kernel ended for its memory cap is the exception: that is a `fail`,
    with the cap in the reason, not an interruption to resume.  `memory_probe`
    stands in for the manager so a test can say what the scope reported without
    asking a real one.  `dead` is a receipt its caller proved names a reused pid: dead whatever
    /proc says while the record read under the lock is exactly it, else left as it is for None.
    `active` lets a status read substitute its own liveness check under the same lock.
    """
    is_active = active or run_record.process_active
    state = run_record.read_state(run_dir) or state
    if dead is None and state.get("state") not in run_record.ACTIVE and not transitions.needs_recovery(state):
        if state.get("state") not in run_record.ENDED:
            return state
        # else: an ended run whose loop may have died before its final cleanup --
        # fall through and sweep what it left behind, once per loop
    with run_record.recovery_lock(run_dir):
        state = (locked := run_record.read_state(run_dir)) or state  # a menu snapshot may predate a resume
        if dead is not None and locked != dead:
            return None
        status = state.get("state")
        if status == "queued" and state.get("slot_waiting"):
            return state  # the tick adopts dead waiters without losing their place
        if status == "stalled":
            return state  # parked by the tick; only an explicit resume moves it
        resumed_at = state.get("stall_resume_at")
        if (status in run_record.ACTIVE and isinstance(resumed_at, (int, float))
                and not isinstance(resumed_at, bool)
                and 0 <= time.time() - resumed_at < STALL_RESUME_GRACE):
            return state  # the tick stopped this loop and ordered a resume; it adopts next
        holding = state.get("resume_after")
        if (status in run_record.ACTIVE and isinstance(holding, (int, float))
                and not isinstance(holding, bool) and time.time() < holding):
            return state  # the tick is waiting out this dead loop's backoff before its next try
        if (status in run_record.ACTIVE and not launch_grace(state, time.time())
                and (dead is not None or not is_active(state))):
            cap_reason = (memory_cap_reason(state, probe=memory_probe)
                          if status == "running" else None)
            if cap_reason:
                # Asked before the scope is stopped: the Result and the cgroup
                # events are what say it was the cap, and stopping drops them.
                conclude_memory_cap(run_dir, state, cap_reason)
            else:
                restart = transitions.restart_ended(state)
                reason = ("A restart of the host ended the run's loop." if restart else
                          "Queued launcher exited before starting work." if status == "queued" else
                          "Run process exited or its identity changed.")
                if status == "running":
                    turns.stop_run_tree(state)
                transitions.interrupt(state, reason)
                ending = transitions.loop_death(state)
                if transitions.tick_resumes(state) and not (ending and not ending.get("resumed_at")):
                    # Whoever notices the death records it, so the tick's dead-loop pass reads
                    # this record as a loop to carry on rather than as an interruption somebody
                    # was already told about -- and so it counts towards the third death, unless
                    # a restart caused it. Once: one the tick recorded and held for its backoff
                    # is already there.
                    deaths = state.get("deaths")
                    state["deaths"] = [*(deaths if isinstance(deaths, list) else ()),
                                       {"at": time.time(), "pid": state.get("pid"),
                                        "reason": reason, **({"restart": True} if restart else {})}]
                run_record.save_state(run_dir, state)
        elif status == "interrupted" and not state.get("interrupted_at"):
            transitions.interrupt(state, state.get("error") or "Earlier interruption; detection time recorded now.")
            run_record.save_state(run_dir, state)
        if status in ("pass", *run_record.FAILED, "exhausted", "waiting_login",
                      "interrupted") and not is_active(state):
            swept = _tree_stamp(state)
            if state.get("tree_stopped") != swept:
                # The loop recorded its ending and died before its final cleanup, so the
                # reaper ends what it left behind. Stamped with the loop it swept for:
                # every activation records a new pid, so a resumed run is swept again
                # without anyone clearing the stamp.  Written onto the record as it stands: the
                # ending may have been handed back since this snapshot was read, and a whole
                # save would erase that receipt and type the ending twice.
                turns.stop_run_tree(state)
                mark_delivery(run_dir, state, tree_stopped=swept)
        # A death the tick resumes is nobody's news however many reaps see it before it does,
        # the tick's own included while it waits out a backoff.
        if transitions.needs_recovery(state) and not (state.get("state") == "interrupted"
                                                      and transitions.loop_death(state)
                                                      and transitions.tick_resumes(state)):
            notify_recovery(run_dir, state)
    return state


def _shell_path(path):
    """`path` as one Bash word naming its very bytes, in ASCII no locale or line end changes: as
    it is where each byte is safe to a shell, else `$'...'` with each byte not printable `\\xHH`."""
    raw = os.fsencode(path)
    if re.fullmatch(rb"[\w@%+=:,./-]+", raw):
        return raw.decode()
    return "$'" + "".join(chr(b) if 32 <= b < 127 and b not in b"'\\" else f"\\x{b:02x}" for b in raw) + "'"


def _relaunch(state, run_dir):
    """The command that tries a stopped run again: `ak run <task.md>`, `--no-merge` where its
    repository was to get no push, or `ak run --review-pr <url>` for a review, whose task file
    launched alone builds a change of its own titled after the review."""
    if state.get("review_pr"):
        return f"ak run --review-pr {state['review_pr']}"
    local = "--no-merge " if state.get("repo") and state.get("no_merge") else ""
    return f"ak run {local}{_shell_path(run_dir / 'task.md')}"


def _worktree_gone(state):
    """Whether the worktree the run recorded is gone, as `ak run resume` finds it: one that cannot
    be looked at is no proof, and may yet come back."""
    try:
        return bool(state.get("worktree")) and not Path(state["worktree"]).is_dir()
    except OSError:
        return False


def _way_on(state, run_dir, gone=None):
    """The resume a report offers: `transitions.continue_line` while the worktree stands, else ""
    -- nothing left to resume, as a FAIL at its budget already holds -- and None where the budget
    it turns on cannot be read, a record from before saved limits on a host whose settings do not
    load (`record.policy_of`).  `gone` is a look already taken (`_worktree_gone`), else one is taken now."""
    if gone is None:
        gone = _worktree_gone(state)
    if gone:
        return ""
    try:
        return transitions.continue_line(state, run_dir)
    except config.Error:
        return None


def record_result(run_dir, state, log=None, cfg=None):
    """result.md for a run that stopped rather than finished.

    The full report when there is a worktree to report on, its way on the relaunch once that
    worktree is gone, else the reason and the relaunch:
    before a worktree exists there is no diff, no rounds and no delivery, so the file carries
    the title, no verdict, why the run stopped, and the command to try again (`_relaunch`).  Never
    itself a reason a stop goes unreported: whatever goes wrong writing the full report, the
    file still says what happened and what to do about it, and the caller still notifies.
    """
    try:
        if state.get("worktree") and "round_summaries" in state and not state.get("review_pr"):
            _, body, _ = taskfile.parse_task(run_dir / "task.md")
            write_result(run_dir, state, taskfile.done_when(body, run_dir / "task.md"), log, cfg,
                         relaunch=_relaunch(state, run_dir))
            return
    except (config.Error, OSError) as exc:
        suffix = f"\n\n(the full result could not be written: {exc})"
    else:
        suffix = ""
    try:
        with delivery_lock(run_dir):
            if _stale_interruption(run_dir, state):
                return
            save_result(run_dir, "\n".join([
                result_opening(run_dir, state, cfg), "", f"VERDICT: {state.get('verdict') or 'none'}",
                "", *findings_sat(state), "## Why this run stopped", "",
                state.get("error") or "no reason was recorded", "", f"relaunch: {_relaunch(state, run_dir)}{suffix}", "",
                followup_report(state)]))
    except OSError:
        pass                            # the log below still says why
    if log is not None and state.get("error"):
        _logged(run_dir, log, f"ERROR {state['error']}")


def _logged(run_dir, log, line):
    """`log(line)`, else `line` escaped straight into the run's log.txt: a terminal that cannot
    print it, full or closed, never keeps it from a log that can take
    it, and a full log only loses it, never stopping the cleanup that follows."""
    try:
        log(line)
    except (ValueError, OSError):       # a closed stream's is a ValueError
        with suppress(OSError), (run_dir / "log.txt").open("a", encoding="ascii", errors="backslashreplace") as fh:
            fh.write(f"[{datetime.now():%H:%M:%S}] {line}\n")
