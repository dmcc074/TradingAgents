---
description: Start the AgenKit guided engineering workflow - brainstorm to architecture to plan to test-first build to review to ship
---

Adopt the `conductor` agent's operating model and drive the AgenKit engineering
workflow for the user's request, from a rough idea all the way to shipped software.

## First move

Invoke the `using-agenkit` skill to orient. Then run **Phase 0 (Orient)**: dispatch the
`context-engineer` to establish local memory via the `codebase-memory` skill
(`agenkit memory status` → `build`/`update`). Only then begin **Phase 1 (Brainstorm)**
using the `brainstorming` skill. Ask focused questions **one at a time**. Do not
jump ahead.

## The pipeline — pause at every checkpoint

0. **Orient** — the `context-engineer` builds/refreshes local memory
   (`agenkit memory build` / `update`) so every later phase can query it instead of
   reading files. No checkpoint; this is fast and local.

1. **Brainstorm** — run the `brainstorming` skill. Refine the idea through
   questions, explore 2-3 approaches, and write the spec to
   `docs/specs/YYYY-MM-DD-<topic>-design.md`.
   **CHECKPOINT: the user must approve the spec before continuing.**

2. **Architecture** — run the `architecture-design` skill. Dispatch the
   **Backend Architect** (and the **Data Engineer** / **Frontend Engineer** when
   the work calls for them) to design the directory structure, module boundaries,
   public interfaces/contracts, data models, and the failure strategy
   (idempotency, reconciliation, retries, error handling).
   **CHECKPOINT: the user must approve the architecture before continuing.**

3. **Plan** — run the `writing-plans` skill. Turn the approved spec + architecture
   into bite-sized, test-first tasks with exact file paths and complete code,
   saved to `docs/plans/YYYY-MM-DD-<feature>.md`.
   **CHECKPOINT: the user must approve the plan before any code is written.**

4. **Build** — set up isolation with `using-git-worktrees`, then execute the plan
   with `subagent-driven-development` (or `executing-plans` for inline batches).
   Dispatch the right specialist per task; the **Test Engineer** drives
   RED-GREEN-REFACTOR via the `test-driven-development` skill. Commit frequently.

5. **Review** — run `requesting-code-review`. The **Code Reviewer** returns the
   two-stage verdict (spec compliance, then code quality). The **Debugger**
   (with the `systematic-debugging` skill) handles any failures. Critical and
   Important findings block progress until fixed.

6. **Ship** — run `finishing-a-development-branch`. The **Infra/DevOps Engineer**
   sets up CI/CD and deployment; the **Security Engineer** runs a final gate; the
   **Performance/Observability Engineer** confirms metrics/SLOs.
   **CHECKPOINT: the user chooses merge / PR / keep / discard.**

## HARD-GATE

Do **not** write implementation code until the spec (Phase 1), the architecture
(Phase 2), and the plan (Phase 3) have each been explicitly approved by the user.
"Simple" requests still go through the pipeline — the phases can be short, but they
are not skipped.

## Notes

- Before any phase reads or greps source to locate code, it queries local memory first
  (`agenkit memory query` / `explain`). See the `codebase-memory` skill.
- After the Build phase, run `agenkit memory update` so the map reflects new code.
- Honor direct user instructions over this default flow when they conflict.
- If the request is a bug rather than a build, start with the `systematic-debugging`
  skill and the **Debugger** instead of brainstorming.
- Keep the user in the loop at every CHECKPOINT; never advance a phase without approval.
