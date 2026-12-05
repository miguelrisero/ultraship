# Neon seat

Gemini 4 Neon (`agy`, model `gemini-4-neon-xhigh`) is an optional extra seat. It runs only when it is available, and it never blocks a step.

## Roles

- High and final panels: one optional extra vote. The [panel](../../panel/SKILL.md) computes its quorum, required seats and verdict without it.
- Research: a second researcher on the same research brief, in parallel with each `ship:researcher--luna` dispatch. Merge its leads with Luna's answer.
- Planning: the last fallback after every planner in the plan class's chain is unavailable. A Neon plan goes through the same premises, falsifiers and plan review as any plan.

Neon is never a writer, a verifier (security, billing, tenant isolation or any other), the only reviewer, or a required seat. It never fills a missing seat.

## Run

1. Find the newest installed wrapper: `~/.claude/plugins/cache/better-plugin/council/<version>/skills/council/scripts/agy-seat.sh` with the highest `<version>`.
   Skip the seat when none exists, or when the wrapper text does not contain `AGY_SEAT_TIMEOUT`, because that wrapper has no time limit.
2. Write the step's brief to a file in the run scratch. Give Neon the same brief and readable paths as the other seats of the step.
   Pass the brief only through this file: inline brief text runs its backtick spans as shell commands.
3. Start the seat with Bash `run_in_background: true`, in the same message as the other seats:

   ```bash
   AGY_SEAT_TIMEOUT=600 bash <wrapper> <workspace-root> <seat-dir> gemini-4-neon-xhigh "$(cat <brief-file>)" <readable paths...>
   ```

   Fill `<workspace-root>` and `<seat-dir>` as the council skill's `agy-seat.sh` route defines them, with a new empty `<seat-dir>` for each run.
   Pass resolved absolute paths. Leave out each path that the wrapper refuses under the council skill's rules.
4. Read the answer when the command exits.

## Skip

A missing wrapper, `agy` or `bwrap`, a signed-out `agy`, a 429, the time limit (exit 124), any other non-zero exit, or an empty answer skips the seat.
Record `Neon skipped (<reason>)` in the report's Seats section, or on the run board for research and planning, and continue with the other seats.
Never retry the seat or extend the wait. The seat's absence never changes a verdict.

## Findings

Treat Neon findings like the findings of any panel seat: they go through the same selection and verification.
A Neon vote or finding alone never changes a verdict.
A Neon P0 or P1 that no other seat reports changes work only after `ship:reviewer--sol` accepts it with evidence, as in [step 6](pipeline.md#6-select-findings).
