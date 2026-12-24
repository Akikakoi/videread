"""原子写盘用例：缓存判据只看存在与非线性，中断不能留下半截文件。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import MINIMAL_JPEG, MINIMAL_WAV
from videread.fsutil import (
    atomic_binary_dest,
    atomic_temp_path,
    atomic_write_text,
    jpeg_is_complete,
    wav_is_complete,
)


def test_atomic_write_text_creates_parent_and_replaces(tmp_path: Path):
    path = tmp_path / "nested" / "x.txt"
    atomic_write_text(path, "hello\n", newline="\n")

    assert path.read_text(encoding="utf-8") == "hello\n"
    assert not path.with_name(path.name + ".tmp").exists()


def test_atomic_write_text_keeps_original_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    path = tmp_path / "x.txt"
    path.write_text("old", encoding="utf-8")
    original = Path.write_text

    def _boom(self: Path, *args: object, **kwargs: object) -> int:
        if self.name.endswith(".tmp"):
            raise OSError("disk full")
        return original(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "write_text", _boom)
    with pytest.raises(OSError, match="disk full"):
        atomic_write_text(path, "new")

    assert path.read_text(encoding="utf-8") == "old"
    assert not path.with_name(path.name + ".tmp").exists()


def test_wav_and_jpeg_completeness_checks(tmp_path: Path):
    wav = tmp_path / "audio.wav"
    jpg = tmp_path / "s1.jpg"
    assert not wav_is_complete(wav)
    assert not jpeg_is_complete(jpg)

    wav.write_bytes(MINIMAL_WAV)
    jpg.write_bytes(MINIMAL_JPEG)
    assert wav_is_complete(wav)
    assert jpeg_is_complete(jpg)

    # 半截 / 长度字段不符 / 魔数不符都不能当缓存命中
    wav.write_bytes(MINIMAL_WAV[:40])
    assert not wav_is_complete(wav)
    wav.write_bytes(b"RIFF" + (10).to_bytes(4, "little") + MINIMAL_WAV[8:])
    assert not wav_is_complete(wav)
    wav.write_bytes(b"RIFX" + MINIMAL_WAV[4:])
    assert not wav_is_complete(wav)

    jpg.write_bytes(MINIMAL_JPEG[:-1])
    assert not jpeg_is_complete(jpg)
    jpg.write_bytes(b"XXXX" + MINIMAL_JPEG[4:])
    assert not jpeg_is_complete(jpg)


def test_atomic_binary_dest_rejects_invalid_content(tmp_path: Path):
    path = tmp_path / "audio.wav"
    path.write_bytes(MINIMAL_WAV)
    with pytest.raises(OSError, match="产物内容不完整"), atomic_binary_dest(
        path, validator=wav_is_complete
    ) as tmp:
        tmp.write_bytes(b"RIFF" + b"\x00" * 60)
    assert path.read_bytes() == MINIMAL_WAV
    assert not atomic_temp_path(path).exists()


def test_atomic_temp_path_keeps_extension(tmp_path: Path):
    assert atomic_temp_path(tmp_path / "audio.wav") == tmp_path / "audio.tmp.wav"
    assert atomic_temp_path(tmp_path / "s1.jpg") == tmp_path / "s1.tmp.jpg"


def test_atomic_binary_dest_replaces_and_cleans_up(tmp_path: Path):
    path = tmp_path / "frames" / "s1.jpg"
    with atomic_binary_dest(path) as tmp:
        assert tmp.suffix == ".jpg"
        tmp.write_bytes(MINIMAL_JPEG)
    assert path.read_bytes() == MINIMAL_JPEG
    assert not atomic_temp_path(path).exists()


def test_atomic_binary_dest_keeps_original_on_failure(tmp_path: Path):
    path = tmp_path / "audio.wav"
    path.write_bytes(b"old-wav")
    with pytest.raises(RuntimeError, match="ffmpeg crash"), atomic_binary_dest(path) as tmp:
        tmp.write_bytes(b"half-written-wav")
        raise RuntimeError("ffmpeg crash")
    assert path.read_bytes() == b"old-wav"
    assert not atomic_temp_path(path).exists()


def test_atomic_binary_dest_rejects_empty_output(tmp_path: Path):
    path = tmp_path / "audio.wav"
    with pytest.raises(OSError, match="未生成有效产物"), atomic_binary_dest(path):
        pass
    assert not path.exists()


def test_to_wav_16k_mono_and_cut_segment_write_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """ffmpeg 失败时旧 wav 不被半截文件覆盖，临时文件也不残留。"""
    from types import SimpleNamespace

    from videread import audio

    dest = tmp_path / "audio.wav"
    dest.write_bytes(b"valid-old-wav")
    commands: list[list[str]] = []
    fail = {"now": False}

    def fake_run(cmd: list[str], *, timeout: float) -> SimpleNamespace:
        commands.append(cmd)
        Path(cmd[-1]).write_bytes(b"half-written" if fail["now"] else MINIMAL_WAV)
        if fail["now"]:
            raise audio.AudioError("ffmpeg 中断")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(audio, "_run", fake_run)
    monkeypatch.setattr(audio, "ffmpeg_bin", lambda settings=None: "ffmpeg")

    fail["now"] = True
    with pytest.raises(audio.AudioError):
        audio.to_wav_16k_mono(tmp_path / "src.mp4", dest)
    assert Path(commands[-1][-1]).name == "audio.tmp.wav"
    assert dest.read_bytes() == b"valid-old-wav"
    assert not (tmp_path / "audio.tmp.wav").exists()

    fail["now"] = False
    audio.to_wav_16k_mono(tmp_path / "src.mp4", dest)
    assert dest.read_bytes() == MINIMAL_WAV
    assert not (tmp_path / "audio.tmp.wav").exists()

    segment = tmp_path / "seg.wav"
    audio.cut_segment(dest, segment, 0.0, 5.0)
    assert segment.read_bytes() == MINIMAL_WAV
    assert Path(commands[-1][-1]).name == "seg.tmp.wav"
