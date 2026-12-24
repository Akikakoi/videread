"""任务恢复、SSE 断线恢复与报告导出的浏览器端到端用例。

任务类用例启动真实的 ``videread.web`` 子进程，但把流水线替换成可由控制文件
放行的本地桩：不联网、不调用 ffmpeg / LLM，时序完全可控。
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import pytest

from tests.e2e.helpers import REPORT_HTML, RUN_ID, VIDEO_URL, LiveServer, write_run

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"

_JOB_SERVER_SCRIPT = r"""
import sys
import time
from pathlib import Path

import uvicorn

import videread.web.jobs as jobs_mod
from videread.web.app import create_app

out_root = Path(sys.argv[1])
port = int(sys.argv[2])
control = Path(sys.argv[3])
run_id = sys.argv[4]
control.mkdir(parents=True, exist_ok=True)


def fake_pipeline(url, *, out_root, progress=print, cancel_check=None, **kwargs):
    progress("[1/8] 下载 ✓ 本地桩")
    (control / "stage1.ready").write_text("1", encoding="utf-8")
    while not (control / "release1").exists():
        if cancel_check is not None:
            cancel_check()
        time.sleep(0.05)
    progress("[4/8] 转写 ✓ 桩转写")
    (control / "stage2.ready").write_text("1", encoding="utf-8")
    while not (control / "release2").exists():
        if cancel_check is not None:
            cancel_check()
        time.sleep(0.05)
    progress("[8/8] 渲染 ✓ report.html")
    return Path(out_root) / run_id / "report.html"


jobs_mod.pipeline_run = fake_pipeline
app = create_app(
    out_root,
    self_base=f"http://127.0.0.1:{port}",
    allowed_hosts={"127.0.0.1", "localhost"},
)
uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for(predicate, *, timeout: float = 10.0, message: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(message)


def _server_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    env["PYTHONIOENCODING"] = "utf-8"
    env["LLM_API_KEY"] = "test-llm-key"
    env["DASHSCOPE_API_KEY"] = "test-dashscope-key"
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    return env


class _ControlledJobServer:
    """真实 videread.web 子进程 + 可放行桩流水线；支持硬杀后在同一产物目录重启。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.out_root = root / "runs"
        self.control = root / "control"
        self.log_path = root / "server.log"
        self.script_path = root / "launch_job_server.py"
        self.base_url = ""
        self._proc: subprocess.Popen[bytes] | None = None
        write_run(
            self.out_root,
            RUN_ID,
            title="深读测试报告：机制与结论",
            report_html=REPORT_HTML,
        )
        self.script_path.write_text(_JOB_SERVER_SCRIPT, encoding="utf-8")

    def start(self) -> LiveServer:
        port = _free_port()
        env = _server_env()
        cmd = [
            sys.executable,
            str(self.script_path),
            str(self.out_root),
            str(port),
            str(self.control),
            RUN_ID,
        ]
        with self.log_path.open("ab") as log_file:
            proc = subprocess.Popen(
                cmd, cwd=ROOT, env=env, stdout=log_file, stderr=subprocess.STDOUT
            )
        self._proc = proc
        base_url = f"http://127.0.0.1:{port}"

        def _ready() -> bool:
            if proc.poll() is not None:
                tail = self.log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
                raise RuntimeError(f"测试服务提前退出（{proc.returncode}）：\n{tail}")
            try:
                with urllib.request.urlopen(base_url + "/api/runs", timeout=1) as resp:
                    return resp.status == 200
            except OSError:
                return False

        _wait_for(_ready, timeout=30, message="测试服务未在 30s 内就绪")
        self.base_url = base_url
        return LiveServer(base_url=base_url, out_root=self.out_root, log_path=self.log_path)

    def kill(self) -> None:
        """硬杀子进程（模拟进程中断），不等待优雅关闭。"""
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)
        self._proc = None

    def stop(self) -> None:
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        self._proc = None

    def release(self, gate: str) -> None:
        (self.control / gate).write_text("1", encoding="utf-8")


@pytest.fixture
def job_server(tmp_path: Path):
    server = _ControlledJobServer(tmp_path / "job-server")
    server.start()
    try:
        yield server
    finally:
        server.stop()


def _submit_job(page, base_url: str) -> str:
    response = page.request.post(
        f"{base_url}/api/jobs",
        data={"url": VIDEO_URL},
    )
    assert response.ok, response.text()
    return response.json()["job_id"]


# ------------------------------------------------------------ 报告导出


def test_report_export_downloads_markdown_and_batch_zip(
    page, live_server: LiveServer, tmp_path: Path
):
    from playwright.sync_api import expect

    page.goto(f"{live_server.base_url}/editorial")
    rows = page.locator("#toc-list a[data-run]")
    expect(rows).to_have_count(2)

    # 单份导出：从特稿区点「导出 MD」直接下载附件
    page.locator(f'#toc-list a[data-run="{RUN_ID}"]').click()
    expect(page.locator("#feature-body .article h2")).to_contain_text(
        "深读测试报告：机制与结论"
    )
    markdown_link = page.locator("#feature-body a.act", has_text="导出 MD")
    expect(markdown_link).to_be_visible()
    with page.expect_download() as download_info:
        markdown_link.click()
    single = download_info.value
    assert single.suggested_filename.endswith(".md")
    single_path = tmp_path / "single.md"
    single.save_as(single_path)
    single_text = single_path.read_text(encoding="utf-8")
    assert "深读测试报告：机制与结论" in single_text
    assert "第一章 机制" in single_text
    assert "这是第一章的正文内容" in single_text

    # 批量导出：勾选全部两期，打包为 ZIP 下载
    page.locator("#batch-toggle").click()
    page.locator("#batch-all").click()
    expect(page.locator("#batch-count")).to_contain_text("2")
    expect(page.locator("#batch-run")).to_be_enabled()
    with page.expect_download() as download_info:
        page.locator("#batch-run").click()
    archive = download_info.value
    assert archive.suggested_filename.startswith("videread-md-")
    assert archive.suggested_filename.endswith(".zip")
    zip_path = tmp_path / archive.suggested_filename
    archive.save_as(zip_path)
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert names == {"深读测试报告：机制与结论.md", "第二期：离线编排验证.md"}
        content = zf.read("深读测试报告：机制与结论.md").decode("utf-8")
        assert "第一章 机制" in content
        other = zf.read("第二期：离线编排验证.md").decode("utf-8")
        assert "第二期：离线编排验证" in other
    expect(page.locator("#toast")).to_contain_text("已导出 2 期")
    expect(page.locator("#batch-toggle")).to_have_text("批量导出")


# ------------------------------------------------------------ 任务中断恢复


def test_running_job_recovers_as_cancelled_after_server_restart(page, job_server):
    from playwright.sync_api import expect

    base_url = job_server.base_url
    job_id = _submit_job(page, base_url)
    _wait_for(
        lambda: (job_server.control / "stage1.ready").exists(),
        message="桩流水线未进入等待阶段",
    )

    page.goto(f"{base_url}/editorial/job/{job_id}")
    expect(page.locator("#job-state")).to_contain_text("印制中")
    expect(page.locator("#job-url")).to_contain_text(VIDEO_URL)
    expect(page.locator("#log")).to_contain_text("[1/8] 下载 ✓ 本地桩")

    job_server.kill()
    restarted = job_server.start()

    page.goto(f"{restarted.base_url}/editorial/job/{job_id}")
    expect(page.locator("#job-state")).to_have_text("已取消")
    expect(page.locator("#job-err")).to_contain_text(
        "失败：服务重启，任务中断 · 已完成的阶段产物保留；重新提交同一视频可断点续跑"
    )
    expect(page.locator("#log")).to_contain_text("[1/8] 下载 ✓ 本地桩")
    expect(page.locator("#log")).to_contain_text("[错误] 服务重启，任务中断")
    expect(page.locator("#job-meta")).to_contain_text("结束")
    actions = page.locator("#job-actions")
    expect(actions).to_contain_text("回到编辑部")
    expect(actions).not_to_contain_text("取消投印")


# ------------------------------------------------------------ SSE 断线恢复


def test_job_sse_streams_live_logs_then_recovers_via_polling(page, job_server):
    from playwright.sync_api import expect

    base_url = job_server.base_url
    job_id = _submit_job(page, base_url)
    _wait_for(
        lambda: (job_server.control / "stage1.ready").exists(),
        message="桩流水线未进入等待阶段",
    )

    sse_requests: list[str] = []
    snapshot_requests: list[str] = []
    page.on(
        "request",
        lambda req: sse_requests.append(req.url) if "/events" in req.url else None,
    )
    page.on(
        "request",
        lambda req: snapshot_requests.append(req.url)
        if req.method == "GET" and req.url.endswith(f"/api/jobs/{job_id}")
        else None,
    )

    job_url = f"{base_url}/editorial/job/{job_id}"
    page.goto(job_url)
    expect(page.locator("#job-state")).to_contain_text("印制中")
    expect(page.locator("#log")).to_contain_text("[1/8] 下载 ✓ 本地桩")
    _wait_for(lambda: bool(sse_requests), message="工单页未建立 SSE 连接")
    assert "/events?after=" in sse_requests[0]

    # 放行第一道闸：新日志经由真实 SSE 实时推到页面（此时尚未启用轮询）
    job_server.release("release1")
    expect(page.locator("#log")).to_contain_text("[4/8] 转写 ✓ 桩转写")
    assert len(snapshot_requests) == 1, "SSE 正常时不应发起快照轮询"

    # 重建连接时拦截 SSE 请求（模拟断线）：页面应退化为快照轮询并收敛终态
    aborted_sse: list[str] = []

    def _abort_sse(route) -> None:
        aborted_sse.append(route.request.url)
        route.abort()

    page.route(re.compile(r".*/api/jobs/[^/]+/events.*"), _abort_sse)
    page.reload()
    expect(page.locator("#job-state")).to_contain_text("印制中")
    expect(page.locator("#log")).to_contain_text("[4/8] 转写 ✓ 桩转写")
    _wait_for(lambda: bool(aborted_sse), message="重连后的 SSE 请求未被拦截")
    after_param = re.search(r"[?&]after=(\d+)", aborted_sse[0])
    assert after_param is not None
    assert int(after_param.group(1)) > 0, "重连应携带快照 seq，只回放增量"
    expect(page.locator("#log .line", has_text="[1/8]")).to_have_count(1)
    expect(page.locator("#log .line", has_text="[4/8]")).to_have_count(1)

    reload_snapshots = len(snapshot_requests)
    job_server.release("release2")
    expect(page.locator("#job-state")).to_have_text("印毕", timeout=8000)
    assert len(snapshot_requests) > reload_snapshots, "断线后应由快照轮询拉到终态"
    expect(page.locator("#log .line")).to_have_text(
        [
            "[1/8] 下载 ✓ 本地桩",
            "[4/8] 转写 ✓ 桩转写",
            "[8/8] 渲染 ✓ report.html",
        ]
    )
    done_link = page.locator("#job-actions a.act", has_text="翻开全文")
    expect(done_link).to_have_attribute("href", f"/read/{RUN_ID}")
