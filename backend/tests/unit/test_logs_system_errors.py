from types import SimpleNamespace

from app.api import logs as logs_api
from observability.chainlog.store import ChainLogStore


def test_system_errors_uses_level_set_keyword_and_pagination(monkeypatch):
    calls = []
    page = {
        "entries": [{"id": "3", "ts": 3}, {"id": "1", "ts": 2}],
        "total": 42,
        "offset": 20,
        "limit": 2,
    }

    class FakeStore:
        def list_entries(self, **kwargs):
            calls.append(kwargs)
            return page

    monkeypatch.setattr(logs_api, "_store", lambda: FakeStore())
    request = SimpleNamespace(
        state=SimpleNamespace(user_id="u1"),
        headers={},
        client=SimpleNamespace(host="example.com"),
    )

    result = logs_api.system_errors(request, keyword="boom", offset=20, limit=2)

    assert result["code"] == 0
    assert result["data"] == page
    assert len(calls) == 1
    assert calls[0]["stage"] == "system"
    assert calls[0]["levels"] == ("ERROR", "CRITICAL")
    assert calls[0]["keyword"] == "boom"
    assert calls[0]["order"] == "desc"
    assert calls[0]["offset"] == 20
    assert calls[0]["limit"] == 2
    assert calls[0]["user_id"] == "u1"


def test_chain_log_store_filters_multiple_levels():
    where, params = ChainLogStore()._build_filters(
        trace_id="", session_id="", level="", stage="system", component="",
        agent_id="", keyword="", since=None, until=None,
        levels=("ERROR", "CRITICAL"),
    )
    assert "level IN (?,?)" in where
    assert params[:2] == ("ERROR", "CRITICAL")
