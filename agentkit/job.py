"""Several task files are one job (v5q): its receipt, its scheduler and each task's ladder.

`ak run a.md b.md` writes the job's receipt and starts each task as an ordinary run, waits
out spent budget and logins, finishes a passed task's delivery or
reruns a failed one once, and hands the job's line back to the seat that launched it.  A run
itself is `run`'s, called through the module so a test that patches the loop patches it here.
"""

import json
import math
import os
import sys
import threading
import time
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime
from pathlib import Path

from . import (box, config, deliver, gate, gitcall, handback, harness, host, notify, orch, plan,
               retention, run, staffing, task as taskfile, transitions, turns, watch)
from . import land, local_clone, record

JOB_PICKER_INTERVAL = 60  # the executor picker is re-run on every job tick, at most this often
JOB_TICK = 2              # seconds between scheduler passes over the job receipt
JOB_TERMINAL = ("merged", "passed", "failed", "blocked", "skipped", "stopped")
# A task whose work never landed: the job ends nonzero. A blocked or stopped one keeps its own
# word on the log and the status block; a skipped one never started.
JOB_UNDELIVERED = ("failed", "blocked", "stopped", "skipped")
# A job's line waiting on its record for its seat's next prompt: the line, its card and the mark
# of its typing.  Whatever answers it strikes them as one; `card_sent` says how.
LINE_SAID = dict.fromkeys(("handback_pending", "handback_card", "handback_typed"))
# ... and the tasks a resume has answered of those it tells of (`answer_job_line`), which a line
# marked handed back keeps: its harness can still be drawing it, for a resume to withdraw.
LINE_STRUCK = {**LINE_SAID, "handback_answered": None}
_JOB_MUTE = threading.local()  # per-thread job quiet: announce/notify_recovery read it, never swap it


def job_dirs():
    return sorted(d for d in config.JOBS.iterdir() if d.is_dir()) if config.JOBS.exists() else []


def receipt_path(job_dir):
    """Where a job keeps its receipt: gc, status, resume and the menu ask here, never build it."""
    return Path(job_dir) / "job.json"


def _read_receipt(path):
    try:
        state = json.loads(path.read_text())
        return state if isinstance(state, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


def read_job(job_dir):
    return _read_receipt(receipt_path(job_dir))


def read_jobs():
    """Every receipt under `config.JOBS` that parses, for the menu's job bar; OSError when the
    directory cannot be listed.  A flat `<name>.json` beside the job directories counts too,
    as the menu has always read one."""
    found = []
    for entry in sorted(config.JOBS.iterdir()) if config.JOBS.exists() else []:
        path = receipt_path(entry) if entry.is_dir() else entry
        if path.suffix == ".json" and (job := _read_receipt(path)) is not None:
            found.append(job)
    return found


def read_job_safely(job_dir):
    """gc's read of a receipt: retention's, which never follows a link or reads what is not ours."""
    return retention.read_json(receipt_path(job_dir))


def job_fingerprint(job_dir):
    """The receipt's identity, which gc's plan records and its removal compares."""
    return retention.fingerprint(receipt_path(job_dir))


def save_job(job_dir, job):
    """Write the receipt, unless a stop landed first: `record.save_state`'s guard, for a job.

    A finished receipt is never written back to unfinished, so a launcher or a resume holding
    a copy from before `ak run stop <job>` raises `StopRequested` instead of replacing it.
    The check and the write hold the lock the stop marks under.
    """
    with record.recovery_lock(job_dir):
        _stage_job(job_dir, job).replace(receipt_path(job_dir))


def _stage_job(job_dir, job):
    """Keep the recovery lock until this save is published or discarded."""
    if not job.get("finished_at") and (read_job(job_dir) or {}).get("finished_at"):
        raise record.StopRequested(f"{Path(job_dir).name} was stopped")
    tmp = receipt_path(job_dir).with_suffix(".tmp")
    tmp.write_text(json.dumps(job, indent=2, ensure_ascii=False))
    return tmp


def job_claim(job_dir, current, seen):
    """Refuse a resume's claim unless the receipt as it stands under its lock, `current`, still
    names the launcher the resume found dead in `seen`, unfinished.

    A claim writes the claimant's pid, and only a job's owner starts its tasks, so of every
    resume that found the same launcher dead, the first owns the job and the rest stand down
    here.  What it claims is `current`, never its older read: the dead launcher's last save and
    gc's tidying since that read both stand.  `seen` None claims nothing.
    """
    if seen is None:
        return
    if current.get("finished_at"):
        raise record.StopRequested(f"{Path(job_dir).name} was stopped")
    owner = ("pid", "process_identity")
    if [current.get(key) for key in owner] != [seen.get(key) for key in owner]:
        raise config.Error(f"{Path(job_dir).name} was taken over since this resume read it")


def job_logger(job_dir):
    def log(message):
        line = gitcall.shown(f"{datetime.now():%H:%M:%S} {message}")
        gitcall.tell(line, flush=True)
        if not gitcall.log_is_stdout(Path(job_dir)):
            with (Path(job_dir) / "log.txt").open("a") as fh:
                fh.write(line + "\n")
    return log


def in_order(state):
    """Whether that run is a task of an ordered job, whose one line says its endings and its
    going live for it: none of its tasks wakes its seat on its own."""
    job = state.get("job_id") and read_job(config.JOBS / state["job_id"])
    return bool(job and (job.get("opts") or {}).get("--in-order") and job_tells(job, state))


def job_tells(job, state):
    """Whether the job's line tells of that run's ending: one after the job's own, of a run
    resumed once the job had ended, is past that line and the run's."""
    return not (job.get("finished_at") and (state.get("finished_at") or 0) > job["finished_at"])


def waits_live(job):
    """Whether an ordered job's line of every task delivered waits for a merge it tells of to go
    live (`watch.awaiting_live`) while its seat's plan has no open line: that line is the seat's
    only word of its going live (`in_order`), so typed now it wakes a seat with nothing to do
    but wait on the deploy.  It stays pending, and a tick types it once none waits or the health
    window is past.  A line in the composer keeps its Enter."""
    if (not (job.get("opts") or {}).get("--in-order") or job.get("handback_typed")
            or any(task["state"] in JOB_UNDELIVERED for task in job["tasks"])):
        return False
    states = (record.read_state(config.RUNS / task["run_id"])
              for task in job["tasks"] if task.get("run_id"))
    # awaiting_live first: it alone reads a record's finished_at only as a number
    if not any(state and watch.awaiting_live(state) and job_tells(job, state) for state in states):
        return False
    try:
        return not any(plan.is_open(line) for line in plan.lines(job["seat"]))
    except plan.UnreadablePlan:         # an unreadable plan proves nothing done: seat owes work
        return False
    except (OSError, config.Error):     # an unread seat waits: it cannot say it owes work
        return True


def job_task_by_name(job, name):
    for task in job["tasks"]:
        if task["name"] == name:
            return task
    return None


def job_for_run(run_id):
    """(job_dir, job, task) holding that run, or None: a run belongs to at most one job.

    Read-only.  A stop asks the receipt's own `job_id` first; this is the fallback for
    receipts a previous version wrote.
    """
    for job_dir in job_dirs():
        job = read_job(job_dir)
        if not job or not isinstance(job.get("tasks"), list):
            continue
        for task in job["tasks"]:
            if isinstance(task, dict) and task.get("run_id") == run_id:
                return job_dir, job, task
    return None


def job_scheduler_owns(run_id, state):
    """Whether the run's pid is still a live job scheduler's, not one loop's.

    The stamp alone cannot say: a task resumed by hand keeps its `job_id` but runs
    under its own pid, and stopping it must end that loop like any run of its own.
    Only a job that is still alive and still owns this exact pid spares the tree.
    """
    job = None
    if state.get("job_id"):
        job_dir = config.JOBS / state["job_id"]
        if (job_dir / "job.json").exists():
            job = read_job(job_dir)
    if job is None:
        found = job_for_run(run_id)
        job = found[1] if found else None
    if not job or job.get("pid") != state.get("pid"):
        return False
    try:
        return bool(record.process_active(job))
    except (TypeError, ValueError, AttributeError, OSError):
        return False  # an old receipt with no pid to check owns nothing live


def job_make_id(first_title):
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    base = f"{stamp}-{gitcall.slugify(first_title)}"
    job_dir = config.JOBS / base
    n = 1
    while job_dir.exists():
        n += 1
        job_dir = config.JOBS / f"{base}-{n}"
    return job_dir


def forget_owner_words(report):
    """Take the owner's words, and the cursor that followed them, out of every job receipt and
    seat record that still holds them.  Receipts once saved them for a delivery check that was
    never built; nothing read them, and one held a key the owner had pasted.  Every collection
    pass runs it: a job of an older install still running saves its copy again, and the next
    pass takes it out again.  A record is rewritten only when retention proves it, and the lock
    and temporary file its write opens, ours (no link, no hard link); one that cannot be read
    or written stays as it is for the next pass, and the rest go on."""
    for job_dir in retention.children(config.JOBS):
        path = receipt_path(job_dir)
        try:
            if not _ours(path, job_dir / record.RECOVERY_LOCK, path.with_suffix(".tmp")):
                continue
            with record.recovery_lock(job_dir):
                receipt = read_job_safely(job_dir)
                if not receipt or not {"owner_words", "owner_words_cursor"} & receipt.keys():
                    continue
                save_job(job_dir, {key: value for key, value in receipt.items()
                                   if key not in ("owner_words", "owner_words_cursor")})
        except OSError:
            continue
        report(f"gc: removed the owner's saved words from job {job_dir.name}")
    for seat, _ in config.seat_files("session"):
        try:
            path = config.session_path(seat)    # what update_session writes: the name normalized
            if (_ours(path, config.record_lock_path(path), path.with_suffix(".tmp"))
                    and "owner_words_cursor" in (retention.read_json(path) or {})):
                config.update_session(seat, owner_words_cursor=None)
        except (OSError, config.Error):
            continue


def _ours(path, *beside):
    """Retention's proof that a record and whatever already stands beside it are ours."""
    return retention.safe(path) and not any(
        retention.present(other) and not retention.safe(other) for other in beside)


def job_source(path):
    try:
        text = path.read_text()
    except UnicodeDecodeError as exc:
        raise config.Error(f"{path}: {exc}") from exc
    # An empty file or part of the opening fence cannot tell us the repo was omitted.
    if "---".startswith(text.strip()):
        raise config.Error(f"{path}: incomplete task")
    return text


def job_repo(meta, path):
    overrides = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_IMPLICIT_WORK_TREE"}
    if meta.get("repo") or overrides.isdisjoint(os.environ):
        return run.task_repo(meta, path)
    # A project appearing during Git discovery must not validate an inherited checkout.
    if project := run.task_project(None, str(path)):
        return project.resolve()

    def top(env=None):
        try:
            return gitcall.git(".", "rev-parse", "--show-toplevel", env=env, decode=os.fsdecode)
        except gitcall.Stopped:
            raise
        except config.Error:
            # A bare repository can supply a worktree without a .git entry. Ask Git first.
            if gate._has_git_checkout("."):
                raise
            return None

    checkout = top(dict.fromkeys(overrides))
    if checkout != top():
        raise config.Error(f"{path}: Git overrides point outside the launch checkout. "
                           "Clear them or set repo: in the task.")
    if checkout is None:
        return None
    repo = Path(checkout.removesuffix("\n")).resolve()
    raw = os.fsencode(repo)
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        raise config.Error(f"Git checkout path is not valid UTF-8: {raw!r}") from None
    return repo


def job_create(cfg, task_paths, opts, parallel, *, plan_lines=False):
    """Build the job receipt before the first run starts; every change after saves it again."""
    if opts.get("--no-worktree"):
        raise config.Error("--no-worktree runs in the repo's current branch: one checkout cannot "
                           "hold a job of concurrent tasks; drop the flag so each task gets its "
                           "own worktree")
    if opts.get("--in-order") and opts.get("--no-merge"):
        raise config.Error("--in-order starts each task once the one before it merged, and "
                           "--no-merge merges none; drop one of them")
    infos = []
    for raw in task_paths:
        path = Path(raw).expanduser().resolve()
        if not path.is_file():
            raise config.Error(f"no such task file: {path}")
        meta, body, title = taskfile.parse_task(path, job_source(path))
        cmds = taskfile.done_when(body, path)
        infos.append({"path": path, "meta": meta, "title": title,
                      "name": path.name, "cmds": cmds})
    seen = {}
    for info in infos:
        if info["name"] in seen:
            raise config.Error(f"{info['path']}: another task file in the job is already called "
                               f"{info['name']!r} ({seen[info['name']]}); the job keys tasks "
                               "and threads on that basename, so rename one")
        seen[info["name"]] = info["path"]
    for info in infos:
        checkout = job_repo(info["meta"], info["path"])
        info["checkout"] = checkout
        refusal = job_refusal(cfg, info["meta"], info["cmds"], info["path"], opts, checkout)
        if refusal:
            raise config.Error(f"{info['path']}: {refusal}")
        run.require_project_contract(checkout)
    if not opts.get("--anyway"):
        for info in infos:
            rivals = run.already_under_way(info["path"], info["checkout"], info["title"], info["cmds"])
            if rivals:
                first = rivals[0]
                detail = ", ".join(first["files"]) if first["files"] \
                    else f"task file {first['task_file']}"
                if len(rivals) > 1:
                    detail += f" and {len(rivals) - 1} more"
                try:
                    started = datetime.fromtimestamp(first["started"]).strftime("%H:%M")
                except (OSError, OverflowError, ValueError, TypeError):
                    started = "??:??"
                seat = first["seat"] or "nobody's"
                raise config.Error(
                    f"{info['path']}: this looks already under way: {first['id']} ({seat}, "
                    f"started {started}, \"{first['title']}\") shares {detail}; "
                    f"{run.rival_advice()}")
    # an ordered job holds one run at a time
    with run.launch_admission(1 if opts.get("--in-order") else len(infos)):
        seat = config.current_session()
        if plan_lines:
            taken = run.claimed_plan_lines(seat)
            for info in infos:
                line, check = run.claim_plan_match(seat, info["path"], info["cmds"], taken,
                                                   repo=info["checkout"])
                if not line:
                    raise config.Error(run.missing_plan_line(info["path"]))
                info["reservation"] = {"plan_line": line, "plan_check": check}
        return write_job(infos, seat, opts, parallel)


def write_job(infos, seat, opts, parallel):
    destinations = {None: {"repo": None}}
    for info in infos:
        repo = info["checkout"]
        if repo not in destinations:
            origin = local_clone.origin_digest(repo)
            destinations[repo] = {"repo": str(repo),
                                  "clone_id": local_clone.identity(repo, create=True),
                                  "origin_digest": origin}
    job_dir = job_make_id(infos[0]["title"])
    job_dir.mkdir(parents=True)
    (job_dir / "log.txt").touch()
    job = {"job_id": job_dir.name, "seat": seat, "started_at": time.time(), "finished_at": None,
           "parallel": parallel, "executor_history": [], **record.process_owner(), "cwd": os.getcwd(),
           "opts": {key: opts.get(key) for key in ("--rounds", "--exec", "--review",
                                                   "--no-merge", "--no-worktree", "--anyway",
                                                   "--first", "--in-order")},
           "tasks": [{"name": info["name"], "title": info["title"], "state": "queued",
                      "run_id": None, "executor": None, "reviewer": None,
                      "started_at": None, "finished_at": None, "task_file": str(info["path"]),
                      **destinations[info["checkout"]],
                      **info.get("reservation", {"plan_line": None})}
                     for info in infos]}
    save_job(job_dir, job)
    return job_dir, job


def job_next_executor(cfg, current, workers=None):
    """The next model after `current` in the run's worker list (`config.workers` without), or None.

    A rerun is still that run's executor pick: the rotation goes around the list its
    session bound it to, never wider.
    """
    # a list given is the list, empty too: reading the seat again could find other marks
    order = list(workers) if workers is not None else config.workers(cfg)
    if current in order:
        rest = order[order.index(current) + 1:] + order[:order.index(current)]
    else:
        rest = order
    for name in rest:
        if name != current:
            return name
    return None


def job_classify(run_state, cfg):
    """A finished run's job state: merged, passed (no merge was asked, or the target already
    had the work), blocked or failed.

    `blocked` is a failure like any other -- see `JOB_UNDELIVERED` -- and it keeps its own word because no resume, rerun or larger budget can move it: the task
    itself is what was wrong, and only a new task written for it can go anywhere.
    A `stopped` run keeps its own word the same way: deliberately ended, nothing to retry.
    """
    if run_state.get("state") == "stopped":
        return "stopped"
    if run_state.get("state") == "blocked":
        return "blocked"
    if run_state.get("state") == "not_needed":
        return "passed"
    if run_state.get("merged"):
        # delivered: a fact no later config -- a model removed since -- can take back
        return "merged"
    # a PASS verdict outlives a crash after review: only a run that ended `pass` delivered
    if run_state.get("state") == "pass" and transitions.review_pass(run_state, cfg, ended=True):
        if run_state.get("no_merge") or run_state.get("scratch") or run_state.get("on_target"):
            return "passed"
        if str(run_state.get("target") or "").lower() == "none":
            return "passed"
        return "failed"
    return "failed"


def job_verdict_line(task, run_state=None):
    """The one per-task line for the job log and `ak run status`."""
    name = task["name"]
    if task["state"] == "skipped":
        # a task an ordered job never started; a receipt from before `after:` went says its own
        return task.get("verdict_line") or f"{name}: not started"
    if task["state"] == "stopped":
        return f"{name}: stopped"
    if task["state"] == "blocked":
        why = " ".join(((run_state or {}).get("error") or task.get("findings") or "").split())
        return f"{name}: BLOCKED: {why or 'the task cannot be completed as written'}"
    if task["state"] in ("merged", "passed"):
        rounds = len((run_state or {}).get("round_summaries") or [])
        word = "merged" if task["state"] == "merged" else "passed"
        pr = (run_state or {}).get("pr")
        tail = f" {pr}" if word == "merged" and pr and str(pr).startswith("http") else ""
        return f"{name}: PASS, {word} after {rounds} rounds{tail}".replace(" after 0 rounds", "")
    rounds = len((run_state or {}).get("round_summaries") or [1])
    rerun = task.get("rerun_executor")
    if task.get("resume_attempted") and rerun:
        return (f"{name}: FAIL after {rounds} rounds, resumed once, rerun on {rerun}, "
                "still failing: needs you")
    if task.get("resume_attempted"):
        return f"{name}: FAIL after {rounds} rounds, resumed once, still failing: needs you"
    if rerun:
        return f"{name}: FAIL after {rounds} rounds, rerun on {rerun}, still failing: needs you"
    return f"{name}: FAIL after {rounds} rounds: needs you"


def seat_line(job_dir, line):
    """The job's `line` as its seat can be handed it (`watch.too_long`), cut as a run's notice is
    (`handback.seat_notice`): as it is while it fits, else its reason cut at a word and the whole
    of it in `ending.txt`, which the cut line names as its result."""
    if not watch.too_long(line):
        return line
    whole = job_dir / "ending.txt"
    whole.write_text(line + "\n")
    tail = f"… Result: {config.tilde(whole)}. Decide the next step."
    said = line.rpartition(". Result: ")[0][:watch.longest()]    # no word past it can fit
    while said and watch.too_long(said + tail):
        said = said.rpartition(" ")[0]
    return said + tail


def _receipt_fields(job_dir, job):
    """Identify this job and attempt on a seat's keyboard input receipt (`watch._send_line`)."""
    return {"job": {"id": Path(job_dir).name,
                    **{key: job[key] for key in ("pid", "finished_at", "interrupted_at")
                       if key in job}}}


def receipt_eligible(sent):
    """Whether a seat input receipt is still eligible to be finished from the composer.

    Untagged receipts pass through.  A job's keyboard receipt stays eligible only while the
    same attempt of that job still holds a matching keyboard `handback_typed` mark on its
    pending line or has recorded `card_sent` as `"handback"` (drawing can lag behind either);
    one answered (`"resumed"`), unmarked, carded, removed, unreadable or replaced is rejected.
    """
    if not isinstance(sent, dict) or "job" not in sent:
        return True
    tag = sent["job"]
    job_id = tag.get("id") if isinstance(tag, dict) else None
    if (not isinstance(job_id, str) or not job_id
            or Path(job_id).name != job_id or job_id in (".", "..")):
        return False
    current = read_job(config.JOBS / job_id)
    if current is None or not handback.same_attempt(tag, current):
        return False
    card = current.get("card_sent")
    if isinstance(card, dict) and card.get("kind") == "handback":
        return True
    text = sent.get("text")
    typed = current.get("handback_typed")
    return (bool(current.get("handback_pending"))
            and isinstance(text, str) and bool(text)
            and isinstance(typed, dict) and not _direct(typed)
            and typed.get("line") == text)


def _hand_back_pending(job_dir, job, line, log, busy=None):
    return job_hand_back(
        job["seat"], line, log, job.get("handback_typed"),
        lambda mark: _marked(job_dir, job, handback_typed=mark), busy=busy,
        receipt_fields=_receipt_fields(job_dir, job),
        prepare=lambda mark: _prepare_job_mark(job_dir, job, mark))


def job_hand_back(seat, line, log, typed=None, receipt=lambda mark: None, *, busy=None,
                  receipt_fields=None, prepare=None):
    """Type a finished job's line into its seat: `sent`, `busy` or `gone`.

    The seat has to be found and typed into in the same world -- see `launcher_world` -- and
    only at its own prompt, exactly as a single run's ending is handed back.  `busy` is a seat
    that is there with a turn in flight: the line waits on the job's record and the tick types
    it at the next quiet prompt, because a seat still in its chair is never a reason to ask the
    owner instead, and nor is one the tick has yet to reopen (`watch.slept`).  Only `gone` is.
    `typed` and `receipt` are the job record's side of `watch.type_at_prompt`'s: a line in the
    composer is never typed a second time.  A line `watch.too_long` refuses is never typed.
    A mark of a result offered directly (`_direct`) is only looked for in its conversation.
    """
    try:
        seat = config.resolve_session(seat)     # a receipt names the seat as it was launched
    except (OSError, config.Error):             # a seat unread says nothing either way
        return "busy"
    if _direct(typed):
        try:
            seen = harness.load(typed.get("harness")).result_seen(
                seat, typed.get("conversation"), typed.get("text"),
                typed.get("message_id"), deadline=time.monotonic() + watch.SENT_WAIT,
                offered_at=typed.get("at"))
        except (OSError, config.Error):     # a mark or conversation unread says nothing either way
            seen = None
        return "sent" if seen else "busy"
    # A typed line waits for its own Enter, independently of whether the seat takes new lines.
    fresh = busy is not None and not typed
    if fresh and seat in busy:
        return "busy"
    try:
        answer = _offer_job_line(seat, line, log, typed=typed, receipt=receipt,
                                 receipt_fields=receipt_fields, prepare=prepare)
    except (OSError, config.Error):             # a seat unread mid-offer says nothing either way
        answer = "busy"
    if fresh and answer == "busy":
        busy.add(seat)
    return answer


def _direct(typed):
    """Whether that mark is of a result offered to its conversation directly: it went in
    through no composer, so only its own turn seen there delivers it, and whatever else is read
    -- no seat, no input receipt, another line pending since -- never says it did not arrive."""
    return isinstance(typed, dict) and "message_id" in typed


def _offer_job_line(seat, line, log, **delivery):
    refusal = watch.too_long(line)
    if refusal:
        log(f"WARN {line[:60]}… not handed to {seat}: {refusal}")
        return "busy"
    with handback.launcher_world(seat) as live:
        if not live:
            return "busy" if watch.slept(seat) else "gone"
        if watch.type_at_prompt(orch.find(seat) or {"name": seat}, line, log, **delivery):
            return "sent"
    return "busy"


@contextmanager
def _current_delivery(job_dir, job):
    with ExitStack() as held:
        try:
            held.enter_context(handback.delivery_lock(job_dir))
            held.enter_context(record.recovery_lock(job_dir))
        except FileNotFoundError:   # its directory is gone, job.json with it
            yield None
            return
        current = read_job(job_dir)
        yield current if current is not None and handback.same_attempt(job, current) else None


def _intact(path, expected, before):
    try:
        return retention.fingerprint(path) == before and _read_receipt(path) == expected
    except OSError:
        return False


@contextmanager
def _prepare_job_mark(job_dir, job, mark):
    """A full disk must stop the text itself. Only accepted keys earn the staged mark."""
    with _current_delivery(job_dir, job) as current:
        if current is None or not current.get("handback_pending"):
            raise config.Error(f"job {job_dir.name} has moved on: its delivery mark was refused")
        path = receipt_path(job_dir)
        before = retention.fingerprint(path)
        staged = {**current, "handback_typed": mark}
        tmp = _stage_job(job_dir, staged)
        try:
            staged_before = retention.fingerprint(tmp)

            def publish():
                try:
                    tmp.replace(path)
                except OSError:
                    # A single transient rename failure after literal keys went in must not strand
                    # the mark; retry once only while both files still match what was staged.
                    if not (_intact(tmp, staged, staged_before)
                            and _intact(path, current, before)):
                        raise
                    tmp.replace(path)
                job["handback_typed"] = mark

            yield publish
        finally:
            tmp.unlink(missing_ok=True)


def _write_job_delivery(job_dir, job, marks, *, pending=False):
    def onto(receipt):
        for key, value in marks.items():
            if value is None:
                receipt.pop(key, None)
            else:
                receipt[key] = value

    with _current_delivery(job_dir, job) as current:
        if current is None or (pending and not current.get("handback_pending")):
            return False
        if marks:
            onto(current)
            save_job(job_dir, current)
            onto(job)
        return True


def mark_job_delivery(job_dir, job, **marks):
    """`mark_delivery` for a job: write what its delivery decided and nothing else.

    The job's own loop owns the rest of `job.json` -- every task's state and verdict -- and
    keeps writing it while the tick is here.  A whole save from this side would put a copy of
    the tasks from before back over them, and a job resumed since this copy was taken is no
    more this delivery's to mark than a resumed run is.  A mark given as None is removed.

    Read under both locks, in the loop's order, so no save lands between the read and the
    write.  A receipt that cannot be read is no attempt to mark: the caller's copy written in
    its place would recreate a removed job or put an old attempt over a newer one.  The
    caller's copy takes the marks only once they are saved.  False when nothing was written.
    """
    return _write_job_delivery(job_dir, job, marks)


def _offer_owner_notice(job_dir, job, seat, card, log, *, clear_before=False):
    """Offer a gone seat's job notice to the owner, only if this attempt still owes it.

    Re-checks under both locks before calling the notifier, so a job removed, unreadable,
    superseded or already answered during `job_hand_back` gets no call and stays untouched.
    The launcher defers clearing the pending seat line until the temporary notice file is
    written, right before publication (`clear_before`), and saves `card_pending` before
    logging a refusal; the tick keeps the line pending until the notifier and refusal log
    finish so a transient error retries on the next pass.  If writing that temporary notice
    file fails before publication begins, both callers leave the pending handback intact for
    the next tick.  Returns False only when a notice was offered and refused.
    """
    if not _write_job_delivery(job_dir, job, {}, pending=True):
        return True
    cleared = False
    aborted = False
    temp_write_failed = False

    def clear_pending():
        nonlocal cleared, aborted
        if _write_job_delivery(job_dir, job, LINE_STRUCK, pending=True):
            cleared = True
            return True
        aborted = True
        return False

    def temp_write_error(_exc):
        nonlocal temp_write_failed
        temp_write_failed = True

    extra = {"on_temp_write_error": temp_write_error}
    if clear_before:
        extra["before_publish"] = clear_pending
    rc = notify.shaped("needs", card, session=seat,
                       event_id=f"job:{job.get('job_id')}:{job.get('finished_at')}",
                       **extra)
    if aborted:
        return True
    if rc == 0:
        if clear_before and not cleared:
            mark_job_delivery(job_dir, job, **LINE_STRUCK)
        mark_job_delivery(job_dir, job, card_sent={"kind": "needs",
                                                   "at": job.get("finished_at")},
                          **({} if clear_before else LINE_STRUCK))
        return True
    warning = ("WARN job card was not accepted; retry required" if clear_before
               else f"WARN job {Path(job_dir).name}: its card was not accepted; retry required")
    if temp_write_failed:
        log(warning)
        return False
    if clear_before:
        if not cleared:
            mark_job_delivery(job_dir, job, **LINE_STRUCK)
        mark_job_delivery(job_dir, job, card_pending=True)
        log(warning)
    else:
        log(warning)
        mark_job_delivery(job_dir, job, card_pending=True, **LINE_STRUCK)
    return False


def _marked(job_dir, job, **marks):
    """`mark_job_delivery` for what must not go on without its mark -- the Enter of the line it
    marks, a retry going on as if the line it answers were answered: a job moved on since
    raises, as a failed write does."""
    if not mark_job_delivery(job_dir, job, **marks):
        raise config.Error(f"job {job_dir.name} has moved on: its delivery mark was refused")


def pending_handbacks():
    """The jobs whose result waits for each seat, in the tick's delivery order."""
    pending = {}
    try:
        directories = job_dirs()
    except OSError:
        return pending
    for directory in directories:
        job = read_job(directory)
        if not job or not job.get("handback_pending"):
            continue
        seat = job.get("seat")
        if isinstance(seat, str) and seat:
            try:
                pending.setdefault(config.resolve_session(seat), []).append(directory.name)
            except config.Error:
                continue
    return pending


def riding(session):
    """(when it ended, its line) of each job a prompt starting a turn in `session` tells it of, as
    `handback.riding` does a run: left to a quiet prompt they pile up, a turn each.  Not one
    already in the composer or queued, nor one being handed back now."""
    told = []
    for name in pending_handbacks().get(session, ()):
        job_dir = config.JOBS / name
        # one that cannot be read or marked is left to the tick
        with (suppress(config.Error, OSError, ValueError, KeyError, TypeError),
              handback.delivery_lock(job_dir, wait=False) as held):
            job = held and read_job(job_dir) or {}
            line, ended = job.get("handback_pending"), job.get("finished_at")
            if line and not job.get("handback_typed") and not waits_live(job):
                line = seat_line(job_dir, line)
                if mark_job_delivery(job_dir, job, **LINE_SAID,
                                     card_sent={"kind": "handback", "at": ended}):
                    told.append((ended or 0, line))
    return told


def deliver_job_handbacks(log):
    """Hand a finished job's line to a seat that was mid-turn when it ended, at the next prompt.

    The tick's pass for jobs, and the same promise a run's `handback_pending` carries: once,
    at the next quiet prompt, and the owner is asked only once the seat is gone.  Two ticks
    can overlap, so the line is read, typed and struck off inside the job's own
    `delivery_lock`, exactly as a run's ending is: whoever takes it second finds nothing left
    to say.
    """
    busy = set()
    for job_dir in job_dirs():
        with handback.delivery_lock(job_dir):
            job = read_job(job_dir)
            line = (job or {}).get("handback_pending")
            seat = (job or {}).get("seat")
            if not line or not seat or waits_live(job):
                continue
            try:    # a line offered directly is never typed again: it needs no preparing
                line = line if _direct(job.get("handback_typed")) else seat_line(job_dir, line)
            except OSError as exc:
                log(f"WARN job {job_dir.name}: cannot prepare its handback: {exc}")
                continue
            answer = _hand_back_pending(job_dir, job, line, log, busy)
            if answer == "busy":
                continue
            # the card says what the job's own card says, never the typed line: that one
            # names a path, and a path is the last thing a seat's row or a phone has room for
            card = job.get("handback_card") or line
            if answer == "sent":
                log(f"handed job {job_dir.name} back to the {seat} seat")
                mark_job_delivery(job_dir, job, card_sent={"kind": "handback",
                                                           "at": job.get("finished_at")},
                                  **LINE_SAID)
            else:
                _offer_owner_notice(job_dir, job, seat, card, log)


def answer_job_line(state):
    """A resume of a job's run, or a retry of its delivery, answers the line its job left
    waiting for its seat, as it answers the run's own (`handback.clear_delivery`): that line
    speaks of an ending the run no longer has, so it is typed to no seat and carded to no owner,
    and the seat's wait on the job is told by the run's own ending to come.  A line telling of
    several tasks stays until each of their runs is resumed.  A line marked handed back is
    answered too: its harness can still be drawing it, and its Enter waits on that mark
    (`receipt_eligible`).  Under the job's delivery lock, which a tick typing that line holds
    until it is said."""
    found = state.get("run_id") and job_for_run(state["run_id"])
    if not found:
        return
    job_dir, _, task = found
    with handback.delivery_lock(job_dir):
        job = read_job(job_dir) or {}
        ender = job_ender(job)
        told = {each["name"] for each in ([ender] if ender else job_failed(job))}
        said = (job.get("handback_pending")
                or (job.get("card_sent") or {}).get("kind") == "handback")
        if not said or task["name"] not in told:
            return
        answered = sorted({*(job.get("handback_answered") or ()), task["name"]})
        if told - {*answered}:
            _marked(job_dir, job, handback_answered=answered)
        else:
            _marked(job_dir, job, card_sent={"kind": "resumed", "at": job.get("finished_at")},
                    **LINE_STRUCK)


def job_ender(job):
    """An ordered job ends at its first task that did not merge: that task's line is the job's."""
    if (job.get("opts") or {}).get("--in-order"):
        return next((task for task in job["tasks"] if task["state"] != "merged"), None)
    return None


def job_failed(job):
    """Each task that delivered nothing and needs someone: one its owner stopped was ended on
    purpose, and needs nobody."""
    return [task for task in job["tasks"]
            if task["state"] in JOB_UNDELIVERED and task["state"] != "stopped"]


def job_block_line(job):
    """`job <id>: 2 running, 1 queued, 3 merged` for `ak run status`."""
    counts = {}
    for task in job["tasks"]:
        counts[task["state"]] = counts.get(task["state"], 0) + 1
    parts = []
    if counts.get("running"):
        parts.append(f"{counts['running']} running")
    if counts.get("queued"):
        parts.append(f"{counts['queued']} queued")
    known = ("merged", "passed", "skipped", "failed", "blocked", "stopped")
    for state in known:
        if counts.get(state):
            parts.append(f"{counts[state]} {state}")
    # a task whose launcher is gone reads its run's own word (`job_now`): `2 interrupted`
    parts += [f"{count} {state}" for state, count in counts.items()
              if state not in (*record.ACTIVE, *known)]
    return f"job {job['job_id']}: {', '.join(parts) if parts else 'no tasks'}"


def job_now(job, alive, cfg=None, index=None):
    """The job as its runs stand now, for `ak run status`.

    A job writes a task's word and line when the task settles and never again, so a run
    resumed and merged since would still read FAIL, and a task whose launcher died would
    still read `running` over a run that was interrupted.  A settled task, and every task of
    a job whose launcher is gone (`alive` false), reads its run's current state instead; a
    task the live launcher still drives keeps its word, since its ladder may yet resume or
    rerun the run.  A line stops saying `needs you` once the job's own line was handed back
    to its seat, or once the task's run is `settled`.  The job's record is never written; its
    runs are reaped as the listing reaps every run, so a dead loop reads as one.
    """
    handed = ((job.get("card_sent") or {}).get("kind") == "handback"
              or bool(job.get("handback_pending")))
    tasks = []
    for task in job["tasks"]:
        run_state = handback.reap(config.RUNS / task["run_id"], {}) if task.get("run_id") else {}
        if run_state.get("state") and (not alive or task.get("state") in JOB_TERMINAL):
            ended = run_state["state"] in record.ENDED
            # a merge is merged whatever today's config makes of its review's providers
            word = ("merged" if run_state.get("merged") else
                    job_classify(run_state, transitions.report_config(cfg)) if ended else
                    {"waiting": "waiting to merge"}.get(run_state["state"], run_state["state"]))
            # a run that finished after the job wrote its line has new rounds to tell
            if word != task.get("state") or (
                    (run_state.get("finished_at") or 0) > (task.get("finished_at") or 0)):
                task = {**task, "state": word, "verdict_line": (
                    job_verdict_line({**task, "state": word}, run_state) if ended
                    else f"{task['name']}: {word}")}
        if task.get("verdict_line") and (handed or transitions.settled(run_state, index)):
            task = {**task, "verdict_line": task["verdict_line"].replace(": needs you", "")}
        tasks.append(task)
    return {**job, "tasks": tasks}


def job_allocate_run_dir(title):
    """An ordinary run directory with a name no concurrent task takes: mkdir wins the race."""
    run_id = f"{datetime.now():%Y%m%d-%H%M}-{gitcall.slugify(title)}"
    n = 1
    while True:
        run_dir = config.RUNS / (run_id if n == 1 else f"{run_id}-{n}")
        try:
            run_dir.mkdir(parents=True)
        except FileExistsError:
            n += 1
            continue
        (run_dir / "log.txt").touch()
        return run_dir


@contextmanager
def job_muted():
    """A job sends nothing per finished task: blocked runs still speak.

    A counter on thread-local state, so threads entering and leaving interleave safely --
    no globals are swapped and nothing is left behind. `announce` and `notify_recovery`
    read it and stay quiet only for finished attempts (pass/fail/error, which carry
    `recovery_pending` after a resume); genuinely blocked runs notify as today.
    """
    _JOB_MUTE.depth = getattr(_JOB_MUTE, "depth", 0) + 1
    try:
        yield
    finally:
        _JOB_MUTE.depth -= 1


def job_started(state):
    """Whether this process is a task its job started in a scope of its own (`job_scoped`).

    The job's quiet is thread-local in its own process.  A task it placed apart inherits the
    job's directory in its environment instead, and names that job on its receipt.
    """
    return bool(state.get("job_id")) and \
        Path(os.environ.get(config.JOB_DIR_ENV) or "").name == state["job_id"]


@contextmanager
def job_adopting(run_name):
    """While the job adopts one run, that run's recovery notice stays unsent.

    The scheduler reaps the run to learn its state, then resumes it itself seconds
    later: a "do not automatically rerun it" message now would be per-task noise the
    job immediately contradicts. Thread-local like `job_muted`, and it names the run
    so a glance at the flag says whose notice is held.
    """
    previous, _JOB_MUTE.adopt = getattr(_JOB_MUTE, "adopt", None), run_name
    try:
        yield
    finally:
        _JOB_MUTE.adopt = previous


def job_budget_exhausted(run_state):
    """Whether an `exhausted` run is spent provider budget (wait) rather than a stop.

    The run says so itself: `quota_dry`, the flag the tick resumes it by, whatever words the
    provider refused in.  On a record without it only these messages mean more budget later:
    gate meters at 100% and no eligible reviewer. A twice-silent reviewer names the same spare
    shortage but spends reviewer turns on every resume, so it waits capped below
    instead. A stopped tool, a refused prompt, or a structural delivery complaint
    needs the owner instead.
    """
    text = run_state.get("error") or ""
    return bool(run_state.get("quota_dry")) or "100% used" in text or (
        "no eligible reviewer" in text and "gave no verdict twice" not in text)


def job_transport_exhausted(error):
    """Whether an `exhausted` error spends reviewer turns on every resume: a reviewer
    dying on API/transport errors, or one that twice answered without a verdict.

    The meters read healthy either way, so the picker keeps passing and every resume
    re-spends reviewer turns before failing again: the wait is capped, never forever.
    """
    text = error or ""
    return "API/transport errors" in text or "gave no verdict twice" in text


def job_round_shortfall(run_state):
    """Whether an `exhausted` run is really a spent round budget, which only more rounds fix.

    Integration invalidating the review at the last round (and a merge error with a
    pending review) raises `Exhausted` with outstanding `review_pending` work that only
    a resume finishes -- the run itself prints the way on. The ladder treats this like a
    FAIL at its budget that no review failed: no more rounds, since three is the budget,
    but the one rerun on the next executor model, rather than the budget wait (which would
    never help) or a failure on the spot.
    """
    if run_state.get("state") != "exhausted":
        return False
    if run_state.get("review_pending"):
        return True
    return "round budget" in (run_state.get("error") or "")


def job_wait_budget(job_dir, job, task, log, lock, error, where, rounds=None):
    """Requeue a budget-exhausted task with pacing; transport outages get a cap.

    Gate-meter exhaustion waits indefinitely -- the spec never fails a task for lack of
    budget, and the resume spends no model turn while the picker still says exhausted.
    A transport outage does spend (reviewer turns with backoff on every resume), so
    after `JOB_TRANSPORT_WAITS` paced waits the task needs its owner instead of
    burning turns silently forever. The cap counts one outage, not history: when the
    attempt completed more rounds than the last wait saw, a new episode starts at one.
    Returns True when the task now waits in `queued`.
    """
    if job_transport_exhausted(error):
        last = task.get("transport_rounds")
        if rounds is not None and last is not None and rounds > last:
            waits = 1
        else:
            waits = task.get("transport_waits", 0) + 1
        task["transport_waits"] = waits
        task["transport_rounds"] = rounds
        if waits > JOB_TRANSPORT_WAITS:
            task.update(state="failed", finished_at=time.time(),
                        verdict_line=f"{task['name']}: FAIL: needs you ({error[:300]})",
                        findings=error)
            with lock:
                save_job(job_dir, job)
            log(task["verdict_line"])
            return False
    else:
        task["exhausted_waits"] = task.get("exhausted_waits", 0) + 1
    task["budget_wait"] = True
    task["retry_after"] = time.time() + JOB_PICKER_INTERVAL
    task["state"] = "queued"
    with lock:
        save_job(job_dir, job)
    count = task.get("transport_waits") or task.get("exhausted_waits")
    log(f"{task['name']}: exhausted {where} ({error}); "
        f"waiting for budget (wait {count})")
    return True


JOB_TRANSPORT_WAITS = 5  # paced outage waits before a transport-exhausted task needs its owner


def job_wait_parked(job_dir, job, task, log, lock, run_state, where):
    """Whether this attempt parked on an expired login or spent budget, and if so, wait beside it.

    Nothing in a job can log anybody in or refill a meter: the task waits at the picker's
    rate with its run kept, rather than spending its one rerun on a wall and then calling
    work nobody faulted a failure.  Every attempt a task makes asks this first, so a pending
    review parked on spent meters waits too -- the rerun the shortfall rule would spend has
    nothing to bill to.  True also when a transport outage past its cap failed the task.
    """
    error = run_state.get("error") or ""
    if run_state.get("state") == "waiting_login":
        error = error or "a harness login expired"
    elif run_state.get("state") != "exhausted" or not (
            job_budget_exhausted(run_state) or job_transport_exhausted(error)):
        return False
    job_wait_budget(job_dir, job, task, log, lock, error or "no reason was recorded", where,
                    rounds=len(run_state.get("round_summaries") or []))
    return True


def job_parked_pick(kept, state, providers):
    """Whether the tick's pick (`watch.parked_pick`) lets a queued task go on: one yet to launch
    where it answers `state`, the record its run would have, a pair; the kept run `kept` parked
    out of usage, its worktree there, once the pair it answered is written on its record.  False
    where it answered none or anything raised, and None for any other kept run, which the gate
    decides as ever.  `state` is the gate's read of it, `providers` its usage read."""
    try:
        if not kept:
            # The owner, 1 Dec 2026: "I want the following main models, but if out of usage,
            # then continue with the following model/s".  The task is let through: its run
            # parks at its own pick, and this gate resumes it on the pair answered here.
            cfg = config.load()
            return bool(watch.parked_pick(cfg, providers, config.run_defaults(cfg)["workers"],
                                          state, time.time()))
        if transitions.exhausted_wait(state) != "window":
            return None     # the gate's read first: a stop holds its run's lock as it cleans up
        with record.record(config.RUNS / kept) as state:
            wt = state.get("worktree")
            if transitions.exhausted_wait(state) != "window" or not wt or not Path(wt).is_dir():
                return None
            cfg, now = config.load(), time.time()
            # a record holding no list reads [defaults]'s, as the tick does: never this
            # process's own seat's, the job's
            picked = watch.parked_pick(cfg, providers, config.run_defaults(cfg)["workers"],
                                       state, now)
            if picked:
                watch.bind_parked(cfg, config.RUNS / kept, state, picked, now)
    except (config.Error, turns.Exhausted, OSError, ValueError, KeyError, TypeError,
            AttributeError):
        return False
    return bool(picked)


class RefusedTask(config.Error):
    """A queued task whose receipt, file or checkout rules out a fresh run."""


def job_checkout(task, text=None):
    """Check before picking models and again on the text being copied into a fresh run."""
    path = Path(task["task_file"])
    if "repo" not in task:  # older jobs chose their checkout at launch
        return run.launch_checkout(path)
    saved = run.receipt_repo(task)
    try:
        pairs, _ = taskfile.front_matter(path, job_source(path) if text is None else text)
        # A path-only receipt may have deliberately inherited its checkout.
        resolve = job_repo if "clone_id" in task else run.task_repo
        current = resolve(dict(pairs), path)
    except gitcall.Stopped:
        raise
    except (config.Error, OSError, RuntimeError, ValueError) as exc:
        # A save in progress gives no answer. Launch checks the file again before copying it.
        if text is not None:
            raise RefusedTask(str(exc)) from exc
        current = saved
    if current != saved:
        raise RefusedTask(f"destination changed from {saved or 'scratch'} to {current or 'scratch'}. "
                          "Start a new job to use the new destination.")
    check_job_clone(task, saved)
    return saved


def check_job_clone(task, saved):
    if not saved:
        return
    if "clone_id" in task:
        try:
            clone_id = local_clone.identity(saved)
        except config.Error as exc:
            raise RefusedTask(f"{exc}. Restore the queued clone or start a new job.") from exc
        if clone_id != task["clone_id"]:
            raise RefusedTask(f"The local clone at {saved} changed. Start a new job to use this clone.")
    if "origin_digest" in task:
        try:
            origin = local_clone.origin_digest(saved)
        except config.Error as exc:
            raise RefusedTask(f"{exc}. Restore the queued origin or start a new job.") from exc
        if origin != task["origin_digest"]:
            raise RefusedTask(f"The origin settings at {saved} changed. Start a new job to use this origin.")


def job_refusal(cfg, meta, cmds, path, opts, checkout):
    """Why a job cannot start this task as written, or None: asked at launch and again at its
    start, of the file as it reads then.  A task of an ordered job is cut from its repository's
    default branch, where the one before it merged, so it names no branch of its own."""
    if opts.get("--in-order") and {"base", "target", "from"} & meta.keys():
        return ("an ordered job cuts each task from its repository's default branch, where the "
                "one before it merged: drop base:, target: and from:")
    return run.launch_refusal(meta, cmds, path, cfg, checkout)


def job_block_refused(task, exc):
    """Hand a task no fresh run may start back to its seat: blocked, why its findings."""
    task.update(state="blocked", finished_at=time.time(), findings=str(exc),
                verdict_line=f"{task['name']}: BLOCKED: {exc}")


def job_legacy_refusal(task):
    """Why a task from a receipt before `after:` went cannot get a fresh run, or ""."""
    deps = task.get("after") or ([task["from_pass"].get("task")] if task.get("from_pass") else [])
    return (f"`after:` is gone; launch {task['name']} on its own once "
            f"{', '.join(map(str, deps))} merged") if deps else ""


def job_end_legacy_run(cfg, task, run_dir):
    """End a legacy task's kept run that still stands on its dependency, and the task with it.

    Whatever state the run was saved in, it is ended the way `run.loop` ends one -- blocked,
    with the branch to relaunch from -- before any resume, merge retry, budget or login wait
    could act on it.  It is read and judged under its own lock, so a run another process has
    since resumed or delivered is left as that process left it: merged, stopped and other
    settled endings keep their word, and a run alive elsewhere or in its line is its owner's.
    The ended state, or None.
    """
    if not job_legacy_refusal(task):
        return None
    with job_adopting(run_dir.name), record.recovery_lock(run_dir):
        state = record.read_state(run_dir) or {}
        why = transitions.stands_on_dependency(state)
        if (not why or state.get("merged")
                or state.get("state") in ("stopped", "blocked", "not_needed")
                or record.process_active(state) or transitions.landing_line(state)):
            return None
        try:
            ended = deliver.end_on_dependency(cfg, run_dir, state, gitcall.logger(run_dir), why)
        except (config.Error, OSError) as exc:
            # its record says what it got to; the task still goes back with the run and its branch
            ended = {**(record.read_state(run_dir) or state), "error": f"{why}; ending it: {exc}"}
    task.update(state="blocked", finished_at=time.time(), findings=ended.get("error") or "")
    task["verdict_line"] = job_verdict_line(task, ended)
    return ended


def job_start_task(cfg, job_dir, task, opts, log, save=lambda: None):
    """Allocate an ordinary run directory and launch it; the caller marks running first.

    `save` writes the job, its task naming the run, before the run's first receipt: a launcher
    dying after that receipt would leave a run the tick resumes and a task started once more."""
    if job_legacy_refusal(task):
        raise RefusedTask(job_legacy_refusal(task))
    task_path = Path(task["task_file"])
    text = job_source(task_path)
    checkout = job_checkout(task, text)
    meta, body, title = taskfile.parse_task(task_path, text)
    cmds = taskfile.done_when(body, task_path)
    if (check := task.get("plan_check")) and check not in taskfile.bare_commands(cmds):
        raise RefusedTask(f"Restore `{check}` in ## Done when for this job step.")
    refusal = job_refusal(cfg, meta, cmds, task_path, opts, checkout)
    if refusal:
        raise RefusedTask(refusal)
    run.require_project_contract(checkout)
    if checkout and opts.get("--in-order"):
        check_job_clone(task, checkout)
        code, out = run.fetch_branches(checkout)
        if code != 0:
            raise config.Error(f"could not fetch origin, and an ordered job's task starts only on "
                               f"origin's tip: {out.partition(chr(10))[0]}")
    check_job_clone(task, checkout)
    run_dir = job_allocate_run_dir(title)
    task["run_id"] = run_dir.name
    save()
    extra = task.get("starting_branch")
    if extra:
        text = text.rstrip() + (f"\n\n## Starting point\nPrevious attempt branch: {extra}\n")
    (run_dir / "task.md").write_text(text)
    run_opts = {"--rounds": opts.get("--rounds"), "--exec": task.get("exec_override") or opts.get("--exec"),
                "--review": task.get("review_override") or opts.get("--review"),
                "--review-pr": None,
                "--no-merge": bool(opts.get("--no-merge")), "--no-worktree": bool(opts.get("--no-worktree")),
                "--anyway": bool(opts.get("--anyway")), "--first": bool(opts.get("--first")),
                "--bg": False}
    if task.get("rerun_attempted") and run_opts["--review"]:
        kept = run_opts["--review"]
        if staffing.same_model(cfg, run_opts["--exec"], kept):
            log(f"{task['name']}: reviewer {kept} is the rerun executor's own model; "
                "the rerun will pick another reviewer")
            run_opts["--review"] = None
    receipt = {key: task[key] for key in ("plan_line", "plan_check", "repo", "clone_id", "origin_digest")
               if key in task}
    if "repo" in receipt:
        receipt["scratch"] = checkout is None
    run.prepare(run_dir, run_opts, gitcall.logger(run_dir), cfg, job_id=job_dir.name,
                task_file=task_path, receipt=receipt, contract_checked="repo" in receipt)
    log(f"{task['name']} start: {run_dir.name}")
    return run_dir, run_opts


def job_scoped(job):
    """Every CLI task gets its own process and scope so admission can exec its pinned ak."""
    if Path(sys.argv[0]).resolve() == config.REPO / "bin" / "ak":
        return True
    scope = job.get("scope")
    if not turns.scope_is_real(scope):
        return False
    cgroup = host.process_cgroup()
    return (cgroup is not None and
            cgroup.rstrip("/").rsplit("/", 1)[-1] in (f"{scope}.scope", f"{scope}.service"))


def job_await(run_dir, poll=lambda: None):
    """Follow a task's run in its own scope until the job's ladder can take it up.

    It is a lone run in everything but its voice, so it goes on as one does: while its
    process lives, and while the tick carries a death of it on -- a resume ordered or backing
    off, or a death recorded for the dead-loop pass -- it is still going.  What comes back is
    its ending, a wait for budget or a login, or what the tick left for a person.  While it
    waits in the landing line its lander is started again at the picker's rate, as the tick
    does: the one its run started on leaving can die with that run's unit, and a sandbox
    runs no tick at all.  That rate counts from the first look that finds the run's process
    gone, never from earlier: the driver started its lander before it left, and a start
    racing that one, before it holds the line's lock, is a second lander for the same pass.
    """
    asked = None
    while True:
        poll()
        state = record.read_state(run_dir) or {}
        if not record.process_active(state):
            with job_adopting(run_dir.name):
                state = handback.reap(run_dir, state)
            line = transitions.landing_line(state)
            if not (state.get("state") in record.ACTIVE or line
                    or (state.get("state") == "interrupted" and transitions.loop_death(state)
                        and transitions.tick_resumes(state))):
                return state
            if asked is None:
                asked = time.time()
            if line and time.time() - asked >= JOB_PICKER_INTERVAL:
                asked = time.time()
                land.start_line(config.RUNS / line)
        else:
            asked = None
        time.sleep(JOB_TICK)


def job_drive(cfg, run_dir, run_opts, box, scoped=False):
    """One `drive` to completion, muted so the job stays the only voice; never raises.

    `scoped` starts it the way `--bg` starts a lone run, in a run scope with a memory cap of
    its own, and follows it there (see `job_scoped`).
    """
    try:
        if scoped:
            argv = [str(run_dir / "task.md")]
            for key in ("--rounds", "--exec", "--review"):
                if run_opts.get(key):
                    argv += [key, str(run_opts[key])]
            argv += [key for key in ("--no-merge", "--anyway", "--first") if run_opts.get(key)]
            run.spawn_bg(run_dir, argv)
            box["state"] = job_await(run_dir)
            box["rc"] = 0 if job_classify(box["state"], cfg) in ("merged", "passed") else 1
            return
        log = gitcall.logger(run_dir)
        with job_muted():
            box["rc"] = run.drive(cfg, run_dir, run_opts, log)
        box["state"] = record.read_state(run_dir) or {}
    except config.Error as exc:
        box["rc"] = 2
        box["state"] = record.read_state(run_dir) or {"state": "error", "verdict": "ERROR",
                                               "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - a crashed task run must still end its thread
        box["rc"] = 2
        box["state"] = record.read_state(run_dir) or {"state": "error", "verdict": "ERROR",
                                               "error": repr(exc)}


def job_exit_line(task, run_dir, run_state, rc):
    merged = bool(run_state.get("merged"))
    return (f"{task['name']} exit {rc}: {run_dir.name} {run_state.get('state')} "
            f"{run_state.get('verdict')} {'merged' if merged else 'not merged'}")


def job_settle(cfg, job_dir, job, task, run_dir, run_state, log, lock):
    """A terminal attempt becomes the task's result; the receipt is current before returning."""
    outcome = job_classify(run_state, cfg)
    task.update(state=outcome, finished_at=time.time(), verdict_line=job_verdict_line(
        {**task, "state": outcome}, run_state))
    if outcome == "failed":
        task["findings"] = run_state.get("findings") or run_state.get("error") or ""
    with lock:
        save_job(job_dir, job)
    log(task["verdict_line"])


def job_follow_waiting(run_dir, run_state, log):
    """Waiting is no ending, including when a delivery retry leaves it in the line."""
    asked = 0
    while run_state.get("state") == "waiting" and transitions.tick_admission(run_state):
        if not transitions.landing_line(run_state) and time.time() - asked >= JOB_PICKER_INTERVAL:
            asked = time.time()   # each ask fetches: at the picker's rate, not every tick
            watch.resume_waiting(log=log, run=run_dir)
        time.sleep(JOB_TICK)
        run_state = record.read_state(run_dir) or run_state
        if run_state.get("state") != "waiting" or transitions.landing_line(run_state):
            run_state = job_await(run_dir)
    return run_state


def job_ladder(cfg, job_dir, job, task, run_dir, run_state, rc, log, lock):
    """The retries, in the worker thread, so the scheduler keeps scheduling while they run.

    An `exhausted` run waits for budget rather than failing; a PASS whose delivery failed is
    finished with `ak run merge`, not re-executed; only then comes the one rerun on the next
    executor model, for a FAIL at its budget its reviews did not fail.  No task is given
    more rounds, and one its reviews failed is not rerun either: it goes back to the seat
    with its findings, as a single run does, to be split or re-scoped.
    """
    if (run_state.get("state") == "waiting"
            and (run_state.get("waiting_on") or {}).get("line")):
        run_state = job_await(run_dir)
    task["executor"] = run_state.get("executor") or task.get("executor")
    task["reviewer"] = run_state.get("reviewer") or task.get("reviewer")
    log(job_exit_line(task, run_dir, run_state, rc))
    if run_state.get("state") == "waiting":
        # A wait is no ending: the task follows the lander or the target moving,
        # so its dependants wait instead of skipping.
        log(f"{task['name']}: parked waiting ({run_state.get('error')}); following it")
    run_state = job_follow_waiting(run_dir, run_state, log)
    if job_wait_parked(job_dir, job, task, log, lock, run_state, "mid-run"):
        return
    if run_state.get("state") == "stopped":
        # Deliberately ended: no resume, no rerun, no budget wait. The task keeps
        # the run's word.
        job_settle(cfg, job_dir, job, task, run_dir, run_state, log, lock)
        return
    if run_state.get("state") == "exhausted" and not job_round_shortfall(run_state):
        # a stopped tool or a structural complaint: no resume can fix it, the owner
        # is needed
        error = run_state.get("error") or "no reason was recorded"
        task.update(state="failed", finished_at=time.time(),
                    verdict_line=f"{task['name']}: FAIL: needs you ({error[:300]})",
                    findings=error)
        with lock:
            save_job(job_dir, job)
        log(task["verdict_line"])
        return
    outcome = job_classify(run_state, cfg)
    if outcome in ("merged", "passed", "skipped"):
        job_settle(cfg, job_dir, job, task, run_dir, run_state, log, lock)
        return
    if run_state.get("state") == "pass" and run_state.get("merge_failed"):
        # reviewed work with only its delivery left: finish it with the one command for that
        log(f"{task['name']}: PASS needs delivery; merging with ak run merge {run_dir.name}")
        try:
            if job_scoped(job):
                # in a run scope of its own, like every other attempt the task makes
                pid = watch.launch_resume(run_dir.name, log, verb="merge")
                launched = record.process_owner(pid) if pid else {}
                while record.process_active(launched):
                    time.sleep(JOB_TICK)
                settled = job_await(run_dir) if pid else {}
                mrc = 0 if job_classify(settled, cfg) in ("merged", "passed") else 1
            else:
                with job_muted():
                    mrc = run.cmd_merge([run_dir.name])
                waiting = record.read_state(run_dir) or {}
                if (waiting.get("state") == "waiting"
                        and (waiting.get("waiting_on") or {}).get("line")):
                    settled = job_await(run_dir)
                    mrc = 0 if job_classify(settled, cfg) in ("merged", "passed") else 1
        except config.Error as exc:
            mrc = 2
            log(f"{task['name']}: merge refused: {exc}")
        run_state = job_follow_waiting(run_dir, record.read_state(run_dir) or run_state, log)
        task["executor"] = run_state.get("executor") or task.get("executor")
        task["reviewer"] = run_state.get("reviewer") or task.get("reviewer")
        log(job_exit_line(task, run_dir, run_state, mrc))
        if job_wait_parked(job_dir, job, task, log, lock, run_state, "on delivery"):
            return
        if job_classify(run_state, cfg) in ("merged", "passed"):
            job_settle(cfg, job_dir, job, task, run_dir, run_state, log, lock)
            return
        # `ak run merge` runs fixer turns of its own, and one of them can end the run
        # `blocked`: that word is the run's, and nothing here turns it into a delivery that
        # failed -- the same rule the ladder's last word obeys below. A stop between
        # the merge and this line keeps its word the same way.
        if run_state.get("state") == "stopped":
            job_settle(cfg, job_dir, job, task, run_dir, run_state, log, lock)
            return
        blocked = run_state.get("state") == "blocked"
        task["state"] = "blocked" if blocked else "failed"
        task.update(finished_at=time.time(),
                    verdict_line=(job_verdict_line(task, run_state) if blocked else
                                  f"{task['name']}: PASS, delivery failed: needs you"),
                    findings=(run_state.get("merge_note") or run_state.get("error") or ""))
        with lock:
            save_job(job_dir, job)
        log(task["verdict_line"])
        return
    # a FAIL at its round budget gets no more rounds: the host's `review_rounds` is the budget.  One
    # its reviews failed goes back to the seat with its findings, as a single run's does, to be
    # split or re-scoped.  One a check or integration left behind -- or an `exhausted` that is
    # really a spent round budget -- starts once more on the next executor model in
    # worker-list order
    if not task.get("rerun_attempted") and job_classify(run_state, cfg) == "failed" \
            and (transitions.failed_at_budget(run_state) or job_round_shortfall(run_state)) \
            and not handback.review_failed(run_state):
        workers = staffing.run_workers(cfg, run_state)
        nxt = job_next_executor(cfg, task.get("executor") or run_state.get("executor"), workers)
        if nxt:
            # The rerun keeps the job's reviewer unless it is the rerun executor's own
            # model; then the fresh run picks another reviewer (`job_start_task`).
            task.pop("review_override", None)
            task["rerun_attempted"] = True
            task["rerun_executor"] = nxt
            task.setdefault("executor_history", []).append(
                {"at": time.time(), "from": run_state.get("executor"), "to": nxt,
                 "reason": "budget-failover"})
            job.setdefault("executor_history", []).append(
                {"task": task["name"], "from": run_state.get("executor"), "to": nxt})
            with lock:
                save_job(job_dir, job)
            log(f"{task['name']}: still failing, rerunning on {nxt}")
            branch = run_state.get("branch")
            task["starting_branch"] = branch
            task["exec_override"] = nxt
            task["run_id"] = None
            # a new run starts new episodes: the old outage counts stay with the old run
            for key in ("exhausted_waits", "transport_waits", "transport_rounds",
                        "retry_after", "budget_wait"):
                task.pop(key, None)

            def save():
                with lock:
                    save_job(job_dir, job)

            save()
            try:
                run_dir2, run_opts2 = job_start_task(cfg, job_dir, task, job["opts"], log, save)
            except RefusedTask as exc:
                job_block_refused(task, exc)
                save()
                log(task["verdict_line"])
                return
            except (config.Error, OSError) as exc:
                task.update(state="failed", finished_at=time.time(),
                            verdict_line=f"{task['name']}: FAIL: needs you ({exc})")
                save()
                log(task["verdict_line"])
                return
            box = {}
            job_drive(cfg, run_dir2, run_opts2, box, job_scoped(job))
            run_state2 = job_follow_waiting(
                run_dir2, box.get("state") or record.read_state(run_dir2) or {}, log)
            task["executor"] = run_state2.get("executor") or nxt
            task["reviewer"] = run_state2.get("reviewer") or task.get("reviewer")
            log(job_exit_line(task, run_dir2, run_state2, box.get("rc", 1)))
            if job_wait_parked(job_dir, job, task, log, lock, run_state2, "on rerun"):
                return
            if job_classify(run_state2, cfg) in ("merged", "passed"):
                job_settle(cfg, job_dir, job, task, run_dir2, run_state2, log, lock)
                return
            run_state = run_state2
    # a blocked run keeps its own word here: nothing above it resumed or reran one, and
    # nothing below it should read it as a FAIL that another round might have carried.
    # A stopped run keeps its word the same way.
    if run_state.get("state") == "stopped":
        task["state"] = "stopped"
    else:
        task["state"] = "blocked" if run_state.get("state") == "blocked" else "failed"
    task.update(finished_at=time.time(), verdict_line=job_verdict_line(task, run_state),
                findings=(run_state.get("findings") or run_state.get("error") or ""))
    with lock:
        save_job(job_dir, job)
    log(task["verdict_line"])


def job_fresh_worker(cfg, job_dir, job, task, run_dir, run_opts, lock, log):
    """A task's whole ladder -- initial drive, resume, rerun -- inside its own thread.

    The scheduler stays a scheduler while retries run for hours: it keeps starting queued
    tasks and reaping finished ones.
    """
    box = {}
    job_drive(cfg, run_dir, run_opts, box, job_scoped(job))
    try:
        job_ladder(cfg, job_dir, job, task, run_dir,
                   box.get("state") or record.read_state(run_dir) or {}, box.get("rc", 1), log, lock)
    except (OSError, ValueError, KeyError, TypeError):
        task.update(state="failed", finished_at=time.time(),
                    verdict_line=f"{task['name']}: FAIL: needs you")
        with lock:
            save_job(job_dir, job)
        log(task["verdict_line"])


def job_adopt_worker(cfg, job_dir, job, task, run_dir, lock, log):
    """A run from before a kill, resumed and settled inside its own thread.

    Finished attempts go straight to the ladder with their result kept; genuinely
    unfinished ones resume through the existing run resume. Nothing is re-executed from
    scratch here, so a branch is never delivered twice and the ladder bookkeeping stands.

    A run parked on an expired login is not one of the unfinished ones: nothing here can
    log anybody in, so a resume from this thread would park it again before it reached a
    model and spend a launch on a wall every pass.  It goes to the ladder, which waits for
    it the way it waits for spent budget, and the tick resumes it when the login is back.
    """
    run_state = {}
    try:
        with job_adopting(run_dir.name):
            run_state = handback.reap(run_dir, record.read_state(run_dir) or {})
        if job_end_legacy_run(cfg, task, run_dir):
            with lock:
                save_job(job_dir, job)
            log(task["verdict_line"])
            return
        if (run_state.get("state") == "queued" and run_state.get("slot_waiting") and
                not record.process_active(run_state)) or run_state.get("state") in (
                "interrupted", "exhausted", "stalled") or (
                transitions.needs_recovery(run_state) and run_state.get("state") not in record.ENDED
                and run_state.get("state") != "waiting_login"):
            # a scoped job resumes it in a run scope of its own and follows it there
            scoped = job_scoped(job)
            with job_adopting(run_dir.name), job_muted():
                run.cmd_resume([run_dir.name, "--bg"] if scoped else [run_dir.name])
            run_state = job_await(run_dir) if scoped else record.read_state(run_dir) or run_state
        if run_state.get("state") in record.ACTIVE:
            # `reap` declined it (inside its grace) or it is parked: pace the next look at
            # the once-a-minute rate and keep the run, so adopt hands back instead of spinning
            task["retry_after"] = time.time() + JOB_PICKER_INTERVAL
            task["state"] = "queued"
            with lock:
                save_job(job_dir, job)
            return
        job_ladder(cfg, job_dir, job, task, run_dir, run_state,
                   0 if job_classify(run_state, cfg) in ("merged", "passed") else 1, log, lock)
    except config.Error as exc:
        current = record.read_state(run_dir) or {}
        moved = ((current.get("state"), current.get("merged"))
                 != (run_state.get("state"), run_state.get("merged")))
        if moved and current.get("state") not in (*record.ACTIVE, "waiting") and (
                current.get("merged") or current.get("state") in
                ("pass", "fail", "blocked", "stopped", "not_needed")):
            # another process ended it after this one read it -- a resume or a delivery --
            # so the resume was refused: that ending is the task's, never a fresh start
            log(f"{task['name']}: ended elsewhere while adopted: {current.get('state')}")
            job_ladder(cfg, job_dir, job, task, run_dir, current,
                       0 if job_classify(current, cfg) in ("merged", "passed") else 1, log, lock)
            return
        if current != run_state:
            # another process changed it after this one read it -- a resume, the tick's rung
            # stamped before its own resume, or its delivery parked in its line -- so the
            # refusal is that race's, even where the state reads as before: its attempt is
            # still the task's, looked at again at the picker's pace
            log(f"{task['name']}: taken on elsewhere while adopted: {current.get('state')}")
            task["retry_after"] = time.time() + JOB_PICKER_INTERVAL
            task["state"] = "queued"
            with lock:
                save_job(job_dir, job)
            return
        # nobody changed it, so the kept run refuses resume itself (e.g. a budget FAIL rerun
        # from scratch is the ladder's job, not this adoption's): clear it and let the
        # scheduler start the task over with its ladder flags intact
        log(f"{task['name']}: resume refused: {exc}")
        task["run_id"] = None
        task["state"] = "queued"
        with lock:
            save_job(job_dir, job)
    except (OSError, ValueError, KeyError, TypeError):
        task.update(state="failed", finished_at=time.time(),
                    verdict_line=f"{task['name']}: FAIL: needs you")
        with lock:
            save_job(job_dir, job)
        log(task["verdict_line"])


def reap_job(job_dir, job):
    """Whether the job's launcher is still alive: a dead one is the tick's to relaunch when
    `job_admission` says so, and otherwise needs `ak run resume <job>`."""
    if job.get("finished_at"):
        return True
    try:
        return record.process_active(job)
    except (TypeError, ValueError, AttributeError):
        return True  # uncertainty is never evidence of an exit


def job_runs(job_dir, job, read=None):
    """Every run of this job as (directory, record, or None where `read` finds none): named on
    its receipt, or naming the job, as an earlier attempt of a task does."""
    read = read or record.read_state
    named = {task.get("run_id") for task in job["tasks"]}
    for run_dir in record.run_dirs():
        state = read(run_dir)
        if run_dir.name in named or (state or {}).get("job_id") == Path(job_dir).name:
            yield run_dir, state


def job_waiting(seat):
    """A live job this seat can wait on, even before any task has a run directory."""
    try:
        directories = job_dirs()
    except OSError:
        return False
    for directory in directories:
        job = read_job(directory)
        if not job or not isinstance(job.get("tasks"), list):
            continue
        owner = job.get("seat")
        try:
            if not isinstance(owner, str) or not owner or (
                    owner != seat and config.resolve_session(owner) != seat):
                continue
        except config.Error:
            continue
        if reap_job(directory, job) and any(
                isinstance(task, dict) and task.get("state") not in JOB_TERMINAL
                for task in job["tasks"]):
            return True
    return False


def job_merged_ahead(job_dir, task, thread):
    """Whether an ordered job's next task may start while `task` still runs: its worker `thread`
    lives in this job, and its run's own record says that run of this job ended a merged PASS
    after the task started, written by the process it names, whose whole identity reads the same
    now.  A merge is never taken back, so the run's plan checks and follow-ups go on beside the
    next task and its worker settles it as ever; whatever else the record says, malformed
    included, is a no, and so is an identity unread: recovery may count that process live
    (`record.process_active`), an early start may not."""
    run_id = task.get("run_id")
    if task.get("state") != "running" or not (thread and thread.is_alive() and run_id):
        return False
    try:
        state = record.read_state(config.RUNS / run_id, shared=True) or {}
    except TypeError:     # a run id that cannot name a path
        return False
    policy = state.get("policy", {})
    started, finished = task.get("started_at"), state.get("finished_at")
    pid, owner = state.get("pid"), state.get("process_identity")
    return (state.get("job_id") == Path(job_dir).name and state.get("run_id") == run_id
            and state.get("state") == "pass" and state.get("verdict") == "PASS"
            and state.get("merged") is True and state.get("merge_failed", False) is False
            and isinstance(policy, dict) and policy.keys() == record.kept_policy(state).keys()
            and {type(started), type(finished)} <= {int, float}
            and 0 < started < finished < math.inf
            and type(pid) is int and pid > 0 and isinstance(owner, dict)
            and owner == (current := host.process_identity(pid))
            # equal is not the same: JSON's 12.0 equals the 12 ticks /proc reads
            and all(type(owner[key]) is type(value) for key, value in current.items()))


def job_admission(job_dir, job, now=None):
    """Why the tick may relaunch this job whose launcher is gone, or nothing: a person's.

    `tick_admission`'s bounds, for a job: a seat launched it, that seat's session -- by its
    name now -- still exists and its owner did not close it, no run of an unfinished task that
    stopped short of its ending was handed back, carded or acknowledged, and the launcher was
    alive under a day ago.  A launcher dies without writing an ending, so its heartbeat -- the
    last write in the job's directory, which none of the tick's run passes touch -- stands in
    for one.  The directory it was launched from must still be there: a task that names no
    repo finds its checkout from it.  A job with a task its owner stopped stays as it is.  So
    does one the tick relaunched twice in the hour before it died again: a third death parks
    it, as a run's does.
    """
    try:
        seat = config.resolve_session(job["seat"]) if job.get("seat") else None
        if not seat or not config.session_path(seat).is_file() \
                or watch.seat_closed_by_owner(seat):
            return ""
    except config.Error:
        return ""
    if not job.get("cwd") or not Path(job["cwd"]).is_dir():
        return ""
    for task in job["tasks"]:
        run_state = (record.read_state(config.RUNS / task["run_id"]) if task.get("run_id") else None) or {}
        if "stopped" in (task.get("state"), run_state.get("state")):
            return ""
        if (task.get("state") not in JOB_TERMINAL and run_state.get("state") not in record.ENDED
                and any(run_state.get(key) for key in (
                    "handed_back", "recovery_notified", "recovery_acknowledged_at"))):
            return ""
    now = time.time() if now is None else now
    alive_at = watch.run_last_write(job_dir)
    if not 0 <= now - alive_at < 86400:
        return ""
    relaunches = [at for at in job.get("relaunches") or []
                  if isinstance(at, (int, float)) and 0 <= alive_at - at < watch.DEAD_WINDOW]
    if len(relaunches) >= 2:
        return ""
    return f"session {seat} exists; alive under 24h ago; no task stopped"


def job_gone_line(job_dir, job):
    """The line under a job whose launcher is gone: whose it is to continue."""
    admission = job_admission(job_dir, job)
    if admission:
        return f"  launcher gone; the next tick relaunches it · {admission}"
    return (f"  launcher gone; ak run resume {job_dir.name} to continue, "
            f"ak run stop {job_dir.name} to end it")


def run_job_loop(cfg, job_dir, job):
    """Start queued tasks at once up to `--parallel`, each an independent piece."""
    job_dir = Path(job_dir)
    log = job_logger(job_dir)
    lock = threading.Lock()
    threads = {}  # name -> worker Thread
    last_picker = [0.0]
    opts = job.get("opts") or {}
    parallel = job.get("parallel")
    limit = config.max_runs()
    if limit:
        parallel = min(parallel, limit) if parallel else limit
    # This process owns the receipt from here on, so a kill reads as unfinished, not
    # running. Under the recovery lock a `--bg` child starts only after its launcher's
    # handoff save, the way a run child waits on its own receipt.
    with record.recovery_lock(job_dir):
        job.update(record.process_owner())
        with lock:
            save_job(job_dir, job)

    def save():
        with lock:
            save_job(job_dir, job)

    for task in job["tasks"]:
        if task["state"] == "waiting":
            # a receipt from before `after:` went: a kept run decides for itself (`run.loop`
            # ends one still on its dependency); one without goes back to its seat below
            task["state"] = "queued"
            save()
    while True:
        for name, thread in list(threads.items()):
            if thread.is_alive():
                continue
            threads.pop(name)
            task = job_task_by_name(job, name)
            if task["state"] == "running":
                # its worker died mid-flight with the run still open; requeue, run kept
                task["state"] = "queued"
                save()
                log(f"{name}: worker died; requeued")
        # running tasks with no thread own a run from before a kill: adopt it in a worker
        for task in job["tasks"]:
            if task["state"] != "running" or task["name"] in threads:
                continue
            if parallel is not None and len(threads) >= parallel:
                break
            now = time.time()
            if task.get("retry_after", 0) > now:
                continue  # a live record elsewhere is re-checked at most once a minute
            run_id = task.get("run_id")
            rundir = config.RUNS / run_id if run_id else None
            if rundir is None or not (rundir / "run.json").exists():
                task["state"] = "queued"
                task["run_id"] = None
                save()
                continue
            with job_adopting(rundir.name):
                state = handback.reap(rundir, record.read_state(rundir) or {})
            if state.get("state") in record.ACTIVE and record.process_active(state):
                # alive elsewhere; its own scheduler owns it: look again in a minute,
                # not every tick (the reap takes the run's lock each time)
                task["retry_after"] = now + JOB_PICKER_INTERVAL
                save()
                continue
            thread = threading.Thread(target=job_adopt_worker,
                                      args=(cfg, job_dir, job, task, rundir, lock, log),
                                      daemon=True)
            threads[task["name"]] = thread
            thread.start()
        # a legacy task is settled before any slot, retry, budget or login wait unless its
        # kept run already stands on the target: no fresh run can give it what it waited for,
        # so one without a run goes back to its seat, and a kept run still on its dependency
        # is ended here (`job_end_legacy_run`)
        for task in job["tasks"]:
            kept = task.get("run_id")
            if (task["state"] != "queued" or task["name"] in threads
                    or task.get("retry_after", 0) > time.time() or not job_legacy_refusal(task)):
                continue
            kept_state = record.read_state(config.RUNS / kept) if kept else None
            if not kept_state:
                job_block_refused(task, job_legacy_refusal(task))
            elif not job_end_legacy_run(cfg, task, config.RUNS / kept):
                continue
            save()
            log(task["verdict_line"])
        running = sum(1 for task in job["tasks"] if task["state"] == "running")
        # queued tasks with no brake start at once; provider budgets only.  An ordered job's
        # task waits until the one before it merged (`job_merged_ahead`), and never starts once
        # that one ended unmerged.
        for index, task in enumerate(job["tasks"]):
            if task["state"] != "queued" or task["name"] in threads:
                continue
            ahead = job["tasks"][index - 1] if index else {"state": "merged"}
            # read once: its worker may settle it while its record is read, and a merge seen
            # late is no reason to skip
            before = ahead["state"]
            if (opts.get("--in-order") and before != "merged"
                    and not job_merged_ahead(job_dir, ahead, threads.get(ahead["name"]))):
                if before in JOB_TERMINAL:
                    task.update(state="skipped", finished_at=time.time())
                    task["verdict_line"] = job_verdict_line(task)
                    save()
                    log(task["verdict_line"])
                continue
            if parallel is not None and running >= parallel:
                break
            now = time.time()
            if task.get("retry_after", 0) > now:
                continue  # paced waits (budget, grace) retry at most once a minute
            if task.get("budget_wait") and now - last_picker[0] < JOB_PICKER_INTERVAL:
                continue
            waits = False
            try:
                kept = task.get("run_id")
                # the task's run decides by its record, and one yet to launch by what it would bind;
                # a record from before records kept their numbers holds the host's (`policy_of`)
                state = (record.read_state(config.RUNS / kept) if kept else None) or {
                    "policy": run.launch_policy(job_checkout(task)), **run.launch_lists(cfg),
                    "launched_session": config.current_session(), "job_id": job_dir.name}
                off = record.policy_of(state)["review_rounds"] == 0 or record.review_off(state)
                want_review = False if off else opts.get("--review")
                providers = staffing.collect_usage(cfg)
                # The owner, 1 Dec 2026, of the model marks of every role: "I want the following
                # main models, but if out of usage, then continue with the following model/s";
                # 3 Dec 2026: "when the main model comes back, then the system should switch
                # automatically back from the fallback model".  A kept run on continue-with marks
                # asks the tick's pick before this one, so it goes back once its main can run;
                # any other, and a task yet to launch, only where this one finds no pair (below).
                resumed = (job_parked_pick(kept, state, providers) if state.get("continued")
                           else None)
                if resumed is None:
                    staffing.pick_models(cfg, providers, opts.get("--exec"), want_review,
                                         lambda _: None)
                    if kept:    # that pair is of its seat's marks now: the run goes on with it
                        job_parked_pick(kept, state, providers)
                waits = resumed is False
            except RefusedTask as exc:
                job_block_refused(task, exc)
                save()
                log(task["verdict_line"])
                continue
            except turns.Exhausted:
                # a pair no budget can make is not waited for: the task's run refuses it at launch
                waits = not (staffing.pair_refusal(cfg, providers, None, opts.get("--exec"),
                                                   want_review)
                             or job_parked_pick(kept, state, providers))
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                waits = True
            except config.Error as exc:
                task.update(state="failed", finished_at=time.time(),
                            verdict_line=f"{task['name']}: FAIL: needs you ({exc})")
                save()
                log(task["verdict_line"])
                continue
            if waits:
                task["budget_wait"] = True
                task["retry_after"] = now + JOB_PICKER_INTERVAL
                last_picker[0] = now
                save()
                continue
            task.pop("budget_wait", None)
            kept_dir = config.RUNS / kept if kept else None
            if kept_dir is not None and (kept_dir / "run.json").exists():
                # an exhausted or interrupted run kept across ticks: reap it here so a live
                # record is never adopted, then resume it in a worker, never redo it
                with job_adopting(kept_dir.name):
                    kept_state = handback.reap(kept_dir, record.read_state(kept_dir) or {})
                if kept_state.get("state") in record.ACTIVE \
                        and record.process_active(kept_state):
                    # alive elsewhere; its own scheduler owns it: back off like every wait
                    task["retry_after"] = now + JOB_PICKER_INTERVAL
                    save()
                    continue
                task["state"] = "running"
                save()
                thread = threading.Thread(target=job_adopt_worker,
                                          args=(cfg, job_dir, job, task, kept_dir, lock, log),
                                          daemon=True)
                threads[task["name"]] = thread
                thread.start()
                running += 1
                continue
            task["state"] = "running"
            task["started_at"] = time.time()
            save()
            try:
                run_dir, run_opts = job_start_task(cfg, job_dir, task, opts, log, save)
            except RefusedTask as exc:
                job_block_refused(task, exc)
                save()
                log(task["verdict_line"])
                continue
            except record.StopRequested:
                # A stop landed during preflight: the receipt already says so, so
                # the task keeps the run's word and nothing is launched to carry on.
                task.update(state="stopped", finished_at=time.time(),
                            verdict_line=f"{task['name']}: stopped")
                save()
                log(task["verdict_line"])
                continue
            except (config.Error, OSError) as exc:
                task.update(state="failed", finished_at=time.time(),
                            verdict_line=f"{task['name']}: FAIL: needs you ({exc})")
                save()
                log(task["verdict_line"])
                continue
            thread = threading.Thread(target=job_fresh_worker,
                                      args=(cfg, job_dir, job, task, run_dir, run_opts,
                                            lock, log),
                                      daemon=True)
            threads[task["name"]] = thread
            thread.start()
            running += 1
        if all(task["state"] in JOB_TERMINAL for task in job["tasks"]) and not threads:
            break
        # the launcher's heartbeat: however long a task runs, the last write in this directory
        # says when this process was last alive, which the tick reads once it is gone
        try:
            os.utime(job_dir / "job.json")
        except OSError:
            pass
        time.sleep(JOB_TICK)
    if job.get("finished_at") and job.get("card_sent"):
        log(f"job {job['job_id']}: already finished; card already sent")
        orch.stop_scope(job.get("scope"), log, wait=False)
        return 1 if any(task["state"] in JOB_UNDELIVERED for task in job["tasks"]) else 0
    job["finished_at"] = time.time()
    undelivered = [task for task in job["tasks"] if task["state"] in JOB_UNDELIVERED]
    failed = job_failed(job)
    stopped = len(undelivered) - len(failed)
    seat = job.get("seat")
    if failed:
        findings = next((task.get("findings") or "" for task in failed if task.get("findings")), "")
        text = (f"job {job['job_id']}: {len(failed)} task(s) need you"
                + (f", {stopped} stopped" if stopped else "")
                + (f": {findings[:200]}" if findings else ""))
        for task in failed:
            if task.get("findings"):
                log(f"{task['name']} findings:\n{task['findings']}")
        log(f"job {job['job_id']}: Needs you")
    else:
        text = (f"job {job['job_id']}: {stopped} task(s) stopped, nobody is needed" if stopped
                else f"job {job['job_id']}: all {len(job['tasks'])} tasks finished")
        log(f"job {job['job_id']}: Done")
    ender = job_ender(job)
    if ender:
        unstarted = ", ".join(task["name"] for task in job["tasks"] if task["state"] == "skipped")
        text = (f"job {job['job_id']}: {ender['verdict_line']}"
                + (f"; not started: {unstarted}" if unstarted else ""))
    line = seat_line(job_dir, f"{text}. Result: {job_dir / 'log.txt'}. Decide the next step.")
    # the seat that launched the job is there, so its end is the seat's to act on -- its
    # failures, and the done it says itself once the whole of its work is -- and the owner is
    # asked only once it is gone, the same rule a single run's ending obeys.  Under the job's
    # own delivery lock, because a tick may be holding a line this loop left pending on an
    # earlier pass: one of them types it, and only one.
    refused = False
    with handback.delivery_lock(job_dir):
        # A wait seeing the ending must also see its hand-back on the way.
        if seat:
            job.update(handback_pending=line, handback_card=text)
        save()
        if not seat:
            log("no seat launched this job, so nothing is sent; "
                "the result is here and in `ak run status`")
            mark_job_delivery(job_dir, job, card_sent={"kind": "needs", "at": job["finished_at"]},
                              **LINE_STRUCK)
        else:
            answer = "live" if waits_live(job) else _hand_back_pending(job_dir, job, line, log)
            if answer == "sent":
                mark_job_delivery(job_dir, job, card_sent={"kind": "handback",
                                                           "at": job["finished_at"]}, **LINE_SAID)
            elif answer in ("busy", "live"):
                why = ("a merge it tells of is not live yet" if answer == "live"
                       else "its seat is not at its prompt")
                log(f"job {job['job_id']}: {why}; the tick hands it back")
            else:
                refused = not _offer_owner_notice(job_dir, job, seat, text, log,
                                                  clear_before=True)
    orch.stop_scope(job.get("scope"), log, wait=False)
    return 1 if refused or undelivered else 0


def finished_answer(job):
    """What resuming a job that has ended prints and exits with; None while it has not, as when
    its launcher died with every task ended, or the receipt has no task list."""
    tasks = job.get("tasks")
    if tasks is None or not job.get("finished_at"):
        return None
    print(f"{job_block_line(job)} (already finished)")
    return 1 if any(task["state"] in JOB_UNDELIVERED for task in tasks) else 0


def spawn_job_bg(job_dir, seen=None, relaunch=None):
    """Detach the job the way a single run detaches; the child resumes it in the background.

    `seen` is the receipt a person's resume read: the child starts only on that claim
    (`job_claim`), and claims the job over again as it then stands.
    `relaunch` is the receipt the tick found with its launcher gone.  It must still be that
    receipt under the lock, the relaunch is stamped on it for `job_admission` to count, and
    the child is given the job's seat: a tick from cron has none, and the tasks the job starts
    belong to the seat that launched it.
    """
    job_dir = Path(job_dir)
    log_path = job_dir / "log.txt"
    env = dict(os.environ, **{config.JOB_DIR_ENV: str(job_dir)})
    if relaunch is not None:
        env[config.SESSION_ENV] = relaunch["seat"]
    child = [sys.executable, str(config.REPO / "bin" / "ak"), "run", "resume", job_dir.name]
    with record.recovery_lock(job_dir):
        try:
            job = read_job(job_dir) or {}
            if relaunch is not None:
                if job != relaunch:
                    raise config.Error(f"{job_dir.name} changed while the tick read it")
                job["relaunches"] = [*(job.get("relaunches") or []), time.time()]
            # Read under the lock the child's pid is written under, so a job that ended since
            # its caller looked is seen: its child would have nothing to run, and its pid would
            # stop the tick striking off the line it is typing, so the line would go twice.
            finished = finished_answer(job)
            if finished is not None:
                return finished
            job_claim(job_dir, job, seen)
            unit = f"agentkit-job-{job_dir.name}"
            if turns.scope_is_real(job.get("scope")):
                unit = orch.next_scope_unit(unit)   # an old launcher's scope may linger
            placement = {}
            cap, properties = run.run_scope_limits()
            pid = orch.start_in_slice(
                child, unit, env, log_path,
                log=run.note_in(log_path), target_slice=orch.run_slice_name(),
                properties=properties,
                nice=True, placement=placement)
            # The child waits on this lock before adopting the receipt. The parent can never
            # overwrite a running child's tasks, and reaping sees the child, not its launcher.
            job.update(record.process_owner(pid), scope=placement.get("scope"),
                       scope_reason=placement.get("scope_reason"))
            run.remember_memory_cap(job, placement, cap)
            save_job(job_dir, job)
        except OSError as exc:
            raise config.Error(f"could not launch the job: {exc}") from exc
    print(job_dir.name)
    print(job_dir / "job.json")
    return 0


def cmd_job_resume(argv):
    """Restart an interrupted job: finished tasks keep their result, the rest start again."""
    background = "--bg" in argv
    argv = [arg for arg in argv if arg != "--bg"]
    # `--rounds` is a single-run option; a job keeps each task's own budget, and one over
    # the rule is refused here exactly as a run's is
    asked = None
    if len(argv) >= 3 and argv[1] == "--rounds":
        if not (len(argv) == 3 and argv[2].isdigit() and int(argv[2]) > 0):
            raise config.Error("usage: ak run resume ID [--rounds N] [--bg]")
        asked, argv = argv[2], [argv[0]]
    if len(argv) != 1 or Path(argv[0]).name != argv[0] or argv[0] in (".", ".."):
        raise config.Error("usage: ak run resume ID [--rounds N] [--bg]")
    job_dir = config.JOBS / argv[0]
    if not (job_dir / "job.json").exists():
        return None
    # Read under the handoff lock so a `--bg` child never decides on a receipt its
    # launcher is still writing: the parent holds this lock across Popen and its pid
    # save, and the child adopts the receipt under it on its first tick.
    with record.recovery_lock(job_dir):
        job = read_job(job_dir)
    if not job or not isinstance(job.get("tasks"), list):
        raise config.Error(f"no resumable job: {argv[0]} (looked in {config.JOBS})")
    refusal = asked and taskfile.rounds_refusal(asked, "--rounds", config.policy(job.get("cwd"))["review_rounds"])
    if refusal:
        raise config.Error(refusal)
    box.check()
    try:
        launcher_alive = not job.get("finished_at") and bool(record.process_active(job))
    except (TypeError, ValueError, AttributeError, OSError):
        launcher_alive = False  # an old receipt with no pid to check is resumable, not live
    own_child = (launcher_alive and os.environ.get(config.JOB_DIR_ENV) == str(job_dir)
                 and job.get("pid") == os.getpid())
    if launcher_alive and not own_child:
        raise config.Error(f"{argv[0]} is still running as pid {job['pid']}")
    if background:
        return spawn_job_bg(job_dir, job)
    finished = finished_answer(job)
    if finished is not None:
        return finished
    # A task that names no repo inherits the checkout the job was launched from, and neither a
    # tick from cron nor a detached child starts there: the job goes back to it first.
    if job.get("cwd") and Path(job["cwd"]).is_dir():
        os.chdir(job["cwd"])
    cfg = config.load()
    # A stop since the read above is final (`job_claim`, `save_job`): the stopper printed its
    # line, and this resume names it and stands down, whether it lands before this claim or
    # before the loop takes the receipt over -- as a run stopped during its preflight does.
    try:
        with record.recovery_lock(job_dir):
            claimed = read_job(job_dir) or {}
            job_claim(job_dir, claimed, job)
            # Finished tasks keep their result with their run and ladder flags intact. Anything
            # running without a live worker is left running: the loop adopts its kept run in a
            # worker, resuming it through the existing run resume, so no branch runs twice.
            # Only tasks that never started are re-derived here; unstarted tasks start under
            # the same rules as a fresh job.
            for task in claimed["tasks"]:
                if task["state"] in (*JOB_TERMINAL, "running", "waiting"):
                    continue
                task["state"] = "queued"
            claimed.update(record.process_owner())
            save_job(job_dir, claimed)
        return run_job_loop(cfg, job_dir, claimed)
    except record.StopRequested as exc:
        print(f"{exc}; nothing to resume")
        return 1
