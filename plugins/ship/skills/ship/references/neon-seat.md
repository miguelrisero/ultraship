# Neon seat

Gemini 4 Neon (`agy`, model `gemini-4-neon-xhigh`) is an optional extra seat. It runs only when it is available, and it never blocks a step.

## Roles

- High and final panels: one optional extra vote. The [panel](../../panel/SKILL.md) computes its quorum, required seats and verdict without it.
- Research: a second researcher on the same research brief, in parallel with each `ship:researcher--luna` dispatch. Merge its leads with Luna's answer.
- Planning: the last fallback after every planner in the plan class's chain is unavailable. A Neon plan goes through the same premises, falsifiers and plan review as any plan.

Neon is never a writer, a verifier (security, billing, tenant isolation or any other), the only reviewer, or a required seat. It never fills a missing seat.

## Run

Do steps 1 and 2 before the launch message.

1. Find the newest `~/.claude/plugins/cache/better-plugin/council/<version>` that contains `skills/council/references/optional-seat.md`. Use its `skills/council/scripts/agy-seat.sh` as `<wrapper>`.
   Skip the seat when no version qualifies.
2. Prepare the seat:
   - Write one brief file in the run scratch, under 128 KiB. It holds the step's brief and the role contract. Put the diff and other large inputs in readable files and name them in the brief.
   - Role contract for panels: the severity scale and verdict words in the [reviewer contract](../../../references/reviewer.md). For planning: the return list in the [planner](../../../agents/planner--opus.md) body, with slices and their tests, and premises and their falsifiers. For research: the return order in the [researcher](../../../agents/researcher--luna.md) body.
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

## Skip

A missing wrapper, `agy` or `bwrap`, a signed-out `agy`, a refused or failed launch, a 429, the time limit (exit 124 or 660 s), any other non-zero exit, or an empty answer skips the seat.
Record `Neon skipped (<reason>)` in the report's Seats section, or on the run board for research and planning, and continue with the other seats.
Never retry the seat or extend the wait. The seat's absence never changes a verdict.

## Findings

Treat Neon findings like the findings of any panel seat: they go through the same selection and verification.
A Neon vote or finding alone never changes a verdict.
A Neon finding counts only at the severity that another seat or `ship:reviewer--sol` confirms.
For a high panel, the `ship:reviewer--sol` confirmation is the selection read of [step 6](pipeline.md#6-select-findings).
For a final panel, give each Neon-only P0 or P1 to `ship:reviewer--sol` in one selection read at step 8, before any return to step 7 and before step 9.
