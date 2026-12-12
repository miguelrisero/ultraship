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

## Customer `ready` mode

With `merge.method=ready`, Ship reports **pull request ready**, the URL and the verified head SHA. The customer maintainer merges the pull request.
Ship stops before merge commands, merge waits and post-merge work.

The driver or invoking session reads the [site record](skills/ship/references/owner-decisions.md#site-binding) when an operation starts.
`SessionStart` silently records only `session_id` and `ship_version`. It skips profile discovery.
Each brief carries `site` and `site_sha256`. The record identifies the source and the revision of the complete validated profile.

- `org.allow` limits the intended repository owner. The approved push URL check still applies.
- `merge.method` selects the completion route.
- An empty `review.bot` skips bot triggers and dedicated waits. Repository requirements still apply.
- An empty `tracker` skips tracker operations.

Confirmed profile absence selects fleet behavior. An invalid profile or a reader that lacks `site` puts the operation on hold.
Ship verifies the record and digest before publication and immediately before [customer handoff](skills/ship/references/pr-state.md#customer-readiness).
The open pull request must be out of draft, free of conflicts and at the verified head. All applicable checks and reviews must pass.
A different head or profile requires fresh evidence.

Customer activation requires the Installer pull request that supplies `read-profile --root-owned site`, the Installer authority check and license approval.

## Agents

[`skills/ship/references/roster.md`](skills/ship/references/roster.md) lists each agent, model, effort, use, and fallback chain.

Non-Claude models need a gateway. See [`docs/setup-shunt.md`](../../docs/setup-shunt.md).

## Hooks

| Hook | Event | Effect |
|---|---|---|
| Role guard | PreToolUse `Bash`, `Edit`, `Write` | Writers never push, run `/merge` or `gh pr merge`, deploy, publish, or release; commit grants permit local base-branch merges into their own lane branch. The ban covers every path. The hook denies common CLI forms and harness-config edits. |
| Reviewer, triage and verifier boundary | PreToolUse `Read`, `Grep`, `Glob`, `LSP`, `WebFetch`, `mcp__fff__*`, Input tools | The hook isolates protected row paths, `.git` paths, and Claude data under `~/.claude` and `CLAUDE_CONFIG_DIR`. `CLAUDE.md`, `plugins/cache`, and `plugins/marketplaces` stay readable. A driver-written admission record admits Read or Grep of the exact row files it lists. The hook denies MCP tools that reach it for these roles. |
| Ruleset guard | PreToolUse `Bash`, every caller | The registered CoC session can write rulesets through the literal GitHub API route. The hook refuses opaque API writes. |
| Owner data guard | PreToolUse `Bash`, every caller | Refuses the literal command forms it parses that delete, move away, truncate or overwrite a path under `~/.claude/projects` (or `$CLAUDE_CONFIG_DIR/projects`), or remove a folder that holds it. Reads and copies out pass. The Write and Edit tools are not checked. The guard is an early warning, not a complete barrier; the known gaps follow the table. The chief-of-chiefs transcripts mirror keeps the data of a deleted transcript. The mirror does not keep data that a command truncates or overwrites in place. |
| Row re-anchor gate | PreToolUse `Bash`, every caller | Admits only the exact isolated `row_reanchor.py` command for a writer with a matching driver-written admission record. |
| Row conflict gate | PreToolUse `Bash`, every caller | Refuses every command that names `row_conflict` unless it is the exact isolated `row_conflict.py` command on protected row paths, with one row file per `apply`. Admits `apply` in a ship writer seat, and `list` also for a ship driver and the main session. Refuses both steps for every other role. |
| Row merge gate | PreToolUse `Bash`, writers | Checks recognized `git checkout` and `git rm` forms when the shell text names a protected path. |
| Merge lock route | PreToolUse `Bash`, every caller | Refuses `gh pr merge`, and a `gh api` PUT to `pulls/<n>/merge`, for a repository in the merge lock config, and names the `merge_lock.py` command. The repository comes from `-R`/`--repo`, `GH_REPO`, a PR URL, or the `origin` remote of the working folder. |
| Plugin version check | PreToolUse `Bash`, every caller | Refuses a direct `gh pr merge`, or a `gh api` PUT to `pulls/<n>/merge`, when a plugin the PR changes has a `plugin.json` or `marketplace.json` version that is not above its base branch's, with `version X is not above main's Y: merge main and bump again`. The command must name one PR number or URL and one repository; a failed GitHub read also refuses, and `--disable-auto` passes. A repository in the merge lock config gets the same check in `merge_lock.py`. |

The ship hooks need Claude Code 2.1.295 or later.

The owner data guard misses these forms:

- A `cd` form, such as `cd ~ && find . -delete`, `if cd`, `do cd`, or a `cd` inside `bash -c`.
- xargs that feeds a shell, such as `find ~ -name '*.jsonl' -print0 | xargs -0 sh -c 'rm -f "$@"' _`.
- xargs inside `bash -c`, such as `timeout 300 bash -c "find ~ -name '*.jsonl' -print0 | xargs -0 rm -f"`.
- A relative target under `-execdir` or `-okdir`, such as `find ~/.claude/projects -name tool-results -type d -execdir rm -rf tool-results \;`.
- A heredoc header with a backslash line continuation before its `>` redirect.
- A compressor or archiver that removes its input: `gzip`, `bzip2`, `xz`, `zstd --rm`, `tar --remove-files`, `zip -m`, or `rsync --remove-source-files`.
- A shell that reads a heredoc.
- A `chmod -R` or a `cp -r` overwrite through a folder that holds the projects folder.
- A wrapper such as `ionice`, `stdbuf`, `flock` or zsh `noglob`, or another unlisted wrapper.
- An interpreter, `rsync`, `dd`, `git clean`, or a variable set in an earlier call.
- Deliberate obfuscation through `eval`, `read`, `IFS` or command substitution.

The upgrade path is a sandbox that mounts the folder read-only for agents.

Use `thread_reply.py` for review-thread replies and resolves. The helper checks that the thread belongs to the repository and PR in the URL.

This boundary checks names and paths. GitHub addresses content by ID, such as a blob or a `.diff`, with no path, so the hook denies `WebFetch` for these agents when the raw or decoded URL names `github.com`, `githubusercontent.com` or a subdomain after Unicode normalization, and denies any host that stays non-ASCII. A URL on another code host that addresses content by ID carries no path, so the hook cannot check it.

The hook sees these tools: `Agent`, `Task`, `Bash`, `Edit`, `Write`, `NotebookEdit`, `WebSearch`, `Read`, `Grep`, `Glob`, `LSP`, `WebFetch`, `mcp__fff__*`, and the three `mcp__bettercoding__` Input tools (`create_input`, `update_input`, `set_input_status`). Reviewer, triage and verifier agents list no MCP tools, so no other `mcp__` tool reaches these agents.

An exception inside the `pre` hook denies every tool call for every caller. A process failure blocks every tool the PreToolUse hooks see. This includes missing `python3`, syntax or import errors, timeouts, and bad exit codes. Input that fails JSON parsing or contains a value other than an object denies the call.

Hook state lives in `${XDG_STATE_HOME:-~/.local/state}/ultraship`. Each `pre` call records the Ship version the session loaded in `sessions/<session id>.json` there, and the chief-of-chiefs Ship floor alarm reads it.

## Merge lock for a busy main

When main requires an up-to-date branch, each merge invalidates the next PR's running CI checks. List one repository per line in `${SHIP_MERGE_LOCK_CONFIG:-${XDG_STATE_HOME:-$HOME/.local/state}/ship/merge-lock}` on the host. Name at least one required check per repository. The config accepts blank lines and `#` comments.

```text
# <owner>/<repo> [required-check-name ...]
acme/app result
```

The hook then refuses a direct merge to `acme/app` and names this command:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/merge_lock.py" <PR number> --repo acme/app [-- <gh pr merge flags, e.g. --admin>]
```

Run it in the background. It refuses a draft and a plugin version that is not above the base branch's. Outside the lock, it waits up to 75 minutes of CI until every check at the head passed and every required check of the config line exists; a failed check ends the run. A green PR then takes a ticket and waits for its turn: runs take the lock of the repository in arrival order, and a waiting run prints the holder and its queue position once a minute. While the lock is free, the line names the first run ahead, which takes the lock next. Position 1 is the oldest live ticket, which holds the lock or takes it next.

On its turn, the run reads the PR again. An up-to-date PR that is still green merges at once with `--merge --match-head-commit`. A PR behind its base is updated through the GitHub API, and the run keeps its turn while it waits for CI at the new head, because a merge before it would make the PR behind again. After the update it prints `pr diff unchanged: yes|no (<source>)` and `main touched a PR file: yes|no (<paths>)`, from git patch-id in a checkout of the repository in the current directory, else from GraphQL. A changed PR diff or a PR file that main touched ends the run and frees the turn without a rejoin ticket: review the main commits that touched those files plus the PR diff, then run the merge lock again. A failed check at the new head ends the run and frees the turn. A PR that is up to date but not green on its turn ends the run.

It reads and updates the branch through GraphQL, whose budget is apart from the REST budget that other tools on the host spend. When GitHub refuses a call on the API rate limit, the run keeps any lock or ticket it holds while it waits by `gh-wait limit` for the reset (a minute for a secondary limit) plus a random 0-300 seconds, and continues; that wait does not count as CI time. It prints `merged <PR> <merge commit>`, or one line with the cause of a failure.

Each lock is a file in `${XDG_STATE_HOME:-~/.local/state}/ship/merge-lock.d/`, and the holder is in `<lock>.holder`, which the run removes when it releases the lock; a wait line reads a holder whose pid is gone as an unknown run. Each waiting run keeps a ticket `<lock>.<arrival time in ns>-<pid>.ticket` there and holds a file lock on it for its whole life. A run removes its ticket when it ends, also on SIGTERM or SIGHUP, with one exception. A run that reached the front keeps its ticket as a rejoin ticket when a signal or an interrupt stops it, or when it stops while its PR stays open with no failed check, no conflict, no failed branch update, no version or merge refusal, and CI within 75 minutes. The rejoin ticket lasts until 20 minutes after the first such stop of the PR, across all its runs. A new run of the same PR adopts the rejoin ticket with its place, also from behind it in the queue, and the other runs wait for it until then. The OS releases the lock and the ticket lock when the run ends, also after a crash or a kill, and any run removes a ticket whose lock is free, except a rejoin ticket before its time ends. A stopped run keeps its ticket lock and its place; the wait line names it. A repository without a config line has no merge lock route; its direct merges keep the plugin version check.

### Check plugin versions without merging

For each plugin the PR changes, both `plugin.json` and `marketplace.json` must list a version above the one on the base branch. The Ship hook runs this check before a direct `gh pr merge`. For repositories in the config, `merge_lock.py` checks versions before merging.

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/merge_lock.py" <PR number> --repo <owner/repo> --check-version [--head <SHA>]
```

`--check-version` runs only the version check. It reads the PR head by default. Use `--head <SHA>` to check a specific commit. The command prints `version check: pass` and exits 0 on success. On refusal, it prints the reason and exits 3. An error exits 1.

## Test

```bash
TMPDIR="$PWD/.scratch" python3 plugins/ship/hooks/ultraship_test.py
```
