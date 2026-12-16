"""One landing line's last 24h of full checks, non-full decisions and narrow landing retries.

Hides local line resolution (`deliver.merge_lock_path` on `origin`'s URL and local symbolic
`refs/remotes/origin/HEAD`, never fetching, writing refs or guessing `main`), the single
read-only snapshot of `landing_decisions` and narrow landing `retries`, and width-bounded
formatting.  Each `decision='check'` counts once; batch coverage uses `batch_size` alone;
unfinished starts lack an outcome without implying live execution; malformed data stays unknown.

What the producers flagged, never a verdict on whether history is whole:
gate._run_suite marks its isolated landing reruns narrow, and history.check marks a command
already run on its tree in its run rerun (gate.run_done_when's other narrow path is kind
chosen).  A command, test name or pass/fail text never selects or classifies a check.
"""

from contextlib import closing
import math, sqlite3, time
from statistics import median
from . import config, deliver, gitcall, history, terminal

WINDOW = 86400

# A full check of landing line ?1 that finished within [?2, ?3].
COMPLETED = ("d.line=?1 AND d.decision='check' AND d.outcome IN ('pass','fail','over') "
             "AND d.finished_at BETWEEN ?2 AND ?3")


def _clock(name):
    return f"CASE WHEN typeof(k.{name}) IN ('integer','real') THEN k.{name} END"


def _named(stored, encoding):
    """Whether an identity's stored text names anything: well formed in the database's
    encoding, holding no NUL, not blank."""
    try:
        text = stored.decode(encoding)
    except UnicodeDecodeError:
        return False
    return "\0" not in text and bool(text.strip())


def retries(db, window):
    """Each rerun's (requested_at, started_at) once, in rowid order, a clock that is no number
    None: a landing check flagged narrow and rerun, of a COMPLETED decision in `window` (line,
    since, now) by its exact run and head, after_check < rowid <= through_check.  None where
    SQLite cannot read all of it: an older schema, no checks_run_id, any refused read."""
    try:
        encoding = db.execute("PRAGMA encoding").fetchone()[0]     # what CAST AS BLOB gives
        rows = db.execute(
            f"SELECT DISTINCT k.rowid, {_clock('requested_at')}, {_clock('started_at')}, "
            "CAST(d.run_id AS BLOB), CAST(d.head_sha AS BLOB) "
            # Stale statistics can favour reading every check: so decisions come first, each
            # seeks its run and bounds, and a check's flags are tested with the head, as flags
            # tested alone can have SQLite read every check into a Bloom filter.
            "FROM landing_decisions d CROSS JOIN checks k INDEXED BY checks_run_id "
            f"WHERE {COMPLETED} AND typeof(d.run_id)='text' AND typeof(d.head_sha)='text' "
            "AND typeof(d.after_check)='integer' AND typeof(d.through_check)='integer' "
            "AND d.after_check>=0 AND k.run_id=d.run_id AND k.rowid>d.after_check "
            "AND k.rowid<=d.through_check AND d.head_sha=CASE WHEN k.kind='landing' "
            "AND k.narrow=1 AND k.rerun=1 THEN k.tree END ORDER BY k.rowid", window).fetchall()
    except (sqlite3.Error, MemoryError):    # an opcode limit refuses a statement as no memory
        return None
    return [(requested, started) for _, requested, started, run, head in rows
            if _named(run, encoding) and _named(head, encoding)]


def _num(value): return type(value) in (int, float) and math.isfinite(value)
def _clock_ok(value): return _num(value) and 0 <= value <= 1e10
def _samples(n, total): return f"n={n}" if n == total else f"n={n}/{total}; {total - n} unknown"


def _duration(seconds):
    if seconds < 59.5:
        return f"{seconds:.1f}s" if seconds < 9.95 else f"{round(seconds)}s"
    mins = round(seconds / 60)
    for unit, sub, cap, (q, r) in (("m", "s", 60, divmod(round(seconds), 60)),
                                   ("h", "m", 24, divmod(mins, 60)), ("d", "h", 0, divmod(mins // 60, 24))):
        if not cap or q < cap:
            return f"{q}{unit} {r}{sub}" if r else f"{q}{unit}"


def _timing(values, total):
    if not (ranked := sorted(values)):
        return f"unknown (n=0/{total})"
    med, p90 = median(ranked), ranked[-(-90 * len(ranked) // 100) - 1]
    return (f"median {_duration(med)}, p90 {_duration(p90)} ({_samples(len(ranked), total)})"
            if _num(med) and _num(p90) else f"unknown (n=0/{total})")


def local_line(repo):
    """(target, line) for `repo`'s locally recorded origin default branch, or None."""
    try:
        ref = gitcall.git_bytes(repo, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD").removesuffix("\n")
        url = gitcall.git(repo, "remote", "get-url", "origin", check=False)
        if not url or not ref.startswith("refs/remotes/origin/") or ref == "refs/remotes/origin/":
            return None
        target = "origin/" + ref.removeprefix("refs/remotes/origin/")
        return target, deliver.merge_lock_path(url, target).name
    except (config.Error, UnicodeEncodeError, ValueError):
        return None


def snapshot(db, line, since, now):
    """One line's recorded landing decisions and completed-check retries in `[since, now]` on
    the caller's snapshot connection, or None where no rows match or the table cannot be read."""
    if not isinstance(line, str) or not line or not _num(since) or not _num(now) or since > now:
        return None
    try:
        line.encode("utf-8")
        rows = db.execute(
            "SELECT d.decision, CASE WHEN d.outcome IN ('pass','fail','over','short') THEN d.outcome END, "
            "CASE WHEN typeof(d.started_at) IN ('integer','real') THEN d.started_at END, "
            "CASE WHEN typeof(d.finished_at) IN ('integer','real') THEN d.finished_at END, "
            "CASE WHEN typeof(d.batch_size)='integer' AND d.batch_size>0 THEN d.batch_size END, "
            f"CASE WHEN {COMPLETED} THEN 1 ELSE 0 END "
            "FROM landing_decisions d WHERE d.line=?1 AND d.decision IN ('check','probe','narrow','hold') "
            "AND ((typeof(d.finished_at) IN ('integer','real') AND d.finished_at BETWEEN ?2 AND ?3) "
            "OR (typeof(d.started_at) IN ('integer','real') AND d.started_at BETWEEN ?2 AND ?3))",
            (line, since, now)).fetchall()
    except (UnicodeEncodeError, sqlite3.Error, MemoryError):
        return None
    outcomes, other = {"pass": 0, "fail": 0, "over": 0}, {"probe": 0, "narrow": 0, "hold": 0}
    shorts = no_outcome = unknown_end = 0
    elapsed, batches = [], []
    for decision, outcome, started, finished, batch_size, is_done in rows:
        has_start, has_end = _clock_ok(started), _clock_ok(finished)
        start_in, end_in = has_start and since <= started <= now, has_end and since <= finished <= now
        if decision != "check":
            other[decision] += bool(end_in or (not has_end and start_in))
        elif is_done:
            outcomes[outcome] += 1
            if has_start and finished >= started:
                elapsed.append(finished - started)
            if batch_size is not None:
                batches.append(batch_size)
        elif outcome in (*outcomes, "short"):
            shorts, unknown_end = shorts + bool(outcome == "short" and (end_in or (not has_end and start_in))), unknown_end + bool(not has_end and start_in)
        elif start_in:
            no_outcome += 1
    completed = sum(outcomes.values())
    if not (completed or shorts or no_outcome or unknown_end or any(other.values())):
        return None
    pairs = retries(db, (line, since, now)) if completed else None
    retry_info = None if pairs is None else (len(pairs), [s - r for r, s in pairs if _clock_ok(r) and _clock_ok(s) and s >= r])
    return {"completed": completed, "outcomes": outcomes, "short": shorts, "no_outcome": no_outcome,
            "unknown_end": unknown_end, "elapsed": elapsed, "batches": batches, "retries": retry_info, "other": other}


def render(repo, room, now=None):
    """Rendered landing section for `repo`, or [] where no local line or evidence exists."""
    if not (found := local_line(repo)):
        return []
    target, line, now = *found, (time.time() if now is None else now)
    try:
        with closing(history._connect(readonly=True)) as db:
            db.execute("BEGIN")     # one snapshot for landing_decisions and its retries
            report = snapshot(db, line, now - WINDOW, now)
    except (OSError, sqlite3.Error):
        return []
    if not report:
        return []
    completed, out = report["completed"], report["outcomes"]
    over = f", {out['over']} over (known target)" if out["over"] else ""
    parts = [f"{completed} completed" + (f" ({out['pass']} pass, {out['fail']} fail{over})" if completed else ""),
             *(f"{c} {label}" for c, label in ((report["short"], "short (out of memory)"),
               (report["no_outcome"], "lacking outcome"), (report["unknown_end"], "unknown completion time")) if c)]
    rows = [("full checks", "; ".join(parts))]
    if completed:
        batches, reruns = report["batches"], report["retries"]
        rows += [("elapsed", _timing(report["elapsed"], completed)),
                 ("batch size", (f"{sum(batches)} {'attempt' if sum(batches) == 1 else 'attempts'} covered, "
                                 f"median {median(batches):g}, max {max(batches)} ({_samples(len(batches), completed)})"
                                 if batches else f"unknown (n=0/{completed})")),
                 ("retries", "unavailable" if reruns is None else "0 recorded" if not reruns[0]
                  else f"{reruns[0]} recorded; wait {_timing(reruns[1], reruns[0])}")]
    if other := [f"{c} {s if c == 1 else p}" for k, s, p in (("probe", "probe", "probes"),
                 ("narrow", "narrow", "narrow"), ("hold", "hold", "holds")) if (c := report["other"][k])]:
        rows.append(("other", ", ".join(other)))
    shown = target if terminal.plain(target) == target else ascii(target).replace(" ", "\\x20")
    lines = [terminal.styled(line, "bold") for line in terminal.wrap(f"Landing (last 24h) {shown}", room)]
    label_w = max(terminal.cells(label) for label, _ in rows)
    value_w = max(1, room - label_w - 2)
    for label, value in rows:
        lines += ([terminal.styled(label, "dim"), *("  " + p for p in terminal.wrap(value, max(1, room - 2)))]
                  if room < 60 else
                  [terminal.table_row([label if i == 0 else "", p], [label_w, value_w], kinds=("dim", None))
                   for i, p in enumerate(terminal.wrap(value, value_w))])
    return lines
