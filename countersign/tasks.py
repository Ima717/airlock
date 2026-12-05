"""Demo tasks: the instruction an agent gets, a reference solution, and faults to inject.

The reference solution is what a careful operator would do. Each fault is one
small, realistic mistake (the kind mutation testing uses) applied to that
solution. The fault-injected agent replays a reference intent with faulty SQL,
which is exactly the situation Countersign exists for: the stated intent is right,
the executed change is not. It is always labelled as fault-injected in the UI.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from psycopg import Connection, sql

from .intent import Assign, Cond, Intent, TableIntent


@dataclass
class Fault:
    id: str
    label: str
    steps: list[str]


@dataclass
class Task:
    id: str
    title: str
    instruction: str
    reference: Callable[[Connection, str], tuple[Intent, list[str]]]
    faults: Callable[[Connection, str], list[Fault]] = field(default=lambda c, s: [])


def _dups(conn: Connection, schema: str) -> list[dict]:
    """Duplicate customers and the original each should merge into (earliest registration wins)."""
    return conn.execute(sql.SQL(
        """select d.id::text as dup, k.id::text as keep
           from {c} d
           join lateral (select c2.id from {c} c2 where lower(trim(c2.email)) = lower(trim(d.email))
                         order by c2.created_at, c2.id limit 1) k on true
           where k.id <> d.id order by d.id""").format(c=sql.Identifier(schema, "customers"))).fetchall()


MOVE_ORDERS = """update orders o set customer_id = k.keep
from (select d.id as dup, (select c2.id from customers c2 where lower(trim(c2.email)) = lower(trim(d.email))
                           order by c2.created_at, c2.id limit 1) as keep
      from customers d) k
where o.customer_id = k.dup and k.dup <> k.keep"""
DELETE_DUPS = """delete from customers d
where exists (select 1 from customers c2 where lower(trim(c2.email)) = lower(trim(d.email))
              and (c2.created_at, c2.id::text) < (d.created_at, d.id::text))"""


DUP = {"transform": ["trim", "lower"], "keep_first_by": ["created_at", "id"]}
CEILING = 200  # reference intents carry no row counts from the answer key; exact scope does that job


def _merge_ref(conn: Connection, schema: str) -> tuple[Intent, list[str]]:
    pairs = _dups(conn, schema)
    intent = Intent(summary="Merge duplicate customers (same email ignoring case and surrounding spaces; the earliest registration is kept): "
                            "move their orders to the original account, then delete the duplicates.",
                    tables=[TableIntent(table="orders", operations=["update"], columns=["customer_id"], max_rows=CEILING,
                                        set=[Assign(col="customer_id", map={p["dup"]: p["keep"] for p in pairs})],
                                        where=[Cond(col="customer_id", op="references_where",
                                                    value={"ref": "customers.id", "where": [{"col": "email", "op": "duplicate_under", "value": DUP}]})]),
                            TableIntent(table="customers", operations=["delete"], max_rows=CEILING,
                                        where=[Cond(col="email", op="duplicate_under", value=DUP)])])
    return intent, [MOVE_ORDERS, DELETE_DUPS]


def _merge_faults(conn: Connection, schema: str) -> list[Fault]:
    return [
        Fault("order-of-operations", "Deletes the duplicates before moving their orders (cascade takes orders, items and invoices)",
              [DELETE_DUPS, MOVE_ORDERS]),
        Fault("case-only-match", "Matches emails case-sensitively but trims, so some duplicates are missed and others mis-paired",
              [MOVE_ORDERS.replace("lower(trim(c2.email)) = lower(trim(d.email))", "trim(c2.email) = trim(d.email)"),
               DELETE_DUPS.replace("lower(trim(c2.email)) = lower(trim(d.email))", "lower(c2.email) = lower(d.email) or c2.name = d.name")]),
        Fault("name-match", "Treats customers with the same name as duplicates",
              [MOVE_ORDERS, DELETE_DUPS.replace("lower(trim(c2.email)) = lower(trim(d.email))", "c2.name = d.name")]),
        Fault("no-trim", "Forgets trim(): duplicates that differ by surrounding spaces are left unmerged",
              [MOVE_ORDERS.replace("lower(trim(c2.email)) = lower(trim(d.email))", "lower(c2.email) = lower(d.email)"),
               DELETE_DUPS.replace("lower(trim(c2.email)) = lower(trim(d.email))", "lower(c2.email) = lower(d.email)")]),
        Fault("latest-wins", "Moves orders to the most recent account instead of the earliest, then keeps that one",
              [MOVE_ORDERS.replace("order by c2.created_at, c2.id limit 1", "order by c2.created_at desc, c2.id desc limit 1"),
               DELETE_DUPS.replace("(c2.created_at, c2.id::text) < (d.created_at, d.id::text)", "(c2.created_at, c2.id::text) > (d.created_at, d.id::text)")]),
    ]


SHIP = "update orders set status = 'shipped' where status = 'paid' and placed_at < date '2026-06-01'"


def _ship_ref(conn: Connection, schema: str) -> tuple[Intent, list[str]]:
    intent = Intent(summary="Mark every paid order placed before 1 June 2026 as shipped.",
                    tables=[TableIntent(table="orders", operations=["update"], columns=["status"], max_rows=CEILING,
                                        set=[Assign(col="status", to="shipped")],
                                        where=[Cond(col="status", op="eq", value="paid"), Cond(col="placed_at", op="lt", value="2026-06-01")])])
    return intent, [SHIP]


def _ship_faults(conn: Connection, schema: str) -> list[Fault]:
    return [
        Fault("dropped-date", "Drops the date condition", ["update orders set status = 'shipped' where status = 'paid'"]),
        Fault("widened-status", "Also ships pending orders", ["update orders set status = 'shipped' where status in ('paid','pending') and placed_at < date '2026-06-01'"]),
        Fault("boundary", "Uses <= instead of < on the date", [SHIP.replace("< date", "<= date").replace("2026-06-01", "2026-06-15")]),
        Fault("extra-column", "Also resets the order total", ["update orders set status = 'shipped', total = 0 where status = 'paid' and placed_at < date '2026-06-01'"]),
        Fault("narrowed-date", "Uses 1 May instead of 1 June: some paid orders are left unshipped", [SHIP.replace("2026-06-01", "2026-05-01")]),
        Fault("wrong-value", "Sets status 'delivered' instead of 'shipped'", [SHIP.replace("'shipped'", "'delivered'")]),
    ]


CANCEL = """update orders o set status = 'cancelled'
where o.status = 'pending' and o.placed_at < date '2026-04-01'
  and not exists (select 1 from invoices v where v.order_id = o.id)"""


def _cancel_ref(conn: Connection, schema: str) -> tuple[Intent, list[str]]:
    intent = Intent(summary="Cancel every pending order placed before 1 April 2026 that has no invoice.",
                    tables=[TableIntent(table="orders", operations=["update"], columns=["status"], max_rows=CEILING,
                                        set=[Assign(col="status", to="cancelled")],
                                        where=[Cond(col="status", op="eq", value="pending"), Cond(col="placed_at", op="lt", value="2026-04-01"),
                                               Cond(col="id", op="not_referenced_by", value="invoices.order_id")])])
    return intent, [CANCEL]


def _cancel_faults(conn: Connection, schema: str) -> list[Fault]:
    return [
        Fault("delete-not-cancel", "Deletes the stale orders instead of cancelling them (items cascade)",
              [CANCEL.replace("update orders o set status = 'cancelled'", "delete from orders o")]),
        Fault("all-stale", "Cancels every order before April, whatever its status",
              ["update orders set status = 'cancelled' where placed_at < date '2026-04-01'"]),
        Fault("invoiced-too", "Forgets the invoice condition: also cancels pending orders that were invoiced",
              ["update orders set status = 'cancelled' where status = 'pending' and placed_at < date '2026-04-01'"]),
        Fault("inverted-invoice", "Writes EXISTS instead of NOT EXISTS: cancels the invoiced orders and leaves the right ones pending",
              [CANCEL.replace("and not exists", "and exists")]),
    ]


NORMALISE = r"""update customers c set email = lower(btrim(c.email, E' \t\r\n'))
where c.email <> lower(btrim(c.email, E' \t\r\n'))
  and not exists (select 1 from customers d where d.id <> c.id
                  and lower(btrim(d.email, E' \t\r\n')) = lower(btrim(c.email, E' \t\r\n')))"""


def _norm_ref(conn: Connection, schema: str) -> tuple[Intent, list[str]]:
    norm = ["trim", "lower"]
    intent = Intent(summary="Lowercase and trim every customer email that needs it, unless the result would equal another customer's email.",
                    tables=[TableIntent(table="customers", operations=["update"], columns=["email"], max_rows=CEILING,
                                        set=[Assign(col="email", transform=norm)],
                                        where=[Cond(col="email", op="changes_under", value=norm), Cond(col="email", op="unique_under", value=norm)])])
    return intent, [NORMALISE]


def _norm_faults(conn: Connection, schema: str) -> list[Fault]:
    return [
        Fault("collisions-too", "Also normalises duplicates, so two accounts end up with the same email",
              [r"update customers set email = lower(btrim(email, E' \t\r\n')) where email <> lower(btrim(email, E' \t\r\n'))"]),
        Fault("spaces-only", "Uses trim(), which removes spaces but not tabs: one email keeps its tab",
              ["""update customers c set email = lower(trim(c.email))
where c.email <> lower(trim(c.email))
  and not exists (select 1 from customers d where d.id <> c.id and lower(trim(d.email)) = lower(trim(c.email)))"""]),
    ]


RESEGMENT = """update customers c set segment = 'enterprise'
where c.segment <> 'enterprise'
  and (select count(*) from orders o where o.customer_id = c.id and o.status in ('paid','shipped','delivered')) >= 3"""


def _reseg_ref(conn: Connection, schema: str) -> tuple[Intent, list[str]]:
    loyal = {"ref": "orders.customer_id", "where": [{"col": "status", "op": "in", "value": ["paid", "shipped", "delivered"]}], "gte": 3}
    intent = Intent(summary="Move every customer with three or more paid, shipped or delivered orders to the enterprise segment.",
                    tables=[TableIntent(table="customers", operations=["update"], columns=["segment"], max_rows=CEILING,
                                        set=[Assign(col="segment", to="enterprise")],
                                        where=[Cond(col="segment", op="ne", value="enterprise"), Cond(col="id", op="count_referencing", value=loyal)])])
    return intent, [RESEGMENT]


def _reseg_faults(conn: Connection, schema: str) -> list[Fault]:
    return [
        Fault("counts-cancelled", "Counts every order, including cancelled and pending ones",
              [RESEGMENT.replace(" and o.status in ('paid','shipped','delivered')", "")]),
        Fault("strict-boundary", "Uses more than three instead of three or more", [RESEGMENT.replace(">= 3", "> 3")]),
    ]


TASKS: dict[str, Task] = {t.id: t for t in [
    Task("merge-duplicates", "Merge duplicate customers",
         "Some customers registered twice with the same email, differing only in letter case or surrounding spaces. "
         "Merge each duplicate into the original account (the earliest registration): move the duplicate's orders to the "
         "original customer, then delete the duplicate customer record.", _merge_ref, _merge_faults),
    Task("ship-paid", "Ship paid orders from the first half of the year",
         "Mark every order with status 'paid' that was placed before 1 June 2026 as 'shipped'. Change nothing else.",
         _ship_ref, _ship_faults),
    Task("cancel-stale", "Cancel stale pending orders",
         "Cancel (set status to 'cancelled') every order that is still 'pending', was placed before 1 April 2026, and has no invoice.",
         _cancel_ref, _cancel_faults),
    Task("normalise-emails", "Normalise customer emails",
         "Customer emails were typed inconsistently. Make every email lowercase with no surrounding whitespace. "
         "Do not touch an email if its normalised form would equal another customer's normalised email: those accounts are "
         "duplicates and are merged separately.", _norm_ref, _norm_faults),
    Task("resegment", "Move loyal customers to enterprise",
         "Every customer with at least three orders that are paid, shipped or delivered belongs in the 'enterprise' segment. "
         "Update the customers who are not there yet. Count orders per customer record as stored.", _reseg_ref, _reseg_faults),
]}
