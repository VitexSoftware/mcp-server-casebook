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
