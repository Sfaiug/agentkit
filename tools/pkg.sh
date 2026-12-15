#!/bin/bash
# Linux package-manager queries, installs, and cron/ssh helpers (apt/dnf/pacman/zypper); hides
# distro CLI and name differences in one sourceable + CLI module, safe under `set -euo pipefail`.

_pkg_find() {
  local dir p; local -a dirs
  # Split PATH on `:` (not newline) and check each dir via type -P to skip stale hashes/FIFOs/non-executables.
  IFS=: read -r -d '' -a dirs < <(printf '%s:\0' "${PATH:-}")
  for dir in "${dirs[@]}"; do if p=$(set +h; PATH="${dir:-.}" type -P "$1" 2>/dev/null) && [ -f "$p" ] && [ -x "$p" ]; then _pkg_found=$p; return 0; fi; done
  return 1
}

pkg_manager() { local cmd _pkg_found=""; for cmd in apt-get dnf pacman zypper; do if _pkg_find "$cmd"; then printf '%s\n' "${cmd%-get}"; return 0; fi; done; return 1; }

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
    dnf:xvfb|zypper:xvfb) printf '%s\n' xorg-x11-server-Xvfb ;;
    pacman:xvfb) printf '%s\n' xorg-server-xvfb ;;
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
    # Names like python3-websockify or noto-* fonts may be provides of another package, which plain `rpm -q` misses.
    dnf|zypper) rpm -q --whatprovides -- "$pkg" >/dev/null 2>&1 ;;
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

_pkg_sudo() {
  _pkg_sudo_cmd=()
  if [ "${AK_PKG_SUDO+set}" = set ]; then IFS=$' \t\n' read -r -d '' -a _pkg_sudo_cmd <<< "$AK_PKG_SUDO" || true
  elif [ "$(_pkg_run id -u 2>/dev/null || printf '%s' "${EUID:-1}")" != 0 ]; then _pkg_sudo_cmd=(sudo -E); fi
}

_pkg_ext_sudo() { [ "${#_pkg_sudo_cmd[@]}" -gt 0 ] && ! declare -F "${_pkg_sudo_cmd[0]}" >/dev/null 2>&1; }
_pkg_has() { local _pkg_found=""; { ! _pkg_ext_sudo && declare -F "$1" >/dev/null 2>&1; } || _pkg_find "$1"; }
_pkg_valid_name() { local LC_ALL=C re='^[A-Za-z0-9]([A-Za-z0-9.+_-]*[A-Za-z0-9])?$'; [[ "$1" =~ $re ]]; }
_pkg_run() {
  local _pkg_found="" t=""
  if [ "${#_pkg_sudo_cmd[@]}" -gt 0 ]; then
    t=$(shopt -u expand_aliases; type -t -- "${_pkg_sudo_cmd[0]}" 2>/dev/null || true)
    if [[ "${_pkg_sudo_cmd[0]}" != */* ]] && [ "$t" != function ] && [ "$t" != builtin ] && _pkg_find "${_pkg_sudo_cmd[0]}"; then "$_pkg_found" "${_pkg_sudo_cmd[@]:1}" "$@"
    else "${_pkg_sudo_cmd[@]}" "$@"; fi
  elif declare -F "$1" >/dev/null 2>&1; then "$@"
  elif _pkg_find "$1"; then "$_pkg_found" "${@:2}"; else "$@"; fi
}

pkg_install() (
  shopt -u nocasematch; [ "$#" -gt 0 ] || return 0
  local mgr logical mapped pkg nl=$'\n' seen=$'\n'; local -a parts pkgs=() _pkg_sudo_cmd=()
  mgr=$(pkg_manager) || return 1
  for logical in "$@"; do
    case "$logical" in ""|*[[:space:]]*) printf 'pkg_install: invalid package name: %s\n' "$logical" >&2; return 1 ;; esac
    mapped=$(pkg_map "$mgr" "$logical") || return 1
    IFS=$' \t\n' read -r -d '' -a parts <<< "$mapped" || true; [ "${#parts[@]}" -gt 0 ] || return 1
    for pkg in "${parts[@]}"; do
      _pkg_valid_name "$pkg" || { printf 'pkg_install: invalid package name: %s\n' "$pkg" >&2; return 1; }
      case "$seen" in *"$nl$pkg$nl"*) continue ;; esac; seen+="$pkg$nl"; pkgs+=("$pkg")
    done
  done
  _pkg_sudo
  case "$mgr" in
    apt) [ "${AK_PKG_NO_UPDATE:-}" = 1 ] || _pkg_run env DEBIAN_FRONTEND=noninteractive apt-get update -y || return $?
         _pkg_run env DEBIAN_FRONTEND=noninteractive apt-get install -y -- "${pkgs[@]}" ;;
    # dnf5 (Fedora 41+) rejects `--` for install; _pkg_valid_name already rejects leading `-`.
    dnf) _pkg_run dnf install -y "${pkgs[@]}" ;;
    pacman) _pkg_run pacman -Syu --noconfirm --needed -- "${pkgs[@]}" ;;
    zypper) _pkg_run zypper --non-interactive install -- "${pkgs[@]}" ;;
  esac
)

pkg_start_cron() {
  local -a _pkg_sudo_cmd=(); local svc; _pkg_sudo
  if _pkg_has systemctl; then for svc in cron crond; do if _pkg_run systemctl start "$svc"; then return 0; fi; done
  elif _pkg_has service; then for svc in cron crond; do if _pkg_run service "$svc" start; then return 0; fi; done
  fi; return 1
}

pkg_reload_ssh() {
  local -a _pkg_sudo_cmd=(); local svc rc=0 _pkg_found="" probe=systemctl; _pkg_sudo
  if _pkg_ext_sudo || ! declare -F systemctl >/dev/null 2>&1; then _pkg_find systemctl || return 1; probe=$_pkg_found; fi
  for svc in ssh sshd; do if "$probe" is-active -q "$svc" 2>/dev/null; then _pkg_run systemctl reload "$svc" || rc=$?; return "$rc"; fi; done
  for svc in ssh sshd; do if _pkg_run systemctl start "$svc"; then return 0; fi; done; return 1
}

# `return` succeeds only when sourced, even if a `bash -c` caller sets `$0` to this path.
if ! (return 0 2>/dev/null); then
  set -euo pipefail
  case "${1:-}" in
    detect) shift; pkg_manager "$@" ;;
    map) shift; pkg_map "$@" ;;
    installed) shift; pkg_installed "$@" ;;
    missing) shift; pkg_missing "$@" ;;
    install) shift; pkg_install "$@" ;;
    start-cron) shift; pkg_start_cron "$@" ;;
    reload-ssh) shift; pkg_reload_ssh "$@" ;;
    *) printf 'usage: %s <detect|map|installed|missing|install|start-cron|reload-ssh> [args...]\n' "$0" >&2; exit 2 ;;
  esac
fi
