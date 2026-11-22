"""B 站视频封面：按需抓取并缓存到各 run 目录，供报告库目录缩略图使用。

旧报告库里没有封面文件，不能在扫描列表时逐条联网（十几个请求会把页面拖慢，
还容易触发 B 站风控）。这里让前端按 ``/api/runs/{run_id}/cover`` 懒加载：
命中缓存直接回文件，未命中才取一次 view 接口 + 图片 CDN，落盘后长期复用。
任何失败都返回 None（接口给 404，前端隐去缩略图），不拖垮目录列表。
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path

from .. import download
from ..config import Settings, get_settings
from . import library

_COVER_NAMES = ("cover.jpg", "cover.png", "cover.webp")
_MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
_BVID_RE = re.compile(r"BV[0-9A-Za-z]{10}")
#: 同一时刻最多几个并发抓取；目录一页十条，不放宽会同时打十个请求
_SLOTS = threading.Semaphore(3)
#: 抓取失败后的静默期：期间直接 404，不重复请求已经下线 / 不存在的视频
_RETRY_AFTER = 6 * 3600

_locks_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}
_failures: dict[str, tuple[float, str]] = {}
_failures_guard = threading.Lock()


def _lock_for(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def cover_file(out_root: Path, run_id: str) -> Path | None:
    """已缓存的封面文件；没有或为空文件返回 None。"""
    run_dir = library.safe_run_dir(out_root, run_id)
    if run_dir is None:
        return None
    for name in _COVER_NAMES:
        path = run_dir / name
        if path.is_file() and path.stat().st_size > 0:
            return path
    return None


def media_type(path: Path) -> str:
    return _MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")


def _bvid(out_root: Path, run_id: str) -> str:
    """从 meta.json 取 BV 号；本地文件没有 BV 号，不用尝试抓封面。"""
    run_dir = library.safe_run_dir(out_root, run_id)
    if run_dir is None:
        return ""
    try:
        meta = download.read_meta(run_dir / "meta.json")
    except (download.DownloadError, OSError, ValueError, TypeError):
        return ""
    candidate = str(meta.bvid or "") or download.extract_bvid(meta.url)
    return candidate if _BVID_RE.fullmatch(candidate) else ""


def _remember_failure(key: str, bvid: str) -> None:
    with _failures_guard:
        _failures[key] = (time.monotonic() + _RETRY_AFTER, bvid)


def _recent_failure(key: str, bvid: str) -> bool:
    with _failures_guard:
        item = _failures.get(key)
    return bool(item and item[1] == bvid and item[0] > time.monotonic())


def ensure_cover(
    out_root: Path,
    run_id: str,
    *,
    settings: Settings | None = None,
) -> Path | None:
    """返回该 run 的封面文件；必要时抓取一次并缓存，失败返回 None。"""
    cached = cover_file(out_root, run_id)
    if cached is not None:
        return cached

    key = str(Path(out_root).resolve() / run_id)
    bvid = _bvid(out_root, run_id)
    if not bvid or _recent_failure(key, bvid):
        return None

    # 每个 run 一把锁：并发请求同一封面时只让第一个去联网，其余等落盘
    with _lock_for(key):
        cached = cover_file(out_root, run_id)
        if cached is not None:
            return cached
        if _recent_failure(key, bvid):
            return None
        with _SLOTS:
            fetched = download.fetch_cover(bvid, settings or get_settings())
        if fetched is None:
            _remember_failure(key, bvid)
            return None

        blob, suffix = fetched
        media = _MEDIA_TYPES.get(suffix)
        if media is None:
            _remember_failure(key, bvid)
            return None
        run_dir = library.safe_run_dir(out_root, run_id)
        if run_dir is None:
            return None
        path = run_dir / ("cover" + suffix)
        tmp = path.with_name(path.name + ".tmp")
        try:
            tmp.write_bytes(blob)
            tmp.replace(path)
        except OSError:
            tmp.unlink(missing_ok=True)
            return None
        with _failures_guard:
            _failures.pop(key, None)
        return path
