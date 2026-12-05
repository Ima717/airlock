"""Countersign on your own Postgres: branch a schema, let an agent (or a person) change the branch, then check
the change against a declared intent and merge it all or nothing.

    python -m countersign.cli branch --dsn "$DATABASE_URL" --schema public --name fix1
    # ... the agent works in schema fix1 (set search_path to fix1) ...
    python -m countersign.cli check  --dsn "$DATABASE_URL" --base fix1_base --branch fix1 --intent intent.json
    python -m countersign.cli merge  --dsn "$DATABASE_URL" --prod public --base fix1_base --branch fix1 --intent intent.json
    python -m countersign.cli drop   --dsn "$DATABASE_URL" --name fix1

`check` and `merge` exit with status 1 when the change does not conform, so they fit a CI job or a script.
Requirements: every table has a primary key and no user triggers (Countersign refuses otherwise).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from . import checks, diff, merge, sandbox
from .intent import Intent
from .schema_info import inspect


def _conn(dsn: str) -> psycopg.Connection:
    return psycopg.connect(dsn, row_factory=dict_row, autocommit=True)  # each step opens its own transaction


def _policy(path: str | None) -> checks.Policy:
    if path:
        return checks.Policy.model_validate(json.loads(Path(path).read_text()))
    return checks.Policy(protected_tables={}, protected_columns={}, max_total_rows=10_000)


def _verdict(conn, base: str, branch: str, intent: Intent, policy: checks.Policy):
    info = inspect(conn, base)
    cs = diff.compute(conn, info, base, branch)
    return info, cs, checks.check(intent, cs, info, policy, base=diff.snapshot(conn, info, base))


def _print(v: checks.Verdict, as_json: bool) -> None:
    if as_json:
        print(v.model_dump_json(indent=1))
        return
    print(("PASS" if v.ok else "BLOCKED") + f": {v.total} row changes {json.dumps(v.summary)}")
    for c in v.checks:
        print(f"  [{'ok' if c.ok else 'FAIL'}] {c.title}" + ("" if c.ok and c.detail == "ok" else f": {c.detail}"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="countersign", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("branch", help="copy a schema into <name>_base (frozen) and <name> (writable), from one snapshot")
    b.add_argument("--dsn", required=True); b.add_argument("--schema", required=True); b.add_argument("--name", required=True)
    for name in ("check", "merge"):
        s = sub.add_parser(name)
        s.add_argument("--dsn", required=True); s.add_argument("--base", required=True); s.add_argument("--branch", required=True)
        s.add_argument("--intent", required=True, help="path to the intent JSON"); s.add_argument("--policy")
        s.add_argument("--json", action="store_true")
        if name == "merge":
            s.add_argument("--prod", required=True, help="the schema to merge into (the one you branched from)")
    d = sub.add_parser("drop", help="drop <name> and <name>_base")
    d.add_argument("--dsn", required=True); d.add_argument("--name", required=True)
    a = ap.parse_args(argv)

    with _conn(a.dsn) as conn:
        if a.cmd == "branch":
            trig = inspect(conn, a.schema).triggers
            if trig:
                print(f"refused: tables with user triggers are not supported yet: {', '.join(trig)}", file=sys.stderr)
                return 2
            with conn.transaction():
                conn.execute("set transaction isolation level repeatable read")
                sandbox.clone(conn, a.schema, f"{a.name}_base")
                sandbox.clone(conn, f"{a.name}_base", a.name)
            print(f"base: {a.name}_base\nbranch: {a.name}")
            return 0
        if a.cmd == "drop":
            with conn.transaction():
                for s in (a.name, f"{a.name}_base"):
                    conn.execute(psycopg.sql.SQL("drop schema if exists {} cascade").format(psycopg.sql.Identifier(s)))
            return 0
        intent = Intent.model_validate(json.loads(Path(a.intent).read_text()))
        policy = _policy(a.policy)
        with conn.transaction():
            info, cs, v = _verdict(conn, a.base, a.branch, intent, policy)
        _print(v, a.json)
        if a.cmd == "check" or not v.ok:
            return 0 if v.ok else 1
        result = None
        prod_info = inspect(conn, a.prod)
        if prod_info.triggers:
            print(f"refused: tables with user triggers are not supported yet: {', '.join(prod_info.triggers)}", file=sys.stderr)
            return 2
        try:
            with conn.transaction():
                result = merge.apply(conn, prod_info, a.prod, cs, intent)
                if not result.ok:
                    raise psycopg.Rollback()
        except psycopg.Error as e:
            print(f"merge refused by the database: {e}", file=sys.stderr)
            return 1
        print(result.model_dump_json(indent=1) if a.json else
              ("MERGED (post-check: exact)" if result.ok else "NOT MERGED: " + "; ".join(c.reason for c in result.conflicts[:5])))
        return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
