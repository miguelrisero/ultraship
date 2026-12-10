# CI reads and flaky guard locks

## GitHub quota

`watch-checks.sh`, every `gh-wait` mode and Babysit's `threads.sh` read GitHub through `pr_state.py`, as [PR state snapshot](pr-state.md) defines. Its PR, required-context and deployment reads use GraphQL, so a host whose REST budget is spent still waits, gates and merges. Its run reads use REST with the kept ETag, and a 304 answer costs no quota.
Every reader on the host shares one [cache file](pr-state.md#host-wide-cache) per PR, run or commit. One process at a time reads GitHub for a key, and the other readers of that key use its answer for 60 seconds.
Each wait reads live GitHub until one read succeeds. A later read of the same wait can use the BetterCoding server cache, which the server's PR monitor fills with one GraphQL query per open PR per cycle. It uses a cached answer only when the server polled it after the wait started and at most 180 seconds ago. The host-wide cache serves a later read by the same rule, at most 60 seconds old.
A one-shot snapshot such as `watch-checks.sh <PR> 0 0`, `threads.sh`, and the hook's `/merge` gate always read live GitHub; the gate also sets `PR_STATE_SOURCE=github`. The required contexts of a base branch come from classic protection, the branch's active rulesets and the rules a non-admin sees, through a one-hour cache.
Waits read every 300 seconds, which limits the model tokens that each wake costs. Run one CI reader at a time during babysit, including Better Review reads and `watch-checks.sh`.
One-shot completion-gate reads in `skills/ship/SKILL.md` are exempt from this interval. Never use `gh run watch`, a check-runs loop, job polling, or repeated status comments.
Never poll a run or its jobs with `gh run view`. Without `--json`, `--log` or `--log-failed`, it reads every job's annotations, about one REST call per job and about 100 on a monorepo run. Read a run's status once with `pr_state.py run <owner/repo> <run-id>`, or wait for it with `gh-wait run`. Both read through the host-wide cache.
Read one failed log once per failure with `gh run view <run-id> --log-failed`, after the run completes. Never repeat it in a loop. Read a merge queue from its own `/mq/queue` endpoint where the repository has one.
Every GitHub wait by a driver or a helper runs `gh-wait`, short for `bash "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/gh-wait"`, with Bash `run_in_background: true`. Start the wait once, end the turn, and let its exit notification wake you.

- `gh-wait checks <PR> <start-seconds> <remaining-seconds>`: required CI. It runs `watch-checks.sh` with the same arguments, which reads one snapshot every 300 seconds and waits only for required contexts, or for every reported check when the base branch requires none, where an unfinished workflow run also keeps the wait pending, and keeps its exit code.
- `gh-wait check <PR> <context-name> [--after <trigger time>]`: one named check on the PR's current head. Its first read comes one interval after the start, or at the end of the whole timeout when that is shorter. An absent or pending check keeps the wait open. With `--after`, a check that started before that time counts as absent. Every final result except success, including `neutral`, `skipping` and `cancel`, exits 1.
- `gh-wait run --workflow <file> --commit <head> -R <repo>`: the latest run of a workflow at a head, including a run that has not started yet. `<head>` is the full 40-character SHA. `gh-wait run <run-id> -R <repo>` waits for a known run.
- `gh-wait merged <PR>`: the merge after `/merge`.
- `gh-wait deploy <owner/repo> <sha> <environment>`: the latest deployment for a head in that environment.
- `gh-wait limit [floor-seconds]`: prints the seconds to wait after a GitHub rate-limit refusal, by the one rate-limit rule below.

The `check`, `run`, `merged` and `deploy` modes read every 300 seconds, exit 0 on success and 1 on failure, and exit 124 after `GH_WAIT_TIMEOUT` seconds (default 10800). Each read is capped at 60 seconds, so a wait can end up to 60 seconds per read after its deadline. Set only `GH_WAIT_TIMEOUT`, to the stage bound.
On the first read, the wait retries only a known temporary error: HTTP 5xx or 429, a rate limit, a network or connection error, `pr_state.py` exit 75, or a call stopped at its 60-second cap. Every other first-read error exits 4, because the access, the target or the local setup is wrong. Fix it before you start a new wait. A later failed read always retries at the next interval.
The one rate-limit rule: after a rate-limit refusal, wait until the reset of the spent REST or GraphQL budget, at most 65 minutes and at least the floor, plus a random 0-300 seconds. The floor is the caller's own poll interval (default 60 seconds), so a secondary limit never makes a poller read sooner. The random part spreads the waiters that one reset releases.
`pr_state.py` records the reset that a refused read names. Until that reset, no `pr_state.py` read of that budget on the host calls GitHub. `gh-wait limit` takes the later of the recorded reset and the reset that its own `rate_limit` read names.
`gh-wait` applies it to a rate-limited read, within its deadline. `watch-checks.sh` and `merge_lock.py` take the pause from `gh-wait limit`, and `watch-checks.sh` passes its interval as the floor.
`watch-checks.sh` has no read cap. Before its first good read it retries only `pr_state.py` exit 75 and exits 4 on every other error. A temporary read error never counts as "no required checks started".
Every mode ends with one line `gh-wait <mode> <arguments> exit <N>`.
Batch only waits on different PRs that gate the same next action, because a batch exits only after its last wait. Never batch two readers on one PR or two stages of one PR. Use `(gh-wait <A>) & (gh-wait <B>) & wait` as the batch form; the output keeps each wait's final line with its exit code.
Better Review waits run `GH_WAIT_TIMEOUT=<remaining custody seconds> gh-wait check <PR> better-review/review` in one background call, then take the next snapshot. When no custody time is left, take the snapshot and start no wait. Before a Better Review trigger or rerun, read UTC with `date -u +%FT%TZ` in its own call; every wait after that trigger or rerun adds `--after <trigger time>`. Model polling outside the waits in this file, other recurring timers, and watcher subagents are forbidden. Keep the existing stage deadlines across rearms: Better Review's 25-minute custody window; CI's 600-second start and 5400-second overall bounds. Never overlap this wait with another reader for the PR.
Unchanged samples stay silent. Messages contain only a state transition, a blocker, or a decision need. A timeout (exit 2 or 3 from `checks`, 124 from the other modes) supplies no completion evidence; take the stage snapshot before any rearm. Exit 5 means the branch conflicts with the base branch and a required check has no report: merge the base branch, push, and start a new wait. An expired CI bound remains a blocker. A duplicate waiter requires custody resolution. After each exit, the sole reader verifies required contexts and Better Review coverage as [Babysit](../../babysit/SKILL.md#better-review) defines it on the exact current head before claiming completion.

## Helper stall watch

A helper can hang on a tool call that never returns, with no result and no signal.
After each dispatch or SendMessage continuation of a helper that [Helper close](#helper-close) watches, start `bash "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/stall-watch" "<Agent output_file>"` with Bash `run_in_background: true`, unless a watch already runs for that helper. Stop the watch when the helper completes.

- Exit 0: the helper's transcript had no write for 15 minutes. If the helper completed after its latest dispatch or continuation, or its file changed after the watch exited, do nothing. Otherwise record the helper, its last write time and its worktree checkpoint (`git rev-parse HEAD`, `git status --short`) on the run board. Stop it with TaskStop. Resume it with SendMessage to the same agent ID: "Your last tool call got no result. Check git status and git log -1 before you repeat a write." Start a new watch.
- Exit 4: the helper ended its turn, but a background job it started still runs, so its final report never arrives. The watch prints the helper's final message. When it answers the brief's return contract, take it as the final report and apply [Helper close](#helper-close). Otherwise handle the exit as exit 0.
- Exit 3: the helper wrote for an hour. Start a new watch.
- Exit 2: the watch cannot read the file. Correct the path and start a new watch. Keep the helper running. After a second exit 2 on the same path, record "watch unavailable" on the run board and start no new watch for that helper.
- A second stall of the same helper after a resume: stop the helper, then start a fresh helper with the checkpoint or send a blocker to your chief.

## Helper close

ListAgents shows a helper as running while its turn or a background job it started still runs. The parent gets the final report only after both end. TaskStop refuses a completed helper.

- A helper ends every background job it started, such as a wait, a watch or a Monitor, before its final report, then ends its turn.
- Run a [stall watch](#helper-stall-watch) for each background writer, reviewer, triage, researcher, planner or verifier you start. A chief or the CoC runs the installed ship plugin's `skills/ship/scripts/stall-watch`. A driver ends turns while its own waits run, so it gets no stall watch.
- When a final report arrives, or a stall watch exit 4 counts as the final report, and you have no follow-up for that helper, stop its stall watch. In the same turn, read ListAgents and stop the helper with TaskStop if it still shows running.
- Keep a helper that you will reuse until its last task ends, then close it the same way.
- At each wake and before each checkpoint return, read ListAgents. Stop with TaskStop each of your own helpers that shows running with no pending task.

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
