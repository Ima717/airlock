"""Introspection of a schema: tables, columns, primary keys, foreign keys, FK-safe order."""
from __future__ import annotations

from dataclasses import dataclass, field
from graphlib import TopologicalSorter

from psycopg import Connection


@dataclass(frozen=True)
class ForeignKey:
    child: str
    child_cols: tuple[str, ...]
    parent: str
    parent_cols: tuple[str, ...]
    on_delete: str  # 'cascade' | 'restrict' | 'no action' | 'set null' | 'set default'
    parent_schema: str | None = None  # set when the parent table lives in another schema (e.g. auth.users)


@dataclass
class Table:
    name: str
    columns: list[str]
    pk: tuple[str, ...]
    generated: tuple[str, ...] = ()        # stored generated columns: computed, never written
    identity_always: tuple[str, ...] = ()  # GENERATED ALWAYS AS IDENTITY: writes need OVERRIDING SYSTEM VALUE
    identity: tuple[str, ...] = ()         # every identity column (its sequence must follow copied data)

    def writable(self, cols) -> list[str]:
        return [c for c in cols if c not in self.generated]


@dataclass
class SchemaInfo:
    schema: str
    tables: dict[str, Table] = field(default_factory=dict)
    fks: list[ForeignKey] = field(default_factory=list)
    triggers: list[str] = field(default_factory=list)  # "table.trigger" for user triggers

    def parents_first(self) -> list[str]:
        """Tables ordered so every parent precedes its children (for inserts)."""
        ts = TopologicalSorter({t: set() for t in self.tables})
        for fk in self.fks:
            if fk.parent != fk.child and fk.parent in self.tables and fk.child in self.tables:
                ts.add(fk.child, fk.parent)
        return list(ts.static_order())

    def children_first(self) -> list[str]:
        return list(reversed(self.parents_first()))


_ON_DELETE = {"c": "cascade", "r": "restrict", "a": "no action", "n": "set null", "d": "set default"}


def inspect(conn: Connection, schema: str) -> SchemaInfo:
    info = SchemaInfo(schema)
    info.triggers = [f"{r['t']}.{r['g']}" for r in conn.execute(
        """select c.relname as t, g.tgname as g from pg_trigger g join pg_class c on c.oid = g.tgrelid
           join pg_namespace s on s.oid = c.relnamespace where s.nspname = %s and not g.tgisinternal""", (schema,)).fetchall()]
    rows = conn.execute(
        """select c.relname as t, a.attname as col, a.attnum as n, a.attidentity as ident, a.attgenerated as gen
           from pg_class c join pg_namespace s on s.oid = c.relnamespace
           join pg_attribute a on a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped
           where s.nspname = %s and c.relkind = 'r' order by c.relname, a.attnum""", (schema,)).fetchall()
    for r in rows:
        tb = info.tables.setdefault(r["t"], Table(r["t"], [], ()))
        tb.columns.append(r["col"])
        if r["gen"] == "s":
            tb.generated += (r["col"],)
        if r["ident"] in ("a", "d"):
            tb.identity += (r["col"],)
        if r["ident"] == "a":
            tb.identity_always += (r["col"],)
    pks = conn.execute(
        """select c.relname as t, array_agg(a.attname order by k.ord) as cols
           from pg_constraint con join pg_class c on c.oid = con.conrelid
           join pg_namespace s on s.oid = c.relnamespace
           cross join lateral unnest(con.conkey) with ordinality as k(attnum, ord)
           join pg_attribute a on a.attrelid = c.oid and a.attnum = k.attnum
           where s.nspname = %s and con.contype = 'p' group by c.relname""", (schema,)).fetchall()
    for r in pks:
        info.tables[r["t"]].pk = tuple(r["cols"])
    fks = conn.execute(
        """select ch.relname as child, pa.relname as parent, con.confdeltype as del, pns.nspname as pschema,
                  (select array_agg(a.attname order by k.ord) from unnest(con.conkey) with ordinality k(n, ord)
                     join pg_attribute a on a.attrelid = con.conrelid and a.attnum = k.n) as ccols,
                  (select array_agg(a.attname order by k.ord) from unnest(con.confkey) with ordinality k(n, ord)
                     join pg_attribute a on a.attrelid = con.confrelid and a.attnum = k.n) as pcols
           from pg_constraint con join pg_class ch on ch.oid = con.conrelid join pg_class pa on pa.oid = con.confrelid
           join pg_namespace s on s.oid = ch.relnamespace join pg_namespace pns on pns.oid = pa.relnamespace
           where s.nspname = %s and con.contype = 'f'""", (schema,)).fetchall()
    for r in fks:
        info.fks.append(ForeignKey(r["child"], tuple(r["ccols"]), r["parent"], tuple(r["pcols"]), _ON_DELETE[r["del"]],
                                   None if r["pschema"] == schema else r["pschema"]))
    return info
