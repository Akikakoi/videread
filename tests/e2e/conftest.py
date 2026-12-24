"""浏览器端到端用例的公共夹具：真实 videread.web 子进程 + 真实浏览器（Playwright）。

默认离线套件通过 `-m 'not network and not e2e'` 排除本目录；显式运行：

    pytest -m e2e -v

浏览器优先用环境变量 ``VIDEREAD_E2E_CHANNEL`` 指定的 Playwright channel，
否则依次尝试内置 Chromium（CI 里 `playwright install chromium`）、本机 Edge、Chrome。
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from tests.e2e.helpers import OTHER_RUN_ID, REPORT_HTML, RUN_ID, LiveServer, write_run

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _log_tail(log_path: Path, limit: int = 2000) -> str:
    try:
        return log_path.read_text(encoding="utf-8", errors="replace")[-limit:]
    except OSError:
        return ""


@pytest.fixture(scope="session")
def live_server(tmp_path_factory: pytest.TempPathFactory):
    out_root = tmp_path_factory.mktemp("e2e-runs")
    write_run(
        out_root,
        RUN_ID,
        title="深读测试报告：机制与结论",
        report_html=REPORT_HTML,
    )
    write_run(
        out_root,
        OTHER_RUN_ID,
        title="第二期：离线编排验证",
        report_html='<!DOCTYPE html><html><body><div class="report-head"><h1>第二期：离线编排验证</h1></div><div class="report-body"><h2>章节</h2><p>正文</p></div></body></html>',
    )

    port = _free_port()
    log_dir = tmp_path_factory.mktemp("e2e-log")
    log_path = log_dir / "server.log"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    env["PYTHONIOENCODING"] = "utf-8"
    env["LLM_API_KEY"] = "test-llm-key"
    env["DASHSCOPE_API_KEY"] = "test-dashscope-key"
    cmd = [
        sys.executable,
        "-m",
        "videread.web",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--out",
        str(out_root),
    ]
    with log_path.open("wb") as log_file:
        proc = subprocess.Popen(
            cmd, cwd=ROOT, env=env, stdout=log_file, stderr=subprocess.STDOUT
        )
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(
                    f"videread.web 提前退出（退出码 {proc.returncode}）：\n{_log_tail(log_path)}"
                )
            try:
                with urllib.request.urlopen(base_url + "/api/runs", timeout=1) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except OSError:
                time.sleep(0.1)
        if not ready:
            raise RuntimeError(
                f"videread.web 未在 30s 内就绪：\n{_log_tail(log_path)}"
            )
        yield LiveServer(base_url=base_url, out_root=out_root, log_path=log_path)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)


@pytest.fixture(scope="session")
def browser():
    sync_api = pytest.importorskip(
        "playwright.sync_api", reason="需要 playwright：pip install -e '.[dev,e2e]'"
    )
    with sync_api.sync_playwright() as playwright:
        candidates: list[str] = []
        override = os.environ.get("VIDEREAD_E2E_CHANNEL", "").strip()
        if override:
            candidates.append(override)
        candidates.extend(["", "msedge", "chrome"])
        errors: list[str] = []
        launched = None
        for channel in candidates:
            kwargs: dict[str, object] = {"headless": True}
            if channel:
                kwargs["channel"] = channel
            try:
                launched = playwright.chromium.launch(**kwargs)
                break
            except Exception as exc:  # noqa: BLE001 - 逐个尝试可用浏览器
                errors.append(f"{channel or 'chromium'}: {exc}")
        if launched is None:
            pytest.skip(
                "无法启动浏览器；可设置 VIDEREAD_E2E_CHANNEL=msedge 或执行 playwright install chromium："
                + " | ".join(errors)[:300]
            )
        yield launched
        launched.close()


@pytest.fixture
def page(browser):
    context = browser.new_context(
        viewport={"width": 1280, "height": 900},
        reduced_motion="reduce",
        locale="zh-CN",
    )
    blocked: list[str] = []

    def _route(route) -> None:
        url = route.request.url
        # 封面接口未命中缓存时服务端会联网抓 B 站：E2E 需要完全离线，直接 404 让前端隐去缩略图
        if "/api/runs/" in url and url.endswith("/cover"):
            route.fulfill(status=404, body="")
            return
        if url.startswith(("http://127.0.0.1", "http://localhost", "data:", "blob:")):
            route.continue_()
            return
        blocked.append(url)
        route.abort()

    context.route("**/*", _route)
    browser_page = context.new_page()
    js_errors: list[str] = []
    browser_page.on("pageerror", lambda exc: js_errors.append(str(exc)))
    yield browser_page
    context.close()
    assert not blocked, f"页面发起了外部网络请求：{blocked}"
    assert not js_errors, f"页面出现未捕获的 JS 异常：{js_errors}"
