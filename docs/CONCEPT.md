# Airlock: concept package (Gold Method Step 5, written end-first)

## 1. The win announcement (what we are building towards)
"The Zyrelyx Global AI Hackathon prize goes to **Airlock**, by a team of three students. Airlock lets AI agents change production data without being trusted blindly. Before it touches anything, the agent declares a typed intent: which tables, which operations, which columns, how many rows, and which rows. It then works on an isolated branch. Airlock diffs the branch row by row and checks, in plain code, that every change conforms to the declared intent and to the database's policies, including changes the agent never wrote itself, such as foreign-key cascades. Only an approved, conforming change set is merged, in one transaction, with a three-way conflict check against production. The judges singled out its evaluation: the team mutation-tested their own guard in public CI. Airlock blocked 90 of 90 faulty change sets with no false blocks. Static merge limits blocked 44–89%. An LLM reviewer given the same diff also caught every fault it saw, and the team reported that plainly, along with the case their checker cannot catch."

(Numbers from CI run 47521868183; they are replaced by the final frozen run.)

## 2. The idea in one line
Don't ask a second model whether the SQL looks right. Make the agent commit to what it means to change, then check the data with plain code, and merge exactly what was checked.

## 3. What is new (revision 2)
Branching and merge limits exist (Dolt; Gnomon's operator-set merge policies; Neon); change governance exists (Bytebase); effect checking exists (EffectMatch compares an execution's effects with what the application approved; EPISTEME checks a coding agent's declared intent per shell command against file changes). Airlock's own contribution:
1. **A row-and-value-level intent for a database change, approved by a person.** Which rows (readable conditions, cross-table rules), that every selected row changes (exact scope), and what each changed column becomes (constant, map, transform). The agent proposes it; the person countersigns it; code checks every row against it. That answers EffectMatch's self-attestation objection: the reference is approved by a person, and the observation is the database's own diff.
2. **Checked against the real row diff**: cascades, omissions and wrong values included; failures go back to the agent as typed feedback.
3. **Approve the rule, not the rows**: when production moves before the merge, the agent's statements are replayed on current production and merged without a second approval only while the new change still passes against the approved intent (row bound included); otherwise the person is asked.
4. **Measured in public CI** against static limits (including an oracle cap) and an LLM reviewer that sees the same diff, with the case the checker cannot catch reported as its own condition, and live runs logging the declared intents.
5. **Usable on any Postgres schema** from the command line (branch, check, merge).

## 4. The 3-minute video (opens on the block)
- 0:00–0:30 The block, first: "ship paid orders" with a labelled fault (1 May instead of 1 June). The intent is right; the observed side shows the change and three paid orders the condition selects but the change left out. Red, with the rows.
- 0:30–1:10 The live Claude agent on "normalise customer emails": readable intent, the tab trap handled, every row matches.
- 1:10–1:45 Approve the rule: a colleague edits an order while approval waits; the merge replays and goes through without a second approval, post-check exact. Then the case where the replay needs one row more than approved: Airlock asks.
- 1:45–2:15 Architecture in one diagram: what is model, what is code; per-visitor isolation; caps; the command line.
- 2:15–2:50 Evaluation table from the CI run, including the reviewer's result and the condition Airlock cannot catch.
- 2:50–3:00 Who uses it next week; the repo.

## 5. The three questions judges are most likely to ask
1. **"Isn't this Gnomon, Bytebase or EffectMatch?"** Gnomon's limits are operator-set and per table; Bytebase reviews SQL text; EffectMatch checks effects against an application-supplied outcome. Airlock's reference is a row-and-value intent the person approves for this change, checked against the data diff, and "approve the rule" lets that approval survive production moving. The evaluation compares against static limits and a reviewer directly.
2. **"What if the agent misunderstands the task?"** Then it declares its misunderstanding, and conformance passes by construction: condition C measures it. The person approving reads the intent (rules and named rows, not UUIDs), and the reviewer can be combined with Airlock; the evaluation reports both.
3. **"Does it scale?"** Schema copies and whole-table reads suit small operational fixes, the target use. The checks need only a base snapshot and a row diff, which a branching database or logical decoding can supply. Tables need primary keys and no user triggers; Airlock refuses otherwise.

## 6. Spec (only what the demo and those answers need)
See docs/SPEC.md.
