#!/bin/bash
# The suite helper on a Linux machine with docker that holds nothing but ak's work (mac.sh):
# each piece in a container, and at most half the machine to one suite.
linux() {
  export LC_ALL=C    # `free` says what it reads in English
  on_power() { local battery power; linux_power; }    # tools/machine.sh's power-supply read
  lock() { flock "$@"; }
  trylock() { flock -n "$@"; }
  # A bind mount can share the copy's device and change no link count. Check mount points at
  # and below its physical path, undoing mountinfo's escapes (literal backslashes last).
  unmounted() (
    cd -P "$1" && awk '{
      gsub(/\\040/, " ", $5); gsub(/\\011/, "\t", $5); gsub(/\\012/, "\n", $5)
      gsub(/\\134/, "\\", $5)
      if (index($5 "/", ENVIRON["PWD"] "/") == 1) exit 1
    } END { if (!NR) exit 1 }' /proc/self/mountinfo
  )
  # given FIELD [Memory]: sum HostConfig's FIELD and, when asked, Memory in the same rows.
  given() {
    local totals previous= fields=$# format="{{.HostConfig.$1}}"
    [ "$#" = 1 ] || format+=" {{.HostConfig.$2}}"
    while :; do
      names=$(docker ps --format '{{.Names}}' --filter name=ak-) || return
      if [ -z "$names" ]; then given=0 bytes=0; return; fi
      # Pieces can finish between ps and inspect, one after another as a round of probes ends
      # (land._round): each changed list is counted from scratch, one that fails unchanged is not.
      [ "$names" != "$previous" ] || return 1
      set -- $names
      # Validate before command substitution strips blank rows. Only a failed inspect
      # warrants a new list; a successful one with bad rows leaves no totals.
      totals=$(docker inspect --format "$format" "$@" 2>/dev/null |
        awk -v n="$#" -v fields="$fields" '
          NF != fields || $0 !~ /^[0-9]+( [0-9]+)?$/ {bad = 1}
          {first += $1; second += $2}
          END {if (!bad && NR == n) printf "%.0f %.0f\n", first, second}') && break
      previous=$names
    done
    [ -n "$totals" ] && read -r given bytes <<<"$totals"
  }
  # cpus: what ak's containers may be given together: twice the machine's CPUs, as a piece holds
  # half what it is given for its bursts (36 given two each kept 72 cores 48% busy, on a machine
  # that keeps their files in memory, with nothing waiting on a disk).
  cpus() { echo $(( $(nproc) * 2 )); }
  # Unlimited turns can fill the machine. Sample across the inventory read to see cores
  # they have just freed, without waiting for the minute average to catch up.
  sample() {
    local data line
    # Stop on NUL before a line read can silently drop it and change a count.
    IFS= read -r -d '' data 2>/dev/null </proc/stat && return 1
    [[ $data == *$'\n' ]] || return 1
    while IFS= read -r line; do
      case $line in
        [[:space:]]*) return 1 ;;
        cpu*|procs_running*) printf '%s\n' "$line" ;;
      esac
    done <<<"$data"
  }
  # Read claims first so a handoff cannot hide both the claim and the container.
  # A counted test piece replaces its suite's claim.
  spare() {
    local before after idle held mb
    set -o pipefail
    claims=$(reservations) || return
    before=$(sample) || before=
    given NanoCpus "$@" || return
    after=$(sample) || after=
    limit=$(cpus) && idle=$(uptime | awk -v limit="$limit" '{print limit - 2 * $(NF - 2)}') &&
      [ -n "$idle" ] && held=$(unstarted 1 "$names" "$claims") || return
    spare=$(printf '%s\n\n%s\n' "$before" "$after" |
      awk -v limit="$limit" -v given="$given" -v idle="$idle" -v held="$held" '
      BEGIN {n = limit / 2; s = 1}
      !NF {s = 2; next}
      seen[s,$1]++ || (s == 2 && !seen[1,$1]) {bad = 1}
      $1 == "procs_running" {
        if (NF != 2 || $2 !~ /^[0-9]+$/ || $2 > n) bad = 1
        next
      }
      {
        if (!width) width = NF
        if ($1 !~ /^cpu(0|[1-9][0-9]*)?$/ || NF < 9 || NF != width) bad = 1
        if ($1 != "cpu") count[s]++
        for (i = 2; i <= NF; i++) {
          if ($i !~ /^[0-9]+$/ || $i >= 2^53 || $i < tick[$1,i]) bad = 1
          # Only idle is free. Fields after steal repeat guest ticks.
          if (s == 2 && $1 == "cpu" && i <= 9) {
            total += $i - tick[$1,i]
            if (i == 5) free = $i - tick[$1,i]
          }
          tick[$1,i] = $i
        }
      }
      END {
        if (!bad && seen[2,"procs_running"] && count[1] == n && count[2] == n && total >= 2 * n) {
          measured = n * (10 * free - total) / (10 * total)
          if (measured > idle) idle = measured
        }
        spare = limit - given / 1e9; if (idle < spare) spare = idle
        spare -= held; printf "%.15g\n", (spare > 0 ? spare : 0)
      }') || return
    room=
    [ "$#" = 0 ] || { mb=$(memory_left "$bytes") && room=$(unclaimed "$mb" "$names" "$claims"); }
  }
  # probe: docker answers; half of `cpus`, what one suite takes at most, and a load that leaves
  # what is spare of them.
  probe() {
    spare Memory || return    # listing the containers already requires a working engine
    cpus=$(( limit / 2 ))
    load=$(awk -v half="$cpus" -v spare="$spare" 'BEGIN {
      printf "%.15g\n", (spare < half ? half - spare : 0) }')
  }
  # hold_cpus [CPUS [quote|warm [MEMORY_MB]]], from `admit` under the suites lock. A suite
  # normally needs a quarter spare and holds half until its first piece runs or two minutes pass.
  # A single place holds its full quote, which can include spare CPUs beyond what the piece needs.
  # A turn, stack probe or warm suite needs and holds exactly its CPUs so several can start side
  # by side. With MEMORY_MB, `room` comes from the same Docker inventory.
  hold_cpus() {
    spare ${3:+Memory} || return 253
    awk -v cpus="$limit" -v spare="$spare" -v need="$1" -v kind="$2" 'BEGIN {
      quarter = cpus / 4
      if (need == "" || (kind == "quote" && need > quarter)) need = quarter
      exit spare < need }' || return 252
    held=${1:-$(( limit / 2 ))}
  }
  # memory_left BYTES: the MiB ak's containers may still be given: all memory but a tenth
  # its system keeps, less what the running ones were given. A limit counts whole, though a piece
  # holds less at first: it may grow to it once running, and together they must fit the machine.
  memory_left() {
    free -m | awk -v given="$1" '$1 == "Mem:" {print int($2 - $2 / 10 - given / 1048576)}'
  }
  left() { given Memory && memory_left "$given" && printf '%s\n' "$names"; }
  running() { [ "$(docker inspect --format '{{.State.Running}}' "$1" 2>/dev/null)" = true ]; }
  tags() { docker image ls --format '{{.Repository}}:{{.Tag}}' "$1"; }
  # drop: deletes the images named on stdin, but those a suite here prepared and has not finished
  # with; docker keeps those a container uses. It fails, deleting none, while a pin is unknown.
  drop() (
    set -o pipefail
    pins=$(image_pins 2>/dev/null) || return 1
    { grep -vxF -f /dev/fd/3 3<<<"$pins" || [ "$?" = 1 ]; } |
      xargs -r docker image rm >/dev/null 2>&1
  )
  has_image() { docker image inspect "$1" >/dev/null 2>&1; }
  # build KEY IMAGE: the suite's image, built unless the machine has it, handed the machine's user
  # and group ids so a recipe may make `ak` match the user turns run as.
  build() {
    has_image "$2" || {
      cd "$ROOT/$1" && mkdir -p context &&
        docker build -q -t "$2" --build-arg "AK_UID=$(id -u)" --build-arg "AK_GID=$(id -g)" \
          -f "$PWD/image/Containerfile" context </dev/null >build.log 2>&1 ||
        exit 253
    }
  }
  # building KEY IMAGE, from `prepare` after `images`: the build, under its image's own lock, so
  # the minutes a new machine's first build of one image take hold up no other's. No `drop` takes
  # the image after: each runs under the build lock, reading the name this suite wrote before its
  # `images` took that lock.
  building() { locked "$ROOT/build-${2//[:\/]/-}.lock" build "$1" "$2"; }
  # images KEY IMAGE, under the build lock: the repository's other images go once no suite here
  # names them.
  images() {
    tags "${2%:*}" | grep -vxF "$2" | drop
    return 0
  }
  # start, from `run`, with piece.sh's arguments: the piece's container, with no network beyond
  # loopback and no swap. Its sandboxes need user namespaces and an unmasked /proc, and a fresh
  # anonymous volume at /home/ak keeps the checkout off the container's overlayfs layer so tests
  # using writable overlays work (`--rm` removes the volume with the container).
  start() {
    docker run --rm --init --name "$name" --network none --cpus "$cpus" --memory "${memory}m" \
      --memory-swap "${memory}m" --security-opt seccomp=unconfined \
      --security-opt apparmor=unconfined --security-opt systempaths=unconfined \
      --volume /home/ak --volume "$D:/in:ro" --volume "$M:/mirror:ro" --volume "$out:/out" \
      "$image" /bin/bash /in/piece.sh "$@"
  }
  # start_turn, from `turn`, with turn.sh's arguments: `start`'s container, but as the user who owns
  # its volumes, with a network for the harness's API and no CPU bound: a turn mostly waits.
  start_turn() {
    docker run --rm --init --name "$name" --user "$(id -u):$(id -g)" --memory "${memory}m" \
      --memory-swap "${memory}m" --security-opt seccomp=unconfined \
      --security-opt apparmor=unconfined --security-opt systempaths=unconfined \
      --volume "$D:/in" --volume "$M:/mirror:ro" --volume "$H:/harness:ro" "${volumes[@]}" \
      "$image" /bin/bash /in/turn.sh "$@"
  }
  stop() { docker stop -t 1 "$1"; }
  # follow LOG PID, for `turn`: LOG by name (a new one from its start) until PID ends, all sent.
  follow() { tail -c +1 -F --pid="$2" "$1" 2>/dev/null; }
  # processes KEY, for `processes`: each process of the turn's container, its seconds since it
  # started, then its argv, one line each, its words split at spaces.
  processes() { docker top "ak-$1-turn" -eo pid,etimes,args | awk 'NR > 1 {$1 = ""; print}'; }
  # preparing KEY: `prepare`'s lock until it ends, as parcel, harness and image hold no container
  preparing() { exec 9>>"$ROOT/$1/preparing" && flock 9; }
  # quiet, for `idle`: nothing while a container of ak's runs, a suite prepares or docker cannot
  # say; else the seconds since the machine came up or $ROOT last changed, as a suite's folder
  # comes at `admit` and goes at `finish`: one killed part way changes it no more.
  quiet() {
    ids=$(docker ps -q --filter name=ak-) && [ -z "$ids" ] || return 0
    for held in "$ROOT"/*/preparing "$ROOT"/build-*.lock; do    # build-*: an older prepare's
      [ ! -e "$held" ] || flock -n "$held" true || return 0; done
    up=$(cut -d. -f1 /proc/uptime)
    changed=$(( $(date +%s) - $(stat -c %Y "$ROOT" 2>/dev/null || echo 0) ))
    echo $(( up < changed ? up : changed ))
  }
}
