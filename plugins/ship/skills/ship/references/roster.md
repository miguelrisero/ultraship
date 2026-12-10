# Agent roster

Dispatch the scoped name. Leave the Agent `model` field unset. On an unavailable agent, dispatch the next entry in the chain and record it on the run board. A Sol seat that sends no message and starts no tool call for 10 minutes, with no tool call still running, is unavailable: stop it and dispatch the next entry in its chain. If all admitted writer or planner seats are unavailable, retain the task as pending and report the missing seat. A panel with a missing seat and no fallback is incomplete.

## Peak-window rule

Use the UTC time at dispatch. The peak window starts at 08:00Z and ends before 20:00Z. Read each chain from first seat to last fallback.

| Role | In window | Outside window | Last fallback |
|---|---|---|---|
| Writer | `writer--sol`, `writer--opus` | `writer--opus`, `writer--sol` | [Neon writer](neon-seat.md#writer) |
| Slice and verification reviewer | `reviewer--sol`, `reviewer--opus` | `reviewer--opus`, `reviewer--sol` | `reviewer--sonnet` |
| Deep review and simplify | `reviewer--sol`, `reviewer--opus`, `reviewer--sonnet` | `reviewer--opus`, `reviewer--sonnet` | — |
| Triage | `triage--sol`, `triage--opus` | `triage--opus`, `triage--sol` | `reviewer--sonnet` |
| Planner (normal, important, and P0) | `planner--sol`, `planner--opus` | `planner--opus`, `planner--sol` | [Neon planner](neon-seat.md#roles) |
| Researcher | `researcher--luna`, `researcher--opus` | `researcher--opus`, `researcher--luna` | `researcher--sonnet` |
| Driver | `ship:driver`, `driver--sol` | `ship:driver`, `driver--sol` | — |
| Chief | Launch with `claude-opus-5-5` | Launch with `claude-opus-5-5` | — |
| Completion-gate review (exact pushed head before merge) | `reviewer--opus`, `reviewer--sol` | `reviewer--opus`, `reviewer--sol` | `reviewer--sonnet` |

Give every triage seat, including `reviewer--sonnet`, the [Babysit triage contract](../../babysit/SKILL.md#one-round) with per-item dispositions.
Use `reviewer--sol` for the completion-gate review only when `reviewer--opus` is unavailable.
Use `driver--sol` only when `ship:driver` is unavailable.
Use `planner--fable52`, `writer--fable52`, or `reviewer--fable52` only when the owner names Fable for that lane or brief.
Start batch work (benchmarks, mutation batteries, eval cells) only from 20:00Z to before 07:00Z, unless it blocks an owner topic due today.

Try each seat once per attempt. Start a rework attempt with the chain for its dispatch time.
If an owner-selected Fable seat is unavailable, use the applicable chain. Use the panel fallback below when Fable fills a panel seat.

## Seat details

| Agent | Model | Effort | Use | Panel or verifier fallback |
|---|---|---|---|---|
| `ship:planner--fable52` | `claude-fable-5-2` | xhigh | Planning | — |
| `ship:planner--opus` | `claude-opus-5-5` | xhigh | Planning | — |
| `ship:planner--sol` | `gpt-6.2-sol` | xhigh | Planning | — |
| `ship:writer--opus` | `claude-opus-5-5` | xhigh | Code | — |
| `ship:writer--sol` | `gpt-6.2-sol` | xhigh | Code | — |
| `ship:writer--fable52` | `claude-fable-5-2` | high | Code | — |
| `ship:driver` | `claude-opus-5-5` | xhigh | Lane ship tail | — |
| `ship:driver--sol` | `gpt-6.2-sol` | xhigh | Driver fallback only | — |
| `ship:reviewer--opus` | `claude-opus-5-5` | xhigh | Review, including the completion gate; light and high panels | `reviewer--sol`, then `reviewer--sonnet` |
| `ship:reviewer--sol` | `gpt-6.2-sol` | xhigh | Review | `reviewer--sonnet` |
| `ship:reviewer--opus-panel` | `claude-opus-5-5` | xhigh | Design and final panels (required seat) | `reviewer--astra` |
| `ship:reviewer--fable52` | `claude-fable-5-2` | xhigh | Review or panel seat | `reviewer--opus-panel` |
| `ship:reviewer--astra` | `gpt-6.2-astra` | xhigh | Plan refutation and all panels | `reviewer--sol`, then `reviewer--sonnet` |
| `ship:reviewer--luna` | `gpt-6-luna` | medium | All panels | `reviewer--sonnet` |
| `ship:reviewer--sonnet` | `claude-sonnet-5-5` | high | Review | — |
| `ship:triage--opus` | `claude-opus-5-5` | xhigh | Babysit triage | — |
| `ship:triage--sol` | `gpt-6.2-sol` | xhigh | Babysit triage | — |
| `ship:researcher--opus` | `claude-opus-5-5` | xhigh | Research | — |
| `ship:researcher--luna` | `gpt-6-luna` | medium | Research | — |
| `ship:researcher--sonnet` | `claude-sonnet-5-5` | high | Research | — |
| `ship:verifier--opus` | `claude-opus-5-5` | xhigh | Billing and authorization | `verifier--astra` |
| `ship:verifier--astra` | `gpt-6.2-astra` | xhigh | Billing and authorization | — |

Use `reviewer--astra` for plan refutation. Apply its fallback chain from the table if the seat is unavailable.
Opus agents never run at effort max. Keep the [Neon seat limits](neon-seat.md).

## Panel seats

| Tier | Seats (`ship:` prefix) | Use |
|---|---|---|
| `light` | `reviewer--luna`, `reviewer--astra`, `reviewer--opus` | Cheap checks |
| `design` | `reviewer--astra`, `reviewer--opus-panel`, `reviewer--luna` | Design and architecture |
| `high` (default) | `reviewer--opus`, `reviewer--astra`, `reviewer--luna` | Plan refutation and branch review |
| `final` | `reviewer--astra`, `reviewer--opus-panel`, `reviewer--luna` | Final review before push |

## Search order

Reviewers, triage and verifiers skip this order. They use Grep and Glob on an exact canonical absolute path, and Read for files.

Every other role searches in this order.

1. LSP for definitions and references.
2. `mcp__fff__multi_grep` to batch related patterns in one call.
3. `mcp__fff__find_files` and `mcp__fff__grep`.
4. Grep and Glob when fff is not loaded.
