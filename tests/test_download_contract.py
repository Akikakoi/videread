"""下载回退链契约测试（离线）：本地假 B 站 HTTP 接口 + yt-dlp 命令边界。

验证 download.py 与外部协议的边界：view / nav / player wbi / pugv 请求与解析、
API 字幕优先与 yt-dlp 回退、CLI 参数拼装与 cookie 失败降级、元信息校验、
音频与定点片段的命令契约。全程不联网、不真正启动 yt-dlp 子进程。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
import pytest

import videread.download as download
from videread.config import Settings, get_settings
from videread.download import (
    DownloadError,
    VideoMeta,
    _api_subtitles,
    _cookies_dict,
    _download_subtitles_into,
    _run_yt_dlp,
    _view_data,
    _view_page_duration,
    _wbi_mixin_key,
    _wbi_sign,
    _yt_dlp,
    download_audio,
    download_video_section,
    fetch_meta,
    fetch_video_info,
    find_audio,
    paywall_snapshot,
)

_BVID = "BV1xx411c7mD"
_VIDEO_URL = f"https://www.bilibili.com/video/{_BVID}"
_MIXIN_KEY = "ea1db124af3c7062474693fa704f4ff8"
_NAV_PAYLOAD = {
    "code": 0,
    "data": {
        "wbi_img": {
            "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
            "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
        }
    },
}


class _TestHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32


class _StubBiliServer:
    """本机回环假 B 站：按路径排队返回脚本响应并记录 GET 请求。"""

    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []
        self._routes: dict[str, deque[tuple[int, object, str]]] = {}
        self._lock = threading.Lock()
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parsed = urlsplit(self.path)
                headers = {key.lower(): value for key, value in self.headers.items()}
                with outer._lock:
                    outer.requests.append(
                        {
                            "path": parsed.path,
                            "query": dict(parse_qsl(parsed.query)),
                            "raw_query": parsed.query,
                            "headers": headers,
                        }
                    )
                    queue = outer._routes.get(parsed.path)
                    if queue:
                        status, payload, content_type = queue.popleft()
                    else:
                        status, payload, content_type = 404, {"error": "no route"}, "application/json"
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


@pytest.fixture(autouse=True)
def _isolate_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")


@pytest.fixture
def server() -> Iterator[_StubBiliServer]:
    instance = _StubBiliServer()
    try:
        yield instance
    finally:
        instance.close()


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "proxy": None,
        "cookies_file": None,
        "cookies_from_browser": None,
        "ffmpeg": None,
    }
    base.update(overrides)
    return replace(get_settings(), **base)


def _completed(
    stdout: str = "",
    stderr: str = "",
    returncode: int = 0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["yt-dlp"], returncode, stdout=stdout, stderr=stderr)


def _write_cookies(path: Path) -> None:
    path.write_text(
        "# Netscape HTTP Cookie File\n"
        "#HttpOnly_.bilibili.com\tTRUE\t/\tTRUE\t0\tSESSDATA\tabc123\n"
        ".example.com\tTRUE\t/\tTRUE\t0\tOTHER\tsecret\n",
        encoding="utf-8",
    )


# ------------------------------------------------------------ yt-dlp CLI 契约


def test_run_yt_dlp_builds_command_with_proxy_cookies_and_ffmpeg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[str], float]] = []

    def fake_run_command(
        cmd: list[str],
        *,
        timeout: float,
        error_cls: type[Exception],
        missing_message: object,
        timeout_message: object,
    ) -> subprocess.CompletedProcess[str]:
        calls.append((list(cmd), timeout))
        assert error_cls is DownloadError
        assert callable(missing_message) and missing_message(None) == "yt-dlp 未安装：请执行 `pip install yt-dlp`"
        assert callable(timeout_message) and timeout_message(12.0, None) == "下载超时（12s）"
        return _completed(stdout="ok")

    monkeypatch.setattr(download.execution, "run_command", fake_run_command)
    settings = _settings(
        proxy="http://127.0.0.1:7890",
        cookies_file="C:/cookies.txt",
        ffmpeg="C:/bin/ffmpeg.exe",
    )

    result = _yt_dlp(["-J", "https://example.test/v"], settings, timeout=42.0)

    assert result.stdout == "ok"
    assert calls == [
        (
            [
                sys.executable,
                "-m",
                "yt_dlp",
                "--no-warnings",
                "--no-playlist",
                "--proxy",
                "http://127.0.0.1:7890",
                "--cookies",
                "C:/cookies.txt",
                "--ffmpeg-location",
                "C:/bin/ffmpeg.exe",
                "-J",
                "https://example.test/v",
            ],
            42.0,
        )
    ]


def test_run_yt_dlp_uses_browser_cookies_or_no_cookie_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_run_command(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        return _completed()

    monkeypatch.setattr(download.execution, "run_command", fake_run_command)
    prefix = [sys.executable, "-m", "yt_dlp", "--no-warnings", "--no-playlist"]

    _run_yt_dlp(["-J", "u"], _settings(cookies_from_browser="edge"), timeout=1.0, use_cookies=True)
    _run_yt_dlp(["-J", "u"], _settings(cookies_from_browser="edge"), timeout=1.0, use_cookies=False)
    _run_yt_dlp(["-J", "u"], _settings(), timeout=1.0, use_cookies=False)

    assert calls == [
        [*prefix, "--cookies-from-browser", "edge", "-J", "u"],
        [*prefix, "-J", "u"],
        [*prefix, "-J", "u"],
    ]


def test_yt_dlp_drops_cookies_and_retries_once_on_cookie_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[str], float, bool]] = []
    results = [
        _completed(stderr="ERROR: Failed to decrypt with DPAPI (cookie database is locked)", returncode=1),
        _completed(stdout="retry-ok"),
    ]

    def fake_run(
        args: list[str], _settings: Settings, *, timeout: float, use_cookies: bool
    ) -> subprocess.CompletedProcess[str]:
        calls.append((list(args), timeout, use_cookies))
        return results.pop(0)

    monkeypatch.setattr(download, "_run_yt_dlp", fake_run)

    result = _yt_dlp(["-J", "u"], _settings(cookies_file="cookies.txt"), timeout=17.0)

    assert result.stdout == "retry-ok"
    assert calls == [(["-J", "u"], 17.0, True), (["-J", "u"], 17.0, False)]


@pytest.mark.parametrize(
    ("overrides", "first", "expected_calls"),
    [
        ({"cookies_file": "cookies.txt"}, _completed(stdout="ok"), [True]),
        (
            {"cookies_file": "cookies.txt"},
            _completed(stderr="ERROR: HTTP Error 404: Not Found", returncode=1),
            [True],
        ),
        (
            {},
            _completed(stderr="ERROR: cookie file unreadable", returncode=1),
            [False],
        ),
    ],
)
def test_yt_dlp_only_falls_back_without_cookies_when_cookie_error(
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict[str, object],
    first: subprocess.CompletedProcess[str],
    expected_calls: list[bool],
) -> None:
    seen: list[bool] = []

    def fake_run(
        _args: list[str], _settings: Settings, *, timeout: float, use_cookies: bool
    ) -> subprocess.CompletedProcess[str]:
        seen.append(use_cookies)
        return first

    monkeypatch.setattr(download, "_run_yt_dlp", fake_run)

    result = _yt_dlp(["-J", "u"], _settings(**overrides))

    assert result is first
    assert seen == expected_calls


def test_yt_dlp_returns_second_failure_when_cookie_retry_also_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    second = _completed(stderr="ERROR: still failed", returncode=2)
    results = [_completed(stderr="ERROR: cookie bad", returncode=1), second]
    monkeypatch.setattr(download, "_run_yt_dlp", lambda *_a, **_k: results.pop(0))

    result = _yt_dlp(["-J", "u"], _settings(cookies_file="cookies.txt"))

    assert result is second


def test_fail_uses_stdout_fallback_and_limits_tail_to_800_chars() -> None:
    long_stdout = "A" * 900 + "TAIL"

    exc = download._fail("操作", _completed(stdout=long_stdout, stderr=""))

    assert str(exc) == "操作失败：" + long_stdout[-800:]
    assert len(str(exc)) == len("操作失败：") + 800


# ------------------------------------------------------------ B 站 HTTP 契约


def test_view_data_degrades_to_none_on_http_and_payload_errors(
    server: _StubBiliServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(download, "_VIEW_API", server.url("/view"))
    server.enqueue("/view", b"not json", content_type="text/plain")
    server.enqueue("/view", {"code": 0, "data": "not-a-dict"})
    server.enqueue("/view", {"code": -404, "message": "not found"})
    server.enqueue("/view", b"{broken", content_type="application/json")

    results = [_view_data(_VIDEO_URL, _settings()) for _ in range(4)]

    assert results == [None, None, None, None]
    assert [request["path"] for request in server.requests] == ["/view"] * 4
    first = server.requests[0]
    assert first["query"] == {"bvid": _BVID}
    assert first["headers"]["user-agent"] == "Mozilla/5.0 (videread)"


def test_view_data_without_bvid_or_network_error_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _view_data("https://www.bilibili.com/cheese/play/ep123", _settings()) is None

    class _BrokenClient:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def __enter__(self) -> object:
            raise httpx.ConnectError("boom")

        def __exit__(self, *_args: object) -> bool:
            return False

    monkeypatch.setattr(download.httpx, "Client", _BrokenClient)
    assert _view_data(_VIDEO_URL, _settings()) is None


def test_fetch_video_info_filters_bad_pages_and_requires_dict_owner(
    server: _StubBiliServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(download, "_VIEW_API", server.url("/view"))
    server.enqueue(
        "/view",
        {
            "code": 0,
            "data": {
                "title": "  标题  ",
                "owner": "not-a-dict",
                "pages": [
                    "junk",
                    {"page": 0, "part": "零页", "duration": 1},
                    {"page": "bad", "part": "坏页", "duration": 1},
                    {"page": 1, "part": " 正片 ", "duration": "12.5"},
                ],
            },
        },
    )

    info = fetch_video_info(_VIDEO_URL, _settings())

    assert info is not None
    assert info.title == "标题"
    assert info.uploader == ""
    assert [(page.page, page.title, page.duration) for page in info.pages] == [(1, "正片", 12.5)]


def test_paywall_snapshot_view_contract_with_dirty_pages(
    server: _StubBiliServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(download, "_VIEW_API", server.url("/view"))
    p2_url = _VIDEO_URL + "?p=2"
    server.enqueue(
        "/view",
        {
            "code": 0,
            "data": {
                "title": " 标题 ",
                "duration": 200.0,
                "is_upower_exclusive": 0,
                "rights": {"ugc_pay": 0},
                "pages": ["junk", {"page": "x"}, {"page": 2, "duration": "42.5"}],
            },
        },
    )
    server.enqueue(
        "/view",
        {
            "code": 0,
            "data": {
                "title": "坏时长",
                "duration": "oops",
                "is_upower_exclusive": "1",
                "pages": [],
            },
        },
    )
    server.enqueue(
        "/view",
        {
            "code": 0,
            "data": {
                "title": "付费稿件",
                "duration": 60,
                "rights": {"ugc_pay": 1},
                "pages": [],
            },
        },
    )

    first = paywall_snapshot(p2_url, _settings())
    second = paywall_snapshot(p2_url, _settings())
    third = paywall_snapshot(_VIDEO_URL, _settings())

    assert first == {
        "paywalled": False,
        "full_duration": 42.5,
        "kind": "charging",
        "title": "标题",
    }
    assert second == {
        "paywalled": True,
        "full_duration": 0.0,
        "kind": "charging",
        "title": "坏时长",
    }
    assert third == {
        "paywalled": True,
        "full_duration": 60.0,
        "kind": "charging",
        "title": "付费稿件",
    }
    assert [request["query"] for request in server.requests] == [{"bvid": _BVID}] * 3


def test_view_page_duration_falls_back_to_top_level_duration() -> None:
    assert _view_page_duration(_VIDEO_URL + "?p=3", {"pages": [{"page": 1, "duration": 10}], "duration": 55}) == 55.0
    assert _view_page_duration(_VIDEO_URL, {"pages": "bad", "duration": "oops"}) == 0.0


def test_paywall_snapshot_cheese_contract_and_failure_branches(
    server: _StubBiliServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(download, "_CHEESE_SEASON_API", server.url("/cheese"))
    cheese_url = "https://www.bilibili.com/cheese/play/ep123"
    server.enqueue(
        "/cheese",
        {
            "code": 0,
            "data": {
                "title": " 付费课程 ",
                "episodes": [
                    {"id": 122, "playable": True, "duration": 10},
                    {"id": 123, "playable": 0, "duration": "88.5"},
                ],
            },
        },
    )
    server.enqueue(
        "/cheese",
        {
            "code": 0,
            "data": {
                "title": "免费试看",
                "episodes": [{"id": 123, "playable": True, "duration": "bad"}],
            },
        },
    )
    server.enqueue("/cheese", {"code": 0, "data": {"title": "无此集", "episodes": []}})
    server.enqueue("/cheese", {"code": -400, "message": "bad"})
    server.enqueue("/cheese", b"not json", content_type="text/plain")

    paywalled = paywall_snapshot(cheese_url, _settings())
    playable = paywall_snapshot(cheese_url, _settings())
    missing_ep = paywall_snapshot(cheese_url, _settings())
    bad_code = paywall_snapshot(cheese_url, _settings())
    bad_json = paywall_snapshot(cheese_url, _settings())

    assert paywalled == {
        "paywalled": True,
        "full_duration": 88.5,
        "kind": "cheese",
        "title": "付费课程",
    }
    assert playable == {
        "paywalled": False,
        "full_duration": 0.0,
        "kind": "cheese",
        "title": "免费试看",
    }
    assert missing_ep is None and bad_code is None and bad_json is None
    assert paywall_snapshot("https://example.com/video", _settings()) is None
    first = server.requests[0]
    assert first["query"] == {"ep_id": "123"}
    assert first["headers"]["referer"] == "https://www.bilibili.com/"


# ------------------------------------------------------------ wbi 与 cookies


def test_wbi_sign_sorts_filters_and_appends_md5(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(download, "time", SimpleNamespace(time=lambda: 1700000000.0))

    signed = _wbi_sign({"foo": "a!b'c(d)e*f", "bar": 2}, "MIXIN")

    assert list(signed) == ["bar", "foo", "wts", "w_rid"]
    assert signed["bar"] == "2"
    assert signed["foo"] == "abcdef"
    assert signed["wts"] == "1700000000"
    expected = hashlib.md5(
        (urlencode({"bar": "2", "foo": "abcdef", "wts": "1700000000"}) + "MIXIN").encode(),
        usedforsecurity=False,
    ).hexdigest()
    assert signed["w_rid"] == expected


def test_wbi_mixin_key_fetches_nav_with_bilibili_cookies(
    server: _StubBiliServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(download, "_NAV_API", server.url("/nav"))
    cookies = tmp_path / "cookies.txt"
    _write_cookies(cookies)
    server.enqueue("/nav", _NAV_PAYLOAD)

    key = _wbi_mixin_key(_settings(cookies_file=str(cookies)))

    assert key == _MIXIN_KEY
    request = server.requests[0]
    assert request["path"] == "/nav"
    cookie_header = request["headers"]["cookie"]
    assert "SESSDATA=abc123" in cookie_header
    assert "OTHER" not in cookie_header


def test_wbi_mixin_key_returns_empty_on_bad_nav(
    server: _StubBiliServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(download, "_NAV_API", server.url("/nav"))
    server.enqueue("/nav", b"not json", content_type="text/plain")
    server.enqueue("/nav", {"code": -101, "data": None})

    assert _wbi_mixin_key(_settings()) == ""
    assert _wbi_mixin_key(_settings()) == ""


def test_cookies_dict_missing_or_unreadable_file_returns_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _cookies_dict(_settings()) == {}
    assert _cookies_dict(_settings(cookies_file=str(tmp_path / "missing.txt"))) == {}

    cookies = tmp_path / "cookies.txt"
    _write_cookies(cookies)

    def boom(*_args: object, **_kwargs: object) -> str:
        raise OSError("permission denied")

    monkeypatch.setattr(Path, "read_text", boom)
    assert _cookies_dict(_settings(cookies_file=str(cookies))) == {}


# ------------------------------------------------------------ 元信息 fetch_meta


def test_fetch_meta_builds_meta_and_downloads_subtitles_when_dir_given(
    server: _StubBiliServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(download, "_VIEW_API", server.url("/view"))
    server.enqueue(
        "/view",
        {
            "code": 0,
            "data": {
                "title": "标题",
                "duration": 65.0,
                "is_upower_exclusive": 0,
                "rights": {"ugc_pay": 0},
                "pages": [{"page": 1, "cid": 111, "duration": 65.0}],
            },
        },
    )
    yt_calls: list[tuple[list[str], float]] = []
    info = {
        "id": _BVID,
        "title": " 标题 ",
        "uploader": "UP主",
        "uploader_id": "uid-1",
        "duration": 65.0,
        "webpage_url": _VIDEO_URL,
        "description": "简介",
    }

    def fake_yt_dlp(args: list[str], _settings: Settings, *, timeout: float = 900) -> subprocess.CompletedProcess[str]:
        yt_calls.append((list(args), timeout))
        return _completed(stdout=json.dumps(info))

    subtitle_calls: list[tuple[str, Path, Settings]] = []
    subtitles = [{"lang": "zh-CN", "path": "subtitle.zh-CN.srt"}]

    def fake_download_subs(url: str, dest: Path, settings: Settings) -> list[dict]:
        subtitle_calls.append((url, dest, settings))
        return subtitles

    monkeypatch.setattr(download, "_yt_dlp", fake_yt_dlp)
    monkeypatch.setattr(download, "_download_subtitles_into", fake_download_subs)
    settings = _settings()
    subtitle_dir = tmp_path / "subs"

    meta = fetch_meta(_VIDEO_URL, settings, subtitle_dir=subtitle_dir)

    assert meta == VideoMeta(
        bvid=_BVID,
        title="标题",
        uploader="UP主",
        duration=65.0,
        url=_VIDEO_URL,
        description="简介",
        uploader_id="uid-1",
        subtitles=subtitles,
    )
    assert yt_calls == [(["-J", "--skip-download", _VIDEO_URL], 180.0)]
    assert subtitle_calls == [(_VIDEO_URL, subtitle_dir, settings)]
    assert server.requests[0]["path"] == "/view"


def test_fetch_meta_falls_back_to_channel_fields_and_allows_over_limit_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(download, "paywall_snapshot", lambda *_a, **_k: None)
    info = {
        "id": "foreign-id",
        "title": "标题",
        "duration": 7300,
        "channel": "频道",
        "channel_id": "cid-7",
    }
    monkeypatch.setattr(download, "_yt_dlp", lambda *_a, **_k: _completed(stdout=json.dumps(info)))

    meta = fetch_meta(_VIDEO_URL, _settings(), enforce_limit=False)

    assert meta == VideoMeta(
        bvid=_BVID,
        title="标题",
        uploader="频道",
        duration=7300.0,
        url=_VIDEO_URL,
        description="",
        uploader_id="cid-7",
        subtitles=[],
    )


def test_fetch_meta_rejects_preview_duration_but_accepts_exact_ratio_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        download,
        "paywall_snapshot",
        lambda *_a, **_k: {
            "paywalled": False,
            "full_duration": 100.0,
            "kind": "charging",
            "title": "标题",
        },
    )
    monkeypatch.setattr(
        download,
        "_yt_dlp",
        lambda *_a, **_k: _completed(
            stdout=json.dumps({"id": _BVID, "title": "标题", "duration": 79.0})
        ),
    )
    with pytest.raises(DownloadError, match="只下载到了"):
        fetch_meta(_VIDEO_URL, _settings())

    monkeypatch.setattr(
        download,
        "_yt_dlp",
        lambda *_a, **_k: _completed(
            stdout=json.dumps({"id": _BVID, "title": "标题", "duration": 80.0})
        ),
    )
    meta = fetch_meta(_VIDEO_URL, _settings())
    assert meta.duration == 80.0


@pytest.mark.parametrize(
    ("completed", "match"),
    [
        (_completed(stderr="ERROR: boom", returncode=1), "获取视频元信息失败：ERROR: boom"),
        (_completed(stdout="{"), "yt-dlp 输出不是合法 JSON"),
        (_completed(stdout="[]"), "未返回单个视频信息"),
        (_completed(stdout='{"title": "x", "duration": 0}'), "视频时长不可用"),
        (
            _completed(stdout='{"title": "x", "duration": 7201}'),
            "超过 2 小时上限",
        ),
        (_completed(stdout='{"title": "   ", "duration": 10}'), "视频标题为空"),
    ],
)
def test_fetch_meta_rejects_bad_metadata(
    monkeypatch: pytest.MonkeyPatch,
    completed: subprocess.CompletedProcess[str],
    match: str,
) -> None:
    monkeypatch.setattr(download, "paywall_snapshot", lambda *_a, **_k: None)
    monkeypatch.setattr(download, "_yt_dlp", lambda *_a, **_k: completed)

    with pytest.raises(DownloadError, match=match):
        fetch_meta(_VIDEO_URL, _settings())


# ------------------------------------------------------------ 字幕 API 与回退


def test_api_subtitles_signs_request_filters_span_and_skips_empty(
    server: _StubBiliServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(download, "time", SimpleNamespace(time=lambda: 1700000000.0))
    monkeypatch.setattr(download, "_VIEW_API", server.url("/view"))
    monkeypatch.setattr(download, "_NAV_API", server.url("/nav"))
    monkeypatch.setattr(download, "_PLAYER_API", server.url("/player"))
    # 假服务器是 127.0.0.1；生产环境的 B 站域名白名单单独测，这里放行本地桩
    monkeypatch.setattr(download, "_is_bili_host", lambda _host: True)
    cookies = tmp_path / "cookies.txt"
    _write_cookies(cookies)
    url = _VIDEO_URL + "?p=2"
    server.enqueue(
        "/view",
        {
            "code": 0,
            "data": {
                "cid": 101,
                "duration": 100,
                "pages": [
                    {"page": 1, "cid": 101, "duration": 100},
                    {"page": 2, "cid": 202, "duration": 34},
                ],
            },
        },
    )
    server.enqueue("/nav", _NAV_PAYLOAD)
    server.enqueue(
        "/player",
        {
            "code": 0,
            "data": {
                "subtitle": {
                    "subtitles": [
                        "junk",
                        {"lan": "", "subtitle_url": server.url("/sub/ignored.json")},
                        {"lan": "ai-zh", "subtitle_url": server.url("/sub/ai.json")},
                        {"lan": "zh-CN", "subtitle_url": server.url("/sub/zh.json")},
                        {"lan": "empty", "subtitle_url": server.url("/sub/empty.json")},
                    ]
                }
            },
        },
    )
    server.enqueue(
        "/sub/zh.json",
        {
            "body": [
                {"from": 0.0, "to": 1.5, "content": "第一句"},
                {"from": 1.5, "to": 3.5, "content": "第二句"},
            ]
        },
    )
    server.enqueue("/sub/ai.json", {"body": [{"from": 0.0, "to": 562.0, "content": "错乱字幕"}]})
    server.enqueue("/sub/empty.json", {"body": []})
    dest = tmp_path / "subs"

    found = _api_subtitles(url, dest, _settings(cookies_file=str(cookies)))

    assert found == [{"lang": "zh-CN", "path": "subtitle.zh-CN.srt"}]
    assert (dest / "subtitle.zh-CN.srt").read_text(encoding="utf-8") == (
        "1\n00:00:00,000 --> 00:00:01,500\n第一句\n\n"
        "2\n00:00:01,500 --> 00:00:03,500\n第二句\n"
    )
    assert not (dest / "subtitle.ai-zh.srt").exists()
    assert not (dest / "subtitle.empty.srt").exists()
    assert [request["path"] for request in server.requests] == [
        "/view",
        "/nav",
        "/player",
        "/sub/ai.json",
        "/sub/zh.json",
        "/sub/empty.json",
    ]
    player = server.requests[2]
    expected_query = _wbi_sign({"bvid": _BVID, "cid": 202}, _MIXIN_KEY)
    assert player["query"] == {key: str(value) for key, value in expected_query.items()}
    assert len(player["query"]["w_rid"]) == 32
    headers = player["headers"]
    assert "SESSDATA=abc123" in headers["cookie"]
    assert "OTHER" not in headers["cookie"]
    assert headers["referer"] == "https://www.bilibili.com/"


def test_api_subtitles_returns_empty_on_missing_cid_or_bad_player(
    server: _StubBiliServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(download, "_VIEW_API", server.url("/view"))
    monkeypatch.setattr(download, "_NAV_API", server.url("/nav"))
    monkeypatch.setattr(download, "_PLAYER_API", server.url("/player"))

    assert _api_subtitles("https://www.bilibili.com/cheese/play/ep123", tmp_path, _settings()) == []

    server.enqueue("/view", {"code": 0, "data": {"pages": [], "cid": 0}})
    assert _api_subtitles(_VIDEO_URL, tmp_path, _settings()) == []

    server.enqueue("/view", {"code": 0, "data": {"cid": 303, "duration": 10, "pages": []}})
    server.enqueue("/nav", _NAV_PAYLOAD)
    server.enqueue("/player", {"code": -101, "message": "not logged in"})
    assert _api_subtitles(_VIDEO_URL, tmp_path, _settings()) == []


def test_download_subtitles_prefers_api_and_skips_ytdlp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = [{"lang": "ai-zh", "path": "subtitle.ai-zh.srt"}]
    monkeypatch.setattr(download, "_api_subtitles", lambda *_a, **_k: found)

    def forbid_yt_dlp(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise AssertionError("API 字幕可用时不应调用 yt-dlp")

    monkeypatch.setattr(download, "_yt_dlp", forbid_yt_dlp)

    assert _download_subtitles_into(_VIDEO_URL, tmp_path / "subs", _settings()) is found


def test_download_subtitles_falls_back_to_ytdlp_with_expected_cli(
    server: _StubBiliServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(download, "_VIEW_API", server.url("/view"))
    monkeypatch.setattr(download, "_NAV_API", server.url("/nav"))
    server.enqueue("/view", b"not json", content_type="text/plain")
    yt_calls: list[tuple[list[str], float]] = []

    def fake_yt_dlp(args: list[str], _settings: Settings, *, timeout: float = 900) -> subprocess.CompletedProcess[str]:
        yt_calls.append((list(args), timeout))
        output_template = Path(args[args.index("-o") + 1])
        (output_template.parent / "subtitle.en.srt").write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8"
        )
        return _completed()

    monkeypatch.setattr(download, "_yt_dlp", fake_yt_dlp)
    dest = tmp_path / "subs"

    found = _download_subtitles_into(_VIDEO_URL, dest, _settings())

    assert found == [{"lang": "en", "path": "subtitle.en.srt"}]
    assert yt_calls == [
        (
            [
                "--skip-download",
                "--write-subs",
                "--sub-langs",
                download._SUBTITLE_LANGS,
                "--convert-subs",
                "srt",
                "-o",
                str(dest / "subtitle.%(ext)s"),
                _VIDEO_URL,
            ],
            300.0,
        )
    ]


# ------------------------------------------------------------ 音频与视频片段


def test_find_audio_prefers_m4a_and_ignores_non_audio_suffixes(tmp_path: Path) -> None:
    assert find_audio(tmp_path) is None

    (tmp_path / "audio.webm").write_bytes(b"webm")
    (tmp_path / "audio.wav").write_bytes(b"wav")
    (tmp_path / "audio.jsonl").write_text("{}", encoding="utf-8")
    assert find_audio(tmp_path) == tmp_path / "audio.webm"

    (tmp_path / "audio.m4a").write_bytes(b"m4a")
    assert find_audio(tmp_path) == tmp_path / "audio.m4a"


def test_download_audio_reuses_existing_file_without_invoking_ytdlp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    existing = tmp_path / "audio.m4a"
    existing.write_bytes(b"m4a")
    monkeypatch.setattr(
        download,
        "_yt_dlp",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("已有音频不应调用 yt-dlp")),
    )

    assert download_audio(_VIDEO_URL, tmp_path, _settings()) == existing


def test_download_audio_invokes_ytdlp_and_returns_produced_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[list[str], float]] = []

    def fake_yt_dlp(args: list[str], _settings: Settings, *, timeout: float = 900) -> subprocess.CompletedProcess[str]:
        calls.append((list(args), timeout))
        (tmp_path / "audio.m4a").write_bytes(b"m4a")
        return _completed()

    monkeypatch.setattr(download, "_yt_dlp", fake_yt_dlp)

    produced = download_audio(_VIDEO_URL, tmp_path, _settings())

    assert produced == tmp_path / "audio.m4a"
    assert calls == [
        (
            [
                "-f",
                "bestaudio[ext=m4a]/bestaudio/best",
                "-o",
                str(tmp_path / "audio.%(ext)s"),
                _VIDEO_URL,
            ],
            900,
        )
    ]


def test_download_audio_raises_on_ytdlp_failure_and_missing_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        download, "_yt_dlp", lambda *_a, **_k: _completed(stderr="ERROR: no audio", returncode=1)
    )
    with pytest.raises(DownloadError, match="下载音频失败：ERROR: no audio"):
        download_audio(_VIDEO_URL, tmp_path / "a1", _settings())

    monkeypatch.setattr(download, "_yt_dlp", lambda *_a, **_k: _completed())
    with pytest.raises(DownloadError, match="未找到音频文件"):
        download_audio(_VIDEO_URL, tmp_path / "a2", _settings())


def test_download_video_section_builds_command_and_returns_clip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[list[str], float]] = []

    def fake_yt_dlp(args: list[str], _settings: Settings, *, timeout: float = 900) -> subprocess.CompletedProcess[str]:
        calls.append((list(args), timeout))
        (tmp_path / "clip.003.mp4").write_bytes(b"video")
        return _completed()

    monkeypatch.setattr(download, "_yt_dlp", fake_yt_dlp)

    clip = download_video_section(
        _VIDEO_URL, tmp_path, 3, 10.0, 4.5, _settings(), max_height=1080
    )

    assert clip == tmp_path / "clip.003.mp4"
    assert calls == [
        (
            [
                "-f",
                "bestvideo[height<=1080][ext=mp4]/bestvideo[height<=1080]/bestvideo",
                "--download-sections",
                "*10.000-14.500",
                "--force-keyframes-at-cuts",
                "-o",
                str(tmp_path / "clip.003.%(ext)s"),
                _VIDEO_URL,
            ],
            600,
        )
    ]


def test_download_video_section_raises_on_failure_and_missing_clip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        download, "_yt_dlp", lambda *_a, **_k: _completed(stderr="ERROR: cut failed", returncode=1)
    )
    with pytest.raises(DownloadError, match="下载视频片段失败：ERROR: cut failed"):
        download_video_section(_VIDEO_URL, tmp_path / "v1", 0, 0.0, 2.0, _settings())

    monkeypatch.setattr(download, "_yt_dlp", lambda *_a, **_k: _completed())
    with pytest.raises(DownloadError, match=r"clip\.000\.\*"):
        download_video_section(_VIDEO_URL, tmp_path / "v2", 0, 0.0, 2.0, _settings())
