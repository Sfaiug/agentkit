"""Give up a model retry's slot for the sleep and earn it back before returning."""

import time
from contextlib import contextmanager, nullcontext

from . import beside_review, config, gate, record


def backoff(receipt):
    run_dir, mark = receipt.run_dir, receipt["transient_wait"]
    if (run_dir.parent != config.RUNS or beside_review.active()
            or receipt.get("slot_started_at") is None or receipt.get("process_identity") is None):
        return nullcontext()
    identity = record.process_owner()["process_identity"]

    def check(state, status, waiting=False):
        saved = state.get("process_identity")
        if (state.get("state") != status or state.get("slot_waiting") is not waiting
                or state.get("transient_wait") != mark or state.get("run_id") != run_dir.name
                or state.get("pid") != mark["pid"] or not identity or not isinstance(saved, dict)
                or any(saved.get(key) != identity[key] for key in ("boot", "ticks"))):
            raise record.StopRequested(f"{run_dir.name}: no longer owns the retry")

    check(receipt, "running")
    return released(run_dir, check)


@contextmanager
def released(run_dir, check):
    release = failed = False
    try:
        with gate.slot_lock(), record.record(run_dir) as state:
            check(state, "running")
            release = (state.get("slot_started_at") is not None and not state.get("run_depth")
                       and not state.get("landing") and not state.get("delivery_wait")
                       and not state.get("waiting_on") and gate.slot_order(state)[0])
            if release:
                state.update(state="queued", slot_waiting=False, slot_wait_reason="model retry backoff")
                for key in ("queued_at", "slot_waited", "slot_wait_kind"):
                    state.pop(key, None)
    except record.Unreadable as exc:
        raise record.StopRequested(f"{run_dir.name}: lost the retry receipt") from exc
    except OSError:
        # Even a failed write may have replaced the receipt. Check after the full sleep.
        failed = True
    yield
    if not release:
        return
    try:
        with gate.slot_lock(), record.record(run_dir) as state:
            if failed and state.get("state") == "running":
                check(state, "running")
                return
            check(state, "queued")
            state.update(slot_waiting=True, queued_at=time.time())
            state.pop("slot_wait_reason", None)
        gate.wait_for_slot(run_dir, validate=lambda state: check(state, "queued", True))
        with gate.slot_lock(), record.record(run_dir) as state:
            check(state, "running")
    except (OSError, config.Error) as exc:
        # An ordinary loop error would write an ending over a possible new owner.
        raise record.StopRequested(f"{run_dir.name}: could not recover the retry slot") from exc
