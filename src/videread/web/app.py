"""FastAPI 应用：把 7 阶段流水线包成可观测的本地 Web 控制台。

路由见方案文件；只读接口 + SSE 进度 + 报告回放。仅绑本机，无鉴权。
"""

from __future__ import annotations

import asyncio
import json
import os
import queue
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask

from .. import frames as frames_mod
from .. import markdown, usersettings
from .. import pdf as pdf_mod
from .. import png as png_mod
from ..config import (
    DEFAULT_LLM_BASE_URL,
    PLACEHOLDER_LLM_KEY,
    LlmEndpoint,
    get_settings,
    validate_llm_base_url,
    validate_llm_endpoint,
)
from ..errors import UsageError, VidereadError
from ..report import qa
from . import batch_export, covers, library, probe
from .jobs import Job, JobBusy, JobManager

STATIC_DIR = Path(__file__).resolve().parent / "static"
#: 编辑风正式版页面目录（随包分发；原 demos/ 实验页已随 P4 退役删除，历史在 git）
EDITORIAL_DIR = STATIC_DIR / "editorial"
EDITORIAL_ASSETS = (
    "favicon.svg", "favicon.ico",
    "css/base.css", "css/index.css", "css/reader.css", "css/job.css",
    "js/common.js", "js/index.js", "js/reader.js", "js/job.js", "js/theme.js",
    "fonts/fraunces/index.css", "fonts/fraunces/500.css", "fonts/fraunces/600-italic.css",
    "fonts/noto-serif-sc/index.css", "fonts/noto-serif-sc/500.css", "fonts/noto-serif-sc/600.css",
    "fonts/ibm-plex-mono/index.css",
)
HEARTBEAT_SEC = 15.0
_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


class JobRequest(BaseModel):
    url: str
    mode: str = "standard"
    no_cache: bool = False
    keep_audio: bool = False
    frames: bool | None = None
    retry: bool = False
    lang: str | None = None
    # 本次投印的写作模型 / 端点；留空 = 跟随设置页 / .env
    model_write: str | None = None
    llm_base_url: str | None = None


class ProbeRequest(BaseModel):
    url: str


class QaRequest(BaseModel):
    question: str


class TitleRequest(BaseModel):
    title: str = ""


class BatchExportRequest(BaseModel):
    """批量导出：run_ids 顺序即打包顺序，format 支持 md / pdf。"""

    run_ids: list[str] = []
    format: str = "md"


class LlmSettingsRequest(BaseModel):
    """写作模型设置表单：api_key 留空 = 沿用已保存的 key（前端语义）。

    asr_backend 不属于本表单：缺省 None = 完全不碰转写引擎配置。
    """

    api_key: str = ""
    base_url: str = ""
    model_plan: str = ""
    model_write: str = ""
    asr_backend: str | None = None


class AsrSettingsRequest(BaseModel):
    """转写引擎设置表单：页面选项即事实源，保存即生效。"""

    backend: str


class ModelListRequest(BaseModel):
    """拉取可用模型列表：key / 网关留空则回退当前生效配置。"""

    api_key: str = ""
    base_url: str = ""


def _frame(item: dict) -> str:
    """SSE 帧：event + data + 空行（缺空行浏览器不派发）。"""
    data = json.dumps(item, ensure_ascii=False)
    return f"event: {item.get('type', 'message')}\ndata: {data}\n\n"


async def _event_stream(job: Job, request: Request, after: int = 0):
    """回放 `after` 之后的增量事件，再持续推送；心跳既防超时也让
    `is_disconnected` 有机会生效。

    前端先把快照里的日志渲染出来，再带 `after=快照的 seq` 连 SSE；只回放
    增量才不会把同一批日志渲染两遍。直接连接（after=0）仍能拿到全量回放。

    `queue.get` 必须走 `asyncio.to_thread`：生成器运行在事件循环线程里，
    直接阻塞会挂住整个服务的其他请求。
    """
    channel, backlog, was_terminal = job.subscribe(after)
    try:
        for item in backlog:
            yield _frame(item)
        # 只有订阅时刻已终态，终态事件才保证在 backlog（或客户端已持有 after
        # 之后的快照）。订阅后才完成时终态事件在 channel 里，必须等它到达。
        if was_terminal:
            return
        while True:
            if await request.is_disconnected():
                return
            try:
                item = await asyncio.to_thread(channel.get, True, HEARTBEAT_SEC)
            except queue.Empty:
                yield ": keep-alive\n\n"
                continue
            yield _frame(item)
            if item.get("type") in ("done", "error", "cancelled"):
                return
    finally:
        job.unsubscribe(channel)


def create_app(
    out_root: Path,
    self_base: str | None = None,
    allowed_hosts: set[str] | None = None,
) -> FastAPI:
    """`self_base`：本服务自身的基址（如 http://127.0.0.1:8765）。

    提供后「导出 PNG」走编辑风阅读页长图（无头浏览器截 /read/{run_id}?png=1）；
    为 None（离线测试等场景）时回退为直接截 report.html 的原始样式。

    `allowed_hosts`：非 None 时校验 HTTP Host 头，阻断 DNS rebinding 访问本机
    无鉴权接口。`web.__main__` 在绑定本机时传入白名单；绑 0.0.0.0 表示用户
    明确对外暴露，不启用校验。测试可留 None。
    """
    out_root = Path(out_root)
    manager = JobManager(out_root)

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        yield
        manager.close()

    app = FastAPI(title="videread", docs_url=None, redoc_url=None, lifespan=_lifespan)
    # demo 页面禁缓存：开发迭代时浏览器必须每次拿到最新 HTML
    _NO_CACHE = {"Cache-Control": "no-cache"}

    if allowed_hosts is not None:
        allowed = {host.strip().lower() for host in allowed_hosts if host.strip()}

        @app.middleware("http")
        async def _host_guard(request: Request, call_next):
            try:
                name = (urlsplit("//" + (request.headers.get("host") or "")).hostname or "")
            except ValueError:
                return Response("Host not allowed", status_code=400, media_type="text/plain")
            if name.lower() not in allowed:
                return Response("Host not allowed", status_code=400, media_type="text/plain")
            return await call_next(request)

    @app.middleware("http")
    async def _same_origin_guard(request: Request, call_next):
        """浏览器跨站发来的简单 POST（无 CORS 预检）不能碰无鉴权接口。

        本地 CLI / 测试没有 Origin 头，照常放行；同源页面带的 Origin 必须与
        Host 一致。`Origin: null`（file:// 打开的页面、沙箱 iframe 等）同样
        拒绝——编辑页请通过本机服务地址访问，而非双击本地 HTML 文件。
        """
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = (request.headers.get("origin") or "").strip()
            if origin:
                try:
                    parsed = urlsplit(origin)
                except ValueError:
                    parsed = None
                host = (request.headers.get("host") or "").lower()
                expected = f"{request.url.scheme.lower()}://{host}"
                actual = (
                    f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
                    if parsed is not None
                    else ""
                )
                if actual != expected:
                    return Response(
                        "Origin not allowed", status_code=403, media_type="text/plain"
                    )
        return await call_next(request)

    # 每个 run 一把问答锁：串行化同一报告的问答，避免历史交叉写入；
    # 锁表本身也用一把 guard 保护 setdefault，否则并发首问会各建一把锁。
    qa_locks: dict[str, threading.Lock] = {}
    qa_locks_guard = threading.Lock()

    def qa_lock(run_id: str) -> threading.Lock:
        with qa_locks_guard:
            return qa_locks.setdefault(run_id, threading.Lock())

    def _export_target(run_id: str) -> tuple[Path, Path, str]:
        """导出类接口的公共前置：定位 run、校验 report.html、取展示标题。"""
        run_dir = library.safe_run_dir(out_root, run_id)
        if run_dir is None:
            raise HTTPException(status_code=404, detail="未找到该 run")
        html_path = run_dir / "report.html"
        if not html_path.is_file():
            raise HTTPException(status_code=404, detail="该 run 还没有 report.html")
        return run_dir, html_path, library.run_title(out_root, run_id) or run_id

    def _attachment(
        path: Path, media_type: str, run_id: str, title: str, ext: str
    ) -> Response:
        """以附件下载：同时给 ASCII 回退与 RFC 5987 的 UTF-8 文件名。"""
        return Response(
            content=path.read_bytes(),
            media_type=media_type,
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{run_id}.{ext}"; '
                    f"filename*=UTF-8''{quote(title + '.' + ext)}"
                )
            },
        )

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # ------------------------------------------------------------------ 页面

    @app.get("/")
    def index() -> RedirectResponse:
        """磨砂玻璃控制台已退役（P4，见 plans/007）：根路径 302 到编辑风前端。"""
        return RedirectResponse("/editorial", status_code=302)

    def _editorial_page(filename: str) -> HTMLResponse:
        """读取编辑风页面；静态资源注入 mtime 版本号（与控制台同策略，
        改动后浏览器立即拉新版，不再依赖 no-cache 每次回源）。"""
        page = EDITORIAL_DIR / filename
        if not page.is_file():
            raise HTTPException(status_code=500, detail=f"缺少编辑风页面：{page}")
        html = page.read_text(encoding="utf-8")
        for asset in EDITORIAL_ASSETS:
            plain = f"/static/editorial/{asset}"
            if plain not in html:
                continue
            full = EDITORIAL_DIR / asset
            stamp = int(full.stat().st_mtime) if full.is_file() else 0
            html = html.replace(plain, f"{plain}?v={stamp}")
        return HTMLResponse(html, headers=_NO_CACHE)

    @app.get("/editorial", response_class=HTMLResponse)
    def editorial() -> HTMLResponse:
        """编辑风主页（正式版）：杂志排版的报告库 + 投印入口，与控制台双轨过渡。"""
        return _editorial_page("index.html")

    @app.get("/read/{run_id}", response_class=HTMLResponse)
    def editorial_read(run_id: str) -> HTMLResponse:
        """编辑风全文阅读页（新标签页打开）：抓取 report.html 重排为杂志版式。"""
        return _editorial_page("reader.html")

    @app.get("/editorial/job/{job_id}", response_class=HTMLResponse)
    def editorial_job(job_id: str) -> HTMLResponse:
        """编辑风投印工单页：八阶段步进器 + 排印日志 + 取消，SSE 实时刷新。"""
        return _editorial_page("job.html")

    @app.get("/report/{run_id}", response_class=HTMLResponse)
    def report(run_id: str) -> HTMLResponse:
        _run_dir, path, _title = _export_target(run_id)
        return HTMLResponse(path.read_text(encoding="utf-8"))

    @app.get("/api/runs/{run_id}/markdown")
    def run_markdown(run_id: str) -> Response:
        """把 report.html 转成 Markdown 下载（仅纯文本报告）。

        Markdown 表达不了报告里的 CSS 组件，导出只保留文字层次（见 `markdown` 模块）。
        文件名同时给 ASCII 回退与 RFC 5987 的 UTF-8 形式，中文标题在各浏览器都能落对。
        """
        run_dir, path, title = _export_target(run_id)
        if frames_mod.has_frames(run_dir):
            raise HTTPException(
                status_code=409,
                detail="该报告带视频截图，不提供 Markdown 导出（截图离开 run 目录无法显示）；"
                "请改用 PDF / PNG 长图导出",
            )

        return Response(
            content=markdown.html_to_markdown(path.read_text(encoding="utf-8")),
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{run_id}.md"; '
                    f"filename*=UTF-8''{quote(title + '.md')}"
                )
            },
        )

    # ------------------------------------------------------------------ 报告库

    @app.get("/api/runs/{run_id}/pdf")
    def run_pdf(run_id: str) -> Response:
        """导出 report.pdf（Edge / Chrome 无头打印，产物缓存于 run 目录）。

        首次导出调用一次浏览器；report.html 更新后重新导出。
        浏览器缺失或打印失败转 400，前端展示后端给出的具体原因。
        """
        run_dir, html_path, title = _export_target(run_id)
        try:
            pdf_path = pdf_mod.export_pdf(html_path, run_dir / "report.pdf", get_settings())
        except VidereadError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _attachment(pdf_path, "application/pdf", run_id, title, "pdf")

    @app.get("/api/runs/{run_id}/png")
    def run_png(run_id: str) -> Response:
        """导出竖长 PNG（Edge / Chrome 无头截图，产物缓存于 run 目录）。

        配置了 self_base 时优先截编辑风阅读页（/read/{run_id}?png=1），
        失败转 400，前端展示后端给出的具体原因。
        """
        run_dir, html_path, title = _export_target(run_id)
        try:
            if self_base:
                # 编辑风长图：缓存判据仍是 report.html 的新旧
                png_path = png_mod.export_reader_png(
                    f"{self_base}/read/{quote(run_id)}?png=1",
                    run_dir / "report.png",
                    get_settings(),
                    cache_key=html_path,
                )
            else:
                png_path = png_mod.export_png(html_path, run_dir / "report.png", get_settings())
        except VidereadError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _attachment(png_path, "image/png", run_id, title, "png")

    @app.post("/api/runs/export")
    def api_export_runs(payload: BatchExportRequest) -> FileResponse:
        """批量导出报告为 ZIP（Markdown / PDF / PNG）。

        单份导出的规则原样复用：Markdown 不含图片，所选报告里只要有带
        视频截图的一律整批拒绝并列出标题，避免交出一个缺文件的压缩包；
        PDF / PNG 命中 run 目录里的缓存时不再调用浏览器。
        """
        run_ids = list(dict.fromkeys(payload.run_ids or []))
        if not run_ids:
            raise HTTPException(status_code=400, detail="还没有勾选任何报告")
        if len(run_ids) > batch_export.MAX_BATCH:
            raise HTTPException(
                status_code=400,
                detail=f"一次最多导出 {batch_export.MAX_BATCH} 期，请分批操作",
            )
        fmt = (payload.format or "").strip().lower()
        if fmt not in batch_export.EXPORT_FORMATS:
            raise HTTPException(
                status_code=400,
                detail="批量导出只支持 Markdown（md）、PDF（pdf）或 PNG（png）",
            )

        framed: list[str] = []
        for run_id in run_ids:
            run_dir = library.safe_run_dir(out_root, run_id)
            if run_dir is None:
                raise HTTPException(status_code=404, detail=f"未找到该 run：{run_id}")
            if not (run_dir / "report.html").is_file():
                raise HTTPException(
                    status_code=404, detail=f"该 run 还没有 report.html：{run_id}"
                )
            if fmt == "md" and frames_mod.has_frames(run_dir):
                framed.append(library.run_title(out_root, run_id) or run_id)
        if framed:
            names = "、".join(f"《{title}》" for title in framed[:5])
            if len(framed) > 5:
                names += f" 等 {len(framed)} 期"
            raise HTTPException(
                status_code=409,
                detail=f"{names}带视频截图，Markdown 导出不含图片；请改用 PDF / PNG",
            )

        try:
            archive, exported = batch_export.build_archive(
                out_root, run_ids, fmt, get_settings(), self_base=self_base
            )
        except VidereadError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        return FileResponse(
            archive,
            media_type="application/zip",
            filename=f"videread-{fmt}-{stamp}.zip",
            headers={"X-Exported": str(len(exported))},
            background=BackgroundTask(archive.unlink, missing_ok=True),
        )

    @app.get("/api/config")
    def api_config() -> dict:
        """非密钥配置摘要：ASR 后端与模型名、LLM 模型名（编辑风页脚版权页展示用）。

        只吐后端类型与模型名，任何密钥与网关地址都不经过此接口。
        """
        s = get_settings()
        backend = (s.asr_backend or "").strip().lower()
        asr_model = ""
        dashscope_backends = {
            "dashscope", "paraformer", "paraformer-v2", "qwen",
            "dashscope-realtime", "realtime",
            "paraformer-realtime", "paraformer-realtime-v2",
        }
        if backend in dashscope_backends or backend.startswith("dashscope-"):
            # 实时通道未显式配置 realtime 模型时会自动改用 paraformer-realtime-v2，
            # 页脚要展示真正生效的模型，而不是 .env 里的异步默认值
            if "realtime" in backend or "realtime" in s.dashscope_model:
                asr_model = (
                    s.dashscope_model
                    if "realtime" in s.dashscope_model
                    else "paraformer-realtime-v2"
                )
            else:
                asr_model = s.dashscope_model
        elif backend == "openai":
            asr_model = os.environ.get("OPENAI_ASR_MODEL", "").strip() or "whisper-1"
        elif backend == "local":
            asr_model = os.environ.get("LOCAL_ASR_MODEL", "").strip() or "faster-whisper/small"
        elif backend == "funasr":
            asr_model = (
                os.environ.get("FUNASR_MODEL", "").strip() or "paraformer-zh"
            ) + "（本地）"
        return {
            "asr_backend": s.asr_backend,
            "asr_model": asr_model,
            "llm_model_plan": s.llm_model_plan,
            "llm_model_write": s.llm_model_write,
            "frames": s.frames_enabled,
        }

    @app.get("/api/runs")
    def api_runs(
        page: int = 1,
        page_size: int = library.DEFAULT_PAGE_SIZE,
        q: str = "",
        fav: int = 0,
    ) -> dict:
        """报告库分页查询：page 从 1 起，q 过滤标题 / UP主 / BV 号，fav=1 只看收藏。

        page_size 只接受 5/10/20/50，其余回落到默认值；越界页码会被夹到有效范围。
        每条结果都带 favorite 标记；只看收藏时按收藏先后排列。
        """
        result = library.query_runs(
            out_root,
            page=page,
            page_size=page_size,
            keyword=q,
            favorites_only=bool(fav),
        )
        return {"out_root": str(out_root), **result}

    @app.get("/api/runs/{run_id}/cover")
    def api_run_cover(run_id: str) -> Response:
        """按需返回视频封面：首次请求抓取并缓存到 run 目录，失败回 404。

        目录缩略图逐条加载这里；前端见到 404 就隐去缩略图，不必先等
        `/api/runs` 返回字段，也不会让本地文件 / 失效视频拖慢列表。
        """
        if library.safe_run_dir(out_root, run_id) is None:
            raise HTTPException(status_code=404, detail="未找到该 run")
        path = covers.ensure_cover(out_root, run_id, settings=get_settings())
        if path is None:
            return Response(status_code=404)
        return FileResponse(
            path,
            media_type=covers.media_type(path),
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/api/search")
    def api_search(q: str = "") -> dict:
        """全文检索转写稿：q 过短返回空，前端据此回退到标题过滤。"""
        return {"query": q, "results": library.search_runs(out_root, q)}

    @app.get("/api/stats")
    def api_stats() -> dict:
        """成本面板数据源：全库累计概览 + 按日汇总。"""
        return {
            "overview": library.usage_overview(out_root),
            "days": library.usage_stats(out_root),
        }

    @app.get("/api/runs/{run_id}")
    def api_run(run_id: str) -> dict:
        detail = library.run_detail(out_root, run_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="未找到该 run")
        return detail

    @app.delete("/api/runs/{run_id}")
    def api_delete_run(run_id: str) -> dict:
        """删除一个 run 的全部产物；报告库前端有二次确认，这里不静默兜底。"""
        if not library.delete_run(out_root, run_id):
            raise HTTPException(status_code=404, detail="未找到该 run")
        return {"deleted": run_id}

    # ------------------------------------------------------------------ 收藏

    @app.post("/api/runs/{run_id}/favorite")
    def api_add_favorite(run_id: str) -> dict:
        """收藏一个 run（写入 out_root 下的 .favorites.json）。"""
        if library.safe_run_dir(out_root, run_id) is None:
            raise HTTPException(status_code=404, detail="未找到该 run")
        library.set_favorite(out_root, run_id, True)
        return {"run_id": run_id, "favorite": True}

    @app.delete("/api/runs/{run_id}/favorite")
    def api_remove_favorite(run_id: str) -> dict:
        """取消收藏；重复取消同样返回成功，前端不必先查状态。"""
        if library.safe_run_dir(out_root, run_id) is None:
            raise HTTPException(status_code=404, detail="未找到该 run")
        library.set_favorite(out_root, run_id, False)
        return {"run_id": run_id, "favorite": False}

    # ------------------------------------------------------------- 标题改名

    @app.post("/api/runs/{run_id}/title")
    def api_rename_run(run_id: str, payload: TitleRequest) -> dict:
        """改报告库的展示标题（写入 out_root 下的 .titles.json 覆盖表）。

        标题非空白即覆盖，空白视为恢复原标题（meta.json 与 report.html
        始终原样保留）。列表、检索与导出文件名都从同一条路径取标题，
        改一处全部生效。
        """
        title = (payload.title or "").strip()
        if len(title) > library.TITLE_MAX_CHARS:
            raise HTTPException(
                status_code=400,
                detail=f"标题最长 {library.TITLE_MAX_CHARS} 字（当前 {len(title)} 字）",
            )
        result = library.set_title(out_root, run_id, title)
        if result is None:
            raise HTTPException(status_code=404, detail="未找到该 run")
        return result

    # ------------------------------------------------------------- 报告内问答

    @app.post("/api/runs/{run_id}/qa")
    def ask_question(run_id: str, payload: QaRequest) -> dict:
        """就一份报告提问：检索转写稿 → 模型作答 → 追加 qa.jsonl。

        同步 def 路由由 FastAPI 丢线程池执行，不会阻塞 SSE 事件循环；
        同一 run 加锁串行，避免并发问答交叉写历史。
        """
        run_dir = library.safe_run_dir(out_root, run_id)
        if run_dir is None:
            raise HTTPException(status_code=404, detail="未找到该 run")
        if not (run_dir / "transcript.jsonl").is_file():
            raise HTTPException(status_code=409, detail="该 run 没有可用的转写稿，无法问答")

        question = (payload.question or "").strip()
        try:
            with qa_lock(run_id):
                answer = qa.answer_question(run_dir, question)
                qa.append_history(run_dir, question, answer)
        except VidereadError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        detail = library.run_detail(out_root, run_id) or {}
        return {"run_id": run_id, "url": detail.get("url"), **answer.to_dict()}

    @app.get("/api/runs/{run_id}/qa")
    def qa_history(run_id: str) -> dict:
        """回放该 run 的历史问答；qa.jsonl 不存在时返回空列表。"""
        run_dir = library.safe_run_dir(out_root, run_id)
        if run_dir is None:
            raise HTTPException(status_code=404, detail="未找到该 run")
        return {"run_id": run_id, "history": qa.load_history(run_dir)}

    @app.delete("/api/runs/{run_id}/qa/{index}")
    def delete_qa_record(run_id: str, index: int) -> dict:
        """删除一条历史问答；index 与 GET 返回的 history 下标一致（从 0 起）。

        与提问共用同一把 run 锁，避免删除与追加并发时互相覆盖文件。
        """
        run_dir = library.safe_run_dir(out_root, run_id)
        if run_dir is None:
            raise HTTPException(status_code=404, detail="未找到该 run")
        with qa_lock(run_id):
            removed = qa.delete_history(run_dir, index)
        if removed is None:
            raise HTTPException(status_code=404, detail="未找到这条提问记录")
        return {"run_id": run_id, "deleted": index}

    # --------------------------------------------------------- 模型设置

    def _settings_payload() -> dict:
        """设置弹窗数据：生效配置 + 脱敏 key；完整 key 永不出后端。

        saved_keys 是「端点 → 脱敏 Key」表：前端切换服务商时据此提示
        该端点是否已保存过 Key，留空即沿用，不会覆盖别家的 Key。
        """
        s = get_settings()
        user = usersettings.load_user_llm_settings()
        saved_keys = {
            base: usersettings.mask_key(key)
            for base, key in usersettings.load_api_keys().items()
        }
        # 前端「写作模型」二级菜单按此过滤厂商：设置页保存过的端点 + 当前生效
        # 端点 + .env 配好的端点都算已有 Key（只给端点，不给 Key 本身）
        keyed_bases = {usersettings.normalize_base_url(base) for base in usersettings.load_api_keys()}
        if s.llm_api_key:
            keyed_bases.add(usersettings.normalize_base_url(s.llm_base_url))
        env_base = os.environ.get("LLM_BASE_URL", "").strip() or DEFAULT_LLM_BASE_URL
        if os.environ.get("LLM_API_KEY", "").strip():
            keyed_bases.add(usersettings.normalize_base_url(env_base))
        # 占位 Key 只用于无 Key 的回环网关，不是用户保存的真实凭据，
        # 不能按真实 Key 展示掩码或宣称「已有 Key」。
        has_real_key = bool(s.llm_api_key) and s.llm_api_key != PLACEHOLDER_LLM_KEY
        return {
            "base_url": s.llm_base_url,
            "model_plan": s.llm_model_plan,
            "model_write": s.llm_model_write,
            "api_key_masked": usersettings.mask_key(s.llm_api_key) if has_real_key else "",
            "has_key": has_real_key,
            "source": "custom" if (user.get("llm_base_url") or user.get("llm_api_key")) else "env",
            "saved_keys": saved_keys,
            "available_endpoints": sorted(keyed_bases),
            # 转写引擎：asr_backend 是当前生效值（含用户覆盖），
            # asr_backend_custom 是用户落盘的覆盖值（空 = 跟随 .env）
            "asr_backend": s.asr_backend,
            "asr_backend_custom": user.get("asr_backend", ""),
        }

    @app.get("/api/settings")
    def api_get_settings() -> dict:
        return _settings_payload()

    @app.post("/api/settings")
    def api_save_settings(payload: LlmSettingsRequest) -> dict:
        """保存写作模型设置；空 base_url / 模型名不覆盖已有值。

        只碰 LLM 字段，转写引擎配置不受影响（各页签互不干扰）。
        """
        try:
            base_url = (payload.base_url or "").strip()
            if base_url:
                validate_llm_base_url(base_url)
            usersettings.save_user_llm_settings(
                llm_api_key=(payload.api_key or "").strip() or "keep",
                llm_base_url=payload.base_url,
                llm_model_plan=payload.model_plan,
                llm_model_write=payload.model_write,
                asr_backend=payload.asr_backend,
            )
        except UsageError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _settings_payload()

    @app.post("/api/settings/asr")
    def api_save_asr_settings(payload: AsrSettingsRequest) -> dict:
        """保存转写引擎设置；只碰 asr_backend，写作模型配置不受影响。"""
        backend = (payload.backend or "").strip().lower()
        if not backend:
            raise HTTPException(status_code=400, detail="请选择一个转写引擎")
        try:
            usersettings.save_user_llm_settings(asr_backend=backend)
        except UsageError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _settings_payload()

    @app.delete("/api/settings")
    def api_clear_settings() -> dict:
        """清空写作模型配置，回退 .env / 内置默认；转写引擎的页面选择保留。"""
        usersettings.clear_user_llm_settings(keep_asr=True)
        return _settings_payload()

    class _PinnedHostTransport(httpx.BaseTransport):
        """TCP 目标固定到已校验 IP，同时保留原 Host 头与 TLS SNI/证书主机名。"""

        def __init__(self, host: str, ip: str) -> None:
            self._host = host
            self._ip = ip
            self._inner = httpx.HTTPTransport()

        def handle_request(self, request: httpx.Request) -> httpx.Response:
            url = request.url.copy_with(host=self._ip)
            headers = request.headers.copy()
            port = request.url.port
            default_port = (request.url.scheme == "https" and port == 443) or (
                request.url.scheme == "http" and port == 80
            )
            headers["Host"] = (
                self._host if port is None or default_port else f"{self._host}:{port}"
            )
            pinned = httpx.Request(
                request.method,
                url,
                headers=headers,
                content=request.read(),
                extensions={**request.extensions, "sni_hostname": self._host},
            )
            return self._inner.handle_request(pinned)

        def close(self) -> None:
            self._inner.close()

    def _openai_probe_client(endpoint: LlmEndpoint, api_key: str, timeout: float) -> Any:
        """用已校验端点构造 OpenAI 客户端；域名端点固定到校验时的 IP（只解析一次 DNS）。"""
        from openai import OpenAI

        if endpoint.pinned_ip is None:
            return OpenAI(api_key=api_key, base_url=endpoint.url, timeout=timeout)
        transport = _PinnedHostTransport(endpoint.host, endpoint.pinned_ip)
        http_client = httpx.Client(transport=transport, timeout=timeout)
        # SDK 运行时通过 is_legacy_httpx_sync_client 接受 httpx.Client，
        # 仅类型标注指向新版 httpx2.Client；项目直接依赖 httpx 以兼容旧版 openai。
        return OpenAI(
            api_key=api_key,
            base_url=endpoint.url,
            http_client=http_client,  # type: ignore[arg-type]
        )

    @app.post("/api/settings/test")
    def api_test_settings(payload: LlmSettingsRequest) -> dict:
        """用表单配置（缺省回退生效配置）发一次极小补全，验证连通性。

        表单里没填 key 时沿用已保存/环境里的 key；都没有则用占位串，
        让 Ollama 这类不需要 key 的本地网关也能测。
        """
        s = get_settings()
        try:
            endpoint = validate_llm_endpoint((payload.base_url or "").strip() or s.llm_base_url)
        except UsageError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        model = (payload.model_plan or "").strip() or s.llm_model_plan
        api_key = _resolve_llm_key(payload.api_key, endpoint.url)
        if not model:
            raise HTTPException(status_code=400, detail="请先填写规划模型名")

        client = None
        try:
            client = _openai_probe_client(endpoint, api_key, 20.0)
            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": "请只回复两个字：连通"}],
                max_tokens=64,
            )
            choices = getattr(response, "choices", None) or []
            message = getattr(choices[0], "message", None) if choices else None
            content = (getattr(message, "content", None) or "").strip()
            reasoning = (getattr(message, "reasoning_content", None) or "").strip()
        except Exception as exc:  # 连网失败是预期路径，统一转成可读文案
            detail = str(exc)
            raise HTTPException(
                status_code=400, detail=f"连接失败：{detail[:300]}"
            ) from exc
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()
        reply = content or reasoning
        note = ""
        if not content and reasoning:
            note = "连接正常；该模型是推理型（先思维链后正文），测试上限内只产出了思维链"
        elif not reply:
            note = "连接正常（Key 与模型名均有效）；该模型在测试上限内没产出文本，正式写作无此限制"
        return {"ok": True, "model": model, "reply": reply[:50], "note": note}

    def _resolve_llm_key(form_key: str, base_url: str) -> str:
        """表单 key → 该端点已保存的 key → 生效端点沿用 .env → 占位串。

        按端点查表，切到另一家厂商时即使表单没填 key，也能用之前
        给这家保存的 key 测试/拉模型，而不是误用当前生效端点的 key。
        """
        key = (form_key or "").strip()
        if key:
            return key
        # include_env=True：只写在 .env 的厂商 Key（如小米 MiMo）也能用于拉列表，
        # 不会因为设置页当前生效的是另一家而误用占位串。
        saved = usersettings.key_for_base_url(base_url, include_env=True)
        if saved:
            return saved
        s = get_settings()
        same_endpoint = usersettings.normalize_base_url(
            base_url
        ) == usersettings.normalize_base_url(s.llm_base_url)
        return (s.llm_api_key if same_endpoint else "") or PLACEHOLDER_LLM_KEY

    @app.post("/api/settings/models")
    def api_list_models(payload: ModelListRequest) -> dict:
        """按表单配置调 GET /models，返回该 key 可用的模型 id 列表。

        供前端把「规划/写作模型」变成可下拉选择；拉取失败转 400，
        前端降级为手动输入。列表去重排序后截断到 500 条兜底。
        """
        s = get_settings()
        try:
            endpoint = validate_llm_endpoint((payload.base_url or "").strip() or s.llm_base_url)
        except UsageError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        api_key = _resolve_llm_key(payload.api_key, endpoint.url)

        client = None
        try:
            client = _openai_probe_client(endpoint, api_key, 15.0)
            ids = [str(m.id) for m in client.models.list()]
        except Exception as exc:
            raise HTTPException(
                status_code=400, detail=f"拉取模型列表失败：{str(exc)[:300]}"
            ) from exc
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()
        models = sorted({i for i in ids if i})[:500]
        return {"models": models, "count": len(models)}

    # ------------------------------------------------------------------ 预检

    @app.post("/api/probe")
    def api_probe(payload: ProbeRequest) -> dict:
        """提交前探测时长；超长由前端拦截，异常统一转 400 让前端降级放行。"""
        try:
            return probe.probe_source(payload.url, out_root=out_root)
        except VidereadError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------------------------------------------ 任务

    @app.post("/api/jobs")
    def create_job(payload: JobRequest) -> dict:
        try:
            job = manager.submit(
                url=payload.url,
                mode=payload.mode,
                no_cache=payload.no_cache,
                keep_audio=payload.keep_audio,
                frames=payload.frames,
                retry=payload.retry,
                lang=(payload.lang or "").strip() or None,
                model_write=(payload.model_write or "").strip() or None,
                llm_base_url=(payload.llm_base_url or "").strip() or None,
            )
        except JobBusy as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except VidereadError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"job_id": job.id, "state": job.state}

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict:
        """请求取消任务：在最近的检查点停止，已落盘产物保留（可续跑）。"""
        result = manager.cancel(job_id)
        if result is None:
            raise HTTPException(status_code=404, detail="未找到该任务")
        if result is False:
            raise HTTPException(status_code=409, detail="任务已结束，无需取消")
        return {"job_id": job_id, "cancel_requested": True}

    @app.get("/api/jobs/{job_id}")
    def job_status(job_id: str) -> dict:
        job = manager.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="未找到该任务")
        snap = job.snapshot()
        snap["queue_position"] = manager.queue_position(job_id)
        return snap

    @app.get("/api/jobs/{job_id}/events")
    async def job_events(job_id: str, request: Request, after: int = 0):
        job = manager.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="未找到该任务")
        return StreamingResponse(
            _event_stream(job, request, after),
            media_type="text/event-stream",
            headers=_SSE_HEADERS,
        )

    return app
