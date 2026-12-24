"""§13.1：流水线断点续跑用例（离线，不联网、不调用 ffmpeg / LLM）。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

from tests.conftest import MINIMAL_JPEG, MINIMAL_WAV
from videread import download, pipeline
from videread.config import get_settings
from videread.errors import AsrError, AudioError, LlmError, UsageError, VidereadError
from videread.pipeline import run

URL = "https://www.bilibili.com/video/BV1xx411c7mD"
BVID = "BV1xx411c7mD"

# 覆盖整段 12s 视频的字幕；另一份只覆盖开头 1s，用于验证不完整字幕会回退
SRT_FULL = "1\n00:00:00,000 --> 00:00:12,000\n我们今天讲缓存预热。\n"
SRT_PARTIAL = "1\n00:00:00,000 --> 00:00:01,000\n开场白。\n"


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def _seed_run(out_root: Path) -> Path:
    """铺满全部中间产物，使每个阶段的缓存判据都命中。"""
    run_dir = out_root / download.make_run_id(URL, BVID)
    _write(
        run_dir / "meta.json",
        json.dumps(
            {
                "bvid": BVID,
                "title": "缓存预热讲清楚",
                "uploader": "某UP主",
                "duration": 12.0,
                "url": URL,
                "cover": "",
                "description": "",
                "subtitles": [],
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    (run_dir / "audio.wav").write_bytes(MINIMAL_WAV)
    _write(
        run_dir / "asr.raw.jsonl",
        json.dumps({"start": 0.0, "end": 12.0, "text": "我们今天讲缓存预热。"}, ensure_ascii=False)
        + "\n",
    )
    _write(
        run_dir / "transcript.jsonl",
        json.dumps(
            {"id": "u0001", "start": 0.0, "end": 12.0, "text": "我们今天讲缓存预热。", "source": "asr"},
            ensure_ascii=False,
        )
        + "\n",
    )
    _write(run_dir / "transcript.md", "## u0001 [00:00-00:12]\n我们今天讲缓存预热。\n")
    _write(
        run_dir / "transcript.version",
        f"{pipeline.TRANSCRIPT_FORMAT_VERSION}\n",
    )
    _write(
        run_dir / "outline.json",
        json.dumps(
            {
                "title": "缓存预热讲清楚",
                "subtitle": "",
                "lead": "导语。",
                "profile": "mechanism",
                "sections": [
                    {
                        "id": "s1",
                        "heading": "预热的作用",
                        "time_range": "00:00-00:12",
                        "intent": "讲清预热与冷启动延迟的关系",
                        "source_ids": ["u0001"],
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    _write(run_dir / "sections" / "s1.html", '<div data-source-units="u0001"><p>正文</p></div>\n')
    _write(run_dir / "report.html", "<html><body>已有报告</body></html>")
    return run_dir


def _seed_subtitle_run(out_root: Path, srt_text: str) -> Path:
    """只铺 meta.json + 平台字幕，不含音频与 ASR 产物 —— 字幕优先的起点。"""
    run_dir = out_root / download.make_run_id(URL, BVID)
    _write(run_dir / "subtitle.zh-CN.srt", srt_text)
    _write(
        run_dir / "meta.json",
        json.dumps(
            {
                "bvid": BVID,
                "title": "字幕优先讲清楚",
                "uploader": "某UP主",
                "duration": 12.0,
                "url": URL,
                "cover": "",
                "description": "",
                "subtitles": [{"lang": "zh-CN", "path": "subtitle.zh-CN.srt"}],
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    return run_dir


def _read_units(run_dir: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in (run_dir / "transcript.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _stop_at_outline(monkeypatch: pytest.MonkeyPatch) -> None:
    """让流水线在结构规划阶段停下：能走到这里说明转写稿已经建好。"""

    class _StopLlm:
        def __init__(self, _settings: object) -> None:
            raise LlmError("模拟 LLM 不可用")

    monkeypatch.setattr(pipeline, "LlmClient", _StopLlm)


def test_pipeline_skips_all_stages_when_cached(tmp_path: Path):
    run_dir = _seed_run(tmp_path)
    lines: list[str] = []

    result = run(URL, out_root=tmp_path, progress=lines.append)

    assert result == run_dir / "report.html"
    assert result.is_file()
    joined = "\n".join(lines)
    assert joined.count("缓存命中，跳过") >= 5
    assert "report.html" in joined

    stages = [
        json.loads(line)["stage"]
        for line in (run_dir / "run.trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert {"download", "audio", "asr", "transcript", "outline", "sections", "render"} <= set(stages)


def test_pipeline_reports_produced_artifacts_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # sections/s1.html 缺失 → 进入逐节写作，此处用假 LlmClient 模拟 LLM 失败
    run_dir = _seed_run(tmp_path)
    (run_dir / "sections" / "s1.html").unlink()

    class _BrokenLlm:
        def __init__(self, _settings: object) -> None:
            raise LlmError("模拟 LLM 不可用")

    monkeypatch.setattr(pipeline, "LlmClient", _BrokenLlm)
    lines: list[str] = []

    with pytest.raises(VidereadError) as excinfo:
        run(URL, out_root=tmp_path, progress=lines.append)

    assert excinfo.value.exit_code == 4
    joined = "\n".join(lines)
    assert "逐节写作" in joined
    assert "已生成的产物" in joined


def test_subtitle_first_skips_audio_and_asr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """§6.3：平台字幕够完整时，不下载音频、不调用 ASR，直接由字幕建转写稿。"""
    run_dir = _seed_subtitle_run(tmp_path, SRT_FULL)

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("字幕优先路径不应触碰下载音频 / ASR")

    monkeypatch.setattr(download, "download_audio", _boom)
    monkeypatch.setattr(pipeline, "get_backend", _boom)
    _stop_at_outline(monkeypatch)
    lines: list[str] = []

    with pytest.raises(LlmError):
        run(URL, out_root=tmp_path, progress=lines.append)

    joined = "\n".join(lines)
    assert "字幕优先" in joined
    assert "跳过音频处理" in joined
    # 音频阶段的耗时条目仍在，但标记为跳过
    stages = [
        json.loads(line)
        for line in (run_dir / "run.trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    ends = {item["stage"]: item for item in stages if item["event"] == "end"}
    assert ends["audio"]["detail"]["skipped"]
    assert ends["asr"]["detail"]["source"] == "subtitle"

    units = _read_units(run_dir)
    assert units and all(unit["source"] == "subtitle" for unit in units)
    assert "缓存预热" in units[0]["text"]


def test_subtitle_first_falls_back_when_subtitle_is_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """字幕只覆盖一小段视频时判为不完整，回退到下载音频 + ASR。"""
    run_dir = _seed_subtitle_run(tmp_path, SRT_PARTIAL)
    (run_dir / "audio.wav").write_bytes(MINIMAL_WAV)
    _write(
        run_dir / "asr.raw.jsonl",
        json.dumps({"start": 0.0, "end": 12.0, "text": "ASR 文本。"}, ensure_ascii=False) + "\n",
    )
    _stop_at_outline(monkeypatch)
    lines: list[str] = []

    with pytest.raises(LlmError):
        run(URL, out_root=tmp_path, progress=lines.append)

    joined = "\n".join(lines)
    assert "判为不完整" in joined
    assert "字幕优先" not in joined
    # 字幕覆盖率不足，转写单元应保持 ASR 来源
    assert all(unit["source"] == "asr" for unit in _read_units(run_dir))


def test_subtitle_first_can_be_disabled_by_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """SUBTITLE_FIRST=0 时，即使有完整字幕也照旧下载音频走 ASR。"""
    monkeypatch.setenv("SUBTITLE_FIRST", "0")
    run_dir = _seed_subtitle_run(tmp_path, SRT_FULL)
    (run_dir / "audio.wav").write_bytes(MINIMAL_WAV)
    _write(
        run_dir / "asr.raw.jsonl",
        json.dumps({"start": 0.0, "end": 12.0, "text": "ASR 文本。"}, ensure_ascii=False) + "\n",
    )
    _stop_at_outline(monkeypatch)
    lines: list[str] = []

    with pytest.raises(LlmError):
        run(URL, out_root=tmp_path, progress=lines.append)

    assert "字幕优先" not in "\n".join(lines)


def test_cached_asr_run_skips_audio_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """ASR 已缓存的重跑不应重新下载音频：wav 跑完即清后，重跑不碰网络。"""
    run_dir = _seed_run(tmp_path)
    (run_dir / "audio.wav").unlink()
    (run_dir / "sections" / "s1.html").unlink()  # 逼逐节写作真的跑起来

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("ASR 已缓存时不应下载音频或转码")

    monkeypatch.setattr(download, "download_audio", _boom)
    monkeypatch.setattr(pipeline.audio_mod, "to_wav_16k_mono", _boom)

    class _BrokenLlm:
        def __init__(self, _settings: object) -> None:
            raise LlmError("模拟 LLM 不可用")

    monkeypatch.setattr(pipeline, "LlmClient", _BrokenLlm)

    lines: list[str] = []
    with pytest.raises(LlmError):
        run(URL, out_root=tmp_path, progress=lines.append)

    joined = "\n".join(lines)
    assert "ASR 已缓存" in joined
    # 音频全程未被重建
    assert not (run_dir / "audio.wav").exists()


def test_frames_stage_skipped_by_default(tmp_path: Path):
    """截图默认关：阶段仍出现在 trace 里，但标记为跳过，报告不含 figure。"""
    run_dir = _seed_run(tmp_path)
    lines: list[str] = []

    run(URL, out_root=tmp_path, progress=lines.append)

    assert "截图未开启" in "\n".join(lines)
    report = (run_dir / "report.html").read_text(encoding="utf-8")
    assert "<figure" not in report


def test_frames_enabled_injects_figures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """开启截图后：定点下载 + 抽帧各节执行一次，渲染时注入 figure。"""
    run_dir = _seed_run(tmp_path)

    def _fake_section(url: str, dest_dir: Path, index: int, start: float, duration: float, settings: object, **_kw: object) -> Path:
        clip = dest_dir / f"clip.{index:03d}.mp4"
        clip.write_bytes(b"fakevideo")
        return clip

    def _fake_extract(src: Path, dest: Path, *, at: float, settings: object = None) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(MINIMAL_JPEG)

    monkeypatch.setattr(pipeline.download, "download_video_section", _fake_section)
    monkeypatch.setattr(pipeline.frames_mod, "extract_frame", _fake_extract)
    (run_dir / "report.html").unlink()  # 逼渲染真的跑起来

    lines: list[str] = []
    run(URL, out_root=tmp_path, frames=True, progress=lines.append)

    joined = "\n".join(lines)
    assert "截图完成" in joined
    assert (run_dir / "frames" / "s1.jpg").is_file()
    report = (run_dir / "report.html").read_text(encoding="utf-8")
    assert "data:image/jpeg;base64," in report
    # 片段用完即删
    assert not list(run_dir.glob("clip.*"))


def test_frames_degrade_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """截图失败降级：报告照常生成，只是没有 figure，不新增退出码。"""
    run_dir = _seed_run(tmp_path)

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise pipeline.frames_mod.FramesError("片段下载被拒")

    monkeypatch.setattr(pipeline.download, "download_video_section", _boom)
    (run_dir / "report.html").unlink()

    lines: list[str] = []
    report = run(URL, out_root=tmp_path, frames=True, progress=lines.append)

    assert report.is_file()
    assert "降级" in "\n".join(lines)
    assert "<figure" not in report.read_text(encoding="utf-8")


def test_frames_degrade_on_os_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """磁盘满 / 权限不足等 OSError 也只降级，不拖垮整篇报告。"""
    run_dir = _seed_run(tmp_path)

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise OSError("磁盘满")

    monkeypatch.setattr(pipeline.download, "download_video_section", _boom)
    (run_dir / "report.html").unlink()

    lines: list[str] = []
    report = run(URL, out_root=tmp_path, frames=True, progress=lines.append)

    assert report.is_file()
    assert "降级" in "\n".join(lines)
    assert "<figure" not in report.read_text(encoding="utf-8")


def test_force_asr_overrides_subtitle_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """--force-asr 无视已有 ASR 缓存与字幕，真正重跑 ASR。"""
    run_dir = _seed_subtitle_run(tmp_path, SRT_FULL)
    (run_dir / "audio.wav").write_bytes(MINIMAL_WAV)
    _write(
        run_dir / "asr.raw.jsonl",
        json.dumps({"start": 0.0, "end": 12.0, "text": "旧 ASR 文本。"}, ensure_ascii=False) + "\n",
    )
    called = {"asr": False}

    class _FakeBackend:
        failures: ClassVar[list] = []

        def transcribe(self, audio: Path, *, duration: float | None = None):
            called["asr"] = True
            return [pipeline.AsrSegment(start=0.0, end=12.0, text="ASR 文本。")]

    monkeypatch.setattr(pipeline, "get_backend", lambda *_a, **_k: _FakeBackend())
    _stop_at_outline(monkeypatch)
    lines: list[str] = []

    with pytest.raises(LlmError):
        run(URL, out_root=tmp_path, force_asr=True, progress=lines.append)

    assert called["asr"] is True
    assert "字幕优先" not in "\n".join(lines)


def test_pick_subtitle_prefers_chinese_and_checks_existence(tmp_path: Path):
    """多字幕并存时中文优先；meta 里记录的文件已删除则视为没有字幕。"""
    _write(tmp_path / "subtitle.en.srt", "1\n00:00:00,000 --> 00:00:01,000\nhello\n")
    _write(tmp_path / "subtitle.zh-CN.srt", SRT_FULL)
    subtitles = [
        {"lang": "en", "path": "subtitle.en.srt"},
        {"lang": "zh-CN", "path": "subtitle.zh-CN.srt"},
    ]

    picked = download.pick_subtitle(subtitles, tmp_path)
    assert picked is not None and picked.name == "subtitle.zh-CN.srt"
    assert download.pick_subtitle([{"lang": "zh-CN", "path": "gone.srt"}], tmp_path) is None
    assert download.pick_subtitle([], tmp_path) is None


def test_pick_subtitle_ranks_ai_subs_between_cc_and_english(tmp_path: Path):
    """B 站 AI 字幕（ai-zh）：排在人手 CC 之后、英文之前。"""
    _write(tmp_path / "subtitle.ai-zh.srt", SRT_FULL)
    _write(tmp_path / "subtitle.en.srt", "1\n00:00:00,000 --> 00:00:01,000\nhello\n")
    # 只有 AI 字幕 + 英文时选 AI 字幕
    picked = download.pick_subtitle(
        [
            {"lang": "en", "path": "subtitle.en.srt"},
            {"lang": "ai-zh", "path": "subtitle.ai-zh.srt"},
        ],
        tmp_path,
    )
    assert picked is not None and picked.name == "subtitle.ai-zh.srt"
    # 人手 CC（zh-CN）存在时压过 AI 字幕
    _write(tmp_path / "subtitle.zh-CN.srt", SRT_FULL)
    picked = download.pick_subtitle(
        [
            {"lang": "ai-zh", "path": "subtitle.ai-zh.srt"},
            {"lang": "zh-CN", "path": "subtitle.zh-CN.srt"},
        ],
        tmp_path,
    )
    assert picked is not None and picked.name == "subtitle.zh-CN.srt"


def test_sources_label_is_honest_about_skipping_asr():
    """报告来源说明必须如实：字幕建稿时不得宣称调用过 ASR。"""
    from types import SimpleNamespace

    from videread.config import get_settings
    from videread.render import sources
    from videread.transcript import TranscriptUnit

    units = [
        TranscriptUnit(id="u0001", start=0.0, end=1.0, text="你好", source="subtitle"),
    ]
    meta = download.VideoMeta(bvid=BVID, title="t", uploader="u", duration=1.0, url=URL)
    outline = SimpleNamespace(profile="mechanism")
    settings = get_settings()

    subtitle_first = sources(
        meta, outline, units, settings, mode="standard", subtitle_first=True
    )
    assert "未调用 ASR" in subtitle_first

    # 走 ASR 的路径即便字幕覆盖了全部单元，也不能说成「未调用 ASR」
    asr_path = sources(
        meta, outline, units, settings, mode="standard", subtitle_first=False
    )
    assert "未调用 ASR" not in asr_path


def test_pipeline_rejects_missing_local_file(tmp_path: Path):
    with pytest.raises(UsageError):
        run(str(tmp_path / "not-here.m4a"), out_root=tmp_path, progress=lambda _msg: None)


def test_pipeline_rejects_over_long_local_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """本地文件此前不校验时长；统一到与远程一致的 2 小时上限。"""
    local = tmp_path / "long.m4a"
    local.write_bytes(b"fake")
    monkeypatch.setattr(pipeline.audio_mod, "probe_duration", lambda _p, _s: 3 * 3600)

    with pytest.raises(UsageError) as excinfo:
        run(str(local), out_root=tmp_path, progress=lambda _msg: None)

    assert "2 小时上限" in str(excinfo.value)
    # 被拒的视频不应在报告库留下 meta.json 条目
    assert list(tmp_path.glob("*/meta.json")) == []


def test_pipeline_rejects_unknown_mode(tmp_path: Path):
    with pytest.raises(UsageError):
        run(URL, mode="epic", out_root=tmp_path, progress=lambda _msg: None)


def test_pipeline_preflights_missing_llm_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """缺 LLM 密钥必须在下载 / ASR 之前失败，否则前面的成本就白花了。"""
    settings = get_settings(llm_api_key="")
    monkeypatch.setattr(pipeline, "get_settings", lambda **_kw: settings)

    with pytest.raises(UsageError, match="LLM_API_KEY"):
        run(URL, out_root=tmp_path, progress=lambda _msg: None)

    # 预检失败不应留下任何 run 目录产物
    assert list(tmp_path.iterdir()) == []


def test_dashscope_language_hints_follow_settings(monkeypatch: pytest.MonkeyPatch):
    """ASR 语言提示可配置；auto 时不传 language_hints，由服务端自动识别。"""
    from videread.asr.dashscope import DashScopeAsr

    monkeypatch.setenv("DASHSCOPE_LANGUAGE", "en")
    backend = DashScopeAsr(get_settings())
    assert backend._task_parameters() == {
        "channel_id": [0],
        "language_hints": ["en"],
    }

    monkeypatch.setenv("DASHSCOPE_LANGUAGE", "auto")
    backend = DashScopeAsr(get_settings())
    assert backend._task_parameters() == {"channel_id": [0]}


def test_normalize_source_expands_bare_bvid():
    assert download.normalize_source(BVID) == URL
    assert download.normalize_source(f"  {BVID}  ") == URL


def test_normalize_source_keeps_url_and_local_path(tmp_path: Path):
    assert download.normalize_source(URL) == URL
    local = tmp_path / "sample.m4a"
    assert download.normalize_source(f" {local} ") == str(local)
    # 不是完整 BV 号（长度不符）时不做补全
    assert download.normalize_source("BV1xx") == "BV1xx"


def test_bare_bvid_hits_cache_written_by_full_url():
    """裸 BV 号与完整链接必须落到同一 run 目录，否则缓存会分裂。"""
    assert download.make_run_id(download.normalize_source(BVID), BVID) == download.make_run_id(
        URL, BVID
    )


def test_pipeline_refetches_meta_belonging_to_another_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """§11.3：run 目录里的 meta.json 若不属于本次请求，必须重新抓取而不是直接复用。"""
    run_dir = tmp_path / download.make_run_id(URL, BVID)
    run_dir.mkdir(parents=True)
    download.write_meta(
        download.VideoMeta(
            bvid=BVID,
            title="别的视频",
            uploader="x",
            duration=1.0,
            url="https://www.bilibili.com/video/BV1zz411c7mE",
        ),
        run_dir / "meta.json",
    )

    fetched: list[str] = []

    def _fake_fetch(url: str, settings: object, **_kwargs: object) -> None:
        fetched.append(url)
        raise UsageError("到此为止：能走到这里说明确实重新抓取了")

    monkeypatch.setattr(download, "fetch_meta", _fake_fetch)

    with pytest.raises(UsageError):
        run(URL, out_root=tmp_path, progress=lambda _msg: None)

    assert fetched == [URL]


def test_dashscope_base_url_is_configurable(monkeypatch: pytest.MonkeyPatch):
    """§6.5：专属/私有化 MaaS 部署可用 DASHSCOPE_BASE_URL 覆盖接入点。"""
    monkeypatch.setenv(
        "DASHSCOPE_BASE_URL", "https://ws-example.cn-beijing.maas.aliyuncs.com/api/v1"
    )
    monkeypatch.setenv("DASHSCOPE_API_KEY", "probe")

    from videread.asr.dashscope import DashScopeAsr
    from videread.config import get_settings

    backend = DashScopeAsr(get_settings())
    # 不真正发请求，只校验拼接结果：base_url 必须以 / 结尾，否则会拼成 /api/v1uploads
    request = backend._client.build_request("GET", "/uploads")
    assert str(request.url) == (
        "https://ws-example.cn-beijing.maas.aliyuncs.com/api/v1/uploads"
    )


def test_realtime_url_is_derived_from_base_url():
    """§6.5：实时后端地址由异步接入点推导（/api/v1 → /api-ws/v1/inference, https → wss）。"""
    from videread.asr.realtime import realtime_url

    assert realtime_url("https://dashscope.aliyuncs.com/api/v1") == (
        "wss://dashscope.aliyuncs.com/api-ws/v1/inference"
    )
    assert realtime_url("https://ws-example.cn-beijing.maas.aliyuncs.com/api/v1") == (
        "wss://ws-example.cn-beijing.maas.aliyuncs.com/api-ws/v1/inference"
    )


def test_realtime_backend_is_selectable(monkeypatch: pytest.MonkeyPatch):
    """§6.5：ASR_BACKEND=dashscope-realtime 可用；模型名按 realtime 关键字推导。"""
    monkeypatch.setenv("DASHSCOPE_API_KEY", "probe")
    monkeypatch.setenv("DASHSCOPE_MODEL", "paraformer-v2")

    from videread.asr import get_backend
    from videread.config import get_settings

    backend = get_backend(get_settings(asr_backend="dashscope-realtime"))
    assert backend.name == "dashscope-realtime"
    assert backend.model == "paraformer-realtime-v2"

    monkeypatch.setenv("DASHSCOPE_MODEL", "paraformer-realtime-v1")
    assert get_backend(get_settings(asr_backend="realtime")).model == (
        "paraformer-realtime-v1"
    )


def test_openai_asr_reuses_part_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """OpenAI 后端也按段落盘：部分段失败后重跑只补失败段，不重复计费。"""
    from videread.asr.base import AsrSegment
    from videread.asr.openai_whisper import OpenAiWhisperAsr

    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")
    backend = OpenAiWhisperAsr(get_settings(), cache_dir=tmp_path)
    calls: list[Path] = []

    def _fake(audio: Path) -> list[AsrSegment]:
        calls.append(audio)
        return [AsrSegment(start=0.0, end=1.0, text="你好")]

    monkeypatch.setattr(backend, "_transcribe_file", _fake)
    audio = tmp_path / "audio.wav"

    first = backend.transcribe(audio, duration=60.0)
    second = backend.transcribe(audio, duration=60.0)

    assert len(calls) == 1
    assert first == second
    assert list(tmp_path.glob("asr.part.000.0-60.jsonl"))


def test_no_proxy_ipv6_brackets_are_normalized(monkeypatch: pytest.MonkeyPatch):
    """httpx 解析 NO_PROXY 里的 `[::1]` 会抛 InvalidURL；载入配置时清洗掉。"""
    import httpx

    from videread.config import load_env

    monkeypatch.setenv("NO_PROXY", "localhost,[::1],::1")
    load_env()

    assert "[" not in os.environ["NO_PROXY"]
    client = httpx.Client(proxy=None)
    client.close()


def test_wav_cleaned_up_after_successful_run(tmp_path: Path):
    """跑完自动清理 audio.wav —— 它占 run 目录体积的 99.9%，且 ASR 之后没人再读。"""
    run_dir = _seed_run(tmp_path)

    report = run(URL, out_root=tmp_path)

    assert report.exists()
    assert not (run_dir / "audio.wav").exists()
    # 清理只针对 wav：报告与各级缓存必须原样保留，否则重跑要重新付费
    assert (run_dir / "asr.raw.jsonl").exists()
    assert (run_dir / "transcript.jsonl").exists()
    assert (run_dir / "outline.json").exists()
    assert (run_dir / "sections" / "s1.html").exists()


def test_keep_audio_preserves_wav(tmp_path: Path):
    """勾选保留音频时不清理，便于排查问题。"""
    run_dir = _seed_run(tmp_path)

    run(URL, out_root=tmp_path, keep_audio=True)

    assert (run_dir / "audio.wav").exists()


def test_wav_kept_when_run_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """失败时保留 wav：错误回显会列出已生成产物供续跑，删了就续不上。"""
    run_dir = _seed_run(tmp_path)
    (run_dir / "sections" / "s1.html").unlink()  # 逼逐节写作真的跑起来

    class _BrokenLlm:
        def __init__(self, _settings: object) -> None:
            raise LlmError("模拟 LLM 不可用")

    monkeypatch.setattr(pipeline, "LlmClient", _BrokenLlm)

    with pytest.raises(VidereadError):
        run(URL, out_root=tmp_path)

    assert (run_dir / "audio.wav").exists()

def test_resolve_run_dir_fresh_suffix(tmp_path: Path):
    """重新解析的目录递增：-r2 起、避开已存在目录、沿用 run_id 白名单字符。"""
    from videread.pipeline import _resolve_run_dir

    base = download.make_run_id(URL, BVID)
    # 非 fresh：恒为原名；目录不存在时 fresh 也是原名
    assert _resolve_run_dir(tmp_path, base, fresh=False) == tmp_path / base
    assert _resolve_run_dir(tmp_path, base, fresh=True) == tmp_path / base

    (tmp_path / base).mkdir()
    second = _resolve_run_dir(tmp_path, base, fresh=True)
    assert second == tmp_path / f"{base}-r2"
    second.mkdir()
    assert _resolve_run_dir(tmp_path, base, fresh=True) == tmp_path / f"{base}-r3"
    # -rN 与报告库 run_id 正则兼容，新报告不会从列表里消失
    from videread.web.library import _RUN_ID_RE

    assert _RUN_ID_RE.match(second.name)


def test_sync_mode_invalidates_sections_on_change(tmp_path: Path):
    """模式变化清空正文片段；同一模式重复运行保留缓存。"""
    run_dir = _seed_run(tmp_path)
    assert pipeline._sync_mode(run_dir, "standard") is False
    _write(run_dir / "sections" / "s2.html", "<p>旧模式正文</p>\n")

    assert pipeline._sync_mode(run_dir, "brief") is True
    assert not (run_dir / "sections").exists()
    assert (run_dir / "run.mode").read_text(encoding="utf-8").strip() == "brief"


def test_sync_writing_model_invalidates_sections_on_change(tmp_path: Path):
    """写作模型变化清空正文片段；历史 run 显式选模型时也会重写一次。"""
    run_dir = _seed_run(tmp_path)
    base = "https://api.deepseek.com/v1"
    assert pipeline._sync_writing_model(run_dir, "deepseek-chat", base_url=base, explicit=False) is False
    assert (run_dir / "sections" / "s1.html").is_file()

    assert pipeline._sync_writing_model(run_dir, "deepseek-reasoner", base_url=base, explicit=True) is True
    assert not (run_dir / "sections").exists()
    assert (run_dir / "run.model_write").read_text(encoding="utf-8").strip() == base + "::deepseek-reasoner"

    _write(run_dir / "sections" / "s1.html", "<p>新模型正文</p>\n")
    assert pipeline._sync_writing_model(run_dir, "deepseek-reasoner", base_url=base, explicit=True) is False
    assert (run_dir / "sections" / "s1.html").is_file()

    # 同模型名但换厂商：端点不同也要重写
    assert pipeline._sync_writing_model(run_dir, "deepseek-reasoner", base_url="https://other.example/v1", explicit=True) is True
    assert not (run_dir / "sections").exists()

    # 没有标记的历史 run：显式指定模型必须生效，不能照抄旧片段
    legacy = _seed_run(tmp_path / "legacy")
    assert pipeline._sync_writing_model(legacy, "model-x", base_url=base, explicit=True) is True
    assert not (legacy / "sections").exists()


def _fake_writer_client(text: str):
    """逐节写作的最小假客户端：只实现 _stage_sections 会用到的方法。"""

    class _Usage:
        total = 0

        def describe(self) -> str:
            return "0 tokens"

    class _FakeLlm:
        def __init__(self, _settings: object) -> None:
            self.usage = _Usage()

        def complete(self, **_kwargs: object) -> str:
            return f'<div data-source-units="u0001"><p>{text}</p></div>'

    return _FakeLlm


def test_regenerated_sections_force_rerender(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """补齐缺失分节后必须重渲染，不能把旧 report.html 当新结果返回。"""
    run_dir = _seed_run(tmp_path)
    (run_dir / "sections" / "s1.html").unlink()
    monkeypatch.setattr(pipeline, "LlmClient", _fake_writer_client("新写正文"))

    report = run(URL, out_root=tmp_path, progress=lambda _msg: None)

    html = report.read_text(encoding="utf-8")
    assert "新写正文" in html
    assert "已有报告" not in html


def test_sections_newer_than_report_trigger_rerender(tmp_path: Path):
    """正文片段比报告新（上次渲染前中断 / 外部修改）时按 mtime 兜底重渲染。"""
    run_dir = _seed_run(tmp_path)
    section = run_dir / "sections" / "s1.html"
    _write(section, '<div data-source-units="u0001"><p>补写正文</p></div>\n')
    report_mtime = (run_dir / "report.html").stat().st_mtime
    os.utime(section, (report_mtime + 5, report_mtime + 5))

    report = run(URL, out_root=tmp_path, progress=lambda _msg: None)

    assert "补写正文" in report.read_text(encoding="utf-8")


def test_legacy_run_mode_is_inferred_from_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """没有 run.mode 的历史 run：从报告反推旧模式，切换模式时真正重写。"""
    run_dir = _seed_run(tmp_path)
    _write(
        run_dir / "report.html",
        "<html><body><p>阅读模式：Deep；信息结构：mechanism</p></body></html>",
    )
    assert not (run_dir / "run.mode").exists()
    monkeypatch.setattr(pipeline, "LlmClient", _fake_writer_client("按标准模式重写"))

    report = run(URL, out_root=tmp_path, mode="standard", progress=lambda _msg: None)

    assert "按标准模式重写" in report.read_text(encoding="utf-8")
    assert (run_dir / "run.mode").read_text(encoding="utf-8").strip() == "standard"


def test_legacy_run_same_mode_keeps_sections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """历史 run 反推出同一模式时只补标记，不白付一次正文重写。"""
    run_dir = _seed_run(tmp_path)
    _write(
        run_dir / "report.html",
        "<html><body><p>阅读模式：Standard；信息结构：mechanism</p></body></html>",
    )

    class _Boom:
        def __init__(self, _settings: object) -> None:
            raise AssertionError("同模式重跑不应调用 LLM")

    monkeypatch.setattr(pipeline, "LlmClient", _Boom)

    report = run(URL, out_root=tmp_path, mode="standard", progress=lambda _msg: None)

    assert "阅读模式：Standard" in report.read_text(encoding="utf-8")
    assert (run_dir / "run.mode").read_text(encoding="utf-8").strip() == "standard"


def test_explicit_writing_model_reaches_settings_and_rerenders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """投印页选的写作模型覆盖配置，并让旧正文片段失效后重写。"""
    run_dir = _seed_run(tmp_path)
    seen: dict[str, object] = {}
    real_get_settings = pipeline.get_settings

    def _get_settings(**kwargs: object):
        seen.update(kwargs)
        return real_get_settings(**kwargs)

    monkeypatch.setattr(pipeline, "get_settings", _get_settings)
    monkeypatch.setattr(pipeline, "LlmClient", _fake_writer_client("换模型重写"))

    report = run(
        URL,
        out_root=tmp_path,
        progress=lambda _msg: None,
        llm_model_write="model-x",
    )

    assert seen.get("llm_model_write") == "model-x"
    expected = get_settings().llm_base_url + "::model-x"
    assert (run_dir / "run.model_write").read_text(encoding="utf-8").strip() == expected
    assert "换模型重写" in report.read_text(encoding="utf-8")


def test_writing_model_vendor_uses_saved_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """换厂商选写作模型：服务端按端点取 Key，逐节写作拿到该端点配置。"""
    run_dir = _seed_run(tmp_path)
    vendor_base = "https://vendor.example/v1"
    monkeypatch.setattr(
        pipeline.usersettings,
        "key_for_base_url",
        lambda base, **_kwargs: "sk-vendor" if base == vendor_base else "",
    )
    seen: list[object] = []
    FakeClient = _fake_writer_client("换厂商重写")

    class _Capturing(FakeClient):
        def __init__(self, settings: object) -> None:
            seen.append(settings)
            super().__init__(settings)

    monkeypatch.setattr(pipeline, "LlmClient", _Capturing)
    report = run(
        URL,
        out_root=tmp_path,
        progress=lambda _msg: None,
        llm_model_write="vendor-model",
        llm_base_url=vendor_base + "/",
    )

    assert seen, "逐节写作应新建客户端"
    assert seen[0].llm_base_url == vendor_base
    assert seen[0].llm_api_key == "sk-vendor"
    assert (run_dir / "run.model_write").read_text(encoding="utf-8").strip() == (
        vendor_base + "::vendor-model"
    )
    assert "换厂商重写" in report.read_text(encoding="utf-8")


def test_writing_model_vendor_without_saved_key_fails_early(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """选了未保存 Key 的厂商要在下载前报错，别白烧转写费用。"""
    monkeypatch.setattr(pipeline.usersettings, "key_for_base_url", lambda _base, **_kwargs: "")
    with pytest.raises(UsageError, match="还没有保存 API Key"):
        run(
            URL,
            out_root=tmp_path,
            progress=lambda _msg: None,
            llm_model_write="vendor-model",
            llm_base_url="https://vendor.example/v1",
        )
    assert list(tmp_path.iterdir()) == []


def test_asr_cached_respects_partial_marker(tmp_path: Path):
    """部分失败的 raw 不能当完整缓存；force_asr 同样绕过缓存。"""
    run_dir = _seed_run(tmp_path)
    assert pipeline._asr_cached(True, run_dir) is True
    _write(run_dir / pipeline._ASR_PARTIAL, "[]\n")
    assert pipeline._asr_cached(True, run_dir) is False
    (run_dir / pipeline._ASR_PARTIAL).unlink()
    assert pipeline._asr_cached(True, run_dir, force_asr=True) is False


def test_transcript_rebuilds_when_format_version_changes(tmp_path: Path):
    """派生规则变更后，旧版本 transcript 应重建一次（不重新调用 ASR）。"""
    run_dir = _seed_run(tmp_path)
    _write(
        run_dir / "transcript.jsonl",
        json.dumps(
            {"id": "u0001", "start": 0.0, "end": 12.0, "text": "旧版本内容", "source": "asr"},
            ensure_ascii=False,
        )
        + "\n",
    )
    _write(run_dir / "transcript.md", "旧版本 markdown\n")
    _write(run_dir / "transcript.version", "1\n")

    run(URL, out_root=tmp_path, progress=lambda _msg: None)

    units = _read_units(run_dir)
    assert units[0]["text"] == "我们今天讲缓存预热。"
    assert (run_dir / "transcript.version").read_text(encoding="utf-8").strip() == str(
        pipeline.TRANSCRIPT_FORMAT_VERSION
    )


def test_overwrite_drops_stale_asr_cache_before_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """覆盖重跑先删旧 raw：本次 ASR 失败后，下一次不能把旧转写当完整缓存。"""
    run_dir = _seed_run(tmp_path)
    old_raw = run_dir / "asr.raw.jsonl"
    _write(run_dir / pipeline._ASR_PARTIAL, "[]\n")
    assert old_raw.is_file()

    state = pipeline._RunState(
        url=URL,
        mode="standard",
        out_root=tmp_path,
        use_cache=False,
        keep_audio=False,
        force_asr=False,
        force_report=False,
        settings=get_settings(),
        write_settings=get_settings(),
        progress=lambda _msg: None,
    )
    state.run_dir = run_dir
    state.trace = pipeline.TraceWriter(run_dir / "run.trace.jsonl")
    state.meta = download.VideoMeta(
        bvid=BVID, title="缓存预热讲清楚", uploader="某UP主", duration=12.0, url=URL
    )
    state.wav = run_dir / "audio.wav"

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AsrError("模拟 ASR 失败")

    monkeypatch.setattr(pipeline, "get_backend", _boom)

    with pytest.raises(AsrError):
        pipeline._stage_asr(state)

    assert not old_raw.exists()
    assert not (run_dir / pipeline._ASR_PARTIAL).exists()


def test_disabling_frames_clears_old_frames_and_rerenders(tmp_path: Path):
    """关掉截图后：旧帧删除、旧报告里的 base64 图被去掉，正文不重写。"""
    run_dir = _seed_run(tmp_path)
    _write(
        run_dir / "report.html",
        '<html><body><figure><img src="data:image/jpeg;base64,AAAA"></figure></body></html>',
    )
    frame = run_dir / "frames" / "s1.jpg"
    frame.parent.mkdir(parents=True, exist_ok=True)
    frame.write_bytes(MINIMAL_JPEG)

    lines: list[str] = []
    report = run(URL, out_root=tmp_path, frames=False, progress=lines.append)

    assert not (run_dir / "frames").exists()
    assert not (run_dir / "frames.jsonl").exists()
    assert "data:image/jpeg;base64," not in report.read_text(encoding="utf-8")


def test_overwrite_clears_stale_qa_and_frames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """覆盖重跑清掉旧问答与截图；旧报告保留到新报告渲染成功。"""
    run_dir = _seed_run(tmp_path)
    _write(run_dir / "qa.jsonl", '{"question": "旧问题", "answer_html": "旧回答"}\n')
    _write(run_dir / "frames.jsonl", '{"section": "s1", "file": "frames/s1.jpg"}\n')
    frame = run_dir / "frames" / "s1.jpg"
    frame.parent.mkdir(parents=True, exist_ok=True)
    frame.write_bytes(MINIMAL_JPEG)

    def _fake_fetch(url, settings=None, *, enforce_limit=True, subtitle_dir=None):
        return download.VideoMeta(
            bvid=BVID, title="覆盖重印", uploader="某UP主", duration=12.0, url=URL,
        )

    def _no_audio(*_args: object, **_kwargs: object) -> None:
        raise AudioError("测试到此为止：覆盖清理已可断言")

    monkeypatch.setattr(download, "fetch_meta", _fake_fetch)
    monkeypatch.setattr(download, "download_audio", _no_audio)
    monkeypatch.setattr(download, "sessdata_expired_hint", lambda _s: None)

    with pytest.raises(VidereadError):
        run(URL, out_root=tmp_path, use_cache=False, progress=lambda _l: None)

    assert not (run_dir / "qa.jsonl").exists()
    assert not (run_dir / "frames.jsonl").exists()
    assert not (run_dir / "frames").exists()
    assert (run_dir / "report.html").is_file()


def test_fresh_dir_reparse_lands_in_new_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """重新解析落 -rN 新目录：旧目录与旧报告原样保留。"""
    old_dir = _seed_run(tmp_path)
    old_html = (old_dir / "report.html").read_text(encoding="utf-8")

    def _fake_fetch(url, settings=None, *, enforce_limit=True, subtitle_dir=None):
        return download.VideoMeta(
            bvid=BVID, title="重新解析", uploader="某UP主", duration=12.0, url=URL,
        )

    def _no_audio(*_args: object, **_kwargs: object) -> None:
        raise AudioError("测试到此为止：目录行为已可断言")

    monkeypatch.setattr(download, "fetch_meta", _fake_fetch)
    monkeypatch.setattr(download, "download_audio", _no_audio)

    with pytest.raises(VidereadError):
        run(URL, out_root=tmp_path, use_cache=False, fresh_dir=True, progress=lambda _l: None)

    new_dir = tmp_path / f"{download.make_run_id(URL, BVID)}-r2"
    assert new_dir.is_dir() and (new_dir / "meta.json").is_file()
    assert (old_dir / "report.html").read_text(encoding="utf-8") == old_html


def test_refetch_clears_old_subtitle_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """重新抓取时清掉旧字幕，不能把上一版字幕混进新 meta。"""
    run_dir = tmp_path / download.make_run_id(URL, BVID)
    _write(run_dir / "subtitle.zh-CN.srt", SRT_FULL)

    def _fake_fetch(url, settings=None, *, enforce_limit=True, subtitle_dir=None):
        _write(Path(subtitle_dir) / "subtitle.en.srt", "1\n00:00:00,000 --> 00:00:12,000\nhello\n")
        return download.VideoMeta(
            bvid=BVID, title="新抓取", uploader="某UP主", duration=12.0, url=URL
        )

    monkeypatch.setattr(download, "fetch_meta", _fake_fetch)
    state = SimpleNamespace(out_root=tmp_path, settings=get_settings(), fresh_dir=False)

    new_dir, meta = pipeline._fetch_meta_with_subtitles(state, URL)

    assert new_dir == run_dir
    assert not (run_dir / "subtitle.zh-CN.srt").exists()
    assert (run_dir / "subtitle.en.srt").is_file()
    assert meta.subtitles == [{"lang": "en", "path": "subtitle.en.srt"}]


def test_local_meta_cache_invalidated_when_file_or_url_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """本地文件缓存也要校验 meta.url 与文件时间，不能照抄旧报告。"""
    local = tmp_path / "sample.m4a"
    local.write_bytes(b"fake")
    uri = local.resolve().as_uri()
    run_dir = tmp_path / download.make_run_id(uri, "local")
    _write(
        run_dir / "meta.json",
        json.dumps(
            {
                "bvid": "local",
                "title": "旧标题",
                "uploader": "",
                "duration": 12.0,
                "url": "file:///elsewhere/old.m4a",
                "subtitles": [],
            },
            ensure_ascii=False,
        ),
    )
    monkeypatch.setattr(pipeline.audio_mod, "probe_duration", lambda *_a, **_k: 12.0)
    lines: list[str] = []
    state = pipeline._RunState(
        url=str(local),
        mode="standard",
        out_root=tmp_path,
        use_cache=True,
        keep_audio=False,
        force_asr=False,
        force_report=False,
        settings=get_settings(),
        write_settings=get_settings(),
        progress=lines.append,
    )

    pipeline._download_local(state, local)

    assert state.meta is not None and state.meta.title == "sample"
    assert state.meta.url == uri
    assert any("不一致" in line for line in lines)


def test_truncated_report_cache_is_rerendered(tmp_path: Path):
    run_dir = _seed_run(tmp_path)
    _write(run_dir / "report.html", "<html><body>半截")

    lines: list[str] = []
    report = run(URL, out_root=tmp_path, progress=lines.append)

    assert report.read_text(encoding="utf-8").rstrip().endswith("</html>")
    assert "半截" not in report.read_text(encoding="utf-8")


def test_corrupt_transcript_cache_is_rebuilt(tmp_path: Path):
    run_dir = _seed_run(tmp_path)
    _write(run_dir / "transcript.jsonl", "{ broken\n")

    run(URL, out_root=tmp_path, progress=lambda _line: None)

    units = _read_units(run_dir)
    assert units and units[0]["text"] == "我们今天讲缓存预热。"


# ------------------------------------------------- 充电专属试看预览兜底


def test_preview_guard_aborts_on_short_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """音频远短于元信息时长 = 只拿到试看预览，守卫应拒绝。"""
    source = tmp_path / "audio.m4a"
    source.write_bytes(b"fake")
    monkeypatch.setattr(pipeline.audio_mod, "probe_duration", lambda *_a, **_k: 2.0)

    with pytest.raises(download.DownloadError, match="试看内容"):
        pipeline._guard_preview_audio(source, 12.0, get_settings())


def test_preview_guard_passes_full_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "audio.m4a"
    source.write_bytes(b"fake")
    monkeypatch.setattr(pipeline.audio_mod, "probe_duration", lambda *_a, **_k: 11.8)

    pipeline._guard_preview_audio(source, 12.0, get_settings())  # 不抛即通过


def test_preview_guard_skips_when_meta_duration_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "audio.m4a"
    source.write_bytes(b"fake")

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("元信息时长未知时不应调用 ffprobe")

    monkeypatch.setattr(pipeline.audio_mod, "probe_duration", _boom)
    pipeline._guard_preview_audio(source, 0.0, get_settings())


def test_pipeline_rejects_preview_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """端到端：meta 12s + 缓存里只有 2s 的「预览」音频 → 下载阶段中止（退出码 2）。"""
    run_dir = tmp_path / download.make_run_id(URL, BVID)
    run_dir.mkdir(parents=True)
    _write(
        run_dir / "meta.json",
        json.dumps(
            {
                "bvid": BVID,
                "title": "充电专属课",
                "uploader": "某UP主",
                "duration": 12.0,
                "url": URL,
                "cover": "",
                "description": "",
                "subtitles": [],
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    _write(run_dir / "audio.m4a", "fake-preview")
    monkeypatch.setattr(pipeline.audio_mod, "probe_duration", lambda *_a, **_k: 2.0)
    lines: list[str] = []

    with pytest.raises(VidereadError) as excinfo:
        run(URL, out_root=tmp_path, progress=lines.append)

    assert excinfo.value.exit_code == 2
    assert "试看内容" in str(excinfo.value)
