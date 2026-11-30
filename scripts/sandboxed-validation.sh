#!/usr/bin/env bash
# Run the validate.yml suites in Bubblewrap with no network. The checkout is mounted read-only at /src.
# Each suite runs in a private tmpfs copy at the checkout's own path, because
# plugins/ship/hooks/ultraship_test.py creates its symlink fixture inside the repository.
set -euo pipefail
command -v bwrap >/dev/null || { echo 'sandboxed-validation: install bubblewrap (bwrap)' >&2; exit 2; }
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
common=$(cd -- "$root" && cd -- "$(git rev-parse --git-common-dir)" && pwd -P)
sandbox=(bwrap --die-with-parent --new-session --unshare-all
    --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/sbin /sbin --symlink usr/lib /lib --symlink usr/lib64 /lib64
    --ro-bind /etc/alternatives /etc/alternatives --ro-bind /etc/ld.so.cache /etc/ld.so.cache --ro-bind /etc/passwd /etc/passwd
    --dev /dev --proc /proc --tmpfs /tmp --dir /tmp/home
    --ro-bind "$root" /src --tmpfs "$root" --ro-bind "$common" "$common" --chdir "$root"
    --clearenv --setenv PATH /usr/bin --setenv HOME /tmp/home --setenv TMPDIR /tmp
    --setenv LANG C.UTF-8 --setenv PYTHONDONTWRITEBYTECODE 1)
# The primary clone's .git is the read-only common directory; a linked worktree's .git file is copied.
copy='find /src -mindepth 1 -maxdepth 1 ! -name .git -exec cp -a -t . {} + && { [ ! -f /src/.git ] || cp /src/.git .; } && exec "$@"'
status=0
run() {
    local name=$1
    shift
    if "${sandbox[@]}" bash -c "$copy" copy "$@"; then echo "$name: pass"; else echo "$name: FAIL"; status=1; fi
}
run isolation python3 -I -c '
import socket, sys
try:
    open("/src/sandbox-probe", "w")
except OSError:
    pass
else:
    sys.exit("the checkout is writable")
try:
    socket.create_connection(("192.0.2.1", 9), 1)
except OSError:
    pass
else:
    sys.exit("the network is reachable")'
run plugins python3 scripts/check-plugins.py
run rules python3 -m unittest discover -s scripts -p 'test_*.py'
run ledger python3 plugins/ship/hooks/ultraship_test.py
run teardown bash plugins/chief/skills/run/scripts/lane-teardown.test.sh
run shell bash -c 'bash -n plugins/ship/skills/*/scripts/*.sh plugins/chief/skills/run/scripts/*.sh'
exit "$status"
