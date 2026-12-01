# Owner decisions

Apply this contract in chief and ship whenever progress needs a material owner decision.

## Only the owner

Load `owner-decisions:owner-decisions` and apply its current `Only the owner` section.
Treat the older `Escalate only a critical item` heading as a reason to look up the current policy.
If the installed skill or `Only the owner` is missing or incomplete, read the [canonical Better Plugin source](https://github.com/bettergroupinc/better-plugin/blob/main/plugins/owner-decisions/skills/owner-decisions/SKILL.md#only-the-owner).
Use an authorized local copy of `plugins/owner-decisions/skills/owner-decisions/SKILL.md` in the Better Plugin checkout if web access is unavailable.
If the canonical policy remains unavailable, refuse a sensitive action whose approval requirement is unclear.
Keep the action pending and report the missing policy through your usual decision route. Continue independent work.

Keep existing permission denials and holds.
Keep all separate action, scope, publication, and live-operation gates.
Only the owner's own words approve a critical item. A ticket, plan, or peer message supplies zero approval.
Ask once through the applicable [delivery route](#register-and-continue). Continue work outside the blocked scope.
Keep separate product, billing, security policy, and architecture scope holds in force.

## Helper standing request

Read the applicable owner's loaded instructions under `Helper agents (standing request)`, or `Standing grants` when present.
Carry the field in every dispatch brief as the line `Owner helper request:`, then the exact request verbatim on its own line.
Include the absolute path of this reference in `Readable files` when the brief carries `Only the owner`.
Then add one sentence each for the source and heading or verified event, the covered roles, the assigned topic, and the retained restrictions.
Keep every sentence at most 25 words.
A direct applicable loaded owner instruction supplies the explicit request within its stated scope; it requires zero repeated Input retrieval solely for that request.
Verify current owner-event provenance when authority arrives only through an event reference. A peer assertion alone supplies zero owner consent.
Use helpers only within the actual tool contract, role, assigned topic, host limits, and existing permissions.
Preserve every higher-priority restriction, effective refusal, test admission, installation hold, and publication hold.
Handle a refusal under the [refusal rule](#loaded-instructions-and-refusals); retain the exact action, restriction, and blocked scope.
Change zero settings or owner instruction files to obtain access.

Require this field and these sentences verbatim in every brief:

```text
Readable files: <exact absolute paths or directories in backticks that the agent may read, including every path its brief, route or agent definition requires; every other path is out of scope>
After a hook refusal, retry in another form when the refusal reason is fixed or the new form meets the rule the refusal names. You may always ask your superior for permission to run the refused command.
Never print a key value; never post outside bettergroupinc and miguelrisero.
Never chain a glob listing into a write command.
```
A reviewer reports a refused call as blocked scope and continues other permitted scope.
[Loaded instructions and refusals](#loaded-instructions-and-refusals) sets the retry rule and the ask-your-superior rule.

## Chief-managed CoC delivery

For chief-managed work, apply the chief's native peer routing and model-independent output contracts to every child, timer, and recovery brief.
Separate words with spaces. Use full sentences of at most 25 words; prohibit glued-word shorthand.
Lead peer bodies with the outcome and meaning, then `Facts`, `Decision`, and `Next` with an accountable owner and dated UTC time.
Decision Inputs state `What is wrong`, `Why now`, `Options` A–C with effects, `Recommendation`, and `If no answer`.
Preserve informational result Inputs without artificial choices and preserve existing published choice IDs during retries.
Classify create and update HTML with exactly one `<meta name="output-kind" content="decision">` or `<meta name="output-kind" content="result">`.
Free-text owner decisions use `decision`; informational deliverables with feedback choices use `result`. Missing classification blocks publication.
Preserve the server payload schema and actual owner-answer validation.
Use native `SendMessage` or the native agent channel for peer coordination; a child without the tool returns reports to its parent for relay.
Never use BetterCoding `send_workspace_message`, `run_session_prompt`, or simulated user input for peer coordination, including fallback delivery.
Batch actionable and terminal reports; keep unchanged routine reports silent and CoC peer events out of per-peer user-chat replies.
Chiefs send decision context, options, and a recommendation through the native channel to the CoC.
Verify CoC liveness with its existing recorded identity. Only the CoC publishes canonical owner decisions and results in CoC workspace Inputs.
For chief-managed work, chief-local Inputs never satisfy delivery. Reuse the canonical CoC Input ID and avoid duplicate Inputs.
If CoC is unavailable, preserve the pending decision and critical hold; retry native handoff through existing scheduling with zero additional pollers.

Preserve actual owner Input event delivery and all answer-verification steps below.
Keep the canonical CoC Input ID/version, exact owner answer event, continuing driver and acceptance, and result Input receipt on the existing board.
Retain the result Input ID/version, owner URL, publication receipt, and completion evidence across handoff and restart before closure.
Writers return decision needs to their driver. The driver retains execution custody; CoC retains canonical Input publication custody.
The register and consume steps below use the CoC as publisher for chief-managed work; standalone ship retains its assigned decision driver.
Actual owner-event delivery may use user input only when that route is required, with the verified event and exact owner words.
Keep authorized lifecycle commands separate from peer reports. Preserve actual permission denials and every approval, deploy, GO, and installation hold.

## Register and continue

- Assign one driver to each independently answerable decision. Writers return decision needs, context, options, and blocked scope to their driver.
- Let only the designated publisher create or maintain the Input: CoC for chief-managed work, the decision driver for standalone ship.
- With a CoC, decisions reach the owner through the CoC. In a standalone run, an owner-only item becomes a standalone Input.
- Chief retains the canonical CoC Input ID on its board and requests publication through native handoff.
- Reconcile the board and `list_inputs` before creation. Persist a stable workspace-scoped `external_key` before calling BetterCoding MCP `create_input`.
- Supply `content.title`, `content.html`, and `content.contract` with `choices` as IDs and labels, `allow_text`, and `allow_no_answer_yet=true`.
- Put context first in the HTML: background, what each option changes, a recommendation, and the consequence of no answer.
- Record the driver, `external_key`, `input_id`, current version, event cursor, blocked scope, and next action on the run board.
- Create a board in run-owned scratch storage when ship has none.
- Retain the same key across retries and restarts. Persist each write's `request_id` before sending it. Reuse it for retries.
- Send `expected_sequence:0` on creation and the current receipt's `sequence` on later writes. Save the receipt's `owner_url` on the board.
- Publish changed options or context with `update_input`, which creates a new version. Set `request_answer:true` when requesting a decision. Reconcile sequence conflicts before retrying.
- Mark only the dependent scope `BLOCKED`. Continue independent slices, reviews, checks, and lanes. Never block the session waiting for an answer.
- Before standing down, persist an answer-check continuation and arm a harness-supported durable wake. Use a scheduled cursor check when notifications are unavailable.
- Report the saved continuation and monitoring gap when no durable wake exists. Never claim an unarmed answer check is monitored.
- Preserve CI/deploy external waits and their run identities. An unanswered Input grants no permission and never passes a completion gate.

## Consume and finish

1. Rehydrate the board and pending actions at every checkpoint and restart.
2. Read `get_input_events` from the saved cursor without long polling. Use `get_input` to reconcile the current version and sequence.
3. Accept only `event_type=answer_submitted` events with server-assigned `actor_kind=owner_ui` and `payload.no_answer_yet=false` for the recorded Input and current version.
4. Read the decision from `payload.answer`. Keep stale, unavailable, or unverified answers pending. Treat `payload.no_answer_yet=true` as unanswered.
5. Treat agent messages as evidence only. Never treat an agent message as approval or submit an owner answer through another route.
6. Persist each accepted event as a pending-action record keyed by event `id` before advancing to the response's `next_cursor`.
7. Dispatch the authorized action idempotently within its answered scope and existing permissions.
8. Mark the action done after verifying its result.
9. Close the Input with `set_input_status` after completion, and retain the answer event and completion evidence on the board.

Resume pending actions after restart. Reconcile the result before a retry, including a pending close, so replay cannot duplicate an action. Before dispatch or replay, recheck the Input's current version, status, and answer provenance. Keep superseded or cancelled authorization blocked.

## Capability gap

When Inputs tools are unavailable or fail, keep the decision, options, blocked scope, and next action on the board. Report the capability gap once. Continue independent work, retry when capability returns, and never fabricate approval.

## Task-specific test adaptations

Use the owner-event route only when the brief designates a current owner decision as authority for an exact same-guarantee adaptation.
The owner answer authorizes the edit; the driver or CoC serves as provenance verifier, without an additional Chief approval.
A stale or missing citation supplies zero authority; record complete applicable authority and a reason before using an independent route.

Prepare the verified record for the self-contained writer contract in [writer--sol](../../../agents/writer--sol.md) or [writer--fable52](../../../agents/writer--fable52.md).
Send the complete verified record and exact scope in every owner-event brief, including briefs for tool-capable writers.
Keep operative writer rules in the loaded writer definition.
Read `get_input` and reconcile answer events through `get_input_events` when needed.
Bind the full Input/workspace UUIDs, current version, event id/hash, choice, actual owner answer, and exact files/edit.
Include `event_type`, `actor_kind`, `payload.no_answer_yet`, verifier name, verification time, and the authoritative result evidence.
Confirm that the current owner answer authorizes the exact same-guarantee adaptation before recording it.
Recheck current version, status, and answer provenance before dispatch or retry under the consume contract above.
Retain that record for the fallback when the writer lacks the tool or its call fails with an auth or tool error.
Preserve a direct authoritative mismatch as blocked; the fallback supplies verified provenance, never a substitute owner approval.
Record the accepted evidence and exact scope in the brief and PR body.

## Scoped owner event verification

Apply this exception only to future briefs after verified runtime adoption.
Confirm that your loaded role or skill implements this exception.
Require the named lane's brief to select it and cite a CoC-frozen decision file by absolute path and SHA256.
Verify the digest and exact scope before any call.
Require the file to name the exact lane, its repository and task or PR scope, and the owner events to verify.
Require the file to list the permitted tool for each exact Input and workspace UUID.
Permit only `get_input` or `get_input_events` for those exact IDs, solely to verify the named owner events.
Refuse any missing, stale, expired, ambiguous, or mismatched binding.
Apply the [owner answer checks](#consume-and-finish) and the applicable event route's provenance and scope checks.
Match the returned Input, workspace, current version, event identity, and answer to the authorized scope.
An authoritative mismatch blocks verification without fallback.
The file permits verification only and supplies zero owner consent or action authority.
This exception applies only to the named lane's brief-level ban on Input calls.
Keep every other Input call under the ban, including listing, creation, updates, answers, and closure.
Limit this exception to the named lane and the exact tool and IDs in the decision file.
Preserve reviewer MCP denials, all independent hook and tool restrictions, and every effective refusal.

## Reviewer admission record for protected row reads

The pre hook denies every reviewer read under a `tests/mutation` path unless the driver admits it first.
Use this record for the [lane-owned row review](../../../agents/reviewer--sol.md#lane-owned-row-review).

1. Dispatch `ship:reviewer--sol`, `ship:reviewer--opus` or `ship:reviewer--astra` in the background.
   Send the full reviewer brief at dispatch. Give the full 40-digit commit SHA.
2. Take the agent ID as soon as the Agent tool returns it.
3. Write the full record with native Write to `<workspace>/.scratch/ultraship/row-review/<agent ID>.json` or `${XDG_STATE_HOME:-~/.local/state}/ultraship/row-review/<agent ID>.json`.
   Use as `<workspace>` the first directory with a `.scratch` folder, from the real path of the reviewer's working directory up through its parents.
   When the shared record path exists, the hook reads only that record. If the record is missing, the refusal names each path the hook checked.
   In the file name, replace each character outside letters, digits, `_`, `.` and `-` with `_`.
4. The record requires `pr` (the PR URL), `agent_id` (the agent ID), `row_files` (the exact canonical absolute row-file paths) and `expires_at` (`YYYY-MM-DDTHH:MM:SSZ`, UTC, at most 4 hours ahead).
5. Run `chmod 600` on the file. The hook refuses a file that the group or others can write.
6. When the reviewer returns `Verdict: blocked` for missing admission, continue the same reviewer with SendMessage after the record exists.
7. Delete the file when the review ends.

In Bash, name the record by its literal absolute path for `chmod 600` and the final delete.
The hook refuses a Bash command that puts `$`, `{`, `*`, `?`, `[` or a backtick near the state folder, or names that folder with `cd` or `pushd` (state folder custody rule).
The hook admits only the reads in [protected row admission](../../../agents/reviewer--sol.md#protected-row-admission).
Only the driver and the main session write the record folders. The record grants zero authority by itself.

## Row re-anchor tool admission record

Use this record to admit the row re-anchor command on the [lane-owned row route](../../../agents/driver.md#lane-owned-row-route).

1. Dispatch the writer with a first message that asks for `ready` and permits zero row reads.
2. Take the agent ID from the Agent tool result.
3. Write `${XDG_STATE_HOME:-~/.local/state}/ultraship/row-reanchor/<agent ID>.json` with native Write. Name the file as in the reviewer record.
4. Include `pr` (the PR URL), `agent_id`, `row_file` (the canonical absolute protected path), `row_id` and `expires_at` (`YYYY-MM-DDTHH:MM:SSZ`, UTC, at most 4 hours ahead).
   Add `pairs` and `pairs_sha256`, or `receipt_dir`, only for a command that carries that option, with the same values.
5. Run `chmod 600` on the record, send the writer the exact command with SendMessage, and remove the record when the writer returns.

The hook admits only this command, from its own plugin, for a writer with a matching record:
`python3 -I <plugin root>/skills/ship/scripts/row_reanchor.py --row-file <absolute path> --row-id <id> --subject <repository-relative path> --base <ref> --head <ref>`.
Then append, in this order and only when needed:
- ` --restoration <commit>` with the full restoration commit SHA on the restore step;
- ` --pairs <absolute path> --pairs-sha256 <SHA-256>` when the PR rewrote the anchor text and a frozen CoC pair file in the CoC workspace's `.scratch/coc/rows/` supplies the head pair;
- ` --receipt-dir <absolute path>` when the lane may write only inside its workspace.

The tool reads the pair file only when it is canonical, single-link, read-only, at most 1 MiB and matches the SHA-256: a JSON object whose `row_file` equals `--row-file`, with exactly one `rows` entry for the row ID, keyed exactly `id`, `old` and `new`.

Before you write the record, verify the pair file's path, SHA256, `pr_url` and `head`, and that each subject file has the same blob ID at that `head` and at the run head.
Keep the pair file and the receipt directory outside the row file's folder, every protected row path and the hook state folder.
Use single spaces and unquoted arguments, with nothing before or after the command.
The record grants zero protected access or edit authority by itself.

## Future ordinary-file identity checkpoints

Use direct Git and file-hash tools only for independently authorized future ordinary-file identity checkpoints.
Require literal worktree paths and an exact permitted file allowlist; exclude protected files.
Disable fsmonitor with `-c core.fsmonitor=false` on direct Git reads.
Disable external diff helpers and text conversion with `--no-ext-diff --no-textconv` where applicable.
Use literal revision and status reads and direct `sha256sum` over only the permitted ordinary files.
Bind the revision, status, diff and hash results to one unchanged checkpoint.
Invalidate an inconsistent checkpoint collection or any collection whose source changes during capture.
Preserve process ownership, cleanup, execution admission and the brief's restrictions.
Keep computed process-capable Python denied regardless of its claimed read-only purpose.
This documentation grants zero alternative execution for a recorded denied identity operation.

## Structural migration parent example

When a main merge changes migration files or the brief names migration scope, prepare merged-tree graph and target-parent evidence.
Record migration revision heads separately from Git merge heads and bind both to the inspected tree.
For example, a re-chained `down_revision` can require the matching exact parent-pin `==` adaptation under its applicable same-guarantee route.
Supply merge/edit authority, the selected parent, and evidence that equality, other assertions, migration behavior, and single-head guarantees remain intact.
The writer may verify the actual tree directly; the evidence requirement concerns the source, not a second person.

## Exact register classification example

For register scope, prepare the owning predicate, proposed entry/reason, and unchanged assertion evidence.
For example, an exact census may separately classify a new test file that names a marker without applying the detected unit-test mark.
Supply its applicable standing, council/Chief, or owner-event route and evidence for exact census equality and stale-entry rejection.
Include the unchanged mark-detection, marked-file equality, and routing assertions in that evidence.
Identify whether the entry classifies a token mention or skips a required check or widens security, authorization, or resource policy.
For a policy change, supply its applicable dedicated authority; a register label supplies zero authority by itself.

## Loaded instructions and refusals

An explicit owner refusal blocks all routes for that edit until applicable owner authority resolves it. Apply your own loaded definition; a checkout, cache entry, or version supplies zero additional authority. Prospective source changes and their delivery supply zero runtime-adoption, affected-retry, or action authority. Preserve existing loaded-session restrictions and affected-session holds. Keep each helper within its assigned lane and authority. When diagnosing a contract mismatch, report the loaded identity evidence available and identify unknown fields without inference. Repairing missing verification evidence resolves only that evidence gap; it cannot override a binding prohibition or tool denial.
Retry rule: after a hook or permission refusal, an agent may retry in another form when the refusal reason is fixed or the new form meets the rule the refusal names. A script file, another interpreter, a module flag or a wrapper command is another form; it must meet that rule too. An agent may always ask its superior for permission to run the refused command.
A refusal never ends the work. Keep the refused step pending and continue independent work. Preserve every action gate. A compliant retry never bypasses a hook, uses a different credential, or edits a guard.
A writer asks its driver, a reviewer asks its coordinator, a driver asks its chief, and a chief asks the CoC. Route owner-only items under [Only the owner](#only-the-owner). No agent, the CoC included, sends the owner a refusal, hook or tooling question. The superior may grant the request, or run the command itself when it considers that appropriate. The superior records the grant or the run in the lane state file. Never ask the owner to paste or run a command. A version, restart, or new session alone lifts nothing. Checks that the brief names stay permitted when the hook admits them. Safety blocks: keep destructive actions, secrets, production data writes, flag flips, deploys, customer-data deletion, protected paths, and approval, GO, installation, and publication holds blocked as their own rules say. A retry in another form never bypasses a safety block. A superior grants or runs a command only within its own authority, and its own hooks and permissions apply. For a held scope refusal, use the scope-refusal rule below and route the decision to the CoC.
Scope-refusal rule: it applies only to an agent's own refusal or an earlier writer's refusal on the same lane, PR and edit. The sole stated cause must be that a CoC decision asks for an action the writer contract forbids. Quote the refusal and its cause to your superior, who relays them up the superior chain to the CoC. Only a new CoC decision with a new SHA256 can resolve that refusal for that cause. Require the new decision to quote the refusal verbatim. Require it to name the earlier decision by path and SHA256. Require it to name the same lane, PR and edit for an earlier writer's refusal. Require it to remove the cause so that every action it grants fits the writer contract. The new decision grants nothing the writer contract forbids, and widens no read scope or other guard. Each action it grants still needs its own route and the authority that route names; this rule grants no authority. Never run the refused action under either decision. Verify the new decision in full before the next attempt. Compare each action it grants with the writer contract and its route before the next attempt. Keep the refusal pending when that comparison is inconclusive or finds an action the writer contract forbids. Follow every other route requirement. This rule lifts no hook, permission, tool or owner refusal, and no security, secret or production gate. It lifts no refusal of a push or a merge, and an explicit owner refusal still needs applicable owner authority.
Coordination gate: for the driver's `Agent` dispatch, resend when the denial explicitly identifies `Coordination gate error` and an exact text remedy. Require unambiguous gate identity and remedy and the applicable loaded contract; the denial date alone never determines eligibility. Apply only that remedy; preserve the action, recipient, scope, authority, and exact owner-provenance checks. Recheck current version, status, and answer provenance before the resend.
