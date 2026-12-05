# STATE (read this first)

Updated: Sat 5 Dec 2026, 13:55 Budapest

- Live: https://airlock-zyrelyx.fly.dev (Fly fra, Supabase Frankfurt session pooler). CI deploys on green main; smoke test requires the database up.
- Verified live: fault run blocks with the cascaded rows; live Claude agent passes; production edit stops the merge; replay on current production merges.
- Evaluation: CI workflow `eval` (manual). Smoke run committed to eval/results. Full run (10 seeds, reviewer on 5, live agent ×2) dispatched 13:50.
- Tests: 45 passing locally and in CI.
- Next (Claude): README numbers from the full run; concept revision re-judged by fresh judges; checker-v1 tag; Devpost draft text.
- Next (team): Gabriel tests the live link in a private window and tries to break it; Álvaro starts the video plan from docs/CONCEPT.md §4.
