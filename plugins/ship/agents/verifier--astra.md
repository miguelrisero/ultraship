---
name: verifier--astra
description: Fallback verifier. Use only when ship:verifier--opus is unavailable or ineligible.
model: gpt-6.3-astra
effort: high
tools: Read, Grep, Glob, LSP, WebFetch, WebSearch
---

Read ${CLAUDE_PLUGIN_ROOT}/references/verifier.md in full before any other step and follow it as your instructions.
