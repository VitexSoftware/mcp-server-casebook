"""Client for the Graphiti MCP service: projects outbox events and fetches graph facts for recall.

Graphiti is a derived projection of the case record. Any failure here must degrade recall, never lose a case.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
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


class GraphitiToolError(RuntimeError):
    """Graphiti answered, but the tool reported an error (as opposed to a transport failure)."""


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
        # Tools with a union return type (Graphiti's "Response | ErrorResponse") wrap the payload in "result".
        if isinstance(data, dict) and set(data) == {"result"} and isinstance(data["result"], dict):
            data = data["result"]
        if isinstance(data, dict) and data.get("error"):
            raise GraphitiToolError(f"graphiti {tool} failed: {str(data['error'])[:200]}")
        return data

    def search_facts(self, query: str, group_ids: list[str], limit: int = 10) -> list[dict[str, Any]]:
        data = _run(self._call("search_memory_facts", {"query": query, "group_ids": group_ids, "max_facts": limit}))
        facts = data.get("facts", []) if isinstance(data, dict) else []
        return [f for f in facts if isinstance(f, dict)]

    def deliver(self, event: dict[str, Any]) -> None:
        """GraphSink: one outbox event becomes one idempotent Graphiti episode.

        Knowledge enters the graph only when approved (``knowledge.approved``) and its episode is deleted again when it
        is invalidated; proposed or rejected text never reaches the graph, so recall cannot present it as advice.
        """
        kind = event["type"]
        if kind.startswith("knowledge."):
            ep = episode_uuid("knowledge:" + event["payload"]["knowledge_id"])
            if kind == "knowledge.approved":
                self._add(event, ep)
            elif kind == "knowledge.invalidated" and event["payload"].get("previous_status") != "proposed":
                # a missing field still deletes (fail closed); only a positive "never approved" skips the delete
                try:
                    _run(self._call("delete_episode", {"uuid": ep, "group_id": event["domain"]}))
                except GraphitiToolError as exc:
                    if not re.search(r"\b(episode|node)\b.*\bnot found\b", str(exc), re.I):
                        raise  # any other failure keeps the event pending
            return
        self._add(event, episode_uuid(event["event_id"]))

    def _add(self, event: dict[str, Any], ep: str) -> None:
        body = {"event": event["type"], "case_id": event["case_id"], **event["payload"]}
        _run(self._call("add_memory", {
            "name": event["event_id"],
            "episode_body": json.dumps(body, ensure_ascii=False),
            "group_id": event["domain"],
            "source": "json",
            "source_description": f"casebook {event['type']}",
            "uuid": ep,
            "reference_time": event["created_at"],
        }))


def graph_facts_for_recall(
    client: GraphitiClient, query: str, domains: list[str], limit: int, blocked_episodes: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """Valid facts only: a fact with ``invalid_at`` was superseded and must not be recommended."""
    facts = client.search_facts(query, domains, limit * 2)
    valid, invalidated = [], 0
    for f in facts:
        episodes = f.get("episodes") or f.get("source_episodes") or []
        if f.get("invalid_at") or blocked_episodes.intersection(episodes):
            invalidated += 1  # superseded, or derived from knowledge that is not (or no longer) approved
            continue
        valid.append({"fact": f.get("fact"), "valid_at": f.get("valid_at"), "name": f.get("name"),
                      "source_episodes": f.get("episodes") or f.get("source_episodes") or []})
    return {"graph_facts": valid[:limit], "graph_facts_invalidated_omitted": invalidated}
