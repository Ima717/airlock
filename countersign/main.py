"""Countersign web service: API and the demo page, served from one origin."""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg import sql
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from . import agent, agent_sql, explain, labels, sandbox, service
from .core import budget, db
from .core.config import settings
from .core.traces import Trace, read
from .intent import Intent
from .model import ChangeSet
from .tasks import TASKS

log = logging.getLogger("countersign")
WEB = Path(__file__).parent / "web"
COOKIE = "countersign_sid"


def _janitor() -> None:
    while True:
        time.sleep(600)
        try:
            with db.tx() as conn:
                old = conn.execute("select id from countersign.sessions where last_seen < now() - interval '2 hours'").fetchall()
                sandbox.expire(conn)
                for r in old:
                    agent_sql.drop_role(conn, r["id"])
        except Exception:  # never let cleanup take the service down
            log.exception("janitor")


def _migrate_until_ready() -> None:
    """Start serving even if the database is unreachable; /healthz reports it, and this keeps retrying."""
    delay = 2.0
    while True:
        try:
            db.migrate()
            with db.tx() as conn:
                sandbox.migrate(conn)
            log.info("database ready")
            return
        except Exception as e:
            log.warning("database not ready (%s); retrying in %.0fs", type(e).__name__, delay)
            time.sleep(delay)
            delay = min(delay * 2, 60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    threading.Thread(target=_migrate_until_ready, daemon=True).start()
    threading.Thread(target=_janitor, daemon=True).start()
    yield


app = FastAPI(title="Countersign", version="0.2.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=WEB), name="static")


def _ip(request: Request) -> str:
    return request.headers.get("fly-client-ip") or (request.client.host if request.client else "unknown")


def _sid(request: Request, response: Response) -> str:
    sid = request.cookies.get(COOKIE)
    if not sid or not sandbox.SID_RX.match(sid):
        try:  # a new private sandbox costs database space: bounded per visitor address
            budget.check_rate(_ip(request), settings.sandboxes_per_ip_per_hour, what="new sandboxes")
        except budget.RateLimited as e:
            raise HTTPException(429, f"{e}. Enable cookies to keep using your existing sandbox.")
        sid = sandbox.new_sid()
        response.set_cookie(COOKIE, sid, max_age=7200, httponly=True, samesite="lax", secure=request.url.scheme == "https")
    with db.tx() as conn:
        sandbox.ensure(conn, sid)
    return sid


@app.get("/healthz")
def healthz() -> JSONResponse:
    try:
        with db.tx() as conn:
            conn.execute("select 1")
        return JSONResponse({"ok": True, "db": "up"})
    except Exception as e:
        return JSONResponse({"ok": False, "db": "down", "error": type(e).__name__}, status_code=503)


_PAGE: str | None = None


def _page() -> str:
    """index.html with every stylesheet and script URL tagged with a hash of the site's files, so a
    phone that cached an earlier version fetches the new one after each deploy."""
    global _PAGE
    if _PAGE is None:
        h = hashlib.sha256()
        for f in sorted(WEB.rglob("*")):
            if f.is_file():
                h.update(str(f.relative_to(WEB)).encode())
                h.update(f.read_bytes())
        v = h.hexdigest()[:10]
        html = (WEB / "index.html").read_text(encoding="utf-8")
        _PAGE = html.replace('.css"', f'.css?v={v}"').replace('.js"', f'.js?v={v}"')
    return _PAGE


@app.get("/")
def index() -> Response:
    return Response(_page(), media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


@app.get("/api/me")
def me(request: Request, response: Response) -> dict:
    sid = _sid(request, response)
    with db.tx() as conn:
        counts = {t: conn.execute(sql.SQL("select count(*) as n from {}").format(sql.Identifier(sandbox.prod_schema(sid), t))).fetchone()["n"]
                  for t in ("customers", "orders", "order_items", "invoices")}
        spent = conn.execute("select coalesce(spent_usd + reserved_usd, 0) as s from core.llm_spend where day = current_date").fetchone()
    return {"counts": counts, "live_available": bool(settings.anthropic_api_key) and (float(spent["s"]) if spent else 0) < settings.daily_budget_usd,
            "tasks": [{"id": t.id, "title": t.title, "instruction": t.instruction,
                       "faults": [{"id": f.id, "label": f.label} for f in t.faults(None, None)]} for t in TASKS.values()]}


class RunIn(BaseModel):
    task: str
    agent: Literal["live", "fault", "reference"]
    fault: str | None = None
    feedback_from: int | None = None


class ApproveIn(BaseModel):
    digest: str
    # "rule": if production changed, replay the agent's statements and merge without asking again when the new
    # change still passes every check against the intent approved here. "rows": merge exactly this change set or nothing.
    mode: Literal["rule", "rows"] = "rule"


def digest(changes: dict | None) -> str:
    return hashlib.sha256(json.dumps(changes or {}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def _execute(run_id: int, sid: str, body: RunIn, trace_id: uuid.UUID, feedback: str | None, replay: dict | None = None) -> None:
    trace = Trace(trace_id)
    try:
        base, br = service.open_branch(sid, run_id)
        with db.tx() as conn:
            conn.execute("update countersign.tasks set base=%s, branch=%s where id=%s", (base, br, run_id))
        trace.emit("branch", {"base": base, "branch": br})
        if replay:
            res = agent.run_replay(sid, br, Intent.model_validate(replay["intent"]), replay["writes"], replay["source"], trace)
        elif body.agent == "live":
            res = agent.run_live(sid, br, body.task, trace, feedback=feedback)
        elif body.agent == "fault":
            res = agent.run_fault(sid, br, body.task, body.fault or "", trace)
        else:
            res = agent.run_reference(sid, br, body.task, trace)
        cs, verdict, base_rows = service.evaluate_full(sid, base, br, res.intent)
        trace.emit("checked", {"ok": verdict.ok, "total": verdict.total})
        exp = explain.explain(res.intent, verdict)
        with db.tx() as conn:
            conn.execute("""update countersign.tasks set status=%s, intent=%s, verdict=%s, explanation=%s, changes=%s, error=%s, writes=%s,
                            labels=%s where id=%s""",
                         ("checked", Jsonb(res.intent.model_dump()) if res.intent else None, Jsonb(verdict.model_dump()),
                          Jsonb(exp), Jsonb(cs.model_dump()), res.error, Jsonb(res.writes),
                          Jsonb(labels.for_intent(res.intent, base_rows)), run_id))
            conn.execute("insert into countersign.audit(session_id, task_id, event, payload) values (%s,%s,'checked',%s)",
                         (sid, run_id, Jsonb({"ok": verdict.ok, "total": verdict.total, "agent": body.agent})))
    except budget.BudgetExhausted:
        trace.emit("limit", {"reason": "The demo's daily model budget is used up. Fault-injected and reference runs still work."})
        _fail(run_id, "budget")
    except Exception as e:
        log.exception("run %s", run_id)
        trace.emit("error", {"error": f"{type(e).__name__}: {str(e)[:300]}"})
        _fail(run_id, type(e).__name__)


def _fail(run_id: int, why: str) -> None:
    with db.tx() as conn:
        conn.execute("update countersign.tasks set status='failed', error=%s where id=%s", (why, run_id))


@app.post("/api/runs")
def start_run(body: RunIn, request: Request, response: Response, bg: BackgroundTasks) -> dict:
    sid = _sid(request, response)
    if body.task not in TASKS:
        raise HTTPException(404, "unknown task")
    if body.agent == "fault" and body.fault not in {f.id for f in TASKS[body.task].faults(None, None)}:
        raise HTTPException(400, "unknown fault")
    feedback = None
    if body.agent == "live":
        try:
            budget.check_rate(_ip(request))
        except budget.RateLimited as e:
            raise HTTPException(429, f"{e}. Fault-injected and reference runs are unlimited.")
        if body.feedback_from:
            with db.tx() as conn:
                prev = conn.execute("select verdict from countersign.tasks where id=%s and session_id=%s", (body.feedback_from, sid)).fetchone()
            if prev and prev["verdict"]:
                from .checks import Verdict
                feedback = explain.feedback(Verdict.model_validate(prev["verdict"]))
    trace_id = uuid.uuid4()
    with db.tx() as conn:
        busy = conn.execute("select count(*) as n from countersign.tasks where session_id=%s and status='running'", (sid,)).fetchone()["n"]
        if busy:
            raise HTTPException(409, "a run is already in progress in your sandbox")
        run_id = conn.execute("""insert into countersign.tasks(session_id, task, agent, status, fault, trace_id)
                                 values (%s,%s,%s,'running',%s,%s) returning id""",
                              (sid, body.task, body.agent, body.fault, trace_id)).fetchone()["id"]
    bg.add_task(_execute, run_id, sid, body, trace_id, feedback)
    return {"run": run_id}


def _own(conn, run_id: int, sid: str) -> dict:
    row = conn.execute("select * from countersign.tasks where id=%s and session_id=%s", (run_id, sid)).fetchone()
    if not row:
        raise HTTPException(404, "no such run in your sandbox")
    return row


@app.get("/api/runs/{run_id}")
def get_run(run_id: int, request: Request, response: Response) -> dict:
    sid = _sid(request, response)
    with db.tx() as conn:
        row = _own(conn, run_id, sid)
    events = [{"seq": e["seq"], "kind": e["kind"], "payload": e["payload"]} for e in read(row["trace_id"])]
    changes = (row["changes"] or {}).get("changes", [])
    return {"id": row["id"], "task": row["task"], "agent": row["agent"], "fault": row["fault"], "status": row["status"],
            "digest": digest(row["changes"]), "source_run": row["source_run"],
            "error": row["error"], "intent": row["intent"], "verdict": row["verdict"], "explanation": row["explanation"],
            "merge": row["merge"], "labels": row.get("labels") or {}, "events": events, "changes": changes[:300],
            "changes_total": len(changes)}


@app.post("/api/runs/{run_id}/approve")
def approve(run_id: int, body: ApproveIn, request: Request, response: Response) -> dict:
    """The approval names the exact change set the visitor saw (its digest); a second click finds the run already merging."""
    sid = _sid(request, response)
    with db.tx() as conn:
        row = conn.execute("select * from countersign.tasks where id=%s and session_id=%s for update", (run_id, sid)).fetchone()
        if not row:
            raise HTTPException(404, "no such run in your sandbox")
        if row["status"] != "checked":
            raise HTTPException(409, f"run is {row['status']}")
        if not (row["verdict"] or {}).get("ok"):
            raise HTTPException(409, "blocked runs cannot be merged")
        if body.digest != digest(row["changes"]):
            raise HTTPException(409, "the change set differs from the one you reviewed")
        try:
            intent = Intent.model_validate(row["intent"])
        except ValueError:
            raise HTTPException(409, "this run was checked by an older version of Countersign; run it again")
        conn.execute("update countersign.tasks set status='merging' where id=%s", (run_id,))
    try:
        result = service.merge(sid, ChangeSet.model_validate(row["changes"]), intent)
        record = result.model_dump()
        status = "merged" if result.ok else "conflict"
        if not result.ok and body.mode == "rule" and row["writes"]:
            record["replay"] = _replay_under_rule(sid, row, intent, result)
            if record["replay"].get("merged"):
                status = "merged"
    except Exception as e:  # never leave a run stuck in "merging"
        log.exception("merge %s", run_id)
        record, status = {"ok": False, "conflicts": [{"table": "*", "pk": {}, "reason": f"merge failed: {type(e).__name__}"}],
                          "postcondition": "not run", "applied": {}}, "conflict"
    with db.tx() as conn:
        conn.execute("update countersign.tasks set status=%s, merge=%s, approved_mode=%s where id=%s",
                     (status, Jsonb(record), body.mode, run_id))
        conn.execute("insert into countersign.audit(session_id, task_id, event, payload) values (%s,%s,'merge',%s)",
                     (sid, run_id, Jsonb({**record, "mode": body.mode})))
        sandbox.drop_task(conn, sid, run_id)
    return record


def _replay_under_rule(sid: str, row: dict, intent: Intent, first: service.MergeResult) -> dict:
    """Production moved while approval waited. Replay the agent's statements on current production; if the new change
    passes every check against the intent the human approved (including its row bound), merge it without asking again.
    Otherwise stop and show the new change for review."""
    trace_id = uuid.uuid4()
    with db.tx() as conn:
        new_id = conn.execute("""insert into countersign.tasks(session_id, task, agent, status, fault, trace_id, source_run)
                                 values (%s,%s,'replay','running',%s,%s,%s) returning id""",
                              (sid, row["task"], row["fault"], trace_id, row["id"])).fetchone()["id"]
    _execute(new_id, sid, RunIn(task=row["task"], agent="reference"), trace_id, None,
             {"intent": row["intent"], "writes": row["writes"], "source": row["id"]})
    with db.tx() as conn:
        new = conn.execute("select * from countersign.tasks where id=%s", (new_id,)).fetchone()
    out = {"run": new_id, "first_conflicts": [c.model_dump() for c in first.conflicts[:10]], "merged": False,
           "rows_before": len((row["changes"] or {}).get("changes", [])), "rows_after": len((new["changes"] or {}).get("changes", []))}
    if new["status"] != "checked" or not (new["verdict"] or {}).get("ok"):
        out["reason"] = "the replayed change does not fit the approved intent; review it"
        return out
    second = service.merge(sid, ChangeSet.model_validate(new["changes"]), intent)
    with db.tx() as conn:
        conn.execute("update countersign.tasks set status=%s, merge=%s, approved_mode='rule' where id=%s",
                     ("merged" if second.ok else "conflict", Jsonb(second.model_dump()), new_id))
        sandbox.drop_task(conn, sid, new_id)
    out.update(merged=second.ok, merge=second.model_dump())
    if not second.ok:
        out["reason"] = "production changed again during the replay; review it"
    return out


@app.post("/api/runs/{run_id}/rebase")
def rebase(run_id: int, request: Request, response: Response, bg: BackgroundTasks) -> dict:
    """After a conflict: replay the agent's own statements on current production and check the same intent again."""
    sid = _sid(request, response)
    with db.tx() as conn:
        row = _own(conn, run_id, sid)
        if row["status"] not in ("conflict", "checked") or not row["intent"] or not row["writes"]:
            raise HTTPException(409, "only runs with an intent and recorded writes can be rebased")
        trace_id = uuid.uuid4()
        new_id = conn.execute("""insert into countersign.tasks(session_id, task, agent, status, fault, trace_id, source_run)
                                 values (%s,%s,'replay','running',%s,%s,%s) returning id""",
                              (sid, row["task"], row["fault"], trace_id, run_id)).fetchone()["id"]
    body = RunIn(task=row["task"], agent="reference")
    bg.add_task(_execute, new_id, sid, body, trace_id, None, {"intent": row["intent"], "writes": row["writes"], "source": run_id})
    return {"run": new_id}


@app.post("/api/runs/{run_id}/reject")
def reject(run_id: int, request: Request, response: Response) -> dict:
    sid = _sid(request, response)
    with db.tx() as conn:
        _own(conn, run_id, sid)
        conn.execute("update countersign.tasks set status='rejected' where id=%s", (run_id,))
        sandbox.drop_task(conn, sid, run_id)
    return {"ok": True}


class EditIn(BaseModel):
    kind: Literal["edit-row", "new-order"] = "edit-row"


@app.post("/api/runs/{run_id}/edit-production")
def edit_production(run_id: int, body: EditIn, request: Request, response: Response) -> dict:
    """Demo control, labelled in the UI: production changes while the agent's change set waits for approval.
    edit-row: a colleague edits an order this change set also touches (a row conflict).
    new-order: a new order arrives for a customer this change set deletes (the merge would cascade into it)."""
    sid = _sid(request, response)
    prod = sandbox.prod_schema(sid)
    with db.tx() as conn:
        row = _own(conn, run_id, sid)
        changes = (row["changes"] or {}).get("changes", [])
        if body.kind == "edit-row":
            target = next((c for c in changes if c["op"] in ("update", "delete") and c["table"] == "orders"), None)
            if not target:
                raise HTTPException(409, "this change set touches no existing order")
            conn.execute(sql.SQL("update {} set total = total + 1 where id = %s").format(sql.Identifier(prod, "orders")), (target["pk"]["id"],))
            out = {"table": "orders", "pk": target["pk"], "change": "a colleague changed this order's total"}
        else:
            target = next((c for c in changes if c["op"] == "delete" and c["table"] == "customers"), None)
            if not target:
                raise HTTPException(409, "this change set deletes no customer")
            oid = conn.execute(sql.SQL("insert into {} values (gen_random_uuid(), %s, 'pending', 42.00, current_date) returning id").format(
                sql.Identifier(prod, "orders")), (target["pk"]["id"],)).fetchone()["id"]
            out = {"table": "orders", "pk": {"id": str(oid)}, "change": f"a new order arrived for customer {target['pk']['id']}"}
        conn.execute("insert into countersign.audit(session_id, task_id, event, payload) values (%s,%s,'edit-production',%s)",
                     (sid, run_id, Jsonb(out)))
    return {"edited": out}


@app.post("/api/reset")
def reset(request: Request, response: Response) -> dict:
    sid = _sid(request, response)
    with db.tx() as conn:
        sandbox.reset(conn, sid)
        conn.execute("update countersign.tasks set status='rejected' where session_id=%s and status in ('running','checked')", (sid,))
    return {"ok": True}


@app.get("/api/data/{table}")
def data(table: Literal["customers", "orders", "order_items", "invoices"], request: Request, response: Response) -> dict:
    sid = _sid(request, response)
    with db.tx() as conn:
        rows = conn.execute(sql.SQL("select * from {} order by 1 limit 200").format(sql.Identifier(sandbox.prod_schema(sid), table))).fetchall()
    from .model import jsonable
    return {"table": table, "rows": [jsonable(dict(r)) for r in rows]}
