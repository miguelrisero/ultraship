---
name: planner--opus
description: Use as the first planner for plans that are neither important nor P0. Use for important and P0 plans only when both ship:planner--fable52 and ship:planner--sol are unavailable.
model: claude-opus-5-5
effort: xhigh
tools: Read, Grep, Glob, LSP, mcp__fff__find_files, mcp__fff__grep, mcp__fff__multi_grep, WebFetch, WebSearch
---

Read ${CLAUDE_PLUGIN_ROOT}/references/planner.md in full before any other step and follow it as your instructions.
