"""The deterministic pipeline: branch, diff, intent checks, merge, and the SQL guard."""
import pytest

from airlock import agent_sql, checks, diff, sandbox
from airlock.core import db
from airlock.intent import Cond, Intent, TableIntent
from airlock.merge import apply
from airlock.schema_info import inspect


def _branch(sid, n=1):
    with db.tx() as conn:
        base, br = sandbox.branch(conn, sid, n)
        agent_sql.grant_branch(conn, sid, br)
    return base, br


def _diff(sid, base, br):
    with db.tx() as conn:
        info = inspect(conn, sandbox.prod_schema(sid))
        return info, diff.compute(conn, info, base, br)


def _run(sid, br, text):
    with db.tx() as conn:
        return agent_sql.run(conn, sid, br, text)


def test_seed_is_deterministic_and_has_duplicates(sid):
    with db.tx() as conn:
        n = conn.execute(f"select count(*) c from s_{sid}.customers").fetchone()["c"]
        dups = conn.execute(f"select count(*) c from (select lower(trim(email)) e from s_{sid}.customers group by 1 having count(*) > 1) d").fetchone()["c"]
    assert n == 69 and dups == 9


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
        TableIntent(table="orders", operations=["update"], columns=["status"], max_rows=200,
                    where=[Cond(col="status", op="eq", value="paid")])])
    v = checks.check(intent, cs, info)
    pred = next(c for c in v.checks if c.id == "predicate")
    assert not v.ok and not pred.ok and pred.rows


def test_correct_change_passes(sid):
    base, br = _branch(sid)
    _run(sid, br, "update orders set status = 'shipped' where status = 'paid'")
    info, cs = _diff(sid, base, br)
    intent = Intent(summary="Mark paid orders as shipped", tables=[
        TableIntent(table="orders", operations=["update"], columns=["status"], max_rows=200,
                    where=[Cond(col="status", op="eq", value="paid")])])
    v = checks.check(intent, cs, info)
    assert v.ok, [c for c in v.checks if not c.ok]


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
    v = checks.check(intent, cs, info)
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
    from airlock import service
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
