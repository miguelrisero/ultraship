# Neon seat

Gemini 4 Neon (`agy`, model `gemini-4-neon-xhigh`) is an optional extra seat. It runs only when it is available, and it never blocks a step.

## Roles

- High and final panels: one optional extra vote. The [panel](../../panel/SKILL.md) computes its quorum, required seats and verdict without it.
- Research: a second researcher on the same research brief, in parallel with each `ship:researcher--luna` dispatch. Merge its leads with Luna's answer.
- Planning: the last fallback after every planner in the plan class's chain is unavailable. A Neon plan goes through the same premises, falsifiers and plan review as any plan.
- Writing: the last fallback after every writer in the writer's chain is unavailable. Use the [writer route](#writer).

Neon is never a verifier (security, billing, tenant isolation or any other), the only reviewer, or a required seat. It never fills a missing seat.

## Run

Do steps 1 and 2 before the launch message.

1. Find the newest `~/.claude/plugins/cache/better-plugin/council/<version>` that contains `skills/council/references/optional-seat.md`. Use its `skills/council/scripts/agy-seat.sh` as `<wrapper>`.
   Skip the seat when no version qualifies.
2. Prepare the seat:
   - Write one brief file in the run scratch, under 128 KiB. It holds the step's brief and the role contract. Put the diff and other large inputs in readable files and name them in the brief.
   - Role contract for panels: the severity scale and verdict words in the [reviewer contract](../../../references/reviewer.md). For planning: the return list in the [planner](../../../references/planner.md) body, with slices and their tests, and premises and their falsifiers. For research: the return order in the [researcher](../../../references/researcher.md) body.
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

1. Write the writer brief to a file in the run scratch, under 128 KiB. Put every input the slice needs in it, because agy reads only inside the worktree.
   Tell the writer to run no shell command and to return a summary of each changed file.
2. Start the writer with Bash `run_in_background: true` from the worktree root:

   ```bash
   cd <worktree-root> && agy --mode accept-edits --model gemini-4-neon-xhigh --print-timeout 30m -p "$(cat <brief-file>)"
   ```

   `--mode accept-edits` lets agy read, write and edit files inside the current directory without asking. In `-p` mode agy refuses every path outside it and every shell command.
   Never add `--dangerously-skip-permissions`, `--add-dir`, a `--settings` permission rule or a saved allow rule.
3. The driver runs the format target and the slice's tests, reads `git status` and `git diff` in the worktree, and commits.
4. Output that starts with `jetski: no output produced` reports a refused tool; agy still exits 0. That output, a non-zero exit or the time limit ends the attempt.
   Record `Neon writer stopped (<reason>)` on the run board. Start a new attempt only with a brief that removes the cause; otherwise retain the slice as pending.

## Skip

A missing wrapper, `agy` or `bwrap`, a signed-out `agy`, a refused or failed launch, a 429, the time limit (exit 124 or 660 s), any other non-zero exit, or an empty answer skips the seat.
Record `Neon skipped (<reason>)` in the report's Seats section, or on the run board for research and planning, and continue with the other seats.
Never retry the seat or extend the wait. The seat's absence never changes a verdict.

## Findings

Treat Neon findings like the findings of any panel seat: they go through the same selection and verification.
A Neon vote or finding alone never changes a verdict.
A Neon finding counts only at the severity that another seat or `ship:reviewer--opus` confirms.
For a high panel, the `ship:reviewer--opus` confirmation is the selection read of [step 6](pipeline.md#6-select-findings).
For a final panel, give each Neon-only P0 or P1 to `ship:reviewer--opus` in one selection read at step 8, before any return to step 7 and before step 9.
