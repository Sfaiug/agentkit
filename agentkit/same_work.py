"""What launches took at each value of a setting, each ended where ak's own rule ends it at that
value, in sums that add up over any teams.  The owner, 25 Dec 2026: "Would we actually save time
as a whole, even though the time goes now down, but then we would need more task and stuff?" """

from collections import Counter
from fractions import Fraction
import math

from . import history, ledger, transitions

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


def _took(launch, phases, until):
    """The sums of `launch` alone, ended at `until`: usage by (provider, plan), and the tokens no
    rate is known for."""
    merged = launch["merged"] and until == math.inf
    hours = lambda *kinds: _hours((row["started_at"], min(row["ended_at"], until))
                                  for row in phases if row["phase"] in kinds)
    sums = Counter(launches=1, merged=int(merged), lines=launch["first_review_lines"] * merged,
                   worked=hours("executor", "reviewer", "done-when"),
                   landing=hours("merge wait", "merge") * merged)
    for at, used, share in launch["took"]:
        if at <= until:
            for key, value in (*used.plans().items(), ("unrated", used.unrated.total())):
                sums[key] += value * share
    return sums


def counted(launches):
    """[each own team's roles and `at`, {(setting, value): sums}] of `ledger._launches`, what each
    review left and which launch merged read only now: a page counting for itself waits for neither."""
    teams, left = {}, launches and history.review_ends()
    for launch in launches:
        launch |= {"left": left, "merged": history.merged(launch)}
        at = teams.setdefault(repr(launch["team"]), {**launch["team"], "at": {}})["at"]
        ends, phases = dict(_values(launch)), history.phases(launch["run_id"])
        took = {until: _took(launch, phases, until) for until in {*ends.values()} - {None}}
        for key in (key for key, until in ends.items() if until in took):
            at.setdefault(key, Counter()).update(took[ends[key]])
    return list(teams.values())
