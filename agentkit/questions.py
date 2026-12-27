"""Whether a recorded question has reached the assistant's visible message.

This hides the difference between questions kept during a turn and notices already standing.
The question records remain notify/watch's; delivery compares their words, never guesses an
intent from prose or counts a tool result as the assistant speaking.
"""

import re
from contextlib import suppress


def asked(name, typed=0):
    """Each question that seat asks its owner, by when it last asked it, less each said before a
    message they `typed` or before what a reopened seat asks in its place (`notify.again`)."""
    from . import notify, watch
    # Before the notice: a question goes from the seat's record to it, so one is seen in either.
    kept = unskipped(name, watch.questions_kept(watch.seat_read(name).get("unasked")))
    notice, before = notify.last(name), max(typed, notify.again(kept))
    dated = notice.get("asked_at") or {} if watch.owner_question(notice) else None
    standing = {} if dated is None else {
        q: dated.get(notify.question_key(q), notice.get("time"))
        for q in notify.questions(notice) if notify.said(notice, q) >= before}
    return standing | {q["text"]: q.get("at", before) for q in kept if q.get("at", before) >= before}


def pending(name, typed=0):
    """What that seat asks its owner (`asked`)."""
    return list(asked(name, typed))


def own(items):
    """Those of `items` the seat itself asks: how a stuck seat goes on (`turn_end.STUCK`) is ak's
    question."""
    from . import turn_end
    return [q for q in items if not q.startswith(turn_end.STUCK)]


def stuck(name):
    """Whether ak asks that seat's owner how it goes on: a move to another model answers it."""
    items = pending(name)
    return own(items) != items


def unstuck(name):
    """That seat goes on: ak no longer asks how, and every other question stands."""
    from . import notify, turn_end
    notify.clear(name, prefix=turn_end.STUCK)


def dismissed(name, kept):
    """The native ids of `kept` (`watch.questions_kept`) the seat's launch has recorded
    skipped: the owner dismissed those."""
    if not kept:
        return set()
    from . import config, look, watch
    from .harness import _plugins
    with look.aside():      # the launch on the disk now, never a pass's earlier read of the record
        record = config.session_record(name)
    unasked = watch._kept(kept)
    return {qid for plugin in _plugins("skipped") for qid in plugin.skipped(record, unasked)}


def unskipped(name, kept, skipped=None):
    """Those of `kept` the owner has not dismissed: `skipped`, or as the launch says now."""
    skipped = dismissed(name, kept) if skipped is None else skipped
    return [q for q in kept if not (isinstance(q.get("id"), str) and q["id"] in skipped)]


def moved(name, skipped, kept):
    """A move restarted that seat, and the caller holds its notice lock: what its owner has yet
    to answer stays, standing or kept back for a turn's end, but those `skipped`, `dismissed` as
    read before the launch that recorded it was replaced.  Unless its conversation goes on
    (`kept`), the watcher's own alert goes."""
    from . import config, notify, watch
    if not kept:
        notice = notify.last(name)
        if notice and not watch.owner_question(notice):
            notify.clear(name, notice=notice["text"])
    with suppress(OSError, config.Error), watch.seat_lock(name):
        data = watch.seat_read(name)
        unasked = watch.questions_kept(data.get("unasked"))
        left = unskipped(name, unasked, skipped)
        if left != unasked:
            watch._seat_put(name, data, {"unasked": watch._kept(left)})


def words(text):
    # The model may draw the same choices as a Markdown list instead of the recorded inline
    # list. Neither its numbering nor the generated "Options:" label is question content.
    text = re.sub(r"\bOptions:\s*", "\n", (text or "").replace("·", "\n"))
    text = re.sub(r"(?m)^\s*(?:[-*+]\s+|\d+[.)]\s+)", "", text)
    return " ".join(text.translate(str.maketrans("", "", "*`")).split())


def listed(text):
    """`text` with each Markdown list written as the recorded inline list, `a, b.`: a choice's
    own punctuation stays its words, as `notify.replied` reads them."""
    lines, items = [], []
    for line in (text or "").splitlines():
        item = re.match(r"\s*(?:[-*+]|\d+[.)])\s+(.*\S)", line)
        if item or not line.strip():
            items += [item[1]] if item else []
            continue
        lines += [", ".join(items) + "."] * bool(items) + [line]
        items = []
    return "\n".join(lines + [", ".join(items) + "."] * bool(items))


def left(name):
    """The lines that ask that seat for what a message of its owner's may leave open
    (`notify.ask_again`), but one on its way into its composer."""
    from . import watch
    return [line for line in watch.seat_read(name).get("owed_lines") or ()
            if line.get("again") and "typed" not in line]


def reminder(name, message, owed=None):
    """What goes back with a stop: those lines, and each question `message` leaves out."""
    return "\n\n".join(filter(None, (*(line["line"] for line in left(name)),
                                     unwritten(message, pending(name) if owed is None else owed))))


def unwritten(message, items):
    said = words(message), words(listed(message))
    missing = [question for question in items
               if not any(words(question) in shown for shown in said)]
    if not missing:
        return ""
    return ("Write these unanswered questions and their choices in your closing assistant "
            "message, in the chat. The owner must see them there before you stop. "
            "They are already recorded; do not register them again. One no longer needed: "
            "ak notify settled.\n\n" + "\n\n".join(missing))


def unseen(name, harness, found):
    """`unwritten` for a seat with no blocking Stop, its closing message the newest in its
    conversation (`said`) and only if the model's; an unreadable one proves no delivery.  After
    a turn the owner interrupted (`found`), or for a seat owning no conversation, nothing:
    it rests, as nothing would ever prove it seen."""
    from . import notify, watch
    if not watch.stop_enforced(harness) or found.get("interrupted") or not pending(name):
        return ""
    seat, said = notify.conversation_of(name), []
    if not seat or not seat[3]:
        return ""
    with suppress(OSError, ValueError):
        said = seat[0].said(*seat[1:])
    last = said[-1] if said else {}
    return unwritten(last["text"] if last.get("who") == "model" else "",
                     pending(name, notify.reply_at(name, 0, seat) or 0))
