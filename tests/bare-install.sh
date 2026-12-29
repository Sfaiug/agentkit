#!/usr/bin/env bash
# Install this checkout's HEAD commit in a bare Debian container:
#   git archive HEAD | timeout -k 30 OUTER docker run --rm -i docker.io/library/debian:trixie-slim \
#     timeout -k 30 INNER sh -c "$inner"
# Inside the container, $inner adds sudo, git and ca-certificates and a user who may sudo, unpacks
# standard input to ~/agentkit as that user, makes it a git checkout of one commit, runs
# ~/agentkit/install.sh with no terminal, and then runs `ak --help` in that user's login shell.
# Exits 0 only if the install and `ak --help` both exit 0; otherwise prints the last lines of what
# failed and exits 1.
# Runs the user's git and docker as set up: what either does under an unusual setup, and a
# container docker made and never started, are theirs.
set -euo pipefail

# On 29 Dec 2026 Docker took 27m07s to start under disk pressure. Its overlay
# unmount can wait on the filesystem at either end, so allow a full wait for each.
DOCKER_SYNC=$((28 * 60))
# The first 144 packages took ten minutes with over 700 still to go. An hour
# for the install leaves room for both waits and both kills in the two-hour gate.
INNER=$((60 * 60))
GRACE=30
OUTER=$((DOCKER_SYNC + INNER + GRACE + DOCKER_SYNC))

inner='
set -eu
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq </dev/null
apt-get install -y -qq --no-install-recommends sudo git ca-certificates </dev/null
useradd -m -s /bin/bash acme </dev/null
printf "acme ALL=(ALL) NOPASSWD:ALL\n" >/etc/sudoers.d/acme
chmod 0440 /etc/sudoers.d/acme
su - acme -c "mkdir -p ~/agentkit && tar -xf - -C ~/agentkit"
su - acme -c "
  set -eu
  git -C ~/agentkit init -q -b main
  git -C ~/agentkit add -f -A
  git -C ~/agentkit -c user.name=acme -c user.email=acme@example.com commit -q -m init
  ~/agentkit/install.sh
" </dev/null
su - acme -c "ak --help" </dev/null
'

out=$({
  git archive HEAD | timeout -k "$GRACE" "$OUTER" docker run --rm -i docker.io/library/debian:trixie-slim \
    timeout -k "$GRACE" "$INNER" sh -c "$inner"
} 2>&1) || {
  printf 'bare install pipeline exited %s (install %ss max, overall %ss max)\n' "$?" "$INNER" "$OUTER" >&2
  [ -z "$out" ] || printf '%s\n' "$out" | tail -n 40 >&2 || true
  exit 1
}
