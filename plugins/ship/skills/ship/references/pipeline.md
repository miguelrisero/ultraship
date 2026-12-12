# Ship pipeline

Light mode runs steps 1, 3, 5, 7, 9, 10, and 12.
Apply the [important planning gate](#important-planning) in either mode when its scope applies.
In either mode, before build, state the CI cost of each CI check, gate or pinned file the work adds, as the [planner's return list](../../../references/planner.md) defines it.
Remove each addition with no failure that only it catches. Do this before the plan freezes, or before step 3 in light mode.

At any owner-dependent step, apply [owner decisions](owner-decisions.md). Record the Input and blocked scope on the board. Continue independent work without claiming the dependent step passes. Keep external CI/deploy waits tied to their run identities.

<a id="security-review-triage"></a>**Security review triage.**

Copy this block verbatim into every review brief, including verification and fix reads:

```text
Prioritize evidence of clear danger, a realistic attacker path, or harm to customer data, money, or secrets.
Report uncertainty and missing evidence explicitly.
Preserve severity definitions, blocking findings, required fixes, independent review, fix reads, and all merge gates.
```

Require flaky-risk findings or explicit none with inspected scope in all direct, fallback, closing, babysit, delegated, and replacement review briefs.
Code findings identify file, line, and mechanism; plan findings identify relevant evidence locations.
Avoid another review round solely for a security finding the existing gates permit deferring.

<a id="reviewer-search-rules"></a>**Reviewer search rules.**

Every initial, verification, and replacement brief lists permitted paths and exclusions.
Scope every search call to the permitted paths.
Exclude `tests/mutation/`, generated and vendored content, and any other brief exclusions.
Reviewers use Grep, Glob, and Read with exact absolute paths.
An exact absolute path has no `~`, `.` or `..` segment, repeated or trailing `/`, symlink, surrounding whitespace, or Unicode that is not in NFC form.
A directory path has no trailing `/`: `/abs/repo/backend/api/services`, not `/abs/repo/backend/api/services/`.
Reviewers use LSP hover and documentSymbol on one file only.
Reviewers use no MCP (`mcp__`) tools.
Reviewers search only directories that contain no `tests/mutation/` directory.
Report a failed or empty scoped search to the coordinator; never widen the search scope.
Triage and verifier briefs follow these reviewer search rules.
An explicit repository-root path does not authorize broader discovery.

## 1. Guard and open

1. Confirm the repository, a clean owned worktree, GitHub access, and a branch based on current remote main.
2. Stop on the default branch. Create a branch and worktree first.

## 2. Plan and premises

Select the planner with the [roster rule](roster.md#peak-window-rule).
Apply the [important planning gate](#important-planning) only to important plans.
Give the planner the objective, constraints, and evidence paths. Freeze its output in the run scratch file:

- Slices in build order, each with files, a test, and an acceptance check.
- Premises, each with a falsifier. Check each falsifier before step 3. Return to planning on a falsified premise. Apply the important planning rework limit when applicable.
- A conformance snapshot: the acceptance checks the finished branch must meet.
- The CI cost from the [planner's return list](../../../references/planner.md), after the removals the rule at the top of this file requires.

Require prior confirmation only when the important planning gate applies.
Run `ship:panel design` on the frozen plan before step 3 for design-heavy work.

### Important planning

Use this route only for important planning, such as architecture, contracts, migrations, security, and billing.
Apply the [helper standing request](owner-decisions.md#helper-standing-request) to every brief, including fallbacks.
List exact permitted paths and exclusions. Apply the reviewer search rules and [security review triage](#security-review-triage) above.
Share only authorized evidence. Keep secrets, protected content, and confidential data outside the brief and any external query.

Record the planner that authored the draft.

Before refutation, freeze all evidence outside the repository commit in permitted read-only snapshots.
Record the source identity, exact readable snapshot path, and SHA256 of each item in an evidence manifest.
Use the same manifest in both rounds. Review only the frozen commit and the named snapshots for plan evidence.
Include the evidence manifest SHA256 in both briefs and both review records.
Use an empty manifest when the commit contains all evidence.

1. Dispatch one independent [plan refuter](roster.md#seat-details) to refute the frozen draft.
   Give the refuter the draft, evidence locations, constraints, and falsifiers without earlier verdicts or coordinator conclusions.
   Ask for counterexamples to material premises, alternatives that meet the constraints, and missing checks, with cited evidence.
2. Resolve each material finding with cited evidence or a change to the plan. Record its disposition separately from the plan.
   Freeze the final plan with its decision, slices, constraints, evidence, falsifiers, and acceptance checks.
   Return to refutation if the final plan introduces a material decision, premise, or scope outside the reviewed draft.
3. Start a fresh verification reviewer from the [roster rule](roster.md#peak-window-rule). Give it only the frozen final plan, its permitted evidence, and the required brief rules.
   Do not resume any earlier agent. Omit earlier verdicts, review transcripts, and coordinator conclusions.
   Keep the refute findings and the disposition record out of the confirmation brief and its readable files.
   Give the confirmer this task: "Confirm the exact final plan against its evidence and falsifiers. Report a verdict with coverage."

Leave `model` unset. Use the [roster](roster.md) for unavailable or ineligible seats and record substitutions.
Record each amendment author's model in the run record. Treat each as a plan author for both review rounds.
Skip any seat whose pinned model authored the plan or served in the other round. Never use a fallback to bypass a refusal.
Include the frozen repository SHA and the SHA256 of the reviewed draft or final plan in each brief.
Use a new agent for each replacement. Require each verdict to name the reviewed identities and its evidence coverage.
Recompute the plan, manifest, and snapshot digests before each review dispatch and before accepting its verdict.
Verify the plan digest and all evidence digests before each dependent dispatch, including the design panel and dependent slices.
Match the recomputed digests to the confirmation record for the final plan.
Keep dependent work pending on missing, unreadable, or mismatched evidence.
Keep the plan pending if either round is missing, blocked, incomplete, or stale.
Keep the plan pending on any mismatch between the reviewed and frozen identities.
Require a passing confirmation for the exact final plan.

**Passing confirmation.** Apply this rule to normal, recovery, and test-only confirmation. Include owner-decision resumption.
An implementation-gate finding asks solely for implementation code or test results that cannot exist before implementation.
The frozen final plan must already name the slice and acceptance check that will produce that evidence.
A finding that calls the plan, its approach or its named check wrong or insufficient remains a plan finding at its reported severity.
This applies even when the finding also asks for results.
Keep missing planned tests, missing acceptance checks, and design, premise, scope or plan evidence issues as plan findings at their reported severity.
Use the test-only route for missing planned test controls.
Require the independent confirmer to verify each classification against the exact final plan. Use a fresh eligible seat if unavailable.
The classification check reviews the same final plan SHA256 once. It is not a rework attempt, recovery, resumption, or test-only confirmation and leaves every allowance and count unchanged.
The confirmer judges each finding by its substance. Before confirming an implementation-gate finding, the confirmer verifies that the finding asks solely for implementation code or test results that cannot exist before implementation and that it identifies no defect in the plan's design, premises, scope, plan evidence, or named check.
Only confirmed implementation-gate findings become implementation requirements. Apply the thresholds below to all remaining plan findings.
Record each requirement verbatim on the run board, bound to the scope and final plan SHA256.
Carry it into each dependent slice brief and the completion-gate review brief.
At the exact head, the independent completion-gate review quotes each recorded requirement verbatim and reports it as met or unmet.
Each unmet or unreported requirement counts as a P1 finding at that head.
Keep the PR unmerged until the review confirms every requirement is met.
Use the [shared reviewer severity scale](../../../references/panel-reviewer.md) and the [code review threshold](../SKILL.md#completion-gate).
Require a complete independent review of the exact frozen plan and evidence with zero P0 and zero P1 findings.
Preserve the raw reviewer verdict on the run board separately from the driver's decision.
A `blocked` confirmation qualifies only if the review covered the full plan and evidence and only confirmed implementation-gate findings caused the block.
A `pass` or `findings` verdict qualifies only if every reported finding is P2 or P3 and has a recorded disposition.
Record each P2 and P3 finding on the run board as fixed, ticketed, or assigned to a named follow-up.
Keep confirmation pending for any P0, P1, or missing disposition.
If a fix changes any frozen identity, apply the review and rework rules below to the new identities.
Keep unresolved material contradictions pending regardless of severity, even after a confirmation pass.
Dispatch dependent work only after both rounds qualify, all material contradictions clear, and every separate action gate passes.

Allow one automatic rework attempt per planning scope after the initial attempt.
Apply this limit to every return to planning or refutation except superior-authorized planning recovery, owner-decision resumption and test-only confirmation below.
This includes returns after a failed confirmation or an evidence change.
Persist the automatic rework count in the run record before starting the automatic attempt.
Repeat both rounds for every plan or evidence change after confirmation except the verified test-only amendment below.

**Owner-decision resumption.** Resume ordinary review once per existing planning scope, even after all three allowances run out.
Require a verified owner decision that resolves the sole blocking finding. Apply the [verification and replay rules](owner-decisions.md#consume-and-finish).
Incorporate the verified owner decision into the resumed draft. Freeze that draft before claiming the resumption.
Freeze the event ID, event hash and blocking finding. Bind them to the scope, frozen draft SHA256, repository SHA and evidence manifest SHA256.
Apply the assigned driver's sole custody and handoff rules below to the claim and dispatch.
Before refutation, the assigned driver claims the resumption in the scope's authoritative planning recovery record as one indivisible step:
Verify eligibility, sole custody, all bindings and zero prior resumptions for this scope.
Only if all checks pass, record the use with the frozen draft SHA256 and all other bindings. Otherwise hold dispatch.
This use covers one ordinary refutation of that frozen draft and one confirmation of a qualifying final plan.
After refutation, apply the ordinary refutation rules above to decide whether the frozen final plan qualifies for confirmation.
If a later amendment requires fresh refutation, use only a route that the ordinary rework rules permit.
Keep the plan pending if none applies. Preserve the used record and every ordinary limit.
Never start a second owner-decision resumption or reset any count.
Only if the plan qualifies, the assigned driver adds its exact final plan SHA256 once to the same used record.
Do this under sole custody before confirmation dispatch. Preserve the draft binding.
Require the confirmation brief, verdict and each dependent dispatch to match that final plan SHA256.
Recheck all bindings before each dispatch, verdict acceptance and dependent work. Keep the plan and dependent work pending on any mismatch.
Preserve the use across failure, handoff, session recovery and scope renaming. Leave automatic rework, planning recovery and test-only allowances unchanged.
The event opens review only. Require both ordinary independent rounds to qualify before dependent work. Keep every separate action and scope gate.
Exclude raw owner-event material from reviewer briefs and readable files unless it qualifies as authorized frozen plan evidence above.
Keep refutation findings and dispositions out of confirmation even then.

**Test-only confirmation.** Allow one fresh independent confirmation per scope only when both rounds would otherwise repeat.
This option remains available after exhaustion of the automatic attempt and both planning recoveries. It neither consumes nor resets those allowances.

1. Require a qualifying refutation of the frozen baseline plan and no open material non-test finding.
   Match the repository SHA, evidence manifest SHA256 and every snapshot digest to that refutation.
   Freeze the amended plan and the full diff from that baseline before review.
2. Have an independent reviewer check the full frozen diff against the named reviewer requests.
   Accept only additions of requested test controls inside the existing test section. Require coverage of every request.
   Preserve all existing tests, premises, falsifiers, design, scope, constraints, acceptance checks and authority.
   Apply the author and model exclusions above to all reviewers, including the baseline refuter. The eligible refuter may review the diff.
3. Record the qualifying baseline refutation and passing diff review together in the planning recovery record.
   Bind them to the scope, baseline and amended plan SHA256s, verified diff SHA256 and named requests.
   Include the repository SHA and evidence manifest SHA256. Recheck all bound identities before dispatch, verdict acceptance and dependent work.
   Apply the assigned driver's sole custody and handoff rules below to this separate claim and dispatch.
   Before confirmation dispatch, the assigned driver performs one indivisible step:
   Verify eligibility, sole custody and zero prior test-only uses in the scope's authoritative planning recovery record.
   Only if all checks pass, mark the bound test-only claim as used in that same record.
   Preserve that used entry across failure, handoff and session recovery.
4. Follow the confirmation rules above with a fresh independent agent. Exclude the diff reviewer and the models of the refuter and diff reviewer.
   Give the confirmer only the frozen amended plan, permitted evidence and required brief rules.
   Exclude the diff, requests and all earlier review material from the brief and readable files.
   Count the baseline refutation only with the verified diff. Require a passing confirmation for the exact amended plan.
   Hold dispatch and dependent work on failure, stale evidence, uncertain custody or an unverified claim. Keep every separate action gate.

On exhaustion, keep the plan and dependent slices pending unless test-only confirmation or owner-decision resumption qualifies and passes. Report the blocker to the superior.
The superior has two options for ordinary recovery:

- **Limit ordinary superior authorizations to one recovery per distinct resolved finding and two recoveries per scope.**
  Before authorization, the superior must have the assigned driver record the finding and the frozen amended plan SHA256.
  Describe the underlying failed condition in stable terms. Cite evidence for the condition and how the frozen amendment resolves it.
  Before authorization, compare the condition with every used recovery for the scope.
  For Ship `1.22.24`, use the recorded blocker and resolution.
  Apply the per-finding limit and the two-recovery limit only to ordinary superior authorizations.
  The same blocker counts as one finding regardless of label, reviewer, or plan digest.
  After two used recoveries, the CoC may authorize one further recovery at a time. In a standalone run, the user authorizes it.
  For each further recovery, the frozen amendment must answer every open finding with a recorded disposition.
  Keep the plan pending while any finding is unanswered.
  A finding that a later review marks unanswered remains open and keeps the plan pending until another amendment answers it.
  Record each authorization as `ordinary` or `further` in the recovery record.
  Record the authorization message, its sender, and its time in the recovery record.
  The superior may authorize only one pending recovery at a time per scope.
  The authorization covers any required refutation followed by one fresh independent confirmation.
  Bind each authorization to the scope, amended plan SHA256, repository SHA, and evidence manifest SHA256.
  For each further recovery, bind the authorization message, sender, and time to those same four values.
  The scope's assigned driver alone controls the authoritative recovery record within the run record and dispatches recoveries.
  Transfer sole custody of the record and dispatch together at handoff, without overlap.
  Before the first dispatch, the driver claims the authorization once as an indivisible step:
  Verify sole custody and confirm that the exact bound authorization is still the scope's sole pending authorization.
  Verify the recorded authorization type and every binding against the exact frozen amendment.
  Check that the type matches the scope's prior uses.
  For an ordinary superior authorization, recheck both limits against all current uses in the recovery record.
  For a further recovery, verify authorization from the CoC or, in a standalone run, the user.
  For that recovery, verify that the frozen amendment answers every open finding with a recorded disposition.
  Only if all checks pass, mark that authorization used in the same record before dispatch.
  If any check fails or the driver cannot establish sole custody or the claim, hold dispatch and dependent work.
  If any bound identity changes after dispatch, keep dependent work pending. Report the blocker to the superior.
  Keep the authorization marked as used.
- **Narrow the scope.** Start a new planning scope only when the superior removes the blocked work and its dependent slices.
  Preserve the old scope's rework count and planning recovery record. Apply the normal planning gates to the narrower scope.
  If removed work returns, use its original scope record.

Preserve each scope's rework count and planning recovery record across handoff and session recovery.
Renaming a scope resets none of the three limits.
Continue independent work. Route owner decisions through the [existing contract](owner-decisions.md) and preserve [execution admission](../SKILL.md#execution-admission).

Record each `plan-refute` and `plan-confirm` result on the run board as it returns.
Use the exact `agent-type@agent-id`, repository SHA, verdict, and frozen plan digest.
Mark planning passed on the board only after both rounds qualify. Keep dependent slices pending until then.
The review and any retry grant zero authority for implementation or publication.

## 3. Slices

Start every writer brief with `You may always` and `Only the owner` from the loaded writer definition. Keep the exact brief scope and its prohibitions.
Copy the [flaky guard lock rule](ci-and-locks.md#flaky-guard-lock) into every writer brief that can run the flaky-pattern guard.
Apply [Loaded instructions and refusals](owner-decisions.md#loaded-instructions-and-refusals).
Keep the [commit record](#commit-record) for every writer you dispatch and every commit the lane adds.

For each slice, in order:

1. Dispatch a writer from the [roster rule](roster.md#peak-window-rule). Include the driver's spec, the worktree, the base SHA, the tests, and the commit authority.
2. Confirm the tests pass on the writer's head. When the brief bans local test execution, the writer runs no tests and CI or the coordinator's gated run proves them instead.
3. Dispatch a slice reviewer from the [roster rule](roster.md#peak-window-rule) on the diff at that SHA.
4. Send real P0 and P1 findings to the slice's writer under the [writer continuation rule](../SKILL.md#roles). Commit the fixed slice.

### Commit record

Keep one commit record on the run board for the lane. It covers every commit that the lane adds to the branch, from writers, the Neon writer and the driver. Ship and Chief read this same record.

1. At each writer dispatch, record the dispatched seat, its agent ID, and its resolved model from the seat's agent definition. A continued writer keeps its entry.
2. Bind each lane-added commit SHA to the resolved model of every contributor of content in that commit:
   - A dispatched writer: the model of its dispatch entry.
   - A [Neon writer](neon-seat.md#writer) run: `gemini-4-neon-xhigh`. Add the driver's model when the driver also changes content in that commit.
   - The driver: its own resolved model for every commit in which it adds or changes content.
   - A merge with conflict resolution or other original content: the model of each contributor of that content.
3. Record a commit as integration-only, with no model, only with proof that it adds no content. Proof is one of these tree ID matches:
   - The commit's tree ID equals the tree ID of its first parent.
   - The commit merges the base branch cleanly: its tree ID equals the tree ID of a clean automatic merge of its parents.
4. Bind the commit SHAs before you dispatch any review or verification of those commits.

A lane-added commit with no entry, or with an entry whose attribution or proof is not verified, has a missing attribution.
The [roster rule](roster.md#peak-window-rule) and Chief verification read this record to skip a reviewer or verifier with a contributor's model.

## 4. High panel

Freeze the branch head. Run `ship:panel high` on the branch diff against the conformance snapshot.

## 5. Simplify and deep review

Freeze the branch head. Run `ship:review simplify` and `ship:review` on the same SHA, in parallel.

## 6. Select findings

Give a verification reviewer from the [roster rule](roster.md#peak-window-rule) every finding from steps 4 and 5 with its evidence. It returns the accepted list, each with a reason, and the rejected list, each with the refuting evidence.

## 7. One fix batch and one fix read

1. Send the accepted list as one batch to a writer from the [roster rule](roster.md#peak-window-rule). Follow the [writer brief rules](#3-slices). The writer returns one fix commit.
2. Dispatch one verification reviewer from the [roster rule](roster.md#peak-window-rule) on the fix diff. Ask whether each fix landed and whether it broke anything.
3. A new P0 or P1 from the fix read gets one more fix commit and one more read. After that, stop and report.

## 8. Final panel

Freeze the branch head. Run `ship:panel final`. A P0 returns to step 7 with that finding only.

## 9. Push and PR

Apply the [writer brief rules](#3-slices) to every writer dispatched here.

1. Verify the repository identity of `origin` without exposing credentials.
   Fetch `main` from `origin`. Record the fetched commit SHA before the merge and tests.
   Merge that commit into the feature branch. Match it to the sole `MERGE_HEAD` during conflict resolution.
   Resolve conflicts and rerun the affected tests that the brief admits.
   Add the merge commit to the [commit record](#commit-record).
   Require an empty `refs/replace` namespace when collecting evidence.
2. Record the feature head SHA and the fetched base SHA used for that head. Reuse the recorded base if this round needs no merge.
   If the branch has no base record, use step 1 to establish one and run the applicable checks.
   Bind the test results to that feature head. Record pending checks for an authorized [ready-state exception](../../babysit/SKILL.md#ready-state-integration-check).
   Run the full lint and test suite locally when the brief admits it. When the brief bars local tests or a test runs only in CI, use authorized CI or the coordinator's gated run for that proof. Keep any check that the repository requires before push.
3. Before every authorized feature push, including retries and later pushes, the driver performs this resolved destination preflight in the lane worktree.
   Writers prepare repository, branch, and command evidence only; the authorized driver executes the preflight and push.
   Preserve existing push authority, approval holds, merge holds, and verification gates; writers retain zero push authority, including push dry-runs.
   Match `HEAD` to the recorded feature head. Verify the base with `git merge-base --is-ancestor <recorded-base-sha> HEAD`.
   If `HEAD` changes, establish evidence for the new head before pushing. Apply any explicit evidence carry-forward rule.
   An advance of remote main stays a merge-time check.

   - Before recording or capturing any resolved push URL, require supported, permitted credential-safe inspection of the resolved endpoint.
     The inspection must report credential presence and repository identity without exposing raw credential values to tool output, logs, or evidence.
     Refuse credential-bearing HTTPS push URLs, including credentials in userinfo or query parameters, before URL output or a network probe.
     Block if credential-safe inspection is denied, unavailable, or inconclusive; never print a raw URL to discover whether it contains credentials.
     Writers and drivers must keep credential values out of commands, briefs, boards, and evidence.
   - Confirm the repository with `git rev-parse --show-toplevel` and the lane's repository identity through supported repository metadata.
     Only after the credential-safe gate passes, record `git rev-parse HEAD`, `git branch --show-current`, and `git remote get-url --push --all origin`.
     Require the brief's named feature branch and intended repository at the resolved push URL. Refuse detached HEAD and `main`.
     Require exactly one approved push URL after `pushurl`, `insteadOf`, and `pushInsteadOf` resolution; refuse additional or ambiguous endpoints.
     Confirm the actual default branch with `git ls-remote --symref <push-url> HEAD` for that endpoint and supported repository metadata.
     Refuse a missing or ambiguous symbolic default, metadata disagreement, and a feature branch equal to the actual default branch.
   - Run `git rev-parse --abbrev-ref @{u}`. If it names `main`, `origin/main`, or the actual default branch locally or remotely,
     block the push and establish feature tracking, then repeat the check.
     A missing upstream permits every explicit feature push only after the complete resolved destination preflight passes for that push attempt.
     Inherited upstream and `push.default` are risk context, not resolved destination evidence.
   - Substitute the verified literal feature branch into `HEAD:refs/heads/<feature-branch>`.
     The dry-run runs the pre-push hook; block if its workload lacks admission under the current brief.
     Preserve hooks; never use `--no-verify` to obtain destination evidence.
     Run only the permitted `git push --dry-run --porcelain origin HEAD:refs/heads/<feature-branch>` as the destination probe.
     Use the same repository, HEAD SHA, current branch, remote, and literal refspec for the authorized push.
     Set `LC_ALL=C` for parseable Git output and retain stdout, stderr, exit status, and the exact command as evidence.
   - Inspect every `To` endpoint and every porcelain status row, including up-to-date refs.
     Match the dry-run's resolved push URL to the approved repository identity; the remote name `origin` alone proves no identity.
     Require the sole approved endpoint and exactly one destination row with source `HEAD` and destination `refs/heads/<feature-branch>`.
     Accept only a normal update, new branch, or up-to-date status (` `, `*`, or `=`).
     Refuse `main`, the actual default branch, extra refs, tags, deletions, forced updates, and rejected refs anywhere in the output.
     Block when evidence is denied, unavailable, unsuccessful, empty, or unparseable. Never infer success from the command text alone.
   - Recheck the recorded repository, HEAD SHA, branch, push URL, default branch, and command before execution.
     Repeat the complete preflight after any change; evidence applies only to this push attempt.
     To execute, remove only `--dry-run --porcelain`: use `git push origin HEAD:refs/heads/<feature-branch>`.
     Never use an abbreviated or default push. Never target a default branch.
4. Open one ready PR at the first push with PR authority, or update the open PR. Open it before live checks. Put scope, behavior, verification steps, and risks in the body.

## 10. Babysit

Run `ship:babysit` on the PR until required CI is green and zero threads are unresolved.
Read PR, check and thread state through `pr_state.py`, as [PR state snapshot](pr-state.md) defines; the waits in [CI reads](ci-and-locks.md#github-quota) use it too.
Complete the applicable [UI browser gate](#ui-browser-gate) before the completion gate or any merge command.

### UI browser gate

Apply this gate to every UI PR, including dashboard `frontend/app/**` and UI-affecting frontend design-package changes.
Use the existing Vercel preview route for marketing `frontend/website/**` UI changes.
This instruction grants zero additional permission and requires no simultaneous CoC plugin installation.
Never request, read, copy, or print preview credentials or session tokens to unblock this gate.

**Default preview route (steps 1–5).** Use this route unless the conditional local route below qualifies.

1. Record the current pushed head and verify that the selected PR preview deploy serves that exact head.
   While that deploy is pending, wait with one background `gh-wait deploy <owner/repo> <head> <environment>` from [CI reads](ci-and-locks.md#github-quota).
2. Refuse unsafe data isolation before login, seed, interaction, or capture. Use only an owned synthetic preview fixture.
   A preview containing production-copy data requires a safely isolated synthetic fixture; an unqualified boundary blocks the check.
3. Use only the existing authorized preview authentication and seed path, including `/preview login` when applicable and permitted.
   Obtain the Vercel share preview through the existing authorized tool. Keep credentials and session tokens out of evidence.
4. Sign in with `agent-browser` as the preview admin when the changed screen requires authentication.
   Create an owned synthetic sample dashboard or record only when the changed screen needs one and seed authority permits it.
5. Open the changed screen and exercise the changed interaction in the matching preview.

**Conditional local route.** Use this route only when preview sign-in requires secret handling.
This route applies only to non-marketing UI.
For this route, only behavior faithfully reproduced by the local stack qualifies.
Preview/deployment/config-dependent behavior still requires appropriate preview proof.
Keep that scope held if preview proof is unavailable.

- Refuse unsafe data isolation before local setup, login, seed, interaction, or capture.
- Require a clean checkout at the exact current pushed head, with pushed-head evidence.
  Build and start the local server from that head, with build provenance and server identity bound to that checkout.
- Use only the existing authorized local e2e authentication and seed path with own synthetic data.
  Patricia's local harness uses a passwordless synthetic INTERNAL persona, database-bound refresh injection, and an isolated synthetic stack.
  Never use local tokens to authenticate to a preview or print their values.
- Use real Chromium through agent-browser or the existing e2e harness.
  Open the same changed screen and exercise the changed interaction on the local origin.
- Record the reason preview sign-in requires secret handling, without secret values.
  Record the local origin, build/server command and result, browser command and result, checked head, interaction result, and screenshot route.

**Shared requirements (both routes).** Complete these steps after either qualifying route.

6. Capture the changed screen. Inspect the image, URL, and accompanying text for sensitive data before publication.
   Exclude credentials, customer or production data, session tokens, and sensitive browser state from screenshots, URLs, and logs.
   Redact or recapture unsafe evidence. Publish only a safe screenshot or access-restricted evidence link on the PR.
7. Record the checked head, interaction result, and safe screenshot or restricted link on the PR.
   Include the matching preview for the default route or the required local evidence for the conditional local route.
   Recheck the pushed head after verification. Require post-check head equality with the checked head.
   Recheck both local HEAD and pushed head on the local route.
   Require the local checkout to remain clean on the local route.
   Any head or preview change reopens this gate.
   A local checkout, build, server, or origin change also reopens this gate.

Missing or failed browser proof blocks merge. CI, code review, and post-merge mutation proof supply zero substitute evidence.
If permission or safe isolation is unavailable, report the gap to the driver and retain the merge hold.
Treat this as an instruction gate; source-contract checks establish zero actual browser execution.

## 11. Closing pass

Run the [completion-gate review](../SKILL.md#completion-gate-review) on the exact pushed head.
Send real findings to step 7, then return to step 10.

## 12. Completion gate

Apply the [completion gate](../SKILL.md#completion-gate).

## 13. Handoff

Report the direct PR URL, head SHA, user outcome, and links for remaining owner actions.
List permitted deferred findings under `Deferred` with reasons. Group security findings by mechanism and give a hardening proposal for each.
Link existing Linear tickets. Create missing tickets only in the verified, authorized team. Keep entries with routing gaps and report the gaps.
Send the list to the chief for batched owner review. Include it in the standalone result.
