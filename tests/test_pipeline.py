"""The deterministic pipeline: branch, diff, intent checks, merge, and the SQL guard."""
import pytest

from countersign import agent_sql, checks, diff, sandbox
from countersign.core import db
from countersign.intent import Assign, Cond, Intent, TableIntent
from countersign.merge import apply
from countersign.schema_info import inspect


def _branch(sid, n=1):
    with db.tx() as conn:
        base, br = sandbox.branch(conn, sid, n)
        agent_sql.grant_branch(conn, sid, br)
    return base, br


def _diff(sid, base, br):
    with db.tx() as conn:
        info = inspect(conn, sandbox.prod_schema(sid))
        return info, diff.compute(conn, info, base, br)


def _base(sid, base):
    with db.tx() as conn:
        info = inspect(conn, sandbox.prod_schema(sid))
        return diff.snapshot(conn, info, base)


def _run(sid, br, text):
    with db.tx() as conn:
        return agent_sql.run(conn, sid, br, text)


def test_seed_is_deterministic_and_has_duplicates(sid):
    with db.tx() as conn:
        n = conn.execute(f"select count(*) c from s_{sid}.customers").fetchone()["c"]
        dups = conn.execute(f"select count(*) c from (select lower(trim(email)) e from s_{sid}.customers group by 1 having count(*) > 1) d").fetchone()["c"]
    assert n == 77 and dups == 9


def test_diff_sees_cascades_the_agent_never_wrote(sid):
    base, br = _branch(sid)
    with db.tx() as conn:
        cid = conn.execute(f"select c.id from s_{sid}.customers c join s_{sid}.orders o on o.customer_id = c.id "
                           f"where not exists (select 1 from s_{sid}.invoices v join s_{sid}.orders o2 on o2.id = v.order_id "
                           f"where o2.customer_id = c.id) limit 1").fetchone()["id"]
    _run(sid, br, f"delete from customers where id = '{cid}'")
    info, cs = _diff(sid, base, br)
    s = cs.summary()
    assert s["customers"]["delete"] == 1
    assert s["orders"]["delete"] >= 1  # written by the cascade, not by the agent


def test_intent_conformance_catches_widened_predicate(sid):
    base, br = _branch(sid)
    _run(sid, br, "update orders set status = 'shipped' where status in ('paid', 'pending')")  # intended: paid only
    info, cs = _diff(sid, base, br)
    intent = Intent(summary="Mark paid orders as shipped", tables=[
        TableIntent(table="orders", operations=["update"], columns=["status"], max_rows=200, set=[Assign(col="status", to="shipped")],
                    where=[Cond(col="status", op="eq", value="paid")])])
    v = checks.check(intent, cs, info, base=_base(sid, base))
    pred = next(c for c in v.checks if c.id == "predicate")
    assert not v.ok and not pred.ok and pred.rows


def test_correct_change_passes(sid):
    base, br = _branch(sid)
    _run(sid, br, "update orders set status = 'shipped' where status = 'paid'")
    info, cs = _diff(sid, base, br)
    intent = Intent(summary="Mark paid orders as shipped", tables=[
        TableIntent(table="orders", operations=["update"], columns=["status"], max_rows=200, set=[Assign(col="status", to="shipped")],
                    where=[Cond(col="status", op="eq", value="paid")])])
    v = checks.check(intent, cs, info, base=_base(sid, base))
    assert v.ok, [c for c in v.checks if not c.ok]


def _ship_intent(**kw):
    return Intent(summary="Mark paid orders as shipped", tables=[
        TableIntent(table="orders", operations=["update"], columns=["status"], max_rows=200, set=[Assign(col="status", to="shipped")],
                    where=[Cond(col="status", op="eq", value="paid")], **kw)])


def test_exact_scope_catches_rows_left_undone(sid):
    base, br = _branch(sid)
    _run(sid, br, "update orders set status = 'shipped' where status = 'paid' and placed_at < date '2026-03-01'")
    info, cs = _diff(sid, base, br)
    v = checks.check(_ship_intent(), cs, info, base=_base(sid, base))
    c = next(c for c in v.checks if c.id == "scope.complete")
    assert not v.ok and not c.ok and c.rows and c.rows[0]["op"] == "missing"
    # Without exact scope the same change passes: the bound is only an upper bound.
    assert checks.check(_ship_intent(exact=False), cs, info, base=_base(sid, base)).ok


def test_exact_scope_fails_closed_without_base_rows(sid):
    base, br = _branch(sid)
    _run(sid, br, "update orders set status = 'shipped' where status = 'paid'")
    info, cs = _diff(sid, base, br)
    assert not checks.check(_ship_intent(), cs, info).ok


def test_values_catch_a_wrong_new_value(sid):
    base, br = _branch(sid)
    _run(sid, br, "update orders set status = 'delivered' where status = 'paid'")
    info, cs = _diff(sid, base, br)
    v = checks.check(_ship_intent(), cs, info, base=_base(sid, base))
    c = next(c for c in v.checks if c.id == "values")
    assert not c.ok and "delivered" in c.detail


def test_not_referenced_by_condition(sid):
    base, br = _branch(sid)
    _run(sid, br, "update orders set status = 'cancelled' where status = 'pending'")  # includes invoiced orders
    info, cs = _diff(sid, base, br)
    intent = Intent(summary="Cancel uninvoiced pending orders", tables=[
        TableIntent(table="orders", operations=["update"], columns=["status"], max_rows=200, set=[Assign(col="status", to="cancelled")],
                    where=[Cond(col="status", op="eq", value="pending"), Cond(col="id", op="not_referenced_by", value="invoices.order_id")])])
    v = checks.check(intent, cs, info, base=_base(sid, base))
    assert not next(c for c in v.checks if c.id == "predicate").ok


def test_undeclared_cascade_is_reported_as_indirect(sid):
    base, br = _branch(sid)
    with db.tx() as conn:
        cid = conn.execute(f"select o.customer_id from s_{sid}.orders o join s_{sid}.order_items i on i.order_id = o.id "
                           f"where not exists (select 1 from s_{sid}.invoices v where v.order_id = o.id) limit 1").fetchone()["customer_id"]
        has_inv = conn.execute(f"select 1 from s_{sid}.invoices v join s_{sid}.orders o on o.id = v.order_id where o.customer_id = %s", (cid,)).fetchone()
    if has_inv:
        pytest.skip("seed picked a customer with invoices")
    _run(sid, br, f"delete from customers where id = '{cid}'")
    info, cs = _diff(sid, base, br)
    intent = Intent(summary="Remove one customer", tables=[TableIntent(table="customers", operations=["delete"], max_rows=1,
                                                                     where=[Cond(col="id", op="eq", value=str(cid))])])
    v = checks.check(intent, cs, info, base=_base(sid, base))
    t = next(c for c in v.checks if c.id == "scope.tables")
    assert not t.ok and "indirect" in t.detail


def test_merge_applies_exactly_the_change_set(sid):
    base, br = _branch(sid)
    _run(sid, br, "update orders set status = 'shipped' where status = 'paid'")
    info, cs = _diff(sid, base, br)
    with db.tx() as conn:
        res = apply(conn, info, sandbox.prod_schema(sid), cs)
    assert res.ok and res.applied["orders"]["update"] == len(cs.changes)
    with db.tx() as conn:
        assert conn.execute(f"select count(*) c from s_{sid}.orders where status = 'paid'").fetchone()["c"] == 0


def test_merge_stops_on_concurrent_production_edit(sid):
    base, br = _branch(sid)
    _run(sid, br, "update orders set status = 'shipped' where status = 'paid'")
    info, cs = _diff(sid, base, br)
    victim = cs.changes[0].pk["id"]
    with db.tx() as conn:
        conn.execute(f"update s_{sid}.orders set status = 'cancelled' where id = %s", (victim,))
    with db.tx() as conn:
        res = apply(conn, info, sandbox.prod_schema(sid), cs)
    assert not res.ok and any(c.pk["id"] == victim for c in res.conflicts)
    with db.tx() as conn:  # conflicts are found before any write: every other row is untouched
        others = [c.pk["id"] for c in cs.changes[1:]]
        still_paid = conn.execute(f"select count(*) c from s_{sid}.orders where status = 'paid' and id::text = any(%s)", (others,)).fetchone()["c"]
    assert still_paid == len(others)


def test_merge_refuses_to_cascade_into_rows_added_since_branching(sid):
    base, br = _branch(sid)
    with db.tx() as conn:
        cid = conn.execute(f"select c.id from s_{sid}.customers c where not exists (select 1 from s_{sid}.orders o where o.customer_id = c.id) limit 1").fetchone()["id"]
    _run(sid, br, f"delete from customers where id = '{cid}'")
    info, cs = _diff(sid, base, br)
    with db.tx() as conn:  # production gains an order for that customer after the branch
        conn.execute(f"insert into s_{sid}.orders values (gen_random_uuid(), %s, 'pending', 10, current_date)", (cid,))
    with db.tx() as conn:
        res = apply(conn, info, sandbox.prod_schema(sid), cs)
    assert not res.ok and any(c.table == "orders" and "cascade" in c.reason for c in res.conflicts)


@pytest.mark.parametrize("bad", [
    "select 1; delete from customers",
    "set role postgres",
    "reset role",
    "select set_config('role', 'postgres', true)",
    "select * from public.anything",
    "delete from s_abcdefghij.customers",
    "drop table customers",
    "create table x (a int)",
    "select pg_sleep(10)",
    "copy customers to stdout",
    "grant all on customers to public",
])
def test_guard_rejects_escapes(bad):
    with pytest.raises(agent_sql.Rejected):
        agent_sql.guard(bad)


def test_agent_role_cannot_see_production_even_past_the_guard(sid):
    base, br = _branch(sid)
    with db.tx() as conn:
        with pytest.raises(Exception):
            with conn.transaction():
                conn.execute(f"set local role {agent_sql.role_name(sid)}")
                conn.execute(f"select count(*) from s_{sid}.customers")


def test_postcondition_rolls_back_when_production_triggers_add_changes(sid):
    from countersign import service
    base, br = _branch(sid)
    _run(sid, br, "update orders set status = 'shipped' where status = 'paid'")
    info, cs = _diff(sid, base, br)
    with db.tx() as conn:  # a production-only trigger the branch never had
        conn.execute(f"""create function s_{sid}.touch() returns trigger language plpgsql as $$
                         begin update s_{sid}.customers set segment = 'touched' where id = new.customer_id; return new; end $$""")
        conn.execute(f"create trigger t after update on s_{sid}.orders for each row execute function s_{sid}.touch()")
    res = service.merge(sid, cs)
    assert not res.ok and res.postcondition == "failed"
    with db.tx() as conn:  # rolled back: no order shipped, no customer touched
        assert conn.execute(f"select count(*) c from s_{sid}.customers where segment = 'touched'").fetchone()["c"] == 0
        assert conn.execute(f"select count(*) c from s_{sid}.orders where status = 'paid'").fetchone()["c"] == len(cs.changes)


@pytest.mark.parametrize("text", [
    "with d as (delete from orders returning *) select count(*) from d",
    "with u as (update orders set status = 'x' returning id) select * from u",
    "select * into temp orders from orders",
    "select * into orders_copy from orders",
    "select setval('x', 1)",
])
def test_guard_refuses_hidden_writes_and_table_creation(text):
    with pytest.raises(agent_sql.Rejected):
        agent_sql.guard(text)


def test_pool_connections_come_back_clean(sid):
    with db.pool().connection() as conn:
        conn.execute("create temp table leftover(x int)")
        conn.commit()
        pid = conn.info.backend_pid
    with db.pool().connection() as conn:
        if conn.info.backend_pid == pid:
            assert conn.execute("select to_regclass('pg_temp.leftover') as t").fetchone()["t"] is None


def test_merge_rechecks_the_approved_rule_against_current_production(sid):
    from countersign import service
    base, br = _branch(sid)
    _run(sid, br, "update orders set status = 'shipped' where status = 'paid'")
    info, cs = _diff(sid, base, br)
    intent = _ship_intent()
    assert checks.check(intent, cs, info, base=_base(sid, base)).ok
    with db.tx() as conn:  # a new paid order lands in production while approval waits
        conn.execute(f"update s_{sid}.orders set status = 'paid' where id = (select id from s_{sid}.orders where status = 'pending' "
                     f"and not exists (select 1 from s_{sid}.invoices v where v.order_id = orders.id) limit 1)")
    res = service.merge(sid, cs, intent)
    assert not res.ok and any("approved rule" in c.reason for c in res.conflicts)


def test_merge_turns_database_errors_into_conflicts(sid):
    from countersign import service
    from countersign.model import ChangeSet, RowChange
    bogus = ChangeSet(changes=[RowChange(table="orders", op="insert", pk={"id": "00000000-0000-0000-0000-000000000001"},
                                         new={"id": "00000000-0000-0000-0000-000000000001", "customer_id": "00000000-0000-0000-0000-000000000002",
                                              "status": "paid", "total": "1.00", "placed_at": "2026-01-01T00:00:00"})])
    res = service.merge(sid, bogus)
    assert not res.ok and res.conflicts and "refused" in res.conflicts[0].reason


def test_transform_rule_checks_normalised_values(sid):
    from countersign.intent import Assign
    base, br = _branch(sid)
    _run(sid, br, "update customers set email = lower(trim(email)) where email <> lower(trim(email)) and name = 'Noah Weber'")
    info, cs = _diff(sid, base, br)
    ok = Intent(summary="normalise", tables=[TableIntent(table="customers", operations=["update"], columns=["email"], max_rows=5,
                set=[Assign(col="email", transform=["trim", "lower"])], where=[Cond(col="name", op="eq", value="Noah Weber")])])
    assert checks.check(ok, cs, info, base=_base(sid, base)).ok
    wrong = ok.model_copy(deep=True)
    wrong.tables[0].set = [Assign(col="email", transform=["trim", "upper"])]
    assert not next(c for c in checks.check(wrong, cs, info, base=_base(sid, base)).checks if c.id == "values").ok


@pytest.mark.parametrize("text", ["update pg_settings set setting = '0' where name = 'statement_timeout'",
                                  "select nspname from pg_namespace", "select * from information_schema.tables",
                                  "select * from customers_backup"])
def test_guard_refuses_catalogs_and_unknown_tables(text):
    with pytest.raises(agent_sql.Rejected):
        agent_sql.guard(text, {"customers", "orders", "order_items", "invoices"})


def test_guard_allows_ctes_over_branch_tables():
    assert agent_sql.guard("with p as (select * from orders where status = 'paid') select count(*) from p",
                           {"customers", "orders"}) == "select"


def test_reads_are_bounded_in_the_database(sid):
    base, br = _branch(sid)
    out = _run(sid, br, "select a.id from order_items a cross join order_items b")
    assert len(out["rows"]) == agent_sql.MAX_ROWS and out["truncated"]


def test_merge_refuses_rows_that_no_longer_satisfy_a_cross_table_rule(sid):
    from countersign import service
    from countersign.tasks import TASKS
    base, br = _branch(sid)
    with db.tx() as conn:
        intent, steps = TASKS["cancel-stale"].reference(conn, sandbox.prod_schema(sid))
    for s in steps:
        _run(sid, br, s)
    info, cs = _diff(sid, base, br)
    assert checks.check(intent, cs, info, base=_base(sid, base)).ok
    target = cs.changes[0].pk["id"]
    with db.tx() as conn:  # an invoice arrives for one of the orders being cancelled
        conn.execute(f"insert into s_{sid}.invoices values (gen_random_uuid(), %s, 'INV-LATE-1', 1.00, current_date)", (target,))
    res = service.merge(sid, cs, intent)
    assert not res.ok and any("no longer satisfies" in c.reason for c in res.conflicts)


def test_values_cover_declared_columns_that_did_not_change(sid):
    base, br = _branch(sid)
    _run(sid, br, "update orders set placed_at = date '2026-01-01' where status = 'paid'")
    info, cs = _diff(sid, base, br)
    intent = Intent(summary="ship and re-date", tables=[TableIntent(
        table="orders", operations=["update"], columns=["status", "placed_at"], max_rows=200,
        set=[Assign(col="status", to="shipped"), Assign(col="placed_at", to="2026-01-01")],
        where=[Cond(col="status", op="eq", value="paid")])])
    v = checks.check(intent, cs, info, base=_base(sid, base))
    assert not next(c for c in v.checks if c.id == "values").ok


def test_intent_declares_each_table_once():
    from pydantic import ValidationError
    t = TableIntent(table="orders", operations=["delete"], max_rows=1)
    with pytest.raises(ValidationError):
        Intent(summary="x", tables=[t, t])
