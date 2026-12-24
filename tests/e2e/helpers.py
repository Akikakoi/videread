"""E2E 用例的共享常量与 run 目录构造（与夹具分离，便于测试模块直接引用）。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

RUN_ID = "BV1xx411c7mD-e2e00001"
OTHER_RUN_ID = "BV1xx411c7mD-e2e00002"
VIDEO_URL = "https://www.bilibili.com/video/BV1xx411c7mD"


@dataclass
class LiveServer:
    base_url: str
    out_root: Path
    log_path: Path

#: 阅读页需要的最小报告结构：head 元信息、两个 h2 章节（留足滚动高度）、
#: data-source-units 证据引用、__VTS 时间映射与 __VTSRC 转写原话。
REPORT_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>测试报告</title></head>
<body>
<div class="report-head">
  <h1>深读测试报告：机制与结论</h1>
  <p class="subtitle">副标题一行</p>
  <p class="lead">导语段落。</p>
  <p class="attribution">Bilibili · <a href="https://www.bilibili.com/video/BV1xx411c7mD">https://www.bilibili.com/video/BV1xx411c7mD</a></p>
  <details class="meta-fold"><summary>视频简介</summary><p>简介正文</p></details>
</div>
<div class="report-body">
  <h2>第一章 机制</h2>
  <div data-source-units="u0001"><p>这是第一章的正文内容。</p></div>
  <div style="height:1200px"></div>
  <h2>第二章 结论</h2>
  <div data-source-units="u0002,u0003"><p>这是第二章的正文内容。</p></div>
  <div data-source-units="u0009"><p>无效引用不注入时间胶囊。</p></div>
  <div style="height:1200px"></div>
</div>
<footer class="report-foot">
  <details class="sources"><summary>来源与处理说明</summary><div class="sources-body"><p>来源说明正文。</p></div></details>
</footer>
<script>window.__VTS=[12.5,95.2,125.0];</script>
<script>window.__VTSRC={"u0001":{"t":12.5,"s":"这是第一句转写原话"},"u0002":{"t":95.2,"s":"第二句转写原话"},"u0003":{"t":125.0,"s":"第三句转写原话"}};</script>
</body></html>
"""


def write_run(out_root: Path, run_id: str, *, title: str, report_html: str) -> None:
    run_dir = out_root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "meta.json").write_text(
        json.dumps(
            {
                "bvid": run_id.split("-")[0],
                "title": title,
                "uploader": "测试UP主",
                "duration": 2137.0,
                "url": VIDEO_URL,
                "cover": "",
                "description": "",
                "subtitles": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (run_dir / "outline.json").write_text(
        json.dumps(
            {
                "title": title,
                "subtitle": "",
                "lead": "导语一段",
                "profile": "mechanism",
                "sections": [
                    {
                        "id": "s1",
                        "heading": "第一章",
                        "time_range": "00:00-01:00",
                        "intent": "讲清机制",
                        "source_ids": ["u0001", "u0002"],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (run_dir / "report.html").write_text(report_html, encoding="utf-8")
    (run_dir / "run.trace.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"ts": "t", "stage": "download", "event": "start"}),
                json.dumps(
                    {
                        "ts": "t",
                        "stage": "download",
                        "event": "end",
                        "dur_ms": 4768,
                        "detail": {"cached": True},
                    }
                ),
                json.dumps(
                    {
                        "ts": "t",
                        "stage": "outline",
                        "event": "end",
                        "dur_ms": 1000,
                        "detail": {"tokens": 1234},
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
