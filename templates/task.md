# Title

<!-- One behaviour per task, at most $max_checks checks per round. Allow $executor_size. -->
## Goal
One checkable outcome. For example, the existing export.sh takes name:status
arguments and should print only active names, space-separated and in input order.

## Constraints
- Boundaries the work must respect.
- $Review_rounds round$s is the budget (`rounds` defaults to $review_rounds).

<!-- Optional. -->
## Decided
Not wanted: add an archive browser.
Accepted: the export skips archived rows.

## Done when
Start with what existing checks cover and which mistakes would still pass.
Use a temporary probe for one-off evidence. Prefer extending existing tests
when a lasting gap remains. A new test is welcome when needed.
Focused checks exit 0 on success. At least one must fail on the old behaviour.
Omit the suite declared by `tests:` in AGENTS.md. Otherwise mark it `# once`.

```bash
out=$(bash export.sh Ada:active Bea:archived Cy:active) && test "$out" = "Ada Cy"
bash tests/smoke.sh  # once
```
