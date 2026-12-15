"""Give up a model retry's slot for the sleep and earn it back before returning."""

import time
from contextlib import contextmanager

from . import beside_review, config, gate, record


def _ours(run_dir, state):
    owner = record.process_owner()
    return (state.get("run_id") == run_dir.name and state.get("pid") == owner["pid"]
            and owner.get("process_identity")
            and state.get("process_identity") == owner["process_identity"]
            and state.get("slot_started_at") is not None and not state.get("run_depth")
            and not state.get("landing") and not state.get("delivery_wait")
            and not state.get("waiting_on") and gate.slot_order(state)[0])


@contextmanager
def released(run_dir, mark):
    if run_dir.parent != config.RUNS or beside_review.active():
        yield
        return

    release = failed = False
    try:
        with gate.slot_lock(), record.record(run_dir) as state:
            if (state.get("transient_wait") == mark and _ours(run_dir, state)
                    and gate.slot_place(state) == "holding"):
                release = True
                state.update(state="queued", slot_waiting=False, slot_wait_reason="model retry backoff")
                for key in ("queued_at", "slot_waited", "slot_wait_kind"):
                    state.pop(key, None)
    except OSError:
        # Even a failed write may have replaced the receipt. Check after the full sleep.
        failed = True
    yield
    if not release:
        return

    def check(state, status, waiting):
        if (state.get("state") != status or state.get("slot_waiting") is not waiting
                or state.get("transient_wait") != mark or not _ours(run_dir, state)):
            raise record.StopRequested(f"{run_dir.name}: no longer owns the retry")

    def queued(_counted):
        check(record.read_state(run_dir) or {}, "queued", True)

    try:
        with gate.slot_lock(), record.record(run_dir) as state:
            if failed and gate.slot_place(state) == "holding":
                check(state, "running", False)
                return
            check(state, "queued", False)
            state.update(slot_waiting=True, queued_at=time.time())
            state.pop("slot_wait_reason", None)
        gate.wait_for_slot(run_dir, between=queued)
        with gate.slot_lock(), record.record(run_dir) as state:
            check(state, "running", False)
    except (OSError, config.Error) as exc:
        # An ordinary loop error would write an ending over a possible new owner.
        raise record.StopRequested(f"{run_dir.name}: could not recover the retry slot") from exc
