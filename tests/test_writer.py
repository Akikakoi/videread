"""§13.1 / §7.4：分节片段清洗与 Brief 字数用例（离线）。"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from videread.config import get_settings
from videread.report import writer
from videread.report.outline import Outline, OutlineSection
from videread.report.writer import (
    BRIEF_HARD_MAX,
    BRIEF_TARGET_MAX,
    BRIEF_TARGET_MIN,
    assemble_section,
    brief_hard_max,
    check_brief_length,
    existing_sections,
    sanitize_section_html,
    write_sections,
)
from videread.transcript import TranscriptUnit

_SECTION = OutlineSection(
    id="s1",
    heading="预热的作用",
    time_range="00:00-00:12",
    intent="讲清预热与冷启动延迟的关系",
    source_ids=["u0001"],
)


def test_sanitize_drops_out_of_range_source_ids():
    cleaned, violations = sanitize_section_html(
        '<div data-source-units="u0001,u0002">核心判断</div>', {"u0001"}
    )
    assert 'data-source-units="u0001"' in cleaned
    assert "u0002" not in cleaned
    assert violations == ["越界 source id 已剔除：u0002"]


def test_sanitize_removes_empty_source_attribute():
    cleaned, _ = sanitize_section_html(
        '<div data-source-units="u9999">核心判断</div>', {"u0001"}
    )
    assert "data-source-units" not in cleaned
    assert "核心判断" in cleaned


def test_sanitize_strips_script_style_and_structural_tags():
    raw = "<html><body><style>p{}</style><p>正文</p><script>1</script></body></html>"
    cleaned, violations = sanitize_section_html(raw, set())
    assert "<script" not in cleaned
    assert "<style" not in cleaned
    assert "<html" not in cleaned and "<body" not in cleaned
    assert cleaned == "<p>正文</p>"
    assert violations == [
        "包含 <script> / <style>，已移除",
        "包含 <html> / <body> / <head>，已移除",
    ]


def test_sanitize_strips_markdown_code_fence():
    cleaned, _ = sanitize_section_html("```html\n<p>正文</p>\n```", set())
    assert cleaned == "<p>正文</p>"


def test_check_brief_length_in_target_range():
    report = check_brief_length(["<p>" + "字" * ((BRIEF_TARGET_MIN + BRIEF_TARGET_MAX) // 2) + "</p>"])
    assert report.chars == (BRIEF_TARGET_MIN + BRIEF_TARGET_MAX) // 2
    assert report.issues == []
    assert not report.over_hard


def test_check_brief_length_flags_too_short_and_too_long():
    short = check_brief_length(["<p>" + "字" * (BRIEF_TARGET_MIN - 1) + "</p>"])
    assert short.issues and not short.over_hard

    long = check_brief_length(["<p>" + "字" * (BRIEF_TARGET_MAX + 1) + "</p>"])
    assert long.issues and not long.over_hard

    over = check_brief_length(["<p>" + "字" * (BRIEF_HARD_MAX + 1) + "</p>"])
    assert over.over_hard and over.issues


def test_assemble_section_standard_adds_num_and_time():
    html = assemble_section(_SECTION, 3, "<p>正文</p>", mode="standard")
    assert (
        '<h2><span class="num">3</span>预热的作用'
        '<span class="section-time">00:00-00:12</span></h2>' in html
    )
    assert html.endswith("<p>正文</p>")


def test_assemble_section_brief_has_plain_h2():
    html = assemble_section(_SECTION, 1, "<p>正文</p>", mode="brief")
    assert html.startswith("<h2>预热的作用</h2>")
    assert "num" not in html and "section-time" not in html


def test_sanitize_strips_markdown_markers():
    cleaned, violations = sanitize_section_html("<p>持续**三到十分钟**，属于__固定成本__。</p>", set())
    assert cleaned == "<p>持续三到十分钟，属于固定成本。</p>"
    assert violations == ["包含 Markdown 强调标记，已去除"]


def test_sanitize_strips_unknown_classes():
    cleaned, violations = sanitize_section_html(
        '<div class="callout comparison-item"><p>x</p></div>', set(), {"callout"}
    )
    assert cleaned == '<div class="callout"><p>x</p></div>'
    assert violations == ["未定义的 class 已剔除：comparison-item"]


def test_sanitize_drops_class_attribute_when_all_classes_unknown():
    cleaned, violations = sanitize_section_html(
        '<div class="bar-item"><p>x</p></div>', set(), {"bars"}
    )
    assert cleaned == "<div><p>x</p></div>"
    assert violations


def test_sanitize_keeps_classes_when_no_allowlist_given():
    cleaned, _ = sanitize_section_html('<div class="whatever">x</div>', set())
    assert 'class="whatever"' in cleaned


# ---------------------------------------------------- 禁用句式 / 引导语检测


def test_sanitize_flags_forbidden_style_variants_without_rewriting():
    """规则 7 的事后检测：各拆句变体都要报警，且只报警不改写。"""
    for text in (
        "<p>关键不是火药，而是弹头形状。</p>",
        "<p>差距并非速度，而是角度。</p>",
        "<p>问题不在于成本，而在于口径。</p>",
        # 消融实验实测的绕开变体
        "<p>关键不在火药，而在弹头形状。</p>",
    ):
        cleaned, violations = sanitize_section_html(text, set())
        assert cleaned == text  # 只报警，不动原文
        assert any("禁用句式" in item for item in violations)


def test_sanitize_flags_narration_voice():
    cleaned, violations = sanitize_section_html("<p>作者认为模型命中率很高。</p>", set())
    assert cleaned == "<p>作者认为模型命中率很高。</p>"
    assert any("旁观者引导语" in item for item in violations)


def test_sanitize_no_style_violation_for_plain_text():
    cleaned, violations = sanitize_section_html("<p>弹头形状决定毁伤机制。</p>", set())
    assert cleaned == "<p>弹头形状决定毁伤机制。</p>"
    assert violations == []


def test_write_sections_injects_heading_from_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """命中缓存的分节也要补上程序注入的 <h2>，且不应构造 LlmClient。"""

    class _NoLlm:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            raise AssertionError("命中缓存时不应构造 LlmClient")

    monkeypatch.setattr(writer, "LlmClient", _NoLlm)
    outline = Outline(
        title="t", subtitle="", lead="l", profile="mechanism", sections=[_SECTION]
    )
    (tmp_path / "sections").mkdir()
    (tmp_path / "sections" / "s1.html").write_text(
        '<div data-source-units="u0001"><p>正文</p></div>\n', encoding="utf-8"
    )

    parts = write_sections(outline, [], out_dir=tmp_path, mode="standard")

    assert len(parts) == 1
    assert '<h2><span class="num">1</span>预热的作用' in parts[0]
    assert "<p>正文</p>" in parts[0]
    # 落盘文件只存 LLM 片段，标题不写回缓存
    assert "<h2>" not in (tmp_path / "sections" / "s1.html").read_text(encoding="utf-8")


# ------------------------------------------------------------ 并发逐节写作


def _units() -> list[TranscriptUnit]:
    return [TranscriptUnit(id="u0001", start=0.0, end=10.0, text="正文", source="asr")]


def _outline(count: int) -> Outline:
    return Outline(
        title="t",
        subtitle="",
        lead="l",
        profile="mechanism",
        sections=[
            OutlineSection(
                id=f"s{i}",
                heading=f"第 {i} 章",
                time_range="00:00-00:10",
                intent="讲清机制",
                source_ids=["u0001"],
            )
            for i in range(1, count + 1)
        ],
    )


def test_write_sections_parallel_keeps_order_and_writes_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """并发只是加速，返回顺序必须仍与大纲一致，且每节都落盘。"""
    outline = _outline(4)
    guard = threading.Lock()
    active = {"now": 0, "peak": 0}

    class _FakeLlm:
        def __init__(self, _settings: object) -> None:
            pass

        def complete(self, **_kwargs: object) -> str:
            with guard:
                active["now"] += 1
                active["peak"] = max(active["peak"], active["now"])
            time.sleep(0.05)  # 给其他线程重叠的机会
            with guard:
                active["now"] -= 1
            return '<p data-source-units="u0001">正文</p>'

    monkeypatch.setattr(writer, "LlmClient", _FakeLlm)

    parts = write_sections(
        outline,
        _units(),
        out_dir=tmp_path,
        mode="standard",
        settings=get_settings(llm_write_concurrency=3),
    )

    assert len(parts) == 4
    for index in range(1, 5):
        assert f'<span class="num">{index}</span>第 {index} 章' in parts[index - 1]
        assert (tmp_path / "sections" / f"s{index}.html").is_file()
    assert active["peak"] >= 2, "并发没有生效"


def test_write_sections_keeps_successes_when_one_section_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """单节失败不应丢掉其他节的产物：已成功的节照样落盘，最后抛出该失败。"""
    outline = _outline(3)

    class _FlakyLlm:
        def __init__(self, _settings: object) -> None:
            pass

        def complete(self, *, user: str, **_kwargs: object) -> str:
            if "第 2 章" in user:
                raise RuntimeError("第 2 节炸了")
            return '<p data-source-units="u0001">正文</p>'

    monkeypatch.setattr(writer, "LlmClient", _FlakyLlm)

    with pytest.raises(RuntimeError, match="第 2 节炸了"):
        write_sections(
            outline,
            _units(),
            out_dir=tmp_path,
            mode="standard",
            settings=get_settings(llm_write_concurrency=3),
        )

    assert (tmp_path / "sections" / "s1.html").is_file()
    assert (tmp_path / "sections" / "s3.html").is_file()
    assert not (tmp_path / "sections" / "s2.html").exists()


# ------------------------------------------------------------ 新阅读模式


def test_writer_system_deep_and_outline_length_rules():
    """deep / outline 的字数规则要真正注入 system prompt。"""
    deep = writer.prompts.writer_system("deep")
    assert "700-1200" in deep
    outline = writer.prompts.writer_system("outline")
    assert "一句话核心要点" in outline
    assert "30-60 字" in outline


def test_components_for_outline_is_keyline_only():
    from videread.report import prompts

    assert ".keyline" in prompts.components_for("outline")
    assert "brief-timeline" not in prompts.components_for("outline")
    assert "callout" not in prompts.components_for("outline")


def test_assemble_section_outline_has_plain_h2():
    outline_section = OutlineSection(
        id="s1", heading="预热的作用", time_range="00:00-00:12",
        intent="讲清机制", source_ids=["u0001"],
    )
    html = assemble_section(outline_section, 1, "", mode="outline")
    assert html.startswith("<h2>预热的作用</h2>")
    assert "num" not in html and "section-time" not in html


def test_sanitize_strips_event_handlers_and_javascript_urls():
    """模型输出被提示注入时，不能在 localhost 同源页面里执行脚本。"""
    raw = (
        '<div data-source-units="u0001">'
        '<img src="x" onerror="alert(1)">'
        '<a href="javascript:alert(2)">链接</a>'
        "</div>"
    )

    cleaned, violations = sanitize_section_html(raw, {"u0001"}, set())

    assert cleaned == (
        '<div data-source-units="u0001"><img src="x"><a>链接</a></div>'
    )
    assert violations == [
        "包含事件属性（on*），已移除",
        "包含 javascript: / data:text/html 链接，已移除",
    ]


def test_sanitize_strips_interactive_tags_but_keeps_svg():
    raw = (
        '<div data-source-units="u0001">'
        '<iframe src="https://example.com"></iframe>'
        '<form><input value="x"></form>'
        '<svg viewBox="0 0 10 10"><circle cx="5" cy="5" r="4"></circle></svg>'
        "<p>正文</p></div>"
    )

    cleaned, violations = sanitize_section_html(raw, {"u0001"}, set())

    assert cleaned == (
        '<div data-source-units="u0001"><svg viewBox="0 0 10 10">'
        '<circle cx="5" cy="5" r="4"></circle></svg><p>正文</p></div>'
    )
    assert violations == ["包含 iframe / form 等可交互标签，已移除"]


def test_assemble_section_escapes_heading():
    outline_section = OutlineSection(
        id="s1", heading="<b>标题</b>", time_range="", intent="", source_ids=["u0001"]
    )

    html = assemble_section(outline_section, 1, "<p>正文</p>")

    assert "&lt;b&gt;标题&lt;/b&gt;" in html
    assert "<b>标题</b>" not in html


def test_brief_limits_switch_by_language_variant():
    assert brief_hard_max("zh") == 2400
    assert brief_hard_max(" zh-CN ") == 2400
    assert brief_hard_max("zh-hans") == 2400
    assert brief_hard_max("") == 2400
    assert brief_hard_max("en") == 1200
    assert brief_hard_max("EN-US") == 1200

    assert writer._norm_lang("  ZH-cn ") == "zh"
    assert writer._norm_lang("EN") == "en"


def test_check_brief_length_english_word_boundaries():
    at_min = check_brief_length(["<p>" + "word " * 800 + "</p>"], lang="en")
    assert at_min.chars == 800
    assert at_min.issues == [] and not at_min.over_hard and at_min.unit == "词"

    below = check_brief_length(["<p>" + "word " * 799 + "</p>"], lang="en")
    assert below.issues and not below.over_hard

    at_max = check_brief_length(["<p>" + "word " * 1100 + "</p>"], lang="en")
    assert at_max.issues == [] and not at_max.over_hard

    above = check_brief_length(["<p>" + "word " * 1101 + "</p>"], lang="en")
    assert above.issues and not above.over_hard

    at_hard = check_brief_length(["<p>" + "word " * 1200 + "</p>"], lang="en")
    assert at_hard.issues and not at_hard.over_hard

    over = check_brief_length(["<p>" + "word " * 1201 + "</p>"], lang="en")
    assert over.issues and over.over_hard


def test_sanitize_strips_js_url_and_handler_variants():
    raw = (
        '<div data-source-units="u0001">'
        "<span onclick=alert(1)>x</span>"
        "<a href='javascript:alert(2)'>y</a>"
        '<img src="data:text/html,<script>alert(3)</script>">'
        "</div>"
    )

    cleaned, violations = sanitize_section_html(raw, {"u0001"}, set())

    assert cleaned == '<div data-source-units="u0001"><span>x</span><a>y</a><img></div>'
    assert violations == [
        "包含 <script> / <style>，已移除",
        "包含事件属性（on*），已移除",
        "包含 javascript: / data:text/html 链接，已移除",
    ]


@pytest.mark.parametrize(
    ("raw", "expected", "violation"),
    [
        # 属性前没有空白（引号后直接跟 onerror）也必须剥掉
        ('<img src="x"onerror=alert(1)>', '<img src="x">', "包含事件属性（on*），已移除"),
        # 斜杠分隔的 SVG 事件属性
        ("<svg/onload=alert(1)>", "<svg>", "包含事件属性（on*），已移除"),
        # 嵌套标签在一次替换后会重组出 script，必须循环清洗
        (
            "<scr<script></script>ipt>alert(1)</script>",
            "",
            "包含 <script> / <style>，已移除",
        ),
        # HTML 实体 / 控制字符编码的 javascript: 协议
        (
            '<a href="java&#x09;script:alert(1)">x</a>',
            "<a>x</a>",
            "包含 javascript: / data:text/html 链接，已移除",
        ),
        (
            '<a href="&#106;avascript:alert(1)">x</a>',
            "<a>x</a>",
            "包含 javascript: / data:text/html 链接，已移除",
        ),
        # 协议相对地址与 https 外链图片：报告必须自包含
        (
            '<img src="//evil.example/x.png">',
            "<img>",
            "包含外部图片 / 媒体资源，已移除",
        ),
        (
            '<img src="https://evil.example/x.png">',
            "<img>",
            "包含外部图片 / 媒体资源，已移除",
        ),
        # base 会改变相对地址解析，整标签删除
        (
            '<base href="//evil.example/">',
            "",
            "包含 iframe / form 等可交互标签，已移除",
        ),
        # data:image/svg+xml 里的脚本同样不能留
        (
            '<img src="data:image/svg+xml,<svg onload=alert(1)>">',
            "<img>",
            "包含 javascript: / data:text/html 链接，已移除",
        ),
        # SVG 命名空间链接
        (
            '<svg><a xlink:href="javascript:alert(1)">x</a></svg>',
            "<svg><a>x</a></svg>",
            "包含 javascript: / data:text/html 链接，已移除",
        ),
        # 危险 style（url(javascript:)）删除属性
        (
            '<div style="background:url(javascript:alert(1))">x</div>',
            "<div>x</div>",
            "包含危险 style 属性，已移除",
        ),
        # SVG SMIL 动画可改写属性（如把 onload 设成脚本），静态报告不需要
        (
            '<svg><set attributeName="onload" to="alert(1)"></set></svg>',
            "<svg></svg>",
            "包含 iframe / form 等可交互标签，已移除",
        ),
    ],
)
def test_sanitize_blocks_regex_bypass_variants(raw: str, expected: str, violation: str):
    cleaned, violations = sanitize_section_html(raw, {"u0001"}, set())
    assert cleaned == expected
    assert violation in violations


def test_sanitize_keeps_safe_data_image_and_layout_style():
    raw = (
        '<div style="width:80%">'
        '<img src="data:image/png;base64,AAA" alt="图">'
        '<a href="https://example.com">链接</a></div>'
    )
    cleaned, violations = sanitize_section_html(raw, {"u0001"}, set())
    assert cleaned == raw
    assert violations == []


@pytest.mark.parametrize(
    "tag",
    ["iframe", "object", "embed", "form", "input", "button", "textarea", "select", "meta", "link"],
)
def test_sanitize_strips_each_interactive_tag(tag: str):
    raw = f'<div data-source-units="u0001"><{tag} data-x="1">内容</{tag}><p>保留</p></div>'

    cleaned, violations = sanitize_section_html(raw, {"u0001"}, set())

    assert f"<{tag}" not in cleaned and f"</{tag}>" not in cleaned
    assert "<p>保留</p>" in cleaned
    assert any("可交互标签" in item for item in violations)


def test_sanitize_normalizes_source_id_whitespace_and_reports_each_category():
    cleaned, violations = sanitize_section_html(
        '<div data-source-units=" u0001 , u0002, u0001 "><p>不是A而是B。并非C而是D。'
        "不在于E而在于F。不在G而在H。不是A而是B。</p></div>",
        {"u0001"},
        None,
    )

    assert '<div data-source-units="u0001,u0001"><p>' in cleaned
    assert violations == [
        "越界 source id 已剔除：u0002",
        "疑似禁用句式：「不是A而是」；「并非C而是」；「不在于E而在于」等",
    ]


def test_existing_sections_skips_missing_empty_and_foreign_files(tmp_path: Path):
    assert existing_sections(tmp_path) == {}

    sections = tmp_path / "sections"
    sections.mkdir()
    (sections / "s1.html").write_text("", encoding="utf-8")
    (sections / "notes.html").write_text("<p>外来的</p>", encoding="utf-8")
    (sections / "s2.html").write_text(
        "<!--videread:lang=zh-->\n<p>中文</p>\n", encoding="utf-8"
    )
    (sections / "s3.html").write_text("x", encoding="utf-8")
    (sections / "s4.html").write_text(
        "<!--videread:lang=en-->\n<p>English</p>\n", encoding="utf-8"
    )

    found_zh = existing_sections(tmp_path, "zh")
    found_en = existing_sections(tmp_path, "en")

    assert set(found_zh) == {"s2", "s3"}
    assert found_zh["s2"].strip() == "<p>中文</p>"
    assert found_zh["s3"] == "x"
    assert set(found_en) == {"s4"}
    assert found_en["s4"].strip() == "<p>English</p>"


def test_existing_sections_accepts_language_codes_with_underscore_or_digits(tmp_path: Path):
    """未收录语言代码原样透传：下划线与数字不能让正文缓存永远失效。"""
    sections = tmp_path / "sections"
    sections.mkdir()
    (sections / "s1.html").write_text(
        "<!--videread:lang=zh_hans-->\n<p>中文</p>\n", encoding="utf-8"
    )
    (sections / "s2.html").write_text(
        "<!--videread:lang=es-419-->\n<p>hola</p>\n", encoding="utf-8"
    )

    found = existing_sections(tmp_path, "zh_hans")
    assert set(found) == {"s1"}
    assert found["s1"].strip() == "<p>中文</p>"
    assert set(existing_sections(tmp_path, "es-419")) == {"s2"}


def test_write_sections_creates_nested_out_dir_and_falls_back_to_outline_lang(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    systems: list[str] = []

    class _FakeLlm:
        def __init__(self, _settings: object) -> None:
            pass

        def complete(self, *, system: str, **_kwargs: object) -> str:
            systems.append(system)
            return '<p data-source-units="u0001">中文正文</p>'

    monkeypatch.setattr(writer, "LlmClient", _FakeLlm)
    nested_out = tmp_path / "fresh" / "out"

    parts = write_sections(_outline(1), _units(), out_dir=nested_out)

    assert len(parts) == 1
    assert '<h2><span class="num">1</span>第 1 章' in parts[0]
    stored = (nested_out / "sections" / "s1.html").read_bytes()
    assert stored.startswith(b"<!--videread:lang=zh-->\n")
    assert b"\r\n" not in stored
    assert "300-700 字" in systems[0]
    assert "输出语言" not in systems[0]

    class _NoLlm:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            raise AssertionError("语言回落到 outline.lang 后应命中缓存")

    monkeypatch.setattr(writer, "LlmClient", _NoLlm)
    english_outline = Outline(
        title="t", subtitle="", lead="l", profile="mechanism", lang="en", sections=[_SECTION]
    )
    cache_dir = tmp_path / "cached" / "out" / "sections"
    cache_dir.mkdir(parents=True)
    (cache_dir / "s1.html").write_text(
        '<!--videread:lang=en-->\n<p data-source-units="u0001">body</p>\n', encoding="utf-8"
    )

    cached_parts = write_sections(
        english_outline, [], out_dir=tmp_path / "cached" / "out", lang=""
    )

    assert len(cached_parts) == 1
    assert "body" in cached_parts[0]
    assert '<span class="num">1</span>预热的作用' in cached_parts[0]
