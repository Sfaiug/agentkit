"""One landing line's last 24h of checks, non-full decisions, retries and per-run delivery times.

Hides local line resolution (`deliver.merge_lock_path` on `origin`'s URL and local symbolic
`refs/remotes/origin/HEAD`, never fetching, writing refs or guessing `main`), the single
read-only snapshot of decisions, retries and delivery intervals, and width-bounded
formatting.  Each `check` or `behind` counts once in its own group; coverage uses `batch_size` alone;
unfinished starts lack an outcome without implying live execution; malformed data stays unknown.

What the producers flagged, never a verdict on whether history is whole:
gate._run_suite marks its isolated landing reruns narrow, and history.check marks a command
already run on its tree in its run rerun (gate.run_done_when's other narrow path is kind
chosen).  A command, test name or pass/fail text never selects or classifies a check.
"""

from contextlib import closing
import math, sqlite3, time
from statistics import median
from . import config, deliver, delivery_intervals, delivery_latency, gitcall, history, terminal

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


def _durations(pairs):
    return [end - start for start, end in pairs if _clock_ok(start) and _clock_ok(end) and end >= start]


def _timing(values, total, stats=("median", "p90")):
    summary = delivery_latency.summary(values)
    if not all(_num(summary[key]) for key in stats):
        return f"unknown (n=0/{total})"
    times = ", ".join(f"{key} {_duration(summary[key])}" for key in stats)
    return f"{times} ({_samples(summary['count'], total)})"


def _delivery_rows(runs, *, mixed):
    total = len(runs)
    missing = sum(run["live_at"] is None for run in runs)
    check = "check before merge" if mixed else "full check"
    rows = [("covered runs", f"{total} distinct {'run' if total == 1 else 'runs'}, {missing} without a recorded live time"),
            ("per run", f"Final passing {check} (pass or over). Intervals overlap.")]
    for label, start, end in (
            ("first timed approval → recorded live", "first_approved_at", "live_at"),
            ("last timed approval → check start", "last_approved_at", "check_started_at"),
            ("check end → observed merge", "check_finished_at", "merge_observed_at"),
            ("observed merge → recorded live", "merge_observed_at", "live_at"),
            ("check end → recorded live", "check_finished_at", "live_at")):
        values = _durations((run[start], run[end]) for run in runs)
        timing = _timing(values, total, ("median", "p90", "p95", "max")) if values else _samples(0, total)
        rows.append((label, timing))
    return rows


def local_line(repo, *, env=None):
    """(target, line) for `repo`'s locally recorded origin default branch, or None.  `env` changes
    git's environment (`gitcall.tool_run`)."""
    try:
        ref = gitcall.git_bytes(repo, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD",
                                env=env).removesuffix("\n")
        url = gitcall.git(repo, "remote", "get-url", "origin", check=False, env=env)
        if not url or not ref.startswith("refs/remotes/origin/") or ref == "refs/remotes/origin/":
            return None
        target = "origin/" + ref.removeprefix("refs/remotes/origin/")
        return target, deliver.merge_lock_path(url, target).name
    except (config.Error, UnicodeEncodeError, ValueError):
        return None


def _group(*outcomes):
    return {"outcomes": dict.fromkeys(outcomes, 0), "short": 0, "no_outcome": 0,
            "unknown_end": 0, "elapsed": [], "batches": []}


def _observed(group):
    return any(group[key] for key in ("completed", "short", "no_outcome", "unknown_end"))


def snapshot(db, line, since, now):
    """One line's decisions, retries and covered runs in `[since, now]` on
    the caller's snapshot connection, or None where no rows match or the table cannot be read."""
    if not isinstance(line, str) or not line or not _num(since) or not _num(now) or since > now:
        return None
    window = line, since, now
    try:
        line.encode("utf-8")
        rows = db.execute(
            "SELECT d.decision, CASE WHEN d.outcome IN ('pass','fail','over','short') THEN d.outcome END, "
            "CASE WHEN typeof(d.started_at) IN ('integer','real') THEN d.started_at END, "
            "CASE WHEN typeof(d.finished_at) IN ('integer','real') THEN d.finished_at END, "
            "CASE WHEN typeof(d.batch_size)='integer' AND d.batch_size>0 THEN d.batch_size END "
            "FROM landing_decisions d WHERE d.line=?1 AND d.decision IN ('check','behind','probe','narrow','hold') "
            "AND ((typeof(d.finished_at) IN ('integer','real') AND d.finished_at BETWEEN ?2 AND ?3) "
            "OR (typeof(d.started_at) IN ('integer','real') AND d.started_at BETWEEN ?2 AND ?3))",
            window).fetchall()
    except (UnicodeEncodeError, sqlite3.Error, MemoryError):
        return None
    checks, behind = _group("pass", "fail", "over"), _group("pass", "fail")
    other = {"probe": 0, "narrow": 0, "hold": 0}
    for decision, outcome, started, finished, batch_size in rows:
        has_start, has_end = _clock_ok(started), _clock_ok(finished)
        start_in, end_in = has_start and since <= started <= now, has_end and since <= finished <= now
        observed = end_in or (not has_end and start_in)
        if decision in other:
            other[decision] += observed
            continue
        group = checks if decision == "check" else behind
        outcomes = group["outcomes"]
        if outcome in outcomes and end_in:
            outcomes[outcome] += 1
            if has_start and finished >= started:
                group["elapsed"].append(finished - started)
            if batch_size is not None:
                group["batches"].append(batch_size)
        elif outcome in outcomes or outcome == "short":
            group["short"] += outcome == "short" and observed
            group["unknown_end"] += not has_end and start_in
        elif start_in:
            group["no_outcome"] += 1
    for group in (checks, behind):
        group["completed"] = sum(group["outcomes"].values())
    if not (_observed(checks) or _observed(behind) or any(other.values())):
        return None
    pairs = retries(db, window) if checks["completed"] else None
    retry_info = None if pairs is None else (len(pairs), _durations(pairs))
    runs = []
    if checks["outcomes"]["pass"] or checks["outcomes"]["over"]:
        try:
            runs = delivery_intervals.samples(db, *window)
        except (sqlite3.Error, MemoryError):
            pass
    return {**checks, "behind": behind, "retries": retry_info, "other": other, "runs": runs}


def _check_rows(title, report):
    completed, out = report["completed"], report["outcomes"]
    over = f", {out['over']} over (known target)" if out.get("over") else ""
    parts = [f"{completed} completed" + (f" ({out['pass']} pass, {out['fail']} fail{over})" if completed else ""),
             *(f"{c} {label}" for c, label in ((report["short"], "short (out of memory)"),
               (report["no_outcome"], "lacking outcome"), (report["unknown_end"], "unknown completion time")) if c)]
    rows = [(title, "; ".join(parts))]
    if completed:
        batches = report["batches"]
        rows += [("elapsed", _timing(report["elapsed"], completed)),
                 ("batch size", (f"{sum(batches)} {'attempt' if sum(batches) == 1 else 'attempts'} covered, "
                                 f"median {median(batches):g}, max {max(batches)} ({_samples(len(batches), completed)})"
                                 if batches else f"unknown (n=0/{completed})"))]
    return rows


def render(repo, room, now=None):
    """Rendered landing section for `repo`, or [] where no local line or evidence exists."""
    if not (found := local_line(repo)):
        return []
    target, line, now = *found, (time.time() if now is None else now)
    try:
        with closing(history._connect(readonly=True)) as db:
            db.execute("BEGIN")     # one snapshot for decisions, retries and delivery times
            report = snapshot(db, line, now - WINDOW, now)
    except (OSError, sqlite3.Error):
        return []
    if not report:
        return []
    after = _observed(report["behind"])
    rows = []
    if not after or _observed(report):
        rows += _check_rows("before merge" if after else "full checks", report)
    if report["completed"]:
        reruns = report["retries"]
        rows.append(("retries", "unavailable" if reruns is None else "0 recorded" if not reruns[0]
                     else f"{reruns[0]} recorded; wait {_timing(reruns[1], reruns[0])}"))
    if after:
        rows += _check_rows("after merge", report["behind"])
    if other := [f"{c} {s if c == 1 else p}" for k, s, p in (("probe", "probe", "probes"),
                 ("narrow", "narrow", "narrow"), ("hold", "hold", "holds")) if (c := report["other"][k])]:
        rows.append(("other", ", ".join(other)))
    shown = target if terminal.plain(target) == target else ascii(target).replace(" ", "\\x20")
    lines = [terminal.styled(line, "bold") for line in terminal.wrap(f"Landing (last 24h) {shown}", room)]
    lines += _table(rows, room)
    if report["runs"]:
        lines += _table(_delivery_rows(report["runs"], mixed=after), room)
    return lines


def _table(rows, room):
    lines = []
    label_w = max(terminal.cells(label) for label, _ in rows)
    value_w = max(1, room - label_w - 2)
    for label, value in rows:
        lines += ([terminal.styled(label, "dim"), *("  " + p for p in terminal.wrap(value, max(1, room - 2)))]
                  if room < 60 else
                  [terminal.table_row([label if i == 0 else "", p], [label_w, value_w], kinds=("dim", None))
                   for i, p in enumerate(terminal.wrap(value, value_w))])
    return lines
