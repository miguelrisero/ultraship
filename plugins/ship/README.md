# ship

Ship one task to a ready-for-review pull request. Every review runs at a frozen SHA. The run ends only when required CI is green at the head, an independent review covers that head, and every review thread is dispositioned.

```text
/ship:ship <task>            full pipeline
/ship:ship light [<task>]    short pipeline for chief lanes
/ship:ship goal <task>       print a /goal block
/ship:panel [tier] <subject> cross-model panel
/ship:review [simplify] [<target>]
/ship:babysit [<PR>]
```

## Pipeline

[`skills/ship/references/pipeline.md`](skills/ship/references/pipeline.md) lists the 13 steps and the light-mode subset.

## Agents

[`skills/ship/references/roster.md`](skills/ship/references/roster.md) lists each agent, model, effort, use, and fallback chain.

Non-Claude models need a gateway. See [`docs/setup-shunt.md`](../../docs/setup-shunt.md).

## Hooks

| Hook | Event | Effect |
|---|---|---|
| Role guard | PreToolUse `Bash`, `Edit`, `Write` | Writers never push, run `/merge` or `gh pr merge`, deploy, publish, or release; commit grants permit local base-branch merges into their own lane branch. The ban covers every path. The hook denies common CLI forms and harness-config edits. |
| Reviewer, triage and verifier boundary | PreToolUse `Read`, `Grep`, `Glob`, `LSP`, `WebFetch`, `mcp__fff__*` | Reviewers, triage and verifiers pass exact canonical absolute paths and scope every search. The hook denies `tests/mutation` paths, `.git` paths, Claude data under `~/.claude` and `CLAUDE_CONFIG_DIR` (except `CLAUDE.md`, `plugins/cache`, and `plugins/marketplaces`), and the `mcp__fff__*` tools and the three `mcp__bettercoding__` Input tools, the only `mcp__` tools the hook sees. A driver-written admission record admits Read or Grep of the exact row files it lists. |
| Review-thread guard | PreToolUse `Bash`, every caller | Requires `thread_reply.py` for review-thread replies and resolves. The helper checks the thread's repository and PR number through GitHub. |
| Row re-anchor gate | PreToolUse `Bash`, every caller | Admits only the exact isolated `row_reanchor.py` command for a writer with a matching driver-written admission record. |
| Row merge gate | PreToolUse `Bash`, writers | Checks recognized `git checkout` and `git rm` forms when the shell text names a protected path. |
| Merge lock route | PreToolUse `Bash`, every caller | Refuses `gh pr merge`, and a `gh api` PUT to `pulls/<n>/merge`, for a repository in the merge lock config, and names the `merge_lock.py` command. The repository comes from `-R`/`--repo`, `GH_REPO`, a PR URL, or the `origin` remote of the working folder. |

The ship hooks need Claude Code 2.1.295 or later.

The review-thread guard scans command text. It admits one static, single-quoted GraphQL query through a narrow `gh api graphql` read route. The data argument rule applies only when every command is plain `printf`, `echo`, safe-option `grep`, `ps` or a literal assignment. A command substitution keeps the full runner check. Script files run by path, `gh` aliases and extensions, and command words built from variables or globs escape its checks. It also misses opaque URLs in other clients and files written by Write or Edit then run. Interpreter scripts such as `python3 -c` or `node -e` can run `gh` outside this check. Shell runners can also build `gh` from escapes or expansions. The upgrade path is a GitHub token that the driver cannot use for review-thread writes.

This boundary checks names and paths. GitHub addresses content by ID, such as a blob or a `.diff`, with no path, so the hook denies `WebFetch` for these agents when the raw or decoded URL names `github.com`, `githubusercontent.com` or a subdomain after Unicode normalization, and denies any host that stays non-ASCII. A URL on another code host that addresses content by ID carries no path, so the hook cannot check it.

The hook sees these tools: `Agent`, `Task`, `Bash`, `Edit`, `Write`, `NotebookEdit`, `WebSearch`, `Read`, `Grep`, `Glob`, `LSP`, `WebFetch`, `mcp__fff__*`, and the three `mcp__bettercoding__` Input tools (`create_input`, `update_input`, `set_input_status`). Reviewer, triage and verifier agents list no MCP tools, so no other `mcp__` tool reaches these agents.

An exception inside the `pre` hook denies every tool call for every caller. A process failure blocks every tool the PreToolUse hooks see. This includes missing `python3`, syntax or import errors, timeouts, and bad exit codes. Input that fails JSON parsing or contains a value other than an object denies the call.

Hook state lives in `${XDG_STATE_HOME:-~/.local/state}/ultraship`. Each `pre` call records the Ship version the session loaded in `sessions/<session id>.json` there, and the chief-of-chiefs Ship floor alarm reads it.

## Merge lock for a busy main

When main requires green checks on an up-to-date branch, a merge outside a queue makes the running final CI run of the next PR stale. List each such repository in the host config `${SHIP_MERGE_LOCK_CONFIG:-${XDG_STATE_HOME:-~/.local/state}/ship/merge-lock}`, one line each:

```text
# <owner>/<repo> [required-check-name ...]
acme/app result
```

The hook then refuses a direct merge to `acme/app` and names this command:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/merge_lock.py" <PR number> --repo acme/app [-- <gh pr merge flags, e.g. --admin>]
```

Run it in the background. It waits for the lock of the repository and prints the holder once a minute. With the lock, it refuses a draft and updates the branch from its base through the GitHub API. It then waits up to 75 minutes until every check at the head passed and every required check of the config line exists, and merges with `--merge --match-head-commit`. It prints `merged <PR> <merge commit>`, or one line with the cause of a failure.

Each lock is a file in `${XDG_STATE_HOME:-~/.local/state}/ship/merge-lock.d/`, and the holder is in `<lock>.holder`. The OS releases the lock when the run ends, also after a crash. A repository without a config line has no hook route.

## Test

```bash
TMPDIR="$PWD/.scratch" python3 plugins/ship/hooks/ultraship_test.py
```
