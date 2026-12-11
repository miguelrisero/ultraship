# Panels

## Tiers

Use the [panel seats](../../ship/references/roster.md#panel-seats) and their [fallbacks](../../ship/references/roster.md#seat-details).
Resolve each seat's model from its agent definition.
Skip a fallback whose resolved model is already reserved for or used by another seat of the same panel, and try the next eligible entry in its chain.
A seat whose eligible chain runs out stays missing. When the required seat of `design` or `final` stays missing, the panel is incomplete.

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
