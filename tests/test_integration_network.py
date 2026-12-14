"""联网集成用例（默认不跑）：`pytest -m network -v`（会覆盖 addopts 的排除）。

覆盖开发文档 §13.2 的两条真实链路：
1. 元信息抓取：对 3 分钟内的公开 B 站视频跑下载阶段依赖的 fetch_meta，
   断言 meta.json 圆转且 duration 合法（不消耗 ASR / LLM 额度）。
2. 完整流水线：设置 `VIDEREAD_NETWORK_E2E=1` 并把真实密钥放在环境变量
   或 `.env` 时才执行，跑 brief 模式一次，断言 report.html 存在且自包含。
   此用例会产生真实 ASR / LLM 调用费用，所以不随普通 `-m network` 默认放行。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from videread import download, pipeline, render
from videread.config import get_settings

pytestmark = pytest.mark.network

VIDEO_URL = "https://www.bilibili.com/video/BV1Q9nk6ZEdN"
BVID = "BV1Q9nk6ZEdN"


def test_fetch_meta_parses_public_video_metadata(tmp_path: Path) -> None:
    settings = get_settings()
    meta = download.fetch_meta(VIDEO_URL, settings, enforce_limit=False)

    assert meta.bvid == BVID
    assert meta.title.strip()
    assert 0 < meta.duration <= 180, "测试视频应保持在 3 分钟以内"

    meta_path = tmp_path / "meta.json"
    download.write_meta(meta, meta_path)
    loaded = download.read_meta(meta_path)
    assert loaded.bvid == BVID
    assert loaded.duration == pytest.approx(meta.duration)


def test_full_pipeline_produces_self_contained_report(tmp_path: Path) -> None:
    if os.environ.get("VIDEREAD_NETWORK_E2E") != "1":
        pytest.skip("完整链路消耗真实 ASR / LLM 额度；设 VIDEREAD_NETWORK_E2E=1 显式启用")

    settings = get_settings()
    if not settings.llm_api_key or settings.llm_api_key.startswith("test-"):
        pytest.skip("缺少真实 LLM_API_KEY（环境变量或 .env）")
    if settings.asr_backend.startswith("dashscope") and (
        not settings.dashscope_api_key or settings.dashscope_api_key.startswith("test-")
    ):
        pytest.skip("dashscope 转写缺少真实 DASHSCOPE_API_KEY")

    out_root = tmp_path / "runs"
    logs: list[str] = []
    report_path = pipeline.run(
        VIDEO_URL,
        mode="brief",
        out_root=out_root,
        use_cache=False,
        frames=False,
        report_lang="zh",
        progress=logs.append,
    )

    assert report_path.is_file()
    assert report_path.name == "report.html"
    html = report_path.read_text(encoding="utf-8")
    assert render.check_self_contained(html) == []
    run_dir = report_path.parent
    meta = download.read_meta(run_dir / "meta.json")
    assert meta.duration > 0
    assert (run_dir / "transcript.jsonl").is_file()
