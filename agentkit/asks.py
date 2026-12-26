"""What the owner of a seat asked for, listed one checkable line each before a done check.
Hides `asks.md`'s form (`owner/M.md | their words | what has to hold`), what makes a list whole
(`refusal`), what answers a line of it (`unanswered`) and which lines the next check looks at
(`answered`, `again`), where it is kept (`config.SEAT_FILES["asks"]`) and when a kept list still
stands (its messages' count and digest match a prefix of this seat's words)."""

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
FOOTER = re.compile(r"# ([1-9][0-9]*) messages? ([0-9a-f]{64})")
PROMPT = """\
# What did the owner of seat {name} ask for?

{workspace} holds:
- owner/: each message its owner wrote to it, and each answer they gave on its question
  cards after the question and choices it wrote, a file each, oldest first from 1.md.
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
nowhere to open gets a single line: that it is kept with `ak orch look`. A screenshot of the
owner's that is gone gets none; what they wrote about it does.
Only the owner can drop or revise an ask: list what stands now, and where a later message changed
something, only the changed form. A question or a request for an explanation is a line too: that it
is answered. A message that asks for nothing that still stands gets `owner/M.md | nothing | why`.
Do not look at the code and do not judge what was done.
{since}
Finish with `ak hand-in done`.
"""
SINCE = """\
asks.md there holds your list as it stood before owner/{new}.md, the first of the messages that
came since. Keep each line that still stands letter for letter, change or take out what they
changed, and add what they ask for."""


def _digest(owner):
    return hashlib.sha256(json.dumps([[a, w, t] for a, w, t, *_ in owner]).encode()).hexdigest()


def quote(line, said):
    """The owner's words on `line` (`owner/M.md | their words | what has to hold`), or None where
    no ` | ` boundary yields a verbatim quote from `said` and a nonblank description."""
    if not (m := LINE.fullmatch(line)) or m[1] not in said:
        return None
    parts = m[2].split(" | ")
    for i in range(len(parts) - 1, 0, -1):
        words, holds = " | ".join(parts[:i]), " | ".join(parts[i:])
        if words.strip() and holds.strip() and (words == NOTHING or words in said[m[1]]):
            return words
    return None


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


def refusal(workspace, said):
    """Why `asks.md` in `workspace` is not a whole list for `said`, or None when it is."""
    path = Path(workspace, FILE)
    try:
        if path.is_symlink() or not path.is_file():
            return f"{FILE} must be a regular file" if path.is_symlink() else f"{FILE} is missing"
        return "\n".join(_problems(path.read_text(encoding="utf-8").splitlines(), said)) or None
    except (OSError, UnicodeDecodeError) as exc:
        return f"cannot read {FILE}: {exc}"


def words(lines, number):
    """The owner's words that line `number`, as typed, of `asks.md` rests on."""
    if not number.isdecimal() or not 1 <= int(number) <= len(lines):
        raise config.Error(f"choose a line from 1 to {len(lines)} in {FILE}")
    return lines[int(number) - 1]


def note_found(asked, records):
    """Share this turn's accepted `asks.md` finding lines with peer turns of the same check."""
    if not (folder := asked.get("found")):
        return
    lines = sorted({row["line"] for row in records if row["kind"] == "finding" and row["path"] == FILE})
    if not lines:
        return
    target = Path(folder, f"{asked['mine'][0]}.json")
    fresh = target.with_suffix(".new")
    with suppress(OSError):
        Path(folder).mkdir(parents=True, exist_ok=True)
        fresh.write_text(json.dumps(lines), encoding="utf-8")
        fresh.replace(target)


def said(holds):
    """`{N: what it says}` of the `HOLDS` lines in the answers file `holds`."""
    with suppress(OSError):
        lines = Path(holds).read_text(encoding="utf-8", errors="replace").splitlines()
        return {int(m[1]): m[2] for line in lines if (m := HOLDS.fullmatch(line))}
    return {}


def spans(numbers):
    """Ascending `numbers` as a turn is told them: `3, 7, 8`, or `20 to 41` all in a row."""
    if len(numbers) > 1 and numbers[-1] - numbers[0] == len(numbers) - 1:
        return f"{numbers[0]} to {numbers[-1]}"
    return ", ".join(map(str, numbers))


def unanswered(asked, records):
    """Why a checking turn is not done, or None: one of its lines, `asked["mine"]`, has neither
    a `HOLDS` line in its answers file `asked["holds"]` nor a gap among its `records`, or any is
    said there to go with a gap that is none."""
    found = {row["line"] for row in records if row["kind"] == "finding" and row["path"] == FILE}
    done = set(found)
    if folder := asked.get("found"):
        with suppress(OSError):
            for path in Path(folder).glob("*.json"):
                with suppress(OSError, ValueError):
                    found.update(n for n in json.loads(path.read_text(encoding="utf-8"))
                                 if type(n) is int)
    replies = said(asked["holds"])
    at = {n: int(ref[1] or 0) for n, reply in replies.items() if (ref := GAP_AT.match(reply))}
    done.update(n for n in replies if n not in at or at[n] in found)
    left = [f"{FILE}:{n}" for n in sorted({*asked["mine"], *at} - done)]
    return (f"no answer for {', '.join(left)}\nLook at each in the finished code, then add "
            f"`N | what you ran or saw` to {asked['holds']} where it holds, or hand in "
            f'`ak hand-in finding {FILE}:N "what is missing" "why it matters"`.') if left else None


def listed(name, launch, owner, workspace, pictures, run_turn):
    """The owner's asks as checkable lines (`nothing` left out), keeping the full list."""
    from . import done_check
    said = {f"{hand_in.OWNER_DIR}/{n}.md": words for n, (_, words, *_) in enumerate(owner, 1)}
    kept = None
    with suppress(OSError, UnicodeDecodeError):
        raw = config.seat_file("asks", name).read_text(encoding="utf-8").splitlines()
        if (raw and (m := FOOTER.fullmatch(raw[-1])) and 1 <= (n := int(m[1])) <= len(owner)
                and _digest(owner[:n]) == m[2] and not _problems(raw[:-1], dict(list(said.items())[:n]))):
            kept = raw[:-1], n
    if kept and kept[1] == len(owner):
        return [line for line in kept[0] if quote(line, said) != NOTHING]
    extra, asks_file = "", Path(workspace) / FILE
    if kept:
        asks_file.write_text("\n".join(kept[0]) + "\n", encoding="utf-8")
        extra = "\n" + SINCE.format(new=kept[1] + 1) + "\n"
    review = run_turn(PROMPT.format(name=name, workspace=workspace, pictures=pictures, since=extra), {"said": said})
    if why := ("turn did not end in `ak hand-in done`" if not review or not review.done
               else refusal(workspace, said)):
        raise config.Error(f"could not list {name}'s asks: {why}")
    lines = asks_file.read_text(encoding="utf-8").splitlines()
    footer = f"# {len(owner)} message{'s' if len(owner) != 1 else ''} {_digest(owner)}"
    done_check.keep(name, "\n".join([*lines, footer]), launch, "asks")
    return [line for line in lines if quote(line, said) != NOTHING]


def answered(lines, replies, found, owner, before, commits):
    """What a check leaves the next of `lines` (`again`): {"held": {line: what was run or seen},
    "gaps": {line: [[what, why, commits], …]}}, each line in one of them.  A gap outweighs an answer, one
    that stood on no line gets a line of its own, and a line nobody came to an answer on stays
    as `before`, the check before, left it."""
    lines, on, was = [*lines], {}, before or {"held": {}, "gaps": {}}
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
        on.setdefault(n, []).append([row["what"], row["why"], commits])
    held, gaps = {}, {}
    for n, line in enumerate(lines, 1):
        own = [reply for m, reply in replies if m == n]
        at = [int(m[1] or 0) for reply in own if (m := GAP_AT.match(reply))]
        new = [gap for m in (n, *at) for gap in on.get(m, ())]
        if (saw := "\n".join(own) or was["held"].get(line)) and not at and not new:
            held[line] = saw
        else:
            gaps[line] = new or was["gaps"].get(line, [])
    return {"held": held, "gaps": gaps}


def _commits(entries):
    if not isinstance(entries, list) or not all(entry.strip() for entry in entries):
        raise ValueError
    return entries


def again(name, lines, owner):
    """`(before, lines, numbers)`: what the last check of seat `name` left (`answered`), `lines` with
    those made for its gaps on none, and the numbers of those it did not leave held.  No numbers
    means look at everything, keeping even then what a failed turn cannot replace."""
    before, made = None, ()
    with suppress(OSError, ValueError, LookupError, TypeError, AttributeError):
        kept = json.loads(config.seat_file("answers", name).read_text(encoding="utf-8"))
        code = _commits(kept["code"])

        def gap(what, why, at=code):
            if not what.strip() or not why.strip():
                raise ValueError
            return [what, why, _commits(at)]

        before = {"code": code,
                  "held": {line: saw for line, saw in kept["held"].items() if saw.strip()},
                  "gaps": {line: [gap(*row) for row in rows] for line, rows in kept["gaps"].items()}}
        made = [line for line in (*before["held"], *before["gaps"]) if MENDED in line and quote(line, owner)]
    lines = [*dict.fromkeys([*lines, *made])]
    left = before and [n for n, line in enumerate(lines, 1) if line not in before["held"]]
    return before, lines, left
