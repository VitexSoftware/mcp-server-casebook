from fastmcp import FastMCP

from mcp_server_casebook.graphiti import GraphitiClient, episode_uuid
from mcp_server_casebook.projector import project_pending
from mcp_server_casebook.server import build_server
from tests.conftest import tools_of  # noqa: F401


def fake_graphiti(calls, facts=None, fail=False):
    mcp = FastMCP("fake-graphiti")

    @mcp.tool
    def add_memory(name: str, episode_body: str, group_id: str | None = None, source: str = "text",
                   source_description: str = "", uuid: str | None = None, reference_time: str | None = None) -> dict:
        if fail:
            return {"error": "boom"}
        calls.append({"name": name, "group_id": group_id, "uuid": uuid, "source": source, "body": episode_body})
        return {"message": "queued"}

    @mcp.tool
    def search_memory_facts(query: str, group_ids: list[str] | None = None, max_facts: int = 10) -> dict:
        if fail:
            return {"error": "boom"}
        calls.append({"search": query, "groups": group_ids})
        return {"message": "ok", "facts": facts or []}

    return mcp


def test_projection_is_idempotent_and_group_scoped(store, settings):
    calls: list = []
    graph = GraphitiClient(fake_graphiti(calls))
    store.open_case(profile="ci-build", kind="build-failure", domain="vitex-builds", title="Build red",
                    description="unstash failed", actor="a", external_refs=[])
    delivered, remaining = project_pending(store, graph)
    assert delivered >= 1 and remaining == 0
    first = calls[0]
    assert first["group_id"] == "vitex-builds" and first["source"] == "json"
    assert first["uuid"] == episode_uuid(first["name"])
    assert episode_uuid("evt_x") == episode_uuid("evt_x")


def test_failing_graph_keeps_events_pending(store):
    graph = GraphitiClient(fake_graphiti([], fail=True))
    store.open_case(profile="ci-build", kind="build-failure", domain="vitex-builds", title="t",
                    description="d", actor="a", external_refs=[])
    delivered, remaining = project_pending(store, graph)
    assert delivered == 0 and remaining >= 1


async def test_recall_uses_valid_facts_only(settings, store):
    from fastmcp import Client

    calls: list = []
    facts = [{"fact": "unstash needs clean workspace", "valid_at": "2026-01-01", "invalid_at": None, "name": "REQUIRES"},
             {"fact": "old advice", "valid_at": "2025-01-01", "invalid_at": "2026-02-01", "name": "REQUIRES"}]
    server = build_server(settings, store, GraphitiClient(fake_graphiti(calls, facts)))
    async with Client(server) as c:
        case = (await c.call_tool("case_open", {"profile": "ci-build", "kind": "build-failure",
                                                 "title": "unstash AccessDenied", "description": "x"})).data["case"]
        out = (await c.call_tool("case_recall", {"case_id": case["id"]})).data
    assert out["degraded"] is False
    assert [f["fact"] for f in out["graph_facts"]] == ["unstash needs clean workspace"]
    assert out["graph_facts_invalidated_omitted"] == 1
    assert calls[-1]["groups"] == [case["domain"]]


async def test_recall_degrades_when_graph_fails(settings, store):
    from fastmcp import Client

    server = build_server(settings, store, GraphitiClient(fake_graphiti([], fail=True)))
    async with Client(server) as c:
        case = (await c.call_tool("case_open", {"profile": "ci-build", "kind": "build-failure",
                                                 "title": "t", "description": "d"})).data["case"]
        out = (await c.call_tool("case_recall", {"case_id": case["id"]})).data
    assert out["degraded"] is True and "graph unavailable" in out["degraded_reason"]
