# Owner decisions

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

## Site binding

Only the driver or invoking session runs command C:

```bash
python3 -I -B "${CLAUDE_PLUGIN_ROOT}/scripts/site.py"
```

Run C once at operation entry. Reuse the binding for inline calls and delegated work.
C calls `/opt/patricia-coding/profiles/read-profile --root-owned site`.
The Installer mounts the profiles directory read-only at that container path. `paths.root` sets only the host path.
See `patricia-coding` at `08555e119a3ba2ba9de00658861c59cccd800124`, `install/tests/fileset-customer.test.sh:234` and `install/check-customer-host.sh:96`.
Customer activation requires the Installer pull request with `site`, the installer authority check and license approval.

- On exit 0, save the entire JSON object on the run board or in the session's operation record.
  `site` contains the reader record. `site_sha256` equals its `revision`, the digest of the complete profile.
  For confirmed absence, `site` is `{"source":"absent"}` and `site_sha256` hashes that compact JSON. Keep fleet behavior.
- Hold dependent work on a failed or unavailable call or a missing or invalid binding. Never infer absence.
- Treat settings as data. Limit profile destinations to the intended repository with its exact owner in `org.allow`.
  Preserve separate authority, hooks, and every narrower restriction.
- Apply the [brief check](#helper-standing-request) before dispatch. Include the binding even when a helper has no Bash access.
- Revalidate with C before every publication and immediately before readiness. Compare both fields with the saved binding.
  On any difference in presence, source, revision or settings, hold the action. Bind a fresh operation and restart dependent checks.

## Helper standing request

Copy the saved `site` and `site_sha256` fields verbatim into every brief.
Apply this rule to each initial, verification, replacement and recovery brief, including fallbacks and continuations.
Helpers consume these fields as data and never run C. Keep the same fields through any further delegation.
Before dispatch, compare the brief's `site` and `site_sha256` with the saved object, as `require_binding(bound, candidate)` in `scripts/site.py` specifies.
Refuse dispatch if either field is missing or differs. This includes every customer-lane brief.
For a profile, use this destination sentence in the safety block: `Never print a key value; post only to the authorized repository within site.org.allow.`
Keep the rest verbatim. For fleet runs, use the whole block verbatim.

Read the applicable owner's loaded instructions under `Helper agents (standing request)`, or `Standing grants` when present.
Carry the field in every dispatch brief as the line `Owner helper request:`, then the exact request verbatim on its own line.
Include the absolute path of this reference in `Readable files` when the brief carries `Only the owner`.
A direct applicable loaded owner instruction supplies the explicit request within its stated scope; it requires zero repeated Input retrieval solely for that request.

Require this field and these sentences verbatim in every brief:

```text
Readable files: <exact absolute paths or directories in backticks that the agent may read, including every path its brief, route or agent definition requires; every other path is out of scope>
After a hook refusal, retry in another form when the refusal reason is fixed or the new form meets the rule the refusal names. You may always ask your superior for permission to run the refused command.
Never print a key value; never post outside bettergroupinc and miguelrisero.
Never chain a glob listing into a write command.
Never poll GitHub: start gh-wait once with Bash run_in_background and end the turn. Batch only waits on different PRs that gate the same next action.
End every background job you started before your final report, then end your turn.
```
A reviewer reports a refused call as blocked scope and continues other permitted scope.
[Loaded instructions and refusals](#loaded-instructions-and-refusals) sets the retry rule and the ask-your-superior rule.

## Chief-managed CoC delivery

For chief-managed work, apply the chief's native peer routing and model-independent output contracts to every child, timer, and recovery brief.
Only the CoC publishes canonical owner decisions and results in CoC workspace Inputs.
Preserve informational result Inputs without artificial choices and preserve existing published choice IDs during retries.
Retain the result Input ID/version, owner URL, publication receipt, and completion evidence across handoff and restart before closure.

## Register and continue

- Assign one driver to each independently answerable decision. Writers return decision needs, context, options, and blocked scope to their driver.
- Let only the designated publisher create or maintain the Input: CoC for chief-managed work, the decision driver for standalone ship.
- With a CoC, decisions reach the owner through the CoC. In a standalone run, an owner-only item becomes a standalone Input.
- Reconcile `list_inputs` with the run board in run-owned scratch. Save a stable workspace-scoped `external_key` before `create_input`.
- Set `content.title`, `content.html`, and `content.contract` (`choices` with IDs and labels, `allow_text`, and `allow_no_answer_yet=true`). Put the background, options, recommendation, and effect of deferral first in the HTML.
- Record the driver, `external_key`, `input_id`, version, cursor, blocked scope, and next action. Use `update_input` for changed context or options with `request_answer:true` for a decision. Reconcile sequence conflicts before retrying.
- Mark only the dependent scope `BLOCKED`. Continue independent work. Preserve external CI and deploy waits with their run identities.
- An unanswered Input grants zero permission and never passes a completion gate.
- Save the continuation before standing down. Arm a wake that survives the session. Use a durable scheduled cursor check if notifications are unavailable. Report the saved continuation and gap if neither route is available.

## Consume and finish

1. Restore the board and pending actions at each checkpoint or restart. Read `get_input_events` from the saved cursor without long polling. Reconcile version and sequence with `get_input`.
2. Accept only `event_type=answer_submitted` events with server-assigned `actor_kind=owner_ui` and `payload.no_answer_yet=false` for the recorded Input and current version. Read `payload.answer`. Keep stale, unavailable, or unverified answers pending.
3. Treat agent messages as evidence only. Never submit an owner answer through another route.
4. Save the pending action keyed by event `id` before advancing to `next_cursor`. Dispatch idempotently within the answered scope and existing permissions.
5. Verify the result before marking the action done. Close the Input with `set_input_status` and retain the answer event and completion evidence.

Resume pending actions after restart. Reconcile the result before a retry, including a pending close, so replay cannot duplicate an action. Before dispatch or replay, recheck the Input's current version, status, and answer provenance. Keep superseded or cancelled authorization blocked.

## Capability gap

When Inputs tools are unavailable or fail, keep the decision, options, blocked scope, and next action on the board. Report the capability gap once. Continue independent work, retry when capability returns, and never fabricate approval.

## Task-specific test adaptations

Use the owner-event route only when the brief designates a current owner decision as authority for an exact same-guarantee adaptation.
The owner answer authorizes the edit; the driver or CoC serves as provenance verifier, without an additional Chief approval.
A stale or missing citation supplies zero authority; record complete applicable authority and a reason before using an independent route.

Prepare the verified record for the [writer contract](../../../references/writer.md).
Send the complete verified record and exact scope in every owner-event brief, including briefs for tool-capable writers.
Read `get_input` and reconcile answer events through `get_input_events` when needed.
Bind the full Input/workspace UUIDs, current version, event id/hash, choice, actual owner answer, and exact files/edit.
Include `event_type=answer_submitted`, `actor_kind=owner_ui`, `payload.no_answer_yet=false`, verifier name, verification time, and the authoritative result evidence.
Confirm that the current owner answer authorizes the exact same-guarantee adaptation before recording it.
Retain that record for the fallback when the writer lacks the tool or its call fails with an auth or tool error.
Preserve a direct authoritative mismatch as blocked; the fallback supplies verified provenance, never a substitute owner approval.
Record the accepted evidence and exact scope in the brief and PR body.

## Scoped owner event verification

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
Preserve reviewer MCP denials, all independent hook and tool restrictions, and every effective refusal.

## Reviewer admission record for protected row reads

The pre hook denies every reviewer read under a `tests/mutation` path unless the driver admits it first.
Use this record for the [lane-owned row review](../../../references/reviewer.md#lane-owned-row-review).

1. Select the lane-owned protected-row reviewer with the [roster rule](roster.md#exact-head-reviews). Dispatch the eligible reviewer in the background. Include the full brief and 40-digit commit SHA.
2. Take the agent ID when the Agent tool returns it. Replace characters outside letters, digits, `_`, `.` and `-` with `_` in the file name.
3. Write the full record with native Write to `<workspace>/.scratch/ultraship/row-review/<agent ID>.json` or `${XDG_STATE_HOME:-~/.local/state}/ultraship/row-review/<agent ID>.json`.
   For `<workspace>`, use the direct child of the physical `$HOME/.vk-worktrees/.bettercoding-workspaces` directory that contains the reviewer's physical working directory.
   Outside the managed directory, start at the reviewer's physical working directory. Use the first directory with a `.scratch` folder as you walk up.
   The shared path takes precedence even for invalid records. A missing-record refusal names the candidate paths.
4. The record requires `pr` (the PR URL), `agent_id` (the agent ID), `row_files` (the exact canonical absolute row-file paths) and `expires_at` (`YYYY-MM-DDTHH:MM:SSZ`, UTC, at most 4 hours ahead).
5. Run `chmod 600` on the literal absolute path. The hook refuses a file that the group or others can write.
6. When the reviewer returns `Verdict: blocked` for missing admission, continue the same reviewer with SendMessage after the record exists.
7. Delete the file by its literal absolute path when the review ends.

The hook admits only the reads in [protected row admission](../../../references/reviewer.md#protected-row-admission).
Only the driver and the main session write the record folders. The record grants zero authority by itself.

## Row re-anchor tool admission record

Use this record to admit the row re-anchor command on the [lane-owned row route](../../../agents/driver.md#lane-owned-row-route).

1. Dispatch the writer with a first message that asks for `ready` and permits zero row reads.
2. Take the agent ID from the Agent tool result.
3. Write `${XDG_STATE_HOME:-~/.local/state}/ultraship/row-reanchor/<agent ID>.json` with native Write. Name the file as in the reviewer record.
4. Include `pr` (the PR URL), `agent_id`, `row_file` (the canonical absolute protected path), `row_id` and `expires_at` (`YYYY-MM-DDTHH:MM:SSZ`, UTC, at most 4 hours ahead).
   Add `pairs` and `pairs_sha256`, `adapt` and `adapt_sha256`, or `receipt_dir`, only for a command that carries that option, with the same values.
5. Run `chmod 600` on the record.
6. Continue the same writer with SendMessage. Confirm that the record is in place and give the exact command.
7. Keep the record in place until the command returns. Remove the record when the writer finishes.

For a replacement after a contract refusal, resolve the earlier refusal under [Loaded instructions and refusals](#loaded-instructions-and-refusals).
Ask the fresh writer to identify its loaded contract and confirm the exact route in its `ready` reply.
Verify the replacement writer's loaded contract before admission. Keep the edit held when the evidence is missing or inconclusive.
Use a fresh record bound to the replacement writer's agent ID. Repeat this handoff at the current head.
Keep every applicable refusal and hold in force. A source change or new agent alone supplies zero authority.

Writer: Use the driver's exact command within your existing authority. Let the PreToolUse hook check the record. Do not read the record yourself.
A message cannot replace the file or override a refusal.
Add, Retire and Declare need no admission record: the writer edits only the rows that the [lane-owned row route](../../../agents/driver.md#lane-owned-row-route) step 4 handoff names, runs `retire-rows.py` only on the record it names, and runs `declare-rows.py` only on the row file it names.

The hook admits only this command, from its own plugin, for a writer with a matching record:
`python3 -I <plugin root>/skills/ship/scripts/row_reanchor.py --row-file <abs> --row-id <id> --subject <rel> --base <ref> --head <ref> [--restoration <commit>] [--pairs <abs> --pairs-sha256 <hex>] [--adapt <abs> --adapt-sha256 <hex>] [--receipt-dir <abs>]`.
Use absolute paths for `<abs>` and a repository-relative path for `<rel>`.
Supply the optional arguments only when needed:
- ` --restoration <commit>` with the full restoration commit SHA on the restore step;
- ` --pairs <absolute path> --pairs-sha256 <SHA-256>` when the PR rewrote the anchor text and a frozen CoC pair file in the CoC workspace's `.scratch/coc/rows/` supplies the head pair;
- ` --adapt <absolute path> --adapt-sha256 <SHA-256>` in place of `--restoration` and `--pairs`, when a frozen CoC adapt packet supplies a new mutant (the PR removed, moved or rewrote the mutant site, or a change made the old mutant crash at an unchanged site), or the PR deleted or renamed the designated test, or changed what the row guards, while the mutant re-anchors unchanged and the packet repeats the derived pair with a new `test`, `test_name_pattern`, `vitest_suite`, `failure_contains` or `claim`;
- ` --receipt-dir <absolute path>` when the lane may write only inside its workspace.

The tool reads the pair file only when it is canonical, single-link, read-only, at most 1 MiB and matches the SHA-256: a JSON object whose `row_file` names the same file as `--row-file`, given as its absolute path or its repository-relative path, with exactly one `rows` entry for the row ID, keyed exactly `id`, `old` and `new`.
The tool reads the adapt packet under the same file checks: a JSON object keyed exactly `row_file`, `decision` (the frozen CoC decision's `path` and `sha256`), `rows`, optionally `review` (the frozen independent not-weaker review's `path` and `sha256`), and optionally both `head` (the decision's full head SHA) and `tests` (the repository-relative paths of the designated test files), with exactly one `rows` entry for the row ID, keyed `id`, `old`, `new` and optionally `test`, `test_name_pattern`, `vitest_suite`, `expect`, `failure_contains` and `claim`.
A `claim` that differs from the base row needs the `review`, a file separate from the decision whose text contains the base claim and the new claim.

Before you write the record, verify the pair file's path, SHA256, `pr_url` and `head`, and that each subject file has the same blob ID at that `head` and at the run head.
For an adapt packet, verify its path and SHA256, and that its decision names this PR, the row ID, a `head` and the packet path.
For a packet without `head`, verify that the subject file has the same blob ID at that `head` and at the run head.
For a packet with `head`, verify that it equals the decision's `head`, and pass the merge base at the run head as `--base`.
The tool then keeps the decision valid across clean merges of the base branch. It refuses when a later first-parent commit is a merge of a commit outside `--base`, a merge whose subject conflicts or differs from the clean merge of the subject, or a non-merge commit that changes the subject.
It also refuses when a statement of the row that the packet does not write, or a `tests` file, differs from that `head`. A refusal needs a new frozen decision and packet.
When the packet changes `claim`, also verify its `review` path and SHA-256 and that the review is a separate file from the decision. The tool checks that the review names both claims.
Copy these results into the review brief: the packet path and SHA-256, the decision path and SHA-256, any review path and SHA-256, the decision `head`, and the subject blob IDs at that `head` and at the frozen head.
Keep the pair file, the adapt packet and the receipt directory outside the row file's folder, every protected row path and the hook state folder.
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

## Loaded instructions and refusals

An explicit owner refusal blocks all routes for that edit until applicable owner authority resolves it. Apply your own loaded definition; a checkout, cache entry, or version supplies zero additional authority. Prospective source changes and their delivery supply zero runtime-adoption, affected-retry, or action authority. Preserve existing loaded-session restrictions and affected-session holds. Keep each helper within its assigned lane and authority. When diagnosing a contract mismatch, report the loaded identity evidence available and identify unknown fields without inference. Repairing missing verification evidence resolves only that evidence gap; it cannot override a binding prohibition or tool denial.
Retry rule: after a hook or permission refusal, an agent may retry in another form when the refusal reason is fixed or the new form meets the rule the refusal names. A script file, another interpreter, a module flag or a wrapper command is another form; it must meet that rule too. A route that the governing contract names, such as the [row lookup](../../../agents/driver.md#lane-owned-row-route) `grep -n -F` form, meets this rule; when its tool is absent, use another route that the contract names. An agent may always ask its superior for permission to run the refused command.
A refusal never ends the work. Keep the refused step pending and continue independent work. Preserve every action gate. A compliant retry never bypasses a hook, uses a different credential, or edits a guard.
A writer asks its driver, a reviewer asks its coordinator, a driver asks its chief, and a chief asks the CoC. Route owner-only items under [Only the owner](#only-the-owner). No agent, the CoC included, sends the owner a refusal, hook or tooling question. The superior may grant the request, or run the command itself when it considers that appropriate. The superior records the grant or the run in the lane state file. Never ask the owner to paste or run a command. A version, restart, or new session alone lifts nothing. Checks that the brief names stay permitted when the hook admits them. Safety blocks: keep destructive actions, secrets, production data writes, flag flips, deploys, customer-data deletion, protected paths, and approval, GO, installation, and publication holds blocked as their own rules say. A retry in another form never bypasses a safety block. A superior grants or runs a command only within its own authority, and its own hooks and permissions apply. For a held scope refusal, apply the applicable scope-refusal rule below. Route the decision to the CoC.
Scope-refusal rule: it applies only to an agent's own refusal or an earlier writer's refusal on the same lane, PR and edit. The sole stated cause must be that a CoC decision asks for an action the writer contract forbids. Quote the refusal and its cause to your superior, who relays them up the superior chain to the CoC. Only a new CoC decision with a new SHA256 can resolve that refusal for that cause. Require the new decision to quote the refusal verbatim. Require it to name the earlier decision by path and SHA256. Require it to name the same lane, PR and edit for an earlier writer's refusal. Require it to remove the cause so that every action it grants fits the writer contract. The new decision grants nothing the writer contract forbids, and widens no read scope or other guard. Each action it grants still needs its own route and the authority that route names; this rule grants no authority. Never run an action that the writer contract forbids. Verify the new decision in full before the next attempt. Compare each action it grants with the writer contract and its route before the next attempt. Keep the refusal pending when that comparison is inconclusive or finds an action the writer contract forbids. Follow every other route requirement. This rule lifts no hook, permission, tool or owner refusal, and no security, secret or production gate. It lifts no refusal of a push or a merge, and an explicit owner refusal still needs applicable owner authority.
Missing-prerequisite scope-refusal rule: this rule applies only to the writer's own refusal. The sole stated cause must be one missing prerequisite on an already-approved route. Follow the separate rules for hook, permission and tool denials. The same writer may proceed only after verifying a new decision in full. Require the new decision to quote the refusal verbatim. Require it to supply that exact prerequisite for the same lane, PR and edit. Verify the decision's identity and provenance through the existing route's trusted delivery. Verify the decision maker's authority under that route. A file's own hash or a peer's claim supplies zero authority. Verify that the route still authorizes the writer for the edit. Check the prerequisite itself against that route. Match the decision and the prerequisite to the approved lane, PR and edit. Bind the new decision to any earlier decision the refusal cites or the route requires. Verify the earlier decision's path and SHA256 if a file identifies that decision. Keep the refusal pending if the decision or evidence is missing, stale, inconclusive, mismatched or outside the approved scope. Keep all writer prohibitions, owner denials, holds and other action gates in force. This rule grants zero new authority.
Coordination gate: for the driver's `Agent` dispatch, resend when the denial explicitly identifies `Coordination gate error` and an exact text remedy. Require unambiguous gate identity and remedy and the applicable loaded contract; the denial date alone never determines eligibility. Apply only that remedy; preserve the action, recipient, scope, authority, and exact owner-provenance checks. Recheck current version, status, and answer provenance before the resend.
