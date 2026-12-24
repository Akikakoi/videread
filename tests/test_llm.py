"""LLM 客户端契约测试（离线，本地假 OpenAI 服务 + 真实 openai SDK）。

不走外网、不用假 SDK：验证 llm.py 与 OpenAI Chat Completions 协议的边界契约——
请求路径 / 鉴权 / 请求体、响应与 usage 解析、可重试与不可重试错误分类、
JSON 模式解析，以及懒加载与并发锁。
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import openai
import pytest

import videread.retry as retry_module
from videread.config import Settings, get_settings
from videread.errors import LlmError, UsageError
from videread.report.llm import LlmClient, Usage, strip_code_fence

_USAGE = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}


class _TestHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32


class _FakeOpenAIServer:
    """本机回环上的假 OpenAI 端点：按脚本依次返回响应并记录收到的请求。"""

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
                        {"path": self.path, "headers": headers, "json": json.loads(raw)}
                    )
                    if outer._script:
                        status, payload = outer._script.popleft()
                    else:
                        status, payload = 500, _error_body("no scripted response", "server_error")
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


def _chat_body(
    content: str = "答复",
    *,
    usage: dict[str, int] | None = None,
    choices: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    body: dict[str, object] = {
        "id": "chatcmpl-contract",
        "object": "chat.completion",
        "created": 1700000000,
        "model": "contract-model",
        "choices": (
            choices
            if choices is not None
            else [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                }
            ]
        ),
    }
    if usage is not None:
        body["usage"] = usage
    return body


def _error_body(message: str, error_type: str = "invalid_request_error") -> dict[str, object]:
    return {
        "error": {
            "message": message,
            "type": error_type,
            "param": None,
            "code": None,
        }
    }


def _no_sleep(_seconds: float) -> None:
    return None


@pytest.fixture(autouse=True)
def _isolate_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    # 只替换 retry 模块里的 time，避免全局 time.sleep 被改掉；同时确保回环不走代理
    monkeypatch.setattr(retry_module, "time", SimpleNamespace(sleep=_no_sleep))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")


@pytest.fixture
def sdk_ctor_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    """用真实 OpenAI SDK，但记录构造参数并关闭 SDK 内部重试以隔离重试契约。"""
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


@pytest.fixture
def llm_settings(server: _FakeOpenAIServer) -> Settings:
    return get_settings(
        llm_api_key="sk-contract-test",
        llm_base_url=server.base_url,
        llm_timeout=7.5,
    )


# ------------------------------------------------------------------ 纯函数


def test_usage_accumulates_and_describes() -> None:
    usage = Usage()
    assert usage.total == 0
    assert usage.describe() == "0.0k tokens"

    usage.add(Usage(prompt_tokens=400, completion_tokens=200))
    usage.add(Usage(prompt_tokens=200, completion_tokens=100))

    assert (usage.prompt_tokens, usage.completion_tokens, usage.total) == (600, 300, 900)
    assert usage.describe() == "0.9k tokens"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"a": 1}', '{"a": 1}'),
        ('  {"a": 1}  ', '{"a": 1}'),
        ('```json\n{"a": 1}\n```', '{"a": 1}'),
        ('```\n{"a": 1}\n```', '{"a": 1}'),
        ('```json\n{"a": 1}', '{"a": 1}'),
        ('```json\n{"a": 1}\n```  ', '{"a": 1}'),
    ],
)
def test_strip_code_fence_variants(raw: str, expected: str) -> None:
    assert strip_code_fence(raw) == expected


def test_constructor_requires_llm_api_key() -> None:
    settings = get_settings(llm_api_key="", llm_base_url="http://127.0.0.1:1/v1")

    with pytest.raises(UsageError, match="缺少 LLM_API_KEY"):
        LlmClient(settings)


# ------------------------------------------------------------ 请求 / 响应契约


def test_complete_sends_chat_completions_contract(
    server: _FakeOpenAIServer,
    llm_settings: Settings,
    sdk_ctor_calls: list[dict[str, object]],
) -> None:
    server.enqueue(200, _chat_body("正文", usage=_USAGE))
    client = LlmClient(llm_settings)
    assert sdk_ctor_calls == [], "构造 LlmClient 时不应提前创建 SDK 客户端"

    assert client.complete(system="系统提示", user="用户输入", model="deepseek-chat") == "正文"

    assert sdk_ctor_calls == [
        {
            "api_key": "sk-contract-test",
            "base_url": server.base_url,
            "timeout": 7.5,
        }
    ]
    assert len(server.requests) == 1
    request = server.requests[0]
    assert request["path"] == "/v1/chat/completions"
    headers = request["headers"]
    assert headers["authorization"] == "Bearer sk-contract-test"
    assert headers["content-type"].startswith("application/json")
    assert request["json"] == {
        "model": "deepseek-chat",
        "messages": [
            {"role": "system", "content": "系统提示"},
            {"role": "user", "content": "用户输入"},
        ],
    }
    assert (client.usage.prompt_tokens, client.usage.completion_tokens, client.usage.total) == (
        11,
        7,
        18,
    )


def test_complete_accumulates_usage_and_tolerates_missing_usage(
    server: _FakeOpenAIServer, llm_settings: Settings
) -> None:
    server.enqueue(200, _chat_body("一", usage=_USAGE))
    server.enqueue(200, _chat_body("二"))  # 响应缺 usage：不能崩，也不虚增
    server.enqueue(
        200,
        _chat_body(
            "三",
            usage={"prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10},
        ),
    )
    client = LlmClient(llm_settings)

    replies = [client.complete(system="s", user="u", model="m") for _ in range(3)]

    assert replies == ["一", "二", "三"]
    assert len(server.requests) == 3
    assert (client.usage.prompt_tokens, client.usage.completion_tokens, client.usage.total) == (
        15,
        13,
        28,
    )


# ---------------------------------------------------------------- 重试契约


@pytest.mark.parametrize(
    ("status", "error_type", "message"),
    [
        (429, "rate_limit_error", "Rate limit reached for requests"),
        (500, "server_error", "Internal server error"),
        (503, "server_error", "Service unavailable"),
    ],
)
def test_complete_retries_retryable_http_errors(
    server: _FakeOpenAIServer,
    llm_settings: Settings,
    status: int,
    error_type: str,
    message: str,
) -> None:
    server.enqueue(status, _error_body(message, error_type))
    server.enqueue(200, _chat_body("恢复", usage=_USAGE))

    reply = LlmClient(llm_settings).complete(system="s", user="u", model="m")

    assert reply == "恢复"
    assert len(server.requests) == 2


def test_complete_stops_after_three_attempts(
    server: _FakeOpenAIServer, llm_settings: Settings
) -> None:
    for _ in range(3):
        server.enqueue(500, _error_body("Internal server error", "server_error"))

    with pytest.raises(openai.APIStatusError) as exc_info:
        LlmClient(llm_settings).complete(system="s", user="u", model="m")

    assert exc_info.value.status_code == 500
    assert len(server.requests) == 3


@pytest.mark.parametrize(
    ("status", "error_type", "message"),
    [
        (400, "invalid_request_error", "Invalid model"),
        (401, "authentication_error", "Incorrect API key provided"),
        (429, "insufficient_quota", "You exceeded your current quota"),
    ],
)
def test_complete_does_not_retry_non_retryable_errors(
    server: _FakeOpenAIServer,
    llm_settings: Settings,
    status: int,
    error_type: str,
    message: str,
) -> None:
    """参数错误 / 鉴权失败 / 余额不足即使状态码可重试也不得重发。"""
    server.enqueue(status, _error_body(message, error_type))

    with pytest.raises(openai.APIStatusError) as exc_info:
        LlmClient(llm_settings).complete(system="s", user="u", model="m")

    assert exc_info.value.status_code == status
    assert len(server.requests) == 1


def test_complete_retries_empty_choices_then_raises(
    server: _FakeOpenAIServer, llm_settings: Settings
) -> None:
    for _ in range(3):
        server.enqueue(200, _chat_body(choices=[]))

    with pytest.raises(LlmError, match="LLM 返回空 choices"):
        LlmClient(llm_settings).complete(system="s", user="u", model="m")

    assert len(server.requests) == 3


def test_complete_retries_empty_content_then_raises(
    server: _FakeOpenAIServer, llm_settings: Settings
) -> None:
    for _ in range(3):
        server.enqueue(200, _chat_body(""))

    with pytest.raises(LlmError, match="LLM 返回空内容"):
        LlmClient(llm_settings).complete(system="s", user="u", model="m")

    assert len(server.requests) == 3


# ---------------------------------------------------------------- JSON 模式


def test_complete_json_parses_fenced_object_and_sets_json_mode(
    server: _FakeOpenAIServer, llm_settings: Settings
) -> None:
    fenced = '```json\n{"title": "标题", "sections": []}\n```'
    server.enqueue(200, _chat_body(fenced, usage=_USAGE))

    data, raw = LlmClient(llm_settings).complete_json(system="s", user="u", model="m")

    assert data == {"title": "标题", "sections": []}
    assert raw == fenced
    assert server.requests[0]["json"]["response_format"] == {"type": "json_object"}


def test_complete_json_rejects_malformed_json_without_retry(
    server: _FakeOpenAIServer, llm_settings: Settings
) -> None:
    bad = "这不是 JSON " + "x" * 1200
    server.enqueue(200, _chat_body(bad))

    with pytest.raises(LlmError, match="LLM 输出不是合法 JSON") as exc_info:
        LlmClient(llm_settings).complete_json(system="s", user="u", model="m")

    message = str(exc_info.value)
    assert bad[:1000] in message
    assert bad[:1001] not in message
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("content", "type_name"),
    [("[1, 2]", "list"), ("null", "NoneType"), ('"文本"', "str")],
)
def test_complete_json_rejects_non_object_json(
    server: _FakeOpenAIServer,
    llm_settings: Settings,
    content: str,
    type_name: str,
) -> None:
    server.enqueue(200, _chat_body(content))

    with pytest.raises(LlmError, match=f"LLM 输出了非对象 JSON：{type_name}"):
        LlmClient(llm_settings).complete_json(system="s", user="u", model="m")

    assert len(server.requests) == 1
    assert server.requests[0]["json"]["response_format"] == {"type": "json_object"}


# ---------------------------------------------------------------- 并发安全


def test_sdk_and_usage_are_thread_safe(
    server: _FakeOpenAIServer,
    llm_settings: Settings,
    sdk_ctor_calls: list[dict[str, object]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """多线程同时首调只建一个 SDK 客户端，token 累加不能丢计数。"""
    base_factory = openai.OpenAI
    slow_calls = 0
    slow_guard = threading.Lock()

    def slow_factory(**kwargs: object) -> object:
        nonlocal slow_calls
        with slow_guard:
            slow_calls += 1
        time.sleep(0.05)  # 拉长首次构造窗口，让其他线程有机会撞上锁
        return base_factory(**kwargs)

    monkeypatch.setattr(openai, "OpenAI", slow_factory)

    workers = 6
    for _ in range(workers):
        server.enqueue(
            200,
            _chat_body(
                "并发",
                usage={"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
            ),
        )
    client = LlmClient(llm_settings)
    start = threading.Barrier(workers + 1)

    def _call(index: int) -> str:
        start.wait(timeout=5)
        return client.complete(system="s", user=f"u{index}", model="m")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_call, index) for index in range(workers)]
        start.wait(timeout=5)
        replies = [future.result(timeout=10) for future in futures]

    assert replies == ["并发"] * workers
    assert slow_calls == 1
    assert len(sdk_ctor_calls) == 1
    assert len(server.requests) == workers
    assert client.usage.prompt_tokens == 2 * workers
    assert client.usage.completion_tokens == workers
    assert client.usage.total == 3 * workers
