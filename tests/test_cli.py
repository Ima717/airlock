"""The command line on a plain Postgres schema: branch, change, check, merge."""
import json

from airlock import cli, sandbox
from airlock.core import db
from airlock.core.config import settings


def test_branch_check_merge_on_any_schema(sid, tmp_path, capsys):
    prod = sandbox.prod_schema(sid)
    name = f"{prod}_cli"
    assert cli.main(["branch", "--dsn", settings.database_url, "--schema", prod, "--name", name]) == 0
    with db.tx() as conn:
        conn.execute(f"update {name}.orders set status = 'shipped' where status = 'paid' and placed_at < date '2026-06-01'")
    intent = {"summary": "ship paid H1 orders", "tables": [{"table": "orders", "operations": ["update"], "columns": ["status"],
              "set": [{"col": "status", "to": "shipped"}], "max_rows": 200,
              "where": [{"col": "status", "op": "eq", "value": "paid"}, {"col": "placed_at", "op": "lt", "value": "2026-06-01"}]}]}
    path = tmp_path / "intent.json"
    path.write_text(json.dumps(intent))
    assert cli.main(["check", "--dsn", settings.database_url, "--base", f"{name}_base", "--branch", name, "--intent", str(path)]) == 0
    # A wider intent is fine, a narrower one blocks (rows left out of the declared scope count as changed outside it).
    intent["tables"][0]["where"][1]["value"] = "2026-05-01"
    path.write_text(json.dumps(intent))
    assert cli.main(["check", "--dsn", settings.database_url, "--base", f"{name}_base", "--branch", name, "--intent", str(path)]) == 1
    intent["tables"][0]["where"][1]["value"] = "2026-06-01"
    path.write_text(json.dumps(intent))
    assert cli.main(["merge", "--dsn", settings.database_url, "--prod", prod, "--base", f"{name}_base", "--branch", name,
                     "--intent", str(path)]) == 0
    assert "MERGED" in capsys.readouterr().out
    with db.tx() as conn:
        left = conn.execute(f"select count(*) n from {prod}.orders where status = 'paid' and placed_at < date '2026-06-01'").fetchone()["n"]
    assert left == 0
    assert cli.main(["drop", "--dsn", settings.database_url, "--name", name]) == 0


def test_tables_with_triggers_are_refused(sid):
    import pytest
    from airlock import diff
    from airlock.schema_info import inspect
    prod = sandbox.prod_schema(sid)
    with db.tx() as conn:
        conn.execute("create or replace function public.airlock_test_touch() returns trigger language plpgsql as $$ begin return new; end $$")
        conn.execute(f"create trigger touch before update on {prod}.orders for each row execute function public.airlock_test_touch()")
        info = inspect(conn, prod)
        with pytest.raises(ValueError, match="triggers"):
            diff.compute(conn, info, prod, prod)
        conn.execute(f"drop trigger touch on {prod}.orders")
