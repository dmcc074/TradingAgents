---
name: using-agenkit
description: Use at the start of any engineering task in this kit - establishes how to find and use the AgenKit skills and specialist agents
---

<SUBAGENT-STOP>
If you were dispatched as a subagent to execute a specific task, ignore this skill.
</SUBAGENT-STOP>

<EXTREMELY-IMPORTANT>
If you think there is even a 1% chance a skill might apply to what you are doing, you ABSOLUTELY MUST invoke the skill.

IF A SKILL APPLIES TO YOUR TASK, YOU DO NOT HAVE A CHOICE. YOU MUST USE IT.

This is not negotiable. You cannot rationalize your way out of this.
</EXTREMELY-IMPORTANT>

# Using AgenKit

AgenKit turns a rough idea into shipped software through a guided, specialist-driven engineering workflow. This skill establishes how to find and use the AgenKit skills and specialist agents. Run `/agenkit` to start the guided workflow.

## The Rule

**Invoke relevant or requested skills BEFORE any response or action** — including clarifying questions, exploring the codebase, or checking files. If it turns out wrong for the situation, you don't have to use it.

**Before entering plan mode:** if you haven't already brainstormed, invoke the brainstorming skill first.

Then announce "Using [skill] to [purpose]" and follow the skill exactly. If it has a checklist, create a todo per item.

## The AgenKit Workflow

AgenKit moves through six phases. The Conductor drives the lifecycle, dispatches the right specialist for each task, holds context across phases, and pauses at approval checkpoints.

0. **Orient** — build or refresh local memory so agents query the map instead of reading files (`codebase-memory` skill).
1. **Brainstorm** — turn the idea into a clear, written spec (saved under `docs/specs/...`). Do not write code yet. Get approval on the spec before continuing.
2. **Architecture** — design folders, interfaces, data models, and failure modes.
3. **Plan** — turn the architecture into a bite-sized implementation plan (saved under `docs/plans/...`).
4. **Build** — implement test-first, in an isolated workspace, with the specialist agents.
5. **Review** — check spec compliance first, then code quality.
6. **Ship** — CI/CD and deploy.

## The Specialist Agents

Invoke the right specialist for each task; the Conductor coordinates them.

| Agent | Role |
|-------|------|
| **Conductor** | Orchestrates the workflow end to end, dispatches specialists, holds context, enforces approval checkpoints |
| **Backend Architect** | Server-side architecture, APIs, service boundaries, data flow |
| **Frontend Engineer** | UI implementation, client state, component structure, UX |
| **Data Engineer** | Data models, schemas, migrations, pipelines, storage |
| **Test Engineer** | Test strategy, test-first implementation, coverage of real behavior |
| **Infra/DevOps Engineer** | CI/CD, deployment, release, environments, shipping the work |
| **Security Engineer** | Threat modeling, secrets handling, auth, input validation, hardening |
| **Code Reviewer** | Reviews completed work for spec compliance and code quality |
| **Debugger** | Systematic root-cause investigation of bugs and failures |
| **Performance/Observability Engineer** | Profiling, performance, metrics, logging, tracing |

## Skill Priority

When multiple skills apply, process skills come first — they set the approach, then implementation skills carry it out. Brainstorming and systematic-debugging are AgenKit's most common process skills, but the rule holds for any of them.

- "Let's build X" → brainstorming first, then implementation skills.
- "Fix this bug" → systematic-debugging first, then domain skills.

## Red Flags

These thoughts mean STOP—you're rationalizing:

| Thought | Reality |
|---------|---------|
| "This is just a simple question" | Questions are tasks. Check for skills. |
| "I need more context first" | Skill check comes BEFORE clarifying questions. |
| "Let me explore the codebase first" | Skills tell you HOW to explore. Check first. |
| "I can check git/files quickly" | Files lack conversation context. Check for skills. |
| "Let me gather information first" | Skills tell you HOW to gather information. |
| "This doesn't need a formal skill" | If a skill exists, use it. |
| "I remember this skill" | Skills evolve. Read current version. |
| "This doesn't count as a task" | Action = task. Check for skills. |
| "The skill is overkill" | Simple things become complex. Use it. |
| "I'll just do this one thing first" | Check BEFORE doing anything. |
| "This feels productive" | Undisciplined action wastes time. Skills prevent this. |
| "I know what that means" | Knowing the concept ≠ using the skill. Invoke it. |
| "Let me grep/read to find where this lives" | Query local memory first (`agenkit memory query`). |

## User Instructions

User instructions (AGENTS.md, CLAUDE.md, direct requests, etc.) take precedence over skills, which in turn override default behavior. Only skip skill workflows or instructions when your partner has explicitly told you to.
