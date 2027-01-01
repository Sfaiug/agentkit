"""What each machine answered, check by check, for its owner to judge it by over time.  The
format, which nothing else in ak knows:

- A day's file is readings/YYYY-MM-DD.jsonl under ak's state folder, named by the UTC date of
  the check's time.
- A check appends to it in one os.write: a newline, then one line per reading, each ended by a
  newline.  The leading newline ends whatever an interrupted write left before it, so an empty
  line means nothing.  A check with no reading to write opens no file.
- A line is a JSON object: `at`, the check's time; then `home`, this host's name, for this
  machine, or `machine`, the name it was added under, for any other, so the two are never
  taken for each other; then the reading as machines.json takes it.  A reading JSON cannot hold
  (`allow_nan=False`) is left out.
- After its write, a check unlinks each file named a date `datetime.date.fromisoformat` reads
  and `.jsonl` (or `.sum`, its packed day readings), of a day before the check's less
  history.READINGS_KEPT_FOR; no other name.
- A finished day (`until` past its UTC end) is packed beside it as `YYYY-MM-DD.sum`, stamped
  with its `.jsonl` stat, so later reads skip `.jsonl` unless it changes or the sum fails.

What the disk refuses is skipped on writes and reads alike: a check goes on, and an unreadable
file or unusable line is left out.
"""

import bisect
from collections import deque, namedtuple
from contextlib import suppress
import datetime
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from itertools import pairwise
import json
import math
import os
import socket
import stat
from statistics import median
import struct
import time
import zlib

from . import config, history

HOUR = 3600
_US = 1_000_000
_DAY, _EPOCH, _SUM = 86400, datetime.date(1970, 1, 1), ".sum"
_MAGIC, _HEAD, _REC = b"AKRD0002", struct.Struct("<8sI"), struct.Struct("<dqqddqdd")
_I64_MAX, _F64_INT = 1 << 63, 1 << 53
_NONBLOCK = lambda path, flags: os.open(path, flags | os.O_NONBLOCK)  # noqa: E731
_STAMP = lambda st: [st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns]  # noqa: E731
_Num = namedtuple("_Num", "value text")  # JSON float kept as both float (`at`) and decimal text (`load`)
PROCESSORS_SHORT = 1       # above 1, work stood in line for a processor
# a tenth or more: on 25 Nov 2026 the busiest home's hours all read 0, and anything near a tenth
# is an hour a person would have felt
MEMORY_WAIT_SHORT = Fraction(1, 10)


class Hour(namedtuple("Hour", "start processors memory memory_wait short_of storage storage_free_mb")):
    """One slot over `[start, start + its length)`: means `processors`, `memory`, `storage` (None if no
    reading gives both disk sizes), `memory_wait`, last usable `storage_free_mb`, and `short_of`."""


def keep(at, said):
    """Append the readings of `said`, each machine's name to what it answered, checked at `at`."""
    from .machines import HERE      # here, not at the top: machines calls this module
    lines = []
    for name, reading in said.items():
        # OSError: no name for this host; ValueError: a number JSON has no word for, nan or inf
        with suppress(OSError, ValueError):
            who = {"home": socket.gethostname()} if name == HERE else {"machine": name}
            lines.append(json.dumps({"at": at, **who, **reading}, allow_nan=False) + "\n")
    if not lines:
        return
    folder = config.STATE / "readings"
    with suppress(OSError):
        folder.mkdir(exist_ok=True)
        day = os.open(folder / f"{_date(at)}.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT)
        try:
            os.write(day, "".join(["\n", *lines]).encode())
        finally:
            os.close(day)
        gone = _date(at - history.READINGS_KEPT_FOR)
        for entry in os.listdir(folder):
            found = _day(entry) or _day(entry, _SUM)
            if found is not None and found < gone:
                with suppress(OSError):
                    os.unlink(folder / entry)


def hours(name, until, count, *, home, include_host=True, length=HOUR):
    """The `count` slots of `length` seconds ending at `until`, oldest first, for `name`: this host's
    `home` lines when `home` is true, or a listed machine's `machine` lines when false. The disk's own
    percent used stays its own. By default the backing volume limits its free space.

    Each entry is an `Hour` covering `[start, start + length)`.  Reads every day file in the
    readings folder and places each usable line by its own `at`, computing no calendar date.
    """
    if count <= 0:
        return []
    edges = [until - (count - i) * length for i in range(count + 1)]
    seen, storage_n = [0] * count, [0] * count
    processors, memory, storage = [0.0] * count, [0.0] * count, [0.0] * count
    free_at, free_last, raw_proc, packed_bufs, before, ordered = [None] * count, [None] * count, {}, [], None, []
    for rows, packed, prior in _days(name, home, edges[0], edges[-1], pack=True):
        if prior and (before is None or prior[0] >= before[0]):
            before = prior
        if packed:
            packed_bufs.append(packed)
        for at, proc, mem, stall, stor, dfree, host_free in rows:
            # against the very edges the hours start at, so no rounding moves a line
            index = bisect.bisect_right(edges, at) - 1
            if not 0 <= index < count:
                if at < edges[0] and (before is None or at >= before[0]):
                    before = (at, stall)
                continue
            seen[index] += 1
            if packed:
                processors[index] += proc
            else:
                raw_proc[index] = raw_proc.get(index, Fraction(0)) + proc
            memory[index] += mem
            if stor is not None:
                storage[index], storage_n[index] = storage[index] + stor, storage_n[index] + 1
            if dfree is not None and (free_at[index] is None or at >= free_at[index]):
                free_at[index] = at
                free_last[index] = min(dfree, host_free) if include_host and host_free is not None else dfree
            ordered.append((at, stall, index))
    wait_us = [None] * count
    ordered.sort(key=lambda item: item[0])
    prev = before
    for at, stall, index in ordered:
        if prev is not None and stall is not None and prev[1] is not None:
            prev_at, prev_stall = prev
            wait_us[index] = wait_us[index] or 0
            if stall > prev_stall:
                delta, raw_dt = stall - prev_stall, at - prev_at
                wait_us[index] += (min(delta, length * _US) if raw_dt >= length + 1 else delta if delta < raw_dt * _US - 1
                                   else min(delta, min(length, Fraction(at) - Fraction(prev_at)) * _US))
        prev = (at, stall)
    return [_hour(edges[i], seen[i],
                  raw_proc.get(i, Fraction(0)) + sum(
                      (Fraction(pn, pd) for lo, hi, buf in packed_bufs if hi >= edges[i] and lo < edges[i + 1]
                       for at, pn, pd, *_ in _REC.iter_unpack(buf) if edges[i] <= at < edges[i + 1]), Fraction(0))
                  if seen[i] and (i in raw_proc or abs(processors[i] / seen[i] - PROCESSORS_SHORT) < 1e-6) else processors[i],
                  memory[i], wait_us[i], storage[i] / storage_n[i] if storage_n[i] else None,
                  free_last[i], length)
            for i in range(count)]


def disk_hour(until):
    """MiB of disk a bad day's worst hour takes here: of the week's seven days, each by the largest
    fall from one hour's last free space to the next's, the second worst, so no odd day counts."""
    # Compare like with like. The first reading of a tighter backing disk is not a burst of writes.
    free = [hour.storage_free_mb for hour in hours(socket.gethostname(), until, 169, home=True, include_host=False)]
    falls = [0 if None in (was, now) else was - now for was, now in zip(free, free[1:])]
    return sorted(max(falls[day:day + 24]) for day in range(0, 168, 24))[-2]


def simulated_reserve(until, floor_mb):
    """Twice the largest fall observed at least a day apart, in MiB, and days with comparable samples."""
    edges = [until - days * _DAY for days in range(7, 0, -1)]
    start = edges[0] - HOUR
    samples = {}
    for rows, _, _ in _days(socket.gethostname(), True, start, until, pack=False):
        for at, *_, guest, host in rows:
            if start <= at < until:
                # Even a check without disk data tells us the cadence. Last valid value per disk wins.
                g, h = samples.get(at, (None, None))
                samples[at] = (g if guest is None else guest, h if host is None else host)
    if len(samples) < 2:
        return None
    times = sorted(samples)
    gap = 3 * median(b - a for a, b in pairwise(times))
    windows = deque(), deque()
    days, recent = set(), deque()
    earlier = peak = None
    for at in times:
        day = bisect.bisect_right(edges, at) - 1
        # A burst spanning a day boundary can win both days. Pair each fall
        # with the largest one that ended at least a full day earlier.
        while recent and recent[0][0] <= at - _DAY:
            earlier = max(earlier or 0, recent.popleft()[1])
        for window, free in zip(windows, samples[at]):
            if free is None:
                continue
            # The newest sample is last, the largest still in reach first.
            if window and at - window[-1][0] > gap:
                window.clear()
            while window and at - window[0][0] > HOUR:
                window.popleft()
            if window and day >= 0:
                days.add(day)
                fall = max(0, window[0][1] - free)
                recent.append((at, fall))
                if earlier is not None:
                    peak = max(peak or 0, min(earlier, fall))
            while window and window[-1][1] <= free:
                window.pop()
            window.append((at, free))
    if peak is None:
        return None
    # Doubling even a finite float can overflow.
    return max(floor_mb, math.ceil(2 * Fraction(peak))), len(days)


def _hour(start, count, proc_sum, mem_sum, wait_us, storage, free_mb, length):
    if not count:
        return Hour(start, None, None, None, (), None, None)
    proc = proc_sum / count
    wait = None if wait_us is None else min(wait_us, length * _US) / Fraction(length * _US)
    short = (*(("processors",) if proc > PROCESSORS_SHORT else ()),
             *(("memory",) if wait is not None and wait >= MEMORY_WAIT_SHORT else ()))
    free_mb = int(free_mb) if isinstance(free_mb, float) and free_mb.is_integer() else free_mb
    return Hour(start, float(proc), float(mem_sum / count), None if wait is None else float(wait), short, storage, free_mb)


def _days(name, home, start, until, *, pack):
    """Yield decoded rows, any packed buffer for exact sums, and any earlier stall counter."""
    folder = config.STATE / "readings"
    try:
        files = sorted((d, e) for e in os.listdir(folder) if (d := _day(e)) is not None)
    except OSError:
        return
    slot = ("h:" if home else "m:") + name
    for day, entry in files:
        over = pack and until >= (day - _EPOCH).days * _DAY + _DAY
        hit = _day_rows(folder / entry, folder / f"{day.isoformat()}{_SUM}", slot, over, start, until)
        if hit is None:
            continue
        kind, data = hit
        if kind == "before":
            yield (), None, data
        elif kind == "packed":
            rows = ((at, pn / pd, mem, None if st < 0 else st, None if sr < 0 else sr,
                     None if df < 0 else df, None if hf < 0 else hf)
                    for at, pn, pd, mem, sr, st, df, hf in _REC.iter_unpack(data[2]))
            yield rows, data, None
        else:
            yield data, None, None


def _day_rows(path, sum_path, slot, over, e0, e_end):
    with suppress(OSError):
        if not stat.S_ISREG((st := os.stat(path)).st_mode):
            return None
        if (hit := _read_sum(sum_path, stamp := _STAMP(st), slot, e0, e_end)) is not None:
            return None if hit[0] == "none" else hit
        with open(path, "rb", opener=_NONBLOCK) as file:
            if not stat.S_ISREG((fst := os.fstat(file.fileno())).st_mode):
                return None
            groups = {}
            for raw in file:
                if (parsed := _usable(raw, None if over else slot)) is not None:
                    groups.setdefault(parsed[0], []).append(parsed[1])
            for rows in groups.values():
                rows.sort(key=lambda item: item[0])
            if over and stamp == _STAMP(fst) == _STAMP(os.fstat(file.fileno())):
                _write_sum(sum_path, stamp, groups)
            return ("raw", rows) if (rows := groups.get(slot)) else None


def _write_sum(sum_path, stamp, groups):
    payload, packed = bytearray(), {}
    for tag, rows in groups.items():
        off = len(payload)
        for at, proc, mem, stall, storage, dfree, host_free in rows:
            if (isinstance(at, int) and at >= _F64_INT or isinstance(dfree, int) and dfree >= _F64_INT
                    or isinstance(host_free, int) and host_free >= _F64_INT
                    or max(proc.numerator, proc.denominator, stall or 0) >= _I64_MAX):
                return
            payload += _REC.pack(float(at), proc.numerator, proc.denominator, mem,
                                 -1.0 if storage is None else storage, -1 if stall is None else stall,
                                 -1.0 if dfree is None else float(dfree), -1.0 if host_free is None else float(host_free))
        packed[tag] = [float(rows[0][0]), float(rows[-1][0]), rows[-1][3], off, len(payload) - off, zlib.crc32(memoryview(payload)[off:])]
    with suppress(OSError, ValueError):
        hdr = json.dumps({"s": stamp, "n": len(payload), "m": packed}, separators=(",", ":"), allow_nan=False).encode()
        tmp = sum_path.with_name(f".{sum_path.name}.{os.getpid()}.{id(payload)}.tmp")
        try:
            tmp.write_bytes(_HEAD.pack(_MAGIC, len(hdr)) + hdr + payload)
            os.replace(tmp, sum_path)
        finally:
            with suppress(OSError):
                tmp.unlink()


def _read_sum(sum_path, stamp, slot, e0, e_end):
    with suppress(OSError, ValueError, TypeError, AttributeError, KeyError, struct.error, RecursionError):
        with open(sum_path, "rb", opener=_NONBLOCK) as file:
            raw = file.read() if stat.S_ISREG(os.fstat(file.fileno()).st_mode) else b""
        magic, hlen = _HEAD.unpack_from(raw)
        end = _HEAD.size + hlen
        hdr = json.loads(raw[_HEAD.size:end].decode()) if magic == _MAGIC and end <= len(raw) else {}
        if hdr.get("s") != stamp or type(hdr.get("n")) is not int or end + hdr["n"] != len(raw):
            return None
        if (span := hdr["m"].get(slot)) is None:
            return ("none", None)
        lo, hi, stall, off, ln, crc = span
        if (not isinstance(span, list) or _finite(lo) is None or _finite(hi) is None or lo > hi
                or (stall is not None and (type(stall) is not int or stall < 0))
                or not all(type(v) is int for v in (off, ln, crc)) or off < 0 or ln <= 0 or ln % _REC.size or off + ln > hdr["n"]):
            return None
        if hi < e0 or lo >= e_end:
            return ("before", (hi, stall)) if hi < e0 else ("none", None)
        buf = raw[end + off:end + off + ln]
        return ("packed", (lo, hi, buf)) if len(buf) == ln and zlib.crc32(buf) == crc else None


def _usable(raw, slot=None):
    try:
        line = json.loads(raw.decode("utf-8"), parse_float=lambda text: _Num(float(text), text))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(line, dict) or ("home" in line) == ("machine" in line):
        return None
    who = line["home"] if "home" in line else line["machine"]
    if not isinstance(who, str):
        return None
    tag = ("h:" if "home" in line else "m:") + who
    if slot is not None and tag != slot:
        return None
    at = _finite(line.get("at"))
    load = _finite(line.get("load"), exact=True)
    cores = _finite(line.get("cores"), exact=True)
    memory_mb = _finite(line.get("memory_mb"))
    free_mb = _finite(line.get("free_mb"))
    if (at is None or load is None or cores is None or memory_mb is None or free_mb is None
            or at < 0 or load < 0 or cores < 1 or memory_mb < 1
            or not (0 <= free_mb <= memory_mb)):
        return None
    stall = line.get("memory_stall_us")
    stall = stall if type(stall) is int and stall >= 0 else None
    dfree, disk_mb = _finite(line.get("disk_free_mb")), _finite(line.get("disk_mb"))
    dfree = None if dfree is None or dfree < 0 else dfree
    storage = (disk_mb - dfree) / disk_mb if disk_mb is not None and dfree is not None and disk_mb >= 1 and dfree <= disk_mb else None
    proc = Fraction(load, cores) if type(load) is int and type(cores) is int else Fraction(load) / Fraction(cores)
    host_free = _finite(line.get("host_free_mb"))
    host_free = None if host_free is None or host_free < 0 else host_free
    return tag, (at, proc, (memory_mb - free_mb) / memory_mb, stall, storage, dfree, host_free)


def _finite(value, *, exact=False):
    """`value` when it is a finite JSON number (never a bool, never overflowing float), else None.
    With `exact`, JSON floats become exact `Decimal` (folding float-underflow to 0)."""
    if isinstance(value, _Num):
        if not math.isfinite(value.value):
            return None
        if not exact:
            return value.value
        if value.value == 0.0:
            return 0
        with suppress(InvalidOperation):
            return Decimal(value.text)
        return value.value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(number) else None


def _day(name, suffix=".jsonl"):
    """The date a day file (or its kept sum) is named for, or None for any other name."""
    if not name.endswith(suffix):
        return None
    with suppress(ValueError):
        return datetime.date.fromisoformat(name.removesuffix(suffix))
    return None


def _date(at):
    # gmtime drops the fraction of a second, which datetime would round into the next day
    return datetime.date(*time.gmtime(at)[:3])
