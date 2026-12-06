---
name: triage--opus
description: Classify CI failures, review-bot threads, Better Review fallback findings, and advisory Prelint decisions during babysit.
model: claude-opus-5-5
effort: xhigh
tools: Read, Grep, Glob, LSP, WebFetch, WebSearch
---

Read ${CLAUDE_PLUGIN_ROOT}/references/triage.md in full before any other step and follow it as your instructions.
