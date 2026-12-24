"""配置边界用例：非法数值不能进后台任务，尤其不能让切段陷入死循环。"""

from __future__ import annotations

import pytest

from videread import audio
from videread.config import get_settings, validate_llm_base_url, validate_llm_endpoint
from videread.errors import AudioError, UsageError


def test_negative_segment_seconds_rejected(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ASR_REALTIME_SEGMENT_SECONDS", "-5")
    with pytest.raises(UsageError, match="不能小于"):
        get_settings()


def test_nonfinite_timeout_rejected(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_TIMEOUT", "nan")
    with pytest.raises(UsageError, match="有限数字"):
        get_settings()


def test_plan_chunks_rejects_nonpositive_limit():
    # 即使调用方绕过配置校验，也不能在后台线程里无限递减 cursor
    with pytest.raises(AudioError, match="切段上限"):
        audio.plan_chunks(100.0, [], limit=0.0)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:11434/v1",
        "http://localhost:1234/v1",
        "http://[::1]:11434/v1",
        "https://api.deepseek.com/v1",
    ],
)
def test_validate_llm_base_url_allows_public_and_loopback(url: str):
    assert validate_llm_base_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.5/v1",
        "http://192.168.1.10:8000/v1",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::ffff:169.254.169.254]/v1",
        "http://0.0.0.0/v1",
        "https://user:pass@example.com/v1",
        "ftp://example.com/v1",
        "https://api.example.com:99999/v1",
        "https://no-such-host.invalid/v1",
    ],
)
def test_validate_llm_base_url_blocks_ssrf_targets(url: str):
    with pytest.raises(UsageError):
        validate_llm_base_url(url)


def test_validate_llm_base_url_checks_dns_result(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "videread.config._resolve_llm_host_ips", lambda _host, _port: ["10.1.2.3"]
    )
    with pytest.raises(UsageError, match="内网"):
        validate_llm_base_url("https://rebind.example.com/v1")
    monkeypatch.setattr(
        "videread.config._resolve_llm_host_ips", lambda _host, _port: ["127.0.0.1"]
    )
    with pytest.raises(UsageError, match="内网"):
        validate_llm_base_url("https://rebind.example.com/v1")


def test_validate_llm_base_url_private_escape_hatch(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("VIDEREAD_ALLOW_PRIVATE_LLM", "1")
    assert validate_llm_base_url("http://192.168.1.10:8000/v1") == "http://192.168.1.10:8000/v1"
    with pytest.raises(UsageError, match="用户名或密码"):
        validate_llm_base_url("https://user:pass@example.com/v1")


def test_validate_llm_endpoint_returns_pinned_ip(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "videread.config._resolve_llm_host_ips", lambda _host, _port: ["93.184.216.34"]
    )
    ep = validate_llm_endpoint("https://rebind.example.com/v1")
    assert ep.url == "https://rebind.example.com/v1"
    assert ep.host == "rebind.example.com"
    assert ep.pinned_ip == "93.184.216.34"

    # 回环与 IP 字面量无需固定
    assert validate_llm_endpoint("http://127.0.0.1:11434/v1").pinned_ip is None
    assert validate_llm_endpoint("https://93.184.216.34/v1").pinned_ip is None
