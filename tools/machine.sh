#!/bin/bash
# What a machine is, a `name value` line each, for agentkit/machines.py, which runs it here or
# over ssh as `bash -c <this>`. It only reads. Linux and macOS, whose bash is 3.2: no GNU-only.
# Sent ahead of tools/helper/linux.sh too so Linux's power supply has one home (`linux_power`).
linux_power() {
  # A mouse's battery is the mouse's (scope Device). On power: every battery charges, is full or
  # is held, unless a charger says: online is 0 off, any other (1, 2 programmable) on.
  local online= supply
  battery=0 power=1
  for supply in /sys/class/power_supply/*; do
    [ "$(cat "$supply/scope" 2>/dev/null)" != Device ] || continue
    case $(cat "$supply/type" 2>/dev/null) in
      Battery) battery=1
        case $(cat "$supply/status" 2>/dev/null) in
          Charging|Full|"Not charging") ;;
          *) power=0 ;;
        esac ;;
      *) [ ! -r "$supply/online" ] || online=$online$(cat "$supply/online") ;;
    esac
  done
  case $online in "") ;; *[!0]*) power=1 ;; *) power=0 ;; esac
  [ "$battery" = 0 ] || [ "$power" = 1 ]
}
if [ "${0##*/}" != mac.sh ]; then
  battery=0 power=1
  if [ "$(uname -s)" = Darwin ]; then
    echo "system macOS"
    echo "cores $(sysctl -n hw.ncpu)"
    memory=$(( $(sysctl -n hw.memsize) / 1048576 ))
    echo "memory_mb $memory"
    echo "free_mb $(memory_pressure -Q | awk -F': *' -v total="$memory" \
      '/free percentage/ {print int(total * ($2 + 0) / 100)}')"
    echo "load $(sysctl -n vm.loadavg | awk '{print $2}')"
    supply=$(pmset -g batt)
    case $supply in *InternalBattery*) battery=1 ;; esac
    case $supply in *"'Battery Power'"*) power=0 ;; esac
    lid=0
    case $(ioreg -r -k AppleClamshellState -d 4 2>/dev/null) in *'"AppleClamshellState" = Yes'*) lid=1 ;; esac
    echo "lid_closed $lid"
  else
    echo "system $(uname -s)"
    echo "cores $(getconf _NPROCESSORS_ONLN)"
    awk '$1 == "MemTotal:" {print "memory_mb", int($2 / 1024)}
         $1 == "MemAvailable:" {print "free_mb", int($2 / 1024)}' /proc/meminfo
    echo "load $(cut -d ' ' -f 1 /proc/loadavg)"
    # The kernel's running totals of the microseconds some work stood waiting for a processor,
    # for memory and for the disk: none it cannot read, and the probe goes on.
    for stall in cpu memory io; do
      sed -n "s/^some .*total=/${stall}_stall_us /p" "/proc/pressure/$stall" 2>/dev/null || :
    done
    linux_power || :
  fi
  # its host name, by which a listed machine that is the one ak runs on is known
  echo "name $(hostname)"
  echo "processor $(uname -m)"
  # A guest's disk grows only while its host has room, as each folder the host shares tells: with
  # less there than on the disk, it is as large as what it holds and that (`host.disk_use`).
  { df -Pk "$HOME"; [ "$(uname -s)" = Darwin ] || df -Pk -t virtiofs 2>/dev/null; } | awk '
    NR == 2 {size = $2; used = $3; free = $4}
    NR > 2 && $4 ~ /^[0-9]+$/ && $4 + 0 < free + 0 {free = $4; size = used + free}
    END {if (NR > 1) {print "disk_mb", int(size / 1024); print "disk_free_mb", int(free / 1024)}}'
  echo "battery $battery"
  echo "power $power"
fi
