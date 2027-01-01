# CLI design

Screens use `terminal.py`'s drawing helpers. Code and tests define behaviour.

## Frame

Every screen shares one frame, `note` too. Header: `agentkit`, screen name and job left,
clock right. Under it: `border` rule, rows, blank line, key line. On main and `c`, usage sits
under the header. The rule is ak's one progress indicator: a counted job fills it; the rainbow
glides along it while a screen waits. Helpers:
`terminal.header_line`, `terminal.rule_line`, `terminal.key_line`, `terminal.layout_width`.

## Width and rhythm

Layout is 40 to 120 columns, listings to 100 (owner, 18 Nov
2026): narrower gets no fix. A project's, harness's or company's name is bold, flush left over
its seats, models or subscriptions (`+ add a subscription`'s too), two spaces in; a blank
line parts projects.

Rows are fixed columns, sized once per draw, split by two-space gutters, never ` · `:
number, first's `■` or blank, name, model, state, count, tasks, line.

Nothing is cut inside a word, glyph or sentence. A column gives way first,
long lines wrap at words; a cramped row folds onto an indented line. No
line keeps trailing space. Helpers: `terminal.cut`, `terminal.wrap`, `terminal.pad`,
`terminal.cells`, `terminal.plain`, `terminal.styled`.

## Words

Words are plain and explain themselves.

- **Glyphs:** each is followed by its word (`● working`).
- **Marks:** `●`/`○` pick one, `■`/`□` any, `−` some have it, `▒` continue with; on accent, off dim
  (`terminal.toggle`).
- **Models:** named in full, version included: `Opus 5.5`, `gpt-6.1-sol`
  (`config.model_name`).
- **Subscriptions:** named by provider, a roman numeral among
  several (`Claude II`), never by key or account (`config.account_label`).
- **Ages:** `<1m`, `5m`, `2h` or `3d`, never seconds (`terminal.format_age`).
- **Tasks, runs and estimates:** no screen names a task or run, nor says when work
  will finish.
- **Progress:** every bar is a seat's progress line (`terminal.share_line`, `terminal.plan_bar`),
  on main all to one edge: `3 of 8   2 tasks   ━━━━╸────` (owner, 25 Dec 2026).
- **Over time:** hourly marks run oldest first in eighths (`▁`–`█`, full at 1 or more), `·` with
  no reading, else `no readings yet`.

Hover moves and explains nothing: options replace the lit row's model, its models under usage,
window-wide (owner, 9, 17 Nov, 21, 25 Dec 2026).

## Characters

A screen draws only Windows-1252, `−≈≤≥`, `●○■□✓▸◂←↑→↓⏎␣`, Box Drawing and Block Elements
(`tests/test_boundaries.py`). Only the Notifications preview keeps 🙋 or ✅. Without UTF-8,
only the words remain.

## States

A seat has six words (`terminal.STATES`): `● working`, `║ paused`,
`! needs you`, `✓ done`, `○ idle` and `○ out of usage`. `watch.session_state` decides it for
every screen, the seat's bar included. A state colours its word, never its row
(`terminal.state_text`, `terminal.state_colour`).

## Keys

Screens read single keys.

- **Arrows, Space and Enter:** arrows move the highlight as they point (`terminal.moved`), on
  selection: a row whole, a cell, row bold; in a lit row, accent (`terminal.highlight`,
  `terminal.selected`). Space marks; Enter opens (`terminal.keys`), `c`'s pages from its rows;
  either presses main's options. What asks has the highlight.
- **Lists:** a press on what holds several choices drops their list open there, over the rows
  below (`drop_list`).
- **Adding:** `+` on Subscriptions turns its last line into what can be added, as a lit row's
  words: `Add   Claude   ChatGPT` (`table.offered`); Esc or another row turns it back.
- **Esc:** goes back; on main, leaves.
- **A screen's own keys:** its key line names them after the shared ones.
- **Digits:** open that seat.
- **Pointer:** clicks do what keys do, and press a seat's bar buttons. The
  pointer lights what a click acts on, never a second highlight; a page whose body is the lit
  row's keeps one lit off its rows. A meter opens its subscription.

An ignored key says nothing. Keys answer within 100 ms. Helpers:
`terminal.Keyboard`, `terminal.read_key`, `terminal.choose`, `terminal.field`,
`terminal.under`.

Example: `↑↓←→ move   ␣ main   w ▒ continue with   esc back`.

## Colour

Screens ask for roles, never RGB, each its colour alone: `working` accent,
`needs you` warning, `done` success, `FAIL` and `out of usage` error, `idle`, `paused`, `waiting` dim; a
seat's bar transparent, its chip on-accent on its state's. Names and numbers `text`, what tells of
its neighbour `muted`, what the eye skips `dim`, lines `border`, ak's own word `info`; selection
keeps them. A fade nears the background; lit, the text; moving, the rainbow (`themes.RAINBOW`).

The terminal's background picks the shades (`themes.ROLES`); where they read (`reads.py`), plain
cells set no background. `NO_COLOR` colours nothing.

Colour says where a thing stands, never who.

## Motion

Something moves only on work, change, or under the pointer: work breathes,
news pulses, settles, nudges, lines and meters grow and glide, highlights glow.
One time each (`motion.py`):

- **Coming up:** unsent text, page, card, screens opening.
- **Fading out:** left highlights, removed rows, cards, a seat gone alone.
- **Blinking:** a press's change.
- **Filling:** a mark.
- **A light passing:** a done line, an effort's top word.
- **A light going round,** a breath: a line with no plan, a waiting rule.

`motion.Clock` runs them where colour moves; a key ends each on its last frame.

## Other listings

`ak run status`, `ak orch list`, `ak usage` and `ak --help` print once, unframed: fixed columns,
the screens' names, states and colours.
