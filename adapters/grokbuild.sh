#!/usr/bin/env bash
# Grok Build adapter.  run <model> <effort> <workspace> <prompt-file> <out-dir> [session-id]
#                     -> `grok --prompt-file` headless: --model/--reasoning-effort/--always-approve and
#                        --output-format streaming-messages-json, --resume to continue a
#                        conversation and --session-id with a fresh uuid to start one; writes
#                        final.md, session_id, stderr.log and events.jsonl, and exits the
#                        harness's own code
#                     usage        -> the weekly window on the billing endpoint's credits
#                        form (the response the TUI's Usage limit tab reads) when it carries
#                        a usage percent, else the subscription_usage entries of the CLI's own
#                        settings cache when it carries any.  A successful meterless answer
#                        is [usage] none; a failed ask without cached meters is an error.
#                        Plain /v1/billing omits that percent on a SuperGrok seat; `grok usage`
#                        reports per-session tokens only.  A refused key, or none beside a
#                        refresh token, is first renewed by grok itself (`grok models`) and
#                        the endpoint asked once more; a renewed key refused is a logout
#                     interactive <model> <effort> [session-id [new]] -> the TUI command line,
#                                  for `ak orch`; the id resumes that conversation, `new` opens
#                                  the next one under it.  The rulebook rides `--rules`, grok's
#                                  own system-prompt option ("Extra rules to append to the
#                                  system prompt", `grok --help` 1.0.40), so the first prompt
#                                  stays the owner's; --trust marks the session's directory
#                                  trusted, as the claude and codex plugins' seat
#                                  preparation does for theirs
#                     install      -> the x.ai installer, unless grok is already here
#                     login [again] -> `grok login`, unless already logged in; `again` signs
#                                  in afresh over a login that still stands
#                     logout       -> this login's auth.json removed, with its lock and refusal:
#                                  `grok logout` (1.0.40) says "No cached session" over one
#                     forget       -> a named account's own files removed, its Grok home and its
#                                  refusal: a link in them goes, never what it leads to; the
#                                  usual login is refused
#                     login-end    -> {"email","ends","plan"}: whose the login is and its tier;
#                                  `ends` is null, since grok writes down no day its refresh
#                                  token ends
#                     lend <home> [own] -> a copy of the login nothing renews, where a turn
#                                  with HOME=<home> reads it, and the epoch second it lapses;
#                                  `own` puts a named account's where a turn naming that account
#                                  reads it
#                     auth [seat]  -> 0 when a turn can authenticate, 1 and one line why: a
#                                  refresh token or an unexpired key is a login grok can use,
#                                  unless `usage` saw the endpoint refuse the key grok renewed;
#                                  `seat` is the same login here, and is accepted and ignored
#                     hooks        -> the seat-state hooks in $GROK_HOME/hooks/agentkit.json: a
#                        per-launch plugin is not possible (`grok --plugin-dir` is rejected by
#                        the TUI; the flag belongs to `grok agent`), so the hooks live where the
#                        TUI always trusts them, in agentkit's own file beside the user's;
#                        and grok's own lasting switch against updating itself (its guide's
#                        14-headless-mode.md, "Update Check Suppression") in the user's config.toml
#                     models       -> one `id<TAB>label<TAB>efforts` line per model it runs:
#                                  `grok models`, with the efforts of the [catalog] table of
#                                  adapters/grokbuild.toml; 1 where that fails
#                     $AGENTKIT_ACCOUNT names one of the provider's `accounts`: every verb then
#                                  uses that subscription's own login, and no other
# Seat state rides the hooks, not the screen: UserPromptSubmit/Stop/Notification carry
# Claude's own hook_event_name values on stdin (verified against 1.0.40 with a logging hook
# that was removed again), and Stop honours the {"decision":"block"} gate.  The turn's tokens
# for agentkit/history.py live in the event stream's `usage` objects -- input_tokens and
# output_tokens beside cache_read_input_tokens and cache_creation_input_tokens, on the
# assistant message's `usage` and on the terminal `result` event's `usage` (which repeats
# per-model in the camelCase `modelUsage` object) -- event_tokens reads them untaught, and
# agentkit/harness/grokbuild.py `turn_usage` the result's by type.
set -uo pipefail
# bash's `command -v` and `type -P` fall back to a non-executable file on PATH when none can run
program() { [ -x "$(type -P "$1")" ]; }
program grok || PATH="${GROK_BIN_DIR:-$HOME/.grok/bin}${PATH:+:$PATH}"   # its installer puts it here: the fallback when PATH has no answer
# The instruction files grok reads for Claude and Cursor -- CLAUDE.md under .claude, their
# rules and skills -- are off for a worker's turn and a seat (`grok inspect` shows each cell
# OFF (env)): their rules are the ones ak hands them, a seat's its rulebook with the
# project's AGENTS.md in it (`config.seat_rulebook`).  What no switch reaches is said in
# adapters/grokbuild.toml.  `run` sets these and `interactive` prints them.
OWN_RULES_OFF="GROK_CLAUDE_AGENTS_ENABLED=false GROK_CLAUDE_RULES_ENABLED=false \
GROK_CLAUDE_SKILLS_ENABLED=false GROK_CURSOR_RULES_ENABLED=false GROK_CURSOR_SKILLS_ENABLED=false"
# A seat on an account hands its Grok home to everything it starts, so a call that names no
# account drops one: that would spend the account's subscription, not the usual login's.
case ${GROK_HOME:-} in "$HOME"/.grok-*) unset GROK_HOME ;; esac
GROK_HOME="${GROK_HOME:-$HOME/.grok}"
# The key grok renewed that the billing endpoint still refused, written down by `usage` as
# its SHA-256 digest -- never the key itself -- and read by `auth`: that key is a logout
# until auth.json holds another or the endpoint answers it.  The digest is of the very key
# that was sent, so a login saved while the request was out is never taken for it.
REFUSED="$HOME/.agentkit/state/grok-refused"
# An account other than the usual login keeps its login in a Grok home of its own,
# ~/.grok-<name>, and its refusal beside the usual one's under its own name.  Nothing of the
# usual login -- its home, its refusal, an XAI_API_KEY exported for it -- ever answers for an
# account: that would spend the wrong subscription, or read its meters as this one's.
ACCOUNT=${AGENTKIT_ACCOUNT:-}
if [ -n "$ACCOUNT" ]; then
  USUAL=$GROK_HOME
  export GROK_HOME="$HOME/.grok-$ACCOUNT"
  REFUSED="$REFUSED-$ACCOUNT"
  unset XAI_API_KEY
fi
AUTH="$GROK_HOME/auth.json"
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
# Conversations and user preferences belong to every login; auth.json stays each one's.
share() {
  [ -n "$ACCOUNT" ] || return 0
  mkdir -p -- "$USUAL/sessions" "$GROK_HOME" || return 1
  share_link "$USUAL/sessions" "$GROK_HOME/sessions" || return 1
  local repo
  repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
  # -P keeps the workspace's agentkit package from overriding this installation.
  PYTHONPATH="$repo${PYTHONPATH:+:$PYTHONPATH}" python3 -P -c \
    'import sys; from agentkit.harness.grokbuild import share_settings; share_settings(*sys.argv[1:])' \
    "$USUAL" "$GROK_HOME"
}
keyof() { jq -r '[.[] | select(type == "object") | .key // empty
  | select(type == "string" and test("[^[:space:]]"))] | first // empty' \
  "$AUTH" 2>/dev/null || true; }
digest() { if command -v sha256sum >/dev/null; then sha256sum; else shasum -a 256; fi \
  | cut -d' ' -f1; }
# The epoch second an ISO-8601 `expires_at` names, grok's key's end: read to the second less its
# offset from UTC, which fromdateiso8601 cannot read.
ENDS='def ends: capture("^(?<t>.{19})(\\.[0-9]+)?(Z|(?<s>[+-])(?<h>[0-9]{2}):?(?<m>[0-9]{2}))$")
  | (.t + "Z" | fromdateiso8601) - (if .s == "-" then -1 else 1 end)
    * ((.h // "0" | tonumber) * 3600 + (.m // "0" | tonumber) * 60);'
cmd=${1:-}; shift 2>/dev/null || true

# jq is the tool most likely to be missing, so build the error object with printf
err() { local m=${1//\\\\/}; m=${m//\"/\'}
        printf '{"provider":"xai","meters":[],"error":"unknown: %s"}\n' "$m"; exit 0; }

case "$cmd" in
run)
  [ $# -ge 5 ] || { echo "grokbuild.sh run needs <model> <effort> <workspace> <prompt-file> <out-dir> [session-id]" >&2; exit 2; }
  model=$1 effort=$2 ws=$3 pf=$4 out=$5 sid=${6:-}
  mkdir -p -- "$out" || exit 2
  [ -d "$ws" ] || { echo "grokbuild.sh: no such workspace: $ws" >&2; exit 2; }
  [ -r "$pf" ] || { echo "grokbuild.sh: no such prompt file: $pf" >&2; exit 2; }
  share || exit 2
  # The id continues that conversation; a turn without one starts its own under a fresh
  # uuid, which is what --session-id demands: a valid UUID that does not already exist.
  if [ -n "$sid" ]; then set -- --resume "$sid"
  else set -- --session-id "$(uuidgen 2>/dev/null || cat /proc/sys/kernel/random/uuid 2>/dev/null \
    || python3 -c 'import uuid; print(uuid.uuid4())')"; fi
  cd -- "$ws" || exit 2
  # The prompt is read from its file, never handed as `-p <text>`: Linux refuses one argument
  # over 128 KiB, and a reviewer's prompt runs to three times that.
  # shellcheck disable=SC2086 # OWN_RULES_OFF is one NAME=value per word
  env $OWN_RULES_OFF grok --prompt-file "$pf" --model "$model" --reasoning-effort "$effort" --always-approve \
    --output-format streaming-messages-json "$@" >"$out/events.jsonl" 2>"$out/stderr.log"
  rc=$?
  # slurp: the terminal `result` event is one JSON object per line, so take the last one's
  # whole `.result`, the way the claude adapter takes its own
  jq -rs '[.[] | select(.type == "result") | .result // ""] | last // ""' \
    "$out/events.jsonl" >"$out/final.md" 2>/dev/null || : >"$out/final.md"
  sid=$(jq -rs '[.[] | select(.session_id != null) | .session_id] | last // ""' \
    "$out/events.jsonl" 2>/dev/null || true)
  printf '%s' "$sid" >"$out/session_id"
  # No quota is recorded here: a quota refusal parks the provider in the core already
  # (run.py reads the [stall] words off the terminal record), and Grok's own reset-time
  # shape -- what a recorded meter would need -- was never observed, so there is nothing
  # honest to write down.  A turn that names one in stderr is still a refusal by its words.
  exit $rc ;;
interactive)
  [ $# -ge 2 ] || { echo "grokbuild.sh interactive needs <model> <effort> [session-id [new]]" >&2; exit 2; }
  # idle-compact.py wraps the TUI, as every seat's, so the seat is looked at again when its
  # screen comes to rest, starts moving or grok exits.  Headless `ak worker` runs are not
  # wrapped: they are not seats.
  REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
  # An account's seat runs on its own home, so agentkit's hooks go there too: the TUI reads
  # them from the home it runs on
  share || exit 2
  [ -z "$ACCOUNT" ] || "${BASH_SOURCE[0]}" hooks >/dev/null || exit 2
  # Resume that conversation, or open the next one under the caller's id: both are the
  # TUI's own flags (`grok --help` 1.0.40), so a grok seat owns its id the way a claude
  # seat does and nothing goes looking for the one it opened.
  resume=""
  if [ -n "${3:-}" ]; then
    if [ "${4:-}" = new ]; then resume=$(printf -- '--session-id %q ' "$3")
    else resume=$(printf -- '--resume %q ' "$3"); fi
  fi
  # The orchestrator rulebook this launch is handed: rulebook.py writes it for this seat
  # under ~/.agentkit/state -- byte for byte what the claude adapter names -- and --rules
  # passes the text itself, appended to the session's system prompt inside a <human_rules>
  # block.  `--rules` is grok's own system-prompt option (1.0.40 documents it as
  # "Extra rules to append to the system prompt"), so no GROK.md and no agent profile
  # carries rules of their own.
  # No rulebook, no command line: a seat opened without the rules it was asked for is worse
  # than one that does not open, and `ak orch` prints what was said here.
  rb=${AGENTKIT_RULEBOOK:-$(python3 "$REPO/tools/rulebook.py" "${AGENTKIT_SESSION:-}")} || {
    echo "grokbuild.sh interactive: no rulebook for this seat" >&2; exit 2; }
  # The text is wrapped in single quotes with '\'' for every quote, not %q: %q renders
  # quotes and newlines as $'...', which the shlex.split `ak orch` parses this line with
  # does not understand, while single quotes survive it byte for byte.  The trailing `x`
  # keeps command substitution from eating the rulebook's own trailing newline.
  text=$(cat -- "$rb"; printf x); text=${text%x}
  sq="'"; rules="--rules '${text//$sq/$sq\\$sq$sq}' "
  # --trust marks the session's directory trusted first, so the TUI opens on the prompt
  # instead of the "do you trust the contents of this directory?" dialog (whose default is
  # "No, quit"); --always-approve is the seat's standing permission mode.  The printed
  # command runs later, outside this adapter's environment, so an account's home rides it.
  [ -z "$ACCOUNT" ] || printf 'env -u XAI_API_KEY GROK_HOME=%q ' "$GROK_HOME"
  # The seat's first message, when its launch carries one, goes in as grok's `[PROMPT]`:
  # sent once the conversation has loaded, never typed into a TUI still loading it.
  # After `--`, so a message starting with `-` is no option; in single quotes, not %q:
  # shlex.split, which `ak orch` parses this line with, reads no $'...'.
  first=""; [ -z "${AGENTKIT_FIRST_PROMPT:-}" ] ||
    { sq="'"; first=" -- '${AGENTKIT_FIRST_PROMPT//$sq/$sq\\$sq$sq}'"; }
  printf 'python3 %q --harness grokbuild -- env %s grok %s%s--trust --always-approve --model %q --reasoning-effort %q%s\n' \
      "$REPO/tools/idle-compact.py" "$OWN_RULES_OFF" "$resume" "$rules" "$1" "$2" "$first" ;;
usage)
  # No login is a failed probe, not a missing meter: without one an unauthenticated xai
  # would read as a neutral 1.0 provider and stay in the pick, only for
  # the turn to raise LoginExpired and park the run waiting_login without asking any other
  # provider.  So the probe answers the error first -- usage.py prefers it over none --
  # as JSON on exit 0, the way claude.sh and codex.sh do: usage.py only asks the
  # harness's `auth` verb (which is what puts `no login` on the menu row) when the probe
  # ran and said something, while an adapter that crashed or printed nothing usable was
  # never reached at all.  The check stays light, asking only for the token's presence;
  # expiry is still the auth verb's answer at turn time.
  program grok || err "grok is not installed"
  { [ -n "${XAI_API_KEY:-}" ] || grep -q '[^[:space:]]' "$AUTH" 2>/dev/null; } || \
    err "no $AUTH; run 'grok login' once"
  # The meter the Usage limit tab draws.  billing.rs requests `/billing?format=credits`
  # on the CLI chat proxy, and that query is what puts creditUsagePercent and currentPeriod
  # on the body: without it the same route answers spend and a monthlyLimit of 0, which is
  # the capture that used to read as no meter.  The percent is the panel's "N%"; the period
  # end is its "Resets:" (the panel prints that instant in local time).  The headline meter
  # takes its name from the period -- weekly for the SuperGrok window -- and each product
  # usagePercent is the same window broken out.  A currentPeriod may arrive as protobuf
  # seconds or as an ISO instant; either is the window, and the billing period is only the
  # fallback when the period itself did not parse.  The body is protobuf JSON, which leaves
  # a zero out: a currentPeriod with no creditUsagePercent is a window nothing has used yet
  # (captured 29 Sep, the morning a weekly window began), so it reads 0.  Spend without a
  # currentPeriod or a percent is not a meter and falls through.  Other HTTP codes also
  # try the cache before failing, except 401/403: an expired login fails at once.
  # An XAI_API_KEY alone never probes: it is not the session this endpoint authenticates.
  code=""
  if command -v curl >/dev/null && command -v jq >/dev/null; then
    key=$(keyof)
    if grep -q '[^[:space:]]' "$AUTH" 2>/dev/null; then
      tmpd=$(mktemp -d 2>/dev/null || true)
      if [ -n "$tmpd" ]; then
        trap 'rm -rf -- "$tmpd"' EXIT HUP INT TERM   # an interrupt must not leave the token on disk
        bill() {
          printf 'Authorization: Bearer %s\n' "$key" >"$tmpd/hdr"
          # curl can fail after reading a code (a short body, or .curlrc's fail).
          # Keep that code: 401/403 must still let grok renew its key.
          body=$(curl -s -m 10 -w $'\n%{http_code}' \
            "https://cli-chat-proxy.grok.com/v1/billing?format=credits" -H @"$tmpd/hdr" 2>/dev/null)
          rm -f -- "$tmpd/hdr"
          code=${body##*$'\n'}; body=${body%$'\n'*}
        }
        [ -z "$key" ] || bill
        # The key lives six hours and grok trades its refresh token for a fresh one whenever
        # it runs, so a refusal -- or a refresh token with no key beside it -- is first a key
        # nothing has renewed yet.  `grok models` is the cheapest run that renews: it
        # refreshes a lapsed key at startup, under grok's own flock on auth.json.lock and
        # writing auth.json itself, and asks no model.  This never writes that file, and
        # never kills grok part way through a renewal.  The endpoint is asked once more with
        # whatever key grok left.  Only a key grok did renew that is refused all the same is
        # a logout nothing else writes down: its digest goes to $REFUSED for the `auth`
        # verb.  A renewal that failed -- the same key again, or none -- is not one by
        # itself, since grok may just not have reached its IdP; the `auth` verb reads the
        # file grok left, which no longer holds a login grok gave up on.
        first=$key
        case "$code" in ""|401|403)
          GROK_DISABLE_AUTOUPDATER=1 grok models </dev/null >/dev/null 2>&1
          key=$(keyof); code=""
          [ -z "$key" ] || bill ;;
        esac
        rm -rf -- "$tmpd"
        case "$code" in
          401|403)
            [ "$key" = "$first" ] || { mkdir -p -- "${REFUSED%/*}" &&
              printf '%s' "$key" | digest >"$REFUSED"; }
            err "HTTP $code from cli-chat-proxy.grok.com/v1/billing after grok's own renewal; run 'grok login'" ;;
          "") err "no session key in $AUTH after grok's own renewal; run 'grok login'" ;;
          200)
            rm -f -- "$REFUSED"
            # Only a complete billing JSON body can prove the absence of a meter.
            body=$(jq -sce 'select(length == 1) | .[0]
              | select(.config | type == "object")' <<<"$body" 2>/dev/null) || body=""
            meters=$(jq -c 'def epoch: sub("\\.[0-9]+"; "") | sub("\\+00:00$"; "Z") | fromdateiso8601;
              def instant:
                if type == "number" then .
                elif type == "string" then (try epoch catch null)
                elif type == "object" then
                  ((.seconds | tonumber)? // null) as $s
                  | if $s == null then null
                    else $s + ((try ((.nanos // 0) | tonumber) catch 0) / 1000000000)
                    end
                else null end;
              def windowname:
                ascii_upcase
                | if test("WEEKLY") then "weekly"
                  elif test("MONTHLY") then "monthly"
                  else "credits" end;
              .config as $c
              | ($c.currentPeriod // null) as $p
              | (if $p == null then null
                 else
                   ($p.start | instant) as $s
                   | ($p.end | instant) as $e
                   | if ($s | type) == "number" and ($e | type) == "number" and $e > $s and $e > 0
                     then {resets: ($e | floor), window: (($e - $s) | floor),
                           name: (($p.type // "") | if type == "string" then windowname else "credits" end)}
                     else null end
                 end) as $fromp
              | (if $fromp != null then $fromp
                 else
                   (($c.billingPeriodEnd // "") as $be | ($c.billingPeriodStart // "") as $bs
                    | if ($be | type) == "string" and $be != "" and ($bs | type) == "string" and $bs != ""
                      then
                        (try ($be | epoch) catch null) as $re
                        | (try ($bs | epoch) catch null) as $rs
                        | if $re != null and $rs != null and $re > $rs and $re > 0
                          then {resets: $re, window: ($re - $rs), name: "credits"}
                          else null end
                      else null end)
                 end) as $w
              | select($w != null)
              | ([{name: $w.name,
                   used: (if $c.creditUsagePercent == null and $fromp != null then 0
                          else $c.creditUsagePercent end)}]
                 + [$c.productUsage[]? | {name: .product, used: .usagePercent}])
              | map(select(((.name // "") | type) == "string" and (.name | test("[^[:space:]]"))
                          and ((.used | type) == "number") and .used >= 0)
                    | {name, used, resets_at: $w.resets, window_secs: $w.window})
              | select(length > 0)' <<<"$body" 2>/dev/null || true)
            if [ -n "$meters" ]; then
              printf '{"provider":"xai","meters":%s,"error":null}\n' "$meters"
              exit 0
            fi ;;
        esac
      fi
    fi
  fi
  # The one subscription channel the CLI itself reads: tier and watch interval live in the
  # settings cache it fetches from its own endpoint, so meter entries would land here if the
  # CLI carried any.  Only a fully meter-shaped entry is answered -- name, used 0-100, an
  # epoch reset and a window in seconds -- so a partial cache cannot hide a failed ask.
  cache="$GROK_HOME/settings_cache.json"
  if [ -s "$cache" ] && command -v jq >/dev/null; then
    meters=$(jq -c '.payload | fromjson? | .settings.subscription_usage // empty
      | map(select(((.name // "") | type) == "string"
        and ((.used | type) == "number") and .used >= 0 and .used <= 100
        and ((.resets_at | type) == "number") and ((.window_secs | type) == "number")))
      | select(length > 0)' "$cache" 2>/dev/null || true)
    if [ -n "$meters" ]; then
      printf '{"provider":"xai","meters":%s,"error":null}\n' "$meters"
      exit 0
    fi
  fi
  # A failed ask says nothing about whether a meter exists: keep the last reading.
  [ "$code" = 200 ] && [ -n "${body:-}" ] &&
    jq -e '.config | [.creditUsagePercent, .productUsage[]?.usagePercent]
      | all(. == null)' <<<"$body" >/dev/null 2>&1 ||
    err "no billing reading from cli-chat-proxy.grok.com/v1/billing (HTTP ${code:-000})"
  # A meterless billing answer and a cache with no subscription_usage are a real no meter.
  # [usage] none keeps the provider neutral, unlike a failed ask above.
  printf '%s\n' '{"provider":"xai","meters":[],"error":null,"none":"no meter: cli-chat-proxy.grok.com/v1/billing?format=credits reports no usage percent, and the settings cache carries no subscription_usage entries"}' ;;
install)
  if program grok; then echo "grok: already installed ($(grok --version 2>/dev/null))"; exit 0; fi
  command -v curl >/dev/null || { echo "grokbuild.sh install: curl is required" >&2; exit 2; }
  curl -fsSL https://x.ai/cli/install.sh | bash ;;
login)
  program grok || { echo "grokbuild.sh login: grok is not installed" >&2; exit 2; }
  if [ -n "${AGENTKIT_FORBID_EMAILS:-}" ]; then
    stage_py=$(python3 -I -c 'import os,sys; print(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(sys.argv[1]))),"tools","stage_login.py"))' "${BASH_SOURCE[0]}") || exit 1
    if [ "${1:-}" != again ] && grep -q '[^[:space:]]' "$AUTH" 2>/dev/null; then
      python3 -I "$stage_py" check-entry grok "$AUTH" email || exit 1
      echo "grok: already logged in"; exit 0
    fi
    [ -t 0 ] || { echo "grok: not logged in; run \`grok login\` in a terminal" >&2; exit 1; }
    td=${TMPDIR:-/tmp}
    stage=$(mktemp -d "${td%/}/grok-login.XXXXXX") || exit 1
    trap 'rm -rf -- "$stage"' EXIT
    chmod 700 "$stage" || exit 1
    GROK_HOME="$stage" grok login || exit $?
    [ -s "$stage/auth.json" ] || exit 1
    python3 -I "$stage_py" check-entry grok "$stage/auth.json" email || exit 1
    share || exit 2
    python3 -I "$stage_py" commit "$stage/auth.json" "$AUTH" --entry email
    exit $?
  fi
  if [ "${1:-}" != again ] && grep -q '[^[:space:]]' "$AUTH" 2>/dev/null; then echo "grok: already logged in"; exit 0; fi
  [ -t 0 ] || { echo "grok: not logged in; run \`grok login\` in a terminal" >&2; exit 1; }
  share || exit 2
  grok login ;;
logout)
  rm -f -- "$AUTH" "$AUTH.lock" "$REFUSED" ;;
forget)
  [ -n "$ACCOUNT" ] || { echo "grokbuild.sh forget: the usual login is never forgotten" >&2; exit 2; }
  rm -rf -- "$GROK_HOME" "$REFUSED" ;;
login-end)
  # grok trades its refresh token for a six-hour key itself, and that token names no end: a
  # login that dies shows only once `auth` says so.  The email is the saved entry's own, the
  # plan the tier the settings cache grok fetches for that login displays (see `usage`).
  command -v jq >/dev/null || { echo "grokbuild.sh login-end: jq is required" >&2; exit 2; }
  email=$(jq -r '[.[]? | .email? | strings | select(test("@"))] | first // empty' "$AUTH" 2>/dev/null)
  plan=$(jq -r '.payload | fromjson? | .settings.subscription_tier_display | strings' \
    "$GROK_HOME/settings_cache.json" 2>/dev/null)
  jq -nc --arg email "$email" --arg plan "$plan" \
    '{email: $email, ends: null, plan: $plan} | map_values(if . == "" then null else . end)' ;;
lend)
  # Renewing retires the refresh token used, so the copy keeps each entry's key without one:
  # grok runs a turn on a key until its `expires_at`, the latest where several are.
  [ $# -ge 1 ] || { echo "grokbuild.sh lend needs <home>" >&2; exit 2; }
  command -v jq >/dev/null || { echo "grokbuild.sh lend: jq is required" >&2; exit 2; }
  lent=$(jq -c --argjson now "$(date +%s)" "$ENDS"'
      ([.[] | objects | select(.key | strings | test("[^[:space:]]")) | .expires_at | strings
        | ends?] | max) as $ends
      | select($ends > $now)
      | {ends: $ends, login: map_values(if type == "object" then del(.refresh_token) else . end)}' \
      "$AUTH" 2>/dev/null) && [ -n "$lent" ] || {
    echo "grok: no unexpired session key in $AUTH to lend; run \`grok login\`" >&2; exit 1; }
  [ "${2:-}" = own ] && [ -n "$ACCOUNT" ] && at=${AUTH#"$HOME/"} || at=.grok/auth.json
  printf '%s' "$lent" | python3 "$(dirname -- "${BASH_SOURCE[0]}")/../tools/lend.py" "$1" "$at" ;;
auth)
  # Can a headless turn authenticate right now?  Exit 0 and say so, or exit 1 with one line
  # saying why not; anything else is no answer, and the caller carries on as before.  The answer
  # is a login grok can use: an entry with a session key that has not reached its `expires_at`;
  # or one with a refresh token, which grok trades for a fresh six-hour key itself whenever it
  # runs, so a key that lapsed while grok sat idle is still a login.  A lapsed key with no
  # refresh token is expired.  Grok saying the session expired (the `[auth]` signatures in
  # grokbuild.toml) is grok failing to trade that token, and it drops the login from this file
  # as it says so, so that answer is read here off the file it leaves.  A key grok renewed that
  # the billing endpoint still refused is the one logout grok does not write down, so `usage`
  # does, as its digest in $REFUSED, and it holds while auth.json carries that key.
  # `seat` is the same login here, and is accepted and ignored.
  [ -n "${XAI_API_KEY:-}" ] && { echo "grok: XAI_API_KEY is set"; exit 0; }
  grep -q '[^[:space:]]' "$AUTH" 2>/dev/null || {
    echo "grok: no $AUTH; run \`grok login\`" >&2; exit 1; }
  command -v jq >/dev/null || { echo "grokbuild.sh auth: jq is required to read $AUTH" >&2; exit 2; }
  jq -e . "$AUTH" >/dev/null 2>&1 || {
    echo "grok: $AUTH is not JSON; run \`grok login\`" >&2; exit 1; }
  refused=$(cat -- "$REFUSED" 2>/dev/null || true); key=$(keyof)
  [ -z "$refused" ] || [ -z "$key" ] || [ "$refused" != "$(printf '%s' "$key" | digest)" ] || {
    echo "grok: the billing endpoint refused the login in $AUTH after grok's own renewal; run \`grok login\`" >&2
    exit 1; }
  keyed='((.key // "") | type == "string" and test("[^[:space:]]"))'
  dated='([.expires_at | strings | ends?] | any(. > $now))'
  renewable='((.refresh_token // "") | type == "string" and test("[^[:space:]]"))'
  if jq -e --argjson now "$(date +%s)" "$ENDS [.[] | select($keyed and $dated)] | length > 0" \
      "$AUTH" >/dev/null 2>&1; then
    echo "grok: the login in $AUTH is saved"
  elif jq -e "[.[] | select($renewable)] | length > 0" "$AUTH" >/dev/null 2>&1; then
    echo "grok: the login in $AUTH is saved; grok renews its lapsed key itself"
  elif jq -e "[.[] | select($keyed)] | length > 0" "$AUTH" >/dev/null 2>&1; then
    if jq -e '[.[] | select((.expires_at // "") != "")] | length > 0' \
        "$AUTH" >/dev/null 2>&1; then
      echo "grok: the login in $AUTH is expired; run \`grok login\`" >&2; exit 1
    else
      echo "grok: $AUTH records no usable expiry; run \`grok login\`" >&2; exit 1
    fi
  else
    echo "grok: $AUTH carries no session token; run \`grok login\`" >&2; exit 1
  fi ;;
hooks)
  # The seat-state hooks, in agentkit's own file under the global hooks directory the TUI
  # always trusts: UserPromptSubmit, Stop and the StopCancelled/StopFailure that end a turn
  # instead of it feed hooks/seat-state.sh, Stop also feeds the end-of-turn gate in
  # hooks/orchestrator-stop.sh, and Notification feeds idle/permission/question facts to the
  # same state script.  So does PostToolUse, the question's answer, and PreToolUse feeds the
  # question to the gate, which refuses a finished seat's (`stop.question_refused`): both
  # matched to ask_user_question alone, so no other tool call starts a hook.  The file is
  # agentkit's own; an older agentkit file is backed up once before it is replaced.
  # Grok also loads these commands from ~/.claude/settings.json through its claude-compat
  # layer, and only deduplicates identical (event, command) pairs across the two sources --
  # so both must keep naming this same checkout path, or the hooks fire twice.
  REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
  GROK_HOME="$GROK_HOME" REPO="$REPO" python3 - <<'PY'
import json, os, pathlib, re, shutil, sys, tempfile, time, tomllib
home = os.environ["GROK_HOME"]
repo = os.environ["REPO"]
d = os.path.join(home, "hooks")
os.makedirs(d, exist_ok=True)
path = os.path.join(home, "config.toml")
real = os.path.realpath(path)       # a link stays one
if not os.environ.get("AGENTKIT_ACCOUNT"):      # an account's is a link to the usual one's
    try:
        text = pathlib.Path(real).read_bytes().decode() if os.path.exists(real) else ""
        said = tomllib.loads(text)
        cli = said.get("cli", {})
        if cli.get("auto_update") is not False:
            if "auto_update" in cli:
                new = re.sub(r"(?ms)(^\s*\[cli\].*?^\s*auto_update\s*=\s*)true\b", r"\1false", text, count=1)
            elif "cli" in said:
                new = re.sub(r"(?m)^(\s*\[cli\].*)", "\\1\nauto_update = false", text, count=1)
            else:
                new = (text and text + "\n") + "[cli]\nauto_update = false\n"
            if tomllib.loads(new) != {**said, "cli": {**cli, "auto_update": False}}:
                raise ValueError("a spelling these edits do not know")
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(real))
            with os.fdopen(fd, "wb") as fh:
                fh.write(new.encode())
            if os.path.exists(real):
                shutil.copymode(real, tmp)
            os.replace(tmp, real)
    except (AttributeError, OSError, ValueError):
        print(f"grok: {path} was left as it is; a grok without ak's switches may update itself",
              file=sys.stderr)
seat = f"bash {repo}/hooks/seat-state.sh"
stop = f"bash {repo}/hooks/orchestrator-stop.sh"
wanted = {"hooks": {
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": seat}]}],
    "Stop": [{"hooks": [{"type": "command", "command": seat},
                        {"type": "command", "command": stop}]}],
    "StopCancelled": [{"hooks": [{"type": "command", "command": seat}]}],
    "StopFailure": [{"hooks": [{"type": "command", "command": seat}]}],
    "Notification": [{"hooks": [{"type": "command", "command": seat}]}],
    "PostToolUse": [{"matcher": "ask_user_question",
                     "hooks": [{"type": "command", "command": seat}]}],
    "PreToolUse": [{"matcher": "ask_user_question",
                    "hooks": [{"type": "command", "command": stop}]}]}}
target = os.path.join(d, "agentkit.json")
try:
    with open(target) as fh:
        have = json.load(fh)
except (OSError, ValueError):
    have = None
if have == wanted:
    print(f"grok: hooks already installed in {target}")
    sys.exit(0)
if os.path.exists(target):
    bak = target + ".bak-" + time.strftime("%Y%m%d")
    os.replace(target, bak)
    print(f"grok: backed up {target} to {bak}")
with open(target, "w") as fh:
    json.dump(wanted, fh, indent=2)
    fh.write("\n")
print(f"grok: wrote seat-state hooks to {target}; restart open seats to pick them up")
PY
  ;;
models)
  # `grok models` names the models this login runs (`  * grok-4.7 (default)`, `  - grok-4.6`)
  # and no effort: each takes the efforts the [catalog] table gives it, and one the table
  # does not know goes unsaid.  A listing that fails or names nothing fails: config.catalog
  # decides what stands in, and how long it waits.
  ids=$(grok models 2>/dev/null \
    | awk '($1 == "*" || $1 == "-") && $2 ~ /^[A-Za-z0-9._\/-]+$/ { print $2 }') && [ -n "$ids" ] \
    || exit 1
  REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
  python3 "$REPO/tools/catalog.py" grokbuild $ids ;;
*)
  echo "usage: grokbuild.sh run <model> <effort> <workspace> <prompt-file> <out-dir> [session-id] | grokbuild.sh usage | grokbuild.sh interactive <model> <effort> [session-id [new]] | grokbuild.sh install | grokbuild.sh login [again] | grokbuild.sh logout | grokbuild.sh forget | grokbuild.sh login-end | grokbuild.sh lend <home> [own] | grokbuild.sh auth [seat] | grokbuild.sh hooks | grokbuild.sh models" >&2
  exit 2 ;;
esac
