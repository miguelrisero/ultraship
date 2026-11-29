# Decision recovery

## Bash custody denial

Keep the denied command unexecuted. Keep receipt state private.
Never read, write or reset the receipt store. Use only the diagnostic the hook returned.

1. Record the exact diagnostic and the blocked scope in the private lane record.
2. Include the loaded hook identity only if verified.
3. Mark the identity unknown when evidence is missing.
4. Send the record to the driver.

The driver routes the record to the hook maintainer. Continue independent work.
Keep the denial in force until its cause is fixed or the named rule permits the new form.
Follow the [loaded refusal rules](owner-decisions.md#loaded-instructions-and-refusals) and preserve every gate.

## CoC draft preflight

The CoC owns this pre-freeze check. A writer's pass supplies zero evidence for this requirement.

The CoC performs these steps:

1. Apply the [loaded refusal rules](owner-decisions.md#loaded-instructions-and-refusals) to select the applicable route.
2. Copy the nine parts below into the operative Markdown draft.
3. Replace the synthetic values with the exact decision text and bindings.
4. Obtain all six reference values independently of the draft.
5. Verify the sole corrected field and its exact replacement value independently of the draft.
6. Confirm that any `decision.` label names a real field in the cited decision and refers only to that field.
7. Put the verified values and correction in a separate JSON reference.
8. Verify the applying writer's exact role independently of the draft.
9. Run the checker on the exact draft to freeze and the separate reference.
10. Freeze only the exact bytes that passed the check.
11. Calculate the frozen file's SHA-256.
12. Match that digest against the checker's `draft_sha256` before delivery.

Hold delivery on a missing or mismatched digest. Require a new CoC check if any draft byte changes.
Use ordinary UTF-8 files for both inputs.

```sh
python3 -I <ship-root>/skills/ship/scripts/check-coc-decision.py <draft.md> <expected.json>
```

The checker reads up to 64 KiB per file. It rejects a symlink at either named file.
It treats cited paths as text and never opens them. Errors name only a field or section and a generic problem.
On success, `draft_sha256` gives the SHA-256 of the exact draft bytes the checker read.
A pass grants zero access or retry authority. Keep the refusal pending on any mismatch.

Verify every grant term through its applicable route. Verify the cited decisions, their digests and the proposal separately.
Keep the CoC freeze and all applicable writer verification steps. A custody denial stays in force independently of this check.

## Operative draft template

Keep the title labels, the eight section headings, the blank lines and the `json` fences in this order.
Use LF for the Markdown structure. Use one JSON value per section and keep object keys unique.
Use a JSON string to quote the verbatim refusal and a JSON array of strings for the conditions.
Keep each condition in its recorded order. Encode line breaks as `\n` or `\r\n` and tabs as `\t`.
Keep all original spaces and backticks inside the quoted strings. Use JSON escaping for quotes and backslashes.

Use an absolute path and a lowercase SHA-256 for each citation. List each past decision path once.
Use the full GitHub PR URL and its exact `owner/repository`. Use full lowercase Git commit IDs.
Use the lane's exact branch name and the applying writer's exact role, such as `writer--sol`.
Use lowercase letters and digits in the role suffix. Separate suffix words with single hyphens.
Match the ruling's scope and integer ordinal to the title. Use the exact applicable grant in the ruling.
Use the same correction label in `Ruling` and `Corrected field`.

| Template part | Canonical correction labels |
| --- | --- |
| Title and ruling | `scope`, `ordinal`, `utc`, `grant` |
| Writer refusal | `refusal` |
| Past decisions | `past_decisions` |
| Bindings | `repository`, `pr_url`, `branch`, `writer`, `source_commit` |
| Frozen proposal | `proposal_path`, `proposal_sha256`, `head` |
| Unchanged conditions | `conditions` |
| Next action | `next_action` |

Repeat the exact template value for its canonical label. Use `pr_url` for the PR identity, including the title's PR number.
Use `decision.<lowercase_snake_case>` only for a field unique to the underlying decision, such as `decision.row_extent`.
Use a JSON string for that field's new value. Keep template labels and aliases out of the `decision.` namespace.
The checker also reserves `path`, `sha256`, `field`, `value` and `pr_number` in that namespace.
Verify the single-field scope and the grant separately.
The checker compares the six reference values, the correction label and the replacement value with the separate reference.

````markdown
# CoC decision: PR #7 | Scope: fixture row | Correction: 2 | UTC: 2026-11-29T12:34:56Z

## Ruling

```json
{"scope": "fixture row", "grant": "CoC decisions (standing grant)", "ordinal": 2, "field": "pr_url"}
```

## Writer refusal

```json
"  The `pr_url` field is missing.\nKeep this attempt pending."
```

## Past decisions

```json
[
  {"path": "/synthetic/absent/prior.md", "sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
]
```

## Corrected field

```json
{"field": "pr_url", "value": "https://github.com/bettergroupinc/fixture/pull/7"}
```

## Bindings

```json
{
  "repository": "bettergroupinc/fixture",
  "pr_url": "https://github.com/bettergroupinc/fixture/pull/7",
  "branch": "fix/fixture",
  "writer": "writer--sol",
  "source_commit": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
}
```

## Frozen proposal

```json
{
  "path": "/synthetic/absent/proposal.md",
  "sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
  "head": "dddddddddddddddddddddddddddddddddddddddd"
}
```

## Unchanged conditions

```json
["Keep the `test` field.  \n\tKeep its selector.", "Keep publication blocked."]
```

## Next action

```json
"Verify the complete grant."
```
````

## Separate reference

Include these six reference fields and one `correction` object. Use exactly `field` and `value` in that object.
Keep the replacement value's JSON type and exact content. Use independently verified evidence for every value.

```json
{
  "pr_url": "https://github.com/bettergroupinc/fixture/pull/7",
  "branch": "fix/fixture",
  "writer": "writer--sol",
  "source_commit": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "refusal": "  The `pr_url` field is missing.\nKeep this attempt pending.",
  "conditions": ["Keep the `test` field.  \n\tKeep its selector.", "Keep publication blocked."],
  "correction": {"field": "pr_url", "value": "https://github.com/bettergroupinc/fixture/pull/7"}
}
```
