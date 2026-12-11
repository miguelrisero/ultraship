#!/usr/bin/env bash
# Synthetic test for vercel-browser-open.sh: header delivery, origin scope, session closure and file cleanup.
# It uses a fake `vc`, a dummy token and a local HTTPS server that answers for *.vercel.app (browser host rule), so it
# needs no real token and no network. Needs agent-browser and openssl. The test does not start the session: the
# wrapper's cold start is under test. A stub agent-browser covers the failure path.
# Usage: test-vercel-browser-open-ship.sh <path to vercel-browser-open.sh>
# Expected: an "open failed" line and "failure path: config present 600 700; leftover after failure 0", then
# "rc 0 delivered 1 other-origin 0 output 0 argv 0 environ 0 state 0 leftover 0", `get url` printing
# https://echo.vercel.app/page, "closure: daemon alive 0, session files 0, token in leftover socket files 0 (files
# checked: N)" and
# "after close: header on a new open 0 (request reached the server: 1)". Any mismatch exits 1.
set -euo pipefail
wrapper=$(realpath "$1")
work=$(mktemp -d "${TMPDIR:-/tmp}/vbo-test.XXXXXX")
session="vbo-test-$$"
server=""
export AGENT_BROWSER_SOCKET_DIR="$work/sock"
cleanup() { agent-browser --session "$session" close >/dev/null 2>&1 || true; [ -n "$server" ] && kill "$server" 2>/dev/null; rm -rf "$work" "$work.failbin" "$work.bin"; }
trap cleanup EXIT
cd "$work"
mkdir -p sock tmp .vercel
printf 'dummy-marker-%s' "$(date +%s%N)" > tok && chmod 600 tok
printf '{"orgId":"team_linked","projectId":"prj_a","projectName":"proj-a"}\n' > .vercel/project.json
# The fake vc lives outside the project directory: the wrapper refuses project-local programs.
mkdir "$work.bin"
cat > "$work.bin/vc" <<EOF
#!/usr/bin/env bash
if [ "\$1" = inspect ]; then
  [ "\$2 \$3 \$4 \$5" = "echo.vercel.app --json --scope team_linked" ] || exit 1
  echo '{"name":"proj-a","target":"preview","readyState":"READY"}'
  exit 0
fi
[ "\$1 \$2 \$3" = "env run --" ] || exit 9
shift 3
exec env VERCEL_OIDC_TOKEN="\$(cat "$work/tok")" "\$@"
EOF
chmod 755 "$work.bin/vc"
# Local HTTPS server for echo.vercel.app and other.vercel.app; it logs host, path and whether the header came.
printf '[req]\ndistinguished_name=d\n[d]\n[san]\nsubjectAltName=DNS:echo.vercel.app,DNS:other.vercel.app\n' > o.cnf
openssl req -x509 -newkey rsa:2048 -nodes -keyout key.pem -out cert.pem -days 1 -subj /CN=echo.vercel.app \
  -extensions san -config o.cnf >/dev/null 2>&1
cat > server.py <<'EOF'
import http.server, ssl
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        token = open("tok").read()
        got = self.headers.get("x-vercel-trusted-oidc-idp-token")
        with open("seen.log", "a") as log:
            log.write(f"{self.headers.get('host')} {self.path} {'match' if got == token else ('other' if got else 'none')}\n")
        self.send_response(200)
        if self.path.startswith("/page"):
            self.send_header("Content-Type", "text/html"); self.end_headers()
            self.wfile.write(b'<title>ok</title><img src="https://other.vercel.app/pixel.png">'
                             b'<script>fetch("https://other.vercel.app/xhr")</script>')
        else:
            self.send_header("Content-Type", "image/png"); self.send_header("Access-Control-Allow-Origin", "*"); self.end_headers()
    def log_message(self, *args):
        pass
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); context.load_cert_chain("cert.pem", "key.pem")
server.socket = context.wrap_socket(server.socket, server_side=True)
open("port", "w").write(str(server.server_address[1]))
server.serve_forever()
EOF
python3 -I server.py & server=$!
for _ in $(seq 50); do [ -s port ] && break; sleep 0.1; done
# The caller's environment maps *.vercel.app to the local server for any browser launch.
export AGENT_BROWSER_IGNORE_HTTPS_ERRORS=1 AGENT_BROWSER_ARGS="--host-resolver-rules=MAP *.vercel.app:443 127.0.0.1:$(cat port)"
export PATH="$work.bin:$PATH" TMPDIR="$work/tmp"
# File cleanup on failure: a stub agent-browser records the config's state during the open, then fails.
mkdir "$work.failbin"
cat > "$work.failbin/agent-browser" <<'EOF'
#!/bin/sh
cfg=""
while [ $# -gt 0 ]; do [ "$1" = --config ] && cfg=$2; shift; done
[ -n "$cfg" ] || exit 0
printf '%s %s %s\n' "$( [ -f "$cfg" ] && echo present || echo absent)" "$(stat -c %a "$cfg" 2>/dev/null)" \
  "$(stat -c %a "$(dirname "$cfg")" 2>/dev/null)" > "$(dirname "$0")/failcase.log"
exit 3
EOF
chmod 755 "$work.failbin/agent-browser"
PATH="$work.failbin:$PATH" "$wrapper" "$session" https://echo.vercel.app/page 2>&1 | tail -1 || true
left=$(ls tmp | grep -c "^vercel-browser-" || true)
echo "failure path: config $(cat "$work.failbin/failcase.log"); leftover after failure $left"
[ "$(cat "$work.failbin/failcase.log")" = "present 600 700" ] && [ "$left" -eq 0 ] || { echo FAIL; exit 1; }
# Header delivery, origin scope and file cleanup on success.
set +e; "$wrapper" "$session" https://echo.vercel.app/page > out.txt 2>&1; rc=$?; set -e
sleep 2  # let the page load its other-origin image and fetch
python3 -I - "$rc" <<'EOF'
import os, sys
token = open("tok").read().encode()
seen = [line.split() for line in open("seen.log")] if os.path.exists("seen.log") else []
delivered = int(any(h == "echo.vercel.app" and p == "/page" and r == "match" for h, p, r in seen))
other = sum(h == "other.vercel.app" and r != "none" for h, p, r in seen)
other_seen = sum(h == "other.vercel.app" for h, p, r in seen)
argv = environ = 0
for pid in filter(str.isdigit, os.listdir("/proc")):
    try:
        argv += token in open(f"/proc/{pid}/cmdline", "rb").read()
        environ += token in open(f"/proc/{pid}/environ", "rb").read()
    except OSError:
        pass
state = 0
for top in (os.path.expanduser("~/.agent-browser"), "sock", "tmp"):
    for root, _, files in os.walk(top):
        for name in files:
            try:
                state += token in open(os.path.join(root, name), "rb").read()
            except OSError:
                pass
output = token in open("out.txt", "rb").read()
leftover = len([n for n in os.listdir("tmp") if n.startswith("vercel-browser-")])  # the wrapper's own folders
assert other_seen, "the page did not load its other-origin resources"
print(f"rc {sys.argv[1]} delivered {delivered} other-origin {other} output {int(output)} argv {argv} environ {environ} "
      f"state {state} leftover {leftover}")
if (sys.argv[1], delivered, other, int(output), argv, environ, state, leftover) != ("0", 1, 0, 0, 0, 0, 0, 0):
    sys.exit("FAIL")
EOF
agent-browser --session "$session" get url
# Session closure: close ends the session's daemon; a new browser in the same session sends no header.
pid=$(cat "sock/$session.pid")
agent-browser --session "$session" close >/dev/null
for _ in $(seq 20); do
  alive=$(kill -0 "$pid" 2>/dev/null && echo 1 || echo 0); files=$(ls sock | grep "^$session\." | grep -vc '\.log$' || true)
  [ "$alive$files" = 00 ] && break; sleep 0.5
done
# Without debug mode the daemon may leave no log; scan whatever the socket folder still holds.
checked=$(find sock -type f | wc -l)
logleak=$( { find sock -type f -exec grep -l -F -f tok {} + 2>/dev/null || true; } | wc -l)
echo "closure: daemon alive $alive, session files $files, token in leftover socket files $logleak (files checked: $checked)"
agent-browser --session "$session" open https://echo.vercel.app/page-after-close >/dev/null
carried=$(grep -c '/page-after-close match' seen.log || true)
reached=$(grep -c '/page-after-close none' seen.log || true)
echo "after close: header on a new open $carried (request reached the server: $reached)"
[ "$alive" = 0 ] && [ "$files" = 0 ] && [ "$logleak" = 0 ] && [ "$carried" = 0 ] && [ "$reached" -ge 1 ] || { echo FAIL; exit 1; }
