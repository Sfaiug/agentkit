"""What the owner of a seat asked for, listed one checkable line each before a done check.
Hides `asks.md`'s form (`owner/M.md | their words | what has to hold`), what makes a list whole
(`refusal`), what answers a line of it (`unanswered`) and which lines the next check looks at
(`answered`, `again`), where it is kept (`config.SEAT_FILES["asks"]`) and what a kept list was
not made from yet (`since`)."""

from contextlib import suppress
import hashlib
import json
from pathlib import Path
import re

from . import config, hand_in

FILE, NOTHING = "asks.md", "nothing"
LINE = re.compile(rf"({hand_in.OWNER_DIR}/[1-9][0-9]*\.md) \| (.+)")
HOLDS = re.compile(r"\s*([0-9]{1,9})\s*\|\s*(\S.*)")     # `N | what you ran or saw`
GAP_AT = re.compile(r"gap\s+at\s+line\b(?:\s+([0-9]{1,9})\b)?", re.IGNORECASE)
MENDED = " | mended: "      # in the line made for a gap that stood on none
# One from before 28 Dec 2026 counts no pictures: its list is brought up to date with each.
FOOTER = re.compile(r"# ([1-9][0-9]*) messages?(?:, ([0-9]+) pictures?)? ([0-9a-f]{64})((?: \S+)*)")
PROMPT = """\
# What did the owner of seat {name} ask for?

{workspace} holds:
- owner/: each message its owner wrote to it, and each answer they gave on its question
  cards after the question and choices it wrote, a file each, oldest first from 1.md. A line
  starting `ak: sent/` at its end is ak's: a file they named, as ak could fetch it.
- conversation.md: each conversation it had as its harness keeps it, oldest first. The user side
  holds ak's lines as well as the owner's: only owner/ says which words are the owner's.
- pictures/: each picture it kept with `ak orch look`, the drawings the owner picked from among them:
{pictures}

Write asks.md there: everything the owner asked for that has to hold in the finished work, a line
for each thing that can be looked at or tried by itself, and nothing else in the file:

owner/M.md | their words | what has to hold

Their words are copied from their own message or answer, letter for letter: the part that asks for
this. What has to hold says all that those words say, never less and never one example of it:
"everywhere", "all" and "on every screen" stay in the line. Checks go through your list line by
line, so what you leave out is never looked at.

Read each message where it stands in the conversation: a "yes" or "the second one" takes what the
seat proposed just before, all of it. A drawing, draft or proposal they picked is asked for in all
its parts: open it, in pictures/ or where the conversation says it is, go through it from top to
bottom, and give each element its own line with its words, its place and what it does. One that is
nowhere to open gets a single line: that it is kept with `ak orch look`. For an owner's missing
screenshot, list only what the owner wrote about it and what was already listed from it. Every
session shares one browser: open a tab of your own in it, never the page already there, and close it.
Only the owner can drop or revise an ask: list what stands now, and where a later message changed
something, only the changed form. A question or a request for an explanation is a line, that it is
answered, only where the seat never came to it: an answer they had is theirs to ask on about.
A message that asks for nothing that still stands gets `owner/M.md | nothing | why`.
Do not look at the code and do not judge what was done.
{since}
Finish with `ak hand-in done`.
"""
SINCE = """\
asks.md holds your previous list. Update it from {new}. Open each file named here, even where its
message is listed already, and read each message that names it again. Keep each line that still
stands letter for letter and add what they ask for. Only a new message changes a line or takes it
out: a picture or a file adds what it shows, as a picked drawing's parts."""


def picture_path(n, picture):
    # numbered, never named: a name the filesystem took leaves no room for more;
    # its type stays for the reader, the name itself in the list
    return f"pictures/{n}{Path(picture['name']).suffix[:16]}"


def _digest(owner):
    return hashlib.sha256(json.dumps([[a, w, t] for a, w, t, *_ in owner]).encode()).hexdigest()


def _split(line, said):
    """`(their words, what has to hold)` of `line` at its rightmost ` | ` boundary whose words are
    in `said` and whose description is nonblank, or None."""
    if not (m := LINE.fullmatch(line)) or m[1] not in said:
        return None
    body, text, end = m[2], said[m[1]], len(m[2])
    while (i := body.rfind(" | ", 0, end)) != -1:
        words, holds = body[:i], body[i + 3:]
        if words.strip() and holds.strip() and (words == NOTHING or words in text):
            return words, holds
        end = i + 2     # overlapping ` | | ` has another boundary one ` |` earlier
    return None


def quote(line, said):
    """The owner's words on `line` (`owner/M.md | their words | what has to hold`), or None where
    no ` | ` boundary yields a verbatim quote from `said` and a nonblank description."""
    return pair[0] if (pair := _split(line, said)) else None


def _mended(line, said):
    """Whether `line` is one `answered` made for a gap that stood on none."""
    return bool((pair := _split(line, said)) and f" | {pair[1]}".startswith(MENDED))


def _problems(lines, said):
    problems, seen = [], set()
    for n, line in enumerate(lines, 1):
        m = LINE.fullmatch(line)
        parts = m[2].split(" | ") if m else ()
        if not any(" | ".join(parts[:i]).strip() and " | ".join(parts[i:]).strip()
                   for i in range(1, len(parts))):
            problems.append(f"line {n}: must be `owner/M.md | their words | what has to hold`")
        elif m[1] not in said:
            problems.append(f"line {n}: {m[1]} is not one of the owner's messages")
        elif quote(line, said) is None:
            problems.append(f"line {n}: {parts[0]!r} is not in the owner's own part of {m[1]}")
        else:
            seen.add(m[1])
    return problems + (["no line for " + ", ".join(p for p in said if p not in seen)]
                       if len(seen) < len(said) else [])


def refusal(workspace, said, keep=()):
    """Why `asks.md` in `workspace` is not a whole list for `said`, or None when it is: each line of
    `keep`, the asks of the previous list where the owner said nothing since, is in it."""
    path = Path(workspace, FILE)
    try:
        if path.is_symlink() or not path.is_file():
            return f"{FILE} must be a regular file" if path.is_symlink() else f"{FILE} is missing"
        lines = path.read_text(encoding="utf-8").splitlines()
        return "\n".join(_problems(lines, said) + [f"put back, as they said nothing new: {line}"
                                                   for line in keep if line not in lines]) or None
    except (OSError, UnicodeDecodeError) as exc:
        return f"cannot read {FILE}: {exc}"


def words(lines, number):
    """The owner's words that line `number`, as typed, of `asks.md` rests on."""
    if not number.isdecimal() or not 1 <= int(number) <= len(lines):
        raise config.Error(f"choose a line from 1 to {len(lines)} in {FILE}")
    return lines[int(number) - 1]


def said(asked):
    """`{N: what it says}` of the `HOLDS` lines in a turn's answers file, `asked["holds"]`: of its own
    lines, `asked["mine"]`, and of any other of the list only that it goes with a gap."""
    with suppress(OSError):
        lines = Path(asked["holds"]).read_text(encoding="utf-8", errors="replace").splitlines()
        return {n: m[2] for line in lines if (m := HOLDS.fullmatch(line))
                and ((n := int(m[1])) in asked["mine"]
                     or 1 <= n <= len(asked["lines"]) and GAP_AT.match(m[2]))}
    return {}


def goes_with(replies):
    """`{N: M}` for each line N that `replies` (`said`) say goes with the gap at line M, 0 for none named."""
    return {n: int(at[1] or 0) for n, reply in replies.items() if (at := GAP_AT.match(reply))}


def spans(numbers):
    """Ascending `numbers` as a turn is told them: `1 to 4, 7, 9 to 41`."""
    rows = []
    for n in numbers:
        if rows and rows[-1][1] == n - 1:
            rows[-1][1] = n
        else:
            rows.append([n, n])
    return ", ".join(f"{first} to {last}" if first < last else str(first) for first, last in rows)


def unanswered(asked, records):
    """Why a checking turn is not done, or None: one of its lines, `asked["mine"]`, is neither
    answered (`said`) nor has a gap among its `records`, or any is said to go with a gap that is not
    among them: what another turn at work finds or drops changes nothing this one said."""
    replies = said(asked)
    if not asked["lines"]:      # it weighs gaps, numbered as it was shown them (`done_check.WEIGH`)
        left = [str(n) for n in asked["mine"] if n not in replies]
        return (f"no answer for {', '.join(left)}\nAdd a line for each to {asked['holds']}, as you were asked."
                if left else None)
    found = {row["line"] for row in records if row["kind"] == "finding" and row["path"] == FILE}
    at = goes_with(replies)
    left = [f"{FILE}:{n}" for n in sorted({*asked["mine"], *at})
            if at.get(n, n) not in found and (n in at or n not in replies)]
    return (f"no answer for {', '.join(left)}\nLook at each in the finished code, then add "
            f"`N | what you ran or saw` to {asked['holds']} where it holds, or hand in "
            f'`ak hand-in finding {FILE}:N "what is missing" "why it matters"`.') if left else None


def since(name, owner, pictures, sent):
    """`(lines, messages, files)` of `name`'s kept list where the messages it was made from still open
    `owner`: its lines, and by name each message and each file that came after it.  `sent` is the
    copies ak has of the owner's files (`done_check.owner_files`)."""
    said = {f"{hand_in.OWNER_DIR}/{n}.md": words for n, (_, words, *_) in enumerate(owner, 1)}
    with suppress(OSError, UnicodeDecodeError, config.Error):
        raw = config.seat_file("asks", config.resolve_session(name)).read_text(encoding="utf-8").splitlines()
        if (raw and (m := FOOTER.fullmatch(raw[-1])) and 1 <= (n := int(m[1])) <= len(owner)
                and _digest(owner[:n]) == m[3] and not _problems(raw[:-1], dict(list(said.items())[:n]))):
            files = [picture_path(at, picture) for at, picture in enumerate(pictures, 1) if at > int(m[2] or 0)]
            # the lines on a copy seen before stay: they may be all that is left of what it showed
            return raw[:-1], list(said)[n:], files + [
                f"{hand_in.OWNER_DIR}/{at}.md for sent/{copy}" for copy, at in sent.items() if copy not in m[4].split()]
    return None


def pointer(name, looking):
    """What `ak plan` says of `name`'s kept list, None where there is none and ak is not `looking`
    for what its owner asked since."""
    from . import done_check
    path = config.seat_file("asks", config.resolve_session(name))
    asked = "Finished work is checked against each thing your owner asked for"
    with suppress(OSError):
        written = done_check.stamp(path.stat().st_mtime) + ("; what came since follows" if looking else "")
        return f"{asked}, as listed in {config.tilde(path)} (written {written}): plan each, or have your owner drop it."
    return f"{asked}: `ak plan` names the list of them once a model has written it." if looking else None


def listed(name, launch, owner, pictures, sent, workspace, pictures_text, run_turn):
    """The owner's asks as checkable lines (`nothing` left out), keeping the full list."""
    from . import done_check
    said = {f"{hand_in.OWNER_DIR}/{n}.md": words for n, (_, words, *_) in enumerate(owner, 1)}
    kept, messages, files = since(name, owner, pictures, sent) or ([], [True], [])
    keep = [line for line in kept if quote(line, said) != NOTHING]
    if not messages and not files:
        return keep
    extra, asks_file, keep = "", Path(workspace) / FILE, [] if messages else keep
    asks_file.unlink(missing_ok=True)       # a model this one stands in for may have begun it
    if kept:
        asks_file.write_text("\n".join(kept) + "\n", encoding="utf-8")
        extra = "\n" + SINCE.format(new=", ".join(messages + files)) + "\n"
    review = run_turn(PROMPT.format(name=name, workspace=workspace, pictures=pictures_text, since=extra),
                      {"said": said, "keep": keep})
    if why := ("turn did not end in `ak hand-in done`" if not review or not review.done
               else refusal(workspace, said, keep)):
        raise config.Error(f"could not list {name}'s asks: {why}")
    lines = asks_file.read_text(encoding="utf-8").splitlines()
    footer = (f"# {len(owner)} message{'s' if len(owner) != 1 else ''}, "
              f"{len(pictures)} picture{'s' if len(pictures) != 1 else ''} {_digest(owner)}"
              + "".join(f" {copy}" for copy in sent))
    done_check.keep(name, "\n".join([*lines, footer]), launch, "asks")
    return [line for line in lines if quote(line, said) != NOTHING]


def answered(lines, replies, found, owner, before, commits, fetched=()):
    """What a check leaves the next of `lines` (`again`): {"held": {line: what was run or seen},
    "gaps": {line: [[what, why, commits], …]}}, each line in one of them.  A gap outweighs an answer, is
    one on each line its turn said goes with it too (`also`), gets a line of its own where it stood on
    none, and a line nobody came to an answer on stays as `before`, the check before, left it.
    Each of `found` is told whether `before` left its own line open, or one made for a gap that stood
    on none (`again`), and its `first`, the same for gaps that are one: those on one line, and those on
    two where each turn with a gap on either said the other goes with it, as two causes can break one
    more line.  It sorts by the first line that goes with them, then the first they stand on."""
    lines, on, was, agreed = [*lines], {}, before or {"held": {}, "gaps": {}}, {}
    for row in found:
        n = row["line"]
        if row["path"] != FILE:
            cited = row["evidence"]["quote"]
            path = next(p for p in (row["path"], *owner) if cited in owner.get(p, ""))
            words = max(map(str.strip, cited.splitlines()), key=len)
            line = f"{path} | {words}{MENDED}{' '.join(row['what'].split())}"
            if words != cited:     # two quotes can share even their longest line
                line += f" ({json.dumps(cited)})"
            if line not in lines:
                lines.append(line)
            n = lines.index(line) + 1
        numbers = dict.fromkeys((n, *row.get("also", ())))
        row["first"] = n
        agreed[n] = agreed.get(n, numbers.keys()) & numbers.keys()
        # An empty list in `gaps` is an unchecked or dropped line, not a gap the check before named.
        row["again"] = any(was["gaps"].get(lines[m - 1]) for m in numbers if m == n or _mended(lines[m - 1], owner))
        for m in numbers:
            on.setdefault(m, []).append([row["what"], row["why"], commits])
    one = {}
    for n, numbers in agreed.items():
        both = set().union(*(one.get(m, {m}) for m in numbers if n in agreed.get(m, ())))
        one.update(dict.fromkeys(both, both))
    for row in found:
        both = one[row["first"]]
        row["first"] = min(min(agreed[n]) for n in both), min(both)
    held, gaps = {}, {}
    where = ", ".join(f"{Path(project).name} {commit.split()[0]}" for project, commit in dict(fetched).items())
    for n, line in enumerate(lines, 1):
        own = [reply for m, reply in replies if m == n]
        at, new = any(map(GAP_AT.match, own)), on.get(n)
        saw = "\n".join([*own, *(where and [f"Seen in {where}"])]) if own else was["held"].get(line)
        if saw and not at and not new:
            held[line] = saw
        else:
            gaps[line] = new or was["gaps"].get(line, [])
    return {"held": held, "gaps": gaps}


def _commits(entries):
    if not all(project and commit.strip() for project, commit in entries.items()):
        raise ValueError
    return entries


def again(name, lines, owner):
    """`(before, lines, numbers)`: what the last check of seat `name` left (`answered`), `lines` with
    those made for its gaps on none, and the numbers of those it did not leave held (None: no check yet)."""
    before, made = None, ()
    with suppress(OSError, ValueError, LookupError, TypeError, AttributeError):
        kept = json.loads(config.seat_file("answers", name).read_text(encoding="utf-8"))
        code = _commits(kept["code"])

        def gap(what, why, at):
            if not what.strip() or not why.strip():
                raise ValueError
            return [what, why, _commits(at)]

        before = {"code": code,
                  "held": {line: saw for line, saw in kept["held"].items() if saw.strip()},
                  "gaps": {line: [gap(*row) for row in rows] for line, rows in kept["gaps"].items()}}
        made = [line for line in (*before["held"], *before["gaps"]) if _mended(line, owner)]
    lines = [*dict.fromkeys([*lines, *made])]
    left = before and [n for n, line in enumerate(lines, 1) if line not in before["held"]]
    return before, lines, left
