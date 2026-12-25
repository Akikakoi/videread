"""LLM 提示词黄金快照与槽位完整性用例（离线）。

提示词本身决定了 LLM 输出契约（JSON schema、HTML 组件、data-source-units、
禁用句式），只靠代码行覆盖率发现不了「改坏了一句提示词」。快照把实际发给
模型的 system / user 文本固化下来供评审 diff。

有意调整提示词时执行：
    VIDEREAD_UPDATE_GOLDENS=1 pytest tests/test_prompts_golden.py
并在提交前核对 ``tests/fixtures/prompts/`` 下的文本 diff。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from videread.download import VideoMeta
from videread.report import prompts
from videread.report.outline import meta_summary
from videread.transcript import TranscriptUnit, units_to_markdown

GOLDEN_DIR = Path(__file__).resolve().parent / "fixtures" / "prompts"

# prompts.fill 支持的全部槽位名；填充后不允许残留任何一个
_NAMED_SLOT = re.compile(
    r"\{(?:language_rule|length_rule|meta|transcript_md|error|raw|heading|intent"
    r"|time_range|section_units_md|component_list|question|context_md|lang_name)\}"
)

_META = VideoMeta(
    bvid="BV1xx411c7mD",
    title="示例视频：从机制到结论",
    uploader="示例UP主",
    duration=180.0,
    url="https://www.bilibili.com/video/BV1xx411c7mD",
    description="这是一段用于提示词快照的视频简介。",
)
_UNITS = [
    TranscriptUnit(id="u0001", start=0.0, end=12.5, text="第一块机制是缓存分层。", source="subtitle"),
    TranscriptUnit(id="u0002", start=12.5, end=24.0, text="命中率大约提升 30%。", source="subtitle"),
]


def _outline_system(lang: str) -> str:
    return prompts.OUTLINE_SYSTEM.replace("{language_rule}", prompts.language_rule(lang))


def _writer_user(mode: str) -> str:
    return prompts.fill(
        prompts.WRITER_USER,
        heading="缓存分层如何降低时延",
        intent="解释 L1/L2/L3 三层缓存的职责与命中顺序",
        time_range="00:00-00:24",
        section_units_md=units_to_markdown(_UNITS),
        component_list=prompts.components_for(mode),
    )


def _all_prompts() -> dict[str, str]:
    return {
        "outline_system_zh": _outline_system("zh"),
        "outline_system_en": _outline_system("en"),
        "outline_user": prompts.fill(
            prompts.OUTLINE_USER,
            meta=meta_summary(_META),
            transcript_md=units_to_markdown(_UNITS),
        ),
        "outline_repair_user": prompts.fill(
            prompts.OUTLINE_REPAIR_USER,
            error="LLM 输出不是合法 JSON：Expecting value: line 1 column 1",
            raw='{"title": "截断的',
        ),
        "writer_system_standard_zh": prompts.writer_system("standard", "zh"),
        "writer_system_brief_zh": prompts.writer_system("brief", "zh"),
        "writer_system_outline_zh": prompts.writer_system("outline", "zh"),
        "writer_system_deep_en": prompts.writer_system("deep", "en"),
        "writer_user_standard": _writer_user("standard"),
        "writer_user_brief": _writer_user("brief"),
        "writer_user_outline": _writer_user("outline"),
        "qa_system_zh": prompts.qa_system("zh"),
        "qa_system_en": prompts.qa_system("en"),
        "qa_user": prompts.fill(
            prompts.QA_USER,
            question="三层缓存的命中率提升了多少？",
            context_md=units_to_markdown(_UNITS),
        ),
    }


@pytest.mark.parametrize("name", sorted(_all_prompts()))
def test_prompt_matches_golden_snapshot(name: str) -> None:
    text = _all_prompts()[name]
    golden = GOLDEN_DIR / f"{name}.txt"
    if os.environ.get("VIDEREAD_UPDATE_GOLDENS") == "1":
        GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
        golden.write_text(text + "\n", encoding="utf-8", newline="\n")

    assert golden.is_file(), f"缺少提示词快照：{golden}（可用 VIDEREAD_UPDATE_GOLDENS=1 生成）"
    assert text + "\n" == golden.read_text(encoding="utf-8")


def test_filled_prompts_have_no_leftover_slots_and_keep_schema_braces():
    """槽位全部替换，同时提示词内的 JSON schema 字面花括号不能被破坏。"""
    for name, text in _all_prompts().items():
        assert not _NAMED_SLOT.search(text), f"{name} 残留未填槽位：{_NAMED_SLOT.search(text).group(0)}"  # type: ignore[union-attr]

    assert '{"title": str, "subtitle": str' in _all_prompts()["outline_system_zh"]
    assert '{"title": str, "subtitle": str' in _all_prompts()["outline_repair_user"]


def test_fill_ignores_values_containing_slot_like_text():
    """注入内容里若含 `{intent}` 这类字样，不应被二次替换污染（str.replace 语义固化）。"""
    filled = prompts.fill(prompts.WRITER_USER, heading="讨论 {intent} 字面量")
    assert "本节标题：讨论 {intent} 字面量" in filled
