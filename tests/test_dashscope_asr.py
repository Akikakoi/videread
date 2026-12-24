"""DashScope ASR 适配层契约测试（离线）：本地假 HTTP 服务 + 真实 httpx。

覆盖完整异步链路：getPolicy → OSS 表单上传 → 提交异步任务 → 轮询 → 拉取转写；
请求头 / 请求体 / multipart 字段、重试分类、轮询退避与超时、错误分支、分段缓存。
"""

from __future__ import annotations

import json
import threading
from collections import deque
from collections.abc import Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

import videread.retry as retry_module
from videread.asr import dashscope as dashscope_module
from videread.asr.base import AsrSegment
from videread.asr.dashscope import DashScopeAsr
from videread.config import ASR_SEGMENT_TIMEOUT_SEC, Settings, get_settings
from videread.errors import AsrError, CancelledError, UsageError

_API_KEY = "test-dashscope-key"
_MODEL = "paraformer-v2"


class _TestHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32


class _StubDashScopeServer:
    """本机回环假 DashScope + OSS：按路径排队响应并记录请求（含原始 body）。"""

    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []
        self._routes: dict[str, deque[tuple[int, object, str]]] = {}
        self._lock = threading.Lock()
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length) if length else b""
                parsed = urlsplit(self.path)
                headers = {key.lower(): value for key, value in self.headers.items()}
                with outer._lock:
                    outer.requests.append(
                        {
                            "method": method,
                            "path": parsed.path,
                            "query": dict(parse_qsl(parsed.query)),
                            "headers": headers,
                            "body": raw_body,
                            "text": raw_body.decode("utf-8", errors="replace"),
                        }
                    )
                    queue = outer._routes.get(parsed.path)
                    if queue:
                        status, payload, content_type = queue.popleft()
                    else:
                        status, payload, content_type = (
                            404,
                            {"error": "no route"},
                            "application/json",
                        )
                if isinstance(payload, bytes):
                    raw = payload
                elif isinstance(payload, str):
                    raw = payload.encode("utf-8")
                else:
                    raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

            def log_message(self, format: str, *args: object) -> None:
                return None

        self._httpd = _TestHTTPServer(("127.0.0.1", 0), _Handler)
        self.base_url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self._thread.start()

    def enqueue(
        self,
        path: str,
        payload: object,
        *,
        status: int = 200,
        content_type: str = "application/json",
    ) -> None:
        with self._lock:
            self._routes.setdefault(path, deque()).append((status, payload, content_type))

    def url(self, path: str) -> str:
        return self.base_url + path

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []
        self.step: float | None = None

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += self.step if self.step is not None else seconds


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> _FakeClock:
    fake_clock = _FakeClock()
    monkeypatch.setattr(retry_module, "time", SimpleNamespace(sleep=lambda _seconds: None))
    monkeypatch.setattr(dashscope_module, "time", fake_clock)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    return fake_clock


@pytest.fixture
def server() -> Iterator[_StubDashScopeServer]:
    instance = _StubDashScopeServer()
    try:
        yield instance
    finally:
        instance.close()


def _settings(server: _StubDashScopeServer, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "dashscope_api_key": _API_KEY,
        "dashscope_base_url": server.base_url + "/api/v1",
        "dashscope_model": _MODEL,
        "dashscope_language": "zh",
        "asr_max_concurrency": 1,
    }
    values.update(overrides)
    return replace(get_settings(**values), proxy=None)


def _policy(server: _StubDashScopeServer, **overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "upload_host": server.url("/oss-upload"),
        "upload_dir": "dashscope-test/",
        "policy": "policy-doc",
        "oss_access_key_id": "AKID",
        "signature": "sig==",
        "x_oss_object_acl": "private",
        "x_oss_forbid_overwrite": "true",
    }
    data.update(overrides)
    return {"data": data}


def _audio(tmp_path: Path) -> Path:
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"RIFFfake-audio-bytes")
    return audio


# ------------------------------------------------------------ 完整异步链路


def test_transcribe_full_async_contract_and_part_cache(
    server: _StubDashScopeServer, tmp_path: Path, clock: _FakeClock
) -> None:
    audio = _audio(tmp_path)
    cache_dir = tmp_path / "cache"
    result_url = server.url("/result.json")
    server.enqueue("/api/v1/uploads", _policy(server))
    server.enqueue("/oss-upload", "<PostResponse/>", content_type="application/xml")
    server.enqueue(
        "/api/v1/services/audio/asr/transcription",
        {"output": {"task_id": "task-123"}},
    )
    server.enqueue("/api/v1/tasks/task-123", {"output": {"task_status": "RUNNING"}})
    server.enqueue(
        "/api/v1/tasks/task-123",
        {
            "output": {
                "task_status": "SUCCEEDED",
                "results": [
                    {"subtask_status": "FAILED", "transcription_url": server.url("/wrong.json")},
                    {"subtask_status": "SUCCEEDED", "transcription_url": result_url},
                ],
            }
        },
    )
    server.enqueue(
        "/result.json",
        {
            "transcripts": [
                {
                    "sentences": [
                        {"begin_time": 100, "end_time": 1500, "text": " 第一句 "},
                        {"begin_time": 2000, "end_time": 3000, "text": "第二句"},
                        {"start": 4.5, "end": 5.5, "text": "秒单位"},
                        {"text": "零时间"},
                        {"begin_time": 6000, "end_time": 6500, "text": "   "},
                    ]
                },
                {
                    "sentences": [],
                    "text": "兜底文本",
                    "content_duration_in_milliseconds": 2500,
                },
                {"sentences": [], "text": "无时长兜底"},
                {"sentences": [], "text": ""},
            ]
        },
    )

    messages: list[str] = []
    backend = DashScopeAsr(
        _settings(server), cache_dir=cache_dir, progress=messages.append
    )

    segments = backend.transcribe(audio, duration=10.0)

    assert segments == [
        AsrSegment(0.1, 1.5, "第一句"),
        AsrSegment(2.0, 3.0, "第二句"),
        AsrSegment(4.5, 5.5, "秒单位"),
        AsrSegment(0.0, 0.0, "零时间"),
        AsrSegment(0.0, 2.5, "兜底文本"),
        AsrSegment(0.0, 0.0, "无时长兜底"),
    ]
    assert (cache_dir / "asr.part.000.0-10.jsonl").is_file()
    assert [request["path"] for request in server.requests] == [
        "/api/v1/uploads",
        "/oss-upload",
        "/api/v1/services/audio/asr/transcription",
        "/api/v1/tasks/task-123",
        "/api/v1/tasks/task-123",
        "/result.json",
    ]
    assert clock.sleeps == [2.0]

    policy, upload, submit, first_poll, second_poll, result = server.requests

    assert policy["method"] == "GET"
    assert policy["query"] == {"action": "getPolicy", "model": _MODEL}
    assert policy["headers"]["authorization"] == f"Bearer {_API_KEY}"
    assert "x-dashscope-async" not in policy["headers"]

    assert upload["method"] == "POST"
    assert upload["headers"]["content-type"].startswith("multipart/form-data; boundary=")
    upload_body = upload["body"]
    assert isinstance(upload_body, bytes)
    for field, value in [
        ("key", "dashscope-test/audio.wav"),
        ("policy", "policy-doc"),
        ("OSSAccessKeyId", "AKID"),
        ("signature", "sig=="),
        ("success_action_status", "200"),
        ("x-oss-object-acl", "private"),
        ("x-oss-forbid-overwrite", "true"),
    ]:
        assert f'name="{field}"'.encode() in upload_body
        assert value.encode() in upload_body
    assert b'name="file"' in upload_body
    assert b'filename="audio.wav"' in upload_body
    assert b"RIFFfake-audio-bytes" in upload_body

    assert submit["method"] == "POST"
    assert submit["headers"]["authorization"] == f"Bearer {_API_KEY}"
    assert submit["headers"]["x-dashscope-async"] == "enable"
    assert submit["headers"]["x-dashscope-ossresourceresolve"] == "enable"
    assert submit["headers"]["content-type"].startswith("application/json")
    assert json.loads(str(submit["text"])) == {
        "model": _MODEL,
        "input": {"file_urls": ["oss://dashscope-test/audio.wav"]},
        "parameters": {"channel_id": [0], "language_hints": ["zh"]},
    }

    assert first_poll["method"] == "GET"
    assert first_poll["headers"]["authorization"] == f"Bearer {_API_KEY}"
    assert "x-dashscope-async" not in first_poll["headers"]
    assert second_poll["path"] == "/api/v1/tasks/task-123"

    assert result["method"] == "GET"
    assert "authorization" not in result["headers"]

    backend_again = DashScopeAsr(
        _settings(server), cache_dir=cache_dir, progress=messages.append
    )
    assert backend_again.transcribe(audio, duration=10.0) == segments
    assert len(server.requests) == 6
    assert "第 1 段转写命中缓存，跳过" in messages


def test_task_parameters_and_headers_contract(server: _StubDashScopeServer) -> None:
    backend = DashScopeAsr(_settings(server, dashscope_language="auto"))

    assert backend._task_parameters() == {"channel_id": [0]}
    assert backend._headers() == {"Authorization": f"Bearer {_API_KEY}"}
    assert backend._headers(async_task=True) == {
        "Authorization": f"Bearer {_API_KEY}",
        "X-DashScope-Async": "enable",
    }


def test_missing_api_key_raises_usage_error(server: _StubDashScopeServer) -> None:
    settings = replace(_settings(server), dashscope_api_key="")

    with pytest.raises(UsageError, match="DASHSCOPE_API_KEY"):
        DashScopeAsr(settings)


def test_transcribe_raises_when_chunk_returns_empty(
    server: _StubDashScopeServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audio = _audio(tmp_path)
    backend = DashScopeAsr(_settings(server), cache_dir=tmp_path / "cache")
    monkeypatch.setattr(backend, "_transcribe_file", lambda _audio: [])

    with pytest.raises(AsrError, match=r"第 1 段 ASR 返回空结果：audio\.wav"):
        backend.transcribe(audio, duration=5.0)


# ------------------------------------------------------------ 上传 / 提交重试


def test_upload_retries_after_transient_policy_error(
    server: _StubDashScopeServer, tmp_path: Path
) -> None:
    server.enqueue("/api/v1/uploads", "upstream busy", status=503, content_type="text/plain")
    server.enqueue("/api/v1/uploads", _policy(server))
    server.enqueue("/oss-upload", "<PostResponse/>", content_type="application/xml")
    backend = DashScopeAsr(_settings(server))

    url = backend._upload(_audio(tmp_path))

    assert url == "oss://dashscope-test/audio.wav"
    assert [request["path"] for request in server.requests] == [
        "/api/v1/uploads",
        "/api/v1/uploads",
        "/oss-upload",
    ]


def test_upload_retries_three_times_on_upload_http_failure(
    server: _StubDashScopeServer, tmp_path: Path
) -> None:
    for _ in range(3):
        server.enqueue("/api/v1/uploads", _policy(server))
        server.enqueue("/oss-upload", "denied", status=403, content_type="text/plain")
    backend = DashScopeAsr(_settings(server))

    with pytest.raises(AsrError, match="文件上传失败（HTTP 403）"):
        backend._upload(_audio(tmp_path))

    assert len(server.requests) == 6
    assert [request["path"] for request in server.requests].count("/api/v1/uploads") == 3
    assert [request["path"] for request in server.requests].count("/oss-upload") == 3


def test_upload_retries_three_times_when_upload_host_missing(
    server: _StubDashScopeServer, tmp_path: Path
) -> None:
    for _ in range(3):
        server.enqueue("/api/v1/uploads", {"data": {"upload_dir": "x/"}})
    backend = DashScopeAsr(_settings(server))

    with pytest.raises(AsrError, match="未返回 upload_host"):
        backend._upload(_audio(tmp_path))

    assert len(server.requests) == 3
    assert all(request["path"] == "/api/v1/uploads" for request in server.requests)


def test_check_rejects_http_error_and_non_json() -> None:
    backend = DashScopeAsr.__new__(DashScopeAsr)
    request = httpx.Request("GET", "http://stub.local/")

    with pytest.raises(AsrError, match="DashScope getPolicy 失败（HTTP 500）：boom"):
        backend._check(
            httpx.Response(500, text="boom", request=request),
            "getPolicy",
        )

    long_error = httpx.Response(500, text="x" * 700, request=request)
    with pytest.raises(AsrError) as exc_info:
        backend._check(long_error, "getPolicy")
    assert "x" * 500 in str(exc_info.value)
    assert "x" * 501 not in str(exc_info.value)

    with pytest.raises(AsrError, match="DashScope 查询转写任务 返回非 JSON：<html>"):
        backend._check(
            httpx.Response(200, text="<html>", request=request),
            "查询转写任务",
        )


def test_submit_retries_three_times_when_task_id_missing(
    server: _StubDashScopeServer,
) -> None:
    for _ in range(3):
        server.enqueue("/api/v1/services/audio/asr/transcription", {"output": {}})
    backend = DashScopeAsr(_settings(server))

    with pytest.raises(AsrError, match="未返回 task_id"):
        backend._submit("oss://dashscope-test/audio.wav")

    assert len(server.requests) == 3
    assert all(request["method"] == "POST" for request in server.requests)


# ------------------------------------------------------------ 任务轮询


def test_await_task_polls_with_backoff_and_caps_interval(
    server: _StubDashScopeServer, clock: _FakeClock
) -> None:
    task_path = "/api/v1/tasks/task-backoff"
    for _ in range(6):
        server.enqueue(task_path, {"output": {"task_status": "RUNNING"}})
    result_url = server.url("/result.json")
    server.enqueue(
        task_path,
        {
            "output": {
                "task_status": "SUCCEEDED",
                "results": [
                    {"subtask_status": "SUCCEEDED", "transcription_url": result_url}
                ],
            }
        },
    )
    backend = DashScopeAsr(_settings(server))

    url = backend._await_task("task-backoff")

    assert url == result_url
    assert clock.sleeps == [2.0, 3.0, 4.5, 6.75, 10.0, 10.0]
    assert len(server.requests) == 7


@pytest.mark.parametrize("status", ["FAILED", "CANCELED"])
def test_await_task_raises_on_terminal_failure(
    server: _StubDashScopeServer, status: str
) -> None:
    task_path = "/api/v1/tasks/task-failed"
    server.enqueue(
        task_path,
        {
            "output": {
                "task_status": status,
                "code": "TaskFailed",
                "message": "engine error",
            }
        },
    )
    backend = DashScopeAsr(_settings(server))

    with pytest.raises(AsrError, match=f"转写任务 {status}：TaskFailed engine error"):
        backend._await_task("task-failed")

    assert len(server.requests) == 1


def test_await_task_raises_when_succeeded_without_transcription(
    server: _StubDashScopeServer,
) -> None:
    task_path = "/api/v1/tasks/task-empty"
    server.enqueue(
        task_path,
        {
            "output": {
                "task_status": "SUCCEEDED",
                "results": [{"subtask_status": "FAILED"}],
            }
        },
    )
    backend = DashScopeAsr(_settings(server))

    with pytest.raises(AsrError, match="任务成功但没有转写结果"):
        backend._await_task("task-empty")


def test_await_task_times_out(
    server: _StubDashScopeServer, clock: _FakeClock
) -> None:
    task_path = "/api/v1/tasks/task-timeout"
    server.enqueue(task_path, {"output": {"task_status": "RUNNING"}})
    server.enqueue(task_path, {"output": {"task_status": "RUNNING"}})
    clock.step = 1000.0
    backend = DashScopeAsr(_settings(server))

    with pytest.raises(
        AsrError,
        match=f"转写任务超时（{ASR_SEGMENT_TIMEOUT_SEC:.0f}s）：task-timeout",
    ):
        backend._await_task("task-timeout")

    assert clock.sleeps == [2.0]
    assert len(server.requests) == 2


# ------------------------------------------------------------ 转写结果拉取


def test_fetch_transcription_rejects_http_non_json_and_empty(
    server: _StubDashScopeServer,
) -> None:
    server.enqueue("/result.json", "server error", status=500, content_type="text/plain")
    server.enqueue("/result.json", b"<html>", content_type="text/html")
    server.enqueue("/result.json", {"transcripts": []})
    backend = DashScopeAsr(_settings(server))
    url = server.url("/result.json")

    with pytest.raises(AsrError, match="下载转写结果失败（HTTP 500）：server error"):
        backend._fetch_transcription(url)

    with pytest.raises(AsrError, match="转写结果不是合法 JSON"):
        backend._fetch_transcription(url)

    with pytest.raises(AsrError, match="转写结果没有可用分段"):
        backend._fetch_transcription(url)

    assert len(server.requests) == 3
    assert all("authorization" not in request["headers"] for request in server.requests)


def test_await_task_checks_cancel_check(server: _StubDashScopeServer) -> None:
    """取消不必等 600s 轮询超时：每个轮询点都检查取消。"""

    def _cancel() -> None:
        raise CancelledError("用户取消")

    backend = DashScopeAsr(_settings(server), cancel_check=_cancel)
    with pytest.raises(CancelledError, match="用户取消"):
        backend._await_task("task-1")

    assert server.requests == []
    backend.close()


def test_close_releases_http_client(server: _StubDashScopeServer) -> None:
    backend = DashScopeAsr(_settings(server))
    assert not backend._client.is_closed
    backend.close()
    assert backend._client.is_closed
