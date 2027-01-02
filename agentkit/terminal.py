"""Small terminal layouts shared by the menu, runs and subscription meters."""

import array
import fcntl
import math
import os
import re
import select
import shutil
import signal as signals
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unicodedata
from collections import namedtuple
from contextlib import contextmanager, suppress
from functools import lru_cache, wraps
from itertools import groupby
from types import SimpleNamespace

from . import config, guard, look, motion, reads, warm
from .themes import BLACK, KEPT, ROLES, WHITE, depth, fits, said, theme_of, theme_of_rgb

# glyph, ASCII glyph, role of the theme, eight-colour tone, emphasis. Words remain the
# contract with the classifier; every presentation (including tmux formats) comes from this
# table, its colour the role's in the theme in force (`theme`), and that colour alone: a faint
# cell is drawn darker than its colour, one of neither theme.  Eight colours hold no grey of the
# theme's, so there what is dim is faint, in its tone.
# The six words a session reads, and the presentation-only kinds the screens ask for by name:
# `dim` for a note beside a row, `FAIL` for a verdict, which is no session state, and the
# roles of text no state's colour is, `muted`, `border` and `info` (docs/cli-design.md, Colour).
STATE_STYLES = {
    "needs you": ("!", "!", "warning", "33", "1"),
    "working": ("●", "*", "accent", "36", ""),
    "done": ("✓", "v", "success", "32", ""),
    # nothing running, asked or owed: quiet, as the eye should pass over it
    "idle": ("○", "o", "dim", "2;37", ""),
    # its subscriptions are spent: an error, as nothing moves until usage comes back or the owner
    # moves it, and idle's open circle says it comes back by itself
    "out of usage": ("○", "o", "error", "31", ""),
    "paused": ("║", "|", "dim", "2;37", ""),
    "FAIL": ("×", "x", "error", "31", ""),
    "dim": ("·", ".", "dim", "2", ""),
    # No session word: a run parked on something that lifts by itself says what it waits for
    # instead of a word, and the open circle is what says nobody has to act on it.
    "waiting": ("○", "o", "dim", "2;37", ""),
    # at eight colours, plain; a line faint, as a note is; what ak says cyan
    "muted": ("", "", "muted", "39", ""),
    "border": ("", "", "border", "2", ""),
    "info": ("", "", "info", "36", ""),
}
# The kinds a screen asks `styled` for by what they mean, and the word whose colour each is.
KINDS = {"accent": "working", "ok": "done", "amber": "needs you", "attention": "needs you",
         "good": "done", "spent": "out of usage"}
_RGB = False       # the terminal takes true colour though COLORTERM does not say so (`sense`)
THEME = None       # the theme `sense` settled on, else None
_BACKGROUND = ""   # ... and that answer, "" where it gave none: what a frame up is drawn for
LOOK = None        # ... each role's colour where the look reads on its background (reads.look)
_ANSWERED = False  # the terminal answered OSC 11 at `sense`: `follow` asks it again
_ASKED_AT = 0.0    # when OSC 11 was last asked (`sense`, `follow`), on time.monotonic(); 0, never
_NOTED = None      # the OSC 11 colour last read to its end (`_sequence`), for `follow`
_LINES = False     # this process's screens are read a line at a time: no colour (`screens`)
BOX = None         # the seat whose models are drawn alone, in the box over it (`menu.box`)
NOTHING = SimpleNamespace(at=None, read=None, tab=None, lit=lambda: None, pressed=lambda act: None,
                          drawn=lambda: ((), {}, ()))
OVER = NOTHING     # what stands over the page on every screen of `c` (an `over.Over`)
_SGR = re.compile(r"\x1b\[([0-9;]*)m")
_SETS = re.compile(r"([34]8);(?:5|2;\d+;\d+);\d+;")     # an ink or a background one sets, `;` last
_OSC11 = b"\033]11;?\033\\"   # ask the terminal's background colour (OSC 11)
_ANSWER = re.compile(rb"\x1b\]11;([^\x07\x1b]*)(?:\x07|\x1b\\)")   # its answer to OSC 11
_COLOUR = re.compile(rb"rgba?:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)")
_ATTRIBUTES = re.compile(rb"\x1b\[\?[0-9;]*c")   # ... and to DA1, which follows it
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def utf8():
    # Python may coerce LC_CTYPE to C.UTF-8 at startup even when the caller said LANG=C.
    # Keep that caller's requested ASCII display unless LC_ALL explicitly overrides it.
    if not os.environ.get("LC_ALL") and os.environ.get("LANG") in ("C", "POSIX"):
        return False
    encoding = getattr(sys.stdout, "encoding", None) or ""
    locale = (os.environ.get("LC_ALL") or os.environ.get("LC_CTYPE") or
              os.environ.get("LANG") or encoding)
    # stdout's encoding, where it names one, may say no too: PYTHONIOENCODING may name ASCII
    # under a UTF-8 locale, and a StringIO, as a test captures with, names none
    return all("utf8" in said.lower().replace("-", "") for said in (locale, encoding or locale))


def separator():
    """What stands between two parts of a line: ` · `, without UTF-8 `, `."""
    return " · " if utf8() else ", "


def style_of(word):
    """The style a word takes: its own, else the one its first word names, else none.

    A phrase is how a parked run says what it waits for -- `waiting for claude login` --
    and it takes `waiting`'s glyph and colour, so no screen has to spell either out.
    """
    return STATE_STYLES.get(word) or STATE_STYLES.get(str(word).split(" ")[0])


_THEMES = tuple({role: shades[shade] for role, shades in ROLES.items()} for shade in (WHITE, BLACK))
_KEPT = [None, (BLACK, _THEMES[BLACK])]    # the kept answer's stat, its theme and its roles


def _kept():
    path = os.path.join(config.STATE, KEPT)     # asked for every colour: no Path made
    try:
        seen = os.stat(path)
    except OSError:
        # no menu has read a terminal's background yet: black's until one has.  A listing or a
        # bar never asks the terminal itself, whose answer could land at a shell prompt as stray
        # characters; the owner, 30 Nov 2026, asked whether they should: "Leave it"
        return BLACK, _THEMES[BLACK]
    stamp = (path, seen.st_ino, seen.st_mtime_ns, seen.st_size)
    if _KEPT[0] != stamp:
        words = said(path)
        shade = fits(words)
        rgb = "".join(words[1:2])
        found = reads.look(rgb, shade) if theme_of_rgb(rgb) == shade else None
        _KEPT[:] = stamp, (shade, found or _THEMES[shade])
    return _KEPT[1]


def kept():
    """The theme a menu's kept answer fits (themes.fits) as the file is now: every draw asks, so
    nothing that draws for hours, a seat's bar or the warm server, keeps an old one.  Read
    again only once the file moved, and once per pass (`look.once`)."""
    return look.once("kept theme", _kept)[0]


def kept_look():
    """Each role's colour as the kept answer draws it: the look on the colour kept where it reads
    (`reads.look`), else the theme that answer fits (`kept`), read once per pass.

    One answer for the server, so two terminals of different backgrounds open at once share one
    look in what tmux draws there, its own marks (`orch.look_options`) and a seat's progress
    track: that of the terminal a menu last kept.  The owner, 8 Dec 2026, asked whether ak should
    keep the border grey per window too: "Leave it"; and of the rest of tmux's marks (copy mode's
    selection, a search's matches, the clock, the pane numbers, its menu's pick): "Leave them
    too".  Per seat it would be a look remembered for every seat, and two terminals on one seat
    still could not differ."""
    return look.once("kept theme", _kept)[1]


def theme():
    """The theme in force as a screen draws: `THEME` where `sense` settled one, else `kept`."""
    return kept() if THEME is None else THEME


def colour(word, tmux=False, shade=None):
    """`word`'s colour -- a role's, a state's, or a kind's as `styled` reads it -- in the theme in
    force; with `tmux`, in a tmux format (a seat's bar), in the kept look
    (`kept_look`) whichever process writes it: tmux shows it on a terminal ak never asks, and the
    menu's writes and the tick's never disagree; without, LOOK's where the look reads, or the
    kept look where `sense` settled no theme.  In `shade` where given: a theme its caller read
    once, for colours that must agree."""
    role = word if word in ROLES else STATE_STYLES[KINDS.get(word, word)][2]
    if shade is not None:
        return ROLES[role][shade]
    if not tmux:
        if LOOK:
            return LOOK[role]
        if THEME is not None:
            return ROLES[role][THEME]
    return kept_look()[role]


def glyph(word):
    style = style_of(word)
    return style[0 if utf8() else 1] if style else ""


def state_label(word):
    return f"{glyph(word)} {word}" if style_of(word) else word


def _colour_depth():
    return 0 if _LINES else _depth(
        sys.stdout.isatty, os.environ.get("TERM", ""), os.environ.get("COLORTERM", ""),
        "NO_COLOR" in os.environ, _RGB)


def colour_depth():
    """`themes.depth` of this terminal; none where the screens are read a line at a time
    (`screens`), checked once per pass (`look.once`)."""
    return look.once("colour depth", _colour_depth)


@lru_cache(maxsize=8)
def _depth(isatty, term, colorterm, no_colour, rgb):
    # Once per terminal: a frame asks for every cell it moves, and curses would be set up each
    # time where the colours come from there.
    return depth(term, colorterm, no_colour, rgb) if isatty() else 0


def ink(rgb, ground="38"):
    """`rgb` as the code that draws it above eight colours: the text's, or with `ground` 48 the
    background's."""
    return f"{ground};2;" + ";".join(map(str, bytes.fromhex(rgb)))


def basic_colour(rgb):
    """Nearest of the eight basic colours: each channel on where it is nearer full than off."""
    return str(30 + sum(1 << i for i in range(3) if int(rgb[2 * i:2 * i + 2], 16) >= 128))


def faded(word, amount, ground="background", shade=None):
    """`word`'s colour -- or a kind's, as `styled` reads it -- `amount` (0 to 1) of the way to the
    `ground`, or with a negative one that far toward the foreground, where it is lit; as
    `#RRGGBB` for `styled`, in `shade` where given (`colour`)."""
    rgb = word[1:] if word.startswith("#") else colour(word, shade=shade)
    to, amount = bytes.fromhex(colour(ground if amount >= 0 else "text", shade=shade)), abs(amount)
    return "#" + "".join(f"{round(c * (1 - amount) + t * amount):02x}"
                         for c, t in zip(bytes.fromhex(rgb), to))


def fade(text, amount, backs=False):
    """`text` as a draw wrote it, every colour in it -- and the foreground its plain cells take,
    the one `faded` lights toward -- `amount` (0 to 1) of the way to the background each cell
    sets, the screen's where it sets none, that background as it is: a page's content coming
    up out of it (`motion.Clock.rise`), and a label on the highlight out of the highlight.
    With `backs`, toward the screen's background instead, every cell's background with it: a
    row fading out (`menu.fade_out`).  Where colour cannot move it is as it is.
    """
    depth = colour_depth()
    if amount <= 0 or depth <= 8:
        return text
    amount = min(1, amount)
    unset = {38: bytes.fromhex(colour("text")), 48: bytes.fromhex(colour("background"))}
    inks, back = dict(unset), None      # foreground (38), cell background (48), and explicit 48

    def mix(from_, to):
        return bytes(round(c * (1 - amount) + b * amount) for c, b in zip(from_, to)).hex()

    def tone():
        parts = [ink(mix(inks[38], unset[48] if backs else inks[48]))]
        if backs and back is not None:
            parts.append(ink(mix(back, unset[48]), "48"))
        return f"\033[{';'.join(parts)}m"

    out, at = tone(), 0
    for code in _SGR.finditer(text):
        # the colours this code leaves, as `styled`, `highlight` and `backed` write them
        parts = [int(part or 0) for part in code.group(1).split(";")]
        while parts:
            first = parts.pop(0)
            if first == 0:
                inks, back = dict(unset), None
            elif first in (39, 49):
                inks[first - 1] = unset[first - 1]
                back = None if first == 49 else back
            elif first in (38, 48) and parts[:1] == [2]:
                # its channels are read past whole: a 0 among them is no reset
                inks[first], parts = parts[1:4], parts[4:]
                if first == 48:
                    back = inks[48]
        out += text[at:code.end()] + tone()
        at = code.end()
    return out + text[at:] + "\033[0m"


def width():
    return max(1, shutil.get_terminal_size((100, 24)).columns)


def height():
    return max(1, shutil.get_terminal_size((100, 24)).lines)


class _Screen:
    """stdout as a screen leaves for the terminal (`screens`): painted in the theme in force.

    Each write starts in the theme's background and text, puts them back after every reset and
    ends in the terminal's own colours: every cell a draw, a frame or a clear touches is on the
    background -- the terminal's own where the look reads there (`LOOK`) -- and text of no colour
    is the theme's, whichever helper drew it, and the terminal is its own again between writes,
    for whatever has it next -- a program ak starts, a signal, the shell.  Nothing is painted
    while a `Keyboard` has given the terminal back (`_GIVEN`), nor at eight colours, whose tones
    read on any background.
    """

    def __init__(self, stream):
        self.stream = stream

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def write(self, text):
        self.stream.write(_painted(text) if text and not _GIVEN and colour_depth() > 8 else text)
        return len(text)


def _painted(text):
    """`text` on the background of the theme in force, none where the look reads (`LOOK`),
    in its text where it sets no colour (`_Screen`).
    A terminal that never said its colour is painted, so the text reads whatever that colour is:
    the owner, 6 Dec 2026, "Keep painting" over sitting on it with a guessed theme."""
    back = "49" if LOOK else ink(colour("background"), "48")
    fore = ink(colour("text"), "38")
    again = {"": f"0;{back};{fore}", "0": f"0;{back};{fore}", "39": fore, "49": back}

    def put_back(code):
        parts, out = code[1].split(";"), []
        while parts:
            part = parts.pop(0)
            out.append(again.get(part, part))
            if part in ("38", "48"):    # its colour's own numbers, which are no reset
                size = 4 if parts[:1] == ["2"] else 2
                out, parts = out + parts[:size], parts[size:]
        return f"\033[{';'.join(out)}m"
    return f"\033[{back};{fore}m{_SGR.sub(put_back, text)}\033[0m"


def screens():
    """Where stdout is a terminal, this process's screens leave for it through `_Screen`, painted.

    Read a line at a time, off a pipe or a file, they draw as under NO_COLOR: with no keyboard
    they cannot ask the terminal its colour (`sense`), so no shade is sure to read there, and the
    terminal's own colours are under every row.
    """
    global _LINES
    if sys.stdout.isatty():
        _depth.cache_clear()        # a box is measured before its terminal is there (menu.box)
        sys.stdout, _LINES = _Screen(sys.stdout), not sys.stdin.isatty()


def plain(text, spaced=False):
    """`text` with no escape or other control character, on one line: one space between its
    words, or, `spaced`, its own spacing kept, each space character one space."""
    text = ANSI.sub("", str(text))
    if text.isprintable():    # the only printable whitespace is an ordinary space
        return text if spaced else " ".join(text.split())
    kept = "".join(c for c in text if c.isspace() or not unicodedata.category(c).startswith("C"))
    return "".join(" " if c.isspace() else c for c in kept) if spaced else " ".join(kept.split())


def keyed(text):
    """`text` as keys type it into a terminal: no escape sequence, each control character that
    spaces one space and every other gone, every printable character kept as it is."""
    return "".join(c if unicodedata.category(c) != "Cc" else " " if c.isspace() else ""
                   for c in ANSI.sub("", str(text)))


def cells(text):
    text = ANSI.sub("", text) if "\033" in text else text
    return len(text) if text.isascii() else sum(map(_width, text))


@lru_cache(maxsize=None)
def _width(c):
    """One character's columns: a draw counts thousands, of a few dozen characters."""
    return (0 if unicodedata.combining(c) else
            2 if unicodedata.east_asian_width(c) in ("W", "F") else 1)


def cut(text, room, spaced=False):
    """One ellipsis, preferring a word boundary at most four columns before the cut; the text
    `plain`, its own spacing kept where `spaced`."""
    text = plain(text, spaced)
    if cells(text) <= room:
        return text
    if room <= 0:
        return ""
    end, used = 0, 0
    for c in text:
        used += cells(c)
        if used > room - 1:
            break
        end += 1
    prefix = text[:end]
    boundary = prefix.rfind(" ")
    if (end < len(text) and text[end] != " " and boundary > 0
            and cells(prefix[boundary:]) <= 4):
        prefix = prefix[:boundary]
    return prefix.rstrip() + ("…" if utf8() else ".")


def sentences(text, room):
    """`text`'s leading whole sentences within `room` characters, the unit a typed line's bound
    counts, its whitespace collapsed: "" when not even the first fits."""
    text = " ".join(text.split())
    text += "" if not text or text[-1] in ".!?" else "."
    if len(text) <= room:
        return text
    ends = [found.end() for found in re.finditer(r"[.!?](?= )", text[:max(room, 0) + 1])]
    return text[:ends[-1]] if ends else ""


def pad(text, room, right=False):
    text = cut(text, room)
    space = " " * max(0, room - cells(text))
    return space + text if right else text + space


def prompt_lines(prompt, room):
    """The prompt wrapped on spaces so each line fits, the cursor's space kept.

    `readline` draws only the last line; the lines above it are printed first.
    A bracket that names every worker is otherwise broken mid-word by the
    terminal once six names no longer fit forty columns.
    """
    room = max(1, room)
    if cells(prompt) <= room:
        return [prompt]
    pad = prompt.endswith(" ")
    body = prompt[:-1] if pad else prompt
    lines = wrap(body, room) or [body]
    if pad:
        if cells(lines[-1]) + 1 <= room:
            lines[-1] += " "
        else:
            lines.append(" ")
    return lines


def wrap(text, room, spaced=False):
    """Word wrapping, splitting only a word that cannot fit on a line by itself; the text
    `plain`, its own spacing kept where `spaced` (a multi-space gap at a break carries its
    extra spaces onto the next line, so no line keeps trailing space)."""
    room = max(1, room)
    lines, line = [], ""
    for gap, word in re.findall(r"( *)(\S+)", plain(text, spaced)):
        if line and cells(line + gap + word) > room:
            lines.append(line)
            line, gap = "", gap[1:] if spaced else ""
        elif not line and not spaced:
            gap = ""
        if not line and gap:
            keep = max(0, room - min(cells(word), room))
            word, gap = (gap[:keep] + word, "") if keep else (word, "")
        while cells(word) > room:
            end, used = 0, 0
            for c in word:
                if used + cells(c) > room:
                    break
                used += cells(c)
                end += 1
            if not end:  # a wide glyph cannot fit in a one-column terminal
                end = 1
            lines.append(word[:end] if used else "…")
            word = word[end:]
        if word:
            line = f"{line}{gap}{word}" if line else word
    return lines + ([line] if line else [])


def styled(text, kind):
    depth = colour_depth()
    if not depth or not text:
        return text
    word = KINDS.get(kind, kind)
    if kind == "bold":
        code = "1"
    else:
        # `#RRGGBB` is a fade's colour (`faded`), and takes the nearest the terminal has, as a
        # state's colour does
        own = kind.startswith("#") and kind[1:]
        tone, emphasis = (basic_colour(own), "") if own else STATE_STYLES[word][3:]
        rgb = own or colour(word)
        code = ink(rgb) if depth > 8 else tone
        if emphasis:
            code = emphasis + ";" + code
    return f"\033[{code}m{text}\033[0m"


def state_tone(word):
    """One meaning for each state colour; anything else reads dim."""
    return word if word in STATE_STYLES else "dim"   # a phrase reads dim, as `waiting` does


# One state table for the whole CLI, and the whole vocabulary: a session is working, needs
# you, done, idle, out of usage or paused, and nothing else exists; a run and a project read one of
# the first three.  `menu.py`, `ak run status` and `ak orch list` read this; no screen invents
# its own.  `watch.session_state` is what decides which of the six a session is.
STATES = {
    "working": ("●", "accent"),
    "needs you": ("!", "attention"),
    "done": ("✓", "good"),
    "idle": ("○", "dim"),
    "out of usage": ("○", "spent"),
    "paused": ("║", "dim"),
}


def state_glyph(word):
    """The glyph for a state word, ASCII fallback where the locale asks for it."""
    if word not in STATES:
        return glyph(word)
    mark, _ = STATES[word]
    if not utf8():
        return STATE_STYLES[word][1]
    return mark


def state_colour(word):
    """One of accent, attention, good for every state word."""
    if word in STATES:
        return STATES[word][1]
    return state_tone(word)


def state_text(word, beside=False):
    """`glyph word` for any state; `beside` another word no fewer cells than `working`'s, so pausing moves none."""
    if word in STATES:
        return f"{state_glyph(word)} {word}" + " " * (beside and len("working") - len(word))
    return state_label(word)


def state_cell(word):
    """A state column cell: `glyph word` in the state's colour."""
    return styled(state_text(word), state_colour(word))


def title_lines(text, room):
    """The title in at most two lines: wrapped once at a word onto an indented
    continuation, cut with ` …` only past that."""
    room = max(1, room)
    lines = wrap(text, room)
    if len(lines) <= 2:
        return lines
    tail = cut(" ".join(lines[1:]), room - 1)
    tail = tail[:-1].rstrip() + " …" if tail.endswith("…") else tail
    return [lines[0], tail]


def format_age(seconds):
    """`<1m`, `5m`, `2h`, `3d`: never seconds, one helper for every screen."""
    try:
        secs = max(0, int(seconds))
    except (TypeError, ValueError, OverflowError):
        return "-"
    if secs < 60:
        return "<1m"
    if secs < 3600:
        return f"{secs // 60}m"
    if secs < 86400:
        return f"{secs // 3600}h"
    return f"{secs // 86400}d"


def layout_width(term_width=None):
    """The layout is min(terminal width, 120); beyond that the margin grows, never the text."""
    room = term_width if term_width is not None else width()
    return max(1, min(int(room), 120))


def content_width(term_width=None):
    """What a listing prints is capped at 100 columns."""
    room = term_width if term_width is not None else width()
    return max(1, min(int(room), 100))


def header_line(screen, clock, term_width=None):
    """`agentkit` at the left, bold, the screen name after it, the clock at the right, both muted.

    The title gives way, never the clock: a name too wide has its first parts cut, or shed where
    under 8 cells would be left, then what is left is cut, to leave the clock and one space whole.
    """
    ascii_ = not utf8()
    room = layout_width(term_width)
    if ascii_:
        clock = clock.encode("ascii", "backslashreplace").decode()
    if room <= cells(clock):
        return styled(cut(clock, room), "muted")
    sep = " - " if ascii_ else " · "
    parts = ["agentkit", *(screen.split(" · ") if screen else [])]
    if ascii_:
        parts = [part.encode("ascii", "backslashreplace").decode() for part in parts]
    while len(parts) > 2 and (past := cells(sep.join(parts)) + 1 + cells(clock) - room) > 0:
        left = cells(parts[1]) - past
        parts[1:2] = [cut(parts[1], left)] if left >= 8 else []
    title = cut(sep.join(parts), room - cells(clock) - 1)
    at = len(parts[0])
    return (styled(title[:at], "bold") + styled(title[at:], "muted")
            + " " * (room - cells(title) - cells(clock)) + styled(clock, "muted"))


def rule_line(term_width=None, filled=0, said=""):
    """One rule in the border's colour the width of the layout, the `filled` part of it (0 to 1) from the left in
    the accent: how far `ak`'s own update has got.  That part is drawn heavy (`━`, or `=` without
    UTF-8), so it reads where there is no colour to fill it with.  `said` stands on it, dim, where
    a page has no line for what it hides (menu.page_rule)."""
    room = layout_width(term_width)
    done = round(room * max(0, min(1, filled)))
    full, empty = "━─" if utf8() else "=-"
    if said:
        said = cut(said, room - 4, spaced=True)
        return (styled(empty * 2, "border") + styled(f" {said} ", "dim")
                + styled(empty * (room - 4 - cells(said)), "border"))
    return styled(full * done, "accent") + styled(empty * (room - done), "border")


AFTER = ("→", ">")      # a key pointing right stands after its word, on the side it points to


def key_parts(text):
    """(key, word) pairs for the key line: each key dim, its word muted, a key of AFTER after
    its word (`better →`) and any other before it."""
    parts = []
    for phrase in text.split("   "):
        phrase = phrase.strip()
        if not phrase:
            continue
        head, _, last = phrase.rpartition(" ")
        key, word = (last, head) if head and last in AFTER else phrase.partition(" ")[::2]
        parts.append((key.strip(), word.strip()))
    return parts


# What every key line leads with, on every screen wherever its highlight is: the arrows move it
# -- between rows, cells and pages; then without UTF-8.
MOVE_KEYS = ("↑↓←→ move", "arrows move")
ARROWS = (("↑↓", "←→"), ("up/down", "left/right"))   # ... where each pair moves its own thing
# Their keys: words for what the arrows do, which no click presses (`key_spans`).
MOVING = {*(text.split()[0] for text in MOVE_KEYS), *ARROWS[0], *ARROWS[1]}


def keys(*rest, space=None, enter, move=True, tab=False, lit=None):
    """A screen's key line: MOVE_KEYS, left out where `move` is False
    as nothing moves there (a field typed in), or for words what ↑↓, then ←→, do there,
    `↑↓ move`, then on a `tab` of `c` the key to the next one, what Space does (`space`) and Enter
    does (`enter`), each left out where None, as it does nothing there, then that screen's own keys, `rest`.  Enter has no word of its own: each screen names what it does there.  Space only
    changes the highlighted thing in place -- marks it, moves the ● to it, opens its efforts --
    and a click on a mark does the same; Enter goes forward -- opens, starts, answers -- and
    flips no mark but a main row's option, which either presses (`seat_options`)."""
    ascii_ = not utf8()
    # the light is on what stands over the page; `lit` False says the line as with it on the page
    if OVER.lit() if lit is None else lit:
        space, enter, move = None, "open", True
    named = ([MOVE_KEYS[ascii_]] if move is True else
             [f"{arrows} {word}" for arrows, word in zip(ARROWS[ascii_], move or ())])
    after_move = len(named)
    named += [f"{'space' if ascii_ else '␣'} {space}"] if space else []
    named += [f"{'enter' if ascii_ else '⏎'} {enter}"] if enter else []
    line = "   ".join((*named, *rest))
    if tab and OVER.tab:
        named.insert(after_move, "tab next tab")
        more = "   ".join((*named, *rest))
        if len(key_line(more)) == len(key_line(line)) or not OVER.drawn()[0]:
            return more     # where it takes no line more, or nothing else says so, no tab drawn
    return line


def key_line(text, term_width=None, first=None):
    """The key line: each key dim, its word muted, wrapped to the layout; `first`, drawn as it
    is, the item in front of them."""
    room = layout_width(term_width) - 2
    rendered = [first] if first else []
    for key, word in key_parts(text):
        dim, word = styled(key, "dim"), styled(word, "muted")
        rendered.append(dim if not word else f"{word} {dim}" if key in AFTER else f"{dim} {word}")
    lines, line = [], ""
    for piece in rendered:
        join = "   " + piece if line else piece
        if line and cells(line + "   " + piece) > room:
            lines.append(line)
            line = piece
        else:
            line = line + join if line else piece
    if line:
        lines.append(line)
    return ["  " + line for line in lines]


NO_PLAN = "no plan yet"     # a working seat's count where it has no plan (`plan_bar`)


def plan_progress(done, total):
    total = max(0, int(total or 0))
    done = max(0, min(int(done or 0), total))
    return (f"{done} of {total}", done / total) if total else (NO_PLAN, 0)


def plan_bar(done, total, room=8, least=8, word="working", tmux=False):
    return counted_line(*plan_progress(done, total), room, least, word, tmux)


def counted_line(count, share, room, least, word, tmux):
    """A line of at least `least` cells and its count in `room` cells, the count alone if none fit."""
    size = max(least, room - cells(count) - 1)
    said = f"#[fg=#{colour('muted', tmux)}]{count}#[default]" if tmux else styled(count, "muted")
    return said if size < 1 else share_line(share, size, word, tmux) + f" {said}"


def share_parts(share, size):
    """A bar `size` cells long, `share` of it (0 to 1) full, uncoloured: its full part, heavy `━`
    with a half cell `╸` where the share ends inside one, and its empty rest, thin `─`; without
    UTF-8 `===` and `---`.  Every bar is this line, which a terminal draws itself, alike in any
    one: a seat's progress (`share_line`) and a subscription's meter (menu.usage_lines), the
    owner's pick of 10 Nov 2026."""
    full, half, empty = "━╸─" if utf8() else "=--"
    halves = round(2 * size * share) if utf8() else 2 * round(size * share)
    return full * (halves // 2) + half * (halves % 2), empty * (size - (halves + 1) // 2)


def share_line(share, size, word="working", tmux=False):
    """The bar (`share_parts`) its full part in `word`'s colour, the rest in the border's.  `tmux` draws it
    as a tmux format, a seat's bar's (`colour`)."""
    cells, rest = share_parts(share, size)
    if tmux:
        return "".join(f"#[fg=#{colour(kind, tmux)}]{text}"
                       for kind, text in ((word, cells), ("border", rest)) if text) + "#[default]"
    if colour_depth() <= 8:   # nothing breathes there
        return styled(cells, word) + styled(rest, "border")
    # a cell at a time, so the tip is found to breathe (`menu.tips`)
    return "".join(styled(char, word) for char in cells) + styled(rest, "border")


def toggle(mark, width, kind=None, lit=False):
    """A mark -- `●` and its open `○` for one of several and for a switch that says its word,
    `■` and `□` where any may be on -- in its column `width` cells wide, the one way a screen
    draws one and its frames move it (motion.toggled): ` ■ ` from the column's middle in `kind`,
    the accent where it is on and dim where it is off, and where the keys are, `lit`, its whole
    column lit (`selected`), set or not, bracketed `[■]` where there is no colour to light it."""
    size = cells(mark) + 2
    shown, lead = f" {mark} ", (width - size) // 2
    if lit and not colour_depth():
        shown = f"[{mark}]"
    drawn = " " * lead + (styled(shown, kind) if kind else shown) + " " * (width - lead - size)
    return selected(drawn, 1, width) if lit else drawn


ESC = "\x1b"   # what Esc alone reads as: the single byte with nothing after it


def is_esc(answer):
    """A lone Esc reads as going back, on every screen and at every question."""
    return answer == ESC


def is_sequence(answer):
    """An arrow key or other escape sequence is not Esc, and not a key either.

    `readline` delivers both as text -- Esc+Enter reads as the single byte, a key
    that sends more bytes reads longer -- so the distinction is what follows it.
    """
    return isinstance(answer, str) and answer.startswith(ESC) and answer != ESC


def top():
    """The screen row a frame's body starts on: under its header and rule, or the first in a BOX."""
    return (1 if BOX else 3) + len(OVER.drawn()[0])     # and under what stands OVER it


def frame(name, body=(), keyline="esc back", filled=0, places=None, drawn=None, first=None, said="",
          waits=0, more=""):
    """One sub-screen in the shared frame: the landed docs/cli-design.md chrome,
    then the caller's prompt.

    Built on header_line, rule_line and key_line over layout_width -- never
    re-implemented per screen -- so a sub-screen keeps the menu's widths (capped
    at 120) and its keys read exactly like the menu's, with `esc back` last. The
    body sits between the rule and the blank line; the caller reads the prompt,
    so every screen ends the same way.  Over a screen read with the keys it is written over
    in place, the way the menu is (`show`).  `filled` and `said` are the rule's (rule_line).  `places`
    are what is where on the body, {its line, from 0: (what, [(first, last, cell)])}: the
    screen's spots (`under`), the key line's items among them, are what it returns.  `drawn` is
    a clock's on the screen read with the keys (`show`).  `first` leads the key line (`key_line`),
    `more` is on the blank line over it, what of a page is out of view (`menu.page_more`).
    The last `waits` lines of the body say what is waited on, and are none of the page (`page_up`):
    under one that stands with no key line they are in that line's place, no blank under them.
    In a BOX the body is all of it, from the first row (`top`), and what is past its last is cut,
    as a line more would scroll the screen from under what a click is read on.
    """
    global _NAME, _BODY
    keys = key_line(keyline, first=first)
    _NAME = name if keys else _NAME     # one reading no key is a wait over the screen (`named`)
    spots = {top() + line: place for line, place in (places or {}).items()}
    body = [*OVER.drawn()[0], *body]
    _BODY = len(body) - waits
    lines = [header_line(name, time.strftime("%H:%M")), rule_line(filled=filled, said=said), *body,
             *[more] * bool(keys or not (waits and _BODY)), *keys]
    lines = body[:height()] if BOX else lines
    spots.update({} if BOX else key_spots(keys, 4 + len(body)))
    if taken():
        show(lines, spots, drawn, name)
        return spots
    if (sys.stdout.isatty() and os.environ.get("TERM", "dumb") != "dumb"
            and "NO_COLOR" not in os.environ):
        print("\033[2J\033[H", end="")
    for line in lit(lines, spots):      # kept as drawn, what a click is read against (`under`)
        print(line)
    return spots


_HALF_TYPED = b""   # what a bounded wait had to take off a pipe before it knew where the line ended


def _own_stdin():
    """The descriptor this process reads itself, or None when the line is `input()`'s to take.

    Only a stdin with no descriptor at all -- a StringIO under a test -- is `input()`'s, for
    want of anything else to read.  A pipe, a file or a terminal is read here, byte by byte, and
    nowhere else: Python's buffer would happily swallow the *next* answer along with this one,
    and a line stranded in it is invisible to `select` and lost to the screen waiting for it.
    A terminal is no exception: its line discipline, switched back on under keys the menu had
    not read yet, hands them all over in one read, and a key held in Python's buffer is one the
    menu never sees.  Its echo and its line editing are the line discipline's, not `input()`'s.
    """
    try:
        return sys.stdin.fileno()
    except (OSError, ValueError):
        return None


def readline(prompt=""):
    """One line from stdin, or None at its end; the prompt goes up first either way.

    The one place a line is taken off stdin, so the menu's bounded wait and every question
    under it read the same stdin one after another with nothing stranded between them.

    The gathering is in bytes and the decoding is here, once the line is whole: half of an
    `é` is not a character, and decoding a byte at a time would turn a `café` typed into a
    pipe into `caf??` on its way to a project's name.

    A mouse report is never part of a line: one reaches a keyboard's line when the menu gave
    the terminal over in the middle of a click (`Keyboard.give`), however late it comes.

    While a `Keyboard` has the terminal there are no lines: the answer is typed into `field`,
    a key at a time.
    """
    global _HALF_TYPED
    if taken():
        return field(prompt)
    keyboard = _own_stdin()
    if keyboard is None:
        half, _HALF_TYPED = _HALF_TYPED.decode("utf-8", "replace"), b""
        try:      # anything a wait took without finding its newline is still this line's
            return half + input(prompt)
        except EOFError:
            return half or None
    sys.stdout.write(prompt)
    sys.stdout.flush()
    while b"\n" not in _HALF_TYPED:
        byte = _byte(keyboard)    # Esc may have put the first byte of this line back
        if not byte:
            line, _HALF_TYPED = _HALF_TYPED, b""
            return _REPORT.sub("", line.decode("utf-8", "replace")) or None
        _HALF_TYPED += byte
    line, _, _HALF_TYPED = _HALF_TYPED.partition(b"\n")
    return _REPORT.sub("", line.decode("utf-8", "replace"))


def _wakes(wake):
    """The descriptors a wait's `wake` names: none, one, or each of a tuple or list of them, so
    one wait can come round for a menu's probe and a hub's at once."""
    if wake is None:
        return ()
    if isinstance(wake, (tuple, list)):
        return [end for end in wake if end is not None]
    return [wake]


def wait_line(timeout, wake=None):
    """Wait up to `timeout` seconds for a whole line to be there, on a stdin that is no terminal.

    A pipe hands over whatever has been written, and a writer that stops mid-line must not be
    able to stop the menu's clock -- so the line is gathered a byte at a time with the
    deadline checked between them, and what the clock interrupts stays in `_HALF_TYPED` for
    the next wait and for `readline` after it -- as bytes, because a multibyte character the
    clock lands in the middle of is still that character.  Nothing typed is ever lost, and
    nothing is taken beyond the line's end, which is what leaves the next answer for whoever
    asks next.

    True once there is a line to read (or stdin has ended, which `readline` answers with
    None), False when the clock ran out first and the caller should come round again.
    """
    global _HALF_TYPED
    keyboard = _own_stdin()
    deadline = time.monotonic() + timeout
    watching = [keyboard, *_wakes(wake)]
    while b"\n" not in _HALF_TYPED:
        left = deadline - time.monotonic()
        if left <= 0 or (not _KEYED and keyboard not in select.select(watching, [], [], left)[0]):
            return False
        byte = _byte(keyboard)
        if not byte:
            return True            # end of input, which is how a script goes back
        _HALF_TYPED += byte
    return True


class Key(namedtuple("Key", "name char col row notches", defaults=("", 0, 0, 1))):
    """One key off a keyboard read a key at a time: `name` says which.

    up, down, left, right, home, end, enter, esc, backspace, tab, space; `char`, the one that
    carries a character; `click`, a left click at `col` and `row`, counted from 1 the way the
    terminal counts them, read when the button comes up; `point`, the pointer moved to `col` and
    `row`, a button down or not; `wheel-up` and `wheel-down`, `notches` of it (`wheel-side` is
    none); `eof`, a keyboard that is gone or ^D; and `other` for a sequence no screen asks about.
    """
    __slots__ = ()


class Spot(namedtuple("Spot", "what cell first last name", defaults=(None, None, 0, 0, None))):
    """What a click or the pointer is on (`under`): `what`, the row's -- a seat, a model's row, a
    choice -- or None off every row and on the key line; `cell`, the one of that row whose
    columns `first` to `last` hold it -- a mark, an arrow, a key-line item -- or None; `name`,
    what a cell its page numbers is, where the page says (table.laid).  A cell that is a tuple --
    a state word, a usage row, a provider's name -- is never lit (`lit`): its screen lights it
    where a click on it acts, as on a meter (menu.meter_spots)."""
    __slots__ = ()


# The alternate screen, the cursor hidden, and the pointer -- clicks, the wheel and every move,
# any-event tracking (1003) -- reported in SGR form (1006); and all of it undone, in reverse.
TAKE = "\033[?1049h\033[?25l\033[?1003h\033[?1006h"
GIVE = "\033[?1006l\033[?1003l\033[?25h\033[?1049l"
# A synchronized update: a terminal that has it goes on showing what it showed until RELEASE or
# its own limit (Ghostty's is a second); any other ignores both, tmux 3.5a for a pane too.
HOLD, RELEASE = "\033[?2026h", "\033[?2026l"
CLICK = 2.0        # the longest the screen stands still for a button to come up (`_click`)
MEANT = 0.5        # how long what a draw puts under a still pointer takes no click (`_rest`)
FRAME = "AK_MENU_FRAME"   # the descriptor a menu starting itself again leaves its last frame on
_TAKEN = None      # the Keyboard that has the terminal now, or None
_GIVEN = False     # one gave it back, and no screen is ak's: what is written keeps its colours
_KEYED = b""       # what a keyboard sent past the key it was read for, or while `sense` asked
_WAIT_BYTES = None  # bytes decoded inside `waiting_input`, None on a screen that scrolls
_ASKED = False     # a resize or a return from ^Z asked for a draw (`asked_again`)
_RESIZES = 0       # ... how many were read so far: one between two draws is told (`put_back`)
_STALE = False     # one read, the terminal taken or a draw held back since the last (`as_drawn`)
_POINTER = None    # where the pointer is, a `point` or a click; None until it moves, after a key
_AWAY = False      # ... on no row of a screen that has rows: the keys' highlight not drawn
_KEEP = False      # the screen up keeps a row lit when the pointer leaves its rows (`keep_lit`)
_CARD = False      # a card asks (`confirm`): the highlight is its answers', not its screen's
_UNSEEN = False    # the key read last was pressed while it was (`unseen`)
_NAME = ""         # the screen whose keys are read (`named`)
_CTRL_D = "eof"    # a typed ^D normally ends input, except during an `esc_wait`
_SPOTS = {}        # what the screen up has where (`lit`), the pointer read against it
_SPOT_WIDTH = 0    # its whole rows keep their drawn width until a resize is drawn
_SHOWN = []        # ... its lines as drawn, and with the pointer's light (`relight`)
_PAINTED = []
_OVER = []         # ... and what frames wrote on it since, (row, column, its cells, text) in order
_POINTED = Spot()  # ... the `Spot` it was on when its move or click was last answered
TICK = 10.0        # the longest any row goes unwritten: a stray write, a child's, heals by then;
                   # on motion's clock (`motion.moment`), so a key holding it knows each whole write
_UP = None         # while a `Keyboard` has the terminal, its rows as written, top down, None for
                   # one written over since (`over`); empty, nothing on it is known
_UP_OF, _WHOLE = None, 0.0     # ... the screen and theme they are of, and when all went last
_MOVED = 0.0       # when a move of the pointer was last answered
_POINTER_AT = 0.0  # when any move or click of the pointer was last read
_RESTS = None      # the move or click the pointer rests since, on any screen; None after a key (`_rest`)
_LAID = None, -math.inf     # ... what it is on there, and when a draw put that in another's place
_PAGE, _ROWS = object(), {}     # the screen up, one a call (`clicks_its_own`), and its `rows_are`
_BODY = 0          # how many lines the page of the last `frame` has (`page_up`)
_HELD = None       # a move read and not answered yet, and when the first of them was
_NEXT = None       # a key read past a move, answered after it, and what it was on
_REPORT = re.compile(r"\x1b\[<\d+;\d+;\d+[Mm]")   # a mouse report, as mode 1006 sends one


def taken():
    """Whether a `Keyboard` has the terminal, so keys are read one at a time and not in lines."""
    return _TAKEN is not None


def named():
    """The name of the screen whose keys are read: the last `frame` drawn with a key line."""
    return _NAME


def away(page=True):
    """Whether the screen up draws no row or cell the keys' highlight is on: the pointer is off its
    rows (`off_rows`), or a card asks on it (`confirm`), its answers having it until it closes."""
    return _AWAY or _CARD or page and bool(OVER.lit())      # or what stands OVER its page has it


def off_rows():
    """Whether the pointer moved off every row of the screen up -- onto a key-line item, a header
    or blank space -- which lost the keys' highlight when it left: a key brings it back where it
    was, the keys going on from there.  Never while a card asks (`confirm`): the pointer leaving
    its answers moves nothing of the screen under it, so they stay where they were."""
    return away() and not _CARD


def unseen():
    """Whether the key read last was pressed while the pointer was off every row (`off_rows`), and
    is no click on a row, which names its own: a key acting on what the highlight is on then only
    brings it back -- Enter and space, typed or clicked on the key line, which `read_key` answers
    as a draw, and a screen's own, such as the past screen's `x`."""
    return _UNSEEN


def keep_lit(on=True):
    """Whether the screen up keeps a row lit when the pointer moves off every row: a page that
    draws what is the lit row's own (`settings_page.show`) has that only while a row is
    lit, so leaving its rows neither hides the highlight (`away`, `off_rows`) nor makes the next
    key spend a press bringing it back (`unseen`)."""
    global _KEEP, _AWAY, _POINTER
    if _KEEP != bool(on) and _POINTED.what is None:
        _POINTER = None     # its key-line item does another thing now: unlit till it moves
    _KEEP = bool(on)
    if _KEEP:
        _AWAY = False


def asked_again():
    """Whether a resize or a return from ^Z asked for a draw since this was last asked.

    `read_key` answers one with the same None a wait that ran out gets; a screen drawing only
    some cells on its own clock (`menu.moving`) asks this, or it would draw them where they were.
    """
    global _ASKED
    asked, _ASKED = _ASKED, False
    return asked


def as_drawn():
    """Whether the terminal still shows the last draw (`written`): no resize or return from ^Z
    read since (`read_key`, `resized`), even one back to the size it was, not taken since
    (`Keyboard.take`), onto a blank screen, and no draw held back since (`show`), whose lines
    `on_screen` reads though they were never written.  A wake still unread in the pipe is
    `resized`'s."""
    return not _STALE


def resized(timeout=0):
    """Wait up to `timeout` seconds for a resize or a return from ^Z, reading no key; True once
    one has arrived, clearing `_UP` so the next draw writes whole."""
    global _UP, _RESIZES, _STALE
    if asked_again():
        _UP = _UP and []
        return True
    again = _TAKEN.again[0] if _TAKEN is not None and _TAKEN.again else None
    if not isinstance(again, int):
        if timeout > 0:
            motion.time.sleep(timeout)
        return asked_again()
    if select.select([again], [], [], max(0, timeout))[0]:
        _UP, _RESIZES, _STALE = _UP and [], _RESIZES + 1, True
        try:
            os.read(again, 4096)
        except OSError:
            pass
        return True
    return False


def sent(timeout=0):
    """Wait up to `timeout` seconds for a key or a resize, reading neither: True once one is in,
    so a key held down goes at its own pace and a resize ends a wait at once (menu.blink)."""
    ready = [_TAKEN.fd, *(_TAKEN.again or ())[:1]] if _TAKEN else []
    return bool(_KEYED or select.select(ready, [], [], max(0, timeout))[0])


class Keyboard:
    """The terminal, a key at a time while the main menu waits on it, and whole again otherwise.

    On a terminal -- stdin and stdout both, and a TERM that is not `dumb` -- `take` switches off
    the line discipline's gathering and its echo (cbreak: ^C still interrupts), moves to the
    alternate screen, hides the cursor and asks for clicks, so a key acts the moment it is
    pressed and no redraw can wipe, merge or drop one.  `give` undoes all of it, down to the
    very attributes `take` found, and the menu gives before anything else touches the terminal:
    a session, `ak update`, a sub-screen that reads a line.  A signal gives it back as well --
    a kill, a hang-up, ^\\, and ^Z, which takes it again on `fg` -- and a resize asks for a draw.
    Anything else -- a pipe, a file, the smoke suite, a test's StringIO -- is never taken, and
    the menu reads it a line at a time, as it always has.
    """

    def __init__(self, screen=True):
        self.fd = self.out = self.saved = None
        # With `screen` off only the keys are taken: what is on the screen stays, and so does
        # the cursor, which `give` shows again after a `field` hid it.
        self.sequences = (TAKE, GIVE) if screen else ("", "\033[?25h")
        self.kept = {}           # the signal handlers `take` stood in for, for `give` to put back
        self.woke = None         # ... and the wakeup descriptor (`_handle`)
        self.again = None        # a pipe a signal or a return from ^Z writes to: draw again
        try:
            if (sys.stdin.isatty() and sys.stdout.isatty()
                    and os.environ.get("TERM", "dumb") != "dumb"):
                termios.tcgetattr(sys.stdin.fileno())
                self.fd, self.out = sys.stdin.fileno(), sys.stdout.fileno()
        except (OSError, ValueError, termios.error):
            self.fd = self.out = None
        if self.fd is not None:
            self.again = os.pipe()
            for end in self.again:
                os.set_blocking(end, False)

    def take(self):
        """Keys one at a time from here on; True when there is a terminal to take at all."""
        global _TAKEN, _UP, _GIVEN, _STALE
        if self.fd is None:
            return False
        if _TAKEN is self:
            return True
        self.saved = termios.tcgetattr(self.fd)
        _TAKEN, _UP = self, []   # before anything changes, so a signal from here on gives it back
        _STALE = True            # what was up is no longer there (`as_drawn`)
        _GIVEN = not self.sequences[0]
        self._handle()
        attrs = termios.tcgetattr(self.fd)
        attrs[3] &= ~(termios.ICANON | termios.ECHO)
        attrs[6][termios.VMIN], attrs[6][termios.VTIME] = 1, 0
        termios.tcsetattr(self.fd, termios.TCSADRAIN, attrs)
        self._send(self.sequences[0])
        return True

    def give(self, held=False):
        """The terminal back exactly as `take` found it: its attributes, its screen, its cursor.

        Nothing past the key that gives it is read, so what he typed after that key is there
        for whoever takes the terminal.  A button still down comes up as no click: the rest of
        it reaches a line `readline` drops it from, or a session's tmux, which reads it as the
        mouse report it is, or the menu again, which never saw that button go down.

        With `held`, for a program about to take it again, none of this shows until that program
        ends the hold (HOLD).  Without, any hold is ended, so a notice or a crash in a program
        started under one shows at once.
        """
        global _TAKEN, _POINTER, _AWAY, _HELD, _UP, _GIVEN, _KEEP, _RESTS
        if _TAKEN is not self:
            return
        self._send(HOLD + self.sequences[1] if held else self.sequences[1] + RELEASE)
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)
        _TAKEN, _POINTER, _AWAY, _HELD, _UP, _KEEP = None, None, False, None, None, False
        _RESTS = None
        _GIVEN = True
        for number, handler in self.kept.items():
            signals.signal(number, handler)
        self.kept = {}
        if self.woke is not None:
            signals.set_wakeup_fd(self.woke)
            self.woke = None

    def close(self):
        self.give()
        for end in self.again or ():
            os.close(end)
        self.again = None

    def _send(self, text):
        try:
            sys.stdout.flush()   # what the screen was sent before this goes out before it
        except (OSError, ValueError, RuntimeError):
            pass                 # a signal landed inside a write; the sequence still goes out
        try:
            os.write(self.out, text.encode())
        except OSError:
            pass

    def _handle(self):
        """Stand in for the signals that would leave the terminal taken; only where nobody else has.
        Each signal handled writes its number to `again` as it lands (set_wakeup_fd), so a resize
        is a draw asked for even where its Python handler runs late -- landing on another thread,
        or just before a wait's select -- and that handler does nothing.  A full pipe already
        asks for one, so a write it refuses is no error to print over the screen."""
        if threading.current_thread() is not threading.main_thread():
            return
        self.woke = signals.set_wakeup_fd(self.again[1], warn_on_full_buffer=False)
        for name, handler in (("SIGTERM", self._end), ("SIGHUP", self._end),
                              ("SIGQUIT", self._end), ("SIGTSTP", self._stop),
                              ("SIGWINCH", lambda *_: None)):
            number = getattr(signals, name, None)
            if number is not None and signals.getsignal(number) == signals.SIG_DFL:
                self.kept[number] = signals.signal(number, handler)

    def _end(self, number, frame):
        self.give()                        # which puts the default back, so this ends us
        os.kill(os.getpid(), number)

    def _stop(self, number, frame):
        self.give()
        os.kill(os.getpid(), number)       # stopped here until `fg`
        self.take()
        try:
            os.write(self.again[1], b".")  # drawn again, as on a resize
        except OSError:
            pass


def hand_on():
    """What to add to the environment for the program an exec makes of this one to write the frame
    up as it takes the terminal (`_last_frame`): plain bytes, as another version of the code reads
    them, under what it was drawn for (`_drawn_for`).  A frame not handed on is only an empty
    screen a moment longer: {} then, and where a resize or a return from ^Z has asked for a draw
    not yet made, whether read (`read_key`) or not: what is up is not laid out for the size there
    is.  The size is read first, as a resize after the look is the new program's to find."""
    try:
        drawn = _drawn_for(_UP_OF[1:]) if _UP_OF else ""
        if not _UP or not drawn or select.select([_TAKEN.again[0]], [], [], 0)[0]:
            return {}
        return warm.cross(FRAME, "\n".join([drawn, *_PAINTED]).encode())
    except Exception:
        return {}


def _drawn_for(shades=None):
    """What a frame up is drawn for: the terminal's size, and its answer (`sense`), or where it
    gave none, the theme and background colour its rows were drawn in (`_UP_OF`), which pick
    every role's shade; so a frame drawn for another kept tint, or one an older release handed
    on with no answer, never goes up, while one handed on with a matching answer still does."""
    if _BACKGROUND:
        return f"{width()} {height()} {_BACKGROUND}"
    shade, back = (theme(), colour("background")) if shades is None else shades
    return f"{width()} {height()} {shade} {back}"


def _last_frame():
    """The frame the program before this exec left up (`hand_on`), ending its hold: what the
    terminal holds is only known once the first `written` has written every row, in an update of
    its own.  Written where the terminal is still the one it was drawn for, else that first frame
    ends the hold."""
    try:
        drawn, *rows = (warm.crossed(FRAME) or b"").decode().split("\n")
        if drawn == _drawn_for():
            sys.stdout.write(_differing(enumerate(rows, 1)) + RELEASE)
            sys.stdout.flush()
    except (OSError, ValueError, RuntimeError):
        pass                 # nothing here stops a start: the first frame ends the hold


def _weigh(raw):
    """(theme, rgb, look) for an OSC 11 answer's body `raw`, or None where it names no colour."""
    colour = _COLOUR.match(raw)
    if not colour:
        return None
    red, green, blue = [int(part, 16) / (16 ** len(part) - 1) for part in colour.groups()]
    shade = theme_of(red, green, blue)
    rgb = bytes(round(c * 255) for c in (red, green, blue)).hex()
    return shade, rgb, reads.look(rgb, shade)


def sense():
    """What the terminal is, asked once per menu start on a keyboard `Keyboard.take` has taken.

    True colour where COLORTERM does not say so: inside tmux, when its client has the `RGB`
    (or `Tc`) feature -- tmux and ssh both drop COLORTERM on the way in.  And whether the
    background is light, from the terminal's answer to OSC 11 within a second, kept (`_keep`); no
    answer by then is the kept one.  Its attributes are asked for after it (DA1), which every
    terminal answers, and answers in turn: once they are in, an OSC 11 answer not in before them
    is none, so a terminal that never answers it costs no wait.  The answers are read here and
    never as keys: anything typed while they were awaited is kept for
    `read_key`, and one that comes later is `_sequence`'s.  Then the frame a restart left up goes
    back up where it was drawn for what it found (`_last_frame`), the hold it was given back under
    hiding the wait.  LOOK is the look on the background it answered, where it reads
    (`reads.look`).
    """
    global _RGB, THEME, _BACKGROUND, LOOK, _ANSWERED, _NOTED
    features = ""
    if os.environ.get("TMUX"):
        try:
            features = subprocess.run([guard.real("tmux"), "display", "-p",
                                       "#{client_termfeatures}"],
                                      stdin=subprocess.DEVNULL, capture_output=True,
                                      text=True, timeout=1).stdout
        except (OSError, subprocess.SubprocessError):
            pass
    _RGB = bool({"RGB", "Tc"} & set(features.strip().split(",")))
    heard = _ask()
    _BACKGROUND = ""
    THEME = LOOK = None
    _ANSWERED, _NOTED = False, None
    if weighed := _weigh(heard):
        _BACKGROUND = heard.decode(errors="replace")
        THEME, rgb, LOOK = weighed
        _ANSWERED = True
        _keep(THEME, rgb)
    _last_frame()


def _ask():
    """The terminal's answer to OSC 11, its body, b"" where it gave none, asked as `sense` says."""
    global _KEYED, _ASKED_AT
    fd = sys.stdin.fileno()
    _ASKED_AT = time.monotonic()
    os.write(sys.stdout.fileno(), _OSC11 + b"\033[c")
    heard, until = b"", time.monotonic() + 1     # a busy host takes most of one to pass it on
    while not _ATTRIBUTES.search(heard):
        left = until - time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]:
            break
        byte = os.read(fd, 1)
        if not byte:
            break
        heard += byte
    found = _ANSWER.search(heard)
    rest = heard[:found.start()] + heard[found.end():] if found else heard
    _KEYED = _ATTRIBUTES.sub(b"", rest, count=1) + _KEYED
    return found.group(1) if found else b""


def follow(ask=False):
    """Apply any OSC 11 colour noted since (`_sequence`) and, with `ask`, ask again once the
    last question (`sense` or `follow`) is `TICK` old on `time.monotonic()`.

    Called before `menu.loop` draws the ak screen on a keyboard it has taken: where the noted
    colour changes what a screen is drawn in (the shades, or where the look reads, the
    background, highlight or border), everything `sense` sets from an answer is set, `_UP` is
    cleared so that draw is whole, and True is returned so nothing on it is news.  A terminal
    that did not answer the start is asked nothing more.

    Only the ak screen and `c` ask; any other page takes the colour once it is left for one.
    The owner, 6 Dec 2026, dropped every page asking ("as you recommend"): asked from a page,
    an answer either reaches the program a key there opens or, waited for, takes the keys
    typed meanwhile from it -- two attempts found no third way.
    """
    global THEME, _BACKGROUND, LOOK, _NOTED, _UP, _ASKED_AT
    noted, _NOTED, changed = _NOTED, None, False
    if noted is not None and (weighed := _weigh(noted)):
        shade, rgb, look = weighed
        if (shade, look) != (theme(), LOOK):
            _BACKGROUND, THEME, LOOK = noted.decode(errors="replace"), shade, look
            _keep(THEME, rgb)
            _UP = _UP and []
            changed = True
    if ask and _ANSWERED and (now := time.monotonic()) - _ASKED_AT >= TICK:
        # OSC 11 alone (no DA1) and nothing waited for: an answer that comes once the terminal
        # has been given on (a key pressed within the answer's own delay) is the next program's
        # to read, and a terminal that answered the start and stops answering is asked on.
        _ASKED_AT = now
        try:
            sys.stdout.flush()
            os.write(sys.stdout.fileno(), _OSC11)
        except (OSError, ValueError, RuntimeError):
            pass
    return changed


def _keep(theme, rgb):
    """The terminal's answer kept in a file for what cannot ask, `light ffffff`: the word of the
    `theme` it fits (`kept`), and its colour, `rgb`.  Moved in whole from a file of its own,
    so menus keeping theirs at once each leave a whole one."""
    part = None
    try:
        for place in (os.path.dirname(config.STATE), config.STATE):   # owner-only: ensure_dirs
            os.makedirs(place, mode=0o700, exist_ok=True)
        handle, part = tempfile.mkstemp(dir=config.STATE, prefix=f".{KEPT}-")     # 0600
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(f"{'light' if theme == WHITE else 'dark'} {rgb}\n")
        os.replace(part, os.path.join(config.STATE, KEPT))
    except OSError:          # nothing kept: what cannot ask stays in the one kept before
        if part:
            try:
                os.unlink(part)
            except OSError:
                pass


@contextmanager
def waiting_input():
    """Read one report at a time. Iterate the queued keys when the wait finishes."""
    global _HELD
    with _single_reports():
        try:
            yield queued_keys()
        finally:
            _HELD = None


@contextmanager
def _single_reports():
    """Return control between reports, counting the bytes needed to finish each one."""
    global _WAIT_BYTES
    was, _WAIT_BYTES = _WAIT_BYTES, 0
    try:
        yield
    finally:
        _WAIT_BYTES = was


def _byte(fd, wait=None):
    """The next byte the keyboard sent: one already read, else one sent within `wait` seconds."""
    global _KEYED, _WAIT_BYTES
    if not _KEYED:
        if wait is not None and not select.select([fd], [], [], wait)[0]:
            return b""
        with suppress(OSError):     # a terminal just gone, for the moment before it reads as ended
            _KEYED = os.read(fd, 1)
    byte, _KEYED = _KEYED[:1], _KEYED[1:]
    if _WAIT_BYTES is not None:
        _WAIT_BYTES += len(byte)
    return byte


def _click(key, fd):
    """The click that `key`, the left button going down, begins, read until the button is up.
    Nothing is drawn meanwhile, so it acts on what was there when the button went down.  Let go
    on another spot or held for CLICK it is none: the pointer's last move meanwhile, or no key.
    One begun within MEANT of a draw that put what it is on there (`_rest`) is the pointer's move
    onto that: a double click's second press, or one meant for what stood there before.
    Any other key ends it and is the one read, on that same draw."""
    global _HELD, _POINTER
    at = Key("answer")
    while True:
        if key.name == "press":
            press, until = key, time.monotonic() + CLICK
            early = _thing(key) == _LAID[0] and 0 <= motion.moment() - _LAID[1] < MEANT
        elif key.name == "release":
            if under(key, _SPOTS)[:2] != under(press, _SPOTS)[:2]:
                return at
            if early:
                _POINTER = None      # told, though what is there now may have the last's number
            return key._replace(name="point" if early else "click")
        elif key.name == "point":
            at = key
        elif key.name != "answer":
            _HELD = None     # even a move just before the press must not redraw before this key
            return key
        left = max(0, until - time.monotonic())
        if not _KEYED and not select.select([fd], [], [], left)[0]:
            return at
        key = _key(fd)


def read_key(timeout=None, wake=None):
    """The next key off a taken keyboard, or None when `timeout` seconds pass, when a `wake`
    (`_wakes`) has something to read, or when the screen wants drawing again (a resize, a return
    from ^Z).

    A key is read a byte at a time and made of as few bytes as it takes, so it leaves nothing
    behind for a screen that reads a line after it.  An Esc alone is told from the start of a
    sequence by what was sent with it: a terminal writes a key's whole sequence at once, so the
    rest is already there when its Esc is read, and a lone Esc is answered without waiting for
    more, as crossterm and Bubble Tea answer it.  A click is read whole, the button down and up
    again (`_click`), whatever `timeout` and `wake` say meanwhile, so no draw comes between and
    what it opens is never handed the rest of it.  What a draw has just put under the pointer in
    another's place it only lights: so the second press of a double click never answers what the
    first one asked, nor picks what came in as the button went down.

    The pointer is answered, `point`, only once it is on another spot of the screen up than it
    was when that was drawn (`lit`): another row, another cell, off what it was on, or off rows
    a draw since gave a screen that had none (`_off`); a move within one is only kept for the
    next draw (`pointer`), keeping to `timeout` however long the pointer goes on.  A move is
    answered once a frame of the clock's (motion.FRAME) is due since the last, and once what was
    sent after it is read through to where the pointer ended, or a frame after the first of them,
    whichever is sooner, however soon the read's own time runs out: a flood of moves is one draw,
    never a draw each.  One that is not due when nothing more is sent is answered by a read after
    it; a key read past one, next, but a click on the cell the pointer is on, if it is one that is
    lit (`lit`), at once, and any other only where that draw left what it was on.  Every other key
    but a click on nothing hands the highlight to the keys, so the pointer lights nothing until it
    moves again, and Enter or space -- a click on its key-line item too -- while the pointer is on
    no row (`away`) only brings it back, answered as a draw.
    """
    global _ASKED, _POINTER, _POINTED, _MOVED, _POINTER_AT, _NEXT, _HELD, _AWAY, _UNSEEN, _UP
    global _RESIZES, _STALE
    _rest()
    OVER.read = None      # the next draw reads the meters anew
    (key, on), _NEXT = _NEXT or (None, None), None
    if key is not None and key.name == "click" and _thing(key) != on:
        # the draw of the move before it put something else there: the pointer's move onto that
        key, _HELD = None, (key._replace(name="point"), time.monotonic())
    fd = sys.stdin.fileno()
    until = None if timeout is None else time.monotonic() + timeout
    # A wait must also get a move before we read the key after it into _NEXT.
    coalesce = _WAIT_BYTES is None
    while key is None and (coalesce or _HELD is None):
        if not _KEYED:
            again = _TAKEN.again[0] if _TAKEN is not None else None
            left = None if until is None else max(0, until - time.monotonic())
            if _HELD is not None:  # nothing more is sent: answered once its frame is due
                due = max(0, _MOVED + motion.FRAME - time.monotonic())
                left = due if left is None else min(left, due)
            ready = select.select([fd, *_wakes(wake), *([again] if again is not None else [])],
                                  [], [], left)[0]
            if fd not in ready:
                if _HELD is not None and time.monotonic() >= _MOVED + motion.FRAME:
                    break
                if again is not None and again in ready:
                    _ASKED, _UP, _UNSEEN, _RESIZES, _STALE = (
                        True, _UP and [], False, _RESIZES + 1, True)
                    try:
                        os.read(again, 4096)
                    except OSError:
                        pass
                return None
        key, pointed = _key(fd), False
        if key.name == "press":
            key = _click(key, fd)
        if key.name not in ("click", "answer", "release"):     # a click once it is answered
            _rest(key)
        if coalesce and key.name.startswith("wheel"):
            key = _notches(key, fd)
        # no key at all: the terminal's, to `sense` or `follow`; the end of another screen's click
        elif key.name in ("answer", "release"):
            key = None
        elif key.name == "point":
            # nothing new only on the spot last answered with the pointer's light drawn there and
            # away as it was: a draw since may have moved another row under the still pointer,
            # lighting that row and telling the screen nothing, or given a screen its first row
            on = under(key, _SPOTS)
            moved = (_POINTER is None or on[:2] != _POINTED[:2] or on.name != _POINTED.name
                     or on[:2] != under(_POINTER, _SPOTS)[:2] or _off(on) != _AWAY)
            if not moved:
                _POINTER = key     # a resize may part what is one spot now
            _HELD, key, pointed = (
                (key, _HELD[1] if _HELD else time.monotonic()) if moved else None, None, True)
        if key is None:
            now = time.monotonic()
            if pointed:
                _POINTER_AT = now
            if _HELD is not None and now >= _HELD[1] + motion.FRAME:
                break              # a frame's worth read through: what is sent after, next
            if _HELD is None and until is not None and now >= until:
                return None        # moves within one spot keep to the read's time
        elif _HELD is not None:
            on, at = (under(which, _SPOTS)[:2] for which in (key, _HELD[0]))
            if key.name != "click" or on != at or on[1] is None or isinstance(on[1], tuple):
                key, _NEXT = None, (key, _thing(key))
                break
            _point(_HELD[0])       # a cell that acts is drawn there: no draw comes before it
            _HELD = None
    if key is None:                # the pointer's move
        (key, _), _HELD, _MOVED = _HELD, None, time.monotonic()
        _POINTER_AT = _MOVED
        _point(key)
        return key
    spot = under(key, _SPOTS) if key.name == "click" else Spot()
    if key.name == "click":
        _POINTER_AT = time.monotonic()
        _rest(key)
    _UNSEEN = _AWAY and spot.what is None     # a click on a row names its own
    if key.name == "click" and spot == Spot():
        # on nothing: one the keys hold stays theirs, so the next move takes it wherever it goes;
        # the pointer's goes out, as a move there puts it out
        if _POINTER:
            _point(key)
        return key
    _AWAY, _POINTER, _POINTED = False, key if key.name == "click" and not _UNSEEN else None, spot
    if _UNSEEN and (key.name in ("enter", "space") or spot.what is None
                    and spot.cell in ("⏎", "enter", "␣", "space")):
        _ASKED = True
        return None                # the highlight back where the keys left it, and drawn
    return key


@contextmanager
def esc_wait():
    """A job over a page with only Esc active. Its key line makes `frame` remember the job's
    title, so restore the page's for the next job. A typed ^D is just another key."""
    global _NAME, _CTRL_D
    was = _NAME, _CTRL_D
    try:
        _CTRL_D = "other"
        yield
        if taken():       # only after an answer: keys behind Back belong to the page
            drop_keys()
    finally:
        _NAME, _CTRL_D = was


@contextmanager
def no_control():
    """Turn off terminal-generated control signals (Ctrl+C, Ctrl+\\, Ctrl+Z) and software flow
    control (Ctrl+S/Ctrl+Q) while a job runs, so control keys are read as bytes and dropped
    instead of signalling the foreground process group or freezing output. Restore the terminal
    attributes on exit."""
    fd = _TAKEN.fd if _TAKEN is not None and getattr(_TAKEN, "fd", None) is not None else None
    if fd is None:
        yield
        return
    try:
        saved = termios.tcgetattr(fd)
        attrs = list(saved)
        attrs[0] &= ~termios.IXON
        attrs[3] &= ~(termios.ISIG | termios.IEXTEN)
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
    except (OSError, termios.error):
        yield
        return
    try:
        yield
    finally:
        if _TAKEN is not None and getattr(_TAKEN, "fd", None) == fd:
            try:
                termios.tcsetattr(fd, termios.TCSANOW, saved)
            except (OSError, termios.error):
                pass


QUEUE_LIMIT = 65536     # bound read-ahead when a sender keeps the keyboard readable


def queued_keys():
    """Keys queued when a wait ends, in order, so its caller can still act on Back."""
    global _HELD, _KEYED
    left, more = QUEUE_LIMIT, _TAKEN is not None
    pending = array.array("i", [0])
    while left > 0 and (_NEXT or _KEYED or more):
        visible = None
        if not (_NEXT or _KEYED):
            fd, queued = sys.stdin.fileno(), bytearray()
            # A PTY can reveal more of one write as we read, so measure before each report.
            try:
                fcntl.ioctl(fd, termios.FIONREAD, pending)
                visible = pending[0]
            except (AttributeError, OSError, ValueError):
                pass    # still bounded by QUEUE_LIMIT
            # Collect ordinary keys before decoding them, stopping at a possible Back.
            # Only the decoder may read past Esc, to finish that one report.
            while len(queued) < left and select.select([fd], [], [], 0)[0]:
                byte = os.read(fd, 1)
                if not byte:
                    break
                queued += byte
                if byte in (b"\x1b", b"\x04"):
                    break
            else:
                more = False     # keys arriving during decoding belong to the next screen
                if not queued:
                    break
            _KEYED = bytes(queued)
        with _single_reports():
            key = read_key(0)
            left -= _WAIT_BYTES  # includes the rest of a report read live
            # A wheel ending exactly at the boundary leaves a fresh swipe for the table.
            # A split report crosses it and may have keys behind its continuation.
            if _WAIT_BYTES == visible and key is not None and key.name.startswith("wheel"):
                more = False
        if key is not None:
            yield key
            if key.name == "eof":
                break
    _HELD = None


def drop_keys():
    """Discard the keys already queued on a taken keyboard, without blocking or chasing a
    continuing stream: what was typed during a wait that cannot be left never reaches the screen
    after it."""
    global _HELD, _NEXT, _KEYED
    _HELD, _NEXT, _KEYED = None, None, b""
    try:
        fd = sys.stdin.fileno()
    except (OSError, ValueError):
        return
    try:
        termios.tcflush(fd, termios.TCIFLUSH)
        return
    except (OSError, termios.error):
        pass
    try:
        pending = array.array("i", [0])
        fcntl.ioctl(fd, termios.FIONREAD, pending)
        left = pending[0]
    except (OSError, ValueError):
        try:
            left = QUEUE_LIMIT if select.select([fd], [], [], 0)[0] else 0
        except (OSError, ValueError):
            return
    while left > 0:
        try:
            chunk = os.read(fd, left)
        except OSError:
            return
        if not chunk:
            return
        left -= len(chunk)


def _point(key):
    """The pointer at `key`, a move or a click: off every row (`_off`), it puts out the
    highlight (`away`)."""
    global _POINTER, _AWAY, _POINTED
    _POINTER, _POINTED = key, under(key, _SPOTS)
    _AWAY = _off(_POINTED)


def _thing(key):
    """What `key`, a click or the pointer, is on of the screen up, as `_rest` knows it again: that
    screen, the row (`rows_are`) and its cell, by its name where it has one, a key-line item by
    its words, as one key does another thing under others, and one that only explains being the
    row; or None."""
    what, cell, first, last, name = under(key, _SPOTS)
    if what is None and cell is not None:
        cell = ANSI.sub("", columns(_SHOWN[key.row - 1], first, last)).strip()
    cell = None if isinstance(cell, tuple) else cell if name is None else name
    return None if what is cell is None else (_PAGE, _ROWS.get(what, what), cell)


def _rest(key=None):
    """Keep what the pointer rests on and since when a draw has it there (`_LAID`): asked before
    each read, of the draws since the last, and told each `key` read.  What the pointer goes to
    itself was always there, and so was what a draw with nothing there took away; a row's own
    words, come up as the pointer's coming lights it and not on a click after, are there since
    the row is; and any other key ends it: a click after one is meant."""
    global _RESTS, _LAID
    if key is not None:
        _RESTS = key if key.name in ("point", "click") else None
    now, (was, since) = _RESTS and _thing(_RESTS), _LAID
    if key is not None:
        if now != was:      # gone there: a click that does lights it, as a move does
            _RESTS, _LAID = _RESTS and _RESTS._replace(name="point"), (now, -math.inf)
    elif now not in (None, was):
        own = _RESTS.name == "point" and was == (*now[:2], None)
        _LAID = now, since if own else motion.moment()


def rows_are(names):
    """What each row of the screen up is, {its place: what it is}, on a page that knows its rows by
    their place alone: so one come in where another was is another (`_rest`).  Under None, what
    the key line's keys act on, where a press may put another there."""
    global _ROWS
    _ROWS = names


def _off(spot):
    """Whether `spot` is on no row of a screen up that has rows, lines or cells that are rows of
    their own (`under`), unless the screen keeps a row lit (`keep_lit`)."""
    return not _KEEP and spot.what is None and any(
        what is not None or any(own for _, _, _, *own in places)
        for what, places, *_ in _SPOTS.values())


def _key(fd):
    """The key the next bytes make, the left button's way down a `press` and up a `release`."""
    first = _byte(fd)
    if not first:
        return Key("eof")
    if first == b"\x1b":
        return _sequence(fd)
    named = {b"\r": "enter", b"\n": "enter", b"\t": "tab", b" ": "space",
             b"\x7f": "backspace", b"\x08": "backspace", b"\x04": _CTRL_D}
    if first in named:
        return Key(named[first])
    if first[0] < 0x20:
        return Key("other")
    raw = first
    size = 1 if first[0] < 0xc0 else 2 if first[0] < 0xe0 else 3 if first[0] < 0xf0 else 4
    while len(raw) < size:
        more = _byte(fd, 0.05)
        if not more:
            break
        raw += more
    return Key("char", raw.decode("utf-8", "replace"))


def _sequence(fd):
    """What an Esc starts: Esc itself, an arrow, a click, the wheel, `other`, or the answer a
    terminal gave `sense` too late for it to read or gave `follow`."""
    global _KEYED, _NOTED
    kind = _byte(fd, 0)            # sent with the Esc, or none: read_key says why
    if kind == b"]":               # read to its end, BEL or ST, so none of it is a key
        body = b""
        while not body.endswith((b"\x07", b"\x1b\\")):
            byte = _byte(fd, 0.05)
            if not byte:
                break
            body += byte
        if (found := _ANSWER.fullmatch(b"\x1b]" + body)) and _COLOUR.match(found.group(1)):
            _NOTED = found.group(1)
        return Key("answer")
    if kind not in (b"[", b"O"):
        _KEYED = kind + _KEYED     # the next key's own byte, typed right after the Esc
        return Key("esc")
    body = b""
    while True:
        byte = _byte(fd, 0.05)
        if not byte:
            return Key("other")
        body += byte
        if kind == b"O" or 0x40 <= byte[0] <= 0x7e:
            break
    params, final = body[:-1], body[-1:]
    if params.startswith(b"?") and final == b"c":
        return Key("answer")       # its attributes (DA1), come after `sense` stopped waiting
    if params.startswith(b"<") and final in (b"M", b"m"):
        try:
            button, col, row = (int(part) for part in params[1:].split(b";"))
        except ValueError:
            return Key("other")
        if button & 64:
            return Key({0: "wheel-up", 1: "wheel-down"}.get(button & 3, "wheel-side"))
        if button & 32:
            return Key("point", "", col, row)
        if not button & ~(4 | 8 | 16):     # left button, allowing Shift, Alt and Ctrl
            return Key("release" if final == b"m" else "press", "", col, row)
        return Key("other")
    if kind == b"O" and final == b"M":
        return Key("enter")                        # the keypad's own Enter
    return Key({b"A": "up", b"B": "down", b"C": "right", b"D": "left",
                b"H": "home", b"F": "end"}.get(final, "other"))


def _notches(key, fd):
    """`key`, off the wheel, and every wheel report already sent after it, read whole: one key
    as far as all of them go, or None where they cancel out.  A trackpad swipe sends a report a
    row of travel, faster than a screen draws; a draw each went on for seconds after the finger
    stopped, 21 s past the top of the list (3 Nov 2026)."""
    global _KEYED
    notches = step(key)
    while True:
        raw = b""
        while byte := _byte(fd, 0):
            raw += byte
            if raw[:1] != b"\x1b" or byte in b"Mm" or raw[1:] and byte not in b"[<0123456789;":
                break
        report = re.fullmatch(rb"\x1b\[<(\d+);\d+;\d+[Mm]", raw)
        if not report or not int(report[1]) & 64:
            _KEYED = raw + _KEYED          # the next key's, as it was sent
            return notches and Key("wheel-down" if notches > 0 else "wheel-up",
                                   notches=abs(notches)) or None
        notches += step(Key({0: "wheel-up", 1: "wheel-down"}.get(int(report[1]) & 3, "")))


def step(key):
    """How far a key moves a highlight through a list, up less than 0: ↑/↓ and k/j a row, the
    wheel a row a notch."""
    return ({"up": -1, "wheel-up": -key.notches, "down": 1, "wheel-down": key.notches}.get(key.name)
            or {"k": -1, "j": 1}.get(key.char, 0))


def moved(here, rows, drawn, down=0, along=0, across=0):
    """The one of `rows` an arrow takes the highlight to from `here`: `down` that many lines or
    `along` its own, stopping at the ends.  Each row is a line but those that are cells of one
    line `drawn`, as `under` reads them -- meters, buttons, places -- which ↑/↓ leave for the
    one over or under their middle, or the nearest to it; a row with a line to itself is left
    from `across`, where on it the highlight stands."""
    # a row's own buttons are no place of it, its one cell is; of a name on two lines, the one left
    spots = {cell[3]: (line, *cell[:2])
             for line, (row, cells, *_) in [*enumerate(drawn)][::-1 if down < 0 else 1]
             for cell in cells if cell[3:] and (cell[3] != row or len(cells) == 1)}
    lines = [list(line) for _, line in groupby(rows, lambda row: spots.get(row, (row,))[0])]
    at = next((at for at, line in enumerate(lines) if here in line), len(lines))
    to = min(max(at + down, 0), len(lines) - 1)
    if to == at:
        return lines[at][min(max(lines[at].index(here) + along, 0), len(lines[at]) - 1)]
    # line by line, so a swipe ends where its notches would one by one
    for line in lines[at + 1:to + 1] if to > at else lines[to:at][::-1]:
        middle = sum(spots[here][1:]) / 2 if here in spots else across
        here = min(line, key=lambda row: max(0, spots[row][1] - middle, middle - spots[row][2])
                   if row in spots else 0)
    return here


def here():
    """The mark of what the keys are on: `›` in the accent colour."""
    return styled("›" if utf8() else ">", "accent")


def highlight(line, mark=True, band=True):
    """The keys' row: its mark (`here`) in its first column, its text bright, and with
    `band`, as a row Enter or a click acts on as a whole (a seat), on the theme's selection
    from its first column to the layout's last where the terminal draws 256 colours or more.
    The row of a lit cell -- a mark on `c`, a list's answer (`choose`) -- has no band.

    Every row a list draws starts with a space, so the mark takes it and no column moves; a
    row's second line, on a phone, is brightened and banded without one.
    """
    if mark:
        line = here() + line[1:]
    line = bright(line)
    if band and colour_depth() > 8:
        return backed(line, colour("selection"), 1, layout_width())
    return line


def bright(text):
    """`text` bold, as every cell of the keys' row is: each colour inside it ends in a reset, and
    every reset turns the brightness back on, a lit cell's (`selected`) too."""
    if not colour_depth():
        return text
    # an SGR that resets, alone or before a lit cell's background, then bold again
    return "\033[1m" + re.sub(r"\033\[0?(?=[;m])(?=[0-9;]*m)", "\033[0;1", text) + "\033[0m"


def selected(line, first, last):
    """`line` with its cells `first` to `last`, counted from 1, lit: a cell the keys or the
    pointer are on (`toggle`, `lit`), on the theme's selection, reversed at eight colours and as
    it is with none.  In a row lit itself (`highlight`) it is on the accent, all of it in the ink
    that reads there; from that row's first column it is the row, lit already."""
    if first > 1 and colour_depth() > 8 and _grounds(line)[:1] == (
            ink(colour("selection"), "48"),):
        return _on(line, f"{ink(colour('on-accent'))};{ink(colour('accent'), '48')}", first, last)
    return backed(line, colour("selection"), first, last) if colour_depth() else line


def key_spans(line):
    """(first column, last column, key) for each item of a drawn key line a click presses,
    counted from 1: its text with one cell before and after, as it is lit (`lit`), the one after
    never past the layout's last column, where it would wrap onto the row under it.  The words
    for what the arrows do (MOVING) and the page's place between its arrows press nothing, and
    MOVE_KEYS is an item whatever the gap after it (`seat_options.keys`)."""
    text, spans = ANSI.sub("", line), []
    for item in re.finditer(rf"{'|'.join(MOVE_KEYS)}|\S+(?: \S+)*", text):
        key = key_parts(item.group())[0][0]
        if key in MOVING or key.isdigit():
            continue
        spans.append((cells(text[:item.start()]),
                      min(cells(text[:item.end()]) + 1, layout_width()), key))
    return spans


def key_spots(lines, row):
    """Where the items of a drawn key line are, its first line on the screen's `row`: each a
    cell of no row (`under`)."""
    return {row + number: (None, key_spans(line)) for number, line in enumerate(lines)}


def under(key, spots):
    """The `Spot` a click or the pointer at `key` is on, of a screen's `spots`: {screen row:
    (what, [(first, last, cell)])}, rows and columns counted from 1 as the terminal counts; a
    cell that is a row of its own, one of several on its line (a meter on `c`), is (first, last,
    cell, its row), and its name where it has one.  A row drawn on more lines than one says after
    its cells which of them the line is, from 0 (`held`).

    The one place a position is read back to what a screen drew there, for a click and for the
    pointer alike, so what is lit is what a click there acts on, all of it and nothing else: a
    cell over all its columns, and a row with no cell a click acts on -- a seat, a choice --
    from its first column to the layout's last, as its band is drawn (`highlight`).  On a row
    with such cells -- a model's marks on `c` -- the rest is on nothing; a cell of None is that
    row itself, over its columns.
    """
    what, places, *_ = spots.get(key.row, (None, ()))
    for first, last, cell, *own in places:
        if first <= key.col <= last:
            return Spot(own[0] if own else what, cell, first, last, *own[1:])
    whole = what is not None and all(isinstance(cell, tuple) for _, _, cell, *_ in places)
    if whole and 1 <= key.col <= (_SPOT_WIDTH if spots is _SPOTS else layout_width()):
        return Spot(what)
    return Spot()


def pointer():
    """The `point` or click the pointer was read at last; None while a key has the highlight --
    as after a click on a key-line item, that key's -- or the pointer was last on no row, or
    before it moved."""
    return _POINTER if _POINTED.what is not None else None


def pointer_moved():
    """When the pointer last moved or clicked, by time.monotonic(), or 0.0."""
    return _POINTER_AT


def pointer_spot(spots=None):
    """The `Spot` of a screen's `spots`, by default the screen up's (`lit`), the pointer is on
    and lights; an empty one while a key has the highlight, before the pointer moved, or while
    it rests on another than its move or click was answered on (`_POINTED`): a draw -- a resize
    -- moved that under the still pointer, telling the screen nothing, so its highlight and its
    keys stay where they were till the pointer next lands (`read_key`)."""
    spot = under(_POINTER, _SPOTS if spots is None else spots) if _POINTER else Spot()
    return spot if spot[:2] == _POINTED[:2] and spot.name == _POINTED.name else Spot()


def came(here, places):
    """The cell a page about to be drawn, `places` as `frame` takes them, brings up under the
    pointer still on its row `here` itself, now on that cell; else None, as after a resize, which
    moves what is under the pointer without telling the screen (`pointer_spot`)."""
    global _POINTED
    if _STALE or here is None or pointer_spot()[:2] != (here, None):
        return None
    now = under(_POINTER, {top() + line: place for line, place in places.items()})
    if now.what != here or now.cell is None or isinstance(now.cell, (str, tuple)):
        return None
    _POINTED = now
    return now.cell


def lit(lines, spots):
    """`lines`, a screen from its first row, with the cell under the pointer -- a key-line item, a
    cell of a row -- lit as the keys light one (`selected`), so the pointer and the keys never
    show two.  `spots` are the screen's, kept as what the pointer is read against (`read_key`).
    Rows are the screen's to light: the keys' highlight is moved onto the pointer's.  What only
    explains -- a cell that is a tuple -- is never lit, nor a row's cell under a card, whose
    answers have the highlight (`away`).  Nothing the pointer rests on says anything more of
    itself: the screen is its own manual.
    A row drawn again on its line no longer reaching the still pointer -- a click shrank its
    cell -- is the pointer moved off it, held for `read_key` to answer, and `show` draws that;
    till then the pointer is on nothing drawn, so no move within one spot lets that one go.
    """
    global _SPOTS, _SPOT_WIDTH, _SHOWN, _PAINTED, _HELD, _POINTER
    on = pointer_spot(_SPOTS).what
    was = _SPOTS.get(_POINTER.row, ())[2:] if _POINTER else ()
    _SHOWN = _PAINTED = lines = list(lines)
    _SPOTS, _SPOT_WIDTH = spots, layout_width()
    pointed = pointer_spot()
    # off the answered spot onto nothing of its row's same line (a click shrank its cell) or on a
    # resize, not onto another line a scroll moved under a still pointer
    if (_HELD is None and on is not None and under(_POINTER, spots).what is None
            and spots.get(_POINTER.row, (None,))[0] == on
            and (_STALE or spots.get(_POINTER.row, ())[2:] == was)):
        _HELD, _POINTER = (_POINTER._replace(name="point"), time.monotonic()), None
    if (pointed.cell is None or isinstance(pointed.cell, tuple)
            or _CARD and pointed.what is not None or not 0 < _POINTER.row <= len(lines)):
        return lines
    _PAINTED = [*lines[:_POINTER.row - 1],
                selected(lines[_POINTER.row - 1], pointed.first, pointed.last),
                *lines[_POINTER.row:]]
    return _PAINTED


def on_screen():
    """The screen up, its lines top down as last drawn, with the pointer's light (`lit`)."""
    return list(_PAINTED)


def page_up():
    """A function giving the lines of the page up between what is OVER it and its key line, for a
    wait to leave there (`menu._saving`): none at a time they do not fit, the terminal another
    width than they were drawn at or without a line for what is waited on under them."""
    wide, lines = _SPOT_WIDTH, _PAINTED[top() - 1:2 + _BODY]
    return lambda: lines if layout_width() == wide and len(lines) + top() + 1 < height() else []


def lights():
    """What the screen up has lit (`on_screen`), each run of a row's cells on the theme's
    selection by what it is and which of its lines (`held`), {what: [(row, first, last, line)]},
    rows and columns from 1: the one place every screen's highlight is read, so its clock moves
    it with no screen saying where it is (`motion.Clock.light`).  Then the same of a lit row's
    cells on the accent."""
    back, accent = (ink(colour(role), "48") for role in ("selection", "accent"))
    found, inside = {}, {}
    for row, line in enumerate(_PAINTED, 1):
        at, whole = 1, _grounds(line)[:1] == (back,)    # a row's own light, on past a cell of it
        for ground, run in groupby(_grounds(line)):
            size = len(list(run))
            if ground == back or whole and ground == accent:
                what, which = held(row, 1 if whole and ground == back else at)
                (found if ground == back else inside).setdefault(what, []).append(
                    (row, at, at + size - 1, which))
            at += size
    return found, inside


def held(row, column):
    """What is at `column` of `row` on the screen up, as a click there reads it (`under`): its
    spot's row and cell, or its row's own line where no cell covers it, or that place where it is
    on none; then which of that row's lines `row` is, from 0, as its screen says (`under`), the
    first where it says none: so none of them is taken for another that was there, wherever its
    page starts in them."""
    spot = under(Key("point", col=column, row=row), _SPOTS)
    owner = _SPOTS.get(row, (None,))[0]
    what = (spot[:2] if spot[:2] != (None, None)
            else (owner, ()) if owner is not None else (None, (row, column)))
    return what, sum(_SPOTS.get(row, ())[2:])


def columns(line, first, last):
    """Cells `first` to `last` of a drawn `line`, counted from 1, each in the styles it has."""
    out, at = "", 1
    for text in cell_texts(line):
        out += text if first <= at <= last else ""
        at += cells(text)
    return out


def pointed(row, column, text):
    """`text`, written from `column` of `row` over the screen up, each of its cells on the
    background the screen has there as last drawn (`lit`) where it is not on that already:
    what moves between draws (`motion.Clock.frame`) keeps the highlight it moves in, a row's
    band and a lit cell alike, the keys' and the pointer's."""
    screen = _grounds(_PAINTED[row - 1]) if 0 < row <= len(_PAINTED) else ()
    grounds = [back if back != own else "" for back, own in zip(screen[column - 1:],
                                                                _grounds(text))]
    at = 1
    for back, run in groupby(grounds):
        size = len(list(run))
        text = _on(text, back, at, at + size - 1) if back else text
        at += size
    return text


def cell_texts(line):
    """Each cell of `line` as a draw wrote it, alone: its character and combining marks in
    the styles in force there, so one cell can be written again without the rest."""
    found, styles = [], ""
    for token in re.findall(f"{ANSI.pattern}|.", line, re.S):
        if token.startswith("\033"):
            params = token[2:-1] if token.endswith("m") else None
            if params is not None:      # a reset starts the styles again, `0;1` with bold kept
                styles = ("" if params in ("", "0") else token if params.startswith("0;")
                          else styles + token)
        else:
            text = f"{styles}{token}\033[0m" if styles else token
            if found and not cells(token):
                found[-1] += text
            else:
                found.append(text)
    return found


@lru_cache(maxsize=256)
def _grounds(line):
    """The background each cell of a drawn `line` is on, as the SGR parameters that set it --
    `7` for reverse, a lit cell's at eight colours (`selected`) -- "" where none is: a frame asks
    for the screen's every row it moves a cell on."""
    grounds, back = [], ""
    for token in re.findall(f"{ANSI.pattern}|.", line, re.S):
        if not token.startswith("\033"):
            grounds += [back] * cells(token)
        elif token.endswith("m"):
            # the background each code leaves: none after a reset, a `48`'s colour, reverse
            parts = token[2:-1].split(";")
            while parts:
                part = parts.pop(0)
                if part in ("", "0", "49", "27"):
                    back = ""
                elif part == "7":
                    back = part
                elif part in ("38", "48") and parts[:1] in (["2"], ["5"]):
                    size = 4 if parts[0] == "2" else 2
                    back = ";".join([part, *parts[:size]]) if part == "48" else back
                    parts = parts[size:]
    return tuple(grounds)


def backed_as(text, line, cell):
    """`text` on the background `line` has at its `cell`, counted from 1, every style in it
    kept: what is written inside a row's glow stays on it."""
    grounds = _grounds(line)
    back = grounds[cell - 1] if 0 < cell <= len(grounds) else ""
    return _on(text, back, 1, cells(text)) if back else text


def backed(line, rgb, first, last):
    """`line` with its cells `first` to `last`, counted from 1, on the background `rgb`, every
    style in them kept and any past its end blank; reversed at eight colours."""
    return _on(line, ink(rgb, "48") if colour_depth() > 8 else "7", first, last)


def flashed(line, first, last):
    """`line` with its cells `first` to `last` as a press shows there: on the accent, or, lit on
    it already (`selected`), off it, their words in it on their row's light."""
    accent = colour("accent")
    if _grounds(line)[first - 1:first] == (ink(accent, "48"),):
        return _on(line, f"{ink(accent)};{ink(colour('selection'), '48')}", first, last)
    return backed(line, accent, first, last)


def _on(line, back, first, last):
    """`line` with its cells `first` to `last` on `back`, the SGR parameters of a background or
    of reverse (`7`), every style in them kept and any past its end blank, and the cells after
    them on what they were: the pointer's cell inside the keys' lights none of it off."""
    after, sets = _grounds(line)[last:last + 1], _SETS.findall(f"{back};")
    off = ("39;" if "38" in sets else "") + (
        after[0] if after and after[0] else "27" if back == "7" else "49")
    out, at, on = "", 0, None      # on: None before the cell, True in it, False past it
    for token in re.findall(f"{ANSI.pattern}|.", line, re.S):
        if on is None and at + 1 >= first:
            out, on = out + f"\033[{back}m", True
        elif on and at >= last:
            out, on = out + f"\033[{off}m", False
        if on and token.startswith("\033") and token.endswith("m"):
            # what styles the cell keeps, on the background in place of any it was on: added to
            # those, a cell lit twice and pressed is past the 32 parameters xterm.js reads of a code
            kept = _SETS.sub(lambda own: "" if own[1] in sets else own[0],
                             f"{token[2:-1] or '0'};")
            token = f"\033[{kept}{back}m"
        out += token
        at += 0 if token.startswith("\033") else cells(token)
    return out + (" " * (last - at) + f"\033[{off}m" if on else "")


def relight(spots=None):
    """Write again only the rows of the screen up whose light the pointer moved, the cursor
    left where it was: what a question typed on that screen (`field`) draws over it, or a list
    asked on it (`choose`), its own `spots` read with the screen's."""
    before = _PAINTED
    rows = "".join(f"\033[{row};1H{cleared(line)}" for row, (line, was) in enumerate(zip(
        lit(_SHOWN, _SPOTS if spots is None else spots), before), 1) if line != was)
    over(f"\0337{rows}\0338" if rows else "")


def counting(word, done, total):
    """How far a job ak counts on the drawing thread has got, `done` of `total`, over the screen
    up as it was: its header names that screen then the step under way, `config · applying 2
    of 7` (header_line), and its rule is filled by the share done (rule_line), as an update
    fills it.  No other row is written, and the next draw writes these two again (`over`).
    Read a line at a time, nothing is said."""
    if taken():
        name = " · ".join(filter(None, (_UP_OF and _UP_OF[0], f"{word} {done + 1} of {total}")))
        over(f"\0337\033[1;1H{cleared(header_line(name, time.strftime('%H:%M')))}"
             f"\033[2;1H{cleared(rule_line(filled=done / total))}\0338")


def doing(job, titled=True):
    """The screen up again as its last draw made it, at rest -- nothing part way through coming
    up, growing or breathing -- and nothing read anew, its header naming `job`, which its
    program does now with no key read, as `counting` names a count: in its own header's place,
    or on a row above its first where it was drawn with none (not `titled`).  Each row is
    addressed, as `counting` writes its two: a header above a screen that left only its last
    row free fills that row, and no newline under it scrolls the header away."""
    rows = on_screen()
    lines = [header_line(job, time.strftime("%H:%M")), *(rows[1:] if titled else rows)]
    over("".join(f"\033[{row};1H{cleared(line)}" for row, line in _starts(lines).items())
         + (f"\033[{len(lines) + 1};1H\033[J" if len(lines) < height() else ""))


def cleared(line):
    """`line`, then its row's tail cleared, so no cell that is text before and after is ever blank
    between.  A line ending on the last column gets no clear: it leaves the cursor on that column,
    and a clear there erases it -- the clock's last digit on a terminal no wider than the layout."""
    return line if cells(line) and not cells(line) % width() else f"{line}\033[K"


class _Wrap(str): pass  # an `unbroken` line and its wrap blanks, distinct from a page's blanks


def unbroken(text):
    """`text`, a line to paste, as the rows of a screen: on one line however wide, the blank rows
    under it left for the terminal to wrap it onto (`written`), so its selection copies one line
    where one wrapped at words (docs/cli-design.md, for every other line) would paste as several."""
    return [_Wrap(text), *[_Wrap()] * (-(-cells(text) // width()) - 1)]


def _starts(rows):
    """{row: line} of `rows`, a screen from its first row, but the blank rows under a line wider
    than the terminal that it wraps onto (`unbroken`)."""
    starts, row = {}, 1
    while row <= len(rows):
        line, under = rows[row - 1], len(unbroken(rows[row - 1])) - 1
        kept = (next((n for n, below in enumerate(rows[row:row + under])
                      if type(below) is not _Wrap or below), min(under, len(rows) - row))
                if type(line) is _Wrap else under * (not any(rows[row:row + under])))
        starts[row] = (cut(line, width() * (1 + kept), spaced=True)
                       if type(line) is _Wrap and kept < under else line)
        row += 1 + kept
    return starts


def _differing(rows):
    """Those of `rows`, (row, line) each, the terminal does not hold as it is, each addressed."""
    return "".join(f"\033[{row};1H{cleared(line)}" for row, line in rows
                   if not _UP or row > len(_UP) or line != _UP[row - 1])


def whole_in():
    """Seconds until the next draw writes every row again; a wait for one ends by then."""
    return _WHOLE + TICK - motion.moment() if _UP else float("inf")


def over(frame, rows=""):
    """`frame`, a clock's or the pointer's light, after any `rows`, as one synchronized update,
    which a terminal not knowing it ignores.  The next draw writes the rows `frame` wrote over."""
    if rows or frame:
        with suppress(OSError):     # a terminal gone shows no more: its next key is the end
            sys.stdout.write(f"{HOLD}{rows}{frame}{RELEASE}")
            sys.stdout.flush()
    lead, *cut = re.split(r"\x1b\[(\d+);(\d+)H", frame)      # then each row, column and text
    pen = _inked("", rows + lead)       # each write starts in the theme's ink (`_Screen`)
    for row, column, text in zip(map(int, cut[::3]), map(int, cut[1::3]), cut[2::3]):
        if _UP and row <= len(_UP):
            _UP[row - 1] = None
        drawn = _SGR.sub("", text)      # the cells it writes: a write of the same there is gone
        _OVER[:] = [one for one in _OVER if one[:3] != (row, column, drawn)]
        _OVER.append((row, column, drawn, f"\033[0m{pen}{text}"))     # in the ink it inherits
        pen = _inked(pen, text)


def _inked(pen, text):
    """`pen`, SGR codes from the last that resets, as `text` written after them leaves it."""
    for code in _SGR.finditer(text):
        pen = code[0] if int(code[1].split(";")[0] or 0) == 0 else pen + code[0]
    return pen


def standing(rows):
    """Each of screen `rows` (from 1) that is up, as what wrote it: (row, [(column, text)]), its
    line as last drawn (`on_screen`), then each frame's write on it since, in the ink it had."""
    return [(row, [(1, f"\033[0m{cleared(_PAINTED[row - 1])}"),
                   *((column, text) for at, column, _, text in _OVER if at == row)])
            for row in rows if 0 < row <= len(_PAINTED)]


def written(lines, frame="", rising=False, screen=None):
    """`lines`, a screen from its first row, over the one up: the rows that differ from what the
    terminal holds; all of them, what is below cleared, when `screen` is not the one up, nor in
    the theme in force, or what is up not known, either could scroll, and every TICK: a row that
    reads the same in another theme is painted anew.  The cursor ends under them, where a
    prompt goes.  `frame` goes in the same update (`over`); lines `rising` are its to write, never
    first as they are, on a cleared screen."""
    global _UP, _UP_OF, _WHOLE, _STALE
    starts, screen = _starts(lines), (screen, theme(), colour("background"))
    # A screen with more lines than the terminal has rows scrolls: its header leaves and a click
    # lands a row off (new seats' `c` at 100 by 7).  The owner, 8 Dec 2026, left it so ("Drop
    # both"): three designs cutting it failed review, since `lit`, `under`, `relight`, `doing`,
    # the clock's frames and a resize between two of them each count a screen's rows themselves.
    if (rising or not _UP or screen != _UP_OF or max(len(lines), len(_UP)) >= height()
            or motion.moment() >= _WHOLE + TICK):
        _WHOLE, text = motion.moment(), "\033[H" + "".join(
            cleared(line) + "\n" for line in (() if rising else starts.values())) + "\033[J"
        if BOX and len(lines) >= height():      # full: a line more would scroll the first away
            text = text.removesuffix("\n\033[J")
    else:
        text = _differing(starts.items())
        text += f"\033[{len(lines) + 1};1H\033[J" if text or len(lines) < len(_UP) else ""
    # a row a line wraps onto is no row of its own: once it is one again, it is written
    _UP = None if _UP is None else [starts.get(row) for row in range(1, len(lines) + 1)]
    _UP_OF, _STALE = screen, False
    _OVER.clear()           # every row a frame wrote on is written anew (`over`)
    over(frame, text)


def show(lines, spots, drawn=None, screen=None):
    """`lines` of `screen` written (`written`), the cell under the pointer lit (`lit`), with
    `drawn()`, a clock's frame over them and whether they come up in it (`motion.Clock.drawn`)."""
    global _STALE
    held, lines = _HELD, lit(lines, spots)
    if _HELD is not held:   # its row's highlight is stale: drawn again once the move is answered
        _STALE = True
        return
    written(lines, *(drawn() if drawn else ()), screen=screen)


@contextmanager
def put_back():
    """The screen up as it was before what runs in this drew over it: its rows and each frame's
    write on them since (`over`) written again, what is where on them read as before (`lit`),
    so what was asked against it still finds it (`menu.blink`).  Not after a resize or a return
    from ^Z, even one back to the same size, whose next draw lays the screen out anew: a press
    whose save waited then shows its new value with no flash.  The owner, 8 Dec 2026, asked
    whether it should flash there too: "Leave it"."""
    global _SPOTS, _SPOT_WIDTH, _SHOWN, _PAINTED
    was = _SPOTS, _SHOWN, _PAINTED, _SPOT_WIDTH, _UP_OF, list(_OVER)
    laid = width(), height(), _RESIZES
    try:
        yield
    finally:
        if _PAINTED is not was[2] and taken() and (width(), height(), _RESIZES) == laid:
            _SPOTS, _SHOWN, _PAINTED, _SPOT_WIDTH, up, frames = was
            _rest(_RESTS)     # what stood there all along is what the pointer went to
            written(_PAINTED, "".join(f"\033[{row};{column}H{text}"
                                      for row, column, _, text in frames), screen=up and up[0])


def clicks_its_own(read):
    """A screen read with the keys over the menu's own: a click belongs to the screen it began
    on (`_click`), and the pointer lights nothing on it, or back on the screen under it, until
    it moves: a cell it rests on is no row the keys' highlight is on."""
    @wraps(read)
    def reading(*args, **kwargs):
        global _POINTER, _AWAY, _HELD, _UP, _KEEP, _PAGE, _ROWS
        was = _KEEP, _PAGE, _ROWS
        _POINTER, _AWAY, _HELD, _KEEP, _PAGE, _ROWS = None, False, None, False, object(), {}
        try:
            return read(*args, **kwargs)
        finally:
            _POINTER, _AWAY, _HELD, (_KEEP, _PAGE, _ROWS) = None, False, None, was
            _UP = _UP and []     # what it wrote where the cursor was is no draw's
    return reading


def pressed(key):
    """`key`, or the Enter or Esc a click on the key line's own presses: either answers as its
    key does on every screen a question is asked on."""
    named = {"⏎": "enter", "enter": "enter", "esc": "esc"}.get(
        under(key, _SPOTS).cell if key.name == "click" else None)
    return Key(named) if named else key


@clicks_its_own
def field(prompt, placeholder="", around=None, tabs=False, text="", most=None, mask=""):
    """One answer typed a key at a time on a taken keyboard: `readline`'s while the menu has it.

    What was typed on Enter; ESC the moment Esc is pressed, which every question reads as going
    back with nothing saved; None for a keyboard that is gone.  Backspace takes the last
    character back, and a key that types nothing is let go; with `tabs`, Tab keeps `\\t` (drawn
    as a space) so a caller that refuses whitespace sees pasted tabs too.  `placeholder` is the
    answer Enter takes with nothing typed, shown dim where the answer goes until a key replaces
    it, and `text` one typed before, which a first character typed replaces.  One too wide shows its
    end, so the line is drawn over in place and never wraps.  `around` draws the screen with the
    field's line and returns its row, counted from 1; a resize draws that frame again too,
    keeping its keys below the field.  In a cell, `most` wide, it returns the (row, column) of the
    cursor, told whether the line is the placeholder.  A `mask` replaces each typed character.
    """
    sys.stdout.write("\033[?25h")        # the cursor, where the answer goes
    fresh = True
    try:
        while True:
            room = most or max(1, (layout_width() if around else width()) - cells(prompt) - 1)
            # clipped by cells, as a wide character that wraps is drawn over wrong, and found from
            # the end through what fits alone, as a paste is long and every key draws it again
            end, used = len(text), 0
            while end and used + cells(text[end - 1]) <= room:
                end -= 1
                used += cells(text[end])
            shown = "" if text else cut(placeholder, room)
            typed = mask * min(room, len(text)) if mask else text[end:].replace("\t", " ")
            line = f"{prompt}{typed}{styled(shown, 'dim')}"
            if around:
                row, column = around(line, bool(shown)) if most else (
                    around(line), cells(prompt + typed) + 1)
                sys.stdout.write(f"\033[{row};{column}H")
            else:
                sys.stdout.write(f"\r{line}\033[K"
                                 + (f"\033[{cells(shown)}D" if shown else ""))
            sys.stdout.flush()
            key = read_key()
            if key is None:
                continue                 # a resize: drawn again at the new width
            key = pressed(key)
            if key.name == "point":
                relight()                # the screen it is typed on lights what it is on
            if key.name == "enter":
                return text
            if key.name in ("esc", "eof"):
                return None if key.name == "eof" else ESC
            if key.name == "backspace":
                fresh, text = False, text[:-1]
            elif key.name in ("char", "space") or (tabs and key.name == "tab"):
                typed = key.char or ("\t" if key.name == "tab" else " ")
                fresh, text = False, typed if fresh else text + typed
    finally:
        sys.stdout.write("\r\n\033[?25l")
        sys.stdout.flush()


@clicks_its_own
def choose(choices, default=None, around=None, wait=None, warn=None, above=list):
    """One of `choices` picked with the keys; None on Esc.

    The list is drawn where the cursor is and drawn over in place as the highlight moves.
    ↑/↓, k/j and the wheel move it; Enter picks the highlighted choice, and Space does nothing.
    `default`, a choice, starts highlighted, the first where it is None; one not among them
    leaves nothing highlighted, Enter doing nothing, until a key moves onto the first or the
    pointer onto one.  The keys are `read_key`'s, so the terminal is a `Keyboard`'s already;
    the main menu is what takes one, and so far nothing else does.

    `around(lines, choice)` draws the screen a list is asked inside, its `lines` where they go --
    `above()`'s, a card's question (`confirm`), over the choices -- its key line naming what Enter
    does on `choice`, the highlighted one, None with none, and returns the row its first line
    goes on, None where it has none; it is called again after every key and whenever the screen
    wants drawing again -- a resize -- so the list and the rows a click is read against are
    always where that screen now puts them, and it is their one writer.
    There a click on a choice picks it; the key line's Enter and Esc answer as their keys do,
    and a click on nothing is let go.
    The pointer on a choice moves the highlight to it, and its screen is drawn again for what
    else it lights.
    `wait`, where given, reads the key in `read_key`'s place, or None for a draw: the menu's own
    (`menu.moving`) keeps its dots breathing while the list is asked.  `warn` is a choice drawn
    in the warn colour: the one of `confirm`'s that ends something.
    """
    at = (choices.index(default) if default in choices
          else 0 if default is None and choices else None)
    drawn, top, rows = 0, None, {}
    while True:
        lines, ends = above(), []
        for number, choice in enumerate(choices):
            text = cut(str(choice), width() - 3)       # room for the mark and a cell each side
            line = "  " + (styled(text, "amber") if choice == warn else text)
            # an answer is a cell, lit over its text and a cell each side, its row no band
            ends.append(cells(text) + 3)
            lines.append(highlight(selected(line, 2, ends[-1]), band=False)
                         if number == at and not _AWAY else line)
        if around:
            top = around(lines, None if at is None else choices[at])
            if top is None:
                return None       # the screen it is asked on has no row for it any more
            rows = {top + len(lines) - len(choices) + number: (number, [(2, end, None)])
                    for number, end in enumerate(ends)}       # each there where it is lit
            # its screen's key line and its own choices are what the pointer lands on; that
            # screen's rows -- the seats under a question, a meter that is a row of its own --
            # are nothing while it is asked
            relight({**{row: (None, [cell for cell in spot[1] if len(cell) == 3])
                        for row, spot in _SPOTS.items() if spot[0] is None}, **rows})
        else:
            over("", (f"\033[{drawn}A" if drawn else "")
                 + "".join(f"\r{line}\033[K\n" for line in lines))
            drawn = len(lines)
        key = read_key() if wait is None else wait()
        if key is None:
            continue
        key = pressed(key) if around else key
        spot = under(key, rows)
        if key.name == "point":
            at = at if spot.what is None else spot.what
        elif key.name == "click":
            if spot.what is not None:
                return choices[spot.what]
        elif step(key) and choices:
            at = 0 if at is None else min(max(at + step(key), 0), len(choices) - 1)
        elif key.name == "enter" and at is not None:
            return choices[at]
        elif key.name in ("esc", "eof"):
            return None


def confirm(question, meaning, answer, around, wait=None):
    """Whether `answer` -- `Stop`, `Remove` -- was picked on the one card every yes-or-no question
    is asked on; False, kept, on Esc.

    The card is a blank line, the question, what the answer means dim, the two choices and a
    blank line: `✓ Keep` first and highlighted, then `× <answer>` in the warn colour, read as
    `choose` reads them, so Enter or a click answers.  `around(card, keys)` draws the screen it
    is asked on with the card's lines where they go, under the card's own key line, `keys`:
    Enter named for the highlighted answer (`⏎ keep`, `⏎ stop`), nothing of that screen's.  It
    returns the row the first line goes on, above the screen where its top gives way, or None
    where both answers have none; it is called again on a resize, the card wrapped anew, and
    whenever `wait` answers None: a `meaning` that is a function is asked again on each draw.
    While it asks, the highlight is the card's alone: the screen draws none of its own (`away`).
    """
    global _CARD
    keep, act = f"{glyph('done')} Keep", f"{glyph('FAIL')} {answer}"

    def asked():
        room = layout_width() - 2
        return ["", *(f"  {line}" for line in wrap(question, room)),
                *(styled(f"  {line}", "dim") for line in wrap(
                    meaning() if callable(meaning) else meaning, room))
                ][:height() - 1 if BOX else None]       # a BOX's last lines are the answers'

    def drawn(lines, lit):
        enter = (answer if lit == act else "Keep").lower()
        return around([*lines, ""], keys("esc back", enter=enter))
    # The owner, 20 Nov 2026: "Leave it as it is".  A click answers this card as it answers every
    # screen, also where a position can be read a row off its line (a terminal of fewer rows than
    # the screen, which scrolls it; a resize under the click) and the answer taken is not the one
    # clicked: one way to operate every screen, and a subscription removed by mistake is signed
    # in again.  The other choice, a card only the keys answer, would be the one screen the
    # pointer does nothing on (tests/test_key_a_card_that_fits_answers_to_a_click.py).
    _CARD = True
    try:
        return choose([keep, act], keep, around=drawn, wait=wait, warn=act, above=asked) == act
    finally:
        _CARD = False


def _read(prompt):
    """One stripped line for `ask` when the caller hands it no reader of its own."""
    answer = readline(prompt)
    if not sys.stdout.isatty():
        print()    # the prompt was answered from a pipe: keep the transcript on separate lines
    return None if answer is None else answer.strip()


def ask(question, default, choices, read=None, *, zero=None, allow=None, suffix="",
        numbers=None):
    """One shape-(a) question: its default in brackets, its choices dim above it.

    The choices read `<number> <name>` joined by ` · `, wrapped where the screen
    is narrow, and the answer is a number or a name. A prompt that does not fit
    wraps the same way, on a space, so the terminal never breaks a name. Esc
    and the end of input
    go back (None); an empty Enter reads back as "" so the caller decides what it
    means -- back on a sub-screen, the default on a new-seat question. Anything
    else is one dim `not a choice: ...` line and the question again with its
    choices.

    Four opt-ins extend it without changing the screens that pass none of them:
    `numbers` gives the choices their numbers in place of their positions (a seat
    keeps the number of the screen that listed it);
    `zero` names an optional choice numbered `0` instead of its position;
    `allow` is asked about an answer that matches no number or name and may
    return a parsed value (the Workers question accepts a list this way).
    A single matching choice still returns its name. `suffix` follows the bracket
    before the colon (the orchestrator's skipped-model reason).
    """
    if read is None:
        read = _read
    prompt = f"{question} [{default}]{suffix}: "
    room = width()
    numbers = list(range(1, len(choices) + 1) if numbers is None else numbers)
    items = [f"{number} {choice}" for number, choice in zip(numbers, choices)]
    if zero is not None:
        items.append(f"0 {zero}")
    joined, line = [], ""
    for item in items:
        if cells(item) + 2 > room:
            # one choice wider than the screen: wrap it rather than overflow it
            if line:
                joined.append(line)
                line = ""
            joined += wrap(item, room - 2)
            continue
        added = item if not line else line + " · " + item
        if line and cells(added) + 2 > room:
            joined.append(line)
            line = item
        else:
            line = added
    if line:
        joined.append(line)
    shown = prompt_lines(prompt, room)
    while True:
        for line in joined:
            print("  " + styled(line, "dim"))
        for line in shown[:-1]:
            print(line)
        answer = read(shown[-1])
        if answer is None or is_esc(answer):
            return None
        if answer == "":
            return ""
        if is_sequence(answer):
            continue    # neither Esc nor a key: ask again, with no word of error
        if zero is not None and answer == "0":
            return zero
        if answer.isdigit() and int(answer) in numbers:
            return choices[numbers.index(int(answer))]
        if answer in choices:
            return answer
        names = list(choices) + ([zero] if zero is not None else [])
        found = [choice for choice in names if choice.lower() == answer.lower()]
        if len(found) == 1:
            return found[0]
        if allow is not None:
            accepted = allow(answer)
            if accepted is not None:
                return accepted
        print(styled(f"not a choice: {answer!r}", "dim"))


def table_row(texts, widths, indent="", kinds=(), right=()):
    """One table row: fixed columns with two-space gutters, no trailing space.

    Columns in `right` (the row number) are right-aligned, the way the menu's
    numbers always read; the rest are left-aligned. Cut, then style, then pad:
    pads land outside the colour escapes, so lines rstrip clean.
    """
    parts = []
    for i, (text, room) in enumerate(zip(texts, widths)):
        kind = kinds[i] if i < len(kinds) else None
        text = cut(text, room)
        if kind:
            text = styled(text, kind)
        space = " " * max(0, room - cells(text))
        parts.append(space + text if i in right else text + space)
    return (indent + "  ".join(parts)).rstrip()



def seats(rows, room):
    """Number, name, orchestrator, state, note, age; note and age below on a phone."""
    if not rows:
        return []
    rows = [[plain(cell) for cell in row] for row in rows]
    words = [row[3] for row in rows]
    rows = [[*row[:3], state_label(row[3]), *row[4:]] for row in rows]
    natural = [max(cells(row[i]) for row in rows) for i in range(6)]
    narrow = room < 60
    widths = [min(natural[0], 4), min(natural[1], 32), min(natural[2], 16),
              min(natural[3], 17), 0, min(natural[5], 5)]   # glyph + longest word whole
    # Preserve the state and age; long names and model/seat names share the remaining room.
    budget = room - 1 - (6 if narrow else 10) - widths[0] - widths[3]
    if not narrow:
        budget -= widths[5] + min(natural[4], 24)  # keep useful detail beside long names
    while widths[1] + widths[2] > max(2, budget):
        index = 1 if widths[1] >= widths[2] else 2
        widths[index] = max(1, widths[index] - 1)
    widths[4] = max(0, room - 1 - 10 - sum(widths))
    lines = []
    for row, word in zip(rows, words):
        indices = range(4) if narrow else range(6)
        parts = []
        for i in indices:
            cell = pad(row[i], widths[i], right=i in (0, 5))
            kind = state_tone(word) if i == 3 else (
                "bold" if i == 1 else "dim" if i in (0, 2, 5) else None)
            parts.append(styled(cell, kind) if kind else cell)
        lines.append(" " + "  ".join(parts).rstrip())
        if narrow:
            note_room = max(0, room - 3 - 2 - widths[5])
            lines.append("   " + pad(row[4], note_room) + "  " +
                         styled(pad(row[5], widths[5], right=True), "dim"))
    return lines
