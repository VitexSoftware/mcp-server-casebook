import os

import pytest

from mcp_server_casebook.config import Settings
from mcp_server_casebook.server import build_server
from mcp_server_casebook.store import Store


@pytest.fixture
def settings():
    return Settings(org="vitex", db_path=":memory:", supervisor=True)


PG_DSN = os.environ.get("CASEBOOK_TEST_PG")  # e.g. postgresql:///casebook_test?host=/var/run/postgresql


@pytest.fixture(params=["sqlite", "postgresql"])
def store(request, settings):
    if request.param == "postgresql":
        if not PG_DSN:
            pytest.skip("CASEBOOK_TEST_PG not set")
        s = Store(PG_DSN, settings.org)
        s._db.execute(
            "TRUNCATE external_refs, observations, hypotheses, actions, outbox, case_text, knowledge_text, knowledge, cases"
        )
    else:
        s = Store(":memory:", settings.org)
    yield s
    s.close()


@pytest.fixture
def server(settings, store):
    return build_server(settings, store)


async def tools_of(settings, store=None):
    from fastmcp import Client

    async with Client(build_server(settings, store)) as client:
        return {t.name: t for t in await client.list_tools()}
