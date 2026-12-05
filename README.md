# Airlock

Reviewable, mergeable data changes for AI agents: the agent declares what it intends to change, works on an isolated copy, and Airlock checks the real row changes against that intent before anything reaches production.

Built for the Zyrelyx Global AI Hackathon (1–7 Dec 2026). Work in progress; this README grows with the build.

## Run locally
```bash
pip install -r requirements-dev.txt
export DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgres
pytest -q
uvicorn airlock.main:app --reload --port 8080
```

## Credits
FastAPI, Uvicorn, Pydantic, psycopg, the Anthropic Python SDK (Claude models), PostgreSQL. Full list in docs/CREDITS.md as the build progresses.

## Licence
MIT
