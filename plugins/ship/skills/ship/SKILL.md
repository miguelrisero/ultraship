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
2. Push the lane's own feature branch for draft CI with push authority and the [step 9 preflight](references/pipeline.md#9-push-and-pr). Opening the draft needs PR authority. Required CI and independent review may follow the draft push. Require both before marking ready or merging.
3. Run isolated local tests within the brief and [execution admission](#execution-admission). Keep special-run GO requirements.
4. Rerun permitted CI on the lane's current head under the [babysit rules](../babysit/SKILL.md). Verify the new attempt.
5. Send `/merge` with merge authority when the PR is ready, required CI is green, and independent review covers the exact head. Complete the thread, browser, and other [merge gates](#completion-gate).
6. Ask your superior for permission at any time. Retry a refused command only under [the refusal rule](references/owner-decisions.md#loaded-instructions-and-refusals). Continue independent work.

## Only the owner

Apply `owner-decisions:owner-decisions` through the [policy lookup and hold rules](references/owner-decisions.md#only-the-owner).
Route decisions through the CoC, or the designated driver in standalone Ship.
Keep product, billing, security policy, and major architecture scope holds. Keep live authority separate.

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

Use granted authority in the same turn. Routine reads, read-only scripts, admitted checks, lint, and typecheck need no new GO or receipt.
Keep a refused step pending under [Loaded instructions and refusals](references/owner-decisions.md#loaded-instructions-and-refusals). Continue independent work.
Stop a step for a failed check, a hard rule, an owner refusal, a missing special-run GO, or an owner-only item.
An unverified detail that no rule names is not a stop: name it in one line and continue. A rule that names a missing receipt or evidence still stops its step.
End each turn with a forward action: a writer dispatch, a commit, a push, a PR update, or a merge. A board edit alone is not progress.
After a context compaction, re-read the active plan and run board before the next action; never guess dropped state.
In a status message, never restate standing holds; send what changed, what it means, and the next action. Briefs still carry their required restrictions.
Bad: "Bridge admission remains held; execution credit stays zero." Good: "Tests pass at 1a2b3c4. I push and open the PR now."

Read [owner decisions](references/owner-decisions.md) before dispatch. Apply its chief-managed CoC delivery contract when a chief owns the run.
Apply its [helper standing request](references/owner-decisions.md#helper-standing-request) contract before helper creation.
Carry the `Owner helper request` field and retained restrictions through every driver and child brief.
Copy that contract into every child, timer, and recovery brief, including retries and replacements.
Use native `SendMessage` or the native agent channel for peers; a child without the tool returns reports to its parent for relay.
Never use BetterCoding `send_workspace_message`, `run_session_prompt`, or simulated user input for peer coordination.
Batch actionable and terminal reports; keep unchanged routine reports silent.
For chief-managed work, only the CoC publishes canonical owner decisions and results in CoC workspace Inputs; chief-local Inputs never satisfy delivery.
Preserve actual owner Input event delivery and the canonical CoC Input ID → exact owner answer event → continuing driver → result Input receipt.

Apply [scoped owner event verification](references/owner-decisions.md#scoped-owner-event-verification) only as the named lane's brief-level exception to its Input call ban.
Preserve every other Input ban, reviewer MCP denial, and independent hook and tool restriction.

- Read [roster](references/roster.md) before the first dispatch. Use each scoped `ship:*` agent and leave the Agent `model` field unset. A hook denies overrides.
- On an unavailable agent, dispatch the next agent in its fallback chain and record the substitution on the run board.
- If all admitted writer or planner seats are unavailable, retain the task as pending and report the missing seat.
- Code goes to `ship:writer--sol`, one slice at a time, in the assigned worktree. Continue an existing writer with SendMessage for fixes on its slice.
- Writers never push, run `/merge` or `gh pr merge`, deploy, publish, or release; commit grants permit local base-branch merges into their own lane branch.
- Start normal plans with `ship:planner--opus`. Follow the normal planner chain in the roster.
- Start important and P0 plans with `ship:planner--fable52`. Follow the important planner chain in the roster.
- Apply the [important planning gate](references/pipeline.md#important-planning) only to important plans, in either mode.
- Send broad research to `ship:researcher--luna`.
- Freeze one subject SHA per review step. Give every seat the same brief and keep sibling verdicts out of it.
- Send the full reviewer brief in the first message. Never ask for a readiness word first.

## Execution admission

Apply [execution admission and cleanup](../../agents/writer--sol.md#execution-admission-and-cleanup) to each run and inherited brief.
Ordinary touched-file pytest and vitest use automatic slot admission without a per-run CoC GO.
Keep GO for mutation batteries, timing runs, shared-database runs, and separately controlled paid runs.
Run a read-only helper script at once. Review every other script before it runs. Never rewrite or replay a denied operation to bypass its refusal.
The CoC can always issue a GO within existing authority when a lane or chief is stuck.

## Dispatch boundary

Every chief, lane, and ship brief contains zero copied mutation-check, anchor-check, or selector execution commands from repository documents or TOML headers.
Before dispatch, inspect every brief for `DRY=1`, `--dry-run`, `check_mutation_anchors`, and `select_rows`.
Remove execution instructions containing those literals; keep the prohibition in words only.
The admitted battery STATIC part runs mutation checks, anchor checks, and selectors at the frozen head after GO.
Preserve the host GO requirement and D1160 boundary.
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
   This includes dashboard `frontend/app/**`, UI-affecting frontend design-package changes, and marketing UI through its existing Vercel preview route.
   Only when preview sign-in requires secret handling, accept qualified local real-browser evidence under the pipeline's conditional local route.
   Require the same exact pushed head, Chromium interaction, synthetic isolation, safe screenshot evidence, and post-check head equality on that route.
   Local evidence qualifies only for behavior faithfully reproduced by the local stack.
   Preview/deployment/config-dependent behavior retains its preview-proof hold when appropriate preview proof is unavailable.
   Preserve every credential refusal and user/project rule on both routes.
   Missing or failed browser evidence blocks merge. CI and review supply zero substitute browser evidence.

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
Use schema version 1 with exactly these fields:

```json
{
  "schema_version": 1,
  "repository_id": 17,
  "pr": 7,
  "base": "main",
  "head": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "checks": [{
    "workflow_id": 23,
    "workflow_path": ".github/workflows/validate.yml",
    "workflow_blob_sha": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "check_name": "validate",
    "app_id": 31
  }]
}
```

These values illustrate the schema; obtain actual identities from approved repository evidence.
Require numeric repository, PR, workflow and App IDs, the full approved head, and each exact workflow path, blob and check name.
Keep `checks` nonempty and unique.
The route forbids ignore settings, unknown fields and unknown schema versions.
It requires branch `protected=false`, the structured classic `Branch not protected` 404, and completely empty branch rules.
Every collection requires complete pagination within its original API origin and endpoint.
The checker selects the latest matching same-repository `pull_request` run and its latest attempt.
It binds the job through its check-run URL, suite, App, name and head.
Both the job and workflow must complete successfully; skipped and neutral conclusions fail.
Before success, it rechecks protection, the latest run and attempt, and the PR head.
A push or rerun invalidates the receipt.
Exit 1 means unsuccessful evidence; exits 2 and 3 retain the start and overall timeout meanings.
Exit 4 means uncertainty and blocks completion.
Keep the 600-second start, 5400-second overall and 300-second polling defaults.
Select this route explicitly; an ordinary checker failure grants zero opt-in authority.
Source delivery grants zero installation, runtime adoption, historical PASS or affected-retry authority.
Preserve every earlier formal outcome and effective refusal.

Re-read `headRefOid` after verification. A changed head reopens the affected steps. Finish with the direct PR URL. Merge and production actions need their own authority.

## Proof after merge

Mutation proof runs after merge (owner decision, 2026-10-31: merge on green CI and review; the mutation proof runs after the merge).
The required real-browser UI check runs before merge and remains a merge gate.

- The merge gate requires green CI on the head, an independent review, every review thread dispositioned, and applicable real-browser UI proof.
- Send `/merge` within 30 minutes after all applicable pre-command gates pass. Keep the repository's merge rules and queue holds.
- Apply [Babysit's queue check rule](../babysit/SKILL.md#one-round) to checks that start only after `/merge`. Keep those checks required before the actual merge.
- Run the proof once at the merge commit within 24 hours of the merge. Post its record on the merged PR.
- A survivor's fix ships in a follow-up PR.

## Boundaries

A writer never deletes, skips or weakens a test or assertion to make a check pass, unless its brief names that test change.
A protected mutation row change follows the [lane-owned row route](../../agents/driver.md#lane-owned-row-route): an identical mutant edit and an independent not-weaker review at the exact head.

### Same-strength adaptations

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
