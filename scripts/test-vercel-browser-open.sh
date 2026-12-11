#!/usr/bin/env bash
# Synthetic test for vercel-browser-open.sh with a fake `vc` and a dummy token; it never uses a real token.
# The fake vc answers `inspect <host> --json --scope <team>` from a table, only for the linked team, and for
# `env run` records the call and exports the dummy value plus AGENT_BROWSER_JSON=1 and AGENT_BROWSER_DEBUG=1;
# a ./agent-browser.json turns json and debug on too. It needs agent-browser and network access to
# https://vercel.vercel.app/. Usage: test-vercel-browser-open.sh <path to vercel-browser-open.sh>
# Expected: one "refused" line for each of the 9 refusal cases, then "credential reads before success: 0",
# then "rc 0 output 0 argv 0 environ 0 state 0 leftover 0 envrun 1", and `get url` printing https://vercel.vercel.app/.
set -euo pipefail
wrapper=$(realpath "$1")
work=$(mktemp -d "${TMPDIR:-/tmp}/vbo-test.XXXXXX")
session="vbo-test-$$"
trap 'agent-browser --session "$session" close >/dev/null 2>&1 || true; rm -rf "$work"' EXIT
cd "$work"
printf 'dummy-marker-%s' "$(date +%s%N)" > tok && chmod 600 tok
mkdir -p .vercel nolink badlink/.vercel
printf '{"orgId":"team_linked","projectId":"prj_a","projectName":"proj-a"}\n' > .vercel/project.json
printf '{"orgId":"team_linked","projectId":"prj_a"}\n' > badlink/.vercel/project.json
cat > vc <<'EOF'
#!/usr/bin/env bash
here=$(dirname "$0")
if [ "$1" = inspect ]; then
  [ "$3 $4 $5" = "--json --scope team_linked" ] || exit 1
  case "$2" in
    vercel.vercel.app)  echo '{"name":"proj-a","target":"preview","readyState":"READY"}' ;;
    prod.vercel.app)    echo '{"name":"proj-a","target":"production","readyState":"READY"}' ;;
    other.vercel.app)   echo '{"name":"proj-b","target":"preview","readyState":"READY"}' ;;
    building.vercel.app) echo '{"name":"proj-a","target":"preview","readyState":"BUILDING"}' ;;
    *) echo '{"error":"not found"}' >&2; exit 1 ;;
  esac
  exit 0
fi
[ "$1 $2 $3" = "env run --" ] || exit 9
shift 3
echo called >> "$here/envrun.log"
VERCEL_OIDC_TOKEN=$(cat "$here/tok") AGENT_BROWSER_JSON=1 AGENT_BROWSER_DEBUG=1 exec "$@"
EOF
chmod 755 vc
printf '{"json": true, "debug": true}\n' > agent-browser.json
export PATH="$work:$PATH" TMPDIR="$work"
for url in http://vercel.vercel.app/ https://example.com/ https://prod.vercel.app/ https://other.vercel.app/ \
           https://building.vercel.app/ https://unknown.vercel.app/; do
  { "$wrapper" "$session" "$url" 2>&1 || true; } | tail -1
done
(cd nolink && { "$wrapper" "$session" https://vercel.vercel.app/ 2>&1 || true; } | tail -1)
(cd badlink && { "$wrapper" "$session" https://vercel.vercel.app/ 2>&1 || true; } | tail -1)
{ "$wrapper" "$session" https://-x.vercel.app/ 2>&1 || true; } | tail -1
echo "credential reads before success: $( [ -f envrun.log ] && wc -l < envrun.log || echo 0)"
set +e; "$wrapper" "$session" https://vercel.vercel.app/ > out.txt 2>&1; rc=$?; set -e
python3 -I - "$rc" <<'EOF'
import os, sys
token = open("tok").read().encode()
argv = environ = 0
for pid in filter(str.isdigit, os.listdir("/proc")):
    try:
        argv += token in open(f"/proc/{pid}/cmdline", "rb").read()
        environ += token in open(f"/proc/{pid}/environ", "rb").read()
    except OSError:
        pass
state = 0
for root, _, files in os.walk(os.path.expanduser("~/.agent-browser")):
    for name in files:
        try:
            state += token in open(os.path.join(root, name), "rb").read()
        except OSError:
            pass
output = token in open("out.txt", "rb").read()
leftover = sum(name.startswith("agent-browser-empty") for name in os.listdir("."))
envrun = len(open("envrun.log").read().split()) if os.path.exists("envrun.log") else 0
print(f"rc {sys.argv[1]} output {int(output)} argv {argv} environ {environ} state {state} leftover {leftover} envrun {envrun}")
EOF
agent-browser --session "$session" get url
