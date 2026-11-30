#!/usr/bin/env bash
# Run the validate.yml suites in Bubblewrap with no network. The checkout is mounted read-only at /src.
# Each suite runs in a private tmpfs copy at the checkout's own path, because
# plugins/ship/hooks/ultraship_test.py creates its symlink fixture inside the repository.
set -euo pipefail
command -v bwrap >/dev/null || { echo 'sandboxed-validation: install bubblewrap (bwrap)' >&2; exit 2; }
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
common=$(cd -- "$root" && cd -- "$(git rev-parse --git-common-dir)" && pwd -P)
base=${BASE:-origin/main}
size=$((1024 * 1024 * 1024))
sandbox=(bwrap --die-with-parent --new-session --unshare-all
    --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/sbin /sbin --symlink usr/lib /lib --symlink usr/lib64 /lib64
    --ro-bind-try /etc/alternatives /etc/alternatives --ro-bind-try /etc/ld.so.cache /etc/ld.so.cache
    --ro-bind /etc/passwd /etc/passwd --dev /dev --proc /proc --size "$size" --tmpfs /tmp --dir /tmp/home
    --ro-bind "$root" /src --size "$size" --tmpfs "$root" --ro-bind "$common" "$common" --chdir "$root"
    --clearenv --setenv PATH /usr/bin --setenv HOME /tmp/home --setenv TMPDIR /tmp
    --setenv LANG C.UTF-8 --setenv PYTHONDONTWRITEBYTECODE 1 --remount-ro /)
# The primary clone's .git is the read-only common directory; a linked worktree's .git file is copied.
copy='find /src -mindepth 1 -maxdepth 1 ! -name .git ! -name .scratch -exec cp -a -t . {} + && { [ ! -f /src/.git ] || cp /src/.git .; } && exec "$@"'
status=0
run() {
    local name=$1
    shift
    if "${sandbox[@]}" bash -c "$copy" copy "$@"; then echo "$name: pass"; else echo "$name: FAIL"; status=1; fi
}
run isolation python3 -I -c '
import errno, os, socket, sys
for path in sys.argv[1:]:
    if not os.statvfs(path).f_flag & os.ST_RDONLY:
        sys.exit(path + " is writable")
if [name for _, name in socket.if_nameindex()] != ["lo"]:
    sys.exit("the sandbox has a network interface")
probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    probe.connect(("192.0.2.1", 9))
except OSError as error:
    if error.errno != errno.ENETUNREACH:
        raise
else:
    sys.exit("the network is reachable")' /src "$common"
run plugins python3 scripts/check-plugins.py --base "$base"
run rules python3 -m unittest discover -s scripts -p 'test_*.py'
run ledger python3 plugins/ship/hooks/ultraship_test.py
run teardown bash plugins/chief/skills/run/scripts/lane-teardown.test.sh
run shell bash -c 'for f in plugins/ship/skills/*/scripts/*.sh plugins/chief/skills/run/scripts/*.sh; do bash -n "$f" || exit 1; done'
exit "$status"
