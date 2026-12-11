#!/usr/bin/env bash
# Open a protected Vercel preview in agent-browser with the linked project's short-lived development OIDC token as
# the origin-scoped `x-vercel-trusted-oidc-idp-token` header. Before any credential use, it checks that the URL is a
# READY Preview deployment of the linked project (.vercel/project.json: same team, same project name).
# The token lives only in the environment of `vc env run`'s python child, which hands it to agent-browser in a
# private config file (0600, in a 0700 temp folder) that exists only while `agent-browser open` runs. agent-browser
# runs with a scrubbed environment and its output is discarded, so the token is never on a command line, in output,
# in the browser's environment or in a file after the open.
# Usage, from the directory linked to the deployment's Vercel project:
#   vercel-browser-open.sh <agent-browser session> <https://…vercel.app preview URL>
set -euo pipefail
[ $# -eq 2 ] || { echo "usage: vercel-browser-open.sh <session> <https://...vercel.app/...>" >&2; exit 2; }
# The header goes only to a Vercel host over HTTPS...
[[ $2 =~ ^https://[A-Za-z0-9][A-Za-z0-9.-]*\.vercel\.app(/|$) ]] || { echo "refused: the URL must be https://<host>.vercel.app/..." >&2; exit 2; }
# Resolve the programs from the caller's PATH now: inside `vc env run` the project's variables could change PATH.
py=$(command -v python3) && ab=$(command -v agent-browser) && vcb=$(command -v vc) \
  && [[ $py == /* && $ab == /* && $vcb == /* ]] \
  || { echo "refused: python3, agent-browser and vc must resolve to absolute paths on PATH" >&2; exit 2; }
# A project-local interpreter or tool (an activated .venv, node_modules/.bin, also at a monorepo root) is project
# code: refuse anything inside the project directory or its git top level.
top=$(git rev-parse --show-toplevel 2>/dev/null || true)
for program in "$py" "$ab" "$vcb"; do
  [[ $program != "$PWD"/* && ( -z $top || $program != "$top"/* ) ]] \
    || { echo "refused: $program comes from inside the project directory or repository" >&2; exit 2; }
done
# ...and only to a READY Preview deployment of the linked project, checked before the token is read.
[ -f .vercel/project.json ] || { echo "refused: no .vercel/project.json here; run from the linked project directory" >&2; exit 2; }
linked=$("$py" -I -S -c '
import json
d = json.load(open(".vercel/project.json"))
org, name = d.get("orgId"), d.get("projectName")
if not org or not name:
    raise SystemExit("refused: .vercel/project.json lacks orgId or projectName; run vc link again")
print(org, name)') || exit 2
read -r org project <<<"$linked"
host=${2#https://}; host=${host%%/*}
"$vcb" inspect "$host" --json --scope "$org" 2>/dev/null | "$py" -I -S -c '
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
# Start the session and its browser from the caller's environment first, without the token, so the credentialed open
# never launches the daemon or the browser (a new one could otherwise inherit header data). A bare `open` would start
# only the daemon; `open about:blank` also starts the browser, with the caller's settings.
"$ab" --session "$1" open about:blank >/dev/null 2>&1 || { echo "refused: could not start agent-browser session $1" >&2; exit 2; }
# The child is python itself (no shell, so no shell startup or shell variables apply; -I ignores PYTHON* variables).
# agent-browser gets only the caller's HOME, PATH and socket settings (so it is the same daemon as the caller's later
# commands), the header config (which replaces ./agent-browser.json and the user config) and discarded output.
child='
import json, os, shutil, signal, subprocess, sys, tempfile
session, url, ab, home, path, sock_dir, runtime_dir, namespace, tmp = sys.argv[1:10]
token = os.environ.get("VERCEL_OIDC_TOKEN")
if not token:
    sys.exit("vc env run gave no VERCEL_OIDC_TOKEN here: run vc link in the project directory")
env = {"HOME": home, "PATH": path}
for name, value in (("AGENT_BROWSER_SOCKET_DIR", sock_dir), ("XDG_RUNTIME_DIR", runtime_dir),
                    ("AGENT_BROWSER_NAMESPACE", namespace)):
    if value:
        env[name] = value
for sig in (signal.SIGTERM, signal.SIGHUP):  # run the finally below on these signals too
    signal.signal(sig, lambda signum, _frame: sys.exit(128 + signum))
folder = tempfile.mkdtemp(prefix="vercel-browser-", dir=tmp)
try:
    config = os.path.join(folder, "config.json")
    with os.fdopen(os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump({"headers": json.dumps({"x-vercel-trusted-oidc-idp-token": token})}, f)
    rc = subprocess.run([ab, "--config", config, "--session", session, "open", url], env=env,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
finally:
    shutil.rmtree(folder, ignore_errors=True)
sys.exit(rc)'
# `vc env run` adds project variables the caller has not set; setting the loader variables here (to the caller's
# value or empty) keeps a project LD_PRELOAD or similar out of the process that holds the token.
LD_PRELOAD="${LD_PRELOAD:-}" LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}" LD_AUDIT="${LD_AUDIT:-}" GCONV_PATH="${GCONV_PATH:-}" \
"$vcb" env run -- "$py" -I -S -c "$child" "$1" "$2" "$ab" "$HOME" "$PATH" \
  "${AGENT_BROWSER_SOCKET_DIR:-}" "${XDG_RUNTIME_DIR:-}" "${AGENT_BROWSER_NAMESPACE:-}" "${TMPDIR:-/tmp}" \
  || { echo "open failed (no output is shown, to keep the header private); check vc whoami and the URL" >&2; exit 1; }
echo "opened $2 in agent-browser session $1; continue with: agent-browser --session $1 <command>"
echo "the session sends the header on every request to this origin: do not run network, har or trace commands in it, and close it after the check (agent-browser --session $1 close)"
