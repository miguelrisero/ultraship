# Agent roster

Dispatch the scoped name. Leave the Agent `model` field unset. On an unavailable agent, dispatch the next entry in the chain and record it on the run board. An Astra or Sol seat that sends no message and starts no tool call for 10 minutes, with no tool call still running, is unavailable: stop it and dispatch the next entry in its chain. If all admitted writer or planner seats are unavailable, retain the task as pending and report the missing seat. A panel with a missing seat and no fallback is incomplete.

## Peak-window rule

Use the UTC time at dispatch. The peak window starts at 08:00Z and ends before 20:00Z. Read each chain from first seat to last fallback.

| Role | In window | Outside window | Last fallback |
|---|---|---|---|
| Writer | `writer--astra`, `writer--opus` | `writer--opus`, `writer--astra` | [Neon writer](neon-seat.md#writer) |
| Slice and verification reviewer | `reviewer--astra`, `reviewer--opus` | `reviewer--opus`, `reviewer--astra` | `reviewer--sonnet` |
| Deep review and simplify | `reviewer--astra`, `reviewer--opus`, `reviewer--sonnet` | `reviewer--opus`, `reviewer--sonnet` | — |
| Triage | `triage--astra`, `triage--opus` | `triage--opus`, `triage--astra` | `reviewer--sonnet` |
| Planner (normal, important, and P0) | `planner--astra`, `planner--opus` | `planner--opus`, `planner--astra` | [Neon planner](neon-seat.md#roles) |
| Researcher | `researcher--luna`, `researcher--opus` | `researcher--opus`, `researcher--luna` | `researcher--sonnet` |
| Driver | `ship:driver`, `driver--astra` | `ship:driver`, `driver--astra` | — |
| Chief | Launch with `claude-opus-5-5` | Launch with `claude-opus-5-5` | — |
| Completion-gate review (exact pushed head before merge) | `reviewer--opus`, `reviewer--astra`, `reviewer--sonnet` | `reviewer--opus`, `reviewer--astra`, `reviewer--sonnet` | `reviewer--luna` |
| Lane-owned protected-row review | `reviewer--opus`, `reviewer--astra` | `reviewer--opus`, `reviewer--astra` | `reviewer--luna` |

Give every triage seat, including `reviewer--sonnet`, the [Babysit triage contract](../../babysit/SKILL.md#one-round) with per-item dispositions.
Resolve each seat's model from its agent definition.
Apply the contributor rule to slice, verification, completion-gate and lane-owned protected-row reviewers and to billing and authorization verifiers.
Use the [commit record](pipeline.md#commit-record) on the run board for the reviewed range.
Skip each seat whose resolved model contributed to any commit in that range. Keep the chain order for the eligible seats.
Take the billing and authorization verifier from the chain `verifier--opus`, `verifier--astra`, `verifier--sonnet`. Hold the verification when a commit that the lane added to the reviewed range has a missing attribution in the commit record, or when no eligible registered verifier remains. Resume it when the commit record attributes every such commit and an eligible registered verifier is available.
Use `reviewer--astra` for the completion-gate review only when `reviewer--opus` is unavailable or ineligible.
Use `reviewer--luna` as the last fallback for both [important planning](pipeline.md#important-planning) rounds, after the refutation chain and after the verification reviewer chain.
Use `driver--astra` only when `ship:driver` is unavailable.
Use `planner--fable52`, `writer--fable52`, or `reviewer--fable52` only when the owner names Fable for that lane or brief.
Use `driver--sol`, `planner--sol`, `reviewer--sol`, `triage--sol`, or `writer--sol` only when the owner names Sol for that lane or brief.
Start batch work (benchmarks, mutation batteries, eval cells) only from 20:00Z to before 07:00Z, unless it blocks an owner topic due today.

Try each seat once per attempt. Start a rework attempt with the chain for its dispatch time.
If an owner-selected Fable or Sol seat is unavailable, use the applicable chain. Use the panel fallback below when Fable fills a panel seat.

### Exact-head reviews

For completion-gate and lane-owned protected-row review, use the applicable [chain above](#peak-window-rule).
Try `reviewer--sol` first only when the owner names Sol for that lane or brief.
Apply the contributor rule to every candidate, including owner selections and fallbacks.
Treat each seat under an active runway hold as unavailable.
For row review, require a reviewer independent of both the PR author and the writer.
Skip unavailable or ineligible seats in order. Use `reviewer--luna` only as the last eligible fallback.
Keep the review pending if no eligible seat remains.

## Seat details

| Agent | Model | Effort | Use | Panel or verifier fallback |
|---|---|---|---|---|
| `ship:planner--fable52` | `claude-fable-5-2` | xhigh | Planning | — |
| `ship:planner--opus` | `claude-opus-5-5` | xhigh | Planning | — |
| `ship:planner--astra` | `gpt-6.3-astra` | high | Planning | — |
| `ship:planner--sol` | `gpt-6.2-sol` | xhigh | Planning when the owner names Sol | — |
| `ship:writer--opus` | `claude-opus-5-5` | xhigh | Code | — |
| `ship:writer--astra` | `gpt-6.3-astra` | high | Code | — |
| `ship:writer--sol` | `gpt-6.2-sol` | xhigh | Code when the owner names Sol | — |
| `ship:writer--fable52` | `claude-fable-5-2` | high | Code | — |
| `ship:driver` | `claude-opus-5-5` | xhigh | Lane ship tail | — |
| `ship:driver--astra` | `gpt-6.3-astra` | high | Driver fallback only | — |
| `ship:driver--sol` | `gpt-6.2-sol` | xhigh | Driver when the owner names Sol | — |
| `ship:reviewer--opus` | `claude-opus-5-5` | xhigh | Review, including the completion gate; light and high panels | `reviewer--astra`, then `reviewer--sonnet` |
| `ship:reviewer--sol` | `gpt-6.2-sol` | xhigh | Review when the owner names Sol | `reviewer--sonnet` |
| `ship:reviewer--opus-panel` | `claude-opus-5-5` | xhigh | Design and final panels (required seat) | `reviewer--astra` |
| `ship:reviewer--fable52` | `claude-fable-5-2` | xhigh | Review or panel seat | `reviewer--opus-panel` |
| `ship:reviewer--astra` | `gpt-6.3-astra` | high | Review, plan refutation, and all panels | `reviewer--sonnet` |
| `ship:reviewer--luna` | `gpt-6-luna` | medium | All panels; last fallback for both important planning rounds and [exact-head reviews](#exact-head-reviews) | `reviewer--sonnet` |
| `ship:reviewer--sonnet` | `claude-sonnet-5-5` | high | Review | — |
| `ship:triage--opus` | `claude-opus-5-5` | xhigh | Babysit triage | — |
| `ship:triage--astra` | `gpt-6.3-astra` | high | Babysit triage | — |
| `ship:triage--sol` | `gpt-6.2-sol` | xhigh | Babysit triage when the owner names Sol | — |
| `ship:researcher--opus` | `claude-opus-5-5` | xhigh | Research | — |
| `ship:researcher--luna` | `gpt-6-luna` | medium | Research | — |
| `ship:researcher--sonnet` | `claude-sonnet-5-5` | high | Research | — |
| `ship:verifier--opus` | `claude-opus-5-5` | xhigh | Billing and authorization | `verifier--astra`, then `verifier--sonnet` |
| `ship:verifier--astra` | `gpt-6.3-astra` | high | Billing and authorization | `verifier--sonnet` |
| `ship:verifier--sonnet` | `claude-sonnet-5-5` | high | Billing and authorization | — |

Use `reviewer--astra` for plan refutation. Apply its fallback chain from the table if the seat is unavailable or the [important planning](pipeline.md#important-planning) seat rules skip it, for example when `planner--astra` wrote the plan.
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
