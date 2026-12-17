# Title

## Goal
`export.sh` prints active names, space-separated in input order.

## Constraints
- One behaviour, at most $max_checks checks per round.
- Allow $executor_size.
- $Review_rounds round$s is the budget (`rounds` defaults to $review_rounds).

## Decided
Not wanted: sorting.
Accepted: active only.

## Done when
Probe regressions. Extend tests for lasting gaps.
One check must fail before patching.
Omit `tests:`. Mark other suites `# once`.

```bash
set -o pipefail; bash export.sh Cy:active Bea:archived Ada:active | awk 1 | diff <(echo "Cy Ada") -
bash tests/smoke.sh  # once
```
