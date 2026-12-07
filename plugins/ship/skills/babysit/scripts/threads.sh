#!/usr/bin/env bash
# List unresolved review threads on a PR as TSV: thread-id, author, path:line, and a fourth column that stays empty,
# because the pr_state.py snapshot (../../ship/references/pr-state.md) holds no comment text.
# Read a thread's comments with thread_reply.py read.
# Usage: threads.sh <PR URL or number> [author-login]
# PR_STATE_CMD is a test hook only; it names a fake pr_state.py.
set -euo pipefail

pr="${1:?usage: threads.sh <PR URL or number> [author-login]}"
author="${2:-}"
reader=(python3 "$(dirname -- "${BASH_SOURCE[0]}")/../../ship/scripts/pr_state.py")
[ -z "${PR_STATE_CMD:-}" ] || reader=("$PR_STATE_CMD")
snapshot="$("${reader[@]}" snapshot "$pr")"
python3 -I -c '
import json, sys
author = sys.argv[1]
for thread in json.load(sys.stdin)["threads"]:
    login = thread["author"] or "ghost"
    if not thread["isResolved"] and author in ("", login, login.removesuffix("[bot]")):
        print("\t".join([thread["id"], login, "%s:%s" % (thread["path"], thread["line"] or 0), ""]))
' "$author" <<<"$snapshot"
