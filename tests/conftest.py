import pytest
from airlock.core import db


@pytest.fixture(autouse=True)
def clean_core():
    db.migrate()
    with db.tx() as conn:
        conn.execute("truncate core.llm_spend, core.rate_events, core.trace_events")
    yield
