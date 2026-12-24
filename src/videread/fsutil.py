"""原子写盘：先写同目录临时文件，再 replace 目标。

报告与各级缓存都是「存在且非空即复用」的断点续跑判据：直接覆盖写一旦
在中断、取消或磁盘满时留下半截文件，下次就会被当成有效缓存。这里提供
统一的文本原子写入口，写失败不破坏原文件。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path


def wav_is_complete(path: Path) -> bool:
    """WAV 内容级校验：RIFF/WAVE 魔数且长度字段与文件大小一致。"""
    try:
        size = path.stat().st_size
        if size < 44:
            return False
        with path.open("rb") as fp:
            head = fp.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            return False
        riff_size = int.from_bytes(head[4:8], "little")
        # 流式 WAV 的长度字段可能是 0xFFFFFFFF；普通文件应精确等于 size-8
        return riff_size in (0xFFFFFFFF, size - 8)
    except OSError:
        return False


def jpeg_is_complete(path: Path) -> bool:
    """JPEG 内容级校验：SOI 起始标记与 EOI 结束标记。"""
    try:
        if path.stat().st_size < 4:
            return False
        with path.open("rb") as fp:
            head = fp.read(3)
            fp.seek(-2, 2)
            tail = fp.read(2)
        return head == b"\xff\xd8\xff" and tail == b"\xff\xd9"
    except OSError:
        return False


def atomic_temp_path(path: Path) -> Path:
    """同目录临时路径；保留原扩展名，便于 ffmpeg 等外部程序识别输出格式。"""
    return path.with_name(f"{path.stem}.tmp{path.suffix}")


@contextmanager
def atomic_binary_dest(
    path: Path, *, validator: Callable[[Path], bool] | None = None
) -> Iterator[Path]:
    """给外部程序提供临时输出路径，内容校验通过后再原子替换目标。

    中断、取消或失败时目标保持原样，且临时文件被清理，避免半截音频/截图
    被断点续跑当成有效缓存。`validator` 可进一步做内容级魔数校验。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = atomic_temp_path(path)
    try:
        yield tmp
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise OSError(f"未生成有效产物：{tmp}")
        if validator is not None and not validator(tmp):
            raise OSError(f"产物内容不完整：{tmp}")
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def atomic_write_text(
    path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    newline: str | None = None,
) -> None:
    """把 `text` 原子写入 `path`；父目录不存在时自动创建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding=encoding, newline=newline)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
