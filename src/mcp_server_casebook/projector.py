"""Outbox projector: delivers case events to a graph sink (Graphiti) at-least-once and idempotently.

The sink must treat ``event["event_id"]`` as the idempotency key (Graphiti episode name), so a retry after a
crash between delivery and ``mark_projected`` does not duplicate facts.
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

from .store import Store

log = logging.getLogger(__name__)


class GraphSink(Protocol):
    def deliver(self, event: dict[str, Any]) -> None:
        """Project one event; raise on failure (the event stays pending and is retried)."""


def project_pending(store: Store, sink: GraphSink, batch: int = 100) -> tuple[int, int]:
    """Deliver pending events in order. Stops at the first failure to keep per-case ordering.

    Returns (delivered, remaining_pending_in_batch).
    """
    events = store.pending_events(batch)
    done: list[str] = []
    try:
        for event in events:
            sink.deliver(event)
            done.append(event["event_id"])
    except Exception as exc:  # noqa: BLE001 - any sink failure must leave the event pending
        log.warning("projection stopped at %s: %s", events[len(done)]["event_id"], exc.__class__.__name__)
    finally:
        if done:
            store.mark_projected(done)
    return len(done), len(events) - len(done)


def main() -> None:
    """Projector worker: ``mcp-server-casebook-projector [--once] [--interval SECONDS] [--rebuild]``."""
    import argparse
    import time

    from .config import Settings
    from .graphiti import GraphitiClient

    parser = argparse.ArgumentParser(
        prog="mcp-server-casebook-projector",
        description="Deliver pending case events to Graphiti (CASEBOOK_GRAPHITI_URL). --rebuild replays the whole "
        "record into an empty graph.",
    )
    parser.add_argument("--once", action="store_true", help="deliver what is pending and exit")
    parser.add_argument("--interval", type=float, default=10.0, help="seconds between polls (default 10)")
    parser.add_argument("--rebuild", action="store_true", help="mark every event pending again first")
    args = parser.parse_args()
    settings = Settings.from_env()
    if not settings.graphiti_url:
        parser.error("CASEBOOK_GRAPHITI_URL is not set")
    store = Store(settings.db_path, settings.org, settings.max_text)
    client = GraphitiClient(settings.graphiti_url)
    if args.rebuild:
        print(f"{store.reset_projection()} events marked pending")
    while True:
        delivered, remaining = project_pending(store, client)
        if args.once and (remaining == 0 or delivered == 0):
            print(f"delivered {delivered}, left {remaining}")
            raise SystemExit(1 if remaining else 0)
        if delivered == 0:
            time.sleep(args.interval)


if __name__ == "__main__":
    main()
