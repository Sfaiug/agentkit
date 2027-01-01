"""`config · settings`: ak's limits and safety pause as sentences whose cells are the settings, over
the rows of the lit one.  The owner, 25 Dec 2026, of the safety pause: "I don't want an extra button
for this"."""

import copy
import math

from . import config, menu, terminal

PAUSE = "continue_safety_pause"
ORDER = ("executor_lines", "orchestrator_lines", "review_rounds", "extra_rounds",
         "rescope_findings", PAUSE)
CHOICES = {True: "goes on by itself", False: "waits for me"}
ROWS = {"executor_lines": "tasks of {} lines", "orchestrator_lines": "changes of {} lines",
        "review_rounds": "{} review", "extra_rounds": "{} more", "rescope_findings": "{} finding"}
_rank = lambda value: math.inf if value == "no limit" else value


def value(cfg):
    """`Settings`' value on `c`, the two limits a task meets first: `300 lines a task, 3 reviews`."""
    held = config.host_policy(cfg)
    lines, reviews = held["executor_lines"], held["review_rounds"]
    return (f"{'no line limit' if lines == 'no limit' else config.whole(lines) + ' lines a task'}"
            f", {config.whole(reviews)} review{'s' * (reviews != 1)}")


def _label(key, value):
    """The name of `value`'s row under `key`'s sentence."""
    if value == "no limit" or not value and key != "review_rounds":
        return {"extra_rounds": "none more", "rescope_findings": "never"}.get(key, value or "off")
    return ROWS[key].format(config.whole(value)) + "s" * (
        value != 1 and key in ("review_rounds", "rescope_findings"))


def _rows(key, held):
    """(value, name) of each row of `key`: the step in force, the twenty under it and two over it;
    the value in force at its place where it is none (typed by hand, off, no limit)."""
    if key == PAUSE:
        return list(CHOICES.items())
    step, now = {"executor_lines": 50, "orchestrator_lines": 10}.get(key, 1), held[key]
    first = step * (key != "extra_rounds")
    # config.toml has no top, nor have these: the owner, 22 Nov 2026: "Let the page count on."
    top = max(first, 20 * step if now == "no limit" else -(-now // step) * step)
    return [(value, _label(key, value)) for value in sorted(
        {*range(max(first, top - 20 * step), top + 2 * step + 1, step), now}, key=_rank)]


def _sentences(held):
    """The sentences over the settings `held`: words, and (setting, its cell's text)."""
    cell = lambda key, text=None: (key, text or config.whole(held[key]))
    most = lambda key, words: ([cell(key, words)] if held[key] == "no limit" else
                               ["at most", cell(key)])
    return (["A builder adds", *most("executor_lines", "any number of"),
             "lines in one task, an orchestrator",
             *most("orchestrator_lines", "any number of lines"), "itself."],
            ["A task gets", cell("review_rounds"), "review" + "s" * (held["review_rounds"] != 1)
             + ", and", cell("extra_rounds"), "more when only one or two findings are left."],
            ["It is stopped and split when a review finds", cell("rescope_findings"), "or more."]
            if held["rescope_findings"] else
            ["It is", cell("rescope_findings", "never"), "stopped and split for its findings."],
            ["After a safety pause a session", cell(PAUSE, CHOICES[held[PAUSE]])])


def _said(held, lit, width):
    """The sentences' lines, wrapped at words, a blank line before each, and places; `lit`'s lit."""
    lines, places = [], {}
    for sentence in _sentences(held):
        lines += ["", "  "]
        for text, key in [word[::-1] if type(word) is tuple else (word, None) for part in sentence
                          for word in ([part] if type(part) is tuple else part.split())]:
            text = terminal.cut(text, width - 4)        # a number typed longer than a line
            face = (f"[{text}]" if key == lit and not terminal.colour_depth() else f" {text} "
                    ) if key else text
            if lines[-1].strip() and terminal.cells(lines[-1]) + 1 + terminal.cells(face) > width:
                lines.append("  ")
            first = terminal.cells(lines[-1]) + 1 + bool(lines[-1].strip())
            lines[-1] += " " * bool(lines[-1].strip()) + (terminal.bright(
                face if key == lit else terminal.styled(face, "accent")) if key else face)
            if key:
                places.setdefault(len(lines) - 1, (None, []))[1].append(
                    (first, first + terminal.cells(face) - 1, None, ("row", key)))
                if key == lit:
                    lines[-1] = terminal.selected(lines[-1], first, first + len(face) - 1)
    return lines, places


@terminal.clicks_its_own
def show(cfg):
    """`config · settings` until Esc: the sentences (`_said`), a rule and the rows (`_rows`) of the
    setting a key or a press last went to.  Enter, Space, a click or ↓ off the last sentence lights
    the row in force; Enter and Space save a lit row at once, a click the row it is on, which
    blinks; Esc and ↑ go back to the setting's sentence."""
    terminal.keep_lit()       # one is always lit: the pointer off them all keeps it so
    here, top, note, flash, clock = ("row", ORDER[0]), 0, "", None, menu.motion.Clock(page=True)
    key = here[1]
    while True:
        cfg = menu._reread(cfg)
        held = {**config.host_policy(cfg), PAUSE: cfg.get(PAUSE) is True}     # mistyped is off
        width = terminal.layout_width()
        rows = _rows(key, held)
        if len(here) == 3 and here[2] not in dict(rows):        # gone under a reread
            here = ("row", key, held[key])
        body, places = _said(held, here[1] if len(here) == 2 else None, width)
        body += ["", terminal.styled(terminal.share_parts(0, width)[1], "border")]
        for value, name in rows:
            places[len(body)] = (row := ("row", key, value)), []
            mark = terminal.styled(("●○", "*.")[not terminal.utf8()][value != held[key]],
                                   "accent" if value == held[key] else "dim")
            line = f"  {mark} {terminal.cut(name, width - 4)}"
            body.append(terminal.highlight(line) if here == row else line)
        body += [""] * (max(len(_rows(one, held)) for one in ORDER) - len(rows))
        was = here
        act, here, _, top = menu.matrix_key(
            "config · settings", body, places,
            [*(("row", one) for one in ORDER), *(("row", key, value) for value, _ in rows)],
            here, top, note, terminal.keys("esc back", space="choose", enter=None),
            timeout=menu.STIR, clock=clock, flash=flash)
        flash = None
        if act is None:       # the pointer on its way to a row passes other sentences: it brings
            here = was if len(was) > len(here) else here    # no table, and leaves a lit row lit
            continue
        note, press = "", act in ("space", "enter")
        if press and menu._stale(cfg):
            raise menu.Changed
        if act == "back" and len(was) == 2:
            return
        if act == "back" or not press and len(was) > len(here):       # ↑ off the first row
            here = ("row", key)
        elif press and len(here) == 2 or not press and len(here) > len(was):    # ↓ onto the rows
            key = (here if press else was)[1]       # those of the setting lit, by the pointer too
            here = ("row", key, held[key])
        elif press and (here[2] != held[key]        # or a mistyped one, read as the row it is on
                        or type(here[2]) is not type(cfg.get(key, here[2]))):
            before = copy.deepcopy(cfg)
            cfg[key] = here[2]
            note = menu._saved(cfg, cfg, before)
            flash = None if note else (here,)
        elif here != was:
            key = here[1]
