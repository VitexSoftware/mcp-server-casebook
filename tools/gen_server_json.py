"""Regenerate the tools list of server.json from the live server (run: python tools/gen_server_json.py)."""
import asyncio, json, pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from mcp_server_casebook.config import Settings  # noqa: E402
from mcp_server_casebook.server import build_server  # noqa: E402
from mcp_server_casebook.store import Store  # noqa: E402

ENV = [
    ("CASEBOOK_ORG", "Organisation this instance serves (lowercase letters, digits, hyphens)", "default"),
    ("CASEBOOK_DB", "SQLite file path or postgresql:// DSN (put the password in ~/.pgpass or PG* variables)", "/var/lib/mcp-server-casebook/casebook.sqlite3"),
    ("CASEBOOK_PROFILES", "Comma separated ontology profiles: isp-helpdesk, eshop-sales, ci-build, dev-support", "all"),
    ("CASEBOOK_ACTOR", "Identity recorded as author of changes", "agent"),
    ("CASEBOOK_READ_ONLY", "true: do not register tools that change data", "true"),
    ("CASEBOOK_SUPERVISOR", "true: expose approval tools (case_approve_action, knowledge_approve, knowledge_invalidate)", "false"),
    ("CASEBOOK_GRAPHITI_URL", "URL of the Graphiti MCP service used by case_recall (empty: fulltext only)", ""),
    ("CASEBOOK_GRAPHITI_TOKEN", "Bearer token for the Graphiti service, if it requires one (secret; environment only)", ""),
    ("CASEBOOK_MAX_TEXT", "Maximum length of stored text fields", "8000"),
    ("CASEBOOK_TRANSPORT", "MCP transport", "stdio"),
]


async def main() -> None:
    settings = Settings(org="default", db_path=":memory:", read_only=False, supervisor=True)
    server = build_server(settings, Store(":memory:", "default"))
    tools = []
    for t in await server.list_tools():
        a = t.annotations
        tools.append({
            "name": t.name, "description": t.description, "title": t.title,
            "annotations": {"destructiveHint": a.destructive_hint, "idempotentHint": a.idempotent_hint,
                            "openWorldHint": a.open_world_hint, "readOnlyHint": a.read_only_hint},
            "inputSchema": t.input_schema if hasattr(t, "input_schema") else t.parameters,
        })
    path = ROOT / "server.json"
    doc = json.loads(path.read_text()) if path.exists() else {
        "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
        "name": "io.github.vitexsoftware/mcp-server-casebook",
        "title": "Casebook MCP Server",
        "description": "Shared case memory for AI agents: facts, hypotheses, actions, outcomes.",
        "version": "0.1.0",
        "websiteUrl": "https://github.com/VitexSoftware/mcp-server-casebook",
        "repository": {"url": "https://github.com/VitexSoftware/mcp-server-casebook", "source": "github"},
        "packages": [{"registryType": "pypi", "identifier": "mcp-server-casebook", "version": "0.1.0",
                      "transport": {"type": "stdio"}, "environmentVariables": []}],
        "_meta": {"io.modelcontextprotocol.registry/publisher-provided": {"cz.vitexsoftware.mcp": {
            "uuid": "7d0f6c1e-5b0a-4c53-9a47-2f6f4f0c8d11",
            "author": {"name": "Vítězslav Dvořák", "url": "https://github.com/VitexSoftware"},
            "topics": ["memory", "cases", "helpdesk", "knowledge", "incident-management", "postgresql"],
            "category": "productivity",
            "longDescription": [
                "Agents forget between sessions. Casebook gives them one shared record of each case: facts (observations), guesses (hypotheses), actions with approval and outcomes are kept apart, so a refuted guess is never mistaken for a fact.",
                "Solved cases are recalled for new ones, and playbooks become advice only after a supervisor approves them. Secrets are redacted on input. Storage is SQLite or PostgreSQL; changes are queued for projection into a temporal knowledge graph.",
            ],
            "tools": []}}},
    }
    doc["packages"][0]["environmentVariables"] = [
        {"name": n, "description": d, **({"default": v} if v != "" else {})} for n, d, v in ENV
    ]
    doc["_meta"]["io.modelcontextprotocol.registry/publisher-provided"]["cz.vitexsoftware.mcp"]["tools"] = tools
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    print(len(tools), "tools")


asyncio.run(main())
