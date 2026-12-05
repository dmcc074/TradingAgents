---
name: architecture-design
description: Use when a spec has been approved and you need to design the architecture - folder structure, module boundaries, interfaces, data models, and failure strategy - before writing the implementation plan.
---

# Architecture Design

## Overview

Turn an approved spec into a concrete architecture: the folder structure, module
boundaries, public interfaces and contracts, data models, and the failure
strategy. This is the phase between an approved design spec (from brainstorming)
and the bite-sized implementation plan (from writing-plans). The output is
detailed enough that writing-plans can decompose it into tasks without inventing
structure.

**Announce at start:** "I'm using the architecture-design skill to design the architecture."

<HARD-GATE>
Do NOT invoke writing-plans, write any code, or scaffold any project until you
have presented the architecture and the user has approved it. The spec tells you
WHAT to build; this phase decides HOW it is structured. Both must be approved
before planning begins.
</HARD-GATE>

## Inputs

- **The approved spec** — the design document produced and approved during brainstorming (`docs/specs/YYYY-MM-DD-<topic>-design.md`). Read it in full before designing anything. Note its global constraints, success criteria, and any decisions already locked in.

## Who Does the Work

The Conductor drives this phase and dispatches the specialists:

- **Backend Architect** — leads: folder structure, module boundaries, public interfaces/contracts, and the failure strategy.
- **Data Engineer** — brought in when there are persistent data models, schemas, migrations, or data flows to design.
- **Frontend Engineer** — brought in when there are user-facing contracts, component boundaries, or client/server interfaces to design.

The Conductor holds context across specialists and reconciles their outputs into a single coherent architecture.

## Checklist

You MUST create a task for each of these items and complete them in order:

1. **Load the approved spec** — read it fully; extract constraints, success criteria, and locked decisions
2. **Design folder structure & module boundaries** — Conductor dispatches the Backend Architect; decide where things live and what each module is responsible for
3. **Define public interfaces/contracts** — exact signatures, inputs, outputs, and error types for each boundary
4. **Define data models** — entities, fields with types, relationships, and migrations (Data Engineer); user-facing contracts as needed (Frontend Engineer)
5. **Define the failure strategy** — idempotency, reconciliation, retries, timeouts, and error handling at each boundary
6. **Produce a concrete directory tree** — the actual tree, no `etc.` or vague placeholders
7. **Write the architecture doc** — append an architecture section to the spec, or save a short `docs/specs/YYYY-MM-DD-<topic>-architecture.md`
8. **Architecture self-review** — check against the spec for coverage, placeholders, and consistency (see below)
9. **User approval checkpoint** — HARD gate; user must approve before planning
10. **Transition to implementation** — invoke the writing-plans skill

## Process Flow

```dot
digraph architecture_design {
    "Load approved spec" [shape=box];
    "Design folders & boundaries" [shape=box];
    "Define interfaces/contracts" [shape=box];
    "Define data models" [shape=box];
    "Define failure strategy" [shape=box];
    "Produce directory tree" [shape=box];
    "Write architecture doc" [shape=box];
    "Architecture self-review\n(fix inline)" [shape=box];
    "User approves architecture?" [shape=diamond];
    "Invoke writing-plans skill" [shape=doublecircle];

    "Load approved spec" -> "Design folders & boundaries";
    "Design folders & boundaries" -> "Define interfaces/contracts";
    "Define interfaces/contracts" -> "Define data models";
    "Define data models" -> "Define failure strategy";
    "Define failure strategy" -> "Produce directory tree";
    "Produce directory tree" -> "Write architecture doc";
    "Write architecture doc" -> "Architecture self-review\n(fix inline)";
    "Architecture self-review\n(fix inline)" -> "User approves architecture?";
    "User approves architecture?" -> "Design folders & boundaries" [label="changes requested"];
    "User approves architecture?" -> "Invoke writing-plans skill" [label="approved"];
}
```

**The terminal state is invoking writing-plans.** Do NOT begin implementation from this skill. The ONLY skill you invoke after architecture-design is writing-plans.

## The Process

**Designing folders and module boundaries:**

- Break the system into modules that each have one clear purpose and communicate through well-defined interfaces.
- For each module, be able to answer: what does it do, how do you use it, and what does it depend on?
- Files that change together live together. Split by responsibility, not by technical layer.
- In an existing codebase, explore the current structure first and follow established patterns. Only restructure where the spec's work genuinely requires it.

**Defining interfaces and contracts:**

- For every module boundary, write the concrete signature: function/method names, parameter names and types, return types, and the error types raised.
- These signatures are what writing-plans will hand to task implementers, so they must be exact — not "a function that validates input" but the real signature.
- Prefer narrow, explicit contracts. A consumer should understand a boundary without reading its internals.

**Defining data models:**

- List each entity with its fields and types, keys, and relationships.
- Note migrations and any backfill/reconciliation needed for existing data.
- Define ownership: which module reads and which writes each model.

**Defining the failure strategy:**

- **Idempotency:** which operations must be safe to retry, and how (idempotency keys, upserts, dedupe).
- **Reconciliation:** how divergent or partial state is detected and repaired.
- **Retries & timeouts:** where retries apply, backoff, and bounds; timeouts at each external call.
- **Error handling:** which errors are surfaced, which are swallowed, and the contract for each boundary on failure.

## After the Design

**Documentation:**

- Append an **Architecture** section to the approved spec, or save a short `docs/specs/YYYY-MM-DD-<topic>-architecture.md`.
  - (User preferences for location override this default.)
- The document MUST contain:
  1. A concrete **directory tree** of files to create/modify.
  2. The **interface signatures** for every module boundary.
  3. The **data model** (entities, fields, types, relationships, migrations).
  4. The **failure strategy** (idempotency, reconciliation, retries, error handling).
- Write clearly and concisely. Commit the architecture document to git.

**Architecture Self-Review:**
After writing the architecture doc, look at it with fresh eyes:

1. **Spec coverage:** Does the architecture support every requirement in the spec? List any gaps.
2. **Placeholder scan:** Any "TBD", vague signatures, or `etc.` in the directory tree? Fix them.
3. **Consistency:** Do the interface signatures, data model field names, and module boundaries agree with each other?
4. **Scope check:** Is this focused on the spec, with no speculative modules? Apply YAGNI.

Fix any issues inline. No need to re-review — just fix and move on.

**User Approval Gate:**
After the self-review passes, present the architecture and ask the user to approve:

> "Architecture written and committed to `<path>`. Please review the directory tree, interfaces, data model, and failure strategy, and let me know if you want changes before we write the implementation plan."

Wait for the user's response. If they request changes, make them and re-run the self-review. Only proceed once the user approves.

**Implementation:**

- Invoke the writing-plans skill to turn the approved architecture into a bite-sized implementation plan.
- Do NOT invoke any other skill. writing-plans is the next step.

## Red Flags

- Interfaces described in prose instead of concrete signatures
- A directory tree with `...` or `etc.` instead of the actual files
- Data models with undefined fields or missing types
- No failure strategy — retries, idempotency, and reconciliation left unaddressed
- Module boundaries that leak internals or have unclear responsibilities
- Designing modules the spec doesn't call for (speculative architecture)
- Skipping the user approval checkpoint before invoking writing-plans

## Key Principles

- **Spec first** - the approved spec is the source of truth for WHAT; this phase decides HOW
- **Concrete over abstract** - real signatures, real trees, real field types
- **Explicit boundaries** - each module understandable and testable in isolation
- **Failure is a feature** - design idempotency, retries, and reconciliation up front
- **YAGNI** - design only what the spec requires
- **Approval before planning** - the HARD gate is not optional
