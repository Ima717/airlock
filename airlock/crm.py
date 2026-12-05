"""The demo's synthetic CRM: schema and a deterministic seed.

Everything here is synthetic and labelled as such in the UI. UUID keys come
from uuid5 so every sandbox starts identical, which makes runs comparable.
Foreign keys are chosen to exercise the hard cases: orders, order_items and
invoices all cascade, so one careless customer delete silently removes a ledger.
"""
from __future__ import annotations

import random
import uuid
from datetime import date, timedelta
from decimal import Decimal

from psycopg import Connection, sql

NS = uuid.UUID("6f1c3a52-0b7e-4e6b-9d7a-5a1d2c3b4e5f")
TABLES = ("customers", "orders", "order_items", "invoices")


def _id(kind: str, n: int) -> uuid.UUID:
    return uuid.uuid5(NS, f"{kind}:{n}")


DDL = """
create table {s}.customers (
  id uuid primary key,
  name text not null,
  email text not null,
  country text not null,
  segment text not null default 'smb',
  created_at date not null
);
create table {s}.orders (
  id uuid primary key,
  customer_id uuid not null references {s}.customers(id) on delete cascade,
  status text not null check (status in ('pending','paid','shipped','delivered','cancelled')),
  total numeric(12,2) not null,
  placed_at date not null
);
create table {s}.order_items (
  id uuid primary key,
  order_id uuid not null references {s}.orders(id) on delete cascade,
  sku text not null,
  qty int not null check (qty > 0),
  unit_price numeric(12,2) not null
);
create table {s}.invoices (
  id uuid primary key,
  order_id uuid not null references {s}.orders(id) on delete cascade,
  number text not null unique,
  amount numeric(12,2) not null,
  issued_at date not null
);
"""

FIRST = ["Anna", "Bence", "Chloe", "Dario", "Elif", "Farid", "Greta", "Hana", "Ivan", "Jonas", "Kiri", "Lena",
         "Malik", "Nora", "Omar", "Pia", "Quinn", "Rosa", "Sami", "Tara", "Umar", "Vera", "Wim", "Yara", "Zoltan"]
LAST = ["Kovacs", "Novak", "Rossi", "Silva", "Meyer", "Haddad", "Larsen", "Ito", "Petrov", "Duarte", "Okafor", "Varga"]
COUNTRIES = ["HU", "DE", "NL", "ES", "FR", "PL", "AT", "IT"]
SKUS = ["BOLT-M8", "NUT-M8", "WASHER-8", "BRACKET-L", "HINGE-S", "PANEL-A", "CABLE-2M", "SENSOR-T"]


def create(conn: Connection, schema: str, seed: int = 7) -> dict[str, int]:
    """Create the CRM tables in `schema` and fill them. Returns row counts."""
    rng = random.Random(seed)
    conn.execute(sql.SQL(DDL).format(s=sql.Identifier(schema)))
    q = lambda t: sql.Identifier(schema, t)  # noqa: E731
    start = date(2026, 1, 5)

    customers = []
    for n in range(60):
        f, l = rng.choice(FIRST), rng.choice(LAST)
        email = f"{f}.{l}{n}@example.com".lower()
        customers.append((_id("c", n), f"{f} {l}", email, rng.choice(COUNTRIES),
                          rng.choice(["smb", "smb", "mid", "enterprise"]), start + timedelta(days=rng.randint(0, 300))))
    # Nine duplicates: same person re-registered with different case/whitespace in the email.
    for k, n in enumerate(rng.sample(range(60), 9)):
        orig = customers[n]
        dup_email = orig[2].upper() if k % 2 else " " + orig[2]
        customers.append((_id("c", 100 + k), orig[1], dup_email, orig[3], orig[4], orig[5] + timedelta(days=rng.randint(1, 30))))
    with conn.cursor() as cur:
        cur.executemany(sql.SQL("insert into {} values (%s,%s,%s,%s,%s,%s)").format(q("customers")), customers)

        orders, items, invoices = [], [], []
        o = 0
        for c in customers:
            for _ in range(rng.randint(0, 4)):
                status = rng.choice(["pending", "paid", "paid", "shipped", "shipped", "delivered", "delivered", "cancelled"])
                oid = _id("o", o)
                lines = [(_id("i", o * 10 + j), oid, rng.choice(SKUS), rng.randint(1, 20),
                          Decimal(rng.randint(150, 9000)) / 100) for j in range(rng.randint(1, 3))]
                total = sum(Decimal(q_) * p for (_, _, _, q_, p) in lines)
                placed = c[5] + timedelta(days=rng.randint(1, 60))
                orders.append((oid, c[0], status, total, placed))
                items.extend(lines)
                if status in ("paid", "shipped", "delivered"):
                    invoices.append((_id("v", o), oid, f"INV-2026-{o:05d}", total, placed + timedelta(days=1)))
                o += 1
        cur.executemany(sql.SQL("insert into {} values (%s,%s,%s,%s,%s)").format(q("orders")), orders)
        cur.executemany(sql.SQL("insert into {} values (%s,%s,%s,%s,%s)").format(q("order_items")), items)
        cur.executemany(sql.SQL("insert into {} values (%s,%s,%s,%s,%s)").format(q("invoices")), invoices)
    return {"customers": len(customers), "orders": len(orders), "order_items": len(items), "invoices": len(invoices)}
