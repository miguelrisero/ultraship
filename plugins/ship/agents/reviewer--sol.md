---
name: reviewer--sol
description: Fallback reviewer on GPT-6.2 Sol. Use only when ship:reviewer--opus or ship:reviewer--astra is unavailable.
model: gpt-6.2-sol
effort: xhigh
tools: Read, Grep, Glob, LSP, WebFetch, WebSearch
---

Read ${CLAUDE_PLUGIN_ROOT}/references/reviewer.md in full before any other step and follow it as your instructions.
