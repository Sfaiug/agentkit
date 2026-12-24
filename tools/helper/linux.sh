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
  # given FIELD: the sum of HostConfig's FIELD over ak's running containers.
  given() {
    local ids readings previous=
    while :; do
      ids=$(docker ps -q --filter name=ak-) || return
      if [ -z "$ids" ]; then echo 0; return; fi
      # Pieces can finish between ps and inspect, one after another as a round of probes ends
      # (land._round): each changed list is counted from scratch, one that fails unchanged is not.
      [ "$ids" != "$previous" ] || return 1
      readings=$(docker inspect --format "{{.HostConfig.$1}}" $ids 2>/dev/null) && break
      previous=$ids
    done
    set -- $ids
    awk -v n="$#" '$0 !~ /^[0-9]+$/ {bad = 1} {sum += $1}
      END {if (bad || NR != n) exit 1; printf "%.0f\n", sum}' <<<"$readings"
  }
  # cpus: what ak's containers may be given together: twice the machine's CPUs, as a piece holds
  # half what it is given for its bursts (36 given two each kept 72 cores 48% busy, on a machine
  # that keeps their files in memory, with nothing waiting on a disk).
  cpus() { echo $(( $(nproc) * 2 )); }
  # spare: the CPUs nothing holds: `cpus` less those its running containers were given, but no
  # more than twice the cores the last minute left idle, as a turn is given no CPUs and what it runs
  # may take most of the machine (one took 47 of 72 cores beside 45 pieces, 31 Oct 2026); less
  # those each `reserved` says it holds, of what was admitted in the last two minutes and has not
  # started, which neither counts yet.
  spare() {
    given=$(given NanoCpus) && idle=$(uptime | awk -v cores="$(nproc)" '{
      print 2 * (cores - $(NF - 2)) }') && [ -n "$idle" ] || return
    find "$ROOT" -mindepth 2 -maxdepth 2 -name reserved -mmin -2 -exec cat {} + 2>/dev/null |
      awk -v cpus="$(cpus)" -v given="$given" -v idle="$idle" '{held += $1} END {
        spare = cpus - given / 1e9; if (idle < spare) spare = idle
        spare -= held; print (spare > 0 ? spare : 0) }'
  }
  # probe: docker answers; half of `cpus`, what one suite takes at most, and a load that leaves
  # what is spare of them.
  probe() {
    docker info >/dev/null 2>&1 && spare=$(spare) || return
    awk -v half="$(cpus)" -v spare="$spare" 'BEGIN {
      half /= 2; print "cpus " half; print "load " (spare < half ? half - spare : 0) }'
    echo "turns 1"    # it takes a model's turn (agentkit/machine_turn.py)
  }
  # turns: running turn containers, by their keys (`ak-KEY-turn`), one per line; suites' pieces
  # (`ak-KEY-SHARD`) do not end in `-turn`.
  turns() {
    names=$(docker ps --format '{{.Names}}' --filter name=ak-) || return
    printf '%s\n' "$names" | sed -n 's/^ak-\(.*\)-turn$/\1/p'
  }
  # admit KEY [CPUS [CAP]], from `prepare` under the suites lock: the suite comes in while a
  # quarter of the machine is spare and holds half of it until its first piece runs or two minutes
  # pass, so suites whose `probe`s all saw the machine empty do not all start. A turn asks and
  # holds only the CPUS it takes: turns start seconds apart, each holding half would turn suites
  # and the next turn away, and asking a quarter kept 13 turns on a host out of CPU beside a
  # machine with 72 (30 Oct 2026). With CAP, the machine runs at most CAP turns at once, counting
  # running turn containers and turns still preparing or waiting to start, never suite pieces.
  admit() {
    rm -f "$ROOT/$1/reserved" "$ROOT/$1/cap"    # a suite preparing again (exit 3) is weighed without its own
    if [ -n "${3:-}" ]; then
      held=$(turns) || exit 253
      {
        printf '%s\n' "$held"
        find "$ROOT" -mindepth 2 -maxdepth 2 -name reserved -mmin -2 2>/dev/null |
          while IFS= read -r path; do
            dir=${path%/*}
            [ ! -f "$dir/cap" ] || printf '%s\n' "${dir##*/}"
          done
        for path in "$ROOT"/*/preparing; do
          dir=${path%/*}
          [ -f "$dir/cap" ] && ! flock -n "$path" true && printf '%s\n' "${dir##*/}"
        done
      } | under_cap "$3" || exit 252
    fi
    spare=$(spare) || exit 253
    awk -v cpus="$(cpus)" -v spare="$spare" -v turn="${2:-}" \
      'BEGIN {exit spare < (turn == "" ? cpus / 4 : turn)}' || exit 252
    mkdir -p "$ROOT/$1" && echo "${2:-$(( $(cpus) / 2 ))}" >"$ROOT/$1/reserved" || exit 253
    [ -z "${3:-}" ] || echo "$3" >"$ROOT/$1/cap" || exit 253
  }
  # started, from `run` once its piece runs or has ended: the suite's reservation ends, under the
  # lock `admit` reads by, so no suite comes in while neither it nor the container holds the
  # machine.
  started() { [ ! -e "$D/reserved" ] || locked "$ROOT/suites.lock" rm -f "$D/reserved"; }
  # left: the MiB ak's containers here may still be given: all the machine's memory but a tenth
  # its system keeps, less what the running ones were given. A limit counts whole, though a piece
  # holds less at first: it may grow to it once running, and together they must fit the machine.
  left() {
    given=$(given Memory) || return
    free -m | awk -v given="$given" '$1 == "Mem:" {print int($2 - $2 / 10 - given / 1048576)}'
  }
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
  # build KEY IMAGE: the suite's image, built unless the machine has it, handed the machine's user
  # and group ids so a recipe may make `ak` match the user turns run as.
  build() {
    docker image inspect "$2" >/dev/null 2>&1 || {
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
