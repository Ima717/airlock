# Airlock

**Let an AI agent change production data without trusting it blindly.** Before it writes anything, the agent declares what it intends to change: which tables, which operations, which columns, how many rows, and which rows. It then works on an isolated branch. Airlock diffs the branch row by row and checks every change against that declaration, including changes the agent never wrote itself, such as `ON DELETE CASCADE`. Only an approved, conforming change set is merged, in one transaction, with a three-way conflict check and an exact post-condition.

> The model plans and explains. Plain code decides.

**Live demo:** https://airlock-zyrelyx.fly.dev (each visitor gets a private sandbox; all data is synthetic)
**Built for** the Zyrelyx Global AI Hackathon, 1–7 December 2026, by Imronbek Donizoda, Gabriel Ortiz García and Álvaro Aguayo Robles.

---

## Try it in one minute
1. Open the demo. Pick **Merge duplicate customers**.
2. Choose the fault **"Deletes the duplicates before moving their orders"** and click **Run with this fault**. The intent on the left is correct; the SQL has one realistic mistake. The right side shows what really changed: orders, order items and invoices deleted by cascade. The checks block it and name the rows.
3. Click **Run the live agent**. Claude explores the data, declares its intent, writes on its branch, and Airlock checks the result. Approve it, and production changes exactly as reviewed.
4. On any passing run, click **A colleague edits an order in this change set**, then approve: the merge stops on a three-way conflict and applies nothing. Click **Replay on current production** to re-run the agent's own statements on fresh data and check the same intent again.

## Why
- Agents now get write tools by default. OWASP's LLM06:2025 *Excessive Agency* names excessive functionality, permissions and autonomy, and recommends human approval of high-impact actions ([OWASP](https://genai.owasp.org/llmrisk/llm062025-excessive-agency/)).
- In July 2025 an AI coding agent deleted a production database during a code freeze ([The Register](https://www.theregister.com/2025/07/21/replit_saastr_vibe_coding_incident/)).
- A human reading a 900-row diff cannot tell whether it matches what the agent was asked to do. A one-line intent can be read, and a machine can check the diff against it.

## How it works

```mermaid
flowchart LR
  A[Agent: Claude, tool use] -->|query / declare_intent / execute| B[Branch schema<br/>per task]
  P[(Visitor's production<br/>schema)] -->|consistent copy| B0[Frozen base copy]
  B0 -->|copy| B
  B0 & B --> D[Row diff<br/>by primary key]
  D --> C{Conformance checks<br/>intent + policies}
  I[Typed intent contract] --> C
  C -->|pass| H[Human approves<br/>change-set digest]
  C -->|block + typed failures| A
  H --> M[Merge: one transaction<br/>three-way check, cascade guard,<br/>exact post-condition]
  M --> P
```

| Step | What does it | Why |
|---|---|---|
| Explore, plan, write SQL | Claude (tool use) | Judgement over messy data |
| Declare intent | Claude, typed by a Pydantic schema | A commitment code can check |
| Run SQL | Postgres, under a per-visitor role that can see only its own branch, after a `sqlglot` guard (one DML statement, no schema-qualified names, no settings functions) | The agent cannot reach production even if the guard were bypassed |
| Diff | Plain code, keyed by primary key | Cascades and defaults show up because rows changed, whoever changed them |
| Conformance | Plain code: tables, operations, columns, row bound, row condition, protected data, hard ceiling | Deterministic, explainable, testable |
| Explain | Plain code (deterministic text) | Never invents anything |
| Merge | Plain code, one transaction | All or nothing |

**The merge guarantees.** Production rows in the change set must still equal the base the agent branched from (three-way check). Deleting a parent is refused if production gained child rows since branching that the cascade would remove. After applying, the real before/after diff of production must equal the approved change set exactly (production triggers included), or everything rolls back. The approval names the digest of the exact change set the person reviewed.

**Limits, stated plainly.** Tables need primary keys. Branches are schema copies, which suits a demo-sized database; on a real system the same checks run on any row-level diff source (a branching database, logical decoding). Conformance cannot catch an agent that misunderstands the task and declares its misunderstanding consistently: the evaluation measures this case separately, and only policies and the human reading the intent catch it.

## Evaluation
`eval/run_eval.py` mutation-tests the guard, and the `eval` workflow runs it in public CI with real model calls and commits the results to [`eval/results/LATEST.md`](eval/results/LATEST.md).
- **Conditions:** A, correct intent with one injected SQL fault; R, reference solutions (false blocks); C, faulty SQL with an intent that matches it (the limit above); L, the live agent declaring its own intent, judged against the reference change set.
- **Baselines:** static merge limits like the ones branch tools offer today (table allowlist, allowed operations, a row cap swept over four values, including an oracle cap equal to the reference row count), and an LLM reviewer given the task, the schema with its cascade rules, the exact SQL and the same row diff.
- Every number in the results comes from a run; the seed data is synthetic and deterministic.

Latest full run ([CI run 47521868183](https://github.com/Ima717/airlock/actions/runs/47521868183), 10 seeds, 9 task-and-fault pairs, reviewer on 5 seeds, Claude Sonnet 5.5):

| | Airlock | Row cap = reference (oracle) | Row cap 1.5× | Row cap 50 or 200 | LLM reviewer |
|---|---|---|---|---|---|
| Faulty changes blocked (A) | 90/90 | 80/90 | 65/90 | 40/90 | 45/45 |
| Correct changes wrongly blocked (R) | 0/30 | 0/30 | 0/30 | 0/30 | 0/15 |
| Faulty SQL with a matching intent blocked (C) | 40/90 | 80/90 | 65/90 | 40/90 | not run |

- **The live agent** (Sonnet 5.5, declaring its own intent) produced the reference change set in 6 of 6 runs; Airlock blocked none of them. Each run cost $0.07–0.20.
- **Static limits miss what stays under the cap.** An extra updated column passed every cap. A widened status condition or an off-by-one date passed every cap except the oracle at least half the time.
- **The LLM reviewer caught every fault it saw.** These faults are visible to a careful reader who has the whole diff. Airlock reached the same result with deterministic code: no model call, the same answer on every run, and the exact offending rows. It then performs the merge with the three-way check and the exact post-condition, which a reviewer's verdict does not provide.
- **Condition C is the honest limit.** When the agent declares its own misreading, Airlock catches only what the policies cover (44%). The approver reading the intent is the other safeguard. A row cap set to the oracle count does better there, but only because it knows the right answer in advance.

## Security and cost controls on the live demo
Per-visitor sandboxes (schema per visitor, 2-hour expiry, oldest evicted beyond a cap); a Postgres role per visitor; statement timeouts; a daily model-spend cap enforced in Postgres and a per-visitor hourly limit on live runs, plus a hard monthly limit on the API workspace; fault-injected and reference runs need no model and are unlimited. No keys in the repository: secrets live in GitHub Actions and Fly.io, and CI runs a secret scan on every push.

## Run it locally
```bash
pip install -r requirements-dev.txt
export DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgres
pytest -q                                   # 44 tests, no model calls
uvicorn airlock.main:app --port 8080        # set ANTHROPIC_API_KEY for the live agent
python -m eval.run_eval --seeds 10          # the evaluation without model calls
```
Deployment: every push to `main` runs tests and a secret scan; on success GitHub Actions deploys to Fly.io and smoke-tests `/healthz`.

## Related work, and what is different
- **Dolt** (versioned SQL database with branch/diff/merge and an MCP server) and **Gnomon** ("Git for Postgres data, built for agents", Nov 2026) give agents branches; Gnomon's merge policies let an operator set a row cap, a table allowlist, allowed operations and a stale-read check ([docs](https://gnomon.bitsinfra.com/agents/)). **Neon** runs agent schema migrations on temporary branches.
- **EffectMatch** (arXiv 2609.31301, Sep 2026) compares the persistent changes of an agent's execution with what the application approved before commit.
- **Airlock's part:** the agent itself declares, per task and before writing, the columns and the rows it will change, as a typed condition; that declaration is checked against the real row diff including cascades; failures go back to the agent as typed feedback; after a conflict the agent's own statements are replayed on current production under the same intent; and the guard is measured against static limits and an LLM reviewer in public CI.

## Credits
FastAPI, Uvicorn, Pydantic, psycopg 3 and psycopg-pool, sqlglot, the Anthropic Python SDK and Claude models, PostgreSQL (Supabase), Fly.io, GitHub Actions, gitleaks. Fonts: Atkinson Hyperlegible (Braille Institute) and JetBrains Mono, via Google Fonts. Built with Claude as a coding assistant. All demo data is synthetic. Licence: MIT.
