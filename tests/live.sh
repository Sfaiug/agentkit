#!/usr/bin/env bash
# agentkit's checks that need the outside world: real model calls on every harness, one real
# `ak run` merged on GitHub, the Discord webhook, live meters and seats, the shared browser,
# user systemd and, where docker answers, this commit installed on a bare machine.
# They are smoke.sh's live mode, so the sandbox HOME, the borrowed logins and the accounting
# are smoke.sh's own, and it runs only them (LIVE_CHECKS in tests/suite_shares.py): every
# other check ran at landing on the same commit.  The landing suite never runs them; ak runs
# this file after installing main, before following `live`, and on harness upgrades, with
# AGENTKIT_ACCEPTANCE_REQUIRED=1, so a skipped check fails it too.
# AK_LIVE_NO_MODEL_CALLS=1 leaves out every check that makes a model call (MODEL_CALLS beside
# LIVE_CHECKS), so the host's logins pay no turn for it; a check left out is no skip.
export AGENTKIT_SMOKE_LIVE=1
if [ -n "${AK_LIVE_FAILED:-}" ]; then
  export AK_LIVE_FAILED_FINAL="$AK_LIVE_FAILED"
  export AK_LIVE_FAILED="$AK_LIVE_FAILED.tmp"
  : >"$AK_LIVE_FAILED"
  : >"$AK_LIVE_FAILED.spent"
  : >"$AK_LIVE_FAILED.spent-until"
  : >"$AK_LIVE_FAILED.skipped"
fi
unset AK_SHARD AK_ONLY   # host certification always exercises the whole live suite
# Nor may an exported offline mode pass it with nothing checked. A host that only follows `live`
# (AK_LIVE_NO_MODEL_CALLS=1) keeps what its launcher set: one older than this line compares this
# commit with its own, and a fault only this one looked for would hold it there.
[ "${AK_LIVE_NO_MODEL_CALLS:-}" = 1 ] || unset AGENTKIT_SMOKE_OFFLINE
exec bash "$(dirname -- "${BASH_SOURCE[0]}")/smoke.sh"
