#!/bin/bash
# The suite helper (agentkit/helper.py), run over ssh as `bash -c <linux.sh this> mac.sh VERB
# ...`: the verbs every kind of machine shares, and what each does its own way in a function
# picked by `uname`: a Mac's here, so this file alone, as an ak updated under a running suite
# still sends it, runs a Mac as before; Linux's in linux.sh. macOS bash is 3.2. Exits match
# helper.py: 251 battery or lid closed, 252 no room, 253 container or preparation failure; 255
# belongs to ssh. A piece keeps its own exit.
export ROOT="$HOME/.agentkit-helper"
export MIRRORS="$ROOT/mirrors"   # each repository's history, kept between its suites
unset notice
# darwin: a Mac's own, while it is on its charger with its lid open: each piece in a Linux VM of
# Apple's `container`.
darwin() {
  export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
  export COPYFILE_DISABLE=1    # macOS tar adds `._` files of metadata to a tar otherwise
  # A Mac closed since ak's last check still wakes for the network: its lid refuses too. ioreg is
  # read whole, as one cut short by a reader that stopped would read as open under pipefail.
  on_power() {
    pmset -g batt 2>/dev/null | head -1 | grep -q "'AC Power'" || return
    case $(ioreg -r -k AppleClamshellState -d 4 2>/dev/null) in
      *'"AppleClamshellState" = Yes'*) return 1 ;;
    esac
  }
  lock() { lockf -k "$@"; }
  trylock() { lockf -k -t 0 "$@"; }
  # A separate volume can start at any directory, including the tree itself. Compare each
  # directory's device with the tree's parent, without descending into mounted volumes.
  unmounted() (
    local device format=-f    # BSD stat, or GNU stat on PATH
    if device=$(stat -c %d "${1%/*}" 2>/dev/null); then format=-c
    else device=$(stat -f %d "${1%/*}") || exit 1; fi
    [ -n "$device" ] && [ "$(stat "$format" %d "$1")" = "$device" ] || exit 1
    set -o pipefail
    find "$1" -xdev -type d -exec stat "$format" %d {} + |
      awk -v device="$device" '$0 != device {exit 1} END {if (!NR) exit 1}'
  )
  # probe: `container` is up, started where it was not; the Mac's CPUs and load.
  probe() {
    { container system status || container system start --enable-kernel-install; } \
      >/dev/null 2>&1 || return
    cpus=$(sysctl -n hw.ncpu)
    load=$(sysctl -n vm.loadavg | awk '{print $2}')
    room=$(room)
  }
  # hold_cpus [CPUS [KIND [MEMORY_MB]]]: a Mac shares its VMs by memory alone.
  hold_cpus() { held=; [ -z "$3" ] || room=$(room) || return 253; }
  preparing() { :; }    # only a machine ak rents is asked how long it has held nothing
  # left: the MiB ak's VMs here may still be given. Together they get at most half of what would
  # be free without them, so the Mac stays its owner's: half of what macOS calls free and what
  # they hold, less what they were given. The VMs running are the truth: one counts exactly while
  # it runs. Stats that fail count nothing held, which only gives less.
  left() {
    vms=$(container list --all --format json) || return
    stats=$(container stats --no-stream --format json 2>/dev/null) || stats=
    free=$(( $(sysctl -n hw.memsize) / 1048576 *
      $(memory_pressure -Q | awk -F': *' '/free percentage/ {print $2 + 0}') / 100 ))
    jq -nr --argjson vms "$vms" --argjson stats "${stats:-[]}" --argjson free "$free" '
      [$vms[] | select(.status.state == "running" and (.configuration.id | startswith("ak-")))]
      | (map(.configuration.id)) as $ids
      | ([$stats[] | select(.id | IN($ids[])) | .memoryUsageBytes] | add // 0) as $held
      | ((($free * 1048576 + $held) / 2 - (map(.configuration.resources.memoryInBytes) | add // 0))
         / 1048576 | floor), $ids[]'
  }
  # running NAME: is the VM NAME running?
  running() {
    container list --all --format json | jq -e --arg id "$1" \
      'any(.[]; .configuration.id == $id and .status.state == "running")' >/dev/null
  }
  # tags NAME: the images of the repository NAME, as NAME:TAG.
  tags() (
    set -o pipefail
    container image ls | awk -v name="$1" 'NR > 1 && $1 == name {print $1":"$2}'
  )
  # bare: image references without registry or namespace, tagged `latest` where untagged, as
  # `container ls`, `container image ls` and FROM each write one image differently; an image
  # matching another of its name elsewhere stays rather than going while a VM uses it.
  bare() { sed -e 's,.*/,,' -e '/:/!s/$/:latest/'; }
  # drop: deletes the images named on stdin, but those a suite here prepared and has not finished
  # with or a container uses; fails, deleting none, while the containers or any suite's image are
  # unknown. Under the build lock, so a suite either is named here already or finds its image
  # gone and builds it. The shell itself looks for each: a `grep -q` that stops at its match can
  # fail the pipe under pipefail, and a kept image would read as one to delete.
  drop() {
    local failed=0 nl=$'\n'
    vms=$(container ls --all 2>/dev/null) && pins=$(image_pins 2>/dev/null) || return 1
    keep=$({ printf '%s\n' "$pins"
      printf '%s\n' "$vms" | awk 'NR > 1 {print $2}'; } | bare)
    while read -r old; do
      [ -n "$old" ] || continue
      case $nl$keep$nl in *"$nl$(printf '%s\n' "$old" | bare)$nl"*) continue ;; esac
      container image delete "$old" >/dev/null 2>&1 || failed=1
    done
    return "$failed"
  }
  building() { :; }    # `images` does it: any build's end stops the builder of all
  has_image() { container image inspect "$1" >/dev/null 2>&1; }
  # named IMAGE: ak's name, the Mac's user's ids after its tag, as `images` makes `ak` theirs: an
  # image built for another uid, in which each turn here would go home (turn.sh), is never used.
  named() { echo "$1-$(id -u)-$(id -g)"; }
  # images KEY IMAGE, under the build lock, as any build's end stops the builder of all: the
  # suite's image, built unless the Mac has it, handed the Mac's user and group ids as on Linux.
  images() {
    base= built=0
    has_image "$2" || {
      # The recipe stays outside its build's context, which holds only the files it copies.
      cd "$ROOT/$1" && mkdir -p context || exit 253
      base=$(awk '$1 == "FROM" {print $2; exit}' image/Containerfile)
      has_image "$base" && base=
      container build --progress plain -t "$2" --build-arg "AK_UID=$(id -u)" \
        --build-arg "AK_GID=$(id -g)" -f "$PWD/image/Containerfile" context </dev/null \
        >build.log 2>&1
      built=$?
      container builder stop >/dev/null 2>&1
    }
    # With this one in place, the repository's other images go once no suite here names them, at
    # the first prepare after, built or not; the base a build fetched goes even when the build
    # failed, so the Mac holds the one image. The owner's own images stay, the base too where they
    # had it before. A base fetched while a suite's image was unknown stays as theirs: taking it
    # later could take a tag they pulled since. The stopped builder goes with its cache: only a
    # changed recipe's build could use it, and it kept every build's layers (27 GB in ten days).
    { [ "$built" != 0 ] || tags "${2%:*}" | grep -vxF "$2"; echo "$base"; } | drop
    container builder delete >/dev/null 2>&1
    [ "$built" = 0 ] || exit 253
    return 0
  }
  # awake, from `run`, `turn` and `collect`: keeps the Mac awake from the verb's start until 60s
  # after it ends, detached with no open file of the verb so ssh ends with the verb.
  awake() {
    ( trap '' HUP
      for fd in /dev/fd/*; do fd=${fd##*/}; [ "$fd" -gt 2 ] && eval "exec $fd>&-"; done
      caffeinate -is sh -c 'while kill -0 "$1" 2>/dev/null; do sleep 0.1; done; sleep 60' _ $$ &
    ) </dev/null >/dev/null 2>&1
  }
  # start, from `run`, with piece.sh's arguments: the piece's VM. psi=1: the suite sizes its pool
  # from pressure; an unmasked /proc lets its sandbox mount one.
  start() {
    caffeinate -is container run --rm --init --progress none --kernel-arg psi=1 --masked-path NONE \
      --read-only-path NONE --no-dns --cpus "$cpus" --memory "${memory}m" --name "$name" \
      --volume "$D:/in:ro" --volume "$M:/mirror:ro" --volume "$out:/out" "$image" \
      /bin/bash /in/piece.sh "$@"
  }
  # start_turn, from `turn`: `start`'s VM with a network, as its volumes' owner, Linux's volumes.
  start_turn() {
    caffeinate -is container run --rm --init --progress none --kernel-arg psi=1 --masked-path NONE \
      --read-only-path NONE --user "$(id -u):$(id -g)" --memory "${memory}m" --name "$name" \
      --volume "$D:/in" --volume "$M:/mirror:ro" --volume "$H:/harness:ro" "${volumes[@]}" \
      "$image" /bin/bash /in/turn.sh "$@"
  }
  stop() { container stop "$1"; }
  # follow LOG PID, for `turn`: LOG streamed, a cut LOG from its start, until PID ends, all sent;
  # counts sent bytes so a read a cut cut short never skips what follows.
  follow() {
    local sent=0 up size n; exec 4>&1
    while :; do
      kill -0 "$2" 2>/dev/null; up=$?
      size=$(wc -c 2>/dev/null <"$1") && size=$((size + 0)) || size=0
      [ "$size" -ge "$sent" ] || sent=0
      [ "$size" -le "$sent" ] || {
        n=$(exec 5>&1 2>/dev/null; tail -c "+$((sent + 1))" "$1" | tee >(wc -c >&5) >&4)
        sent=$((sent + n))
      }
      [ "$up" = 0 ] || break
      sleep 0.2
    done
  }
  # processes KEY, for `processes`: Linux's lines, read off the VM's /proc by /bin/bash alone, the
  # one program turn.sh needs (the image need hold no `ps` nor anything on PATH). Uptime in
  # hundredths less stat's start tick (100/s) less one, over 100, floored at 0; every byte of argv
  # outside printable ASCII is `?`, as `ps` shows it in C, so Python's splitlines finds one line
  # each, chunked so a huge argv stays linear. Capturing stderr beside the row skips any directory
  # whose stat or cmdline fails to open or read.
  processes() {
    container exec "ak-$1-turn" /bin/bash -c '
      LC_ALL=C
      up=
      read -r up _ </proc/uptime || [ -n "$up" ] || exit
      up=$((10#${up/./}))
      printf -v ok "\001"
      for p in /proc/[0-9]*; do
        set -f
        case ${p##*/} in *[!0-9]*) continue ;; esac
        row=$(
          exec 2>&1
          stat=
          IFS= read -r -d "" stat <"$p/stat"
          [ -n "$stat" ] || exit
          case $stat in *") "*) set -- ${stat##*) } ;; *) exit ;; esac
          case ${20:-} in ""|*[!0-9]*) exit ;; esac
          out= sep= c=
          while IFS= read -r -d "" -n 1024 c; do
            out+="$sep${c//[![:print:]]/?}"
            [ "${#c}" -lt 1024 ] && sep=" " || sep=
          done <"$p/cmdline" || exit
          [ -z "$c" ] || out+="$sep${c//[![:print:]]/?}"
          printf "%s%s %s" "$ok" $((up > 10#${20} + 1 ? (up - 10#${20} - 1) / 100 : 0)) "$out"
        )
        case $row in "$ok"*) printf "%s\n" "${row#?}" ;; esac
      done'
  }
}
# locked FILE COMMAND...: COMMAND, a program or a function here, runs holding FILE's lock, which
# the kernel drops when its holder dies; suites preparing at once share the machine by these locks.
# try_locked runs nothing while another holds FILE.
locked() { holding lock "$@"; }
try_locked() { holding trylock "$@"; }
holding() { "$1" "$2" bash -c "$(declare -f)"'
  "$@"' mac.sh "${@:3}"; }
# held FLAG PID, under a lock: says it holds the lock by deleting FLAG, then keeps it until FLAG
# is back or PID has ended.
held() { rm "$1"; until [ -e "$1" ] || ! kill -0 "$2"; do sleep 0.1; done; rm -f "$1"; }
# named IMAGE, from `prepare`: the name the suite's image has here, ak's unless the machine's kind
# names it its own way.
named() { echo "$1"; }
awake() { :; }
# reservations [TREE]: CPUs, the first VM's MiB if quoted, and key. A piece can spend its
# own tree's reservation. Look up the file directly so an inaccessible sibling cannot
# hide the other reservations.
reservations() (
  shopt -s dotglob nullglob
  # A release can remove a listed file, finish even its directory. Discard a partial scan
  # and look again, but never offer space on a persistent read failure.
  for attempt in 1 2 3; do
    slots=()
    for tree in "$ROOT"/*; do
      [ "$tree" != "$1" ] && [ ! -L "$tree" ] && [ -f "$tree/reserved" ] &&
        slots+=("$tree/reserved")
    done
    [ "${#slots[@]}" != 0 ] || exit 0
    rows=$(find "${slots[@]}" -maxdepth 0 -type f -mmin -2 -exec awk '{
      n = split(FILENAME, path, "/"); print $1, (NF > 1 ? $2 : 0), path[n-1]
    }' {} + 2>/dev/null) &&
      { printf '%s\n' "$rows"; exit; }
  done
  exit 1
)
# unstarted FIELD NAMES CLAIMS: sum FIELD (1: CPUs, 2: MiB) of CLAIMS whose suite has no
# counted test piece in NAMES. A piece is `ak-<key>-<n>-<total>` (helper._vm); turns (`-turn`)
# keep their claim until `started` removes it.
unstarted() {
  printf '%s\n' "$2" "$3" | awk -v field="$1" '
    NF == 1 && sub(/^ak-/, "") && sub(/-[0-9]+-[0-9]+$/, "") {running[$0] = 1}
    NF >= 3 {
      if (field == 2 ? ($2 !~ /^[0-9]+$/) : ($1 !~ /^[0-9]+(\.[0-9]+)?$/)) exit 1
      if (!($3 in running)) sum += $field
    }
    END {if (field == 2) printf "%.0f\n", sum; else print sum + 0}'
}
# room [TREE]: probe does not wait behind VM starts. Read quotes first so a handoff between
# readings cannot hide both the quote and the VM. `left` gives the MiB then the names it
# counted, so a visible piece (helper._vm) replaces its quote even before `started` removes it.
room() (
  nl=$'\n'
  set -o pipefail
  claims=$(reservations "$1") && available=$(left) || exit 1
  mb=${available%%"$nl"*}
  case $available in *"$nl"*) names=${available#*"$nl"} ;; *) names= ;; esac
  unclaimed "$mb" "$names" "$claims"
)
unclaimed() {
  local held
  [[ $1 =~ ^-?[0-9]+$ ]] && held=$(unstarted 2 "$2" "$3") || return 1
  echo $(( $1 - held ))
}
# admit KEY CPUS KIND MEMORY_MB, under suites.lock. A retry (exit 3) replaces its own quote.
admit() {
  local held= room=
  rm -f "$ROOT/$1/reserved" || exit 253
  if [ -n "$4" ]; then
    # A glob over an unlistable root would let every new suite quote the same room.
    [ -r "$ROOT" ] && [[ $4 =~ ^[0-9]+$ ]] || exit 253
  fi
  hold_cpus "$2" "$3" "$4" || exit
  if [ -n "$4" ]; then
    [[ $room =~ ^-?[0-9]+$ ]] || exit 253
    [ "$4" -le "$room" ] || exit 252
  fi
  [ -n "$held$4" ] || return 0
  mkdir -p "$ROOT/$1" && echo "${held:-0}${4:+ $4}" >"$ROOT/$1/reserved" || exit 253
}
# Only once the VM is visible or ended, still under vms.lock, can its quote go.
started() { [ ! -e "$D/reserved" ] || locked "$ROOT/suites.lock" rm -f "$D/reserved"; }
# admitted START ARGS..., from `run` and `turn`: START ARGS, container $name, once $memory MiB fit.
admitted() {
  session=$PPID
  until [ "$session" -le 1 ] || ps -o comm= -p "$session" | grep -q sshd; do
    session=$(ps -o ppid= -p "$session" | tr -d ' ')
  done
  # Containers are admitted one at a time, each running before the next is weighed, so those placed
  # at once never get more together than `left` allows; one that does not fit runs on ak's host.
  flag=$D/$name.admit
  : >"$flag" && { locked "$ROOT/vms.lock" held "$flag" $$ </dev/null >/dev/null 2>&1 & }
  while [ -e "$flag" ]; do kill -0 $! 2>/dev/null || exit 253; sleep 0.1; done
  room=$(room "$D") || exit 253
  [ "$memory" -le "$room" ] || exit 252
  if [ -n "${notice:-}" ]; then
    # A closed notice pipe is optional: isolate SIGPIPE and errors so dispatch and status stay untouched.
    # NUL introduces the per-command token on this opt-in stdout channel (piece_activity.py):
    # startup banners are NUL-free text and binary diagnostics or command output go to stderr.
    ( trap '' PIPE; printf '\0%s\n' "$notice" ) 2>/dev/null || :
    exec >/dev/null
    "$@" >&2 &
  else
    "$@" &
  fi
  vm=$!
  # It stops once ak's ssh session ends or the machine leaves its charger or closes its lid; the
  # stop is repeated until START ends, so a container that comes up after the first stop stops too.
  ( lost=253
    while ps -p "$session"; do
      on_power || { lost=251; break; }
      sleep 5
    done
    echo "$lost" >"$D/$name.lost"
    while ps -p "$vm"; do stop "$name"; sleep 1; done ) >/dev/null 2>&1 &
  # The next is weighed once this one runs, or has ended: stopped while starting, it ends.
  until running "$name" || ! kill -0 "$vm" 2>/dev/null; do sleep 0.2; done
  started
  : >"$flag"
  wait "$vm"
  code=$?
  kill $! 2>/dev/null; wait $! 2>/dev/null
  [ ! -e "$D/$name.lost" ] || exit "$(cat "$D/$name.lost")"
  exit "$code"
}
# absent PATH: PATH names nothing, as its nearest existing parent, through further unresolved
# links but no loop, is no directory or one we can search. It prints the paths it looked at.
absent() {
  local path=$1 target hops=0
  while [ ! -e "$path" ]; do
    printf '%s\n' "$path"
    if [ -L "$path" ]; then
      [ "$((++hops))" -le 40 ] || return 1
      target=$(readlink -n "$path" && echo .) || return 1
      target=${target%.}    # keep trailing newlines in the target
      case $target in
        /*) path=$target ;;
        *) path=${path%/*}/$target ;;
      esac
    else
      path=${path%/*}
      [ -n "$path" ] || path=/
    fi
  done
  printf '%s\n' "$path"
  [ "$path" != "$1" ] && { [ ! -d "$path" ] || [ -x "$path" ]; }
}
# image_pins: the images the suites here prepared, failing unless it listed ROOT and read each or
# found it absent twice along the same paths (a glob silently falls back when listing fails). Of
# two looks one saw no change, so any single change fails them or came after the read last looked
# at what it changed.
image_pins() (
  set -o pipefail
  find "$ROOT/." -mindepth 1 -maxdepth 1 -print0 | {
    names=()
    while IFS= read -r -d '' suite; do
      path=$ROOT/${suite#"$ROOT/./"}/image/name
      if [ -f "$path" ]; then
        names+=("$path")
      else
        seen=$(absent "$path") && again=$(absent "$path") && [ "$again" = "$seen" ] || exit 1
      fi
    done
    [ "${#names[@]}" = 0 ] || cat "${names[@]}"
  }
)
# removable TREE: rm -rf can take every directory of TREE. Paths are read as bytes, so even an
# incomplete multibyte character cannot hide a NUL; only a walk that ended adds the empty record.
removable() {
  local dir seen=
  while LC_ALL=C IFS= read -r -d '' dir; do
    if [ -z "$dir" ]; then [ -n "$seen" ]; return; fi
    [ -r "$dir" ] && [ -w "$dir" ] && [ -x "$dir" ] || return 1
    seen=1
  done < <(
    # Root's access checks alone would accept even a mode-000 directory.
    set -- "$1" -xdev -type d -print0
    [ "$EUID" != 0 ] || set -- "$@" ! -perm -700 -exec false {} +
    find "$@" && printf '\0')
  return 1
}
# remove_tree TREE [COMMAND...]: TREE goes after COMMAND, unless rm -rf could stop partway and
# leave it without its pins. Never through a mount, even one that came meanwhile.
remove_tree() {
  [ -w "${1%/*}" ] && [ -x "${1%/*}" ] && unmounted "$1" && removable "$1" && "${@:2}" &&
    unmounted "$1" && rm -rf -- "$1"
}
# expired TREE AGE: TREE is a directory, unchanged for AGE as `find -mtime` reads it.
expired() {
  local found
  found=$(find "$1" -maxdepth 0 -type d -mtime "$2") && [ -n "$found" ]
}
expire_suite() { locked "$ROOT/suites.lock" expired "$@" && remove_tree "$1"; }
# expire_suites, from `prepare`: dead callers' trees go after a day; the locks and harness programs
# stay. Only this sweeper can create a key's lock. Release it before removing its name.
expire_suites() {
  local age=+1
  find "$ROOT" -mindepth 1 -maxdepth 1 -type d ! -name mirrors ! -name harness -mtime "$age" \
    -print0 | while LC_ALL=C IFS= read -r -d '' old; do
      keylock="$ROOT/.expiring-${old##*/}.lock"
      locked "$keylock" expire_suite "$old" "$age"
      rm -f "$keylock"
    done
}
# copy_images COPY, under the build lock and the copy's: its images go, found by its name; a
# failed listing fails too, so the copy stays for the next sweep.
copy_images() {
  local images
  images=$(tags "ak-helper-${1##*/}") && drop <<<"$images"
}
# expire_copy COPY AGE, under its lock, so no prepare can make the copy again before it went. The
# build lock is only tried: an older mac.sh, still sent, holds it while it waits for this one.
expire_copy() { expired "$@" && remove_tree "$1" try_locked "$ROOT/build.lock" copy_images "$1"; }
# expire_mirrors, from `prepare`: a repository's history unused for a week goes, its images first.
expire_mirrors() {
  local age=+7
  find "$MIRRORS" -mindepth 1 -maxdepth 1 -type d -mtime "$age" -print0 |
    while LC_ALL=C IFS= read -r -d '' old; do try_locked "$old.lock" expire_copy "$old" "$age"; done
}
# sealed TREE: what `run` and a piece (piece.sh) read of the suite's TREE, each file's checksum,
# size and name, its AK_ files by the variables piece.sh names them in: `prepare` keeps it as
# `seal`, which `keep` finds unchanged. Inputs stay local regular files across cksum.
sealed() (
  export LC_ALL=C; shopt -s nullglob
  regular() { [ ! -L image ] && [ -d image ] &&
    for f; do [ -f "$f" ] && [ ! -L "$f" ] || return; done; }
  cd "$1" && set -- piece.sh heads image/name AK_* && regular "$@" && cksum "$@" && regular "$@"
)
# Even init can write outside the copy through Git's inherited paths.
local_paths() {
  [ ! -L "$MIRRORS" ] && [ ! -L "$1" ] &&
    [ -z "$GIT_DIR$GIT_COMMON_DIR$GIT_OBJECT_DIRECTORY$GIT_ALTERNATE_OBJECT_DIRECTORIES" ] &&
    [ -z "$GIT_SHALLOW_FILE$GIT_GRAFT_FILE$GIT_CONFIG" ]
}
init_copy() {
  local_paths "$1" || return 1
  # Another prepare can expire even this copy before history takes its lock again.
  if [ -d "$1" ]; then unmounted "$1" && touch -c "$1"
  else git init -q --bare "$1"; fi
}
# local_store COPY, under its lock: only the bare store we build. The lock cannot keep borrowed
# objects here, and a shallow or partial clone lets Git deliberately leave history out.
local_store() {
  local suspect
  local_paths "$1" && [ -d "$1" ] && unmounted "$1" || return 1
  suspect=$(find "$1" -name '*.promisor' -o ! -type d \( ! -type f -o -links +1 \)) || return 1
  [ -z "$suspect" ] && [ ! -e "$1/.git" ] && [ ! -e "$1/commondir" ] &&
    [ ! -e "$1/objects/info/alternates" ] && [ ! -e "$1/shallow" ] && [ ! -e "$1/info/grafts" ] &&
    [ "$(git --git-dir="$1" rev-parse --is-bare-repository)" = true ] || return 1
  git -C "$1" config --get-regexp \
    '^(extensions\.partialclone|remote\..*\.(promisor|partialclonefilter))$' >/dev/null
  [ "$?" = 1 ]
}
# healthy COPY [VERIFIED], under its lock: resolving a commit doesn't read its old blobs.
# Return the object file checksums. Only an exact match with files already verified under
# this lock lets us check just connectivity. Another suite pinning the same tips costs no walk.
healthy() (
  local_store "$1" && cd "$1" || exit 1
  set -o pipefail
  export LC_ALL=C
  files=$(find objects -type f -exec cksum {} + | sort) || exit 1
  inventory=$({ git --git-dir=. for-each-ref --format='%(objectname)' | sort -u &&
    printf '%s\n' "$files"; } | cksum) || exit 1
  [ -n "$inventory" ] || exit 1
  printf '%s\n' "$files"
  if [ -e checked ]; then
    printf '%s\n' "$inventory" | cmp -s - checked && exit 0
    [ "$?" = 1 ] || exit 1
  fi
  walk=
  if [ "$#" = 2 ] && [ "$files" = "$2" ]; then walk=--connectivity-only; fi
  git --git-dir=. fsck $walk --no-dangling --no-reflogs >/dev/null 2>&1 &&
    printf '%s\n' "$inventory" >checked.part && mv -f checked.part checked
)
# known COPY, under the same lock as expiry: mark the copy in use for the coming prepare.
known() {
  [ -e "$1" ] || [ -L "$1" ] || return 0
  healthy "$1" >/dev/null && touch -c "$1" || return 1
  git -C "$1" rev-parse -q --verify refs/known/base || [ "$?" = 1 ]
}
# history KEY COPY, under the copy's lock: the parcel's history into the repository's copy. Refs
# keep each suite's own commits while its directory lives and the last suite's origin branch,
# for `known`; git's gc drops the rest two weeks on. A copy gone since `known` answered lacks
# what the parcel left out: exit 3, and helper.py sends the whole history.
history() {
  [ -e "$2" ] || [ -L "$2" ] || exit 3
  verified=$(healthy "$2") || exit 253
  read -r tree base <"$ROOT/$1/heads" || exit 3
  bundle=$ROOT/$1/repo.bundle
  if [ -e "$bundle" ]; then
    # unbundle checks the header and prerequisites but runs index-pack without --strict.
    # Let Git verify the header, then check each incoming object as the pack is read.
    git -C "$2" bundle verify "$bundle" >/dev/null 2>&1 || exit 3
    if pack=$({ while IFS= read -r line && [ -n "$line" ]; do :; done
      git -C "$2" index-pack --stdin --fix-thin --strict; } <"$bundle" 2>/dev/null); then
      # index-pack checked the input. Verify the files on disk after recording their
      # checksums, so any later change forces a full check.
      read -r _ hash <<<"$pack"
      added=$(cd "$2" && cksum objects/pack/pack-"$hash".*) || exit 253
      git -C "$2" verify-pack "objects/pack/pack-$hash.idx" >/dev/null 2>&1 || exit 253
      verified=$(printf '%s\n' ${verified:+"$verified"} "$added" | LC_ALL=C sort -u) || exit 253
    else
      # Some old trees (zero-padded modes) only warn in fsck. Drop the rejected temporary
      # pack and let a full check decide before pinning the new commits.
      rm -f "$2"/objects/pack/tmp_pack_* && git -C "$2" bundle unbundle "$bundle" >/dev/null ||
        exit 3
      verified=$(healthy "$2") || exit 253
    fi
    # verify checks prerequisites, but the pack must also supply the advertised tips.
    tips=$(git -C "$2" bundle list-heads "$bundle") || exit 3
    while read -r tip ref; do git -C "$2" cat-file -e "$tip" || exit 3; done <<<"$tips"
  fi
  rm -f "$bundle" && git -C "$2" cat-file -e "$tree^{commit}" &&
    git -C "$2" update-ref "refs/suites/$1/tree" "$tree" &&
    { [ -z "$base" ] || { git -C "$2" update-ref "refs/suites/$1/base" "$base" &&
      git -C "$2" update-ref refs/known/base "$base"; }; } || exit 3
  git -C "$2" for-each-ref --format='%(refname:lstrip=2)' refs/suites | while read -r ref; do
    [ -d "$ROOT/${ref%/*}" ] || git -C "$2" update-ref -d "refs/suites/$ref"; done
  git -C "$2" -c gc.autoDetach=false gc --auto --quiet >/dev/null 2>&1 || exit
  healthy "$2" "$verified" >/dev/null || exit 253
}
# reuse KEY COPY, under the copy's lock: `history` for a warm suite, whose two commits the copy has
# already. It changes no other ref, and pins them only once whole: a pin on history with a gap
# would fail `healthy`, and with it every later suite of the repository.
reuse() {
  [ -e "$2" ] || [ -L "$2" ] || return 3
  verified=$(healthy "$2") && read -r tree base <"$ROOT/$1/heads" || return 253
  git -C "$2" rev-list --quiet --objects "$tree^{commit}" "$base^{commit}" --not --all || return 3
  printf "update refs/suites/$1/%s %s\n" tree "$tree" base "$base" |
    git -C "$2" update-ref --stdin &&
    touch -c "$2" && healthy "$2" "$verified" >/dev/null
}
# fetch PROGRAM URLFILE, under its version's lock: a turn's harness program, unless a turn before
# this one fetched it, whole or not at all: it stays outside the directory `turn` mounts until it
# is all here. A `.tar.gz` is a package: the program with what it runs beside it or finds on PATH
# (a real one failed to run any command without them, seen on a real machine, 30 Oct 2026), its
# programs going flat in one directory wherever it keeps them. Bounded, as a hung download would
# hold the lock against every later turn.
fetch() {
  [ ! -f "$1" ] || [ -L "$1" ] || [ ! -x "$1" ] || return 0
  url=$(cat "$2") || return
  version=${1%/*} part=$version.part
  rm -rf "$part" && mkdir "$part" || return
  case $url in
    *.tar.gz) (set -o pipefail; curl -fsSL --max-time 600 "$url" | tar -xz -C "$part") &&
      find "$part" -mindepth 2 -type f -perm -u+x \
        -exec sh -c 'dst=$1; shift; mv "$@" "$dst/"' _ "$part" {} + ;;
    *) curl -fsSL --max-time 600 "$url" >"$part/${1##*/}" && chmod +x "$part/${1##*/}" ;;
  esac && [ -f "$part/${1##*/}" ] && [ ! -L "$part/${1##*/}" ] && [ -x "$part/${1##*/}" ] &&
    { [ ! -d "$version" ] || [ -L "$version" ] || rm -rf "$version"; } &&
    [ ! -e "$version" ] && [ ! -L "$version" ] && mv "$part" "$version" ||
    { rm -rf "$part"; return 1; }
  [ -f "$1" ] && [ ! -L "$1" ] && [ -x "$1" ] ||
    { [ ! -d "$version" ] || [ -L "$version" ] || rm -rf "$version/${part##*/}"; return 1; }
}
# replace_lent DIR, under the lent lock, which `turn`'s end and `finish` take to remove them: each
# line on stdin, a file's bytes in base64 then its path, replaces that path by rename beside it if
# DIR's `lent` lists it and it is still there, so nothing lands once the turn has ended. The part is
# its own, mktemp's and 0600, as a harness may hold any other name there; signalled, it goes too.
# drop_lent PATH..., for `turn`'s end under that lock: they go, and a part a send killed outright
# left, after which none can come, so `collect` never meets one.
drop_lent() { for path; do rm -rf -- "$path" "$path".ak-lent-??????; done; }
replace_lent() {
  trap 'rm -f -- "$part"' EXIT
  while read -r bytes path; do
    place=$1/home/$path
    tr '\0' '\n' <"$1/lent" | grep -qxF -- "$path" && [ -f "$place" ] || continue
    part=$(mktemp "$place.ak-lent-XXXXXX") && printf '%s' "$bytes" | base64 -d >"$part" &&
      mv -f "$part" "$place" || return 253
  done
}
# renewals DIR, for as long as a turn runs: each line on stdin, read whole first as a stalled ssh
# must hold no lock, goes to `replace_lent` (agentkit/machine_turn.py's `_following` sends them).
# One that fails is tried again here, soon, as its sender cannot hear of it and the old copy is
# revoked, until it lands or the turn's end kills this; lines after it wait, so the last lands last.
renewals() {
  while IFS= read -r line; do
    until printf '%s\n' "$line" | locked "$ROOT/lent.lock" replace_lent "$1"; do sleep 0.02; done
  done
}
# A piece may name no tests. Losing its entire output directory proves nothing.
enter_reports() {
  local out="$ROOT/$1/$2.out"
  [ ! -L "$ROOT/$1" ] && [ ! -L "$out" ] && cd "$out" || exit 253
}

case $(uname) in Darwin) darwin ;; Linux) linux ;; *) false ;; esac || exit 253
case "$1" in
probe)     # what helper.room reads
  on_power || exit 251
  probe || exit 253
  echo "cpus $cpus"
  echo "load $load"
  echo "turns 1"    # it takes a model's turn (agentkit/machine_turn.py)
  echo "room_mb $room" ;;
known)     # REPO: the commit its history here reaches, if any
  mkdir -p "$MIRRORS" && locked "$MIRRORS/$2.lock" known "$MIRRORS/$2" || exit 253 ;;
keep)      # KEY REPO: a list's next command runs on the suite's tree, so the tree and its history
  # are marked in use as `known` marks the history, each under the lock its expiry decides by,
  # while whole; else 253, and neither is made anew. An older ak deletes a tree unlocked, so
  # `touch -c` comes first, then the directory, files and suite refs are verified under the lock,
  # and the suite files are checked again after mirror renewal.
  not_expiring() { [ ! -e "$ROOT/.expiring-${1##*/}.lock" ] ||
    trylock "$ROOT/.expiring-${1##*/}.lock" true; }
  intact() {
    [ ! -L "$1" ] && [ -d "$1" ] && not_expiring "$1" &&
      [ -f "$1/seal" ] && [ ! -L "$1/seal" ] && [ -s "$1/seal" ] &&
      (set -o pipefail; sealed "$1" | cmp -s - "$1/seal") &&
      [ ! -L "$1" ] && [ -d "$1" ] && [ -f "$1/seal" ] && [ ! -L "$1/seal" ]
  }
  whole() { [ ! -L "$1" ] && [ -d "$1" ] && not_expiring "$1" && touch -c "$1" && intact "$1"; }
  direct_ref() { [ "$(git --git-dir="$1" for-each-ref \
    --format='%(refname) %(symref) %(objecttype) %(objectname)' "$2")" = "$2  commit $3" ]; }
  # pinned COPY KEY TREE BASE: mark the copy in use first, then verify the local store and its
  # own direct suite refs still under the copy's lock.
  pinned() {
    local_paths "$1" && [ -d "$1" ] && touch -c "$1" &&
      healthy "$1" >/dev/null && [ -n "$3" ] &&
      direct_ref "$1" "refs/suites/$2/tree" "$3" &&
      if [ -n "$4" ]; then
        direct_ref "$1" "refs/suites/$2/base" "$4"
      else
        git --git-dir="$1" rev-parse -q --verify "refs/suites/$2/base" >/dev/null; [ "$?" = 1 ] &&
          { git --git-dir="$1" symbolic-ref -q "refs/suites/$2/base" >/dev/null; [ "$?" = 1 ]; }
      fi
  }
  M=$MIRRORS/$3
  { case $2 in ""|.|..|*/*|mirrors|harness) false ;; esac &&
    case $3 in ""|.|..|*/*) false ;; esac &&
    [ ! -L "$ROOT/$2" ] && [ -d "$ROOT/$2" ] && locked "$ROOT/suites.lock" whole "$ROOT/$2" &&
    [ -f "$ROOT/$2/heads" ] && [ ! -L "$ROOT/$2/heads" ] &&
    read -r tree base <"$ROOT/$2/heads" && [ -n "$tree" ] &&
    local_paths "$M" && [ -d "$M" ] && try_locked "$M.lock" pinned "$M" "$2" "$tree" "$base" &&
    locked "$ROOT/suites.lock" intact "$ROOT/$2"
  } 2>/dev/null || exit 253 ;;
prepare)   # KEY IMAGE REPO [CPUS [quote|warm|reuse [MEMORY_MB]]], the parcel on stdin
  # A VM starting may be larger than its quote. Wait for it before pricing memory, in the
  # same lock order as `started`. Neither lock waits for the parcel.
  mkdir -p "$ROOT" || exit 253
  wait_vm=()
  [ -z "$7" ] || wait_vm=(locked "$ROOT/vms.lock")
  "${wait_vm[@]}" locked "$ROOT/suites.lock" admit "$2" "${@:5}" && preparing "$2" || exit
  # -p: the recipe's files keep HEAD's modes, whatever umask the machine's shell has. `run` and
  # `turn` use the image named here, so a suite prepared before an update keeps its image.
  image=$(named "$3") && mkdir -p "$ROOT/$2" && tar -x -p -C "$ROOT/$2" &&
    echo "$image" >"$ROOT/$2/image/name" || exit 253
  # A parcel lacking what a piece reads prepares as before: `keep` finds the files missing too.
  sealed "$ROOT/$2" >"$ROOT/$2/seal" 2>/dev/null || rm -f "$ROOT/$2/seal"
  M="$MIRRORS/$4"
  # Only a later group can fall back to ordinary preparation. A warm probe always declines
  # a missing image or history, before anything is built, fetched or swept.
  if [ "$6" = warm ] || [ "$6" = reuse ]; then
    [ ! -e "$ROOT/$2/repo.bundle" ] && [ ! -e "$ROOT/$2/harness" ] || exit 253
    if [ -d "$MIRRORS" ] && locked "$ROOT/build.lock" has_image "$image"; then
      locked "$M.lock" reuse "$2" "$M" && exit 0
      [ "$?" = 3 ] || exit 253
    fi
    [ "$6" = reuse ] && exit 3
    exit 253
  fi
  # A turn's harness program is $ROOT/harness/<harness>/<version>/<program>; a suite names none.
  # macOS on Apple silicon reports arm64 where the Linux VM's fetch files name aarch64.
  [ ! -f "$ROOT/$2/harness" ] || {
    program=$ROOT/harness/$(cat "$ROOT/$2/harness") version=${program%/*} arch=$(uname -m)
    [ "$arch" != arm64 ] || arch=aarch64
    mkdir -p "${version%/*}" && locked "$version.lock" fetch "$program" "$ROOT/$2/fetch/$arch"
  } || exit 253
  # Each sweep runs outside the admission and build locks, and skips what another holds.
  try_locked "$ROOT/.sweep.lock" expire_suites 2>/dev/null
  # The repository's copy, empty at first, comes before its image, so the collection finds an
  # image whose suite then failed.
  mkdir -p "$MIRRORS" && locked "$M.lock" init_copy "$M" || exit 253
  locked "$ROOT/build.lock" images "$2" "$image" || exit
  try_locked "$ROOT/.mirrors.lock" expire_mirrors 2>/dev/null
  building "$2" "$image" || exit
  locked "$M.lock" history "$2" "$M" ;;
run)       # KEY _|admit=HEX NAME CPUS MEMORY_MB REPO, then piece.sh's arguments
  case $3 in
    admit=*[!0123456789abcdef]*) ;;
    admit=?*) notice=${3#admit=} ;;
  esac
  D="$ROOT/$2" name=$4 cpus=$5 memory=$6 M="$MIRRORS/$7"
  shift 7
  on_power || exit 251
  awake
  # The piece names its failed tests in /out (piece.sh), which `failed` reads once it ends. A
  # list's next command runs a piece of this name again (`keep`): what a lost one left goes.
  out="$D/$name.out"
  read -r image <"$D/image/name" && [ -d "$M" ] && rm -rf "$out" "$D/$name.lost" &&
    mkdir -m 777 "$out" || exit 253
  admitted start "$@" ;;
failed)    # KEY NAME [flaky|ran|not-there]: the tests piece NAME named as failed (or flaky, run,
           # or not there); never through a link it left there
  enter_reports "$2" "$3"
  f="./${4:-failed}"
  [ ! -f "$f" ] || [ -L "$f" ] || cat "$f" ;;
reports)   # KEY NAME BYTES: send one byte past the limit so a cut report cannot look complete
  enter_reports "$2" "$3"
  for f in ran failed flaky not-there; do
    [ ! -L "$f" ] || exit 253
    if [ -e "$f" ]; then
      regular=$(find "$f" -maxdepth 0 -type f -links 1 -print) && [ "$regular" = "$f" ] &&
        head -c "$4" "$f" || exit 253
    fi
    printf '\0' || exit 253
  done ;;
turn)      # KEY _ MEMORY_MB REPO, volumes PART:PATH[:ro] of its parcel, `home` first, `--`,
  # turn.sh's arguments: the turn's container, its events on stdout and harness's stderr on stderr,
  # ended with ak's ssh session. It exits as turn.sh did: 0 once the turn's exit is in `code`. By
  # then, however it ended, the paths `lent` names, read before the turn could change them, are
  # gone, so `collect` cannot send them.
  D="$ROOT/$2" memory=$4 M="$MIRRORS/$5" name="ak-$2-turn" volumes=() lent=()
  H="$ROOT/harness/$(dirname "$(cat "$D/harness")")"
  shift 5
  while IFS= read -r -d '' path; do lent+=("$D/home/$path"); done <"$D/lent"
  trap 'locked "$ROOT/lent.lock" drop_lent "${lent[@]}"' EXIT
  on_power || exit 251
  awake
  read -r image <"$D/image/name" || exit 253
  home=${1#home:}
  while [ "${1:---}" != -- ]; do
    mkdir -p "$D/${1%%:*}" && volumes+=(--volume "$D/$1") || exit 253
    # docker makes a mount point missing from HOME as root, which `finish` could not remove.
    place=${1#*:} place=${place%:ro}
    case $place in "$home"/*) mkdir -p "$D/home/${place#"$home"/}" || exit 253 ;; esac
    shift
  done
  shift
  streamed() {
    start_turn "$@" >&2 & turn=$!
    follow "$D/out/events.jsonl" "$turn" &
    follow "$D/out/stderr.log" "$turn" >&2 &
    renewals "$D" <&3 & following=$!
    wait "$turn"; code=$?; kill "$following" 2>/dev/null; wait; exit "$code"
  }
  exec 3<&0 </dev/null    # the connection, for `renewals` alone
  admitted streamed "$@" ;;
collect)   # KEY FOLDER...: an ended turn's out dir, the bundle and exit turn.sh left and those
  # folders of its HOME, as a tar on stdout
  awake
  cd "$ROOT/$2" && [ -f code ] && shift 2 && mkdir -p "${@/#/home/}" &&
    tar -c out back.bundle code "${@/#/home/}" || exit 253 ;;
finish)    # `lent` first, in a moment: a replacement under way must not write as the tree goes.
  # Then each piece's cost (piece.sh): a regular file in a piece's own folder, moved first into a
  # new folder of finish's own, where no piece writes and nothing waits at its name, so nothing a
  # piece still runs turns it into a pipe or link once checked; its whole content one line of
  # digits and spaces within 64 bytes, said once the tree went, as before or nothing.
  forget_lent() { [ -L "$1" ] || rm -f "$1/lent"; }
  locked "$ROOT/lent.lock" forget_lent "$ROOT/$2"
  costs= nl=$'\n'
  [ ! -L "$ROOT/$2" ] && taken=$(mktemp -d "$ROOT/$2/.costs.XXXXXX" 2>/dev/null) &&
    for cost in "$ROOT/$2/ak-$2-"*.out/cost; do
      shard=${cost%.out/cost} record=
      shard=${shard#"$ROOT/$2/ak-$2-"}
      # a NUL, the delimiter here, or 64 characters before the end refuse it
      [[ $shard != *[!0123456789-]* ]] && [ ! -L "${cost%/cost}" ] && [ -f "$cost" ] &&
        [ ! -L "$cost" ] && mv "$cost" "$taken/$shard" 2>/dev/null && cost=$taken/$shard &&
        [ -f "$cost" ] && [ ! -L "$cost" ] &&
        ! IFS= read -r -d '' -n 64 record 2>/dev/null <"$cost" || continue
      line=${record%"$nl"}
      [[ $line != "$record" && $line != *[!0123456789\ ]* ]] && costs+="$shard $line$nl"
    done
  rm -rf "${ROOT:?}/$2" && printf %s "$costs" ;;
idle) quiet ;;     # how long it has held nothing: Linux's alone, as only rented machines are asked
processes) processes "$2" ;;    # KEY: what runs in the turn's container (agentkit/machine_turn.py)
*) exit 253 ;;
esac
