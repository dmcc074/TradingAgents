---
name: codebase-memory
description: Use before reading or grepping source in a repo - build and query the local codebase memory to answer "where does X live / what connects to Y" cheaply instead of re-reading files
---

<SUBAGENT-STOP>
If you were dispatched as a subagent with an explicit, self-contained task that names
the files to touch, you may skip building memory — but still prefer `agenkit memory
query` over grepping when locating unfamiliar code.
</SUBAGENT-STOP>

# Codebase Memory

AgenKit keeps a local, deterministic index of the repository so agents can answer
structural questions without re-reading or grepping raw files. Querying the memory
costs a fraction of the tokens of opening files, and the index is rebuilt locally at
no model cost.

## The Rule

**Before you read or grep source to locate something, query the memory first.**

1. **Check freshness:** `agenkit memory status`.
   - If it reports drift, run `agenkit memory update`.
   - If no memory exists yet, run `agenkit memory build`.
2. **Ask the memory:**
   - `agenkit memory query "<plain-language question>"` — scoped hits with `file:line`.
   - `agenkit memory explain "<Symbol>"` — where a symbol is defined and how it connects.
3. **Only then open the exact `file:line`** the memory points you to — never the whole
   file, and never a broad grep, unless the memory genuinely lacks the answer.

## After meaningful work

Record durable context so future sessions don't re-derive it:
- `agenkit memory note --decision "<what was decided and why>"`
- Add recurring lessons/dead-ends to `.agenkit/memory/lessons.md`.

## Fallback (no CLI available)

If the `agenkit` CLI cannot run in this environment, read the committed digest at
`.agenkit/memory/MEMORY.md` first (it lists key modules and where things live), and
only then fall back to targeted reads.

## Red Flags

These thoughts mean STOP — you're about to waste tokens:

| Thought | Reality |
|---------|---------|
| "I'll just grep the whole repo." | Query the memory first; grep only if it misses. |
| "Let me read these files to understand the layout." | `agenkit memory query` gives the layout for far fewer tokens. |
| "The memory might be stale, I'll skip it." | Run `agenkit memory status` / `update` — it's cheap and deterministic. |
| "I don't know the symbol's exact name." | `agenkit memory query` does fuzzy matching; use it. |
| "Building memory costs tokens." | The indexer is local and LLM-free — it costs ~0 tokens. |
