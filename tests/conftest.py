import pytest

from mcp_server_casebook.config import Settings
from mcp_server_casebook.server import build_server
from mcp_server_casebook.store import Store


@pytest.fixture
def settings():
    return Settings(org="vitex", db_path=":memory:", supervisor=True)


@pytest.fixture
def store(settings):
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
