# Scope and coverage

## Resolve the scope

Fetch the remote trunk when permitted. Resolve the default base with `git rev-parse --abbrev-ref origin/HEAD`.
Populate an unset ref with `git remote set-head origin --auto` when permitted.
If unavailable, probe `@{upstream}`, local `main`, then `HEAD~1`. Verify the base and record unavailable evidence.
Use the committed range and `git diff HEAD` by default. Include relevant untracked files.

For an explicit PR, use its actual base, head, and diff, even when closed or merged. Use `gh pr diff N --repo owner/repo` for `owner/repo#N`.
For an explicit branch, compare its committed head with the resolved base. For a path, restrict both scopes to that path.
Verify PR repository identity with `gh repo view --json nameWithOwner -q .nameWithOwner`.
Apply the [scope and evidence checks](../SKILL.md#scope-and-evidence). Exclude lockfiles, minified bundles, and snapshots. Keep empty targets within scope.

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

Give each verifier the candidate and the [scoped evidence](../SKILL.md#scope-and-evidence). Apply the [findings contract](../SKILL.md#findings-contract).
Quote the defect line for `CONFIRMED` or the disproof for `REFUTED`. Refute issues outside touched or re-exposed behavior.
Check the implementation and CI coverage directly. Intent, a suppression, or detection by another check does not disprove a defect.
