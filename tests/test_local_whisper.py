"""本地 faster-whisper 适配层边界测试（离线）：可选依赖注入 + 参数/进度/取消。

不安装、不下载模型：通过 sys.modules 注入假 faster_whisper 模块验证懒加载、
模型构造参数、转写参数、分段排序与空文本过滤、每 50 段进度、取消检查、
空结果与加载失败的错误包装，以及可选依赖缺失时的安装指引。
"""

from __future__ import annotations

import sys
import types
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from videread.asr.local_whisper import LocalWhisperAsr
from videread.config import Settings, get_settings
from videread.errors import AsrError, CancelledError, UsageError


def _settings() -> Settings:
    return replace(get_settings(), proxy=None)


def _install_fake_faster_whisper(
    monkeypatch: pytest.MonkeyPatch,
    *,
    segments: list[object] | None = None,
    info: object | None = None,
    init_error: Exception | None = None,
) -> list[object]:
    instances: list[object] = []
    fake_segments = (
        segments
        if segments is not None
        else [
            SimpleNamespace(start=10.0, end=11.0, text="后段"),
            SimpleNamespace(start=0.5, end=1.5, text=" 前段 "),
            SimpleNamespace(start=1.5, end=2.0, text="   "),
        ]
    )
    fake_info = info or SimpleNamespace(
        duration=12.3, language="zh", language_probability=0.987
    )

    class _FakeWhisperModel:
        def __init__(self, model_name: str, *, device: str, compute_type: str) -> None:
            if init_error is not None:
                raise init_error
            self.model_name = model_name
            self.device = device
            self.compute_type = compute_type
            self.transcribe_calls: list[tuple[str, dict[str, object]]] = []
            instances.append(self)

        def transcribe(self, audio_path: str, **kwargs: object) -> object:
            self.transcribe_calls.append((audio_path, dict(kwargs)))
            return iter(list(fake_segments)), fake_info

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = _FakeWhisperModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    return instances


@pytest.fixture(autouse=True)
def _clear_local_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "LOCAL_ASR_MODEL",
        "LOCAL_ASR_DEVICE",
        "LOCAL_ASR_COMPUTE_TYPE",
        "LOCAL_ASR_LANGUAGE",
    ):
        monkeypatch.delenv(key, raising=False)


def test_missing_faster_whisper_gives_install_hint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    messages: list[str] = []
    backend = LocalWhisperAsr(_settings(), progress=messages.append)

    with pytest.raises(UsageError, match=r'pip install -e "\.\[local\]"'):
        backend.transcribe(tmp_path / "audio.wav", duration=5.0)

    assert messages == []


def test_transcribe_passes_env_params_filters_sorts_and_reports_progress(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LOCAL_ASR_MODEL", "medium")
    monkeypatch.setenv("LOCAL_ASR_DEVICE", "cpu")
    monkeypatch.setenv("LOCAL_ASR_COMPUTE_TYPE", "int8")
    monkeypatch.setenv("LOCAL_ASR_LANGUAGE", "zh")
    segments = [
        SimpleNamespace(start=float(100 - index), end=float(100 - index + 0.5), text=f"段{index}")
        for index in range(51)
    ]
    instances = _install_fake_faster_whisper(monkeypatch, segments=segments)
    messages: list[str] = []
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"fake")
    backend = LocalWhisperAsr(_settings(), progress=messages.append)

    result = backend.transcribe(audio, duration=12.4)

    assert [segment.start for segment in result] == sorted(segment.start for segment in result)
    assert len(result) == 51
    assert result[0].text == "段50" and result[-1].text == "段0"
    model = instances[0]
    assert (model.model_name, model.device, model.compute_type) == ("medium", "cpu", "int8")
    assert model.transcribe_calls == [
        (
            str(audio),
            {
                "language": "zh",
                "vad_filter": True,
                "vad_parameters": {"min_silence_duration_ms": 500},
            },
        )
    ]
    assert messages[0] == (
        "加载本地模型 medium（device=cpu，首次运行需下载，"
        "可用 HF_ENDPOINT=https://hf-mirror.com 走镜像）"
    )
    assert messages[1] == "本地转写开始：audio.wav  时长 12s"
    assert messages[2] == "检测到语音时长 12s（language=zh，probability=0.99）"
    assert messages.count("本地转写进行中：已出 50 段") == 1

    again = backend.transcribe(audio)
    assert len(again) == 51
    assert len(instances) == 1, "模型应懒加载并复用"
    assert len(model.transcribe_calls) == 2
    assert messages.count(
        "加载本地模型 medium（device=cpu，首次运行需下载，"
        "可用 HF_ENDPOINT=https://hf-mirror.com 走镜像）"
    ) == 1
    assert "本地转写开始：audio.wav" in messages


def test_defaults_auto_language_passes_none_and_checks_cancel_per_segment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    instances = _install_fake_faster_whisper(monkeypatch)
    cancel_calls: list[int] = []
    messages: list[str] = []
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"fake")
    backend = LocalWhisperAsr(
        _settings(),
        progress=messages.append,
        cancel_check=lambda: cancel_calls.append(1),
    )

    result = backend.transcribe(audio, duration=None)

    assert [(segment.start, segment.end, segment.text) for segment in result] == [
        (0.5, 1.5, "前段"),
        (10.0, 11.0, "后段"),
    ]
    model = instances[0]
    assert (model.model_name, model.device, model.compute_type) == ("small", "auto", "auto")
    assert model.transcribe_calls[0][1]["language"] is None
    assert len(cancel_calls) == 3, "每段（含空文本段）都应过取消检查点"
    assert messages[1] == "本地转写开始：audio.wav"


def test_cancel_check_aborts_transcription(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_fake_faster_whisper(monkeypatch)
    calls = 0

    def cancel_check() -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise CancelledError("stop")

    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"fake")
    backend = LocalWhisperAsr(_settings(), cancel_check=cancel_check)

    with pytest.raises(CancelledError, match="stop"):
        backend.transcribe(audio, duration=5.0)

    assert calls == 2


def test_empty_segments_raise_asr_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_fake_faster_whisper(
        monkeypatch,
        segments=[SimpleNamespace(start=0.0, end=1.0, text="   ")],
    )
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"fake")
    backend = LocalWhisperAsr(_settings())

    with pytest.raises(AsrError, match=r"本地转写没有产出任何分段：audio\.wav"):
        backend.transcribe(audio, duration=1.0)


def test_model_load_failure_is_wrapped_with_hint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_fake_faster_whisper(
        monkeypatch, init_error=RuntimeError("CUDA not available")
    )
    messages: list[str] = []
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"fake")
    backend = LocalWhisperAsr(_settings(), progress=messages.append)

    with pytest.raises(AsrError) as exc_info:
        backend.transcribe(audio, duration=1.0)

    message = str(exc_info.value)
    assert "本地模型 small 加载失败：RuntimeError: CUDA not available" in message
    assert "HF_ENDPOINT=https://hf-mirror.com" in message
    assert messages and messages[0].startswith("加载本地模型 small（device=auto，")
