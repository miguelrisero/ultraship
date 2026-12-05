# CI reads and flaky guard locks

## GitHub quota

CI snapshots use GraphQL `gh pr checks` or `gh pr view`. The required-context checker reads classic required status checks and branch rules once at startup to determine the required contexts.
The explicit named-check route uses REST evidence under the [unprotected-branch completion contract](../SKILL.md#explicit-checks-on-an-unprotected-branch). Its coordinator-approved external policy and separate digest bind the exact nonempty check set. Each snapshot reads complete protection and workflow evidence, then rechecks protection, selected latest runs and attempts, and the PR head before success. Use this route only through explicit opt-in. It preserves the sole-reader cadence and the 600-second start, 5400-second overall and 300-second polling defaults.
Limit each polling reader to at most once every 5 minutes per PR, including reader handoffs. Run one CI reader at a time during babysit, including Better Review reads and `watch-checks.sh`.
One-shot completion-gate reads in `skills/ship/SKILL.md` are exempt from this polling cadence. Never use `gh run watch`, a check-runs loop, job polling, or repeated status comments.
Read one failed log once per failure with `gh run view <run-id> --log-failed`. Read a merge queue from its own `/mq/queue` endpoint where the repository has one.
Every GitHub wait runs `gh-wait`, short for `bash "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/gh-wait"`, with Bash `run_in_background: true`. Start the wait once, end the turn, and let its exit notification wake you.

- `gh-wait checks <PR> <start-seconds> <remaining-seconds>`: required CI. It runs `watch-checks.sh` with the same arguments, which reads every 300 seconds and waits only for required contexts, and keeps its exit code.
- `gh-wait check <PR> <context-name> [--after <trigger time>]`: one named check on the PR's current head. Its first read comes one interval after the start, or at the end of the whole timeout when that is shorter. An absent or pending check keeps the wait open. With `--after`, a check that started before that time counts as absent. Every final result except success, including `neutral`, `skipping` and `cancel`, exits 1.
- `gh-wait run --workflow <file> --commit <head> -R <repo>`: the latest run of a workflow at a head, including a run that has not started yet. `gh-wait run <run-id> -R <repo>` waits for a known run.
- `gh-wait merged <PR>`: the merge after `/merge`.
- `gh-wait deploy <owner/repo> <sha> <environment>`: the latest deployment for a head in that environment.

The `check`, `run`, `merged` and `deploy` modes read every 300 seconds, exit 0 on success and 1 on failure, and exit 124 after `GH_WAIT_TIMEOUT` seconds (default 10800). Set only `GH_WAIT_TIMEOUT`, to the stage bound.
On the first read, the wait retries only a known temporary error: HTTP 5xx or 429, a rate limit, a network or connection error, or a call stopped at its 60-second cap. Every other first-read error exits 4, because the access, the target or the local setup is wrong. Fix it before you start a new wait. A later failed read always retries at the next interval.
Every mode ends with one line `gh-wait <mode> <arguments> exit <N>`.
Batch only waits on different PRs that gate the same next action, because a batch exits only after its last wait. Never batch two readers on one PR or two stages of one PR. Use `(gh-wait <A>) & (gh-wait <B>) & wait` as the batch form; the output keeps each wait's final line with its exit code.
CI waits run `gh-wait checks <PR> <start-seconds> <remaining-seconds>`. On the explicit unprotected-branch route, append both named-check options to that command.
Better Review waits run `GH_WAIT_TIMEOUT=<remaining custody seconds> gh-wait check <PR> better-review/review` in one background call, then take the next snapshot. When no custody time is left, take the snapshot and start no wait. Before a Better Review trigger or rerun, read UTC with `date -u +%FT%TZ` in its own call; every wait after that trigger or rerun adds `--after <trigger time>`. Model polling outside these waits, other recurring timers, and watcher subagents are forbidden. Keep the existing stage deadlines across rearms: Better Review's 25-minute custody window; CI's 600-second start and 5400-second overall bounds. Never overlap this wait with another reader for the PR.
The script's exit notification wakes the caller; unchanged samples stay silent. Messages contain only a state transition, a blocker, or a decision need. A timeout (exit 2 or 3 from `checks`, 124 from the other modes) supplies no completion evidence; take the stage snapshot before any rearm. Exit 5 means the branch conflicts with the base branch: merge the base branch, push, and start a new wait. An expired CI bound remains a blocker. A duplicate waiter requires custody resolution. After each exit, the sole reader verifies required contexts and Better Review coverage as [Babysit](../../babysit/SKILL.md#better-review) defines it on the exact current head within the same five-minute cadence before claiming completion.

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
