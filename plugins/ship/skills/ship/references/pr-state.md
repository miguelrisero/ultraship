# PR state snapshot

`scripts/pr_state.py` reads the state, checks and review threads of one pull request as one JSON snapshot.
`watch-checks.sh`, every `gh-wait` mode and `babysit/scripts/threads.sh` read through it.
`thread_reply.py`, the Prelint preflight and Chief's `lane-teardown.sh` read GitHub directly.

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/pr_state.py" snapshot <PR URL or number> [--cache-since <UTC epoch seconds>]
python3 "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/pr_state.py" required <owner/repo> <base branch>
python3 "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/pr_state.py" run <owner/repo> <run ID>
python3 "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/pr_state.py" run <owner/repo> --workflow <file or name> --commit <full SHA>
```

A bare PR number names a PR in `GH_REPO` or in the repository of the `origin` remote. Use the PR URL for any other repository.

## Exit codes

- 0: the snapshot JSON, or the required contexts one per line, is on stdout.
- 4: a hard error, such as a bad PR reference, an authentication failure or a PR that does not exist. The reason is the first line on stderr.
- 75: a temporary error: HTTP 5xx or 429, a rate limit, a network error or a timeout. Read again at the next interval.
- 64: a usage error.

After the reason, stderr has one line for each server answer that the reader refused. No line shows the access header.

## Sources

`snapshot` reads live GitHub: one `gh api graphql` call with the [query](#query). A list with more than 100 items adds one call per page. A page adds only `after:` cursor variables to the query.

The BetterCoding server cache is opt-in. `--cache-since <t>` makes the reader ask the server first. The server's PR monitor runs the [query](#query) once per open PR per cycle.
A wait passes its own start time as `<t>`, so only its later reads can use the cache:

- `gh-wait check`, `gh-wait merged` and `gh-wait run`: reads are live until one succeeds, and every later read passes the wait's start time.
- `watch-checks.sh`, also through `gh-wait checks`: polls are live until one read succeeds, and every later poll passes the script's start time. A single snapshot (`<PR> 0 0`) is always live.
- `threads.sh`: always live.
- `required` never uses the server cache.

`PR_STATE_SOURCE=github` skips the server cache, the [host-wide cache](#host-wide-cache) and the required-context cache.
`PR_STATE_CMD` names a fake reader for the tests of `watch-checks.sh`, `gh-wait` and `threads.sh`.

The reader uses the server answer only when all of these are true:

- A socket listens for `127.0.0.1:<port>`, and every such socket in `/proc/net/tcp` and `/proc/net/tcp6` belongs to the user.
- The server answers 200 with JSON `{source, polled_at, head_sha, pull_request, rate_limit}`. `pull_request` is the raw `pullRequest` object of the query.
- `polled_at` is a real RFC 3339 UTC time, such as `2026-12-07T05:00:00Z` or `2026-12-07T05:00:00.123+00:00`.
- `polled_at` is at or after `<t>`, at most 180 seconds old, and at most 5 seconds in the future.
- Every field the snapshot needs is present, including the workflow name of every workflow run, and no list has a next page.
- The PR URL and number match the request.

Every other answer, including connection refused, 404, a body that is not JSON and a redirect, sends the read to GitHub.

The server port is the first match of:

1. `BC_BACKEND_URL`, which must be `http://127.0.0.1:<port>` or `http://localhost:<port>`. The reader connects to `127.0.0.1:<port>` for both.
2. The port in `${TMPDIR:-/tmp}/bettercoding/bettercoding.port`: JSON `{"main_port": N}` or a bare number.

The access header is one line, `Authorization: Bearer <token>`, in `${BC_DATA_DIR:-$HOME/.local/share/bettercoding}/access-token.header`.
The reader sends it only to a listener of the user on `127.0.0.1`, never through a proxy and never after a redirect. The reader never prints or logs it.
The reader trusts the port file, the header file and their folders only when the user owns each one, none is a symbolic link, and no other user can write them. A group-writable entry passes only in the user's own private group: no other member, and no other account with it as primary group. Any other entry means no server source or no header.

## Host-wide cache

All readers on the host share one cache in `${XDG_STATE_HOME:-$HOME/.local/state}/ultraship/pr-state/`. It keeps one file per key:

- `ci-<owner>-<repo>-pr<number>.json`: the snapshot of a PR.
- `ci-<owner>-<repo>-run<ID>.json`: the status of a workflow run.
- `ci-<owner>-<repo>-<SHA>.json`: every workflow run at a commit, from one REST read of `repos/<owner>/<repo>/actions/runs?head_sha=<SHA>`.

One process at a time reads GitHub for a key, under an exclusive `flock` on `<file>.lock`. The other readers of that key wait for the lock, then use the new answer.

- A snapshot or `run` read with `--cache-since <t>` uses an answer polled at or after `<t>` and at most 60 seconds ago. Every other read calls GitHub and writes the file, so the first read of a wait sees a rerun.
- A `run` read that calls GitHub sends `If-None-Match: <ETag>` when the file holds an answer. A 304 answer keeps the cached answer, costs no rate-limit quota and adds one to the file's `free` count.
- `run --commit` needs the full 40-character SHA, because the REST filter matches only a full SHA.

The reader writes each file to a temporary file, then renames it. The files have mode 600. Each write sets the folder to mode 700, also when the folder already existed.
Each write also deletes the `ci-*.json` files that are more than one day old. Lock files stay.

## Rate limits

Every `gh api` call runs with `--include`. An answer with `x-ratelimit-remaining: 0` writes its `x-ratelimit-reset` to `rate-limit-core` for REST, or `rate-limit-graphql`, in the cache folder.
Until that reset, every read of that budget exits 75 with `API rate limit: the <budget> budget is spent until <epoch seconds>` and calls nothing. The other budget still reads.
The reader ignores a recorded reset more than 3700 seconds ahead, because a budget resets within one hour and such a reset comes from a skewed clock.
`gh-wait limit` reads `rate_limit`, which costs no quota, and takes the later of that reset and the recorded reset. It uses the recorded reset alone when that read fails. Then it adds the random part of the [one rate-limit rule](ci-and-locks.md#github-quota).

## Required contexts

`required` prints the union of the classic required status checks and the branch rules of a base branch.
A 404 for an unprotected branch, or for a branch without required status checks, gives an empty classic set. Every other read error is a hard or temporary error.
The reader keeps the list for one hour in `${XDG_STATE_HOME:-$HOME/.local/state}/ultraship/pr-state/required-<owner>-<repo>-<base>.json`. It writes a temporary file, then renames it.
A snapshot check with `isRequired: true` covers a required check that the cached list does not name yet.

## Snapshot fields

| Field | Meaning |
|---|---|
| `source` | `bettercoding` or `github` |
| `polled_at` | UTC time of the read |
| `url`, `number` | The PR |
| `state` | `OPEN`, `CLOSED` or `MERGED` |
| `isDraft`, `headRefOid`, `baseRefName`, `baseRefOid` | Draft flag, head SHA, base branch and PR base SHA |
| `mergeable`, `mergeStateStatus` | GitHub merge state, such as `CONFLICTING` or `DIRTY` |
| `mergedAt`, `mergeCommitOid` | Merge time and merge commit, or `null` |
| `readyAt` | Time of the latest ready-for-review event, or `null` when the PR was never a draft |
| `rollupState` | Combined status of the head commit, or `null` when the head has no check |
| `checks` | One entry for each check on the head commit |
| `suites` | One entry for each check suite on the head commit |
| `threads` | One entry for each review thread |
| `rateLimit` | GraphQL `cost`, `remaining` and `resetAt` of the read that made the answer |

Each `checks` entry has these fields:

- `name`, and `kind`: `check` for a check run, `status` for a commit status.
- `status` and `conclusion`. A commit status puts its state in `status` and has no conclusion.
- `bucket`: `pass`, `fail`, `pending`, `skipping` or `cancel`, as `gh pr checks` reports it.
- `isRequired`: GitHub requires the check for this PR.
- `startedAt`: start time of a check run, or creation time of a commit status.
- `link`: the details URL.
- `runId`, `runCreatedAt`, `runEvent` and `workflow`: the Actions workflow run of a check run and its workflow name, or `null`.
- `runPath`, `runRepo` and `runHead`: the workflow file location and the run's head SHA, when available.

On a ready PR, `watch-checks.sh` reads workflow files for draft-era skips at their run SHAs.
It caches one contents read per file and SHA for the duration of the wait.
A skip passes only when the checker finds a unique literal job name and proves the condition independent of draft state.
The condition must reference an input with a value that stays the same when the PR becomes ready.
For pull request events, the unique job path and its conditions must agree at the run head and both base SHAs.
The checker reads the base SHA from the run's REST metadata and the current base SHA from the PR snapshot.
An unreadable file or cache, an expired read budget, or an unsupported condition keeps the run pending.

The snapshot keeps the newest report of each check name of each workflow and event, as `gh pr checks` does.
A report with no `startedAt` is queued, so it counts as the newest.

Each `suites` entry has `status`, `conclusion`, and the `runId`, `runCreatedAt`, `runEvent` and `workflow` of its Actions workflow run, or `null`.
A workflow run that fails at startup has a suite with conclusion `STARTUP_FAILURE` and no check.

Each `threads` entry has `id`, `isResolved`, `path`, `line` and `author`, the login of the first comment's author.

## Query

The BetterCoding server sends `QUERY` in `scripts/pr_state.py` verbatim, with the variables `$owner`, `$repo` and `$number`.
