"""配置与环境（对应开发文档 §10）。

配置分层：`.env` → 环境变量 → CLI 参数（后者覆盖前者）。
"""

from __future__ import annotations

import contextlib
import ipaddress
import math
import os
import shutil
import socket
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dotenv import load_dotenv

from .errors import UsageError

# src/videread/config.py -> 项目根
PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = PROJECT_ROOT / ".env"
BIN_DIR = PROJECT_ROOT / "bin"

DEFAULT_OUT_ROOT = PROJECT_ROOT / "runs"

# LLM 默认端点（.env 未设 LLM_BASE_URL 时；也是旧版单 Key 迁移时的默认归属端点）
DEFAULT_LLM_BASE_URL = "https://api.deepseek.com/v1"

# 无 Key 的本地网关（Ollama 等）用的占位 Key：只发给用户明确选择的回环端点，
# 绝不把 .env 里的真实 Key 发给其他厂商端点。
PLACEHOLDER_LLM_KEY = "sk-placeholder"

# --- 超时与上限（§12 Windows 落地清单）---
LLM_TIMEOUT_SEC = 180.0
ASR_SEGMENT_TIMEOUT_SEC = 600.0
MAX_VIDEO_DURATION_SEC = 2 * 3600

# 单次提交云 ASR 的音频时长上限；超过则按静音点切段并行提交（§6.5）
ASR_SEGMENT_SECONDS = 1800.0
# 云 ASR 并发提交的默认路数（ASR_MAX_CONCURRENCY 环境变量可覆盖）
ASR_MAX_CONCURRENCY = 3

# 实时（WebSocket）通道的单段时长上限，比异步通道短得多（ASR_REALTIME_SEGMENT_SECONDS 覆盖）。
# 实时通道是「一条连接推完一整段」的长连接：段越长，单次失败要重推的音频越多、
# 连接被服务端回收的风险越高。取 5 分钟让单次失败的重推代价可控，
# 且每段结束即落盘，中断后重跑只补未完成的段；多段之间按 ASR_MAX_CONCURRENCY 并行推流。
ASR_REALTIME_SEGMENT_SECONDS = 300.0

# 实时通道的推流倍速（ASR_REALTIME_SPEEDUP 覆盖）。1.0 = 按音频真实时长匀速推，
# 与官方示例一致；服务端按实时速率解码，推快了就来不及消费、缓冲堆压，
# 最终表现为 keepalive ping 超时（连接被判定假死而断开）。
# 实测 4.0 稳定（90s 音频 32s、完整 300s 段 90s 出结果），8.0 收益见顶（瓶颈
# 变为服务端收尾处理），不建议超过 4.0。
ASR_REALTIME_SPEEDUP = 1.0

# 逐节写作的并发路数。各节互相独立，串行调用是整个流水线最长的一段（§6.8）
LLM_WRITE_CONCURRENCY = 3

# 转写单元上限字符数（§5.3）
TRANSCRIPT_MAX_CHARS = 160

# 字幕优先：视频带平台字幕时直接用它构造转写稿，跳过音频下载与 ASR（§6.3）
SUBTITLE_FIRST = True

# 报告输出语言：默认 zh（简体中文，历史行为不变）。CLI --lang 或 .env 的
# REPORT_LANG 可覆盖。语言名见 LANG_NAMES，未收录的代码按原样透传给 LLM。
REPORT_LANG = "zh"

# 报告语言 → 展示名。名字直接写进 prompt，用各语言的「自称」而非中文译名，
# LLM 对自称的语种遵循度最好。zh 之外的语言按「词」计数篇幅。
# 只收录 zh / en / ja 三种（2026-10-22 用户决策）；未收录代码原样透传给 LLM。
LANG_NAMES = {
    "zh": "简体中文",
    "en": "English",
    "ja": "日本語",
}


def lang_display_name(code: str) -> str:
    """语言代码 → prompt 用的展示名；未收录的代码原样返回。"""
    return LANG_NAMES.get((code or "").strip().lower(), (code or "").strip())


# --- 报告模式与流水线阶段（CLI / Web / 流水线共用同一份定义）----------------
REPORT_MODES = ("standard", "deep", "brief", "outline")

#: 各阶段的展示名，顺序即执行顺序；`STAGE_KEYS` 是对应的 trace 事件名
STAGE_LABELS = ("下载", "音频处理", "转写", "规范化", "结构规划", "截图", "逐节写作", "渲染")
STAGE_KEYS = (
    "download",
    "audio",
    "asr",
    "transcript",
    "outline",
    "frames",
    "sections",
    "render",
)
STAGE_COUNT = len(STAGE_LABELS)

# 截图（纯展示模式）：按大纲节定点拉取视频小段抽帧，以 base64 内嵌报告。
# 默认关：--frames 显式开启，或 .env 设 FRAMES=1。
FRAMES_ENABLED = False
FRAME_CLIP_SECONDS = 5.0  # 每个截图点定点拉取的视频时长
FRAME_WIDTH = 960          # 输出图片宽度（等比缩放）
FRAME_JPEG_QUALITY = 4     # ffmpeg mjpeg -q:v（2 最优、数值越大越差，4 ≈ JPEG 80）
FRAME_LEAD_IN = 1.0        # 定点片段向前多取的秒数，用于抵消关键帧对齐误差

# PDF 导出：用本机 Edge / Chrome 无头打印，不引入额外依赖。
PDF_TIMEOUT_SEC = 120.0

# DashScope 接入点；专属/私有化（MaaS）部署可用 DASHSCOPE_BASE_URL 覆盖（§6.5）
DASHSCOPE_BASE_URL = "https://dashscope.aliyuncs.com/api/v1"


@dataclass(frozen=True)
class Settings:
    asr_backend: str
    subtitle_first: bool
    frames_enabled: bool
    dashscope_api_key: str
    dashscope_base_url: str
    dashscope_model: str
    # 提交给 Paraformer 的 language_hints；设为 auto 时不传该参数（服务端自动识别）
    dashscope_language: str
    # 云 ASR 并发提交路数（dashscope / openai / dashscope-realtime 切段后并行；local 不用）
    asr_max_concurrency: int
    # 实时通道单段时长上限与推流倍速（asr_realtime_segment_seconds / asr_realtime_speedup）
    asr_realtime_segment_seconds: float
    asr_realtime_speedup: float
    llm_base_url: str
    llm_api_key: str
    llm_model_plan: str
    llm_model_write: str
    llm_write_concurrency: int
    llm_timeout: float
    proxy: str | None
    cookies_from_browser: str | None
    cookies_file: str | None
    ffmpeg: str | None
    ffprobe: str | None
    pdf_browser: str | None
    # 报告输出语言（结构规划 / 逐节写作 / 问答的自然语言产出；zh 之外按词计篇幅）
    report_lang: str

    def require_dashscope(self) -> str:
        if not self.dashscope_api_key:
            raise UsageError(
                "缺少 DASHSCOPE_API_KEY，请复制 .env.example 为 .env 并填写密钥"
            )
        return self.dashscope_api_key

    def require_llm(self) -> str:
        if not self.llm_api_key:
            raise UsageError("缺少 LLM_API_KEY，请在 .env 中填写")
        return self.llm_api_key


def _normalize_no_proxy() -> None:
    """去掉 NO_PROXY 里的 IPv6 方括号。

    httpx 在按 `trust_env` 读取 NO_PROXY 时会把 `[::1]` 解析成非法端口
    （InvalidURL），导致 ASR / LLM 客户端在构造阶段就失败。`::1` 是等价写法，
    这里做一次幂等清洗；不改变代理本身的含义。
    """
    for key in ("NO_PROXY", "no_proxy"):
        raw = os.environ.get(key, "")
        if "[" in raw or "]" in raw:
            os.environ[key] = raw.replace("[", "").replace("]", "")


def load_env() -> None:
    """载入 .env（不覆盖已存在的环境变量），并确保项目根可被导入。"""
    load_dotenv(ENV_FILE, override=False)
    _normalize_no_proxy()


def resolve_binary(env_key: str, name: str) -> str | None:
    """外部程序解析顺序：环境变量 → 项目 bin/ → 系统 PATH（§6.4）。"""
    explicit = os.environ.get(env_key, "").strip()
    if explicit:
        return explicit

    candidates = [f"{name}.exe", name] if sys.platform == "win32" else [name]
    for candidate in candidates:
        local = BIN_DIR / candidate
        if local.is_file():
            return str(local)

    for candidate in candidates:
        found = shutil.which(candidate)
        if found:
            return found
    return None


def _env_float(key: str, default: float, *, minimum: float | None = None) -> float:
    raw = os.environ.get(key, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:  # 参数校验失败不重试（§11.2）
        raise UsageError(f"环境变量 {key} 不是合法数字：{raw!r}") from exc
    if not math.isfinite(value):
        raise UsageError(f"环境变量 {key} 必须是有限数字：{raw!r}")
    if minimum is not None and value < minimum:
        raise UsageError(f"环境变量 {key} 不能小于 {minimum:g}：{raw!r}")
    return value


def _env_int(key: str, default: int, *, minimum: int = 1) -> int:
    raw = os.environ.get(key, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:  # 参数校验失败不重试（§11.2）
        raise UsageError(f"环境变量 {key} 不是合法整数：{raw!r}") from exc
    if value < minimum:
        raise UsageError(f"环境变量 {key} 不能小于 {minimum}：{raw!r}")
    return value


def _env_bool(key: str, default: bool) -> bool:
    raw = os.environ.get(key, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise UsageError(f"环境变量 {key} 不是合法开关：{raw!r}")


def _is_local_llm_base(url: str) -> bool:
    """端点是否为本机回环地址（本地 Ollama 等无需 Key 的网关）。"""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in {"127.0.0.1", "localhost", "::1"}


def _resolve_llm_host_ips(host: str, port: int | None) -> list[str]:
    """解析域名得到的所有 IP；DNS 失败返回空列表。"""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return []
    return [str(info[4][0]) for info in infos]


@dataclass(frozen=True)
class LlmEndpoint:
    """校验后的 LLM 端点；`pinned_ip` 非空时连接目标须固定到该 IP。"""

    url: str
    host: str
    pinned_ip: str | None = None


def validate_llm_endpoint(url: str) -> LlmEndpoint:
    """校验设置接口收到的 LLM Base URL，阻断内网 / 元数据 SSRF 与 DNS 重绑定。

    允许公网地址与显式回环端点（Ollama / LM Studio 等本地网关）；拒绝
    私网、链路本地（含 169.254.169.254 云元数据）、保留网段、URL 内嵌
    凭据和无法解析的域名。域名端点同时返回已校验的 `pinned_ip`，供调用方
    固定连接目标，消除「校验时公网、连接时内网」的 TOCTOU 窗口。
    自建局域网网关可设 VIDEREAD_ALLOW_PRIVATE_LLM=1 显式放开（默认关闭）。
    """
    text = (url or "").strip()
    if not text or any(ch.isspace() or ord(ch) < 0x20 for ch in text):
        raise UsageError("Base URL 必须以 http(s):// 开头")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise UsageError(f"Base URL 不合法：{text!r}") from exc
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise UsageError("Base URL 必须以 http(s):// 开头")
    if parts.username or parts.password:
        raise UsageError("Base URL 不允许包含用户名或密码")
    host = parts.hostname.lower()
    if _is_local_llm_base(text):
        return LlmEndpoint(text, host)
    if os.environ.get("VIDEREAD_ALLOW_PRIVATE_LLM", "").strip().lower() in {
        "1", "true", "yes", "on"
    }:
        return LlmEndpoint(text, host)

    resolved: str | None
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        ips = _resolve_llm_host_ips(host, port)
        if not ips:
            raise UsageError(f"无法解析 Base URL 的主机：{host}") from None
        addresses = [ipaddress.ip_address(item) for item in ips]
        resolved = addresses[0].compressed
    else:
        resolved = None  # URL 已是 IP 字面量，无需固定；TLS 证书由用户自行承担
    for addr in addresses:
        # 域名解析到回环地址同样视为不安全：只允许字面量 localhost/127.0.0.1/::1
        if not addr.is_global:
            raise UsageError("Base URL 不允许指向内网、链路本地或保留地址")
    return LlmEndpoint(text, host, resolved)


def validate_llm_base_url(url: str) -> str:
    """`validate_llm_endpoint` 的字符串入口，供只需校验的调用方使用。"""
    return validate_llm_endpoint(url).url


def get_settings(**overrides: object) -> Settings:
    """读取配置；`overrides` 中非 None 的值覆盖环境变量（CLI 参数优先级最高）。"""
    load_env()
    proxy = (
        os.environ.get("HTTPS_PROXY", "").strip()
        or os.environ.get("HTTP_PROXY", "").strip()
        or None
    )
    cookies_file = os.environ.get("YTDLP_COOKIES_FILE", "").strip() or None
    if cookies_file:
        # 相对路径以项目根为基准，避免 yt-dlp 按 CWD 解析导致找不到文件
        path = Path(cookies_file).expanduser()
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        cookies_file = str(path) if path.is_file() else None
    settings = Settings(
        asr_backend=(os.environ.get("ASR_BACKEND", "dashscope").strip() or "dashscope"),
        subtitle_first=_env_bool("SUBTITLE_FIRST", SUBTITLE_FIRST),
        frames_enabled=_env_bool("FRAMES", FRAMES_ENABLED),
        dashscope_api_key=os.environ.get("DASHSCOPE_API_KEY", "").strip(),
        dashscope_base_url=(
            os.environ.get("DASHSCOPE_BASE_URL", "").strip() or DASHSCOPE_BASE_URL
        ),
        dashscope_model=(os.environ.get("DASHSCOPE_MODEL", "").strip() or "paraformer-v2"),
        dashscope_language=(
            os.environ.get("DASHSCOPE_LANGUAGE", "").strip() or "zh"
        ),
        asr_max_concurrency=_env_int("ASR_MAX_CONCURRENCY", ASR_MAX_CONCURRENCY),
        asr_realtime_segment_seconds=_env_float(
            "ASR_REALTIME_SEGMENT_SECONDS", ASR_REALTIME_SEGMENT_SECONDS, minimum=1.0
        ),
        # 倍速必须 >= 1.0：小于 1 会把音频放慢推，等于让服务端按更长的真实时间
        # 去解码同一段音频，白白拉长连接时长，反而更容易踩超时
        asr_realtime_speedup=max(
            1.0, _env_float("ASR_REALTIME_SPEEDUP", ASR_REALTIME_SPEEDUP)
        ),
        llm_base_url=(
            os.environ.get("LLM_BASE_URL", "").strip() or DEFAULT_LLM_BASE_URL
        ),
        llm_api_key=os.environ.get("LLM_API_KEY", "").strip(),
        llm_model_plan=(os.environ.get("LLM_MODEL_PLAN", "").strip() or "deepseek-chat"),
        llm_model_write=(os.environ.get("LLM_MODEL_WRITE", "").strip() or "deepseek-chat"),
        llm_write_concurrency=_env_int("LLM_WRITE_CONCURRENCY", LLM_WRITE_CONCURRENCY),
        llm_timeout=_env_float("LLM_TIMEOUT", LLM_TIMEOUT_SEC, minimum=1.0),
        proxy=proxy,
        cookies_from_browser=(
            os.environ.get("YTDLP_COOKIES_FROM_BROWSER", "").strip() or None
        ),
        cookies_file=cookies_file,
        ffmpeg=resolve_binary("FFMPEG_BIN", "ffmpeg"),
        ffprobe=resolve_binary("FFPROBE_BIN", "ffprobe"),
        pdf_browser=(os.environ.get("PDF_BROWSER_BIN", "").strip() or None),
        report_lang=(os.environ.get("REPORT_LANG", "").strip().lower() or REPORT_LANG),
    )
    # Web 设置页保存的用户配置覆盖 .env 默认；CLI overrides 最后应用，优先级最高
    from .usersettings import load_user_llm_settings, normalize_base_url

    user = load_user_llm_settings()
    user_fields: dict[str, Any] = {
        k: user[k] for k in user if hasattr(settings, k)
    }
    # 用户把端点切到别家却没给该端点保存 Key 时，不得沿用 .env 的 Key：
    # 否则原厂商的凭据会被发给新端点（例如选小米预设留空保存，DeepSeek Key 会发到小米）。
    # 回环端点（本地 Ollama 等）用占位 Key 保持可用；远程端点留空，由 require_llm 明确报错。
    if "llm_base_url" in user_fields and "llm_api_key" not in user_fields:
        env_base = normalize_base_url(settings.llm_base_url)
        user_base = normalize_base_url(str(user_fields["llm_base_url"]))
        if user_base != env_base:
            user_fields["llm_api_key"] = (
                PLACEHOLDER_LLM_KEY if _is_local_llm_base(user_base) else ""
            )
    if user_fields:
        settings = replace(settings, **user_fields)
    applied: dict[str, Any] = {k: v for k, v in overrides.items() if v is not None}
    if applied:
        settings = replace(settings, **applied)
    return settings


def configure_console() -> None:
    """避免 Windows 控制台中文乱码（§12）。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            with contextlib.suppress(ValueError, OSError):
                reconfigure(encoding="utf-8", errors="replace")
