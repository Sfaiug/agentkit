"""Where and when a session sends a card."""

import secrets, threading, time

from . import channels, config, motion, notify, terminal

TITLE = "config · notifications"
PLACES = {"telegram": "Telegram", "push": "Phone push", "email": "Email", "discord": "Discord"}
WHEN = {"needs": "needs me", "done": "is done"}
SEND = "send me one now"
STEPS = {       # what connects a place
    "push": ("Install the app ntfy on your phone", "Subscribe in it to {topic}",
             "Press Enter for a first message"),
    "email": ("Type the address to send to",
              "Type the address to send from, or just press Enter for the same",
              "Paste an app password from that mailbox's security settings",
              "Type the name of its outgoing mail server"),     # only where nobody knows it
    "discord": ("In your channel: Edit, Integrations, New webhook", "Paste its link",
                "Paste your user id to be mentioned, or just press Enter"),
    "telegram": ("In Telegram open @BotFather, send /newbot", "Paste the token it answers with",
                 "Open the link that appears here and press Start")}


def value():
    try:
        data = channels.settings()
        return PLACES[data["on"]] if channels.connected(data, data["on"]) else "not connected"
    except config.Error as exc:
        return str(exc)


def example(data):
    """The message on the page's card, which SEND sends: a session's that needs you, or is done
    where that alone is selected."""
    return notify.title(next((key for key in WHEN if data[key]), "needs"), "checkout-speed")


def body(data, name, here, steps=()):
    width, utf = terminal.layout_width(), terminal.utf8()
    lines, spots, moves = [], {}, []

    def choices(prompt, options, marks):
        line, cells = "  " + prompt, []
        for key, word in options.items():
            on = (data["on"] == key and bool(channels.connected(data, key)) if key in PLACES
                  else data[key])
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
    told, message = any(data[key] for key in WHEN), example(data)
    if not told:
        message = "No notifications selected."
    elif not utf:
        message = message.split(" ", 1)[1].replace(" · ", terminal.separator())
    a, b, c, d, bar, side = "┌┐└┘─│" if utf else "++++-|"
    size = min(36, width - 6)
    edge = terminal.styled(side, "border")
    header = PLACES[name].ljust(size - 5) + time.strftime("%H:%M")
    lines.extend(["  " + terminal.styled(a + bar * (size + 2) + b, "border"),
                  f"  {edge} {header} {edge}", f"  {edge} {' ' * size} {edge}",
                  f"  {edge} {terminal.pad(message, size)} {edge}",
                  "  " + terminal.styled(c + bar * (size + 2) + d, "border")])
    if not told:        # no button to go to: on a short screen the marks' row goes on to the message
        _, cells = spots[max(spots)]
        spots[len(lines) - 2] = (here if any(key == here for *_, key in cells) else None,
                                 [(1, 0, 0, key) for *_, key in cells])     # none for the pointer
        return lines, spots, moves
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
        lines, spots, _ = body(data, name, SEND, steps)
        start, room = menu.matrix_page(lines, spots, SEND, top, (), "esc back")
        return lines[start:start + room]

    def under(step, line, keys="esc back", below=()):    # the page with `line` under that step; its row
        lines, at = body(data, name, None, steps)[0], len(body(data, name, None, steps[:step])[0])
        lines[at:at + 1] = rows = terminal.unbroken(line)
        room = max(1, menu.page_room(below, keys))
        start = min(at, max(0, at + len(rows) - room))      # a short screen shows what is above it
        return [*lines[start:start + room], *below], 3 + at - start

    def ask(step, kept="", enter="save", mask="", note=""):
        def around(line):
            lines, row = under(step, line, keys, menu.note_lines(note))
            terminal.frame(TITLE, lines, keys)
            return row

        keys = terminal.keys("esc back", enter=enter, move=False)
        typed = terminal.field("     ", kept, around=around, tabs=True, mask=mask)
        if typed is None or terminal.is_esc(typed):
            raise menu.Back
        return typed.strip()

    def discord():      # another program may write between fields
        for step, secret in enumerate(("discord_webhook", "discord_user_id"), 2):
            who, hook = channels.discord_shown()
            was, typed = channels.saved_secret(secret), ask(step, hook if step == 2 else who)
            channels.keep_discord(secret, typed)
            if typed not in ("", was):
                menu.blink([(under(step, "")[1], 1, terminal.layout_width())])
        channels.choose(name)

    def telegram():     # cards go to the chat where its bot's Start is pressed
        def started():
            while not channels.telegram_chat(token, code, left.is_set) and not left.wait(1):
                pass

        token, note = asked[name].get("token", ""), ""
        while True:
            asked[name]["token"] = token = ask(2, dot * 8 if token else "", "next", note=note) or token
            try:
                bot = menu.waited(lambda: channels.telegram_bot(token), TITLE, sending, doing="asking Telegram")
                break
            except config.Error as exc:
                note = str(exc)
        code, left = secrets.token_hex(8), threading.Event()
        link = f"     https://t.me/{bot}?start={code}"
        try:
            menu.waited(started, TITLE, lambda: under(3, link)[0], doing="waiting for Start")
        finally:
            left.set()      # after Esc nobody asks on, and what is found then connects nothing

    def mailbox():      # an address typed stays for the next try, a password with its mailbox
        typed, saved = asked[name], data.get(name, {})
        to = typed.get("to", "")
        typed["to"] = to = channels.mail_address(ask(1, to, "next") or to)
        sender = typed.get("address", to)
        if address := ask(2, sender, "next"):
            typed["address"] = sender = channels.mail_address(address)
        kept = saved["password"] if saved.get("address") == sender else ""
        password = ask(3, dot * 8 if kept else "", "connect", mask=dot) or kept
        login, server = (sender, password, to), None
        while server == "" or not (mail := menu.waited(
                lambda: channels.mail_login(*login, server), TITLE, sending, doing="signing in")):
            steps[3:] = STEPS[name][3:]       # nobody knows it: asked, and nobody else, until typed
            server = ask(4, enter="connect")
        mail.keep()     # an answer that comes after Esc is dropped

    terminal.keep_lit(True)
    dot = "•" if terminal.utf8() else "*"
    clock, top, said = motion.Clock(page=True), 0, ""
    here = name = channels.settings()["on"]
    asked, setup = {}, False    # what is typed for each place; whether the steps of `name` are up
    # Sizes the page: the same wherever the pointer is, so what it lights never moves a line.
    sized = terminal.keys("esc back", enter="connect")
    while True:
        data = channels.settings()
        ready = [place for place in PLACES if channels.connected(data, place)]      # as drawn
        # A topic shown may be subscribed to, so it stays until Enter, whatever is saved since.
        setup = setup or name not in ready
        if setup and name not in asked:
            asked[name] = (channels.new_phone() if name == "push" and name not in ready
                           else dict(data.get(name, {})))
        steps = [step.format(**asked[name]) for step in STEPS[name][:3] if setup]
        rows = [*PLACES, *WHEN, *[SEND] * bool(steps or data["needs"] or data["done"])]
        here = here if here in rows else rows[-1]
        lines, spots, moves = body(data, name, here, steps)
        space = "mark" if here in WHEN else "choose" if (
            here in ready and not (here == name and setup)) else None
        enter = "connect" if here in PLACES or steps else "send" if here == SEND else None
        keys = terminal.keys("esc back", space=space, enter=enter)
        below = 0       # where the steps go on, on a screen too short for them all
        if steps:
            start, room = menu.matrix_page(lines, spots, here, top, menu.note_lines(said), sized)
            if start + room < len(lines):
                below = start + room
                if here in (name, *WHEN, SEND):
                    keys = terminal.keys("esc back", space=space, enter="next")
        act, here, _, top = menu.matrix_key(TITLE, lines, spots, rows, here, top, said, keys,
                                             clock=clock, moves=moves, room_keys=sized)
        if act == "back":
            if name not in ready or not setup:
                return
            del asked[name]     # its message again
            setup = False
        elif act and (here in PLACES or here in WHEN and act != "enter"):
            # a key or a press brings what the lit place has, off them the one in use has; the
            # pointer alone brings nothing, as it would swap what it is on its way to
            shown, name = name, here if here in PLACES else data["on"]
            if name != shown or here in WHEN:
                steps, setup = [], False
        if act:
            said = ""
        if act == "enter" and steps:      # wherever the light is, as its last step says
            here = SEND
            if below:       # nobody connects a phone by steps they have not seen
                top = below
                continue
            try:
                {"push": lambda: channels.choose(name, asked[name]), "discord": discord,
                 "telegram": telegram, "email": mailbox}[name]()
                data = channels.settings()
                if name != "push" or data.get(name) == asked[name]:
                    steps = ()
                else:
                    said = "Already connected in another window."
                del asked[name]
                setup = False
            except menu.Back:
                pass
            except config.Error as exc:
                said = str(exc)
        if here == SEND and act in ("space", "enter") and not steps:
            try:
                error = menu.waited(lambda name=name, line=example(data): channels.sample(name, line),
                                    TITLE, sending, doing="sending")
                said = error or ("✓ sent" if terminal.utf8() else "sent")
            except menu.Back:
                pass
        elif act == "space" and (here in WHEN or here in ready and not steps):
            try:
                channels.choose(here)
            except config.Error as exc:
                said = str(exc)
        elif act == "enter" and here in PLACES:
            setup = True
            if name == "push" and name in ready:
                asked.pop(name, None)       # the topic saved is the one cards go to
