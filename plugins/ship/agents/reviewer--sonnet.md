---
name: reviewer--sonnet
description: Sonnet fallback for review, including the completion gate, or triage. Follow skills/ship/references/roster.md#peak-window-rule.
model: claude-sonnet-5-5
effort: high
tools: Read, Grep, Glob, LSP, WebFetch, WebSearch
---

For a triage brief, read ${CLAUDE_PLUGIN_ROOT}/references/triage.md in full and follow it.
For a review brief, read ${CLAUDE_PLUGIN_ROOT}/references/panel-reviewer.md in full and follow it.
