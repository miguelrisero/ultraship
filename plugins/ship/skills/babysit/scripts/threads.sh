#!/usr/bin/env bash
# List unresolved review threads on a PR as TSV: thread-id, author, path:line, first line of the first comment.
# Usage: threads.sh <PR number> [author-login]
set -euo pipefail

pr="${1:?usage: threads.sh <PR number> [author-login]}"
author="${2:-}"
repo_error() {
  printf '%s\n' 'Cannot identify the GitHub repository. Set GH_REPO to OWNER/REPO.' >&2
  exit 1
}

repo="${GH_REPO:-}"
if [[ -z "$repo" ]]; then
  default="$(git config --get-regexp '^remote\..*\.gh-resolved$')" || [[ $? == 1 ]] || repo_error
  if [[ -n "$default" ]]; then
    [[ "$default" != *$'\n'* && "$default" == *' '* ]] || repo_error
    repo="${default#* }"
    remote="${default%% *}"
    remote="${remote#remote.}"
    remote="${remote%.gh-resolved}"
  else
    # An unconfigured fork can have two PRs with the same number.
    remote="$(git remote)" || repo_error
    [[ -n "$remote" && "$remote" != *$'\n'* ]] || repo_error
    repo=base
  fi
  if [[ "$repo" == base ]]; then
    url="$(git remote get-url -- "$remote" 2>/dev/null)" || repo_error
    case "$url" in
      https://github.com/*|ssh://git@github.com/*) repo="${url#*github.com/}" ;;
      git@github.com:*) repo="${url#git@github.com:}" ;;
      *) repo_error ;;
    esac
    repo="${repo%.git}"
  fi
fi
repo="${repo#github.com/}"
if [[ ! "$repo" =~ ^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+$ || "${repo#*/}" == . || "${repo#*/}" == .. ]]; then
  repo_error
fi
# shellcheck disable=SC2016
query='query($owner:String!,$name:String!,$pr:Int!,$endCursor:String){repository(owner:$owner,name:$name){pullRequest(number:$pr){reviewThreads(first:100,after:$endCursor){pageInfo{hasNextPage endCursor}nodes{id isResolved path line comments(first:1){nodes{author{login}body}}}}}}}'

gh api graphql --hostname github.com --paginate -f owner="${repo%/*}" -f name="${repo#*/}" -F pr="$pr" -f query="$query" \
  --jq '.data.repository.pullRequest.reviewThreads.nodes[]
        | select(.isResolved | not)
        | [.id, (.comments.nodes[0].author.login // "ghost"), "\(.path):\(.line // 0)",
           ((.comments.nodes[0].body // "") | split("\n")[0])] | @tsv' \
  | { if [ -n "$author" ]; then awk -F'\t' -v a="$author" '$2 == a || $2 == a"[bot]"'; else cat; fi; }
