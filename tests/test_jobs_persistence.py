"""任务队列 SQLite 落盘用例（全部离线）。

服务重启后的恢复约定：
- queued 任务 → 重新入队并继续执行；
- running 任务 → 进程已消失，置为 cancelled 终态并提示断点续跑。
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from videread.web import jobs

ROOT = Path(__file__).resolve().parents[1]

URL = "https://www.bilibili.com/video/BV1xx411c7mD"
RUN_ID = "BV1xx411c7mD-aaaaaaaa"
REPORT_HTML = "<!DOCTYPE html><html><body><p>report</p></body></html>"


def wait_terminal(job: jobs.Job, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if job.terminal:
            return
        time.sleep(0.01)
    raise AssertionError(f"任务未在 {timeout}s 内结束：state={job.state}")


def fake_pipeline():
    def _run(url: str, *, out_root: Path, progress=print, **_kwargs) -> Path:
        progress("[1/8] 下载 ✓ meta.json")
        run_dir = Path(out_root) / RUN_ID
        run_dir.mkdir(parents=True, exist_ok=True)
        report = run_dir / "report.html"
        report.write_text(REPORT_HTML, encoding="utf-8")
        progress("[8/8] 渲染 ✓ report.html")
        return report

    return _run


def blocking_pipeline(gate: threading.Event):
    """接到 cancel_check 抛出或 gate 放行前一直挂着，模拟执行中的长任务。"""

    def _run(url: str, *, progress=print, cancel_check=None, **_kwargs) -> Path:
        progress("[1/8] 下载 ✓ meta.json")
        for _ in range(500):
            if cancel_check is not None:
                cancel_check()
            if gate.wait(timeout=0.01):
                break
        raise AssertionError("测试应在此之前结束任务")

    return _run


def test_queued_job_survives_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """重启恢复：排队任务被新的 JobManager 接手并跑完，id 不变。"""
    gate = threading.Event()
    monkeypatch.setattr(jobs, "pipeline_run", blocking_pipeline(gate))
    first = jobs.JobManager(tmp_path)
    running = first.submit(url=URL)
    deadline = time.monotonic() + 5
    while running.state != "running" and time.monotonic() < deadline:
        time.sleep(0.01)
    queued = first.submit(url=URL, mode="brief", model_write="model-y")
    assert queued.state == "queued"

    # 服务重启：新的 JobManager 打开同一个 SQLite
    monkeypatch.setattr(jobs, "pipeline_run", fake_pipeline())
    second = jobs.JobManager(tmp_path)

    restored = second.get(queued.id)
    assert restored is not None, "排队任务应从 SQLite 恢复"
    # 恢复出来的任务也要挂落盘钩子，否则运行中进度不会写回 SQLite
    assert restored.persist_hook is not None
    assert restored.mode == "brief"
    assert restored.model_write == "model-y"
    wait_terminal(restored)
    assert restored.state == "done"
    assert restored.run_id == RUN_ID

    # running 任务无法确认死在哪一步：标记为 cancelled 终态
    interrupted = second.get(running.id)
    assert interrupted is not None
    assert interrupted.state == "cancelled"
    assert "续跑" in (interrupted.hint or "")
    gate.set()


def test_writing_model_and_vendor_survive_restart_and_reach_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """按次选择的写作模型 / 厂商端点随任务落盘，重启恢复与执行都不丢失。"""
    seen: list[tuple[str | None, str | None]] = []
    inner = fake_pipeline()

    def _pipeline(
        url: str, *, llm_model_write: str | None = None, llm_base_url: str | None = None, **kwargs
    ):
        seen.append((llm_model_write, llm_base_url))
        return inner(url, **kwargs)

    monkeypatch.setattr(jobs, "pipeline_run", _pipeline)
    manager = jobs.JobManager(tmp_path)
    job = manager.submit(
        url=URL, model_write="model-x", llm_base_url="https://vendor.example/v1/"
    )
    wait_terminal(job)
    assert seen[-1] == ("model-x", "https://vendor.example/v1")

    rows = manager._store.load_all()  # noqa: SLF001 - 用例内窥落盘行
    assert rows[-1]["model_write"] == "model-x"
    assert rows[-1]["llm_base_url"] == "https://vendor.example/v1"
    restored = jobs.Job.from_row(rows[-1], out_root=tmp_path)
    assert restored.model_write == "model-x"
    assert restored.llm_base_url == "https://vendor.example/v1"


def test_logs_and_events_are_capped(tmp_path: Path):
    """长任务的日志与 SSE 回放事件不能无限堆在内存里。"""
    job = jobs.Job(
        url=URL, mode="standard", no_cache=False, keep_audio=False, out_root=tmp_path
    )
    for index in range(600):
        job.progress(f"[1/8] 下载 ✓ 第 {index} 行")

    assert len(job.logs) == jobs._MAX_LOG_LINES  # noqa: SLF001 - 用例内窥上限
    assert job.logs[-1] == "[1/8] 下载 ✓ 第 599 行"
    assert len(job.snapshot()["logs"]) == jobs._MAX_LOG_LINES  # noqa: SLF001

    for index in range(2100):
        job.emit("log", line=f"event-{index}")
    assert len(job._events) <= jobs._MAX_EVENTS  # noqa: SLF001
    assert job.snapshot()["seq"] == 2701  # 1 个 stage + 600 个 progress + 2100 个 emit


def test_manager_close_releases_sqlite_connection(tmp_path: Path):
    manager = jobs.JobManager(tmp_path)
    conn = manager._store._conn  # type: ignore[union-attr]
    manager.close()
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def test_store_adds_new_columns_to_legacy_db(tmp_path: Path):
    """旧版 .jobs.sqlite3 缺列时自动补列，不丢历史任务。"""
    db = tmp_path / ".jobs.sqlite3"
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE jobs (id TEXT PRIMARY KEY, created_at TEXT, finished_at TEXT, "
            "url TEXT, mode TEXT, no_cache INTEGER, keep_audio INTEGER, frames INTEGER, "
            "retry INTEGER, lang TEXT, state TEXT, stage_index INTEGER, run_id TEXT, "
            "exit_code INTEGER, error TEXT, hint TEXT, cancel_requested INTEGER, logs TEXT)"
        )
        conn.execute("INSERT INTO jobs (id, url, mode) VALUES (?, ?, ?)", ("old1", URL, "brief"))

    store = jobs.JobStore(db)
    rows = store.load_all()
    assert len(rows) == 1
    assert rows[0]["model_write"] is None
    assert rows[0]["llm_base_url"] is None


def test_running_job_marked_cancelled_without_zombie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """恢复的 running 任务不进入队列、不占 active 坑位。"""
    monkeypatch.setattr(jobs, "pipeline_run", blocking_pipeline(threading.Event()))
    first = jobs.JobManager(tmp_path)
    running = first.submit(url=URL)
    deadline = time.monotonic() + 5
    while running.state != "running" and time.monotonic() < deadline:
        time.sleep(0.01)

    second = jobs.JobManager(tmp_path)
    restored = second.get(running.id)
    assert restored.state == "cancelled"
    # 恢复不重跑：running 任务只被标记，不会被第二个 manager 再次执行
    assert restored not in second._queue  # noqa: SLF001 - 用例内窥队列
    assert second._active is None  # noqa: SLF001
    # 终态任务不应阻塞新提交
    monkeypatch.setattr(jobs, "pipeline_run", fake_pipeline())
    fresh = second.submit(url=URL)
    wait_terminal(fresh)
    assert fresh.state == "done"


def test_logs_and_progress_persisted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """恢复的任务保留已产生的日志，工单页重开可回放。"""
    gate = threading.Event()
    monkeypatch.setattr(jobs, "pipeline_run", blocking_pipeline(gate))
    manager = jobs.JobManager(tmp_path)
    running = manager.submit(url=URL)
    deadline = time.monotonic() + 5
    while running.state != "running" and time.monotonic() < deadline:
        time.sleep(0.01)

    second = jobs.JobManager(tmp_path)
    restored = second.get(running.id)
    assert any("下载" in line for line in restored.logs)
    gate.set()


def test_terminal_jobs_kept_but_capped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """终态任务留在库里备查且有上限，不会无限膨胀。"""
    monkeypatch.setattr(jobs, "pipeline_run", fake_pipeline())
    manager = jobs.JobManager(tmp_path)
    for index in range(jobs.JobStore._KEEP_TERMINAL + 20):  # noqa: SLF001
        job = manager.submit(url=f"{URL}&t={index}")
        wait_terminal(job)

    with_persist = jobs.JobManager(tmp_path)
    # 终态事件先于落盘发出（见 _finish 注释），读库前等异步 worker 完成落盘裁剪
    deadline = time.monotonic() + 5.0
    rows = with_persist._store.load_all()  # noqa: SLF001
    while len(rows) > jobs.JobStore._KEEP_TERMINAL and time.monotonic() < deadline:  # noqa: SLF001
        time.sleep(0.01)
        rows = with_persist._store.load_all()  # noqa: SLF001
    assert len(rows) <= jobs.JobStore._KEEP_TERMINAL  # noqa: SLF001


def test_store_corruption_degrades_to_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """SQLite 文件损坏时退化为纯内存队列，任务照常可跑。"""
    (tmp_path / ".jobs.sqlite3").write_bytes(b"not a database")
    monkeypatch.setattr(jobs, "pipeline_run", fake_pipeline())
    manager = jobs.JobManager(tmp_path)
    assert manager._store is None  # noqa: SLF001 - 用例内窥降级路径

    job = manager.submit(url=URL)
    wait_terminal(job)
    assert job.state == "done"


def test_persist_failures_do_not_block_job_or_queue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """故障注入：落盘抛异常时内存态仍是权威，当前任务与后续排队任务都能跑完。"""
    monkeypatch.setattr(jobs, "pipeline_run", fake_pipeline())
    manager = jobs.JobManager(tmp_path)
    assert manager._store is not None

    failures = {"count": 0}

    def broken_save(job: jobs.Job, *, prune: bool = False) -> None:
        del job, prune
        failures["count"] += 1
        raise RuntimeError("模拟磁盘故障")

    monkeypatch.setattr(manager._store, "save", broken_save)

    first = manager.submit(url=URL)
    wait_terminal(first)
    assert first.state == "done"
    second = manager.submit(url=URL, mode="brief")
    wait_terminal(second)
    assert second.state == "done"
    assert failures["count"] >= 2


def test_store_rolls_back_failed_prune_transaction(tmp_path: Path):
    """故障注入：终态落盘与裁剪在同一事务，裁剪失败必须整笔回滚。"""
    store = jobs.JobStore(tmp_path / ".jobs.sqlite3")
    try:
        for index in range(jobs.JobStore._KEEP_TERMINAL):  # noqa: SLF001 - 填满保留上限
            job = jobs.Job(
                url=URL,
                mode="standard",
                no_cache=False,
                keep_audio=False,
                out_root=tmp_path,
            )
            job.id = f"old{index:04d}"
            job.state = "done"
            job.finished_at = "2026-01-01 00:00:00"
            store.save(job)

        store._conn.execute(  # noqa: SLF001 - 注入删除失败的数据库触发器
            "CREATE TRIGGER block_delete BEFORE DELETE ON jobs "
            "BEGIN SELECT RAISE(ABORT, 'injected prune failure'); END"
        )
        store._conn.commit()  # noqa: SLF001

        fresh = jobs.Job(
            url=URL,
            mode="standard",
            no_cache=False,
            keep_audio=False,
            out_root=tmp_path,
        )
        fresh.id = "fresh0000001"
        fresh.state = "done"
        fresh.finished_at = "2026-01-01 00:00:01"
        store.save(fresh, prune=True)

        assert store._conn.in_transaction is False, "失败事务必须回滚，不能悬挂在连接上"  # noqa: SLF001
        rows = store.load_all()
        ids = {row["id"] for row in rows}
        assert fresh.id not in ids, "裁剪失败时新增终态也随事务一起回滚"
        assert len(rows) == jobs.JobStore._KEEP_TERMINAL  # noqa: SLF001

        store._conn.execute("DROP TRIGGER block_delete")  # noqa: SLF001
        store._conn.commit()  # noqa: SLF001
        store.save(fresh, prune=True)
        rows = store.load_all()
        ids = {row["id"] for row in rows}
        assert fresh.id in ids
        assert len(rows) == jobs.JobStore._KEEP_TERMINAL  # noqa: SLF001
    finally:
        store.close()


_CRASH_CHILD = r"""
import json, os, sys, threading, time
from pathlib import Path
from videread.web import jobs

out = Path(sys.argv[1])
marker = Path(sys.argv[2])
base_url = sys.argv[3]
gate = threading.Event()

def blocking(url, *, progress=print, cancel_check=None, **kwargs):
    progress("[1/8] 下载 ✓ meta.json")
    gate.wait()
    return out / "x" / "report.html"

jobs.pipeline_run = blocking
manager = jobs.JobManager(out)
first = manager.submit(url=base_url + "&run=first")
deadline = time.monotonic() + 10
while first.state != "running" and time.monotonic() < deadline:
    time.sleep(0.01)
second = manager.submit(url=base_url + "&run=second", mode="brief", model_write="crash-model")

deadline = time.monotonic() + 10
while time.monotonic() < deadline:
    rows = {row["id"]: row["state"] for row in manager._store.load_all()}
    if rows.get(first.id) == "running" and rows.get(second.id) == "queued":
        marker.write_text(
            json.dumps({"running": first.id, "queued": second.id}),
            encoding="utf-8",
        )
        os._exit(0)
    time.sleep(0.01)
os._exit(2)
"""


def _crash_env() -> dict[str, str]:
    env = os.environ.copy()
    src = str(ROOT / "src")
    env["PYTHONPATH"] = src + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    env["PYTHONIOENCODING"] = "utf-8"
    env["LLM_API_KEY"] = "test-llm-key"
    env["DASHSCOPE_API_KEY"] = "test-dashscope-key"
    return env


def test_hard_killed_process_recovers_running_and_queued_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """故障注入：真实子进程执行中被硬杀，重启后 running 澄清为取消、queued 续跑。"""
    out_root = tmp_path / "runs"
    marker = tmp_path / "crash.json"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            _CRASH_CHILD,
            str(out_root),
            str(marker),
            URL,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        env=_crash_env(),
    )
    assert result.returncode == 0, result.stderr
    ids = json.loads(marker.read_text(encoding="utf-8"))

    monkeypatch.setattr(jobs, "pipeline_run", fake_pipeline())
    recovered = jobs.JobManager(out_root)

    interrupted = recovered.get(ids["running"])
    assert interrupted is not None
    assert interrupted.state == "cancelled"
    assert "续跑" in (interrupted.hint or "")

    restored = recovered.get(ids["queued"])
    assert restored is not None, "硬杀重启后排队任务应从 SQLite 恢复"
    assert restored.mode == "brief"
    assert restored.model_write == "crash-model"
    wait_terminal(restored)
    assert restored.state == "done"
    assert restored.run_id == RUN_ID
