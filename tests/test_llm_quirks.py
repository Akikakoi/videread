"""LLM 真实怪癖输出在完整链路（解析 / 清洗 / 写缓存 / 重试）中的契约测试（离线）。

不走网络：在真实 `LlmClient` 实例上替换 `complete` 方法，让 `complete_json`、
`plan_outline` 回灌重试、`write_sections` 清洗落盘与 `answer_question` 清洗引用
全部跑真实代码，只把模型返回文本换成典型的问题输出。
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from videread.config import get_settings
from videread.download import VideoMeta
from videread.errors import LlmError
from videread.fsutil import atomic_write_text
from videread.report import Outline, OutlineSection, writer
from videread.report.llm import LlmClient
from videread.report.outline import plan_outline
from videread.report.qa import answer_question
from videread.transcript import TranscriptUnit, write_jsonl

_META = VideoMeta(
    bvid="BV1xx411c7mD",
    title="缓存分层实践",
    uploader="示例UP主",
    duration=120.0,
    url="https://www.bilibili.com/video/BV1xx411c7mD",
    description="",
)
_UNITS = [
    TranscriptUnit(id="u0001", start=0.0, end=10.0, text="L1 缓存放在 Redis 里。", source="subtitle"),
    TranscriptUnit(id="u0002", start=10.0, end=25.0, text="L2 缓存用语义向量检索。", source="subtitle"),
    TranscriptUnit(id="u0003", start=25.0, end=40.0, text="L3 兜底真实调用模型。", source="subtitle"),
]


def _scripted_llm(
    monkeypatch: pytest.MonkeyPatch, raws: list[object], *, concurrency: int = 1
) -> tuple[LlmClient, list[dict]]:
    """把 LlmClient.complete 换成按序返回脚本化结果；返回调用参数记录。

    默认 concurrency=1（settings.llm_write_concurrency=1），保证逐节写作
    多节用例的请求顺序确定；单节并发测试不受影响。
    """
    settings = replace(get_settings(), llm_write_concurrency=concurrency)
    llm = LlmClient(settings)
    calls: list[dict] = []
    remaining = list(raws)

    def _fake_complete(*, system: str, user: str, model: str, json_mode: bool = False) -> str:
        calls.append({"system": system, "user": user, "model": model, "json_mode": json_mode})
        if not remaining:
            raise AssertionError("脚本化的 LLM 响应已耗尽，调用次数超出预期")
        item = remaining.pop(0)
        if isinstance(item, BaseException):
            raise item
        return str(item)

    monkeypatch.setattr(llm, "complete", _fake_complete)
    return llm, calls


def test_plan_outline_survives_fences_preamble_truncation_and_hallucinated_ids(
    monkeypatch: pytest.MonkeyPatch,
):
    """三轮规划分别返回：空 sections 骨架、前言+围栏混合坏文本、合法围栏 JSON（含编造来源）。"""
    valid_payload = {
        "title": " 缓存分层机制 ",
        "subtitle": "从 L1 到 L3",
        "lead": "三层缓存各自承担不同职责。",
        "profile": "Mechanism",  # 大小写不规范 → validate 归一化为 mechanism
        "sections": [
            {
                "id": "模型随便起的id",
                "heading": "Redis 精确缓存",
                "time_range": "99:99-99:99",  # 模型编造时间 → 程序按 source_ids 重算
                "intent": "讲清 L1",
                "source_ids": ["u9999", "u0001"],  # 混入编造 id → 剔除
            },
            {
                "id": "s_bad",
                "heading": "全是编造的节",
                "time_range": "00:00-00:05",
                "intent": "无合法来源",
                "source_ids": ["u8888"],  # 整节无合法来源 → 丢弃
            },
            {
                "id": "s2",
                "heading": "语义缓存兜底",
                "time_range": "00:10-00:40",
                "intent": "讲清 L2/L3",
                "source_ids": ["u0003", "u0002"],  # 乱序 → 按转写顺序排
            },
        ],
    }
    raws = [
        '{"title": "空骨架", "subtitle": "", "lead": "", "profile": "argument", "sections": []}',
        '好的，以下是规划好的大纲：\n```json\n{"title": "前言包裹"}\n```\n希望对你有帮助。',
        "```json\n" + json.dumps(valid_payload, ensure_ascii=False) + "\n```",
    ]
    llm, calls = _scripted_llm(monkeypatch, raws)

    outline = plan_outline(_META, _UNITS, client=llm, settings=llm.settings)

    assert len(calls) == 3
    assert calls[0]["json_mode"] is True
    # 第 2、3 次请求必须带上了上次失败原因与原文片段（OUTLINE_REPAIR_USER 回灌契约）
    assert "你上一次的输出不可用" in calls[1]["user"]
    assert "合法的 source_ids" in calls[1]["user"]
    assert "前言包裹" in calls[2]["user"]
    assert '{"title": str' in calls[2]["user"]  # schema 字面花括号仍在

    assert outline.title == "缓存分层机制"
    assert outline.profile == "mechanism"
    assert [s.id for s in outline.sections] == ["s1", "s2"]
    assert outline.sections[0].source_ids == ["u0001"]
    assert outline.sections[0].time_range == "00:00-00:10"  # 按真实单元重算，不采信 99:99
    assert outline.sections[1].source_ids == ["u0002", "u0003"]


def test_plan_outline_exhausts_retries_without_returning_garbage(monkeypatch: pytest.MonkeyPatch):
    """三次都返回截断 / 非对象 JSON 时必须抛 LlmError，不带半个大纲进入付费写作。"""
    llm, calls = _scripted_llm(
        monkeypatch, ['{"title": "断', '{"title": "还是断', '[{"not": "对象"}]']
    )

    with pytest.raises(LlmError, match="结构规划失败（重试已耗尽）"):
        plan_outline(_META, _UNITS, client=llm, settings=llm.settings)
    assert len(calls) == 3


def test_write_sections_normalizes_full_document_quirk_output_and_reuses_clean_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """模型违反约定返回完整 HTML 文档（doctype/html/body）+ 代码块 + Markdown + 越界 id：
    经 write_sections 清洗后落盘，二次运行命中干净缓存且不再调用模型。"""
    outline = Outline(
        title="缓存", subtitle="", lead="", profile="mechanism",
        sections=[
            OutlineSection(
                id="s1", heading="L1 精确缓存", time_range="00:00-00:10",
                intent="讲 L1", source_ids=["u0001"],
            )
        ],
    )
    raw1 = (
        "```html\n<!DOCTYPE html><html><body>\n"
        '<div class="callout invented-card" data-source-units="u0001,u9999">'
        "<p>Redis 适合做 <strong>L1</strong> 缓存，平均延迟约 **5 毫秒**。</p></div>\n"
        "</body></html>\n```"
    )
    llm, calls = _scripted_llm(monkeypatch, [raw1])

    parts = writer.write_sections(
        outline, _UNITS, mode="standard", out_dir=tmp_path,
        client=llm, settings=llm.settings, allowed_classes={"callout"}, force=True,
    )

    assert len(calls) == 1
    body = parts[0]
    assert "<h2>" in body and "L1 精确缓存" in body  # 程序注入节标题
    for forbidden in ("```", "<!DOCTYPE", "<html", "<body", "**", "invented-card", "u9999"):
        assert forbidden not in body, f"正文残留了 {forbidden}：{body}"
    assert 'class="callout"' in body
    assert 'data-source-units="u0001"' in body
    assert "<strong>L1</strong>" in body
    assert "5 毫秒" in body

    # 磁盘缓存也是干净的片段（首行语言标记），不是原始模型怪癖文本
    stored = (tmp_path / "sections" / "s1.html").read_text(encoding="utf-8")
    assert "u9999" not in stored and "<!DOCTYPE" not in stored and "```" not in stored

    # 第二次不 force：直接命中缓存拼装标题，不再请求模型
    llm2, calls2 = _scripted_llm(monkeypatch, [])
    parts_cached = writer.write_sections(
        outline, _UNITS, mode="standard", out_dir=tmp_path,
        client=llm2, settings=llm2.settings, allowed_classes={"callout"}, force=False,
    )
    assert calls2 == []
    assert parts_cached == parts


def test_write_sections_failed_section_not_cached_and_retry_only_calls_missing_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """第一节模型返回空内容抛错、第二节成功：失败节不写缓存，成功节保留；
    不带 force 重跑时只为失败节重新调模型，两节都能产出。"""
    outline = Outline(
        title="缓存", subtitle="", lead="", profile="mechanism",
        sections=[
            OutlineSection(id="s1", heading="第一节", time_range="00:00-00:10", intent="1", source_ids=["u0001"]),
            OutlineSection(id="s2", heading="第二节", time_range="00:10-00:25", intent="2", source_ids=["u0002"]),
        ],
    )
    llm1, calls1 = _scripted_llm(
        monkeypatch,
        [LlmError("LLM 返回空内容"), '<p data-source-units="u0002">第二节正文</p>'],
    )

    with pytest.raises(LlmError, match="空内容"):
        writer.write_sections(
            outline, _UNITS, mode="standard", out_dir=tmp_path,
            client=llm1, settings=llm1.settings, force=True,
        )

    s1_file = tmp_path / "sections" / "s1.html"
    s2_file = tmp_path / "sections" / "s2.html"
    assert not s1_file.exists(), "失败节不能留下可被断点续跑误判为成功的缓存"
    assert s2_file.is_file(), "已成功的节不应因另一节失败而丢失"
    assert len(calls1) == 2

    llm2, calls2 = _scripted_llm(
        monkeypatch, ['```html\n<p data-source-units="u0001">第一节补齐</p>\n```']
    )
    parts = writer.write_sections(
        outline, _UNITS, mode="standard", out_dir=tmp_path,
        client=llm2, settings=llm2.settings, force=False,
    )
    assert len(calls2) == 1  # 只补 s1，s2 走缓存
    assert "第一节补齐" in parts[0]
    assert "第二节正文" in parts[1]


def test_answer_question_with_fence_and_invalid_citations_stays_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """问答模型返回 ```html 围栏 + 多余标签 + 编造引用 id 时，答案与引用列表同步清洗。"""
    atomic_write_text(
        tmp_path / "outline.json",
        json.dumps({"title": "缓存", "lang": "zh", "sections": []}),
        newline="\n",
    )
    write_jsonl(_UNITS, tmp_path / "transcript.jsonl")
    raw = (
        '```html\n<div class="callout custom-box" data-source-units="u0002,u7777">'
        "<p>主要使用<strong>向量检索</strong>，约提升 30%。</p></div>\n```"
    )
    llm, calls = _scripted_llm(monkeypatch, [raw])

    answer = answer_question(tmp_path, "用了什么检索方式？", client=llm, settings=get_settings())
    assert not answer.answer_html.startswith("```")
    assert "```" not in answer.answer_html
    assert "custom-box" not in answer.answer_html
    assert "u7777" not in answer.answer_html
    assert 'data-source-units="u0002"' in answer.answer_html
    assert [c.unit_id for c in answer.citations] == ["u0002"]
    assert answer.citations[0].time_text == "00:10"
    assert len(calls) == 1
