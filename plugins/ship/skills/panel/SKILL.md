---
name: panel
description: Run an independent cross-model review panel (light, design, high, or final) on a frozen subject such as a plan, branch diff, or decision, and return an evidence-based verdict. Use for an explicit panel or council request, or a ship pipeline panel step.
argument-hint: "[light|design|high|final] [<type>|custom <p1,p2,...>] <subject> | list [<type>]"
allowed-tools: Read, Grep, Glob, LSP, WebFetch, WebSearch, Agent, SendMessage, Bash(git:*), Bash(gh:*)
---

# Panel

Return one verdict from independent model seats that review the same frozen subject. Default tier: `high`.

## Arguments

- `[tier] [<type>] <subject>`: infer the type when absent.
- `[tier] custom <p1,p2,...> <subject>`: use 3 to 6 bundled persona names. Validate them before dispatch.
- `list` or `list <type>`: print the tiers, types, and personas without dispatch.
- An empty or unclear subject: ask one question.

## Dispatch

Every initial, verification, and replacement brief lists permitted paths and exclusions.
Require this field and these sentences verbatim in every brief:

```text
Readable files: <exact absolute paths or directories in backticks that the agent may read, including every path its brief, route or agent definition requires; every other path is out of scope>
After a hook refusal, retry in another form when the refusal reason is fixed or the new form meets the rule the refusal names. You may always ask your superior for permission to run the refused command.
Never print a key value; never post outside bettergroupinc and miguelrisero.
Never chain a glob listing into a write command.
```
A reviewer reports a refused call as blocked scope and continues other permitted scope.
[Loaded instructions and refusals](../ship/references/owner-decisions.md#loaded-instructions-and-refusals) sets the retry rule and the ask-your-superior rule.

Scope every search call to the permitted paths.
Exclude `tests/mutation/`, generated and vendored content, and any other brief exclusions.
Reviewers use Grep, Glob, and Read with exact absolute paths.
An exact absolute path has no `~`, `.` or `..` segment, repeated or trailing `/`, symlink, surrounding whitespace, or Unicode that is not in NFC form.
A directory path has no trailing `/`: `/abs/repo/backend/api/services`, not `/abs/repo/backend/api/services/`.
When a hook refusal says to report the blocked scope, reviewers report that call as blocked scope in the verdict.
Reviewers may retry that call in another form when the new form meets the rule the refusal names, or ask the coordinator for permission or a new brief.
Reviewers use LSP hover and documentSymbol on one file only.
Reviewers use no MCP (`mcp__`) tools.
Reviewers search only directories that contain no `tests/mutation/` directory.
Report a failed or empty scoped search to the coordinator; never widen the search scope.
An explicit repository-root path does not authorize broader discovery.

1. Read `${CLAUDE_SKILL_DIR}/references/panels.md` for the seats and persona lenses.
2. Read the selected `${CLAUDE_SKILL_DIR}/personas/<name>.md` files and `personas/_format.md`.
   Read each persona in this order: lens, checklist, scope limits, and reporting style.
3. Freeze the subject. For code, record the base SHA, head SHA, and diff. All seats get the same SHA.
4. Build one self-contained brief: subject, type, lenses, constraints, required decision, the required `Readable files` field and safety sentences above, absolute paths, SHAs, and the diff. Leave out your own conclusions and any other seat's output.
   Require flaky-risk findings with file, line, and mechanism for code subjects; use relevant evidence locations for plan subjects.
   Require explicit none with inspected scope when a seat finds no flaky risk.
   Copy the [security review triage block](../ship/references/pipeline.md#security-review-triage) into every seat brief, including fallback and replacement briefs.
5. In `high` and `final`, first prepare the optional [Neon seat](../ship/references/neon-seat.md#run): find the wrapper, write the brief file, and make the seat directory.
   Launch one Agent call per seat, together in one message. Use the scoped `ship:reviewer--*` names and leave `model` unset.
   In `high` and `final`, start the Neon seat in the same message. It never fills a missing seat.
6. On an unavailable seat, dispatch the next agent in its fallback chain from `${CLAUDE_PLUGIN_ROOT}/skills/ship/references/roster.md`. Seats with no fallback stay missing.

## Verdict

Read `${CLAUDE_SKILL_DIR}/references/synthesis.md` and return its report contract.

- Include flaky-risk findings with file, line, and mechanism for code subjects, or relevant evidence locations for plan subjects.
- State explicit none with inspected scope when the panel finds no flaky risk.
- Count one vote per model family. Two seats from one family count as one vote.
- A failed, empty, or refused seat is missing. A missing required seat makes the verdict `provisional`.
- Compute the quorum, the required seats and the verdict without the optional Neon seat. A present Neon vote adds evidence only. A Neon finding counts only at the severity that another seat or `ship:reviewer--sol` confirms ([Neon findings](../ship/references/neon-seat.md#findings)).
- Never invent a missing response or claim a full panel when a seat is missing.
- A panel gives advice. Implementation, commits, and publication need their own authority.
