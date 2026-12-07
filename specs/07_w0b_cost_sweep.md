# 07 — W0b Hypothetical Cost Sweep: Architecture + Implementation Plan (Phases 2–3 combined)

Status: **PROPOSAL, Gate 2/3 for W0b.** The operator approved W0b on 2026-12-07 after the W0 result (no setup is
feasible on UK spot at the profiled Kraken Tier 1 fees). Phases 2 and 3 are combined in this one document because
the change is ~60 lines on top of W0. Approval of this document covers both gates.

## 0. Question

At what **round-trip cost** does any long spot bracket become workable (lift needed ≤ 5 pts, i.e. CANDIDATE, or at
least ≤ 10 pts, i.e. not INFEASIBLE)? The answer is a **target fee level** to look for in verified UK venue fee
schedules. It is not venue data and never becomes a cost profile.

## 1. Design

- New CLI flag: `--hypothetical-rt-bp 10,20,30,40,60,80,100`. Each value N becomes a `CostCase` named
  `hypo_rt<N>` with **N/2 bp on the entry leg and N/2 bp on every exit leg** (fee + slippage combined, symmetric).
  Values must be in (0, 500]; otherwise exit 2.
- `CostCase` gains `hypothetical: bool = False`. Hypothetical cases are **added to**, never substituted for, the
  config profiles. The real-profile results are unchanged.
- Labelling:
  - markdown section headers read `— HYPOTHETICAL (not venue data)`;
  - CSV gains a `hypothetical` column;
  - a caveat line states that these costs are inputs to a what-if, not fees of any venue.
- New report section **"Cost sweep (hypothetical, long side, pooled)"**. One row per `hypo_rt<N>`, with the best
  pooled long cell (lowest lift needed), its lift, its verdict, and the count of CANDIDATE / MARGINAL cells. Then
  one line: the highest swept round trip at which any long cell is CANDIDATE, or "none in the swept range".
- The CSV header changes, so `CODE_VERSION` → `w0-structure-grid/3`. The digest includes the hypothetical
  values (they are part of `costs`).
- No `config/` change; the `CostScenario` schema is untouched. `config/cost_profiles.toml` stays the only source
  of real fees.

## 2. Tasks (test-first, branch `w0b/cost-sweep`)

| Task | Tests first | Then |
|---|---|---|
| T1 | `hypothetical_cases([20, 60])` → per-leg 10/30 bp, `hypothetical=True`, names `hypo_rt20`/`hypo_rt60`; values ≤ 0 or > 500 raise `ValueError` | `structure_grid.hypothetical_cases()` + `CostCase.hypothetical` |
| T2 | On the toy grid with `hypo_rt10` and `hypo_rt200`: the sweep table has one row each, its best cell matches the minimum `lift_needed` in the results, the threshold line is correct, and the HYPOTHETICAL labels and caveat are present; the CSV `hypothetical` column is true only for hypo rows | renderers |
| T3 | CLI: `--hypothetical-rt-bp 20,abc` → exit 2; a valid run lists `hypo_rt20` in the CSV; without the flag, output has no hypo rows | CLI flag, `CODE_VERSION` bump |
| T4 | full suite | Real run from the cache (`--offline`), sweep `10,20,30,40,60,80,100`; then a `--stride 1` re-check of the best cell at the threshold |

## 3. Deliverable at Gate 4 (W0b)

The sweep table and the threshold round trip, set against the profiled Kraken Tier 1 costs. A short list of what
a venue would need to offer (maker/taker bp) to clear the threshold is stated as a **requirement**, not as any
venue's actual fees. Fetching real UK venue fee schedules is a separate step, and only for venues you name.
