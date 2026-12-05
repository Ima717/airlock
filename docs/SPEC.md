# Countersign spec (as built)

## Data model (Postgres)
- `core.*`: spend ledger (reserve/settle against a daily cap), per-IP rate events, append-only traces.
- `countersign.sessions`: one per visitor (cookie). Sandbox schema `s_<sid>` is that visitor's "production": a synthetic CRM (customers, orders, order_items, invoices) with UUID keys. Every foreign key is `ON DELETE CASCADE`, so a careless delete reaches order items and invoices. The seed is deterministic and labelled synthetic: 77 customers including 9 planted duplicates (letter case or leading spaces in the email), plus traps (two different customers with the same name, a paid order on the 1 June boundary, a stale pending order with an invoice, six unique customers with messy emails including a tab). Sandboxes expire after 2 hours; at most 150 are kept; a janitor runs every 10 minutes.
- `countersign.tasks`: task, agent kind, status, intent, verdict, explanation, change set, the agent's write statements, readable labels for listed ids, merge result (including any replay under an approved rule), approval mode, source run (for replays).
- Per task: a branch schema `s_<sid>_t<n>` and a frozen base `s_<sid>_t<n>_base`, both copied from production in one `REPEATABLE READ` transaction (one snapshot); foreign keys re-added on the copies.
- `countersign.audit`: append-only.

## Agent isolation
- Every agent statement passes a sqlglot guard: exactly one SELECT, INSERT, UPDATE, DELETE or UNION; no data-modifying statement nested in WITH or a subquery; no SELECT INTO; only the branch's own tables (and CTEs the statement defines), so no catalogs or information_schema; no schema-qualified tables; no `set_config`, `setval`, `pg_*` or other denied functions; no SET or utility commands. Reads are limited to 51 rows inside the database.
- It then runs as a per-visitor Postgres role `ag_<sid>` (NOLOGIN) that holds privileges only on that visitor's branch, via `SET LOCAL ROLE`, a pinned `search_path` with `pg_temp` last, and a 2-second statement timeout, inside a savepoint. At most 50 rows come back to the model. Pooled connections are reset (`DISCARD TEMP`, `RESET ALL`) when returned.
- Writes are refused until an intent has been declared.

## Pipeline
1. `open_branch`: base and branch from one snapshot; grant the branch to the visitor's role.
2. Agent run on the branch. Tools: `query` (read), `declare_intent`, `execute` (write, only after an intent), `finish`. At most 14 model steps; spend reserved before and settled after each step.
3. `diff.compute(base, branch)`: per table, rows keyed by primary key give inserts, updates (with changed columns) and deletes. Cascades and defaults appear because the diff reads data, not SQL. Tables without a primary key, and tables with user triggers, are refused.
4. `checks.check(intent, change_set, schema, policy)`: deterministic checks with typed results and the offending rows:
   - the intent names real tables and columns; the change set is not empty;
   - changed tables are declared (indirect cascades named as such); operations and updated columns are declared;
   - rows per table within the declared bound;
   - every changed row satisfies the declared condition (old row for update and delete, new row for insert), with cross-table conditions evaluated on the base state;
   - values: every changed column got the value its rule declares (constant, or old-to-new map); `any` is reported as a warning;
   - exact scope: every base row the condition selects was changed (fails closed when base rows are unavailable);
   - policies: protected tables (invoices may not be updated or deleted), protected columns (ids, order totals, invoice amounts and numbers), a hard ceiling of 200 changed rows;
   - a warning when an intent has no condition.
5. `explain`: a plain-English summary built deterministically from the verdict; `feedback` turns failed checks into typed text the agent can act on.
6. Approve (the approval carries a digest of the change set: sha256, first 16 hex characters; the task row is locked against a second approval) or reject. Approval mode `rule` (default) or `rows`. After a block, "send the failures back" starts a new live run with that feedback.
7. `merge.apply`: one transaction, tables locked (SHARE ROW EXCLUSIVE):
   - three-way check: each production row the change set touches must still equal its base row (for an insert, the key must still be free);
   - cascade guard: a parent delete is refused if production holds child rows the change set does not account for;
   - rule re-check on current production: every row the change set updates or deletes must still satisfy the approved rule, and for exact intents a row the rule now selects but the change set lacks is a conflict;
   - database errors become conflicts (nothing applied), never a stuck run;
   - a snapshot of production is taken, changes are applied in foreign-key order (inserts parents first, then updates, then deletes children first), and the actual before/after diff must equal the approved change set exactly, or everything rolls back.
8. Rebase by intent: after a conflict, the agent's own stored write statements are replayed on a fresh branch of current production and checked against the same intent. With an approved rule this happens inside the approval: if every check passes (row bound included) the replay merges without a second approval; otherwise it is shown for review.

## Intent contract (typed, Pydantic)
`Intent{summary, tables:[{table, operations:[insert|update|delete], columns:[..], set:[Assign], max_rows:int, where:[Cond], exact:bool=true}]}`.
- `Cond{col, op, value}`; all conditions must hold. Ops: eq, ne, lt, lte, gt, gte, in, not_in, is_null, not_null, like, ilike; referenced_by / not_referenced_by (`table.column`); count_referencing (`{ref, where, gte/lte}`); references_where (`{ref, where}`); changes_under / unique_under (transforms); duplicate_under (`{transform, keep_first_by}`). Text compares as a number only when written canonically.
- `Assign{col, to | map | transform | any}`: required for every updated column; on updated rows every declared column is checked, changed or not; inserts are checked against constant rules.
- One entry per table.
- Conditions are evaluated in Python over rows; they are never compiled to SQL.

## Agents
- **Live agent**: Claude Sonnet 5.5 through tool use; Haiku 5.5 as the fallback on persistent transient errors (and for typed calls). 5 live runs per visitor address per hour, 30 new sandboxes per address per hour, and a daily spend cap enforced in Postgres.
- **Fault-injected agent** (labelled): the reference intent with one deliberate mistake in the SQL. 19 faults across five tasks (merge duplicate customers; ship paid orders from the first half of the year; cancel stale pending orders; normalise customer emails; move loyal customers to enterprise).
- **Reference agent**: the correct intent and SQL.

## Evaluation (public CI, `eval` workflow)
- Conditions: A (correct intent, faulty SQL), R (reference solutions: false blocks), C (faulty SQL with an intent that matches it: the honest limit), L (the live agent declaring its own intent, compared with the reference change set).
- Guards: Countersign; static limits (table and operation allowlist plus a row cap at exact, 1.5×, 50 and 200); an LLM reviewer given the task, the schema with cascade rules, the SQL and the row diff; Countersign and the reviewer combined.
- Recorded per check: Countersign's time; the reviewer's time and model cost. Live runs log the declared intent and how many conditions are readable rules versus id lists.
- Condition D (no model calls): production drifts while approval waits (a row in the change set edited, a new matching row, a row leaving the rule); row-bound approval versus approving the rule, judged against the correct change on the drifted data.
- Reference intents are rules from the task text; only the duplicate-to-original map is data.
- Output: JSON and a Markdown table committed by the workflow run, with the run link.

## UI (one page, same origin)
Task tabs, then run buttons (live, fault-injected, reference). Three panels: Declared (intent card and the agent's steps), Checks (verdict, each check, explanation, approve or reject), Observed (the change set by table, offending rows highlighted). Two buttons change production while approval waits; "Replay on current production"; "Reset my sandbox".

## Command line
`python -m countersign.cli branch | check | merge | drop` on any Postgres schema whose tables have primary keys and no user triggers; identity and stored generated columns and foreign keys into other schemas are handled; policies from a JSON file.

## MCP server
`python -m countersign.mcp_server` (stdio): start_task, query, declare_intent, execute, check on any Postgres schema. No merge tool: `check` prints the merge command for a person. Task state (intent, writes) is kept in `~/.countersign`.
