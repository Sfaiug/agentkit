#!/usr/bin/env bash
# agentkit installer: one command from a fresh machine to ready, on macOS or Linux.  Idempotent:
# every step checks first, and a second run changes nothing.
#   ./install.sh                        client when the saved server is elsewhere; server otherwise
#   ./install.sh --server               this machine holds the sessions and runs the `ak watch` cron
#   ./install.sh --client [ALIAS]       this machine reaches the server over `ssh ALIAS` (default agentkit)
#   ./install.sh --phone-key KEY|FILE   append the phone's public key with the `ak attach` forced command
#   ./install.sh --prepare              exits 0: an ak older than 3 Dec 2026 runs it on the version
#                                       it switches to, and puts none live where it fails
# Without a saved server record every host defaults to server; on a Mac the server is a Linux
# machine of ak's own on it (tools/linux-machine.sh), and the Mac its client.
# --link-doctrine and --vm are accepted for old callers and do nothing: the VM steps are
# part of every run, and the rulebook reaches a session at launch instead of being linked.
# Under a HOME that is not the account's own -- the smoke suite's throwaway HOME -- nothing
# outside that HOME is touched: no packages, no harness installs or logins, no crontab.
set -euo pipefail
# Existing harnesses stay frozen even when this installer is run without a shell rc.
export DISABLE_AUTOUPDATER=1 MUSE_NO_AUTO_UPDATE=1 MUSE_LAUNCHER_INSTALL=0
# A seat on a named account hands its account down; an install sets up the usual logins.
unset AGENTKIT_ACCOUNT
# cd looks a relative path up in CDPATH, printing where it went, unless it starts with ./
REPO=$(dirname -- "${BASH_SOURCE[0]}"); case $REPO in /*) ;; *) REPO=./$REPO ;; esac
REPO=$(cd -- "$REPO" && pwd)
shell_quote() {
  local LC_ALL=C out="" word
  for word in "$@"; do
    case $word in *$'\n'*) printf -v word '%q' "$word" ;; ''|*[!A-Za-z0-9_@:,./-]*) word="'${word//\'/\'\\\'\'}'" ;; esac
    out+="${out:+ }$word"
  done
  printf '%s' "$out"
}
# Keep how this install was invoked before option parsing shifts $@ away, absolute and quoted so
# any "run this again" message runs from any folder.
abs_path() {
  local path=$2
  case $path in /*) ;; *)
    while case $path in ./*) path=${path#./} ;; /*) path=${path#/} ;; *) false ;; esac; do :; done
    path="${PWD%/}/$path" ;;
  esac
  printf -v "$1" '%s' "$path"
}
abs_path self "${BASH_SOURCE[0]}"
if [ -x "$self" ]; then INSTALL_SELF=("$self"); else INSTALL_SELF=(bash "$self"); fi
INSTALL_ARGV=("${INSTALL_SELF[@]}")
AK="$HOME/.agentkit"
BIN="$HOME/.local/bin"
NPM_PREFIX="$HOME/.npm-global"
SERVER_NAME=agentkit
ROLE="" ALIAS="" PHONE_KEY=""
while [ $# -gt 0 ]; do
  INSTALL_ARGV+=("$1")
  case "$1" in
    --server) ROLE=server ;;
    --client) ROLE=client; if [ $# -gt 1 ] && [ "${2#-}" = "$2" ]; then ALIAS=$2; INSTALL_ARGV+=("$2"); shift; fi ;;
    --phone-key) [ $# -gt 1 ] || { echo "install.sh: --phone-key needs a public key or a file" >&2; exit 2; }
                 PHONE_KEY=$2; [ ! -f "$PHONE_KEY" ] || abs_path PHONE_KEY "$PHONE_KEY"
                 INSTALL_ARGV+=("$PHONE_KEY"); shift ;;
    --link-doctrine|--vm) ;;
    --prepare) exit 0 ;;
    *) echo "install.sh: unknown option $1 (expected --server, --client [ALIAS], --phone-key KEY|FILE)" >&2; exit 2 ;;
  esac
  shift
done
INSTALL_SELF_CMD=$(shell_quote "${INSTALL_SELF[@]}") INSTALL_RERUN=$(shell_quote "${INSTALL_ARGV[@]}")
OS=$(uname -s)
START_PATH=${PATH-}
# macOS keeps sysctl in /usr/sbin, which a PATH may leave out.
[ "$OS" != Darwin ] || PATH=$PATH:/usr/sbin
. "$REPO/tools/linux-machine.sh"
. "$REPO/tools/pkg.sh"
TTY=0; if [ -t 0 ] && [ -t 1 ]; then TTY=1; fi
have() { command -v "$1" >/dev/null 2>&1; }
# A program's file, as another process finds it: type -P looks past a wrapper function, which
# serves this shell alone, and -x refuses the file bash names when none on PATH can run.  sudo
# runs apt-get's file, and an adapter its model program's.
program() { [ -x "$(type -P "$1")" ]; }
note() { printf 'note: %s\n' "$*" >&2; }
SITE_LINE='curl -fsSL https://agorsy.com/install | sh'
# Prefer a single site command. Only older READMEs need the clone line, unchanged.
readme_install_line() {
  awk -v site="$SITE_LINE" '
    { trimmed = $0; gsub(/^[[:blank:]]+|[[:blank:]]+$/, "", trimmed) }
    trimmed == site { sites++ }
    index($0, "git clone") && index($0, "install.sh") { n++; line = $0 }
    END {
      if (sites > 1) exit
      if (sites == 1) print site
      else if (n == 1) print line
    }' "$REPO/README.md" 2>/dev/null || true
}
# Every sign-in runs under this trap: Ctrl-C ends the program, not the installer, and fails the
# sign-in even where the program catches it and exits 0; one that lands before the program starts
# empties its command, so none starts.  A non-empty trap keeps SIG_DFL across exec (`trap '' INT`
# would hand the program SIG_IGN), and whatever INT trap was set before is put back.
sign_in() { local rc=0 prev; prev=$(trap -p INT); trap 'rc=130; set --' INT; "$@" || rc=$?; eval "${prev:-trap - INT}"; return "$rc"; }
# gh's bare login asks host, protocol, git and browser-or-token before its one-time code;
# these answer all four (`--web` takes github.com, and setup-git follows the login)
GH_LOGIN="gh auth login -p https -w"
# ak reads config.toml with tomllib, so the python3 on PATH has to be 3.11 or newer
py_ok() { have python3 && python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; }
# When the python3 on PATH is older, point $BIN/python3 -- first on PATH -- at a newer one.
pick_python() {
  py_ok && return 0
  # Never overwrite a user-owned non-symlink file at $BIN/python3.
  [ ! -e "$BIN/python3" ] || [ -L "$BIN/python3" ] || return 1
  local cand
  for cand in python3.14 python3.13 python3.12 python3.11 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    cand=$(command -v "$cand" 2>/dev/null) || continue
    if "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      ln -sfn -- "$cand" "$BIN/python3"
      hash -r      # bash remembered the old python3; everything below has to find this one
      echo "python3: $BIN/python3 -> $cand (the python3 that was on PATH is older than 3.11)"
      return 0
    fi
  done
  return 1
}
# ak itself runs on python3 3.11+ (tomllib); never finish or exit 0 with an unusable ak.
# In a sandbox HOME, check python3 as-is without writing or repointing $BIN/python3.
require_python() {
  if [ "$SANDBOX" = 0 ]; then
    pick_python && return 0
  else
    py_ok && return 0
  fi
  local ver=missing
  if program python3; then ver=$(python3 --version 2>&1) || ver=unknown; fi
  echo "install.sh: ak needs python 3.11 or newer; python3 here is ${ver:-unknown}" >&2
  exit 1
}

# A HOME that is not the account's own is a sandbox, and nothing outside it may change.
account_home() { eval printf '%s' "~$(id -un 2>/dev/null || printf '%s' "${USER:-}")"; }
SANDBOX=0
if [ -n "$(account_home 2>/dev/null)" ] &&
   [ "$(cd -- "$HOME" 2>/dev/null && pwd -P)" != "$(cd -- "$(account_home)" 2>/dev/null && pwd -P)" ]; then
  SANDBOX=1
fi

# Decide before installing anything: a saved server elsewhere makes this a client. A record
# naming this host still means server, and a fresh box with no record defaults to a full server.
# Explicit --server/--client flags override detection.
is_server_box() {
  local server=${1:-$SERVER_NAME}
  [ "$(hostname -s 2>/dev/null || hostname)" = "$server" ] && return 0
  # --peers=false: only this node's own entry, so a peer of that name never makes this box the server
  have tailscale && tailscale status --peers=false --json 2>/dev/null |
    grep -o '"HostName":[[:space:]]*"[^"]*"' | cut -d '"' -f 4 | grep -Fxq -- "$server"
}
if [ -z "$ROLE" ]; then
  [ ! -s "$AK/state/server" ] || ALIAS=$(head -n 1 -- "$AK/state/server")
  # a Mac whose record names its own Linux machine installs that server again
  if [ -z "$ALIAS" ] || { [ "$OS" = Darwin ] && [ "$ALIAS" = "$LINUX_MACHINE" ]; } ||
     is_server_box "$ALIAS"; then
    ROLE=server
  else
    ROLE=client
  fi
fi
# ak's worker box, landing gate and limits exist only on Linux, so a Mac's server is its own
# Linux machine: the Mac is that machine's client, and the server install runs in it once the
# packages below are in.  A sandbox HOME touches no machine.  ak makes that machine only on
# Apple silicon and sets a server's packages up only with a package manager tools/pkg.sh knows,
# so any other system is refused here, before anything is written, rather than half installed.
# So is a first install as root, without sudo, or from a terminal where sudo refuses the
# account: a fresh root box may have no sudo, a seat's model program may refuse to skip its
# permission prompts as root, and without sudo access the package steps cannot run.  Asking sudo
# itself (`sudo -n true`, then `sudo -v` once) checks sudoers directly and caches the credential
# for the package steps.
# An update runs this file again, so a box that has $AK already goes on.
# The owner, 30 Nov 2026: what this installer cannot serve it refuses in one sentence, never
# half installs ("Keep these two, fix dead ends").
# ~/.opencode/bin and ~/.grok/bin are where their installers put their binaries, off PATH
# by default; without them here a `have` below misses a working install.  They ride last,
# as a fallback: an explicit placement earlier on PATH keeps its precedence.  The adapters
# fall back to their own dirs themselves, so every verb finds the same binary either way.
INSTALL_PATH="$BIN:$NPM_PREFIX/bin:$PATH:$HOME/.opencode/bin:${GROK_BIN_DIR:-$HOME/.grok/bin}"
MACHINE=0
sudo_checked=0
check_sudo() {
  [ "$sudo_checked" = 0 ] || return 0
  sudo_checked=1
  command sudo -n true >/dev/null 2>&1 || command sudo -v
}
# What root runs to give this Linux sudo, and the group sudo admits.  Stock Arch and openSUSE
# leave %wheel commented out in /etc/sudoers, a minimal openSUSE has no wheel group, and
# openSUSE's targetpw asks root's password, which a box reached by key may not have; so a
# drop-in turns wheel on with its own password.  It is written whole beside its place, under a
# name sudo skips for its dot, then linked into place, which never replaces what is there, even
# what appears meanwhile: a regular file there is an administrator's policy and stays, and
# anything else, or a write that failed, stops the recipe before the account gets wheel.
sudo_recipe() {
  group=wheel wheel_on=""
  case $PKG_MGR in
    apt) group=sudo get_sudo="apt-get update && apt-get install -y sudo && " ;;
    dnf) get_sudo="dnf install -y sudo && " ;;
    pacman) get_sudo="pacman -Syu --noconfirm --needed sudo && " ;;
    zypper) get_sudo="zypper --non-interactive install sudo && " ;;
  esac
  case $PKG_MGR in pacman|zypper)
    local f=/etc/sudoers.d/wheel
    wheel_on="groupadd -f wheel && t=\$(mktemp $f.XXXXXX) && { printf '%s\n'"
    wheel_on+=" 'Defaults:%wheel !targetpw' '%wheel ALL=(ALL:ALL) ALL' | install -m 0440 -T /dev/stdin \$t"
    wheel_on+=" && ln -T \$t $f 2>/dev/null; rm -f \$t; } && [ ! -L $f ] && [ -f $f ] && " ;;
  esac
}
if [ "$ROLE" = server ] && [ "$SANDBOX" = 0 ]; then
  ARCH=$(uname -m)
  # Under Rosetta `uname -m` reads x86_64 and hw.optional.arm64 still says Apple silicon.
  if [ "$OS" = Darwin ] && { [ "$ARCH" = arm64 ] ||
       [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ]; }; then
    MACHINE=1 ROLE=client ALIAS=$LINUX_MACHINE
  elif [ "$OS" != Linux ] || ! PKG_MGR=$(pkg_manager); then
    echo "install.sh: ak installs on Debian, Ubuntu, Fedora, Arch, openSUSE and a Mac with" \
      "Apple silicon; this machine is $OS $ARCH" >&2
    exit 1
  elif [ "$(id -u)" = 0 ] && [ ! -e "$AK" ]; then
    # useradd, passwd and su are on every Linux ak installs on, a container's too; adduser is not.
    # The new account cannot read root's checkout, so it clones its own by README's line, or
    # where that line gets git with apt-get, by ak's site.
    sudo_recipe
    ! PATH="$INSTALL_PATH" program sudo || get_sudo=""
    install_line=$(readme_install_line)
    [ "$PKG_MGR" = apt ] || case $install_line in
      *apt-get*) install_line="$SITE_LINE" ;; esac
    { printf '%s\n' \
        "install.sh: ak installs as a user with sudo, not as root; make one and become it:" \
        "  $get_sudo${wheel_on}useradd -m -s /bin/bash -G $group ak && passwd ak && su - ak"
      [ -z "$install_line" ] ||
        printf '%s\n' "then, as it, paste ak's install line:" "  $install_line"
    } >&2
    exit 1
  elif ! PATH="$INSTALL_PATH" program sudo && [ ! -e "$AK" ]; then
    # su's login takes root's PATH: plain su keeps this account's, which lacks usermod's /usr/sbin.
    # -l, not -: under POSIXLY_CORRECT su's options end at a lone -, making -c a user's name.
    sudo_recipe
    add_sudo=$(shell_quote usermod -aG "$group" "$(id -un 2>/dev/null || true)")
    printf '%s\n' "install.sh: ak needs sudo to install packages; get it with root's password:" \
      "  su -l -c $(shell_quote "$get_sudo$wheel_on$add_sudo")" \
      "then log out and in again, and run this again:" "  $INSTALL_RERUN" >&2
    exit 1
  elif [ "$TTY" = 1 ] && [ ! -e "$AK" ] && ! PATH="$INSTALL_PATH" check_sudo; then
    sudo_recipe
    acct=$(id -un 2>/dev/null || true)
    add_sudo=$(shell_quote usermod -aG "$group" "$acct")
    by_sudo=$add_sudo; [ -z "$wheel_on" ] || by_sudo="sh -c $(shell_quote "$wheel_on$add_sudo")"
    printf '%s\n' \
      "install.sh: ak needs sudo to install packages, and sudo did not let $acct in." \
      "If the password was right, add $acct to the $group group with root's password:" \
      "  su -l -c $(shell_quote "$wheel_on$add_sudo")" \
      "or from an account that has sudo:" \
      "  sudo $by_sudo" \
      "then log out and in again, and run this again:" \
      "  $INSTALL_RERUN" >&2
    exit 1
  fi
fi
[ "$ROLE" = client ] && [ -z "$ALIAS" ] && ALIAS=$SERVER_NAME
MODE=server
[ "$ROLE" != client ] || MODE="client of $ALIAS"
echo "install mode: $MODE"
[ "$SANDBOX" = 1 ] && echo "sandbox HOME $HOME: packages, harness installs and logins, and the cron are skipped"

# --- (1) state dirs, ak on PATH ---------------------------------------------
umask 077
dirs=("$AK" "$AK/state" "$AK/secrets" "$AK/tmp" "$AK/env")
if [ "$ROLE" = server ]; then
  dirs+=("$AK/runs" "$AK/wt" "$AK/work")
# On a standby these are its copy of its home's (agentkit/standby.py), which a takeover carries
# on from: they stay whole, open runs and all, and leave nobody anything to inspect.
elif [ ! -d "$AK/tmp/standby" ]; then
  # These belong to the server's loop. Remove only these paths, without following symlinks;
  # the bridge, server pointer, credentials and other local state must survive a reinstall.
  # A mistaken --client or unavailable Tailscale must not erase the server's unfinished work.
  if is_server_box "$SERVER_NAME"; then
    CLIENT_PRUNE_PENDING="local loop state kept: this host identifies as $SERVER_NAME; inspect it on the server before removing it"
  elif [ -d "$AK/runs" ] && ! python3 - "$AK/runs" <<'PYPRUNE'
import json, pathlib, sys

try:
    for directory in pathlib.Path(sys.argv[1]).iterdir():
        if not directory.is_dir():
            continue
        state = json.loads((directory / "run.json").read_text())
        if (not isinstance(state, dict) or not state.get("finished_at")
                or state.get("state") in ("queued", "running", "interrupted")
                or state.get("recovery_pending")):
            sys.exit(f"client prune: unfinished run {directory.name}")
except (OSError, ValueError) as exc:
    sys.exit(f"client prune: cannot verify local runs: {exc}")
PYPRUNE
  then
    CLIENT_PRUNE_PENDING="local loop state kept: unfinished or unreadable runs; inspect them on the server before removing them"
  else
    # What is still there, a session's own checkout or an ended run's, may be the only copy of its work.
    # Check both before removing either, and remove them only with rmdir so work that arrives meanwhile stays.
    prune_rc=0
    if [ -e "$AK/wt" ] || [ -L "$AK/wt" ] || [ -e "$AK/work" ] || [ -L "$AK/work" ]; then
      python3 - "$AK/wt" "$AK/work" <<'PYEMPTY' || prune_rc=$?
import errno, os, re, sys

flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
mounts = set()
try:
    with open("/proc/self/mountinfo", "rb") as fh:
        for line in fh:
            fields = line.split(b" ")
            if len(fields) > 4:
                mounts.add(re.sub(rb"\\([0-7]{3})",
                                  lambda m: bytes([int(m.group(1), 8)]),
                                  fields[4]))
except OSError:
    pass


def has_mount(path, fd=None):
    if os.path.ismount(path):
        return True
    if not mounts:
        return False
    real = None
    if fd is not None:
        try:
            real = os.fsencode(os.readlink(f"/proc/self/fd/{fd}"))
        except OSError:
            pass
    if real is None:
        parent = os.path.realpath(os.path.dirname(path) or ".")
        real = os.fsencode(os.path.join(parent, os.path.basename(path)))
    prefix = real if real.endswith(b"/") else real + b"/"
    return real in mounts or any(m.startswith(prefix) for m in mounts)


existing = []
status = 0
for path in sys.argv[1:]:
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        continue
    except OSError as exc:
        if exc.errno == errno.ELOOP or os.path.islink(path):
            print(f"client prune: {path} is a symlink; not following", file=sys.stderr)
            status = max(status, 4)
        elif has_mount(path):
            print(f"client prune: {path} is or holds mounted storage; not removing", file=sys.stderr)
            status = max(status, 5)
        else:
            print(f"client prune: cannot inspect {path}: {exc}", file=sys.stderr)
            status = max(status, 3)
        continue
    try:
        if has_mount(path, fd):
            print(f"client prune: {path} is or holds mounted storage; not removing", file=sys.stderr)
            status = max(status, 5)
            continue
        with os.scandir(fd) as entries:
            if next(entries, None) is not None:
                print(f"client prune: work remains in {path}", file=sys.stderr)
                status = max(status, 2)
                continue
    except OSError as exc:
        print(f"client prune: cannot inspect {path}: {exc}", file=sys.stderr)
        status = max(status, 3)
        continue
    finally:
        os.close(fd)
    existing.append(path)
if status:
    sys.exit(status)
for path in existing:
    try:
        os.rmdir(path)
    except FileNotFoundError:
        continue
    except OSError as exc:
        if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
            print(f"client prune: work remains in {path}", file=sys.stderr)
            sys.exit(2)
        if exc.errno == errno.EBUSY:
            print(f"client prune: {path} is busy or mounted; not removing", file=sys.stderr)
            sys.exit(5)
        if os.path.islink(path):
            print(f"client prune: {path} is a symlink; not following", file=sys.stderr)
            sys.exit(4)
        print(f"client prune: could not remove {path}: {exc}", file=sys.stderr)
        sys.exit(3)
PYEMPTY
    fi
    case "$prune_rc" in
      0) rm -rf -- "$AK/runs" ;;
      2) CLIENT_PRUNE_PENDING="local loop state kept: there is work in $AK/wt or $AK/work; check for mounted storage first (detach any mount without emptying it), then save and clear local work before installing again" ;;
      4) CLIENT_PRUNE_PENDING="local loop state kept: $AK/wt or $AK/work is a symlink and was not followed; inspect or unlink the symlink itself without emptying its target, then install again" ;;
      5) CLIENT_PRUNE_PENDING="local loop state kept: $AK/wt or $AK/work is or holds mounted storage; detach the mount without emptying its target, then install again" ;;
      *) CLIENT_PRUNE_PENDING="local loop state kept: could not inspect or remove $AK/wt or $AK/work; inspect them and resolve the error before installing again" ;;
    esac
  fi
fi
for d in "${dirs[@]}"; do
  mkdir -p -- "$d"; chmod 700 "$d"
done
# A seat started before ak stopped compacting seats runs a wrapper that types `/compact` into
# a Claude, Codex, Grok Build or OpenCode seat once the turn-end stamp it polls here is old
# enough.  Nothing writes one any more, and every update takes away the ones left, an idle
# seat's too.  The directory stays: an old Muse seat's wrapper still logs into it.
rm -f -- "$AK/state/idle-compact/"*.json
# The config lives here, never in the checkout: the shipped default is copied once, when there
# is no config yet, and no later install ever writes over what the owner has edited since.
if [ ! -e "$AK/config.toml" ]; then
  cp -- "$REPO/config.default.toml" "$AK/config.toml"
  chmod 600 "$AK/config.toml"
  echo "wrote $AK/config.toml from config.default.toml; it is yours to edit from here on"
fi
mkdir -p -- "$BIN"
[ "$ROLE" != server ] || mkdir -p -- "$HOME/code"  # where seats open and `ak watch` scans
ln -sfn -- "$REPO/bin/ak" "$BIN/ak"
# ak is the only command; drop the per-subcommand symlinks earlier versions installed here.
for stale in usage worker run notify orch __pycache__; do
  link="$BIN/$stale"
  [ -L "$link" ] || continue
  target=$(readlink -- "$link")
  # ours if it points here, or into a bin/ that still holds ak, or dangles at a dead */bin/<name>
  if [ "$target" = "$REPO/bin/$stale" ] || [ -e "${target%/*}/ak" ] ||
     { [ ! -e "$link" ] && [ "${target%"/bin/$stale"}" != "$target" ]; }; then
    rm -f -- "$link"
    echo "removed stale symlink $link -> $target"
  fi
done
echo "installed: $AK (0700) and $BIN/ak -> $REPO/bin/ak"
# PATH for login and non-login shells.  Debian's ~/.bashrc returns early when the shell is not
# interactive, so `ssh host ak` only sees a line placed above that return -- hence prepend.
# Keep the platform's own files and add what $SHELL reads, without creating files for other shells.
path_line="export PATH=\"\$HOME/.local/bin:\$HOME/.npm-global/bin:\$PATH\""
# fish_add_path is absent in fish 3.1 and skips missing dirs; building a local list preserves newlines and updates PATH once.
IFS= read -r fish_line <<'FISH'
set -l _ak "$HOME/.local/bin" "$HOME/.npm-global/bin"; set -l _p $_ak; for _d in $PATH; contains -- "$_d" $_ak; or set -a _p "$_d"; end; set -gx PATH $_p
FISH
case "$OS" in Darwin) rcs=(.zshrc .zprofile) ;; *) rcs=(.bashrc .profile) ;; esac
login_shell=${SHELL:-}; login_shell=${login_shell##*/}
case "$login_shell" in
  bash) rcs+=(.bashrc)
        if [ -e "$HOME/.bash_profile" ]; then rcs+=(.bash_profile)
        elif [ -e "$HOME/.bash_login" ]; then rcs+=(.bash_login)
        else rcs+=(.profile); fi ;;
  zsh)  rcs+=(.zshrc .zprofile) ;;
  fish) rcs+=(.config/fish/conf.d/agentkit.fish) ;;
esac
for rc in "${rcs[@]}"; do
  line=$path_line; case "$rc" in *.fish) line=$fish_line ;; esac
  rc=$HOME/$rc
  grep -qF 'agentkit PATH' -- "$rc" 2>/dev/null && continue
  mkdir -p -- "${rc%/*}" && [ -e "$rc" ] || : >"$rc"
  tmp=$(mktemp)
  { printf '# agentkit PATH (kept above bashrc non-interactive early return)\n%s\n\n' "$line"
    cat -- "$rc"; } >"$tmp"
  # cat, not mv: keep the rc file's own mode and owner; separate from rm so set -e fails on a
  # write error and leaves $tmp as a recovery copy after a short write
  cat -- "$tmp" >"$rc"
  rm -f -- "$tmp"
  echo "PATH line prepended to $rc"
done
export PATH="$INSTALL_PATH"

# Packages and sign-ins can outlast sudo's timestamp. A first server install already asked.
if [ "$SANDBOX" = 0 ] && [ "$TTY" = 1 ] && program sudo && [ "$(id -u)" != 0 ]; then
  check_sudo || true
  if [ -z "${AK_NO_SUDO_KEEPALIVE+x}" ] && command sudo -n true 2>/dev/null; then
    (
      # Waiting on a background child lets TERM stop the sleep immediately and reap it.
      trap 'kill "$!" 2>/dev/null || true; wait; exit 0' TERM
      while kill -0 "$$" 2>/dev/null; do
        sleep 50 & wait "$!"
        command sudo -n true & wait "$!" || exit 0
      done
    ) </dev/null >/dev/null 2>&1 &
    SUDO_KEEPALIVE_PID=$!
    stop_sudo_keepalive() {
      local status=$?
      kill "$SUDO_KEEPALIVE_PID" 2>/dev/null || true
      wait "$SUDO_KEEPALIVE_PID" 2>/dev/null || true
      return "$status"
    }
    # trap -p prints `trap -- 'commands' EXIT`. Keep those commands in this shell so they can
    # wait for its children. The && : passes even a failing status through under set -e.
    previous_exit=$(trap -p EXIT)
    previous_exit=${previous_exit% EXIT}
    eval "trap 'stop_sudo_keepalive && :; '${previous_exit#trap -- } EXIT"
  fi
fi

# --- (2) packages -----------------------------------------------------------
if [ "$SANDBOX" = 0 ] && [ "$OS" = Darwin ]; then
  if ! have brew; then
    if [ "$TTY" = 1 ]; then
      /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
      eval "$(/opt/homebrew/bin/brew shellenv 2>/dev/null || /usr/local/bin/brew shellenv 2>/dev/null || true)"
    else
      note "no Homebrew and no terminal to install it from; packages skipped"
    fi
  fi
  if have brew; then
    missing=()
    packages=(tmux:tmux mosh:mosh git:git gh:gh jq:jq node:node)
    [ "$ROLE" != client ] || packages=(mosh:mosh git:git)
    for pair in "${packages[@]}"; do
      have "${pair%%:*}" || missing+=("${pair##*:}")
    done
    py_ok || missing+=(python3)     # Apple's python3 is too old for tomllib; brew's is current
    [ ${#missing[@]} -eq 0 ] || brew install "${missing[@]}" || note "brew could not install: ${missing[*]}"
    require_python
    # the Tailscale app, not the formula: on a Mac the app is what holds the login and the tunnel
    have tailscale || [ -d /Applications/Tailscale.app ] || brew install --cask tailscale ||
      note "tailscale did not install; this machine reaches the server some other way"
  fi
elif [ "$SANDBOX" = 0 ]; then
  apt_packages() {
    export DEBIAN_FRONTEND=noninteractive
    missing=()
    # python3-pytest is not used by ak itself; tests/smoke.sh, the acceptance gate, runs its
    # generated repo's done-when command with it.  cron is what runs `ak watch` on the server;
    # rsync is what `ak standby` runs on a client (a Mac ships its own).
    packages=(tmux:tmux mosh:mosh git:git gh:gh jq:jq curl:curl rsync:rsync crontab:cron bwrap:bubblewrap)
    [ "$ROLE" != client ] || packages=(mosh:mosh git:git ssh:openssh-client curl:curl rsync:rsync)
    for pair in "${packages[@]}"; do
      have "${pair%%:*}" || missing+=("${pair##*:}")
    done
    py_ok || missing+=(python3)
    if [ "$ROLE" = server ]; then
      python3 -c 'import pytest' 2>/dev/null || missing+=(python3-pytest)
      dpkg -s unattended-upgrades >/dev/null 2>&1 || missing+=(unattended-upgrades)
    fi
    if [ ${#missing[@]} -gt 0 ]; then
      sudo -E apt-get update -y || note "apt-get update failed"
      for pkg in "${missing[@]}"; do
        sudo -E apt-get install -y "$pkg" || note "no $pkg package here; install it yourself"
      done
    fi
    # a distribution whose python3 is older than 3.11 usually ships a newer one under its own name;
    # apt-get reads a name no package has as a pattern (on Ubuntu 20.04 python3.12 installs
    # PostgreSQL 12), so it is asked only for a name apt lists; grep without -q reads all of
    # apt-cache's output, or pipefail could take apt-cache's SIGPIPE for "not listed".
    if ! py_ok; then
      for newer in python3.13 python3.12 python3.11; do
        apt-cache pkgnames "$newer" 2>/dev/null | grep -Fx -- "$newer" >/dev/null || continue
        sudo -E apt-get install -y "$newer" && break
      done || true
    fi
    require_python
    if [ "$ROLE" = server ]; then
      # chromium: how a reviewer looks at a UI change, headlessly
      have chromium || have chromium-browser ||
        sudo -E apt-get install -y chromium || sudo -E apt-get install -y chromium-browser ||
        note "no chromium package here; a reviewer cannot open a page"
      # Security updates apply themselves; nothing else does. A box that upgrades a harness or a
      # toolchain under a running job has changed the thing under test with nobody watching, and
      # a reboot in the middle of a run loses it -- hence Automatic-Reboot off.
      if dpkg -s unattended-upgrades >/dev/null 2>&1 && [ ! -e /etc/apt/apt.conf.d/51agentkit-security-only ]; then
        sudo -E tee /etc/apt/apt.conf.d/51agentkit-security-only >/dev/null <<'UNATTENDED'
// agentkit: security updates only, and never a reboot under a running job
Unattended-Upgrade::Origins-Pattern {
        "origin=Debian,codename=${distro_codename},label=Debian-Security";
        "origin=Debian,codename=${distro_codename}-security,label=Debian-Security";
        "origin=Ubuntu,archive=${distro_codename}-security";
};
Unattended-Upgrade::Automatic-Reboot "false";
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
UNATTENDED
        echo "unattended-upgrades: security origins only, no automatic reboot"
      fi
      # `x=$(node -v | sed ...)` would abort the whole script under `set -e` + pipefail on a box
      # with no node, so the version is read through a function that may fail.
      node_major() { have node && node -v | sed 's/^v\([0-9]*\).*/\1/'; }
      nm=$(node_major || true)
      if [ -z "$nm" ] || [ "$nm" -lt 20 ]; then
        # Debian 13 ships node 20 in apt; `satisfy` installs nothing when apt's newest nodejs is
        # older (Ubuntu 22.04/24.04, Debian 12), leaving NodeSource to supply node 22.
        if ! sudo -E apt-get satisfy -y 'nodejs (>= 20), npm'; then
          curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash - && sudo -E apt-get install -y nodejs ||
            note "node 20+ did not install; codex needs it"
        fi
      fi
    fi
  }
  # On openSUSE the npm wrapper can exist without the versioned npm package.
  npm_ok() { npm --version >/dev/null 2>&1; }
  node_version_ok() {
    local version
    version=$(node -v 2>/dev/null) && [[ $version =~ ^v?([0-9]+)(\.|$) ]] &&
      [ "${BASH_REMATCH[1]}" -ge 20 ]
  }
  node_ok() { node_version_ok && npm_ok; }
  pacman_install() {
    # Refresh the indexes only with a full upgrade.
    local pkg
    local -a _pkg_sudo_cmd=() names=() mapped
    for pkg in "$@"; do
      # Explicitly requesting nodejs conflicts with an installed LTS provider.
      if [ "$pkg" = nodejs ] && node_version_ok; then pkg=npm; fi
      read -ra mapped <<<"$(pkg_map pacman "$pkg")"
      names+=("${mapped[@]}")
    done
    _pkg_sudo
    _pkg_run pacman -Syu --noconfirm --needed -- "${names[@]}"
  }
  mapped_packages() {
    local pair pkg newer major install=pkg_install
    local -a packages=(mosh git curl rsync) missing=() pythons=()
    if [ "$ROLE" = server ]; then
      packages+=(tmux gh jq crontab:cron bwrap)
      have chromium || have chromium-browser || missing+=(chromium)
      node_ok || missing+=(nodejs)
    else
      packages+=(ssh:ssh-client)
    fi
    for pair in "${packages[@]}"; do
      have "${pair%%:*}" || missing+=("${pair#*:}")
    done
    py_ok || missing+=(python3)
    if [ "$PKG_MGR" = pacman ]; then
      # Try one upgrade first. An unavailable package must not cost us the others.
      install=pacman_install
      if [ ${#missing[@]} -gt 1 ] && pacman_install "${missing[@]}"; then
        missing=()
      fi
    fi
    for pkg in "${missing[@]}"; do
      "$install" "$pkg" || note "$PKG_MGR could not install $pkg"
    done
    if ! py_ok; then
      case $PKG_MGR in
        dnf) pythons=(python3.13 python3.12 python3.11) ;;
        zypper) pythons=(python313 python312 python311) ;;
      esac
      for newer in "${pythons[@]}"; do
        if pkg_install "$newer" && pick_python; then break; fi
      done
    fi
    require_python
    if [ "$ROLE" = server ] && ! node_ok; then
      for major in 22 20; do
        case $PKG_MGR in
          dnf) pkg_install "nodejs$major-npm-bin" || continue ;;
          zypper) pkg_install "nodejs$major" "npm$major" || continue ;;
          pacman) break ;;
        esac
        node_ok && return 0
      done
      note "node 20+ with npm did not install"
    fi
  }
  if ! PKG_MGR=$(pkg_manager); then
    note "no supported package manager here; install ssh mosh git rsync python3 yourself"
  elif ! program sudo; then
    note "no sudo here; skipping packages"
  else
    if [ "$PKG_MGR" = apt ]; then apt_packages; else mapped_packages; fi
    # Tailscale is how the Mac and the phone reach this box.
    have tailscale || curl -fsSL https://tailscale.com/install.sh | sh ||
      note "tailscale did not install; the Mac and the phone reach this box some other way"
  fi
  # npm's global prefix under $HOME: `npm i -g` needs no sudo and the bin dir is ours to export
  if [ "$ROLE" = server ] && have npm && { [ "$PKG_MGR" = apt ] || npm_ok; }; then
    mkdir -p -- "$NPM_PREFIX"
    [ "$(npm config get prefix 2>/dev/null)" = "$NPM_PREFIX" ] || npm config set prefix "$NPM_PREFIX" >/dev/null
  fi
fi
require_python

# --- (2b) this Mac's Linux machine, with ak's server installed in it -----------
# A new machine gets this checkout's commit from the Mac, so it needs no login to fetch it: a
# clone, and not the checkout, so that nothing uncommitted goes and git need not be there yet.
# From then on its checkout is the server's own, which its tick keeps at origin/main
# (update.go_live), its .git a file once a version is swapped in (versions.py).
if [ "$MACHINE" = 1 ]; then
  linux_machine_up ||
    { printf '%s\n' "install.sh: this Mac's Linux machine is not up; see above, then run $INSTALL_RERUN again" >&2; exit 1; }
  if ! linux_machine_run test -e agentkit/.git; then
    copy=$(mktemp -d)
    # Named origin whatever clone.defaultRemoteName says, so the lines below act on it.
    git clone -q --depth 1 --origin origin -- "file://$REPO" "$copy/agentkit"
    # The clone's own origin is this Mac's folder, which the machine does not mount.
    if origin=$(git -C "$REPO" remote get-url origin 2>/dev/null); then
      git -C "$copy/agentkit" remote set-url origin "$origin"
    else
      git -C "$copy/agentkit" remote remove origin
    fi
    tar -C "$copy/agentkit" -cf - . | linux_machine_run sh -c 'mkdir -p agentkit && tar -xf - -C agentkit'
    rm -rf -- "$copy"
    echo "linux: ak $(git -C "$REPO" rev-parse --short HEAD) copied into this Mac's Linux machine"
  fi
  # Failing here records no server, so the next install sets the machine up again.
  linux_machine_run bash agentkit/install.sh --server ||
    { printf '%s\n' "install.sh: the server install in this Mac's Linux machine did not finish; run $INSTALL_RERUN again" >&2; exit 1; }
fi

# --- (3) the harnesses: each adapter installs and logs its own in ------------
# One provider is enough to finish: a terminal run asks which missing subscriptions the person
# has, and only the programs that run their models go in.  With none installed the default is
# [all]; with some already in it asks about the missing ones with [none] so a user who already
# had one program (or is retrying a failed install) can add others without adding any unasked,
# and a machine with every offered program asks nothing.  Installed harnesses are checked and
# signed in first, then any added ones in the question's order.  With no terminal there is
# nobody to ask, so nothing is installed and each adapter only says whether it is logged in
# and the command that logs it in.  A subscription is offered where its program's adapter is
# present, under the name every screen gives it (config.NAMES, which
# tests/test_install_question.py holds these to), and is answered by that name in any case, by
# its program's (grokbuild's binary is grok and antigravity's is agy), or by several separated
# by commas or spaces.
if [ "$ROLE" = server ] && [ "$SANDBOX" = 0 ]; then
  installed="" offered="" names=""
  # a subscription, the program that runs its models, and that program's adapter
  for each in Claude:claude:claude ChatGPT:codex:codex Muse:muse:muse Grok:grok:grokbuild \
              Gemini:agy:antigravity MiMo:opencode:opencode; do
    IFS=: read -r name bin h <<<"$each"
    [ -f "$REPO/adapters/$h.sh" ] || continue
    if program "$bin"; then installed="$installed${installed:+ }$each"
    else offered="$offered${offered:+ }$each" names="$names${names:+, }$name"; fi
  done
  chosen=${installed:-$offered}
  if [ "$TTY" = 1 ] && [ -n "$offered" ]; then
    if [ -n "$installed" ]; then
      prompt="Which other subscriptions do you have ($names, or all)? [none] " added=""
    else
      prompt="Which subscriptions do you have ($names, or all)? [all] " added=$offered
    fi
    # Ending input (Ctrl-D) chooses nothing, even after a name typed, where Enter takes the
    # default: an empty answer keeps `added` as it is, here emptied.  The newline ends the
    # prompt's line, which EOF leaves open; both go to stdout, the terminal TTY vouches for,
    # since a stderr that has gone away would end the install with SIGPIPE.
    read -r -p "$prompt" answer ||
      { echo; note "no answer; installing nothing -- run $INSTALL_RERUN again to choose" 2>&1
        answer="" added=""; }
    # `read` trims the answer, and case folds as ASCII: a Turkish locale folds I to no i.  A
    # subscription's name is matched as typed; a program's, `all` and `none`, with every ASCII
    # space removed, as they always were.
    answer=$(printf '%s' "$answer" | LC_ALL=C tr '[:upper:][:space:]' '[:lower:] ')
    want() {
      local each name bin one=${1// /}
      if [ "$one" = all ]; then wanted+=" $choices"; return 0; fi
      for each in $choices; do
        IFS=: read -r name bin _ <<<"$each"
        if [ "$1" = "$name" ] || [ "$one" = "$bin" ]; then wanted+=" $each"; return 0; fi
      done
      return 1
    }
    case "${installed:+1}:${answer// /}" in
      :|1:|1:none) ;;
      *) wanted="" bad="" added=""
         choices=$(printf '%s' "$offered" | LC_ALL=C tr '[:upper:]' '[:lower:]')
         IFS=, read -ra parts <<<"$answer"
         # Try a whole comma field first so spaces inside a program name still work.
         for part in "${parts[@]}"; do
           read -r part <<<"$part"
           want "$part" && continue
           before=$wanted
           read -ra words <<<"$part"
           for word in "${words[@]:-}"; do
             want "$word" || bad=${bad:-"'$word'"}
           done
           # Where no word matched, name the whole unrecognized answer as before.
           [ "$before" != "$wanted" ] || bad="'$part'"
           [ -z "$bad" ] || break
         done
         for each in $choices; do
           case "$wanted " in *" $each "*) added="$added${added:+ }$each" ;; esac    # once, in order
         done
         [ -z "$bad" ] || { added=""
           note "$bad is not one of: $names, or all; installing nothing -- run $INSTALL_RERUN again to choose"; } ;;
    esac
    chosen="$installed${added:+${installed:+ }$added}"
  fi
  for each in $chosen; do
    IFS=: read -r _ bin h <<<"$each"
    if [ "$TTY" = 1 ]; then
      "$REPO/adapters/$h.sh" install || note "$bin did not install; see above"
      sign_in "$REPO/adapters/$h.sh" login || note "$bin login did not finish; run $INSTALL_RERUN again to retry"
    else
      "$REPO/adapters/$h.sh" login </dev/null || true    # says whether it is logged in, and how to
    fi
  done
  if have gh && ! gh auth status >/dev/null 2>&1; then
    if [ "$TTY" = 1 ]; then sign_in $GH_LOGIN || note "$GH_LOGIN did not finish"
    else
      note "gh is not logged in; run \`$GH_LOGIN\` so runs can push, open and merge PRs"
    fi
  fi
  # What a logged-in gh still leaves for git to fail on later, both of them three model calls
  # into the first run: no credential helper, so the push cannot authenticate, and no author,
  # so `git commit` refuses with the address it guessed from the hostname.  The login above
  # asks for neither.
  if have gh && have git && gh auth status >/dev/null 2>&1; then
    if [ -z "$(git config --global --get credential.https://github.com.helper 2>/dev/null || true)" ]; then
      if gh auth setup-git >/dev/null 2>&1; then echo "git: gh is the credential helper for github.com"
      else note "gh auth setup-git failed; a run's \`git push\` may not authenticate"; fi
    fi
    if [ -z "$(git config --global --get user.email 2>/dev/null || true)" ]; then
      gh_login=$(gh api user --jq .login 2>/dev/null || true)
      gh_id=$(gh api user --jq .id 2>/dev/null || true)
      # every write guarded: a git that will not write its own global config -- an unreadable
      # working directory is enough -- must not take the rest of the install down with it
      if [ -n "$gh_login" ] && [ -n "$gh_id" ] &&
         git config --global user.email "$gh_id+$gh_login@users.noreply.github.com"; then
        if [ -z "$(git config --global --get user.name 2>/dev/null || true)" ]; then
          git config --global user.name "$gh_login" || true
        fi
        echo "git: author set to $(git config --global --get user.name 2>/dev/null || true)" \
             "<$(git config --global --get user.email 2>/dev/null || true)>"
      else
        note "no git author here and this run could not set one; a worker's \`git commit\` will refuse until \`git config --global user.email\` is set"
      fi
    fi
  fi
  # Git leaves a new branch and its commits to the kernel to write out.  This server froze on
  # 28 Dec 2026 as a run made its branch: the file came back empty, and every fetch in that
  # repository failed until someone removed it.  With this git writes both out before a branch
  # names them, and the filesystem's journal keeps that order.  By sync_file_range, not fsync,
  # which a turn's box answers without a disk (agentkit/syncs.py).
  if have git && ! git config --global --get-regexp '^core.fsync' >/dev/null 2>&1; then
    { git config --global core.fsync committed &&
      git config --global core.fsyncMethod writeout-only; } || true
  fi
fi
if [ "$SANDBOX" = 0 ]; then
  if have tailscale && ! tailscale status >/dev/null 2>&1; then
    if [ "$TTY" = 1 ] && [ "$OS" != Darwin ]; then sign_in sudo tailscale up || note "tailscale up did not finish"
    else note "tailscale is not up; \`sudo tailscale up\` (or the app) joins the tailnet"; fi
  fi
fi
# A seat's PATH begins at $AK/bin, whose shims guard its own calls (agentkit/guard.py).  Linked
# by every install, which every update runs, so a shim an update adds guards the seats already
# open; linked only as a seat started, the ssh shim waited for the next seat to start.
python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from agentkit import guard; guard.install_shim()' "$REPO" ||
  note "the seat guards in $AK/bin were not linked; the next seat started links them"

# --- (3b) the shared browser: the stack and MCP servers on the server only ----
# Two halves with two homes.  The stack is the machine's -- apt packages, systemd units, a
# Chromium holding real logins -- so it is stood up on the server only, never under a sandbox
# HOME, and stopped on a Linux client: a machine that takes over starts it again. The bootstrap
# checks ownership before touching the machine's shared stack.
# Registration writes this HOME's harness configs, sandbox HOME included on a server.
# The shared browser MCP server is the machine's too: one pinned install and one unit for
# every seat, set up here once rather than fetched per session.
if [ "$ROLE" = server ] && [ "$SANDBOX" = 0 ]; then
  bash "$REPO/browser/install.sh" || note "browser step did not finish; continuing install; \`ak browser status\` says what is missing"
  ak browser install || note "ak browser install did not finish; the browser tool has no shared server"
elif [ "$SANDBOX" = 0 ] && [ "$OS" = Linux ]; then
  bash "$REPO/browser/install.sh" --client || note "the shared browser still runs here, on a client of ak's home"
fi
if [ "$ROLE" = server ] && { have claude || have codex || have agy; }; then
  ak browser mcp-register || note "ak browser mcp-register did not finish; a harness it names has no browser tool"
fi

# --- (4) the rulebook: agentkit's sessions only, never the user's own files ---
# Adapters now pass `orchestrator.md` to each session at launch. Undo only our old
# rulebook links and restore the newest backup beside each one.
REPO_REAL=$(cd -- "$REPO" && pwd -P)
for target in "$HOME/.codex/AGENTS.md" "$HOME/.claude/CLAUDE.md"; do
  [ -L "$target" ] || continue
  # where the link really points: a relative destination names this checkout just as well as
  # an absolute one, so it is resolved against the link's own directory before it is judged.
  # A link we cannot resolve -- into a checkout that is gone -- is left alone rather than
  # guessed at; nothing here removes a link it has not proved is ours.
  link=$(readlink -- "$target")
  case $link in /*) dest=$link ;; *) dest="${target%/*}/$link" ;; esac
  dir=$(cd -- "${dest%/*}" 2>/dev/null && pwd -P) || dir=""
  [ -n "$dir" ] || continue
  case "$dir/" in "$REPO_REAL"/*) ;; *) continue ;; esac
  rm -f -- "$target" || continue
  echo "unlinked $target; agentkit's rules now reach its own sessions only"
  # The newest backup by name, not by mtime: `cp -p` gave it the mtime of the file it holds,
  # so the newest copy need not be the newest file.  A glob and no `ls`: with nothing to match,
  # `ls` fails, and under this installer's `set -e` that would end the install here -- with the
  # first link removed and the second one still standing.
  backup=""
  for candidate in "$target".bak-[0-9]*; do
    if [ -f "$candidate" ]; then backup=$candidate; fi
  done
  if [ -n "$backup" ]; then
    mv -- "$backup" "$target"
    echo "restored $target from $backup"
  fi
done

# --- yolo defaults: every harness on the server, no per-run flag ------------
# Runs on a plain install too, and last, because on a fresh --vm box python3 only exists once
# the block above has installed it. Idempotent: nothing here rewrites a file it already agrees
# with. The adapters keep passing their own bypass flags; this is for the interactive seat and
# for anything the user starts by hand.
ystamp=$(date +%Y%m%d)
PY3=$(command -v python3 || true)
[ "$ROLE" != server ] || [ -n "$PY3" ] || echo "note: no python3; skipping the ~/.claude and ~/.codex yolo defaults" >&2

# (a) Claude Code: merge into settings.json, never rewrite it wholesale
if [ "$ROLE" = server ] && [ -n "$PY3" ]; then
  mkdir -p -- "$HOME/.claude"
  if ! "$PY3" - "$HOME/.claude/settings.json" "$ystamp" <<'PY'
import json, os, pathlib, shutil, sys

path, stamp = pathlib.Path(sys.argv[1]), sys.argv[2]
try:
    raw = path.read_text()
except FileNotFoundError:
    raw, data = None, {}
except OSError as exc:
    sys.exit(f"cannot read {path}: {exc}")
else:
    try:
        data = json.loads(raw)
    except ValueError as exc:
        # a malformed file is not a missing one: replacing it would drop the user's settings
        sys.exit(f"{path} is not valid JSON ({exc}); left alone")
    if not isinstance(data, dict):
        sys.exit(f"{path} is not a JSON object; left alone")
perms = data.get("permissions")
perms = dict(perms) if isinstance(perms, dict) else {}
env = data.get("env")
env = dict(env) if isinstance(env, dict) else {}
# The hooks themselves are the adapter's -- `adapters/<h>.sh hooks`, called for every harness
# below -- so nothing here writes hook JSON.
if (perms.get("defaultMode") == "bypassPermissions"
        and data.get("skipDangerousModePermissionPrompt") is True
        and env.get("DISABLE_AUTOUPDATER") == "1"):
    print(f"yolo: {path} already bypassPermissions, autoupdater pinned")
    raise SystemExit(0)
if raw is not None:                     # back up only when something actually changes
    backup = path.with_name(f"{path.name}.bak-{stamp}")
    shutil.copy2(path, backup)
    print(f"backed up {path} -> {backup}")
perms["defaultMode"] = "bypassPermissions"
data["permissions"] = perms
data["skipDangerousModePermissionPrompt"] = True
# `ak update` is the only way a harness moves: an autoupdate mid-run changes the thing under
# test between one round and the next, and nothing would say so
env["DISABLE_AUTOUPDATER"] = "1"
data["env"] = env
tmp = path.with_name(f"{path.name}.ak-tmp")
tmp.write_text(json.dumps(data, indent=2) + "\n")
os.replace(tmp, path)
print(f"yolo: {path} permissions.defaultMode=bypassPermissions, "
      "skipDangerousModePermissionPrompt=true, env.DISABLE_AUTOUPDATER=1")
PY
  then
    echo "note: ~/.claude/settings.json left unchanged; set permissions.defaultMode yourself" >&2
  fi
fi

# (a2) and its lifecycle hooks, which are the adapter's own: every harness is asked to wire or
# refresh its own, idempotently, and one with none says so and writes nothing.  This is what
# makes a seat's row say whether it is working, asking or waiting for the user.
if [ "$ROLE" = server ]; then
  for h in claude codex muse grokbuild opencode antigravity; do
    "$REPO/adapters/$h.sh" hooks || note "$h hooks were not wired; that seat falls back to its screen rules"
  done
fi

# (b) Codex: approval_policy, sandbox_mode and no startup update prompt (versions are pinned), top level, other content untouched
if [ "$ROLE" = server ] && [ -n "$PY3" ]; then
  mkdir -p -- "$HOME/.codex"
  if ! "$PY3" - "$HOME/.codex/config.toml" <<'PY'
import os, pathlib, sys

path = pathlib.Path(sys.argv[1])
want = {"approval_policy": '"never"', "sandbox_mode": '"danger-full-access"', "check_for_update_on_startup": "false"}


def trailing_comment(value):
    """The `# ...` a TOML value line ends with, with the spacing before it, or ''.

    Rewriting a key must not throw away what the user wrote next to it, and a `#` inside the
    value is part of the value, not the start of a comment -- so quoting is tracked.
    """
    quote = None
    for i, ch in enumerate(value):
        if quote:
            quote = None if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch == "#":
            head = value[:i]
            return (head[len(head.rstrip()):] or "  ") + value[i:].rstrip("\n")
    return ""


try:
    lines = path.read_text().splitlines(keepends=True)
except FileNotFoundError:
    lines = []
except OSError as exc:
    sys.exit(f"cannot read {path}: {exc}")

# Only the region above the first [table] header is top level, and that is the only region a
# bare key may live in; `anchor` is where a missing key goes -- after the key we replaced,
# else after model_reasoning_effort, else at the very top.
out, seen, anchor, changed, toplevel = [], set(), None, False, True
for line in lines:
    stripped = line.lstrip()
    if toplevel and stripped.startswith("["):
        toplevel = False
    key = stripped.split("=", 1)[0].strip().strip("\"'") if "=" in stripped else ""
    if toplevel and key in want:
        replacement = f"{key} = {want[key]}{trailing_comment(stripped.split('=', 1)[1])}\n"
        changed = changed or line != replacement
        out.append(replacement)
        seen.add(key)
        anchor = len(out)
        continue
    if toplevel and key == "model_reasoning_effort":
        anchor = len(out) + 1
    out.append(line)
missing = [f"{k} = {v}\n" for k, v in want.items() if k not in seen]
if missing:
    at = anchor if anchor is not None else 0
    # only a file's last line can lack its newline, and appending straight after one would
    # glue the new key onto it -- `model_reasoning_effort = "xhigh"approval_policy = "never"`
    if at > 0 and not out[at - 1].endswith("\n"):
        out[at - 1] += "\n"
    out[at:at] = missing
    changed = True
if not changed:
    print(f"yolo: {path} already approval_policy=never, sandbox_mode=danger-full-access")
    raise SystemExit(0)
tmp = path.with_name(f"{path.name}.ak-tmp")
tmp.write_text("".join(out))
os.replace(tmp, path)
print(f"yolo: {path} approval_policy=never, sandbox_mode=danger-full-access")
PY
  then
    echo "note: ~/.codex/config.toml left unchanged; set approval_policy yourself" >&2
  fi
fi

# Each app server watches the nearest existing parent of each skills directory.
# Without these parents, ordinary opens in $HOME and /etc wake every server.
if [ "$ROLE" = server ] && [ "$OS" = Linux ] && [ "$SANDBOX" = 0 ] && program codex; then
  [ -e "$HOME/.agents" ] || [ -L "$HOME/.agents" ] ||
    mkdir -m 700 -- "$HOME/.agents" 2>/dev/null || true
  [ -e /etc/codex ] || [ -L /etc/codex ] ||
    sudo -n mkdir -m 755 /etc/codex >/dev/null 2>&1 || true
fi

# (c) Muse Code has no config-level yolo, verified against muse 1.0.2: approval mode's only
# sources are the startup flags, a session replay and an in-session reconfigure;
# --trust-workspace says outright that it does not save trust; and the settings surface
# (~/.config/muse/settings.json) has no approval, sandbox or trust key. The adapter's own
# --yolo is the whole story.
[ "$ROLE" != server ] || echo "yolo: muse has no config-level yolo (muse 1.0.2); the adapter's --yolo covers it"
# Muse's launcher checks its channel hourly and replaces the binary in the background unless
# MUSE_NO_AUTO_UPDATE=1 is in the environment. ak sets it for all it starts (`config.PINS`).
# The shell export below also covers manual commands, and the adapter's `hooks` any other.

# (d) Shell aliases, in one block this script owns
case "$(uname -s)" in
  Darwin) rc="$HOME/.zshrc" ;;
  *)      rc="$HOME/.bashrc" ;;
esac
[ -e "$rc" ] || : >"$rc"
tmp=$(mktemp)
# Drop our previous block wherever it sat, plus any older `alias orch=` the block would
# duplicate.  A block whose end marker someone deleted is not ours to swallow: everything after
# the stray start marker is buffered and put back, and only the marker itself is dropped, so the
# next run sees a file with no stray marker left in it.
awk '
  /^# agentkit aliases$/ && !skip     { skip = 1; buf = ""; next }
  skip && /^# end agentkit aliases$/  { skip = 0; buf = ""; next }
  skip                                { buf = buf $0 ORS; next }
  /^[[:space:]]*alias orch=/          { next }
                                      { print }
  END                                 { printf "%s", buf }
' "$rc" >"$tmp"     # no --: BSD awk has no end-of-options marker, and $rc is absolute
cat >>"$tmp" <<'ALIASES'
# agentkit aliases
export MUSE_NO_AUTO_UPDATE=1   # muse updates itself hourly otherwise; `ak update` owns that
export AGY_CLI_DISABLE_AUTO_UPDATE=true   # and agy whenever it starts
alias orch='ak orch'
ALIASES
if [ "$OS" = Darwin ]; then
  printf '%s\n' '[[ -o interactive ]] && command -v ak >/dev/null 2>&1 && { ak macbridge --reader >/dev/null 2>&1 &! }' >>"$tmp"
fi
printf '%s\n' '# end agentkit aliases' >>"$tmp"
# Minimal installs can lack `cmp`, or leave an unrunnable shim on PATH; fall back to python3.
same_file() {
  local status=0
  if program cmp; then
    { command cmp -s -- "$1" "$2"; } >/dev/null 2>&1 || status=$?
    if [ "$status" -le 1 ]; then return "$status"; fi
  fi
  python3 -c 'import pathlib, sys; sys.exit(0 if pathlib.Path(sys.argv[1]).read_bytes() == pathlib.Path(sys.argv[2]).read_bytes() else 1)' "$1" "$2"
}
if same_file "$tmp" "$rc"; then
  rm -f -- "$tmp"
  echo "yolo: $rc aliases already current"
else
  # cat, not mv: keep the rc file's own mode and owner; separate from rm so set -e fails on a
  # write error and leaves $tmp as a recovery copy after a short write
  cat -- "$tmp" >"$rc"
  rm -f -- "$tmp"
  echo "yolo: alias orch and MUSE_NO_AUTO_UPDATE=1 written to $rc"
fi

# --- (e) the phone key lands in `ak attach` --------------------------------

# --- (f) secrets: asked for once, when there is someone to ask ----------------
# `claude setup-token` mints a long-lived token, and a worker given one never reads or refreshes
# the seat's own ~/.claude/.credentials.json: the refresh race that logged the whole box out at
# one in the morning cannot happen again.  Asked once, only where there is somebody to ask,
# the file is absent and the seat login is good (`setup-token` traps a user whose login failed);
# the seat keeps its own interactive login, and a box without the file falls back as before.
claude_worker_token() {
  local file="$AK/secrets/claude_oauth_token" answer
  [ ! -s "$file" ] || return 0            # already minted: setup-token is never run again
  [ "$ROLE" = server ] && [ "$SANDBOX" = 0 ] && [ "$TTY" = 1 ] && have claude && "$REPO/adapters/claude.sh" auth seat </dev/null >/dev/null 2>&1 || return 0
  echo "claude: minting a worker token so headless turns never share the seat's OAuth pair"
  sign_in claude setup-token || note "claude setup-token did not finish"
  read -r -p "Paste the token it printed (Enter to skip): " answer || answer=""
  [ -n "$answer" ] || return 0
  (umask 077; printf '%s\n' "$answer" >"$file") || return 0
  chmod 600 "$file" || true       # umask already made it 0600; a refused chmod is not fatal
  echo "secrets: claude_oauth_token written"
}

claude_worker_token

# --- (g) server or client ---------------------------------------------------
# A client remembers the server's ssh alias, and a bare `ak` runs the menu over there.  The
# server has no alias file. The watcher retries recoverably and pins reviews to their SHA, and
# every tick also nudges the seats that have stalled on their harness's own error -- which is
# why it runs every three minutes and not every ten; install (or restore) its cron on each
# server install.
CRON_TAG="# agentkit watch"
# A reinstall owns the one live line: every crontab line carrying the tag goes first, whether
# it is the live one or a copy somebody commented out to pause the tick by hand. The match is
# the tag with its `#`s and spacing loose, so a retyped or re-commented pause is still ours.
# `ak move` reads this line to see a tick on the machine it would copy to.
CRON_MATCH='#+[[:space:]]*agentkit[[:space:]]+watch([[:space:]]|$)'
# cron reads a backslash and the next character as a pair, makes \% a % and ends the command at
# any other %, then hands it to sh: a path goes in as one single-quoted word, each % stepping out
# of the quotes as \%, where no backslash of the path's comes right before it
cron_word() { local word=${1//\'/\'\\\'\'}; word=${word//%/\'\\%\'}; printf "'%s'" "$word"; }
# In a container, and under WSL2 without systemd, cron installs and nothing starts it, so a tick
# in the crontab never runs.  Every Linux tells each process in one read of /proc/<pid>/status,
# its name on the first line, a newline or backslash in it escaped, and its state on a `State:`
# line; this shell reads them all, as no program handed thousands of paths, or one starting with
# a hyphen, would.  An exited cron keeps its name, and runs nothing, until its parent reaps it:
# its state is then Z (zombie) or X (dead).
cron_runs() {
  local file status name
  for file in "${AK_PROC:-/proc}"/[0-9]*/status; do
    name=${file%/status}; name=${name##*/}
    [[ $name = *[!0-9]* ]] && continue
    status=; IFS= read -rd '' status 2>/dev/null <"$file" || true
    name=${status%%$'\n'*}; status=${status#*$'\nState:\t'}
    # `[`, not `case`, compares exactly whatever shopt nocasematch a BASHOPTS turns on
    if [ "$name" = $'Name:\tcron' ] || [ "$name" = $'Name:\tcrond' ]; then
      [[ $status = [ZX]* ]] || return 0
    fi
  done
  return 1
}
cron_start() {
  have sudo || return 1
  [ "${PKG_MGR:-apt}" = apt ] || have "$1" || return 1
  # Either command may return before cron shows in /proc, or exit nonzero after starting it.
  sudo -n "$@" </dev/null >/dev/null 2>&1 || true
  local attempt
  for attempt in {1..15}; do
    cron_runs && return 0
    sleep 0.2
  done
  cron_runs
}
cron_enabled() {
  local enabled_state
  enabled_state=$(systemctl is-enabled "$1" 2>/dev/null || true)
  # enabled-runtime also exits zero, but lasts only until reboot.
  [ "$enabled_state" = enabled ] || [ "$enabled_state" = static ]
}
CRON_RETRY=""
cron_said() {
  local manager=${PKG_MGR:-apt} CRON_UNIT=cron started=0
  local run_systemd=${AK_RUN_SYSTEMD:-/run/systemd/system}
  case $manager in
    dnf) CRON_UNIT=crond ;;
    pacman) CRON_UNIT=cronie ;;
  esac
  local -a start=(service "$CRON_UNIT" start)
  if [ "$manager" != apt ] && [ -d "$run_systemd" ] && have systemctl; then
    start=(systemctl start "$CRON_UNIT")
  fi
  if [ "$OS" != Darwin ] && ! cron_runs; then
    if ! cron_start "${start[@]}"; then
      CRON_RETRY="sudo ${start[*]}"
      note "cron is not running here, so nothing runs ak watch; start it ($CRON_RETRY) and have it start with this machine"
      return
    fi
    started=1
  fi
  [ -z "$1" ] || { rm -f -- "$AK/state/server"; echo "server: $1"; }
  if [ "${start[0]}" = systemctl ]; then
    if systemctl is-active -q "$CRON_UNIT" 2>/dev/null && ! cron_enabled "$CRON_UNIT"; then
      sudo -n systemctl enable "$CRON_UNIT" >/dev/null 2>&1 || true
      cron_enabled "$CRON_UNIT" || note "$CRON_UNIT is not enabled to start at boot"
    fi
  elif [ "$started" = 1 ] && { [ "$manager" != apt ] || [ ! -d "$run_systemd" ]; }; then
    note "nothing starts cron when this machine starts, so \`sudo ${start[*]}\` is needed after each restart"
  fi
}
case "$ROLE" in
  client)
    printf '%s\n' "$ALIAS" >"$AK/state/server"
    echo "client: the server is \`ssh $ALIAS\`; \`ak\` runs the menu there" ;;
  server)
    # the record of a server goes only where the crontab holds the tick and cron runs it: an
    # install that leaves no running tick leaves a client, whose job runs the install again,
    # never a machine with no client job and no tick.  It goes before the line said of it, so
    # what printing meets decides nothing.
    tick_msg=""
    if [ "$SANDBOX" = 1 ]; then
      rm -f -- "$AK/state/server"
      echo "server: sandbox HOME, so the ak watch cron is not installed"
    elif ! have crontab; then
      note "no crontab here; run \`ak watch\` every three minutes some other way"
    # every crontab exits 1 for an account with no table yet; any other failure is a table it
    # could not read, and writing would replace the owner's jobs with ak's line alone
    elif ! { current=$(crontab -l 2>/dev/null) || [ $? = 1 ]; }; then
      note "the crontab could not be read, so the ak watch cron is not installed; \`crontab -l\` says why"
    else
      # After a move, the version it replaced decides whether the move stays, from outside the
      # new release, which may be what cannot start; whatever that keeper does, the tick runs.
      keeper=$(cron_word "$AK/tmp/keep/ak") watch_log=$(cron_word "$AK/tmp/watch.log")
      cron_line="*/3 * * * * export PATH=$(cron_word "$BIN:$NPM_PREFIX/bin:/usr/local/bin:/usr/bin:/bin");"
      cron_line+=" [ -x $keeper ] && $keeper back --when-broken >>$watch_log 2>&1;"
      cron_line+=" $(cron_word "$REPO/bin/ak") watch >>$watch_log 2>&1 $CRON_TAG"
      wanted=$({ [ -z "$current" ] || printf '%s\n' "$current" | grep -vE -- "$CRON_MATCH" || true
                 printf '%s\n' "$cron_line"; })
      if [ "$current" = "$wanted" ]; then
        tick_msg="the ak watch cron is already installed"
      elif printf '%s\n' "$wanted" | crontab -; then
        tick_msg="ak watch runs every three minutes from cron"
      fi
    fi
    [ "$SANDBOX" = 1 ] || cron_said "$tick_msg" ;;
esac

if py_ok; then
  echo "ready: ak runs on $(python3 --version 2>&1)"
else
  note "ak needs python 3.11 or newer (tomllib); python3 here is $(python3 --version 2>&1 || echo missing)"
fi

# Existing Claude sessions retain the settings they started with. `ak orch list` shows which
# seats predate this install; stopping one remains an explicit, exact-name operation.
[ "$ROLE" != server ] || [ -e "$AK/state/installed-at" ] || date +%s >"$AK/state/installed-at"

# --- (g2) the two tmux options the sessions already running want -------------
# `ak orch` writes them into agentkit's own tmux config, which a tmux server reads when it
# starts -- and a server that is already up never will, while the sessions in it are exactly
# the ones that have been open longest.  So they are set on the running servers here too:
# `mouse on`, so that a touch scroll on the phone scrolls the session's output instead of
# sending arrow keys into the harness, and 50000 lines of it to scroll.
#
# On agentkit's own server they are set globally: that server is the toolkit's, and every
# session on it is a seat.  On the default server nothing is set globally -- it is somebody
# else's tmux, and one legacy seat of ours is no reason to change how their own sessions behave
# -- so there the two options are set on the marked seats themselves, one session at a time.
# Both are session options, and both reach the windows a session opens from then on.
#
# Under a sandbox HOME only a server the caller named itself ($AGENTKIT_TMUX_SOCKET, which is how
# the suite gets one of its own) is touched: every other server belongs to the account, not to
# the throwaway home being installed into.
# tmux's own flags come before the subcommand -- `tmux -L agentkit set -g mouse on`, never
# `tmux set -L agentkit -g` -- so the server is named here and the rest is the set-option's.
# A tmux that rejects the command says so and stops the install: an option silently not set is
# what this section exists to fix, and swallowing the error is how it stayed unset.
ak_tmux() {   # ak_tmux <socket or ""> <tmux command...>: "" is the default server
  local socket=$1; shift
  if [ -n "$socket" ]; then env -u TMUX tmux -L "$socket" "$@"; else env -u TMUX tmux "$@"; fi
}
tmux_options() {   # tmux_options <what to call it> <socket or ""> <target...>: -g, or -t <session>
  local where=$1 socket=$2 out option; shift 2
  for option in "mouse on" "history-limit 50000" "remain-on-exit on"; do
    # unquoted on purpose: each option above is its name and its value, two words
    if ! out=$(ak_tmux "$socket" set "$@" $option 2>&1); then
      echo "install.sh: tmux rejected \`set $* $option\` on $where: $out" >&2
      return 1
    fi
  done
  echo "tmux: mouse on, 50000 lines of history, remain-on-exit on $where"
}
if have tmux; then
  AK_SOCKET=${AGENTKIT_TMUX_SOCKET:-agentkit}
  if [ "$ROLE" = server ] && { [ "$SANDBOX" = 0 ] || [ -n "${AGENTKIT_TMUX_SOCKET:-}" ]; } &&
     env -u TMUX tmux -L "$AK_SOCKET" list-sessions >/dev/null 2>&1; then
    tmux_options "the agentkit server ($AK_SOCKET)" "$AK_SOCKET" -g
  fi
  # `#{@ak_orch}` is the mark `ak orch` puts on its own sessions: on the default server it is
  # what tells a legacy seat from the user's own tmux work, which is none of this script's
  if [ "$ROLE" = server ] && [ "$SANDBOX" = 0 ]; then
    # the mark and the name, in that order and with a space between: a session without the mark
    # begins that line with the space, so no name of theirs can be read as a mark of ours
    while IFS= read -r legacy; do
      # a seat that ended between that listing and now is nobody's failure; anything else is
      ak_tmux "" has-session -t "=$legacy" >/dev/null 2>&1 || continue
      tmux_options "the legacy seat $legacy on the default server" "" -t "$legacy"
    done < <(env -u TMUX tmux list-sessions -F '#{@ak_orch} #{session_name}' 2>/dev/null \
               | sed -n 's/^1 //p')
  fi
fi

# --- a crashed program leaves no core dump file -------------------------------
# The kernel's default pattern, `core`, writes a crashed process's whole memory into its working
# directory wherever its limit allows one, and a container's processes run under the container
# daemon's, which allows any size: crashing browser tests once left 39 GiB in a seat's scratch
# folder.  Nobody reads one: a crash is chased from what the program printed.  A live pattern
# starting with `|` hands dumps to a program, a collector the owner set up or ours, and is left
# as it is; any other becomes ours, which discards them, now and on every boot.
SYSCTL_D="${AK_SYSCTL_D:-/etc/sysctl.d}"
# `sysctl_set LIVE KEY VALUE NAME WHY` sets KEY to VALUE on every boot, through ak's entry for
# NAME in sysctl.d in place of an earlier install's, then now, in the LIVE file: the entry first,
# as the live value alone decides whether an install writes it, and once that is ours none does.
sysctl_set() {
  local LC_ALL=C ours=-agentkit-$4.conf name names fit last=zz earlier=()   # C: lengths and order in bytes
  # listed and measured through sudo, as written, so an entry only root can reach still sorts
  # before ours
  sudo -n mkdir -p -- "$SYSCTL_D" 2>/dev/null && names=$(sudo -n ls -- "$SYSCTL_D" 2>/dev/null) &&
    fit=$(sudo -n getconf NAME_MAX "$SYSCTL_D" 2>/dev/null) || return 1
  fit=$((fit - ${#ours}))
  # systemd-sysctl applies entries in the byte order of their names, the last value for a key
  # winning, and a name extended sorts after it: ours is the last of `zz` and every other name
  # (99-sysctl.conf, which is /etc/sysctl.conf, included), extended, so it is applied last.
  # Only that rule makes these two shapes, but a name proves nothing: an entry of either is ak's
  # only if it is a file whose bytes open with the line every release has written first into
  # each (a pipe is never opened), and an owner's is followed like any other.  ak's own under
  # this name is an earlier install's, removed once ours is written, so a write that fails leaves
  # every boot the setting that worked; under another it is another key's, followed only if it
  # holds this key's last part, which every spelling of the key does, so one this key was added
  # to still applies first and neither of ak's names grows out of the other's.
  # split in place, and ak's earlier entries kept in an array, as a here-string may need a
  # temporary file a full disk refuses
  names+=$'\n'
  while [ -n "$names" ]; do
    name=${names%%$'\n'*} names=${names#*$'\n'}
    case $name in
      zz-agentkit-*.conf|*.conf-agentkit-*.conf)
        if sudo -n test -f "$SYSCTL_D/$name" 2>/dev/null && sudo -n sed 1q -- "$SYSCTL_D/$name" \
             2>/dev/null | grep -qa "^# Written by agentkit's install\.sh"; then
          case $name in
            zz"$ours"|*.conf"$ours") earlier+=("$name"); continue ;;
          esac
          sudo -n grep -qF -- "${2##*.}" "$SYSCTL_D/$name" 2>/dev/null || continue
        fi ;;
      *.conf) ;;
      *) continue ;;
    esac
    [[ $name > $last ]] && last=$name
  done
  name=$last
  # one too long to extend within the filesystem's limit gives way to a .conf name that fits:
  # cut, then until ours sorts after it, a last 0xff dropped or a last byte raised (past `/`,
  # which no name holds)
  if [ ${#name} -gt $fit ]; then
    name=${name:0:fit-5}
    until [[ $name.conf$ours > $last ]]; do
      case ${name: -1} in
        '') return 1 ;;
        $'\377') name=${name%?} ;;
        *) name=${name%?}$(printf '%s' "${name: -1}" | tr '\000-\055\056\057-\376' '\001-\056\060\060-\377') ;;
      esac
    done
    name+=.conf
  fi
  printf '%s\n' "# Written by agentkit's install.sh: $5" "$2 = $3" |
    sudo -n tee "$SYSCTL_D/$name$ours" >/dev/null 2>&1 || return 1
  # `[`, as nocasematch loosens a pattern; `+`, as bash before 4.4 takes an empty array for unset
  for last in ${earlier[@]+"${earlier[@]}"}; do
    [ "$last" = "$name$ours" ] || sudo -n rm -f -- "$SYSCTL_D/$last" 2>/dev/null || return 1
  done
  printf '%s' "$3" | sudo -n tee "$1" >/dev/null 2>&1
}
CORE_PATTERN="${AK_CORE_PATTERN:-/proc/sys/kernel/core_pattern}"
if [ "$SANDBOX" = 1 ] || ! core_now=$(cat -- "$CORE_PATTERN" 2>/dev/null) ||
   [ "${core_now:0:1}" = "|" ]; then
  :   # a sandbox touches no host, and one with no pattern to read (a Mac) has none to set
elif ! have sudo || ! sudo -n true 2>/dev/null; then
  note "core dumps: no passwordless sudo, so kernel.core_pattern is not set to discard them; run \`sudo -v\` and re-run $INSTALL_RERUN"
elif sysctl_set "$CORE_PATTERN" kernel.core_pattern '|/bin/false' no-core-dumps \
       "a crashed program leaves no core dump file"; then
  echo "core dumps: a crashed program leaves none, now and on every boot"
else
  note "core dumps: kernel.core_pattern could not be set; see $SYSCTL_D"
fi

# --- (g2a) swapped memory stays compressed in RAM before it reaches the disk --
# Idle program heaps are most of what a busy host swaps, and they compress about three to
# one, so zswap turns most swap-ins from disk reads into decompressions.  zswap is a cache in
# front of the swap already there: the shrinker still moves cold pages to the disk, and the
# pool share stays the kernel's own.  A host with no swap, or swapping to zram already, is
# left as it is.  The values apply now and, through a tmpfiles.d entry, on every boot.
SYS="${AK_SYS:-/sys}"
ZSWAP="$SYS/module/zswap/parameters"
ZSWAP_TMPFILES="${AK_TMPFILES_D:-/etc/tmpfiles.d}/agentkit-zswap.conf"
swaps=$(awk 'NR > 1 { print $1 }' "${AK_PROC_SWAPS:-/proc/swaps}" 2>/dev/null || true)
zswap_on() {   # write the boot entry, then each of its values now
  local _ path value
  sudo -n mkdir -p -- "${ZSWAP_TMPFILES%/*}" 2>/dev/null || return 1
  printf '%s' "$zswap_entry" | sudo -n tee "$ZSWAP_TMPFILES" >/dev/null 2>&1 || return 1
  while read -r _ path _ _ _ _ value; do
    printf '%s' "$value" | sudo -n tee "$SYS${path#/sys}" >/dev/null 2>&1 || return 1
  done < <(grep '^w ' <<<"$zswap_entry")
}
if [ "$SANDBOX" = 1 ] || [ ! -e "$ZSWAP/enabled" ] || [ -z "$swaps" ] ||
   grep -q '^/dev/zram' <<<"$swaps"; then
  :
else
  # compressor and pool before enabled, so the pool is made once with the right ones
  zswap_entry="# Written by agentkit's install.sh: swapped pages compressed in RAM first"$'\n'
  zswap_live=1   # every value already in force, so a repeat install writes nothing
  for kv in compressor=zstd zpool=zsmalloc shrinker_enabled=Y enabled=Y; do
    [ -e "$ZSWAP/${kv%%=*}" ] || continue
    zswap_entry+="w /sys/module/zswap/parameters/${kv%%=*} - - - - ${kv#*=}"$'\n'
    [ "$(cat -- "$ZSWAP/${kv%%=*}")" = "${kv#*=}" ] || zswap_live=0
  done
  if [ "$zswap_live" = 1 ] && [ "$(cat -- "$ZSWAP_TMPFILES" 2>/dev/null)"$'\n' = "$zswap_entry" ]; then
    :
  elif ! have sudo || ! sudo -n true 2>/dev/null; then
    note "zswap: no passwordless sudo, so swap is not compressed in RAM; run \`sudo -v\` and re-run $INSTALL_RERUN"
  elif zswap_on; then
    echo "zswap: swapped pages are compressed in RAM with zstd first, now and on every boot"
  else
    note "zswap: could not be turned on; see $ZSWAP_TMPFILES"
  fi
fi

# --- (g2b) the ceiling over the slice: the user unit's own ---------------
# Above agentkit.slice sits user@<uid>.service, and its ceiling holds every process the
# user runs, so ssh and the owner's own shells keep room under load.  Where this install
# may use sudo without a password, every install rewrites that ceiling from this
# machine's own numbers before (g3), so the slice derives from the new value: memory as
# a share above the slice's 70% (no MemoryHigh, as for the slice), tasks as a share of the
# kernel's thread limit, the CPU weight below the default, always OOMPolicy=continue.  Only
# agentkit-limits.conf is ever written: a file that is missing or opens with agentkit's own
# first line is agentkit's; any other file is left alone.  Without passwordless sudo nothing
# is written and one line says what to run instead; sudo is never asked for a password.
# There are no pins for this ceiling: the slice's slice_* pins stay what they are.
user_manager() {   # is there a user systemd manager here, to hold a slice and its limits?
  have systemctl || return 1
  # An install run from cron, over ssh without a login shell or from a sudo -u has no session
  # environment, and `systemctl --user` then has no idea where to look: the runtime directory
  # is the uid's own and the bus is the socket inside it.  Exported, because the reload below
  # needs the same answer.
  export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
  export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"
  case "$(systemctl --user is-system-running 2>/dev/null)" in
    initializing|starting|running|degraded|maintenance|stopping) return 0 ;;
  esac
  return 1
}
UNIT_LIMITS="${AK_SYSTEMD_SYSTEM:-/etc/systemd/system}/user@$(id -u).service.d/agentkit-limits.conf"
if [ "$ROLE" != server ]; then
  :   # a client starts no agent here; the ceiling belongs where the seats are
elif [ "$SANDBOX" = 1 ]; then
  echo "user-unit: sandbox HOME, so the user@$(id -u).service ceiling is not written"
elif ! user_manager; then
  echo "user-unit: no user systemd manager here; no unit ceiling to write"
else
  unit_first=""
  if [ -e "$UNIT_LIMITS" ]; then unit_first=$(head -n 1 -- "$UNIT_LIMITS" 2>/dev/null || true); fi
  case "$unit_first" in
    "# Written by agentkit's install.sh"*) unit_ours=1 ;;
    *) unit_ours=0 ;;
  esac
  if [ -e "$UNIT_LIMITS" ] && [ "$unit_ours" = 0 ]; then
    echo "user-unit: $UNIT_LIMITS is yours, not agentkit's; left byte-identical"
  elif ! have sudo || ! sudo -n true 2>/dev/null; then
    printf '%s\n' "user-unit: no passwordless sudo, so $UNIT_LIMITS is not written; run \`sudo -v\` and re-run $INSTALL_RERUN to add it"
  else
  # Memory is a share above the slice's 70%, and tasks are a share of the kernel's
  # thread limit, so systemd follows this machine with no rewrite: 8% so the ceiling does not
  # bind before seats and runs both have what they have needed (at 4% a slice of 3825 held
  # seats that reached 1844 and runs that reached 3672), growing on a larger host, where a
  # per-core count would silently shrink the slice on a small one.  CPU weight yields to other
  # work under contention while letting ak use every idle core.
  unit_tasks=8% unit_memory=90% unit_cpu=40
  if sudo -n mkdir -p -- "${UNIT_LIMITS%/*}" 2>/dev/null &&
     sudo -n tee "$UNIT_LIMITS" >/dev/null 2>/dev/null <<EOF
# Written by agentkit's install.sh: the ceiling over the slice, for user@$(id -u).service.
# Rewritten on every install from this machine's own numbers; a larger machine raises it
# by itself.  The slice's slice_* pins hold slice values still; this ceiling always follows.
[Service]
TasksMax=$unit_tasks
MemoryMax=$unit_memory
CPUWeight=$unit_cpu
OOMPolicy=continue
EOF
  then
    sudo -n systemctl daemon-reload 2>/dev/null ||
      note "run \`sudo systemctl daemon-reload\` to pick up $UNIT_LIMITS"
    # A reload changes what systemd says of this running unit, not what the kernel holds it to
    # (2 Nov 2026: 8% read 10201 while the kernel kept 5100, under a slice of 7650, and runs capped
    # near it), so the manager already running is told too, until the next boot reads the file.
    unit_now="TasksMax=$unit_tasks MemoryMax=$unit_memory CPUWeight=$unit_cpu"
    sudo -n systemctl set-property --runtime "user@$(id -u).service" $unit_now 2>/dev/null ||
      note "run \`sudo systemctl set-property --runtime user@$(id -u).service $unit_now\` to apply the ceiling"
    echo "user-unit: $UNIT_LIMITS caps user@$(id -u).service at $unit_tasks tasks and $unit_memory of memory; CPU yields to other work"
  else
    note "user-unit: $UNIT_LIMITS could not be written; run \`sudo -v\` and re-run $INSTALL_RERUN"
  fi
  fi
fi

# --- (g2c) the clock is NTP's alone -----------------------------------------
# Lima's guest agent sets the clock to the time the Mac sent whenever the two differ by 100 ms, and
# under load that time is old on arrival: one machine's clock stepped back 344 times in 17 hours
# (10 Nov 2026), failing tests that order events by time.  Lima has no setting for it, so a drop-in
# takes CAP_SYS_TIME from the agent and NTP keeps the clock alone; the Mac never sleeps (awake), so
# the agent's catch-up after a sleep is not missed.  Every install rewrites the drop-in and reloads,
# as (g2b) does, and restarts the agent while the running process still holds CAP_SYS_TIME (bit 25
# of its bounding set), so the next install finishes whatever cut this one short and an agent
# already restricted is never interrupted; a bounding set that cannot be read is a failed step, not
# a restricted agent.  Under this umask sudo writes the file root-only, so nothing reads it back.
# Lima's `lima-guestagent install-systemd` writes the agent's unit to /etc/systemd/system alone.
LIMA_UNIT="${AK_SYSTEMD_SYSTEM:-/etc/systemd/system}/lima-guestagent.service"
LIMA_CLOCK="$LIMA_UNIT.d/agentkit-clock.conf"
lima_holds_clock() {   # 1 while the running agent holds CAP_SYS_TIME, 0 once not; fails if unread
  local pid caps
  pid=$(systemctl show -p MainPID --value lima-guestagent) &&
    caps=$(sed -n 's/^CapBnd:[[:space:]]*//p' "${AK_PROC:-/proc}/$pid/status") && [ -n "$caps" ] &&
    echo $(( 0x$caps >> 25 & 1 ))
}
if [ "$ROLE" != server ] || [ "$SANDBOX" = 1 ] || [ ! -e "$LIMA_UNIT" ]; then
  :
elif { sudo -n true && sudo -n mkdir -p -- "${LIMA_CLOCK%/*}" &&
       printf '%s\n' "# Written by agentkit's install.sh, again on every install: the clock is NTP's alone" \
         '[Service]' 'ProtectClock=yes' | sudo -n tee "$LIMA_CLOCK" >/dev/null &&
       sudo -n systemctl daemon-reload &&
       holds=$(lima_holds_clock) && { [ "$holds" = 0 ] || sudo -n systemctl try-restart lima-guestagent; }
     } 2>/dev/null; then
  echo "clock: NTP keeps the clock alone; Lima's guest agent may not set it"
else
  note "clock: Lima's guest agent may still set the clock; run \`sudo -v\` and re-run $INSTALL_RERUN"
fi

# --- (g2d) a damaged disk is repaired as the machine starts ------------------
# Debian's start repairs only what loses nothing, and opens a shell on the console for the rest.
# Nobody sits at the console of a Mac's Linux machine: after the full Mac had refused one a write,
# it stood there for six hours with its network down (28 Dec 2026).  With `fsck.repair=yes` the
# start repairs the rest too, keeps in lost+found what lost its folder, and goes on.  The start line
# update-grub made is what counts, so the next install finishes one that failed or was cut short.
GRUB_REPAIR="${AK_GRUB_D:-/etc/default/grub.d}/agentkit-repair.cfg"
if [ "$ROLE" != server ] || [ "$SANDBOX" = 1 ] || [ ! -e "$LIMA_UNIT" ] ||
   grep -qs 'fsck\.repair=yes' "${AK_GRUB_CFG:-/boot/grub/grub.cfg}"; then
  :
elif { printf '%s\n' "# Written by agentkit's install.sh: a damaged disk is repaired at start" \
         'GRUB_CMDLINE_LINUX="$GRUB_CMDLINE_LINUX fsck.repair=yes"' |
         sudo -n tee "$GRUB_REPAIR" >/dev/null && sudo -n chmod 644 "$GRUB_REPAIR" &&
       sudo -n update-grub; } >/dev/null 2>&1; then
  echo "disk: this machine repairs a damaged disk as it starts"
else
  note "disk: this machine waits at its console if it starts with a damaged disk; run \`sudo -v\` and re-run $INSTALL_RERUN"
fi

# --- (g3) the ceiling for everything the toolkit starts ---------------------
# `ak orch` starts its tmux servers inside `agentkit.slice`, and tmux leaves every pane in a
# scope under that slice, so one ceiling there holds every agent process on the machine --
# while the shells and editors the owner starts by hand stay outside it and keep the box
# usable when the herd is at its heaviest.  The ceiling is a drop-in in the user's own unit
# directory: no root, and nothing outside $HOME.  Every install rewrites the file when it
# is agentkit's own -- its first line says so -- deriving tasks from this machine
# and writing memory as shares, with CPU weight yielding to work outside ak.  To hold a
# value still, pin it in ~/.agentkit/config.toml: slice_tasks_max, slice_memory_high,
# slice_memory_max, slice_cpu_quota.  A file whose first line is not agentkit's is the
# owner's own answer and is left byte-identical.
user_manager() {   # is there a user systemd manager here, to hold a slice and its limits?
  have systemctl || return 1
  # An install run from cron, over ssh without a login shell or from a sudo -u has no session
  # environment, and `systemctl --user` then has no idea where to look: the runtime directory
  # is the uid's own and the bus is the socket inside it.  Exported, because the reload below
  # needs the same answer.
  export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
  export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"
  case "$(systemctl --user is-system-running 2>/dev/null)" in
    initializing|starting|running|degraded|maintenance|stopping) return 0 ;;
  esac
  return 1
}
LIMITS="$HOME/.config/systemd/user/agentkit.slice.d/limits.conf"
slice_pin() { # slice_pin <key>: that pin from ~/.agentkit/config.toml, verbatim, or nothing
  local file="$HOME/.agentkit/config.toml" line value
  [ -f "$file" ] || return 1
  line=$(grep -E "^[[:space:]]*$1[[:space:]]*=" -- "$file" | tail -n 1) || return 1
  [ -n "$line" ] || return 1
  value=$(printf '%s' "${line#*=}" | sed -e 's/[[:space:]]*#.*$//' -e 's/^[[:space:]]*//' \
    -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/")
  [ -n "$value" ] || return 1
  printf '%s' "$value"
}
if [ "$ROLE" != server ]; then
  :   # a client starts no agent here; the ceiling belongs where the seats are
elif [ "$SANDBOX" = 1 ]; then
  echo "slice: sandbox HOME, so the agentkit.slice ceiling is not written"
elif ! user_manager; then
  echo "slice: no user systemd manager here; seats start plainly, as they always did"
else
  WEIGHTS_CHANGED=0
  first=""
  if [ -e "$LIMITS" ]; then first=$(head -n 1 -- "$LIMITS" 2>/dev/null || true); fi
  case "$first" in
    "# Written by agentkit's install.sh"*) ours=1 ;;
    *) ours=0 ;;
  esac
  if [ -e "$LIMITS" ] && [ "$ours" = 0 ]; then
    echo "slice: $LIMITS is yours, not agentkit's; left byte-identical (to pin ours: slice_tasks_max, slice_memory_high, slice_memory_max, slice_cpu_quota in ~/.agentkit/config.toml)"
  else
  # Three quarters of the user unit's own task ceiling, so the toolkit can never take the last
  # thread the owner's login needs; a user unit with no ceiling offers no share to take, and a
  # plain number stands in for it.  Memory is shares of what this machine has, so systemd
  # follows it with no rewrite; CPU weight yields to other work without keeping a core idle.
  # No MemoryHigh unless pinned: above it the kernel throttles every process in the slice and
  # never kills one, and with swap full that froze every seat, tmux and harness at once
  # (20 Oct 2026); at MemoryMax it ends the largest process instead.
  user_tasks=$(systemctl show "user@$(id -u).service" -p TasksMax --value 2>/dev/null || true)
  case "$user_tasks" in ''|*[!0-9]*) slice_tasks=3072 ;; *) slice_tasks=$((user_tasks * 3 / 4)) ;; esac
  mem_high="" mem_max=70%
  if pin=$(slice_pin slice_tasks_max); then slice_tasks=$pin; fi
  if pin=$(slice_pin slice_memory_high); then mem_high=$pin; fi
  if pin=$(slice_pin slice_memory_max); then mem_max=$pin; fi
  mkdir -p -- "${LIMITS%/*}"
  cat >"$LIMITS" <<EOF
# Written by agentkit's install.sh: the ceiling for every process the toolkit starts.
# Rewritten on every install from this machine's own numbers; a larger machine raises it
# by itself.  To hold a value still, pin it in ~/.agentkit/config.toml: slice_tasks_max,
# slice_memory_high, slice_memory_max, slice_cpu_quota.
[Slice]
TasksMax=$slice_tasks
MemoryMax=$mem_max
CPUWeight=40
EOF
  if [ -n "$mem_high" ]; then printf 'MemoryHigh=%s\n' "$mem_high" >>"$LIMITS"; fi
  if pin=$(slice_pin slice_cpu_quota); then printf 'CPUQuota=%s\n' "$pin" >>"$LIMITS"; fi
  echo "slice: $LIMITS caps agentkit at $slice_tasks tasks and $mem_max of memory; CPU yields to other work"
  fi
  # Ours or the owner's, the slice's ceiling is the one systemd has loaded, and the runs' cap
  # below is taken from it.
  systemctl --user daemon-reload 2>/dev/null ||
    note "run \`systemctl --user daemon-reload\` to pick up $LIMITS"
  # Finished work and runs get the CPU and I/O before seats testing their own work.
  # Seats keep one share of the machine's memory and of the slice's tasks: under memory
  # pressure the runs give memory back first, and a burst of runs never takes the last fork a
  # seat needs (30 Oct 2026: runs filled the slice and seats' harnesses died mid-turn; a run
  # refused a fork is retried, a seat's turn is not).  TasksMax=N% is a share of the whole
  # system, not of the slice, so the runs' cap is a number taken from the ceiling systemd now
  # holds for the slice, whoever set it; a slice with none gives runs none; each tick lowers it
  # further while seats hold more (`run.give_way`).  Our own file is rewritten when it differs;
  # one whose first line is not ours is left alone.
  seats_share=30
  slice_ceiling=$(systemctl --user show agentkit.slice -p TasksMax --value 2>/dev/null || true)
  case "$slice_ceiling" in
    ''|*[!0-9]*) runs_tasks=infinity ;;
    *) runs_tasks=$((slice_ceiling * (100 - seats_share) / 100)) ;;
  esac
  for child in agentkit-seats.slice agentkit-runs.slice; do
    weight=10 cpu=10 own="MemoryLow=$seats_share%"
    [ "$child" = agentkit-runs.slice ] && weight=40 cpu=60 own="TasksMax=$runs_tasks"
    dropin="$HOME/.config/systemd/user/$child.d/weights.conf"
    want="# Written by agentkit's install.sh: seats yield CPU and I/O to runs and keep their share.
[Slice]
CPUWeight=$cpu
IOWeight=$weight
$own"
    if [ -e "$dropin" ]; then
      case "$(head -n 1 -- "$dropin" 2>/dev/null || true)" in
        "# Written by agentkit's install.sh"*) ;;
        *) continue ;;
      esac
    fi
    if [ "$(cat -- "$dropin" 2>/dev/null)" != "$want" ]; then
      mkdir -p -- "${dropin%/*}"
      printf '%s\n' "$want" >"$dropin"
      WEIGHTS_CHANGED=1
    fi
    # Updating the file alone must not leave already open seats with the old share.
    systemctl --user set-property --runtime "$child" "CPUWeight=$cpu" "IOWeight=$weight" "$own" 2>/dev/null ||
      note "run \`systemctl --user set-property --runtime $child CPUWeight=$cpu IOWeight=$weight $own\` to apply the shares"
  done
  # Each seat and each tmux pane holds a run's cap, so a runaway dies alone, long before the
  # slice fills: agentkit-seat-*.scope is a seat's harness with all it starts (and a server
  # started from a seat), agentkit-seat-*.service a server the tick started, tmux-spawn-*.scope
  # any other pane, a watcher's among them.  Swap is a quarter of the cap, as a run's is
  # (`host.swap_allowance_mb`): idle harnesses park a few hundred MB there, and a runaway hiding
  # in swap is what froze the host.
  # OOMPolicy=continue ends only the process that grew, never its seat or the server; the
  # reload hands it to units already running, whose memory caps follow at their next start.
  # Named outright: the ceiling is `agentkit.slice`'s, which this script writes under any HOME.
  read -r cap swap <<EOF || :
$(cd -- "$REPO" && env AGENTKIT_TMUX_SOCKET=agentkit XDG_CONFIG_HOME="$HOME/.config" python3 -c \
    'from agentkit import host, run; c = run.memory_cap_mb(); print(c, host.swap_allowance_mb(c))' \
    2>/dev/null)
EOF
  case "${cap:-x}${swap:-x}" in
    *[!0-9]*) note "jobs: no memory cap could be derived, so seats and panes start uncapped" ;;
    *)
      for unit in agentkit-seat-.scope agentkit-seat-.service tmux-spawn-.scope; do
        section=Scope
        [ "${unit##*.}" = service ] && section=Service
        dropin="$HOME/.config/systemd/user/$unit.d/agentkit-limits.conf"
        want="# Written by agentkit's install.sh: one job's memory, so a runaway ends alone.
[$section]
MemoryMax=${cap}M
MemorySwapMax=${swap}M
OOMPolicy=continue"
        if [ -e "$dropin" ]; then
          case "$(head -n 1 -- "$dropin" 2>/dev/null || true)" in
            "# Written by agentkit's install.sh"*) ;;
            *) continue ;;
          esac
        fi
        if [ "$(cat -- "$dropin" 2>/dev/null)" != "$want" ]; then
          mkdir -p -- "${dropin%/*}"
          printf '%s\n' "$want" >"$dropin"
          WEIGHTS_CHANGED=1
        fi
      done
      echo "jobs: each seat and tmux pane is capped at ${cap}M of memory and ${swap}M of swap"
      ;;
  esac
  if [ "$WEIGHTS_CHANGED" = 1 ]; then
    systemctl --user daemon-reload 2>/dev/null ||
      note "run \`systemctl --user daemon-reload\` to pick up the session, run and job limits"
  fi
fi

# --- (h) a new phone key, appended with the forced command -------------------
# The rest of the phone-key handling below points the existing `phone-termius` line at
# `ak attach`; this adds the line when the key is given and not there yet.
if [ -n "$PHONE_KEY" ]; then
  if [ -f "$PHONE_KEY" ]; then key=$(head -n 1 -- "$PHONE_KEY"); else key=$PHONE_KEY; fi
  set -- $key
  case "${1:-} ${2:-}" in
    ssh-*\ [A-Za-z0-9+/]*|ecdsa-*\ [A-Za-z0-9+/]*|sk-*\ [A-Za-z0-9+/]*) ;;
    *) echo "install.sh: --phone-key does not look like an OpenSSH public key: ${key:0:40}" >&2; exit 2 ;;
  esac
  mkdir -p -- "$HOME/.ssh"; chmod 700 "$HOME/.ssh"
  AUTHKEYS="$HOME/.ssh/authorized_keys"
  [ -e "$AUTHKEYS" ] || : >"$AUTHKEYS"
  if grep -qF -- " $2" "$AUTHKEYS"; then
    echo "ssh: the phone key is already in $AUTHKEYS"
  else
    printf 'command="ak attach",no-agent-forwarding,no-port-forwarding %s %s phone-termius\n' "$1" "$2" >>"$AUTHKEYS"
    echo "ssh: appended the phone key to $AUTHKEYS with the \`ak attach\` forced command"
  fi
  chmod 600 "$AUTHKEYS"
fi

# --- (e) the phone key lands in `ak attach` --------------------------------
# One line in ~/.ssh/authorized_keys is the phone's, tagged `phone-termius`, and its forced
# command is the whole session that key can ever have.  It is pointed at `ak attach`: one seat
# and you are in it, several and you pick.  Only that line is touched -- every other key keeps
# its own options -- and only if it is there at all.
AUTHKEYS="$HOME/.ssh/authorized_keys"
if [ -n "$PY3" ] && [ -f "$AUTHKEYS" ]; then
  if ! "$PY3" - "$AUTHKEYS" "$ystamp" <<'PYKEYS'
import os, pathlib, shutil, sys

path, stamp, forced = pathlib.Path(sys.argv[1]), sys.argv[2], "ak attach"
try:
    lines = path.read_text().splitlines(keepends=True)
except OSError as exc:
    sys.exit(f"cannot read {path}: {exc}")


def rewritten(line):
    """The same key line with its forced command replaced, or None if it cannot be read.

    sshd allows an escaped quote inside `command="..."`, so the closing quote is the first one
    that is not escaped.  A line whose quote never closes is malformed and is left exactly as
    it is: an authorized_keys file this script guessed at is a locked door.
    """
    start = line.find('command="')
    if start < 0:
        # options are joined by commas, and whitespace ends them before the key type, so
        # leading indentation would end ours before the line's own
        line = line.lstrip()
        bare = line.startswith(("ssh-", "ecdsa-", "sk-"))
        return f'command="{forced}"' + (" " if bare else ",") + line
    i, end = start + len('command="'), None
    while i < len(line):
        if line[i] == "\\":
            i += 2
            continue
        if line[i] == '"':
            end = i
            break
        i += 1
    if end is None:
        return None
    return line[:start] + f'command="{forced}"' + line[end + 1:]


out, found, changed = [], False, False
for line in lines:
    if "phone-termius" not in line or line.lstrip().startswith("#"):
        out.append(line)
        continue
    found = True
    new = rewritten(line)
    if new is None:
        print(f"note: the phone-termius line in {path} has an unterminated command=; left alone")
        out.append(line)
        continue
    changed = changed or new != line
    out.append(new)
if not found:
    print(f"ssh: no phone-termius key in {path}; nothing to point at `{forced}`")
    raise SystemExit(0)
if not changed:
    print(f"ssh: the phone-termius key already runs `{forced}`")
    raise SystemExit(0)
backup = path.with_name(f"{path.name}.bak-{stamp}")
shutil.copy2(path, backup)
tmp = path.with_name(f"{path.name}.ak-tmp")
tmp.write_text("".join(out))
os.chmod(tmp, 0o600)          # sshd refuses an authorized_keys anyone else can write
os.replace(tmp, path)
print(f"ssh: the phone-termius key now runs `{forced}` ({path} backed up to {backup.name})")
PYKEYS
  then
    echo "note: $AUTHKEYS left unchanged; point the phone key at 'ak attach' yourself" >&2
  fi
fi

# Mac files travel out through ssh to the recorded server; the Mac never needs Remote Login.
if [ "$OS" = Darwin ]; then
  python3 - "$REPO" "$SANDBOX" <<'PYMACBRIDGE'
import sys
sys.path.insert(0, sys.argv[1])
from agentkit.macbridge import install_launch_agent
install_launch_agent(load=sys.argv[2] == "0")
PYMACBRIDGE
fi

# --- a journal smaller than mke2fs makes for its filesystem now ---------------
# An ext4 filesystem keeps the journal it was made with, and a cloud image is made a few GiB
# large and grown at first boot: on 10 Nov 2026 a host of 350 GiB ran on the 64 MiB journal of a
# 3 GiB disk, which stood full under ak's runs while every writer on the host waited.  Only an
# offline filesystem takes a larger one, so each server install says so, and how, while it
# holds, and changes nothing.  The filesystem is the one the kernel numbers for ak's home: a
# mount's device name came escaped, cut or twice.  The commands name it by its UUID, which
# e2fsck and tune2fs take for a device and which names it from a rescue system too, where
# device names differ.  They name no amount of room: free space read now is out of date when
# they run, and a fast-commit area takes more than mke2fs's table.  Against what mke2fs gives
# its block count today, a journal mke2fs made at this size has exactly that, one with fast
# commits more, one made for a smaller disk less; a ratio to the filesystem's size cannot say
# when a journal was made.
DEV_BLOCK="${AK_DEV_BLOCK:-/dev/block}"
# a field of the header: everything after its first colon and the blanks behind it, where one
# line holds it; none where more do, as a line like it in a mount path makes, empty ones too
fs_field() { sed -n "/^$1:/{s/^$1:[[:blank:]]*//;H;}; \${x;s/^\n//;/\n/!p;}" <<<"$fs_header"; }
whole() { case $1 in ''|0?*|*[!0-9]*) return 1 ;; esac; }   # as %u prints one, never octal
fs_size() {   # $1 blocks of $2 bytes: whole GiB where they make whole GiB, else whole MiB
  local bytes=$(($1 * $2))
  if ((bytes % (1 << 30))); then echo "$((bytes >> 20)) MiB"; else echo "$((bytes >> 30)) GiB"; fi
}
if [ "$ROLE" != server ] || [ "$SANDBOX" = 1 ]; then
  :   # a client and a sandbox touch no host
elif ! sudo -n true 2>/dev/null; then
  # a fresh server, which most needs the note, has none yet, so it hears what was not read;
  # only the ext family has the journal read here, and the kernel names all three ext2/ext3
  [ "$(stat -L -f -c %T -- "$AK" 2>/dev/null)" != ext2/ext3 ] ||
    note "journal: no passwordless sudo, so the journal size of the filesystem holding $AK is not read; run \`sudo -v\` and re-run $INSTALL_RERUN"
elif fs_dev=$(stat -L -c %d -- "$AK" 2>/dev/null) && whole "$fs_dev" &&
   # the device's major and minor, as glibc's major() and minor() split its number
   fs_major=$((fs_dev >> 8 & 0xfff | fs_dev >> 32 & 0xfffff000)) &&
   fs_minor=$((fs_dev & 0xff | fs_dev >> 12 & 0xffffff00)) &&
   # believed only where it exits 0: whatever is not ext2, 3 or 4 fails
   fs_header=$(sudo -n LC_ALL=C dumpe2fs -h "$DEV_BLOCK/$fs_major:$fs_minor" 2>/dev/null) &&
   # dumpe2fs prints it before Block count, so it is read before the header is cut there
   fs_uuid=$(fs_field "Filesystem UUID") &&
   # a volume name, mount path or mount options may hold a newline, and so a line like any
   # field's; dumpe2fs prints each before Block count, so the lines from its last one on are read
   fs_header=$(sed -n '/^Block count:/h; /^Block count:/!H; ${x; /^Block count:/p;}' <<<"$fs_header") &&
   grep -q '^Journal inode:' <<<"$fs_header" &&
   num_blocks=$(fs_field "Block count") && whole "$num_blocks" &&
   fs_block=$(fs_field "Block size") && whole "$fs_block" &&
   fs_journal=$(fs_field "Total journal blocks") && whole "$fs_journal"; then
  # ext2fs_default_journal_size, lib/ext2fs/mkjournal.c of e2fsprogs v1.47.4: the journal blocks
  # mke2fs gives a filesystem of num_blocks blocks, of any size; -1 is none
  fs_default=$((num_blocks < 2048 ? -1 : num_blocks < 32768 ? 1024 :
                num_blocks < 256*1024 ? 4096 : num_blocks < 512*1024 ? 8192 :
                num_blocks < 4096*1024 ? 16384 : num_blocks < 8192*1024 ? 32768 :
                num_blocks < 16384*1024 ? 65536 : num_blocks < 32768*1024 ? 131072 : 262144))
  fs_how=""
  # dumpe2fs prints a UUID as 36 hex digits and dashes, and "<none>" where the filesystem has none
  [[ $fs_uuid =~ ^[[:xdigit:]-]{36}$ ]] &&
    fs_how=": with it unmounted and room on it for that journal, run \`e2fsck -f UUID=$fs_uuid\`, then \`tune2fs -O ^has_journal UUID=$fs_uuid\`, then \`tune2fs -j UUID=$fs_uuid\`, which sizes the new journal for the filesystem by itself"
  [ "$fs_journal" -ge "$fs_default" ] ||
    note "journal: the filesystem holding $AK is $(fs_size "$num_blocks" "$fs_block") and its journal $(fs_size "$fs_journal" "$fs_block"), smaller than the $(fs_size "$fs_default" "$fs_block") mke2fs makes for that size; a full journal stalls every writer on the host, and only an offline filesystem takes a larger one$fs_how"
fi

# --- the kernel writes changed data out sooner --------------------------------
# The kernel keeps changed file data in memory for 30 seconds, looked at every 5, before it
# writes it to its place, and a filesystem's journal frees room only once what it holds is
# there.  Runs and test suites create and delete files fast enough to put 13 to 17 MB a second
# through the journal: measured on 12 Nov 2026 on a host with a 1 GiB journal, at 30 seconds,
# and at 300, it stood full and 30 to 75 threads at a time waited for room in it; at 10, looked
# at every 2, it did not.  The ceilings do not keep every journal from filling: one smaller, or
# under a higher load, still fills.
PROC_SYS_VM="${AK_PROC_SYS_VM:-/proc/sys/vm}"
stays=""
for dirty in "dirty_expire_centisecs 1000 changed data is old enough to write out at ten seconds" \
             "dirty_writeback_centisecs 200 the kernel looks for old changed data every two seconds"; do
  read -r key ceiling why <<<"$dirty"
  # a client and a sandbox touch no host, one with no value to read (a Mac) has none to set, and
  # one that reads no number above the ceiling, an empty one included, is left as it is.  So a
  # server someone lowered by hand for this boot only gets no entry, and after a restart runs
  # at the values it boots with, the kernel's or its own.  A later install lowers for good only
  # a value it reads above its ceiling, and only if the write succeeds.  The owner left it so
  # on 21 Nov 2026: an entry written here for a later boot misjudged or removed owners' own
  # entries (two designs), and an install owed after each restart could publish an untested
  # version of ak.
  if [ "$ROLE" != server ] || [ "$SANDBOX" = 1 ] ||
     ! dirty_now=$(cat -- "$PROC_SYS_VM/$key" 2>/dev/null) ||
     ! [ "$dirty_now" -gt $ceiling ] 2>/dev/null; then
    :
  elif ! have sudo || ! sudo -n true 2>/dev/null; then
    stays+=", vm.$key stays $dirty_now"
  elif sysctl_set "$PROC_SYS_VM/$key" vm.$key $ceiling $key "$why"; then
    echo "changed data: vm.$key lowered from $dirty_now to $ceiling: $why"
  else
    note "changed data: vm.$key could not be lowered from $dirty_now to $ceiling; see $SYSCTL_D"
  fi
done
[ -z "$stays" ] ||
  note "changed data: no passwordless sudo, so ${stays#, }; run \`sudo -v\` and re-run $INSTALL_RERUN"

# --- every session has room for its inotify instances ------------------------
# Each harness process holds an inotify instance or two, and the kernel allows one user 128
# whatever the host's size: 30 seats and 33 runs once held 99, and past the limit a harness's
# file watching fails, as a test opening its own did at landing.  An instance costs kernel
# memory only while it is open, so a floor of 8192 costs a host nothing, and a host that allows
# more keeps its own.
INOTIFY_INSTANCES="${AK_INOTIFY_INSTANCES:-/proc/sys/fs/inotify/max_user_instances}"
inotify_floor=8192
if [ "$SANDBOX" = 1 ] || ! inotify_now=$(cat -- "$INOTIFY_INSTANCES" 2>/dev/null) ||
   [ "$inotify_now" -ge $inotify_floor ]; then
  :   # a sandbox touches no host, and one with no limit to read (a Mac) has none to set
elif ! have sudo || ! sudo -n true 2>/dev/null; then
  note "inotify: no passwordless sudo, so fs.inotify.max_user_instances stays $inotify_now; run \`sudo -v\` and re-run $INSTALL_RERUN"
elif sysctl_set "$INOTIFY_INSTANCES" fs.inotify.max_user_instances $inotify_floor inotify \
       "every session has room for its inotify instances"; then
  echo "inotify: room for $inotify_floor instances per user, now and on every boot"
else
  note "inotify: fs.inotify.max_user_instances could not be set; see $SYSCTL_D"
fi

# --- (i) what this run could not do, in one place at the end -----------------
# A run with no terminal cannot finish a device-code login or ask for a secret, and a newcomer
# who is told "installed" and nothing else has no way to know that.  So every install's summary
# lists what is still missing and the one command that fixes each.
pending=""
add_pending() { pending="$pending  $1"$'\n'; }
[ -z "${CLIENT_PRUNE_PENDING:-}" ] || add_pending "$CLIENT_PRUNE_PENDING"
[ -z "${CRON_RETRY:-}" ] || add_pending "cron -- start it with \`$CRON_RETRY\`, have it start with this machine, then run: $INSTALL_RERUN"
if [ "$ROLE" = server ] && [ "$SANDBOX" = 0 ]; then
  # One model program is enough (step 3), so the ones not chosen are not named: only a
  # machine with none at all is told, once, how to get one.
  found=""
  for h in claude codex muse grokbuild opencode antigravity; do
    # the harness is grokbuild; the binary it installs is grok, and antigravity's is agy
    bin=$h; [ "$h" = grokbuild ] && bin=grok; [ "$h" = antigravity ] && bin=agy
    program "$bin" || continue
    found=1
    if ! "$REPO/adapters/$h.sh" login </dev/null >/dev/null 2>&1; then
      # </dev/null on purpose: the adapter only reports when there is no terminal to log in from
      case $h in claude|antigravity) how="(open the URL, paste the code)";; opencode) how="(sign in or paste the provider key)";; *) how="(device code)";; esac
      add_pending "$bin login -- run \`$(shell_quote "$REPO/adapters/$h.sh" login)\` in a terminal $how"
    fi
  done
  [ -n "$found" ] ||
    add_pending "no model program is installed -- re-run $INSTALL_RERUN in a terminal; it asks which to install"
  if have gh && ! gh auth status >/dev/null 2>&1; then
    add_pending "gh login -- \`$GH_LOGIN\`, so runs can push, open and merge PRs"
  fi
fi
if [ "$SANDBOX" = 0 ] && have tailscale && ! tailscale status >/dev/null 2>&1; then
  add_pending "tailscale -- \`sudo tailscale up\` (or the app), so the client can reach the server"
fi
if [ "$ROLE" = server ] && [ "$SANDBOX" = 0 ] && program claude; then
  if [ ! -s "$AK/secrets/claude_oauth_token" ]; then
    add_pending "claude worker token -- run \`claude setup-token\` in a terminal and write it to $AK/secrets/claude_oauth_token, so a worker never shares the seat's login"
  else
    # A `claude setup-token` token lives exactly one year from its file's date; once that day
    # is a fortnight away the pending list names it, so a reinstall says so without waiting
    # for the warning.
    tok_mtime=$(stat -c %Y "$AK/secrets/claude_oauth_token" 2>/dev/null || stat -f %m "$AK/secrets/claude_oauth_token" 2>/dev/null || echo "")
    case "$tok_mtime" in ''|*[!0-9]*) ;; *)
      tok_exp=$((tok_mtime + 365 * 24 * 3600)); tok_now=$(date +%s)
      tok_when=$(date -d "@$tok_exp" +%Y-%m-%d 2>/dev/null || date -r "$tok_exp" +%Y-%m-%d 2>/dev/null || echo "")
      tok_left=$(((tok_exp - tok_now) / 86400))
      if [ "$tok_now" -ge "$tok_exp" ]; then
        add_pending "claude worker token expired${tok_when:+ $tok_when} -- run \`claude setup-token\` in a terminal and replace $AK/secrets/claude_oauth_token"
      elif [ "$tok_left" -le 14 ]; then
        add_pending "claude worker token expires${tok_when:+ $tok_when} (in $tok_left days) -- run \`claude setup-token\` in a terminal and replace $AK/secrets/claude_oauth_token"
      fi ;;
    esac
  fi
fi
# Derive the closing mode here too: this section can run after a resumed partial install.
MODE=server
[ "$ROLE" != client ] || MODE="client of $ALIAS"
if [ -n "$pending" ]; then
  printf 'summary: %s; %s thing(s) this install could not do:\n%s' \
    "$MODE" "$(printf '%s' "$pending" | grep -c .)" "$pending"
else
  echo "summary: $MODE; nothing left to do; \`ak\` is the whole interface"
fi
# An install whose cron still does not run leaves no ak that can run: skip (j)'s closing lines
# and fail once everything else is done.
[ -z "${CRON_RETRY:-}" ] || exit 1

# --- (j) whether this machine stays on, said last -----------------------------
# ak works while its owner sleeps, so it needs one machine that stays on, and a laptop does not.
# A Lima guest leaves it to the Mac that started it, which prints from its own tools/machine.sh
# answer; nothing passes between the two installers.
if [ -f "$REPO/tools/machine.sh" ] && { [ "${MACHINE:-0}" = 1 ] ||
     { [ "$ROLE" = server ] && [ "$SANDBOX" = 0 ] &&
       [ ! -e "${AK_LIMA_CIDATA:-/mnt/lima-cidata}" ]; }; }; then
  probe=$(bash "$REPO/tools/machine.sh" 2>/dev/null) || probe=""
  battery=$(awk 'NF == 2 && $1 == "battery" { print $2 }' <<<"$probe")
  case "$battery" in
    0)
      printf '%s\n' \
        "This machine is ak's home. It has no battery, so ak takes it to stay on." \
        "Type ak, press n and say what you want." ;;
    1)
      printf '%s\n' \
        "This machine is a laptop. ak needs one machine that stays on: it works while you" \
        "sleep, and a laptop does not. ak runs here while this laptop is awake."
      install_line=$(readme_install_line)
      if [ -n "$install_line" ]; then
        printf '%s\n' \
          "For a machine that stays on (a rented VM, a PC, a Mac mini), paste there:" \
          "  $install_line" \
          "then here, with what you type after ssh to reach that machine in place of NAME:" \
          "  $INSTALL_SELF_CMD --client NAME"
      fi ;;
  esac
fi
# A shell open before this install never read the PATH line written to its rc files; a new one
# does, picking up both $BIN/ak and any newer python3 pick_python linked beside it.  A Lima guest
# leaves this line to the Mac that started it, as (j) does above.
if { [ "$OS" = Darwin ] || [ ! -e "${AK_LIMA_CIDATA:-/mnt/lima-cidata}" ]; } &&
   ! PATH="$START_PATH" program ak; then
  echo "This terminal was open before ak was installed and does not find it yet: open a new one."
fi
