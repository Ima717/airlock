"""The command line on a plain Postgres schema: branch, change, check, merge."""
import json

from countersign import cli, sandbox
from countersign.core import db
from countersign.core.config import settings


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
    from countersign import diff
    from countersign.schema_info import inspect
    prod = sandbox.prod_schema(sid)
    with db.tx() as conn:
        conn.execute("create or replace function public.countersign_test_touch() returns trigger language plpgsql as $$ begin return new; end $$")
        conn.execute(f"create trigger touch before update on {prod}.orders for each row execute function public.countersign_test_touch()")
        info = inspect(conn, prod)
        with pytest.raises(ValueError, match="triggers"):
            diff.compute(conn, info, prod, prod)
        conn.execute(f"drop trigger touch on {prod}.orders")


def test_branch_handles_identity_generated_columns_and_foreign_schemas(tmp_path):
    from countersign import cli
    with db.tx() as conn:
        conn.execute("drop schema if exists cli_ext cascade; drop schema if exists cli_app cascade; "
                     "drop schema if exists cli_fix cascade; drop schema if exists cli_fix_base cascade")
        conn.execute("create schema cli_ext; create table cli_ext.users (id int primary key)")
        conn.execute("insert into cli_ext.users values (1), (2)")
        conn.execute("""create schema cli_app;
            create table cli_app.notes (id int generated always as identity primary key,
                                        user_id int not null references cli_ext.users(id),
                                        body text not null, body_len int generated always as (length(body)) stored)""")
        conn.execute("insert into cli_app.notes (user_id, body) values (1, 'Hello '), (2, 'ok')")
    dsn = settings.database_url
    assert cli.main(["branch", "--dsn", dsn, "--schema", "cli_app", "--name", "cli_fix"]) == 0
    with db.tx() as conn:
        conn.execute("insert into cli_fix.notes (user_id, body) values (2, 'new')")  # identity continues after copied rows
        conn.execute("update cli_fix.notes set body = trim(body) where id = 1")
    intent = {"summary": "trim note 1 and add one", "tables": [{"table": "notes", "operations": ["update", "insert"],
              "columns": ["body", "body_len"], "set": [{"col": "body", "transform": ["trim"]}, {"col": "body_len", "any": True}],
              "max_rows": 2, "where": [], "exact": False}]}
    path = tmp_path / "i.json"
    path.write_text(json.dumps(intent))
    assert cli.main(["merge", "--dsn", dsn, "--prod", "cli_app", "--base", "cli_fix_base", "--branch", "cli_fix", "--intent", str(path)]) == 0
    with db.tx() as conn:
        rows = conn.execute("select id, body, body_len from cli_app.notes order by id").fetchall()
        conn.execute("drop schema cli_fix cascade; drop schema cli_fix_base cascade; drop schema cli_app cascade; drop schema cli_ext cascade")
    assert [(r["id"], r["body"], r["body_len"]) for r in rows] == [(1, "Hello", 5), (2, "ok", 2), (3, "new", 3)]
