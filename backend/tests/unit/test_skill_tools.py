"""L1 单元测试：技能只在 `/技能名` 时注入，不注册模型工具或清单。"""

from app.skills.loader import SkillLoader
from app.skills.slash import apply_slash_skill, parse_slash_command
import pytest


class _Skill:
    def __init__(self, name, description="", enabled=True, dmi=False):
        self.name = name
        self.description = description
        self.enabled = enabled
        self.disable_model_invocation = dmi


class _Loader:
    def __init__(self, skills, bodies=None):
        self._skills = {s.name: s for s in skills}
        self._bodies = bodies or {}

    def list(self):
        return list(self._skills.values())

    def get(self, name):
        return self._skills.get(name)

    def get_skill_body(self, name):
        return self._bodies.get(name)


# ── 斜杠命令 ──────────────────────────────────────────────────────────────

def test_parse_slash_command():
    assert parse_slash_command("/docx 帮我改文档") == "docx"
    assert parse_slash_command("  /novel-writing") == "novel-writing"
    assert parse_slash_command("/skill.v1 执行") == "skill.v1"
    assert parse_slash_command("你好") is None
    assert parse_slash_command("/etc/hosts 是什么") == "etc/hosts"


def test_empty_description_toggle_keeps_frontmatter_and_disabled_state(tmp_path):
    loader = SkillLoader(str(tmp_path / "skills"))
    loader.create_skill("docx", content="DOCX BODY")

    loader.toggle("docx", False)
    loader.load_all()

    assert loader.get("docx").enabled is False
    assert loader.get_skill_body("docx").strip() == "DOCX BODY"


def test_frontmatter_delimiters_inside_values_are_not_boundaries():
    from app.skills.loader import _split_frontmatter

    metadata, body = _split_frontmatter(
        '---\nname: docx\ndescription: "Need --- in this description"\n---\n\nbody\n---\nend\n'
    )

    assert metadata["description"] == "Need --- in this description"
    assert body == "body\n---\nend\n"


def test_skill_name_validation_matches_slash_invocation():
    from app.skills.loader import _validate_name

    assert _validate_name("skill.v1") == "skill.v1"
    with pytest.raises(ValueError, match="技能名仅支持"):
        _validate_name("skill name")
    with pytest.raises(ValueError, match="非法技能名"):
        _validate_name("..")


def test_slash_injects_skill_body_and_strips_prefix():
    loader = _Loader([_Skill("docx", "编辑文档")], {"docx": "# DOCX 技能\n步骤 1"})
    out, name = apply_slash_skill("/docx 把报告转成 PDF", loader)
    assert name == "docx"
    assert out.startswith("[技能指令：docx]")
    assert "# DOCX 技能" in out
    assert "把报告转成 PDF" in out
    assert "/docx" not in out


def test_slash_empty_remainder_adds_hint():
    loader = _Loader([_Skill("docx")], {"docx": "body"})
    out, name = apply_slash_skill("/docx", loader)
    assert name == "docx" and "确认必要信息" in out


def test_slash_unknown_or_disabled_leaves_message_untouched():
    loader = _Loader([_Skill("off", enabled=False)], {"off": "body"})
    for msg in ("/nope 帮我", "/off 帮我", "/etc/hosts 是什么", "普通消息"):
        out, name = apply_slash_skill(msg, loader)
        assert out == msg and name is None


def test_build_context_does_not_register_skill_tools(tmp_path):
    """接线回归：技能不得进入主图工具表，只能由斜杠显式注入。"""
    from app.deps import build_context

    class _Model:
        tier = "fake"

        async def ainvoke(self, *_a, **_k):  # pragma: no cover
            raise AssertionError("not called during graph build")

    loader = _Loader([_Skill("docx", "编辑文档")], {"docx": "body"})
    ctx = build_context(model=_Model(), skill_loader=loader)
    assert not [n for n in ctx.registry.names() if n.startswith("load_skill_")]
    assert ctx.skill_loader is loader


def test_skills_load_from_disk(tmp_path):
    """真实磁盘技能源可被加载（外部源目录含 <name>/SKILL.md）。"""
    source = tmp_path / "repo"
    (source / "docx").mkdir(parents=True)
    (source / "docx" / "SKILL.md").write_text(
        "---\nname: docx\ndescription: 编辑文档\n---\nbody", encoding="utf-8"
    )
    loader = SkillLoader(str(tmp_path / "skills"), create=True, extra_dirs=[str(source)])
    loader.load_all()
    assert loader.get("docx") is not None


def test_direct_skill_at_prefix():
    loader = _Loader([_Skill('docx')], {'docx': 'DOCX BODY'})
    out, name = apply_slash_skill('@docx fix this', loader)
    assert name == 'docx'
    assert 'DOCX BODY' in out and 'fix this' in out


def test_discovery_merge_dedupes(tmp_path):
    from app.skills.discovery import merge_dirs
    d = tmp_path / 'skills'
    d.mkdir()
    assert merge_dirs([str(d)], [str(d)]) == [str(d)]


def test_toggle_persistence_failure_restores_state_and_raises(tmp_path, monkeypatch):
    loader = SkillLoader(str(tmp_path / "skills"))
    skill = loader.create_skill("docx", enabled=True)

    def fail(_skill):
        raise OSError("read-only")

    monkeypatch.setattr(loader, "_save_skill_file", fail)

    with pytest.raises(OSError, match="read-only"):
        loader.toggle("docx", False)

    assert loader.get("docx") is skill
    assert skill.enabled is True


def test_workspace_skill_loader_cache_invalidates_after_skill_changes(tmp_path):
    from types import SimpleNamespace

    from app.deps import PlatformContext

    managed = SkillLoader(str(tmp_path / "managed"))
    managed.create_skill("docx", description="Document workflow", content="body")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = SimpleNamespace(
        skill_loader=managed,
        session_workspace=lambda _session_id: str(workspace),
    )

    cached = PlatformContext.skill_loader_for(ctx, "s1")
    managed.toggle("docx", False)
    managed.create_skill("new-skill", description="New workflow", content="new body")
    assert cached.get("docx").enabled is True
    assert cached.get("new-skill") is None

    PlatformContext.invalidate_skill_loader_cache(ctx)
    refreshed = PlatformContext.skill_loader_for(ctx, "s1")
    assert refreshed is not cached
    assert refreshed.get("docx").enabled is False
    assert refreshed.get("new-skill") is not None
