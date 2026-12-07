"""The owner (20 Nov 2026): "I dont like that the user can switch and choose. First off I dont want
2 themes, I just want one, and the background of the terminal which the user has in its setting
should be used, and ak just sits on top of that."  On a light terminal: "Adapt by itself".

So nothing chooses: a screen asks for a role, and the theme in force (`terminal.theme`) says its
colour, white's or black's: the one the terminal's background fits (`theme_of`), else the one a
menu's answer last kept fits (`fits`), black where none is.  tests/test_boundaries.py counts an
RGB written anywhere but here.  Run bare, `themes.py <config.toml> <role>...`, it says each role's
colour as tmux draws it (`terminal.colour`'s `tmux`), in the theme kept in the state beside it, on
one line; `themes.py <config.toml> look <role>...` says them in the look on the colour kept, where
the look reads there (reads.look), that colour after them, else as the first form does (or `light`
/ `dark` alone where no role is asked for);
`themes.py <config.toml> frame <term> <pid>` says `look dim border` as the tmux styles of the pane's
dim and of the popup's border on that colour, the colour (or `light` / `dark` where the look does
not read on one) after them, the border in the terminal's
own where a terminal named <term>, as its tmux client <pid> was started (`client_said`), draws
fewer than 256 colours (`depth`), all on the answer the shell ak started that client from holds
in place of the one kept where one does (HOLDER): `Ctrl-b m` asks that as the key is pressed
(orch.FLOAT, orch.tmux_conf), and one start of Python that imports no more than this -- and, on
Linux, what reads a process's parent (host.proc_stat) -- and reads only where a colour is kept,
holds the popup up least.
"""

import os
import sys

WHITE, BLACK = 0, 1     # each theme's column
KEPT = "background"     # the file in ak's state the last answer is kept in (`terminal._keep`)
# ... and the shell a tmux client ak starts runs under (`orch.attach`), whose $0 is what its
# terminal answered as it was started (`terminal.answer`): the terminal a seat is seen from may not
# be the one that answered last, and nothing a process starts takes on its arguments, as it does its
# environment
HOLDER = '"$@"; exit  # agentkit: $0 is the answer of the terminal this runs on'
ROLES = {
    "background": ("ffffff", "000000"),
    "selection": ("dcecff", "08305d"),
    "border": ("b1b8c0", "3a3f46"),
    "text": ("181c22", "e2e8ef"),
    "muted": ("535962", "acb4bd"),
    "dim": ("6f757e", "868d97"),
    "accent": ("0067c6", "4da3ff"),
    "success": ("007935", "33b65f"),
    "warning": ("8e5e00", "d79200"),
    "error": ("c52a2f", "fe756f"),
    "info": ("00747d", "00b0bf"),
    "special": ("a23baa", "da7de0"),
    "on-accent": ("ffffff", "000000"),
}
# A light that moves says only that it moves, so it is no role's: from its head back, the roles
# that say where a thing stands in the spectrum's order, each theme's own rainbow (motion.lit).
RAINBOW = ("error", "warning", "success", "info", "accent", "special")


def said(path):
    """The words of the answer kept at `path`: `light` or `dark`, then the colour it named
    (`terminal._keep`), the colour none where a release before this kept the word alone."""
    try:
        with open(path, encoding="utf-8") as file:
            return file.read().split()
    except (OSError, ValueError):       # ValueError: bytes that are no UTF-8
        return []


def fits(words):
    """The theme an answer kept fits, `words` what it says (`said`): white where the first is
    `light`, else black."""
    return WHITE if words[:1] == ["light"] else BLACK


def theme_of(red, green, blue):
    """The theme a background fits whose channels, each from 0 to 1, are these: white where its
    luma is past half way, else black."""
    return WHITE if 0.2126 * red + 0.7152 * green + 0.0722 * blue > 0.5 else BLACK


def theme_of_rgb(rgb):
    """The theme a background of `rgb`, rrggbb, fits (`theme_of`), None where `rgb` is no such
    colour."""
    try:
        red, green, blue = bytes.fromhex(rgb) if len(rgb) == 6 else b""
    except ValueError:
        return None
    return theme_of(red / 255, green / 255, blue / 255)


def depth(term, colorterm="", no_colour=False, rgb=False):
    """The colours ak draws in on a terminal named `term`: none (0) under NO_COLOR (`no_colour`);
    the look's own (24) where COLORTERM or tmux (`rgb`) says it takes true colour, or where its
    entry counts 256 or more, as ssh drops COLORTERM; else the eight basic ones (8) where it
    counts eight.  The whole window asks it of its own terminal (`terminal.colour_depth`), the
    menu over a seat and its frame of their client's (`client_said`)."""
    if not term or term == "dumb" or no_colour:
        return 0
    if colorterm.lower() in ("truecolor", "24bit") or rgb:
        return 24
    try:
        import curses
        curses.setupterm(term=term)
        colours = curses.tigetnum("colors")
    except ImportError:
        return 0
    except curses.error:
        return 0
    return 24 if colours >= 256 else 8 if colours >= 8 else 0


def _started(pid):
    """The words of the arguments and of the environment the process `pid` was started with; None
    where they cannot be read: no pid, a process gone, another user's environment on Linux.  Linux
    says them in /proc; a Mac, which has none, through sysctl (KERN_PROCARGS2), after the
    program's path, another user's environment zeroed."""
    try:
        pid = int(pid)
        if sys.platform == "darwin":
            import ctypes
            size = ctypes.c_size_t(os.sysconf("SC_ARG_MAX"))
            told = ctypes.create_string_buffer(size.value)
            asked = (ctypes.c_int * 3)(1, 49, pid)      # CTL_KERN, KERN_PROCARGS2
            if ctypes.CDLL(None).sysctl(asked, ctypes.c_uint(3), told, ctypes.byref(size), None,
                                        ctypes.c_size_t(0)):
                return None
            argc, told = int.from_bytes(told.raw[:4], sys.byteorder), told.raw[4:size.value]
            words = told.partition(b"\0")[2].lstrip(b"\0").split(b"\0")
            return words[:argc], words[argc:]
        with open(f"/proc/{pid}/cmdline", "rb") as arguments, \
                open(f"/proc/{pid}/environ", "rb") as environ:
            return arguments.read().split(b"\0"), environ.read().split(b"\0")
    except (TypeError, ValueError, OSError):
        return None


def _parent(pid):
    """The process `pid`'s parent, None where it cannot be read: a Mac says it through
    proc_pidinfo (PROC_PIDTBSDINFO), whose struct proc_bsdinfo has it at its fifth word; Linux
    in /proc, which host.proc_stat reads, imported only here."""
    if sys.platform != "darwin":
        from agentkit import host
        stat = host.proc_stat(pid)
        return stat and stat.ppid
    try:
        import ctypes
        info = ctypes.create_string_buffer(136)     # sizeof(struct proc_bsdinfo)
        if ctypes.CDLL(None).proc_pidinfo(int(pid), 3, ctypes.c_uint64(0), info, 136) != 136:
            return None
    except (TypeError, ValueError, AttributeError):
        return None
    return int.from_bytes(info.raw[16:20], sys.byteorder)


def client_said(pid):
    """COLORTERM, whether NO_COLOR is set, and the words of the answer its terminal gave as it was
    started, as `said` reads them, as the process `pid`, a tmux client, was started: what
    `depth` takes of the terminal that client is on, and that terminal's colour, and nothing else
    of its environment is kept.  The answer is the $0 of the nearest process above it that is the
    shell `orch.attach` starts a client from (HOLDER): what that shell starts runs on its
    terminal, through whatever wrapper of tmux's, while a client in a pane runs under a tmux
    server, which runs under none, and one whose shell is gone under none: [].  None where the
    client's environment cannot be read, or reads empty, as one ended does.  A popup over a seat
    asks it, as its own environment is its tmux's, whatever started that server."""
    started = _started(pid)
    if started is None or not any(started[1]):
        return None
    told = dict(word.decode(errors="replace").split("=", 1) for word in started[1]
                if word.startswith((b"COLORTERM=", b"NO_COLOR=")))
    held = []
    while pid and not held:
        pid = _parent(pid)
        arguments = (_started(pid) or ([], []))[0]
        if arguments[1:3] == [b"-c", HOLDER.encode()]:
            held = b"".join(arguments[3:4]).decode(errors="replace").split()
    return told.get("COLORTERM", ""), "NO_COLOR" in told, held


if __name__ == "__main__":
    path, roles = os.path.join(os.path.dirname(sys.argv[1]), "state", KEPT), sys.argv[2:]  # STATE
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))    # agentkit
    term = pid = None
    if roles[:1] == ["frame"]:
        # a binding loaded before an update hands no client: its frame goes by the name alone
        term, pid, roles = roles[1], "".join(roles[2:3]), ["look", "dim", "border"]
    colorterm, no_colour, answer = client_said(pid) or ("", False, [])
    words, look = answer or said(path), None    # read once: what is said is all of one answer
    shade = fits(words)
    word = "light" if shade == WHITE else "dark"
    asking = roles[:1] == ["look"]
    if asking:
        roles, colour = roles[1:], "".join(words[1:2])
        # only a colour the menu handed it takes in the theme kept (terminal.sense), which its
        # rounding to rrggbb can tip at half way; what reads imports, only then
        if theme_of_rgb(colour) == shade:
            from agentkit import reads
            look = reads.look(colour, shade)
    shown = ([*(look[role] for role in roles), colour] if look else
             [ROLES[role][shade] for role in roles] or ([word] if asking else []))
    if term is not None:
        dim, border, *on = shown
        wide = depth(term, colorterm, no_colour) > 8
        shown = [f"fg=#{dim}", ",bg=#".join([f"fg=#{border}", *on]) if wide else
                 "fg=terminal,bg=terminal", *(on or [word])]
    print(*shown)
