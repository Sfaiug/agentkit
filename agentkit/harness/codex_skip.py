"""Record the question the owner skips with Ctrl+] in an open Codex card on the launch receipt.

Codex writes no reply and calls no hook on a skip, so the pane is read before that key reaches it.
The card stands between the queue's header and its own keys and counts the questions still open
("1 of 2", none for a lone one); where that is not the seat's own count, the words shown tell.
"""
import contextlib, os, re
from pathlib import Path
from .. import config, watch
from . import codex

KEY = "skipped_questions"
COUNT = re.compile(r"(?m)^  (\d+) of (\d+)(?: · \d+s)? *$")


def _said(text):
    """Its letters and digits alone: a card wraps, draws Markdown and lists choices without the label."""
    return re.sub(r"Options:|\W|_", "", text)


def _asked(pane, left):
    """The id of the one of `left`, the questions still open in their order, whose card is open on
    `pane`; None where that is not certain."""
    text = re.split(r"Queued\s+follow-\s*up\s+inputs", watch.strip_sgr(pane or ""))[-1]
    state, rule, keys = watch.screen_state("codex", pane or "")
    if (state, rule) == ("asking", "asking.queued") and keys.startswith("enter"):
        text = text.rpartition("\n  enter")[0]
    elif len(rows := text.splitlines()) != 4 or not re.match(r"  › \d+\. ", rows[2]):
        return None     # no open card; one in four rows has no room for its keys
    card, (nth, count) = _said(text), map(int, (COUNT.findall(text) or [(1, 1)])[-1])

    def reach(question):
        words, title = _said(question["text"]), _said(question["text"].partition(" Options: 1. ")[0])
        return max((card.rfind(words[:n]) + n for n in range(len(title) or 1, len(words) + 1) if words[:n] in card), default=0)
    far = sorted([(0, ""), (0, ""), *((reach(q), q["id"]) for q in (left[nth - 1:nth] if count == len(left) else left))])
    return far[-1][1] if far[-1][0] > far[-2][0] else None


def skipped(record, unasked, *, blocking=True):
    """Native question ids recorded skipped on this launch that still stand in `unasked`."""
    kept = {q["id"] for q in watch.questions_kept(unasked) if isinstance(q.get("id"), str) and q["id"]} if isinstance(record, dict) else set()
    raw = codex.read(record, blocking=blocking).get(KEY) if kept else None
    return list(dict.fromkeys(qid for qid in raw if isinstance(qid, str) and qid in kept)) if isinstance(raw, list) else []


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
            kept = [q for q in watch.questions_kept(watch.seat_read(name).get("unasked")) if isinstance(q.get("id"), str) and q["id"]]
            gone = skipped(record, {"questions": kept}, blocking=False)
            qid = _asked(capture(), [q for q in kept if q["id"] not in gone]) if kept else None
        except (OSError, config.Error):
            return None
        if not qid:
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
