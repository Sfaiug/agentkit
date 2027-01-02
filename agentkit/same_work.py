"""What launches took at each value of a setting, each ended where ak's own rule ends it at that
value, in sums that add up over any teams.  The owner, 25 Dec 2026: "Would we actually save time
as a whole, even though the time goes now down, but then we would need more task and stuff?" """

from collections import Counter, defaultdict
from fractions import Fraction
import math

from . import history, ledger, record, transitions

LINES = 10      # the lines a value of `executor_lines` or `orchestrator_lines` spans


def _ends(launch, limits):
    """When the review ended after which ak gives `launch` under `limits` no further round;
    infinity where it ends as it went, None where that review kept no time."""
    state = {"policy": limits, "round_summaries": [], "own_pr": launch["kind"] == "seat PR"}
    for number, (verdict, review, landing) in enumerate(launch["rounds"], 1):
        left, ended = launch["left"].get(review, (0, None))
        state["landing_review"] = row = {"round": number, "verdict": verdict, "finding_count": left}
        # what a landing's review left never ends a launch at once: its round had passed
        state["round_summaries"].append({"verdict": "PASS"} if landing else row)
        if verdict != "PASS" and (transitions.rescope(state) or not (
                number < limits["review_rounds"] or transitions.extra_round(state, number + 1))):
            return ended
    return math.inf


def _values(launch):
    """((setting, value), when `launch` ends at it) of the value its size falls under and, for a
    task, of each limit's up to its own: how it would have gone past that nobody can tell."""
    limits, size = launch["policy"], ledger._upto(launch["first_review_lines"], LINES)
    own = launch["kind"] == "seat PR"
    yield ("orchestrator_lines" if own else "executor_lines", size), _ends(launch, limits)
    for setting, least in () if own else (
            ("review_rounds", 1), ("extra_rounds", 0), ("rescope_findings", 1)):
        for value in range(least, limits[setting] + 1):
            yield (setting, value), _ends(launch, {**limits, setting: value})


def _hours(spans):
    """The hours at least one of `spans`, (start, end) each, covers, exactly."""
    covered, until = Fraction(0), -math.inf
    for start, end in sorted(spans):
        covered += max(0, Fraction(end) - Fraction(max(start, until)))
        until = max(until, end)
    return covered / 3600


def _span(launch, until=math.inf):
    """`launch` from its start to its finish, every wait and its landing in it, or to `until`."""
    start, end = launch["started_at"], launch["finished_at"]
    if not record.finite_number(start):
        return end, end
    # A run can finish cleaning up after ak already saw it merge.
    merged = launch.get("merge_observed_at")
    if record.finite_number(merged) and start <= merged < end:
        end = merged
    return start, min(end, until)


def _paces(launches):
    """{day: the hours a launch takes over those of one started that day}.  One team's tasks of 100
    lines, most of a quick day, took 0.7 of the hours its 300-line ones did for as many lines
    merged; those of the same days 1.5 times as many (31 Dec 2026)."""
    days = defaultdict(list)
    for span in map(_span, launches):
        days[span[0] // 86400].append(_hours([span]))
    each = sum(map(sum, days.values())) / (len(launches) or 1)
    return {day: each * len(hours) / (sum(hours) or 1) for day, hours in days.items()}


def _took(launch, until):
    """The sums of `launch` alone, ended at `until`: its hours, as on an average day (`_paces`),
    those lost as it did not merge, usage by (provider, plan), and its tokens with a rate and, by
    (model,), without one."""
    merged = launch["merged"] and until == math.inf
    hours = _hours([_span(launch, until)]) * launch["pace"]
    sums = Counter(launches=1, merged=int(merged), lines=launch["first_review_lines"] * merged,
                   hours=hours, lost=hours * (not merged))
    for at, used, share in launch["took"]:
        if at <= until:
            for key, value in used.plans().items():
                sums[key] += value * share
            for model, tokens in used.unrated.items():
                sums[model,] += tokens * share
            sums["rated"] += used.valued.total() * share
    return sums


def counted(launches):
    """([each own team's roles and `at`, {(setting, value): sums}], how many tasks ran at once: the
    hours all of them took over the hours any of them ran, each session's its own) of
    `ledger._launches`, what each review left and which launch merged read only now: a page
    counting for itself waits for neither."""
    teams, sessions, left = {}, defaultdict(list), launches and history.review_ends()
    paces = _paces(launches)
    for launch in launches:
        launch |= {"left": left, "merged": history.merged(launch),
                   "pace": paces[_span(launch)[0] // 86400]}
        if launch["kind"] != "seat PR":
            sessions[launch.get("session") or object()].append(_span(launch))
        at = teams.setdefault(repr(launch["team"]), {**launch["team"], "at": {}})["at"]
        ends = dict(_values(launch))
        took = {until: _took(launch, until) for until in {*ends.values()} - {None}}
        for key in (key for key, until in ends.items() if until in took):
            at.setdefault(key, Counter()).update(took[ends[key]])
    hours = sum(_hours([span]) for spans in sessions.values() for span in spans)
    return list(teams.values()), hours / sum(map(_hours, sessions.values())) if hours else 1


def summed(teams, setting, values):
    """What `teams`, `counted`'s as kept, took at each of `setting`'s `values`, together."""
    sums = Counter()
    for team in teams:
        for value in values:
            sums.update(team["at"].get((setting, value), ()))
    return Counter({key: Fraction(sum_) for key, sum_ in sums.items()})


def done(sums, at_once=1, lines=None):
    """What `lines` merged lines, or one merged launch, take at the rate of `sums`: launches, those
    not merged, hours until all of it landed with so many running `at_once` or all of them where
    fewer, the share of them those not merged took, usage by plan; None where none merged."""
    merged = sums["lines" if lines else "merged"]
    if not merged:
        return None
    each = Fraction(lines or 1) / merged
    launches = each * sums["launches"]
    return (launches, each * (sums["launches"] - sums["merged"]),
            each * sums["hours"] / min(at_once, launches), sums["lost"] / (sums["hours"] or 1),
            {key: each * used for key, used in sums.items() if len(key) == 2})
