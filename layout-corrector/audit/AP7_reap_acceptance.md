# AP-7: do not replace a child without proof it exited

Pinned reproduction base: `d3b8af1ec27ef4282c3dbf0d12f6a595097cb92a`.
The test-only checkpoint is `f87d5d02a3992fae16db010caa1905426d1af7bc`.
The candidate adds an in-process guard. Neither checkpoint registers a
service, nor exercises the installed product.

From the repository root:

```sh
python3 layout-corrector/audit/reproduce_supervisor_reap.py --expect-known-baseline
python3 -O layout-corrector/audit/reproduce_supervisor_reap.py --expect-known-baseline

# Run the actual acceptance gate against a proposed fix:
python3 layout-corrector/audit/reproduce_supervisor_reap.py
python3 -O layout-corrector/audit/reproduce_supervisor_reap.py
```

Run the first pair from the test-only checkpoint: it succeeds only when the
pinned defect is reproduced and the clean-exit control passes. The second
pair is the actual acceptance gate and is wired into CI for the candidate.
Do not run `--expect-known-baseline` against the fix as an acceptance check.

| Case | Pinned base | Expected of a fix |
| --- | --- | --- |
| Child wait fails; bounded termination and reap cannot prove exit | 2 starts in the first call | 1 start, no replacement |
| Call the same supervisor again, with exit still unconfirmed | 3 starts in total | 1 start in total |
| Child exit becomes provable during recheck, and stop is requested before recovery completes | Old child reference is already lost on the base: the stop injection is not reached, and starts rise from 2 to 3 | Stop is observed; clean stop and 1 start in total |
| Later reap proves exit, without stop | Not an in-process gate on base | Exactly one restart after the confirmed exit and ordinary crash delay |
| A second caller enters while the supervisor already owns the child | Can take over the active run | Returns without spawning or taking ownership |

The candidate treats only a positive bounded reap as proof; on an
unconfirmed result it retains the old process handle and returns the
existing gave-up exit code (70). A later call on the same instance checks
that same handle before considering a restart. A stop observed during the
recheck takes priority over retry. That is an in-process contract, not an
inter-process lock or a change to supervisor exit handling.

There is a separate macOS acceptance gate. The source property list uses
`KeepAlive: {SuccessfulExit: False}`. An in-process no-replacement result
does not prove that launchd cannot start a new supervisor after a nonzero
exit. In an authorized disposable macOS session, verify lifecycle event
ordering and process IDs across a supervisor retry, a clean stop, and an
uncertain child exit; also verify that an ordinary crash still restarts as
intended. The current receipt covers fake children only. No launchd job or
input hook was loaded by this probe.


## Module adapter follow-up (2026-12-24)

The separately tested macOS exit adapter is now present as the ordinary
callable `macos_launchd_supervisor_exit(supervisor)`. It calls the supplied
supervisor once, preserves its internal deliberate give-up status and
diagnostic event, then returns a successful external status for that
deliberate completion only. Other returned statuses and raised exceptions
are unchanged. The portable run method and generated descriptor are
unchanged.

The 2026-12-22 native synthetic driver evidence used exact PR #3
`779d6d125042490c619b194572cc8a61c6b54cbf` plus archived adapter patch
`3f6e2fb4065cd10eb091f2c8c93d31ee1dc861d5f046233ac83e181aba6fb76c`.
The adapter source here has the identical tested digest. Its synthetic
persistent case recorded one supervisor, six reaped children, internal 70
and external 0, with no second launch. This does not prove actual orphan
overlap or installed-product wiring.

The inert source-only test `layout-corrector/audit/test_macos_supervisor_exit.py`
extracts just this callable and checks normal statuses, diagnostic ordering,
and exception propagation with fake objects (9 checks, also with Python
`-O`). It does not start any process, register a service, or import the
product module.

No existing native production supervisor caller is present in this draft.
This is a callable module contract for a future legitimate caller, not a
new executable, installation, GUI/input/Accessibility implementation or
native product acceptance.
