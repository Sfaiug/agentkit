#!/usr/bin/env bash
# OpenCode adapter.  run <model> <effort> <workspace> <prompt-file> <out-dir> [session-id]
#                     usage        -> the named provider's meters: MiMo's plan meters off
#                        the console's own API through the shared browser's login (else
#                        the mimo CLI, else the provider key), [usage] none with the
#                        reason once a key is configured and no source answers; any
#                        other provider's, [usage] none once it has a login; a missing
#                        login is a failed probe, not a neutral meter
#                     interactive <model> <effort> [session-id [new]] -> the TUI command line,
#                                  for `ak orch`; the id resumes that session.  `new` -- open the
#                                  next session under an id of the caller's -- exits 3: the TUI
#                                  takes `--session` for one that exists and has no flag for one
#                                  that does not, so a seat's id is the one its plugin reports
#                     variants <model> -> the document defining the variants a launch on that
#                                  model defines itself (turn_variants), for a move to it to
#                                  restart where it needs one (agentkit/harness/opencode.py)
#                     install      -> the owner's installer, unless opencode is already here
#                     login [again] -> `opencode auth login <provider>`, unless already logged
#                                  in, by the provider's sign-in where it has one; `again`
#                                  signs in afresh over a login that still stands
#                     logout       -> `opencode auth logout` of each login saved for the
#                                  provider named, and of no other provider
#                     login-end    -> {"email","ends","plan"}: whose the login is, by its key
#                                  (key_name), null for a sign-in, which holds none, and null
#                                  twice; 1 when OpenCode cannot be read
#                     forget       -> remove a named account's opencode-<account>.db (-wal, -shm);
#                                  refuses the usual login
#                     lend <home> [own] -> a copy of the config, with the keys OpenCode saved in
#                                  it (or, with `own` and an account, its own database of keys and
#                                  the config without `apiKey`), where a turn with HOME=<home>
#                                  reads it; prints nothing, as no renewal retires a key
#                     auth [seat]  -> 0 when a turn on each named provider can authenticate, 1
#                                  and one line why; `seat` is the same login here, and is
#                                  accepted and ignored
#                     hooks        -> says where this harness's hooks come from; writes nothing
#                     models       -> one `id<TAB>label<TAB>efforts` line per model it runs:
#                                  OpenCode's own list, with the label of the [catalog]
#                                  table of adapters/opencode.toml where it has one, and its
#                                  efforts where OpenCode says none (MiMo's); 1 where that fails
#                     providers    -> one `id<TAB>name<TAB>mode<TAB>takes` line per provider
#                                  OpenCode can log in to: logged-in ones first, with their
#                                  mode, then the rest with none, each taking `sign-in` or `key`
#                     $AGENTKIT_PROVIDER names the providers a call is about, by OpenCode's own
#                     ids (config.provider_env); none named is any provider with a login
#                     $AGENTKIT_ACCOUNT names one of the provider's `accounts`: `login`, `login-end`, `logout`,
#                     `auth`, `forget`, `usage`, `models`, `run`, `interactive` and `lend <home> own`
#                     act in its own `opencode-<account>.db` (`--standalone`), and every other verb
#                     refuses it
set -uo pipefail
PROVIDERS=${AGENTKIT_PROVIDER:-}
# A second login on OpenCode ("Build it", owner, 30 Nov 2026; "Obvisouly the account should switch
# if another has usage remaining. This should happen as fast as possible.", 19 Nov 2026; "All
# should work the same way with ak.", 26 Nov 2026) lives in `opencode-<account>.db` in OpenCode's
# data folder.  Measured on OpenCode 2.4.3, 1 Dec 2026 (sealed box, loopback provider, dummy keys):
# two `--standalone` TUIs on two `OPENCODE_DB` databases each sent with its own login at once,
# while `opencode auth switch` changes every process on its database and no flag, env var or config
# picks one per process; a stored credential beats env/config keys (which fall back with none);
# `auth list` shows env keys as type `env` beside stored `credential`; `opencode api ...` without
# `--standalone` starts the shared service on that database for every caller after; and a DB
# created while the data folder holds legacy `auth.json` is given that file's login as a stored
# credential, leaving the file in place.  Review of a first attempt, 1 Dec 2026, found a named
# launch with nothing stored sending the usual login's key from the shared config.  So
# named-account calls export `OPENCODE_DB` and run `--standalone`, only stored `credential`
# connections (`auth list`) whose exported login (`auth export`) is active and non-blank count,
# `run` and `interactive` refuse before anything starts when the account's database stores no
# login for the model's provider, bad names and a data folder holding `auth.json` are refused
# before OpenCode runs, and every other verb refuses an account.  Two ways a seat on a named
# account can still send the usual login's key stay: its login signed out between that read and
# OpenCode's start (OpenCode falls back to an env or shared-config key, and the next launch is
# refused), and a pane whose profile sets `XDG_DATA_HOME`.  Five rounds of review, 2 Dec 2026,
# found each read added later leaving a window of its own; asked on 4 Dec 2026 whether to keep
# trying, the owner: "Leave them".
# Encode $1 as a JSON string literal in pure bash so `usage` and `turn_variants` stay valid JSON with no PATH.
json_str() {
  local LC_ALL=C s=${1:-}
  case "$s" in *\\*|*'"'*|*[$'\001'-$'\037']*)
    local out="" i c h
    for ((i = 0; i < ${#s}; i++)); do
      c=${s:i:1}
      case "$c" in
        \\) out+='\\' ;;
        '"') out+='\"' ;;
        $'\b') out+='\b' ;;
        $'\f') out+='\f' ;;
        $'\n') out+='\n' ;;
        $'\r') out+='\r' ;;
        $'\t') out+='\t' ;;
        [$'\001'-$'\037']) printf -v h '\\u%04x' "'$c"; out+=$h ;;
        *) out+=$c ;;
      esac
    done
    s=$out ;;
  esac
  printf '"%s"' "$s"
}
refuse() {
  [ "${1:-}" = usage ] && { printf '{"provider":%s,"meters":[],"error":%s}\n' "$(json_str "${PROVIDERS%% *}")" "$(json_str "unknown: $2")"; exit 0; }
  echo "$2" >&2; exit 1
}
plain_path() {
  local LC_ALL=C
  case "$1" in /*) ;; *) return 1 ;; esac
  case "$1/" in */./*|*/../*|*[![:print:]]*) return 1 ;; esac
}
DATA_BASE=${XDG_DATA_HOME:-${HOME:+$HOME/.local/share}}
DATADIR="$DATA_BASE/opencode"
ACCOUNT=${AGENTKIT_ACCOUNT:-}
if [ -n "$ACCOUNT" ]; then
  case "$ACCOUNT" in *[!ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-]*)
    refuse "${1:-}" "opencode: account name refused; only letters, digits, _ and - are allowed" ;; esac
  # A named OpenCode account (owner, 19 Nov 2026: "Obvisouly the account should switch if another
  # has usage remaining. This should happen as fast as possible."; 26 Nov 2026: "All should work
  # the same way with ak."; 30 Nov 2026: "Build it") requires adapter and OpenCode to agree on
  # the data folder.  Read from OpenCode 2.4.3's own code, 2 Dec 2026: its data folder is
  # `path.join(XDG_DATA_HOME || path.join(os.homedir(), ".local", "share"), "opencode")` and its
  # database `path.resolve(<data folder>, OPENCODE_DB)` -- lexical joins where `..` after a
  # symlink collapses while the shell follows the symlink first, and relative paths follow cwd.
  # Five rounds of review of the named OpenCode login task, 2 Dec 2026, found them apart on
  # relative paths, symlink+`..`, and resolving dropped trailing CR/LF (risking reading one DB's
  # login while running on another's, importing legacy auth.json, replacing a session with an
  # older copy, or `forget` deleting another account's DB).  ak's lesson: refuse an input nobody
  # uses plainly, never re-creating another system's semantics (each resolution tried differed
  # from OpenCode's on some input); where plain, use the folder as written without resolving it.
  # A build of OpenCode on a channel other than `latest`, `dev`, `beta`, `next` and `prod`
  # makes its usual database's file name from that channel unless `OPENCODE_DISABLE_CHANNEL_DB`
  # is `1` or `true` (read from 2.4.5's own code, 8 Dec 2026), so an account whose database has
  # that file name in the same data folder shares that build's usual database.  The owner,
  # 7 Dec 2026: "Drop the channel-name clash case".
  plain_path "$DATA_BASE" || refuse "${1:-}" "opencode: account $ACCOUNT refused; OpenCode's data folder must be a plain absolute path (no . or .. components, printable ASCII only)"
  no_legacy_auth() { [ ! -e "$DATADIR/auth.json" ] || refuse "${1:-}" "opencode: account $ACCOUNT refused while auth.json is in OpenCode's data folder; OpenCode would copy its login into the account's database; move auth.json out of the data folder"; }
  case "${1:-}" in
    run) export OPENCODE_DB="opencode-$ACCOUNT.db" ;;
    login|login-end|logout|auth|forget|usage|models|interactive) no_legacy_auth "${1:-}"; export OPENCODE_DB="opencode-$ACCOUNT.db" ;;
    lend) no_legacy_auth "${1:-}"
      [ $# -eq 3 ] && [ "$3" = own ] || refuse "${1:-}" "opencode: account $ACCOUNT refused; lend takes an account only with own"
      export OPENCODE_DB="opencode-$ACCOUNT.db" ;;
    *) no_legacy_auth "${1:-}"; refuse "${1:-}" "opencode: account $ACCOUNT refused; only login, login-end, logout, auth, forget, usage, models, run, interactive and lend <home> own take an account" ;;
  esac
else
  # A seat on a named account runs with OPENCODE_DB in its environment, and every command it
  # starts inherits it; for the usual login, drop any inherited OPENCODE_DB so OpenCode reads its
  # default database rather than an account's ("Build it", owner, 30 Nov 2026; "Obvisouly the
  # account should switch if another has usage remaining. This should happen as fast as
  # possible.", 19 Nov 2026; "All should work the same way with ak.", 26 Nov 2026).
  unset OPENCODE_DB
fi
# bash's `command -v` and `type -P` fall back to a non-executable file on PATH when none can run
program() { [ -x "$(type -P "$1")" ]; }
# Its installer puts it here: append as a fallback only when PATH has no executable opencode
# (after `cd` into the workspace for `run`, so relative PATH entries resolve there first).
fallback_opencode() { program opencode || [ -z "${HOME:-}" ] || export PATH="${PATH:+$PATH:}$HOME/.opencode/bin"; }
export OPENCODE_DISABLE_AUTOUPDATE=1   # `ak update` owns that; nothing mid-run moves
# No project's opencode.json reaches a turn: the global one is the only config, which is where
# agentkit/harness/opencode.py reads how MiMo is paid, and a workspace can never move it.  The
# same switch keeps the repository's AGENTS.md from a turn, so a worker's rules are ak's.
# OpenCode reads OPENCODE_CONFIG_PROJECT_DISABLE ahead of the older name (2.0.14), so an
# inherited `=0` of it would win: both are pinned.  A seat gets the same: `interactive` prints them.
OWN_RULES_OFF="OPENCODE_DISABLE_PROJECT_CONFIG=1 OPENCODE_CONFIG_PROJECT_DISABLE=1"
# shellcheck disable=SC2086 # OWN_RULES_OFF is one NAME=value per word
export $OWN_RULES_OFF
# A seat's rulebook is named in this variable (see `interactive`), and every process that seat
# starts inherits it.  `[launch] seat_env` in adapters/opencode.toml is what keeps it out of the
# environments agentkit builds for a run -- its workers, its done-when commands, whatever
# harness they start.  This line covers the rest: a call made straight into this adapter with
# the seat's own environment, `ak usage` from a seat's shell among them.  Either way only a
# launch that asks for a rulebook gets one, and no worker is ever told it is the orchestrator.
unset OPENCODE_CONFIG_CONTENT
CFGDIR="${OPENCODE_CONFIG_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/opencode}"
CFG="$CFGDIR/opencode.json"
cmd=${1:-}; shift 2>/dev/null || true
[ "$cmd" = run ] || fallback_opencode

# One of the background service's lists, $1, each entry cut to the fields jq $2 reads, so
# settings, keys among them, never leave jq.  Lists asked at once while it starts can fail, so
# each is asked alone, within 20 seconds where `timeout` is here.  For a named account it runs
# `--standalone` so the shared service never opens the account's database.
bound=""; command -v timeout >/dev/null && bound="timeout -k 1 20"
ask() { $bound opencode api ${ACCOUNT:+--standalone} "$1" 2>/dev/null | jq -ce "[.data[] | $2]" 2>/dev/null; }
# The sign-in an integration.list entry offers (2.2.7): the id of its first method that takes an
# account's own login -- `oauth`, or `external`, one held elsewhere (an AWS profile) -- else null,
# where its methods are a key's alone (`key`, `env`).  `login` names it to `opencode auth login`,
# which would otherwise ask for a key.
SIGN_IN='[.methods[]? | select(.type == "oauth" or .type == "external") | .id][0]'

# The first non-blank apiKey configured for provider $1, or for any provider where $1 is
# empty, in $CFG or the config file $2, failing when there is none.  OpenCode (2.2.0) reads a
# provider's legacy `provider` entry only where no native `providers` entry names it, so a
# key in a legacy entry it drops is none.  The file is read whole first (`-s`), so one that
# is not JSON fails before any key in it is printed.
config_key() {
  jq -ers --arg p "${1:-}" 'first(.[] | (.provider // {}) + (.providers // {})
      | (if $p == "" then .[] else .[$p] end)
      | .. | objects | select(has("apiKey")) | .apiKey | strings | select(test("[^[:space:]]")))' \
      "${2:-$CFG}" 2>/dev/null
}

# 0 when config_key finds one, non-zero when it does not, 2 when the question cannot be
# answered for want of jq: a blank file is not a login, and a guess is not an answer.
have_key() {
  [ -r "$CFG" ] || return 1
  command -v jq >/dev/null || return 2
  config_key "${1:-}" >/dev/null
}

# 0 when the auth store holds a login for provider $1, or for any provider where $1 is empty:
# what `opencode auth login` keeps beside the config.  OpenCode's provider list is no answer:
# its config alone enables a provider, key or not, and a saved login leaves one `auto`.  Slow
# -- it boots a private server -- so the config check runs first and this only on its `no`.
# `--standalone` is load-bearing: without it the call waits on the shared background service
# instead of answering.  The list names every provider with a saved login, one
# `"id": "<provider>"` each (2.0.24).  Matched as text for the usual login, since a saved login
# is a yes even where jq is missing; for a named account, both `auth list` and `auth export`
# must agree because OpenCode 2.4.3 lists a `credential` connection even for an empty or
# inactive stored key while still exporting active keys for custom providers that were removed,
# returning 2 when either command or jq cannot answer.
# Requested provider ids (or "yes" for any when none given) with a stored `credential`
# connection in `auth list` and an active usable row in `auth export` for `$OPENCODE_DB`
# (never `env`, blank keys, inactive rows, or removed providers); 2 on read error (direct pipes keep NULs).
stored_providers() {
  local bin listed
  bin=$(type -P opencode) && [ -x "$bin" ] && command -v jq >/dev/null || return 2
  listed=$("$bin" auth list --standalone --format json 2>/dev/null | jq -crs --args '
      if length == 1 and (.[0] | type == "array") and all(.[0][]; type == "object") then .[0] else error end
      | [.[] | select(any((.connections | if type == "array" then .[] else error end); type == "object" and .type == "credential"))
          | .id | select(type == "string" and length > 0)
          | select($ARGS.positional == [] or IN($ARGS.positional[]))] | unique' -- "$@" 2>/dev/null) || return 2
  [ "$listed" != "[]" ] || return 0
  "$bin" auth export --standalone 2>/dev/null | jq -rs --argjson listed "$listed" --args '
      if length == 1 and (.[0] | type == "array") and all(.[0][]; type == "object") then .[0] else error end
      | [.[] | select(.active == true and (.value | type == "object")
          and ((.value.type == "key" and (.value.key | type == "string") and (.value.key | test("[^[:space:]\ufeff]")))
               or (.value.type != "key" and (.value.type | type == "string") and (.value.type | test("[^[:space:]\ufeff]"))))
          and (.integrationID | type == "string" and IN($listed[])))
        | .integrationID]
      | if $ARGS.positional == [] then (if length > 0 then "yes" else empty end) else unique[] end' -- "$@" 2>/dev/null || return 2
}

store_key() {
  if [ -n "$ACCOUNT" ]; then
    local got; got=$(stored_providers ${1:+"$1"} && printf x) || return 2
    [ "$got" != x ]; return
  fi
  listed=$(program opencode \
    && opencode auth list --standalone --format json 2>/dev/null) || listed=""
  [ -n "${1:-}" ] && want="\"id\":\"$1\"" || want='"id":'
  case "${listed//[[:space:]]/}" in *"$want"*) return 0 ;; esac
  return 1
}

# Active non-blank key stored for provider $1 (`auth export --standalone`): 1 if none, 2 on error or NUL/CRLF.
stored_key() {
  program opencode && command -v jq >/dev/null || return 2
  local key
  key=$(opencode auth export --standalone 2>/dev/null | jq -ers --arg p "$1" '
      if length == 1 and (.[0] | type == "array") and all(.[0][]; type == "object") then .[0] else error end
      | [.[] | select(.integrationID == $p and .active == true and (.value | type == "object")
          and .value.type == "key" and (.value.key | type == "string") and (.value.key | test("[^[:space:]\ufeff]"))) | .value.key][0] // ""
      | if test("[\u0000\r\n]") then error("bad key") else . end' 2>/dev/null) || return 2
  [ -n "$key" ] || return 1; printf '%s' "$key"
}

# The key OpenCode sends for provider $1 (2.6.6, read off its requests): the stored one, then its
# env var's, then the last config document's that sets one, `config.get` listing them as merged,
# each parsed and substituted.  A named account sends only a stored one, and a stored sign-in goes
# before every key.  1 if none, 2 on error.
sent_key() {
  local rc found docs
  stored_key "$1"; rc=$?
  [ $rc -eq 1 ] && [ -z "$ACCOUNT" ] || return $rc
  found=$(opencode auth list --standalone --format json 2>/dev/null | jq -ers --arg p "$1" '
      [.[0][] | select(.id == $p) | .connections[]] as $has
      | if any($has[]; .type == "credential") then "sign-in"
        else "key " + ([$has[] | select(.type == "env") | env[.name] | strings
                        | select(test("[^[:space:]]"))][0] // "") end' 2>/dev/null) || return 2
  [ "$found" != sign-in ] || return 1
  [ "$found" = "key " ] || { printf '%s' "${found#key }"; return; }
  docs=$(opencode api --standalone config.get 2>/dev/null | jq -ces '
      .[0] | arrays | reverse | map(.info? | objects)' 2>/dev/null) || return 2
  jq -c '.[]' <<<"$docs" | config_key "$1" /dev/stdin || return 1
}

# What ak calls the login of key $1, and tells two apart by: a digest, since two keys can end
# alike or differ in case alone, after the key's end where that gives little of it away.
key_name() {
  local sum end=""
  sum=$(printf '%s' "$1" | if command -v sha256sum >/dev/null; then sha256sum; else shasum -a 256; fi) || return 1
  [[ $1 =~ ^.{8,}([A-Za-z0-9_-]{4})$ ]] && end=" …${BASH_REMATCH[1]}"
  printf 'key%s (%s)' "$end" "${sum:0:12}"
}

# The providers OpenCode runs with no login at all -- its own free models, `opencode`'s
# (2.0.24) -- as one JSON array: those its provider list calls `enabled` that no config
# document it merged names, since an entry alone would enable one, key or not.  `config.get`
# lists every such document, opencode.jsonc and $OPENCODE_CONFIG among them, already parsed.
# The list is the background service's, whose documents are the ones it started with, while
# a turn's private server (`--standalone`) reads this environment's: a provider either names
# is excluded.  The service fills that list from the plugins it activates in the background,
# `opencode`'s among them, and answers it before they are active, so a fresh service lists
# none at first (2.0.24); of its lists integration.list alone waits for them, so it is asked
# first and its answer dropped.  All four answers come within one 10-second bound, which leaves
# `auth` inside its caller's cap, and a missing or stopped one is no provider.  Settings, keys
# among them, never leave jq.
own_providers() {
  command -v jq >/dev/null && command -v timeout >/dev/null && program opencode || return 1
  timeout -k 1 10 sh -c 'opencode api integration.list >/dev/null && opencode api provider.list &&
      opencode api config.get && opencode api --standalone config.get' 2>/dev/null | jq -cs '
      select(length == 3 and all(.[1:][]; type == "array"))
      | [.[1:][][].info? | (.provider, .providers) | objects | keys[]] as $named
      | [.[0].data[]? | select(.activation == "enabled") | .id | select(IN($named[]) | not)]' 2>/dev/null
}

own_login() {
  [ -n "${1:-}" ] || return 1
  local own
  own=$(own_providers) || return 2
  # An unanswered catalog cannot tell whether a provider needs a login.
  [ -n "$own" ] || return 2
  jq -e --arg p "$1" 'index([$p])' <<<"$own" >/dev/null 2>&1
}

# A login for provider $1, or none needed: for a named account, a credential stored in its
# database alone; otherwise a key in the config, a saved one, or OpenCode's own -- the service
# last, so a saved login answers even while the service does not.
logged_in() { [ -n "$ACCOUNT" ] && { store_key "${1:-}"; return; }; have_key "${1:-}" || store_key "${1:-}" || own_login "${1:-}"; }

# The effort is OpenCode's model variant, `provider/model#variant` its `-m` spelling.  OpenCode
# fails a turn handed a variant the model does not define (`Variant unavailable`) and merges
# the variants of this layered config document -- which writes nothing -- into the model's own
# by name (2.0.24).  So `none`, a model that runs at no effort, is always a variant defined
# here empty: a model with a `none` of its own keeps its settings, any other runs bare.  MiMo's
# API has one reasoning control, `thinking`, on by default; a `thinking` option in the model's
# `options`, or in a variant's own keys, never reaches the request, while a variant's
# `extraBody` is sent as it is.  So a `mimo/` model's `none` turns it off and its `high` on.
# OpenCode reads this document only as it starts, so a seat moved to a variant defined here
# restarts (`variants`), and one moved to any other switches in place.
turn_variants() {  # <model>: the document defining its variants for this turn
  local p=${1%%/*} m=${1#*/} v='"none":{}'
  [ "$p" = mimo ] && v='"none":{"extraBody":{"thinking":{"type":"disabled"}}},"high":{"extraBody":{"thinking":{"type":"enabled"}}}'
  printf '{"provider":{%s:{"models":{%s:{"variants":{%s}}}}}}' "$(json_str "$p")" "$(json_str "${m%%#*}")" "$v"
}

CARRY_PY='import sys; sys.argv[1] or sys.exit(2); sys.path.insert(0, sys.argv[1]); from agentkit.harness.opencode import _carry_cli; raise SystemExit(_carry_cli(sys.argv[2:]))'
repo_dir() {
  local s=${BASH_SOURCE[0]} d t
  while [ -L "$s" ]; do case "$s" in */*) d=${s%/*}; d=${d:-/} ;; *) d=. ;; esac; d=$(CDPATH= cd -P -- "$d" && pwd && printf x) || return 1; t=$(readlink -- "$s" && printf x) || return 1; s=${t%$'\n'x}; case "$s" in /*) ;; *) s="${d%$'\n'x}/$s" ;; esac; done
  case "$s" in */*) d=${s%/*}; d=${d:-/} ;; *) d=. ;; esac; CDPATH= cd -P -- "$d/.." && pwd && printf x
}

# Refuse a named-account launch before anything starts unless `$OPENCODE_DB` stores an active
# login for the model's provider (`provider/`), a blank key counting as none: without one,
# OpenCode 2.4.3 falls back to an env var or the shared config's `apiKey` (measured 1 Dec 2026;
# review, 1 Dec 2026).
require_account_login() {
  [ -n "$ACCOUNT" ] || return 0
  local p="" got
  case "${1:-}" in */*) p=${1%%/*} ;; esac
  [ -n "$p" ] || { echo "opencode: model ${1:-} names no provider; refusing launch on $OPENCODE_DB" >&2; exit 1; }
  [ -e "$DATADIR/$OPENCODE_DB" ] || { echo "opencode: no login for $p in $OPENCODE_DB" >&2; exit 1; }
  got=$(stored_providers "$p" && printf x) || { echo "opencode: could not read credentials from $OPENCODE_DB" >&2; exit 1; }
  [ "$got" != x ] || { echo "opencode: no login for $p in $OPENCODE_DB" >&2; exit 1; }
}

case "$cmd" in
run)
  [ $# -ge 5 ] || { echo "opencode.sh run needs <model> <effort> <workspace> <prompt-file> <out-dir> [session-id]" >&2; exit 2; }
  model=$1 effort=$2 ws=$3 pf=$4 out=$5 sid=${6:-}
  case "$out" in ""|/*) ;; *) out="$PWD/$out" ;; esac
  REPO=$(repo_dir) && REPO=${REPO%$'\n'x} && [ -n "$REPO" ] || { echo "opencode.sh: cannot resolve repository" >&2; exit 2; }
  [ -d "$ws" ] || { echo "opencode.sh: no such workspace: $ws" >&2; exit 2; }
  CDPATH= cd -- "$ws" || { echo "opencode.sh: no such workspace: $ws" >&2; exit 2; }
  [ -z "$ACCOUNT" ] || no_legacy_auth
  fallback_opencode
  binary=$(type -P opencode) && [ -x "$binary" ] || { echo "opencode.sh: opencode is not installed" >&2; exit 2; }
  require_account_login "$model"
  mkdir -p -- "$out" || exit 2
  out=$(CDPATH= cd -- "$out" && pwd && printf x) || exit 2; out=${out%$'\n'x}
  # the effort as the model's variant (turn_variants); a model already carrying one keeps it
  tagged="$model#$effort"
  case $model in *#*) tagged=$model;; esac
  export OPENCODE_CONFIG_CONTENT="$(turn_variants "$model")"
  # The session is titled for the run it belongs to: <run>/round-N/<role> reads as
  # `<run-id>/<role>` in `opencode session list`, anything else as its own directory.
  title=$(basename -- "$out")
  [ -f "$out/../../run.json" ] && title="$(basename -- "$(dirname -- "$(dirname -- "$out")")")/$title"
  # The prompt is attached whole with --file, and the message only points to it: `opencode
  # run` reads neither stdin nor a prompt file, `--prompt` is not one of its flags, and Linux
  # refuses a single argument over 128 KiB -- the exec fails at once with `Argument list too
  # long`.  The message stays before --file, which swallows a trailing prompt as another
  # filename.  `--session` continues that session; `--standalone` keeps the turn on a private
  # server rather than the shared background service.
  [ -r "$pf" ] || { echo "opencode.sh: cannot read $pf" >&2; exit 2; }
  [ -z "$sid" ] || { rm -f -- "$out/events.jsonl" "$out/final.md" "$out/session_id" "$out/stderr.log" && python3 -I -c "$CARRY_PY" "$REPO" "$sid" "$binary"; } || exit 1
  msg="The full prompt is attached. Read it whole and follow it as your task: $pf"
  set -- run --standalone --auto --format json -m "$tagged" --title "$title"
  [ -n "$sid" ] && set -- "$@" --session "$sid"
  "$binary" "$@" "$msg" --file "$pf" >"$out/events.jsonl" 2>"$out/stderr.log"
  rc=$?
  # The turn's last message, as every other harness hands back: the text parts of the message
  # the last one belongs to, where a tool turn's earlier messages are narration between its
  # calls.  Read a line at a time, so an unparsable line costs only itself.
  jq -nrR '[inputs | fromjson? | select(.type? == "text") | .part | objects] as $p
      | ($p | last | .messageID) as $m
      | if $m == null then $p[-1:] else $p | map(select(.messageID == $m)) end
      | .[] | .text // empty' "$out/events.jsonl" >"$out/final.md" 2>/dev/null || true
  # the last id seen wins -- an id does not change within a turn anyway -- and an empty
  # stream leaves an empty file, which is what a turn that never authenticated says
  sid=$(jq -r 'select(.sessionID != null) | .sessionID' "$out/events.jsonl" 2>/dev/null | tail -1 2>/dev/null)
  printf '%s' "$sid" >"$out/session_id"
  # OpenCode says a failure in its event log and nothing on stderr, while the loop's auth
  # watch reads stderr alone -- tool output quoting a logout must never trip it.  Only real
  # error records are mirrored, so the property holds: a turn that said `Invalid API Key`
  # parks waiting_login instead of burning three retries on a wall.
  jq -r 'select(.type == "error") | (.error.message // empty) | select(length > 0)' \
      "$out/events.jsonl" 2>/dev/null >>"$out/stderr.log" || true
  # A trivial turn streams no usage at all, so the session's own totals are read back and
  # appended as this run's `result` record, which is what agentkit/history.py counts.
  # `session export` reports input, output and reasoning apart -- output never includes
  # reasoning (19 beside 23 on the turn this was read from) -- with the cache each step
  # re-sent beside them, so output_tokens here is output plus reasoning, the whole of what
  # the turn generated.  An export that fails leaves no line: that turn reports no tokens,
  # the way an unparsable stream does on every harness.
  if [ -n "$sid" ]; then
    usage=$("$binary" session export "$sid" --standalone 2>/dev/null | jq -c \
        '{type: "result", sessionID: .info.id,
          usage: {input_tokens: (.info.tokens.input // 0),
                  output_tokens: ((.info.tokens.output // 0) + (.info.tokens.reasoning // 0)),
                  cache_read_input_tokens: (.info.tokens.cache.read // 0),
                  cache_creation_input_tokens: (.info.tokens.cache.write // 0)}}' \
        2>/dev/null) || usage=""
    [ -n "$usage" ] && printf '%s\n' "$usage" >>"$out/events.jsonl"
  fi
  exit $rc ;;
interactive)
  [ $# -ge 2 ] || { echo "opencode.sh interactive needs <model> <effort> [session-id [new]]" >&2; exit 2; }
  # `--session` reopens a conversation that exists; nothing names one that does not, so an id
  # of the launcher's making is refused here rather than swallowed.  The id a seat comes back
  # on is the one OpenCode made for it, which ak wrote into that launch's receipt as the seat
  # followed a prompt -- agentkit/harness/opencode.py -- and never a directory's latest by guess.
  [ "${4:-}" = new ] && {
    echo "opencode.sh interactive: the TUI cannot be given a session id" >&2; exit 3; }
  binary=$(type -P opencode) && [ -x "$binary" ] || { echo "opencode.sh: opencode is not installed" >&2; exit 2; }
  require_account_login "$1"
  resume=""; [ -n "${3:-}" ] && resume=$(printf -- '--session %q ' "$3")
  # idle-compact.py wraps the TUI, as every seat's, so the seat is looked at again when its
  # screen comes to rest, starts moving or opencode exits.  Headless `ak worker` runs are not
  # wrapped: they are not seats.
  REPO=$(repo_dir) && REPO=${REPO%$'\n'x} && [ -n "$REPO" ] || { echo "opencode.sh: cannot resolve repository" >&2; exit 2; }
  # The orchestrator rulebook this launch is handed.  OpenCode 2.0.13 takes no --model, --agent
  # or instructions flag on its TUI: new sessions open on the build agent and the last-used
  # model.  All three are pinned per launch instead, as one layered config document in
  # OPENCODE_CONFIG_CONTENT -- the rulebook verbatim as the build agent's system prompt, the
  # model with the effort as its variant, and the seat plugin beside them -- verified by a
  # headless probe that answered out of a rulebook given it no other way, and by a seat that
  # opened on the model it names.  The owner's own ~/.config/opencode is never written to.
  # It is named for this launch only: adapters/opencode.toml declares it under `[launch]
  # seat_env` and the top of this file drops an inherited one, so nothing a seat starts is
  # told it is the orchestrator.  No rulebook, no command line: a seat opened without the
  # rules it was asked for is worse than one that does not open.
  rb=${AGENTKIT_RULEBOOK:-$(python3 "$REPO/tools/rulebook.py" "${AGENTKIT_SESSION:-}")} || {
    echo "opencode.sh interactive: no rulebook for this seat" >&2; exit 2; }
  tagged="$1#$2"   # as `run` hands it, and with its variants beside it
  case $1 in *#*) tagged=$1;; esac
  # jq writes the document, the rulebook read as one string: a Python started for it was more
  # than half of what a launch waited on this adapter.  ASCII out, as that Python wrote it, so
  # the command line stays plain whatever the rulebook says.
  # The root model is a catalog default; build keeps this launch's model and variant.
  content=$(jq -acRs --arg model "$tagged" --arg plugin "$REPO/hooks/opencode-seat" \
      --argjson more "$(turn_variants "$1")" \
      '{model: $model, agents: {build: {model: $model, system: .}}, plugins: [$plugin]} + $more' <"$rb") || {
    echo "opencode.sh interactive: no rulebook for this seat" >&2; exit 2; }
  rules=$(printf 'OPENCODE_CONFIG_CONTENT=%q ' "$content")
  # Keep OpenCode's TUI from drawing its `Free limit reached` upsell dialog (2.4.2, 26 Nov
  # 2026): when a turn hits the free limit with an empty composer it opens over the session
  # with `subscribe` selected, standing above the last 15 rows ak reads so no screen rule can
  # reach it, and the next Enter ak types lands on `subscribe`.  OpenCode has no flag or
  # config key for it; setting `dontShow` in each existing channel's `tui/go-upsell.json`
  # before launch is its only switch (27 Nov 2026, 2.4.2), picking `don't show again` ahead
  # of time.  Owner, 19 Nov 2026 (of Claude Code's spent-window menu): "Should always pick
  # stop and wait for limit to reset"; 26 Nov 2026: "I want you to also apply to every other
  # harness. All should work the same way with ak."  Where no `tui` folder matches yet, create
  # `opencode/latest/tui` once so a home's first seat writes the note before its first refusal
  # (measured 30 Nov 2026 on 2.4.2: pre-creating it kept the dialog off on 429
  # `FreeUsageLimitError`; an empty state folder drew it and wrote that note).  No path is
  # resolved or judged: `mkdir -p` follows OpenCode's path as its first start and the loop do,
  # avoiding link-resolver bugs.  Writes are atomic and unwritable state never fails a launch.
  state="${XDG_STATE_HOME:-$HOME/.local/state}/opencode"
  (shopt -s nullglob; shopt -u failglob; set -- "$state"/*/tui; [ $# -gt 0 ]) ||
    mkdir -p -- "$state/latest/tui" >/dev/null 2>&1 || true
  for tui in "$state"/*/tui; do
    [ -d "$tui" ] || continue
    note="$tui/go-upsell.json"
    # Skip non-files: `mv` into a directory or symlink to one drops the temp file inside it.
    [ -e "$note" ] && [ ! -f "$note" ] && continue
    src=/dev/null
    if [ -f "$note" ]; then
      [ -r "$note" ] || continue
      raw=""
      if ! { LC_ALL=C IFS= read -r -d '' raw <"$note"; } 2>/dev/null; then
        # No NUL byte in $note; jq decodes strict RFC 3629 UTF-8 and replaces any invalid
        # sequence with U+FFFD, so round-tripping matches byte-for-byte iff $note is UTF-8.
        decoded=$(LC_ALL=C jq -jRs '. + "x"' <"$note" 2>/dev/null) || continue
        [ "${raw}x" = "$decoded" ] && src=$note
      fi
    fi
    # Strict RFC 8259 check (jq accepts leading zeroes and BOM) and lone-surrogate preservation
    # (jq errors on lone high surrogates and replaces lone low surrogates with U+FFFD).
    body=$({ jq -rRs '
      def strict_json:
        [match("([ \\t\\r\\n]+|[{}\\[\\]:,]|\"(?:[^\"\\\\\\x00-\\x1f]|\\\\(?:[\"\\\\/bfnrt]|u[0-9a-fA-F]{4}))*\"|[^ \\t\\r\\n{}\\[\\]:,\"]+)"; "g")] as $t
        | (($t | map(.length) | add // 0) == length)
          and ($t | all(.string | test("^[ \\t\\r\\n{}\\[\\]:,\"]|^(?:true|false|null|-?(?:0|[1-9][0-9]*)(?:\\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)$")));
      def protect($s):
        gsub("(?<s>\"(?:[^\"\\\\]|\\\\.)*\")";
          .s | gsub("(?<p>\\\\u[dD][89abAB][0-9a-fA-F]{2}\\\\u[dD][cdefCDEF][0-9a-fA-F]{2})|\\\\u(?<h>[dD][89abABcdefCDEF][0-9a-fA-F]{2})|(?<e>\\\\.)";
            if .h then $s + .h else .p // .e end));
      if strict_json then
        (([scan("\\\\u0001")] | length) + 1) as $n
        | ("\\u0001" * $n) as $s | ("\\\\u0001" * $n) as $re
        | (protect($s) | try fromjson catch null)
        | if type == "object" then
            if .dontShow == true then empty
            else (.dontShow = true | tojson
              | gsub("(?<p>" + $re + "(?<h>[0-9a-fA-F]{4}))|(?<e>\\\\.)";
                  if .h then "\\u" + .h else .e end)) end
          else "{\"dontShow\":true}" end
      else "{\"dontShow\":true}" end' <"$src"; } 2>/dev/null) || continue
    [ -n "$body" ] || continue
    tmp=$(mktemp "$tui/.go-upsell.XXXXXX" 2>/dev/null) || continue
    # Write in a subshell with SIGXFSZ ignored so an RLIMIT_FSIZE cap cannot kill the launcher.
    if ( trap '' XFSZ 2>/dev/null; printf '%s\n' "$body" >"$tmp" ) 2>/dev/null \
        && mv -f -- "$tmp" "$note" 2>/dev/null; then
      :
    else
      rm -f -- "$tmp" 2>/dev/null || true
    fi
  done
  # The pane does not inherit the adapter's fallback PATH, and may inherit another account's OPENCODE_DB.
  sq="'"; carry=""
  [ -z "${3:-}" ] || carry=$(printf "python3 -I -c '%s' %s %s %s -- " "$CARRY_PY" \
      "'${REPO//$sq/$sq\\$sq$sq}'" "'${3//$sq/$sq\\$sq$sq}'" "'${binary//$sq/$sq\\$sq$sq}'")
  db_env="-u OPENCODE_DB"
  [ -n "$ACCOUNT" ] && db_env="OPENCODE_DB=$OPENCODE_DB"
  printf 'env %s %spython3 %q --harness opencode -- env OPENCODE_DISABLE_AUTOUPDATE=1 %s %s%s %s--standalone --auto\n' \
      "$db_env" "$carry" "$REPO/tools/idle-compact.py" "$OWN_RULES_OFF" "$rules" "'${binary//$sq/$sq\\$sq$sq}'" "$resume" ;;
variants)
  [ $# -ge 1 ] || { echo "opencode.sh variants needs <model>" >&2; exit 2; }
  turn_variants "$1"; echo ;;
usage)
  # No login is a failed probe, not a missing meter: without one an unauthenticated provider
  # would read as a neutral 1.0 provider and be picked ahead of logged-in ones, only for
  # the turn to fail authentication.  usage.py prefers an error over none, and asks the
  # harness's `auth` verb -- what puts `no login` on the menu row -- only when the probe
  # ran and said something.  MiMo's plan has a meter, read below; OpenCode reads no other
  # provider's, so a logged-in one is [usage] none and stays neutral.
  # Named accounts (measured on OpenCode 2.4.3, 1 Dec 2026, sealed box, loopback provider,
  # dummy keys: a stored credential beats env/config keys, and calling without `--standalone`
  # binds the shared service to that DB for later callers) read `opencode-<account>.db` alone
  # (`--standalone`); MiMo asks the console with its stored key, never the shared browser/CLI.
  p=${PROVIDERS%% *}
  if [ "$p" != mimo ]; then
    if [ -z "$p" ]; then why="unknown: no provider named in AGENTKIT_PROVIDER"
    else
      logged_in "$p"; rc=$?
      if [ "$rc" -eq 0 ]; then
        printf '{"provider":%s,"meters":[],"error":null,"none":%s}\n' "$(json_str "$p")" "$(json_str "no meter: OpenCode reads none for $p")"; exit 0
      elif [ -n "$ACCOUNT" ]; then
        [ "$rc" -eq 2 ] && why="unknown: could not read credentials from $OPENCODE_DB" || why="unknown: no login for $p in $OPENCODE_DB"
      else why="unknown: no login for $p; run opencode auth login $p"; fi
    fi
    printf '{"provider":%s,"meters":[],"error":%s}\n' "$(json_str "$p")" "$(json_str "$why")"; exit 0
  fi
  if [ -n "$ACCOUNT" ]; then
    key=$(stored_key mimo); rc=$?
    if [ "$rc" -ne 0 ]; then
      [ "$rc" -eq 2 ] && why="could not read credentials from $OPENCODE_DB" || why="no login for mimo in $OPENCODE_DB"
      printf '{"provider":"mimo","meters":[],"error":%s}\n' "$(json_str "unknown: $why")"; exit 0
    fi
  else
  have_key mimo; rc=$?
  if [ "$rc" -ne 0 ]; then
    if [ "$rc" -eq 2 ]; then why="could not be checked without jq"
    else why="is missing"; fi
    printf '{"provider":"mimo","meters":[],"error":"unknown: no provider key (%s); run opencode auth login"}\n' \
      "$why"
    exit 0
  fi
  fi
  # The key is configured: the plan meter is the figures the console's own
  # plan-manage page draws.  That page is a static bundle whose request helper
  # prefixes every call with /api/v1, and the two calls behind its plan figures
  # are GET tokenPlan/usage and GET tokenPlan/detail, answered only with the
  # Xiaomi web login -- the provider key gets 401.  usage carries the plan's
  # items as {name, used, limit, percent}, percent a 0-1 fraction, across
  # data.usage (plan_total_token, compensation_total_token) and data.monthUsage
  # (month_total_token); detail carries the plan's currentPeriodEnd as UTC
  # "YYYY-MM-DD HH:mm:ss".  (Envelope and field names verified 2026-09-22
  # against the live API's own answers and the bundle it serves.)
  # Three sources are tried in order -- the shared browser's login, the mimo
  # CLI, the provider key against the same two calls -- and the first
  # meter or confirmed plan expiry wins.  Only when every source was tried and none
  # answered does the verb fall to none with the reason, naming each source
  # and what it said, so [usage] none keeps the logged-in provider neutral
  # instead of unknown like a failed probe.  The caller's probe timeout
  # is 30s: past 20s the sources still untried are noted, not tried, so a slow
  # console still answers neutral instead of timing the probe out -- which would
  # read the provider unknown, the outcome the none exists to prevent.
  API="https://platform.xiaomimimo.com/api/v1"
  CONSOLE="https://platform.xiaomimimo.com/console/plan-manage"
  HOST="platform.xiaomimimo.com"
  notes=""; login_missing=0
  note() { notes="${notes:+$notes; }$1"; }
  # Decode before Bash drops NULs or jq accepts non-JSON numbers as data.
  # curl appends the HTTP status. The tab passes the original bodies through
  # because JSON.parse loses duplicate fields before we can reject them.
  response_json() {
    python3 -IS -c '
import json, sys
from decimal import Decimal, InvalidOperation

def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj

def successful(text):
    # Check the code exactly, then pass the original JSON through. Even an
    # unused limit can be too large to re-encode as a float.
    try:
        reply = json.loads(text, object_pairs_hook=unique, parse_constant=int,
                           parse_int=Decimal, parse_float=Decimal)
    except (TypeError, ValueError, RecursionError, InvalidOperation):
        return None
    code = reply.get("code") if isinstance(reply, dict) else None
    if isinstance(code, Decimal) and code.is_zero():
        return text

raw = sys.stdin.buffer.read()
try:
    if sys.argv[1] == "curl":
        raw, _, status = raw.rstrip(b"\n").rpartition(b"\n")
        if status != b"200":
            print(status.decode("ascii") if status.isdigit() else "000")
            sys.exit()
        data = successful(raw.decode())
    else:
        bridge = json.JSONDecoder(object_pairs_hook=unique, parse_constant=int)
        data = bridge.decode(raw.decode())
        if isinstance(data, str):
            data = bridge.decode(data)
        if isinstance(data, dict) and data.get("ok") is True:
            for field in ("usage", "detail"):
                data[field] = successful(data.get(field))
    print(json.dumps(data, allow_nan=False))
except (ValueError, RecursionError):
    print("null")
' "$1"
  }
  # A plan can change without any counters. Keep it while trying the other
  # meter sources. Confirmed expiry settles both, even mid-month.
  reading='{"provider":"mimo","meters":[],"error":null}'
  tokenplan() {
    local result
    result=$(TZ=UTC jq -ce --argjson reading "$reading" '
      def plan:
        strings | select(test("^[[:print:]]+\\z") and test("[^\\s\\p{Default_Ignorable_Code_Point}\\p{M}]"))
        | gsub("^\\s+|\\s+$"; "") | select(ascii_downcase != "unknown") | {plan:.};
      # The API never names the period start, so only the month counter
      # has an exact window. Plan and compensation use a nominal 30 days.
      def meters($p):
        (.usage | fromjson | .data | objects) as $d
        | ((($p.currentPeriodEnd // "") | sub(" "; "T") | . + "Z")
           | try fromdateiso8601 catch null) as $r
        | select(($r | type) == "number" and $r > 0)
        | (try (now | gmtime | .[0:2] as [$y,$m0] | ($m0 + 1) as $mo
               | (if $mo == 12 then [$y+1,1] else [$y,$mo+1] end) as [$ny,$nm]
               | {e: ("\($ny)-\($nm)-01" | strptime("%Y-%m-%d") | mktime),
                  s: ("\($y)-\($mo)-01" | strptime("%Y-%m-%d") | mktime)})
             catch null
           | select(. != null and .e > .s and .e > 0)) as $m
        | [(($d.usage.items // []) + ($d.monthUsage.items // []))[]]
        | map(select((.name | type) == "string" and (.percent | type) == "number")
              | {name: (.name | sub("_total_token$"; "")),
                 used: (((.percent * 1000 | round) / 10)
                        | if . < 0 then 0 elif . > 100 then 100 else . end)}
              | .resets_at = (if .name == "month" and $m != null then $m.e
                              else ($r | floor) end)
              | .window_secs = (if .name == "month" and $m != null then ($m.e - $m.s)
                                else 2592000 end));
      (.detail | strings | fromjson | .data | objects) as $p
      | if $p.expired == true then
          $reading + {plan:null, meters:[], none:"no meter: MiMo plan expired"}
        else
          $reading + {meters: ((try meters($p)) // [])}
            + (($p.planName | plan) // ($p.planCode | plan) // {})
        end
      | if ($p.expired | type) == "boolean" then .expired = $p.expired else del(.expired) end' <<<"$1" 2>/dev/null) || return
    reading=$result
    jq -ce 'select(.none or (.meters | length > 0))' <<<"$reading" && exit 0
  }
  # plan_probe <header>: the console's two calls with that header, each via a fresh pipe so
  # nothing of the key lands on disk or in curl's argv and the second call still reads it
  # (named accounts pass `-q` first so `.curlrc` cannot persist the key; usual login keeps `.curlrc`
  # for settings such as proxies while overriding verbose/trace and, where curl supports it,
  # `--libcurl` diagnostics).
  plan_probe() {
    local flags=(-q) usage_flags=(--no-fail --no-fail-with-body) ubody body rc call
    [ -n "$ACCOUNT" ] || flags=(--no-verbose --libcurl /dev/null)
    probe_call() {
      local args=("${flags[@]}" -s -m 8)
      # Let curl report transfer failures separately from the usage HTTP status.
      if [ -z "$ACCOUNT" ] && [ "$call" = usage ]; then
        args+=("${usage_flags[@]}")
      fi
      curl "${args[@]}" -w $'\n%{http_code}' "$API/tokenPlan/$call" \
        -H @<(printf '%s\n' "$1") 2>/dev/null | response_json curl
    }
    for call in usage detail; do
      body=$(probe_call "$1")
      rc=$?
      # Only drop options curl rejects before connecting, even with no curlrc.
      if [ "$rc" -eq 2 ] && [ "${flags[1]:-}" = --libcurl ] \
          && ! curl -q --libcurl /dev/null --version >/dev/null 2>&1; then
        flags=(--no-verbose)
        body=$(probe_call "$1")
        rc=$?
      fi
      if [ "$rc" -eq 2 ] && [ -z "$ACCOUNT" ] && [ "$call" = usage ] \
          && ! curl -q --no-fail-with-body --version >/dev/null 2>&1; then
        usage_flags=(--no-fail)
        body=$(probe_call "$1")
        rc=$?
      fi
      [ "$rc" -eq 0 ] || body=000
      if [ "$call" = usage ] && [ "$body" = 403 ]; then
        ubody=null
        continue
      fi
      case "$body" in
        000) note "console API unreachable from the provider key"; return ;;
        401|403) note "provider key refused (HTTP $body)"; return ;;
        [0-9][0-9][0-9]) note "provider key: plan $call HTTP $body"; return ;;
      esac
      [ "$call" != usage ] || ubody=$body
    done
    tokenplan "{\"usage\":$ubody,\"detail\":$body}"
    note "provider key answered no usage items"
  }
  # First the shared browser's login, replaying the plan page's own calls as its
  # own fetch in a tab on the console page.  Chromium keeps its cookie values
  # AES-encrypted in its store, which no adapter call can decrypt -- the page's
  # own fetch is the read that carries the login, and no cookie of it is ever
  # read out.  The remembered tab is reused across probes; one that went away is
  # recreated over CDP (bridge `open` would steal the owner's focus), and one a
  # login elsewhere left behind is moved to the console in place.  Whatever the
  # tab answers short of meters is a note, never an error: only a missing
  # provider key fails this probe.
  if [ -z "$ACCOUNT" ]; then
  BRIDGE_DIR="$HOME/.local/share/browser-bridge"
  BRIDGE_PY="$BRIDGE_DIR/bridge.py"; BRIDGE_VENV="$BRIDGE_DIR/venv/bin/python"
  SESS="agentkit-mimo-usage"
  bexec=""; command -v timeout >/dev/null && bexec="timeout -k 1"
  # bridge_eval <js> [by]: one eval, cut off after 6s or at second <by> of the
  # probe, whichever comes first, and never started once <by> is past.
  bridge_eval() {
    left=$(( ${2:-99} - SECONDS )); [ "$left" -le 6 ] || left=6
    [ "$left" -gt 0 ] || return 1
    BRIDGE_SESSION="$SESS" ${bexec:+$bexec $left} "$BRIDGE_VENV" "$BRIDGE_PY" eval "$1" 2>/dev/null
  }
  # If detail also fails, keep the usage refusal so a detail 401 cannot retry the pair.
  JS="(async () => { \
    const page = location.protocol && location.protocol !== 'https:' ? location.protocol + '//' + location.host : location.host; \
    const result = {ok: true, host: page}; \
    let refusal; \
    try { \
      for (const stage of ['usage', 'detail']) { \
        const r = await fetch('/api/v1/tokenPlan/' + stage, {credentials: 'include'}); \
        const u = r.url ? new URL(r.url) : null; \
        const from = u ? (u.protocol === 'https:' ? u.host : u.protocol + '//' + u.host) : page; \
        const host = page !== '$HOST' ? page : from; \
        if (host !== '$HOST') \
          return JSON.stringify({ok: false, stage, http: r.status, host}); \
        if (stage === 'usage' && r.status === 403) { \
          await r.arrayBuffer(); \
          refusal = {ok: false, stage, http: r.status, host}; \
          continue; \
        } \
        let body, code; \
        try { \
          body = new TextDecoder('utf-8', {fatal:true, ignoreBOM:true}).decode(await r.arrayBuffer()); \
          code = JSON.parse(body).code; \
        } catch {} \
        if (r.status !== 200 || code !== 0) \
          return JSON.stringify(refusal || {ok: false, stage, http: r.status, code, host}); \
        result[stage] = body; \
      } \
      return JSON.stringify(result); \
    } catch { return JSON.stringify({ok: false, stage: 'fetch', host: page}); } \
  })()"
  fetch_payload() {  # [by]: one fetch round in the remembered tab, as JSON or empty
    payload=$(bridge_eval "$JS" "${1:-}" | response_json bridge) || payload=""
    case "$payload" in '{'*) ;; *) payload="";; esac
  }
  if [ ! -x "$BRIDGE_VENV" ] || [ ! -f "$BRIDGE_PY" ]; then
    note "browser bridge not installed"
  else
    fetch_payload
    if [ -z "$payload" ]; then
      # No answer: the remembered tab is gone, or there never was one.  Start
      # clean over CDP, then fetch twice: a fresh tab may still be navigating
      # when the first round lands, and its redirect destroys that round.
      rm -f "$BRIDGE_DIR/selections/$SESS.json" 2>/dev/null
      port=${BROWSER_BRIDGE_CDP_PORT:-$(jq -r '.cdp_port // empty' \
        "$BRIDGE_DIR/runtime.json" 2>/dev/null || true)}
      target=$(curl -s -m 5 -X PUT \
        "http://127.0.0.1:${port:-9222}/json/new?$CONSOLE" 2>/dev/null \
        | jq -r '.id // empty' 2>/dev/null || true)
      if [ -n "$target" ] && mkdir -p "$BRIDGE_DIR/selections" 2>/dev/null \
          && printf '{"target_id":"%s"}' "$target" \
            >"$BRIDGE_DIR/selections/$SESS.json" 2>/dev/null; then
        fetch_payload
        [ -n "$payload" ] || fetch_payload
      fi
    fi
    # A 401 on the console's own host is its session lapsed: the console keeps a
    # short-lived one and the remembered tab never reloads, while the Xiaomi
    # account login behind it outlasts both, so one page load of the console
    # signs in again by itself.  The tab is sent there once -- its old page
    # marked, so that page is never taken for the new one -- polled until it
    # settles back on the console, 8s at most, and fetched again: only that
    # round can say the login is missing.  The renewal counts toward the probe
    # budget, and one still settling past it is left to finish for the next probe.
    renewed=0
    if [ "$SECONDS" -lt 20 ] \
        && [ "$(printf '%s' "$payload" | jq -r '"\(.host) \(.http)"' 2>/dev/null)" = "$HOST 401" ]; then
      settle=$((SECONDS + 8)); [ "$settle" -le 20 ] || settle=20; page=""
      bridge_eval "window.akRenew = 1, location.href = '$CONSOLE'" "$settle" >/dev/null 2>&1 || true
      while [ "$page" != "$HOST complete" ] && [ "$SECONDS" -lt "$settle" ]; do
        sleep 0.5
        page=$(bridge_eval "window.akRenew ? '' : location.host + ' ' + document.readyState" \
          "$settle" | jq -r . 2>/dev/null || true)
      done
      [ "$SECONDS" -lt 20 ] && { fetch_payload 20; renewed=1; }
    fi
    if [ -n "$payload" ] && printf '%s' "$payload" | jq -e --arg host "$HOST" '.ok == true and .host == $host' >/dev/null 2>&1; then
      tokenplan "$payload"
      note "browser session answered no usage items"
    elif [ -z "$payload" ]; then
      note "browser bridge unreachable"
    else
      http=$(printf '%s' "$payload" | jq -r '.http // empty' 2>/dev/null || true)
      stage=$(printf '%s' "$payload" | jq -r '.stage // empty' 2>/dev/null || true)
      if ! printf '%s' "$payload" | jq -e --arg host "$HOST" '.host == $host' >/dev/null 2>&1; then
        bridge_eval "location.href='$CONSOLE'" 20 >/dev/null 2>&1 || true
        note "browser has no Xiaomi login"; login_missing=1
      elif [ "$http" = 401 ] && [ "$renewed" = 0 ]; then
        note "browser session expired, renewal unfinished (probe budget)"
      elif [ "$http" = 401 ]; then
        note "browser session refused (HTTP 401)"; login_missing=1
      elif [ "$stage" = fetch ]; then
        note "console API unreachable from the browser session"
      elif [ "$http" = 200 ]; then
        code=$(printf '%s' "$payload" | jq -r '.code // empty' 2>/dev/null || true)
        note "browser session: plan ${stage:-usage} answered code ${code:-?}"
      else
        note "browser session: plan ${stage:-usage} HTTP ${http:-000}"
      fi
    fi
  fi
  # Then the mimo CLI, where one is installed.  Upstream keeps no plan meter --
  # `account` is the login and `stats` counts the local sessions -- so only the
  # adapter's own meter shape is accepted here, and anything else the CLI says
  # is passed over, never trusted as the plan.
  if [ "${SECONDS:-0}" -ge 20 ]; then
    note "mimo CLI untested (probe budget)"
  elif command -v mimo >/dev/null; then
    mexec="mimo"; command -v timeout >/dev/null && mexec="timeout -k 1 5 mimo"
    mmeters=""
    for sub in usage status; do
      mout=$($mexec $sub 2>/dev/null || true)
      [ -n "$mout" ] || continue
      mmeters=$(printf '%s' "$mout" | jq -c '
        .meters
        | map(select(((.name // "") | type) == "string"
            and ((.used | type) == "number") and .used >= 0 and .used <= 100
            and ((.resets_at | type) == "number")
            and ((.window_secs | type) == "number")))
        | select(length > 0)' 2>/dev/null || true)
      [ -n "$mmeters" ] && break
    done
    if [ -n "$mmeters" ]; then
      jq -c --argjson meters "$mmeters" '.meters = $meters' <<<"$reading"
      exit 0
    fi
    note "mimo CLI answered no plan meter"
  else
    note "mimo CLI not installed"
  fi
  fi
  # Last the provider key against the same two console calls, in case the API
  # ever accepts it; today it answers 401, which only the browser login satisfies.
  # The key travels in a pipe, never a file: nothing of it can be left behind.
  if [ "${SECONDS:-0}" -ge 20 ]; then
    note "provider key untested (probe budget)"
  elif ! command -v curl >/dev/null; then note "provider key untested (curl missing)"
  else
    [ -n "$ACCOUNT" ] || key=$(config_key mimo)
    if [ -z "$key" ]; then note "provider key unreadable"
    else
      plan_probe "Authorization: Bearer $key"
    fi
  fi
  # Every source was tried and none answered a meter.  The reason names each
  # source and what it said; where the missing piece is the login it says
  # exactly where to go, because the meter appears on the next probe after it.
  why="no meter: $notes"
  if [ "$login_missing" = 1 ]; then
    why="$why; log into $CONSOLE in the shared browser (\`ak browser login\` prints its address)"
  fi
  jq -c --arg n "$why" '.none = $n' <<<"$reading" ;;
install)
  if program opencode; then echo "opencode: already installed ($(opencode --version 2>/dev/null | head -1))"; exit 0; fi
  command -v curl >/dev/null || { echo "opencode.sh install: curl is required" >&2; exit 2; }
  curl -fsSL https://opencode.ai/v2/install | bash ;;   # v2: the v1 channel's latest rejects --standalone
login)
  # The provider named, through OpenCode's own login for it, its sign-in where it has one; none
  # named is OpenCode's own list of every provider it can log in to.
  program opencode || { echo "opencode.sh login: opencode is not installed" >&2; exit 2; }
  p=${PROVIDERS%% *}
  if [ "${1:-}" != again ]; then
    logged_in "$p"; rc=$?
    [ "$rc" -eq 0 ] && { echo "opencode: already logged in${p:+ to $p}"; exit 0; }
    [ -n "$ACCOUNT" ] && [ "$rc" -eq 2 ] && { echo "opencode: could not read credentials from $OPENCODE_DB" >&2; exit 2; }
  fi
  [ -t 0 ] || { [ -n "$ACCOUNT" ] \
    && echo "opencode: account $ACCOUNT is not logged in${p:+ to $p}; a terminal is required" >&2 \
    || echo "opencode: not logged in${p:+ to $p}; run \`opencode auth login${p:+ $p}\` in a terminal" >&2; exit 1; }
  # A list that does not answer cannot say the provider takes only a key: no login rather
  # than the key prompt for a provider offered as a sign-in.
  method=""
  [ -z "$p" ] || method=$(ask integration.list "{id, method: $SIGN_IN}" \
    | jq -er --arg p "$p" '[.[] | select(.id == $p) | .method][0] // ""') || {
    echo "opencode: OpenCode did not list how $p signs in; no login started" >&2; exit 1; }
  if [ -n "$p" ] && [ -n "${AGENTKIT_FORBID_EMAILS:-}" ]; then
    # Made in a database of its own, then imported, which leaves the active login active (2.6.6).
    # Only the switch replaces it, checked under the lock every login of the provider takes; one
    # refused is taken out again.
    REPO=$(repo_dir) && REPO=${REPO%$'\n'x} || exit 1
    stage=$(mktemp -d "${TMPDIR:-/tmp}/opencode-login.XXXXXX") || exit 1
    trap 'rm -rf -- "$stage"' EXIT
    OPENCODE_DB="$stage/opencode.db" opencode auth login --standalone ${method:+--method "$method"} "$p" || exit $?
    made=$(OPENCODE_DB="$stage/opencode.db" opencode auth export --standalone 2>/dev/null \
      | jq -ce --arg p "$p" 'map(select(.integrationID == $p and .active == true)) | select(length == 1)') \
      || { echo "opencode: no login for $p was made" >&2; exit 1; }
    key=$(jq -r '.[0].value | select(.type == "key") | .key' <<<"$made") || exit 1
    id=$(jq -r '.[0].id' <<<"$made") || exit 1
    set -- opencode auth switch ${ACCOUNT:+--standalone} "$p" "$id"
    [ -z "$key" ] || { name=$(key_name "$key") && set -- python3 -I "$REPO/tools/stage_login.py" run-checked opencode "$name" -- "$@"; } || exit 1
    opencode auth import ${ACCOUNT:+--standalone} <<<"$made" || exit 1
    "$@" >/dev/null || { opencode auth logout ${ACCOUNT:+--standalone} "$p" "$id" >/dev/null; exit 1; }
    exit 0
  fi
  opencode auth login ${ACCOUNT:+--standalone} ${method:+--method "$method"} ${p:+"$p"} ;;
logout)
  # 2.0.24 asks which credential, on a terminal, where none is named
  p=${PROVIDERS%% *}
  [ -n "$p" ] || exit 0
  [ -n "$ACCOUNT" ] && [ ! -e "$DATADIR/$OPENCODE_DB" ] && exit 0
  listed=$(opencode auth list --standalone --format json) || exit 1
  ids=$(jq -r --arg p "$p" '.[] | select(.id == $p) | .connections[]
          | select(.type == "credential") | .id' <<<"$listed") || exit 1
  for id in $ids; do opencode auth logout --standalone "$p" "$id" || exit 1; done ;;
login-end)
  # The same key is the same account, so ak tells by this that one is added twice
  # (`logins.duplicate_of`).  The owner, 8 Dec 2026: "Make sure every account can always only be
  # added once and never twice".
  p=${PROVIDERS%% *}; name=null
  key=$(sent_key "$p"); rc=$?
  [ $rc -ne 2 ] || { echo "opencode: could not read the login${p:+ for $p}" >&2; exit 1; }
  [ $rc -ne 0 ] || { name=$(key_name "$key") && name=$(json_str "$name"); } || exit 1
  printf '{"email":%s,"ends":null,"plan":null}\n' "$name" ;;
forget)
  [ -n "$ACCOUNT" ] || { echo "opencode.sh forget: the usual login is never forgotten" >&2; exit 2; }
  rm -f -- "$DATADIR/$OPENCODE_DB" "$DATADIR/$OPENCODE_DB-wal" "$DATADIR/$OPENCODE_DB-shm" ;;
auth)
  # Can a headless turn authenticate right now?  Exit 0 and say so, or exit 1 with one line
  # saying why not; anything else is no answer, and the caller carries on as before.  The
  # key is the whole answer -- a file holding only a blank is not a login, and one that is
  # not JSON at all is a `no` and never a login nobody looked inside.  `seat` asks about
  # the interactive login, which on OpenCode is the same key a headless turn uses -- there
  # is no second credential here to tell apart -- so it is accepted and ignored.  Each
  # provider named must have its own: a DeepSeek key cannot run a `zai/` turn.
  set -f; set -- $PROVIDERS; set +f; [ $# -gt 0 ] || set -- ""
  said=""
  for p in "$@"; do
    if [ -n "$ACCOUNT" ]; then
      store_key "$p"; rc=$?
      [ $rc -eq 0 ] && { said="${said:+$said; }a login for ${p:-a provider} is saved in $OPENCODE_DB"; continue; }
      [ $rc -eq 2 ] && { echo "opencode: could not read credentials from $OPENCODE_DB" >&2; exit 2; }
      echo "opencode: no login for ${p:-any provider} in $OPENCODE_DB" >&2; exit 1
    fi
    have_key "$p"; rc=$?
    if [ $rc -eq 0 ]; then said="${said:+$said; }a key for ${p:-a provider} is configured in $CFG"
    elif store_key "$p"; then said="${said:+$said; }a login for ${p:-a provider} is saved in the auth store"
    elif own_login "$p"; then said="${said:+$said; }OpenCode runs $p with no login"
    elif [ $? -eq 2 ]; then
      echo "opencode: provider discovery unavailable${p:+ for $p}" >&2; exit 2
    elif [ $rc -eq 2 ]; then echo "opencode: $CFG cannot be read without jq" >&2; exit 2
    else echo "opencode: no login for ${p:-any provider}; run \`opencode auth login${p:+ $p}\`" >&2; exit 1
    fi
  done
  echo "opencode: $said"
  exit 0 ;;
lend)
  # The config, with the key of each provider's active login OpenCode saved itself (`auth
  # export`, 2.2.0) as the `apiKey` of the entry OpenCode reads for it (see config_key) where
  # that sets none or a blank one; a saved OAuth login holds no key.  Each provider named needs
  # a key in the copy, or no login at all, as `auth` reads it.  OpenCode merges every other
  # config document it lists over this one (`config.get`, each already parsed: opencode.jsonc,
  # $OPENCODE_CONFIG, a remote one), and that merge is not re-created here: where another names
  # a provider, the copy could log in as another login than OpenCode does, so none is lent, nor
  # where OpenCode answers no one list of them.  A document with no path bash can hold (a remote
  # one, one with a NUL) is never the config.  Keys never leave jq and these pipes.
  [ $# -ge 1 ] || { echo "opencode.sh lend needs <home>" >&2; exit 2; }
  command -v jq >/dev/null || { echo "opencode.sh lend: jq is required" >&2; exit 2; }
  set +a; unset dst_data creds saved copy
  home=$1 cfg=$CFG; [ -r "$cfg" ] || cfg=/dev/null
  if [ -n "$ACCOUNT" ]; then
    # Named `lend <home> own` ("All should work the same way with ak.", owner, 26 Nov 2026;
    # "Build all four", 7 Dec 2026): a named account's turns read `opencode-<account>.db`, never
    # a config key, so OpenCode itself writes the lent database (measured on OpenCode 2.4.5,
    # 7 Dec 2026, sealed box, no network/tty: `OPENCODE_DB=opencode-ab12cd.db opencode auth
    # import --standalone`, given one exported credential on stdin, exited 0, left
    # `<data folder>/opencode-ab12cd.db` mode 0600, round-tripped via `auth export` while the
    # usual DB stayed `[]`, and refused a row without `id`).  A first attempt failed five reviews
    # on 7 and 8 Dec 2026 resolving `<home>` and staging, publishing and rolling back itself;
    # `ak lend` already lends into a folder of its own and removes it on failure, so this
    # resolves nothing, stages nothing and rolls nothing back.  Config goes through `tools/lend.py`
    # first so it refuses the caller's own HOME before `auth import` runs.  Keys are never in an
    # argv or a file ak writes; between one export (checked before writing) and import they stay in
    # an unexported shell variable, as the usual login's `lend` holds them.
    case "$home" in /*) ;; *) home="$PWD/$home" ;; esac
    dst_data="$home/.local/share"
    plain_path "$dst_data" || { echo "opencode: lend target $home refused; its data folder must be a plain absolute path (no . or .. components, printable ASCII only)" >&2; exit 2; }
    [ ! -e "$dst_data/opencode" ] && [ ! -L "$dst_data/opencode" ] || { echo "opencode: $dst_data/opencode already exists; lend into a HOME holding no login" >&2; exit 2; }
  fi
  named=$(opencode api --standalone config.get 2>/dev/null | jq -rs 'if map(type) == ["array"]
      then .[0] else error end | map(select(.type == "document"
        and ((.info.providers // {}) + (.info.provider // {}) | length > 0))
      | (.path | strings | select(test("\u0000") | not)) // "") | @sh' 2>/dev/null) || {
    echo "opencode: OpenCode did not list the config documents it merges; no login lent" >&2; exit 1; }
  eval "set -- $named"
  for doc; do
    [ "$doc" -ef "$CFG" ] && continue
    [ -n "$doc" ] && printf -v doc %q "$doc" || doc="a document with no path"
    echo "opencode: $doc names a provider OpenCode merges over $CFG; no login lent" >&2; exit 1
  done
  if [ -n "$ACCOUNT" ]; then
    set -f; set -- $PROVIDERS; set +f
    creds=$(program opencode && opencode auth export --standalone 2>/dev/null | jq -ces --args '
        if length == 1 and (.[0] | type == "array") and all(.[0][]; type == "object") then .[0] else error end
        | [.[] | select(.active == true and (.integrationID | type == "string" and length > 0)
            and (.value | type == "object") and .value.type == "key"
            and (.value.key | type == "string") and (.value.key | test("[^[:space:]\ufeff]"))
            and ($ARGS.positional == [] or (.integrationID | IN($ARGS.positional[]))))]
        | ([.[].integrationID] as $have | select(
            if $ARGS.positional == [] then length > 0 else all($ARGS.positional[]; IN($have[])) end))' -- "$@" 2>/dev/null) || {
      echo "opencode: no active key${PROVIDERS:+ for $PROVIDERS} in $OPENCODE_DB to lend" >&2; exit 1; }
    copy=$(jq -sc 'if length == 0 then {} elif length == 1 and (.[0] | type == "object") then .[0] else error end
        | del((.provider, .providers) | objects | .[] | objects | (.options, .settings) | objects | .apiKey)' 2>/dev/null <"$cfg") || {
      echo "opencode: $CFG cannot be read as JSON" >&2; exit 1; }
    printf '{"ends": null, "login": %s}' "$copy" | python3 \
      "$(dirname -- "${BASH_SOURCE[0]}")/../tools/lend.py" "$home" .config/opencode/opencode.json || exit $?
    printf '%s\n' "$creds" | XDG_DATA_HOME="$dst_data" opencode auth import --standalone >/dev/null 2>&1 &&
      [ -f "$dst_data/opencode/$OPENCODE_DB" ] && [ ! -L "$dst_data/opencode/$OPENCODE_DB" ] || {
      echo "opencode: could not import credentials into $dst_data/opencode/$OPENCODE_DB" >&2; exit 2; }
    exit 0
  fi
  saved=$(program opencode && opencode auth export --standalone 2>/dev/null)
  copy=$(printf '%s' "$saved" | jq -Rsc --slurpfile cfg "$cfg" 'reduce (fromjson? | .[]?
      | select(.active and .value.type == "key" and (.value.key | strings | test("[^[:space:]]"))))
      as $c ($cfg[0] // {}; (if .providers[$c.integrationID] then
          ["providers", $c.integrationID, "settings", "apiKey"]
        else ["provider", $c.integrationID, "options", "apiKey"] end) as $at
      | setpath($at; (getpath($at) | strings | select(test("[^[:space:]]"))) // $c.value.key))' \
      2>/dev/null) || {
    echo "opencode: $CFG cannot be read as JSON" >&2; exit 1; }
  set -f; set -- $PROVIDERS; set +f; [ $# -gt 0 ] || set -- ""
  for p in "$@"; do
    printf '%s' "$copy" | config_key "$p" /dev/stdin >/dev/null || own_login "$p" || {
      echo "opencode: no key${p:+ for $p} in $CFG or saved by OpenCode to lend;" \
           "run \`opencode auth login${p:+ $p}\`" >&2; exit 1; }
  done
  printf '{"ends": null, "login": %s}' "$copy" | python3 \
    "$(dirname -- "${BASH_SOURCE[0]}")/../tools/lend.py" "$home" .config/opencode/opencode.json ;;
hooks)
  # OpenCode 2.0.13 takes its hooks as a plugin, and this harness's plugin is installed per
  # launch: `interactive` names hooks/opencode-seat in OPENCODE_CONFIG_CONTENT, beside the
  # rulebook, so every seat carries that launch's hooks and nothing is written into the
  # user's own ~/.config/opencode.  There is nothing persistent to merge or back up here.
  echo "opencode: hooks are installed per launch by adapters/opencode.sh interactive (the hooks/opencode-seat plugin); nothing to write here" ;;
models)
  # OpenCode's own list of every logged-in provider's models: each `provider/model` under the
  # name OpenCode gives it, its variants its efforts (turn_variants), `none` for one with none.
  # A `mimo/` model's are left unsaid for the [catalog] table to give: its variants never reach
  # MiMo's API, whose one control is the thinking switch turn_variants defines.  An id the table
  # knows takes the table's label.  Not --standalone, whose private server lists no model at
  # all (2.0.24).  A list that fails or says nothing fails: config.catalog decides what stands
  # in, and how long it waits.  Settings, keys among them, never leave jq.
  # Named accounts (measured on OpenCode 2.4.3, 1 Dec 2026, sealed box, loopback provider,
  # dummy keys): `opencode models --standalone` lists `provider/model` ids for that DB's logins
  # beside config's, env's and OpenCode's own (neither DB model when none is stored), while
  # `api model.list` / `provider.list --standalone` list none and non-`--standalone` binds the
  # shared service to that DB; keep only providers with a credential stored in `$OPENCODE_DB`
  # so config/env keys never leak, and pass ids alone to catalog.py.
  if [ -n "$ACCOUNT" ]; then
    set -f; set -- $PROVIDERS; set +f; keep=(); listed=()
    [ $# -gt 0 ] && ids=$(stored_providers "$@") || exit 1
    while IFS= read -r id; do [ -n "$id" ] && keep+=("$id"); done <<<"$ids"
    [ ${#keep[@]} -gt 0 ] && raw=$(opencode models --standalone 2>/dev/null) || exit 1
    while IFS= read -r line; do
      line=${line%$'\r'}; case "$line" in *$'\t'*) continue ;; */*) ;; *) continue ;; esac
      p=${line%%/*}; [ -n "$p" ] && [ -n "${line#*/}" ] || continue
      for w in "${keep[@]}"; do [ "$p" = "$w" ] && { listed+=("$line"); break; }; done
    done <<<"$raw"
    [ ${#listed[@]} -gt 0 ] || exit 1
    exec python3 "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)/tools/catalog.py" opencode "${listed[@]}"
  fi
  listed=$(opencode api model.list 2>/dev/null | jq -r '.data[]? | select(.enabled != false)
        | ["\(.providerID)/\(.id)", .name // .id,
           (if .providerID == "mimo" then ""
            else [.variants[]?.id] | if length == 0 then "none" else join(" ") end end)]
        | join("\t")') && [ -n "$listed" ] || exit 1
  REPO=$(repo_dir) && REPO=${REPO%$'\n'x} && [ -n "$REPO" ] || { echo "opencode.sh: cannot resolve repository" >&2; exit 2; }
  IFS=$'\n'; set -f   # one argument a line
  python3 "$REPO/tools/catalog.py" opencode $listed ;;
providers)
  # Every provider OpenCode can log in to, for `+ add a subscription`: the ones with a login
  # first -- a key in its config, one saved in its auth store or none needed, as `auth` reads
  # them -- each
  # `subscription` where OpenCode prices every one of its models at nothing behind a login (a
  # plan's), `free` where it does with none (its own free ones), and `payg` where it prices one
  # or says nothing of one (MiMo's), which never spends money unasked; then the rest, with no
  # mode, in OpenCode's own order, each taking `sign-in` where OpenCode offers a sign-in to it
  # (SIGN_IN), else `key`.  A list of providers that fails is a failed verb: nothing to offer.
  command -v jq >/dev/null || { echo "opencode: listing providers needs jq" >&2; exit 2; }
  if all=$(ask integration.list "{id, name, takes: (if $SIGN_IN then \"sign-in\" else \"key\" end)}"); then
    saved=$($bound opencode auth list --standalone --format json 2>/dev/null | jq -c '[.[]?.id]')
    keyed=$(jq -c '[(.provider, .providers) | objects | to_entries[]
        | select([.value | .. | objects | .apiKey? | strings | select(length > 0)] != []) | .key]' \
        "$CFG" 2>/dev/null)
    own=$(own_providers)
    costs=$(ask model.list '{id: .providerID, cost}') || costs='[]'
    jq -rn --argjson all "$all" --argjson in "[${keyed:-[]}, ${saved:-[]}, ${own:-[]}]" --argjson costs "$costs" '
      ($in[0] + $in[1]) as $login
      | (reduce ($in | add // [])[] as $p ([]; if index([$p]) then . else . + [$p] end)) as $in
      | ([$all[] | {(.id): .name}] | add // {}) as $names
      | ($in[] | . as $p | [$costs[] | select(.id == $p) | .cost] as $priced
        | [$p, $names[$p] // $p, if ($priced | length) > 0 and all($priced[]; length > 0
            and all(.[]; type == "object" and .input == 0 and .output == 0))
          then (if $login | index([$p]) then "subscription" else "free" end) else "payg" end, ""]),
        ($all[] | select(.id | IN($in[]) | not) | [.id, .name // .id, "", .takes])
      | join("\t")'
  else
    echo "opencode: OpenCode did not list its providers" >&2; exit 1
  fi ;;
*)
  echo "usage: opencode.sh run <model> <effort> <workspace> <prompt-file> <out-dir> [session-id] | opencode.sh usage | opencode.sh interactive <model> <effort> [session-id [new]] | opencode.sh variants <model> | opencode.sh install | opencode.sh login [again] | opencode.sh logout | opencode.sh login-end | opencode.sh forget | opencode.sh lend <home> [own] | opencode.sh auth [seat] | opencode.sh hooks | opencode.sh models | opencode.sh providers" >&2
  exit 2 ;;
esac
