---
name: verifier--sonnet
description: Last fallback verifier. Use only when ship:verifier--opus and ship:verifier--astra are unavailable or ineligible.
model: claude-sonnet-5-5
effort: high
tools: Read, Grep, Glob, LSP, WebFetch, WebSearch
---

Read ${CLAUDE_PLUGIN_ROOT}/references/verifier.md in full before any other step and follow it as your instructions.
