"""Independent AP-7 acceptance probe. Uses fake children only, with no Mac hooks or launchd.

Exit 0: the selected acceptance invariant holds; 1: an invariant was violated;
2: the expected baseline reproduction did not match, or a fixture control failed.
"""
import argparse
from pathlib import Path
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from lfsupervisor import ProcessSupervisor


class Child:
    """First child fails wait(); a separate bounded check may prove its exit."""
    def __init__(self, ordinary=False):
        self.ordinary = ordinary
        self.reaped = ordinary
        self.on_reap = None

    def wait(self):
        if self.ordinary:
            return 0
        if self.reaped:
            return 1
        raise OSError("injected wait error")

    def terminate(self):
        pass

    def kill(self):
        pass

    def wait_timeout(self, _ms):
        if self.on_reap is not None and threading.current_thread() is threading.main_thread():
            callback, self.on_reap = self.on_reap, None
            callback()
        return self.reaped


def rig(first, on_spawn=None, on_event=None, sleep_ms=lambda _ms: None):
    children = []
    def spawn(_argv):
        child = first if not children else Child(ordinary=True)
        children.append(child)
        if on_spawn is not None:
            on_spawn()
        return child
    return children, ProcessSupervisor(spawn, lambda: 0, sleep_ms, term_timeout_ms=5, on_event=on_event)


def cases():
    _, sup = rig(Child(ordinary=True))
    if sup.run() != 0 or sup.starts != 1:
        raise RuntimeError("clean-exit control failed")

    old = Child()
    children, sup = rig(old)
    first_rc = sup.run()
    first_count = len(children)
    repeat_rc = sup.run()
    repeat_count = len(children)

    old = Child()
    stopped_children, sup = rig(old)
    sup.run()
    before_retry = len(stopped_children)
    stop_seen = []

    def confirm_exit_then_stop():
        stop_seen.append(True)
        old.reaped = True
        sup.stop()

    old.on_reap = confirm_exit_then_stop
    stop_rc = sup.run()
    prior = Child()
    events, pauses, proof_at_spawn = [], [], []
    recovered_children, recovered = rig(
        prior, lambda: proof_at_spawn.append(prior.reaped), events.append, pauses.append
    )
    recovered.run()
    before_recovery = len(recovered_children)
    prior.reaped = True
    recovery_rc = recovered.run()

    old = Child()
    children_with_reentry, reentrant = rig(old)
    nested_status = []
    old.on_reap = lambda: nested_status.append(reentrant.run())
    reentrant.run()
    return {
        "first_count": first_count,
        "repeat_count": repeat_count,
        "before_retry": before_retry,
        "stop_count": len(stopped_children),
        "stop_seen": bool(stop_seen),
        "first_rc": first_rc,
        "repeat_rc": repeat_rc,
        "stop_rc": stop_rc,
        "resumed_after_proof": (
            before_recovery == 1 and proof_at_spawn == [False, True]
            and recovery_rc == 0 and events.count("engine_crashed") == 1
            and pauses.count(1000) == 1
        ),
        "one_owner": (
            nested_status == [70] and len(children_with_reentry) == 1
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect-known-baseline", action="store_true",
                        help="verify the exact unfixed behavior; this is reproduction, not acceptance")
    args = parser.parse_args()
    try:
        observed = cases()
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 2
    print(observed)
    if args.expect_known_baseline:
        matched = (
            (observed["first_count"], observed["repeat_count"]) == (2, 3)
            and (observed["before_retry"], observed["stop_count"]) == (2, 3)
            and not observed["stop_seen"]
        )
        print("REPRODUCED: old child was not confirmed reaped" if matched else "BASELINE MISMATCH")
        return 0 if matched else 2

    checks = {
        "first run cannot replace an unconfirmed child": observed["first_count"] == 1,
        "second run cannot replace an unconfirmed child": observed["repeat_count"] == 1,
        "stop while rechecking old child prevents replacement": (
            observed["before_retry"] == observed["stop_count"] == 1
            and observed["stop_seen"] and observed["stop_rc"] == 0
        ),
        "confirmed reap permits one normal delayed restart": observed["resumed_after_proof"],
        "a second call cannot take over an active run": observed["one_owner"],
    }
    for label, valid in checks.items():
        print("{}: {}".format("PASS" if valid else "FAIL", label))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
