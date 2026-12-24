"""离线用例的公共夹具。

pipeline.run() 启动即预检 LLM 密钥（避免下载 / ASR 成本白花后才发现缺配置），
因此所有用例统一注入哑密钥，保证测试不依赖本机 .env 的真实内容。
"""

from __future__ import annotations

import pytest

#: 满足内容级魔数/长度校验的最小合法产物，供离线用例伪造缓存命中
MINIMAL_WAV = (
    b"RIFF" + (36).to_bytes(4, "little") + b"WAVE"
    + b"fmt " + (16).to_bytes(4, "little")
    + (1).to_bytes(2, "little")      # PCM
    + (1).to_bytes(2, "little")      # 单声道
    + (16000).to_bytes(4, "little")  # 采样率
    + (32000).to_bytes(4, "little")  # 字节率
    + (2).to_bytes(2, "little")      # 块对齐
    + (16).to_bytes(2, "little")     # 位深
    + b"data" + (0).to_bytes(4, "little")
)
MINIMAL_JPEG = b"\xff\xd8\xff\xd9"


@pytest.fixture(autouse=True)
def _dummy_api_keys(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    if request.node.get_closest_marker("network"):
        # 联网集成用例要读真实密钥（缺密钥时由用例自行 skip），不注入哑值
        return
    monkeypatch.setenv("LLM_API_KEY", "test-llm-key")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-dashscope-key")


@pytest.fixture(autouse=True)
def _close_test_job_stores(monkeypatch: pytest.MonkeyPatch):
    """用例直接构造 JobManager / JobStore 时，退出统一关闭 sqlite3 连接。"""
    from videread.web import jobs

    created: list[jobs.JobManager | jobs.JobStore] = []
    manager_init = jobs.JobManager.__init__
    store_init = jobs.JobStore.__init__

    def track_manager(self: jobs.JobManager, *args: object, **kwargs: object) -> None:
        manager_init(self, *args, **kwargs)  # type: ignore[arg-type]
        created.append(self)

    def track_store(self: jobs.JobStore, *args: object, **kwargs: object) -> None:
        store_init(self, *args, **kwargs)  # type: ignore[arg-type]
        created.append(self)

    monkeypatch.setattr(jobs.JobManager, "__init__", track_manager)
    monkeypatch.setattr(jobs.JobStore, "__init__", track_store)
    yield
    for obj in created:
        obj.close()
