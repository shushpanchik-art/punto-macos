# AP-7: do not replace a child without proof it exited

Pinned reproduction base: `d3b8af1ec27ef4282c3dbf0d12f6a595097cb92a`.
This change contains an isolated diagnostic only. It does not change the
supervisor, register a service, or exercise the installed product.

From the repository root:

```sh
python3 layout-corrector/audit/reproduce_supervisor_reap.py --expect-known-baseline
python3 -O layout-corrector/audit/reproduce_supervisor_reap.py --expect-known-baseline

# Run the actual acceptance gate against a proposed fix:
python3 layout-corrector/audit/reproduce_supervisor_reap.py
python3 -O layout-corrector/audit/reproduce_supervisor_reap.py
```

The first pair succeeds only when the pinned defect is reproduced and the
clean-exit control passes. The second pair requires all three safety checks
to pass and exits 1 on the pinned base. It is intentionally not wired into
CI while the defect is open. Do not run `--expect-known-baseline` against the
fix as an acceptance check.

| Case | Pinned base | Expected of a fix |
| --- | --- | --- |
| Child wait fails; bounded termination and reap cannot prove exit | 2 starts in the first call | 1 start, no replacement |
| Call the same supervisor again, with exit still unconfirmed | 3 starts in total | 1 start in total |
| Child exit becomes provable during recheck, and stop is requested before recovery completes | Old child reference is already lost on the base: the stop injection is not reached, and starts rise from 2 to 3 | Stop is observed; clean stop and 1 start in total |

There is a separate macOS acceptance gate. The source property list uses
`KeepAlive: {SuccessfulExit: False}`. An in-process no-replacement result
does not prove that launchd cannot start a new supervisor after a nonzero
exit. In an authorized disposable macOS session, verify lifecycle event
ordering and process IDs across a supervisor retry, a clean stop, and an
uncertain child exit; also verify that an ordinary crash still restarts as
intended. The current receipt covers fake children only. No launchd job or
input hook was loaded by this probe.
