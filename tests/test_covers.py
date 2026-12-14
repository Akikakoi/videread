"""封面懒加载用例：缓存落盘、失败静默、接口回图与外部域名拦截。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import ClassVar

import pytest
from fastapi.testclient import TestClient

from videread import download
from videread.web import covers
from videread.web.app import create_app

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 200
BVID = "BV1xx411c7mD"
RUN_ID = BVID + "-aaaaaaaa"


@pytest.fixture(autouse=True)
def _clean_cover_state():
    covers._failures.clear()
    covers._locks.clear()
    yield
    covers._failures.clear()
    covers._locks.clear()


def make_run(root: Path, bvid: str = BVID, run_id: str = RUN_ID) -> Path:
    run_dir = root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "meta.json").write_text(
        json.dumps(
            {
                "bvid": bvid,
                "title": "示例视频",
                "uploader": "某UP主",
                "duration": 120.0,
                "url": f"https://www.bilibili.com/video/{bvid}",
                "description": "",
                "subtitles": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return run_dir


def test_ensure_cover_caches_to_run_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    calls: list[str] = []

    def fake(bvid: str, settings=None):
        calls.append(bvid)
        return JPEG, ".jpg"

    monkeypatch.setattr(covers.download, "fetch_cover", fake)
    make_run(tmp_path)
    first = covers.ensure_cover(tmp_path, RUN_ID)
    second = covers.ensure_cover(tmp_path, RUN_ID)

    assert first == tmp_path / RUN_ID / "cover.jpg"
    assert second == first
    assert calls == [BVID]
    assert first.read_bytes() == JPEG
    assert covers.media_type(first) == "image/jpeg"


def test_failed_fetch_is_quiet_for_a_while(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    calls: list[str] = []
    monkeypatch.setattr(
        covers.download,
        "fetch_cover",
        lambda bvid, settings=None: calls.append(bvid) or None,
    )
    make_run(tmp_path)

    assert covers.ensure_cover(tmp_path, RUN_ID) is None
    assert covers.ensure_cover(tmp_path, RUN_ID) is None
    assert calls == [BVID]


def test_local_video_has_no_bvid_and_is_not_fetched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    calls: list[str] = []
    monkeypatch.setattr(
        covers.download,
        "fetch_cover",
        lambda bvid, settings=None: calls.append(bvid) or (JPEG, ".jpg"),
    )
    make_run(tmp_path, bvid="local", run_id="local-12345678")

    assert covers.ensure_cover(tmp_path, "local-12345678") is None
    assert calls == []


def test_cover_endpoint_returns_image_and_404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    make_run(tmp_path)
    monkeypatch.setattr(covers.download, "fetch_cover", lambda *_a, **_k: (JPEG, ".jpg"))

    with TestClient(create_app(tmp_path)) as client:
        ok = client.get(f"/api/runs/{RUN_ID}/cover")
        assert ok.status_code == 200
        assert ok.headers["content-type"] == "image/jpeg"
        assert ok.content == JPEG
        assert client.get("/api/runs/no-such-run/cover").status_code == 404

        make_run(tmp_path, run_id=BVID + "-bbbbbbbb")
        monkeypatch.setattr(covers.download, "fetch_cover", lambda *_a, **_k: None)
        assert client.get(f"/api/runs/{BVID}-bbbbbbbb/cover").status_code == 404


def test_fetch_cover_requests_small_webp_thumbnail(monkeypatch: pytest.MonkeyPatch):
    seen: list[str] = []
    webp = b"RIFF" + b"0" * 120

    class FakeResponse:
        headers: ClassVar[dict[str, str]] = {"content-type": "image/webp"}
        content: ClassVar[bytes] = webp

        def raise_for_status(self):
            pass

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def get(self, url):
            seen.append(url)
            return FakeResponse()

    monkeypatch.setattr(
        download,
        "_view_data",
        lambda *_a, **_k: {"pic": "http://i0.hdslb.com/bfs/archive/abc.jpg"},
    )
    monkeypatch.setattr(download.httpx, "Client", FakeClient)

    assert download.fetch_cover(BVID) == (webp, ".webp")
    assert seen == ["https://i0.hdslb.com/bfs/archive/abc.jpg@320w_180h_1c.webp"]


def test_fetch_cover_rejects_offsite_image_url(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        download,
        "_view_data",
        lambda *_a, **_k: {"pic": "https://evil.example/steal.jpg"},
    )

    def no_network(*_a, **_k):
        raise AssertionError("外部图片地址不应发起请求")

    monkeypatch.setattr(download.httpx, "Client", no_network)
    assert download.fetch_cover(BVID) is None
