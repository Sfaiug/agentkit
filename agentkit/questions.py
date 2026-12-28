"""Whether a recorded question has reached the assistant's visible message.

This hides the difference between questions kept during a turn and notices already standing.
The question records remain notify/watch's; delivery compares their words, never guesses an
intent from prose or counts a tool result as the assistant speaking.
"""

import re
from contextlib import suppress


def pending(name, typed=0, dialogs=None):
    """What that seat asks its owner, less each question said before a message they `typed`.  Of those
    kept for its turn's end, each answer their `dialogs` show takes one: asked before it, in the same
    words, and no queued card's (`id`), which only a reply to that card answers."""
    from . import notify, watch
    notice = notify.last(name)
    standing = notify.questions(notice) if watch.owner_question(notice) else []
    kept = [q for q in unskipped(name, watch.questions_kept(watch.seat_read(name).get("unasked")))
            if q.get("at", typed) >= typed]
    for when, said in dialogs(name) if dialogs and kept else ():
        if answered := next((q for q in kept if q["text"] == said and not q.get("id")
                             and q.get("at", when) < when), None):
            kept.remove(answered)
    return list(dict.fromkeys([*(q for q in standing if notify.said(notice, q) >= typed),
                               *(q["text"] for q in kept)]))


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


def reminder(name, message, owed=None):
    items = pending(name) if owed is None else owed
    if not items:
        return ""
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
    """`reminder` for a seat with no blocking Stop, its closing message the newest in its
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
    return reminder(name, last["text"] if last.get("who") == "model" else "",
                    owed=pending(name, notify.reply_at(name, 0, seat) or 0))
