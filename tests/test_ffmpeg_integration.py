"""真实 ffmpeg / ffprobe 集成测试（离线，不依赖外部模型与网络）。

单元测试里 `_run` 大多被替换成了假函数，参数拼错、输出格式不对时照样绿。
这里用 ffmpeg 自带 lavfi（`sine` / `testsrc`）现场合成 3 秒媒体，真实调用
转码、切段、测时长与抽帧，并验证原子写失败时不会破坏已有有效缓存。

本机优先用项目 bin/ 或 FFMPEG_BIN / FFPROBE_BIN，CI 用 runner PATH 上的
ffmpeg；两者都没有时整组跳过。
"""

from __future__ import annotations

import subprocess
import wave
from dataclasses import replace
from pathlib import Path

import pytest

from videread import audio, frames
from videread.config import FRAME_WIDTH, Settings, get_settings, resolve_binary
from videread.errors import AudioError
from videread.fsutil import jpeg_is_complete, wav_is_complete


@pytest.fixture(scope="module")
def media_settings() -> Settings:
    ff = resolve_binary("FFMPEG_BIN", "ffmpeg")
    fp = resolve_binary("FFPROBE_BIN", "ffprobe")
    if not ff or not fp:
        pytest.skip("未找到 ffmpeg / ffprobe（设置 FFMPEG_BIN 或放入 bin/）")
    # 只覆盖二进制路径，其余字段（并发/超时等）沿用配置构造器默认值
    return replace(get_settings(), ffmpeg=ff, ffprobe=fp)


@pytest.fixture(scope="module")
def sample_video(tmp_path_factory: pytest.TempPathFactory, media_settings: Settings) -> Path:
    """用内置 mpeg4 / aac 编码器合成 3 秒测试片（不依赖 libx264 等外部编码库）。"""
    src = tmp_path_factory.mktemp("synth-media") / "sample.mp4"
    cmd = [
        str(media_settings.ffmpeg),
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-f", "lavfi", "-i", "testsrc=duration=3:size=320x180:rate=15",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
        "-t", "3",
        "-c:v", "mpeg4", "-q:v", "5",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        str(src),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if result.returncode != 0 or not src.is_file():
        pytest.fail(f"ffmpeg 合成测试媒体失败：{result.stderr[-500:]}")
    return src


def _jpeg_dimensions(path: Path) -> tuple[int, int]:
    """直接解析 JPEG SOF0–SOF2 标记拿宽高，避免为测试引入 Pillow 依赖。"""
    data = path.read_bytes()
    idx = 2
    while idx + 9 < len(data):
        if data[idx] != 0xFF:
            idx += 1
            continue
        marker = data[idx + 1]
        length = int.from_bytes(data[idx + 2 : idx + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2):
            height = int.from_bytes(data[idx + 5 : idx + 7], "big")
            width = int.from_bytes(data[idx + 7 : idx + 9], "big")
            return width, height
        idx += 2 + max(length, 2)
    raise AssertionError(f"未在 {path} 中找到 JPEG SOF 标记")


def _wav_duration(path: Path) -> tuple[float, int, int, int, bytes]:
    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        frames_count = wf.getnframes()
        pcm = wf.readframes(frames_count)
    return frames_count / rate, channels, rate, width, pcm


def test_to_wav_16k_mono_produces_real_pcm_and_no_tmp(
    tmp_path: Path, sample_video: Path, media_settings: Settings
):
    dest = tmp_path / "audio.wav"
    audio.to_wav_16k_mono(sample_video, dest, media_settings)

    assert wav_is_complete(dest)
    assert not list(tmp_path.glob("*.tmp.wav"))
    duration, channels, rate, width, pcm = _wav_duration(dest)
    assert channels == 1
    assert rate == 16000
    assert width == 2  # pcm_s16le
    assert duration == pytest.approx(3.0, abs=0.15)
    # 440Hz 正弦波确实解码成了非静音采样（排除「只有空壳 WAV」）
    assert any(b != 0 for b in pcm[:16000])


def test_cut_segment_cuts_real_wav_window(
    tmp_path: Path, sample_video: Path, media_settings: Settings
):
    wav = tmp_path / "audio.wav"
    segment = tmp_path / "seg-000.wav"
    audio.to_wav_16k_mono(sample_video, wav, media_settings)
    audio.cut_segment(wav, segment, 0.5, 2.0, media_settings)

    assert wav_is_complete(segment)
    duration, channels, rate, _width, _pcm = _wav_duration(segment)
    assert channels == 1 and rate == 16000
    assert duration == pytest.approx(1.5, abs=0.06)
    assert not list(tmp_path.glob("*.tmp.wav"))


def test_probe_duration_reads_real_container_length(
    sample_video: Path, media_settings: Settings
):
    duration = audio.probe_duration(sample_video, media_settings)
    assert duration == pytest.approx(3.0, abs=0.2)


def test_extract_frame_produces_scaled_jpeg_with_eoi(
    tmp_path: Path, sample_video: Path, media_settings: Settings
):
    dest = tmp_path / "frames" / "s1.jpg"
    frames.extract_frame(sample_video, dest, at=1.0, settings=media_settings)

    assert jpeg_is_complete(dest)
    assert _jpeg_dimensions(dest) == (FRAME_WIDTH, 540)  # 320x180 等比缩放到宽 960
    assert not list(dest.parent.glob("*.tmp.jpg"))


def test_truncated_real_wav_fails_integrity_check(
    tmp_path: Path, sample_video: Path, media_settings: Settings
):
    wav = tmp_path / "audio.wav"
    audio.to_wav_16k_mono(sample_video, wav, media_settings)
    full = wav.read_bytes()
    assert wav_is_complete(wav)

    truncated = tmp_path / "truncated.wav"
    truncated.write_bytes(full[: int(len(full) * 0.6)])
    assert not wav_is_complete(truncated)


def test_failed_ffmpeg_run_preserves_existing_valid_wav_and_cleans_tmp(
    tmp_path: Path, media_settings: Settings
):
    """真实 ffmpeg 遇到损坏输入返回非零时，旧音频不被覆盖、临时文件被清理。"""
    bad_src = tmp_path / "broken.mp4"
    bad_src.write_bytes(b"not a media file at all")
    dest = tmp_path / "audio.wav"
    sentinel = b"old-valid-wav-sentinel"
    dest.write_bytes(sentinel)

    with pytest.raises(AudioError, match="ffmpeg 转码失败"):
        audio.to_wav_16k_mono(bad_src, dest, media_settings)

    assert dest.read_bytes() == sentinel
    assert not list(tmp_path.glob("*.tmp.wav"))
