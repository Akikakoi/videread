"""PDF 导出：用本机 Edge / Chrome 的无头打印能力把 report.html 转成 PDF。

不引入额外 Python 依赖：Windows 10/11 自带 Edge，Chromium 内核对本报告的
CSS（含 base64 内嵌图片）保真度最高。查找顺序：`PDF_BROWSER_BIN` 环境变量
→ 常见安装路径 → PATH 上的 msedge / chrome。产物 `report.pdf` 落在 run
目录，按文件新旧做缓存，重复导出不重复调用浏览器。
"""

from __future__ import annotations

import re
import shutil
import sys
import tempfile
import threading
from pathlib import Path

from . import execution
from .config import PDF_TIMEOUT_SEC, Settings
from .errors import PdfError

# 常见安装位置（Windows 优先，兼顾 macOS / Linux 的默认路径）
_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/microsoft-edge",
    "/usr/bin/google-chrome",
)

# 同一产物的并发导出（Web 里点两次 / 批量导出撞上单份导出）不能同时写
# 同一个目标文件：按输出路径加进程内锁，缓存检查与替换都在锁内完成。
_artifact_locks: dict[str, threading.Lock] = {}
_artifact_locks_guard = threading.Lock()


def artifact_lock(path: Path) -> threading.Lock:
    """取某个导出产物的进程内锁（key 为解析后的绝对路径）。"""
    key = str(path.resolve())
    with _artifact_locks_guard:
        return _artifact_locks.setdefault(key, threading.Lock())


def find_browser(settings: Settings | None = None) -> str | None:
    """定位可用的 Edge / Chrome 可执行文件；找不到返回 None。"""
    explicit = (settings.pdf_browser if settings else None) or ""
    explicit = explicit.strip()
    if explicit:
        return explicit if Path(explicit).is_file() else None

    for candidate in _CANDIDATES:
        if Path(candidate).is_file():
            return candidate

    for name in ("msedge", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    return None


def browser_command(browser: str, profile: str, *extra: str) -> list[str]:
    """无头浏览器的公共启动参数；各导出按需追加自己的动作参数。

    Linux（CI / Docker / 直接指定 Playwright Chromium）常缺 setuid sandbox
    权限，浏览器会因 SUID 沙箱直接退出（退出码 -5）；报告 HTML 本身已经过
    XSS 清洗且自包含，非 Windows 平台按无头导出惯例关闭沙箱并禁用 /dev/shm
    共享内存，Windows 保留默认沙箱。
    """
    sandbox_flags = [] if sys.platform == "win32" else [
        "--no-sandbox",
        "--disable-setuid-sandbox",
    ]
    return [
        browser,
        "--headless",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        *sandbox_flags,
        "--no-first-run",
        "--no-default-browser-check",
        f"--user-data-dir={profile}",
        *extra,
    ]


def valid_artifact(path: Path, magic: bytes) -> bool:
    """外部产物有效性：存在、非空且以指定魔数开头。"""
    if not path.is_file() or path.stat().st_size < 100:
        return False
    try:
        return path.read_bytes()[: len(magic)] == magic
    except OSError:
        return False


def expand_details(html: str) -> str:
    """给所有 `<details>` 补 `open` 属性（幂等）。

    PDF / 长图走无头浏览器静态渲染，没有点击交互，折叠块
    （视频简介 / 来源与处理说明）不展开内容就丢了。
    """
    return re.sub(r"<details(?![^>]*\bopen\b)", "<details open", html, flags=re.IGNORECASE)


def export_pdf(html_path: Path, out_pdf: Path, settings: Settings | None = None) -> Path:
    """把 `html_path` 打印为 `out_pdf`；产物已比 HTML 新时直接复用（缓存）。"""
    # Edge / Chrome 的无头打印对相对路径不可靠（可能解析到浏览器自身的工作
    # 目录），统一先转绝对路径再进命令行
    html_path = html_path.resolve()
    out_pdf = out_pdf.resolve()
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    with artifact_lock(out_pdf):
        # 缓存判定与替换必须在同一把锁内：两个并发请求都看到旧产物时会各起一次浏览器
        if out_pdf.is_file() and out_pdf.stat().st_mtime >= html_path.stat().st_mtime:
            return out_pdf

        browser = find_browser(settings)
        if browser is None:
            raise PdfError(
                "未找到 Edge / Chrome，无法导出 PDF。"
                "请安装 Microsoft Edge，或用 PDF_BROWSER_BIN 指定浏览器路径"
            )

        # 先写临时文件，校验通过后再原子替换目标；失败时旧产物保持原样
        tmp_pdf = out_pdf.with_name(out_pdf.stem + ".tmp.pdf")
        # 独立的临时用户数据目录：避免与正在运行的浏览器实例冲突，用完即删
        profile = tempfile.mkdtemp(prefix="videread-pdf-")
        temp_dir = Path(tempfile.mkdtemp(prefix="videread-pdf-print-"))
        try:
            # 打印的是展开折叠块后的副本：report.html 本体保持默认收起的交互
            print_html = temp_dir / html_path.name
            print_html.write_text(
                expand_details(html_path.read_text(encoding="utf-8")), encoding="utf-8"
            )
            cmd = browser_command(
                browser,
                profile,
                "--no-pdf-header-footer",
                f"--print-to-pdf={tmp_pdf}",
                print_html.resolve().as_uri(),
            )
            result = execution.run_command(
                cmd,
                timeout=PDF_TIMEOUT_SEC,
                error_cls=PdfError,
                missing_message=lambda program: f"浏览器启动失败（{program} 已不存在）",
                timeout_message=lambda seconds, _program: f"PDF 导出超时（{seconds:.0f}s）",
            )
            if result.returncode not in (0, None) and not valid_artifact(tmp_pdf, b"%PDF-"):
                raise PdfError(
                    f"PDF 导出失败（退出码 {result.returncode}）："
                    f"{result.stderr.strip()[-500:]}"
                )
        finally:
            shutil.rmtree(profile, ignore_errors=True)
            shutil.rmtree(temp_dir, ignore_errors=True)
            if not valid_artifact(tmp_pdf, b"%PDF-"):
                tmp_pdf.unlink(missing_ok=True)

        if not valid_artifact(tmp_pdf, b"%PDF-"):
            raise PdfError(f"PDF 导出失败：浏览器未产出有效文件 {out_pdf}")
        tmp_pdf.replace(out_pdf)
        return out_pdf
