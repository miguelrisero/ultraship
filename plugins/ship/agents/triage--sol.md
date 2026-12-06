---
name: triage--sol
description: Fallback triage on GPT-6.2 Sol. Use only when ship:triage--opus is unavailable.
model: gpt-6.2-sol
effort: xhigh
tools: Read, Grep, Glob, LSP, WebFetch, WebSearch
---

Read ${CLAUDE_PLUGIN_ROOT}/references/triage.md in full before any other step and follow it as your instructions.
