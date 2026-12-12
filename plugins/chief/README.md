# chief

Coordinate multi-lane engineering work from the main session. Chief plans, dispatches one `ship:driver` per lane, and keeps a persistent board.
Chief reports on transitions and deadlines. Chief tracks each ticket until the change passes production verification.

```text
/chief:run <task>
/chief:run review <scope>
```

Apply the [chief session model check](skills/run/SKILL.md#chief) before chief work. Chief needs the `ship` plugin.
Upgrade Chief and Ship together, from the same marketplace release, before using these routes.
Start a fresh session with both plugins loaded.

Use the [Ship roster rule](../ship/skills/ship/references/roster.md#peak-window-rule) for planning, code, research, and lane drivers.
Drivers run `/ship:ship light` for the lane. Billing and authorization verification uses the Ship roster verifier chain, which starts with `ship:verifier--opus`.

- Lanes: no cap; when cap risk is flagged, the recovery rules apply ([`skills/run/SKILL.md`](skills/run/SKILL.md)).
- Board and recovery: [`skills/run/references/state.md`](skills/run/references/state.md).
- Dispatch check and brief template: [`skills/run/references/dispatch.md`](skills/run/references/dispatch.md).
- Landing and live verification: [`skills/run/references/landing.md`](skills/run/references/landing.md).

## Worktree teardown

`skills/run/scripts/lane-teardown.sh` removes a merged lane worktree only when its head is reachable from the remote. Test it with a workspace-local `TMPDIR`:

```bash
TMPDIR="$PWD/.scratch" bash plugins/chief/skills/run/scripts/lane-teardown.test.sh
```
