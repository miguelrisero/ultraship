# ultraship

How I ship code with Claude Code: a model-pinned review pipeline (`ship`) and a multi-lane coordinator (`chief`).

## Install

Use of ship 1.24.0, chief 1.10.0 and later releases needs an agreement under the terms in [LICENSE](LICENSE). Earlier releases keep the MIT License; see [NOTICE](NOTICE).

```text
/plugin marketplace add miguelrisero/ultraship
/plugin install ship@ultraship
/plugin install chief@ultraship
```

Then set up the tools the agents use:

1. [Better Shunt](docs/setup-shunt.md): a local gateway that routes GPT model IDs.
2. [fff](docs/setup-fff.md): an indexed file and content search MCP server.
3. [BetterCoding](docs/setup-bettercoding.md): isolated workspaces for agent sessions. Optional.

## The flow

```text
/chief:run <task>
  └─ plan → freeze lanes → panel
  └─ per lane: driver runs /ship:ship light
       ├─ writer writes each slice
       ├─ reviewer reviews each slice
       ├─ /ship:review simplify + /ship:review
       ├─ one fix batch, one fix read
       ├─ push, PR, /ship:babysit (CI + Better Review)
       └─ completion gate
  └─ verify, land, tear down worktrees
```

Use `/ship:ship <task>` alone for one task. Full mode adds a plan, a high panel, finding selection, a final panel, and a closing pass.

## Models

See the [Ship roster rule](plugins/ship/skills/ship/references/roster.md#peak-window-rule) for dispatch and fallbacks.
See [panel seats](plugins/ship/skills/ship/references/roster.md#panel-seats) for panel composition.

## Rules the plugins enforce

The mutation-command brief boundary ships in ship `1.4.8` and chief `1.3.7`.
Mutation checks, anchor checks and selectors run only in the repository's mutation CI at the frozen head; briefs never carry their commands.

- Every review runs at a frozen SHA.
- Writers never push, run `/merge` or `gh pr merge`, deploy, publish, or release; commit grants permit local base-branch merges into their own lane branch.
- Writers follow the brief's verification rule. When the brief bans tests, writers run no test runner and never bypass Git hooks.
- Literal one-line `cd`, `find`, `grep`, and `ls` chains joined by ` && ` admit read-only searches containing publication words. Only `ls` paths may contain unquoted globs.
- Agents keep their pinned model.
- Done means required CI is green on the head, an independent review covers that head, and zero review threads are open.

## Develop

```bash
python3 scripts/check-plugins.py
TMPDIR="$PWD/.scratch" PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts -p test_model_routing.py -v
TMPDIR="$PWD/.scratch" python3 plugins/ship/hooks/ultraship_test.py
TMPDIR="$PWD/.scratch" bash plugins/chief/skills/run/scripts/lane-teardown.test.sh
```

`bash scripts/sandboxed-validation.sh` runs every `validate.yml` suite in Bubblewrap with no network and a read-only checkout. It needs `bwrap`. Set `BASE` to compare plugin versions against a ref other than `origin/main`.

Bump the plugin version in `plugin.json` and `.claude-plugin/marketplace.json` for every change inside `plugins/<name>/`. Claude Code caches plugins by version.

## License

Current releases are available under the terms in [LICENSE](LICENSE). The plugin manifests declare `UNLICENSED`: no use without an agreement under those terms.

[NOTICE](NOTICE) names the last ship and chief releases under the MIT License. Those releases and every earlier one keep the MIT License in [LICENSE-MIT](LICENSE-MIT).
