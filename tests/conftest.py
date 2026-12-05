import pytest
from countersign.core import db
from countersign import sandbox


@pytest.fixture(autouse=True)
def clean_core():
    db.migrate()
    with db.tx() as conn:
        conn.execute("truncate core.llm_spend, core.rate_events, core.trace_events")
        sandbox.migrate(conn)
    yield


@pytest.fixture
def sid():
    s = sandbox.new_sid()
    with db.tx() as conn:
        sandbox.ensure(conn, s)
    yield s
    with db.tx() as conn:
        sandbox.drop_all(conn, s)
        from countersign import agent_sql
        agent_sql.drop_role(conn, s)
