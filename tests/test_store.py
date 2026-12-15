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


@pytest.mark.parametrize("raw,secret", [
    ("Authorization: Bearer abcdef123456", "abcdef123456"),
    ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
    ("DB_PASSWORD=hunter2", "hunter2"),
    ("MYSQL_ROOT_PASSWORD: s3cr3tvalue", "s3cr3tvalue"),
    ("x-api-token = abc123xyz", "abc123xyz"),
    ('"client_secret": "topsecretvalue"', "topsecretvalue"),
    ("key AKIAIOSFODNN7EXAMPLE used", "AKIAIOSFODNN7EXAMPLE"),
    ("github_pat_11ABCDEFG0123456789_abcdefghijklmnop", "11ABCDEFG0123456789"),
    ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.sig123", "eyJzdWIiOiIxMjM0NTY3ODkwIn0"),
    ("https://:tokenonly@example.com/x", "tokenonly"),
])
def test_redaction_formats(raw, secret):
    assert secret not in redact(raw)


@pytest.mark.parametrize("raw,secret", [
    ("Authorization: ApiKey k1k2k3k4k5", "k1k2k3k4k5"),
    ("Authorization: Negotiate YIIabcdef", "YIIabcdef"),
    ("Proxy-Authorization: NTLM TlRMTVNTUAAB", "TlRMTVNTUAAB"),
    ("Authorization: AWS4-HMAC-SHA256 Credential=AKIA/20250101, Signature=abcd1234", "abcd1234"),
])
def test_authorization_header_any_scheme(raw, secret):
    assert secret not in redact(raw)


def test_redaction_is_linear_on_hostile_input():
    import time

    start = time.monotonic()
    redact("a" * 200_000 + "token")
    redact("-" * 100_000 + "=" + "x" * 100_000)
    assert time.monotonic() - start < 1.0


def test_action_state_machine(store):
    case = _case(store)
    act = store.record_action(case["id"], description="d", requires_approval=True, actor="a")
    store.approve_action(act["id"], actor="boss")
    store.update_action(act["id"], status="executed", result="done", actor="a")
    with pytest.raises(Exception, match="cannot change"):
        store.update_action(act["id"], status="cancelled", result=None, actor="a")
    second = store.record_action(case["id"], description="e", requires_approval=True, actor="a")
    store.approve_action(second["id"], actor="boss")
    store.update_action(second["id"], status="proposed", result=None, actor="a")
    with pytest.raises(Exception, match="supervisor"):
        store.update_action(second["id"], status="executed", result=None, actor="a")


@pytest.mark.parametrize("raw,secret", [
    ("env: DB_PASSWORD=x9y8z7", "x9y8z7"),
    ('cmd="PASSWORD=x9y8z7"', "x9y8z7"),
    ("https://h/?api_key=x9y8z7", "x9y8z7"),
    ('Authorization: "Basic x9y8z7"', "x9y8z7"),
    ("Authorization: 'ApiKey x9y8z7'", "x9y8z7"),
    ('token="line one\nx9y8z7 line two"', "x9y8z7"),
    ('password="unterminated x9y8z7', "x9y8z7"),
])
def test_redaction_nested_and_quoted(raw, secret):
    assert secret not in redact(raw)


def test_redaction_keeps_non_secret_values():
    assert redact("host=router1 status: down") == "host=router1 status: down"


def test_redaction_many_open_quotes_is_fast():
    import time

    start = time.monotonic()
    redact('password="' * 6000)
    assert time.monotonic() - start < 1.0


@pytest.mark.parametrize("raw,secret", [
    ('token="a\\"x9y8z7"', "x9y8z7"),
    ("password='it\\'s x9y8z7'", "x9y8z7"),
    ('password="open\npassword="x9y8z7"', "x9y8z7"),
    ('Authorization: "unterminated\npassword="x9y8z7"', "x9y8z7"),
    ('secret="line1\nline2" then api_key=x9y8z7', "x9y8z7"),
    ('Authorization: "Basic a\\"x9y8z7"', "x9y8z7"),
])
def test_redaction_escapes_and_desync(raw, secret):
    assert secret not in redact(raw)


@pytest.mark.parametrize("raw", [
    "X-Authorization: Basic x9y8z7", "headers.authorization: Basic x9y8z7",
    "-Authorization: Basic x9y8z7", "HTTP_AUTHORIZATION=Basic x9y8z7",
])
def test_authorization_name_suffix(raw):
    assert "x9y8z7" not in redact(raw)


@pytest.mark.parametrize("raw", ["auth=" * 12800, "Authorization:" * 4500, 'auth="' * 10000, "token='" * 9000])
def test_redaction_pathological_inputs_are_fast(raw):
    import time

    start = time.monotonic()
    redact(raw)
    assert time.monotonic() - start < 1.0


def test_redact_data_is_bounded():
    from mcp_server_casebook.redact import redact_data

    big = {f"k{i}": "v" for i in range(5000)}
    assert len(redact_data(big)) == 200
    nested = cur = {}
    for _ in range(50):
        cur["a"] = {}
        cur = cur["a"]
    assert "[REDACTED]" in str(redact_data(nested))


def test_redaction_nested_assignment_in_unquoted_value():
    assert "x9y8z7" not in redact("a=b Authorization: Basic x9y8z7")
    assert "x9y8z7" not in redact("token=abc'password=x9y8z7'")


def test_redact_data_scrubs_keys():
    from mcp_server_casebook.redact import redact_data

    out = redact_data({"Authorization: Bearer abcdef123456": 1, "note": {"password=hunter22": "x"}})
    assert "abcdef123456" not in str(out) and "hunter22" not in str(out)
    collide = redact_data({"password=aaaaaa": 1, "password=bbbbbb": 2})
    assert len(collide) == 2
