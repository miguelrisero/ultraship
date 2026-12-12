# Neon seat

Gemini 4 Neon (`agy`, model `gemini-4-neon-xhigh`) is an optional extra seat. It runs only when it is available, and it never blocks a step.

## Roles

- High and final panels: one optional extra vote. The [panel](../../panel/SKILL.md) computes its quorum, required seats and verdict without it.
- Research: a second researcher on the same research brief, in parallel with each `ship:researcher--luna` dispatch. Merge its leads with Luna's answer.
- Planning: the last fallback after every native planner in the [roster chain](roster.md#peak-window-rule) is unavailable. A Neon plan goes through the same premises, falsifiers and plan review as any plan.
- Writing: the last fallback after every writer in the writer's chain is unavailable. Use the [writer route](#writer).

Neon is never a verifier (security, billing, tenant isolation or any other), the only reviewer, or a required seat. In a panel it never fills a missing seat.

## Run

Use this route for panels, research and planning. Do steps 1 and 2 before the launch message.

1. Find the newest `~/.claude/plugins/cache/better-plugin/council/<version>` that contains `skills/council/references/optional-seat.md`. Use its `skills/council/scripts/agy-seat.sh` as `<wrapper>`.
   Skip the seat when no version qualifies.
2. Prepare the seat:
   - Write one brief file in the run scratch, under 128 KiB. It holds the step's brief and the role contract. Put the diff and other large inputs in readable files and name them in the brief.
   - Role contract for panels: the severity scale and verdict words in the [reviewer contract](../../../references/panel-reviewer.md). For planning: the return list in the [planner](../../../references/planner.md) body, with slices and their tests, and premises and their falsifiers. For research: the return order in the [researcher](../../../references/researcher.md) body.
   - Pass the brief only through this file: inline brief text runs its backtick spans as shell commands.
   - Make a new empty `<seat-dir>` for each run.
   - Give Neon the readable paths of the other seats. Pass resolved absolute paths. Leave out each path that the wrapper refuses under the council skill's rules.
   - The wrapper hides every `tests/mutation` and `.git` folder with a tmpfs and refuses symlinks named like them. That is the guard for protected content.
3. Start the seat with Bash `run_in_background: true`, in the same message as the other seats:

   ```bash
   AGY_SEAT_TIMEOUT=600 bash <wrapper> <workspace-root> <seat-dir> gemini-4-neon-xhigh "$(cat <brief-file>)" <readable paths...>
   ```

   Fill `<workspace-root>` and `<seat-dir>` as the council skill's `agy-seat.sh` route defines them.
4. Read the answer when the command exits. When the seat has not exited 660 s after its start, stop the background task and record `Neon skipped (time limit)`.

## Writer

The driver runs one slice at a time in the slice's assigned worktree. Review, tests and every merge gate stay the same.

1. Find the newest `~/.claude/plugins/cache/better-plugin/council/<version>` whose `skills/council/scripts/agy-seat.sh` contains `writable-path`. Use that script as `<wrapper>`. With none, the Neon writer is unavailable.
2. Write the writer brief to a file in the run scratch, under 128 KiB. agy reads only inside the worktree, so put the slice spec and every input the slice needs in the brief. Add these rules to it:
   - Run no shell command. Return a summary of each changed file.
   - Change only the files of the slice. Never delete, skip or weaken a test.
   - Leave dot files and folders and agent instruction files to the driver.

   The brief grants no commit, test run or push.
3. Confirm that `git status --porcelain` in the worktree is empty. Copy every `.env*` file in the worktree, subfolders included, to the run scratch; keep each relative path and symbolic link. Delete these copies when the attempt ends, after any step 4 cleanup. Start the writer with Bash `run_in_background: true`:

   ```bash
   AGY_SEAT_WRITE=1 AGY_SEAT_TIMEOUT=1800 bash <wrapper> <workspace-root> <worktree-root> gemini-4-neon-xhigh "$(cat <brief-file>)" <slice-path>...
   ```

   `<workspace-root>` is the workspace folder that holds the worktree. Each `<slice-path>` is a file the slice changes or a folder where it adds, deletes or renames files, as a resolved absolute path inside the worktree.
   After the `git status` check, create each new file of the slice empty and pass the file. Pass the parent folder of a file the slice deletes or renames.
   Pass a folder for several new files, and create a missing folder first. The wrapper refuses the worktree root (exit 65).
   The wrapper refuses a slice path in or below a dot file or folder or an agent instruction file (exit 65). Pass agy only the other slice paths; the driver makes those edits in step 5, such as a version bump in `.claude-plugin/plugin.json`.
   Pass no slice path inside another. The wrapper also refuses a link at or below a dot or instruction path, or an `@path` import of an instruction file,
   that leads into a slice path (exit 65), so that slice stays pending.
   The wrapper runs agy in Bubblewrap in `accept-edits` mode. agy writes only the slice paths. The rest of the worktree, each `.git`, `tests/mutation` and `.env*` path, and each dot file or folder and agent instruction file (such as `.claude/`, `.eslintrc.json` or `CLAUDE.md`) stay read-only, whatever the host agy settings allow.
   Never add `--dangerously-skip-permissions`, `--add-dir`, a `--settings` permission rule or a saved allow rule.
4. Check the run before you use any edit. Exit 124 or 137 is the time limit. Any non-zero exit, or output that contains `jetski: no output produced` (a refused tool; agy still exits 0), stops the attempt.
   Choose the cleanup from the exit code alone:
   - Exit 64 to 69: agy never started. Delete the empty files and folders you created and change nothing else.
   - Exit 70: the run left a new link, a protected name or a changed ignored file in a slice path, or changed a dot or instruction file in a slice path, or the wrapper could not check. Remove the worktree with `git worktree remove --force`, add it again on the same branch, and copy the step 3 copies back.
   - Any other stop: restore each tracked path that `git status --porcelain --untracked-files=all` lists to `HEAD`, and delete each untracked file it lists.

   Record `Neon writer stopped (<reason>)` on the run board. Start a new attempt only with a brief that removes the cause; otherwise retain the slice as pending.
5. After a clean run, the driver makes the slice's edits to dot and instruction files, runs the format target and the slice's tests, reads `git status` and `git diff`, and commits. A fix round is a new agy run with a findings brief.

## Skip

For panels, research and planning, a missing wrapper, `agy` or `bwrap`, a signed-out `agy`, a refused or failed launch, a 429, the time limit (exit 124 or 660 s), any other non-zero exit, or an empty answer skips the seat.
Record `Neon skipped (<reason>)` in the report's Seats section, or on the run board for research and planning, and continue with the other seats.
Never retry the seat or extend the wait. The seat's absence never changes a verdict.

## Findings

Treat Neon findings like the findings of any panel seat: they go through the same selection and verification.
A Neon vote or finding alone never changes a verdict.
A Neon finding counts only at the severity that another seat or a verification reviewer from the [roster rule](roster.md#peak-window-rule) confirms.
For a high panel, use the selection read of [step 6](pipeline.md#6-select-findings).
For a final panel, give each Neon-only P0 or P1 to that reviewer in one selection read at step 8, before any return to step 7 and before step 9.
