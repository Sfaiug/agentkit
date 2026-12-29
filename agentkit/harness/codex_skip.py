"""Record on the launch receipt which queued Codex question its owner skips with Ctrl+].

Codex writes no reply or hook on skip. Before a standalone Ctrl+] reaches Codex, capture the launch
pane and store on the receipt (`skipped`) the id of the one kept question whose words the open card
shows (`_card`). Where that names none, or several, match one single-line blue title instead.
"""
import contextlib, functools, json, os, re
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
# Above an open card's title in Codex 0.180.0: the last row not indented, messages queued, its place.
ABOVE = re.compile(r"(?:• Queued\s+follow-up\s+inputs|\S.*)?\n*(?:  \u21b3.*\n(?:    .*\n|\n)*)*(?:  (\d+) of (\d+)(?: · \d+s)?\n+)?")


def _said(text):
    """Its letters and digits: Codex wraps a text anywhere, and draws its Markdown in signs of its own
    or none, leaving out what language a block of code is in."""
    return "".join(filter(str.isalnum, re.sub(r"```\S*", "", text)))


def _reads(text, question):
    """What a text on the screen says, or None where it holds a plain sign `question` has not: `C++` is not `C#`.
    Codex draws `1)` as `1.`."""
    signs = {" ", "\n", *question.replace(")", ").")}
    return _said(text) if {c for c in text if c.isascii() and not c.isalnum()} <= signs else None


def _card(pane):
    """The card open in Codex's queue, or None: its place (`1 of 3`), 0 where that is not drawn though it
    is not alone; the first row of its title; and a test of a question's text, whether that is all the
    card says, from first to last.  Where words typed for an answer stand below its title, nothing
    drawn tells where they begin: the test is how many of its rows, from the first, say that text."""
    try:
        state, rule, keys = watch.screen_state("codex", pane or "")
    except config.Error:
        return None
    if (state, rule) != ("asking", "asking.queued") or not keys.startswith("enter"):
        return None
    above, _, keys = ("\n" + watch.strip_sgr(pane)).rpartition("\n  enter")
    rows = "\n".join(row.rstrip() for row in above.split("\n"))
    card = re.split(r"(?m)^(?=\S)", rows)[-1] + "\n"
    head, alone = ABOVE.match(card), "question" not in keys
    place, card = (int(head[1] or alone), int(head[2] or alone)), card[head.end():].rstrip("\n")
    first = " ".join(card.partition("\n")[0].split())
    title, _, answer = card.rpartition("\n")
    # faint, and as much of it as the window is wide
    if "  Type your answer".startswith(answer) and f"\x1b[2m{answer.strip()}" in pane:
        return place, first, lambda question: _reads(title, question) == _said(question)
    choices = list(re.finditer(r"(?m)^(?:    |  › )(\d+)\.(?: |$)", card))
    if not any("›" in choice[0] for choice in choices):
        rows = card.split("\n")
        return place, first, lambda question: next((n for n in range(len(rows), 0, -1) if _reads(
            "\n".join(rows[:n]), question) == _said(question)), 0)
    last = int(choices[-1][1])
    cut = re.search(r"option(?:…| \d+/)", keys)     # a list longer than the window, which shows some rows of it

    def asks(question):
        title, listed, offered = question.rpartition(" Options: 1. ")
        # after those it offers comes Codex's own choice, with what they typed there
        own = int((re.findall(r" · (\d+)\. ", offered) or [1])[-1]) + 1
        title, offered = _said(title), _said("1. " + offered)
        said = _reads(card[:choices[-1].start()] if last == own else card, question) or ""
        rest = said[len(title):]
        return bool(listed) and said.startswith(title) and bool(
            last == own and rest == offered or cut and (offered.endswith(rest) if last == own else rest in offered))
    return place, first, asks


def _blue(line):
    return " ".join(m.group(1).split()) or None if (m := BLUE.fullmatch(line)) else None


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
    with contextlib.suppress(TypeError, ValueError, RecursionError):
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
        # those taken back are drawn still, ahead of those asked since: a skip of one puts it away
        old = watch.taken_back(name, blocking=False).get("cards", [])
        if not kept and not old:
            return None
        kept_ids = {q["id"] for q in [*kept, *(state.get("taken_back") or {}).get("cards", ())]}
        launch = record["codex_launch"]
        def save(qid):
            with contextlib.suppress(OSError, ValueError, TypeError, RecursionError):
                with codex._locked_receipt(receipt_path, blocking=False) as data:
                    if data is not None and data.get("launch") == launch:
                        seen = [x for x in data.get(KEY) if isinstance(x, str) and x in kept_ids] if isinstance(data.get(KEY), list) else []
                        data[KEY] = list(dict.fromkeys([*seen, qid]))
        done = skipped(record, unasked, blocking=False)
        drawn = [q for q in kept if q["id"] not in done]
        # A side chat queues cards of its own: beside one no skip is read, and its question stands meanwhile.
        if watch.side_chat("codex", (pane := capture()) or ""):
            return None
        (at, of), first, asks = _card(pane) or ((0, 0), None, None)
        if asks and of:
            back = max(old, key=lambda q: asks(q["text"]), default=None)
            if back and of - at >= len(drawn) and asks(back["text"]):
                return functools.partial(save, back["id"])
            fits = [asks(q["text"]) for q in kept]
            # the most rows, as the title of one can begin with the whole of another
            same = [q for q, fit in zip(kept, fits) if fit and fit == max(fits)]
            found = [q for q in same if q in drawn]
            # two of one call that read alike are `_numbered_pair`'s
            if len(found) == 1 and [_call_key(q["id"]) for q in same].count(_call_key(found[0]["id"])) == 1:
                # One the seat keeps no more, as it took it back, may be drawn still.  So where
                # as many cards are drawn, or more, the place of this one, counted from the last, has to fit too.
                sure = of < len(drawn) or found == drawn[::-1][of - at:][:1]
                return functools.partial(save, found[0]["id"]) if sure else None
        title, clipped, detail = _visible_title(pane)
        # the row above its choices is the title only where the title is one row
        if not title or asks and title != first:
            return None
        matched = [q for q in kept if _matches_title(q["text"], title)]
        matches = {q["id"] for q in matched}
        if len(matches) > 1 and clipped and detail:
            matches = _match_option(matched, title, detail)
        fallback = len(matches) > 1 and not clipped
        back = [q for q in old if _matches_title(q["text"], title)]
        if back and not fallback:       # no place here tells it from one asked since that reads the same
            near = [q for q in matched if q in drawn]
            sure = _match_option([*near, *back], title, detail) if clipped and detail else set()
            sure = sure or (set() if near else {back[0]["id"]})
            if sure & {q["id"] for q in back}:
                return functools.partial(save, *sure)
            if sure != matches:
                return None
        qid = _numbered_pair(unasked, all_kept, kept, title, detail, state, record) if fallback else (matches.pop() if len(matches) == 1 else None)
        if not qid:
            return None
        allowed = {x for key in ("queued_questions", "clipped_questions", "queued_group")
                   for ids in (state.get(key).get("question_ids") if isinstance(state.get(key), dict) else state.get(key),)
                   if isinstance(ids, list) for x in ids if isinstance(x, str) and x}
        if not fallback and qid not in allowed:
            if not clipped:
                return None
            calls = {key for x in skipped(record, unasked, blocking=False) if (key := _call_key(x))}
            if _call_key(qid) not in calls and qid not in _active_origins(name):
                return None
        return functools.partial(save, qid)
    return observe
