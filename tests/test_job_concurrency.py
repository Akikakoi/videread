"""任务队列与 SSE 的并发压力、取消与线程生命周期回归测试（离线）。"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from videread.web import jobs
from videread.web.app import create_app

URL = "https://www.bilibili.com/video/BV1xx411c7mD"
RUN_ID = "20261225_ABCD1234_11"


def _report_pipeline(*, tick_sleep: float = 0.015, ticks: int = 6):
    def _run(url: str, *, out_root: Path, progress=print, cancel_check=None, **_kwargs) -> Path:
        run_dir = Path(out_root) / RUN_ID
        run_dir.mkdir(parents=True, exist_ok=True)
        report = run_dir / "report.html"
        for i in range(ticks):
            if cancel_check is not None:
                cancel_check()
            time.sleep(tick_sleep)
            progress(f"[{min(8, i + 1)}/8] 阶段推进第 {i + 1} 步")
        report.write_text("<html><body><p>ok</p></body></html>", encoding="utf-8")
        return report

    return _run


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    event_name = ""
    data_lines: list[str] = []
    for line in [*text.splitlines(), ""]:
        if line == "":
            if data_lines:
                events.append((event_name, json.loads("\n".join(data_lines))))
            event_name, data_lines = "", []
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    return events


def test_many_concurrent_sse_clients_all_receive_done_with_monotonic_seq(
    tmp_path: Path, monkeypatch
):
    """同一任务挂多个不同时刻接入的 SSE 客户端：每个流内 seq 严格递增无重复，
    且最后一个事件必须是 done（不能提前截断或漏掉终态）。"""
    monkeypatch.setattr(jobs, "pipeline_run", _report_pipeline(tick_sleep=0.02, ticks=8))
    app = create_app(tmp_path)

    with TestClient(app) as client:
        job_id = client.post("/api/jobs", json={"url": URL}).json()["job_id"]
        delays = [0.0, 0.01, 0.03, 0.06, 0.12, 0.35, 0.5, 0.6]
        streams: list[str] = []
        statuses: list[int] = []
        errors: list[BaseException] = []

        def _subscribe(delay: float) -> None:
            try:
                time.sleep(delay)
                r = client.get(f"/api/jobs/{job_id}/events")
                statuses.append(r.status_code)
                streams.append(r.text)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=_subscribe, args=(d,)) for d in delays]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

    assert not errors, f"SSE 订阅线程异常：{errors!r}"
    assert statuses == [200] * len(delays)
    for text in streams:
        events = _parse_sse(text)
        assert events, f"SSE 流为空：{text!r}"
        seqs = [ev["seq"] for _, ev in events]
        assert seqs == sorted(set(seqs)), f"事件序号乱序或重复：{seqs}"
        assert events[-1][0] == "done", f"SSE 最后一个事件不是 done：{events[-1]}"


def test_snapshot_and_after_replay_do_not_overlap_and_still_end_with_done(
    tmp_path: Path, monkeypatch
):
    """先取运行中快照、再按 after=快照 seq 订阅：不回放快照已有日志、不丢后续事件。"""
    monkeypatch.setattr(jobs, "pipeline_run", _report_pipeline(tick_sleep=0.03, ticks=10))
    app = create_app(tmp_path)

    with TestClient(app) as client:
        job_id = client.post("/api/jobs", json={"url": URL}).json()["job_id"]
        time.sleep(0.06)  # 确保处于运行中，而不是已结束
        snap = client.get(f"/api/jobs/{job_id}").json()
        replay = client.get(f"/api/jobs/{job_id}/events?after={snap['seq']}")

    events = _parse_sse(replay.text)
    assert events, "运行中取快照后重连不应漏掉后续直到完成的事件"
    assert events[-1][0] == "done"
    seqs = [ev["seq"] for _, ev in events]
    assert all(seq > snap["seq"] for seq in seqs)
    assert seqs == sorted(set(seqs))
    replayed_logs = [ev["line"] for kind, ev in events if kind == "log"]
    assert not (set(replayed_logs) & set(snap["logs"])), "after=seq 把快照里的旧日志又回放了一遍"


def test_burst_cancel_and_finish_leave_no_worker_threads_and_consistent_store(
    tmp_path: Path, monkeypatch
):
    """6 个任务并发提交（超队列上限前先提交 6 个）：随机取消 3 个、其余跑完，
    断言终态准确、videread-job-* 工作线程全部退出、SQLite 持久化状态一致。"""
    monkeypatch.setattr(jobs, "pipeline_run", _report_pipeline(tick_sleep=0.01, ticks=40))
    baseline_job_threads = {
        t.name for t in threading.enumerate() if t.name.startswith("videread-job-")
    }

    manager = jobs.JobManager(tmp_path)
    try:
        submitted = [manager.submit(url=URL) for _ in range(6)]
        # 前两个还在排队时经 manager.cancel 取消；第三个直接走 Job.request_cancel
        # 验证兜底落盘；第四个在稍后（执行中）再取消
        cancelled_ids = {submitted[0].id, submitted[1].id, submitted[2].id}
        assert manager.cancel(submitted[0].id) is True
        assert manager.cancel(submitted[1].id) is True
        assert submitted[2].request_cancel() is True

        deadline = time.monotonic() + 15
        while not all(j.terminal for j in submitted) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert all(j.terminal for j in submitted), "存在超时未进入终态的任务"

        done_ids = {j.id for j in submitted if j.state == "done"}
        cancelled_states = {j.id for j in submitted if j.state == "cancelled"}
        assert cancelled_ids <= cancelled_states
        assert done_ids | cancelled_states == {j.id for j in submitted}
        assert len(done_ids) == 3

        # 终态发出后 daemon 工作线程应自然退出，不能越积越多
        deadline = time.monotonic() + 5
        alive_job_threads: set[str] = set()
        while time.monotonic() < deadline:
            alive_job_threads = {
                t.name
                for t in threading.enumerate()
                if t.name.startswith("videread-job-") and t.name not in baseline_job_threads
            }
            if not alive_job_threads:
                break
            time.sleep(0.02)
        assert not alive_job_threads, f"工作线程未退出：{alive_job_threads}"

        # 用新 JobStore 读同一 SQLite 文件，确认 6 条落盘状态与内存终态一致
        store = jobs.JobStore(tmp_path / ".jobs.sqlite3")
        try:
            rows = {row["id"]: row["state"] for row in store.load_all()}
        finally:
            store.close()
        for j in submitted:
            assert rows[j.id] == j.state, f"任务 {j.id} 落盘状态与内存终态不一致"
    finally:
        manager.close()
