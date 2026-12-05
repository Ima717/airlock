"""The database connection falls back from Supabase's pooler to its direct host, keeping every other parameter."""
from psycopg.conninfo import conninfo_to_dict

from countersign.core.db import candidates


def test_pooler_url_gets_a_direct_fallback():
    url = "postgresql://postgres.abcdefghijkl:s3cret%40pw@aws-0-eu-central-1.pooler.supabase.com:5432/postgres?sslmode=require"
    routes = candidates(url)
    assert routes[0] == url and len(routes) == 2
    direct = conninfo_to_dict(routes[1])
    assert direct["host"] == "db.abcdefghijkl.supabase.co"
    assert direct["user"] == "postgres" and direct["port"] == "5432"
    assert direct["password"] == "s3cret@pw" and direct["dbname"] == "postgres" and direct["sslmode"] == "require"


def test_other_urls_are_left_alone():
    for url in ["postgresql://postgres@/postgres?host=/tmp&port=5433",
                "postgresql://u:p@db.example.com:5432/app",
                "postgresql://postgres:p@aws-0-eu-central-1.pooler.supabase.com:6543/postgres"]:
        assert candidates(url) == [url]
