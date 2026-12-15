"""L1 单元测试：压缩原语（估算 / 序列化 / 模板）。"""

from cognition.compressor import (
    COMPRESSION_SUMMARY_HEADINGS,
    build_compress_prompt,
    build_fallback_summary,
    compression_summary_errors,
    estimate_tokens,
    normalize_compression_summary,
    serialize_messages,
)


def test_estimate_tokens_cjk_weighted():
    assert estimate_tokens("你好世界") >= 6  # 4 CJK × 1.5
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") < estimate_tokens("你好世界")


def test_serialize_truncates_tool_output():
    from langchain_core.messages import ToolMessage

    long = "x" * 5000
    msg = ToolMessage(content=long, tool_call_id="t1")
    out = serialize_messages([msg])
    assert len(out) < 3000  # 2000 截断 + 前缀


def test_serialize_strips_media_payload():
    from langchain_core.messages import HumanMessage

    msg = HumanMessage(
        content=[
            {"type": "text", "text": "看图"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 5000}},
        ]
    )
    out = serialize_messages([msg])
    assert "data:image/png" not in out
    assert "[图片]" in out


def test_build_compress_prompt_has_self_check():
    prompt = build_compress_prompt("旧摘要", "用户: 你好")
    assert "旧摘要" in prompt and "用户: 你好" in prompt
    heading_positions = [prompt.index(heading) for heading in COMPRESSION_SUMMARY_HEADINGS]
    assert heading_positions == sorted(heading_positions)


def test_fallback_summary_matches_prompt_template_and_preserves_previous_summary():
    from langchain_core.messages import HumanMessage

    summary = build_fallback_summary(
        [HumanMessage(content="修复 C:\\tool\\app.py，端口 8080")],
        "旧摘要\n保留原始要求",
    )

    assert compression_summary_errors(summary) == []
    assert "> 旧摘要" in summary
    assert "修复 C:\\tool\\app.py" in summary
    assert "C:\\tool\\app.py" in summary
    assert "8080" in summary


def test_malformed_model_summary_uses_valid_deterministic_fallback():
    from langchain_core.messages import HumanMessage

    fallback = normalize_compression_summary(
        "摘要：缺少模板标题",
        [HumanMessage(content="需要保留 /opt/app/config.yaml")],
    )

    assert compression_summary_errors(fallback) == []
    assert "/opt/app/config.yaml" in fallback


def test_precision_backfill_stays_inside_canonical_markdown_sections():
    from langchain_core.messages import HumanMessage

    summary = normalize_compression_summary(
        build_fallback_summary([]),
        [HumanMessage(content="保留端口 9090")],
    )

    assert compression_summary_errors(summary) == []
    assert "- 精确值：9090" in summary
