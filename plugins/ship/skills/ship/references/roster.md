# Agent roster

Dispatch the scoped name. Leave the Agent `model` field unset. On an unavailable agent, dispatch the next entry in the chain and record it on the run board. A Sol seat that sends no message and starts no tool call for 10 minutes, with no tool call still running, is unavailable: stop it and dispatch the next entry in its chain. If all admitted writer or planner seats are unavailable, retain the task as pending and report the missing seat. A panel with a missing seat and no fallback is incomplete.

Select the plan class before each planning attempt. Within one attempt, stop at the first available seat or at the end of the chain, and never revisit a seat. A rework attempt starts again at the first seat of its class.
When every planner in the class's chain is unavailable, run the optional [Neon seat](neon-seat.md) as the last planner fallback before you retain the task as pending.

| Agent | Model | Effort | Use | Fallback chain |
|---|---|---|---|---|
| `ship:planner--fable52` | `claude-fable-5-2` | xhigh | Important and P0 plans, first seat | `planner--opus`, then `planner--sol` |
| `ship:planner--opus` | `claude-opus-5-5` | xhigh | Plans that are not important or P0, first seat; important and P0 plans, second seat | `planner--sol` |
| `ship:planner--sol` | `gpt-6.2-sol` | xhigh | Fallback for normal, important, and P0 plans | none |
| `ship:writer--opus` | `claude-opus-5-5` | xhigh | All code | `writer--sol`, then the [Neon writer](neon-seat.md#writer) |
| `ship:writer--sol` | `gpt-6.2-sol` | xhigh | Code when `writer--opus` is unavailable | the [Neon writer](neon-seat.md#writer) |
| `ship:writer--fable52` | `claude-fable-5-2` | high | Code, only when the brief or the owner names Fable 5.2 | `writer--opus`, then `writer--sol`, then the [Neon writer](neon-seat.md#writer) |
| `ship:driver` | `claude-opus-5-5` | xhigh | Lane ship tail | `driver--sol` at low Claude quota only |
| `ship:driver--sol` | `gpt-6.2-sol` | xhigh | Lane ship tail at low Claude quota, with a recorded quota reading | none |
| `ship:reviewer--opus` | `claude-opus-5-5` | xhigh | Slice review, fix read, closing pass, selection, light and high panels, babysit breaker; deep review, simplify | `reviewer--sol`, then `reviewer--sonnet`; deep review and simplify: `reviewer--sonnet` |
| `ship:reviewer--sol` | `gpt-6.2-sol` | xhigh | Fallback for `reviewer--opus` and `reviewer--astra` | `reviewer--sonnet` |
| `ship:reviewer--opus-panel` | `claude-opus-5-5` | xhigh | Design and final panels (required seat) | `reviewer--astra` |
| `ship:reviewer--fable52` | `claude-fable-5-2` | xhigh | Review or panel seat, only when the brief or the owner names Fable 5.2 | `reviewer--opus-panel` |
| `ship:reviewer--astra` | `gpt-6.2-astra` | xhigh | All panels | `reviewer--sol`, `reviewer--sonnet` |
| `ship:reviewer--luna` | `gpt-6-luna` | medium | All panels | `reviewer--sonnet` |
| `ship:triage--opus` | `claude-opus-5-5` | xhigh | Babysit triage | `triage--sol`, then `reviewer--sonnet` |
| `ship:triage--sol` | `gpt-6.2-sol` | xhigh | Babysit triage when `triage--opus` is unavailable | `reviewer--sonnet` |
| `ship:researcher--opus` | `claude-opus-5-5` | xhigh | Research, first seat | `researcher--luna`, then `researcher--sonnet` |
| `ship:researcher--luna` | `gpt-6-luna` | medium | Research, fallback | `researcher--sonnet` |
| `ship:verifier--opus` | `claude-opus-5-5` | xhigh | Billing and authorization | `verifier--astra` |
| `ship:verifier--astra` | `gpt-6.2-astra` | xhigh | Billing and authorization, fallback | none |
| [Neon seat](neon-seat.md) (optional, external) | `gemini-4-neon-xhigh` | xhigh | Extra vote in high and final panels; second researcher beside `researcher--luna`; last planner fallback; last writer fallback. Never a verifier, the only reviewer, or a required seat | none: skip when unavailable; an unavailable Neon writer leaves the slice pending |

`claude-sonnet-5-5` at effort high is the last entry in the reviewer and researcher chains that list it. Opus agents never run at effort max. Sol agents run `gpt-6.2-sol` at explicit effort xhigh.

Under a runway alarm (Claude under 2 hours), the Opus research, triage, slice review, selection, fix read, closing pass and breaker seats take their fallback chain and the ledger records the substitution. Panels keep their seats. Work never stops for quota.

## Search order

Reviewers, triage and verifiers skip this order. They use Grep and Glob on an exact canonical absolute path, and Read for files.

Every other role searches in this order.

1. LSP for definitions and references.
2. `mcp__fff__multi_grep` to batch related patterns in one call.
3. `mcp__fff__find_files` and `mcp__fff__grep`.
4. Grep and Glob when fff is not loaded.
