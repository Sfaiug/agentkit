#!/bin/bash
# Makes a machine ready for ak and prints the address the home reaches it by, from the line
# `+ add a machine` shows on `c` (agentkit/machines.py's join_line):
#   (s=$(curl -fsSL <this file's raw URL>) && printf '%s\n' "$s" | sudo bash -s -- '<the home's public ssh key>' [tailscale])
# Linux (apt-get, dnf, pacman, zypper) in join, as root; a Mac in mac, as its user.  Run again,
# it changes nothing that is already right.  The work is a function that the last line calls in
# braces, so a download cut short anywhere runs nothing.

join() {
  set -e
  local mgr= m
  for m in apt-get dnf pacman zypper; do
    if type -P "$m" >/dev/null; then mgr=$m; break; fi
  done
  if [ -z "$mgr" ]; then
    echo "This sets up Debian, Ubuntu, Fedora, Arch and openSUSE machines only: nothing here changed." >&2
    return 2
  fi
  id ak >/dev/null 2>&1 || useradd -m -s /bin/bash ak
  local keys=~ak/.ssh/authorized_keys
  mkdir -p ~ak/.ssh
  if ! grep -qxF -- "$1" "$keys" 2>/dev/null; then
    [ -z "$(tail -c 1 "$keys" 2>/dev/null)" ] || echo >>"$keys"    # ends a last line unended
    echo "$1" >>"$keys"
  fi
  chmod go-w ~ak ~ak/.ssh "$keys"    # sshd refuses a key that others could have written
  (
    local path=~ak child inode opened
    for child in .ssh authorized_keys; do
      chown -h ak: "$path"
      [ ! -L "$path" ] || exit 0
      # Pin the physical directory before using it as a parent. stat without -L identifies
      # the link itself if the directory was replaced by a symlink before the open.
      inode=$(stat -c '%d:%i' "$path")
      exec 3< "$path/."
      opened=$(stat -c '%d:%i' /proc/self/fd/3/.)
      [ "$opened" = "$inode" ] || exit 0
      path=/proc/self/fd/3/$child
    done
    chown -h ak: "$path"
  )
  # sshd where the system came without it; docker's client has been a package of its own since
  # Debian 13, and non-apt distros request only missing packages so preinstalled Docker stays put.
  if [ "$mgr" = apt-get ]; then
    if ! type -P dockerd docker git jq sshd >/dev/null; then
      apt-get update -q
      DEBIAN_FRONTEND=noninteractive apt-get install -qy docker.io \
        $(apt-cache show docker-cli >/dev/null 2>&1 && echo docker-cli) git jq \
        $(type -P sshd >/dev/null || echo openssh-server)
    fi
  else
    local pkgs=() docker_pkg=docker ssh_pkg=openssh
    if [ "$mgr" = dnf ]; then
      docker_pkg=moby-engine
      ssh_pkg=openssh-server
    fi
    type -P dockerd docker >/dev/null || pkgs+=("$docker_pkg")
    type -P git >/dev/null || pkgs+=(git)
    type -P jq >/dev/null || pkgs+=(jq)
    type -P sshd >/dev/null || pkgs+=("$ssh_pkg")
    if [ "${#pkgs[@]}" -gt 0 ]; then
      case $mgr in
        dnf) dnf install -qy "${pkgs[@]}" ;;
        pacman) pacman -Syu --noconfirm --needed "${pkgs[@]}" ;;
        zypper) zypper --non-interactive install -y "${pkgs[@]}" ;;
      esac
    fi
  fi
  if type -P getent >/dev/null; then
    getent group docker >/dev/null 2>&1 || groupadd docker
  else
    groupadd -f docker
  fi
  usermod -aG docker ak
  # sshd keeps a suite piece's connection, and its penalties off, as 40 connections that never
  # logged in made each ssh from the home exit 255 at once (tried on 2 Nov 2026, the day 247
  # pieces went so in 3 minutes): only ak's key gets in.  A setting this sshd does not know
  # (OpenSSH 9.8 brought PerSourcePenalties) is left out: it would keep sshd from starting.
  # sshd -t refuses all without its runtime directory, which ssh.service makes only as it starts.
  mkdir -pm 755 /run/sshd
  if [ "$mgr" != apt-get ]; then
    systemctl is-active -q docker || systemctl start docker
    if ! compgen -G '/etc/ssh/ssh_host_*_key' >/dev/null && type -P ssh-keygen >/dev/null; then
      ssh-keygen -A
    fi
  fi
  local setting known=
  for setting in 'MaxStartups 500:30:1000' 'PerSourcePenalties no'; do
    ! sshd -t -o "$setting" 2>/dev/null || known+=$setting$'\n'
  done
  mkdir -p /etc/ssh/sshd_config.d
  printf %s "$known" >/etc/ssh/sshd_config.d/ak.conf
  sshd -t
  # One not running starts now: Ubuntu's socket would start it only at the first connection.
  if systemctl is-active -q ssh; then
    systemctl reload ssh
  elif [ "$mgr" = apt-get ]; then
    systemctl start ssh
  elif systemctl is-active -q sshd; then
    systemctl reload sshd
  else
    systemctl start sshd
  fi
  if [ "$2" = tailscale ] && ! tailscale status >/dev/null 2>&1; then
    type -P tailscale >/dev/null ||
      curl -fsSL https://tailscale.com/install.sh | DEBIAN_FRONTEND=noninteractive sh
    tailscale up
  fi
  local address=$HOSTNAME
  ! tailscale status >/dev/null 2>&1 || address=$(tailscale status --json | jq -r .Self.DNSName)
  echo "ak@${address%.}"
}

# mac: a Mac's own, all as its user, since a root script on a user's files goes wrong: it lets the
# home's key in and names what else ak needs rather than download or install it.  It runs neither
# git, xcrun nor xcode-select: on a Mac without the tools each opens an install window.  macOS
# bash is 3.2, and its tools are BSD's.
mac() {
  if [ "$(id -u)" = 0 ]; then
    if [ -z "$SUDO_USER" ] || [ "$SUDO_USER" = root ]; then
      echo "Run this as the Mac's user, not as root." >&2
      return 2
    fi
    # This file came on stdin, so the user's bash gets this function as text; -H, the user's home.
    sudo -H -u "$SUDO_USER" bash -c "$(declare -f mac); mac \"\$@\"" mac "$@"
    return
  fi
  set -e
  umask 077    # what it makes is the user's alone
  local keys=$HOME/.ssh/authorized_keys lacks= tailscale address=
  mkdir -p "$HOME/.ssh"
  # KEY goes into the key file unless a line there is KEY; a read that fails stops it.  wc counts
  # the last byte's newline, as a command substitution drops a NUL.
  local add='set -e -o pipefail
    found=0
    grep -qxF -- "$1" "$2" || found=$?
    case $found in 0) exit ;; 1) ;; *) exit 1 ;; esac
    ended=$(tail -c 1 "$2" | wc -l)
    [ ! -s "$2" ] || [ $ended = 1 ] || echo >>"$2"    # ends a last line unended
    echo "$1" >>"$2"'
  # Meanwhile the file, opened to read and made where missing, is locked, so runs at once add KEY
  # once: by lockf, which ak's helper locks with on a Mac, else by perl, which Macs older than
  # lockf have.
  if type -P lockf >/dev/null; then
    lockf -k "$keys" bash -c "$add" mac "$1" "$keys"
  else
    perl -MFcntl=:DEFAULT,:flock -e 'my $path = shift;
      sysopen(F, $path, O_RDONLY | O_CREAT) && flock(F, LOCK_EX) or die "$path: $!\n";
      exit(system(@ARGV) ? 1 : 0)' "$keys" bash -c "$add" mac "$1" "$keys"
  fi
  # can_run PATH PATH: either is a program to run, as -x alone holds for a folder too.
  can_run() { [ -f "$1" ] && [ -x "$1" ] || { [ -f "$2" ] && [ -x "$2" ]; }; }
  if ! can_run /opt/homebrew/bin/container /usr/local/bin/container; then
    echo "Install Apple's container from https://github.com/apple/container/releases, then run this line again." >&2
    lacks=yes
  fi
  if ! can_run /Library/Developer/CommandLineTools/usr/bin/git \
    /Applications/Xcode.app/Contents/Developer/usr/bin/git; then
    echo "Install Apple's Command Line Tools (xcode-select --install), then run this line again." >&2
    lacks=yes
  fi
  if [ -z "$(ssh-keyscan -T 5 localhost 2>/dev/null)" ]; then
    echo "Turn on Remote Login in System Settings, General, Sharing, then run this line again." >&2
    lacks=yes
  fi
  [ -z "$lacks" ] || return 2
  for tailscale in tailscale /Applications/Tailscale.app/Contents/MacOS/Tailscale; do
    [ -n "$address" ] || address=$("$tailscale" status --json 2>/dev/null |
      jq -r '.Self.DNSName // empty' 2>/dev/null) || :
  done
  [ -n "$address" ] || address=$(scutil --get LocalHostName).local    # its Bonjour name
  echo "$(id -un)@${address%.}"
}

{ if [ "$(uname -s)" = Darwin ]; then mac "$@"; else join "$@"; fi; }
