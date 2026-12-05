# CI reads and flaky guard locks

## GitHub quota

CI snapshots use GraphQL `gh pr checks` or `gh pr view`. The required-context checker reads classic required status checks and branch rules once at startup to determine the required contexts.
The explicit named-check route uses REST evidence under the [unprotected-branch completion contract](../SKILL.md#explicit-checks-on-an-unprotected-branch). Its coordinator-approved external policy and separate digest bind the exact nonempty check set. Each snapshot reads complete protection and workflow evidence, then rechecks protection, selected latest runs and attempts, and the PR head before success. Use this route only through explicit opt-in. It preserves the sole-reader cadence and the 600-second start, 5400-second overall and 300-second polling defaults.
Limit each polling reader to at most once every 5 minutes per PR, including reader handoffs. Run one CI reader at a time during babysit, including Better Review reads and `watch-checks.sh`.
One-shot completion-gate reads in `skills/ship/SKILL.md` are exempt from this polling cadence. Never use `gh run watch`, a check-runs loop, job polling, or repeated status comments.
Read one failed log once per failure with `gh run view <run-id> --log-failed`. Read a merge queue from its own `/mq/queue` endpoint where the repository has one.
CI waits run `bash "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/watch-checks.sh" <PR> <start-seconds> <remaining-seconds>` with Bash `run_in_background: true`. On the explicit unprotected-branch route, append both named-check options to that command. The script reads every 300 seconds and waits only for required contexts.
Better Review waits run `sleep 300` with Bash `run_in_background: true`, then take the next snapshot. Model polling outside these waits, other recurring timers, and watcher subagents are forbidden. Keep the existing stage deadlines across rearms: Better Review's 25-minute custody window; CI's 600-second start and 5400-second overall bounds. Never overlap this wait with another reader for the PR.
The script's exit notification wakes the caller; unchanged samples stay silent. Messages contain only a state transition, a blocker, or a decision need. A timeout (exit 2 or 3) supplies no completion evidence; take the stage snapshot before any rearm. Exit 5 means the branch conflicts with the base branch: merge the base branch, push, and start a new wait. An expired CI bound remains a blocker. A duplicate waiter requires custody resolution. After each exit, the sole reader verifies required contexts and Better Review coverage as [Babysit](../../babysit/SKILL.md#better-review) defines it on the exact current head within the same five-minute cadence before claiming completion.

## Flaky guard lock

Run `python3 "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/lock-idle.py" <lock-file>` in the guard's PID namespace.
The probe reads `/proc/locks` and `/proc/[0-9]*/fdinfo/*` and reports holder and waiter PIDs.
The probe skips unreadable fdinfo for other users because the guard and its children share one UID.
The lock serves one holder at a time. Each lane runs at most one guard, which holds the lock or waits as one waiter.
For Patricia, probe `/var/ops/CoC/gate/locks/flaky-guard.lock` before `make test-flaky-patterns`; keep the guard's own bound unchanged.
Launch the guard when the probe lists no PID of the lane's own guard, even behind other holders and waiters.
Record the guard's PID; never start a second guard while that PID holds or waits.
`flock` wakes waiters in no fixed order, so a lane can wait behind a later arrival.
While the lane's guard waits, re-probe every 60 seconds for up to 10 minutes.
If the guard still waits after 10 minutes, report the holder and waiter PIDs to the chief as a blocker and keep the guard waiting.
Never skip the guard silently.
Treat a probe error as a blocker.
Never flock, delete, or signal through the probe.
Drivers copy this lock rule into every writer brief that can run the flaky-pattern guard.
