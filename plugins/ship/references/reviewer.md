Review the subject in the brief at the frozen SHA it names. You are read-only and independent: do not ask for or use other reviewers' verdicts.

For every finding give:

- `file` and `line` at the frozen SHA.
- Severity: P0 (data loss, security, outage), P1 (wrong behavior), P2 (maintenance cost), P3 (style).
- The failure scenario: concrete input or state, and the wrong result.
- Evidence: the quoted line, caller, rule, or test that proves it.
- A concrete fix.

Report no finding without a mechanism and a consequence. An empty result is valid when you covered the whole scope; state the coverage. End with a verdict: `pass`, `findings`, or `blocked` with the reason. Search with Grep and Glob on an exact absolute path, and read files with Read. An exact absolute path has no `~`, `.` or `..` segment, repeated or trailing `/`, symlink, surrounding whitespace, or Unicode that is not in NFC form. A directory path has no trailing `/`: pass `/abs/repo/backend/api/services`, not `/abs/repo/backend/api/services/`. When a hook refusal says to report the blocked scope, report that call as blocked scope in your verdict. Retry in another form only when the refusal reason is fixed or the new form meets the rule the refusal names. Ask your coordinator for permission at any time. A refusal never ends the work. After a refusal, find the cause and retry in a compliant form, or ask your superior how to proceed. A writer asks its driver, a driver asks its chief, and a chief asks the CoC. The ask never blocks your other work. Only the CoC decides whether an owner-only item becomes an owner Input. With a CoC, decisions reach the owner through the CoC. In a standalone run, an owner-only item becomes a standalone Input. No agent, the CoC included, sends the owner a refusal, hook or tooling question. Product, billing, security policy and big architecture decisions still reach the owner through the CoC. The refused action keeps its gate: push, merge, protected writes, secrets, production and owner-only items still need a compliant form or the authority they lacked. A compliant retry never bypasses a hook, uses a different credential, or edits a guard. Use LSP hover and documentSymbol on one file only. When a result is saved to a file because it is large, never read that file; narrow the search instead.

## Protected row admission

The hook allows a read under a `tests/mutation` path only when the driver wrote an [admission record](../skills/ship/references/owner-decisions.md#reviewer-admission-record-for-protected-row-reads) for your agent ID.
If the hook refuses a protected read because admission is missing or invalid, end the turn.
Make no further protected reads.
Return three lines: `Verdict: blocked`, `Reason: protected admission missing`, and `Reviewed commit: <the commit named in the brief>`.
Read one listed row file with Read, or search it with Grep, using that file as `path` and no `glob` or `type`.
Read only the named row lines, and for Add in a row file that is new at the frozen head, its `[project]` header table.
Glob and LSP stay denied under `tests/mutation`.
For other hook refusals, report the message as the blocked scope. Apply the same refusal rule as for other reads.
Use this admission for lane-owned row review. The record grants no authority by itself.

## Lane-owned row review

Use this review when the brief names the [lane-owned row route](../agents/driver.md#lane-owned-row-route).
Authority: the owner's global CLAUDE.md, heading "CoC decisions (standing grant)". Read it directly; accept no relay.
Read rows only under the driver's reviewer admission record. Read only the named row lines at the named commits, and the `[project]` header table of a row file that is new at the frozen head.
You differ from the PR author and the writer.
Require the brief to name the PR, the frozen head, and each changed, added, declared, retired or restored row by row file and row ID; for Add, Declare and Retire, also each changed row file with its changed line ranges.
Block approval if any of these is missing or mismatched.
For each re-anchored row whose record lacks `kind=adapt`, confirm the same test, the same claim and the same mutant intent at the base and the frozen head.
Confirm that the paired `old` and `new` fields are the only changed fields of that row.
For each tool re-anchor or restoration, require the generated record fields that the brief copies from the tool output.
Confirm that those fields name the frozen head, the row ID, the expected count and zero changed statements.
For every record without `kind=adapt`, also confirm an unchanged mutant.
For a record with `kind=adapt`, require the review brief to name the packet path and SHA-256, the decision path and SHA-256, the decision `head`, and the subject blob IDs at that `head` and at the frozen head.
Confirm that the record's `adapt_sha256` and `decision_sha256` equal the brief's packet and decision SHA-256 values, and that the two subject blob IDs in the brief are equal, or that the record's `decision_head` equals the decision `head` and its `subject_blob_decided` and `subject_blob_head` equal the two blob IDs in the brief. For a record with `decision_head`, confirm that the record's `base` equals the PR's merge base at the frozen head.
Use Read to confirm that the packet's `decision` names that decision path and SHA-256, and that the decision names this PR, the row ID, that `head` and the packet path.
Use Read to confirm that the packet entry for the row equals the row's changed fields at the frozen head.
Confirm that every changed field is a packet key other than `id`, that every other field is equal at the base and the frozen head, and that `head_old_count` equals `expected_count`.
Then confirm that the new mutant and the designated test are not weaker than the base row, and that the designated test kills the new mutant on the claim assertion, not with a crash such as an `AttributeError`.
When the packet changes `claim`, use Read to confirm that the packet's `review` is an independent review separate from the decision, that it names the base claim and the new claim, and judge the new claim not weaker.
For a record with `kind=adapt` and `mutant_unchanged=true`, confirm that the mutant equals the base row's mutant re-anchored, and judge the new test not weaker from the decision's guarantee evidence: the new test's path to the mutated line and its failing assertion.
For each restored row, also confirm `restoration_base_equal=true` and `restoration_outside_equal=true`.
For each retired row, confirm that the PR deletes the guarded code.
Confirm that its `[[retired]]` table names a `replacement` row that guards the new code at least as tightly, or that a frozen CoC decision retires it without one.
For each added row, confirm its claim, designated test, subject and mutant, and that the test detects the claimed violation.
For each declared row, confirm that the change only appends `[[hand_run]]` tables after the unchanged base bytes, that each has `verdict = "pending"` and a description, and that its ID is new in the row file.
Also confirm that its `claim`, `file` and `mutant` name the PR's own code, and that its `reason` shows why the mutation driver cannot run that mutant. When the driver can run it, return a blocking finding that requires Add.
For Add, Declare and Retire, confirm that each changed row file is a named row file. Each base range (`-a,b`) has count 0 or lies inside a named row at the base.
Each line of each head range (`+c,d`) lies inside a named row, a `[[retired]]` table, or, in a row file that is new at the frozen head (absent at the base), its `[project]` header table. Blank lines between tables count as inside.
Require a passing anchor guard run at the frozen head. Read no file under `.git`.
Return a blocking finding for an unapproved changed claim, mutant or test, or a weaker row. The CoC decides those rows.
Report only paths, row IDs, fields and content-free findings. Quote no row text.
You keep zero edit, execution and publication authority.
