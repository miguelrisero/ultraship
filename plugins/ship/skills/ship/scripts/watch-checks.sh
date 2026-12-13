#!/usr/bin/env bash
# Wait for the required checks on a PR. Exit 0 when all pass, 1 on a failure,
# 2 when no required check starts within the start timeout, 3 on the overall timeout,
# 4 when the base branch's required contexts cannot be determined, 5 when the PR branch conflicts and a required
# check has no report, because no new run starts on a conflicting PR. A conflicting PR whose required checks
# all pass exits 0 with a conflict line. A base branch that requires no check makes every check reported on the head
# required; exit 4 when the head then reports none within the start timeout.
# A required context in QUEUE_ONLY_CONTEXTS is not awaited while the head has no report for it: the output prints
# `queue-only, not awaited: <context>`, and the other required contexts decide. Once it reports, it is awaited.
# Polls read pr_state.py snapshots as references/ci-and-locks.md#github-quota describes; PR_STATE_CMD is a test hook.
# Before exit 0, the script reads the snapshot base's required list past its one-hour cache and judges the same
# snapshot again. A run does that once per base, so a later pass on a base it read before ends still pending (exit 3).
# After a good read, the output starts with `head <SHA>`, the head that the result judges.
# Usage: watch-checks.sh <PR URL or number> [start-timeout-seconds] [timeout-seconds]
set -euo pipefail
. "$(dirname -- "${BASH_SOURCE[0]}")/installed-copy.sh"

pr="${1:?usage: watch-checks.sh <PR> [start-timeout] [timeout]}"
start_timeout="${2:-600}"
timeout="${3:-5400}"
interval=300
# The contexts a merge queue reports only after `/merge`, one per line.
QUEUE_ONLY_CONTEXTS='Merge Queue Gate'
waited=0
started="$(date +%s)"
reader=(python3 "$(dirname -- "${BASH_SOURCE[0]}")/pr_state.py")
state_py="${reader[1]}"
[ -z "${PR_STATE_CMD:-}" ] || reader=("$PR_STATE_CMD")

err="$(mktemp)"
skips="$(mktemp)"
trap 'rm -f "$err" "$skips"' EXIT
reason() {
  local line
  line="$(head -n 1 "$err")"
  printf '%s' "${line#pr_state.py: }"
}
judged() {
  [ -z "${head:-}" ] || echo "head $head"
}
# Print the snapshot on stdin as one PR line (fields joined by \x1f, so an empty field keeps its place),
# then one tab-separated line per check: bucket, name, link, isRequired, runId, runCreatedAt, draft-dependent skip.
# The PR line ends with two space-separated lists of run IDs: the check suites that failed at startup
# ("?" for no run), and the unfinished check suites of a workflow run.
table() {
  python3 -I -c '
import json, runpy, sys
s = json.load(sys.stdin)
bad = set()
if not s["isDraft"] and s["readyAt"] and any(c["conclusion"] == "SKIPPED"
                                             for c in s.get("runSkips", s["checks"])):
    # Every run that started while the PR was a draft and skipped a job is draft-dependent.
    bad = {str(c["runId"]) for c in runpy.run_path(sys.argv[1])["draft_skip_rows"](s)}
startup = " ".join(str(u["runId"] or "?") for u in s["suites"] if u["conclusion"] == "STARTUP_FAILURE")
unfinished = " ".join(str(u["runId"]) for u in s["suites"] if u["runId"] and u["status"] != "COMPLETED")
print("\x1f".join(["/".join(s["url"].split("/")[3:5]), s["baseRefName"], s["headRefOid"], str(s["isDraft"]).lower(),
                   s["mergeable"] or "", s["mergeStateStatus"] or "", s["readyAt"] or "", startup, unfinished]))
for c in s["checks"]:
    fields = ["" if c[k] is None else str(c[k])
              for k in ("bucket", "name", "link", "isRequired", "runId", "runCreatedAt")]
    print("\t".join(fields + ["True" if str(c["runId"]) in bad else ""]))
' "$state_py"
}

good=
known=
every=
listed=
# `confirmed_base` names the base whose list, read past the cache, is in `listed`. `confirmed_bases` holds every
# base that the run read past the cache, one per line.
confirmed_base=
confirmed_bases=
spent=
head=
cache=()
while :; do # bound: the start and remaining deadlines exit the loop
  rows=
  queued=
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
    IFS=$'\x1f' read -r repo base head draft mergeable merge_state ready startup unfinished \
      <<<"$(head -n 1 <<<"$parsed")"
    checks="$(tail -n +2 <<<"$parsed")"
    if [ "$mergeable" = CONFLICTING ] || [ "$merge_state" = DIRTY ]; then conflict="branch conflicts with $base"; fi
    # The required list comes from classic protection and branch rules, read once per base through a one-hour cache.
    # `known` names the base of `listed`, so a PR whose base changes gets the new base's list.
    if [ "$known" != "$base" ]; then
      status=0
      listed="$("${reader[@]}" required "$repo" "$base" 2>"$err")" || status=$?
      if [ "$status" -eq 0 ]; then
        known=$base
        confirmed_base=
        every=
        # Both reads succeeded with no contexts: the base requires nothing, so every reported check must pass.
        [ -n "$listed" ] || every=1
      elif [ "$status" -eq 75 ]; then
        known=
        note="required contexts read failed: $(reason)"
      else
        judged
        echo "cannot determine required contexts: $(reason)"
        exit 4
      fi
    fi
  fi
  # A pass judges the same snapshot once more, against a required list read past the cache.
  while [ -n "$known" ] && [ -z "$note" ]; do # bound: the second judgement has confirmed_base set and exits or breaks
    shown="$(cut -f2 <<<"$checks" | sed '/^$/d')"
    if [ -n "$every" ]; then
      required="$(sort -u <<<"$shown")"
    else
      # A check that GitHub marks required counts too, so a list cached before a protection change misses nothing.
      required="$(printf '%s\n%s\n' "$listed" "$(awk -F'\t' '$4 == "True" {print $2}' <<<"$checks")" |
        sed '/^$/d' | sort -u)"
    fi
    # A PR can have been a draft, and some workflows start no run on ready_for_review. So on a ready PR, a green
    # row from an Actions run counts when the run was created at or after the latest ready_for_review event,
    # or skipped no job. A re-run keeps created_at and replays the draft payload.
    # On a base that requires no check, an unfinished workflow run can still add checks, so it holds the
    # wait, and a run that failed at startup reports no check, so its check suite fails the wait.
    rows="$(REQUIRED="$required" DRAFT="$draft" READY="$ready" SKIPS="$skips" EVERY="$every" REPO="$repo" \
      STARTUP="$startup" UNFINISHED="$unfinished" awk -F'\t' -v OFS='\t' '
      BEGIN { n = split(ENVIRON["REQUIRED"], names, "\n"); for (i = 1; i <= n; i++) required[names[i]] = 1 }
      $2 == "" { next }
      {
        row[++count] = $0
        if ($7 == "True") skipped[$5] = 1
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
        for (i = 1; i <= n; i++) print "pending", "workflow run " active[i], runs active[i]
      }' <<<"$checks")"
    # A conflicting PR starts no new run, so a required check with no report never arrives: skip the start wait.
    if [ -z "$rows" ] && [ -z "$conflict" ]; then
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
        # Any report on the head, counted or not, makes a queue-only context an ordinary required context.
        if grep -Fxq -- "$name" <<<"$QUEUE_ONLY_CONTEXTS" && ! grep -Fxq -- "$name" <<<"$shown"; then
          queued+=$'\n'"queue-only, not awaited: $name"
        elif [ -n "$name" ] && ! grep -Fxq -- "$name" <<<"$reported"; then
          rows+=$'\n'"pending"$'\t'"$name"$'\t'
          missing=1
        fi
      done <<<"$required"
      buckets="$(cut -f1 <<<"$rows")"
      # The output lists the queue-only contexts after the rows that decide the result.
      rows+="$queued"
      if grep -qxE 'fail|cancel' <<<"$buckets"; then
        judged
        printf '%s\n' "$rows"
        exit 1
      fi
      # gh puts skipped and neutral conclusions in `skipping`; GitHub accepts both for a required check.
      if ! grep -qvxE 'pass|skipping' <<<"$buckets"; then
        if [ "$confirmed_base" != "$base" ]; then
          # The cached list can predate a newly required context that has no report yet.
          if grep -Fxq -- "$base" <<<"$confirmed_bases"; then
            # The run read this base's list past the cache before, and another base came between.
            spent=1
            note="required contexts for base $base were read past the cache once in this run; start a new wait"
            break
          fi
          status=0
          fresh="$(PR_STATE_SOURCE=github "${reader[@]}" required "$repo" "$base" 2>"$err")" || status=$?
          if [ "$status" -eq 0 ]; then
            confirmed_base=$base
            confirmed_bases+="$base"$'\n'
            listed=$fresh
            every=
            [ -n "$listed" ] || every=1
            rows=
            queued=
            missing=
            : >"$skips"
            continue
          elif [ "$status" -eq 75 ]; then
            note="required contexts read failed: $(reason)"
            break
          fi
          judged
          echo "cannot determine required contexts: $(reason)"
          exit 4
        fi
        judged
        printf '%s\n' "$rows"
        [ -z "$conflict" ] || echo "$conflict; the merge path must resolve it"
        exit 0
      fi
    fi
    break
  done
  if [ -n "$conflict" ] && [ -n "$missing" ]; then
    judged
    echo "$conflict; CI will not start"
    exit 5
  fi
  elapsed=$(($(date +%s) - started))
  [ "$elapsed" -le "$waited" ] || waited=$elapsed
  if [ "$waited" -ge "$timeout" ] || [ -n "$spent" ]; then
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
