"""OpenAI Whisper ASR 适配层契约测试（离线）：本地假服务 + 真实 openai SDK。

验证 multipart 请求路径 / 鉴权 / 字段 / 文件内容、verbose_json 分段解析、
空转写与可重试错误的重试行为、环境变量优先级、懒加载与分段缓存。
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

import openai
import pytest

import videread.retry as retry_module
from videread.asr.base import AsrSegment
from videread.asr.openai_whisper import OpenAiWhisperAsr
from videread.config import ASR_SEGMENT_TIMEOUT_SEC, Settings, get_settings
from videread.errors import AsrError, UsageError

_USAGE_KEY = "sk-openai-asr"


class _TestHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32


class _FakeOpenAIServer:
    """本机回环假 OpenAI：按脚本依次返回转写响应并记录 multipart 请求。"""

    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []
        self._script: deque[tuple[int, dict[str, object]]] = deque()
        self._lock = threading.Lock()
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                headers = {key.lower(): value for key, value in self.headers.items()}
                with outer._lock:
                    outer.requests.append(
                        {"path": self.path, "headers": headers, "body": raw}
                    )
                    if outer._script:
                        status, payload = outer._script.popleft()
                    else:
                        status, payload = (
                            500,
                            _error_body("no scripted response", "server_error"),
                        )
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return None

        self._httpd = _TestHTTPServer(("127.0.0.1", 0), _Handler)
        self.base_url = f"http://127.0.0.1:{self._httpd.server_address[1]}/v1"
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self._thread.start()

    def enqueue(self, status: int, payload: dict[str, object]) -> None:
        with self._lock:
            self._script.append((status, payload))

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


def _error_body(message: str, error_type: str = "invalid_request_error") -> dict[str, object]:
    return {
        "error": {
            "message": message,
            "type": error_type,
            "param": None,
            "code": None,
        }
    }


def _verbose_body(
    segments: list[dict[str, object]] | None = None,
    *,
    text: str = "完整转写",
) -> dict[str, object]:
    return {
        "task": "transcribe",
        "language": "chinese",
        "duration": 3.0,
        "text": text,
        "segments": segments
        if segments is not None
        else [
            {"id": 0, "seek": 0, "start": 0.0, "end": 1.5, "text": " 第一句 "},
            {"id": 1, "seek": 0, "start": 2.5, "end": 3.0, "text": "第二句"},
            {"id": 2, "seek": 0, "start": 1.0, "end": 2.4, "text": "   "},
        ],
    }


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        retry_module, "time", SimpleNamespace(sleep=lambda _seconds: None)
    )
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    for key in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_ASR_MODEL"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def sdk_ctor_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    real_openai = openai.OpenAI
    calls: list[dict[str, object]] = []

    def _factory(**kwargs: object) -> object:
        calls.append(dict(kwargs))
        return real_openai(max_retries=0, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(openai, "OpenAI", _factory)
    return calls


@pytest.fixture
def server(sdk_ctor_calls: list[dict[str, object]]) -> Iterator[_FakeOpenAIServer]:
    instance = _FakeOpenAIServer()
    try:
        yield instance
    finally:
        instance.close()


def _settings() -> Settings:
    return replace(get_settings(llm_api_key="test-llm-key"), proxy=None)


def _audio(tmp_path: Path) -> Path:
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"RIFFfake-audio-bytes")
    return audio


def _configure(monkeypatch: pytest.MonkeyPatch, server: _FakeOpenAIServer) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", _USAGE_KEY)
    monkeypatch.setenv("OPENAI_BASE_URL", server.base_url)
    monkeypatch.setenv("OPENAI_ASR_MODEL", "whisper-contract")


# ------------------------------------------------------------------ 构造 / 配置


def test_openai_asr_requires_api_key() -> None:
    settings = replace(_settings(), llm_api_key="")

    with pytest.raises(UsageError, match="OPENAI_API_KEY"):
        OpenAiWhisperAsr(settings)


def test_openai_asr_env_defaults_and_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    defaults = OpenAiWhisperAsr(_settings())
    assert defaults.model == "whisper-1"
    assert defaults.base_url == "https://api.openai.com/v1"
    assert defaults.api_key == "test-llm-key"
    assert defaults._client is None

    monkeypatch.setenv("OPENAI_API_KEY", _USAGE_KEY)
    monkeypatch.setenv("OPENAI_BASE_URL", "http://example.test/v1")
    monkeypatch.setenv("OPENAI_ASR_MODEL", "whisper-contract")
    overridden = OpenAiWhisperAsr(_settings())

    assert overridden.model == "whisper-contract"
    assert overridden.base_url == "http://example.test/v1"
    assert overridden.api_key == _USAGE_KEY
    assert overridden._client is None


# ------------------------------------------------------------------ 请求契约


def test_transcribe_sends_multipart_contract_parses_segments_and_caches(
    server: _FakeOpenAIServer,
    sdk_ctor_calls: list[dict[str, object]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(monkeypatch, server)
    server.enqueue(200, _verbose_body())
    audio = _audio(tmp_path)
    cache_dir = tmp_path / "cache"
    messages: list[str] = []
    backend = OpenAiWhisperAsr(
        _settings(), cache_dir=cache_dir, progress=messages.append
    )
    assert sdk_ctor_calls == [], "构造 OpenAiWhisperAsr 时不应提前创建 SDK 客户端"

    segments = backend.transcribe(audio, duration=3.0)

    assert segments == [
        AsrSegment(0.0, 1.5, "第一句"),
        AsrSegment(2.5, 3.0, "第二句"),
    ]
    assert sdk_ctor_calls == [
        {
            "api_key": _USAGE_KEY,
            "base_url": server.base_url,
            "timeout": ASR_SEGMENT_TIMEOUT_SEC,
        }
    ]
    assert len(server.requests) == 1
    request = server.requests[0]
    assert request["path"] == "/v1/audio/transcriptions"
    headers = request["headers"]
    assert headers["authorization"] == f"Bearer {_USAGE_KEY}"
    assert headers["content-type"].startswith("multipart/form-data; boundary=")
    body = request["body"]
    assert isinstance(body, bytes)
    for field, value in [
        ("model", "whisper-contract"),
        ("response_format", "verbose_json"),
        ("timestamp_granularities[]", "segment"),
    ]:
        assert f'name="{field}"'.encode() in body
        assert value.encode() in body
    assert b'filename="audio.wav"' in body
    assert b"RIFFfake-audio-bytes" in body
    assert (cache_dir / "asr.part.000.0-3.jsonl").is_file()

    backend_again = OpenAiWhisperAsr(
        _settings(), cache_dir=cache_dir, progress=messages.append
    )
    assert backend_again.transcribe(audio, duration=3.0) == segments
    assert len(server.requests) == 1
    assert len(sdk_ctor_calls) == 1, "命中分段缓存时不应构造 SDK 客户端"
    assert "第 1 段转写命中缓存，跳过" in messages


# ------------------------------------------------------------------ 重试 / 失败


def test_transcribe_retries_retryable_http_error_then_succeeds(
    server: _FakeOpenAIServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(monkeypatch, server)
    server.enqueue(500, _error_body("Internal server error", "server_error"))
    server.enqueue(
        200,
        _verbose_body(
            [{"id": 0, "seek": 0, "start": 0.0, "end": 2.0, "text": "恢复"}]
        ),
    )

    segments = OpenAiWhisperAsr(_settings()).transcribe(_audio(tmp_path), duration=2.0)

    assert segments == [AsrSegment(0.0, 2.0, "恢复")]
    assert len(server.requests) == 2


def test_transcribe_retries_empty_segments_three_times_then_raises(
    server: _FakeOpenAIServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(monkeypatch, server)
    cache_dir = tmp_path / "cache"
    for _ in range(3):
        server.enqueue(200, _verbose_body([], text=""))

    with pytest.raises(AsrError, match=r"whisper 返回空转写：audio\.wav"):
        OpenAiWhisperAsr(_settings(), cache_dir=cache_dir).transcribe(
            _audio(tmp_path), duration=2.0
        )

    assert len(server.requests) == 3
    assert not list(cache_dir.glob("asr.part.*"))


def test_transcribe_does_not_retry_authentication_error(
    server: _FakeOpenAIServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(monkeypatch, server)
    server.enqueue(
        401,
        _error_body("Incorrect API key provided", "authentication_error"),
    )

    with pytest.raises(openai.AuthenticationError):
        OpenAiWhisperAsr(_settings()).transcribe(_audio(tmp_path), duration=2.0)

    assert len(server.requests) == 1
