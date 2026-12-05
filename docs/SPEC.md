# Airlock spec (build order = priority; cut from the bottom)

## Data model (Postgres)
- `core.*`: spend ledger, rate events, traces (done).
- `airlock.sessions(id, schema, created_at, last_seen)`: one per visitor (cookie). Sandbox schema `s_<id>` = that visitor's "production": a synthetic CRM (customers, orders, order_items, invoices) with UUID keys, FKs (orders → customers ON DELETE CASCADE, order_items → orders ON DELETE CASCADE, invoices → orders RESTRICT). Seed is deterministic and labelled synthetic. TTL 2 h; cap on live sandboxes; cleanup on a timer.
- `airlock.tasks(id, session_id, kind, agent, status, intent jsonb, verdict jsonb, created_at)`; per task a branch schema `s_<id>_b<n>` and a frozen base copy `s_<id>_b<n>_base` (small tables; copies are cheap).
- `airlock.audit(id, task_id, at, event, payload)` append-only.

## Pipeline (each step a module with tests)
1. `branch.create(session)`: copy production tables into base and branch schemas inside one transaction (consistent snapshot).
2. Agent run on the branch (tools: `query` read-only, `declare_intent`, `execute` writes allowed only after an intent, `finish`). Statement timeout and row-limit per statement.
3. `diff.compute(base, branch)`: per table, rows keyed by primary key → inserts, updates (changed columns), deletes. Includes cascade and default effects automatically.
4. `intent.check(intent, diff, policies)`: deterministic checks → typed `Verdict` (pass/fail per check, offending rows sample):
   - tables changed ⊆ declared tables (indirect changes reported separately);
   - operations ⊆ declared operations; changed columns ⊆ declared columns;
   - changed rows ≤ max_rows; every changed row satisfies the predicate (old row for update/delete, new row for insert);
   - policies: protected tables, protected columns, hard row ceiling.
5. `explain(verdict)`: model writes a short plain-English summary (structured output). Advisory only.
6. Approve / reject (visitor). On reject with failures, the agent gets them as typed feedback and retries once on a fresh branch.
7. `merge.apply(change_set, production)`: one transaction; lock target rows; three-way check (production row == base row, else conflict); apply in FK-safe order (deletes children-first, inserts parents-first); abort all on any conflict; audit.

## Intent contract (typed)
`Intent{summary, tables:[{table, operations:[insert|update|delete], columns:[..], max_rows:int, where: Predicate}]}`; `Predicate` = tree of `{col, op: eq|ne|lt|lte|gt|gte|in|is_null|not_null|like, value}` with `all`/`any`. Compiled to parameterised SQL; unknown columns rejected.

## Agents
- **Live agent**: Claude (tool use) with the tools above; budget and rate limited per visitor.
- **Fault-injected agent** (labelled in the UI): replays the reference solution with one mutation operator applied (drop WHERE, widen predicate, wrong join key, off-by-one, extra column, delete instead of update).
- **Recorded runs**: real past live runs, replayed from traces when the live budget is exhausted, labelled with their date.

## Evaluation (public CI, `eval` workflow)
- 8 task templates × mutation operators × seeds on the demo schema → several hundred faulty change sets plus the correct ones.
- Guards compared: Airlock conformance; row-count threshold; LLM reviewer (task + SQL → approve/block, structured output).
- Metrics: catch rate on faulty, false-block rate on correct, cost per check. Results JSON + table committed by the workflow run; README links the run.

## UI (one page, same origin)
Task picker → run buttons (live / fault-injected) → timeline (intent card, agent steps, change set grouped by table, checks, explanation) → approve/reject → merge result. Side panel: production tables with highlighted rows. Buttons: "edit production during the task", "reset my sandbox". Limits shown calmly when hit.

## Stretch (cut first)
MCP server exposing the tools (Streamable HTTP, per-visitor token); recorded-run replay; Claude Desktop shown in the video.
