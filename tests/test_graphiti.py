import pytest
from fastmcp import FastMCP
from pydantic import BaseModel

from mcp_server_casebook.graphiti import GraphitiClient, GraphitiToolError, episode_uuid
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


def _fake_with_delete(calls):
    mcp = fake_graphiti(calls)

    @mcp.tool
    def delete_episode(uuid: str, group_id: str | None = None) -> dict:
        calls.append({"delete": uuid, "group": group_id})
        return {"message": "deleted"}

    return mcp


def test_knowledge_reaches_graph_only_when_approved_and_is_removed_on_invalidation(store):
    calls: list = []
    graph = GraphitiClient(_fake_with_delete(calls))
    case = store.open_case(profile="ci-build", kind="build-failure", domain="vitex-builds", title="t",
                           description="d", actor="a", external_refs=[])[0]
    k = store.propose_knowledge(domain="vitex-builds", title="Playbook", body="do X", source_cases=[case["id"]], actor="a")
    project_pending(store, graph)
    assert not any("Playbook" in c.get("body", "") for c in calls)  # proposed text stays out of the graph
    store.set_knowledge_status(k["id"], status="approved", reason=None, actor="boss")
    project_pending(store, graph)
    assert any("Playbook" in c.get("body", "") for c in calls)
    store.set_knowledge_status(k["id"], status="invalidated", actor="boss", reason="obsolete")
    project_pending(store, graph)
    assert calls[-1]["delete"] == episode_uuid("knowledge:" + k["id"]) and calls[-1]["group"] == "vitex-builds"


def test_outbox_is_scoped_to_org(store):
    from mcp_server_casebook.store import Store

    store.open_case(profile="ci-build", kind="build-failure", domain="vitex-builds", title="t", description="",
                    actor="a", external_refs=[])
    other = Store.__new__(Store)
    other.__dict__.update(store.__dict__)
    other.org = "acme"
    assert other.pending_events() == []
    assert other.reset_projection() == 0
    other.mark_projected([e["event_id"] for e in store.pending_events()])
    assert store.pending_events()


def test_invalidating_unapproved_knowledge_does_not_block_projection(store):
    calls: list = []
    mcp = _fake_with_delete(calls)
    graph = GraphitiClient(mcp)
    case = store.open_case(profile="ci-build", kind="build-failure", domain="vitex-builds", title="t",
                           description="d", actor="a", external_refs=[])[0]
    k = store.propose_knowledge(domain="vitex-builds", title="P", body="b", source_cases=[case["id"]], actor="a")
    store.set_knowledge_status(k["id"], status="invalidated", reason="wrong", actor="boss")
    delivered, remaining = project_pending(store, graph)
    assert remaining == 0 and not any("delete" in c for c in calls)


def test_delete_of_missing_episode_counts_as_done(store):
    mcp = fake_graphiti([])

    @mcp.tool
    def delete_episode(uuid: str, group_id: str | None = None) -> dict:
        return {"error": "Episode not found"}

    graph = GraphitiClient(mcp)
    case = store.open_case(profile="ci-build", kind="build-failure", domain="vitex-builds", title="t",
                           description="d", actor="a", external_refs=[])[0]
    k = store.propose_knowledge(domain="vitex-builds", title="P", body="b", source_cases=[case["id"]], actor="a")
    store.set_knowledge_status(k["id"], status="approved", reason=None, actor="boss")
    store.set_knowledge_status(k["id"], status="invalidated", reason="old", actor="boss")
    assert project_pending(store, graph)[1] == 0


def test_other_tool_errors_are_not_swallowed(store):
    mcp = fake_graphiti([])

    @mcp.tool
    def delete_episode(uuid: str, group_id: str | None = None) -> dict:
        return {"error": "database not found"}

    case = store.open_case(profile="ci-build", kind="build-failure", domain="vitex-builds", title="t",
                           description="d", actor="a", external_refs=[])[0]
    k = store.propose_knowledge(domain="vitex-builds", title="P", body="b", source_cases=[case["id"]], actor="a")
    store.set_knowledge_status(k["id"], status="approved", reason=None, actor="boss")
    store.set_knowledge_status(k["id"], status="invalidated", reason="old", actor="boss")
    assert project_pending(store, GraphitiClient(mcp))[1] >= 1


async def test_recall_drops_facts_from_unapproved_knowledge(settings, store):
    from fastmcp import Client

    case = store.open_case(profile="ci-build", kind="build-failure", domain="vitex-builds", title="t",
                           description="d", actor="a", external_refs=[])[0]
    k = store.propose_knowledge(domain="vitex-builds", title="P", body="b", source_cases=[case["id"]], actor="a")
    bad = episode_uuid("knowledge:" + k["id"])
    facts = [{"fact": "from unapproved", "episodes": [bad]}, {"fact": "fine", "episodes": ["other"]}]
    server = build_server(settings, store, GraphitiClient(fake_graphiti([], facts)))
    async with Client(server) as c:
        out = (await c.call_tool("case_recall", {"case_id": case["id"]})).data
    assert [f["fact"] for f in out["graph_facts"]] == ["fine"]


class _Ok(BaseModel):
    message: str = "ok"
    facts: list[dict] = []


class _Err(BaseModel):
    error: str


def test_union_result_wrapper_is_unwrapped_for_facts_and_errors():
    mcp = FastMCP("wrapped")

    @mcp.tool
    def search_memory_facts(query: str, group_ids: list[str], max_facts: int) -> _Ok | _Err:
        return _Ok(facts=[{"fact": "f"}])

    @mcp.tool
    def delete_episode(uuid: str, group_id: str | None = None) -> _Ok | _Err:
        return _Err(error="boom")

    client = GraphitiClient(mcp)
    assert client.search_facts("q", ["g"]) == [{"fact": "f"}]
    with pytest.raises(GraphitiToolError):
        client.deliver({"type": "knowledge.invalidated", "domain": "g",
                        "payload": {"knowledge_id": "k", "previous_status": "approved"}})


async def test_recall_by_text_searches_all_graph_domains(settings, store):
    from fastmcp import Client

    seen = []

    class Graph:
        def search_facts(self, query, group_ids, max_facts):
            seen.append(group_ids)
            return []

    async with Client(build_server(settings, store, Graph())) as c:
        await c.call_tool("case_recall", {"query": "unstash failed"})
        await c.call_tool("case_recall", {"query": "unstash failed", "domain": "vitex-builds"})
    assert "vitex-builds" in seen[0] and len(seen[0]) > 1
    assert seen[1] == ["vitex-builds"]


async def test_recall_by_text_redacts_before_the_graph(settings, store):
    from fastmcp import Client

    seen = []

    class Graph:
        def search_facts(self, query, group_ids, max_facts):
            seen.append(query)
            return []

    async with Client(build_server(settings, store, Graph())) as c:
        await c.call_tool("case_recall", {"query": "login fails with password=hunter2"})
    assert "hunter2" not in seen[0] and "login fails" in seen[0]
