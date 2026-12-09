#!/bin/bash
# Read-only Linux package-manager queries (apt/dnf/pacman/zypper); hides distro CLI and name
# differences in one sourceable + CLI module, safe under `set -euo pipefail`.

pkg_manager() (
  set +h
  [ -n "${PATH:-}" ] || return 1
  local cmd dir p; local -a dirs
  # Split PATH on `:` (not newline) and check each dir via type -P to skip stale hashes/FIFOs.
  IFS=: read -r -d '' -a dirs < <(printf '%s:\0' "$PATH")
  for cmd in apt-get dnf pacman zypper; do
    for dir in "${dirs[@]}"; do
      if p=$(PATH="${dir:-.}" type -P "$cmd" 2>/dev/null) && [ -f "$p" ] && [ -x "$p" ]; then printf '%s\n' "${cmd%-get}"; return 0; fi
    done
  done
  return 1
)

pkg_map() (
  shopt -u nocasematch
  local mgr="${1:-}" name="${2:-}"
  case "$mgr" in apt|dnf|pacman|zypper) ;; *) return 1 ;; esac; [ -n "$name" ] || return 1
  case "$name" in bwrap) printf '%s\n' bubblewrap; return 0 ;; nodejs) printf '%s\n' "nodejs npm"; return 0 ;; esac
  case "$mgr:$name" in
    pacman:gh) printf '%s\n' github-cli ;;
    dnf:cron|pacman:cron|zypper:cron) printf '%s\n' cronie ;;
    apt:ssh-client) printf '%s\n' openssh-client ;;
    dnf:ssh-client|zypper:ssh-client) printf '%s\n' openssh-clients ;;
    pacman:ssh-client|pacman:openssh-server|zypper:openssh-server) printf '%s\n' openssh ;;
    pacman:python3) printf '%s\n' python ;;
    dnf:xvfb) printf '%s\n' xorg-x11-server-Xvfb ;;
    pacman:xvfb) printf '%s\n' xorg-server-xvfb ;;
    zypper:xvfb) printf '%s\n' xorg-x11-server-extra ;;
    dnf:websockify|zypper:websockify) printf '%s\n' python3-websockify ;;
    pacman:websockify) printf '%s\n' python-websockify ;;
    dnf:imagemagick|zypper:imagemagick) printf '%s\n' ImageMagick ;;
    apt:fonts) printf '%s\n' "fonts-dejavu fonts-noto-core fonts-noto-color-emoji" ;;
    dnf:fonts) printf '%s\n' "dejavu-sans-fonts google-noto-sans-fonts google-noto-emoji-color-fonts" ;;
    pacman:fonts) printf '%s\n' "ttf-dejavu noto-fonts noto-fonts-emoji" ;;
    zypper:fonts) printf '%s\n' "dejavu-fonts noto-sans-fonts noto-coloremoji-fonts" ;;
    apt:docker) printf '%s\n' docker.io ;;
    *) printf '%s\n' "$name" ;;
  esac
)

pkg_installed() {
  local pkg="${1:-}" mgr status
  [ -n "$pkg" ] && mgr=$(pkg_manager) || return 1
  case "$mgr" in
    apt) status=$(dpkg-query -W -f='${Status}' -- "$pkg" 2>/dev/null) || return 1; [ "$status" = "install ok installed" ] ;;
    dnf|zypper) rpm -q -- "$pkg" >/dev/null 2>&1 ;;
    pacman) pacman -Q -- "$pkg" >/dev/null 2>&1 ;;
  esac
}

pkg_missing() (
  shopt -u nocasematch
  local mgr logical mapped pkg nl=$'\n' seen=$'\n'; local -a parts
  mgr=$(pkg_manager) || return 1
  for logical in "$@"; do
    mapped=$(pkg_map "$mgr" "$logical") || return 1
    # read -d '' splits on whitespace without pathname globbing; EOF returns 1.
    IFS=$' \t\n' read -r -d '' -a parts <<< "$mapped" || true
    for pkg in ${parts[@]+"${parts[@]}"}; do
      case "$seen" in *"$nl$pkg$nl"*) continue ;; esac; seen+="$pkg$nl"
      pkg_installed "$pkg" || printf '%s\n' "$pkg"
    done
  done
)

# `return` succeeds only when sourced, even if a `bash -c` caller sets `$0` to this path.
if ! (return 0 2>/dev/null); then
  set -euo pipefail
  case "${1:-}" in
    detect) shift; pkg_manager "$@" ;;
    map) shift; pkg_map "$@" ;;
    installed) shift; pkg_installed "$@" ;;
    missing) shift; pkg_missing "$@" ;;
    *) printf 'usage: %s <detect|map|installed|missing> [args...]\n' "$0" >&2; exit 2 ;;
  esac
fi
