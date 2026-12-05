# Countersign

**Let an AI agent change production data without trusting it blindly.** Before it writes anything, the agent declares what the change is: which rows (a condition, and that *every* row it selects will change), which operations, and what each changed column becomes. It then works on an isolated branch. Countersign diffs the branch row by row and checks the real data against that declaration, including rows the agent never touched directly (`ON DELETE CASCADE`) and rows it should have changed but did not. A person approves the declaration; the merge applies exactly the checked change, or nothing.

> The agent signs what it will change; a person countersigns the rule; plain code checks every row and decides.

**Live demo:** https://countersign-zyrelyx.fly.dev (each visitor gets a private sandbox; all data is synthetic)
**Built for** the Zyrelyx Global AI Hackathon, 1–7 December 2026, by Imronbek Donizoda, Gabriel Ortiz García and Álvaro Aguayo Robles.

---

## Try it in one minute
1. Open the demo and pick **Ship paid orders from the first half of the year**. Choose the fault **"Uses 1 May instead of 1 June"** and click **Run with this fault**. The declared intent is right; the SQL leaves the paid orders from May unshipped. Countersign lists the rows the condition selects but the change left out, and blocks it.
2. Click **Run the live agent**. Claude explores the data, declares its intent (readable conditions, the new value of each column), writes on its branch, and Countersign checks the result.
3. On a passing run, click **A colleague edits an order in this change set**, keep **Countersign the rule** ticked, and click **Countersign and merge**. Production moved, so the first merge stops; Countersign replays the agent's statements on current production, every check still passes against the intent you approved, and it merges without asking again. On *Merge duplicate customers*, **A new order arrives for a customer being deleted** shows the rule covering a row you never saw: the replay moves that order too. When the declared row bound is tight (the live agent usually declares one), a replay that needs more rows is shown to you instead.

## Why
- Agents get write tools by default. OWASP LLM06:2025 *Excessive Agency* recommends human approval of high-impact actions ([OWASP](https://genai.owasp.org/llmrisk/llm062025-excessive-agency/)). In July 2025 an AI agent deleted a production database during a code freeze ([The Register](https://www.theregister.com/2025/07/21/replit_saastr_vibe_coding_incident/)).
- An approval is only as good as what the approver can read. Nobody can check a 900-row diff against a task by eye, and a second model's opinion of the SQL is another guess. A short declaration (*orders where status = paid and placed before 1 June; every one of them; status becomes shipped*) can be read in seconds, and code can check every row against it.

## How it works

```mermaid
flowchart LR
  A[Agent: Claude, tool use] -->|query / declare_intent / execute| B[Branch schema<br/>per task]
  P[(Production<br/>schema)] -->|one snapshot| B0[Frozen base copy]
  B0 -->|copy| B
  B0 & B --> D[Row diff<br/>by primary key]
  D --> C{Checks: scope, exact scope,<br/>values, bounds, policies}
  I[Typed intent] --> C
  C -->|pass| H[Person approves<br/>the intent or the rows]
  C -->|block + typed failures| A
  H --> M[Merge: one transaction<br/>three-way check, rule re-check,<br/>exact post-condition]
  M -->|production moved and<br/>the rule was approved| R[Replay the agent's statements<br/>on current production, check again]
  R -->|still passes| M
  M --> P
```

| Step | What does it | Why |
|---|---|---|
| Explore, plan, write SQL, declare intent | Claude (tool use); the intent is a Pydantic-typed tool input | Judgement over messy data, as a commitment code can check |
| Run SQL | Postgres, under a per-visitor role that can see only its own branch, after a `sqlglot` guard (one DML statement; no nested writes, `SELECT INTO`, schema-qualified names or settings functions) | The agent cannot reach production even if the guard were bypassed |
| Diff | Plain code, keyed by primary key | Cascades and defaults show up because rows changed, whoever changed them |
| Check | Plain code: tables, operations, columns, row condition, **exact scope** (no selected row left out), **values** (each changed column got its declared value), row bound, protected data, hard ceiling | Deterministic, explainable, testable; names the offending rows |
| Explain | Plain code (deterministic text) | Never invents anything |
| Merge | Plain code, one transaction | All or nothing |

**The intent.** Per table: operations; for each updated column a value rule (a constant, a map from old to new value, a transform such as *trimmed and lowercased*, or an explicit *any* that the approver sees); a condition; `exact` (every row the condition selects must change); a row bound. Conditions are rules a person can read and code can evaluate: comparisons, and rules about other rows: *no invoice points to this order* (`not_referenced_by`), *at least three paid, shipped or delivered orders point to this customer* (`count_referencing`), *the customer this order belongs to is a later duplicate* (`references_where` with `duplicate_under`), *the email would change when trimmed and lowercased, and would then match no other customer* (`changes_under`, `unique_under`). Id lists remain possible and are shown as names. Conditions are evaluated in Python over rows, never compiled into SQL.

**The merge guarantees.** Production rows in the change set must still equal the base the agent branched from (three-way check). A parent delete is refused if production gained child rows the cascade would remove. The approved rule is evaluated again on current production: every row the change set updates or deletes must still satisfy it (an invoice that arrived meanwhile makes a cancellation a conflict), and with an exact intent every row it now selects must be in the change set. After applying, the real before/after diff of production must equal the approved change set exactly, or everything rolls back. Tables are locked for the merge; the approval names the digest of the change set the person reviewed.

**Approve the rule, not only the rows.** If production moves while approval waits, a row-level approval is stale. With *Approve the rule* (the default), Countersign replays the agent's stored statements on a fresh branch of current production and checks the result against the intent the person approved, row bound included. If every check passes, it merges without asking again; if not, it shows the new change for review.

**Limits, stated plainly.**
- An agent that misreads the task and declares its misreading consistently passes conformance by construction (condition C below). The approver reading the intent is the safeguard there; the evaluation measures this case instead of hiding it.
- Value maps (which duplicate merges into which original) are lists; the UI shows them as names, but a long list is still a list.
- Tables need primary keys. Tables with user triggers are refused (a branch copy does not carry triggers, and a trigger firing again at merge time would break the exact post-condition). Identity and stored generated columns and foreign keys into other schemas (Supabase's `auth.users`) are handled; `serial` columns with a sequence default are not.
- Branches are schema copies and the checks read whole tables: right for a demo database and for small operational fixes, not for million-row tables. The checks themselves only need a base snapshot and a row diff, which a branching database or logical decoding can supply.

## Use it on your own Postgres
```bash
python -m countersign.cli branch --dsn "$DATABASE_URL" --schema public --name fix1        # fix1_base (frozen) + fix1 (writable)
# the agent, a script or a person changes schema fix1 (SET search_path TO fix1)
python -m countersign.cli check  --dsn "$DATABASE_URL" --base fix1_base --branch fix1 --intent intent.json
python -m countersign.cli merge  --dsn "$DATABASE_URL" --prod public --base fix1_base --branch fix1 --intent intent.json
python -m countersign.cli drop   --dsn "$DATABASE_URL" --name fix1
```
`check` and `merge` exit with status 1 when the change does not conform, so they fit a CI job. Policies (protected tables and columns, a ceiling) come from `--policy policy.json`.

## Use it from Claude Code, Cursor or any MCP client
`countersign.mcp_server` gives an agent five tools on your own Postgres: `start_task` (branch the schema), `query`, `declare_intent`, `execute` and `check`. There is deliberately no merge tool: when `check` passes, it prints the command a person runs to review and merge, so the agent's declaration is always countersigned by someone else.
```json
{"mcpServers": {"countersign": {"command": "python", "args": ["-m", "countersign.mcp_server"],
  "env": {"COUNTERSIGN_DSN": "postgresql://user:password@host:5432/db", "COUNTERSIGN_SCHEMA": "public"}}}}
```
The same guard applies (one statement, only the branch's own tables, a statement timeout); on your own database there is no per-visitor role, so give the server a database user that can create schemas but should not otherwise write to production.

## Evaluation
`eval/run_eval.py` injects faults into the agent's SQL and measures each guard; the `eval` workflow runs it in public CI with real model calls and commits the results to [`eval/results/LATEST.md`](eval/results/LATEST.md).
- **Tasks and faults:** 5 tasks on the synthetic CRM, 19 faults written as realistic one-line mistakes: widened conditions, omissions (a narrowed date, `trim()` that misses a tab, a strict boundary), wrong values, an inverted `EXISTS`, delete instead of update, an extra column, and statement order that triggers a cascade. A fault counts only on seeds where its change differs from the reference.
- **Conditions:** A, the reference intent with faulty SQL (the intent lists the exact rows, so this measures an agent that understood the task and executed it wrongly); R, reference solutions (false blocks); C, faulty SQL with an intent rebuilt to match it (an agent that misread the task); L, the live agent declaring its own intent, compared with the reference change set.
- **Baselines:** static merge limits like the ones branch tools offer (table and operation allowlist plus a row cap at four values, one of them the oracle count), an LLM reviewer given the task, the schema with its cascade rules, the SQL and the row diff (it never sees the intent, so its C verdict is its A verdict), and Countersign and the reviewer combined.

Final run for the frozen checker ([CI run 47527519386](https://github.com/Ima717/countersign/actions/runs/47527519386), commit d4c55cd, tag `checker-v1`; 10 seeds; reviewer on 3 seeds; Claude Sonnet 5.5). Every number below is in [`eval/results/LATEST.md`](eval/results/LATEST.md) and its JSON.

**Real agent mistakes (condition L, 15 live runs, intents logged).** The agent declared readable rules: 32 of its 33 declared conditions were rules, not id lists.
- **It made the same real mistake in all three email runs, and Countersign caught it every time.** The agent declared the right rule from the task text: emails that change when trimmed and lowercased, and stay unique. Its SQL then used `trim()`, which removes spaces but not tabs. Countersign evaluates the declared rule itself, found the customer whose email ends in a tab, and blocked all three (`scope.complete`). The LLM reviewer approved all three.
- **One correct change was blocked.** The agent declared "at most 16 rows" and changed 17 correct rows. The other 11 correct runs passed.
- **Cost:** each live run cost $0.03–0.08 at Sonnet 5.5's list price (see the note on costs below).

| | Countersign | LLM reviewer |
|---|---|---|
| Real agent errors blocked (L) | 3/3 | 0/3 |
| Correct live changes wrongly blocked (L) | 1/12 | 0/12 |

**Injected faults.** Reference intents are rules written from the task text (no row ids or counts); the faults are realistic one-line SQL mistakes.

| | Countersign | Row cap = reference (oracle) | Row cap 1.5× | Row cap 50 or 200 | LLM reviewer | Countersign + reviewer |
|---|---|---|---|---|---|---|
| Faulty changes blocked (A) | 190/190 | 116/190 | 87/190 | 40/190 | 54/57 | 57/57 |
| Correct changes wrongly blocked (R) | 0/50 | 0/50 | 0/50 | 0/50 | 0/15 | 0/15 |
| Misread task, matching intent, blocked (C) | 40/190 | 116/190 | 87/190 | 40/190 | 54/57 | 54/57 |
| Time and model cost per check (median) | 1.4 ms, $0 | | | | 2.4 s, $0.007 | |

**Production changes while approval waits (condition D, no model calls).** "Wrong merge" means production did not end equal to what the correct change on the drifted data would produce.

| Drift (15 cases each) | Approval bound to the reviewed rows: merged / asked again / wrong | Approve the rule: merged / asked again / wrong |
|---|---|---|
| A row in the change set is edited | 0 / 15 / 0 | 15 / 0 / 0 |
| A new row the rule selects arrives | 12 / 3 / 12 | 15 / 0 / 0 |
| A row stops satisfying the rule | 9 / 6 / 9 | 12 / 3 / 0 |

What this shows, and what it does not:
- **Static limits miss what stays under the cap.** Omissions, a wrong status value and an extra column passed every cap, including the oracle, on every seed.
- **The reviewer and Countersign fail in different places.**
  - Where Countersign is better: the reviewer reads the SQL and the task, and it accepted `trim()` as trimming every time: 3 of 3 injected and 3 of 3 live.
  - Where the reviewer is better: when the agent misreads the task and declares the misreading (C), the reviewer caught 95% and Countersign only 21%, from its policies.
  - Together they caught every injected fault.
- **Approving the rule is what keeps an approval useful after production moves.**
  - Row-bound approval asked again whenever a reviewed row changed.
  - It merged a stale change when a new matching row arrived or a reviewed row stopped fitting: 21 wrong merges.
  - Approving the rule merged the correct result in 42 of 45 cases and asked again in the other 3. It never merged a wrong one.
- **Scale and inputs:** 5 tasks on a 77-customer synthetic CRM; the faults and tasks were written by the team.
- **A note on costs:** the run files price tokens at a conservative placeholder of $5 / $25 per million (input / output), the app's default before prices were confirmed. Every call in the run was Claude Sonnet 5.5, whose list price is $2 / $10, so every cost figure is exactly 0.4 times the one in the file; this README reports the list-price figures. The app now uses the list price.

## Security and cost controls on the live demo
Per-visitor sandboxes (schema per visitor, 2-hour expiry, oldest evicted beyond a cap); a Postgres role per visitor; statement timeouts; pooled connections reset after each use; a daily model-spend cap enforced in Postgres and a per-visitor hourly limit on live runs, plus a hard monthly limit on the API workspace; fault-injected and reference runs need no model and are unlimited. No keys in the repository: secrets live in GitHub Actions and Fly.io, and CI runs a secret scan on every push.

## Run it locally
```bash
pip install -r requirements-dev.txt
export DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgres
pytest -q                                   # 93 tests, no model calls
uvicorn countersign.main:app --port 8080        # set ANTHROPIC_API_KEY for the live agent
python -m eval.run_eval --seeds 10          # the evaluation without model calls
```
Deployment: every push to `main` runs tests and a secret scan; on success GitHub Actions deploys to Fly.io and smoke-tests `/healthz`.

## Related work, and what is different
- **Branches for agent data:** Dolt (versioned SQL with branch, diff and merge, and an MCP server); Neon (temporary branches). Gnomon ("Git for Postgres data, built for agents", Nov 2026) branches inside Postgres; its merge runs SQL checks (queries that must return no rows) on the merged result inside the merge transaction, and its approvals go stale when the branch changes ([review docs](https://gnomon.bitsinfra.com/review/)).
- **Change governance:** Bytebase puts agent-authored database changes through SQL review rules, risk-based approval and audit ([Bytebase](https://www.bytebase.com/database-governance-ai-agents/)).
- **Effects and intent:** EffectMatch (arXiv 2609.31301) compares the persistent effects of an execution, omissions and trigger effects included, with an outcome the user or application approved, and argues that letting the agent supply that outcome reduces validation to self-attestation. EPISTEME (arXiv 2611.06563) has coding agents declare an intent type per shell command and checks it against observed file changes. "Stale Does Not Mean Unsafe" (arXiv 2609.29522) shows that re-evaluating a safety predicate at commit beats invalidating every stale approval. WorkOS Airlock (Aug 2026) evaluates each agent tool call against its stated intent and organisation policies ([WorkOS](https://workos.com/airlock)); this project was called Airlock until 5 December and was renamed to avoid the clash, so result files from before the rename use the old name.
- **Countersign's part:** the agent proposes, before writing, a row-and-value rule for the data change (readable conditions over related rows, exact scope, value rules); a person approves that rule, not a snapshot of rows; code checks the real row diff against it, cascades, omissions and wrong values included; at merge the same rule is evaluated on current production, and *approve the rule* replays the change and merges without asking again only while it still fits. The evaluation measures this against static limits, an LLM reviewer and row-bound approval, including the cases where Countersign is not the better guard.

## Credits
FastAPI, Uvicorn, Pydantic, psycopg 3 and psycopg-pool, sqlglot, the MCP Python SDK, the Anthropic Python SDK and Claude models, PostgreSQL (Supabase), Fly.io, GitHub Actions, gitleaks. Site: Geist and Geist Mono (Vercel, SIL Open Font License, via Fontsource), GSAP 3.15 with ScrollTrigger and SplitText (GreenSock standard no-charge licence), Lenis (MIT); the hero's row field is a hand-written WebGL shader. All self-hosted, no CDN. Built with Claude as a coding assistant. All demo data is synthetic. Licence: MIT.
