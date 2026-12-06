# Panels

## Tiers

| Tier | Seats (`ship:` prefix) | Use |
|---|---|---|
| `light` | `reviewer--luna`, `reviewer--astra`, `reviewer--opus` | Cheap checks |
| `design` | `reviewer--astra`, `reviewer--opus-panel`, `reviewer--luna` | Design and architecture |
| `high` (default) | `reviewer--opus`, `reviewer--astra`, `reviewer--luna` | Plan refutation and branch review |
| `final` | `reviewer--astra`, `reviewer--opus-panel`, `reviewer--luna` | Final review before push |

`reviewer--opus-panel` uses `claude-opus-5-5` at xhigh effort and is a required seat in `design` and `final`. When it is unavailable, `reviewer--astra` takes the seat; in `design` and `final`, where Astra already sits, the panel counts one Astra seat and is incomplete.

Model families for vote counting: OpenAI (`sol`, `astra`, `luna`), Anthropic (`opus`, `opus-panel`, `sonnet`, `fable52`).

Panel seat counts: `light` has 3, `design` has 3, `high` has 3, and `final` has 3.

`high` and `final` add one optional [Neon seat](../../ship/references/neon-seat.md) (Google, `gemini-4-neon-xhigh`) outside these counts. It adds a Google vote as evidence; the required seats, quorum and verdict exclude it.

## Challenge lenses

| Type | Persona names |
|------|---------------|
| `code-audit` | `security-analyst`, `performance-engineer`, `dx-advocate`, `maintainability-architect` |
| `architecture` | `systems-architect`, `devops-sre`, `product-engineer`, `cost-optimizer` |
| `data-model` | `database-architect`, `api-designer`, `compliance-officer`, `migration-specialist` |
| `feature-plan` | `product-manager`, `tech-lead`, `qa-strategist`, `ux-advocate` |
| `security` | `penetration-tester`, `compliance-officer`, `incident-responder`, `supply-chain-analyst` |
| `cost-decision` | `cfo-finops`, `platform-engineer`, `growth-lead`, `risk-analyst` |
| `migration` | `migration-specialist`, `rollback-specialist`, `data-integrity-auditor`, `devops-sre` |
| `custom` | 3 to 6 distinct names from the bundled persona roster |

The roster is the `.md` filenames in `${CLAUDE_SKILL_DIR}/personas/`, except `_format.md`. Every seat applies every selected lens in one combined report.
