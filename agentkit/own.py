"""Each role's models by the tasks they did with the builders and reviewers now, off the ledger's
own teams by the model each role ran (`model_of`) and its effort: `ak models --json`'s `own`, and
what `config · your runs` and `ak models` say of each (`your_runs_page`).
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
import sys

from . import config, menu, terminal, usage
from .ledger import HOURS, OWN_COUNTS, ROLES, own_work, recorded, same_release, total
from .rates import Usage, lacking

FEW = 20        # a row or the team of fewer tasks says only how many: a few tasks say nothing yet
DOING = {"orchestrator": "orchestrating", "executor": "building", "reviewer": "reviewing"}
# The roles whose marks constrain what is counted: builders under marked reviewers, reviewers
# under marked builders, orchestrators and `team` under both, whoever orchestrated.
PAIR = ("executor", "reviewer")
PARTNER = {"executor": "reviewer", "reviewer": "executor", "orchestrator": "executor"}


def share(part, whole, least=1):
    """A row's `part` of its `whole` as a whole percent, `–` where it counts fewer than `least`."""
    return lambda row: f"{round(100 * row[part] / row[whole])}%" if row[whole] >= least else dash()


def per_task(part):
    """A row's `part` per task, to a tenth."""
    return lambda row: f"{row[part] / row['tasks']:.1f}"


JOBS = 10       # a row of fewer jobs says no missed asks: a job is far rarer than a task


def missed_asks(row):
    """What a row's jobs' first done checks found missing, per job, to a tenth; `–` below JOBS
    (`ledger.own_work`)."""
    return fixed(Fraction(row["gaps"], row["checks"]), 1) if row["checks"] >= JOBS else dash()


def dash():
    """What a column says of too few to tell: an en dash, a hyphen without UTF-8."""
    return "–" if terminal.utf8() else "-"


# Each role's own columns, beside those of every table (`figures`): its heading and its text of a
# row of FEW tasks or more; each role serves its own purpose
# (the owner, 24 Nov 2026: "for exec how fast and it goes through without any extra findings and
# rounds, and for reviwer the more issues it finds the better, I guess also issues which we act
# on"; "For orch I think it really mostly is just subjective feeling and how long it takes").
# The rate the owner approved on 8 Dec 2026 as "went live" has always counted merged tasks, and
# reads "merged" since 12 Dec.  Asked on 15 Dec 2026 whether it should instead count only the
# merges that recorded going live, the owner: 'Keep "merged"'.
MERGED = "merged"
# The owner, 8 Dec 2026: 'What does "left out" mean?'
# Asked on 12 Dec 2026 whether to rename it: 'Rename to "missed asks"'.
COLUMNS = {"orchestrator": {"missed asks": missed_asks},
           "executor": {"passed 1st review": share("first_pass", "tasks"),
                        "reviews": per_task("reviews")},
           "reviewer": {"issues": per_task("issues"),
                        "false alarms": share("false_alarms", "findings", FEW),
                        "broke later": share("broke", "live", FEW)}}


# Each role says the time and the price of what it did alone.  The owner, 25 Dec 2026: "I think
# waiting time is just like that's a hard question that is not necessary data to be shown here";
# of two prices in a row: "why do we have two separate ones? I don't understand that."
def figures(role, row, amounts):
    """What `row`'s table says of it: its tasks, then, of FEW or more, the share merged, `role`'s
    own COLUMNS, and the time and price of `role` alone for each merged (`per_merged`)."""
    said = [f"{row['tasks']:,}"]
    if row["tasks"] >= FEW:
        said += [share("live", "tasks")(row), *(text(row) for text in COLUMNS[role].values()),
                 time_of(row, (role,)), amounts.took(row, (role,))]
    return said


def said(team, amounts):
    """The clauses the team's line says, each its (number, words) pairs: its tasks, and of FEW or
    more the share merged and the hours of work and price of a merged one, the three roles
    together: of work, as what Settings calls hours runs from a task's start to its landing."""
    count = team["tasks"]
    if count < FEW:
        return [[(str(count or "no"), "task" + "s" * (count != 1) + " yet" * (not count))]]
    hours, price, each = time_of(team, ROLES), amounts.spent(team), per_merged(team)[1]
    took = [clause for clause in ((hours, f"of work {'and' if price != dash() else each}"),
                                  (price, each)) if clause[0] != dash()]
    return [[(f"{count:,}", "tasks")], [(share("live", "tasks")(team), "merged")],
            took][:2 + bool(took)]


def usage_of(found, roles):
    """What each of `roles` of the ledger's teams `found` took of each plan, together (`summed`)."""
    out = {role: Usage() for role in roles}
    for team in found:
        for role, to in out.items():
            to.add(team["usage"][role])
    return out


def summed(found, roles=ROLES):
    """The counts, hours and usage by `roles` of the teams `found` together, exact: what a row
    sums, on a page its own role's alone, as the sums are most of what it waits for to open."""
    parts = found[0]["hours"] if found else HOURS   # the kept count needs only build and review
    return {**{key: sum(team[key] for team in found) for key in OWN_COUNTS},
            "hours": {part: total(team["hours"][part] for team in found) for part in parts},
            "usage": usage_of(found, roles)}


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


def mark_of(row):
    """A `by_role` row's model at its effort, as a team holds it marked."""
    return row["harness"], row["model"], row["name"], row["effort"]


def model_row(one):
    """A team mark as the model fields of a `by_role` row."""
    return {"harness": one[0], "model": one[1], "name": one[2], "effort": one[3]}


def _row(role, one, found, roles, gaps=()):
    """Model `one`'s row in `role` over the teams `found`, with what `roles` used and, of an
    orchestrator, its checks' `gaps` (`by_role`)."""
    row = {**model_row(one), **summed(found, roles),
           **(own_work(gaps) if role == "orchestrator" else {})}
    # A task's turns may run another model than its run recorded (a handover, a relaunch, a
    # seat's other release), so a row's role takes what its own model took; a name standing
    # in for a harness's pick has no model to tell by and keeps all.  The owner, told on
    # 20 Nov 2026 that a run whose executor changed model mid-run counts under one model:
    # "Fix all four".  What another model spent on a row's tasks is in no model's row: its
    # turn kept no effort to say which.  It stays in the team's line.  Asked on
    # 15 Dec 2026 whether to record each turn's effort and count it in that model's row, or
    # leave it, the owner: "Leave it".
    # A turn counts by the release it recorded, one that recorded none in each row it wrote for.
    (harness, model, name, _), used = one, row["usage"][role]
    if name is None:
        row["usage"][role] = used.by_model()[model]
    row["usage"][role].seconds = Counter({ran: took for ran, took in used.seconds.items()
        if ran[1] is None or name is None and same_release(ran, (harness, model))})
    return row


def by_role(teams, now, work, cfg, opened=None, *, all_rows=False):
    """{"team", "orchestrator", "executor", "reviewer"} off the ledger's own teams `teams`, the
    team or marks `now`, {role: {(harness, model, name, effort or None): whether drawn in use}}
    in the order held (matrix.team_now), and `work`, check gaps by name, effort, harness and
    model.  `team` sums the teams matching both roles in PAIR (`teamed`).
    Each role lists the models drawn in use in `opened` or `now` and those at a recorded effort
    with FEW tasks or more across `teams`.  `all_rows` includes every model and effort in
    `opened`, `now` or `teams` without changing which tasks count.
    A row sums teams matching `now` for the other roles in PAIR (`ours`, else `others`), `own_work`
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
        total, others = {}, {}
        for team in teams:
            if not (one := counted_as(team[role], cfg)):
                continue
            total[one] = total.get(one, 0) + team["tasks"]
            did.setdefault(one, [])
            # with others: a role nobody had, or whose model is unknown (None), names no other
            unmarked = [team[other] for other in PAIR
                        if other != role and not ours(team, other, now, cfg)]
            if all(partner and partner["name"] for partner in unmarked):
                (others if unmarked else did).setdefault(one, []).append(team)
        # `others`: a model of too few tasks beside the partners marked says on the page what it did
        # with others, as its old ones once.  The owner, 25 Dec 2026: "it's kind of interesting to
        # compare an old model to a new model"
        few = lambda found: sum(team["tasks"] for team in found) < FEW
        apart = {one: found for one, found in others.items()
                 if not all_rows and few(did[one]) and not few(found)}
        did.update(apart)
        in_use = {held for held, drawn in now[role].items() if drawn}
        lead = [held for held, drawn in first[role].items() if drawn]
        # On `your runs` a model's row at no effort reads as the same model twice beside its row
        # at one, and a row of a few tasks says only how many; a row marked at opening stays, to
        # say what the team now does.  The owner, 8 Dec 2026: "I dont want to dispaly models where
        # we did not collect needed data which we collect now, such as effort."; "If numbers are
        # not suffiecint I dont want the model and data to be shown."  The page only names
        # one so marked (`your_runs_page._foot`): its mark is what the other tables count by.
        # `all`: its tasks whoever its partners were, a word of the screen's, outside the JSON rows
        rows = {one: {**model_row(one), "in_use": one in in_use,
                      **_row(role, one, found, ROLES if all_rows else (role,), by_row.get(one, ())),
                      **({} if all_rows else {"all": total.get(one, 0), "others": one in apart})}
                for one, found in did.items() if all_rows or one in lead or one in in_use
                or one[3] is not None and total.get(one, 0) >= FEW}
        # A press selects one orchestrator, even when several open marked. Only the
        # sole selection has no action. This is a screen control, outside the JSON rows.
        if not all_rows and role == "orchestrator" and len(in_use) == 1:
            rows[next(iter(in_use))]["sole"] = True
        own[role] = [*(rows.pop(one) for one in lead), *(rows[one] for one in sorted(
            rows, key=lambda one: (-total.get(one, 0), one[1], *(
                (part is None, part or "") for part in (one[0], one[2], one[3])))))]
    return own


def partners(teams, now, cfg):
    """For each (role, mark), its row with each partner it did FEW tasks or more with.
    A task never reviewed counts only at the effort it was given, and one whose builder or reviewer
    was an unknown model in no pair, as in no row of `by_role` (`ours`). No check belongs to a
    pair, and neither partner need be marked."""
    teams = teamed(teams, dict.fromkeys(PAIR, {}), cfg)

    def with_each(teams, roles):
        did = {}
        for team in teams:
            for role in roles:
                one, other = (counted_as(part, cfg) for part in (
                    team[role], given(team[PARTNER[role]])))
                if one and other and None not in (one[3], other[3]):
                    did.setdefault((role, one), {}).setdefault(other, []).append(team)
        rows = {held: {other: _row(*held, found, held[:1]) for other, found in its.items()
                       if sum(team["tasks"] for team in found) >= FEW} for held, its in did.items()}
        return {held: its for held, its in rows.items() if its}

    rows = with_each(teams, ROLES)
    # Keep all reviewers only for orchestrators with no qualifying builder under the marks.
    if now["reviewer"]:
        marked = [team for team in teams if ours(team, "reviewer", now, cfg)]
        rows.update(with_each(marked, ("orchestrator",)))
    return rows


def flip(now, role, held):
    """The team `now` (by_role's) as a mark on `config · your runs` leaves it: `role`'s model
    `held` (`mark_of`) drawn in use, the one orchestrator, or a builder or reviewer drawn so
    already held no more."""
    marks = now[role]
    return {**now, role: {held: True} if role == "orchestrator" else
            {one: drawn for one, drawn in marks.items() if one != held} if marks.get(held)
            else {**marks, held: True}}


def same_orchestrator(role, row):
    """Whether `role`'s `row` (by_role's) is the only orchestrator drawn in use, so no press
    acts on it (`your_runs_page.show`)."""
    return role == "orchestrator" and row.get("sole", False)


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


IN_ALL = "in all"


def per_merged(counts):
    """What a row's or the team's totals are divided by and the words saying so: its merged
    tasks, or 1 where none merged, `IN_ALL`, so what tasks that never merged took is still on a
    screen (the owner, 24 Nov 2026: "with thrown away rounds as well, all spend we do shall flow
    in the calcualtion")."""
    return (counts["live"], "a merged task") if counts["live"] else (1, IN_ALL)


def time_of(counts, roles):
    """`2.7 h`: the hours `roles` themselves took of a row's or the team's tasks per merged task,
    or in all (`per_merged`), exact to a tenth (`fixed`): an orchestrator's own turns, a builder's
    builds, a reviewer's reviews; `–` where none is recorded or one is unknown (`ledger.total`)."""
    hours = {"executor": "build", "reviewer": "review"}
    parts = [counts["hours"][hours[role]] if role in hours else
             Fraction(counts["usage"][role].seconds.total()) / 3600 for role in roles]
    if not total(parts):
        return dash()
    divisor = per_merged(counts)[0]
    # Like cents, add the tenths each role shows.
    return f"{fixed(sum(round(part / divisor, 1) for part in parts), 1)} h"


class UsageAmounts:
    """Usage as drawn, keeping only the rates and prices that amounts actually shown lack."""

    # Usage is drawn as money and as a share of one login's week, never as a count of tokens:
    # a million tokens of one model take another share of a week than a million of the next, so
    # counts do not compare across rows.  The owner, 24 Nov 2026, wanted to know "how many tokens
    # did this task take, and how much usage is that of the week"; asked on 12 Dec 2026 whether
    # the count is shown as well: "Money and share only".

    MARK = "*"
    NOTE = f"{MARK} Usage leaves out tokens with no rate yet"

    def __init__(self, paid):
        self.paid = paid
        self.missing, self.unpriced = set(), {}

    def marked(self, amount, row, roles):
        """`amount` with the `MARK` where it leaves out tokens `roles` took (`lacking`)."""
        used = [row["usage"][role] for role in roles]
        if not lacking(sum(part.unrated.total() for part in used),
                       sum(part.valued.total() for part in used)):
            return amount
        self.missing.update(model for part in used for model in part.unrated)
        return amount + self.MARK

    @classmethod
    def note(cls, models):
        """What the `MARK` by an amount says: whose tokens it leaves out."""
        names = sorted({terminal.plain(config.model_label("", model or "")) or "an unknown model"
                        for model in models})
        return f"{cls.NOTE} for {', '.join(names)}."

    def notes(self, cfg):
        """A sentence each on what the amounts drawn lack: what the `MARK` by one says, and the
        plans without a price, in the order first drawn on."""
        plans = dict.fromkeys(plan_name(cfg, *plan) for plan in self.unpriced)
        return [*[self.note(self.missing)] * bool(self.missing),
                *[f"no amount: no price in {menu.CURRENCY_NAMES[self.paid['currency']]} for "
                  f"{', '.join(plans)} (c, Subscriptions)"] * bool(plans)]

    def priced(self, row, roles):
        plans = [(plan, points, self.paid["month"].get(plan[0], {}).get(plan[1]))
                 for role in roles for plan, points in row["usage"][role].plans().items()]
        self.unpriced.update((plan, None) for plan, _, price in plans if price is None)
        return [plan[1:] for plan in plans]

    def spent(self, team):
        """The three roles' price per merged task, or in all (`per_merged`), as the sum of the
        amounts they show (`took`), so it adds up from them; `–` where none has one."""
        plans = [part for role in ROLES if (part := self.priced(team, (role,)))]
        divisor = per_merged(team)[0]
        if not plans:
            amount = dash()
        elif all(price is not None for part in plans for _, price in part):
            amount = money(sum(round(cost(part, divisor), 2) for part in plans), self.paid)
        else:
            share = sum(round(sum(points for points, _ in part) / divisor, 1) for part in plans)
            amount = f"{fixed(share, 1)}%"
        return self.marked(amount, team, ROLES)

    def shares(self, team):
        """{role: its part of the price of `team`'s tasks}, {} where a plan has none."""
        plans = {role: self.priced(team, (role,)) for role in ROLES}
        if any(price is None for of in plans.values() for _, price in of):
            return {}
        costs = {role: cost(of, 1) if of else 0 for role, of in plans.items()}
        whole = sum(costs.values())
        return {role: took / whole for role, took in costs.items()} if whole else {}

    def took(self, row, roles):
        """Money per merged task, or in all (`per_merged`); a week's share for unpriced plans."""
        divisor, words = per_merged(row)
        plans = self.priced(row, roles)
        if not plans:
            said = dash()
        elif all(price is not None for _, price in plans):
            said = money(cost(plans, divisor), self.paid)
        else:
            said = f"{fixed(sum(points for points, _ in plans) / divisor, 1)}%"
        # a merged task goes unsaid on a row; in all ends the row's last cell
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
