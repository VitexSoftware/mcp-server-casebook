from mcp_server_casebook.projector import project_pending
from mcp_server_casebook.redact import redact
from mcp_server_casebook.store import NotFound, Store

import pytest


def _case(store, title="t"):
    return store.open_case(profile="ci-build", kind="build-failure", domain="vitex-builds", title=title,
                           description="", actor="a", external_refs=[])[0]


class Sink:
    def __init__(self, fail_at=None):
        self.seen, self.fail_at = [], fail_at

    def deliver(self, event):
        if self.fail_at is not None and len(self.seen) == self.fail_at:
            raise RuntimeError("graph down")
        self.seen.append(event["event_id"])


def test_every_write_emits_an_event(store):
    case = _case(store)
    store.record_observation(case["id"], source="s", summary="x", data=None, observed_at=None, actor="a")
    store.resolve_case(case["id"], root_cause="c", resolution="r", verification="verified", helpful_refs=[], expected_version=None, actor="a")
    assert [e["type"] for e in store.pending_events()] == ["case.created", "observation.recorded", "case.resolved"]


def test_projector_stops_on_failure_and_resumes_without_duplicates(store):
    case = _case(store)
    store.record_observation(case["id"], source="s", summary="x", data=None, observed_at=None, actor="a")
    flaky = Sink(fail_at=1)
    assert project_pending(store, flaky) == (1, 1)
    healthy = Sink()
    assert project_pending(store, healthy) == (1, 0)
    assert len(set(flaky.seen + healthy.seen)) == 2


def test_rebuild_replays_all_events(store):
    _case(store)
    project_pending(store, Sink())
    assert store.pending_events() == []
    assert store.reset_projection() == 1
    assert len(store.pending_events()) == 1


def test_org_isolation(tmp_path):
    db = str(tmp_path / "c.sqlite3")
    a, b = Store(db, "acme"), Store(db, "other")
    case = a.open_case(profile="ci-build", kind="build-failure", domain="acme-builds", title="t", description="", actor="x", external_refs=[])[0]
    with pytest.raises(NotFound):
        b.get_case(case["id"])


def test_redact_keeps_normal_text():
    assert redact("Zabbix trigger fired on host-1, loss 100%") == "Zabbix trigger fired on host-1, loss 100%"
    assert "hunter2" not in redact("login with password=hunter2")
    assert "user:pw" not in redact("clone https://user:pw@example.com/repo")
