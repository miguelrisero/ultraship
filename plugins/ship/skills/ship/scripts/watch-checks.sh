#!/usr/bin/env bash
# Wait for the required checks on a PR. Exit 0 when all pass, 1 on a failure,
# 2 when no required check starts within the start timeout, 3 on the overall timeout,
# 4 when the base branch's required contexts cannot be determined, 5 when the PR branch conflicts,
# so CI cannot start. A base branch that requires no check makes every check reported on the head required;
# exit 4 when the head then reports none within the start timeout.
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

if ! target="$(gh pr view "$pr" --json url,baseRefName,headRefOid,isDraft,number --jq '[(.url | split("/")[3:5] | join("/")), (.baseRefName | @uri), .headRefOid, (.isDraft | tostring), (.number | tostring)] | @tsv')" || [ -z "$target" ]; then
  echo "cannot determine required contexts: PR base lookup failed"
  exit 4
fi
IFS=$'\t' read -r repo base head draft number <<<"$target"
if [ -z "$repo" ] || [ -z "$base" ]; then
  echo "cannot determine required contexts: PR base is missing"
  exit 4
fi
# Read both protection sources once. Each poll reads the merge state and the checks once each,
# and on a base that requires no check, the head's workflow runs once.
# On a ready PR it reads the ready event list once until it succeeds. Each poll reads each green Actions run once,
# and the jobs of a run created before that event once.
err="$(mktemp)"
skips="$(mktemp)"
trap 'rm -f "$err" "$skips"' EXIT
# Only a 404 for absent classic protection means an empty classic set; every other error is unknown.
if ! classic="$(gh api "repos/$repo/branches/$base/protection/required_status_checks" --jq '.contexts[]' 2>"$err")"; then
  if grep -q 'HTTP 404' "$err" && grep -qE 'Branch not protected|Required status checks not enabled' "$err"; then
    classic=
  else
    echo "cannot determine required contexts: classic protection read failed: $(head -n 1 "$err")"
    exit 4
  fi
fi
if ! rules="$(gh api "repos/$repo/rules/branches/$base" --paginate --jq '.[] | select(.type == "required_status_checks") | .parameters.required_status_checks[].context' 2>"$err")"; then
  echo "cannot determine required contexts: branch rules read failed: $(head -n 1 "$err")"
  exit 4
fi
unignored() {
  while IFS= read -r name; do
    if [ -n "$name" ] && ! grep -Fxq -- "$name" <<<"${WATCH_CHECKS_IGNORE:-}"; then printf '%s\n' "$name"; fi
  done
}
required="$(printf '%s\n' "$classic" "$rules" | sed '/^$/d' | sort -u)"
every=
required_flag=--required
if [ -z "$required" ]; then
  # Both reads succeeded with no contexts: the base requires nothing, so every reported check must pass.
  # shortcut: an outside status that first posts after every workflow run finished is missed; a protected base avoids it.
  every=1
  required_flag=
fi
required="$(unignored <<<"$required")"
if [ -z "$every" ] && [ -z "$required" ]; then
  echo "cannot determine required contexts for $repo base $base: WATCH_CHECKS_IGNORE removed every required context"
  exit 4
fi

# Ship pushes only to a draft PR, and some workflows start no run on ready_for_review. So on a ready PR, a green
# row from an Actions run on the head counts when the run was created at or after the latest ready_for_review
# event, or skipped no job. A re-run keeps created_at and replays the draft payload; run_started_at moves.
# No event means the PR was never a draft. A failed lookup keeps the row pending and is retried each poll.
ready=
[ "$draft" = true ] || ready=ERROR
run_counts() {
  local run sha created skipped
  [ "$ready" != ERROR ] || return 1
  run="$(gh api "repos/$repo/actions/runs/$1" --jq '[.head_sha, .created_at] | @tsv' 2>/dev/null </dev/null)" || return 1
  IFS=$'\t' read -r sha created <<<"$run"
  [ -n "$head" ] && [ "$sha" = "$head" ] && [ -n "$created" ] || return 1
  if [ -z "$ready" ] || [[ ! "$created" < "$ready" ]]; then
    return 0
  fi
  skipped="$(gh api "repos/$repo/actions/runs/$1/jobs?filter=latest" --paginate \
    --jq '.jobs[] | select(.conclusion == "skipped") | .name' 2>/dev/null </dev/null)" || return 1
  [ -z "$skipped" ] || { printf '%s\n' "$1" >>"$skips"; return 1; }
}

while :; do # bound: the start and remaining deadlines exit the loop
  state="$(gh pr view "$pr" --json mergeable,mergeStateStatus --jq '.mergeable + " " + .mergeStateStatus' 2>/dev/null || true)"
  if grep -qE 'CONFLICTING|DIRTY' <<<"$state"; then
    echo "branch conflicts with $(printf '%b' "${base//%/\\x}"); CI will not start"
    exit 5
  fi
  if [ "$ready" = ERROR ]; then
    ready="$(gh api "repos/$repo/issues/$number/events" --paginate \
      --jq '.[] | select(.event == "ready_for_review") | .created_at' 2>/dev/null | tail -n 1)" || ready=ERROR
  fi
  : >"$skips"
  status=0
  active=
  if [ -n "$every" ]; then
    # Read runs before checks: a run that is complete here has all its check runs for the read below.
    active="$(gh api "repos/$repo/actions/runs?head_sha=$head&per_page=100" \
      --jq '.workflow_runs[] | select(.status != "completed" or .conclusion == "startup_failure")
        | "\(.id)\t\(.name) run\t\(if .status == "completed" then "fail" else "pending" end)\t\(.html_url)"' 2>/dev/null)" ||
      active=$'0\tworkflow runs read\tpending\t'
  fi
  rows="$(gh pr checks "$pr" ${required_flag:+"$required_flag"} --json bucket,name,link --jq '.[] | [.bucket, .name, .link] | @tsv' 2>"$err")" || status=$?
  if [ -n "$every" ]; then
    # A failed read stays pending; gh's "no checks reported" error means the head has no check yet.
    if [ "$status" -ne 0 ] && [ -z "$rows" ] && ! grep -q 'no checks reported' "$err"; then
      rows=$'pending\tchecks read\t'
    fi
    shown="$(cut -f2 <<<"$rows" | sed '/^$/d')"
    required="$(unignored <<<"$shown" | sort -u)"
    # An unfinished run can still add checks; a run whose reported checks are all ignored holds nothing.
    # A run that failed at startup has no job and no linked check, so its row stays.
    active="$(while IFS=$'\t' read -r id name bucket link; do
      [ -n "$id" ] || continue
      linked="$(awk -F'\t' -v run="/actions/runs/$id/" 'index($3 "/", run) {print $2}' <<<"$rows")"
      if [ -z "$linked" ] || [ -n "$(unignored <<<"$linked")" ]; then
        printf '%s\t%s\t%s\n' "$bucket" "$name" "$link"
      fi
    done <<<"$active")"
  fi
  # Each run is read at most once per poll.
  rows="$(declare -A verdict=()
  while IFS=$'\t' read -r bucket name link; do
    if [ -n "$name" ] && grep -Fxq -- "$name" <<<"$required"; then
      if [ "$draft" != true ] && [[ "$bucket" =~ ^(pass|skipping)$ && "$link" =~ /actions/runs/([0-9]+) ]]; then
        run="${BASH_REMATCH[1]}"
        if [ -z "${verdict[$run]:-}" ]; then
          if run_counts "$run"; then verdict[$run]=pass; else verdict[$run]=pending; fi
        fi
        [ "${verdict[$run]}" = pass ] || bucket=pending
      fi
      printf '%s\t%s\t%s\n' "$bucket" "$name" "$link"
    fi
  done <<<"$rows")"
  rows="$(printf '%s\n%s\n' "$rows" "$active" | sed '/^$/d')"
  if [ -z "$rows" ]; then
    if [ "$waited" -ge "$start_timeout" ] && [ -n "$every" ] && [ -n "$shown" ]; then
      echo "cannot determine required contexts for $repo base $base: WATCH_CHECKS_IGNORE removed every required context"
      exit 4
    fi
    if [ "$waited" -ge "$start_timeout" ] && [ -n "$every" ]; then
      echo "cannot determine required contexts for $repo base $base: the base requires no check and the head reports none"
      exit 4
    fi
    if [ "$waited" -ge "$start_timeout" ]; then
      echo "no required checks started after ${waited}s"
      exit 2
    fi
  else
    reported="$(cut -f2 <<<"$rows")"
    while IFS= read -r name; do
      if ! grep -Fxq -- "$name" <<<"$reported"; then
        rows+=$'\n'"pending"$'\t'"$name"$'\t'
      fi
    done <<<"$required"
    buckets="$(cut -f1 <<<"$rows")"
    if grep -qxE 'fail|cancel' <<<"$buckets"; then
      printf '%s\n' "$rows"
      exit 1
    fi
    # gh puts skipped and neutral conclusions in `skipping`; GitHub accepts both for a required check.
    if ! grep -qvxE 'pass|skipping' <<<"$buckets"; then
      printf '%s\n' "$rows"
      exit 0
    fi
  fi
  if [ "$waited" -ge "$timeout" ]; then
    printf '%s\n' "$rows"
    echo "checks still pending after ${waited}s"
    if [ -s "$skips" ]; then
      echo "run $(paste -sd, "$skips") started while the PR was a draft and skipped a job; start a run while the PR is ready"
    fi
    exit 3
  fi
  sleep "$interval"
  waited=$((waited + interval))
done
