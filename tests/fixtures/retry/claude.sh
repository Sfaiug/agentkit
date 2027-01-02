#!/bin/sh
# A harness with no model behind it, for every harness this directory names: a turn without
# retry.txt is the executor's, which writes it and hands in `done`; a turn that finds it is the
# reviewer's, which passes it with the risk answer a project with real users asks of a review.
# It sits in the checkout because a worker's box sees that, never a test's temporary directory;
# the program it hands in through is $AK_BIN.
case "$1" in
  usage) echo '{"meters":[],"error":"unknown: no meter for a fake"}' ;;
  auth) echo 'a fake needs no login' ;;
  interactive) echo 'sleep 600' ;;
  run)   # run <model> <effort> <workspace> <prompt-file> <out-dir> [<session-id>]
    mkdir -p "$6" && echo fake >"$6/session_id" && cd "$4" || exit 1
    if [ -e retry.txt ]; then
      "$AK_BIN" hand-in done none 'Only the sample text file retry.txt changed.'
    else
      echo hello >retry.txt && "$AK_BIN" hand-in done
    fi && echo 'Handed in.' >"$6/final.md" ;;
  *) exit 2 ;;
esac
