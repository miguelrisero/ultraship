# PR state snapshot

`scripts/pr_state.py` reads the state, checks and review threads of one pull request as one JSON snapshot.
It serves every PR read in Ship: `watch-checks.sh`, `gh-wait check`, `gh-wait merged` and `babysit/scripts/threads.sh`.
`thread_reply.py`, the Prelint preflight, `gh-wait run`, `gh-wait deploy` and Chief's `lane-teardown.sh` read GitHub directly.

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/pr_state.py" snapshot <PR URL or number>
python3 "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/pr_state.py" required <owner/repo> <base branch>
```

A bare PR number names a PR in `GH_REPO` or in the repository of the `origin` remote. Use the PR URL for any other repository.

## Exit codes

- 0: the snapshot JSON, or the required contexts one per line, is on stdout.
- 4: a hard error, such as a bad PR reference, an authentication failure or a PR that does not exist. The reason is on stderr.
- 75: a temporary error: HTTP 5xx or 429, a rate limit, a network error or a timeout. Read again at the next interval.
- 64: a usage error.

## Sources

`snapshot` uses the first source that gives a usable answer:

1. The BetterCoding server cache: `GET /api/pull-requests/{owner}/{repo}/{number}`. The server's PR monitor runs the query below once per open PR per cycle.
2. GitHub: one `gh api graphql` call with the query below. A list with more than 100 items adds one call per page. A page adds only `after:` cursor variables to the query.

`PR_STATE_SOURCE=github` skips the server cache and the required-context cache. The hook's `/merge` gate always sets it, so a merge decision reads live GitHub.
`PR_STATE_CMD` names a fake reader for the tests of `watch-checks.sh`, `gh-wait` and `threads.sh`; the hook removes it.

The reader uses the server answer only when all of these are true:

- The server answers 200 with JSON `{source, polled_at, head_sha, pull_request, rate_limit}`. `pull_request` is the raw `pullRequest` object of the query.
- `polled_at` is at most 180 seconds old.
- Every field the snapshot needs is present, and no list has a next page.
- The PR URL and number match the request.

Every other answer, including connection refused, 404, a body that is not JSON and a redirect, sends the read to GitHub.

The server base URL is the first match of:

1. `BC_BACKEND_URL`.
2. `http://127.0.0.1:$BACKEND_PORT`.
3. The port in `${TMPDIR:-/tmp}/bettercoding/bettercoding.port`: JSON `{"main_port": N}` or a bare number.

The access header is one line, `Authorization: Bearer <token>`, in `${BC_DATA_DIR:-$HOME/.local/share/bettercoding}/access-token.header`.
The reader sends it only when the base host is `127.0.0.1`, never through a proxy and never after a redirect. The reader never prints or logs it.
The reader trusts the port file, the header file and their folders only when the user owns each one, none is a symbolic link, and no other user can write them, so a group-writable entry passes only in the user's own private group with no other member; any other entry means no server source or no header.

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
| `isDraft`, `headRefOid`, `baseRefName` | Draft flag, head SHA and base branch |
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
- `runId`, `runCreatedAt` and `runEvent`: the Actions workflow run of a check run, or `null`.

The snapshot keeps the newest report of each check, as `gh pr checks` does.
The query reads no workflow name, so two same-named jobs from different workflows with one event show as one check.

Each `suites` entry has `status`, `conclusion`, and the `runId`, `runCreatedAt` and `runEvent` of its Actions workflow run, or `null`.
A workflow run that fails at startup has a suite with conclusion `STARTUP_FAILURE` and no check.

Each `threads` entry has `id`, `isResolved`, `path`, `line` and `author`, the login of the first comment's author.

## Query

The BetterCoding server sends this text verbatim with the variables `$owner`, `$repo` and `$number`. `pr_state.py` holds the same text in `QUERY`.

```graphql
query PrState($owner: String!, $repo: String!, $number: Int!) {
  rateLimit { cost remaining resetAt }
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      url
      number
      state
      isDraft
      headRefOid
      baseRefName
      mergeable
      mergeStateStatus
      mergedAt
      mergeCommit { oid }
      timelineItems(itemTypes: [READY_FOR_REVIEW_EVENT], last: 1) {
        nodes { ... on ReadyForReviewEvent { createdAt } }
      }
      commits(last: 1) {
        nodes {
          commit {
            oid
            statusCheckRollup {
              state
              contexts(first: 100) {
                pageInfo { hasNextPage endCursor }
                nodes {
                  __typename
                  ... on CheckRun {
                    name
                    status
                    conclusion
                    startedAt
                    detailsUrl
                    isRequired(pullRequestNumber: $number)
                    checkSuite { workflowRun { databaseId createdAt event } }
                  }
                  ... on StatusContext {
                    context
                    state
                    targetUrl
                    createdAt
                    isRequired(pullRequestNumber: $number)
                  }
                }
              }
            }
            checkSuites(first: 100) { pageInfo { hasNextPage endCursor } nodes { status conclusion workflowRun { databaseId createdAt event } } }
          }
        }
      }
      reviewThreads(first: 100) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          isResolved
          path
          line
          comments(first: 1) { nodes { author { login } } }
        }
      }
    }
  }
}
```
