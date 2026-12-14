"""缓存失效矩阵实验（实验 2）：对已缓存视频做单因子扰动（OFAT），
逐 case 验证「该失效的失效、不该失效的保留」。

预期矩阵依据 src/videread/pipeline.py 的实际缓存判定逻辑：
- E0 原样重跑        → 8 阶段全缓存/跳过，0 token
- E1 --mode outline  → 大纲缓存（大纲只按语言失效，run.mode 标记清 sections），正文重写、重渲染
- E2 --lang en       → 大纲按语言重出并清 sections/frames，转写缓存不动（哈希一致）
- E3 --frames        → 前置阶段全缓存、逐节片段全缓存，截图按节下载抽帧，渲染因帧数重出
- E4 --force-asr     → 全链重建：音频下载、funasr 重转写、转写重建、大纲重出、正文重写、重渲染

每个 case 把原 run 目录拷贝到独立沙箱（experiments/sanity/matrix_out/<case>/），
真实调用 CLI（.env 生效，ASR 走本地 funasr），跑完解析 run.trace.jsonl 尾部
与产物文件核对期望。产出 cache_matrix_report.md。

运行：.venv/Scripts/python.exe experiments/sanity/cache_matrix.py
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "runs"
HERE = Path(__file__).resolve().parent
MATRIX_OUT = HERE / "matrix_out"
PY = ROOT / ".venv/Scripts/python.exe"

sys.path.insert(0, str(ROOT / "src"))
from videread.transcript import TRANSCRIPT_FORMAT_VERSION  # noqa: E402

RUN_SHORT = "BV1Q9nk6ZEdN-55e9cfea"   # 1m47s，用于 frames / force-asr
RUN_MID = "BV1Ymei61EvP-86c3101c"     # 5m09s，用于 mode / lang

STAGES = ["download", "audio", "asr", "transcript", "outline", "frames", "sections", "render"]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def file_state(path: Path) -> str:
    """文件状态（存在性 + 内容哈希）：重跑允许清掉遗留产物，但不应改写仍存在的文件。"""
    return "missing" if not path.is_file() else sha256(path)


def run_cli(case_dir: Path, run_name: str, extra_args: list[str]) -> tuple[float, str]:
    url = json.loads((RUNS / run_name / "meta.json").read_text(encoding="utf-8"))["url"]
    cmd = [str(PY), "-m", "videread.cli", url, "--out", str(case_dir), *extra_args]
    t0 = time.time()
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1800)
    return time.time() - t0, (proc.stdout or "") + (proc.stderr or "")


def last_run_trace(run_dir: Path) -> dict[str, dict]:
    """取 trace 里最后一次运行的各阶段 end-detail。"""
    rows = []
    for line in (run_dir / "run.trace.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    start = max(i for i, r in enumerate(rows) if r.get("stage") == "download" and r.get("event") == "start")
    tail = [r for r in rows[start:] if r.get("event") == "end"]
    return {r["stage"]: (r.get("detail") or {}) for r in tail}


def copy_run(case_name: str, run_name: str, *, with_mode_marker: bool = False) -> Path:
    # 每次用带随机后缀的新目录，避免清理旧目录（批量删除会触发沙箱保护）
    case_dir = MATRIX_OUT / f"{case_name}-{uuid4().hex[:6]}"
    case_dir.mkdir(parents=True)
    shutil.copytree(RUNS / run_name, case_dir / run_name)
    # 源 run 是历史产物，可能没有当前派生规则版本；矩阵只验证缓存逻辑，
    # 预写当前版本避免首跑一次免费的 transcript 重建干扰阶段断言
    (case_dir / run_name / "transcript.version").write_text(
        f"{TRANSCRIPT_FORMAT_VERSION}\n", encoding="utf-8", newline="\n"
    )
    if with_mode_marker:
        # 历史库里的 run 没有 run.mode 标记（标记功能后于这些 run 上线）。
        # pipeline._sync_mode 现已从报告的来源区块反推旧模式并补写标记；
        # 这里预写标记仍保留，用于让矩阵只看「标记已存在」的稳定路径。
        (case_dir / run_name / "run.mode").write_text("standard\n", encoding="utf-8", newline="\n")
    return case_dir


def tokens_of(trace: dict[str, dict]) -> int:
    return sum(int(d.get("tokens", 0) or 0) for d in trace.values())


# ---- 每个 case：期望谓词（stage -> detail 上的判定），None = 不检查 ----
# 前置条件差异（都来自拷贝时的真实状态，不是缺陷）：
# - BV1Ymei61EvP 带遗留 frames.jsonl → E0 关截图重放会清帧并强制重渲染一次（既定清理）
# - BV1Q9nk6ZEdN 无 run.mode 标记的历史 run → E1 预写 standard 标记再切模式

def expect_cached(d: dict) -> bool:
    return d.get("cached") is True


def expect_skipped(d: dict) -> bool:
    return "skipped" in d


def expect_executed(d: dict) -> bool:
    return d.get("cached") is None and "skipped" not in d


CASES: list[dict] = [
    {
        "name": "E0_原样重跑",
        "run": RUN_MID,
        "args": [],
        "expect": {
            "download": expect_cached,
            "audio": expect_skipped,
            "asr": expect_cached,
            "transcript": expect_cached,
            "outline": expect_cached,
            "frames": expect_skipped,
            "sections": expect_cached,
            "render": expect_executed,  # 遗留 frames.jsonl 被清理 → force_render 重渲染一次
        },
        "zero_tokens": True,
    },
    {
        "name": "E1_模式切换_outline",
        "run": RUN_MID,
        "args": ["--mode", "outline"],
        "with_mode_marker": True,
        "expect": {
            "download": expect_cached,
            "audio": expect_skipped,
            "asr": expect_cached,
            "transcript": expect_cached,
            "outline": expect_cached,  # 大纲只按语言失效；模式切换经 run.mode 标记清 sections
            "frames": expect_skipped,
            "sections": expect_executed,
            "render": expect_executed,
        },
    },
    {
        "name": "E2_语言切换_en",
        "run": RUN_MID,
        "args": ["--lang", "en"],
        "expect": {
            "download": expect_cached,
            "audio": expect_skipped,
            "asr": expect_cached,
            "transcript": expect_cached,
            "outline": expect_executed,
            "frames": expect_skipped,
            "sections": expect_executed,
            "render": expect_executed,
        },
        "post": "lang_en",
    },
    {
        "name": "E3_开启截图",
        "run": RUN_SHORT,
        "args": ["--frames"],
        "expect": {
            "download": expect_cached,
            "audio": expect_skipped,
            "asr": expect_cached,
            "transcript": expect_cached,
            "outline": expect_cached,
            "frames": lambda d: ("frames" in d and d["frames"] > 0) or "degraded" in d,
            "sections": expect_cached,
            # 有帧注入 → 因帧数重渲染；截图降级为 0 帧 → 允许直接吃渲染缓存
            "render": lambda d: d.get("rerender_for_frames") is True or d.get("cached") is True,
        },
        "post": "frames",
    },
    {
        "name": "E4_强制重转写",
        "run": RUN_SHORT,
        "args": ["--force-asr"],
        "expect": {
            "download": expect_cached,
            "audio": expect_executed,
            "asr": expect_executed,
            "transcript": expect_executed,
            "outline": expect_executed,
            "frames": expect_skipped,
            "sections": expect_executed,
            "render": expect_executed,
        },
        "post": "force_asr",
    },
]


def post_checks(case: dict, case_dir: Path, run_name: str, trace: dict[str, dict]) -> list[str]:
    notes: list[str] = []
    post = case.get("post")
    if not post:
        return notes
    run_dir = case_dir / run_name
    if post == "lang_en":
        outline = json.loads((run_dir / "outline.json").read_text(encoding="utf-8"))
        notes.append(f"outline.lang = {outline.get('lang')}")
        first_sec = sorted((run_dir / "sections").glob("s1.html"))[0]
        head = first_sec.read_text(encoding="utf-8").splitlines()[0]
        notes.append(f"片段语言标记 = {head.strip()}")
        same = sha256(run_dir / "transcript.jsonl") == sha256(RUNS / run_name / "transcript.jsonl")
        notes.append(f"转写哈希与原库{'一致（未被语言切换波及）' if same else '不一致（异常：语言切换不应重写转写）'}")
    elif post == "frames":
        n_frames = len(list((run_dir / "frames").glob("*.jpg")))
        n_imgs = (run_dir / "report.html").read_text(encoding="utf-8").count("data:image/jpeg;base64,")
        notes.append(f"截图 {n_frames} 张，报告内嵌 {n_imgs} 张")
        if n_frames and n_imgs < n_frames:
            notes.append("异常：内嵌图少于截图数")
    elif post == "force_asr":
        same = sha256(run_dir / "transcript.jsonl") == sha256(RUNS / run_name / "transcript.jsonl")
        notes.append(f"重转写后转写哈希与原库{'一致（ASR 可复现）' if same else '不一致（重转写结果有差异）'}")
        raw_orig = RUNS / run_name / "asr.raw.jsonl"
        raw_now = run_dir / "asr.raw.jsonl"
        notes.append(f"asr.raw.jsonl {raw_now.stat().st_size if raw_now.is_file() else 0} bytes"
                     f"（原 {raw_orig.stat().st_size if raw_orig.is_file() else 0} bytes）")
    return notes


def main() -> int:
    MATRIX_OUT.mkdir(parents=True, exist_ok=True)
    lines = ["# 缓存失效矩阵实验\n",
             "- 方法：单因子扰动（OFAT），每个 case 从原库拷贝独立沙箱后真实调用 CLI",
             "- ASR 后端：.env 配置（本地 funasr，零现金成本）；LLM：mimo-v2.6-flash\n"]
    total_fail = 0

    for case in CASES:
        name = case["name"]
        run_name = case["run"]
        print(f"=== {name}（{run_name}）===", flush=True)
        case_dir = copy_run(name, run_name,
                            with_mode_marker=case.get("with_mode_marker", False))
        pre_hashes = {
            p.name: file_state(p)
            for p in (case_dir / run_name).glob("*")
            if p.is_file() and p.suffix in {".json", ".jsonl", ".html"}
        }
        elapsed = output = None
        for attempt in range(2):  # 瞬时故障（LLM 网关抖动 / B 站风控）重试一次
            try:
                elapsed, output = run_cli(case_dir, run_name, case["args"])
            except subprocess.TimeoutExpired:
                lines.append(f"## {name}\n\n- **超时（1800s）**\n")
                total_fail += 1
                continue
            if "[错误]" not in output:
                break
            print(f"    第 {attempt + 1} 次尝试失败，{'重试' if attempt == 0 else '放弃'}", flush=True)
            if attempt == 0:
                time.sleep(20)
        if output is None or "[错误]" in output:
            tail = [line for line in (output or "").splitlines() if line.strip()][-3:]
            lines.append(f"## {name}\n\n- **CLI 失败（含 1 次重试）**：{'；'.join(tail)}\n")
            total_fail += 1
            continue
        time.sleep(5)  # case 间隔：降低连续 yt-dlp 调用触发风控的概率

        trace = last_run_trace(case_dir / run_name)
        rows = ["| 阶段 | 期望 | 实际 | 判定 |", "|---|---|---|---|"]
        case_fail = 0
        for stage in STAGES:
            expect_fn = case["expect"].get(stage)
            detail = trace.get(stage)
            if detail is None:
                actual, ok = "（缺失）", False
            else:
                actual = json.dumps(detail, ensure_ascii=False) if detail else "{}"
                ok = expect_fn(detail)
            if not ok:
                case_fail += 1
            exp_label = {"expect_cached": "缓存命中", "expect_skipped": "跳过", "expect_executed": "真实执行"}.get(
                expect_fn.__name__ if expect_fn else "", "—"
            )
            rows.append(f"| {stage} | {exp_label} | {actual[:80]} | {'PASS' if ok else 'FAIL'} |")
        if case.get("zero_tokens") and tokens_of(trace) != 0:
            case_fail += 1
            rows.append(f"| tokens | 0 | {tokens_of(trace)} | FAIL |")
        notes = post_checks(case, case_dir, run_name, trace)
        if case.get("zero_tokens"):
            # report.html（重渲染）与 run.trace.jsonl（追加日志）允许变化
            vanished = [nm for nm, h in pre_hashes.items()
                        if h != "missing" and not (case_dir / run_name / nm).is_file()]
            modified = [nm for nm, h in pre_hashes.items()
                        if h != "missing" and nm not in {"report.html", "run.trace.jsonl"}
                        and (case_dir / run_name / nm).is_file()
                        and sha256(case_dir / run_name / nm) != h]
            if vanished:
                notes.append(f"清掉的遗留产物：{','.join(vanished[:5])}（关截图状态下的既定清理）")
            if modified:
                notes.append(f"异常：重跑改写了仍存在的产物 {','.join(modified[:5])}")
                case_fail += 1
            if not vanished and not modified:
                notes.append("其余产物状态全部未变（纯缓存重放）")

        lines.append(f"## {name}\n")
        lines.append(f"- 耗时 {elapsed:.0f}s，LLM tokens {tokens_of(trace)}")
        lines += rows
        if notes:
            lines.append("- 附加核对：" + "；".join(notes))
        lines.append(f"- **结果：{'全部符合预期' if case_fail == 0 else f'{case_fail} 项不符合预期'}**\n")
        total_fail += case_fail
        print(f"    耗时 {elapsed:.0f}s，tokens {tokens_of(trace)}，{case_fail} 项不符", flush=True)

    lines.append("---")
    lines.append("## 实验中确认的发现（非缓存逻辑缺陷）\n")
    lines.append("- **F1 迁移缺口（已修复）**：早期 run 没有 run.mode 标记，切换模式曾不会清 sections/"
                "——实测 outline 模板会包着 standard 正文渲染（E1 首轮运行实证，正文 5 节原样复用）。"
                "现行 `pipeline._sync_mode` 在标记缺失时从报告的来源区块反推旧模式：模式不同即清 "
                "sections/ 并强制重写；同模式重跑只补标记，不重复付费")
    lines.append("- **F2 瞬时故障真实存在**：首轮 E2 曾在结构规划阶段死于 LLM 网关瞬时错误"
                "（手动复跑即成功，24.4k tokens 正常产出）；本轮脚本已内置 1 次重试")
    lines.append("- **F3 B 站风控间歇触发**：首轮 E3 截图片段下载与 E4 音频下载都被「Unable to download "
                "webpage」拦下，稍后手动重试即成功；高频连续解析需注意间隔")
    lines.append(f"\n---\n总结：{'全部 case 符合预期，缓存判定逻辑健全' if total_fail == 0 else f'共 {total_fail} 项不符合预期，见上文明细'}")
    (HERE / "cache_matrix_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n完成，{total_fail} 项不符预期；报告已写入 cache_matrix_report.md", flush=True)
    return 1 if total_fail else 0


if __name__ == "__main__":
    sys.exit(main())
