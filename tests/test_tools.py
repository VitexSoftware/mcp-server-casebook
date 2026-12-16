import json

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from mcp_server_casebook.config import Settings
from tests.conftest import tools_of


async def call(server, name, **args):
    async with Client(server) as client:
        result = await client.call_tool(name, args)
        return result.data if result.data is not None else json.loads(result.content[0].text)


async def test_every_tool_has_title_and_explicit_annotations(settings):
    tools = await tools_of(settings)
    assert tools
    for name, tool in tools.items():
        a = tool.annotations
        assert tool.title and tool.title != name, name
        assert tool.description, name
        for hint in ("read_only_hint", "destructive_hint", "idempotent_hint", "open_world_hint"):
            assert getattr(a, hint) is not None, (name, hint)
        assert not (a.read_only_hint and a.destructive_hint), name


async def test_every_parameter_is_described(settings):
    for name, tool in (await tools_of(settings)).items():
        for pname, schema in tool.input_schema.get("properties", {}).items():
            assert schema.get("description"), (name, pname)


async def test_name_consistency(settings):
    for name, tool in (await tools_of(settings)).items():
        if name.endswith(("_get", "_list", "_recall")):
            assert tool.annotations.read_only_hint, name
        if "invalidate" in name or "delete" in name:
            assert tool.annotations.destructive_hint, name


async def test_read_only_mode_registers_only_read_tools():
    tools = await tools_of(Settings(org="vitex", db_path=":memory:", read_only=True, supervisor=True))
    assert set(tools) == {"case_get", "case_recall", "knowledge_list"}


async def test_supervisor_tools_hidden_by_default():
    tools = await tools_of(Settings(org="vitex", db_path=":memory:"))
    assert "knowledge_approve" not in tools and "knowledge_invalidate" not in tools
    assert "case_open" in tools


async def test_case_lifecycle_and_duplicate_detection(server):
    ref = [{"system": "zabbix", "object_type": "host", "object_id": "10084"}]
    first = await call(server, "case_open", profile="isp-helpdesk", title="No internet at Novak", external_refs=ref)
    assert first["created"] and first["case"]["domain"] == "vitex-helpdesk"
    case_id = first["case"]["id"]
    again = await call(server, "case_open", profile="isp-helpdesk", title="Same host again", external_refs=ref)
    assert not again["created"] and again["duplicate_of"] == case_id
    await call(server, "case_record_observation", case_id=case_id, summary="Zabbix: ICMP loss 100%", source="zabbix")
    h = await call(server, "case_record_hypothesis", case_id=case_id, statement="Uplink switch is down")
    await call(server, "case_update_hypothesis", hypothesis_id=h["id"], status="rejected", note="switch reachable")
    done = await call(
        server, "case_resolve", case_id=case_id, root_cause="CPE power supply", resolution="Replaced adapter",
        verification="verified",
    )
    assert done["status"] == "resolved"
    full = (await call(server, "case_get", case_id=case_id))["case"]
    assert full["status"] == "resolved" and full["hypotheses"][0]["status"] == "rejected"
    with pytest.raises(ToolError, match="only open cases"):
        await call(server, "case_record_observation", case_id=case_id, summary="late", source="x")


async def test_resolve_detects_concurrent_change(server):
    case = (await call(server, "case_open", profile="ci-build", title="unstash fails"))["case"]
    await call(server, "case_record_observation", case_id=case["id"], summary="log", source="jenkins")
    with pytest.raises(ToolError, match="changed"):
        await call(server, "case_resolve", case_id=case["id"], root_cause="a", resolution="b",
                   verification="unverified", expected_version=case["version"])


async def test_action_needing_approval_cannot_be_self_approved(server):
    case = (await call(server, "case_open", profile="eshop-sales", title="Damaged parcel"))["case"]
    act = await call(server, "case_record_action", case_id=case["id"], description="Issue credit note", requires_approval=True)
    for status in ("approved", "executed"):
        with pytest.raises(ToolError, match="supervisor"):
            await call(server, "case_update_action", action_id=act["id"], status=status)
    with pytest.raises(ToolError):
        await call(server, "case_update_action", action_id=act["id"], status="executed", approved_by="owner")
    approved = await call(server, "case_approve_action", action_id=act["id"])
    assert approved["approved_by"] == "agent"  # server-configured identity, not caller input
    assert (await call(server, "case_update_action", action_id=act["id"], status="executed"))["status"] == "executed"


async def test_approve_tool_hidden_without_supervisor_and_in_read_only():
    assert "case_approve_action" not in await tools_of(Settings(org="vitex", db_path=":memory:"))


async def test_observation_time_validated(server):
    case = (await call(server, "case_open", profile="ci-build", title="x"))["case"]
    with pytest.raises(ToolError, match="ISO 8601"):
        await call(server, "case_record_observation", case_id=case["id"], summary="s", source="x", observed_at="yesterday")


async def test_recall_prefers_verified_and_ignores_other_domains(server):
    async def solved(profile, title, cause, verification):
        c = (await call(server, "case_open", profile=profile, title=title, allow_duplicate=True))["case"]
        await call(server, "case_resolve", case_id=c["id"], root_cause=cause, resolution="fix " + cause, verification=verification)

    await solved("ci-build", "AccessDeniedException unstash workspace", "readonly git packs", "unverified")
    await solved("ci-build", "unstash AccessDeniedException idx", "stale workspace", "verified")
    await solved("eshop-sales", "AccessDeniedException unstash", "wrong domain", "verified")
    new = (await call(server, "case_open", profile="ci-build", title="AccessDeniedException at unstash"))["case"]
    recall = await call(server, "case_recall", case_id=new["id"])
    causes = [s["root_cause"] for s in recall["similar_resolved"]]
    assert causes == ["stale workspace", "readonly git packs"]
    assert recall["degraded"] is True


async def test_knowledge_needs_approval_before_recall(server):
    k = await call(server, "knowledge_propose", title="Fix unstash", body="find . -mindepth 1 -delete before unstash", domain="vitex-builds")
    case = (await call(server, "case_open", profile="ci-build", title="unstash delete workspace"))["case"]
    assert (await call(server, "case_recall", case_id=case["id"]))["playbooks"] == []
    await call(server, "knowledge_approve", knowledge_id=k["id"])
    assert len((await call(server, "case_recall", case_id=case["id"]))["playbooks"]) == 1
    await call(server, "knowledge_invalidate", knowledge_id=k["id"], reason="superseded")
    assert (await call(server, "case_recall", case_id=case["id"]))["playbooks"] == []


async def test_secrets_are_redacted_before_storage(server):
    case = (await call(server, "case_open", profile="dev-support", title="login", description="password: hunter2 and Bearer abcdefgh12345678"))["case"]
    assert "hunter2" not in json.dumps(case) and "abcdefgh12345678" not in json.dumps(case)
    await call(server, "case_record_observation", case_id=case["id"], summary="api_key=SECRET123 failed", source="x", data={"token": "tok", "note": "token: abc12345"})
    stored = json.dumps((await call(server, "case_get", case_id=case["id"]))["case"])
    assert "SECRET123" not in stored and "abc12345" not in stored


async def test_domain_must_match_org(server):
    with pytest.raises(ToolError, match="must start with"):
        await call(server, "case_open", profile="ci-build", title="x", domain="other-builds")


async def test_manifest_matches_server(settings):
    import json
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parent.parent
    manifest = json.loads((root / "server.json").read_text())
    ext = manifest["_meta"]["io.modelcontextprotocol.registry/publisher-provided"]["cz.vitexsoftware.mcp"]
    assert re.fullmatch(r"[0-9a-f-]{36}", ext["uuid"])
    assert len(manifest["description"]) <= 100
    env_names = {e["name"] for e in manifest["packages"][0]["environmentVariables"]}
    readme = (root / "README.md").read_text()
    for name in env_names:
        assert name in readme, f"{name} missing in README"
    source = "".join(p.read_text() for p in (root / "src" / "mcp_server_casebook").glob("*.py"))
    for name in set(re.findall(r"CASEBOOK_[A-Z_]+", source)):
        assert name in env_names, f"{name} is read by the code but not in server.json"
    assert {t["name"] for t in ext["tools"]} == set(await tools_of(settings))


def test_defaults_match_manifest_and_fail_closed(monkeypatch):
    import json
    import pathlib

    for name in list(__import__("os").environ):
        if name.startswith("CASEBOOK_"):
            monkeypatch.delenv(name)
    s = Settings.from_env()
    assert s.read_only is True and s.supervisor is False
    root = pathlib.Path(__file__).resolve().parent.parent
    env = {e["name"]: e.get("default") for e in json.loads((root / "server.json").read_text())["packages"][0]["environmentVariables"]}
    assert env["CASEBOOK_READ_ONLY"] == "true" and env["CASEBOOK_SUPERVISOR"] == "false"


async def test_recall_by_text_opens_no_case(server):
    async def solved(profile, cause, verification):
        c = (await call(server, "case_open", profile=profile, title="AccessDeniedException unstash", allow_duplicate=True))["case"]
        await call(server, "case_resolve", case_id=c["id"], root_cause=cause, resolution="fix", verification=verification)

    await solved("ci-build", "unverified cause", "unverified")
    await solved("ci-build", "verified cause", "verified")
    await solved("eshop-sales", "sales cause", "verified")
    k = await call(server, "knowledge_propose", title="Fix unstash", body="clean workspace before unstash", domain="vitex-builds")
    await call(server, "knowledge_approve", knowledge_id=k["id"])
    opened = await call(server, "case_open", profile="ci-build", title="unstash still open", allow_duplicate=True)

    out = await call(server, "case_recall", query="build failed: AccessDeniedException at unstash", domain="vitex-builds")
    assert [s["root_cause"] for s in out["similar_resolved"]] == ["verified cause", "unverified cause"]
    assert [c["id"] for c in out["open_related"]] == [opened["case"]["id"]]
    assert [p["knowledge_id"] for p in out["playbooks"]] == [k["id"]]

    everywhere = await call(server, "case_recall", query="AccessDeniedException unstash")
    assert len(everywhere["similar_resolved"]) == 3


async def test_recall_by_text_opens_nothing_and_accepts_punctuation(server, store):
    before = len(store.pending_events())
    out = await call(server, "case_recall", query="!!! ???")
    assert out["similar_resolved"] == [] and out["open_related"] == [] and out["playbooks"] == []
    assert len(store.pending_events()) == before


@pytest.mark.parametrize("args, message", [
    ({}, "exactly one"),
    ({"case_id": "case_x", "query": "unstash"}, "exactly one"),
    ({"case_id": "case_x", "domain": "vitex-builds"}, "query only"),
    ({"query": "unstash", "domain": "other-builds"}, "unknown domain"),
    ({"query": "unstash", "domain": "vitex-other-builds"}, "unknown domain"),
])
async def test_recall_argument_errors(server, args, message):
    with pytest.raises(ToolError, match=message):
        await call(server, "case_recall", **args)


async def test_recall_by_text_accepts_custom_domain_in_use(server):
    await call(server, "case_open", profile="isp-helpdesk", title="simulated outage", domain="vitex-isp-sim")
    out = await call(server, "case_recall", query="outage", domain="vitex-isp-sim")
    assert len(out["open_related"]) == 1
