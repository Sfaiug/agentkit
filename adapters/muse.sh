#!/usr/bin/env bash
# Muse Code adapter.  run <model> <effort> <workspace> <prompt-file> <out-dir> [session-id]
#                     usage        -> cached meta subscription meters or a recorded quota window
#                     interactive <model> <effort> [session-id [new]] -> the TUI command line,
#                                  for `ak orch`; the id resumes that session.  `new` -- open the
#                                  next session under an id of the caller's -- exits 3: the TUI
#                                  rejects `--session-id`, so a Muse seat is given no id at all
#                     install      -> Meta's installer, unless muse is already here
#                     login [again] -> `muse login`, unless already logged in; `again` signs
#                                  in afresh over a login that still stands
#                     logout       -> `muse logout` of this login alone; 0 at once where none
#                     forget       -> a named account's own files removed, its config home and
#                                  the quota recorded about it: a link in them goes, never what
#                                  it leads to; the usual login is refused
#                     login-end    -> {"email","ends","plan"}: whose the login is; `ends` and
#                                  `plan` are null, since Muse's auth file records neither
#                     lend <home> [own] -> a copy of the login, a key nothing renews, where a
#                                  turn with HOME=<home> reads it; prints nothing, as it never
#                                  lapses; `own` puts a named account's where a turn naming that
#                                  account reads it
#                     auth [seat]  -> 0 when a turn can authenticate, 1 and one line why;
#                                  `seat` is the same login here, and is accepted and ignored
#                     hooks        -> the events a seat's launch hooks (`interactive`) merged into
#                                  Muse's settings file, for the sessions `/new` opens; and
#                                  its launcher's next look for a release put off for good
#                     hook         -> one hook event of a seat's muse, on stdin: its SessionStart
#                                  written into that launch's receipt, any other handed on to
#                                  hooks/seat-state.sh, a Stop with the background work its
#                                  session's log has running, a turn's end with the seat
#                                  following it: what a seat's hooks run
#                     call         -> one model call of a seat's muse, on stdin: its model and
#                                  effort kept as its session's report: what a seat's
#                                  PreLLMCall hook runs
#                     models       -> one `id<TAB>label<TAB>efforts` line per model it runs:
#                                  `model/list` over `muse serve`; 1 where that fails
#                     $AGENTKIT_ACCOUNT names one of the provider's `accounts`: every verb then
#                     uses that subscription's own login, and no other
# AGENTKIT_MUSE_PROVIDER=echo selects the offline stub (tests); --model/--reasoning-effort
# are only legal with --provider meta.
set -uo pipefail
# bash's `command -v` and `type -P` fall back to a non-executable file on PATH when none can run
program() { [ -x "$(type -P "$1")" ]; }
program muse || PATH="$HOME/.local/bin${PATH:+:$PATH}"   # its installer puts it here: the fallback when PATH has no answer
# Shell rc files need not run in a worker or a detached seat. Also neutralize an inherited
# installer request: the launcher handles it before it checks MUSE_NO_AUTO_UPDATE.
export MUSE_NO_AUTO_UPDATE=1 MUSE_LAUNCHER_INSTALL=0
# A muse no adapter starts lacks both where its tmux server or session is older than ak's switches.
# Its launcher looks for a release an hour after the date it keeps of its last look, beside its
# build and past any link to it, so that date goes where no hour has passed since.  The install
# `ak update` asks it for reads no date.  Under a HOME that is not the account's own, as install.sh
# tells one, a muse outside it is left as it is.
never_due() {
  local dir date
  program muse || return 0
  dir=$(python3 -I -c 'import os, sys
muse, home, own = (os.path.realpath(os.path.expanduser(path)) for path in sys.argv[1:])
if home in (own, os.path.commonpath((home, muse))): print(os.path.dirname(muse))' \
    "$(type -P muse)" "$HOME" "~$(id -un 2>/dev/null)")
  [ -n "$dir" ] || return 0
  date=$dir/.muse-update-checked-at
  grep -qsx 9999999999 "$date" ||
    { [ -e "$dir/.muse-version" ] && echo 9999999999 >"$date.ak-tmp" && mv -f -- "$date.ak-tmp" "$date"; } ||
    echo "muse: $date was not written; a muse without ak's switches may update itself" >&2
}
# A seat's rulebook is named in this variable (see `interactive`), and every process that seat
# starts inherits it.  `[launch] seat_env` in adapters/muse.toml is what keeps it out of the
# environments agentkit builds for a run -- its workers, its done-when commands, whatever
# harness they start.  This line covers the rest: a call made straight into this adapter with
# the seat's own environment, `ak usage` from a seat's shell among them.  Either way only a
# launch that asks for a rulebook gets one, and no worker is ever told it is the orchestrator.
unset TBH_EVAL_APPEND_SYSTEM_PROMPT_FILE
STATE="$HOME/.agentkit/state"
# An account other than the usual login keeps its auth.json in a config home of its own,
# ~/.muse-<name>, where `XDG_CONFIG_HOME=~/.muse-<name> muse login` puts it: Muse Code 1.4.1
# reads its login from $XDG_CONFIG_HOME/muse and has no other switch for where.  Its sessions
# stay under XDG_DATA_HOME, which is left alone, so a conversation begun on one login resumes
# on the next.  Nothing of the usual login -- its auth.json, a META_API_KEY exported for it, the
# quota recorded about it -- ever answers for an account: that would spend the wrong
# subscription, or read its meters as this one's.  A seat on an account hands its config home
# to everything it starts, so a call that names no account drops one for the same reason.
case ${XDG_CONFIG_HOME:-} in "$HOME"/.muse-*) unset XDG_CONFIG_HOME ;; esac
USUAL=${XDG_CONFIG_HOME:-$HOME/.config}
ACCOUNT=${AGENTKIT_ACCOUNT:-}
QUOTA="$STATE/usage-meta${ACCOUNT:+.$ACCOUNT}.json"
LOGIN="muse login"
if [ -n "$ACCOUNT" ]; then
  export XDG_CONFIG_HOME="$HOME/.muse-$ACCOUNT"
  unset META_API_KEY
  LOGIN="XDG_CONFIG_HOME=$XDG_CONFIG_HOME muse login"
fi
AUTH="${XDG_CONFIG_HOME:-$HOME/.config}/muse/auth.json"
# The account's config home is every other program's too -- a turn's tools and a seat's shell
# inherit it -- so all of the usual one but its muse/ is linked in, and gh or git read on.
home() {
  [ -n "$ACCOUNT" ] || return 0
  mkdir -p -- "$XDG_CONFIG_HOME/muse" "$USUAL/muse" || return 1
  local entry link settings="$XDG_CONFIG_HOME/muse/settings.json" usual="$USUAL/muse/settings.json" merged
  local -a files=()
  # Muse 1.4.7 writes settings.json through a link and keeps it (skills enable/disable, /theme).
  # Import this login's settings once, with the usual login winning even within an object.
  # The shell keeps Muse's flock until the merge and links finish; Python works on macOS too.
  (
    python3 -c 'import fcntl, signal; signal.alarm(30); fcntl.flock(0, fcntl.LOCK_EX)' <&9 || return 1
    if [ ! -L "$settings" ] || [ ! "$settings" -ef "$usual" ]; then
      [ ! -e "$settings" ] || files+=("$settings")
      [ ! -e "$usual" ] || files+=("$usual")
      merged=$(jq -s 'reduce .[] as $s ({"schema_version": 1}; . * $s)' "${files[@]}" </dev/null) || return 1
      if [ ! -e "$usual" ] || ! jq -e --argjson merged "$merged" '. == $merged' "$usual" >/dev/null; then
        printf '%s\n' "$merged" >"$usual" || return 1
      fi
      ln -sfn -- "$usual" "$settings" || return 1
    fi
    # Muse locks beside the path it opened, so its writes on every login use this lock too.
    ln -sfn -- "$USUAL/muse/.settings.json.lock" "$XDG_CONFIG_HOME/muse/.settings.json.lock"
  ) 9>>"$USUAL/muse/.settings.json.lock" || return 1
  for entry in "$USUAL"/* "$USUAL"/.[!.]*; do
    link=$XDG_CONFIG_HOME/${entry##*/}
    [ "${entry##*/}" = muse ] || [ ! -e "$entry" ] || [ -e "$link" ] || [ -L "$link" ] ||
      ln -sn -- "$entry" "$link" 2>/dev/null
  done
  return 0
}
REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
# The events a seat's muse hooks, as its own schema names them: none where it names no
# notification event, as an older one refuses settings it does not know and its seat is read
# off the screen alone, PreLLMCall, UserPromptSubmit and StopFailure only where it names them.
events() {
  local schema rc=1
  schema=$(mktemp -d) || return 1
  if muse schema generate-json-schema --out "$schema" >/dev/null 2>&1 &&
      grep -q '"notification"' "$schema"/*.json 2>/dev/null; then
    printf 'SessionStart Stop Notification PostToolBatch Interrupt'
    grep -q '"preLLMCall"' "$schema"/*.json && printf ' PreLLMCall'
    grep -q '"userPromptSubmit"' "$schema"/*.json && printf ' UserPromptSubmit'
    grep -q '"stopFailure"' "$schema"/*.json && printf ' StopFailure'
    rc=0
  fi
  rm -rf -- "$schema"
  return $rc
}
# Those events' hooks, by event, each running `$1` with `hook`, or `call` on a model call.  Muse
# runs an Interrupt hook only alongside the turn, and a PostToolBatch one, run on every tool
# batch, need not hold it up, nor a PreLLMCall one, run as each model call starts.
groups() {
  jq -cn --arg run "$1" --arg events "$2" '$events | split(" ") | map({key: ., value: [{hooks: [
      {type: "command", command: ($run + if . == "PreLLMCall" then " call" else " hook" end)}
      + if IN("Interrupt", "PostToolBatch", "PreLLMCall") then {async: true} else {} end]}]})
    | from_entries'
}
# Muse 1.4.20 runs a launch line's hooks in its own session alone, each event's in place of the
# settings file's, and a session `/new` opens runs the file's, read as it opens.  So the file
# carries the same events beside whatever it holds, an adapters/muse.sh's own hooks of any
# checkout giving way to this one's.  `exec`, so the hook's parent is that Muse; quoted for any
# sh, which Muse runs it with, where bash's %q may write $'...'.  Written whole under Muse's own
# lock (`home`), where a link leads, though its file is not there yet: a session opening meanwhile
# reads one file or the other.  A file not of Muse's shape is left as it is.
wire() {
  local dir="${XDG_CONFIG_HOME:-$HOME/.config}/muse" ours adapter
  adapter=$(python3 -c 'import shlex, sys; print(shlex.quote(sys.argv[1]))' \
      "$REPO/adapters/muse.sh") && ours=$(groups "exec bash $adapter" "$1") && mkdir -p -- "$dir" &&
    python3 - "$dir/settings.json" "$ours" <<'PY'
import contextlib, fcntl, json, math, os, shlex, shutil, signal, sys, tempfile

path, ours = sys.argv[1], json.loads(sys.argv[2])

def ak(hook):
    """An adapters/muse.sh's own, of any checkout: `exec bash <it> hook`, or `call`."""
    with contextlib.suppress(AttributeError, ValueError):   # no object, or not those four words
        run, bash, it, verb = shlex.split(str(hook.get("command", "")))
        return ((run, bash) == ("exec", "bash") and verb in ("hook", "call")
                and it.endswith("/adapters/muse.sh"))
    return False

def shaped(hooks):
    """Whether hooks read as Muse's, `null` as none: by event, a list of groups, each an object
    holding a list."""
    return hooks is None or isinstance(hooks, dict) and all(
        isinstance(groups, list) and all(isinstance(group, dict) and
                                         isinstance(group.get("hooks"), list) for group in groups)
        for groups in hooks.values())

def theirs(groups):
    """That event's groups without an adapters/muse.sh's own hooks, a group left with none gone."""
    groups = [{**group, "hooks": [hook for hook in group["hooks"] if not ak(hook)]}
              for group in groups]
    return [group for group in groups if group["hooks"]]

def finite(text):
    """A float as JSON, and so Muse, holds one: Python's json reads NaN, Infinity, and 1e400 as
    Infinity, each of which json.dumps writes back as no JSON."""
    if not math.isfinite(value := float(text)):
        raise ValueError(f"{text} is no finite float")
    return value

signal.alarm(30)
locked = os.path.join(os.path.dirname(path), ".settings.json.lock")
try:
    # a login's links lead into the owner's folder, which may not be there yet
    for each in (locked, path):
        os.makedirs(os.path.dirname(os.path.realpath(each)), exist_ok=True)
    with open(locked, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        real = os.path.realpath(path)
        had, existed = {}, os.path.exists(real)
        if existed:
            try:
                with open(real, encoding="utf-8") as fh:
                    had = json.load(fh, parse_constant=finite, parse_float=finite)
            except ValueError as exc:
                sys.exit(f"muse: {path}: {exc}; left as it is")
        if not isinstance(had, dict) or not shaped(had.get("hooks")):
            sys.exit(f"muse: {path} is not settings of Muse's shape; left as it is")
        hooks = {event: kept for event, groups in (had.get("hooks") or {}).items()
                 if (kept := theirs(groups))}
        for event, groups in ours.items():
            hooks[event] = hooks.get(event, []) + groups
        data = {"schema_version": 1, **had, "hooks": hooks}     # Muse refuses a file without one
        if data != had:
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(real), prefix=".settings.json.")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(data, indent=2) + "\n")
            if existed:
                shutil.copymode(real, tmp)
            os.replace(tmp, real)
except OSError as exc:
    sys.exit(f"muse: {path}: {exc}")
PY
}
cmd=${1:-}; shift 2>/dev/null || true
# A hook the settings file starts is handed none of the seat's environment, nor what a launch
# line's command carries (`interactive`): its parent, the Muse the file's `exec` makes it a child
# of (`wire`), holds the launch's.  Every Muse a seat's pane starts, or one beside it, holds the
# seat's name too, so it goes on only from the seat's own (`orch.owns_hook`), before it writes
# anything; one naming no seat, or whose environment cannot be read, is outside ak, and ends
# once its event is read, so Muse hands it over to a hook still listening.
from_settings=""
case $cmd in hook|call)
  if [ -z "${AGENTKIT_SESSION:-}" ]; then
    from_settings=1
    unset AGENTKIT_ACCOUNT
    while IFS= read -r -d '' var; do
      case $var in AGENTKIT_SESSION=*|AGENTKIT_ACCOUNT=*|TMUX=*|TMUX_PANE=*|AGENTKIT_MUSE_RECEIPT=*|XDG_DATA_HOME=*)
        export "${var?}" ;;
      esac
    done 2>/dev/null </proc/"$PPID"/environ
    [ -n "${AGENTKIT_SESSION:-}" ] && python3 -c 'import sys
sys.path.insert(0, sys.argv[1])
from agentkit import config, orch
from agentkit.harness import muse
session = orch.find(config.resolve_session(sys.argv[2]))
sys.exit(not (session and orch.owns_hook(session, int(sys.argv[3]), muse.is_process)))' \
      "$REPO" "$AGENTKIT_SESSION" "$PPID" 2>/dev/null || { cat >/dev/null; exit 0; }
  fi ;;
esac

case "$cmd" in
run)
  [ $# -ge 5 ] || { echo "muse.sh run needs <model> <effort> <workspace> <prompt-file> <out-dir> [session-id]" >&2; exit 2; }
  model=$1 effort=$2 ws=$3 pf=$4 out=$5 sid=${6:-}
  mkdir -p -- "$out" || exit 2
  rm -f -- "$out/quota.json"
  [ -d "$ws" ] || { echo "muse.sh: no such workspace: $ws" >&2; exit 2; }
  home || exit 2
  prov=${AGENTKIT_MUSE_PROVIDER:-meta}
  # --no-foreign-personal-context keeps Claude's and Codex's personal rules and skills out of the
  # turn: a worker's rules are the ones ak's prompt carries.
  set -- exec --provider "$prov" --yolo --approval-judge off --no-foreign-personal-context \
    --workspace "$ws" --prompt-file "$pf" --json
  [ "$prov" = meta ] && set -- "$@" --model "$model" --reasoning-effort "$effort"
  [ -n "$sid" ] && set -- "$@" --session-id "$sid"
  MUSE_NO_AUTO_UPDATE=1 muse "$@" >"$out/events.jsonl" 2>"$out/stderr.log"
  rc=$?
  # slurp: run_terminal text is multi-line, so take the last event's whole text, not the last line
  jq -rs '[.[] | select(.payload.kind=="run_terminal") | .payload.text // ""] | last // ""' \
    "$out/events.jsonl" >"$out/final.md" 2>/dev/null || : >"$out/final.md"
  # via a variable: `jq | head -1 >file || : >file` truncates the id it just wrote
  # whenever pipefail sees jq die of SIGPIPE, which it does once muse emits two session frames
  sid=$(jq -r 'select(.stream.kind=="session")|.stream.id' "$out/events.jsonl" 2>/dev/null | head -1)
  printf '%s' "$sid" >"$out/session_id"
  # A quota is recorded only from the harness's own failure signal: a `task_lifecycle`
  # failed event naming the quota error, a `run_terminal` reason (never its text, which
  # is the model's own prose), or the harness's own stderr.  Tool output and quoted
  # fixtures live in other event fields, so raw grep over events.jsonl would mistake a
  # quote for a spent quota: read the parsed fields with jq instead.  Record it as a
  # spent meter so `ak usage` sees meta exhausted until that time.
  ev429=$(jq -r '(select(.payload.kind=="task_lifecycle") | .payload.event // empty
      | select(.kind=="failed") | .reason // empty
      | select(type=="string" and contains("429"))),
    (select(.payload.kind=="run_terminal") | .payload.reason // empty
      | select(type=="string" and contains("429")))' \
    "$out/events.jsonl" 2>/dev/null || true)
  when=$( { printf '%s\n' "$ev429"; grep -hE '429' "$out/stderr.log" 2>/dev/null || true; } \
         | grep -oE 'resets (at )?[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z' | tail -1)
  if [ -n "$when" ]; then
    when=${when#resets }; when=${when#at }
    if date --version >/dev/null 2>&1; then epoch=$(date -u -d "$when" +%s 2>/dev/null)
    else epoch=$(date -u -j -f '%Y-%m-%dT%H:%M:%SZ' "$when" +%s 2>/dev/null); fi
    if [ -n "${epoch:-}" ]; then
      secs=18000; [ $((epoch - $(date -u +%s))) -gt 18000 ] && secs=604800
      printf '{"meters":[{"name":"quota","used":100,"resets_at":%s,"window_secs":%s}]}\n' "$epoch" "$secs" \
        >"$out/quota.json"
      # The plugin imports this after the box closes: ak's records remain read-only
      # during the turn, and the other providers' caches are left alone.
    fi
  fi
  exit $rc ;;
interactive)
  [ $# -ge 2 ] || { echo "muse.sh interactive needs <model> <effort> [session-id [new]]" >&2; exit 2; }
  # `--session-id` is the `exec` spelling: `muse --help` (1.0.3) lists no such root option and
  # the TUI answers `invalid TUI options: unexpected argument '--session-id'`, so a session id
  # of the launcher's making is refused here rather than swallowed.  A seat whose id the
  # launcher could not set is a seat with no id: nothing goes looking for the one it opened.
  [ "${4:-}" = new ] && {
    echo "muse.sh interactive: the TUI cannot be given a session id" >&2; exit 3; }
  # a seat being resumed: the TUI takes `resume <session-uuid>`, with the root options on
  # either side of it
  resume=""; [ -n "${3:-}" ] && resume=$(printf 'resume %q ' "$3")
  # idle-compact.py wraps the TUI, as every seat's, so the seat is looked at again when its
  # screen comes to rest, starts moving or muse exits.  Headless `ak worker` runs are not
  # wrapped: they are not seats.
  # The orchestrator rulebook this launch is handed.  `muse --help` (1.3.0) lists no instructions
  # or system-prompt option, so the rules would have had to be typed in as the TUI's opening
  # prompt -- but Muse does read an instructions file, from the environment:
  # TBH_EVAL_APPEND_SYSTEM_PROMPT_FILE is appended to the session's system prompt, verified by a
  # headless run that answered out of a rulebook given it no other way.  That is the path taken
  # here: the rules hold for the whole session rather than being one message in it, and they
  # ride beside the two pins already here instead of in the command Muse itself parses.  It is
  # named for this launch only: adapters/muse.toml declares it under `[launch] seat_env` and the
  # top of this file drops an inherited one, so nothing a seat starts is told it is the
  # orchestrator.  No rulebook, no command line: a seat opened without the rules it was asked
  # for is worse than one that does not open.
  rb=${AGENTKIT_RULEBOOK:-$(python3 "$REPO/tools/rulebook.py" "${AGENTKIT_SESSION:-}")} || {
    echo "muse.sh interactive: no rulebook for this seat" >&2; exit 2; }
  rules=$(printf 'TBH_EVAL_APPEND_SYSTEM_PROMPT_FILE=%q ' "$rb")
  # The printed command runs later, outside this adapter's environment: an account's login
  # goes into it by name.
  login=""
  if [ -n "$ACCOUNT" ]; then
    home || exit 2
    login=$(printf 'env -u META_API_KEY XDG_CONFIG_HOME=%q ' "$XDG_CONFIG_HOME")
  fi
  # Muse 1.4.7 runs lifecycle hooks, given on the command line, which replaces only the events
  # it names: hooks/seat-state.sh, through the `hook` verb below, writes down its question or
  # approval going up, its question answered, an Esc and its turn's end, the four
  # adapters/muse.toml gives a state; SessionStart names the session this launch opened, for
  # its receipt (agentkit/harness/muse.py); UserPromptSubmit, where its schema names it, stamps
  # the turn alone (`hook`), with no prompt event in adapters/muse.toml.  Muse hands a hook almost
  # none of the seat's environment, so the seat's name rides in its command, and so do the pane
  # and tmux server its look needs, this launch's login (empty for the usual), its receipt and
  # the data home its sessions are logged under (1.4.15 hands a hook no XDG_DATA_HOME), which
  # only the pane's environment knows: `bash -c` writes them in where `@PANE@` stands as the
  # pane starts.  The `call` verb below keeps a model call's model and effort, the one place Muse
  # names an effort `/effort` set.  Only for a seat, and where this muse's own schema names hook
  # events (`events`); Muse's settings file is made sure of them too, for the sessions `/new`
  # opens (`wire`), and a file it cannot write leaves a seat's launch as it was.
  hooks="" pane=""
  if [ -n "${AGENTKIT_SESSION:-}" ] && events=$(events); then
    wire "$events" 2>/dev/null
    seat=$(printf 'env @PANE@ AGENTKIT_SESSION=%q bash %q' "$AGENTKIT_SESSION" \
      "$REPO/adapters/muse.sh")
    while IFS= read -r set; do
      hooks+=$(printf -- '-c %q ' "$set")
    done < <(groups "$seat" "$events" | jq -r 'to_entries[] | "hooks.\(.key)=\(.value | tojson)"')
    # shell-quoted for the hook's shell, then escaped for the JSON string that command is in
    pane=$(printf 'bash -c %q ' 'p=$({ printf "TMUX=%q TMUX_PANE=%q AGENTKIT_MUSE_RECEIPT=%q XDG_DATA_HOME=%q" "${TMUX-}" "${TMUX_PANE-}" "${AGENTKIT_MUSE_RECEIPT-}" "${XDG_DATA_HOME-}"; [ "${AGENTKIT_ACCOUNT+x}" ] && printf " AGENTKIT_ACCOUNT=%q" "$AGENTKIT_ACCOUNT"; } | jq -Rr "tojson[1:-1]"); for a; do case $a in *@PANE@*) a=${a%%@PANE@*}$p${a#*@PANE@} ;; esac; set -- "$@" "$a"; shift; done; exec "$0" "$@"')
  fi
  # Muse 1.5.5 holds a fresh login at a color picker: skip the welcome, for this launch only.  A
  # Muse that does not know the setting, as 1.5.1, refuses the whole launch, so ask it first: its
  # `exec` exits 2 on such a setting, and 1 past it, on a prompt file that is not a regular one.
  welcome="tui.welcome_shown=true"
  muse exec --provider echo --config "$welcome" --prompt-file /dev/null </dev/null >/dev/null 2>&1
  [ $? -eq 1 ] || welcome=""
  # --model/--reasoning-effort are only legal with --provider meta, so it is named here too;
  # the pane's own step goes first, so the program the line ends on is still muse itself
  # Muse 1.4.11's --yolo also removes its question tool. Keep the same workspace access
  # while letting a seat ask through its native card.
  printf '%s%spython3 %q --harness muse -- env MUSE_NO_AUTO_UPDATE=1 MUSE_LAUNCHER_INSTALL=0 %smuse %s--trust-workspace --disable-approval --disable-sandbox --provider meta --model %q --reasoning-effort %q%s%s\n' \
      "$login" "$pane" "$REPO/tools/idle-compact.py" "$rules" "$resume" "$1" "$2" "${welcome:+ --config $welcome}" "${hooks:+ ${hooks% }}" ;;
usage)
  # Recorded run quotas take precedence, even in a copied adapter without the probe helper.
  # One limit: each meter is trusted for at most its own window, so a weekly file is never
  # read more than seven days after it was written, whatever its reset timestamp says.
  now=$(date -u +%s)
  if [ -s "$QUOTA" ] &&
     jq -e --argjson now "$now" '[.meters[]? | select((.resets_at // 0) > $now)] | length > 0' \
        "$QUOTA" >/dev/null 2>&1; then
    mtime=$(stat -c %Y "$QUOTA" 2>/dev/null \
      || stat -f %m "$QUOTA" 2>/dev/null || true)
    case "$mtime" in ''|*[!0-9]*) mtime="";; esac
    if [ -n "$mtime" ] && jq -e --argjson now "$now" --argjson age "$((now - mtime))" \
        '[.meters[]? | select((.resets_at // 0) > $now and (.window_secs // 0) > $age)] | length > 0' \
        "$QUOTA" >/dev/null 2>&1; then
      # Its date to the nanosecond, from Python: stat's output differs by platform, build and
      # locale, and drops the fraction on some.
      written() {
        python3 -I -c 'import os, sys; s = os.stat(sys.argv[1]); print(s.st_mtime_ns, s.st_mtime)' \
          "$QUOTA" 2>/dev/null
      }
      seen=$(written)
      answer=$(jq -c --argjson now "$now" --argjson age "$((now - mtime))" \
        '.meters |= map(select((.resets_at // 0) > $now and (.window_secs // 0) > $age))
         | del(.measured_at)' "$QUOTA")
      # Dated by the record these bytes came from, so one rewritten meanwhile has no age, and
      # no date the turn wrote into its report stands.
      if [ -n "$seen" ] && [ "$(written)" = "$seen" ]; then
        answer=$(jq -c --argjson at "${seen#* }" '.measured_at = $at' <<<"$answer")
      fi
      printf '%s\n' "$answer"
      exit 0
    fi
    # Past its window the record would be read straight back by the probe helper below,
    # which trusts it on its reset timestamp alone: drop it so the probe answers as when
    # no record exists.
    rm -f -- "$QUOTA"
  fi
  # One supervised, cached model request; the same deadline applies through ak usage.
  here=$(cd "$(dirname "$0")" && pwd)
  [ -x "$here/muse-usage.sh" ] || {
    printf '%s\n' '{"provider":"meta","meters":[],"error":"unknown: Muse usage probe is unavailable"}'
    exit 0
  }
  exec "$here/muse-usage.sh" ;;
install)
  if program muse; then echo "muse: already installed ($(muse --version 2>/dev/null))"; exit 0; fi
  command -v curl >/dev/null || { echo "muse.sh install: curl is required" >&2; exit 2; }
  # bash, not sh: the installer uses [[ ]] throughout and dies under dash
  curl -fsSL https://dev.meta.ai/install.sh | bash && never_due ;;
login)
  program muse || { echo "muse.sh login: muse is not installed" >&2; exit 2; }
  if [ -n "${AGENTKIT_FORBID_EMAILS:-}" ]; then
    stage_py=$(python3 -I -c 'import os,sys; print(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(sys.argv[1]))),"tools","stage_login.py"))' "${BASH_SOURCE[0]}") || exit 1
    if [ "${1:-}" != again ] && [ -s "$AUTH" ]; then
      python3 -I "$stage_py" check-json muse "$AUTH" providers.meta.user_email || exit 1
      echo "muse: already logged in"; exit 0
    fi
    [ -t 0 ] || { echo "muse: not logged in; run \`$LOGIN\` in a terminal" >&2; exit 1; }
    td=${TMPDIR:-/tmp}
    stage=$(mktemp -d "${td%/}/muse-login.XXXXXX") || exit 1
    trap 'rm -rf -- "$stage"' EXIT
    chmod 700 "$stage" || exit 1
    XDG_CONFIG_HOME="$stage" MUSE_NO_AUTO_UPDATE=1 muse login || exit $?
    [ -s "$stage/muse/auth.json" ] || exit 1
    python3 -I "$stage_py" check-json muse "$stage/muse/auth.json" providers.meta.user_email || exit 1
    home || exit 2
    python3 -I "$stage_py" commit "$stage/muse/auth.json" "$AUTH" --json providers.meta.user_email
    exit $?
  fi
  if [ "${1:-}" != again ] && [ -s "$AUTH" ]; then echo "muse: already logged in"; exit 0; fi
  [ -t 0 ] || { echo "muse: not logged in; run \`$LOGIN\` in a terminal" >&2; exit 1; }
  home || exit 2
  MUSE_NO_AUTO_UPDATE=1 muse login ;;
logout)
  [ -e "$AUTH" ] || exit 0
  muse logout ;;
forget)
  [ -n "$ACCOUNT" ] || { echo "muse.sh forget: the usual login is never forgotten" >&2; exit 2; }
  rm -rf -- "$XDG_CONFIG_HOME" "$QUOTA" ;;
login-end)
  # Muse's auth file records a key and no expiry (see `auth`), and no plan's name; the email
  # is the one it signed in with
  command -v jq >/dev/null || { echo "muse.sh login-end: jq is required" >&2; exit 2; }
  email=$(jq -r '.providers.meta.user_email // empty' "$AUTH" 2>/dev/null)
  jq -nc --arg email "$email" '{email: (if $email == "" then null else $email end), ends: null,
                                plan: null}' ;;
lend)
  # Lent as it is: Muse's auth file records a key, which no renewal retires (see `auth`)
  [ $# -ge 1 ] || { echo "muse.sh lend needs <home>" >&2; exit 2; }
  command -v jq >/dev/null || { echo "muse.sh lend: jq is required" >&2; exit 2; }
  lent=$(jq -c 'select(.providers.meta.api_key | strings | test("[^[:space:]]"))
      | {ends: null, login: .}' "$AUTH" 2>/dev/null) && [ -n "$lent" ] || {
    echo "muse: no key in $AUTH to lend; run \`$LOGIN\`" >&2; exit 1; }
  [ "${2:-}" = own ] && [ -n "$ACCOUNT" ] && at=${AUTH#"$HOME/"} || at=.config/muse/auth.json
  printf '%s' "$lent" | python3 "$(dirname -- "${BASH_SOURCE[0]}")/../tools/lend.py" "$1" "$at" ;;
auth)
  # Can a headless turn authenticate right now?  Exit 0 and say so, or exit 1 with one line
  # saying why not; anything else is no answer, and the caller carries on as before.
  # Muse's auth file records a key and no expiry, so its contents are the whole answer -- a
  # file holding nothing but a newline is not a login -- and the offline stub the tests drive
  # needs none of it.  `seat` is the same login here, and is accepted and ignored.
  [ "${AGENTKIT_MUSE_PROVIDER:-meta}" = meta ] || { echo "muse: the $AGENTKIT_MUSE_PROVIDER provider needs no login"; exit 0; }
  [ -n "${META_API_KEY:-}" ] && { echo "muse: META_API_KEY is set"; exit 0; }
  grep -q '[^[:space:]]' "$AUTH" 2>/dev/null || {
    echo "muse: no $AUTH; run \`$LOGIN\`" >&2; exit 1; }
  echo "muse: the login in $AUTH is saved" ;;
hooks)
  never_due
  # A launch's own session runs its line's hooks; the file serves the sessions `/new` opens
  # (`wire`), and each seat launch makes sure of it again.
  events=$(events) || {
    echo "muse: no muse here runs hooks; its seats are read off the screen"; exit 0; }
  wire "$events" || exit 1
  echo "muse: hooks.${events// //} -> $REPO/adapters/muse.sh in" \
       "${XDG_CONFIG_HOME:-$HOME/.config}/muse/settings.json" ;;
hook)
  # One event of a seat's muse, handed to hooks/seat-state.sh in the shape it reads.  A tool
  # batch names its tools inside it, so it goes on named for its first, as a tool's own hook
  # is.  A question's notice names only the folder, so it goes on saying the question: the
  # first row under the dialog's running `Request user input` line on the seat's own pane,
  # where its launch named the pane; python3, which every host has, bounds the read.
  payload=$(cat)
  event=$(jq -r '.hook_event_name // empty' <<<"$payload" 2>/dev/null)
  # The session this launch opened goes into its receipt (agentkit/harness/muse.py `started`).
  # It is no state of the seat's.
  if [ "$event" = SessionStart ]; then
    [ -z "${AGENTKIT_MUSE_RECEIPT:-}" ] || python3 -c 'import json, sys
sys.path.insert(0, sys.argv[1])
from agentkit.harness import muse
muse.started(sys.argv[2], json.load(sys.stdin))' "$REPO" "$AGENTKIT_MUSE_RECEIPT" <<<"$payload" 2>/dev/null
    exit 0
  fi
  # Every reader of `plan.prompted` asks this stamp, and the owner, 26 Nov 2026, of what was
  # built for Claude Code: "I want you to also apply to every other harness. All should work
  # the same way with ak."  Write it as `looker.prompted` does first, and nothing else: no
  # prompt event in adapters/muse.toml, no hook fact and no look; a seat launched without this
  # hook does not pick it up from settings.json after `/new`.
  if [ "$event" = UserPromptSubmit ]; then
    if [ -n "$from_settings" ]; then
      prev="" hooked=""
      while IFS= read -r -d '' arg; do
        [ "$prev" = -c ] && case $arg in hooks.UserPromptSubmit=*) hooked=1; break ;; esac
        prev=$arg
      done 2>/dev/null </proc/"$PPID"/cmdline
      [ -n "$hooked" ] || exit 0
    fi
    [ -n "${AGENTKIT_SESSION:-}" ] && [ "${AK_RUN_ROLE:-}" != worker ] &&
      ! jq -e -f "$REPO/hooks/sub-agent.jq" <<<"$payload" >/dev/null 2>&1 && (
      umask 077
      python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from agentkit import config
seat = sys.argv[2]; at = config.heard_at(seat)
config.write_latch(config.stop_path(seat), {"session": seat, "turn": at, "blocks": 0})' \
        "$REPO" "$AGENTKIT_SESSION"
    ) >/dev/null 2>&1
    exit 0
  fi
  asked=""
  [ "$(jq -r '.notification_type // empty' <<<"$payload" 2>/dev/null)" = question_prompt ] &&
    [ -n "${TMUX_PANE:-}" ] &&
    asked=$(python3 -c 'import subprocess, sys
print(subprocess.run(["tmux", "capture-pane", "-p", "-J", "-t", sys.argv[1]],
                     capture_output=True, encoding="utf-8", errors="replace", timeout=5).stdout)' \
      "$TMUX_PANE" 2>/dev/null | awk '
      /Request user input .* — running / { q = ""; under = 1; next }
      under && NF { q = $0; under = 0 }
      END { gsub(/^ +| +$/, "", q); print q }')
  # A turn's end -- a Stop, a StopFailure, an Esc's Interrupt -- names the session it ran in,
  # which the seat goes on in or keeps (agentkit/harness/muse.py `follow`) before
  # hooks/seat-state.sh's look reads it.  A Stop hands over the work its session's log has
  # running in the background, as Claude's does (`background_tasks`); a log it cannot read hands
  # over nothing, as before.
  held=null
  case $event in Stop|StopFailure|Interrupt)
    held=$(python3 -c 'import contextlib, json, sys
sys.path.insert(0, sys.argv[1])
from agentkit.harness import muse
event = json.load(sys.stdin)
with contextlib.suppress(Exception):    # the seat stays where it was, and its state still goes
    muse.follow(sys.argv[2], {**event, "hook_event_name": "Stop"}
                if event.get("hook_event_name") == "StopFailure" else event, int(sys.argv[3]))
print(json.dumps(muse.background(event["session_id"]) if event["hook_event_name"] == "Stop"
                 else None))' "$REPO" "${AGENTKIT_SESSION:-}" "$PPID" <<<"$payload" 2>/dev/null) ||
      held=null ;;
  esac
  jq -c --arg asked "$asked" --argjson held "$held" '(if .tool_calls then .tool_name //= .tool_calls[0].tool_name else . end)
    | if $asked == "" then . else .message = $asked end
    | if $held == null then . else .background_tasks = $held end' <<<"$payload" |
    bash "$REPO/hooks/seat-state.sh" ;;
call)
  # Keep the seat's model and effort where its session has a log. Muse 1.4.28's reminder
  # observer shares that session id but runs Spark at minimal with one tool and options for
  # all four other providers. Skip it so only the seat's calls can move its model or effort.
  # Muse goes on with the call while this runs, so the hooks of two calls
  # can finish in either order: each report is a file of its own, named by the moment its hook
  # began (agentkit/harness/muse.py `called` reads the latest), and one finding a later call's
  # leaves it.  A call that keeps the report as it was dates it anew all the same: the seat may
  # have been moved on `c` and back inside Muse since, and only what is newer than its last move
  # counts (watch.follow_model).  Only a changed one starts the seat's look, as a Claude seat's
  # status render does (hooks/claude-status.sh): it runs on every call, so one that changes
  # nothing runs no Python past whose it is.  It prints nothing, as Muse was checked running it.
  at=$(jq -nr 'now * 1e6 | floor') || exit 0     # before the call is read, however long that takes
  report=$(jq -er 'select(.session_id | strings | test("^[A-Za-z0-9_-]+$"))
      | select(.model | strings | length > 0)
      | select((.tool_count == 1 and .model == "muse-spark-1.3"
          and .options["meta.reasoning.effort"] == "minimal"
          and (["anthropic", "openai", "local", "openrouter"] -
               (.options | keys | map(split(".")[0])) == [])) | not)
      | .session_id, ({model, effort: .options["meta.reasoning.effort"]} | tojson)' 2>/dev/null) ||
    exit 0
  sid=${report%%$'\n'*} report=${report#*$'\n'}
  logs=("${XDG_DATA_HOME:-$HOME/.local/share}"/muse/sessions/*/*/*/"$sid"/session.jsonl)
  [ -e "${logs[0]}" ] || exit 0
  kept=("$STATE/model-$sid".*.json)      # earliest first: every moment has sixteen digits
  last=${kept[${#kept[@]}-1]} mine="$STATE/model-$sid.$at.json"
  [[ ! -e $last || $last < $mine ]] || exit 0
  was=$(cat -- "$last" 2>/dev/null)
  tmp=$(mktemp "$STATE/.model-$sid.XXXXXX" 2>/dev/null) || exit 0
  printf '%s\n' "$report" >"$tmp" && mv -f -- "$tmp" "$mine" || { rm -f -- "$tmp"; exit 0; }
  rm -f -- "${kept[@]}"
  [ "$was" != "$report" ] && [ -n "${TMUX:-}" ] && [ -n "${TMUX_PANE:-}" ] || exit 0
  ( python3 -c 'import contextlib, os, sys
sys.path.insert(0, sys.argv[1])
from agentkit import watch
with contextlib.suppress(OSError):
    os.setsid()     # a session of its own: Muse ending the hook ends none of this
watch.hook_look(sys.argv[2])' "$REPO" "$AGENTKIT_SESSION" </dev/null >/dev/null 2>&1 & ) ;;
models)
  # muse has no command that lists its models, but `muse serve` speaks MSP on stdio (`muse
  # schema`), and its `model/list` names the models this login's provider catalog offers,
  # newest first, each with its reasoning-effort `variants`, weakest first, and its labels
  # the ids themselves (1.4.1).  Asked once, stdin closed, so the host answers and exits; no
  # session is started or kept.  A listing that fails or names nothing -- a login-less host
  # lists none -- fails: config.catalog decides what stands in, and how long it waits.
  listed=$(printf '%s\n' \
      '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"clientInfo":{"name":"agentkit","version":"1"}}}' \
      '{"jsonrpc":"2.0","method":"initialized"}' '{"jsonrpc":"2.0","id":2,"method":"model/list"}' \
    | muse serve --no-session-log 2>/dev/null | jq -r 'select(.id == 2) | .result.models[]
      | [.modelId, .displayLabel, (.variants | if type == "array" then join(" ") else "" end)]
      | @tsv') && [ -n "$listed" ] || exit 1
  printf '%s\n' "$listed" ;;
*)
  echo "usage: muse.sh run <model> <effort> <workspace> <prompt-file> <out-dir> [session-id] | muse.sh usage | muse.sh interactive <model> <effort> [session-id [new]] | muse.sh install | muse.sh login [again] | muse.sh logout | muse.sh forget | muse.sh login-end | muse.sh lend <home> [own] | muse.sh auth [seat] | muse.sh hooks | muse.sh hook | muse.sh call | muse.sh models" >&2
  exit 2 ;;
esac
