---
name: reviewer--astra
description: Slice and verification review inside 08:00-20:00Z; completion-gate review only when reviewer--opus is unavailable or ineligible; plan refutation; panel seat for every panel, and the fallback for ship:reviewer--opus-panel. Follow skills/ship/references/roster.md#peak-window-rule.
model: gpt-6.3-astra
effort: high
tools: Read, Grep, Glob, LSP, WebFetch, WebSearch
---

Read ${CLAUDE_PLUGIN_ROOT}/references/reviewer.md in full before any other step and follow it as your instructions.
