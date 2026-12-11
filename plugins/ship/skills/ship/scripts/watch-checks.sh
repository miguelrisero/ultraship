#!/usr/bin/env bash
# Wait for the required checks on a PR. Exit 0 when all pass, 1 on a failure,
# 2 when no required check starts within the start timeout, 3 on the overall timeout,
# 4 when the base branch's required contexts cannot be determined, 5 when the PR branch conflicts and a required
# check has no report, because no new run starts on a conflicting PR. A conflicting PR whose required checks
# all pass exits 0 with a conflict line. A base branch that requires no check makes every check reported on the head
# required; exit 4 when the head then reports none within the start timeout.
# Polls read pr_state.py snapshots as references/ci-and-locks.md#github-quota describes; PR_STATE_CMD is a test hook.
# After a good read, the output starts with `head <SHA>`, the head that the result judges.
# Usage: watch-checks.sh <PR URL or number> [start-timeout-seconds] [timeout-seconds]
# WATCH_CHECKS_IGNORE: exact context names, one per line; empty by default.
# Example: WATCH_CHECKS_IGNORE="Merge Queue Gate" watch-checks.sh 123
set -euo pipefail
. "$(dirname -- "${BASH_SOURCE[0]}")/installed-copy.sh"

pr="${1:?usage: watch-checks.sh <PR> [start-timeout] [timeout]}"
start_timeout="${2:-600}"
timeout="${3:-5400}"
interval=300
waited=0
started="$(date +%s)"
reader=(python3 "$(dirname -- "${BASH_SOURCE[0]}")/pr_state.py")
state_py="${reader[1]}"
[ -z "${PR_STATE_CMD:-}" ] || reader=("$PR_STATE_CMD")

err="$(mktemp)"
skips="$(mktemp)"
workflow_cache="$(mktemp)" || workflow_cache=
cache_path="$workflow_cache"
workflow_deadline=$((started + (timeout > 0 ? timeout : 45)))
trap 'rm -f "$err" "$skips" ${workflow_cache:+"$workflow_cache"}' EXIT
reason() {
  local line
  line="$(head -n 1 "$err")"
  printf '%s' "${line#pr_state.py: }"
}
judged() {
  [ -z "${head:-}" ] || echo "head $head"
}
unignored() {
  while IFS= read -r name; do
    if [ -n "$name" ] && ! grep -Fxq -- "$name" <<<"${WATCH_CHECKS_IGNORE:-}"; then printf '%s\n' "$name"; fi
  done
}
# Print the snapshot on stdin as one PR line (fields joined by \x1f, so an empty field keeps its place),
# then one tab-separated line per check: bucket, name, link, isRequired, runId, runCreatedAt, draft-dependent skip.
# The PR line includes the startup failure and unfinished run IDs, followed by the workflow cache status.
table() {
  python3 -I -c '
import json, runpy, sys
from pathlib import Path
s = json.load(sys.stdin)
bad = set()
cache_failed = False
if not s["isDraft"] and s["readyAt"] and any(c["conclusion"] == "SKIPPED"
                                             for c in s.get("runSkips", s["checks"])):
    state = runpy.run_path(sys.argv[1])
    candidates = state["draft_skip_rows"](s)
    if candidates and "runSkips" not in s:
        # A snapshot from an older reader can hide a skip behind a newer report, so prove nothing from it.
        bad = {str(c["runId"]) for c in candidates}
    elif candidates:
        cache_path = Path(sys.argv[2])
        try:
            if not sys.argv[2]:
                raise OSError("workflow cache unavailable")
            cached = cache_path.read_text()
            cache = json.loads(cached) if cached else {}
            bad = state["draft_skips"](s, candidates, cache, int(sys.argv[3]))
            cache_path.write_text(json.dumps(cache))
        except (OSError, ValueError, AttributeError, TypeError):
            bad = {str(c["runId"]) for c in candidates}
            cache_failed = True
startup = " ".join(str(u["runId"] or "?") for u in s["suites"] if u["conclusion"] == "STARTUP_FAILURE")
unfinished = " ".join(str(u["runId"]) for u in s["suites"] if u["runId"] and u["status"] != "COMPLETED")
print("\x1f".join(["/".join(s["url"].split("/")[3:5]), s["baseRefName"], s["headRefOid"], str(s["isDraft"]).lower(),
                   s["mergeable"] or "", s["mergeStateStatus"] or "", s["readyAt"] or "", startup, unfinished,
                   "failed" if cache_failed else ""]))
for c in s["checks"]:
    fields = ["" if c[k] is None else str(c[k])
              for k in ("bucket", "name", "link", "isRequired", "runId", "runCreatedAt")]
    print("\t".join(fields + ["True" if str(c["runId"]) in bad else ""]))
' "$state_py" "$cache_path" "$workflow_deadline"
}

good=
known=
every=
listed=
head=
cache=()
while :; do # bound: the start and remaining deadlines exit the loop
  rows=
  note=
  conflict=
  # Only a poll that judges the checks sets it, so a failed read retries.
  missing=
  : >"$skips"
  status=0
  snapshot="$("${reader[@]}" snapshot "$pr" ${cache[@]+"${cache[@]}"} 2>"$err")" || status=$?
  [ "$status" -ne 0 ] || parsed="$(table <<<"$snapshot" 2>"$err")" || status=4
  if [ "$status" -ne 0 ]; then
    if [ "$status" -ne 75 ] && [ -z "$good" ]; then
      echo "cannot determine required contexts: PR read failed: $(reason)"
      exit 4
    fi
    note="PR state read failed: $(reason)"
  else
    good=1
    # After a good live read, later polls can use a server answer polled after this script started.
    cache=(--cache-since "$started")
    IFS=$'\x1f' read -r repo base head draft mergeable merge_state ready startup unfinished cache_failed \
      <<<"$(head -n 1 <<<"$parsed")"
    [ -z "$cache_failed" ] || cache_path=
    checks="$(tail -n +2 <<<"$parsed")"
    if [ "$mergeable" = CONFLICTING ] || [ "$merge_state" = DIRTY ]; then conflict="branch conflicts with $base"; fi
    # The required list comes from classic protection and branch rules, read once per run through a one-hour cache.
    if [ -z "$known" ]; then
      status=0
      listed="$("${reader[@]}" required "$repo" "$base" 2>"$err")" || status=$?
      if [ "$status" -eq 0 ]; then
        known=1
        # Both reads succeeded with no contexts: the base requires nothing, so every reported check must pass.
        [ -n "$listed" ] || every=1
        if [ -z "$every" ] && [ -z "$(unignored <<<"$listed")" ]; then
          judged
          echo "cannot determine required contexts for $repo base $base: WATCH_CHECKS_IGNORE removed every required context"
          exit 4
        fi
      elif [ "$status" -eq 75 ]; then
        note="required contexts read failed: $(reason)"
      else
        judged
        echo "cannot determine required contexts: $(reason)"
        exit 4
      fi
    fi
  fi
  if [ -n "$known" ] && [ -z "$note" ]; then
    shown="$(cut -f2 <<<"$checks" | sed '/^$/d')"
    if [ -n "$every" ]; then
      required="$(unignored <<<"$shown" | sort -u)"
    else
      # A check that GitHub marks required counts too, so a list cached before a protection change misses nothing.
      required="$(printf '%s\n%s\n' "$listed" "$(awk -F'\t' '$4 == "True" {print $2}' <<<"$checks")" |
        unignored | sort -u)"
    fi
    # A PR can have been a draft, and some workflows start no run on ready_for_review. So on a ready PR, a green
    # row from an Actions run counts when the run was created at or after the latest ready_for_review event,
    # or every skipped job has a draft-independent condition. A re-run keeps created_at and replays the draft payload.
    # On a base that requires no check, an unfinished workflow run can still add checks, so it holds the
    # wait unless all its visible checks are ignored, and a run that failed at startup reports no check, so its
    # check suite fails the wait.
    rows="$(REQUIRED="$required" DRAFT="$draft" READY="$ready" SKIPS="$skips" EVERY="$every" REPO="$repo" \
      STARTUP="$startup" UNFINISHED="$unfinished" awk -F'\t' -v OFS='\t' '
      BEGIN { n = split(ENVIRON["REQUIRED"], names, "\n"); for (i = 1; i <= n; i++) required[names[i]] = 1 }
      $2 == "" { next }
      {
        row[++count] = $0
        if ($7 == "True") skipped[$5] = 1
        if ($5 != "") { visible[$5] = 1; if ($2 in required) held[$5] = 1 }
      }
      END {
        file = ENVIRON["SKIPS"]
        runs = "https://github.com/" ENVIRON["REPO"] "/actions/runs/"
        for (i = 1; i <= count; i++) {
          split(row[i], f, "\t")
          # On a protected base, only a report GitHub counts for the required context passes it.
          if (!(f[2] in required) || ENVIRON["EVERY"] == "" && f[4] != "True") continue
          bucket = f[1]
          if (ENVIRON["DRAFT"] != "true" && (bucket == "pass" || bucket == "skipping") && f[5] != "") {
            run = f[5]
            if (!(run in verdict)) {
              if (f[6] == "") verdict[run] = "pending"
              else if (ENVIRON["READY"] == "" || f[6] >= ENVIRON["READY"]) verdict[run] = "pass"
              else if (run in skipped) { verdict[run] = "pending"; print run >> file }
              else verdict[run] = "pass"
            }
            if (verdict[run] != "pass") bucket = "pending"
          }
          print bucket, f[2], f[3]
        }
        if (ENVIRON["EVERY"] == "") exit
        n = split(ENVIRON["STARTUP"], failed, " ")
        for (i = 1; i <= n; i++) {
          if (failed[i] == "?") print "fail", "workflow run", ""
          else print "fail", "workflow run " failed[i], runs failed[i]
        }
        n = split(ENVIRON["UNFINISHED"], active, " ")
        for (i = 1; i <= n; i++)
          if (!(active[i] in visible) || (active[i] in held)) print "pending", "workflow run " active[i], runs active[i]
      }' <<<"$checks")"
    # A conflicting PR starts no new run, so a required check with no report never arrives: skip the start wait.
    if [ -z "$rows" ] && [ -z "$conflict" ]; then
      if [ "$waited" -ge "$start_timeout" ] && [ -n "$every" ] && [ -n "$shown" ]; then
        judged
        echo "cannot determine required contexts for $repo base $base: WATCH_CHECKS_IGNORE removed every required context"
        exit 4
      fi
      if [ "$waited" -ge "$start_timeout" ] && [ -n "$every" ]; then
        judged
        echo "cannot determine required contexts for $repo base $base: the base requires no check and the head reports none"
        exit 4
      fi
      if [ "$waited" -ge "$start_timeout" ]; then
        judged
        echo "no required checks started after ${waited}s"
        exit 2
      fi
    else
      [ -n "$rows" ] || missing=1
      # GitHub starts no ready-state run on a conflicting PR, so a draft-era run that skipped a job never counts.
      [ -z "$conflict" ] || [ ! -s "$skips" ] || missing=1
      reported="$(cut -f2 <<<"$rows")"
      while IFS= read -r name; do
        if [ -n "$name" ] && ! grep -Fxq -- "$name" <<<"$reported"; then
          rows+=$'\n'"pending"$'\t'"$name"$'\t'
          missing=1
        fi
      done <<<"$required"
      buckets="$(cut -f1 <<<"$rows")"
      if grep -qxE 'fail|cancel' <<<"$buckets"; then
        judged
        printf '%s\n' "$rows"
        exit 1
      fi
      # gh puts skipped and neutral conclusions in `skipping`; GitHub accepts both for a required check.
      if ! grep -qvxE 'pass|skipping' <<<"$buckets"; then
        judged
        printf '%s\n' "$rows"
        [ -z "$conflict" ] || echo "$conflict; the merge path must resolve it"
        exit 0
      fi
    fi
  fi
  if [ -n "$conflict" ] && [ -n "$missing" ]; then
    judged
    echo "$conflict; CI will not start"
    exit 5
  fi
  elapsed=$(($(date +%s) - started))
  [ "$elapsed" -le "$waited" ] || waited=$elapsed
  if [ "$waited" -ge "$timeout" ]; then
    judged
    [ -z "$rows" ] || printf '%s\n' "$rows"
    echo "checks still pending after ${waited}s"
    [ -z "$note" ] || echo "$note"
    if [ -s "$skips" ]; then
      echo "run $(sort -u "$skips" | paste -sd, -) started while the PR was a draft and skipped a job; start a run while the PR is ready"
    fi
    exit 3
  fi
  pause=$interval
  if [ -n "$note" ] && grep -qiE 'rate limit|RATE_LIMITED|HTTP 429' "$err"; then
    pause="$(bash "$(dirname -- "${BASH_SOURCE[0]}")/gh-wait" limit "$interval")" || pause=$interval
  fi
  elapsed=$(($(date +%s) - started))
  [ "$elapsed" -le "$waited" ] || waited=$elapsed
  bound=$timeout
  if [ -n "$known" ] && [ -z "$note$rows$conflict" ] && [ "$start_timeout" -lt "$bound" ]; then
    bound=$start_timeout
  fi
  left=$((bound - waited))
  [ "$pause" -le "$left" ] || pause=$left
  if [ "$pause" -gt 0 ]; then
    sleep "$pause"
    waited=$((waited + pause))
  fi
done
