# Sourced first by Ship's long-running scripts. A script started from an older Ship cache copy runs again from the
# installed version, because a relaunched agent types the cache path that its conversation history holds.
# Outside a plugin cache, or when the installed copy cannot be read, the script runs where it started.
ship_self=$(cd -- "$(dirname -- "${BASH_SOURCE[1]:-$0}")" && pwd -P)/$(basename -- "${BASH_SOURCE[1]:-$0}")
ship_root=${ship_self%/skills/*}
case $ship_root in
*/plugins/cache/*/*/*)
  ship_installed=$(python3 -I -c '
import json, os, sys
entries = json.load(open(os.path.expanduser("~/.claude/plugins/installed_plugins.json")))["plugins"].get(sys.argv[1], [])
user = [entry for entry in entries if entry.get("scope") == "user"] or entries
print(os.path.realpath(user[0]["installPath"]) if user else "")
' "$(basename -- "$(dirname -- "$ship_root")")@$(basename -- "$(dirname -- "$(dirname -- "$ship_root")")")" 2>/dev/null || true)
  if [ -n "$ship_installed" ] && [ "$ship_installed" != "$ship_root" ] && [ -x "$ship_installed/${ship_self#"$ship_root"/}" ]; then
    echo "ship: running $ship_installed/${ship_self#"$ship_root"/}, the installed version" >&2
    exec "$ship_installed/${ship_self#"$ship_root"/}" "$@"
  fi
  ;;
esac
