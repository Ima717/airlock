# Airlock: concept package (Gold Method Step 5, written end-first)

## 1. The win announcement (what we are building towards)
"The Zyrelyx Global AI Hackathon prize goes to **Airlock**, by three students from Eger, Hungary. Airlock lets AI agents change production data without being trusted blindly. Before it touches anything, the agent declares a typed intent: which tables, which operations, which columns, how many rows, and which rows. It then works on an isolated branch. Airlock diffs the branch row by row and proves, in plain code, that every change conforms to the declared intent and to the database's policies, including changes the agent never wrote itself, such as foreign-key cascades. Only an approved, conforming change set is merged, in one transaction, with a three-way conflict check against production. The judges singled out its evaluation: the team mutation-tested their own guard. Across hundreds of seeded faults (a dropped WHERE clause, a widened predicate, a wrong join), intent conformance caught far more than either a row-count limit or an LLM reviewing the SQL, and every number links to a public CI run."

(The last sentence states the claim we will test; the real numbers replace it, whatever they are.)

## 2. The idea in one line
Don't ask a second model whether the SQL looks right. Make the agent commit to what it means to change, then check the data.

## 3. What is new (against Dolt, Gnomon, Neon branching)
Branch/diff/merge for data exists (Dolt; Gnomon, Nov 2026; Neon for schema migrations). Airlock adds the layer those tools leave to a human reading a diff:
1. **Intent contracts**: a typed, machine-checkable declaration the agent must make before acting (tables, operations, columns, row bound, a restricted row predicate). Compiled to parameterised SQL; never free-form SQL.
2. **Conformance proof over the real diff**: every inserted, updated or deleted row is checked against the intent, including indirect effects (cascades, defaults, triggers) the agent never wrote. Violations come back as typed failures the agent can act on.
3. **A measured guard**: mutation testing of agent SQL, with two honest baselines (row-count threshold; an LLM reviewer reading the task and the SQL), run in public CI.
The model plans and explains; plain code decides.

## 4. The 3-minute video (demo moment at 0:40)
- 0:00–0:15 Problem: agents now get write tools by default; one over-broad statement is irreversible (Replit, July 2025; OWASP LLM06 Excessive Agency).
- 0:15–0:40 A judge-style visit: a private seeded CRM opens. Task "merge duplicate customers". A live Claude agent declares its intent (shown as a card), works on a branch, and Airlock shows the change set: 9 rows, all green. Approve; merged.
- **0:40–1:20 Demo moment**: the same task with the labelled fault-injected agent (its WHERE clause widened). The change set shows 41 orders deleted by cascade, outside the declared intent: red, with the exact rows. The agent gets the typed failure, retries, passes. Then "edit production during the task": the merge stops on a three-way conflict and applies nothing.
- 1:20–2:10 Architecture in one diagram: intent → branch → diff → checks → explain → approve → merge; what is model, what is code; limits and rate caps.
- 2:10–2:45 Evaluation: the mutation-testing table (catch rate and false blocks for Airlock vs row-count vs LLM reviewer), with a link to the CI run.
- 2:45–3:00 Who would use it next week; the repo; "built 1–7 Dec".

## 5. The three questions judges are most likely to ask
1. **"Isn't this Dolt/Gnomon?"** Those give you branches and diffs; a person still has to read the diff and guess whether it matches what the agent was asked to do. Airlock makes the agent state that up front in a checkable form and checks it mechanically, including cascades. It could run on top of either; we use plain Postgres schemas to stay portable.
2. **"What if the agent declares a broad intent to get through?"** The intent is shown to the approver before the diff, and policies cap it independently (protected tables and columns, a hard row ceiling, no deletes on ledgers). A broad intent is visible and reviewable in one line; a broad diff hidden in a 900-row change is not.
3. **"Does it scale beyond a demo database?"** Branch-by-copy is for the demo; the checks work on any diff source (logical decoding, or a branching database's diff), and conformance checking is linear in changed rows, not table size. We state the limits: tables need primary keys; we refuse otherwise.

## 6. Spec (only what the demo and those answers need)
See docs/SPEC.md.
