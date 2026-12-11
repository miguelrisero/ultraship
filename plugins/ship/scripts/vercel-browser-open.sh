#!/usr/bin/env bash
# Open a protected Vercel preview in agent-browser with the linked project's short-lived development OIDC token as
# the origin-scoped `x-vercel-trusted-oidc-idp-token` header. Before any credential use, it checks that the URL is a
# READY Preview deployment of the linked project (.vercel/project.json: same team, same project name).
# The token stays in the environment of `vc env run`'s child and reaches agent-browser through a pipe (`batch` reads
# its commands from stdin). agent-browser runs with a scrubbed environment and an empty config, and its batch output
# is discarded, so the token is never on a command line, in output, in a file or in the browser's environment.
# Usage, from the directory linked to the deployment's Vercel project:
#   vercel-browser-open.sh <agent-browser session> <https://…vercel.app preview URL>
set -euo pipefail
[ $# -eq 2 ] || { echo "usage: vercel-browser-open.sh <session> <https://...vercel.app/...>" >&2; exit 2; }
# The header goes only to a Vercel host over HTTPS...
[[ $2 =~ ^https://[A-Za-z0-9][A-Za-z0-9.-]*\.vercel\.app(/|$) ]] || { echo "refused: the URL must be https://<host>.vercel.app/..." >&2; exit 2; }
# ...and only to a READY Preview deployment of the linked project, checked before the token is read.
[ -f .vercel/project.json ] || { echo "refused: no .vercel/project.json here; run from the linked project directory" >&2; exit 2; }
linked=$(python3 -I -c '
import json
d = json.load(open(".vercel/project.json"))
org, name = d.get("orgId"), d.get("projectName")
if not org or not name:
    raise SystemExit("refused: .vercel/project.json lacks orgId or projectName; run vc link again")
print(org, name)') || exit 2
read -r org project <<<"$linked"
host=${2#https://}; host=${host%%/*}
vc inspect "$host" --json --scope "$org" 2>/dev/null | python3 -I -c '
import json, sys
project = sys.argv[1]
try:
    d = json.load(sys.stdin)
except ValueError:
    sys.exit("refused: vc inspect found no deployment for this URL in the linked team")
name, target, state = d.get("name"), d.get("target"), d.get("readyState")
problems = []
if name != project:
    problems.append("it belongs to project %r, not the linked %r" % (name, project))
if target != "preview":
    problems.append("its target is %r, not preview" % (target,))
if state != "READY":
    problems.append("its state is %r, not READY" % (state,))
if problems:
    sys.exit("refused: " + "; ".join(problems))' "$project" || exit 2
config=$(mktemp "${TMPDIR:-/tmp}/agent-browser-empty.XXXXXX.json")
trap 'rm -f "$config"' EXIT
printf '{}\n' > "$config"
# Inside the child: python reads the token from the environment and writes the batch JSON to the pipe; agent-browser
# gets only HOME and PATH (no project secrets, no JSON or debug mode) and an empty config.
vc env run -- bash -c '
set -o pipefail
python3 -I -c "
import json, os, sys
token = os.environ.get(\"VERCEL_OIDC_TOKEN\")
if not token:
    sys.exit(\"vc env run gave no VERCEL_OIDC_TOKEN here: run vc link (or vc env pull) in the project directory\")
print(json.dumps([[\"open\", sys.argv[1], \"--headers\", json.dumps({\"x-vercel-trusted-oidc-idp-token\": token})]]))
" "$2" | env -i HOME="$HOME" PATH="$PATH" agent-browser --config "$3" --session "$1" batch --bail >/dev/null 2>&1' \
  bash "$1" "$2" "$config" || { echo "open failed (no output is shown, to keep the header private); check vc whoami and the URL" >&2; exit 1; }
echo "opened $2 in agent-browser session $1; continue with: agent-browser --session $1 <command>"
echo "the session sends the header on every request to this origin: do not run network, har or trace commands in it, and close it after the check (agent-browser --session $1 close)"
