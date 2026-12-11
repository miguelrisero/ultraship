# Set up Better Shunt

The `chief` and `ship` plugins assign each role to a model.
Claude models run native in Claude Code.
The other models reach Claude Code through [Better Shunt](https://github.com/miguelrisero/better-shunt), a local LLM gateway.

| Model ID | Provider | Path |
|---|---|---|
| `claude-opus-5-5`, `claude-fable-5-2`, `claude-sonnet-5-5` | Anthropic | shunt passthrough |
| `gpt-6.2-sol`, `gpt-6-luna`, `gpt-6.2-astra` | ChatGPT login (Codex) | shunt `responses` adapter |

The `ship` Astra seats use `gpt-6.3-astra`. It needs the [Astra 6.3 opt-in](#astra-63-opt-in); the stock setup in this guide has no route for it.

shunt selects the route from the `model` field of each request.
It sends an unmapped `claude-*` ID to Anthropic with the credential of the caller.

An automated installer can do all of these steps.
DevPod's `ai-routing enable` is one example.
This guide gives the manual procedure.

## Prerequisites

- Claude Code. The `resolvedModel` check in [Verification](#verification) needs version 2.1.174 or later.
- The Codex CLI (`codex`), for the ChatGPT login.
- `curl` and `jq`, for the tests.
- A ChatGPT plan that includes the GPT models you route.
- For a source build: `git` and a Rust toolchain.

Skip a provider that you do not use.
Remove its routes from the configuration too.

## Install shunt

### Option A: prebuilt release (Linux x86_64)

1. Download the binary and install it:

   ```bash
   mkdir -p ~/.local/bin
   curl -fL -o ~/.local/bin/shunt \
     https://github.com/miguelrisero/better-shunt/releases/download/v0.49.1-better.1/better-shunt-linux-x86_64
   ```

2. Check the SHA-256 digest:

   ```bash
   echo "80252ffa3aaaf9d3c0d31c8b94dd0c573d20735f08749eb2f9179217309b02a6  $HOME/.local/bin/shunt" | sha256sum -c -
   ```

3. Make the binary executable:

   ```bash
   chmod +x ~/.local/bin/shunt
   ```

4. Make sure that `~/.local/bin` is on your `PATH`.

The digest applies to release `v0.49.1-better.1` only.
For a later release, read the digest on the [releases page](https://github.com/miguelrisero/better-shunt/releases).

### Option B: source build

Use this option on macOS, on ARM, or for an unreleased commit.

```bash
git clone https://github.com/miguelrisero/better-shunt
cd better-shunt
cargo build --release --locked
install -m 0755 target/release/shunt ~/.local/bin/shunt
```

> Verify: the release builds are tested on Linux x86_64 only. Test a macOS or ARM build before daily use.

## Providers and secrets

Keep every secret in a file with mode `0600`.
Do not put a secret in `shunt.toml`, in a URL, or in a shell history.

### Codex (ChatGPT login)

1. Sign in with the Codex CLI:

   ```bash
   codex login
   ```

2. Confirm that `~/.codex/auth.json` exists.

shunt reads this login for every route with `auth = "chatgpt_oauth"`.

## Configure shunt

Write `~/.config/shunt/shunt.toml`:

```toml
[server]
bind = "127.0.0.1:3001"
default_provider = "anthropic"

[providers.anthropic]
kind = "anthropic"
base_url = "https://api.anthropic.com"
auth = "passthrough"

[providers.codex]
kind = "responses"
base_url = "https://chatgpt.com/backend-api"
auth = "chatgpt_oauth"

[[routes]]
model = "gpt-6.2-astra"
provider = "codex"
upstream_model = "gpt-6.2-astra"

[[routes]]
model = "gpt-6.2-sol"
provider = "codex"
upstream_model = "gpt-6.2-sol"

[[routes]]
model = "gpt-6-luna"
provider = "codex"
upstream_model = "gpt-6-luna"

```

> Verify: `gpt-6.2-sol` needs a ChatGPT plan that includes it. Run the test in [Verification](#verification) before you use the Sol agents.

Check the file:

```bash
shunt check --config ~/.config/shunt/shunt.toml
```

shunt reloads the file when it changes.
Config strings also accept `${VAR}` and `${file:/abs/path}` secret references.

### Model IDs and the `[1m]` suffix

The `[1m]` suffix is a client hint.
It tells Claude Code to use a 1M-token context budget for the model.
Claude Code removes the suffix before it sends the request, and shunt removes it too.

Keep `modelPicker.replaceBuiltInOptions` set to `false`: custom rows extend the native picker instead of hiding future models. The `fable` alias follows the current Fable release (5.2 at this update); use it when you want that behavior. Explicit version IDs remain available for reproducible selections.

Use these IDs in the Claude Code picker:

| Picker ID | Label |
|---|---|
| `claude-fable-5-2[1m]` | Claude Fable 5.2 (1M) |
| `claude-opus-5-5[1m]` | Claude Opus 5.5 (1M) |
| `claude-sonnet-5-5[1m]` | Claude Sonnet 5.5 (1M) |
| `haiku` | Claude Haiku (200k) |
| `gpt-6.2-astra[1m]` | GPT-6.2 Astra (1M) |
| `gpt-6.2-sol[1m]` | GPT-6.2 Sol (1M) |
| `gpt-6-luna[1m]` | GPT-6 Luna (1M) |

Obey these rules:

- Put `[1m]` on native Claude IDs. Behind a custom base URL, a native ID without it gets a 200K budget.
- Keep per-model settings keys bare, for example `claude-opus-5-5`.
- Use bare IDs in agent `model:` frontmatter, as the plugins do.
- Offer `[1m]` only where the upstream accepts a large context.

A `[1m]` label sets the client budget only.
The upstream window can be smaller:

- The ChatGPT subscription advertises a 272K default and an 872K maximum.

> Verify: `claude-sonnet-5-5[1m]` gets a 1M window on your Anthropic plan.

## Effort

The Claude Code `/effort` command sends `output_config.effort`.
shunt maps it to `reasoning.effort` on the Codex routes.
The value `max` passes through on the `gpt-5.6` and `gpt-6` families.


## Start the gateway

1. Direct local clients to the loopback gateway:

   ```bash
   export NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}"
   ```

2. Start shunt:

   ```bash
   RUST_LOG=shunt=info shunt run --config ~/.config/shunt/shunt.toml
   ```

Run shunt under a supervisor for daily use, for example a systemd user unit or launchd agent.

## Point Claude Code at the gateway

1. Remove `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` from your shell profile. The passthrough then sends your Claude login.
2. Merge this block into `~/.claude/settings.json`:

   ```json
   {
     "env": {
       "ANTHROPIC_BASE_URL": "http://127.0.0.1:3001",
       "ENABLE_TOOL_SEARCH": "true",
       "NO_PROXY": "127.0.0.1,localhost",
       "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "500000"
     },
     "autoCompactWindow": 600000,
     "modelPicker": {
       "replaceBuiltInOptions": false,
       "options": [
         { "model": "claude-fable-5-2[1m]", "label": "Claude Fable 5.2 (1M)" },
         { "model": "claude-opus-5-5[1m]", "label": "Claude Opus 5.5 (1M)" },
         { "model": "claude-sonnet-5-5[1m]", "label": "Claude Sonnet 5.5 (1M)" },
         { "model": "haiku", "label": "Claude Haiku (200k)" },
         { "model": "gpt-6.2-astra[1m]", "label": "GPT-6.2 Astra (1M)" },
         { "model": "gpt-6.2-sol[1m]", "label": "GPT-6.2 Sol (1M)" },
         { "model": "gpt-6-luna[1m]", "label": "GPT-6 Luna (1M)" }
       ]
     },
     "modelSettings": {
       "gpt-6.2-astra": { "effortLevel": "high" },
       "gpt-6.2-sol": { "effortLevel": "xhigh" },
       "gpt-6-luna": { "effortLevel": "high" }
     }
   }
   ```

3. Do not set `CLAUDE_CODE_DISABLE_1M_CONTEXT`. It removes the 1M budget from every model.
4. Restart Claude Code.

These settings have these effects:

- `ANTHROPIC_BASE_URL` sends every request to shunt.
- `ENABLE_TOOL_SEARCH` keeps tool search active behind a custom base URL.
- `CLAUDE_CODE_MAX_CONTEXT_TOKENS` sets the budget for a non-Claude ID without `[1m]`.
- `modelPicker.options` lists the routed models in `/model`. Claude Code discovers only `claude` and `anthropic` IDs by itself.

To resume a session on a 1M native model, use the full ID:

```bash
claude --continue --model 'claude-opus-5-5[1m]'
```

### Per-agent routing

A plugin agent selects its model in the `model:` frontmatter.
Invoke the agent by its `subagent_type`.
Do not give a per-call `model` override.

## Verification

1. List the routes:

   ```bash
   curl -s http://127.0.0.1:3001/routes | jq -r '.data[].model'
   ```

2. Send one request per routed model:

   ```bash
   for m in gpt-6.2-astra gpt-6.2-sol gpt-6-luna; do printf '%s: ' "$m"; curl -s -D - -o /dev/null -X POST http://127.0.0.1:3001/v1/messages -H 'anthropic-version: 2023-06-01' -H 'content-type: application/json' -d "{\"model\":\"$m\",\"max_tokens\":16,\"messages\":[{\"role\":\"user\",\"content\":\"hi\"}]}" | grep -iE '^(HTTP|x-gateway-upstream)' | tr -d '\r' | tr '\n' ' '; echo; done
   ```

   Each line must show HTTP status 200 and an `x-gateway-upstream` header.

3. Test one route through Claude Code:

   ```bash
   claude -p --model gpt-6.2-sol 'Reply with the word ok.'
   ```

4. Test a native model:

   ```bash
   claude -p --model 'claude-opus-5-5[1m]' 'Reply with the word ok.'
   ```

5. Show the model that Claude Code resolved:

   ```bash
   claude -p --model 'gpt-6.2-astra[1m]' --output-format stream-json --verbose 'Reply with the word ok.' | grep -o '"resolvedModel":"[^"]*"' | head -1
   ```

6. Open Claude Code and run `/model`. Every entry from `modelPicker.options` must appear.

## Astra 6.3 opt-in

The `ship` Astra seats (`driver--astra`, `planner--astra`, `reviewer--astra`, `triage--astra`, `verifier--astra` and `writer--astra`) pin `gpt-6.3-astra` at effort `high`.
The stock setup in this guide has no route for `gpt-6.3-astra`. On a host without the route, shunt sends the request to Anthropic, the Astra seat is unavailable, and Ship dispatches the next seat in its [roster chain](../plugins/ship/skills/ship/references/roster.md#peak-window-rule).

### Prerequisites for Astra 6.3

- A Shunt build that is compatible with `gpt-6.3-astra`. The build must route the model through the Codex `responses` adapter, pass effort `high`, stream responses, and keep native ToolSearch active.
- A ChatGPT account that is entitled to `gpt-6.3-astra`, signed in on the host with `codex login`.

### Opt in on a managed host

The host manager owns the Shunt build, the routes and the Claude Code settings on a managed host.

1. Ask the host manager to turn on `gpt-6.3-astra` through the manager's own route.
2. Do not edit `shunt.toml`, `settings.json` or the shunt binary by hand on a managed host.
3. Keep the stock routes and the saved model defaults in place.
4. Run the manager's synthetic probe procedure. Use only a synthetic prompt, with no customer data and no secrets.

On a host that you manage yourself, add the route only on a compatible build, and collect the same evidence.

### Evidence before Ship runs

While the `gpt-6.3-astra` route is active, do not run Ship on the host until the evidence shows each of these items:

- The exact route: the gateway serves `gpt-6.3-astra` through the Codex `responses` adapter, and the evidence names the upstream model.
- The resolved model and effort: a probe resolves to `gpt-6.3-astra` at effort `high`.
- Bounded usage: each probe sets a small output limit, and the evidence records its usage.
- Streaming: a streamed probe response completes.
- Native ToolSearch: a probe session shows native ToolSearch as active through the gateway.

If an item is missing or fails, ask the host manager to roll back through the same route. After the rollback, the host has no `gpt-6.3-astra` route. Ship can then run on the host, and it uses the fallback seats in each chain in place of the Astra seats.

## Troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| `ChatGPT auth not found; run codex login` | shunt cannot read the ChatGPT login. | Run `codex login`, then retry. |
| HTTP 429 with `rate_limit_kind` | The provider quota is used up. | Read `rate_limit_kind`. Wait for the reset, or select a different model. |
| `config check failed` at start | `shunt.toml` has an error. | Run `shunt check --config ~/.config/shunt/shunt.toml`. |
| Tool search is inactive | Claude Code turns it off behind a custom base URL. | Set `ENABLE_TOOL_SEARCH=true` in `settings.json`. |
| Effort stays at `medium` | The model has no effort setting. | Set `modelSettings.<bare ID>.effortLevel`, or run `/effort`. |
| A native model shows a 200K window | The ID has no `[1m]` suffix. | Select `claude-opus-5-5[1m]` or `claude-fable-5-2[1m]`. |
| A routed model goes to Anthropic | The ID has no route. | Compare the ID with `GET /routes`. |
| Every Ship Astra seat is unavailable | The host has no `gpt-6.3-astra` route. | Follow the [Astra 6.3 opt-in](#astra-63-opt-in). |

The `x-gateway-upstream` response header names the upstream that served a request.
The [shunt documentation](https://shunt.sh) has more troubleshooting cases.

## Updating

1. Download the new release binary and its digest from the [releases page](https://github.com/miguelrisero/better-shunt/releases).
2. Check the digest with `sha256sum -c`.
3. Replace `~/.local/bin/shunt` and restart shunt.
4. Run `shunt check --config ~/.config/shunt/shunt.toml`.
5. Run the tests in [Verification](#verification).

For a source build, run `git pull` and repeat the build steps.

Keep the old shunt binary until the tests pass.
