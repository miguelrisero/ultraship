# Scope and coverage

## Resolve the scope

Fetch the remote trunk when permitted. Resolve the default base with `git rev-parse --abbrev-ref origin/HEAD`.
Populate an unset ref with `git remote set-head origin --auto` when permitted.
If unavailable, probe `@{upstream}`, local `main`, then `HEAD~1`. Verify the base and record unavailable evidence.

- Explicit PR: verify the repository with `gh repo view --json nameWithOwner -q .nameWithOwner`. Use the PR's actual base, head, and diff, even when closed or merged. Use `gh pr diff N --repo owner/repo` for `owner/repo#N`.
- Explicit branch: compare its committed head with the resolved base.
- Default: review the current branch's committed range and working tree (`git diff HEAD` plus relevant untracked files). For a path, restrict both scopes to that path.

## Freeze the evidence

Exclude generated and vendored content, lockfiles, minified bundles, and snapshots.
Check command success and `git diff --stat` against the intended scope. A failed scope command blocks review. An empty scope permits an empty findings array without widening the target.
Capture the base SHA, reviewed head SHA, working-tree diff, scoped paths, and applicable instructions.
Include intent from commits and the PR body, CI configuration, and relevant history or prior feedback.
For a remote target, supply file content from its reviewed SHA. Never verify remote hunks against unrelated local files.
Record a scoped content fingerprint alongside HEAD, including staged, unstaged, and relevant untracked content.

## Coverage lenses

- Inspect every hunk, enclosing function, and changed contract across callers, callees, wrappers, and proxies. Check language and platform behavior.
- Locate the remaining enforcement for removed behavior. Check relocated guards, defaults, nondeterministic hashes, lock scope, side effects, and test setup and teardown.
- Find reusable helpers and simpler equivalent forms. Trace sibling callers for fixes that belong in shared code. Identify concrete maintenance cost or wasted work.
- Check scoped instructions, comments, history, and prior reviews for invariants. Cite the applicable rule, protecting commit, or direct PR URL.

## Coordinator history collection

Check `git rev-parse --is-shallow-repository` before using blame.
If shallow, deepen with `git fetch --unshallow` when permitted; otherwise record unavailable history coverage.

Map recent file commits to PRs with `git log -n 20 --format=%H -- <path>` and `gh api repos/<owner>/<repo>/commits/<sha>/pulls`.
Exclude the current PR. Skip unpublished SHAs and record missing associations or access as coverage gaps.
Paginate inline comments, conversation comments, and reviews for each prior PR.

## Independent verification

Give each verifier the candidate and the [frozen evidence](#freeze-the-evidence). Apply the [findings contract](../SKILL.md#findings-contract).
Quote the defect line for `CONFIRMED` or the disproof for `REFUTED`. Refute issues outside touched or re-exposed behavior.
Check the implementation and CI coverage directly. Intent, a suppression, or detection by another check does not disprove a defect.
