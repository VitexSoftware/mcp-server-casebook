"""Client for the Graphiti MCP service: projects outbox events and fetches graph facts for recall.

Graphiti is a derived projection of the case record. Any failure here must degrade recall, never lose a case.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Awaitable, TypeVar

T = TypeVar("T")
_NAMESPACE = uuid.UUID("6f1f2a3e-8c1d-4a52-9b0e-3c1a7d5e9f10")


def _run(coro: Awaitable[T]) -> T:
    """Run a coroutine from sync code, also when called inside a running event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)  # type: ignore[arg-type]
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def episode_uuid(event_id: str) -> str:
    """Stable episode id: a redelivered event maps to the same Graphiti episode."""
    return str(uuid.uuid5(_NAMESPACE, event_id))


class GraphitiClient:
    """``target`` is the URL of the Graphiti MCP HTTP endpoint (or a FastMCP instance in tests)."""

    def __init__(self, target: Any, *, token: str | None = None, timeout: float = 20.0) -> None:
        self.target = target
        self.token = token or os.environ.get("CASEBOOK_GRAPHITI_TOKEN") or None
        self.timeout = timeout

    async def _call(self, tool: str, args: dict[str, Any]) -> Any:
        from fastmcp import Client

        kwargs: dict[str, Any] = {"timeout": self.timeout}
        if self.token and isinstance(self.target, str):
            kwargs["auth"] = self.token
        async with Client(self.target, **kwargs) as client:
            result = await client.call_tool(tool, args)
        data = getattr(result, "structured_content", None) or getattr(result, "data", None) or {}
        if isinstance(data, dict) and data.get("error"):
            raise RuntimeError(f"graphiti {tool} failed: {str(data['error'])[:200]}")
        return data

    def search_facts(self, query: str, group_ids: list[str], limit: int = 10) -> list[dict[str, Any]]:
        data = _run(self._call("search_memory_facts", {"query": query, "group_ids": group_ids, "max_facts": limit}))
        facts = data.get("facts", []) if isinstance(data, dict) else []
        return [f for f in facts if isinstance(f, dict)]

    def deliver(self, event: dict[str, Any]) -> None:
        """GraphSink: one outbox event becomes one idempotent Graphiti episode."""
        body = {"event": event["type"], "case_id": event["case_id"], **event["payload"]}
        _run(self._call("add_memory", {
            "name": event["event_id"],
            "episode_body": json.dumps(body, ensure_ascii=False),
            "group_id": event["domain"],
            "source": "json",
            "source_description": f"casebook {event['type']}",
            "uuid": episode_uuid(event["event_id"]),
            "reference_time": event["created_at"],
        }))


def graph_facts_for_recall(client: GraphitiClient, query: str, domain: str, limit: int) -> dict[str, Any]:
    """Valid facts only: a fact with ``invalid_at`` was superseded and must not be recommended."""
    facts = client.search_facts(query, [domain], limit * 2)
    valid, invalidated = [], 0
    for f in facts:
        if f.get("invalid_at"):
            invalidated += 1
            continue
        valid.append({"fact": f.get("fact"), "valid_at": f.get("valid_at"), "name": f.get("name"),
                      "source_episodes": f.get("episodes") or f.get("source_episodes") or []})
    return {"graph_facts": valid[:limit], "graph_facts_invalidated_omitted": invalidated}
