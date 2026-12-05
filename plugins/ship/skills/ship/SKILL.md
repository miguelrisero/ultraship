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
2. Use the base and head evidence in the [step 9 preflight](references/pipeline.md#9-push-and-pr) for the authorized draft CI push. Opening the draft needs PR authority. Required CI and independent review may follow the draft push. Require both before marking ready or merging.
3. Run isolated local tests within the brief and [execution admission](#execution-admission). Keep special-run GO requirements.
4. Rerun permitted CI on the lane's current head under the [babysit rules](../babysit/SKILL.md). Verify the new attempt.
5. Send `/merge` with merge authority when the PR is ready, required CI is green, and independent review covers the exact head. Complete the thread, browser, and other [merge gates](#completion-gate).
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

- Read [roster](references/roster.md) before the first dispatch. Use each scoped `ship:*` agent and leave the Agent `model` field unset.
- On an unavailable agent, dispatch the next agent in its fallback chain and record the substitution on the run board.
- If all admitted writer or planner seats are unavailable, retain the task as pending and report the missing seat.
- Code goes to `ship:writer--sol`, one slice at a time, in the assigned worktree. Continue an existing writer with SendMessage for fixes on its slice.
- Send broad research to `ship:researcher--opus`. Run the optional [Neon seat](references/neon-seat.md) in parallel with each `ship:researcher--luna` dispatch.
- Freeze one subject SHA per review step. Give every seat the same brief and keep sibling verdicts out of it.
- Send the full reviewer brief in the first message. Never ask for a readiness word first.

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
2. `bash "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/watch-checks.sh" <PR> 0 0` exits 0: every required check is green at that head. For ready status and `/merge`, apply [Babysit's queue check rule](../babysit/SKILL.md#one-round) only to checks that start after `/merge`. Require those checks before the actual merge.
3. An independent review covers that head, and every P0 and P1 finding is fixed or answered with evidence.
   Record each review result on the run board as it returns, with the actor and the exact head SHA it read. When the head moves past that SHA, review the new commits again.
   Require both [important planning](references/pipeline.md#important-planning) results only for important plans, including in light mode.
4. Every review thread is dispositioned: zero unresolved Better Review and human threads.
5. Every UI PR passes the [real-browser premerge gate](references/pipeline.md#ui-browser-gate); the default route requires the current pushed head and matching preview.
   Missing or failed browser evidence blocks merge. CI and review supply zero substitute browser evidence.
6. The [claim rows check](scripts/claim_rows.py) exits 0 on that head: save the PR body with `gh pr view <PR-URL> --json body --jq .body` to `<run-scratch>/claims/body.md` and each overflow claim comment body (§9 overflow claim rows, which keep the `row` cell) to its own file under `<run-scratch>/claims/`, run `python3 "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/claim_rows.py" --worktree <abs worktree> --head <head SHA> --body-file <run-scratch>/claims/body.md` with one more `--body-file` for each comment file, and re-run it after any push or body edit.
   A legacy inventory table without a `row` column produces an advisory finding; new inventories carry the `row` column.

### Explicit checks on an unprotected branch

The default completion route requires configured required contexts.
The CoC may approve a nonempty named check set for a branch that positively proves its unprotected state.
This explicit route satisfies condition 2 only when the named-check checker returns exit 0 on the approved pushed head.
Run the checker with the coordinator-approved policy file and its separately approved SHA256:

```bash
bash "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/watch-checks.sh" <PR> 0 0 --named-checks <absolute-policy.json> --approved-policy-sha256 <approved-sha256>
```

Keep the policy outside PR-controlled source.
Require the coordinator's approval of the digest through a separate trusted channel.
A policy payload supplies zero approval authority.
Use the exact policy fields `schema_version` (1), `repository_id`, `pr`, `base`, `head`, and `checks`.
Include exactly `workflow_id`, `workflow_path`, `workflow_blob_sha`, `check_name`, and `app_id` in each check.
Obtain the identities from approved repository evidence.
A push or rerun invalidates the receipt. Exit 4 means uncertainty and blocks completion.
Select this route explicitly; an ordinary checker failure grants zero opt-in authority.

Re-read `headRefOid` after verification. A changed head reopens the affected steps. Finish with the direct PR URL. Merge and production actions need their own authority.

## Proof after merge

Mutation proof runs after merge; the required real-browser UI check runs before merge and remains a merge gate.

- Send `/merge` within 30 minutes after all applicable pre-command gates pass. Keep the repository's merge rules and queue holds.
- Wait for the merge with one background `GH_WAIT_TIMEOUT=<the repository's documented merge-queue bound, else 3600> gh-wait merged <PR>` from [CI reads](references/ci-and-locks.md#github-quota). On exit 124, take one snapshot of the PR and its queue, and handle a queue rejection then.
- The repository's mutation CI runs the proof once at the merge commit within 24 hours of the merge. Post its record on the merged PR.
- A survivor's fix ships in a follow-up PR.

## Boundaries

A protected mutation row change follows the [lane-owned row route](../../agents/driver.md#lane-owned-row-route): an identical mutant edit and an independent not-weaker review at the exact head.

### Same-strength adaptations

The tool-only re-anchor uses the lane-owned route.
When the PR's own change removes, moves or rewrites a row's mutant site, the tool's `--adapt` route writes a CoC-approved new mutant, and any new designated test, from a frozen packet.
The `--adapt` route also covers a row whose designated test the PR deleted or renamed while the mutant re-anchors unchanged; the packet repeats the derived `old` and `new` and changes only `test` or `failure_contains`.
That route keeps the CoC decision, the independent not-weaker review at the exact head, exact-head anchor CI and the post-merge mutation proof.
When an adapted row's new mutant targets the new code, that row is the follow-up row for the new code; when a row is retired because the PR deletes its target code, the PR adds a separate row for the replacement code, or, when a frozen CoC decision lists the row under `retire_without_replacement`, states in the PR body that none exists, with the base file and line of the deleted code.
Apply the requirements below to manual edits.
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
