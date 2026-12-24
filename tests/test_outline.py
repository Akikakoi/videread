"""§13.1：大纲校验用例（离线）。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from videread.config import get_settings
from videread.download import VideoMeta
from videread.errors import LlmError
from videread.report.outline import (
    OUTLINE_CONTEXT_BUDGET,
    Outline,
    OutlineSection,
    load,
    meta_summary,
    outline_transcript,
    plan_outline,
    validate,
    write,
)
from videread.transcript import TranscriptUnit, units_to_markdown


def _units() -> list[TranscriptUnit]:
    return [
        TranscriptUnit(id="u0001", start=0.0, end=10.0, text="a"),
        TranscriptUnit(id="u0002", start=10.0, end=20.0, text="b"),
        TranscriptUnit(id="u0003", start=65.0, end=75.0, text="c"),
    ]


def test_validate_drops_illegal_ids_and_renumbers_sections():
    data = {
        "title": "标题",
        "subtitle": "",
        "lead": "导语",
        "profile": "not-a-profile",
        "sections": [
            {
                "id": "x9",
                "heading": "第一节",
                "intent": "讲清 A",
                "time_range": "99:99-99:99",
                "source_ids": ["u0001", "u9999", "u0001"],
            },
            {
                "id": "x8",
                "heading": "第二节",
                "intent": "讲清 B",
                "time_range": "",
                "source_ids": ["u0003", "u0002"],
            },
            {"heading": "无有效来源", "source_ids": ["u9999"]},
        ],
    }

    outline = validate(data, _units())

    assert [section.id for section in outline.sections] == ["s1", "s2"]
    assert outline.sections[0].source_ids == ["u0001"]
    assert outline.sections[0].time_range == "00:00-00:10"
    assert outline.sections[1].source_ids == ["u0002", "u0003"]
    assert outline.sections[1].time_range == "00:10-01:15"
    assert outline.profile == "argument"


def test_validate_keeps_valid_profile():
    data = {
        "title": "标题",
        "lead": "导语",
        "profile": "mechanism",
        "sections": [{"heading": "一", "source_ids": ["u0001"]}],
    }
    assert validate(data, _units()).profile == "mechanism"


def test_validate_requires_title():
    with pytest.raises(LlmError, match="大纲缺少 title"):
        validate({"title": "", "sections": [{"source_ids": ["u0001"]}]}, _units())


def test_validate_requires_at_least_one_section_with_sources():
    with pytest.raises(LlmError, match="没有任何一节含有合法的 source_ids"):
        validate({"title": "标题", "sections": [{"source_ids": ["u9999"]}]}, _units())


def test_plan_outline_samples_long_transcript_within_budget():
    """超长转写按时间抽样后再送模型，避免 2 小时视频直接撑爆上下文。"""
    units = [
        TranscriptUnit(
            id=f"u{index:04d}",
            start=float(index * 10),
            end=float(index * 10 + 10),
            text="很长的转写内容" * 20,
        )
        for index in range(1, 401)
    ]
    captured: list[str] = []

    class _FakeClient:
        def complete_json(self, *, system: str, user: str, model: str):
            captured.append(user)
            ids = re.findall(r"## (u\d+)", user)
            return (
                {
                    "title": "长视频",
                    "lead": "导语",
                    "profile": "mechanism",
                    "sections": [
                        {"id": "s1", "heading": "一", "intent": "讲清", "source_ids": [ids[0]]}
                    ],
                },
                "{}",
            )

    meta = VideoMeta(
        bvid="BV1xx411c7mD",
        title="长视频",
        uploader="某UP主",
        duration=4000.0,
        url="https://www.bilibili.com/video/BV1xx411c7mD",
    )

    outline = plan_outline(
        meta,
        units,
        client=_FakeClient(),  # type: ignore[arg-type]
        settings=get_settings(),
        progress=lambda _msg: None,
    )

    prompt = captured[0]
    assert "抽样" in prompt
    assert len(prompt) < OUTLINE_CONTEXT_BUDGET + 2000
    assert outline.sections and outline.sections[0].source_ids


def _meta(**overrides: object) -> VideoMeta:
    values: dict[str, object] = {
        "bvid": "BV1xx411c7mD",
        "title": "标题",
        "uploader": "某UP主",
        "duration": 65.0,
        "url": "https://www.bilibili.com/video/BV1xx411c7mD",
        "description": "",
    }
    values.update(overrides)
    return VideoMeta(**values)  # type: ignore[arg-type]


def test_validate_normalizes_fields_and_language():
    data = {
        "title": "  标题  ",
        "subtitle": "  副标题 ",
        "lead": "  导语 ",
        "profile": "  Mechanism ",
        "sections": [
            "not-a-dict",
            {"heading": "", "intent": "  讲清 A  ", "source_ids": ["u0003", "u0001", "u0001", "u9999"]},
            {"heading": "  自定义  ", "source_ids": ["u0002"]},
        ],
    }

    outline = validate(data, _units())

    assert outline.title == "标题"
    assert outline.subtitle == "副标题"
    assert outline.lead == "导语"
    assert outline.profile == "mechanism"
    assert outline.lang == "zh"
    assert [section.heading for section in outline.sections] == ["第 1 节", "自定义"]
    assert outline.sections[0].intent == "讲清 A"
    assert outline.sections[0].source_ids == ["u0001", "u0003"]
    assert outline.sections[0].time_range == "00:00-01:15"


@pytest.mark.parametrize("lang", ["zh", "zh-cn", "zh-hans"])
def test_validate_zh_variants_use_chinese_fallback_heading(lang: str):
    outline = validate({"title": "T", "sections": [{"source_ids": ["u0002"]}]}, _units(), lang=lang)

    assert outline.lang == lang
    assert outline.sections[0].heading == "第 1 节"


def test_validate_orders_source_ids_by_transcript_order():
    units = [
        TranscriptUnit(id="u9", start=0.0, end=10.0, text="a"),
        TranscriptUnit(id="u10", start=10.0, end=20.0, text="b"),
    ]

    outline = validate({"title": "T", "sections": [{"source_ids": ["u10", "u9"]}]}, units)

    assert outline.sections[0].source_ids == ["u9", "u10"]
    assert outline.sections[0].time_range == "00:00-00:20"


def test_validate_lang_fallbacks():
    data = {"title": "T", "sections": [{"source_ids": ["u0001"]}]}

    english = validate(data, _units(), lang="en")
    blank = validate(data, _units(), lang="")

    assert english.lang == "en"
    assert english.sections[0].heading == "Section 1"
    assert blank.lang == "zh"
    assert blank.sections[0].heading == "第 1 节"


def test_validate_caps_sections_and_sources():
    units = [
        TranscriptUnit(id=f"u{index + 1:04d}", start=float(index), end=float(index + 1), text="x")
        for index in range(60)
    ]
    many_sources = [f"u{index:04d}" for index in range(60, 0, -1)]
    data = {
        "title": "标题",
        "sections": [
            {
                "heading": f"第{index}节",
                "source_ids": many_sources if index == 1 else [f"u{index:04d}"],
            }
            for index in range(1, 12)
        ],
    }

    outline = validate(data, units)

    assert len(outline.sections) == 8
    assert outline.sections[0].source_ids == [f"u{index:04d}" for index in range(1, 41)]
    assert outline.sections[0].time_range == "00:00-00:40"


def test_outline_transcript_keeps_short_units_whole():
    units = [
        TranscriptUnit(id=f"u{index:04d}", start=float(index), end=float(index + 1), text="短")
        for index in range(1, 4)
    ]

    text, count = outline_transcript(units)

    assert count == 3
    assert text == units_to_markdown(units)
    assert "抽样" not in text


def test_outline_transcript_samples_long_input_within_budget():
    units = [
        TranscriptUnit(
            id=f"u{index:04d}", start=float(index * 10), end=float(index * 10 + 10), text="很长的转写内容" * 20
        )
        for index in range(1, 401)
    ]

    text, count = outline_transcript(units)

    note, _, body = text.partition("\n\n")
    sampled_ids = re.findall(r"^## (u\d+)", body, re.MULTILINE)
    assert 1 <= count < len(units)
    assert f"抽样 {count}/400 个单元" in note
    assert len(body) <= OUTLINE_CONTEXT_BUDGET
    assert all(re.fullmatch(r"u\d{4}", unit_id) for unit_id in sampled_ids)
    assert sampled_ids == sorted(set(sampled_ids))
    assert len(sampled_ids) == count
    assert sampled_ids[0] == "u0001" and sampled_ids[-1] == "u0400"


def test_meta_summary_formats_description_and_unknown_uploader():
    summary = meta_summary(_meta(uploader="", description="  " + "简" * 600 + "  "))
    assert "UP主：未知" in summary
    assert "时长：01:05" in summary
    assert "简介：" + "简" * 500 in summary
    assert "简" * 501 not in summary

    blank = meta_summary(_meta(description="   "))
    assert "简介：" not in blank


def test_plan_outline_rejects_empty_units():
    with pytest.raises(LlmError, match="转写单元为空"):
        plan_outline(_meta(), [], settings=get_settings())


def test_plan_outline_retries_with_repair_prompt_and_succeeds():
    calls: list[str] = []
    models: list[str] = []
    messages: list[str] = []
    expected_model = get_settings().llm_model_plan

    class _RetryClient:
        def complete_json(self, *, system: str, user: str, model: str):
            calls.append(user)
            models.append(model)
            if len(calls) == 1:
                return {"title": "", "sections": []}, '{"title": ""}'
            return {
                "title": "标题",
                "sections": [{"heading": "一", "source_ids": ["u0001"]}],
            }, "{}"

    outline = plan_outline(
        _meta(),
        _units(),
        client=_RetryClient(),  # type: ignore[arg-type]
        progress=messages.append,
    )

    assert outline.title == "标题"
    assert outline.lang == "zh"
    assert len(calls) == 2
    assert models == [expected_model, expected_model]
    assert "标题：标题" in calls[0] and "UP主：某UP主" in calls[0]
    assert "你上一次的输出不可用" in calls[1]
    assert "大纲没有任何一节含有合法的 source_ids" in calls[1]
    assert any("第 2 次" in message for message in messages)
    assert not any("转写较长" in message for message in messages)


def test_plan_outline_reports_long_transcript_sampling_progress():
    units = [
        TranscriptUnit(
            id=f"u{index:04d}", start=float(index * 10), end=float(index * 10 + 10), text="很长的转写内容" * 20
        )
        for index in range(1, 401)
    ]
    messages: list[str] = []

    class _Client:
        def complete_json(self, *, system: str, user: str, model: str):
            ids = re.findall(r"## (u\d+)", user)
            return {
                "title": "长视频",
                "sections": [{"heading": "一", "source_ids": [ids[0]]}],
            }, "{}"

    plan_outline(
        _meta(),
        units,
        client=_Client(),  # type: ignore[arg-type]
        progress=messages.append,
    )

    assert any("转写较长：结构规划按时间抽样" in message for message in messages)


def test_plan_outline_raises_after_three_failed_attempts():
    calls: list[str] = []
    expected_model = get_settings().llm_model_plan

    class _AlwaysBadClient:
        def complete_json(self, *, system: str, user: str, model: str):
            calls.append(user)
            assert model == expected_model
            return {"title": "", "sections": []}, "{}"

    with pytest.raises(LlmError, match="重试已耗尽"):
        plan_outline(
            _meta(),
            _units(),
            client=_AlwaysBadClient(),  # type: ignore[arg-type]
        )

    assert len(calls) == 3


def test_outline_from_dict_defaults_and_coercion():
    assert Outline.from_dict({}) == Outline(
        title="", subtitle="", lead="", profile="argument", lang="zh", sections=[]
    )

    parsed = Outline.from_dict(
        {
            "title": 123,
            "subtitle": None,
            "lead": "导语",
            "profile": "mechanism",
            "lang": "",
            "sections": [
                {},
                {
                    "id": 7,
                    "heading": "H",
                    "time_range": "00:00-00:01",
                    "intent": "I",
                    "source_ids": ["u1", 2],
                },
            ],
        }
    )

    assert parsed.title == "123"
    assert parsed.subtitle == ""
    assert parsed.profile == "mechanism"
    assert parsed.lang == "zh"
    assert parsed.sections == [
        OutlineSection(id="s1", heading="", time_range="", intent="", source_ids=[]),
        OutlineSection(
            id="7", heading="H", time_range="00:00-00:01", intent="I", source_ids=["u1", "2"]
        ),
    ]


def test_outline_from_dict_rejects_non_object_and_bad_sections():
    with pytest.raises(ValueError, match="顶层必须是对象"):
        Outline.from_dict([])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="sections 必须是对象数组"):
        Outline.from_dict({"title": "T", "sections": ["坏条目"]})

    parsed = Outline.from_dict(
        {
            "title": "T",
            "sections": [
                {"heading": "有效节", "source_ids": ["u1", "u2"]},
                {"heading": "坏 source_ids", "source_ids": "u3"},
            ],
        }
    )
    assert [section.heading for section in parsed.sections] == ["有效节", "坏 source_ids"]
    assert parsed.sections[0].id == "s1"
    assert parsed.sections[0].source_ids == ["u1", "u2"]
    assert parsed.sections[1].source_ids == []


def test_load_rejects_non_object_outline_json(tmp_path: Path):
    bad = tmp_path / "outline.json"
    bad.write_text("[]", encoding="utf-8")
    with pytest.raises(LlmError, match=r"不是合法 outline\.json"):
        load(bad)


def test_write_and_load_outline_json_format(tmp_path: Path):
    outline = Outline(
        title="标题",
        subtitle="副标题",
        lead="导语",
        profile="mechanism",
        lang="en",
        sections=[
            OutlineSection(
                id="s1",
                heading="第一节",
                time_range="00:00-00:10",
                intent="讲清机制",
                source_ids=["u0001"],
            )
        ],
    )
    path = tmp_path / "nested" / "dir" / "outline.json"

    write(outline, path)

    raw_bytes = path.read_bytes()
    expected = json.dumps(outline.to_dict(), ensure_ascii=False, indent=2) + "\n"
    assert raw_bytes == expected.encode("utf-8")
    assert b"\r\n" not in raw_bytes
    assert load(path) == outline

    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    with pytest.raises(LlmError, match=r"不是合法 outline\.json"):
        load(bad)
