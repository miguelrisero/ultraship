# Sourced first by Ship's long-running scripts. A script started from an older Ship cache copy runs again from the
# installed version, because a relaunched agent types the cache path that its conversation history holds.
# The installed version is the user-scope entry in the installed_plugins.json beside the cache that holds this copy.
# Outside a plugin cache, without that entry, or after one exec, the script runs where it started.
ship_self=$(cd -- "$(dirname -- "${BASH_SOURCE[1]:-$0}")" && pwd -P)/$(basename -- "${BASH_SOURCE[1]:-$0}")
ship_root=${ship_self%/skills/*}
case $ship_root in
*/plugins/cache/*/*/*)
  ship_installed=$(python3 -I -c '
import json, os, sys
entries = json.load(open(sys.argv[2]))["plugins"].get(sys.argv[1], [])
user = [entry for entry in entries if entry.get("scope") == "user"]
print(os.path.realpath(user[0]["installPath"]) if user else "")
' "$(basename -- "$(dirname -- "$ship_root")")@$(basename -- "$(dirname -- "$(dirname -- "$ship_root")")")" \
    "${ship_root%/cache/*/*/*}/installed_plugins.json" 2>/dev/null || true)
  if [ -z "${SHIP_INSTALLED_COPY:-}" ] && [ -n "$ship_installed" ] && [ "$ship_installed" != "$ship_root" ] \
    && [ -x "$ship_installed/${ship_self#"$ship_root"/}" ]; then
    echo "ship: running $ship_installed/${ship_self#"$ship_root"/}, the installed version" >&2
    export SHIP_INSTALLED_COPY=1
    exec "$ship_installed/${ship_self#"$ship_root"/}" "$@"
  fi
  ;;
esac
