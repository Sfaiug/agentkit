"""Give up a model retry's slot for the sleep and earn it back before returning."""

import time
from contextlib import contextmanager, nullcontext

from . import beside_review, config, gate, host, launch_memory, record


def backoff(receipt):
    run_dir, mark = receipt.run_dir, receipt["transient_wait"]
    if (run_dir.parent != config.RUNS or beside_review.active()
            or receipt.get("slot_started_at") is None or receipt.get("process_identity") is None):
        return nullcontext()
    boot, birth = host.boot_id(), host.proc_stat(mark["pid"])

    def check(state, status, waiting=False):
        saved = state.get("process_identity")
        if (state.get("state") != status or state.get("slot_waiting") is not waiting
                or state.get("transient_wait") != mark or state.get("run_id") != run_dir.name
                or state.get("pid") != mark["pid"] or not boot or not birth or not isinstance(saved, dict)
                or saved.get("boot") != boot or saved.get("ticks") != birth.start):
            raise record.StopRequested(f"{run_dir.name}: no longer owns the retry")

    check(receipt, "running")
    return released(receipt, check)


@contextmanager
def released(receipt, check):
    run_dir = receipt.run_dir
    release = failed = False
    try:
        with gate.slot_lock(run_dir), record.record(run_dir) as state:
            if state.get("transient_wait") == receipt.written.get("transient_wait"):
                state["transient_wait"] = receipt["transient_wait"]
            check(state, "running")
            release = (state.get("slot_started_at") is not None and not state.get("run_depth")
                       and not state.get("landing") and not state.get("delivery_wait")
                       and not state.get("waiting_on") and gate.slot_order(state)[0])
            if release:
                launch_memory.clear_launch()
                state.update(state="queued", slot_waiting=False, slot_wait_reason="model retry backoff")
                for key in ("queued_at", "slot_waited", "slot_wait_kind", *gate.SLOT_WAIT_CLOCK):
                    state.pop(key, None)
    except (record.Unreadable, FileNotFoundError) as exc:    # no receipt, or no folder to lock it in
        raise record.StopRequested(f"{run_dir.name}: lost the retry receipt") from exc
    except OSError:
        # Even a failed write may have replaced the receipt. Check after the full sleep.
        failed = True
    yield
    if not release:
        return
    try:
        with gate.slot_lock(run_dir), record.record(run_dir) as state:
            if failed and state.get("state") == "running":
                check(state, "running")
                return
            check(state, "queued")
            state.update(slot_waiting=True, queued_at=time.time())
            for key in ("slot_wait_reason", *gate.SLOT_WAIT_CLOCK):
                state.pop(key, None)
        gate.wait_for_slot(run_dir, validate=lambda state: check(state, "queued", True))
        with gate.slot_lock(run_dir), record.record(run_dir) as state:
            check(state, "running")
    except (OSError, config.Error) as exc:
        # An ordinary loop error would write an ending over a possible new owner.
        raise record.StopRequested(f"{run_dir.name}: could not recover the retry slot") from exc
