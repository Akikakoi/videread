"""download 模块用例（全部离线）：分P 链接改写与分P 列表探测的降级行为。"""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from videread import download
from videread.config import Settings
from videread.errors import DownloadError

URL = "https://www.bilibili.com/video/BV1xx411c7mD"


# ---------------------------------------------------------------- page_url


@pytest.mark.parametrize(
    ("url", "page", "expected"),
    [
        # 普通追加
        (URL, 2, URL + "?p=2"),
        # 已有 p 参数则替换，不叠加
        (URL + "?p=2", 3, URL + "?p=3"),
        (URL + "?p=9&t=120", 4, URL + "?t=120&p=4"),
        # p=1 移除参数：裸链接与 ?p=1 必须同一 run-id，缓存不能劈成两半
        (URL + "?p=3", 1, URL),
        (URL + "?p=3&t=120", 1, URL + "?t=120"),
        # page <= 1 且无参数时原样返回
        (URL, 0, URL),
        (URL, -1, URL),
    ],
)
def test_page_url_rewrites_p_param(url: str, page: int, expected: str):
    assert download.page_url(url, page) == expected


def test_page_url_ignores_non_p_query_params():
    url = URL + "?share_source=copy&t=42"
    rewritten = download.page_url(url, 2)
    assert "p=2" in rewritten
    assert "share_source=copy" in rewritten
    assert "t=42" in rewritten


# ------------------------------------------------------------ current_page


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (URL, 1),
        (URL + "?p=2", 2),
        (URL + "?p=abc", 1),  # 非法值按第 1 个分P
        (URL + "?t=120", 1),
    ],
)
def test_current_page_parses_p_param(url: str, expected: int):
    assert download.current_page(url) == expected


# --------------------------------------------------------- fetch_video_info


def _settings() -> Settings:
    return download.get_settings()


def test_read_meta_rejects_non_object_and_filters_bad_subtitles(tmp_path: Path):
    with pytest.raises(ValueError, match="顶层必须是对象"):
        download.VideoMeta.from_dict([])  # type: ignore[arg-type]

    bad = tmp_path / "meta.json"
    bad.write_text("[]", encoding="utf-8")
    with pytest.raises(DownloadError, match=r"不是合法 meta\.json"):
        download.read_meta(bad)

    meta = download.VideoMeta.from_dict(
        {
            "title": "T",
            "url": URL,
            "subtitles": [
                "坏条目",
                {"lang": "zh-CN", "path": "subtitle.zh-CN.srt"},
            ],
        }
    )
    assert meta.subtitles == [{"lang": "zh-CN", "path": "subtitle.zh-CN.srt"}]


@pytest.mark.parametrize(
    "url",
    [
        "https://b23.tv/abc123",          # 短链拿不到 BV 号
        "https://example.com/not-bili",   # 站外链接
        "not-a-url",
    ],
)
def test_fetch_video_info_skips_urls_without_bvid(url: str):
    assert download.fetch_video_info(url, _settings()) is None


def test_fetch_video_info_degrades_to_none_on_bad_payload(
    monkeypatch: pytest.MonkeyPatch,
):
    """接口异常 / 非 0 返回码 / 结构不符都按「无概要信息」处理，不抛错。"""

    class _FakeResponse:
        def json(self) -> object:
            return {"code": -404, "message": "啥都木有"}

    class _FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_args) -> None:
            return None

        def get(self, *_args, **_kwargs) -> _FakeResponse:
            return _FakeResponse()

    monkeypatch.setattr(download.httpx, "Client", _FakeClient)
    assert download.fetch_video_info(URL, _settings()) is None


def test_fetch_video_info_parses_view_api_payload(monkeypatch: pytest.MonkeyPatch):
    payload = {
        "code": 0,
        "data": {
            "bvid": "BV1xx411c7mD",
            "title": "系列课",
            "owner": {"name": "某UP主"},
            "pages": [
                {"page": 1, "part": "第一集", "duration": 158},
                {"page": 2, "part": "第二集", "duration": 154.6},
                {"broken": True},  # 脏数据项应被跳过
            ],
        },
    }

    class _FakeResponse:
        def json(self) -> object:
            return payload

    class _FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_args) -> None:
            return None

        def get(self, *_args, **_kwargs) -> _FakeResponse:
            return _FakeResponse()

    monkeypatch.setattr(download.httpx, "Client", _FakeClient)
    info = download.fetch_video_info(URL, _settings())

    assert info == download.VideoInfo(
        title="系列课",
        uploader="某UP主",
        pages=[
            download.VideoPage(page=1, title="第一集", duration=158.0),
            download.VideoPage(page=2, title="第二集", duration=154.6),
        ],
    )


# ------------------------------------------------- 充电专属 / 试看预览拦截


def _view_client(payload: object):
    class _FakeResponse:
        def json(self) -> object:
            return payload

    class _FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_args) -> None:
            return None

        def get(self, *_args, **_kwargs) -> _FakeResponse:
            return _FakeResponse()

    return _FakeClient


def _view_payload(
    rights: dict | None = None,
    full: float = 3000,
    pages: list[dict] | None = None,
    upower: dict | None = None,
    rights_extra: dict | None = None,
) -> dict:
    data: dict = {
        "bvid": "BV1xx411c7mD",
        "title": "充电专属课",
        "duration": full,
        "rights": {**(rights or {}), **(rights_extra or {})},
        "owner": {"name": "某UP主"},
    }
    if upower:
        data.update(upower)
    if pages is not None:
        data["pages"] = pages
    return {"code": 0, "data": data}


def _fake_yt_dlp(duration: float):
    def _run(
        args: list[str], settings: object, *, timeout: float = 900
    ) -> subprocess.CompletedProcess[str]:
        info = json.dumps(
            {
                "id": "BV1xx411c7mD",
                "title": "充电专属课",
                "duration": duration,
                "uploader": "某UP主",
                "webpage_url": URL,
            }
        )
        return subprocess.CompletedProcess(args, 0, stdout=info, stderr="")

    return _run


def test_paywall_snapshot_reads_rights_flag(monkeypatch: pytest.MonkeyPatch):
    """rights 的 is_charging_arc / ugc_pay 任一置位即判为付费内容；API 失败返回 None。"""
    monkeypatch.setattr(
        download.httpx,
        "Client",
        _view_client(_view_payload({}, 3000, None, {"is_upower_exclusive": 1})),
    )
    assert download.paywall_snapshot(URL, _settings())["paywalled"] is True

    monkeypatch.setattr(
        download.httpx, "Client", _view_client(_view_payload({}, 3000, None, None, {"ugc_pay": 1}))
    )
    assert download.paywall_snapshot(URL, _settings())["paywalled"] is True

    monkeypatch.setattr(
        download.httpx,
        "Client",
        _view_client(_view_payload({}, 3000)),
    )
    assert download.paywall_snapshot(URL, _settings())["paywalled"] is False

    broken = _view_payload({}, 3000)
    broken["code"] = -404
    monkeypatch.setattr(download.httpx, "Client", _view_client(broken))
    assert download.paywall_snapshot(URL, _settings()) is None


def test_fetch_video_info_surfaces_charging_flag(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        download.httpx,
        "Client",
        _view_client(_view_payload({}, 3000, None, {"is_upower_exclusive": 1})),
    )
    info = download.fetch_video_info(URL, _settings())
    assert info is not None and info.charging is True


def test_fetch_meta_rejects_charging_without_cookies(
    monkeypatch: pytest.MonkeyPatch,
):
    """充电专属且未配登录态：直接拒绝，不应触达 yt-dlp。"""
    no_cookies = replace(
        _settings(), cookies_file=None, cookies_from_browser=None
    )
    monkeypatch.setattr(
        download.httpx,
        "Client",
        _view_client(_view_payload({}, 3000, None, {"is_upower_exclusive": 1})),
    )

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("充电专属且未配登录态时不应触达 yt-dlp")

    monkeypatch.setattr(download, "_yt_dlp", _boom)
    with pytest.raises(DownloadError, match="充电专属"):
        download.fetch_meta(URL, no_cookies)


def test_fetch_meta_rejects_charging_even_with_cookies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """2026-10-19 决策：付费内容暂不支持解析，配了登录态也一律拒绝。"""
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    monkeypatch.setattr(
        download.httpx,
        "Client",
        _view_client(_view_payload({}, 3000, None, {"is_upower_exclusive": 1})),
    )
    monkeypatch.setattr(download, "_yt_dlp", _fake_yt_dlp(3000))
    settings = download.get_settings(cookies_file=str(cookies))

    with pytest.raises(DownloadError, match="暂不支持"):
        download.fetch_meta(URL, settings)


def test_fetch_meta_rejects_preview_duration(monkeypatch: pytest.MonkeyPatch):
    """rights 未置位但 yt-dlp 时长 ≪ 页面完整时长：判为试看预览并拒绝。"""
    monkeypatch.setattr(
        download.httpx,
        "Client",
        _view_client(_view_payload({}, 2730)),
    )
    monkeypatch.setattr(download, "_yt_dlp", _fake_yt_dlp(192))
    with pytest.raises(DownloadError, match="试看内容"):
        download.fetch_meta(URL, _settings())


def test_fetch_meta_multi_page_compares_selected_page(
    monkeypatch: pytest.MonkeyPatch,
):
    """多P 的对照基准是所选分P 的时长，不是全片时长，否则会误判成预览。"""
    pages = [
        {"page": 1, "part": "一", "duration": 600},
        {"page": 2, "part": "二", "duration": 600},
        {"page": 3, "part": "三", "duration": 300},
    ]
    url = URL + "?p=3"

    monkeypatch.setattr(
        download.httpx, "Client", _view_client(_view_payload({}, 1500, pages))
    )
    monkeypatch.setattr(download, "_yt_dlp", _fake_yt_dlp(290))
    meta = download.fetch_meta(url, _settings())
    assert meta.duration == 290.0

    monkeypatch.setattr(
        download.httpx, "Client", _view_client(_view_payload({}, 1500, pages))
    )
    monkeypatch.setattr(download, "_yt_dlp", _fake_yt_dlp(60))
    with pytest.raises(DownloadError, match="试看内容"):
        download.fetch_meta(url, _settings())


# ------------------------------------------------- 付费课程（Cheese）拦截

CHEESE_URL = "https://www.bilibili.com/cheese/play/ep2564130"


def test_canonical_url_strips_cheese_tracking_params():
    """csource / spm_id_from 等追踪参数不参与 canonical_url，避免缓存劈成两半。"""
    url = CHEESE_URL + "?csource=Hp_searchresult&spm_id_from=333.337.0.0"
    assert download.canonical_url(url) == CHEESE_URL


def test_make_run_id_uses_ep_prefix_for_cheese():
    run_id = download.make_run_id(CHEESE_URL, download.extract_bvid(CHEESE_URL))
    assert run_id.startswith("ep2564130-")


def test_fetch_meta_rejects_cheese_without_cookies(
    monkeypatch: pytest.MonkeyPatch,
):
    """付费课程未购买集（playable=False）且未配登录态：直接拒绝。"""
    no_cookies = replace(_settings(), cookies_file=None, cookies_from_browser=None)
    payload = _view_client(
        {
            "code": 0,
            "data": {
                "title": "剪辑课",
                "episodes": [
                    {"id": 2564150, "playable": True, "duration": 113},
                    {"id": 2564130, "playable": False, "duration": 306, "ep_status": 0},
                ],
            },
        }
    )
    monkeypatch.setattr(download.httpx, "Client", payload)

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("未购买的付费课程不应触达 yt-dlp")

    monkeypatch.setattr(download, "_yt_dlp", _boom)
    with pytest.raises(DownloadError, match="付费课程"):
        download.fetch_meta(CHEESE_URL, no_cookies)


def test_fetch_meta_allows_cheese_free_episode(monkeypatch: pytest.MonkeyPatch):
    """免费试看集（playable=True）：匿名也可完整解析，正常构建元信息。"""
    monkeypatch.setattr(
        download.httpx,
        "Client",
        _view_client(
            {
                "code": 0,
                "data": {
                    "title": "剪辑课",
                    "episodes": [
                        {"id": 2564150, "playable": True, "duration": 113, "ep_status": 0},
                    ],
                },
            }
        ),
    )
    monkeypatch.setattr(download, "_yt_dlp", _fake_yt_dlp(113))
    meta = download.fetch_meta(CHEESE_URL, _settings())
    assert meta.duration == 113.0


def test_fetch_meta_translates_cheese_purchase_failure(
    monkeypatch: pytest.MonkeyPatch,
):
    """配了 cookies 但未购买该课程：yt-dlp 的英文购买报错应换成中文拒绝文案。"""
    settings = _settings()  # 本机 .env 配有登录态
    monkeypatch.setattr(
        download.httpx,
        "Client",
        _view_client(
            {
                "code": 0,
                "data": {
                    "title": "剪辑课",
                    "episodes": [
                        {"id": 2564130, "playable": False, "duration": 306, "ep_status": 0},
                    ],
                },
            }
        ),
    )

    def _fail_yt_dlp(args: list[str], settings: object, *, timeout: float = 900):
        return subprocess.CompletedProcess(
            args, 1, stdout="null", stderr="ERROR: You need to purchase the course"
        )

    monkeypatch.setattr(download, "_yt_dlp", _fail_yt_dlp)
    with pytest.raises(DownloadError, match="付费课程"):
        download.fetch_meta(CHEESE_URL, settings)


# ------------------------------------------ cookies 登录态判据与字幕提示


_NETSCAPE_HEADER = "# Netscape HTTP Cookie File"


def _write_cookies(tmp_path: Path, rows: list[str]) -> str:
    target = tmp_path / "cookies.txt"
    target.write_text(
        "\n".join([_NETSCAPE_HEADER, *rows]) + "\n", encoding="utf-8"
    )
    return str(target)


_SESSDATA_ROW = ".bilibili.com\tTRUE\t/\tTRUE\t1999999999\tSESSDATA\tabc123"
_DEVICE_ROW = ".bilibili.com\tTRUE\t/\tTRUE\t1999999999\tbuvid3\twhatever"
_HTTPONLY_SESSDATA_ROW = (
    "#HttpOnly_.bilibili.com\tTRUE\t/\tTRUE\t1999999999\tSESSDATA\tabc123"
)


def test_cookies_have_login_true_with_sessdata(tmp_path: Path):
    cookies = _write_cookies(tmp_path, [_SESSDATA_ROW])
    assert download.cookies_have_login(cookies) is True


def test_cookies_have_login_true_for_httponly_sessdata(tmp_path: Path):
    """SESSDATA 常是 HttpOnly；`#HttpOnly_` 前缀不是注释，不能整行跳过。"""
    cookies = _write_cookies(tmp_path, [_HTTPONLY_SESSDATA_ROW])
    assert download.cookies_have_login(cookies) is True


def test_cookies_have_login_ignores_foreign_domain(tmp_path: Path):
    foreign = ".example.com\tTRUE\t/\tTRUE\t1999999999\tSESSDATA\tabc123"
    cookies = _write_cookies(tmp_path, [foreign])
    assert download.cookies_have_login(cookies) is False


def test_cookies_have_login_false_without_sessdata(tmp_path: Path):
    # 只有 buvid3 等设备 cookie 不算登录：AI 字幕对未登录用户不可见
    cookies = _write_cookies(tmp_path, [_DEVICE_ROW])
    assert download.cookies_have_login(cookies) is False


def test_cookies_have_login_false_for_empty_sessdata_value(tmp_path: Path):
    cookies = _write_cookies(tmp_path, [".bilibili.com\tTRUE\t/\tTRUE\t1999999999\tSESSDATA\t"])
    assert download.cookies_have_login(cookies) is False


def test_cookies_have_login_false_for_missing_file_and_none(tmp_path: Path):
    assert download.cookies_have_login(None) is False
    assert download.cookies_have_login(str(tmp_path / "nope.txt")) is False


def _hint_settings(**overrides: object) -> Settings:
    merged: dict[str, object] = {"cookies_from_browser": "", **overrides}
    return replace(download.get_settings(), **merged)  # type: ignore[arg-type]


def test_cookies_dict_keeps_httponly_and_filters_foreign_domains(tmp_path: Path):
    foreign = ".example.com\tTRUE\t/\tTRUE\t1999999999\tSESSDATA\tleak"
    cookies = _write_cookies(tmp_path, [_HTTPONLY_SESSDATA_ROW, foreign])

    result = download._cookies_dict(_hint_settings(cookies_file=cookies))  # noqa: SLF001

    assert result == {"SESSDATA": "abc123"}


def test_subtitle_login_hint_silent_when_logged_in(tmp_path: Path):
    settings = _hint_settings(cookies_file=_write_cookies(tmp_path, [_SESSDATA_ROW]))
    assert download.subtitle_login_hint(settings) is None


def test_subtitle_login_hint_explains_browser_cookies_limitation():
    """浏览器直读可用于下载，但 AI 字幕接口只认 cookies.txt，提示不能静默。"""
    settings = _hint_settings(cookies_file=None, cookies_from_browser="edge")
    hint = download.subtitle_login_hint(settings)
    assert hint is not None and "cookies.txt" in hint and "SESSDATA" in hint


def test_subtitle_login_hint_reports_missing_sessdata(tmp_path: Path):
    settings = _hint_settings(cookies_file=_write_cookies(tmp_path, [_DEVICE_ROW]))
    hint = download.subtitle_login_hint(settings)
    assert hint is not None and "SESSDATA" in hint


def test_subtitle_login_hint_suggests_configuring_cookies():
    settings = _hint_settings(cookies_file=None)
    hint = download.subtitle_login_hint(settings)
    assert hint is not None and "YTDLP_COOKIES_FILE" in hint


# ------------------------------------------------- 实时登录态校验（nav 接口）


def _nav_client(payload: object) -> type:
    """构造恒定返回 payload 的 httpx.Client 假件（login_state 的离线替身）。"""

    class _FakeResponse:
        def json(self) -> object:
            return payload

    class _FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_args) -> None:
            return None

        def get(self, *_args, **_kwargs) -> _FakeResponse:
            return _FakeResponse()

    return _FakeClient


def test_login_state_true_when_nav_reports_login(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        download.httpx,
        "Client",
        _nav_client({"code": 0, "data": {"isLogin": True}}),
    )
    assert download.login_state(_settings()) is True


def test_login_state_false_when_session_revoked(monkeypatch: pytest.MonkeyPatch):
    # SESSDATA 还在文件里、名义有效期未到，但服务端已让会话作废
    monkeypatch.setattr(
        download.httpx,
        "Client",
        _nav_client({"code": -101, "message": "账号未登录", "data": {}}),
    )
    assert download.login_state(_settings()) is False


def test_login_state_none_on_network_or_payload_failure(monkeypatch: pytest.MonkeyPatch):
    class _BrokenClient:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def __enter__(self) -> _BrokenClient:
            return self

        def __exit__(self, *_args) -> None:
            return None

        def get(self, *_args, **_kwargs) -> object:
            raise download.httpx.ConnectError("network down")

    monkeypatch.setattr(download.httpx, "Client", _BrokenClient)
    assert download.login_state(_settings()) is None
    monkeypatch.setattr(
        download.httpx, "Client", _nav_client("not even a dict")
    )
    assert download.login_state(_settings()) is None


def test_sessdata_expired_hint_only_when_confirmed_invalid(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        download.httpx, "Client", _nav_client({"code": -101, "data": {}})
    )
    hint = download.sessdata_expired_hint(_settings())
    assert hint is not None and "失效" in hint

    # 登录正常 / 网络失败都不打扰
    monkeypatch.setattr(
        download.httpx, "Client", _nav_client({"code": 0, "data": {"isLogin": True}})
    )
    assert download.sessdata_expired_hint(_settings()) is None
    # code=-101 且无 data 也是「未登录」签名 → 照样提示
    monkeypatch.setattr(download.httpx, "Client", _nav_client({"code": -101}))
    assert download.sessdata_expired_hint(_settings()) is not None


def test_sessdata_expired_hint_silent_when_query_fails(
    monkeypatch: pytest.MonkeyPatch,
):
    class _BrokenClient:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def __enter__(self) -> _BrokenClient:
            return self

        def __exit__(self, *_args) -> None:
            return None

        def get(self, *_args, **_kwargs) -> object:
            raise download.httpx.ConnectError("network down")

    monkeypatch.setattr(download.httpx, "Client", _BrokenClient)
    assert download.sessdata_expired_hint(_settings()) is None


# ------------------------------------------ 直连接口字幕：JSON→SRT 与错乱防御


def test_srt_timecode_formats():
    assert download._srt_timecode(0) == "00:00:00,000"
    assert download._srt_timecode(1.5) == "00:00:01,500"
    assert download._srt_timecode(3661.25) == "01:01:01,250"


def test_subtitle_json_to_srt_matches_ytdlp_shape():
    body = [
        {"from": 0.08, "to": 0.92, "content": "来了兄弟们"},
        {"from": 1.0, "to": 2.4, "content": "今天讲数列"},
        {"from": 3.0, "to": 4.0, "content": ""},  # 空内容跳过
    ]
    srt = download._subtitle_json_to_srt(body)
    lines = srt.strip().splitlines()
    assert lines[0] == "1"
    assert lines[1] == "00:00:00,080 --> 00:00:00,920"
    assert lines[2] == "来了兄弟们"
    assert "2\n00:00:01,000 --> 00:00:02,400\n今天讲数列" in srt
    assert srt.count("00:00:03") == 0  # 空内容不产出段落


def test_subtitle_span_ok_rejects_mismatched_subtitle():
    # 接口错乱时会把别的视频的字幕张冠李戴：末段远超时长必须整体丢弃
    body = [{"to": 562.0, "content": "别人的内容"}]
    assert download._subtitle_span_ok(body, 34.0) is False
    # 正常字幕（略超视频时长）放行
    ok_body = [{"to": 33.8, "content": "本片内容"}]
    assert download._subtitle_span_ok(ok_body, 34.0) is True
    # 时长未知时不误杀
    assert download._subtitle_span_ok(body, 0.0) is True
    assert download._subtitle_span_ok([], 34.0) is True


def test_pick_subtitle_rejects_path_outside_run_dir(tmp_path: Path):
    """meta.json 里的相对路径不能越过 run 目录读任意文件。"""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    secret = tmp_path / "secret.srt"
    secret.write_text("1\n00:00:00,000 --> 00:00:01,000\nx\n", encoding="utf-8")

    assert download.pick_subtitle(
        [{"lang": "zh-CN", "path": "../secret.srt"}], run_dir
    ) is None
    assert download.pick_subtitle(
        ["坏条目", {"lang": "en", "path": "subtitle.en.srt"}], run_dir
    ) is None


def test_subtitle_lang_and_host_validation():
    assert download._safe_subtitle_lang("zh-CN") == "zh-CN"
    assert download._safe_subtitle_lang("ai-zh") == "ai-zh"
    assert download._safe_subtitle_lang("../../evil") == ""
    assert download._is_bili_host("aisubtitle.hdslb.com")
    assert download._is_bili_host("www.bilibili.com")
    assert not download._is_bili_host("evil.example")
