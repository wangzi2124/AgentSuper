from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.v2 import agents


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(agents.router)
    return TestClient(app)


@pytest.mark.asyncio
async def test_remove_agent_returns_bad_request_for_invalid_id(monkeypatch):
    monkeypatch.setattr(agents, "get_context", lambda request: SimpleNamespace(sessions={}))

    def reject_invalid_id(name, *, workspace, scope):
        raise ValueError("agent id must contain valid slash-separated path segments")

    monkeypatch.setattr(agents, "delete_agent", reject_invalid_id)

    with pytest.raises(HTTPException) as exc:
        await agents.remove_agent(SimpleNamespace(), "../outside")

    assert exc.value.status_code == 400
    assert "valid slash-separated path segments" in exc.value.detail


def test_remove_nested_agent_id_route(monkeypatch):
    monkeypatch.setattr(agents, "get_context", lambda request: SimpleNamespace(sessions={}))
    deleted = []
    monkeypatch.setattr(
        agents,
        "delete_agent",
        lambda name, *, workspace, scope: deleted.append((name, workspace, scope)) or True,
    )

    response = _client().delete("/v2/agents/team%2Freview?scope=global")

    assert response.status_code == 200
    assert deleted == [("team/review", None, "global")]
