"""The MCP tools on a plain Postgres schema: the agent can branch, read, declare, write and check, never merge."""
import json

import pytest

from countersign import cli, sandbox
from countersign.core import db
from countersign.core.config import settings
from countersign.mcp_server import TaskError, Workbench


def test_agent_loop_then_person_merges(sid, tmp_path, monkeypatch):
    prod = sandbox.prod_schema(sid)
    wb = Workbench(settings.database_url, prod, tmp_path)
    task = f"t{sid}"
    out = wb.start_task(task)
    assert "orders" in out["tables"]
    assert wb.query(task, "select count(*) as n from orders where status = 'paid'")["rows"][0]["n"] > 0
    with pytest.raises(TaskError, match="declare_intent"):
        wb.execute(task, "update orders set status = 'shipped' where status = 'paid'")
    with pytest.raises(TaskError, match="refused"):
        wb.query(task, "select * from pg_namespace")
    wb.declare_intent(task, {"summary": "ship paid H1 orders", "tables": [{
        "table": "orders", "operations": ["update"], "columns": ["status"], "set": [{"col": "status", "to": "shipped"}],
        "max_rows": 200, "where": [{"col": "status", "op": "eq", "value": "paid"}, {"col": "placed_at", "op": "lt", "value": "2026-06-01"}]}]})
    wb.execute(task, "update orders set status = 'shipped' where status = 'paid' and placed_at < date '2026-05-01'")  # omission
    bad = wb.check(task)
    assert not bad["ok"] and any(f["check"] == "scope.complete" for f in bad["failed"]) and "for_the_person" not in bad
    wb.execute(task, "update orders set status = 'shipped' where status = 'paid' and placed_at < date '2026-06-01'")
    good = wb.check(task)
    assert good["ok"] and "countersign.cli merge" in good["for_the_person"]
    intent_path = good["for_the_person"].split("--intent ")[1].strip()
    assert json.loads(open(intent_path).read())["tables"][0]["table"] == "orders"
    assert cli.main(["merge", "--dsn", settings.database_url, "--prod", prod, "--base", f"{task}_base", "--branch", task,
                     "--intent", intent_path]) == 0
    with db.tx() as conn:
        assert conn.execute(f"select count(*) n from {prod}.orders where status = 'paid' and placed_at < date '2026-06-01'").fetchone()["n"] == 0
    cli.main(["drop", "--dsn", settings.database_url, "--name", task])


def test_server_exposes_no_merge_tool(monkeypatch):
    monkeypatch.setenv("COUNTERSIGN_DSN", settings.database_url)
    from countersign.mcp_server import build_server
    server = build_server()
    import asyncio
    tools = asyncio.run(server.list_tools())
    names = {t.name for t in tools}
    assert names == {"start_task", "query", "declare_intent", "execute", "check"}
