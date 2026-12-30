#!/usr/bin/env bash
# Codex CLI adapter.  run <model> <effort> <workspace> <prompt-file> <out-dir> [session-id]
#                     usage        -> ChatGPT plan, meters and credits left, as JSON; a 401/403
#                                  lets codex renew once (`renew`), recording a still-refused
#                                  token's digest in $REFUSED (cleared on 200) unless codex could
#                                  not ask for another, and, when not `token_revoked`, its age since
#                                  `auth_time` in $LASTED (cleared on 200 once a login outlives it)
#                     reset-status -> usage-limit resets available, with the weekly meter, as JSON
#                     reset        -> spend one usage-limit reset, and print the meter it left
#                     interactive <model> <effort> [session-id [new]] -> the TUI command line,
#                                  for `ak orch`; the id resumes that thread.  `new` -- open the
#                                  next thread under an id of the caller's -- exits 3: the TUI
#                                  has no flag for one, so a Codex seat is given no id at all
#                     install      -> npm i -g @openai/codex, unless codex is already here
#                     login [again] -> the device-code login, unless already logged in; `again`
#                                  or one `auth` says no to signs in afresh over a login that stands
#                     logout       -> `codex logout` of this login alone and its refusal; 0 at
#                                  once where an account's home holds no login
#                     forget       -> a named account's own files removed, its Codex home,
#                                  refusal and learned lifetime: a link in it goes, never what it
#                                  leads to; the usual login is refused
#                     login-end    -> {"email","ends","plan"}: whose the login is, the ChatGPT
#                                  plan its id token names, and `ends` as `auth_time` plus the
#                                  age `usage` recorded in $LASTED (null when either is absent)
#                     lend <home> [own] -> a copy of the login nothing renews, where a turn
#                                  with HOME=<home> reads it, and the epoch second it lapses, if
#                                  it does; `own` puts a named account's where a turn naming that
#                                  account reads it
#                     auth [seat]  -> 0 when a turn can authenticate, 1 and one line why,
#                                  including a refusal `usage` wrote to $REFUSED; `seat` is the
#                                  same login here, and is accepted and ignored; a yes ends
#                                  `; logged in as <email>` where the login says
#                     hooks        -> says where this harness's hooks come from; writes nothing
#                     models       -> one `id<TAB>label<TAB>efforts` line per model it runs:
#                                  `codex debug models`; 1 where that fails
# The model `default`, and an empty one, mean Codex picks its own model: `run` and
# `interactive` then pass no -m at all -- see the note above the `interactive` printf.
# $AGENTKIT_ACCOUNT names one of the provider's `accounts`: every verb then uses that
# subscription's own login, and no other
set -uo pipefail
# bash's `command -v` and `type -P` fall back to a non-executable file on PATH when none can run
program() { [ -x "$(type -P "$1")" ]; }
program codex || PATH="$HOME/.npm-global/bin${PATH:+:$PATH}"   # install.sh's npm prefix puts it here: the fallback when PATH has no answer
TMPD="$HOME/.agentkit/tmp"
# The repository's AGENTS.md is kept out of a worker's turn and a seat (`codex debug
# prompt-input` shows it gone): their rules are the ones ak hands them, a seat's its rulebook
# with the project's AGENTS.md in it (`config.seat_rulebook`).  `run` passes these and
# `interactive` prints them.
OWN_RULES_OFF="-c project_doc_max_bytes=0"
# Codex 0.179.0 reads `daybreak = true` from config.toml, which its TUI writes when someone
# accepts its offer, and then `codex exec` on a model without Daybreak exits 1 in two seconds
# ("Daybreak is unavailable for model ...").  On 21 Dec 2026 that line stopped every builder
# and reviewer on two models at launch for 14 minutes; `-c daybreak=false` ran the same prompt
# on the same model.  The owner: "It should always be the model that which we pick that should
# be used, not something else".  So `run` and `interactive` pin it off, whatever config.toml says.
DAYBREAK_OFF="-c daybreak=false"
# Codex 0.179.0 stands still while it sums up a conversation that fills its window: 30 to 42
# minutes at 16 of one seat's 33 summaries of 20 and 21 Dec 2026.  Its own background compaction,
# which it lists as under development, writes the summary beside the work, and one that fails
# leaves the usual kind to come.  Begun at 75 % of the window, 21 of the 23 of 22 Dec would have
# been ready in time, for 9 % more of them; at Codex's own 65 %, 22, for 28 %.  Seats only: a
# worker seldom fills its window.
BACKGROUND_COMPACTION='features.async_compaction={enabled=true,model_async_compact_threshold_percent=75}'
# An account other than the usual login keeps its login in a Codex home of its own, where
# `CODEX_HOME=~/.codex-<name> codex login` puts it.  Nothing of the usual login -- its auth.json,
# a key exported for it -- ever answers for an account: that would spend the wrong
# subscription, or read its meters as this one's.  A seat on an account hands its Codex home
# to everything it starts, so a call that names no account drops one for the same reason.
case ${CODEX_HOME:-} in "$HOME"/.codex-*) unset CODEX_HOME ;; esac
# The access token ChatGPT refused even after codex's own renewal, written down by `usage` as
# its SHA-256 digest -- never the token itself -- and read by `auth`: that token is
# a logout until auth.json holds another or /usage answers 200.  The digest is of the very token
# that was sent, so a login saved while the request was out is never taken for it.
# Beside it, $LASTED keeps how many whole seconds the last non-revoked login lasted from its id
# token's `auth_time` until ChatGPT refused it; `login-end` projects the next login's `ends`
# from it (`logout` keeps it for the next sign-in; `usage` clears it once a login outlives it).
REFUSED="$HOME/.agentkit/state/codex-refused"
LASTED="$HOME/.agentkit/state/codex-lasted"
ACCOUNT=${AGENTKIT_ACCOUNT:-}
if [ -n "$ACCOUNT" ]; then
  export CODEX_HOME="$HOME/.codex-$ACCOUNT"
  REFUSED="$REFUSED-$ACCOUNT"
  LASTED="$LASTED-$ACCOUNT"
  unset OPENAI_API_KEY CODEX_API_KEY
fi
# The login every verb reads is the one a turn reads: its Codex home's, one the user set included
LOGIN="${CODEX_HOME:-$HOME/.codex}"
AUTH="$LOGIN/auth.json"
# The three read/write endpoints the Codex TUI itself uses: /usage carries the meters and the
# reset count, /rate-limit-reset-credits lists the credits, and .../consume spends one.
API=https://chatgpt.com/backend-api/wham
# How many resets are really in hand, read from the credits list rather than from the count
# /usage carries: minutes after one was spent /usage still said 3 where the list said 2, and
# the list is what `reset` picks from.  It is counted the way `reset` picks, so the number and
# the next spend can never disagree; the summary count is the fallback for a list that is gone.
AVAIL='if (.credits | type) == "array"
       then [.credits[] | select(.status == "available" and .is_supported_by_plan != false)] | length
       else (.available_count // 0) end'
# The weekly meter is whichever reported window is not the 5h session one, the one furthest
# along winning -- the same rule `ak usage` uses to fill its "used this week" column.
WEEKLY='[.rate_limit.primary_window, .rate_limit.secondary_window]
        | map(select(. != null and .used_percent != null
                     and (.limit_window_seconds // 604800) != 18000))
        | (max_by(.used_percent) // null)'
cmd=${1:-}; shift 2>/dev/null || true

# Decoded payload of the id token Codex keeps beside its access token, never printed with the
# token; `claim` reads a string at a jq path, `auth_time` reads its numeric sign-in epoch second.
ID_PAYLOAD='.tokens.id_token // empty | strings | split(".")[1] // empty | gsub("-"; "+")
            | gsub("_"; "/") | @base64d | fromjson'
claim() { jq -r --argjson at "$1" "$ID_PAYLOAD | getpath(\$at) | strings" "$AUTH" 2>/dev/null; }
auth_time() {
  jq -r "$ID_PAYLOAD | .auth_time | numbers | select(. < 1e15) | floor | select(. > 0)" "$AUTH" 2>/dev/null
}
# The observed login lifetime (positive whole seconds) recorded in $LASTED; 1 where absent or invalid.
lasted() {
  local v
  v=$(cat -- "$LASTED" 2>/dev/null || true)
  case "$v" in ''|*[!0-9]*) return 1 ;; esac
  [ "${#v}" -le 15 ] && [ "$((10#$v))" -gt 0 ] && printf '%d\n' "$((10#$v))"
}
# Whether ChatGPT's refusal body names `token_revoked` (a one-off sign-out, not end by age).
revoked() {
  jq -e 'objects | (.error | objects | .code) // (.detail | objects | .code) // .code
         | . == "token_revoked"' <<<"$1" >/dev/null 2>&1
}
# Who this login is, its id token's email: what `auth` ends with.  Silent where it says nobody.
who() {
  local email
  email=$(claim '["email"]') && [ -n "$email" ] && printf '; logged in as %s' "$email"
}
# Session-identifying claims of the id token: a renewal keeps every claim the previous login
# already carried, while a fresh sign-in changes at least one of them.
login_id() {
  jq -c "$ID_PAYLOAD | objects | {email, sub, sid, auth_time} | with_entries(select(.value != null and .value != \"\"))" \
    "$AUTH" 2>/dev/null
}
same_login() {
  jq -en --argjson a "${1:-"{}"}" --argjson b "${2:-"{}"}" \
    'all("email","sub","sid","auth_time"; ($a[.] == null) or ($b[.] == null) or ($a[.] == $b[.]))' \
    >/dev/null 2>&1
}

# Which login a turn uses is codex's own choice: `auth_mode`, else the key wherever one is saved.
BY_KEY='((.auth_mode // (if .OPENAI_API_KEY == null then "chatgpt" else "apikey" end)) == "apikey")'
SAVED_KEY='(.OPENAI_API_KEY | strings | select(test("[^[:space:]]")))'
# Match the exact token usage sent, even when auth rejects it as blank.
ACCESS_TOKEN='(.tokens.access_token? // .access_token? | strings | select(length > 0))'
digest() { if command -v sha256sum >/dev/null; then sha256sum; else shasum -a 256; fi | cut -d' ' -f1; }
refused() {
  local rec
  rec=$(cat -- "$REFUSED" 2>/dev/null || true)
  [ -n "$rec" ] && [ "$rec" = "$(printf '%s' "$1" | digest)" ]
}
# Serialize only the final check and rename of a renewal with changing or removing the login.
# The shell keeps the lock on the home until it exits, even when auth.json is replaced.
lock_login() {
  [ -d "$LOGIN" ] || return 0
  exec 9<"$LOGIN" && python3 -I -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX)'
}
# Has codex renew the login and prints the access token it then holds: a new one, none where its
# sign-in server refused, the old one where that server could not be asked.  Only codex's app
# server tells these apart (`codex debug models` exits 0 without a word, 0.179.0, 26 Dec 2026),
# and it answers only while its input is open.  Exits 124 if another poll is renewing the login,
# it changed, or ten seconds passed without an answer.  Only our wait ends: a sign-in server retires
# the login it is asked with before its answer is here, so codex ended in between leaves one that
# nothing renews.  codex asks on in a session of its own, which `config._end` spares, until it
# gives up itself (after 35 to 50 seconds, 0.180.0), with a minute for a stuck app server.
renew() {
  python3 -I -c 'import fcntl, json, os, select, shutil, subprocess, sys, tempfile, time
from pathlib import Path

path, access, *command = sys.argv[1:]

def ask():
    end = time.monotonic() + 60
    codex = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        codex.stdin.write(b"""{"id":"hello","method":"initialize","params":{"clientInfo":{"name":"agentkit","version":"1"}}}
{"method":"initialized"}
{"id":"renewed","method":"getAuthStatus","params":{"includeToken":true,"refreshToken":true}}
""")
        codex.stdin.flush()
        buf = b""
        while (left := end - time.monotonic()) > 0 and select.select([codex.stdout], [], [], left)[0]:
            chunk = os.read(codex.stdout.fileno(), 65536)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                said = json.loads(line)
                if said.get("id") == "renewed":
                    return said["result"]["authToken"] or ""
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # Codex can save the rotated login before the reply is lost.
        pass
    finally:
        for pipe in (codex.stdin, codex.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        try:
            codex.wait(timeout=1)
        except subprocess.TimeoutExpired:
            codex.kill()
            codex.wait()

# A later poll can reach the same login while this renewal is still out.
auth = Path(path)
login = auth.open("rb")
try:
    fcntl.flock(login, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    raise SystemExit(124)
original = login.read()
current = subprocess.check_output(["jq", "-r", access], input=original)
if current != sys.stdin.buffer.read() or not os.path.samefile(auth, login.fileno()):
    raise SystemExit(124)

answer, told = os.pipe()
if asking := os.fork():
    os.close(told)
    if not select.select([answer], [], [], 10)[0]:
        raise SystemExit(124)
    said = os.fdopen(answer, "rb").read()
    os.waitpid(asking, 0)
    sys.stdout.buffer.write(said)
    # A refusal sends a blank line. A local failure sends nothing.
    raise SystemExit(not said)
os.setsid()
os.close(answer)
os.dup2(told, 1)
os.umask(0o077)

# Let Codex write only its own copy. A logout or a new sign-in wins even after our caller left.
with tempfile.TemporaryDirectory(dir=auth.resolve().parent, prefix=".renew.") as stage:
    fresh = Path(stage) / "auth.json"
    fresh.write_bytes(original)
    config = auth.with_name("config.toml")
    if config.is_file():
        shutil.copyfile(config, Path(stage) / config.name)
    os.environ["CODEX_HOME"] = stage
    token = ask()
    if fresh.is_symlink() or not fresh.is_file():
        raise SystemExit(1)
    saved = fresh.read_bytes()
    if saved != original:
        doc = json.loads(saved)
        tokens = doc["tokens"]
        if not all(isinstance(v, str) and v.strip() for v in
                   (doc["last_refresh"], tokens["access_token"], tokens["refresh_token"], tokens["id_token"])):
            raise SystemExit(1)
        fresh.chmod(0o600)
        fcntl.flock(os.open(auth.parent, os.O_RDONLY), fcntl.LOCK_EX)
        target = auth.resolve()
        if not os.path.samefile(target, login.fileno()) or target.read_bytes() != original:
            raise SystemExit(124)
        fresh.replace(target)
        if token is None:
            token = tokens["access_token"]
print(token or "")
' "$AUTH" "$ACCESS_TOKEN" codex -c "$STORE" app-server <<<"$old" 2>/dev/null
}

# jq is the tool most likely to be missing, so build the error object with printf
err() { local m=${1//\\/}; m=${m//\"/\'}
        printf '{"provider":"openai","meters":[],"error":"unknown: %s"}\n' "$m"; exit 0; }
# reset-status and reset answer with an object carrying `error`, which agentkit/usage.py
# reads and then does nothing, rather than guessing at a half-answer
jerr() { local m=${1//\\/}; m=${m//\"/\'}
         printf '{"error":"%s"}\n' "$m"; exit 1; }
# The ChatGPT token stays out of the process table and out of everything printed here: it is
# written to a 0600 file curl reads with `-H @`.  Sets $HF and $TOK (the exact token written);
# 1 = no file, 2 = no token in $AUTH.
mkhdr() {
  mkdir -p -- "$TMPD" && chmod 700 "$TMPD" 2>/dev/null   # BSD chmod has no -- option
  HF=$(mktemp "$TMPD/.hdr.XXXXXX") || return 1
  chmod 600 "$HF"
  jq -er "$ACCESS_TOKEN"' as $t
    | "Authorization: Bearer \($t)", "chatgpt-account-id: \(.tokens.account_id?)"' \
      "$AUTH" >"$HF" 2>/dev/null || { rm -f -- "$HF"; return 2; }
  IFS= read -r TOK <"$HF"
  TOK=${TOK#Authorization: Bearer }
}
# One GET, as "<body>\n<http code>"; the caller decides what a non-200 means for its own output
get() { curl -s -m 10 -w $'\n%{http_code}' "$1" -H @"$HF" 2>/dev/null; }
# The login hint for a refused /usage: only a 401 or 403 is the token's fault, never a 429 or 5xx
expired() { case $1 in 401|403) printf "; token may be expired, run 'codex login' to refresh" ;; esac; }
# An account's home shares the usual one's conversations and config.toml, so a thread begun on
# one subscription resumes on the other; auth.json alone is its own.  The shared config.toml
# may keep logins in the Keychain, so a codex started on an account is told to use the file.
STORE='cli_auth_credentials_store="file"'
home() {
  mkdir -p -- "$CODEX_HOME" || return 1
  for store in sessions archived_sessions; do
    mkdir -p -- "$HOME/.codex/$store" || return 1
    [ -e "$CODEX_HOME/$store" ] || ln -s -- "$HOME/.codex/$store" "$CODEX_HOME/$store" || return 1
  done
  if [ -f "$HOME/.codex/config.toml" ] && [ ! -e "$CODEX_HOME/config.toml" ]; then
    ln -s -- "$HOME/.codex/config.toml" "$CODEX_HOME/config.toml" || return 1
  fi
}

auth() {
  local tok exp
  # Can a turn authenticate right now?  Return 0 and say so, or 1 with one line saying why
  # not.  Without jq the file cannot be read at all, so the question is not answered: 2 is
  # no answer, and the caller carries on as it did before this verb existed rather than passing
  # a token nothing has checked.  `seat` asks about the interactive login, which on Codex is
  # the same one a headless turn uses -- there is no second credential here to tell apart.
  grep -q '[^[:space:]]' "$AUTH" 2>/dev/null || {
    echo "codex: no $AUTH; run \`codex login\`" >&2; return 1; }
  command -v jq >/dev/null || {
    echo "codex: $AUTH is present but jq is missing, so it could not be read" >&2; return 2; }
  # A login by API key has no expiry, and no ChatGPT token left beside it answers for it.
  if jq -e "$BY_KEY" "$AUTH" >/dev/null 2>&1; then
    jq -e "$SAVED_KEY" "$AUTH" >/dev/null 2>&1 || {
      echo "codex: $AUTH carries no API key; run \`codex login\`" >&2; return 1; }
    echo "codex: the API key in $AUTH is saved"; return 0
  fi
  # The key itself, not the file's size: a file that is not JSON, or that carries no access
  # token, is a `no` and never a login nobody looked inside.
  tok=$(jq -r "$ACCESS_TOKEN"' | select(test("[^[:space:]]"))' "$AUTH" 2>/dev/null) && [ -n "$tok" ] || {
    echo "codex: $AUTH carries no access token; run \`codex login\`" >&2; return 1; }
  # `usage` writes down a token ChatGPT refused even after renewal in $REFUSED; any other token
  # in auth.json is judged below as today.
  refused "$tok" && { echo "codex: ChatGPT refused the login in $AUTH; run \`codex login\`" >&2; return 1; }
  # auth.json records an expiry only on some plans; where it records none at all, its presence
  # is the whole answer -- a refresh that fails says so on the seat's screen and in a turn's
  # stderr.  One it records but nobody can read is not the same thing, and is a `no`.
  exp=$(jq -r '(.tokens.expires_at // .expires_at // empty) | tostring' "$AUTH" 2>/dev/null)
  case "$exp" in '')
    echo "codex: $AUTH is present and records no expiry$(who)"; return 0 ;;
  esac
  case "$exp" in null|*[!0-9]*)
    echo "codex: the expiry in $AUTH cannot be read; run \`codex login\`" >&2; return 1 ;;
  esac
  exp=${exp#"${exp%%[!0]*}"}; exp=${exp:-0}
  [ "${#exp}" -gt 11 ] && exp=$(( exp / 1000 ))    # milliseconds where it records them
  [ "$exp" -gt "$(date +%s)" ] || {
    echo "codex: the token in $AUTH expired; run \`codex login\`" >&2; return 1; }
  echo "codex: the token in $AUTH is still valid$(who)"
}

case "$cmd" in
run)
  [ $# -ge 5 ] || { echo "codex.sh run needs <model> <effort> <workspace> <prompt-file> <out-dir> [session-id]" >&2; exit 2; }
  model=$1 effort=$2 ws=$3 pf=$4 out=$5 sid=${6:-}
  mkdir -p -- "$out" || exit 2
  cd -- "$ws" || { echo "codex.sh: no such workspace: $ws" >&2; exit 2; }
  # `codex exec resume` has no -C flag, hence the cd above; prompt comes from stdin.
  if [ -n "$sid" ]; then set -- exec resume "$sid" -; else set -- exec; fi
  # A `default` (or empty) model leaves -m off entirely and codex runs its own -- see the note
  # above the `interactive` printf.
  case $model in ""|default) ;; *) set -- "$@" -m "$model" ;; esac
  if [ -n "$ACCOUNT" ]; then home || exit 2; set -- "$@" -c "$STORE"; fi
  # None of its owner's connected tools is a turn's: no connector or plugin of the account, and
  # no server of their config.toml, which Codex 0.180.0 leaves out only whole.  What else that file
  # says is no turn's either, as on a machine that is lent one (agentkit/machine_turn.py).
  # shellcheck disable=SC2086 # OWN_RULES_OFF and DAYBREAK_OFF are words of codex's own command line
  codex "$@" -c model_reasoning_effort="$effort" $OWN_RULES_OFF $DAYBREAK_OFF \
      --ignore-user-config --disable apps --disable plugins \
      --dangerously-bypass-approvals-and-sandbox --skip-git-repo-check --json \
      -o "$out/final.md" <"$pf" >"$out/events.jsonl" 2>"$out/stderr.log"
  rc=$?
  [ -f "$out/final.md" ] || : >"$out/final.md"
  # via a variable: `jq | head -1 >file || : >file` truncates the id it just wrote
  # whenever pipefail sees jq die of SIGPIPE
  sid=$(jq -r 'select(.type=="thread.started")|.thread_id' "$out/events.jsonl" 2>/dev/null | head -1)
  printf '%s' "$sid" >"$out/session_id"
  # Codex 0.179.0 writes a revoked login only in its stdout turn.failed event, not stderr,
  # while worker.auth_scanner reads stderr.log for [auth] signatures.
  if [ "$rc" -ne 0 ]; then
    failed=$(jq -nrR 'reduce inputs as $line (null;
        ($line | fromjson? | objects | select(.type == "turn.failed")) // .)
        | objects | .error | objects | .message | strings
        | sub("^[\r\n]+"; "") | sub("[\r\n]+$"; "") | gsub("[\r\n]+"; " ")
        | select(test("[^[:space:]]"))' "$out/events.jsonl" 2>/dev/null)
    if [ -n "$failed" ]; then
      [ ! -s "$out/stderr.log" ] || [ "$(tail -c 1 "$out/stderr.log" 2>/dev/null | wc -l)" -eq 1 ] \
        || printf '\n' >>"$out/stderr.log"
      printf '%s\n' "$failed" >>"$out/stderr.log"
    fi
    # Neither names the error's kind: the conversation's record does, in the home this turn ran on.
    # Its rollouts are found from the last one named so, or, that one archived, from any day's folder.
    saved="$LOGIN/sessions/0000/00/00/archived"
    for file in "$LOGIN"/sessions/*/*/*/rollout-*-"$sid".jsonl; do [ ! -e "$file" ] || saved=$file; done
    # -I keeps the workspace's agentkit package from overriding this installation.
    python3 -IB -c 'import sys; sys.path.insert(0, sys.argv[1])
from agentkit.harness import codex
print(codex.error_kind({"transcript": sys.argv[2]}, None, sys.argv[3]) or "")' \
      "$(dirname -- "${BASH_SOURCE[0]}")/.." "$saved" "$sid" >"$out/error_kind" 2>/dev/null
  fi
  exit $rc ;;
interactive)
  [ $# -ge 2 ] || { echo "codex.sh interactive needs <model> <effort> [session-id [new]]" >&2; exit 2; }
  if [ -n "$ACCOUNT" ]; then home || exit 2; fi
  # `codex exec --session-id` is the headless spelling; the TUI takes no thread id of anyone
  # else's making (codex 0.153: `codex --help` has no such flag), so the launcher is told so
  # rather than handed a command that would drop the id on the floor. The seat wrapper records
  # the actual TUI thread from SessionStart metadata; only that receipt permits a resume.
  [ "${4:-}" = new ] && {
    echo "codex.sh interactive: the TUI cannot be given a thread id" >&2; exit 3; }
  # the effort is quoted TOML on purpose: -c parses the value as TOML and only falls back to
  # the raw string when that fails.  Those quotes have to survive whoever splits this line
  # into words, so they are inside single quotes rather than backslash-escaped by %q -- which
  # only holds for an effort that is a plain word.
  case $2 in *[!A-Za-z0-9_.-]*)
    echo "codex.sh interactive: effort '$2' is not a plain word" >&2; exit 2 ;; esac
  REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
  # A seat being resumed: `codex resume <thread-id>`, which takes the same options.  Codex asks
  # `Resume paused goal?` over the composer then, if that thread's goal stands still, and a seat
  # left at that question takes no line of ak's.  A line that brings a first prompt is not asked
  # it, and an empty one sends nothing (codex 0.179.0).
  resume="" prompt=""; [ -n "${3:-}" ] && resume=$(printf 'resume %q ' "$3") prompt=" -- ''"
  # The model `default` -- and an empty one -- passes no -m at all, and Codex runs its own
  # model at the effort given.  A real id is passed as -m, on a ChatGPT login as on an API
  # key.  The model value decides; the auth is never probed.
  mflag=""; case $1 in ""|default) ;; *) mflag=$(printf -- '-m %q ' "$1") ;; esac
  # The orchestrator rulebook this launch is handed.  Codex 0.153.4 has no instructions-file
  # option of its own (`codex --help`, `codex exec --help`); what it does take per launch is the
  # config key `developer_instructions`, whose text `codex debug prompt-input` shows arriving as
  # the developer message of the first turn.  So rulebook.py writes the file for this seat and
  # the seat wrapper is told where it is: the wrapper is already where every other -c this
  # launch carries is added, which keeps the rulebook's text off the command line, and nothing
  # is written into the user's own ~/.codex.  No rulebook, no command line: a seat opened
  # without the rules it was asked for is worse than one that does not open.
  rb=${AGENTKIT_RULEBOOK:-$(python3 "$REPO/tools/rulebook.py" "${AGENTKIT_SESSION:-}")} || {
    echo "codex.sh interactive: no rulebook for this seat" >&2; exit 2; }
  rules=$(printf -- '--rulebook %q ' "$rb")
  # idle-compact.py wraps the TUI, as every seat's, so the seat is looked at again when its
  # screen comes to rest, starts moving or codex exits.  It sits outside the seat wrapper,
  # which gives this launch's hooks and receipt to its own app server.  Headless `ak worker`
  # runs are not wrapped: they are not seats.
  # The printed command runs later, outside this adapter's environment, perhaps under an
  # account's home a seat handed down: it carries the login, the usual one's too.
  keys=""; [ -z "$ACCOUNT" ] || keys="-u OPENAI_API_KEY -u CODEX_API_KEY "
  # Remote Control is the seat wrapper's app server's, started when the pane runs this line,
  # so this launch's on or off goes to it on the line, over whatever the pane inherits.
  printf 'env %sCODEX_HOME=%q AGENTKIT_REMOTE_CONTROL=%q ' "$keys" "$LOGIN" \
      "${AGENTKIT_REMOTE_CONTROL:-on}"
  # Codex asks `Update available` at start when a newer one is out, and a seat left at that
  # question takes no line of ak's: `ak update` is how a harness moves.  Off for this launch,
  # whatever the login's config.toml says (codex 0.172.0).
  # Codex ends at once on a key it does not know, and one under development may go or change.
  beside=""; codex -c "$BACKGROUND_COMPACTION" features list >/dev/null 2>&1 &&
    beside=$(printf -- ' -c %q' "$BACKGROUND_COMPACTION")
  printf "python3 %q --harness codex -- python3 %q %s-- codex %s--yolo %s-c 'model_reasoning_effort=\"%s\"' -c check_for_update_on_startup=false %s %s%s%s\n" \
      "$REPO/tools/idle-compact.py" "$REPO/tools/codex-seat.py" "$rules" \
      "$resume" "$mflag" "$2" "$OWN_RULES_OFF" "$DAYBREAK_OFF" "$beside" "$prompt" ;;
usage)
  command -v jq >/dev/null && command -v curl >/dev/null || err "jq and curl are required"
  [ -r "$AUTH" ] || err "no $AUTH; run 'codex login' once"
  trap 'rm -f -- "${HF:-}"' EXIT HUP INT TERM   # an interrupt must not leave the token on disk
  ask() {
    mkhdr; rc=$?
    case $rc in 1) err "cannot create header file in $TMPD" ;;
                2) err "$AUTH has no tokens.access_token/account_id" ;; esac
    at=$(auth_time || true)
    id=$(login_id || true)
    body=$(get "$API/usage")
    rc=$?
    rm -f -- "$HF"
    code=${body##*$'\n'}; body=${body%$'\n'*}
  }
  ask
  # A 401/403 may be a lapsed access token codex has not refreshed yet.  Let codex renew once
  # (only over the login it read) and ask once more.  When ChatGPT refuses that token too, record
  # its digest in $REFUSED so `auth` answers no and `login` signs in afresh; a token already on
  # record is not renewed again.  Two refusals end no login: one whose renewal codex could not ask
  # for, and one signed in meanwhile, which has had none.  `token_revoked` always does.
  # Unless ChatGPT says `token_revoked`, also record how long this login lasted from `auth_time`.
  case "$code" in 401|403)
    if ! refused "$TOK" && program codex; then
      old=$TOK old_id=$id rev=
      if revoked "$body"; then
        rev=1
        if mkdir -p -- "${REFUSED%/*}"; then printf '%s' "$old" | digest >"$REFUSED"; fi
      fi
      over=$rev
      if new=$(renew) && [ "$new" != "$old" ]; then over=1; fi
      [ -r "$AUTH" ] || err "no $AUTH after codex renewal; run 'codex login' once"
      ask
      case "$code" in 401|403)
        if { revoked "$body" || { [ -n "$over" ] && [ "$TOK" = "${new:-$old}" ] &&
            same_login "$old_id" "$id"; }; } &&
            mkdir -p -- "${REFUSED%/*}"; then
          printf '%s' "$TOK" | digest >"$REFUSED"
          if [ "$rc" -eq 0 ] && [ -n "$at" ] && [ -z "$rev" ] && ! revoked "$body"; then
            age=$(( $(date +%s) - at ))
            [ "$age" -gt 0 ] && printf '%d\n' "$age" >"$LASTED"
          fi
        fi ;;
      esac
    fi ;;
  esac
  [ "$code" = 200 ] || err "HTTP ${code:-000} from chatgpt.com/backend-api/wham/usage$(expired "$code")"
  [ "$rc" -eq 0 ] || err "curl exit $rc from chatgpt.com/backend-api/wham/usage"
  rm -f -- "$REFUSED"
  if [ -n "$at" ] && len=$(lasted) && [ "$(date +%s)" -gt "$(( at + len ))" ]; then
    rm -f -- "$LASTED"
  fi
  jq -c '{provider:"openai", error:null, meters:[
      {name:"primary_window",   w:.rate_limit.primary_window},
      {name:"secondary_window", w:.rate_limit.secondary_window} ]
    | map(select(.w != null and .w.used_percent != null and .w.reset_at != null)
          | {name, used:.w.used_percent, resets_at:.w.reset_at,
             window_secs:(.w.limit_window_seconds // 604800)}) }
    # The login can still name the previous plan after a tier change; explicit null clears it.
    + (if has("plan_type") and .plan_type == null then {plan:null}
       else (.plan_type | strings | select(. != "unknown" and test("^[a-z][a-z0-9_]*\\z")) | {plan:.}) // {} end)
    # Bought credits answer turns once the windows are spent; ak reads them as usage left
    + ([.credits | objects | select(.has_credits == true and .overage_limit_reached == false)
        | {credits:(.balance | tonumber?)}] | first // {})' <<<"$body" \
    2>/dev/null || err "unparsable response from chatgpt.com" ;;
reset-status)
  # A subscription earns "usage limit resets" that refill the weekly window.  Two reads: the
  # credits list for what is in hand, /usage for where the week stands.  `applicable` is passed
  # on but nothing acts on it -- it read 0 on a Pro account both before and after a reset that
  # plainly worked, so whatever it counts, gating on it would block every reset there is.
  command -v jq >/dev/null && command -v curl >/dev/null || jerr "jq and curl are required"
  [ -r "$AUTH" ] || jerr "no $AUTH; run 'codex login' once"
  trap 'rm -f -- "${HF:-}"' EXIT HUP INT TERM
  mkhdr; rc=$?
  case $rc in 1) jerr "cannot create header file in $TMPD" ;;
              2) jerr "$AUTH has no tokens.access_token/account_id" ;; esac
  list=$(get "$API/rate-limit-reset-credits")
  code=${list##*$'\n'}; list=${list%$'\n'*}
  [ "$code" = 200 ] || jerr "HTTP ${code:-000} from chatgpt.com/backend-api/wham/rate-limit-reset-credits"
  avail=$(jq -c "$AVAIL" <<<"$list" 2>/dev/null) || jerr "unparsable credits list from chatgpt.com"
  body=$(get "$API/usage")
  rm -f -- "$HF"
  code=${body##*$'\n'}; body=${body%$'\n'*}
  [ "$code" = 200 ] || jerr "HTTP ${code:-000} from chatgpt.com/backend-api/wham/usage$(expired "$code")"
  jq -c --argjson a "${avail:-0}" \
        "{available: \$a, applicable: (.rate_limit_reset_credits.applicable_available_count // null)}
         + ($WEEKLY | {weekly_used: .used_percent, resets_at: .reset_at})
         + {error: null}" <<<"$body" 2>/dev/null || jerr "unparsable response from chatgpt.com" ;;
reset)
  # Spend one, exactly the way the TUI's /usage screen does it: list the credits, POST the id
  # of one with an idempotency key, then read the meters back.  `code` comes back as one of
  # reset / nothing_to_reset / no_credit / already_redeemed, and only `reset` spent anything.
  command -v jq >/dev/null && command -v curl >/dev/null || jerr "jq and curl are required"
  [ -r "$AUTH" ] || jerr "no $AUTH; run 'codex login' once"
  trap 'rm -f -- "${HF:-}"' EXIT HUP INT TERM
  mkhdr; rc=$?
  case $rc in 1) jerr "cannot create header file in $TMPD" ;;
              2) jerr "$AUTH has no tokens.access_token/account_id" ;; esac
  list=$(get "$API/rate-limit-reset-credits")
  code=${list##*$'\n'}; list=${list%$'\n'*}
  [ "$code" = 200 ] || jerr "HTTP ${code:-000} from chatgpt.com/backend-api/wham/rate-limit-reset-credits"
  # the credit closest to expiring is the one to spend; one this plan cannot use is not one
  cid=$(jq -r '[.credits[]? | select(.status == "available" and .is_supported_by_plan != false)]
               | sort_by(.expires_at // "") | .[0].id // empty' <<<"$list" 2>/dev/null)
  [ -n "$cid" ] || jerr "no usage-limit reset is available to spend"
  rid=$( { uuidgen || cat /proc/sys/kernel/random/uuid \
           || od -An -tx1 -N16 /dev/urandom | tr -d ' \n'; } 2>/dev/null | head -1)
  [ -n "$rid" ] || jerr "cannot make an idempotency key"
  req=$(jq -nc --arg c "$cid" --arg r "consume-rate-limit-reset-$rid" \
        '{credit_id: $c, redeem_request_id: $r}') || jerr "cannot build the consume request"
  out=$(curl -s -m 20 -w $'\n%{http_code}' -X POST "$API/rate-limit-reset-credits/consume" \
        -H @"$HF" -H 'Content-Type: application/json' -d "$req" 2>/dev/null)
  code=${out##*$'\n'}; out=${out%$'\n'*}
  [ "$code" = 200 ] || jerr "HTTP ${code:-000} from chatgpt.com/backend-api/wham/rate-limit-reset-credits/consume"
  outcome=$(jq -r '.code // empty' <<<"$out" 2>/dev/null)
  [ "$outcome" = reset ] || jerr "no reset was applied: ${outcome:-the response carried no outcome}"
  # from here on a credit has been spent, so every answer says so -- whatever the re-read does,
  # the owner who asked for it learns that it went
  spent() { printf '{"code":"reset","available":null,"weekly_used":null,"resets_at":null,"error":"%s"}\n' "$1"; exit 0; }
  list=$(get "$API/rate-limit-reset-credits")
  code=${list##*$'\n'}; list=${list%$'\n'*}
  [ "$code" = 200 ] || spent "the reset was applied, but HTTP ${code:-000} came back from the credits list"
  avail=$(jq -c "$AVAIL" <<<"$list" 2>/dev/null) || spent "the reset was applied, but the credits list came back unparsable"
  body=$(get "$API/usage")
  rm -f -- "$HF"
  code=${body##*$'\n'}; body=${body%$'\n'*}
  [ "$code" = 200 ] || spent "the reset was applied, but HTTP ${code:-000} came back from the meters"
  jq -c --argjson a "${avail:-0}" \
        "{code: \"reset\", available: \$a}
         + ($WEEKLY | {weekly_used: .used_percent, resets_at: .reset_at})
         + {error: null}" <<<"$body" 2>/dev/null \
    || spent "the reset was applied, but the meters came back unparsable" ;;
install)
  if program codex; then echo "codex: already installed ($(codex --version 2>/dev/null | head -1))"; exit 0; fi
  command -v npm >/dev/null || { echo "codex.sh install: npm is required" >&2; exit 2; }
  npm i -g @openai/codex ;;
login)
  program codex || { echo "codex.sh login: codex is not installed" >&2; exit 2; }
  # A login `auth` says no to signs in afresh as `again` does; 2 is no answer.
  [ "${1:-}" = again ] || auth >/dev/null 2>&1 || [ $? -ne 1 ] || set -- again
  if [ -n "${AGENTKIT_FORBID_EMAILS:-}" ]; then
    stage_py=$(python3 -I -c 'import os,sys; print(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(sys.argv[1]))),"tools","stage_login.py"))' "${BASH_SOURCE[0]}") || exit 1
    if [ "${1:-}" != again ] && [ -s "$AUTH" ]; then
      python3 -I "$stage_py" check-jwt codex "$AUTH" tokens.id_token email || exit 1
      echo "codex: already logged in"; exit 0
    fi
    [ -t 0 ] || { echo "codex: not logged in; run \`codex login --device-auth\` in a terminal" >&2; exit 1; }
    td=${TMPDIR:-/tmp}
    stage=$(mktemp -d "${td%/}/codex-login.XXXXXX") || exit 1
    trap 'rm -rf -- "$stage"' EXIT
    chmod 700 "$stage" || exit 1
    CODEX_HOME="$stage" codex -c "$STORE" login --device-auth || exit $?
    [ -s "$stage/auth.json" ] || exit 1
    python3 -I "$stage_py" check-jwt codex "$stage/auth.json" tokens.id_token email || exit 1
    if [ -n "$ACCOUNT" ]; then home || exit 2; fi
    lock_login || exit 1
    python3 -I "$stage_py" commit "$stage/auth.json" "$AUTH" --jwt tokens.id_token email && rm -f -- "$REFUSED"
    exit $?
  fi
  if [ "${1:-}" != again ] && [ -s "$AUTH" ]; then echo "codex: already logged in"; exit 0; fi
  [ -t 0 ] || { echo "codex: not logged in; run \`codex login --device-auth\` in a terminal" >&2; exit 1; }
  set --
  if [ -n "$ACCOUNT" ]; then home || exit 2; set -- -c "$STORE"; fi
  # Codex deletes the login it signs in over and can exit 0 on Ctrl-C. Stage beside
  # the standing file so the rename is atomic once both Codex and ak accept the login.
  if [ -s "$AUTH" ]; then
    stage=$(mktemp -d "$LOGIN/.login.XXXXXX") || exit 1
    trap 'rm -rf -- "$stage"' EXIT
    # Both login and status must enforce the selected home's workspace restrictions.
    if [ -f "$LOGIN/config.toml" ]; then
      cp -- "$LOGIN/config.toml" "$stage/config.toml" || exit 1
    fi
    unset OPENAI_API_KEY CODEX_API_KEY
    export CODEX_HOME="$stage"
    codex -c "$STORE" login --device-auth || exit $?
    fresh="$stage/auth.json"
    # Codex 0.179 can report logged in without the fields it needs to supply a bearer token.
    {
      [ -f "$fresh" ] && [ ! -L "$fresh" ] && [ -s "$fresh" ] &&
        codex -c "$STORE" login status &&
        jq -e 'all(.last_refresh, .tokens.access_token; type == "string" and test("[^[:space:]]"))' "$fresh" &&
        AUTH="$fresh" auth
    } >/dev/null 2>&1 || { echo "codex: sign-in did not save a usable login" >&2; exit 1; }
    lock_login || exit 1
    [ -f "$AUTH" ] && chmod 600 "$fresh" && mv -f -- "$fresh" "$AUTH" || exit 1
    rm -f -- "$REFUSED"
    exit 0
  fi
  codex "$@" login --device-auth && { [ -z "$ACCOUNT" ] || [ -s "$AUTH" ]; }
  rc=$?; [ "$rc" -eq 0 ] && [ -s "$AUTH" ] && rm -f -- "$REFUSED"; exit $rc ;;
logout)
  # an account's login is always its auth.json (STORE); the usual one may be the Keychain's
  set --
  if [ -n "$ACCOUNT" ]; then
    [ -e "$AUTH" ] || { rm -f -- "$REFUSED"; exit 0; }
    set -- -c "$STORE"
  fi
  lock_login || exit 1
  codex "$@" logout || exit $?
  rm -f -- "$REFUSED" ;;
forget)
  [ -n "$ACCOUNT" ] || { echo "codex.sh forget: the usual login is never forgotten" >&2; exit 2; }
  lock_login || exit 1
  rm -rf -- "$CODEX_HOME" "$REFUSED" "$LASTED" ;;
login-end)
  # Codex writes down no day its login ends, so `usage` records in $LASTED how many seconds
  # the last non-revoked login lasted from its id token's `auth_time`.  `ends` is this login's
  # `auth_time` plus that length while both are present and valid; null otherwise.
  # Until a login has run out once, `ends` stays null and nothing warns: no end guessed from a
  # login's age.  The owner, asked on 19 Dec 2026 whether to remind at a fixed age meanwhile:
  # "Keep as built"; a guess asks for a sign-in while the login is still good.
  command -v jq >/dev/null || { echo "codex.sh login-end: jq is required" >&2; exit 2; }
  ends=null
  if at=$(auth_time) && [ -n "$at" ] && len=$(lasted); then
    ends=$(( at + len ))
  fi
  jq -nc --arg email "$(claim '["email"]')" --argjson ends "$ends" \
    --arg plan "$(claim '["https://api.openai.com/auth", "chatgpt_plan_type"]')" \
    '{email: $email, ends: $ends, plan: $plan} | map_values(if . == "" then null else . end)' ;;
lend)
  # Renewing retires the refresh token used, so the copy's is a placeholder wherever the login
  # keeps tokens: with none at all codex sends no credentials (401), and with one it runs a
  # turn on the access token until the `exp` that token carries.  A login by API key
  # (`codex login --with-api-key`) is lent as it is: no renewal retires a key.
  [ $# -ge 1 ] || { echo "codex.sh lend needs <home>" >&2; exit 2; }
  command -v jq >/dev/null || { echo "codex.sh lend: jq is required" >&2; exit 2; }
  lent=$(jq -c --argjson now "$(date +%s)" '
      (if '"$BY_KEY"' then '"$SAVED_KEY"' | null
       else .tokens.access_token? | strings | select(test("[^[:space:]]"))
         | (split(".")[1] | gsub("-"; "+") | gsub("_"; "/") | @base64d | fromjson | .exp
            | numbers)? // 0 end) as $ends
      | select($ends == null or $ends > $now)
      | {ends: $ends, login: (if (.tokens | type) == "object"
                              then .tokens.refresh_token = "lent: renews nothing" else . end)}' \
      "$AUTH" 2>/dev/null) && [ -n "$lent" ] || {
    echo "codex: no unexpired access token or API key in $AUTH to lend; run \`codex login\`" >&2
    exit 1; }
  [ "${2:-}" = own ] && [ -n "$ACCOUNT" ] && at=${AUTH#"$HOME/"} || at=.codex/auth.json
  printf '%s' "$lent" | python3 "$(dirname -- "${BASH_SOURCE[0]}")/../tools/lend.py" "$1" "$at" ;;
auth) auth ;;
hooks)
  # Codex takes its hooks on the command line, and the seat wrapper already builds that line:
  # tools/codex-seat.py installs them per launch, beside the SessionStart receipt that says
  # which thread the seat owns, so there is nothing persistent to merge or back up here.
  # A launch is the only place they can go: the receipt path differs for every one of them.
  echo "codex: hooks are installed per launch by tools/codex-seat.py (SessionStart," \
       "UserPromptSubmit, Stop, Interrupt, PermissionRequest, PreToolUse, PostToolUse);" \
       "nothing to write here"
  if program codex && ! codex --help 2>/dev/null | grep -q -- '--dangerously-bypass-hook-trust'; then
    echo "codex: this build reports no hook support; its seats fall back to screen rules" >&2
  fi ;;
models)
  # `default`, then the listed models of `codex debug models`, refreshed for this login (never
  # --bundled, which skips that), each with the reasoning levels it supports, strongest last.
  # A ChatGPT login runs any of them as an API key does.  A listing that fails or lists
  # nothing fails: config.catalog decides what stands in, and how long it waits.
  listed=$(codex debug models 2>/dev/null | jq -r '.models[] | select(.visibility == "list")
      | [.slug, .display_name, ((.supported_reasoning_levels // []) | map(.effort) | join(" "))]
      | @tsv') && [ -n "$listed" ] || exit 1
  REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
  python3 "$REPO/tools/catalog.py" codex default
  printf '%s\n' "$listed" ;;
*)
  echo "usage: codex.sh run <model> <effort> <workspace> <prompt-file> <out-dir> [session-id] | codex.sh usage | codex.sh reset-status | codex.sh reset | codex.sh interactive <model> <effort> [session-id [new]] | codex.sh install | codex.sh login [again] | codex.sh logout | codex.sh forget | codex.sh login-end | codex.sh lend <home> [own] | codex.sh auth [seat] | codex.sh hooks | codex.sh models" >&2
  exit 2 ;;
esac
