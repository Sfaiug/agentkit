"""Each role's models by the tasks they did with the builders and reviewers now, off the ledger's
own teams by the model each role ran (`model_of`) and its effort: `ak models --json`'s `own`, and
the lines `ak models` draws of it (`lines`).
It hides which teams a row sums, and when a row says nothing yet.  A builder or reviewer
matches a mark for its model at the same effort.  An unrecorded effort (none or blank) matches
only a mark with no effort.  A task that never reached a review matches the reviewer it was
given, at the effort that one was drawn at, any where its run recorded none.  A role with no
model marked matches any recorded model or an unassigned role.
A named role whose run recorded neither harness nor model matches no mark
or row (`counted_as`).
Only the builder and reviewer marks constrain what is counted.  A builder's row counts tasks
with marked reviewers and a reviewer's row counts tasks with marked builders.  `team` counts
tasks with both, including those launched by hand.  Each orchestrator's row counts the ones
it planned.
`ak models --json` lists every model and effort held by the team now or recorded for that
role in the ledger.
The tables show only those drawn in use at opening and those at an effort ak
recorded with FEW tasks or more across the ledger, ordered by those drawn in use at opening
first, in the order held, then by most tasks across the ledger, so marking and unmarking never
move or drop a row.  The owner,
24 Nov 2026: "I really like the current combination of models, and I would like to see why, in
numbers"; 30 Nov 2026: "all spend we do shall flow in the calcualtion"; 1 Dec 2026: "regardless
of orch numbers should be shown. not all 3 roles have to match, rather onyl the one which matters,
so basically only the revierwer I think. [...] Or at least keep that pair?"; asked on 8 Dec 2026
whether to build exactly this: "Build it".
"""

import codecs
from collections import Counter
from fractions import Fraction
import math
import re
from statistics import NormalDist
import sys

from . import config, menu, terminal, usage
from .ledger import HOURS, OWN_COUNTS, ROLES, own_work, recorded, same_release, total
from .rates import Usage

FEW = 20        # a row or the team of fewer tasks says only how many: a few tasks say nothing yet
WORDS = {"orchestrator": "ORCHESTRATOR", "executor": "BUILDER", "reviewer": "REVIEWER"}
DOING = {"orchestrator": "orchestrating", "executor": "building", "reviewer": "reviewing"}
# The roles whose marks constrain what is counted: builders under marked reviewers, reviewers
# under marked builders, orchestrators and `team` under both, whoever orchestrated.
PAIR = ("executor", "reviewer")


def share(part, whole, least=1):
    """A row's `part` of its `whole` as a whole percent, `-` where it counts fewer than `least`."""
    return lambda row, _: (f"{round(100 * row[part] / row[whole])}%" if row[whole] >= least
                           else "-")


Z = NormalDist().inv_cdf(0.975)
BAR = 11        # cells of a row's likely-range bar: 0 to 100% in 10% steps, 50% on the middle cell


def interval(some, total):
    """`(rate, low, high)` of `some` among `total`, each 0 to 1: the Wilson score interval at
    95%."""
    mid, half = some + Z * Z / 2, Z * math.sqrt(some * (total - some) / total + Z * Z / 4)
    return (some / total, max(0.0, (mid - half) / (total + Z * Z)),
            min(1.0, (mid + half) / (total + Z * Z)))


def likely(part, whole):
    """`50% 35–65`: a row's `part` of its `whole` (`share`), then the range its true rate likely
    lies in, in whole percents (`interval`)."""
    def text(row, paid):
        _, low, high = interval(row[part], row[whole])
        dash = "–" if terminal.utf8() else "-"
        return f"{share(part, whole)(row, paid)} {round(100 * low)}{dash}{round(100 * high)}"
    return text


def range_bar(some, total):
    """The likely range of `some` among `total` (`interval`) as a `BAR`-cell bar from 0 to 100%:
    a dot at the rate, the cells of the range bright (`text`), the rest dim (`border`), as a
    meter's bar is drawn (menu.usage_lines)."""
    rate, low, high = interval(some, total)
    lo, at, hi = (round(part * (BAR - 1)) for part in (low, rate, high))
    full, dot, empty = "━•─" if terminal.utf8() else "=o-"
    return (terminal.styled(empty * lo, "border")
            + full * (at - lo) + dot + full * (hi - at)
            + terminal.styled(empty * (BAR - 1 - hi), "border"))


def per_task(part):
    """A row's `part` per task, to a tenth."""
    return lambda row, _: f"{row[part] / row['tasks']:.1f}"


JOBS = 10       # a row of fewer jobs says no missed asks: a job is far rarer than a task


def missed_asks(row, _):
    """What a row's jobs' first done checks found missing, per job, to a tenth; `–` below JOBS
    (`ledger.own_work`)."""
    return fixed(Fraction(row["gaps"], row["checks"]), 1) if row["checks"] >= JOBS else dash()


def false_alarms(row, _):
    """Of the findings a row's reviews handed in, the share false (`ledger.counted`), a whole
    percent; `–` below FEW of them."""
    return (f"{round(100 * row['false_alarms'] / row['findings'])}%" if row["findings"] >= FEW
            else dash())


def dash():
    """What a column says of too few to tell: an en dash, a hyphen without UTF-8."""
    return "–" if terminal.utf8() else "-"


# Each role says the time and the price of what it did alone.  The owner, 25 Dec 2026: "I think
# waiting time is just like that's a hard question that is not necessary data to be shown here";
# of two prices in a row: "why do we have two separate ones? I don't understand that."
PRICE = "price"     # the last column, headed by the currency's sign (`lines`)


def last(role):
    """The time and price of `role` alone per merged task, or in all (`per_merged`)."""
    return {"time": lambda row, _: time_of(row, (role,)),
            PRICE: lambda row, amounts: amounts.took(row, (role,))}


# Each role's table: each column its heading and its text of a row of FEW tasks or more at what
# its plans cost (`money.month`'s), "" where it says nothing; each role serves its own purpose
# (the owner, 24 Nov 2026: "for exec how fast and it goes through without any extra findings and
# rounds, and for reviwer the more issues it finds the better, I guess also issues which we act
# on"; "For orch I think it really mostly is just subjective feeling and how long it takes").
# The rate the owner approved on 8 Dec 2026 as "went live" has always counted merged tasks, and
# reads "merged" since 12 Dec.  Asked on 15 Dec 2026 whether it should instead count only the
# merges that recorded going live, the owner: 'Keep "merged"'.
MERGED = "merged"
LEAD = {"tasks": lambda row, _: str(row["tasks"]), MERGED: likely("live", "tasks")}
# The owner, 8 Dec 2026: 'What does "left out" mean?'
# Asked on 12 Dec 2026 whether to rename it: 'Rename to "missed asks"'.
COLUMNS = {"orchestrator": {**LEAD, "missed asks": missed_asks, **last("orchestrator")},
           "executor": {**LEAD, "passed 1st review": share("first_pass", "tasks"),
                        "reviews": per_task("reviews"), **last("executor")},
           "reviewer": {**LEAD, "issues": per_task("issues"),
                        "false alarms": false_alarms, "broke later": share("broke", "live", FEW),
                        **last("reviewer")}}


def usage_of(found):
    """What each role of the ledger's teams `found` took of each plan, together (`summed`)."""
    out = {role: Usage() for role in ROLES}
    for team in found:
        for role, to in out.items():
            to.add(team["usage"][role])
    return out


def summed(found):
    """The counts, hours and usage of the teams `found` together, exact: what a row sums."""
    parts = found[0]["hours"] if found else HOURS   # the kept count needs only build and review
    return {**{key: sum(team[key] for team in found) for key in OWN_COUNTS},
            "hours": {part: total(team["hours"][part] for team in found) for part in parts},
            "usage": usage_of(found)}


# A name of config.toml is a mark that moves from one release to the next, so a row is the model
# a role ran, never the name.  The owner, 1 Dec 2026: "we used different models and hadrware
# here, which causes the number difference, but that is not clearly stated here."; asked which
# tasks a row counts, the owner picked rows by release.
def model_of(did, cfg):
    """The `(harness, model, name)` a role `did` ({"name"}, and "harness" and "model" where a run
    recorded either) ran: those it recorded, else, as for a mark, those config.toml's entry of
    its name runs now (`config.worker_model`, harness None where it holds no such name), `name`
    None; where no model is named, as one the harness picks, its name stands in for the model,
    as `name` too, so it is no model's id: a run that recorded its harness alone stays that
    harness's pick whatever model config.toml's entry of its name runs later."""
    ran = did.get("harness"), did.get("model")
    harness, model = ran if any(ran) else config.worker_model(cfg, did["name"])
    return (harness, model, None) if model else (harness, did["name"], did["name"])


def counted_as(did, cfg):
    """The row `(harness, model, name, effort or None)` a role `did` of the ledger's own teams
    counts in (`model_of`): None where no seat did it, where a reviewer never read it, or where
    its run recorded only its name, which config.toml may run as another model today
    (ledger.counted leaves a worker so None)."""
    if did and did["name"] is not None and did.get("reviewed", True) and (
            did.get("harness") or did.get("model")):
        return *model_of(did, cfg), recorded(did["effort"])
    return None


def given(did):
    """The role `did` of a team, a reviewer that never read its task as if it had at the effort it
    was `given`, where its run recorded that."""
    return {**did, "effort": did["given"], "reviewed": True} if did and did.get("given") else did


def ours(team, role, now, cfg):
    """Whether `team` matches `now`'s marks for `role` by model and effort. A role with no
    recorded effort matches only a mark with no effort. The reviewer of a task that never reached
    review (not `reviewed`) matches at the effort it was `given`, or at any where none was
    recorded. An unknown worker model matches no marks. Where `now` holds none, an unassigned
    role or any recorded model matches."""
    did = given(team[role])
    if did is None:
        return False
    # Unmarking a whole role on `your runs` admits every known model. The owner, 8 Dec 2026:
    # "when I ahve unselected all, I cant seem to reselct them, THis seems like a proper bug
    # we need fixed. Once in this state I cant manualyl ever go back."
    if not now[role]:
        return True
    ran, effort = model_of(did, cfg), recorded(did["effort"])
    if role == "reviewer" and effort is None and not did["reviewed"]:
        return any(mark[:3] == ran for mark in now[role])
    return (*ran, effort) in now[role]


def teamed(teams, now, cfg, opened=None):
    """Teams matching the marks for `PAIR`, with or without an orchestrator."""
    return [team for team in teams if all(ours(team, role, now, cfg) for role in PAIR)]


def model_row(one):
    """A team mark as the model fields of a `by_role` row."""
    return {"harness": one[0], "model": one[1], "name": one[2], "effort": one[3]}


def task_note(cfg, marked):
    """Whose tasks `teamed` counts under the marks on `config · limits`."""
    def models(role):
        return " or ".join(named(cfg, model_row(one)) for one in marked[role]) or "any model"

    return f"tasks: built by {models('executor')}, reviewed by {models('reviewer')}, whoever planned"


def by_role(teams, now, work, cfg, opened=None, *, all_rows=False):
    """{"team", "orchestrator", "executor", "reviewer"} off the ledger's own teams `teams`, the
    team or marks `now`, {role: {(harness, model, name, effort or None): whether drawn in use}}
    in the order held (matrix.team_now), and `work`, check gaps by name, effort, harness and
    model.  `team` sums the teams matching both roles in PAIR (`teamed`).
    Each role lists the models drawn in use in `opened` or `now` and those at a recorded effort
    with FEW tasks or more across `teams`.  `all_rows` includes every model and effort in
    `opened`, `now` or `teams` without changing which tasks count.
    Each row sums teams matching `now` for the other roles in PAIR (`ours`), with `own_work`
    for orchestrators, of its role's usage what its model took (`Usage.by_model`).  Those drawn
    in use in `opened` (`now` when omitted) come first in the order held, then by most tasks
    across `teams`, model, harness, name and effort, None last."""
    # every row `your runs` opened with keeps its opening order, so unmarking everything never
    # empties the page
    first = now if opened is None else opened
    # A check counts in the release it recorded (`model_of`); one that recorded no model may
    # have run any model its seat's name or harness picked, so it counts in no row.
    by_row = {}
    for (_, effort, harness, model), gaps in work.items():
        if model:
            by_row.setdefault((harness, model, None, effort), []).extend(gaps)
    own = {"team": summed(teamed(teams, now, cfg))}
    for role in ROLES:
        # {(harness, model, name, effort): the teams it did role in under the other marked roles
        # of PAIR}, and its total tasks across `teams` so marking and unmarking never move a row
        did = {held: [] for held in [*first[role], *now[role]]}
        total = {}
        for team in teams:
            if not (one := counted_as(team[role], cfg)):
                continue
            total[one] = total.get(one, 0) + team["tasks"]
            did.setdefault(one, [])
            if all(ours(team, other, now, cfg) for other in PAIR if other != role):
                did[one].append(team)
        in_use = {held for held, drawn in now[role].items() if drawn}
        lead = [held for held, drawn in first[role].items() if drawn]
        # On `your runs` a model's row at no effort reads as the same model twice beside its row
        # at one, and a row of a few tasks says only how many; a row marked at opening stays, to
        # say what the team now does.  The owner, 8 Dec 2026: "I dont want to dispaly models where
        # we did not collect needed data which we collect now, such as effort."; "If numbers are
        # not suffiecint I dont want the model and data to be shown."  Such a row still says
        # its name and its tasks: its mark is what the other tables count by, and a row not
        # drawn cannot be marked.  Asked on 12 Dec 2026 whether it stays or goes, the owner:
        # "Keep name and count".
        rows = {one: {**model_row(one), "in_use": one in in_use, **summed(found),
                      **(own_work(by_row.get(one, ())) if role == "orchestrator" else {})}
                for one, found in did.items() if all_rows or one in lead or one in in_use
                or one[3] is not None and total.get(one, 0) >= FEW}
        # A press selects one orchestrator, even when several open marked. Only the
        # sole selection has no action. This is a screen control, outside the JSON rows.
        if not all_rows and role == "orchestrator" and len(in_use) == 1:
            rows[next(iter(in_use))]["sole"] = True
        # A task's turns may run another model than its run recorded (a handover, a relaunch, a
        # seat's other release), so a row's role takes what its own model took; a name standing
        # in for a harness's pick has no model to tell by and keeps all.  The owner, told on
        # 20 Nov 2026 that a run whose executor changed model mid-run counts under one model:
        # "Fix all four".  What another model spent on a row's tasks is in no model's row: its
        # turn kept no effort to say which.  It stays in the team's line and on Limits.  Asked on
        # 15 Dec 2026 whether to record each turn's effort and count it in that model's row, or
        # leave it, the owner: "Leave it".
        # A turn counts by the release it recorded, one that recorded none in each row it wrote for.
        for (harness, model, name, _), row in rows.items():
            used = row["usage"][role]
            if name is None:
                row["usage"][role] = used.by_model()[model]
            row["usage"][role].seconds = Counter({ran: took for ran, took in used.seconds.items()
                if ran[1] is None or name is None and same_release(ran, (harness, model))})
        own[role] = [*(rows.pop(one) for one in lead), *(rows[one] for one in sorted(
            rows, key=lambda one: (-total.get(one, 0), one[1], *(
                (part is None, part or "") for part in (one[0], one[2], one[3])))))]
    return own


def flip(now, role, row):
    """The team `now` (by_role's) as a mark on `config · your runs` leaves it: `role`'s `row`
    (by_role's) held at its own effort and drawn in use, the one orchestrator, or a builder or
    reviewer drawn so already held no more."""
    held, marks = (row["harness"], row["model"], row["name"], row["effort"]), now[role]
    return {**now, role: {held: True} if role == "orchestrator" else
            {one: drawn for one, drawn in marks.items() if one != held} if marks.get(held)
            else {**marks, held: True}}


def same_orchestrator(role, row):
    """Whether `role`'s `row` (by_role's) is the only orchestrator drawn in use, so no press
    acts on it (`lines`, menu._your_runs)."""
    return role == "orchestrator" and row.get("sole", False)


def sizes(heading, heads, rows):
    """The cells each column of a table headed `heading` takes, its names' first, its `rows`
    (name, its texts under `heads`) each."""
    return [max(map(terminal.cells, column))
            for column in zip((heading, *heads), *((name, *texts) for name, texts in rows))]


def aligned(texts, widths):
    """`texts` each flush right in its column of `widths` cells, two cells apart: ANSI styles
    inside a cell such as `range_bar` kept, as `widths` already fits every cell."""
    return "  ".join(" " * max(0, column - terminal.cells(text)) + text
                     for text, column in zip(texts, widths)).rstrip()


def table(heading, heads, rows, room, widths, folded):
    """A table headed `heading` of `rows`, (name, its texts under `heads`) each, on `room` cells
    at `widths`: its head, then each row's lines, folded where `folded`, as `lines` folds one."""
    word, (name, *sized) = terminal.styled(heading, "bold"), widths
    if folded:
        return [word, *([*hung(label, room), *told(zip(heads, texts), room)]
                        for label, texts in rows)]
    return [word + " " * (name + 2 - terminal.cells(heading))
            + terminal.styled(aligned(heads, sized), "muted"),
            *([f"{terminal.pad(label, name)}  {aligned(texts, sized)}".rstrip()]
              for label, texts in rows)]


def lines(own, cfg, room, paid, at=None, together=False):
    """`own` (`by_role`) as `ak models` draws it on `room` cells, its plans costing what `paid`
    (`money.month`'s) says: a line on the team now, or with `together` on the models marked
    together in its stead (`UsageAmounts.spent` for its total), then one indented line per role
    that took usage (`UsageAmounts.roles`, no rows and absent from `places`), then a table a role
    of its rows in `own`'s order under its role's COLUMNS, each in use marked as
    docs/cli-design.md marks one (menu.config_audit's `●` for the one orchestrator, `■` for any of
    several), named as every screen names it (`named`), and under the last table a muted line
    on any drawn plan without a price (`unpriced`).  The name
    and LEAD's columns are sized once for the
    three tables, to stand under each other, with a `BAR`-cell range bar (`range_bar`) after
    `merged` where any row has a range and every table fits with it (dropped first when the
    width is short), each other column for its own; where a table passes
    the edge every row folds, no column headed: its model's line, then its numbers indented, each
    after its column's name, wrapped between two of them.  The lines, and each row's as
    menu.matrix_page reads them, {line: ((role, its number in `own[role]`), cells)}, its first
    line's one cell its mark (`(1, 1, None)`) unless it is already the orchestrator drawn in use
    (`same_orchestrator`, `(1, 0, None)`), and every other line none, so only a mark a click acts
    on is a spot (terminal.under) and the pointer or a click on that mark, the name, numbers or any
    folded line is as blank space; row `at` is highlighted, every line of it (`highlighted`)."""
    team, tasks = own["team"], own["team"]["tasks"]
    amounts = UsageAmounts(paid)
    lead = "Marked together" if together else "Your team now"
    said = [f"{team['live']} of {tasks} tasks merged", *amounts.spent(team)] if tasks >= FEW else [
        f"{tasks} task{'s' * (tasks > 1)}"]
    # a line too wide breaks between its clauses, each ending in `,` or `:`
    shown = menu.packed(re.split(r"(?<=[,:]) ", f"{lead}: {', '.join(said)}")
                        if tasks else [f"{lead} has no task yet"], " ", room)
    if tasks >= FEW:
        shown += amounts.roles(team, room)
    shown += amounts.note(room)
    marks = ("●○", "■□") if terminal.utf8() else ("*.", "#-")
    places = {}
    # each row its mark, one character, filled where in use, then its model's name
    tables, notes = {}, {}
    for role in ROLES:
        amounts = UsageAmounts(paid)
        tables[role] = [(f"{marks[role != 'orchestrator'][not row['in_use']]} {named(cfg, row)}",
                         numbers(row, COLUMNS[role], amounts)) for row in own[role]]
        notes[role] = amounts.note(room)
    # each table's widths, its names' first; the names' and LEAD's then the widest of the three
    sign = usage.SIGNS[paid["currency"]] if terminal.utf8() else paid["currency"]
    headed = {role: [sign if head == PRICE else head for head in COLUMNS[role]] for role in ROLES}
    widths = {role: sizes(WORDS[role], headed[role], rows) for role, rows in tables.items()}
    lead = [max(column) for column in zip(*widths.values())][:1 + len(LEAD)]
    widths = {role: [*lead, *sized[len(lead):]] for role, sized in widths.items()}
    # where a table has a row with a likely range, give it a bar cell after `merged` if every
    # table still fits (a table with no range reserves none); drop all bars first when width is short
    ranged = {role: any(row["tasks"] >= FEW for row in own[role]) for role in ROLES}
    barred = (any(ranged.values())
              and all(sum(widths[role]) + 2 * (len(widths[role]) - 1)
                      + (BAR + 2) * ranged[role] <= room for role in ROLES))
    folded = not barred and any(sum(sized) + 2 * (len(sized) - 1) > room
                                for sized in widths.values())
    for role, rows in tables.items():
        heads, sized = headed[role], widths[role]
        if folded:      # an amount names its own currency
            heads = [*heads[:-1], ""]
        if barred and ranged[role]:
            cut = len(LEAD)
            heads = (*heads[:cut], "", *heads[cut:])
            sized = (*sized[:1 + cut], BAR, *sized[1 + cut:])
            rows = [(label, (*texts[:cut],
                             range_bar(row["live"], row["tasks"]) if row["tasks"] >= FEW
                             else "",
                             *texts[cut:]))
                    for (label, texts), row in zip(rows, own[role])]
        head, *drawn = table(WORDS[role], heads, rows, room, sized, folded)
        shown += ["", head]
        for number, (first, *rest) in enumerate(drawn):
            entry = own[role][number]
            kind = "accent" if entry["in_use"] else "dim"
            row = [terminal.styled(first[0], kind) + first[1:], *rest]
            mark = [(1, 0, None)] if same_orchestrator(role, entry) else [(1, 1, None)]
            places.update((len(shown) + line, ((role, number), mark if line == 0 else []))
                          for line in range(len(row)))
            shown += [highlighted(line) if at == (role, number) else line for line in row]
        shown += notes[role]
    if missing := unpriced(own, paid):
        plans = ", ".join(plan_name(cfg, provider, plan) for provider, plan in missing)
        currency = menu.CURRENCY_NAMES[paid["currency"]]
        said = f"no amount: no price in {currency} for {plans} (c, Subscriptions)"
        shown += ["", *(terminal.styled(line, "muted") for line in terminal.wrap(said, room))]
    return shown, places


def plan_name(cfg, provider, plan):
    """A plan by its company and name (`menu.company_name`, then `menu.plan_name`),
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
        for row, roles in drawn if row["tasks"] >= FEW
        for role in roles
        for provider, plan in row["usage"][role].plans()
        if paid["month"].get(provider, {}).get(plan) is None))


def highlighted(line):
    """A line of the highlighted row as every screen draws one (terminal.highlight), its mark kept
    in the column another screen's `›` takes, so bold where no colour is drawn (NO_COLOR), as
    there that `›` alone shows one elsewhere."""
    return terminal.highlight(line, False) if terminal.colour_depth() else f"\033[1m{line}\033[0m"


IN_ALL = "in all"


def per_merged(counts):
    """What a row's or the team's totals are divided by and the words saying so: its merged
    tasks, or 1 where none merged, `IN_ALL`, so what tasks that never merged took is still on a
    screen (the owner, 24 Nov 2026: "with thrown away rounds as well, all spend we do shall flow
    in the calcualtion")."""
    return (counts["live"], "per merged task") if counts["live"] else (1, IN_ALL)


def time_of(counts, roles):
    """`2.7 h`: the hours `roles` themselves took of a row's or the team's tasks per merged task,
    or in all (`per_merged`), exact to a tenth (`fixed`): an orchestrator's own turns, a builder's
    builds, a reviewer's reviews; `-` where none is recorded or one is unknown (`ledger.total`)."""
    hours = {"orchestrator": Fraction(counts["usage"]["orchestrator"].seconds.total()) / 3600,
             "executor": counts["hours"]["build"], "reviewer": counts["hours"]["review"]}
    parts = [hours[role] for role in roles]
    if not total(parts):
        return "-"
    divisor = per_merged(counts)[0]
    # Like cents, add the tenths each role shows.
    return f"{fixed(sum(round(part / divisor, 1) for part in parts), 1)} h"


class UsageAmounts:
    """Usage as drawn, keeping only the missing rates of amounts actually shown."""

    # Usage is drawn as money and as a share of one login's week, never as a count of tokens:
    # a million tokens of one model take another share of a week than a million of the next, so
    # counts do not compare across rows.  The owner, 24 Nov 2026, wanted to know "how many tokens
    # did this task take, and how much usage is that of the week"; asked on 12 Dec 2026 whether
    # the count is shown as well: "Money and share only".

    MARK = "*"

    def __init__(self, paid):
        self.paid = paid
        self.missing = set()

    def marked(self, amount, row, roles):
        missing = {model for role in roles for model in row["usage"][role].unrated}
        self.missing.update(missing)
        return amount + self.MARK if missing else amount

    def note(self, room, indent=""):
        if not self.missing:
            return []
        names = sorted({terminal.plain(config.model_label("", model or "")) or "an unknown model"
                        for model in self.missing})
        text = f"{self.MARK} Usage leaves out tokens with no rate yet for {', '.join(names)}."
        return [indent + terminal.styled(line, "muted")
                for line in terminal.wrap(text, room - len(indent))]

    def priced(self, row, roles):
        return [(points, self.paid["month"].get(provider, {}).get(plan))
                for role in roles
                for (provider, plan), points in row["usage"][role].plans().items()]

    def spent(self, team):
        """Sum the three roles' time and price at the precision each shows, per merged task
        or in all (`per_merged`)."""
        plans = [part for role in ROLES if (part := self.priced(team, (role,)))]
        said = [time_of(team, ROLES)]
        divisor, words = per_merged(team)
        if plans:
            if all(price is not None for part in plans for _, price in part):
                amount = money(sum(round(cost(part, divisor), 2) for part in plans), self.paid)
            else:
                share = sum(round(sum(points for points, _ in part) / divisor, 1) for part in plans)
                amount = f"{fixed(share, 1)}%"
            said.append(self.marked(amount, team, ROLES))
        said = " and ".join(text for text in said if text != "-")
        return [f"{said} {words}"] if said else []

    def roles(self, team, room):
        """One indented line for each role of `team` that took usage: its name, a `BAR`-cell bar
        of its share of the largest role's money where every plan `team` drew on has a price
        (dropped first when `room` is short) and its `took` amount."""
        active = [role for role in ROLES
                  if (one := team["usage"][role]).plans() or one.unrated]
        if not active:
            return []
        divisor = per_merged(team)[0]
        plans = self.priced(team, ROLES)
        costs = ({role: (cost(role_plans, divisor) if (role_plans := self.priced(team, (role,)))
                         else Fraction(0)) for role in active}
                 if plans and all(price is not None for _, price in plans) else {})
        top = max(costs.values(), default=0)
        rows = []
        for role in active:
            bar = ""
            if top > 0:
                full, rest = terminal.share_parts(costs[role] / top, BAR)
                bar = full + terminal.styled(rest, "border")
            rows.append((DOING[role], bar, self.took(team, (role,))))
        label_w = max(terminal.cells(label) for label, *_ in rows)
        if top > 0:
            barred = [f"  {terminal.pad(label, label_w)}  {bar}  {amount}"
                      for label, bar, amount in rows]
            if all(terminal.cells(line) <= room for line in barred):
                return barred
        out = []
        for label, _, amount in rows:
            head = f"  {terminal.pad(label, label_w)}  {amount}"
            if terminal.cells(head) <= room:
                out.append(head)
            else:
                out += indented(label, room) + indented(amount, room)
        return out

    def took(self, row, roles, *, per=None):
        """Money per merged task, or in all (`per_merged`), or money and week share per `per`;
        share alone for unpriced plans."""
        divisor, words = per_merged(row) if per is None else (per, None)
        plans = self.priced(row, roles)
        if not plans:
            said = "-"
        elif divisor <= 0:
            return ""
        else:
            said = f"{fixed(sum(points for points, _ in plans) / divisor, 1)}%"
            if all(price is not None for _, price in plans):
                said = (money(cost(plans, divisor), self.paid)
                        + (f"{terminal.separator()}{said}" if words is None else ""))
        # per merged task goes unsaid on a row; in all ends the row's last cell
        return self.marked(said, row, roles) + f" {IN_ALL}" * (words == IN_ALL)


def cost(plans, divisor):
    """What `plans` (`priced`, all priced) cost per `divisor`, exactly: each plan's points (100
    one login's week on it) at its price a month as written, a week 12/52 of a month."""
    return sum(points * Fraction(str(price)) for points, price in plans) / divisor / 100 * 12 / 52


def money(value, paid):
    """`$0.25`: exact `value` to the cent (`fixed`) in `paid`'s currency, without UTF-8 by its ISO
    code."""
    code = paid["currency"]
    return (usage.SIGNS[code] if terminal.utf8() else f"{code} ") + fixed(value, 2)


def fixed(value, places):
    """Exact `value` rounded once to `places` decimals as its digits, `-` before one below zero
    so rounded: no float between, as a float's binary value can lie across a decimal boundary
    (0.35 below it), or a large one's neighbours farther apart than a cent."""
    units = round(value * 10 ** places)
    whole, part = divmod(abs(units), 10 ** places)
    return f"{'-' * (units < 0)}{whole}.{part:0{places}d}"


def numbers(row, columns, amounts):
    """A row's texts under `columns`, a table of COLUMNS, at `amounts`: below FEW tasks, its tasks
    alone."""
    if row["tasks"] < FEW:
        return (str(row["tasks"]), *[""] * (len(columns) - 1))
    return tuple(text(row, amounts) for text in columns.values())


def named(cfg, row):
    """A row's model as `ak models` and `config · your runs` name it: by the name standing in for
    it (`model_of`), else as config.toml's entry running it names it (config.model_name), else
    as every screen labels that harness's model (config.model_label); by its model where that
    label drawn plain is empty; then its effort, `none` being none, each plain on its own
    (menu.named)."""
    ran = row["harness"], row["model"], row["name"]
    held = next((name for name in cfg.get("models") or {}
                 if not row["name"] and model_of({"name": name}, cfg) == ran), None)
    label = row["name"] or (config.model_name(cfg, held) if held else
                            config.model_label(row["harness"] or "", row["model"]))
    return menu.named({"name": label if terminal.plain(label) else row["model"],
                       "effort": None if row["effort"] == "none" else row["effort"]})


def indented(text, room):
    """Wrap two cells in, giving up indentation before splitting a word that fits."""
    widest = max((size for size in map(terminal.cells, text.split()) if size <= room), default=0)
    lead = " " * min(2, room - widest)
    return [lead + line for line in terminal.wrap(text, room - len(lead))]


def told(said, room):
    """A folded row's (column's name, its text) pairs, each text after its name, two cells in and
    as many to a line as fit: the indent gives way before a number is parted from its name, and
    one too wide for the screen goes on at its words on lines of its own, two in, the indent
    giving way before a word that fits the screen is cut, never past `room`."""
    lines, joins = [], False    # whether the last line takes another pair
    for head, text in said:
        part = f"{terminal.styled(head, 'muted')} {text}" if head else text
        if not text:
            continue
        if joins and terminal.cells(f"{lines[-1]}  {part}") <= room:
            lines[-1] += "  " + part
        elif terminal.cells(part) <= room:
            lines.append(" " * min(2, room - terminal.cells(part)) + part)
            joins = lines[-1].startswith("  ")
        else:
            lines += indented(part, room)
            joins = False
    return lines


def hung(text, room):
    """`text` on lines of `room` cells, those after the first two in where each word fits there:
    a word that fits the screen is never cut (docs/cli-design.md)."""
    first, *rest = terminal.wrap(text, room)
    lead = "  " if all(terminal.cells(word) <= room - 2 for word in text.split()) else ""
    return [first, *(lead + line for line in terminal.wrap(" ".join(rest), room - len(lead)))]
