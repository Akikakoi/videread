"""采样方差实验（实验 4）：同一视频、同一 prompt（baseline 完整规则）独立生成 3 遍，
测 judge 评分与确定性指标的波动幅度，为后续所有质量对比提供噪声参照系。

- 样本：BV1Nrn86JEou（mechanism，7 节）+ BV1PznU6YEZE（procedure，8 节）
- 每节 3 次独立生成 + 独立评分，共 45 次生成 + 45 次评分
- 复用消融实验的 prompt 构造、清洗、指标与 judge（单一事实源）

产出：variance_report.md。运行：
.venv/Scripts/python.exe experiments/sanity/variance.py
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments" / "ablation"))

from run_ablation import (  # noqa: E402
    build_component_list,
    build_variant_system,
    det_metrics,
    judge_section,
)
from videread.config import get_settings  # noqa: E402
from videread.report import prompts  # noqa: E402
from videread.report.llm import LlmClient  # noqa: E402
from videread.report.outline import load as load_outline  # noqa: E402
from videread.report.writer import sanitize_section_html  # noqa: E402
from videread.render import template_classes  # noqa: E402
from videread.transcript import load_units, units_to_markdown  # noqa: E402

RUNS_ROOT = ROOT / "runs"
OUT_ROOT = ROOT / "experiments" / "sanity" / "variance_out"
TEMPLATES = ROOT / "src/videread/templates/report.html"
RUN_IDS = ["BV1Nrn86JEou-dfd6a622", "BV1PznU6YEZE-21ea7f4f"]
REPS = 3
WORKERS = 4
JUDGE_KEYS = ("faithfulness", "grounding", "style")


def run_one(client: LlmClient, model: str, allowed: set[str], run_id: str, rep: int,
            section, unit_map: dict, system: str, comp_list: str) -> dict:
    out_dir = OUT_ROOT / run_id / f"rep{rep}"
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / f"{section.id}.html"
    judge_path = out_dir / f"{section.id}.judge.json"
    sec_units = [unit_map[u] for u in section.source_ids if u in unit_map]
    user = prompts.fill(
        prompts.WRITER_USER,
        heading=section.heading,
        intent=section.intent,
        time_range=section.time_range,
        section_units_md=units_to_markdown(sec_units),
        component_list=comp_list,
    )
    if not (html_path.exists() and html_path.stat().st_size > 0):
        raw = client.complete(system=system, user=user, model=model)
        html, _viol = sanitize_section_html(raw, set(section.source_ids), allowed)
        html_path.write_text(html, encoding="utf-8")
    html = html_path.read_text(encoding="utf-8")
    if not (judge_path.exists() and judge_path.stat().st_size > 0):
        scores = judge_section(client, model, units_to_markdown(sec_units), html)
        judge_path.write_text(json.dumps(scores, ensure_ascii=False), encoding="utf-8")
    scores = json.loads(judge_path.read_text(encoding="utf-8"))
    metrics = det_metrics(html)
    print(f"[{run_id[:8]}/rep{rep}/{section.id}] "
          f"j=({scores['faithfulness']}/{scores['grounding']}/{scores['style']}) "
          f"chars={metrics['chars']} bind={metrics['source_bindings']}", flush=True)
    return {"run": run_id, "rep": rep, "section": section.id,
            "judge": scores, "metrics": metrics}


def main() -> None:
    settings = get_settings()
    model = settings.llm_model_write
    client = LlmClient(settings)
    allowed = template_classes(TEMPLATES)
    system = build_variant_system("baseline")
    comp_list = build_component_list("baseline")
    OUT_ROOT.mkdir(parents=True, exist_ok=True)

    tasks = []
    for run_id in RUN_IDS:
        run_dir = RUNS_ROOT / run_id
        units = load_units(run_dir / "transcript.jsonl")
        unit_map = {u.id: u for u in units}
        outline = load_outline(run_dir / "outline.json")
        for rep in range(1, REPS + 1):
            for section in outline.sections:
                tasks.append((run_id, rep, section, unit_map))

    print(f"采样方差：{len(RUN_IDS)} run × {REPS} 遍 × 各节 = {len(tasks)} 任务，模型 {model}", flush=True)
    results, failures = [], []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {
            pool.submit(run_one, client, model, allowed, rid, rep, sec, um, system, comp_list): (rid, rep, sec.id)
            for rid, rep, sec, um in tasks
        }
        for future in as_completed(futures):
            key = futures[future]
            try:
                results.append(future.result())
            except Exception as exc:  # noqa: BLE001
                failures.append({"key": key, "error": repr(exc)})
                print(f"FAILED {key}: {exc!r}", flush=True)

    # ---- 汇总 ----
    lines = ["# 采样方差实验（同一视频 / 同一 prompt × 3 遍）\n",
             f"- 模型 {model}；与消融实验同一套 judge 与清洗，温度取网关默认",
             f"- 样本：{'、'.join(RUN_IDS)}；成功 {len(results)}，失败 {len(failures)}\n"]

    for run_id in RUN_IDS:
        rows = [r for r in results if r["run"] == run_id]
        if not rows:
            continue
        lines.append(f"## {run_id}\n")
        lines.append("| 维度 | 均值 | 标准差 | 最小 | 最大 | 极差 |")
        lines.append("|---|---|---|---|---|---|")
        for k in JUDGE_KEYS:
            vals = [r["judge"][k] for r in rows]
            lines.append(
                f"| {k} | {statistics.mean(vals):.2f} | {statistics.pstdev(vals):.2f} "
                f"| {min(vals)} | {max(vals)} | {max(vals) - min(vals)} |"
            )
        chars = [r["metrics"]["chars"] for r in rows]
        binds = [r["metrics"]["source_bindings"] for r in rows]
        lines.append(f"| 字数 | {statistics.mean(chars):.0f} | {statistics.pstdev(chars):.0f} "
                     f"| {min(chars)} | {max(chars)} | {max(chars) - min(chars)} |")
        lines.append(f"| 来源绑定数 | {statistics.mean(binds):.1f} | {statistics.pstdev(binds):.1f} "
                     f"| {min(binds)} | {max(binds)} | {max(binds) - min(binds)} |\n")

        # 按节看波动：同一节 3 遍里 judge 任一维度极差 >= 2 的算不稳定
        by_section: dict[str, list[dict]] = {}
        for r in rows:
            by_section.setdefault(r["section"], []).append(r)
        unstable = []
        for sid, rs in by_section.items():
            spread = {k: max(r["judge"][k] for r in rs) - min(r["judge"][k] for r in rs) for k in JUDGE_KEYS}
            if max(spread.values()) >= 2:
                unstable.append((sid, spread, rs))
        lines.append(f"不稳定节（任一维度 3 遍极差 ≥ 2）：{len(unstable)}/{len(by_section)}\n")
        for sid, spread, rs in unstable:
            detail = "，".join(f"{k} 极差 {v}" for k, v in spread.items() if v >= 2)
            issues = [r["judge"].get("issues", "") for r in rs if r["judge"].get("issues")]
            lines.append(f"- `{sid}` {detail}；judge 批注示例：{issues[0] if issues else '（无）'}")
        lines.append("")

    # 与消融实验 baseline 的横向一致性
    abl_path = ROOT / "experiments/ablation/out/results.json"
    if abl_path.is_file():
        abl = json.loads(abl_path.read_text(encoding="utf-8"))["results"]
        lines.append("## 与消融实验 baseline 的横向对照\n")
        lines.append("| run | 维度 | 消融 baseline 均分 | 本次 3 遍均分 |")
        lines.append("|---|---|---|---|")
        for run_id in RUN_IDS:
            abl_rows = [r for r in abl if r["run"] == run_id and r["variant"] == "baseline"]
            var_rows = [r for r in results if r["run"] == run_id]
            for k in JUDGE_KEYS:
                a = statistics.mean([r["judge"][k] for r in abl_rows]) if abl_rows else float("nan")
                v = statistics.mean([r["judge"][k] for r in var_rows]) if var_rows else float("nan")
                lines.append(f"| {run_id[:12]}… | {k} | {a:.2f} | {v:.2f} |")
        lines.append("")

    if failures:
        lines.append("## 失败\n")
        for f in failures:
            lines.append(f"- {f['key']} {f['error']}")

    (HERE := Path(__file__).resolve().parent / "variance_report.md").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )
    (OUT_ROOT / "results.json").write_text(
        json.dumps({"results": results, "failures": failures,
                    "usage": {"prompt": client.usage.prompt_tokens,
                              "completion": client.usage.completion_tokens}},
                   ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    print(f"\n完成：成功 {len(results)}，失败 {len(failures)}，"
          f"tokens {client.usage.prompt_tokens}/{client.usage.completion_tokens}",
          flush=True)


if __name__ == "__main__":
    main()
