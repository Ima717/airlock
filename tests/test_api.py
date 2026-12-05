"""The HTTP surface, end to end with the deterministic agents (no model calls)."""
import time

from fastapi.testclient import TestClient

from countersign.main import app


def _wait(c, run_id, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = c.get(f"/api/runs/{run_id}").json()
        if r["status"] != "running":
            return r
        time.sleep(0.1)
    raise AssertionError("run did not finish")


def test_fault_run_is_blocked_and_cannot_be_merged():
    with TestClient(app) as c:
        me = c.get("/api/me").json()
        assert me["counts"]["customers"] == 77
        run = c.post("/api/runs", json={"task": "merge-duplicates", "agent": "fault", "fault": "order-of-operations"}).json()["run"]
        r = _wait(c, run)
        assert r["status"] == "checked" and not r["verdict"]["ok"]
        failed = {k["id"] for k in r["verdict"]["checks"] if not k["ok"]}
        assert "scope.tables" in failed and "policy.protected" in failed  # orders/items/invoices removed by cascade
        assert c.post(f"/api/runs/{run}/approve", json={"digest": r["digest"]}).status_code == 409


def test_conflict_then_rebase_then_exact_merge():
    with TestClient(app) as c:
        c.get("/api/me")
        run = c.post("/api/runs", json={"task": "ship-paid", "agent": "reference"}).json()["run"]
        r = _wait(c, run)
        assert r["verdict"]["ok"]
        c.post(f"/api/runs/{run}/edit-production", json={"kind": "edit-row"})
        m = c.post(f"/api/runs/{run}/approve", json={"digest": r["digest"], "mode": "rows"}).json()
        assert not m["ok"] and m["conflicts"] and "replay" not in m
        new = c.post(f"/api/runs/{run}/rebase").json()["run"]
        r2 = _wait(c, new)
        assert r2["verdict"]["ok"] and r2["source_run"] == run
        m2 = c.post(f"/api/runs/{new}/approve", json={"digest": r2["digest"], "mode": "rows"}).json()
        assert m2["ok"] and m2["postcondition"] == "exact"
        assert c.post(f"/api/runs/{new}/approve", json={"digest": r2["digest"]}).status_code == 409  # no double merge


def test_new_order_for_deleted_customer_blocks_merge():
    with TestClient(app) as c:
        c.get("/api/me")
        run = c.post("/api/runs", json={"task": "merge-duplicates", "agent": "reference"}).json()["run"]
        r = _wait(c, run)
        assert r["verdict"]["ok"]
        e = c.post(f"/api/runs/{run}/edit-production", json={"kind": "new-order"}).json()
        m = c.post(f"/api/runs/{run}/approve", json={"digest": r["digest"], "mode": "rows"}).json()
        assert not m["ok"] and any(x["pk"].get("id") == e["edited"]["pk"]["id"] for x in m["conflicts"])


def test_approving_the_rule_replays_and_merges_when_the_change_still_fits():
    with TestClient(app) as c:
        c.get("/api/me")
        run = c.post("/api/runs", json={"task": "ship-paid", "agent": "reference"}).json()["run"]
        r = _wait(c, run)
        c.post(f"/api/runs/{run}/edit-production", json={"kind": "edit-row"})
        m = c.post(f"/api/runs/{run}/approve", json={"digest": r["digest"], "mode": "rule"}).json()
        assert not m["ok"] and m["replay"]["merged"] and m["replay"]["merge"]["postcondition"] == "exact"
        assert c.get(f"/api/runs/{run}").json()["status"] == "merged"
        assert c.get(f"/api/runs/{m['replay']['run']}").json()["status"] == "merged"


def test_approving_the_rule_covers_new_rows_the_rule_selects():
    with TestClient(app) as c:
        c.get("/api/me")
        run = c.post("/api/runs", json={"task": "merge-duplicates", "agent": "reference"}).json()["run"]
        r = _wait(c, run)
        c.post(f"/api/runs/{run}/edit-production", json={"kind": "new-order"})  # a new order for a duplicate customer
        m = c.post(f"/api/runs/{run}/approve", json={"digest": r["digest"], "mode": "rule"}).json()
        assert m["replay"]["merged"] and m["replay"]["rows_after"] == m["replay"]["rows_before"] + 1


def test_approving_the_rule_asks_again_when_the_replay_exceeds_the_approved_bound():
    from psycopg.types.json import Jsonb
    from countersign import sandbox
    from countersign.core import db
    with TestClient(app) as c:
        c.get("/api/me")
        sid = c.cookies.get("countersign_sid")
        run = c.post("/api/runs", json={"task": "ship-paid", "agent": "reference"}).json()["run"]
        r = _wait(c, run)
        with db.tx() as conn:  # the approver's intent allows exactly the rows reviewed
            intent = r["intent"]
            intent["tables"][0]["max_rows"] = len(r["changes"])
            conn.execute("update countersign.tasks set intent=%s where id=%s", (Jsonb(intent), run))
            conn.execute(f"""update {sandbox.prod_schema(sid)}.orders set status = 'paid'
                             where id = (select id from {sandbox.prod_schema(sid)}.orders where status = 'pending'
                                         and placed_at < date '2026-06-01' limit 1)""")
        m = c.post(f"/api/runs/{run}/approve", json={"digest": r["digest"], "mode": "rule"}).json()
        assert not m["replay"]["merged"] and "review" in m["replay"]["reason"]
        new = c.get(f"/api/runs/{m['replay']['run']}").json()
        assert new["status"] == "checked" and any(k["id"] == "bound.rows" and not k["ok"] for k in new["verdict"]["checks"])
        assert c.get(f"/api/runs/{run}").json()["status"] == "conflict"
