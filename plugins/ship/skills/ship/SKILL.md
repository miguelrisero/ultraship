---
name: ship
description: Ship a scoped engineering task through planned slices, frozen-SHA reviews, one fix batch, a CI-green pull request, and an exact-head completion gate. Invoke for an explicit /ship:ship request or a chief lane contract. Modes full (default), light, goal, help.
argument-hint: "[full|light|goal] <task> | help"
---

# Ship

Deliver the task in `$ARGUMENTS` to a ready-for-review pull request that passes the completion gate. An explicit `/ship:ship` request or a chief lane contract authorizes this workflow within the user's permissions.

## You may always

Act within the brief and your role. Keep all tool, hook, and action gates. Routine reads and admitted checks need no new GO.

1. Commit locally on the assigned branch when the brief grants commits, including before tests. Keep the required verification pending.
2. Push and open the PR only after an independent review passes at that head and the scoped local tests pass; CI runs the tests instead when the brief bans local runs or the test runs only in CI. Use the base and head evidence in the [step 9 preflight](references/pipeline.md#9-push-and-pr). Apply the same rule to every later push. Keep one open PR per lane unless the CoC grants more. Opening the PR needs PR authority.
3. Run isolated local tests within the brief and [execution admission](#execution-admission). Keep special-run GO requirements.
4. Rerun permitted CI on the lane's current head under the [babysit rules](../babysit/SKILL.md). Verify the new attempt.
5. For `merge.method=ready`, send no `/merge`. Stop at the [maintainer handoff](references/pr-state.md#customer-readiness). For other methods, send `/merge` with merge authority when the PR is ready, required CI is green, and independent review covers the exact head. Complete the thread, browser, and other [merge gates](#completion-gate).
6. Ask your superior for permission at any time. Retry a refused command only under [the refusal rule](references/owner-decisions.md#loaded-instructions-and-refusals). Continue independent work.

## Only the owner

Apply `owner-decisions:owner-decisions` through the [policy lookup and hold rules](references/owner-decisions.md#only-the-owner). Use the [decision delivery route](references/owner-decisions.md#register-and-continue).

## Arguments

Consume leading `full`, `light`, and `goal` tokens. The rest is the task, verbatim.

| Input | Result |
|---|---|
| `<task>` or `full <task>` | All 13 steps in [pipeline](references/pipeline.md) |
| `light [<task>]` | Steps 1, 3, 5, 7, 9, 10, 12. Without a task, use the chief lane contract or the latest clear task in the chat |
| `goal [light] <task>` | Print the `/goal` block from [goal](references/goal.md) and stop |
| `help` | Print this table and stop |

Empty input asks for a task. Freeze scope and success checks before any code is written.

## Roles

The session that runs this skill is the driver. It plans, dispatches, records, and ships. Writers write code.
Apply the [site binding](references/owner-decisions.md#site-binding) before full or light work and every dispatch. Skip discovery for help and goal printing.

Use granted authority in the same turn.
Stop a step for a failed check, a hard rule, an owner refusal, a missing special-run GO, or an owner-only item.
An unverified detail that no rule names is not a stop: name it in one line and continue. A rule that names a missing receipt or evidence still stops its step.
End each turn with a forward action: a writer dispatch, a commit, a push, a PR update, or a merge. A board edit alone is not progress.
After a context compaction, re-read the active plan and run board before the next action; never guess dropped state.
In a status message, never restate standing holds; send what changed, what it means, and the next action. Briefs still carry their required restrictions.

Read [owner decisions](references/owner-decisions.md) before dispatch. Apply its chief-managed CoC delivery contract when a chief owns the run.
Apply its [helper standing request](references/owner-decisions.md#helper-standing-request) contract before helper creation.
Never use BetterCoding `send_workspace_message`, `run_session_prompt`, or simulated user input for peer coordination.
Apply [scoped owner event verification](references/owner-decisions.md#scoped-owner-event-verification) only as the named lane's brief-level exception to its Input call ban.

- Select each seat and its fallbacks with the [roster rule](references/roster.md#peak-window-rule).
- Dispatch one writer per slice in the assigned worktree. Continue a writer with SendMessage for fixes on its slice within its cache life after its last turn (1 hour for `writer--fable52`, else 5 minutes); later, a fresh writer with the slice, head SHA, findings and files costs less than a resume, which rewrites its whole cached history.
- Apply the [Neon research route](references/neon-seat.md#roles) for broad research.
- Freeze one subject SHA per review step. Give every seat the same brief and keep sibling verdicts out of it.
- Record each review result on the run board with the actor and exact SHA it read.
- Send the full reviewer brief in the first message. Never ask for a readiness word first.
- Run a [helper stall watch](references/ci-and-locks.md#helper-stall-watch) for each running background helper.
- Close every helper you start under [Helper close](references/ci-and-locks.md#helper-close).

## Execution admission

Apply [execution admission and cleanup](../../references/writer.md#execution-admission-and-cleanup) to each run and inherited brief.
Review every script that is not read-only before it runs.

## Dispatch boundary

Every chief, lane, and ship brief contains zero copied mutation-check, anchor-check, or selector execution commands from repository documents or TOML headers.
Before dispatch, inspect every brief for `DRY=1`, `--dry-run`, `check_mutation_anchors`, and `select_rows`.
Remove execution instructions containing those literals; keep the prohibition in words only.
Mutation checks, anchor checks and selectors run only in the repository's mutation CI at the frozen head; briefs never carry their commands.
Preserve the D1160 boundary.
D6575, 2026-10-29: CoC coordination direction, separate from actual owner receipts.

## Completion gate

All conditions must hold on the current pushed head SHA:

1. The head is pushed and the working tree is clean.
2. `bash "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/watch-checks.sh" <PR> 0 0` exits 0 and its `head <SHA>` line names that head: every required check is green at that head. For ready status and `/merge`, apply [Babysit's queue check rule](../babysit/SKILL.md#one-round) only to checks that start after `/merge`. Require those checks before the actual merge.
3. The independent [completion-gate review](#completion-gate-review) covers that head, including in light mode.
   Require the not-weaker row review when the PR changes a mutation row.
   Fix every P0 and P1 finding or answer it with evidence.
   Require both [important planning](references/pipeline.md#important-planning) results only for important plans, including in light mode.
4. Every review thread is dispositioned: zero unresolved Better Review and human threads.
5. Every UI PR passes the [real-browser premerge gate](references/pipeline.md#ui-browser-gate); the default route requires the current pushed head and matching preview.
   Missing or failed browser evidence blocks merge. CI and review supply zero substitute browser evidence.
6. The [claim rows check](scripts/claim_rows.py) exits 0 on that head: save the PR body with `gh pr view <PR-URL> --json body --jq .body` to `<run-scratch>/claims/body.md` and each overflow claim comment body (§9 overflow claim rows, which keep the `row` cell) to its own file under `<run-scratch>/claims/`, run `git -C <abs worktree> fetch origin main`, then run `python3 "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/claim_rows.py" --worktree <abs worktree> --head <head SHA> --body-file <run-scratch>/claims/body.md` with one more `--body-file` for each comment file, and re-run it after any push or body edit.
   A legacy inventory table without a `row` column produces an advisory finding; new inventories carry the `row` column.
7. When the [review passes trigger](references/pipeline.md#5-review-passes) applies, the PR's newest ledger comment has a row for each of the five passes.
   Passes 1–4 have status `ran`, and pass 5 has its fixed not-run row. An `incomplete` or `not-run` row for passes 1–4 blocks merge.
   Only exception: pass 1 is the fixed row `not-run - Better Review not installed on <repo>` when the repository had no `better-review/review` check on any PR in the last 30 days. Where Better Review is installed, a `not-run` pass 1 still blocks merge.
   Its last line names the current head with zero unread units or only the last fix commit unread.

For `merge.method=ready`, include [Babysit's Done evidence](../babysit/SKILL.md#done) and run [customer readiness](references/pr-state.md#customer-readiness) once after verification.
This rule covers full and light runs. Report only the successful handoff: `pull request ready`, URL, SHA and customer maintainer action.
Hold on failure. Reopen affected checks on head or site movement. Stop before any merge command, merge wait or post-merge work.

For other methods, re-read `headRefOid` after verification. A changed head reopens the affected steps. Finish with the direct PR URL. Merge and production actions need their own authority.

### Completion-gate review

Check the run board for a `completion-gate` review of the exact current pushed head.
If that head lacks an `approve` verdict, dispatch an independent reviewer from the [completion-gate chain](references/roster.md#peak-window-rule) when a seat is available.
After a `block`, record evidence on the run board that fixes or refutes each finding, then dispatch the review again on the same head with that evidence in the brief.
Set the brief's review role to `completion-gate` and include the exact pushed head SHA.
Give the reviewer the PR diff at that SHA.
Ask for an `approve` or `block` decision with the review report when the reviewer covers the full scope.
Apply the [reviewer search rules](references/pipeline.md#reviewer-search-rules) and [security review triage](references/pipeline.md#security-review-triage) to the brief.
Record the `completion-gate` role, agent type and ID, exact head SHA, and verdict on the run board.
Record `approve` or `block` as a verdict only when the reviewer covers the full scope and gives a decision on the head.
Record a missing verdict, provider error, or timeout as an incomplete attempt without a verdict.
Dispatch again on the same head when a seat is available after an incomplete attempt.
Keep all refusal and retry rules in force.
Require an `approve` verdict before merge. A slice review never satisfies this gate, even at the same SHA.
Repeat the completion-gate review after the pushed head changes.

## Proof after merge

Mutation proof runs after merge; the required real-browser UI check runs before merge and remains a merge gate.

- For methods other than `merge.method=ready`, send `/merge` within 30 minutes after all applicable pre-command gates pass. Keep the repository's merge rules and queue holds.
- For methods other than `merge.method=ready`, wait for the merge with one background `GH_WAIT_TIMEOUT=<the repository's documented merge-queue bound, else 3600> gh-wait merged <PR>` from [CI reads](references/ci-and-locks.md#github-quota). On exit 124, take one snapshot of the PR and its queue, and handle a queue rejection then.
- The repository's mutation CI runs the proof once at the merge commit within 24 hours of the merge. Post its record on the merged PR.
- A survivor's fix ships in a follow-up PR.

## Boundaries

A protected mutation row change follows the [lane-owned row route](../../agents/driver.md#lane-owned-row-route): a re-anchor keeps an identical mutant, and every change gets an independent not-weaker review at the exact head.

### Same-strength adaptations

The tool-only re-anchor uses the lane-owned route.
When the PR removes, moves or rewrites a row's mutant site, or a change makes the old mutant crash at an unchanged site, the tool's `--adapt` route writes a CoC-approved new mutant, and any new designated test, from a frozen packet.
The `--adapt` route also covers a row whose designated test the PR deleted or renamed, or whose claim the PR changed, while the mutant re-anchors unchanged; the packet repeats the derived `old` and `new` and changes only `test`, `failure_contains` or `claim`.
A `claim` change needs the frozen not-weaker review in the packet, and that review names the old and new claim.
That route keeps the CoC decision, the independent not-weaker review at the exact head, exact-head anchor CI and the post-merge mutation proof.
When an adapted row's new mutant targets the new code, that row is the follow-up row for the new code; when a row is retired because the PR deletes its target code, the PR adds a separate row for the replacement code, or, when a frozen CoC decision lists the row under `retire_without_replacement`, states in the PR body that none exists, with the base file and line of the deleted code.
Apply the requirements below to manual edits outside the lane-owned row route.
The same-strength route requires exact written CoC approval citing an already applicable verified owner-authority route.
Existing independent council/Chief same-guarantee routes and owner-event grants remain unchanged and independently usable.
Owner provenance follows the applicable loaded route; a CoC message alone supplies zero owner consent.
For the same-strength route, approval names the exact files, rows or entries, permitted fields, replacement bytes, reason, approver, approval time, and evidence identity.
For the same-strength route, the CoC reviews evidence that the adaptation preserves or strengthens the same guarantee; missing or changed evidence blocks the edit.
Preserve designated tests, pins, operators, and unrelated fields outside the exact approved permitted fields.
Higher-priority instructions, owner provenance, effective refusals, protected holds, and tool denials remain binding; this rule overrides none of them.
This rule grants zero protected reads, TOML search/parse, anchor extraction, execution, or writer publication authority.
Dry-run proof and new-head CI remain under separate applicable admission.
Drivers prepare same-strength evidence; writers verify it before any separately permitted exact edit.

### General routes and boundaries

Prepare evidence and exact scope under [Task-specific test adaptations](references/owner-decisions.md#task-specific-test-adaptations); designate that owner-event route explicitly.
Apply [Loaded instructions and refusals](references/owner-decisions.md#loaded-instructions-and-refusals); preserve applicable higher-priority instructions and existing holds.

Preserve validation, authorization, tenant isolation, atomicity, and logging. Honor permission denials. Skip hook bypasses and force-pushes without explicit user authority. Keep scratch files outside lane worktrees and version control.
