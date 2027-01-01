"""A seat's status bar: what each of its two lines says, and how tmux draws them.

The bar is the seat's row on the `ak` screen, and under it its tasks'
squares, which the `ak` screen leaves to it (`menu.detail`).  Line one is
its state as a chip -- its glyph and word on its colour in the text that reads on it, bold for
`! needs you` (`chip`) -- then the seat's name in bold, no model's (the owner,
25 Dec 2026: "that's a pop-up"), then its progress line, as its menu row draws it, as wide as `BARS`
lets it be.  Its right end, while another seat on ak's own server needs you, says so in its yellow,
`! 2 others need you`, a click away from the first of them; where it does not fit beside
the left part the line narrows, then it folds to `! 2 need you`, and only then is the left part
cut.  Line two is each task in flight as its squares, then what
the seat needs you for where its chat cannot say it: an expired login, a parked run,
a failed move (`whys`); its question is the chat's last message or card.  Spare cells explain
what each task is doing or waiting for and for how long.  At its right end stand
its buttons, a click away (`seat_options.on_bar`): the options the main screen has at this seat's
name, `↑`, `↓` and `menu`, all of them on a client as wide as that screen gets, else as many whole
ones from the right as fit; the owner, 25 Dec 2026: "we replace the control B menu, etc, with
buttons".  Its `stop`, and `Ctrl-b x`, ask there whether
to stop the seat, on the client that pressed it alone, while tmux holds that client in `ASKING`
(`bindings`), so the question costs no process while it stands.  The seat is where the owner
reads and types, so the bar moves at one moment alone, and only line one's right end: when a
seat's word turns `needs you`, every other bar's on ak's server is lit twice, as that word's cell
pulses on the `ak` screen (`retell`; the owner, 24 Nov 2026).

The bar sets a background on its state's chip alone, never tmux's green: the rest of it stands on
the terminal's own, as the pane where the harness draws does, and its plain text is in the
terminal's own colour (the owner, 24 Nov 2026).  What says something by its colour is in the
theme a menu kept last as it is drawn (`layout`, terminal.kept), so each write after a menu kept
another draws it in that one.

The text is data: each write puts it in the session's own options (`@ak_top` at each bar
width, `@ak_need` and `@ak_fold` and each lit, `@ak_why` and its folded versions, the buttons,
the question), and
fixed formats draw them, so nothing a reason says is ever read as a format and each client
picks what fits its own width.  Only ak's own tmux server is written to.

What a bar shows is named on the bar: each write sets a digest of what it told (`TOLD`, and
`TOLD_END` for the right end, which `retell` tells apart), and one that would tell the same is
left out (`_tell`).

Who else needs you is drawn in a `range=right`, which nothing else on a bar draws and no key of
tmux's own is bound to, and the one key ak binds there is a click (CLICK): `@ak_hit` is the
seat it leads to while the pointer is on it, and the click switches that client there.  Each
button is a `range=user` of its word, and a click there does what it says
(`bindings`).  The wheel and every other click over them do what they do anywhere else on the bar,
which is nothing.
"""

from contextlib import contextmanager, suppress
import fcntl
import hashlib
import itertools
import os
import re
import time

from . import config, gitcall, look, motion, orch, record, seat_options, seat_switch, terminal, update

HINT = "Ctrl-b m  menu"            # line two's right end where no click tells its word (`_TELLS`)
TOP, WHY, KEY = "@ak_top", "@ak_why", "@ak_key"   # line one, line two, and that key
LEFT = "@ak_left"   # the format that picks line two's left part (`_left`), whose width it reads
NEED, FOLD = "@ak_need", "@ak_fold"   # line one's right end: how many other seats need you,
                                      # and the same short, where it would cut this seat's name
LIT = {NEED: "@ak_need_lit", FOLD: "@ak_fold_lit"}   # ... each lit, while NEWS names another
NEWS = "@ak_news"   # the server's: the name of a seat turning `needs you`, while it lights the rest
OPTIONS = "@ak_buttons"   # line two's right end: its buttons
# Line two while `stop` asks, and shorter, and its answers (`asks`).
*ASKS, ANSWERS = "@ak_asks", "@ak_asks1", "@ak_asks2", "@ak_answers"
ASKING = KEEP, STOP = "ak-keep", "ak-stop"   # a client's key table while it asks, by the answer lit
HIT = "@ak_hit"   # the session id who needs you leads to while the pointer is on it, or nothing
TOLD, TOLD_END = "@ak_told", "@ak_told_end"   # a digest of its own options, of its right end
_TASK_STAMP = re.compile(r"([0-9a-f]{16})\.[0-9a-f]{16}")
_TELLS = "#{>=:#{version},3.4}"     # a tmux that tells which word of the bar a click is on
_MENU, *_LONGER = seat_options.runs()
# An older tmux would cut the key from the left, making `Ctrl-b m` read as just `m`.
_KEY_CELLS = terminal.cells(HINT) + 1     # the blank at the edge
_KEY_FITS = "#{e|<=:" + str(_KEY_CELLS) + ",#{client_width}}"
_WIDE = "#{e|>=:#{client_width},120}"     # a client as wide as the main screen gets (layout_width)
AT = "#{e|-:#{client_width},#{mouse_x}}"    # where the pointer is, in cells from the right edge
CLICK = ("bind-key", "-n", "MouseDown1StatusRight", "if-shell", "-F", "#{E:" + HIT + "}",
         # a target is not a format, and the command run-shell -C runs is
         "run-shell -C \"switch-client -t '#{E:" + HIT + "}'\"")
_ON = "#{mouse_status_range}"      # the word of the bar a click is on
CELLS = 36                         # a working seat's progress line and its count
BARS = (CELLS, 2 * CELLS // 3, CELLS // 3)   # ... and narrower, where line one is short of room
TOPS = (TOP, *(f"{TOP}{n}" for n in range(1, len(BARS))))   # line one's left part at each
CUT = f"{TOP}_cut"                 # ... and the last again, its state as its word is, to save the name
WORD = 2 + max(map(len, terminal.STATES))   # the cells of every state in `TOPS`, so that none moves
                                            # what is beside it
# Line two: all explanations, then two or one favouring waits, then the shortest wait or label.
# Without explanations, every task's squares
# with the seat's reason and alone, again cut to six, then to one (`whys`).
DETAILS = ("@ak_why_all", "@ak_why_two", "@ak_why_one", "@ak_why_short_wait", "@ak_why_short")
# Keep the names an older session already has when the new layout arrives before its text.
COMPACT = (WHY, *(f"{WHY}{n}" for n in range(1, 6)))
WHYS = (*DETAILS, *COMPACT)
SENTENCE = "@ak_sentence"   # +write_id:length:text identifies a write and rejects truncation
_SENTENCE = re.compile(r"\+([0-9a-f]{16}):(\d+):(.*)", re.DOTALL)


def _cut(option, room, prefix="0", otherwise=""):
    """`option` cut to `room` cells plus the `…` tmux adds past them, or `otherwise` if no cell
    fits beyond the first `prefix` cells.  tmux reads a limit of 0 as no limit and a negative one
    as the line's tail, and one forced would push into what is beside it.  Only a
    text that does not fit goes through it: tmux marks one that fills its room to the cell cut
    too, as it drops the styles after its last cell -- the chip's end among them, so the cut
    ends them itself, or the chip's colour would stand under what follows it."""
    return ("#{?#{e|>:" + room + "," + prefix + "},#{=/" + room + "/…:" + option
            + "}#[default]," + otherwise + "}")


def _end(option):
    """That right end, lit while `NEWS` is set and names a session other than the bar's own, as
    tmux reads `#S` each time it draws the bar.  Set is told by a comparison, as
    tmux reads a seat named `0` as false."""
    news = "#{" + NEWS + "}"
    # The short form of session_name at both widths leaves room for the task digest.
    return ("#{?#{&&:#{!=:" + news + ",},#{!=:" + news + ",#S}},"
            "#{" + LIT[option] + "},#{" + option + "}}")


def _ask():
    """What `stop` and `Ctrl-b x` do: they hold the client in ASKING (`bindings`), whose line two
    asks (`_question`): tmux draws the bar again after every key it runs.  A seat whose buttons
    offer no `stop`, or whose bar is older than the question, goes to the menu, which closes a done
    one at once and asks of any other.  The owner, 25 Dec 2026: "if the session is already done,
    then it closes instantly and if it's not then then it asks the user"."""
    asks = f"#{{&&:#{{{ASKS[0]}}},#{{m:*|stop]*,#{{{OPTIONS}}}}}}}"
    word = "#{?#{m:*|close]*,#{" + OPTIONS + "}},close,stop}"
    return (f"if-shell -F '{asks}' {{ switch-client -T {KEEP} }} "
            f"{{ {orch.menu_key(word)} }}")


def bindings():
    """What a click on the seat's own words on its bar does, `Ctrl-b x`, and the keys of a client
    that is asked, for `orch.server_conf`: too long for every bar's write, as CLICK is not.

    On a word that is a mark, a job turns it (`press`); on an arrow, what its key does
    (`seat_switch.steps`); on `stop`, what `Ctrl-b x` does (`_ask`); on `models`, a job opens them
    over the seat, told what its client draws, as tmux tells a job none of it (`menu.box`);
    on any other of them, what Ctrl-b m does, which hears the word (`orch.left_seat`).  Elsewhere
    it goes to the window clicked, tmux's own way in a session no seat is in, where `Ctrl-b x`
    stays tmux's own too.  The owner, 25 Dec 2026: "do it in both ways like inside of the session,
    be able to press the buttons".

    Asked, Enter and Space press the answer lit, `keep going` until ← goes to `stop it`.  That and
    a click on it go to the menu told it was answered, `close`, and it
    stops the seat as its own `stop` does; any other key or click, typed into nothing, takes the
    question away.  The click's own release keeps it, and so does the pointer's way to an answer:
    tmux gives moves no name to bind, so `Any` keeps events with a `mouse_pane`, even on a border
    where `mouse_x` is empty. The clicks that end the question are named."""
    does = "switch-client -t ="
    box = ("box #{q:session_name} #{client_tty} #{client_pid} #{client_width} #{client_height} "
           "#{client_utf8} #{m:*RGB*,#{client_termfeatures}}")
    for words, command in {seat_options.SCREENS: orch.menu_key(), "stop": _ask(),
                           "models": orch.job(box), **seat_switch.steps(),
                           seat_options.MARKS: orch.job("press #{q:session_name} " + _ON)}.items():
        does = f"if-shell -F '#{{m/r:^({words})$,{_ON}}}' {{ {command} }} {{ {does} }}"
    stop, ends = orch.menu_key("close"), "refresh-client -S"
    # A seat opened by hand has a bar too, without the launch mark (orch.seated).
    seat = f"#{{||:#{{{orch.MARK}}},#{{{OPTIONS}}}}}"
    keys = {"-n MouseDown1Status": does,
            "x": f"if-shell -F '{seat}' {{ {_ask()} }} "
                 '{ confirm-before -p "kill-pane #P? (y/n)" kill-pane }',
            **{f"-T {lit} {key}": does for lit, enter in ((KEEP, ends), (STOP, stop)) for key, does in {
                "Any": f"if-shell -F '#{{mouse_pane}}' {{ switch-client -T {lit} }} {{ {ends} }}",
                **{f"MouseDown1{on}": ends for on in ("Border", "Pane", "StatusDefault", "StatusRight")},
                "MouseDown1Status": f"if-shell -F '#{{==:{_ON},close}}' {{ {stop} }} {{ {ends} }}",
                **{arrow: f"switch-client -T {to}" for arrow, to in (
                    ("Left", STOP), ("Right", KEEP), ("Up", lit), ("Down", lit))},
                # `Any` covers `y`, but a server from before still has it bound to stop
                "Enter": enter, "Space": enter, "y": ends}.items()}}
    return "".join(f"bind-key {key} {{ {does} }}\n" for key, does in keys.items())


def _line_one():
    """The widest progress line beside who else needs you that fits the client, drawn whole,
    then beside its short count; else the narrowest cut a space short of that.  Where that would
    cut the name too, `CUT` is drawn, so a phone keeps as much of the name as it can: told by the
    name's own cells, which no state changes."""
    def room(right):
        return "#{e|-:#{client_width},#{e|+:#{w:" + right + "},2}}"

    def fits(left, right):
        return "#{e|<=:#{w:" + left + "}," + room(right) + "}"

    def beside(right, left):
        for top in reversed(TOPS):
            left = "#{?" + fits(top, right) + ",#{" + top + "}," + left + "}"
        return "#[align=left]" + left + " #[align=right]" + _end(right)

    # 6: the blanks `lines` and `chip` put before the name, around the state
    named = "#{e|<=:#{e|+:#{w:session_name}," + str(WORD + 6) + "}," + room(FOLD) + "}"
    short = "#{?" + fits(CUT, FOLD) + ",#{" + CUT + "}," + _cut(CUT, room(FOLD)) + "}"
    cut = "#{?" + named + "," + _cut(TOPS[-1], room(FOLD)) + "," + short + "}"
    return "#{?" + fits(TOPS[-1], NEED) + "," + beside(NEED, "") + "," + beside(FOLD, cut) + "}"


def _left():
    """Line two's left part, up to the buttons where the client is `_WIDE`, so nothing it says moves
    one, else up to `menu`, or the key in its place, so that stays whole on every client, a
    phone's included: the most squares that fit, then the reason -- whole where it fits,
    else cut where the three cells after the squares and one of its own fit, so its `…` never
    reads as a cut square, else not drawn; the fewest squares cut where not even they fit."""
    def beside(buttons, cut=0):
        # Count the ellipsis here, saving another subtraction at each width in the tmux message.
        every, stand, key = (str(cells + cut) for cells in (_LONGER[-1], buttons, _KEY_CELLS + 1))
        if stand != every:
            stand = "#{?" + _WIDE + "," + every + "," + stand + "}"
        return "#{e|-:#{client_width},#{?" + _TELLS + "," + stand + "," + key + "}}"

    room = beside(_MENU)
    short = beside(_MENU, cut=1)

    def whole(option, otherwise, space=room):
        return "#{?#{e|<=:#{w:" + option + "}," + space + "},#{" + option + "}," + otherwise + "}"

    found = _cut(COMPACT[-1], short)
    for reasoned, alone in reversed(list(zip(COMPACT[::2], COMPACT[1::2]))):
        prefix = "#{e|+:#{w:" + alone + "},3}"
        found = whole(reasoned, _cut(reasoned, short, prefix, whole(alone, found)))
    # Reserve every button (or the key). Until the write finishes (`_own`), a long
    # explanation may still be arriving in pieces, so none fits.
    spare = "#{?" + TOLD + "," + beside(_LONGER[-1], cut=2) + ",-1}"
    for option in reversed(DETAILS):
        found = whole(option, found, spare)
    return found


def _line_two():
    """The left part, then the longest run of whole buttons that fits beside it; on a client its
    `stop` asks, the question (`_question`)."""
    left = "#{e|-:#{client_width},#{w;E:" + LEFT + "}}"
    cells = str(_MENU)
    for run in map(str, _LONGER):
        cells = "#{?#{e|<=:" + run + "," + left + "}," + run + "," + cells + "}"
    buttons = ("#{?client_utf8,#{" + OPTIONS + "},#{" + seat_options.ARROWS + ":" + OPTIONS + "}}")
    key = "#{?" + _KEY_FITS + ",#{" + KEY + "},#{=-" + str(_MENU) + ":" + KEY + "}}"
    asked = "#{&&:#{m/r:" + "|".join(ASKING) + ",#{client_key_table}},#{" + ASKS[0] + "}}"
    return ("#{?" + asked + "," + _question() + ",#[align=left]#{E:" + LEFT + "}#[align=right]"
            "#{?" + _TELLS + ",#{=-" + cells + ":" + buttons + "}," + key + "}}")


def _question():
    """The longest of `ASKS` that fits the client beside `ANSWERS`, else the last cut, and those."""
    room = "#{e|-:#{client_width},#{w;E:" + ANSWERS + "}}"
    found = _cut(ASKS[-1], "#{e|-:" + room + ",1}")     # 1: its `…`
    for ask in reversed(ASKS):
        found = "#{?#{e|<=:#{w:" + ask + "}," + room + "},#{" + ask + "}," + found + "}"
    return found + "#{E:" + ANSWERS + "}"


# Each line as tmux draws it from those options, cut with one `…` where it would run off the
# client drawing it (`_line_one`, `_left`).  tmux cuts by cells and steps over the styles.
# An option is drawn as it is and never expanded again, so its doubled `#` is one escape: a
# second pass would halve `##` again and draw `## heading` as `# heading`.
FORMATS = (_line_one(), _line_two())


def layout():
    """What every write sets beside the text, so a seat dressed before this layout came has it
    too: its two lines among them, the bar, its message line and its command prompt on the
    terminal's own colours (its session's), and tmux's selection and position while scrolling
    back on the theme's (its window's).  tmux resizes a pane only when the height changes, so a
    seat's pane changes size once -- when it is dressed, or a seat dressed with one line at its
    first write since -- and never later."""
    return (("set-titles", "on"), ("status", "2"), ("status-style", "default"),
            ("mode-style", orch.look_options()["mode-style"]),
            ("message-style", "default"), ("message-command-style", "default"),
            (LEFT, _left()), ("status-format[0]", FORMATS[0]), ("status-format[1]", FORMATS[1]))


def chip(word, room=WORD):
    """The state as its bar opens with it, on `room` cells: its glyph and word on its colour in the
    text that reads on it, bold where the word is -- `! needs you`, the one loud thing on the bar --
    and the blanks that fill its cells after it, on no colour."""
    ink, rgb = terminal.colour("on-accent", tmux=True), terminal.colour(word, tmux=True)
    bold = ",bold" * (terminal.STATE_STYLES[word][4] == "1")
    said = terminal.state_text(word, beside=True)
    return f"#[fg=#{ink},bg=#{rgb}{bold}] {orch.tmux_text(said)} #[default]" + " " * (room - len(said))


def _indent(why):
    return f"  {why}" if why else ""


def lines(name, word=None, last="", why="", room=WORD):
    """(line one, line two, its key, the window title): the seat's bar, as tmux text.

    Line one is its row on the `ak` screen but for its model: its word, its name,
    and `last`, its last column (`menu.last_column`), tmux text already.  Line two is `why`, the
    one of `whys` it is given.  Before its first word a seat's bar and its title are its name.
    """
    top = f" {chip(word, room)}   " if word else " "
    top += f"#[bold]{orch.tmux_text(name)}#[nobold]"
    if last:
        top += f"   {last}"
    title = f"{name} · {word}" if word else name
    # tmux reads a title as a time too, unlike the bar's options: its `%` doubles as well
    return (top, _indent(why), _hint(HINT), orch.tmux_text(title).replace("%", "%%"))


def asks(name, progress):
    """Line two while that seat's `stop` asks, one version for each of `ASKS`, as tmux text:
    whether to stop it and how many of its lines are open of `progress`, (done, total), alone
    where none is; then without the count, then without the name; and its `ANSWERS`, a format,
    each a click away, the lit one in brackets: only the state's chip stands on a colour here."""
    muted, amber = (terminal.colour(role, tmux=True) for role in ("muted", "amber"))
    side = "#{?#{==:#{client_key_table},%s},%s, }"
    # tmux includes the cell after norange, the last bracket's.
    answers = "".join(f" #[range=user|{range_},fg=#{tone}]{side % (lit, '[')}{said}#[norange]"
                      f"{side % (lit, ']')}#[default]" for lit, range_, tone, said in (
                          (STOP, "close", amber, "stop it"), (KEEP, "keep", muted, "keep going")))
    done, total = progress
    left = total - done
    count = (f" #[fg=#{muted}]{left} of {total} {'is' if left == 1 else 'are'} still open."
             "#[default]" if left > 0 else "")
    named = f" Stop {orch.tmux_text(name)}?"
    return [f"{named}{count}", named, " Stop?", " " + answers]


def _hint(text):
    """A key and what it does, as tmux text."""
    muted, dim = (terminal.colour(role, tmux=True) for role in ("muted", "dim"))
    key, verb = text.split("  ", 1)
    return f"#[fg=#{dim}]{key}#[fg=#{muted}]  {verb} #[default]"


def _details(tasks, sizes=None):
    """Number square groups from the left. Only neighbours saying the same thing for the
    same time share a label. Plain (stage, state) pairs still occupy their positions."""
    def label(task):
        reason = getattr(task, "reason", None)
        if reason:
            return orch.tmux_text(terminal.plain(" ".join(filter(None, (reason, task.age)))))

    start = 1
    for text, group in itertools.groupby(tasks, label):
        end = start + sum(1 for _ in group) - 1
        if text:
            if sizes is not None:
                sizes.append(end - start + 1)
            number = str(start) if start == end else f"{start}-{end}"
            yield tasks[start - 1][1], f"{number} {text}" if len(tasks) > 1 else text
        start = end + 1


def _task_text(tasks, sizes=None):
    from . import menu
    with look.one_look():
        return menu.squares(tasks, tmux=True), list(_details(tasks, sizes))


def whys(info):
    return _whys(info)[0]


def _whys(info, reason=""):
    """Line two, one version for each of `WHYS`, the task text they share for `TOLD`,
    and the escaped seat sentence.  Each as tmux text: every task's squares
    (`menu.squares`) -- then, where it needs you, the reason no chat shows, or what an idle seat
    has yet to be told, alone where no task is in flight -- with task explanations after that,
    then without them, then those squares alone; the last two again with the squares
    cut to six, then to one and the count of the rest, so a narrow client still
    sees its tasks (`_left`).  The owner picked the squares first, 17 Nov 2026.  A question
    is not repeated when it is the agent's last message or its card is up (owner, 23 Oct 2026:
    "if we dont need it, lets remove it"); once a turn runs past it (`in_turn`), the bar says it."""
    from . import menu
    tasks = info.get("tasks") or []
    # Read the kept theme once across every width so compact squares always match `drawn`.
    with look.one_look():
        sizes = []
        drawn = _task_text(tasks, sizes)
        if (info.get("word") == "needs you" and (not info.get("question") or info.get("in_turn"))
                or info.get("word") == "idle" and info.get("sentence")):
            reason = orch.tmux_text(terminal.plain(info.get("sentence") or ""))
        if not tasks:   # no squares to keep over it: cut, never dropped, on the narrowest client
            return [reason] * len(WHYS), drawn, reason
        every, details = drawn
        few, least = (menu.squares(tasks, tmux=True, most=most) for most in (6, 1))
    # Each choice carries its own squares: even a redraw between two set-options on a
    # long write cannot put an old explanation beside new squares.
    compact = [version for squares in (every, few, least)
               for version in ("   ".join(filter(None, (squares, reason))), squares)]

    # A grey square alone cannot tell a queue from a stall. When space runs out,
    # keep the waits first, still printing the selected labels in square order.
    def waits_first(indices):
        return sorted(indices, key=lambda i: details[i][0] == "moving")

    order = range(len(details))
    # Keep waits in order, then explain as many active squares as the next label can.
    priority = sorted(order, key=lambda i: (1, -sizes[i]) if details[i][0] == "moving" else (0, 0))
    shortest = sorted(order, key=lambda i: terminal.cells(details[i][1]))
    choices = (order, sorted(priority[:2]), priority[:1], waits_first(shortest)[:1], shortest[:1])
    versions = ["   ".join([compact[0], *(details[i][1] for i in pick)]) for pick in choices]
    return versions + compact, drawn, reason


def _listing(fields, socket):
    # A per-call marker preserves trailing spaces and literal newlines inside HOME.
    end = f"|{os.urandom(8).hex()}"
    rc, out = orch.tmux_out("list-sessions", "-F", fields + end, socket=socket, utf8=True)
    return None if rc else ([] if not out else out.removesuffix(end).split(end + "\n")
                            if out.endswith(end) else out.splitlines())


def sessions(*, whole=False):
    """(session id, name, mark, `TOLD`, `TOLD_END`) of every session this HOME started on ak's
    own server; None where none of its is up: the socket is the user's, and a scratch HOME's `ak`
    wrote its empty records over real bars.  The fields are split at `:`, which tmux keeps out of
    every session's name, the HOME, which may hold one, last; read as a UTF-8 client it is the
    HOME itself, under any locale.  A server-wide change needs the whole server to be ours."""
    fields = ("session_id", "session_name", orch.MARK, TOLD, TOLD_END, "HOME")
    listed = _listing(":".join(f"#{{{field}}}" for field in fields), orch.socket_name())
    if listed is None:
        return None
    rows = [line.split(":", 5) for line in listed]
    home = os.path.realpath(os.path.expanduser("~"))
    ours = [row for row in rows if not row[5:] or not row[5] or os.path.realpath(row[5]) == home]
    if (whole and len(ours) != len(rows)) or (rows and not ours):
        return None
    return [row[:5] for row in ours if len(row) >= 5]


def seats(listed=None):
    """(session id, name, word) of every seat among those `sessions`, listed now where not
    given, the word the one it last announced: what each bar's right end counts.  What
    `orch.seated` does not hold is no seat, whatever word a record under its name says: a
    watcher an orchestrator started, or a session whose agent has left.  A session under a name
    no seat can have (`orch.session_name`) is none either, so every name drawn is the plain
    ASCII a seat's is, whose cells `others` counts as tmux draws them.  A pass asks who is a seat
    once per set of sessions, as `orch.seated` may ask tmux for every pane, and never shares a word."""
    from . import watch   # here, not at the top: the watch announces seats, which write this bar
    listed = (sessions() or []) if listed is None else listed
    found = {name: (sid, mark) for sid, name, mark, *_ in listed}
    held = look.once(("seated, for the bars", tuple(found.items())),
                     lambda: orch.seated(orch.socket_name(), found))
    return [(sid, name, watch.seat_read(name).get("word")) for sid, name, *_ in listed
            if sid.startswith("$") and name in held and orch.session_name(name) == name]


def others(found, name):
    """The right end of `name`'s line one, from `seats()`, each option that draws it and its
    text: how many other seats need you, `! 2 others need you` in that word's colour and
    bold, as its chip is (`NEED`), and the same short, `! 2 need you`, for a client too narrow
    for both it and this seat's name (`FOLD`); each again lit (`LIT`), in the tone a cell
    turning that word pulses to on the `ak` screen (`motion.pulsing`); or nothing; and `HIT`,
    the format that turns the pointer on it into the first such seat's session id.  A seat
    never counts itself, and a session that has announced no word -- a seat being dressed, or
    no seat at all -- is not counted.  It is drawn flush against the client's right edge, so its
    cells from that edge are the same on every client."""
    needs = [sid for sid, seat, word in found if seat != name and word == "needs you"]
    if not needs:
        return dict.fromkeys((*LIT, *LIT.values(), HIT), "")
    mark, many = terminal.state_glyph("needs you"), len(needs)
    said = f"{mark} {many} {'other needs' if many == 1 else 'others need'} you"
    short = f"{mark} {many} {'needs' if many == 1 else 'need'} you"
    edge = terminal.cells(said) + 1     # the space after it, at the client's edge
    hit = f"#{{?#{{&&:#{{e|>:{AT},1}},#{{e|<=:{AT},{edge}}}}},{needs[0]},}}"
    shade = terminal.kept()     # one read: at rest and at a pulse's height (`motion.pulsing`)
    own, lit = (terminal.faded("needs you", -motion.BRIGHTER * pulse, shade=shade)
                for pulse in (0, 1))
    return {**{option: f"#[range=right]#[fg={rgb},bold]{orch.tmux_text(text)}#[default]#[norange] "
               for options, rgb in ((LIT, own), (LIT.values(), lit))
               for option, text in zip(options, (said, short))}, HIT: hit}


def retell(session, news=False):
    """That seat's word or name changed, or the seat went: every seat's bar counts it again now,
    not at the next tick, and those whose right end moves are written; with `news`, its word
    turned `needs you`, and every other bar's right end on ak's server then lights twice
    (`_light`).  Only a stop propagates."""
    try:
        if orch.on_own_server(session):
            _tell(news=session["name"] if news else None)
    except record.StopRequested:
        raise
    except Exception:  # noqa: BLE001 - another seat's bar never breaks this seat's announcing
        pass


def _light(name):
    """Every bar's right end on ak's server but `name`'s lit for half of `motion.PULSE`, its own
    yellow for half, lit, its own: `NEWS`, which line one reads (`_end`), set to `name` and unset
    server-wide.  One tmux call sets it and queues the three changes on tmux's own clock
    (`run-shell -d`, tmux 3.2 and later), so no bar is written for it; a tmux that refuses the
    call, an older one, runs none of it."""
    # With no other bar to light, the timers would only keep a flag for a later session.
    if not update.publishes() or not any(n != name for _, n, *_ in sessions(whole=True) or ()):
        return
    # Accepted, as a bar reads the name each time it is drawn: a seat opened again under the
    # name is that name's bar and stays unlit; a seat renamed while the flag is set no longer
    # bears the name, so its bar lights for the rest of that pulse; two seats turning within one
    # pulse leave the last name set; a bar still on an older format lights from its seat's own
    # next write; a count that changes meanwhile is shown, lit or not, as it stands; a server
    # that ends takes the flag with it.  The name is one word wherever tmux reads it: run-shell
    # expands a format, then parses what it runs.
    lit = f"set-option -g {NEWS} {orch.tmux_format_literal(orch.tmux_word(name))}"
    own = f"set-option -gu {NEWS}"
    words = ["set-option", "-g", NEWS, orch.tmux_literal(name)]
    for pulses, change in ((0.5, own), (1, lit), (1.5, own)):
        words += [";", "run-shell", "-b", "-d", f"{pulses * motion.PULSE:g}", "-C", change]
    orch.tmux_out(*words, socket=orch.socket_name())


def _digest(told):
    """What names `told` on a bar: the same text, the same word, which `sessions` can split."""
    return hashlib.sha256(repr(told).encode()).hexdigest()[:16]


def _with_tasks(digest, drawn):
    # Bind the two parts so a damaged options digest cannot still vouch for the tasks.
    return f"{digest}.{_digest((digest, drawn))}"


def _stamped_sentence(reason):
    return f"+{os.urandom(8).hex()}:{len(reason)}:{reason}"


def told_tasks(told, tasks=(), *, drawn=None):
    """Whether a completed write showed these squares and explanations, even if none."""
    match = isinstance(told, str) and _TASK_STAMP.fullmatch(told)
    if not match:
        return False
    try:
        return told == _with_tasks(match[1], _task_text(tasks) if drawn is None else drawn)
    except (record.StopRequested, gitcall.Stopped):
        raise
    except Exception:  # noqa: BLE001 - a task we cannot draw proves nothing
        return False


# `reconcile_tasks` checks the server pid for reused ids and SENTENCE's write id even without TOLD.
_BAR = "#{pid}:#{session_id}:#{session_name}:#{" + TOLD + "}\t#{" + SENTENCE + "}\t#{HOME}"


def reconcile_tasks(tasks, read):
    """Only a fresh listing can confirm the whole batch. Recheck even after a successful write."""
    try:
        socket = orch.socket_name()
        listed = _listing(_BAR, socket)
        home = os.path.realpath(os.path.expanduser("~"))
    except (record.StopRequested, gitcall.Stopped):
        raise
    except Exception:  # noqa: BLE001 - a display failure proves nothing
        return False

    confirmed = bool(listed)
    for row in listed or ():
        try:
            with look.aside():
                confirmed &= _reconcile_bar(socket, row, home, tasks, read)
        except (record.StopRequested, gitcall.Stopped):
            raise
        except Exception:  # noqa: BLE001 - another bar can still come right
            confirmed = False
    return confirmed


def _tmux_word(text):
    # `source-file` folds `\`+newline and leading whitespace after raw newlines.
    if "\n" not in text:
        return orch.tmux_word(text)
    return '"' + orch.tmux_word(text + "'")[1:-2].replace("\n", "\\n") + '"'


def _reconcile_bar(socket, row, home, tasks, read):
    _, sid, name, rest = row.split(":", 3)
    told, sentence, path = rest.split("\t", 2)
    if not sentence.startswith("+") or not path or os.path.realpath(path) != home:
        return True
    parsed = _SENTENCE.fullmatch(sentence)
    if not parsed or int(parsed[2]) != len(parsed[3]):
        return False
    if told_tasks(told, tasks.get(name) or []):
        return True
    if (fresh := read(name)) is None:
        return False
    reason = parsed[3]
    versions, drawn, _ = _whys({"tasks": fresh}, reason)
    # A missing stamp may be a partial full redress. Certify the tasks alone in that case.
    previous = _TASK_STAMP.fullmatch(told)
    stamp = _with_tasks(previous[1] if previous else _digest(None), drawn)
    # Give even an interrupted refresh a fresh hidden write id before touching any visible width.
    options = [(TOLD, ""), (SENTENCE, _stamped_sentence(reason)),
               *zip(WHYS, map(_indent, versions)), (TOLD, stamp)]
    # Compare the whole row inside tmux. Only the comparison is a format, values are plain words.
    literal = orch.tmux_format_literal(row).replace(",", "#,").replace("}", "#}")
    guard, target = _tmux_word("#{==:" + _BAR + "," + literal + "}"), _tmux_word(sid)
    commands = " ; ".join(f"set-option -t {target} {k} {_tmux_word(v)}" for k, v in options)
    with _writing(True) as live:
        # A symlink can change owner without changing the literal HOME in tmux.
        if live and os.path.realpath(path) == home == os.path.realpath(os.path.expanduser("~")):
            orch.tmux_out("source-file", "-", socket=socket,
                          input=f"if-shell -F -t {target} {guard} {{ {commands} }}\n")
    return False


def _ends(listed, only):
    """The command lists that tell line one's right end, on that seat's bar or on every seat's,
    where the words as they stand now would say other than `listed` shows it told."""
    # a seat tmux did not list has no bar to write: no other session is asked what it is
    found = seats(listed) if only in (None, *(name for _, name, *_ in listed)) else []
    told = {sid: end for sid, _, _, _, end in listed}
    lists = []
    for target, name, _ in found:
        if only in (None, name):
            end = others(found, name)
            digest = _digest(end)
            if digest != told.get(target):
                # One command list, which tmux runs whole before it reads another click: no
                # click lands between what a bar draws and the lookup that finds its seat.
                # Where they are told one by one the lookup is emptied first, so a click finds
                # no seat until what it is for is drawn.  The digest around them, as `_own` says.
                lists.append(([(target, HIT, "")],
                              [(target, TOLD_END, ""),
                               *((target, option, text) for option, text in end.items()),
                               (target, TOLD_END, digest)]))
    return lists


def _own(own, listed, task_text):
    """The command lists that tell each session its `own` options, where they would say other
    than `listed` shows it told.  On a session the listing shows gone -- no server is up, or it
    lists others -- nothing is told: tmux would refuse the call on every draw a stopped seat is
    in.  A listing that reads no session says nothing, since tmux ends a server with its last
    one, and there they are told as before.

    The digest is emptied first and set last, since tmux stops a list at the command that fails:
    one stopped part way leaves no digest that a later write could match."""
    told = {f"={name}:": (sid, mine) for sid, name, _, mine, _ in listed or ()}
    lists = []
    for seat in dict.fromkeys(option[0] for option in own):
        if listed != [] and seat not in told:
            continue
        target, previous = told.get(seat, (seat, ""))
        options = [(target, key, value) for name, key, value in own if name == seat]
        # A task refresh can keep the seat digest. SENTENCE and the drawn tasks determine WHYS.
        digest = _digest([opt for opt in options if task_text is None or opt[1] not in WHYS])
        if task_text is not None:
            if previous.startswith(digest + ".") and told_tasks(previous, drawn=task_text):
                continue
            # Identify this write before any task text changes, even if TOLD never lands.
            digest = _with_tasks(digest, task_text)
            options = [(t, key, _stamped_sentence(value) if key == SENTENCE else value)
                       for t, key, value in options]
        elif previous == digest:
            continue
        lists.append(((), [(target, TOLD, ""), *options, (target, TOLD, digest)]))
    return lists


_LISTED = "listed, for the bars"
_LOCK = "statusbar.lock"


def refresh_listing():
    """A task write during the look can change TOLD even on a pane with the same id."""
    try:
        stamp = (config.STATE / _LOCK).stat().st_mtime_ns
    except OSError:
        stamp = None
    if stamp is None or stamp != look.once(_LOCK, lambda: None):
        look.keep(_LISTED, sessions())
        look.keep(_LOCK, stamp)


def _tell(only=None, own=(), task_text=None, news=None):
    """Write line one's right end on that seat's bar, or on every seat's, then the caller's
    `own` options, each (target, option, text), and bind its click: one tmux call however many
    seats there are, where a call per seat made every start and every changed word wait on each
    open seat.

    A pass shares a first look to skip unchanged bars without taking the lock. Only a listing
    under the lock can authorize a write: a session may have been renamed or its id reused
    by a new server while we waited.

    One lock across every bar's reading and writing: the seat words are read under it and
    written before it is let go, so whoever writes last has read last, and an older reading
    never lands on a bar after a newer word.  The click is bound with every write, so a server
    that was up before the names came gets it with the first bar that draws one.

    What tmux refuses for its length is told again in pieces (`orch.tmux_options`), so a bar
    does not keep what was said before because what is said now is longer than a message.  Code
    other than the live install's as it is now tells nothing (`update.publishes`).
    """
    if look.passing():
        listed = look.once(_LISTED, sessions)
        if not (_own(own, listed, task_text) or _ends(listed or [], only)
                or any(name == news for _, name, *_ in listed or ())):
            return
    mine = []
    with _writing(mine) as live:
        if not live:
            return
        listed = sessions()
        look.keep(_LISTED, listed)
        if listed is None:
            return
        mine.extend(_own(own, listed, task_text))
        # a seat gone since it was listed fails its own list and no other's (`orch.tmux_lists`)
        told = [*_ends(listed, only), *mine]
        if told:
            orch.tmux_options(told, [CLICK], socket=orch.socket_name())
        if any(name == news for _, name, *_ in listed):
            _light(news)


@contextmanager
def _writing(mine):
    config.ensure_dirs()
    with (config.STATE / _LOCK).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        live = update.publishes()   # an install while it waited counts
        try:
            yield live
        finally:
            if live and mine:   # A partial write can leave a reader's last TOLD out of date too.
                for _ in range(2):
                    with suppress(OSError):
                        # Consecutive seats can finish within one filesystem clock tick.
                        before = os.fstat(lock.fileno())
                        stamp = max(time.time_ns(), before.st_mtime_ns + 1)
                        os.utime(lock.fileno(), ns=(before.st_atime_ns, stamp))
                        break


def dress(name):
    """A new seat's bar, before its first word: its name; and every other seat's bar counts
    it again, since a seat opened under a name that needed you needs you still.
    Only a stop propagates."""
    try:
        _write(name, every=True)
    except record.StopRequested:
        raise
    except Exception:  # noqa: BLE001 - dressing a bar never breaks the seat beneath it
        pass


def redress(session, answer, records=None, mine=None):
    """Write that seat's bar and window title from its row's own values, where that moves them
    (`_tell`); only a stop propagates.

    The one writer: the watch tick, every menu draw and a seat's own hook come through here --
    all call `watch.announce_state` -- so the bar says what the row says: the state function's
    word, `menu.last_column` over `menu.seat_progress`, what it needs you for (`whys`),
    and its tasks' squares (`menu.own_tasks`) from the caller's run `records`, or
    the seat's own among them, `mine`, where it has them.  A legacy seat lives on the
    user's own server, where nothing is written.
    """
    try:
        if not orch.on_own_server(session):
            return
        name = session["name"]
        if look.passing():
            # Share the first listing with `_tell` to skip formatting bars for seats not on it.
            listed = look.once(_LISTED, sessions)
            if listed is None or (listed and not any(n == name for _, n, *_ in listed)):
                return
        word = answer.get("word")
        from . import menu
        progress = menu.seat_progress(name)
        # each in its own cells and never more (`narrow`), so line one picks by the width it set
        lasts = [menu.last_column(word, *progress, cells, narrow=True, tmux=True,
                                  unsent=answer.get("unsent"), back=answer.get("resumes_at"))
                 for cells in BARS]
        info = {"word": word, "sentence": answer.get("bar") or answer.get("reason"),
                "question": answer.get("question"),
                "in_turn": answer.get("in_turn") or answer.get("aside"),
                "tasks": (menu.seat_tasks(name, records) if mine is None
                          else menu.own_tasks(mine))}
        versions, drawn, reason = _whys(info)
        _write(name, word, lasts, versions, progress=progress, task_text=drawn, reason=reason)
    except (record.StopRequested, gitcall.Stopped):
        raise
    except Exception:  # noqa: BLE001 - dressing a bar never breaks the draw or the tick beneath it
        pass


def press(name, word):
    """A click on the seat's own `pause`, `play` or `first` (`bindings`): its mark is turned from
    what that word said it was, whatever was marked elsewhere since, and its bar says so at once."""
    from . import menu, watch   # as in `seats`
    said = {**config.marks(name), "paused": word == "play"}      # `first` is one word for both
    seat_options.press({"name": name, **said}, word if word == "first" else "pause", daemon=False)
    if session := orch.find(name):
        # its buttons first: what the seat is now is read from its runs, seconds on a busy host
        _tell(name, [(f"={name}:", *_options(name, watch.seat_read(name).get("word")))])
        watch.announce_state(session, records=menu.seat_records(name))


def _options(name, word):
    return OPTIONS, seat_options.on_bar({**config.marks(name), "word": word})


def _write(name, word=None, lasts=None, versions=(), every=False, progress=(0, 0), task_text=None,
           reason=""):
    """Set the bar on that seat's own session, never the server's or another seat's: a seat
    whose session is gone is not written (`_tell`), and one gone mid-draw fails its `set-option`
    quietly.  `={name}:` is that session alone: tmux reads a plain name as the start of any
    session's, so a gone `new-1` would write `new-10`'s bar, and it refuses `=name` without the
    colon as a target.  `lasts` are the seat's last column at each of `BARS`, and `versions`
    its line two at each of `WHYS` (`whys`), tmux text, and `progress` its (done, total), which
    its question counts (`asks`).  `every` has each other seat's bar count this one again, in
    the same call."""
    lasts = lasts or [""] * len(BARS)
    versions = list(versions) or [""] * len(WHYS)
    tops = [lines(name, word, last)[0] for last in lasts]
    cut = lines(name, word, lasts[-1], room=0)[0]
    _, _, key, title = lines(name, word, lasts[0])
    # With line one's right end, in one call, where a call per option made a seat's start wait
    # seconds on a busy host.  The title last, so whoever sees it has the whole bar to read.
    # Each value whole: a name may end in the `;` tmux would take for the end of its command
    # (`orch.tmux_set`).
    _tell(None if every else name,
          [(f"={name}:", option, value)
           for option, value in (*layout(), *zip(TOPS, tops), (CUT, cut), (SENTENCE, reason),
                                 *zip(WHYS, map(_indent, versions)), (KEY, key), _options(name, word),
                                 *zip((*ASKS, ANSWERS), asks(name, progress)), ("set-titles-string", title))],
          task_text=task_text)
