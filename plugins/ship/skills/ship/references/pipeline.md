# Ship pipeline

See [Arguments](../SKILL.md#arguments).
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
Above row folders, list files with Grep `output_mode: files_with_matches`; the hook refuses Glob.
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
- Premises, each with a falsifier. Check each falsifier before step 3. Return to planning on a falsified premise. Apply the important planning rework rule when applicable.
- A conformance snapshot: the acceptance checks the finished branch must meet.
- The CI cost from the [planner's return list](../../../references/planner.md), after the removals the rule at the top of this file requires.

Require prior confirmation only when the important planning gate applies.
Run `ship:panel design` on the frozen plan before step 3 for design-heavy work.

### Important planning

Use this route only for important planning, such as architecture, contracts, migrations, security, and billing.
Apply the [helper standing request](owner-decisions.md#helper-standing-request) to every brief, including fallbacks.
List exact permitted paths and exclusions. Apply the reviewer search rules and [security review triage](#security-review-triage) above.
Share only authorized evidence. Keep secrets, protected content, and confidential data outside the brief and any external query.

Record the planner that authored the draft. Freeze the draft and the repository SHA.
Freeze each evidence item outside the commit in a permitted read-only snapshot. Record its path and SHA256 in an evidence manifest.
Use an empty manifest when the commit contains all evidence.
Put the repository SHA, the plan SHA256, and the evidence manifest SHA256 in every brief and review record.

1. Dispatch one independent [plan refuter](roster.md#seat-details) to refute the frozen draft.
   Give the refuter the draft, evidence locations, constraints, and falsifiers without earlier verdicts or coordinator conclusions.
   Ask for counterexamples to material premises, alternatives that meet the constraints, and missing checks, with cited evidence.
2. Resolve each material finding with cited evidence or a change to the plan. Record its disposition separately from the plan.
   Freeze the final plan. Return to refutation if it adds a material decision, premise, or scope outside the reviewed draft.
3. Start a fresh verification reviewer from the [roster rule](roster.md#peak-window-rule). Give it only the frozen final plan, its evidence, and the brief rules above.
   Give the confirmer this task: "Confirm the exact final plan against its evidence and falsifiers. Report a verdict with coverage."

Leave `model` unset. Use the [roster](roster.md) for unavailable or ineligible seats and record substitutions.
Record each amendment author's model. Treat each amendment author as a plan author.
Skip any seat whose pinned model authored the plan or served in the other round. Never use a fallback to bypass a refusal.
Use a new agent for each replacement. Require each verdict to name the reviewed identities and its coverage.

**Pass rule.** Pass the exact final plan only with zero P0 and zero P1 findings and a recorded disposition for each P2 and P3 finding.
Use the [shared reviewer severity scale](../../../references/panel-reviewer.md). Record each disposition on the run board as fixed, ticketed, or a named follow-up.
An implementation requirement is a confirmation finding that asks only for code or test results that cannot exist before implementation.
It qualifies only when the final plan already names the slice and check that produce them. The confirmer verifies each classification.
Keep each unverified classification at its reported severity.
A confirmed implementation requirement does not count toward the pass thresholds.
Record each implementation requirement verbatim on the run board. Carry it into each dependent slice brief and the [completion-gate](../SKILL.md#completion-gate) review brief.
The completion-gate review reports each requirement as met or unmet. Each unmet or unreported requirement is a P1 finding at that head.

Recompute the plan, manifest, and snapshot digests before each review or dependent dispatch and before accepting each verdict.
Keep the plan and dependent work pending on missing, unreadable, or mismatched evidence or plan digests.
Keep them pending when a verdict's reviewed repository SHA, plan SHA256, or manifest SHA256 differs from the frozen identity.
Keep them pending on a missing, incomplete, or stale round, or on an unresolved material contradiction.

**Rework rule.** Allow one automatic rework attempt per planning scope after the initial attempt.
Count every return to planning or refutation as an attempt, also after a failed confirmation or an evidence change.
Record the count on the run board before automatic rework.
In each rework attempt, amend and freeze the plan.
Apply step 2 to the amendment.
Have a refuter recheck the findings that the amendment answers. Then run a fresh confirmation of the new final plan.
Send a plan that needs another attempt, or has no route left, to the superior: the CoC, or the user in a standalone run.
The superior authorizes one more attempt, narrows the scope, or decides the blocked question.
A fresh confirmation follows the decision.
Record the authorization sender, time, and plan SHA256 on the run board.
A verified owner decision that resolves a blocking finding opens one more attempt for that finding. Apply the [owner-decision verification rules](owner-decisions.md#consume-and-finish).
The assigned driver alone dispatches planning reviews and keeps the rework count on the run board. A scope rename keeps its count.
Continue independent work. Route owner decisions through the [existing contract](owner-decisions.md) and preserve [execution admission](../SKILL.md#execution-admission).

Record each `plan-refute` and `plan-confirm` result on the run board as it returns.
Use the exact `agent-type@agent-id`, repository SHA, verdict, and frozen plan digest.
Mark planning passed on the board only after both rounds pass.
The reviews grant zero authority for implementation or publication.

## 3. Slices

Start every writer brief with `You may always` and `Only the owner` from the loaded writer definition. Keep the exact brief scope and its prohibitions.
Copy the [flaky guard lock rule](ci-and-locks.md#flaky-guard-lock) into every writer brief that can run the flaky-pattern guard.
Apply [Loaded instructions and refusals](owner-decisions.md#loaded-instructions-and-refusals).

For each slice, in order:

1. Dispatch a writer from the [roster rule](roster.md#peak-window-rule). Include the driver's spec, the worktree, the base SHA, the tests, and the commit authority.
2. Confirm the tests pass on the writer's head. When the brief bans local test execution, the writer runs no tests and CI or the coordinator's gated run proves them instead.
3. Dispatch a slice reviewer from the [roster rule](roster.md#peak-window-rule) on the diff at that SHA.
4. Send real P0 and P1 findings to the slice's writer under the [writer continuation rule](../SKILL.md#roles). Commit the fixed slice.

## 4. High panel

Freeze the branch head. Run `ship:panel high` on the branch diff against the conformance snapshot.

## 5. Review passes

For every PR, run passes 2 and 3 in parallel on the same frozen SHA.
Require passes 1–4 with status `ran`, and the five-row ledger, when the PR changes more than 200 product lines or touches a critical area.
Critical areas: billing, authentication, authorization, tenant isolation, migrations, security policy, or protected mutation rows.
Sum additions and deletions in `git diff --numstat <base>...<head>` against the PR base, excluding tests, docs, generated files and lockfiles.
Recheck the trigger when the base or head changes.

1. Count Better Review on the PR through [Babysit](../../babysit/SKILL.md#better-review) at step 10. When the repository had no `better-review/review` check on any PR in the last 30 days, record `not-run - Better Review not installed on <repo>`.
2. Run `ship:review` for a deep multi-agent review of the whole diff at the head or an ancestor plus a delta to the head.
3. Run `ship:review simplify` for the `/simplify` cleanup pass over the diff.
4. Use the independent [completion-gate review](../SKILL.md#completion-gate-review) of the whole diff by a fresh session with no commits in the PR.
5. Record the fixed CodeRabbit row below. Never run CodeRabbit.

Fix findings in new commits. Only the last fix commit may stay unreviewed for the ledger. Keep all exact-head reviews.

For triggered PRs, post a ledger comment from step 9 onward, and post a new one after each pass and push; the newest ledger comment counts. Use one row per pass:

```text
pass | seat (engine + effort, session) | range reviewed base..sha | status (ran / incomplete / not-run + reason) | findings and disposition (fixed in <sha> / rejected + reason)
5 | CodeRabbit | — | not-run - CodeRabbit decommissioned by owner policy, 28 Sep | —
```

End with `Ledger at <head>: NO REVIEW OWED - 0 unread units` or `Ledger at <head>: unread commits: <sha list>`.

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
   Require an empty `refs/replace` namespace when collecting evidence.
   If `custody` prints `main_tip=no`, merge the current `origin/main` tip before any push, even with a recorded base. Resolve any new row conflict with the row tools. Repeat the independent row review at the integrated head under [step 7](../../../agents/driver.md#lane-owned-row-route).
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

   - When a push needs a coordinator's push word, the lane runs
     `python3 -I "${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/push_window.py" record <worktree> <run-scratch>/push-window-<yyyymmddThhmmssZ>.json`
     when it receives the relayed word, and `push_window.py check` with the same arguments in the push minute.
     The file name carries the UTC time the lane receives the word, so each relayed word gets a new record file.
     Push only on exit 0. Exit 1 voids the word, so ask the coordinator again with the printed reasons.
   - Revalidate the [site binding](owner-decisions.md#site-binding) for this push.
     With a profile, require the exact owner of the brief's intended repository in `org.allow`.
     Keep the independent approved push URL check for that same repository.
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
For `merge.method=ready`, the invoking driver runs [customer readiness](pr-state.md#customer-readiness) once with the complete board.
Return its successful maintainer handoff or hold. End here before merge commands, waits and post-merge work.

## 13. Handoff

Report the direct PR URL, head SHA, user outcome, and links for remaining owner actions.
List permitted deferred findings under `Deferred` with reasons. Group security findings by mechanism and give a hardening proposal for each.
Skip tracker operations when the profile has an empty `tracker`.
Otherwise, link existing Linear tickets. Create missing tickets only in the verified, authorized team. Keep entries with routing gaps and report the gaps.
Send the list to the chief for batched owner review. Include it in the standalone result.
