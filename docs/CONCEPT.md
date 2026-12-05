# Airlock: concept package (Gold Method Step 5, written end-first)

## 1. The win announcement (what we are building towards)
"The Zyrelyx Global AI Hackathon prize goes to **Airlock**, by a team of three students. Airlock lets AI agents change production data without being trusted blindly. Before it touches anything, the agent declares a typed intent: which tables, which operations, which columns, how many rows, and which rows. It then works on an isolated branch. Airlock diffs the branch row by row and checks, in plain code, that every change conforms to the declared intent and to the database's policies, including changes the agent never wrote itself, such as foreign-key cascades. Only an approved, conforming change set is merged, in one transaction, with a three-way conflict check against production. The judges singled out its evaluation: the team mutation-tested their own guard in public CI. Airlock blocked 90 of 90 faulty change sets with no false blocks. Static merge limits blocked 44–89%. An LLM reviewer given the same diff also caught every fault it saw, and the team reported that plainly, along with the case their checker cannot catch."

(Numbers from CI run 47521868183; they are replaced by the final frozen run.)

## 2. The idea in one line
Don't ask a second model whether the SQL looks right. Make the agent commit to what it means to change, then check the data with plain code, and merge exactly what was checked.

## 3. What is new (against Dolt, Gnomon, Neon, EffectMatch)
Branching for agent data exists: Dolt (branch/diff/merge, MCP server); Gnomon (Nov 2026: branches inside Postgres, with operator-set merge policies: row cap, table allowlist, allowed operations, stale-read check); Neon (temporary branches for schema migrations). EffectMatch (arXiv 2609.31301, Sep 2026) compares an execution's persistent effects with what the application approved before commit. Airlock's own contribution:
1. **The agent declares, per task and before writing, a typed intent**: tables, operations, columns, a row bound and a row condition. Operator limits say what any agent may ever do; the intent says what this agent meant to do now, so it catches widened conditions under the cap and extra columns.
2. **Checked against the real row diff, cascades included**; violations go back to the agent as typed feedback.
3. **Rebase by intent**: after a conflict, the agent's own statements are replayed on current production and checked against the same intent.
4. **Measured**: mutation testing in public CI against static limits (swept, including an oracle cap) and an LLM reviewer that sees the same diff, with the limit of the approach (consistent misreadings) reported as its own condition.
The model plans; plain code checks and decides. The agent writes its own SQL; Airlock checks the result.

## 4. The 3-minute video (opens on the block)
- 0:00–0:30 The block, first: "merge duplicate customers" run with a labelled fault (duplicates deleted before their orders moved). The intent card says customers and orders; the observed side shows order items and invoices deleted by cascade. Red, with the exact rows.
- 0:30–1:10 The live Claude agent on the same task: it declares an intent, writes on its branch, every row matches; approve; production changes exactly as reviewed.
- 1:10–1:40 Production changes while approval waits (a colleague edits an order): the merge stops on a three-way conflict and applies nothing. "Replay on current production" re-runs the agent's statements and checks the same intent; approve; exact.
- 1:40–2:20 Architecture in one diagram: what is model, what is code; per-visitor isolation; caps.
- 2:20–2:50 Evaluation table from the CI run, including the condition Airlock cannot catch.
- 2:50–3:00 Who uses it next week; the repo.

## 5. The three questions judges are most likely to ask
1. **"Isn't this Gnomon or Dolt?"** They provide branches and operator-set merge limits. Airlock adds an agent-declared, per-task intent at row and column level, checked against the diff including cascades, plus rebase by intent. The evaluation compares against those static limits directly.
2. **"What if the agent declares a broad intent, or misunderstands the task?"** A broad intent is one readable line for the approver, and policies cap it independently. A consistent misunderstanding passes conformance by construction; we measure that case separately (condition C) instead of hiding it.
3. **"Does it scale?"** Schema copies suit the demo database; the checks run on any row-level diff source (a branching database, logical decoding). Conformance is linear in changed rows. Tables need primary keys; we refuse otherwise.

## 6. Spec (only what the demo and those answers need)
See docs/SPEC.md.
