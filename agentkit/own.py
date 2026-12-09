"""Each role's models by the tasks they did with the team now, off the ledger's teams by name and
effort (`ledger.counted`'s crews): `ak models --json`'s `own`, and the lines `ak models` draws of
it (`lines`).
It hides which teams a row sums, and when a row says nothing yet.  A ledger team
has a role of the team now's where its model there is one the team now holds for that role, at
the effort held or at none recorded: an effort ak did not record (none, or a blank, as
config.launched_effort reads one) is no other effort; where the team now holds none for a role,
as no reviewers, it has that role where no model did it, while on `your runs` (`opened` given)
a role with no model marked constrains nothing and any team matches it, whichever model did it.
A role's table lists a row for every model at an effort held when the page opened and every model
at an effort that did that role in the ledger's teams, whatever is marked: each row sums the
teams it did that role in whose two other roles match the marks as they stand (saying `0` tasks
alone where none do), ordered by those drawn in use at opening first, in the order held, then by
most tasks across the ledger, so marking and unmarking never move or drop a row.  A row's own
page (`by_pair`) reads no team now: it sums, by the models at their efforts in the two other
roles, every team in which the row's model did its role at the row's effort, and under them where
the model's usage in its role went (`went`).  The owner, 24 Nov 2026: "I really like the current
combination of models, and I would like to see why, in numbers"; 30 Nov 2026: "all spend we do
shall flow in the calcualtion".
"""

import codecs
from fractions import Fraction
import math
import re
import sys

from . import config, menu, terminal, usage
from .ledger import HOURS, ROLES, recorded

FEW = 20        # a row or the team of fewer tasks says only how many: a few tasks say nothing yet
# cells of a bar sharing out a whole (`went`), drawn as a login's meter on `c` is: no seat's
# progress, so full in the text's colour, its rest the border's (docs/cli-design.md, Colour)
BAR = 20
# a row's mark's cell (`lines`), which a click on `config · your runs` flips: a tuple, so the
# pointer lights the row it is on, never a mark a flip moved another row under it (terminal.lit)
MARK = ("mark",)
WORDS = {"orchestrator": "ORCHESTRATOR", "executor": "BUILDER", "reviewer": "REVIEWER"}
DOING = {"orchestrator": "orchestrating", "executor": "building", "reviewer": "reviewing"}
BY = {"orchestrator": "orchestrated by", "executor": "built by", "reviewer": "reviewed by"}
NO_WORK = {"turns": 0, "turn_seconds": None, "checks": 0, "gaps": 0, "outcomes": 0,
           "outcomes_live": 0}


def share(part, whole, least=1):
    """A row's `part` of its `whole` as a whole percent, `-` where it counts fewer than `least`."""
    return lambda row, _: (f"{round(100 * row[part] / row[whole])}%" if row[whole] >= least
                           else "-")


def per_task(part):
    """A row's `part` per task, to a tenth."""
    return lambda row, _: f"{row[part] / row['tasks']:.1f}"


def answers_in(row, _):
    """Median turn time of an orchestrator row: `69 s` below two minutes, `4.2 min` from there,
    `1.5 h` from an hour; `-` below FEW turns."""
    seconds = row["turn_seconds"]
    if row["turns"] < FEW or seconds is None or not math.isfinite(seconds) or seconds < 0:
        return "-"
    if seconds < 120:
        return f"{round(seconds)} s"
    if seconds < 3600:
        return f"{seconds / 60:.1f} min"
    return f"{seconds / 3600:.1f} h"


def left_out(row, _):
    """Asks a row's done checks found missing, per check, to a tenth; `-` below FEW checks."""
    return fixed(Fraction(row["gaps"], row["checks"]), 1) if row["checks"] >= FEW else "-"


def last(role):
    """The columns every table ends in, none said of a row none of whose tasks went live: the
    hours per task live, then what its model took of its plans in `role` (`took`)."""
    return {"time": lambda row, _: per_live(row) if row["live"] else "",
            "usage": lambda row, paid: took(row, role, paid) if row["live"] else ""}


# Each role's table: each column its heading and its text of a row of FEW tasks or more at what
# its plans cost (`money.month`'s), "" where it says nothing; each role serves its own purpose
# (the owner, 24 Nov 2026: "for exec how fast and it goes through without any extra findings and
# rounds, and for reviwer the more issues it finds the better, I guess also issues which we act
# on"; "For orch I think it really mostly is just subjective feeling and how long it takes").
LEAD = {"tasks": lambda row, _: str(row["tasks"]), "went live": share("live", "tasks")}
# An orchestrator's columns read from `runs.seats`: of its model, not of a pair, so a row's own
# page leaves them out (`pair_lines`)
SEATED = {"in the end": share("outcomes_live", "outcomes", FEW), "answers in": answers_in,
          "left out": left_out}
COLUMNS = {"orchestrator": {**LEAD, **SEATED, **last("orchestrator")},
           "executor": {**LEAD, "passed 1st review": share("first_pass", "tasks"),
                        "reviews": per_task("reviews"), **last("executor")},
           "reviewer": {**LEAD, "issues": per_task("issues"),
                        "false alarms": share("taken_back", "issues"), **last("reviewer")}}
# What COLUMNS' short headings count, said once under the tables, set apart as parts of a line
# are (terminal.separator)
NOTE = ["tasks: those begun with the models you use now in the other two roles, "
        "at no other effort",
        "in the end: what its tasks were for that went live, by any task written for it",
        "answers in: half its turns take no longer",
        "left out: what you asked for that a finished job lacked, per check",
        "reviews and issues: per task",
        "time and usage: per task that went live, "
        "usage also as a share of one login's week on its plan"]
MARKED_TASKS = ("tasks: those begun with the models marked in the other two roles "
                "(any if none), at no other effort")


def usage_of(found, key="usage"):
    """What each role of the ledger's teams `found` took of each plan, together (`summed`): of
    all their tasks, or with `key` `usage_live`, of those that went live."""
    out = {role: {"points": {}, "unrated": 0} for role in ROLES}
    for team in found:
        for role, used in team[key].items():
            to = out[role]
            to["unrated"] += used["unrated"]
            for provider, plans in used["points"].items():
                for plan, value in plans.items():
                    if value:
                        kept = to["points"].setdefault(provider, {})
                        kept[plan] = kept.get(plan, Fraction(0)) + value
    return out


def summed(found):
    """The counts, hours and usage of the ledger's teams `found` together: what a row sums."""
    return {**{key: sum(team[key] for team in found)
               for key in ("tasks", "live", "first_pass", "reviews", "issues",
                           "disputed", "taken_back")},
            "hours": {part: math.fsum(team["hours"][part] for team in found)
                      for part in HOURS},
            "usage": usage_of(found)}


def by_role(teams, now, seats, opened=None):
    """{"team", "orchestrator", "executor", "reviewer"} off the ledger's crews `teams`, the team
    or marks `now`, {role: {(name, effort or None): whether drawn in use}} in the order held
    (matrix.team_now), and `seats`, `ledger.counted`'s per-seat counts.  `team` sums the teams
    all three of whose roles match `now`, an empty role matching none when `opened` is omitted
    (a team configured without that role) and constraining nothing when `opened` is given (a role
    with no model marked on `your runs`); a role's rows {"name", "effort", "in_use", "tasks",
    "live", "first_pass", "reviews", "issues", "disputed", "taken_back", "hours", "usage"} cover
    every model at an effort in `opened` (`now` when omitted) or `now` and every model at an
    effort that did that role in `teams`, each summing the teams it did that role in whose two
    other roles match `now` (each orchestrator row also carrying its `turns`, `turn_seconds`,
    `checks`, `gaps`, `outcomes` and `outcomes_live` from `seats`), in use where drawn so in
    `now`: those drawn in use in `opened` first, in the order held, then by most tasks across
    `teams`, name and effort, None last."""
    first = now if opened is None else opened

    # On `your runs` (`opened` given), a role with no model marked constrains nothing, and every
    # model that did a role in `teams` keeps its row in its opening order so unmarking everything
    # never empties the page.  The owner, 8 Dec 2026: "when I ahve unselected all, I cant seem to
    # reselct them, THis seems like a proper bug we need fixed. Once in this state I cant
    # manualyl ever go back."
    def ours(team, role):
        did = team[role]
        if not now[role]:
            return opened is not None or did["name"] is None
        return any(did["name"] == name and recorded(did["effort"]) in (None, effort)
                   for name, effort in now[role])

    by_seat = {(seat["name"], seat["effort"]): {key: seat[key] for key in NO_WORK}
               for seat in seats}
    own = {"team": summed([team for team in teams if all(ours(team, role) for role in ROLES)])}
    for role in ROLES:
        # {(name, effort): the teams it did role in under the other roles' marks}, and its total
        # tasks across `teams` so marking and unmarking never move a row
        did = {held: [] for held in [*first[role], *now[role]]}
        total = {}
        for team in teams:     # a role no model did, as a run launched from no seat, no row
            if team[role]["name"] is None:
                continue
            one = (team[role]["name"], recorded(team[role]["effort"]))
            total[one] = total.get(one, 0) + team["tasks"]
            did.setdefault(one, [])
            if all(ours(team, other) for other in ROLES if other != role):
                did[one].append(team)
        in_use = {held for held, drawn in now[role].items() if drawn}
        lead = [held for held, drawn in first[role].items() if drawn]
        rows = {one: {"name": one[0], "effort": one[1], "in_use": one in in_use,
                      **summed(found),
                      **(by_seat.get(one, NO_WORK) if role == "orchestrator" else {})}
                for one, found in did.items()}
        own[role] = [*(rows.pop(one) for one in lead), *sorted(rows.values(), key=lambda row: (
            -total.get((row["name"], row["effort"]), 0), row["name"],
            row["effort"] is None, row["effort"] or ""))]
    return own


def flip(now, role, row):
    """The team `now` (by_role's) as a mark on `config · your runs` leaves it: `role`'s `row`
    (by_role's) held at its own effort and drawn in use, the one orchestrator, or a builder or
    reviewer drawn so already held no more."""
    held, marks = (row["name"], row["effort"]), now[role]
    return {**now, role: {held: True} if role == "orchestrator" else
            {one: drawn for one, drawn in marks.items() if one != held} if marks.get(held)
            else {**marks, held: True}}


def by_pair(teams, role, row):
    """The rows of `role`'s `row` (`by_role`'s) on its own page, one per pair of models at their
    efforts in the two other roles it worked with: {"roles": {other role: {"name", "effort"}, a
    name of None where no model did it}, **what a row sums (`summed`), "usage_live": what its
    tasks that went live took (`usage_of`)} over every team of `teams` (`ledger.counted`'s crews)
    in which its model did `role` at its effort (None where not recorded)."""
    found = {}
    for team in teams:
        if (team[role]["name"], recorded(team[role]["effort"])) == (row["name"], row["effort"]):
            pair = {other: {"name": team[other]["name"],
                            "effort": None if team[other]["name"] is None
                            else recorded(team[other]["effort"])}
                    for other in ROLES if other != role}
            found.setdefault(repr(pair), (pair, []))[1].append(team)
    return [{"roles": pair, **summed(of), "usage_live": usage_of(of, "usage_live")}
            for pair, of in found.values()]


def pair_lines(pairs, role, cfg, room, paid):
    """`pairs` (`by_pair`) as a row's own page draws them on `room` cells at `paid`: a table
    under `role`'s COLUMNS but SEATED, each pair's row naming its two other roles (BY), each model
    as a row names it, `none` where no model did it, most tasks first, then by those names, folded
    where its widths pass `room` as `lines` folds a table, then where its usage went (`went`);
    `No task yet` where there is no pair."""
    if not pairs:
        return terminal.wrap("No task yet", room)
    columns = {head: text for head, text in COLUMNS[role].items() if head not in SEATED}
    rows = sorted((-pair["tasks"], ", ".join(
        f"{BY[other]} {named(cfg, did) if did['name'] is not None else 'none'}"
        for other, did in pair["roles"].items()), numbers(pair, columns, paid)) for pair in pairs)
    head, *drawn = table("WHO IT WORKED WITH", columns, [row[1:] for row in rows], room)
    return [head, *(line for row in drawn for line in row), *went(pairs, role, room, paid)]


def went(pairs, role, room, paid):
    """Where the points a row's model took in `role` over all its `pairs` (`by_pair`) went, on
    `room` cells at `paid`, after a blank line: a line for its tasks that went live
    (`usage_live`), one for those that did not, each its share of the points of both, summed as
    the usage column sums them (`took`), as a bar (BAR) and a whole percent, the two of one
    whole, then what it took in money (`cost`), left out of both where a plan drawn on has no
    price; below 60 cells, or where a line passes `room`, folded as `table` folds a row: its
    words, then its bar, share and amount two in, as many to a line as fit (menu.packed).  None
    where the pairs hold fewer than FEW tasks or took no points in `role`."""
    whole, live = (usage_of(pairs, key)[role]["points"] for key in ("usage", "usage_live"))
    parts = ({}, {})
    for provider, drawn in whole.items():
        for plan, points in drawn.items():
            lived = live.get(provider, {}).get(plan, 0)
            for part, value in zip(parts, (lived, points - lived)):
                part.setdefault(provider, {})[plan] = value
    plans = [priced({"usage": {role: {"points": part}}}, role, paid) for part in parts]
    points = [sum(value for value, _ in line) for line in plans]
    total = sum(points)
    if sum(pair["tasks"] for pair in pairs) < FEW or not total:
        return []
    first = round(100 * points[0] / total)
    # both lines name every plan drawn on, so one with no price leaves out both amounts
    unpriced = any(price is None for _, price in plans[0])
    said = [(word, f"{share}%", "" if unpriced else money(cost(line, 1), paid))
            for word, share, line in zip(("tasks that went live", "tasks that did not"),
                                         (first, 100 - first), plans)]
    name, share_cells, amount_cells = (max(terminal.cells(texts[at]) for texts in said)
                                       for at in range(3))
    # below 60 cells a row folds (docs/cli-design.md)
    folded = room < 60 or name + 2 + BAR + 2 + share_cells + 2 + amount_cells > room
    lines = ["", terminal.styled("WHERE ITS USAGE WENT", "bold")]
    for (word, share, amount), value in zip(said, points):
        full, rest = terminal.share_parts(value / total, BAR)
        bar = full + terminal.styled(rest, "border")
        if folded:
            lines += [word, *("  " + line for line in menu.packed(
                [text for text in (bar, share, amount) if text], "  ", room - 2))]
        else:
            lines.append(f"{terminal.pad(word, name)}  {bar}"
                         f"  {terminal.pad(share, share_cells, right=True)}"
                         f"  {terminal.pad(amount, amount_cells, right=True)}".rstrip())
    return lines


def sizes(heading, heads, rows):
    """The cells each column of a table headed `heading` takes, its names' first, its `rows`
    (name, its texts under `heads`) each."""
    return [max(map(terminal.cells, column))
            for column in zip((heading, *heads), *((name, *texts) for name, texts in rows))]


def table(heading, heads, rows, room, widths=None, folded=None):
    """A table headed `heading` of `rows`, (name, its texts under `heads`) each, on `room` cells
    at `widths` (`sizes`, its own where None): its head, then each row's lines, folded where
    `folded` (else where its widths pass `room`), as `lines` folds one."""
    widths = widths or sizes(heading, heads, rows)
    if folded is None:
        folded = sum(widths) + 2 * (len(widths) - 1) > room
    word, (name, *sized) = terminal.styled(heading, "bold"), widths

    def columns(texts):
        return "  ".join(terminal.pad(text, column, right=True)
                         for text, column in zip(texts, sized)).rstrip()
    if folded:
        return [word, *([*hung(label, room), *told(zip(heads, texts), room)]
                        for label, texts in rows)]
    return [word + " " * (name + 2 - terminal.cells(heading))
            + terminal.styled(columns(heads), "muted"),
            *([f"{terminal.pad(label, name)}  {columns(texts)}".rstrip()]
              for label, texts in rows)]


def lines(own, cfg, room, paid, at=None, together=False, *, marked=False):
    """`own` (`by_role`) as `ak models` draws it on `room` cells, its plans costing what `paid`
    (`money.month`'s) says: a line on the team now, or with `together` on the models marked
    together in its stead (`spent` among its clauses), then a table a role of its rows in
    `own`'s order under its role's COLUMNS, each in use marked as
    docs/cli-design.md marks one (menu.config_audit's `●` for the one orchestrator, `■` for any of
    several), named as every screen names it (`named`), and under the last table a muted note
    saying what the short headings count (for the visible marks where `together` or `marked`) and
    any drawn plan without a price (`note`).  The name
    and LEAD's columns are sized once for the
    three tables, to stand under each other, each other column for its own; where a table passes
    the edge every row folds, no column headed: its model's line, then its numbers indented, each
    after its column's name, wrapped between two of them.  The lines, and each row's as
    menu.matrix_page reads them, {line: ((role, its number in `own[role]`), cells)}, its first
    line's cells its mark (MARK) and the row after it, every other line's the row around it (as
    menu.page_body's); row `at` is highlighted, every line of it (`highlighted`)."""
    team, tasks = own["team"], own["team"]["tasks"]
    lead = "Marked together" if together else "Your team now"
    said = [f"{team['live']} of {tasks} tasks went live", *(
        [f"{per_live(team)} per task live", f"{per_live(team, ['waiting'])} of it waiting",
         *spent(team, paid)] if team["live"] else [])] if tasks >= FEW else [
        f"{tasks} task{'s' * (tasks > 1)}"]
    # a line too wide breaks between its clauses, each ending in `,` or `:`
    shown = menu.packed(re.split(r"(?<=[,:]) ", f"{lead}: {', '.join(said)}")
                        if tasks else [f"{lead} has no task yet"], " ", room)
    marks = ("●○", "■□") if terminal.utf8() else ("*.", "#-")
    places = {}
    # each row its mark, one character, filled where in use, then its model's name
    tables = {role: [(f"{marks[role != 'orchestrator'][not row['in_use']]} {named(cfg, row)}",
                      numbers(row, COLUMNS[role], paid)) for row in own[role]] for role in ROLES}
    # each table's widths, its names' first; the names' and LEAD's then the widest of the three
    widths = {role: sizes(WORDS[role], COLUMNS[role], rows) for role, rows in tables.items()}
    lead = [max(column) for column in zip(*widths.values())][:1 + len(LEAD)]
    widths = {role: [*lead, *sized[len(lead):]] for role, sized in widths.items()}
    folded = any(sum(sized) + 2 * (len(sized) - 1) > room for sized in widths.values())
    for role, rows in tables.items():
        head, *drawn = table(WORDS[role], COLUMNS[role], rows, room, widths[role], folded)
        shown += ["", head]
        for number, (first, *rest) in enumerate(drawn):
            kind = "accent" if own[role][number]["in_use"] else "dim"
            row = [terminal.styled(first[0], kind) + first[1:], *rest]
            places.update((len(shown) + line, ((role, number), [
                *[(1, 1, MARK)] * (line == 0), (1 + (line == 0), room, None)]))
                for line in range(len(row)))
            shown += [highlighted(line) if at == (role, number) else line for line in row]
    shown += ["", *(terminal.styled(line, "muted")
                    for line in menu.packed(note(own, cfg, paid, together or marked),
                                            terminal.separator(), room))]
    return shown, places


def note(own, cfg, paid, together=False):
    """`NOTE` (its opening line naming the marked roles when `together`), plus one part naming
    each unpriced plan drawn (`unpriced`) and where its price is taken where any drawn line left
    an amount out for lack of a price in `paid`'s currency."""
    base = [MARKED_TASKS, *NOTE[1:]] if together else NOTE
    missing = unpriced(own, paid)
    if not missing:
        return base
    plans = ", ".join(plan_name(cfg, provider, plan) for provider, plan in missing)
    currency = menu.CURRENCY_NAMES[paid["currency"]]
    return [*base, f"no amount: no price in {currency} for {plans} (c, Money)"]


def plan_name(cfg, provider, plan):
    """A plan as `config · money` names its row (`menu.company_name`, then `menu.plan_name`),
    ` · ` between (` - ` without UTF-8), each side plain with its spacing kept and escaped
    injectively where stdout cannot write it so distinct non-ASCII names stay distinct."""
    stdout = getattr(sys.stdout, "encoding", None) or "ascii"
    enc = ("utf-8" if terminal.utf8()
           else "ascii" if codecs.lookup(stdout).name == "utf-8" else stdout)
    escape = codecs.lookup(enc).name != "utf-8"

    def part(ch):
        if ch == "\\":
            return "\\\\"
        try:
            if ch.encode(enc).decode(enc) == ch:
                return ch
        except UnicodeError:
            pass
        return ch.encode("ascii", "backslashreplace").decode("ascii")

    def clean(text):
        text = terminal.plain(text, spaced=True)
        if not escape:
            return text.encode("utf-8", "backslashreplace").decode("utf-8")
        return "".join(part(ch) for ch in text)
    company = clean(menu.company_name(cfg, provider))
    if not company.strip():
        company = clean(provider)
    on = clean(menu.plan_name(cfg, provider, plan))
    sep = " · " if terminal.utf8() else " - "
    return f"{company}{sep}{on}" if on.strip() else company


def unpriced(own, paid):
    """[(provider, plan)] each plan a line `lines` draws took points of that has no price in
    `paid`, once, in the order the lines first draw on them: the team line across ROLES, then
    each role's rows in its own role."""
    drawn = [(own["team"], ROLES), *((row, (role,)) for role in ROLES for row in own[role])]
    return list(dict.fromkeys(
        (provider, plan)
        for row, roles in drawn if row["tasks"] >= FEW and row["live"] > 0
        for role in roles
        for provider, plans in row["usage"][role]["points"].items()
        for plan in plans
        if paid["month"].get(provider, {}).get(plan) is None))


def highlighted(line):
    """A line of the highlighted row as every screen draws one (terminal.highlight), its mark kept
    in the column another screen's `›` takes, so bold where no colour is drawn (NO_COLOR), as
    there that `›` alone shows one elsewhere."""
    return terminal.highlight(line, False) if terminal.colour_depth() else f"\033[1m{line}\033[0m"


def per_live(counts, parts=HOURS):
    """`2.7 h`: the hours a row's or the team's tasks spent on `parts` per task that went live."""
    return f"{math.fsum(counts['hours'][part] for part in parts) / counts['live']:.1f} h"


def spent(team, paid):
    """[`$0.60 per task live: orchestrating $0.20, building $0.27, reviewing $0.13`]: what the
    team's tasks took per task live in each role that took points, to the cent as a row's usage
    cell says it (`took`), after their sum; none where they took none or a plan they took points
    of has no price at `paid`, as a sum of some roles would read as all."""
    plans = priced(team, ROLES, paid)
    if not plans or any(price is None for _, price in plans):
        return []
    each = {DOING[role]: Fraction(round(100 * cost(plans, team["live"])), 100)
            for role in ROLES if (plans := priced(team, role, paid))}
    return [f"{money(sum(each.values()), paid)} per task live: " + ", ".join(
        f"{doing} {money(value, paid)}" for doing, value in each.items())]


def took(row, role, paid, *, per=None):
    """`$0.25 · 0.6%`: what `row` took of its plans in `role` (one role or several, `priced`)
    per `per` (`row["live"]` when omitted) in money (`cost`), beside the points summed (100 one
    login's week on a plan), the share alone where a plan has no price, `-` where it took no
    points, `""` where it would divide by zero: each from its exact value (`fixed`)."""
    plans = priced(row, role, paid)
    if not plans:
        return "-"
    divisor = row["live"] if per is None else per
    if divisor <= 0:
        return ""
    said = f"{fixed(sum(points for points, _ in plans) / divisor, 1)}%"
    if any(price is None for _, price in plans):
        return said
    return f"{money(cost(plans, divisor), paid)}{terminal.separator()}{said}"


def priced(row, role, paid):
    """[(points, price or None)]: each plan `row` took points of in `role` (one role or several),
    at its price a month in `paid` (`money.month`'s)."""
    roles = (role,) if isinstance(role, str) else role
    return [(points, paid["month"].get(provider, {}).get(plan))
            for one in roles
            for provider, plans in row["usage"][one]["points"].items()
            for plan, points in plans.items()]


def cost(plans, divisor):
    """What `plans` (`priced`, all priced) cost per `divisor`, exactly: each plan's points (100
    one login's week on it) at its price a month as written, a week 12/52 of a month."""
    return sum(points * Fraction(str(price)) for points, price in plans) / divisor / 100 * 12 / 52


def money(value, paid):
    """`$0.25`: exact `value` to the cent (`fixed`) in `paid`'s currency, without UTF-8 by its ISO
    code as the Money page says it (menu.money_value)."""
    code = paid["currency"]
    return (usage.SIGNS[code] if terminal.utf8() else f"{code} ") + fixed(value, 2)


def fixed(value, places):
    """Exact `value`, never below zero, rounded once to `places` decimals as its digits: no float
    between, as a float's binary value can lie across a decimal boundary (0.35 below it), or a
    large one's neighbours farther apart than a cent."""
    whole, part = divmod(round(value * 10 ** places), 10 ** places)
    return f"{whole}.{part:0{places}d}"


def numbers(row, columns, paid):
    """A row's texts under `columns`, a table of COLUMNS, at `paid`: below FEW tasks, its tasks
    alone."""
    if row["tasks"] < FEW:
        return (str(row["tasks"]), *[""] * (len(columns) - 1))
    return tuple(text(row, paid) for text in columns.values())


def named(cfg, row):
    """A row's model as `ak models` and `config · your runs` name it: its full name
    (config.model_name), by the name its runs kept where no longer configured or where that name
    drawn plain is empty, then its effort, `none` being none, each plain on its own (menu.named)."""
    name = config.model_name(cfg, row["name"])
    return menu.named({"name": name if terminal.plain(name) else row["name"],
                       "effort": None if row["effort"] == "none" else row["effort"]})


def told(said, room):
    """A folded row's (column's name, its text) pairs, each text after its name, two cells in and
    as many to a line as fit: the indent gives way before a number is parted from its name, and
    one too wide for the screen goes on at its words on lines of its own, two in, the indent
    giving way before a word that fits the screen is cut, never past `room`."""
    lines, joins = [], False    # whether the last line takes another pair
    for head, text in said:
        part = f"{terminal.styled(head, 'muted')} {text}"
        if not text:
            continue
        if joins and terminal.cells(f"{lines[-1]}  {part}") <= room:
            lines[-1] += "  " + part
        elif terminal.cells(part) <= room:
            lines.append(" " * min(2, room - terminal.cells(part)) + part)
            joins = lines[-1].startswith("  ")
        else:
            widest = max((terminal.cells(word) for word in part.split()
                          if terminal.cells(word) <= room), default=0)
            lead = " " * min(2, room - widest)
            lines += [lead + line for line in terminal.wrap(part, room - len(lead))]
            joins = False
    return lines


def hung(text, room):
    """`text` on lines of `room` cells, those after the first two in where each word fits there:
    a word that fits the screen is never cut (docs/cli-design.md)."""
    first, *rest = terminal.wrap(text, room)
    lead = "  " if all(terminal.cells(word) <= room - 2 for word in text.split()) else ""
    return [first, *(lead + line for line in terminal.wrap(" ".join(rest), room - len(lead)))]
