"""Where and when a session sends a card."""

import time

from . import channels, config, motion, notify, terminal

TITLE = "config · notifications"
PLACES = {"telegram": "Telegram", "push": "Phone push", "email": "Email", "discord": "Discord"}
WHEN = {"needs": "needs me", "done": "is done"}
SEND = "send me one now"


def value():
    try:
        data = channels.settings()
        if not channels.connected(data, data["on"]):
            return "not connected"
    except config.Error as exc:
        return str(exc)
    if data["on"] != "discord":
        return PLACES[data["on"]]
    who, hook = channels.discord_shown()
    return terminal.separator().join(filter(None, (who, f"webhook {hook}"))) if hook else "Discord"


def body(data, name, here, steps=()):
    width, utf = terminal.layout_width(), terminal.utf8()
    lines, spots, moves = [], {}, []

    def choices(prompt, options, marks):
        line, cells = "  " + prompt, []
        for key, word in options.items():
            on = data["on"] == key if key in PLACES else data[key]
            mark, kind = marks[not on], "accent" if on else "dim"
            if terminal.cells(line) + len(word) + 5 > width:
                spots[len(lines)] = None, cells
                lines.append(line)
                line, cells = "", []
            first, lit = terminal.cells(line) + 2, here == key
            moves.append((len(lines), key, mark, motion.toggled(mark, 3, kind, lit, first)))
            mark_cell = terminal.toggle(mark, 3, kind, lit and not terminal.colour_depth())
            cell = mark_cell + " " + word
            cells.append((first, first + len(word) + 3, 0, key))
            line += " " + (terminal.selected(cell, 1, len(word) + 4) if lit else cell)
        spots[len(lines)] = None, cells
        lines.extend([line, ""])

    choices("Tell me on", PLACES, "●○" if utf else "*.")
    choices("when a session", WHEN, "■□" if utf else "#-")
    for at, (_, cells) in spots.items():
        if any(key == here for *_, key in cells):
            lines[at] = terminal.highlight(lines[at], band=False)
    if steps:       # what connects it, in place of the message and its button, as one row
        begins = len(lines)
        for number, step in enumerate(steps, 1):
            first, *rest = terminal.wrap(step, width - 5)
            lines += [f"  {terminal.styled(str(number), 'accent')}  {first}", *(
                f"     {part}" for part in rest), ""]
        lines.pop()
        for at in range(begins, len(lines)):
            spots[at] = SEND, []
            if here == SEND:
                lines[at] = terminal.highlight(lines[at], mark=at == begins, band=False)
        return lines, spots, moves
    kind = next((key for key in WHEN if data[key]), None)
    if not channels.connected(data, name):
        message = "not connected yet"
    elif kind:
        message = notify.title(kind, "checkout-speed")
        if not utf:
            message = message.split(" ", 1)[1].replace(" · ", terminal.separator())
    else:
        message = "No notifications selected."
    a, b, c, d, bar, side = "┌┐└┘─│" if utf else "++++-|"
    size = min(36, width - 6)
    edge = terminal.styled(side, "border")
    header = PLACES[name].ljust(size - 5) + time.strftime("%H:%M")
    lines.extend(["  " + terminal.styled(a + bar * (size + 2) + b, "border"),
                  f"  {edge} {header} {edge}", f"  {edge} {' ' * size} {edge}",
                  f"  {edge} {terminal.pad(message, size)} {edge}",
                  "  " + terminal.styled(c + bar * (size + 2) + d, "border")])
    at = len(lines) - 2
    if width < size + 12 + len(SEND):
        at = len(lines)
        lines.append("")
    first = terminal.cells(lines[at]) + 3
    spots[at] = None, [(first, first + len(SEND) - 1, 0, SEND)]
    button = " " + terminal.styled(SEND, "accent")
    if here == SEND:
        button = terminal.selected(button, 2, len(SEND) + 1) if terminal.colour_depth() else f"[{SEND}]"
    lines[at] += " " + button
    return lines, spots, moves


@terminal.clicks_its_own
def show():
    from . import menu

    def sending():
        lines, spots, _ = body(data, name, SEND)
        start, room = menu.matrix_page(lines, spots, SEND, top, (), "esc back")
        return lines[start:start + room]

    terminal.keep_lit(True)
    clock, top, said = motion.Clock(page=True), 0, ""
    here = name = channels.settings()["on"]
    phone, rows = None, [*PLACES, *WHEN, SEND]
    while True:
        data = channels.settings()
        if here in PLACES:
            name = here
        if name == "push" and not channels.connected(data, name):
            phone = phone or channels.new_phone()
        # A topic shown may be subscribed to, so it stays until Enter, whatever is saved since.
        steps = name == "push" and phone and [
            "Install the app ntfy on your phone", f"Subscribe in it to {phone['topic']}",
            "Press Enter for a first message"]
        lines, spots, moves = body(data, name, here, steps)
        space = "mark" if here in WHEN else "choose" if here in PLACES and not steps else None
        enter = "connect" if here in PLACES or steps else "send" if here == SEND else None
        keys = sized = terminal.keys("esc back", space=space, enter=enter)
        below = 0       # where the steps go on, on a screen too short for them all
        if steps:
            start, room = menu.matrix_page(lines, spots, here, top, menu.note_lines(said), sized)
            if start + room < len(lines):
                below, keys = start + room, terminal.keys("esc back", space=space, enter="next")
        act, here, _, top = menu.matrix_key(TITLE, lines, spots, rows, here, top, said, keys,
                                             clock=clock, moves=moves, room_keys=sized)
        if act == "back":
            return
        if act or here != SEND:
            said = ""
        if act == "enter" and steps:      # wherever the light is, as its last step says
            here = SEND
            if below:       # nobody connects a phone by steps they have not seen
                top = below
                continue
            try:
                channels.choose(name, phone)
                data = channels.settings()
                if data.get(name) == phone:
                    steps = ()
                else:
                    said = "Already connected in another window."
                phone = None
            except config.Error as exc:
                said = str(exc)
        if here == SEND and act in ("space", "enter") and not steps:
            try:
                error = menu.waited(lambda name=name: channels.sample(name), TITLE, sending, doing="sending")
                said = error or ("✓ sent" if terminal.utf8() else "sent")
            except menu.Back:
                pass
        elif act == "space" and here != SEND and not (here == "push" and phone):   # Enter's alone
            try:
                channels.choose(here)
            except config.Error as exc:
                said = str(exc)
        elif act == "enter" and here == "discord":
            menu.config_discord()
