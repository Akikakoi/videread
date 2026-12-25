"""真实无头浏览器导出 PDF / 长图 PNG 冒烟测试（标 e2e，随 CI 的 E2E job 运行）。

单元测试只校验了浏览器命令拼接与 mock 产物；这里真起无头浏览器打印 / 截图：
- PDF 产出带有效尾部的真实文档，缓存生效、并发导出互不损坏；
- 长图先测高再截图，高度确实覆盖整页内容而不是只有一个视口高。

浏览器可执行文件显式传给 `Settings.pdf_browser`（优先 Playwright 自带的
Chromium，与 E2E job `playwright install chromium` 对应），因此无需在
runner 上额外安装系统 Chrome。
"""

from __future__ import annotations

import struct
import subprocess
import sys
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from videread.config import Settings, get_settings
from videread.pdf import export_pdf, find_browser, valid_artifact
from videread.png import PNG_WIDTH, export_png

pytestmark = pytest.mark.e2e

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@pytest.fixture(scope="module")
def browser_bin() -> str:
    pytest.importorskip("playwright.sync_api", reason="需要 playwright：pip install -e '.[dev,e2e]'")
    # 会话级 browser 夹具已在主线程常驻一个 sync_playwright 事件循环，
    # 本进程内不能再进一次 sync_playwright()；放到子进程里解析官方可执行路径。
    code = (
        "from playwright.sync_api import sync_playwright\n"
        "with sync_playwright() as p:\n"
        "    print(p.chromium.executable_path)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    candidate = Path(proc.stdout.strip()) if proc.returncode == 0 else None
    if candidate is not None and candidate.is_file():
        return str(candidate)
    fallback = find_browser()
    if fallback:
        return fallback
    pytest.skip("未找到可用于导出测试的 Chromium / Edge / Chrome")


@pytest.fixture
def export_settings(browser_bin: str) -> Settings:
    return replace(get_settings(), pdf_browser=browser_bin)


def _is_complete_pdf(path: Path) -> bool:
    if not valid_artifact(path, b"%PDF-") or path.stat().st_size < 1024:
        return False
    with path.open("rb") as fp:
        fp.seek(-1024, 2)
        tail = fp.read()
    return b"%%EOF" in tail


def _png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data.startswith(_PNG_MAGIC)
    assert b"IEND" in data[-16:], f"PNG 缺少 IEND 结束块：{path}"
    return struct.unpack(">II", data[16:24])


def _write_rich_report(path: Path, *, tall: bool = False) -> Path:
    blocks = "".join(
        f"<div data-source-units='u0001'><h3>小节 {i}</h3><p>第 {i} 段正文内容，"
        "用于验证浏览器真实打印与长图截屏时的排版与尺寸测量。</p></div>"
        for i in range(1, (45 if tall else 5) + 1)
    )
    html = (
        "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<title>导出测试</title>"
        "<style>body{font-family:sans-serif;width:820px;margin:0 auto;line-height:1.8}"
        "p{margin:18px 0;font-size:16px}</style></head><body>"
        "<h1>导出浏览器冒烟报告</h1>"
        "<details><summary>视频简介</summary><p>折叠块内容：导出时应当展开。</p></details>"
        f"{blocks}</body></html>"
    )
    path.write_text(html, encoding="utf-8", newline="\n")
    return path


def test_export_pdf_real_browser_produces_complete_pdf_and_uses_cache(
    tmp_path: Path, export_settings: Settings
):
    html = _write_rich_report(tmp_path / "report.html")
    out_pdf = tmp_path / "report.pdf"

    result = export_pdf(html, out_pdf, export_settings)
    assert result == out_pdf
    assert _is_complete_pdf(out_pdf)
    assert not (tmp_path / "report.tmp.pdf").exists()

    # 产物新于 HTML 时命中缓存，mtime 不变
    first_mtime = out_pdf.stat().st_mtime_ns
    export_pdf(html, out_pdf, export_settings)
    assert out_pdf.stat().st_mtime_ns == first_mtime


def test_export_pdf_concurrent_requests_produce_one_intact_file(
    tmp_path: Path, export_settings: Settings
):
    html = _write_rich_report(tmp_path / "report.html")
    out_pdf = tmp_path / "report.pdf"
    barrier = threading.Barrier(4)
    results: list[Path] = []
    errors: list[BaseException] = []

    def _worker() -> None:
        try:
            barrier.wait(timeout=10)
            results.append(export_pdf(html, out_pdf, export_settings))
        except BaseException as exc:  # noqa: BLE001 - 收集后统一断言
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert not errors, f"并发导出出现异常：{errors!r}"
    assert results == [out_pdf] * 4
    assert _is_complete_pdf(out_pdf)
    assert not (tmp_path / "report.tmp.pdf").exists()


def test_export_png_real_browser_measures_full_page_height(
    tmp_path: Path, export_settings: Settings
):
    html = _write_rich_report(tmp_path / "report.html", tall=True)
    out_png = tmp_path / "report.png"

    result = export_png(html, out_png, export_settings)
    assert result == out_png

    width, height = _png_size(out_png)
    assert width == PNG_WIDTH
    # 45 段正文在 900px 宽度下远超一个 800px 视口，说明两趟测高生效且截全了
    assert height > 2500, f"长图高度异常（疑似只截到首屏）：{width}x{height}"
    assert not (tmp_path / "report.tmp.png").exists()
