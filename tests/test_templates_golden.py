"""报告渲染黄金快照与模板结构用例（离线）。

模板或渲染上下文有意改动时，用 ``VIDEREAD_UPDATE_GOLDENS=1 pytest tests/test_templates_golden.py``
重新生成 ``tests/fixtures/golden/`` 下的快照并在评审中核对 diff。
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import pytest

import videread.render as render
from videread.config import Settings
from videread.download import VideoMeta
from videread.render import check_self_contained, context, render_report, template_for
from videread.report import Outline
from videread.transcript import TranscriptUnit

GOLDEN_DIR = Path(__file__).resolve().parent / "fixtures" / "golden"
MODES = ("standard", "deep", "brief", "outline")

_META = VideoMeta(
    bvid="BV1xx411c7mD",
    title="示例视频：从机制到结论",
    uploader="示例UP主",
    duration=180.0,
    url="https://www.bilibili.com/video/BV1xx411c7mD",
    description="这是一段视频简介，用于验证简介折叠块。",
)
_OUTLINE = Outline(
    title="示例报告：机制、证据与边界",
    subtitle="一句话副标题",
    lead="导语：本报告重组了视频的论证结构，并标注全部证据来源。",
    profile="argument",
    sections=[],
)
_UNITS = [
    TranscriptUnit(
        id="u0001",
        start=0.0,
        end=12.5,
        text="这是第一句转写原话，包含 <angle> & 符号。",
        source="subtitle",
    ),
    TranscriptUnit(
        id="u0002",
        start=12.5,
        end=24.0,
        text="这是第二句转写原话，用来验证证据胶囊。",
        source="subtitle",
    ),
    TranscriptUnit(
        id="u0003",
        start=24.0,
        end=36.0,
        text="这是第三句转写原话。",
        source="subtitle",
    ),
]
_PARTS = [
    (
        '<div class="callout" data-source-units="u0001,u0003">'
        "<p><strong>核心判断</strong>：模板渲染产物应当是自包含且可复现的。</p></div>"
    ),
    (
        '<p data-source-units="u0002">正文段落引用第二条转写，用于校验 '
        "data-source-units 与来源映射。</p>"
    ),
    "<p>普通正文段落，不含来源标注。</p>",
]

_SETTINGS = Settings(
    asr_backend="dashscope",
    subtitle_first=False,
    frames_enabled=False,
    dashscope_api_key="test-key",
    dashscope_base_url="https://dashscope.example/v1",
    dashscope_model="paraformer-v2",
    dashscope_language="zh",
    asr_max_concurrency=1,
    asr_realtime_segment_seconds=120.0,
    asr_realtime_speedup=1.0,
    llm_base_url="https://llm.example/v1",
    llm_api_key="test-key",
    llm_model_plan="plan-model",
    llm_model_write="write-model",
    llm_write_concurrency=1,
    llm_timeout=60.0,
    proxy=None,
    cookies_from_browser=None,
    cookies_file=None,
    ffmpeg=None,
    ffprobe=None,
    pdf_browser=None,
    report_lang="zh",
)


class _FixedDatetime(datetime):
    @classmethod
    def now(cls, tz: object = None) -> _FixedDatetime:  # type: ignore[override]
        del tz
        return cls(2026, 1, 2, 3, 4, 5)


def _render(mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(render, "datetime", _FixedDatetime)
    ctx = context(
        _META,
        _OUTLINE,
        _PARTS,
        _UNITS,
        _SETTINGS,
        mode=mode,
        subtitle_first=False,
        lang="zh",
    )
    out = tmp_path / f"{mode}.html"
    render_report(template=template_for(mode), ctx=ctx, out=out)
    return out.read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", MODES)
def test_rendered_report_matches_golden_snapshot(
    mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    html = _render(mode, tmp_path, monkeypatch)
    golden = GOLDEN_DIR / f"{mode}.html"
    if os.environ.get("VIDEREAD_UPDATE_GOLDENS") == "1":
        GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
        golden.write_text(html, encoding="utf-8", newline="\n")

    assert golden.is_file(), f"缺少黄金快照：{golden}（可用 VIDEREAD_UPDATE_GOLDENS=1 生成）"
    assert html == golden.read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", MODES)
def test_rendered_report_structure_and_self_contained(
    mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    html = _render(mode, tmp_path, monkeypatch)

    assert check_self_contained(html) == []
    assert "{{" not in html and "{%" not in html
    assert html.startswith("<!DOCTYPE html>")
    assert html.count("<h1>") == 1
    assert "<h1>示例报告：机制、证据与边界</h1>" in html
    assert 'class="report-head"' in html
    assert 'class="report-body"' in html
    assert 'class="report-foot"' in html
    assert "2026-01-02 03:04" in html
    assert "window.__VTS=[0.0,12.5,24.0];" in html
    assert "window.__VTSRC=" in html
    for unit in _UNITS:
        assert f'"t":{unit.start}' in html
        assert json.dumps(unit.text, ensure_ascii=True) in html
