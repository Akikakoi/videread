"""§13.1：模板填充与自包含检查用例（离线）。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from videread.config import get_settings
from videread.download import VideoMeta
from videread.errors import RenderError
from videread.render import (
    _CHROME_REQUIRED,
    OPTIONAL_PLACEHOLDERS,
    REQUIRED_PLACEHOLDERS,
    check_self_contained,
    context,
    render_report,
    report_is_complete,
    sourcemap_script,
    template_classes,
    template_for,
    timemap_script,
)
from videread.report import Outline
from videread.transcript import TranscriptUnit


def _ctx(**overrides: str) -> dict[str, str]:
    ctx = {
        "TITLE": "主标题",
        "SUBTITLE": "副标题",
        "LEAD": "导语一段话。",
        "ATTRIBUTION": "Bilibili ·《原片》<br><a href=\"https://example.com/v\">https://example.com/v</a>",
        "VIDEO_DESCRIPTION": "视频简介",
        "DOC_TITLE": "视频阅读报告",
        "DESC_TITLE": "视频简介",
        "SOURCES_TITLE": "来源与处理说明",
        "BODY": '<div data-source-units="u0001"><p>正文</p></div>',
        "SOURCES": "<p>来源与处理说明</p>",
    }
    ctx.update(overrides)
    return ctx


@pytest.mark.parametrize("mode", ["standard", "deep", "brief", "outline"])
def test_render_replaces_all_seven_placeholders(tmp_path: Path, mode: str):
    out = tmp_path / f"{mode}.html"
    render_report(template=template_for(mode), ctx=_ctx(), out=out)
    html = out.read_text(encoding="utf-8")
    assert "{{" not in html
    for value in ("主标题", "副标题", "导语一段话。", "<p>来源与处理说明</p>"):
        assert value in html


def test_render_allows_placeholder_like_text_in_body(tmp_path: Path):
    """正文里出现 `{{TITLE}}` 这类文本是内容，不是模板残留。"""
    out = tmp_path / "out.html"
    ctx = _ctx(BODY="<p>模板示例 {{TITLE}} 与 {{UNKNOWN_KEY}}</p>")
    render_report(template=template_for("standard"), ctx=ctx, out=out)
    assert "{{TITLE}}" in out.read_text(encoding="utf-8")


def test_report_is_complete_detects_truncated_html():
    assert report_is_complete("<html><body>报告</body></html>")
    assert not report_is_complete("<html><body>半截")
    assert not report_is_complete("")


def test_render_raises_on_missing_required_placeholder(tmp_path: Path):
    template = tmp_path / "broken.html"
    template.write_text("<h1>{{TITLE}}</h1>{{BODY}}", encoding="utf-8")
    with pytest.raises(RenderError) as excinfo:
        render_report(template=template, ctx=_ctx(), out=tmp_path / "out.html")
    message = str(excinfo.value)
    for name in ("LEAD", "ATTRIBUTION", "SOURCES"):
        assert name in message


def test_render_raises_on_leftover_placeholder(tmp_path: Path):
    template = tmp_path / "typo.html"
    body = "".join(
        f"{{{{{name}}}}}" for name in (*REQUIRED_PLACEHOLDERS, *_CHROME_REQUIRED)
    )
    template.write_text(body + "{{UNKNOWN}}", encoding="utf-8")
    with pytest.raises(RenderError) as excinfo:
        render_report(template=template, ctx=_ctx(), out=tmp_path / "out.html")
    assert "UNKNOWN" in str(excinfo.value)


def test_render_removes_empty_optional_blocks(tmp_path: Path):
    out = tmp_path / "empty.html"
    render_report(
        template=template_for("standard"),
        ctx=_ctx(SUBTITLE="", VIDEO_DESCRIPTION=""),
        out=out,
    )
    html = out.read_text(encoding="utf-8")
    for name in OPTIONAL_PLACEHOLDERS:
        assert f"{{{{{name}}}}}" not in html
    assert '<p class="subtitle">' not in html
    assert '<details class="meta-fold">' not in html


def test_render_does_not_escape_html_fragments(tmp_path: Path):
    out = tmp_path / "raw.html"
    render_report(template=template_for("standard"), ctx=_ctx(), out=out)
    assert 'data-source-units="u0001"' in out.read_text(encoding="utf-8")


def test_check_self_contained_flags_external_resources():
    assert check_self_contained('<link rel="stylesheet" href="https://cdn/a.css">')
    assert check_self_contained('<script src="https://cdn/a.js"></script>')
    assert check_self_contained('<img src="https://cdn/a.png">')
    assert check_self_contained('@import url("https://cdn/a.css");')
    fonts = check_self_contained(
        '<style>@font-face{font-family:x;src:url("https://cdn/a.woff2") format("woff2");}</style>'
    )
    assert any("字体" in item for item in fonts)
    assert check_self_contained('<p style="background:url(https://cdn/a.png)"></p>')


def test_check_self_contained_flags_protocol_relative_resources():
    assert check_self_contained('<img src="//cdn.example/a.png">')
    assert check_self_contained('@import url("//cdn.example/a.css");')
    assert check_self_contained('<p style="background:url(//cdn.example/a.png)"></p>')


def test_check_self_contained_allows_visible_video_link():
    html = '<p class="attribution">原视频：<a href="https://www.bilibili.com/video/BV1">链接</a></p>'
    assert check_self_contained(html) == []


@pytest.mark.parametrize("mode", ["standard", "deep", "brief", "outline"])
def test_shipped_templates_are_self_contained(mode: str):
    html = template_for(mode).read_text(encoding="utf-8")
    assert check_self_contained(html) == []


def test_template_classes_lists_defined_components():
    classes = template_classes(template_for("standard"))
    # 组件骨架里点名的关键 class 必须能提取到，否则会被当作自创 class 误剔除
    assert {"callout", "keyline", "steps", "bars", "bar-track", "bar-fill", "bar-value"} <= classes
    assert {"stats", "tiles", "stat-value", "stat-label", "report-body", "num"} <= classes
    # 模板未定义的 class 不应出现
    assert "bar-item" not in classes
    assert "comparison-item" not in classes


def test_template_classes_for_brief_template():
    classes = template_classes(template_for("brief"))
    assert {"brief-timeline", "brief-pair", "brief-table"} <= classes
    assert "comparison-item" not in classes

def test_template_classes_for_outline_template():
    classes = template_classes(template_for("outline"))
    # outline 模式唯一组件 .keyline 必须在模板里定义，否则会被当作自创 class 剔除
    assert "keyline" in classes
    assert "brief-timeline" not in classes
    assert "comparison-item" not in classes


def test_template_for_maps_new_modes():
    from videread.render import TEMPLATE_DIR

    assert template_for("deep") == TEMPLATE_DIR / "report.html"
    assert template_for("outline") == TEMPLATE_DIR / "outline-report.html"
    with pytest.raises(RenderError, match="deep / brief / outline"):
        template_for("epic")


# ----------------------------------------------------------------- 时间戳跳转


def _unit(index: int, start: float) -> TranscriptUnit:
    return TranscriptUnit(id=f"u{index:04d}", start=start, end=start + 5.0, text="正文")


def test_timemap_script_maps_unit_index_to_start():
    script = timemap_script([_unit(1, 0.0), _unit(2, 12.5)])

    assert script == "<script>window.__VTS=[0.0,12.5];</script>"


def test_timemap_script_empty_without_units():
    assert timemap_script([]) == ""


def test_timemap_script_leaves_gap_as_negative_one():
    script = timemap_script([_unit(1, 0.0), _unit(3, 20.0)])

    assert script == "<script>window.__VTS=[0.0,-1,20.0];</script>"


@pytest.mark.parametrize("bad_id", ["x0001", "u0000", "unit-1"])
def test_timemap_script_bails_out_on_unexpected_id(bad_id: str):
    units = [TranscriptUnit(id=bad_id, start=0.0, end=5.0, text="正文")]

    assert timemap_script(units) == "", "id 不符预期时宁可不注入，避免时间错位"


def test_sourcemap_script_only_includes_referenced_units():
    """证据胶囊只带正文实际引用的原话，缺号 / 未引用单元不塞进报告。"""
    script = sourcemap_script(
        [
            '<div data-source-units="u0001,u9999">核心判断</div>',
            '<p data-source-units="u0002">另一句</p>',
            "<p>无来源属性</p>",
        ],
        [_unit(1, 0.0), _unit(2, 12.5)],
    )
    match = re.search(r"window\.__VTSRC=(\{.*\});", script)
    assert match is not None
    assert json.loads(match.group(1)) == {
        "u0001": {"t": 0.0, "s": "正文"},
        "u0002": {"t": 12.5, "s": "正文"},
    }


def test_sourcemap_script_empty_without_references():
    units = [_unit(1, 0.0)]
    assert sourcemap_script([], units) == ""
    assert sourcemap_script(["<p>正文</p>"], units) == ""


@pytest.mark.parametrize("mode", ["standard", "deep", "brief", "outline"])
def test_templates_expose_timemap_hook(mode: str):
    template = template_for(mode)
    text = template.read_text(encoding="utf-8")

    assert "{{TIMEMAP}}" in text
    assert "{{SOURCEMAP}}" in text
    assert "ts-jump" in template_classes(template), "跳转胶囊的 class 必须是模板已定义的"
    assert "TIMEMAP" in OPTIONAL_PLACEHOLDERS
    assert "SOURCEMAP" in OPTIONAL_PLACEHOLDERS


def test_context_escapes_outline_text_fields():
    """大纲标题 / 副标题 / 导语是纯文本，注入模板前必须转义。"""
    meta = VideoMeta(
        bvid="local",
        title="示例",
        uploader="",
        duration=10.0,
        url="file:///tmp/x.m4a",
    )
    outline = Outline(
        title="<script>alert(1)</script>",
        subtitle="<b>副标题</b>",
        lead="<img src=x onerror=alert(2)>",
        profile="argument",
        sections=[],
    )

    ctx = context(
        meta,
        outline,
        [],
        [],
        get_settings(),
        mode="standard",
        subtitle_first=False,
    )

    assert "<script>" not in ctx["TITLE"] and "&lt;script&gt;" in ctx["TITLE"]
    assert "<b>" not in ctx["SUBTITLE"] and "&lt;b&gt;" in ctx["SUBTITLE"]
    assert "<img" not in ctx["LEAD"] and "&lt;img" in ctx["LEAD"]


def test_context_escapes_meta_fields_and_neutralizes_unsafe_url():
    """平台元信息同样不可信：标题 / UP 主 / URL 注入 HTML 时必须转义或降级。"""
    meta = VideoMeta(
        bvid="local",
        title='<img src=x onerror="alert(1)">',
        uploader="<script>alert(2)</script>",
        duration=10.0,
        url="javascript:alert(3)",
        description="<script>alert(4)</script>",
    )
    outline = Outline(title="标题", subtitle="", lead="导语", profile="argument", sections=[])
    units = [_unit(1, 0.0)]

    ctx = context(
        meta,
        outline,
        ['<div data-source-units="u0001"><p>正文</p></div>'],
        units,
        get_settings(),
        mode="standard",
        subtitle_first=False,
    )

    assert "<img" not in ctx["ATTRIBUTION"] and "&lt;img" in ctx["ATTRIBUTION"]
    assert "<script>" not in ctx["ATTRIBUTION"] and "&lt;script&gt;" in ctx["ATTRIBUTION"]
    assert 'href="javascript:' not in ctx["ATTRIBUTION"]
    assert "javascript:alert(3)" in ctx["ATTRIBUTION"], "降级为纯文本展示，不生成可点击链接"
    assert "<script>" not in ctx["VIDEO_DESCRIPTION"] and "&lt;script&gt;" in ctx["VIDEO_DESCRIPTION"]
    assert "<script>alert" not in ctx["SOURCES"]
    assert 'href="javascript:' not in ctx["SOURCES"]


def test_video_link_allows_https_and_file_urls():
    meta = VideoMeta(
        bvid="local",
        title="标题",
        uploader="",
        duration=10.0,
        url="file:///tmp/demo.m4a",
    )
    outline = Outline(title="标题", subtitle="", lead="导语", profile="argument", sections=[])
    ctx = context(
        meta,
        outline,
        [],
        [],
        get_settings(),
        mode="standard",
        subtitle_first=False,
    )
    assert 'href="file:///tmp/demo.m4a"' in ctx["ATTRIBUTION"]

    meta_https = VideoMeta(
        bvid="BV1xx411c7mD",
        title="标题",
        uploader="UP",
        duration=10.0,
        url="https://www.bilibili.com/video/BV1xx411c7mD",
    )
    ctx_https = context(
        meta_https,
        outline,
        [],
        [],
        get_settings(),
        mode="standard",
        subtitle_first=False,
    )
    assert 'href="https://www.bilibili.com/video/BV1xx411c7mD"' in ctx_https["ATTRIBUTION"]
