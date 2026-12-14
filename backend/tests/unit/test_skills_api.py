from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import skills as skills_api
from app.api.v2 import skills_catalog as skills_catalog_api
from app.skills.loader import SkillLoader


@pytest.mark.asyncio
async def test_list_skills_uses_owned_session_workspace_loader(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    source = workspace / ".agents" / "skills" / "project-skill"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text(
        "---\nname: project-skill\ndescription: Project workflow\n---\nbody",
        encoding="utf-8",
    )
    managed = SkillLoader(str(tmp_path / "managed"))
    session = SimpleNamespace(user_id="user-1")
    def load_workspace(_session_id):
        loader = SkillLoader(
            str(managed.skills_dir),
            create=False,
            extra_dirs=[str(workspace / ".agents" / "skills")],
        )
        loader.load_all()
        return loader

    platform = SimpleNamespace(
        sessions=SimpleNamespace(
            get=lambda session_id: session if session_id == "s1" else None
        ),
        skill_loader_for=load_workspace,
    )
    monkeypatch.setattr("app.deps.get_context", lambda _request: platform)

    result = await skills_api.list_skills(
        SimpleNamespace(), session_id="s1", x_user_id="user-1"
    )

    assert [skill["name"] for skill in result] == ["project-skill"]


@pytest.mark.asyncio
async def test_list_skills_rejects_other_users_session(monkeypatch):
    platform = SimpleNamespace(
        sessions=SimpleNamespace(get=lambda _session_id: SimpleNamespace(user_id="owner")),
        skill_loader_for=lambda _session_id: pytest.fail("must not load another user's workspace"),
    )
    monkeypatch.setattr("app.deps.get_context", lambda _request: platform)

    with pytest.raises(HTTPException) as exc:
        await skills_api.list_skills(
            SimpleNamespace(), session_id="s1", x_user_id="other-user"
        )

    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_skill_refresh_invalidates_platform_workspace_cache(monkeypatch, tmp_path):
    cache = {"workspace": object()}
    platform = SimpleNamespace(invalidate_skill_loader_cache=lambda: cache.clear())
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(platform=platform)))
    loader = SimpleNamespace(
        skills_dir=tmp_path / "managed",
        extra_dir_strings=lambda: [],
    )
    monkeypatch.setattr(skills_api.registry, "save_sources", lambda *_args: None)

    await skills_api._refresh(request, loader)

    assert cache == {}


@pytest.mark.asyncio
async def test_catalog_install_invalidates_platform_workspace_cache(monkeypatch, tmp_path):
    cache = {"workspace": object()}
    loader = SimpleNamespace(
        skills_dir=tmp_path / "managed",
        load_all=lambda: None,
    )
    platform = SimpleNamespace(
        skill_loader=loader,
        invalidate_skill_loader_cache=lambda: cache.clear(),
    )
    request = SimpleNamespace(json=lambda: None)

    async def read_json():
        return {"url": "https://example.test/catalog.json"}

    request.json = read_json
    monkeypatch.setattr(skills_catalog_api, "require_admin", lambda _request: None)
    monkeypatch.setattr(skills_catalog_api, "get_context", lambda _request: platform)
    monkeypatch.setattr(
        skills_catalog_api,
        "install_catalog",
        lambda *_args, **_kwargs: {"installed": ["a"]},
    )

    result = await skills_catalog_api.install_skill_catalog(request)

    assert result == {"installed": ["a"]}
    assert cache == {}
