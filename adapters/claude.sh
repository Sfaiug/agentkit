#!/usr/bin/env bash
# Claude Code adapter.  run <model> <effort> <workspace> <prompt-file> <out-dir> [session-id]
#                       usage        -> Anthropic subscription meters as JSON, with the
#                                    usage-limit resets the login holds, by kind
#                       reset <kind> -> spend one reset of that kind, and print what is left
#                       interactive <model> <effort> [session-id [new]] -> the TUI command line,
#                                    for `ak orch`; the id resumes that conversation, or with
#                                    `new` opens the seat's next one under an id it was given
#                       install      -> the native installer, unless claude is already here
#                       login [again] -> the device-code login, unless already logged in;
#                                    `again` signs in afresh over a login that still stands
#                       logout       -> Claude Code's own sign-out of this login, and its worker
#                                    token removed; 0 at once where nothing is signed in
#                       forget       -> a named account's own files removed, its config directory
#                                    and worker token: a link in them goes, never what it leads
#                                    to; the usual login is refused
#                       auth [seat]  -> 0 when a turn can authenticate, 1 and one line why;
#                                    `seat` asks about the interactive login alone, never the
#                                    worker token, because the two expire apart; a yes ends
#                                    `; logged in as <email>` where Claude Code wrote it down
#                       login-end    -> {"email","ends","plan"}: whose the interactive login is, the
#                                    epoch second it ends, after which only a new login serves,
#                                    and the plan it is on
#                       lend <home> [own] -> a copy of the interactive login nothing renews,
#                                    where a turn with HOME=<home> reads it, and the epoch second
#                                    it lapses; `own` puts a named account's where a turn naming
#                                    that account reads it
#                       hooks        -> wire this harness's lifecycle hooks, idempotently
#                       models       -> one `id<TAB>label<TAB>efforts` line per model it runs:
#                                    Anthropic's models API; 1 where that fails
#                       $AGENTKIT_ACCOUNT names one of the provider's `accounts`: every verb then
#                       uses that subscription's own login, and no other
set -uo pipefail
# bash's `command -v` and `type -P` fall back to a non-executable file on PATH when none can run
program() { [ -x "$(type -P "$1")" ]; }
program claude || PATH="$HOME/.local/bin${PATH:+:$PATH}"   # its installer puts it here: the fallback when PATH has no answer
# No CLAUDE.md or .claude/rules, the user's or the repository's, and no auto-memory MEMORY.md
# reach a worker's turn or a seat (2.1.280's own switches): their rules are the ones ak hands
# them, a seat's its rulebook with the project's AGENTS.md in it (`config.seat_rulebook`),
# whatever harness runs them.  `run` sets these and `interactive` prints them.
OWN_RULES_OFF="CLAUDE_CODE_DISABLE_CLAUDE_MDS=1 CLAUDE_CODE_DISABLE_AUTO_MEMORY=1"
# What every session ak starts runs with, whatever the login's settings say: bypass permissions
# with its warning answered (a home that never answered it stops a seat at `Yes, I accept`),
# Claude Code's own messages from other sessions refused (seats never message one another; a seat
# waits on a pull request or run through `ak wait`), and a message its safeguards flag switching
# the conversation to another model by itself instead of pausing the seat on a dialog until the
# owner answers.  `--settings` outranks the login's settings file, so an accepted auto-mode offer
# or a hand edit there cannot undo them, and no launch writes them into that file.  `run` and
# `renew` pass it and `interactive` prints it.
PINS='{"permissions":{"defaultMode":"bypassPermissions"},"skipDangerousModePermissionPrompt":true,"crossSessionInbound":"refuse","switchModelsOnFlag":true}'
TMPD="$HOME/.agentkit/tmp"
# `claude setup-token` mints a long-lived token; install.sh writes it here, 0600.  A worker given
# one never reads or refreshes the seat's own OAuth pair, so a refresh race between the seat and
# a dozen workers cannot log everybody out at one in the morning.
TOKEN="$HOME/.agentkit/secrets/claude_oauth_token"
# An account other than the usual login keeps its worker token beside that one, under its own
# name, and its interactive login in a config directory of its own, where `CLAUDE_CONFIG_DIR=
# ~/.claude-<name> claude` puts it.  Nothing of the usual login -- its files, its Keychain entry,
# a token exported for it -- ever answers for an account: that would spend the wrong
# subscription, or read its meters as this one's.  A seat on an account hands its directory
# to everything it starts, so a call that names no account drops one for the same reason.
case ${CLAUDE_CONFIG_DIR:-} in "$HOME"/.claude-*) unset CLAUDE_CONFIG_DIR ;; esac
unset CLAUDE_SECURESTORAGE_CONFIG_DIR
ACCOUNT=${AGENTKIT_ACCOUNT:-}
if [ -n "$ACCOUNT" ]; then
  TOKEN="$TOKEN.$ACCOUNT"
  export CLAUDE_CONFIG_DIR="$HOME/.claude-$ACCOUNT"
  unset CLAUDE_CODE_OAUTH_TOKEN
fi
# The login every verb reads is the one a turn reads: its config directory's, one the user set
# included.  Keychain services follow Claude Code: unset CLAUDE_CONFIG_DIR uses the plain name,
# any set value (even empty) appends sha256(NFC(raw))[:8].
CREDS="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/.credentials.json"
KEYCHAIN_SVC= KEYCHAIN_ACCT= STAGE_PY=
if [ "${CLAUDE_CONFIG_DIR+x}" != x ]; then
  KEYCHAIN_SVC="Claude Code-credentials"
elif program security; then
  KEYCHAIN_SVC=$(python3 -I -c 'import hashlib,os,sys,unicodedata; s=os.fsencode(sys.argv[1]).decode("utf-8"); print("Claude Code-credentials-"+hashlib.sha256(unicodedata.normalize("NFC",s).encode("utf-8")).hexdigest()[:8])' "$CLAUDE_CONFIG_DIR" 2>/dev/null) || KEYCHAIN_SVC=
fi
if ! program security || [ -z "$KEYCHAIN_SVC" ]; then
  security() { return 1; }
else
  _kc=$(python3 -I -c 'import os,pwd,sys; print(pwd.getpwuid(os.getuid()).pw_name); print(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(sys.argv[1]))),"tools","stage_login.py"))' "${BASH_SOURCE[0]}" 2>/dev/null) && {
    KEYCHAIN_ACCT=${_kc%%$'\n'*}; STAGE_PY=${_kc#*$'\n'}
  }
  [ -n "$KEYCHAIN_ACCT" ] || security() { return 1; }
fi
keychain_read() {
  program security && [ -n "$KEYCHAIN_SVC" ] && [ -n "$KEYCHAIN_ACCT" ] && [ -n "$STAGE_PY" ] || return 1
  python3 -I "$STAGE_PY" keychain-read "$KEYCHAIN_SVC" "$KEYCHAIN_ACCT" 2>/dev/null
}
# stage_login.py, the file itself even where a link runs this adapter: looked up when a verb first
# needs it, so `login again` signs in without it
find_stage_py() { [ -n "$STAGE_PY" ] || STAGE_PY=$(python3 -I -c 'import os,sys; print(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(sys.argv[1]))),"tools","stage_login.py"))' "${BASH_SOURCE[0]}"); }
cmd=${1:-}; shift 2>/dev/null || true

# Who this login is, as Claude Code keeps it beside the login: what `auth` ends with.  Silent
# where it says nobody.
who() {
  local email
  email=$(jq -r '.oauthAccount.emailAddress // empty' "${CLAUDE_CONFIG_DIR:-$HOME}/.claude.json" \
          2>/dev/null) && [ -n "$email" ] && printf '; logged in as %s' "$email"
}

# jq is the tool most likely to be missing, so build the error object with printf
err() { local m=${1//\\/}; m=${m//\"/\'}
        printf '{"provider":"anthropic","meters":[],"error":"unknown: %s"}\n' "$m"; exit 0; }

# The seat login lapses some eight hours after Claude Code last ran on it, and nothing but
# Claude Code renews it.  A login no seat is open on stays lapsed: `auth seat` sent no seat
# onto it and `usage` fell back to the worker token, which the usage page refuses, and a turn on
# that token never renews it.  So before `usage` reads it, and at every `auth` -- which a worker
# asks before each turn, outside the box that keeps $TMPD read-only, wherever the turn then runs
# and on whatever token -- a lapsed login that still holds a refresh token gets the smallest turn
# Claude Code runs on it -- its smallest model, one word, no tools, no conversation kept --
# one per login at a time: whoever waited finds it renewed and asks nothing.  A login that
# has not lapsed is never touched, and one the turn could not renew is read as it was.  Its last
# 270 seconds count as lapsed: Claude Code renews only near a login's end (4.5 minutes left did,
# 5.5 did not, 2.1.316, 2 Nov 2026), and before the end is when a machine's copy can still be
# replaced (`machine_turn._following`) rather than refused.
lapsed() {
  local blob exp
  blob=$(keychain_read) \
    || blob=$(cat "$CREDS" 2>/dev/null) || return 1
  exp=$(printf '%s' "$blob" | jq -r '.claudeAiOauth | select((.refreshToken // "") != "")
      | .expiresAt // empty' 2>/dev/null)
  case "$exp" in ''|*[!0-9]*) return 1 ;; esac
  [ "${#exp}" -gt 11 ] || exp="${exp}000"
  [ "$exp" -le "$(( ($(date +%s) + 270) * 1000 ))" ]
}
renew() {
  lapsed && mkdir -p -- "$TMPD" 2>/dev/null || return 0
  # flock(2) on fd 9 holds until this subshell closes it, after the turn; python3 because
  # macOS has no flock(1).  Silent throughout: `auth` answers in one line.
  ( python3 -c 'import fcntl, signal; signal.alarm(30); fcntl.flock(0, fcntl.LOCK_EX)' <&9 &&
      lapsed && cd -- "$TMPD" || exit 0
    # the seat login's own directory, never a token that would stand in for it; a worker's
    # role keeps the seat hooks quiet when the caller is a seat
    unset CLAUDE_CODE_OAUTH_TOKEN
    echo hi | AK_RUN_ROLE=worker claude -p --model haiku --tools "" --no-session-persistence \
      --settings "$PINS" 9>&-
  ) >/dev/null 2>&1 9>>"$TMPD/claude-login${ACCOUNT:+.$ACCOUNT}.lock"
}

# An account's login reads the usual one's conversations and settings through links: Claude Code
# keeps conversations under its config directory's projects/, so one begun on an account is
# resumed on the next, and a change made in any session on any login -- a seat's /config, a
# model asked to set one -- is every Claude session's, since every login reads one settings.json
# (Claude Code 2.1.292 saves through the link and keeps it).  A login whose settings already are
# the usual file, through whatever links, there yet or not, keeps them.  Otherwise its own file
# is replaced, and what only it held goes with it: carrying that over means rewriting the shared
# file, and a session saving it in that instant loses its save, as Claude Code takes no lock.
# The new link starts under a random name: every worker has the same $$, in its own PID namespace.
# Link $2 -> $1 atomically via symlink(2) so a directory or link appearing concurrently is never
# traversed, accepting an existing link to the same target.
share_link() {
  [ -e "$2" ] && return 0
  python3 -I -c 'import errno, os, sys
target, link = sys.argv[1], sys.argv[2]
try:
    os.symlink(target, link)
except FileExistsError:
    try:
        if os.path.islink(link) and (
            os.readlink(link) == target
            or (os.path.exists(target) and os.path.exists(link) and os.path.samefile(link, target))
        ):
            raise SystemExit(0)
    except OSError:
        pass
    print(f"share_link: {link}: {os.strerror(errno.EEXIST)}", file=sys.stderr)
    raise SystemExit(1)
except OSError as exc:
    print(f"share_link: {link}: {exc.strerror or exc}", file=sys.stderr)
    raise SystemExit(1)
' "$1" "$2"
}
share() {
  local usual="$HOME/.claude/settings.json" own="$CLAUDE_CONFIG_DIR/settings.json" tmp
  mkdir -p -- "$HOME/.claude/projects" "$CLAUDE_CONFIG_DIR" || exit 2
  share_link "$HOME/.claude/projects" "$CLAUDE_CONFIG_DIR/projects" || exit 2
  [ "$own" -ef "$usual" ] ||
    python3 -c 'import os, sys; sys.exit(os.path.realpath(sys.argv[1]) != os.path.realpath(sys.argv[2]))' \
      "$own" "$usual" ||
    { tmp=$(mktemp "$own.XXXXXX") && ln -sf -- "$usual" "$tmp" && mv -f -- "$tmp" "$own"; } || exit 2
}

# The login `usage` and `reset` ask on: the seat login's token while its own expiry is still in
# the future, else the worker token -- never both.  A second request per ask kept both tokens
# inside a 429 penalty nothing read, and a fallback answer replaced a good reading with an empty
# one.  The Keychain holds the usual login's pair, the credentials file every login's.  It goes
# in $hf, a 0600 file curl reads with `-H @`, so the token is in no argument list, beside the
# headers Claude Code sends: the usage endpoint tells a login's resets only to a client naming
# itself Claude Code.  $df takes an answer's headers.
login() {
  local tok seat_at seat_exp at= ver
  renew
  tok=$(keychain_read) \
    || tok=$(cat "$CREDS" 2>/dev/null) || tok=
  # pipe, not a here-string: a here-string would put the credentials in a temp file
  seat_at=$(printf '%s' "${tok:-{\}}" | jq -r '.claudeAiOauth.accessToken // empty' 2>/dev/null)
  seat_exp=$(printf '%s' "${tok:-{\}}" | jq -r '.claudeAiOauth.expiresAt // empty' 2>/dev/null)
  case "$seat_exp" in ''|*[!0-9]*) ;; *)
    # `expiresAt` is epoch milliseconds in every file seen; a ten-digit value is seconds
    [ "${#seat_exp}" -gt 11 ] || seat_exp="${seat_exp}000"
    [ "$seat_exp" -gt "$(( $(date +%s) * 1000 ))" ] && [ -n "$seat_at" ] && at=$seat_at ;;
  esac
  if [ -z "$at" ]; then
    # No live seat login: the worker's own token, which never reads or refreshes the pair
    # the seat is refreshing -- this probe runs beside a dozen turns.
    at=${CLAUDE_CODE_OAUTH_TOKEN:-}
    [ -n "$at" ] || at=$(cat "$TOKEN" 2>/dev/null) || at=
  fi
  [ -n "$at" ] || err "no Claude Code OAuth token ($TOKEN / macOS Keychain 'Claude Code-credentials' / $CREDS); run 'claude' once to log in"
  mkdir -p -- "$TMPD" && chmod 700 "$TMPD" 2>/dev/null   # BSD chmod has no -- option
  hf=$(mktemp "$TMPD/.hdr.XXXXXX") || err "cannot create header file in $TMPD"
  df=$(mktemp "$TMPD/.resp.XXXXXX") || err "cannot create header file in $TMPD"
  trap 'rm -f -- "$hf" "$df"' EXIT HUP INT TERM   # an interrupt must not leave the token on disk
  ver=$(claude --version 2>/dev/null)
  chmod 600 "$hf"
  printf 'Authorization: Bearer %s\nanthropic-beta: oauth-2025-04-20\nanthropic-version: 2023-06-01\nUser-Agent: claude-cli/%s (external, cli)\n' \
    "$at" "${ver%% *}" >"$hf"
}
# One request on that login, answered `<body>\n<HTTP code>`.
ask() { curl -s -m 10 -w $'\n%{http_code}' -H @"$hf" "$@" 2>/dev/null; }
# The usage endpoint's answer, with the resets Claude Code asks it for: $body, $code, and its
# headers in $df.
status() {
  body=$(ask -D "$df" 'https://api.anthropic.com/api/oauth/usage?cedar_ember=1')
  code=${body##*$'\n'}; body=${body%$'\n'*}
}
# The organization this login belongs to, as Claude Code keeps it beside the login: read as
# `usage` and `reset` have always read it, or with `uuid` as Claude Code reads the file, one JSON
# document, and only a UUID there, lowered, for a comparison where its case means nothing.
organization() {
  local org file="${CLAUDE_CONFIG_DIR:-$HOME}/.claude.json"
  if [ "${1:-}" = uuid ]; then
    org=$(jq -rs 'select(length == 1) | .[0].oauthAccount.organizationUuid | strings
            | ascii_downcase | select(test("^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"))' \
          "$file" 2>/dev/null)
  else
    org=$(jq -r '.oauthAccount.organizationUuid // empty' "$file" 2>/dev/null)
  fi || return 1
  case "$org" in ''|*[!0-9a-f-]*) return 1 ;; esac
  printf '%s' "$org"
}
# Anthropic's models API asked with token $1 for the page after model id $2 (none: the first),
# curl given the rest: the catalog's listing, and a turn's check of whose its token is.  The
# token goes down stdin, in no argument list and no file; `-q` reads no .curlrc, which could
# retry the request or trace the token into a file, and `-g` asks $ANTHROPIC_BASE_URL as
# written, where a `[1-2]` would be several requests.  That variable is claude's own, and where
# the tests' fake API lives.
models_api() {
  local at=$1 after=$2; shift 2
  printf 'Authorization: Bearer %s\n' "$at" | curl -q -g -s -H @- \
      -H 'anthropic-beta: oauth-2025-04-20' -H 'anthropic-version: 2023-06-01' "$@" \
      "${ANTHROPIC_BASE_URL:-https://api.anthropic.com}/v1/models?limit=1000${after:+&after_id=$after}"
}
# How the usage endpoint's answer reads, for `usage` and `reset` alike.  A limit that is one
# model's or one surface's own cap names it in `scope`; its meter keeps that name.  The resets
# are its `cedar_ember` block's, sorted as Claude Code 2.1.322 sorts them: an eligible login's
# unpaused grants with resets left, each of the kind of what it refills.  One that gives its use
# back to the week refills the scoped weekly cap, whatever its `type`, and is named as that
# meter is (`Fable`); any other is its `type`, or with none what it clears says.  `reset_kinds`
# is Claude Code's list, in its order, a kind `usable` where one of its grants can be spent now.
# A block of a shape never seen holds no resets, and costs the meters nothing.
READ='def scope: [.scope | objects | (.model, .surface) | objects | .display_name | strings
                  | select(. != "")] | first;
  def fable: [.limits[]? | select(.group == "weekly") | scope | strings] | first // "scoped";
  def grants: fable as $fable
    | [.cedar_ember | objects | select(.eligible == true) | .grants[]? | objects
       | select(.paused != true and (.resets_left | numbers) > 0) | (.clears // []) as $c
       | .kind = if .gives_back_weekly == true then $fable
                 else {session: "5-hour", weekly: "weekly", full: "full"}[(.type | strings) //
                   if $c == ["five_hour"] then "session" elif any($c[]; . == "five_hour")
                   then "full" else "weekly" end] end];
  def held: [grants[].resets_left] | add // 0;
  def reading: {provider:"anthropic", error:null, meters:[ .limits[]
      | select(.resets_at != null and .percent != null)
      | {name:.kind, used:.percent,
         resets_at:(.resets_at|sub("\\.[0-9]+";"")|sub("\\+00:00$";"Z")|fromdateiso8601),
         window_secs:(if .group=="session" then 18000 else 604800 end)}
        + ((scope | strings | {scope:.}) // {}) ]}
    + ((grants as $g | {resets: held, reset_kinds: [("5-hour", "weekly", fable, "full") as $k
         | [$g[] | select(.kind == $k)] | select(length > 0)
         | {kind: $k, left: (map(.resets_left) | add), usable: any(.[]; .usable_now == true)}]})?
       // {resets: 0, reset_kinds: []});'

case "$cmd" in
run)
  [ $# -ge 5 ] || { echo "claude.sh run needs <model> <effort> <workspace> <prompt-file> <out-dir> [session-id]" >&2; exit 2; }
  model=$1 effort=$2 ws=$3 pf=$4 out=$5 sid=${6:-}
  mkdir -p -- "$out" || exit 2
  cd -- "$ws" || { echo "claude.sh: no such workspace: $ws" >&2; exit 2; }
  [ -z "$ACCOUNT" ] || share
  # The long-lived worker token, where there is one: a headless turn authenticates with it and
  # never reads or refreshes the seat's ~/.claude/.credentials.json.  No file, and the turn
  # falls back to whatever the seat's own login leaves there, exactly as it always did.
  tok=$(cat "$TOKEN" 2>/dev/null) && [ -n "$tok" ] && export CLAUDE_CODE_OAUTH_TOKEN="$tok"
  # A token can be another account's: a login whose sign-in moved to another account kept the
  # old one's token, and spent that account on every turn.  Where the sign-in names its
  # organization, the token stays only when the API's final answer, asked with it, is a 200
  # naming that organization and no other; anything else, a curl too old to name its headers
  # too, and the turn runs on its sign-in.  Asked afresh each turn, as the request spends no
  # usage and a kept answer outlives a move.
  if [ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ] && org=$(organization uuid); then
    said=$(models_api "$CLAUDE_CODE_OAUTH_TOKEN" "" -m 10 -o /dev/null \
               -w '{"code":"%{http_code}","headers":%{header_json}}') &&
      jq -e --arg org "$org" '.code == "200" and
          ([.headers["anthropic-organization-id"][]? | ascii_downcase] | unique) == [$org]' \
          <<<"$said" >/dev/null 2>&1 || unset CLAUDE_CODE_OAUTH_TOKEN
  fi
  if [ -n "$sid" ]; then set -- -p --resume "$sid"; else set -- -p; fi
  # a turn nobody keeps, run only to read its login's windows (agentkit/usage_turn.py)
  [ -z "${AGENTKIT_UNKEPT:-}" ] || set -- "$@" --tools "" --no-session-persistence
  # The prompt goes down stdin.  --strict-mcp-config: none of its owner's connected tools is a turn's.
  # shellcheck disable=SC2086 # OWN_RULES_OFF is one NAME=value per word
  env $OWN_RULES_OFF claude "$@" --model "$model" --effort "$effort" --dangerously-skip-permissions \
      --strict-mcp-config --settings "$PINS" --output-format stream-json --verbose <"$pf" >"$out/events.jsonl" 2>"$out/stderr.log"
  rc=$?
  jq -sr '[.[] | select(.type == "result")] | last | .result // ""' \
      "$out/events.jsonl" >"$out/final.md" 2>/dev/null || : >"$out/final.md"
  jq -sr '[.[] | select(.session_id != null)] | last | .session_id // ""' \
      "$out/events.jsonl" >"$out/session_id" 2>/dev/null || : >"$out/session_id"
  # A failed turn's result is all Claude Code 2.1.316 says of a revoked login, with stderr empty,
  # and the worker reads a dead login's words from stderr.log.
  [ "$rc" -eq 0 ] || jq -sr '[.[] | select(.type == "result")] | last
      | select(.is_error == true) | .result // empty' "$out/events.jsonl" >>"$out/stderr.log" 2>/dev/null
  exit $rc ;;
interactive)
  [ $# -ge 2 ] || { echo "claude.sh interactive needs <model> <effort> [session-id [new]]" >&2; exit 2; }
  # The printed command runs later, outside this adapter's environment. Carry the login
  # into it, sharing the same transcripts and settings as worker turns on these accounts do.
  [ -z "$ACCOUNT" ] || share
  # idle-compact.py wraps the TUI, as every seat's, so the seat is looked at again when its
  # screen comes to rest, starts moving or claude exits; %q so a checkout path with a space
  # still parses as one word
  REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
  # Claude's settings are read before the pane is respawned for them.  A launch has read them
  # in its own process (the plugin's `checked`) and says so; run on its own, this reads them.
  [ -n "${AGENTKIT_CLAUDE_CHECKED:-}" ] ||
    python3 "$REPO/agentkit/harness/claude.py" --check || exit 2
  # Claude's shell runs the owner's command verbatim, including a trailing comment or heredoc.
  status=
  for file in "$PWD/.claude/settings.local.json" "$PWD/.claude/settings.json" \
              "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/settings.json"; do
    status=$(jq -c '.statusLine | objects | select(.command | strings | length > 0)' \
                "$file" 2>/dev/null) && [ -n "$status" ] && break
  done
  # the hook reads each render's limits where Claude Code 2.1.322 puts them
  script="$(printf '%q' "$REPO/hooks/claude-status.sh") rate_limits"
  PINS=$(jq -cn --argjson pins "$PINS" --argjson status "${status:-null}" --arg script "$script" '
    $pins + {statusLine: (if $status then $status | .command = ($script + " | { " + .command + "\n}")
                         else {type: "command", command: ($script + " >/dev/null")} end)}') || exit 2
  # the conversation this seat owns: --resume <id> opens the one it was given where it stopped,
  # and --session-id <uuid> opens a new one under an id the launcher made before the seat did,
  # which is what lets `ak orch` write down whose conversation it is before it exists
  resume=""
  if [ -n "${3:-}" ]; then
    if [ "${4:-}" = new ]; then resume=$(printf -- '--session-id %q ' "$3")
    else resume=$(printf -- '--resume %q ' "$3"); fi
  fi
  # The orchestrator rulebook this launch is handed: rulebook.py writes it for this seat under
  # ~/.agentkit/state and `--append-system-prompt-file` names it, so agentkit's rules reach the
  # sessions agentkit opens and no other, and nothing of ours is written into the user's own
  # ~/.claude.  The flag is claude 2.1.263's own (named under `--bare` in `claude --help`).
  # No rulebook, no command line: a seat opened without the rules it was asked for is worse
  # than one that does not open, and `ak orch` prints what was said here.
  rb=${AGENTKIT_RULEBOOK:-$(python3 "$REPO/tools/rulebook.py" "${AGENTKIT_SESSION:-}")} || {
    echo "claude.sh interactive: no rulebook for this seat" >&2; exit 2; }
  rules=$(printf -- '--append-system-prompt-file %q ' "$rb")
  # CLAUDE_CODE_DISABLE_AGENT_VIEW keeps the conversation in this seat: with Claude's
  # background daemon on, `/background` moved a seat's conversation into a daemon process that
  # carried whichever seat had started the daemon, so its hooks and `ak` commands spoke for
  # that other seat and its resume reopened the conversation from before the move.
  printf 'env -u CLAUDE_CODE_OAUTH_TOKEN -u CLAUDE_CONFIG_DIR -u CLAUDE_SECURESTORAGE_CONFIG_DIR CLAUDE_CODE_DISABLE_AGENT_VIEW=1 CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY=1 %s ' \
      "$OWN_RULES_OFF"
  # Seat preparation runs in the seat's actual cwd before the TUI, on either login: the first-run
  # questions answered, trust in this directory among them.
  printf 'python3 %q -- ' "$REPO/agentkit/harness/claude.py"
  # The seat's first message, when its launch carries one, goes in as claude's `[prompt]`:
  # sent once the conversation has loaded, never typed into a TUI still loading it.
  # After `--`, so a message starting with `-` is no option; in single quotes, not %q:
  # shlex.split, which `ak orch` parses this line with, reads no $'...'.
  first=""; [ -z "${AGENTKIT_FIRST_PROMPT:-}" ] ||
    { sq="'"; first=" -- '${AGENTKIT_FIRST_PROMPT//$sq/$sq\\$sq$sq}'"; }
  # The session named after the seat, so its composer and /resume carry the name; with Remote
  # Control on, as the owner follows their seats from the Claude app, by that name there too.
  named=--remote-control; [ "${AGENTKIT_REMOTE_CONTROL:-}" != off ] || named=--name
  printf 'python3 %q -- claude %s%s--model %q --effort %q --dangerously-skip-permissions --settings %q %s %q%s\n' \
      "$REPO/tools/idle-compact.py" "$resume" "$rules" "$1" "$2" "$PINS" "$named" \
      "${AGENTKIT_SESSION:-}" "$first" ;;
usage)
  command -v jq >/dev/null && command -v curl >/dev/null || err "jq and curl are required"
  login; status
  # The endpoint's own not-before, when it named one: delay seconds, or the HTTP date to
  # wait for, answered in seconds from now.  Either arrives with any amount of header
  # whitespace around it, and leading zeros are decimal, never octal.  Anything else waits
  # out the harness's own fifteen minutes instead.
  raw=$(sed -n 's/^[Rr][Ee][Tt][Rr][Yy]-[Aa][Ff][Tt][Ee][Rr]:[[:space:]]*//p' "$df" 2>/dev/null | tail -n 1 | tr -d '\r' | sed 's/[[:space:]]*$//')
  retry=
  case "$raw" in
    ''|*[!0-9]*)
      exp=$(date -d "$raw" +%s 2>/dev/null || date -j -f '%a, %d %b %Y %T %Z' "$raw" +%s 2>/dev/null) || exp=
      case "$exp" in ''|*[!0-9]*) ;; *)
        retry=$(( exp - $(date +%s) ))
        [ "$retry" -gt 0 ] 2>/dev/null || retry= ;;
      esac ;;
    *) retry=$((10#$raw)) ;;
  esac
  # Extra usage answers turns once the windows are spent, out of the prepaid balance, so
  # that balance is asked for -- only while extra usage is on, by the organization this login
  # belongs to.  No balance read, none is counted.
  prepaid=null
  if [ "$code" = 200 ] && org=$(organization) \
     && jq -e '.extra_usage.is_enabled == true' >/dev/null 2>&1 <<<"$body"; then
    prepaid=$(curl -sf -m 5 "https://api.anthropic.com/api/oauth/organizations/$org/prepaid/credits" \
        -H @"$hf" -H "x-organization-uuid: $org" 2>/dev/null) || prepaid=null
    jq -e 'type == "object"' >/dev/null 2>&1 <<<"$prepaid" || prepaid=null
  fi
  rm -f -- "$hf" "$df"
  if [ "$code" != 200 ]; then
    msg="HTTP ${code:-000} from api.anthropic.com/api/oauth/usage"
    # Only a refused login is the token's fault; a 429 or a 5xx says nothing about it.
    case "$code" in 401|403) msg="$msg; token may be expired, run 'claude' once to refresh" ;; esac
    case "$retry" in ''|0|*[!0-9]*) err "$msg" ;; esac
    m=${msg//\\/}; m=${m//\"/\'}
    printf '{"provider":"anthropic","meters":[],"error":"unknown: %s","retry_after":%d}\n' "$m" "$retry"
    exit 0
  fi
  # What extra usage has left is credits, counted as Claude Code counts it: the smaller of
  # what its monthly limit has left and the prepaid balance, the limit unbounded when none is
  # set and the balance while auto-reload tops it up -- both unbounded is `unlimited`.  The
  # amounts are minor units of its `currency`, `decimal_places` of them to the unit.  The
  # one-time credit (`cinder_cove`) adds nothing, as it adds nothing there.  `-e`: an answer cut
  # off before its body reads as nothing, which is no reading.
  jq -ce --argjson prepaid "$prepaid" "$READ"' reading
    + ([.extra_usage | objects | select(.is_enabled == true) | . as $x
        | $prepaid | objects | . as $p
        | ($x.decimal_places // $p.balance.money.exponent) as $e
        | (if $x.monthly_limit == null then infinite else ($x.monthly_limit - $x.used_credits)? end)
          as $cap
        | (if $p.auto_reload_settings.enabled == true then infinite else $p.amount end) as $bal
        | select([$e, $cap, $bal] | all(type == "number"))
        | ([$cap, $bal] | min) as $left
        | {credits:(if $left | isinfinite then "unlimited"
                    else ([$left, 0] | max) / pow(10; $e) end),
           currency:($x.currency // $p.currency // "USD" | ascii_upcase)}]
       | first // {})' <<<"$body" \
    2>/dev/null || err "unparsable response from api.anthropic.com" ;;
reset)
  # Spend one usage-limit reset of the kind named, as Claude Code 2.1.322 spends one: the first
  # grant of that kind the status lists that can be spent now, claimed once, under a fresh
  # request id, for the login's own organization.  Only `reset` spent one; any other result is
  # the endpoint's word for why not, and with no such grant nothing is asked.  No kind named
  # is no such grant, known before the status is even read.
  [ -n "${1:-}" ] || { echo '{"code":"unavailable"}'; exit 0; }
  command -v jq >/dev/null && command -v curl >/dev/null || err "jq and curl are required"
  login; status
  [ "$code" = 200 ] || err "HTTP ${code:-000} from api.anthropic.com/api/oauth/usage"
  grant=$(jq -r --arg kind "$1" "$READ"' first(grants[] | select(.kind == $kind
      and .usable_now == true)) | .id | strings' <<<"$body" 2>/dev/null)
  [ -n "$grant" ] || { echo '{"code":"unavailable"}'; exit 0; }
  left=$(jq "$READ"' held - 1' <<<"$body" 2>/dev/null)
  org=$(organization) || err "no organization in ${CLAUDE_CONFIG_DIR:-$HOME}/.claude.json to spend a reset for"
  req=$(jq -nc --arg grant "$grant" --arg id "$(python3 -c 'import uuid; print(uuid.uuid4())')" \
        '{program: "cedar_ember", grant_id: $grant, request_id: $id}') || err "cannot build the reset request"
  said=$(ask -X POST -H 'Content-Type: application/json' -d "$req" \
         "https://api.anthropic.com/api/organizations/$org/reset_rate_limits")
  code=${said##*$'\n'}; said=${said%$'\n'*}
  result=$(jq -r '.result | strings' <<<"$said" 2>/dev/null)
  [ -n "$result" ] || err "HTTP ${code:-000} from api.anthropic.com/api/organizations/$org/reset_rate_limits"
  [ "$result" = reset ] || { jq -c '{code: .result, reason}' <<<"$said"; exit 0; }
  # from here on a reset has gone, so every answer says so, whatever the read after it does
  status
  { [ "$code" = 200 ] && jq -ce "$READ"' reading | {code: "reset", available: .resets, reset_kinds,
      meters}' <<<"$body" 2>/dev/null; } || printf '{"code":"reset","available":%s}\n' "${left:-null}" ;;
install)
  if program claude; then echo "claude: already installed ($(claude --version 2>/dev/null | head -1))"; exit 0; fi
  command -v curl >/dev/null || { echo "claude.sh install: curl is required" >&2; exit 2; }
  curl -fsSL https://claude.ai/install.sh | bash ;;
login)
  program claude || { echo "claude.sh login: claude is not installed" >&2; exit 2; }
  guard=${AGENTKIT_FORBID_EMAILS:+1}
  # a guarded login stages beside the live Keychain item, so it must be able to name that item
  if [ -n "$guard" ] && program security && ! { [ -n "$KEYCHAIN_SVC" ] && [ -n "$KEYCHAIN_ACCT" ] && [ -n "$STAGE_PY" ]; }; then
    echo "claude: guarded login cannot name this login's Keychain item" >&2; exit 1
  fi
  cfg_json="${CLAUDE_CONFIG_DIR:-$HOME}/.claude.json"
  # the token lives in the macOS Keychain or in ~/.claude/.credentials.json; either means logged in
  if [ "${1:-}" != again ] && find_stage_py && { keychain_read | python3 -I "$STAGE_PY" has-json-stdin claudeAiOauth.accessToken ||
     python3 -I "$STAGE_PY" has-json "$CREDS" claudeAiOauth.accessToken; }; then
    [ -z "$guard" ] || python3 -I "$STAGE_PY" check-json claude "$cfg_json" oauthAccount.emailAddress || exit 1
    echo "claude: already logged in"; exit 0
  fi
  [ -t 0 ] || { echo "claude: not logged in; run \`claude auth login\` in a terminal" >&2; exit 1; }
  [ -n "$guard" ] || { claude auth login; exit; }
  find_stage_py || exit 1
  if ! program security; then
    td=${TMPDIR:-/tmp}
    stage=$(mktemp -d "${td%/}/claude-login.XXXXXX") || exit 1
    trap 'rm -rf -- "$stage"' EXIT
    chmod 700 "$stage" || exit 1
    env -u CLAUDE_SECURESTORAGE_CONFIG_DIR CLAUDE_CONFIG_DIR="$stage" claude auth login || exit $?
    python3 -I "$STAGE_PY" check-json claude "$stage/.claude.json" oauthAccount.emailAddress || exit 1
    python3 -I "$STAGE_PY" commit-pair "$stage/.credentials.json" "$CREDS" claudeAiOauth.accessToken \
      "$stage/.claude.json" "$cfg_json" oauthAccount
    exit $?
  fi
  # Claude Code keeps CLAUDE_CONFIG_DIR=<dir>'s login in a Keychain item named for <dir>: claude signs in to a stage dir whose
  # item kc-exec-locked holds locked, a checked one goes over the live one, and a stop reaches all claude starts, never ak's peers.
  lead='import contextlib as c, os, signal as s, sys; s.signal(s.SIGTTOU, s.SIG_IGN); os.setpgid(0, 0)
with c.suppress(OSError): os.tcgetpgrp(0) == os.getpgid(os.getppid()) and os.tcsetpgrp(0, os.getpid())
for n in (s.SIGTTOU, s.SIGINT, s.SIGQUIT): s.signal(n, s.SIG_DFL)
os.execvp(sys.argv[1], sys.argv[1:])'
  # The commit runs in a session of its own, which no hangup or ^C reaches and no stop of this group kills.
  # SIGTERM cancels one not yet begun; one begun completes, as commit-keychain blocks signals for it.
  finish='import contextlib as c, os, shutil, signal as s, subprocess as sp, sys
with c.suppress(PermissionError): os.setsid()
s.signal(s.SIGHUP, s.SIG_IGN); s.signal(s.SIGINT, s.SIG_IGN)
py, stage, svc, acct = sys.argv[1:5]; child, cancelled, rc = None, False, 143
def stop(*_): global cancelled; cancelled = True; child and child.terminate()
s.signal(s.SIGTERM, stop)
try:
    if not cancelled:
        child = sp.Popen(["python3", "-I", py, "commit-keychain", svc, *sys.argv[5:]]); cancelled and child.terminate()
        rc = child.wait(); rc = 128 - rc if rc < 0 else rc
finally:
    s.signal(s.SIGTERM, s.SIG_IGN)
    if sp.call(["python3", "-I", py, "kc-delete", svc, acct]) == 0: shutil.rmtree(stage, ignore_errors=True)
    else: print(f"claude: the staged login stays in {stage}", file=sys.stderr)
sys.exit(rc)'
  exec python3 -I "$STAGE_PY" kc-exec-locked "Claude Code-credentials-" "$KEYCHAIN_SVC" -- bash -c '
set +em   # SHELLOPTS or BASH_ENV may turn on errexit, handled here, or job control, which would move the terminal
stage_py=$1 kc_acct=$2 live_svc=$3 creds=$4 cfg=$5 lead=$6 finish=$7 lock_fd=${AGENTKIT_STAGE_LOCK_FD:-}
stage=${AGENTKIT_STAGE_DIR:-} stage_svc=${AGENTKIT_STAGE_SVC:-} sig_rc=0 handed_off=0 claude_pid= commit_pid=
case $lock_fd in ""|*[!0-9]*) exit 1 ;; esac; [ -n "$stage" ] && [ -n "$stage_svc" ] || exit 1
wipe() {   # the dir names the item, so it goes only once the Keychain itself answers the item is gone
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16; do
    security delete-generic-password -s "$stage_svc" -a "$kc_acct" </dev/null >/dev/null 2>&1 || break; done
  security find-generic-password -s "$stage_svc" -a "$kc_acct" </dev/null >/dev/null 2>&1; [ $? -eq 44 ] && rm -rf -- "$stage"; }
clean_stage() {   # in a session of its own, so a stop that kills this group leaves it to end once the Keychain answers
  ( trap - HUP INT TERM; export stage stage_svc kc_acct
    exec python3 -I -c "import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])" bash -c "set +em; $(declare -f wipe); wipe" ) ||
  { [ $? -ge 126 ] && wipe; }; }
take_tty() {   # the terminal back from the group claude led, so a ^C from here on reaches this shell
  python3 -I -c "import contextlib as c, os, signal as s, sys; s.signal(s.SIGTTOU, s.SIG_IGN)
with c.suppress(OSError): os.tcgetpgrp(0) == int(sys.argv[1]) and os.tcsetpgrp(0, os.getpgrp())" "$1"; }
ended() { for _ in 1 2 3 4 5 6; do kill -0 -"$claude_pid" 2>/dev/null || return 0; sleep 0.05; done; return 1; }
on_sig() { [ "$sig_rc" -ne 0 ] || sig_rc=$1; for p in $claude_pid $commit_pid; do kill -TERM -"$p" "$p" 2>/dev/null; done; }
catch() { trap "on_sig 129" HUP; trap "on_sig 130" INT; trap "on_sig 143" TERM; }
stop_if_signalled() { [ "$sig_rc" -eq 0 ] || exit "$sig_rc"; }
cleanup() {
  rc=$?; trap "" HUP INT TERM
  if [ "$handed_off" -eq 0 ]; then
    [ "$sig_rc" -eq 0 ] || rc=$sig_rc
    # cleaned at once if claude outlasts its grace, as a stop SIGKILLs a second on, then once a write in flight is done
    if [ -n "$claude_pid" ]; then
      kill -TERM -"$claude_pid" "$claude_pid" 2>/dev/null; ended || clean_stage; wait "$claude_pid" 2>/dev/null
      while kill -0 -"$claude_pid" 2>/dev/null; do sleep 0.05; done; take_tty "$claude_pid"
    fi
    clean_stage || [ "$rc" -ne 0 ] || rc=1
  elif ! kill -0 "$commit_pid" 2>/dev/null && [ -d "$stage" ]; then   # the finisher ended before its cleanup
    python3 -I "$stage_py" kc-delete "$stage_svc" "$kc_acct"
    case $? in 0) rm -rf -- "$stage" ;; 126|127) clean_stage ;; esac
  fi
  exit "$rc"
}
trap cleanup EXIT; catch
( eval "exec ${lock_fd}>&-" || exit 1
  exec env -u CLAUDE_SECURESTORAGE_CONFIG_DIR CLAUDE_CONFIG_DIR="$stage" python3 -I -c "$lead" claude auth login ) <&0 &
claude_pid=$!; stop_if_signalled
wait "$claude_pid"; rc=$?; stop_if_signalled; take_tty "$claude_pid"
[ "$rc" -eq 0 ] || exit "$rc"; claude_pid=
python3 -I "$stage_py" check-json claude "$stage/.claude.json" oauthAccount.emailAddress || exit 1; stop_if_signalled
python3 -I "$stage_py" keychain-read "$stage_svc" "$kc_acct" | python3 -I "$stage_py" has-json-stdin claudeAiOauth.accessToken || exit 1
stop_if_signalled
# commit-keychain and kc-delete take the stage lock themselves; a stop as it is let go leaves the login to commit
trap "" HUP INT TERM; handed_off=1; eval "exec ${lock_fd}>&-"; catch; stop_if_signalled
python3 -I -c "$finish" "$stage_py" "$stage" "$stage_svc" "$kc_acct" "$live_svc" "$kc_acct" "${creds%/*}" \
  claudeAiOauth.accessToken "$stage/.claude.json" "$cfg" oauthAccount --clear-file "$creds" &
commit_pid=$!; [ "$sig_rc" -eq 0 ] || on_sig "$sig_rc"
while wait "$commit_pid"; rc=$?; [ "$rc" -gt 128 ] && kill -0 "$commit_pid" 2>/dev/null; do :; done
[ "$rc" -le 128 ] || { wait "$commit_pid"; rc=$?; }
exit "$rc"' claude-login "$STAGE_PY" "$KEYCHAIN_ACCT" "$KEYCHAIN_SVC" "$CREDS" "$cfg_json" "$lead" "$finish" ;;
logout)
  rm -f -- "$TOKEN" || exit 1
  # Nothing to sign out is no file and no Keychain item, which only the Keychain's own not-found
  # (44) says: one that will not answer (36, interaction not allowed) may still hold the login.
  if [ ! -e "$CREDS" ]; then
    program security || exit 0
    security find-generic-password -s "$KEYCHAIN_SVC" -a "$KEYCHAIN_ACCT" </dev/null >/dev/null 2>&1 || [ $? -ne 44 ] || exit 0
  fi
  unset CLAUDE_CODE_OAUTH_TOKEN   # the sign-out is the login's own, never a token's
  claude auth logout ;;
forget)
  [ -n "$ACCOUNT" ] || { echo "claude.sh forget: the usual login is never forgotten" >&2; exit 2; }
  rm -rf -- "$CLAUDE_CONFIG_DIR" "$TOKEN" || exit $?
  if program security; then
    [ -n "$KEYCHAIN_SVC" ] && [ -n "$KEYCHAIN_ACCT" ] || exit 1
    for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16; do
      err=$(security delete-generic-password -s "$KEYCHAIN_SVC" -a "$KEYCHAIN_ACCT" </dev/null 2>&1 >/dev/null); rc=$?
      [ "$rc" -eq 0 ] && continue
      [ "$rc" -eq 44 ] && break
      case "$err" in *[Cc]"ould not be found"*) break ;; *) exit 1 ;; esac
    done
    err=$(security find-generic-password -s "$KEYCHAIN_SVC" -a "$KEYCHAIN_ACCT" </dev/null 2>&1 >/dev/null); rc=$?
    [ "$rc" -eq 44 ] || { case "$err" in *[Cc]"ould not be found"*) ;; *) exit 1 ;; esac; }
  fi ;;
login-end)
  # Claude Code renews the hour-long access token itself, but the refresh token it renews it
  # with dies on the day `refreshTokenExpiresAt` names (epoch milliseconds), some thirty days
  # after the login was made, and no renewal moves that day: past it only a new login serves.
  # Read, never renewed: the answer is the login as it stands.  The plan has the multiple its
  # rate-limit tier ends in: `max 20x`, `pro`.  The credentials keep the one signed in on, so an
  # upgrade shows first in the profile beside them, which Claude Code asks for again once a day.
  # A cancelled Max went on naming its tier there, billed `none` (20 Dec 2026): that is `free`.
  command -v jq >/dev/null || { echo "claude.sh login-end: jq is required" >&2; exit 2; }
  blob=$(keychain_read) \
    || blob=$(cat "$CREDS" 2>/dev/null) || blob=
  [ -n "$blob" ] || blob='{}'
  email=$(who); email=${email#; logged in as }
  profile=$(jq -c '.oauthAccount | objects' "${CLAUDE_CONFIG_DIR:-$HOME}/.claude.json" 2>/dev/null)
  [ -n "$profile" ] || profile='{}'
  printf '%s' "$blob" | jq -c --arg email "$email" --argjson profile "$profile" '
      def named($type; $tier): $type | strings | select(. != "")
        | [ltrimstr("claude_"), ($tier | strings | capture("_(?<x>[0-9]+x)$").x)] | join(" ");
      .claudeAiOauth as $login | $login.refreshTokenExpiresAt as $end
      | ($profile | select(.organizationUuid == ($login.organizationUuid // .organizationUuid))
         // {}) as $now
      | {email: (if $email == "" then null else $email end),
         ends: (if ($end | type) != "number" then null
                elif $end > 99999999999 then ($end / 1000 | floor) else $end end),
         plan: (if $now.billingType == "none" and $now.planDisplayName == null then "free"
                else named($now.organizationType; $now.organizationRateLimitTier)
                     // named($login.subscriptionType; $login.rateLimitTier) // null end)}' 2>/dev/null \
    || jq -nc --arg email "$email" '{email: (if $email == "" then null else $email end), ends: null,
                                     plan: null}' ;;
lend)
  # Renewing retires the login renewed (28 Oct: a check's renewal left every seat a dead one),
  # so the copy holds the access token alone, which runs a turn until `expiresAt` -- one that
  # says it lapses in a minute still does -- and not the MCP servers' logins, which renew too.
  # Read, never renewed: a lapsed login is none to lend.  So, for a turn on a machine, is one in the
  # Keychain ending within `AK_UNFOLLOWED_LASTS`: a renewal there changes no file to carry over.
  [ $# -ge 1 ] || { echo "claude.sh lend needs <home>" >&2; exit 2; }
  command -v jq >/dev/null || { echo "claude.sh lend: jq is required" >&2; exit 2; }
  ahead=0
  blob=$(keychain_read) && ahead=${AK_UNFOLLOWED_LASTS:-0} \
    || blob=$(cat "$CREDS" 2>/dev/null) || blob=
  lent=$(printf '%s' "$blob" | jq -c --argjson now "$(( $(date +%s) + ahead ))" '.claudeAiOauth
      | (.expiresAt | numbers | if . > 99999999999 then . / 1000 | floor else . end) as $ends
      | select((.accessToken | strings | test("[^[:space:]]")) and $ends > $now)
      | {ends: $ends, login: {claudeAiOauth: del(.refreshToken)}}' 2>/dev/null) &&
    [ -n "$lent" ] || {
    echo "claude: no unexpired access token in $CREDS to lend; run /login" >&2; exit 1; }
  [ "${2:-}" = own ] && [ -n "$ACCOUNT" ] && at=${CREDS#"$HOME/"} || at=.claude/.credentials.json
  printf '%s' "$lent" | python3 "$(dirname -- "${BASH_SOURCE[0]}")/../tools/lend.py" "$1" "$at" ;;
auth)
  # Can a turn authenticate right now?  Exit 0 and name the token, or exit 1 with one line
  # saying why not.  The loop asks before every turn and again after a turn that produced
  # nothing, and parks the run on a `no` rather than waiting out twenty minutes of silence and
  # spending three retries on a wall.  Anything but 0 or 1 is no answer at all, and the caller
  # carries on as it did before this verb existed.
  #
  # `auth seat` asks the other question: whether the seat's own interactive login is good.
  # There are two logins here once a worker token exists, and they expire apart -- a box whose
  # workers are fine can still have a seat showing `Please run /login`, and answering that
  # seat with the worker's token would hide exactly the thing this is here to catch.
  renew
  [ "${1:-}" = seat ] || {
    [ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ] && { echo "claude: CLAUDE_CODE_OAUTH_TOKEN is set"; exit 0; }
    tok=$(cat "$TOKEN" 2>/dev/null) && case "$tok" in *[![:space:]]*)
      # A `claude setup-token` token lives exactly one year from the day its file was
      # written -- the installer's write or a hand's -- so the file's own date is the token's.
      mtime=$(stat -c %Y "$TOKEN" 2>/dev/null || stat -f %m "$TOKEN" 2>/dev/null || echo "")
      case "$mtime" in ''|*[!0-9]*)
        echo "claude: long-lived worker token in $TOKEN$(who)"; exit 0 ;;
      esac
      now=$(date +%s); exp=$((mtime + 365 * 24 * 3600))
      if [ "$now" -ge "$exp" ]; then
        echo "claude: worker token expired; run \`claude setup-token\` and replace $TOKEN" >&2
        exit 1
      fi
      echo "claude: long-lived worker token in $TOKEN (expires in $(((exp - now) / 86400)) days)$(who)"
      exit 0 ;;
    esac
  }
  # A check leaves out a harness whose login this host lacks and fails one whose saved login
  # is broken (`contract.unavailable`).  It can see whether the file named here is there, and
  # nothing but these words tells it of the Keychain, so "no OAuth credentials" is said only
  # where neither the Keychain nor the file holds anything: one whose password macOS will not
  # hand over, or that names no access token, is saved and reported as carrying no access token.
  saved=1
  tok=$(keychain_read) \
    || tok=$(cat "$CREDS" 2>/dev/null) \
    || { tok=; security find-generic-password -s "$KEYCHAIN_SVC" -a "$KEYCHAIN_ACCT" </dev/null >/dev/null 2>&1 || saved=0; }
  case "$tok" in *accessToken*) ;; *)
    if [ "$saved" -eq 1 ]; then
      echo "claude: the credentials in $CREDS carry no access token; run /login" >&2
    else
      echo "claude: no OAuth credentials in $CREDS and no CLAUDE_CODE_OAUTH_TOKEN; run /login" >&2
    fi
    exit 1 ;;
  esac
  # Present is not enough: these credentials are a pair the seat refreshes, and the whole
  # point of asking is whether this one is still good.  Without jq the question cannot be
  # answered at all, so it is not answered -- exit 2 is no answer, and the loop carries on
  # as it did before this verb existed rather than parking every run on a missing tool.
  command -v jq >/dev/null || {
    echo "claude: credentials present ($CREDS) but jq is missing, so no expiry could be read" >&2
    exit 2; }
  # The key itself, not the word: a file that is not JSON at all, or that spells the name
  # with nothing behind it, is a `no` and never a token nobody looked inside.
  key=$(printf '%s' "$tok" | jq -r '.claudeAiOauth.accessToken // empty' 2>/dev/null)
  [ -n "$key" ] || {
    echo "claude: the credentials in $CREDS carry no access token; run /login" >&2; exit 1; }
  exp=$(printf '%s' "$tok" | jq -r '.claudeAiOauth.expiresAt // empty' 2>/dev/null)
  case "$exp" in ''|*[!0-9]*)
    echo "claude: the credentials in $CREDS record no usable expiry; run /login" >&2; exit 1 ;;
  esac
  # `expiresAt` is epoch milliseconds in every file seen; a ten-digit value is seconds
  [ "${#exp}" -gt 11 ] || exp="${exp}000"
  [ "$exp" -gt "$(( $(date +%s) * 1000 ))" ] || {
    echo "claude: the OAuth token in $CREDS expired; run /login" >&2; exit 1; }
  echo "claude: the OAuth token in $CREDS is still valid$(who)" ;;
hooks)
  # SessionStart follows /clear and /resume. The other events say a turn began, a turn
  # ended, a prompt is waiting, a dialog went up or was answered, a /compact began or ended --
  # all to the one hook script, which writes the fact down and decides nothing.  Stop also
  # carries the one hook that does decide something: a turn that ended with neither a question,
  # nor a done, nor a run to wait on is sent back to work.  The same hook refuses a question
  # before its prompt is drawn, from a seat whose plan is done.  Merged into settings.json,
  # never rewritten.
  command -v python3 >/dev/null || { echo "claude.sh hooks: python3 is required" >&2; exit 2; }
  mkdir -p -- "$HOME/.claude" || exit 2
  REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
  python3 - "$HOME/.claude/settings.json" "$(date +%Y%m%d)" "$REPO" <<'HOOKPY'
import json, os, pathlib, shutil, sys

path, stamp, repo = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
# Which of our scripts runs on which event: the one that writes down what the seat is doing,
# and on the end of a turn, or a question about to go up, the one that decides whether it may.
EVENTS = {"SessionStart": ("seat-state.sh",),
          "UserPromptSubmit": ("seat-state.sh",),
          "Stop": ("seat-state.sh", "orchestrator-stop.sh"),
          "StopFailure": ("seat-state.sh",),
          "Notification": ("seat-state.sh",),
          "PermissionRequest": ("seat-state.sh",),
          "PostToolUse": ("seat-state.sh",),
          "PreCompact": ("seat-state.sh",),
          "PostCompact": ("seat-state.sh",),
          "PreToolUse": ("orchestrator-stop.sh",)}
# The events only heard, never waited on: Claude Code 2.1.292 runs an `async` hook in the
# background, where seat-state.sh would hold what it fires on for half a second.  A tool ending
# is heard only where it is an answer.
HEARD = ("PermissionRequest", "PostToolUse", "PreCompact", "PostCompact")
MATCHERS = {"PostToolUse": "AskUserQuestion|ExitPlanMode", "PreToolUse": "AskUserQuestion"}
STATED = [event for event, scripts in EVENTS.items() if "seat-state.sh" in scripts]
# The names each was generalised from: a settings.json written by an older checkout keeps its
# entry, repointed, so nothing is left calling a file that is no longer there.
NAMES = {"seat-state.sh": ("seat-state.sh", "idle-compact-stop.sh"),
         "orchestrator-stop.sh": ("orchestrator-stop.sh",)}


def command(script):
    return f"bash {repo}/hooks/{script}"


def wanted(event, script):
    return {"type": "command", "command": command(script),
            **({"async": True} if event in HEARD else {})}


try:
    raw = path.read_text()
except FileNotFoundError:
    raw, data = None, {}
except OSError as exc:
    sys.exit(f"cannot read {path}: {exc}")
else:
    try:
        data = json.loads(raw)
    except ValueError as exc:
        # a malformed file is not a missing one: replacing it would drop the user's settings
        sys.exit(f"{path} is not valid JSON ({exc}); left alone")
    if not isinstance(data, dict):
        sys.exit(f"{path} is not a JSON object; left alone")
hooks = data.get("hooks")
hooks = dict(hooks) if isinstance(hooks, dict) else {}


def ours(entry, script):
    return isinstance(entry, dict) and any(n in str(entry.get("command", ""))
                                           for n in NAMES[script])


def entries(event, script):
    groups = hooks.get(event)
    return [(group, entry) for group in (groups if isinstance(groups, list) else [])
            if isinstance(group, dict) and isinstance(group.get("hooks"), list)
            for entry in group["hooks"] if ours(entry, script)]


def wired(event, script):
    found = entries(event, script)
    return (len(found) == 1
            and all(found[0][1].get(key) == value for key, value in wanted(event, script).items())
            and MATCHERS.get(event) in (None, found[0][0].get("matcher")))


# read before anything is mutated: the early exit below must see the file as it is on disk
if all(wired(event, script) for event, scripts in EVENTS.items() for script in scripts):
    print(f"hooks: {path} already runs hooks/seat-state.sh on {', '.join(STATED)}, "
          "with hooks/orchestrator-stop.sh on Stop and before a question")
    raise SystemExit(0)
if raw is not None:                     # back up only when something actually changes
    backup = path.with_name(f"{path.name}.bak-{stamp}")
    shutil.copy2(path, backup)
    print(f"backed up {path} -> {backup}")
for event, scripts in EVENTS.items():
    groups = hooks.get(event)
    groups = list(groups) if isinstance(groups, list) else []
    for script in scripts:
        found = entries(event, script)
        if not found:
            groups.append({"hooks": [{}]})
            found = [(groups[-1], groups[-1]["hooks"][0])]
        for group, entry in found:      # a checkout that moved keeps its entries, repointed
            entry.update(wanted(event, script))
            if MATCHERS.get(event) not in (None, group.get("matcher")):
                if len(group["hooks"]) > 1:     # the others keep the tools they run for
                    group["hooks"] = [each for each in group["hooks"] if each is not entry]
                    groups.append(group := {"hooks": [entry]})
                group["matcher"] = MATCHERS[event]
    hooks[event] = groups
data["hooks"] = hooks
tmp = path.with_name(f"{path.name}.ak-tmp")
tmp.write_text(json.dumps(data, indent=2) + "\n")
os.replace(tmp, path)
print(f"hooks: {path} hooks.{'/'.join(STATED)} -> {command('seat-state.sh')}, "
      f"and {command('orchestrator-stop.sh')} on Stop and PreToolUse")
HOOKPY
  ;;
models)
  # claude has no command that lists its models, but Anthropic's models API names every model
  # this login runs, newest first, a page at a time: its id, its `display_name` without the
  # leading `Claude `, and the effort levels its `capabilities.effort` supports, weakest first,
  # or `none` where it takes no effort.  A dated id the [catalog] table knows undated
  # (`claude-haiku-4-5-20251001`) answers as the table's, so a model added from the table stays
  # marked as added.  The worker token asks, else the seat's own login, never renewed for this.
  # A listing that fails or names nothing, or no login to ask with, fails: config.catalog
  # decides what stands in, and how long it waits.
  REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
  table=$(python3 "$REPO/tools/catalog.py" claude)
  at=${CLAUDE_CODE_OAUTH_TOKEN:-}
  [ -n "$at" ] || at=$(cat "$TOKEN" 2>/dev/null) || at=
  [ -n "$at" ] || at=$( { keychain_read ||
      cat "$CREDS"; } 2>/dev/null | jq -r '.claudeAiOauth.accessToken // empty' 2>/dev/null)
  pages= after=
  while [ -n "$at" ]; do
    page=$(models_api "$at" "$after" -f) &&
      after=$(jq -r 'select(.has_more == true) | .last_id // ""' <<<"$page") || { pages=; break; }
    pages+=$page$'\n'
    [ -n "$after" ] || break
  done
  listed=$(printf '%s' "$pages" | jq -rs --arg table "$table" '
      [$table | split("\n")[] | split("\t")[0]] as $known
      | .[].data[] | (.id | sub("-[0-9]{8}$"; "")) as $bare
      | [(if any($known[]; . == $bare) then $bare else .id end),
         ((.display_name // .id) | sub("^Claude "; "")),
         (.capabilities.effort // {} | if .supported == true
            then [to_entries[] | select(.value | type == "object" and .supported == true) | .key]
              | join(" ")
            else "none" end)]
      | @tsv' 2>/dev/null) && [ -n "$listed" ] || exit 1
  printf '%s\n' "$listed" ;;
*)
  echo "usage: claude.sh run <model> <effort> <workspace> <prompt-file> <out-dir> [session-id] | claude.sh usage | claude.sh reset <kind> | claude.sh interactive <model> <effort> [session-id [new]] | claude.sh install | claude.sh login [again] | claude.sh logout | claude.sh forget | claude.sh login-end | claude.sh lend <home> [own] | claude.sh auth [seat] | claude.sh hooks | claude.sh models" >&2
  exit 2 ;;
esac
