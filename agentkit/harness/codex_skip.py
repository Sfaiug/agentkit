"""Record explicit Ctrl+] skips of the question in an open Codex card on the launch receipt.

Codex writes no reply or hook on skip. Before a standalone Ctrl+] reaches Codex, capture the launch
pane, match the card's title and choices, all in sight (`_whole`), or else its single-line blue title
against kept questions, and store the id of the one it is on the receipt (`skipped`).
"""
import contextlib, json, os, re
from pathlib import Path
from .. import config, watch
from . import codex

KEY = "skipped_questions"
RESET = r"(?:\x1b\[(?:0|22|27|39|)m)"
BLANK = re.compile(rf"^(?:{RESET}|[ ])*$")
BLUE = re.compile(rf"^{RESET}*  {RESET}*\x1b\[(?:(?:0|22|27|39);)*38;5;75m([^\x1b]+?)[ ]*(?:{RESET}[ ]*)*$")
HIGHLIGHT = re.compile(rf"^{RESET}*  {RESET}*\x1b\[(?:(?:0|22|27|39);)*(?:1;7|7;1|7)m› (\d+)\. ([^\x1b\s][^\x1b]*?)(?:{RESET}[ ]*)*$")
OPTION = re.compile(r"^    (\d+)\. (\S.*)$")
WORD = re.compile(r"([A-Za-z0-9]+)(?: |\Z)")
SEP = re.compile(r"(?<= )· +[0-9]+\.(?= |\Z)")
POS = re.compile(r"^  (\d+) of (\d+)(?: · \d+s)?$")
# What a card stands under: the queue's header, its messages, or anything not indented; then its place.
ABOVE = re.compile(r"(?m)^(?:• Queued\s+follow-\s*up\s+inputs *|  \u21b3.*(?:\n    .*)*|\S.*)$")
PLACE = re.compile(r"\A\s*\n  \d+ of \d+(?: · \d+s)? *(?=\n)")


def _blue(line):
    return " ".join(m.group(1).split()) or None if (m := BLUE.fullmatch(line)) else None


def _drawn(text):
    """Its characters as a card draws them, however it wraps: no space, no list or Markdown mark."""
    return re.sub(r"(?<!\S)[-*+•](?!\S)|[\s*_`~\\]", "", text)


def _whole(pane, kept):
    """Those of `kept` whose title and choices are the ones of the card open on `pane`, all in sight."""
    with contextlib.suppress(config.Error):
        state, rule, keys = watch.screen_state("codex", pane or "")
        card, _, below = ("\n" + watch.strip_sgr(pane or "")).rpartition("\n  enter")
        if (state, rule) == ("asking", "asking.queued") and keys.startswith("enter") and "  option" not in below:
            title, *choices = map(_drawn, re.split(r"\n  [› ] (?=\d+\. )", PLACE.sub("", ABOVE.split(card)[-1])))
            # the last choice is Codex's own, for an answer in words; with none, one stands under the title
            own = title + "Options:" + "·".join(choices[:-1])
            return [q for q in kept if (text := _drawn(q["text"])) and (text == own if choices else title.startswith(text))]
    return []


def _visible_title(pane):
    if not isinstance(pane, str) or not pane:
        return None, False, None
    lines = pane.splitlines()
    if len(lines) == 4:
        if BLANK.fullmatch(lines[0]) and (hi := HIGHLIGHT.fullmatch(lines[2])) and BLANK.fullmatch(lines[3]) and (title := _blue(lines[1])):
            return title, True, hi.group(2).rstrip(" ") if hi.group(1) == "1" else None
        return None, False, None
    try:
        state, rule, evidence = watch.screen_state("codex", pane)
    except config.Error:
        state = rule = evidence = ""
    if (state, rule) == ("asking", "asking.queued") and evidence.startswith("enter"):
        shown = [i for i, row in enumerate(lines) if watch.strip_sgr(row).strip()]
        f = next((i for i in range(len(shown) - 1, max(-1, len(shown) - 7), -1)
                  if watch.strip_sgr(lines[shown[i]]).startswith("  enter")), -1)
        p, hi = f - 1, 0
        while p >= 0 and (HIGHLIGHT.fullmatch(lines[shown[p]]) or OPTION.match(watch.strip_sgr(lines[shown[p]]))):
            hi += bool(HIGHLIGHT.fullmatch(lines[shown[p]]))
            p -= 1
        k = shown[p] if hi == 1 and p >= 0 else -1
        return ((title, False, (lines, shown, p, f))
                if k >= 0 and (title := _blue(lines[k])) and not (k > 0 and _blue(lines[k - 1])) else (None, False, None))
    return None, False, None


def _call_key(qid):
    with contextlib.suppress(TypeError, ValueError):
        tool, call, index = json.loads(qid)
        if isinstance(tool, str) and tool and isinstance(call, str) and call and type(index) is int and index >= 0:
            return tool, call
    return None


def _matches_title(text, title):
    return text == title or (text.startswith(prefix := title + " Options: 1. ") and bool(text[len(prefix):].strip()))


def _match_option(matched, title, option1):
    # Clipped same-title cards: compare only plain opening ASCII words (never parse option separators).
    plain = lambda s: (clean := SEP.sub(" ", s)).isascii() and clean.isprintable()
    if not (m := WORD.match(option1)):
        return set()
    vis, prefix, items = m.group(1), title + " Options: 1. ", []
    for q in matched:
        if not (plain(q["text"]) and q["text"].startswith(prefix)) or not (m := WORD.match(tail := q["text"][len(prefix):])):
            return set()
        items.append((q["id"], m.group(1), tail))
    hits = [(qid, tail) for qid, word, tail in items if (word == vis if " " in option1 else word.startswith(vis))]
    vis_norm = " ".join(part for part in option1.split(" ") if part)
    ids = {qid for qid, _ in hits}
    return ids if len(ids) == 1 and all(tail.startswith(vis_norm) for _, tail in hits) else set()


def _active_origins(name):
    # Follow plan.prompt_latch across renames, but never wait on a FIFO before forwarding Ctrl+].
    from .. import plan
    try:
        names = plan.names(name)
    except config.Error:
        return []
    found = []
    for each in names:
        with contextlib.suppress(config.Error):
            latch = config._read_json(config.stop_path(each))
            if isinstance(latch, dict) and type(latch.get("turn")) in (int, float):
                found.append((latch["turn"], each, latch))
    native = config.native_turn(max(found)[2].get("native_turn")) if found else None
    return watch.AskOrigins(name, native).active() if native else []


def skipped(record, unasked, *, blocking=True):
    """Native question ids recorded skipped on this launch that still stand in `unasked`."""
    kept = {q["id"] for q in watch.questions_kept(unasked) if isinstance(q.get("id"), str) and q["id"]} if isinstance(record, dict) else set()
    raw = codex.read(record, blocking=blocking).get(KEY) if kept else None
    return list(dict.fromkeys(qid for qid in raw if isinstance(qid, str) and qid in kept)) if isinstance(raw, list) else []


def _numbered_pair(unasked, all_kept, kept, title, card, state, record):
    # Complete 2-question async call with identical kept lines: resolve by visible ordinal and footer.
    if not (isinstance(unasked, dict) and isinstance(unasked.get("questions"), list)
            and len(unasked["questions"]) == len(all_kept) == len(kept) == 2):
        return None
    text, key = kept[0]["text"], _call_key(kept[0]["id"])
    if (kept[1]["text"] != text or not key or key[0] != codex.QUESTION_TOOL
            or [q["id"] for q in kept] != (pair := [codex.question_id(key[1], 0), codex.question_id(key[1], 1)])):
        return None
    lines, shown, p, f = card
    rows = [HIGHLIGHT.fullmatch(lines[i]) or OPTION.match(watch.strip_sgr(lines[i])) for i in shown[p + 1:f]]
    if len(rows) < 2 or not all(m and m.group(1) == str(n) for n, m in enumerate(rows, 1)):
        return None
    # The final row is always Codex's built-in Other row (drafted or placeholder); match only the named choices before it.
    if codex.question_line({"title": title, "options": [" ".join(m.group(2).split()) for m in rows[:-1]]}) != text:
        return None
    head, sep, rest = " ".join(watch.strip_sgr(lines[i]).strip() for i in shown[f:]).rpartition("shift+→")
    if not sep or "option" in head:
        return None
    back, has_fwd, fwd = rest.partition("shift+←")
    no_next = not has_fwd or fwd.startswith(" queued")
    data = codex.read(record, blocking=False)
    if not data or ((raw := data.get(KEY)) is not None and not isinstance(raw, list)):
        return None
    done = {x for x in (raw or ()) if isinstance(x, str) and x in pair}
    qq, group = state.get("queued_questions"), state.get("queued_group")
    if not done:
        k = shown[p]
        m = POS.fullmatch(watch.strip_sgr(lines[k - 1]).rstrip(" ")) if qq == pair and k > 0 and watch.dim_rows(lines)[k - 1] else None
        if m and m.group(2) == "2" and m.group(1) == "1" and back.startswith(" main") and has_fwd and fwd.startswith(" next"):
            return pair[0]
        return pair[1] if m and m.group(2) == "2" and m.group(1) == "2" and back.startswith(" prev") and no_next else None
    if len(done) == 1 and back.startswith(" main") and no_next:
        shrunk = (qq in (None, []) and isinstance(group, dict) and group.get("question_ids") == pair
                  and type(group.get("drawn")) is int and group.get("drawn") == 1)
        if (qq == pair or shrunk) and not (p > 0 and POS.fullmatch(watch.strip_sgr(lines[shown[p - 1]]).rstrip(" "))):
            return pair[1] if pair[0] in done else pair[0]
    return None


def observer(seat, capture, receipt=None):
    """Relay.skip callback for one Codex launch; records nothing on lost claim or ambiguity."""
    path = os.environ.get(codex.RECEIPT_ENV) if receipt is None else receipt
    if not (isinstance(path, (str, os.PathLike)) and (raw := os.fspath(path)) and "\x00" not in raw):
        return None
    receipt_path = Path(raw)
    def observe():
        try:
            name, record = config.followed_session(seat)
            expected = codex.path_for(record) if isinstance(record, dict) else None
            if not expected or receipt_path.name != expected.name or expected.parent.resolve() != receipt_path.parent.resolve():
                return None
        except (OSError, config.Error):
            return None
        unasked = (state := watch.seat_read(name)).get("unasked")
        all_kept = watch.questions_kept(unasked)
        kept = [q for q in all_kept if isinstance(q.get("id"), str) and q["id"]]
        whole = _whole(pane := capture() if kept else None, kept)
        title, clipped, detail = _visible_title(pane) if len(whole) != 1 else ("", False, None)
        if title is None:
            return None
        matched = [q for q in kept if _matches_title(q["text"], title)] if title else whole
        matches = {q["id"] for q in matched}
        if len(matches) > 1 and clipped and detail:
            matches = _match_option(matched, title, detail)
        fallback = len(matches) > 1 and not clipped
        qid = _numbered_pair(unasked, all_kept, kept, title, detail, state, record) if fallback else (matches.pop() if len(matches) == 1 else None)
        if not qid:
            return None
        allowed = {x for key in ("queued_questions", "clipped_questions", "queued_group")
                   for ids in (state.get(key).get("question_ids") if isinstance(state.get(key), dict) else state.get(key),)
                   if isinstance(ids, list) for x in ids if isinstance(x, str) and x}
        if title and not fallback and qid not in allowed:
            if not clipped:
                return None
            calls = {key for x in skipped(record, unasked, blocking=False) if (key := _call_key(x))}
            if _call_key(qid) not in calls and qid not in _active_origins(name):
                return None
        kept_ids, launch = {q["id"] for q in kept}, record["codex_launch"]
        def save():
            with contextlib.suppress(OSError, ValueError, TypeError, RecursionError):
                with codex._locked_receipt(receipt_path, blocking=False) as data:
                    if data is not None and data.get("launch") == launch:
                        seen = [x for x in data.get(KEY) if isinstance(x, str) and x in kept_ids] if isinstance(data.get(KEY), list) else []
                        data[KEY] = list(dict.fromkeys([*seen, qid]))
        return save
    return observe
