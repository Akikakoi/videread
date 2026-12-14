"""全库产物健全性审计（实验 1）：批量校验 runs/ 里所有历史报告。

检查项（全部离线、零成本）：
- meta.json：字段完整、时长 > 0
- transcript.jsonl：id 连续唯一、时间单调不重叠越界、文本非空
- outline.json：节数合理、source_ids 全部存在于转写、标题/意图非空
- sections/：每节片段存在且非空
- report.html：自包含（复用 render.check_self_contained）、
  data-source-units 全部可回指转写、class 全部在模板定义内、
  h2 节数与大纲一致、内嵌截图数与 frames/ 一致
- qa.jsonl：行可解析、引用 id 可回指转写
- run.trace.jsonl：可解析、最近一次运行 8 阶段完整且自包含检查通过

产出：audit_report.md + 控制台摘要；发现问题时退出码 1。

运行：.venv/Scripts/python.exe experiments/sanity/local_audit.py
"""

from __future__ import annotations

import contextlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from videread import render  # noqa: E402
from videread.report.writer import SOURCE_UNITS  # noqa: E402
from videread.transcript import load_units  # noqa: E402

RUNS = ROOT / "runs"
HERE = Path(__file__).resolve().parent
TEMPLATES = {
    "standard": ROOT / "src/videread/templates/report.html",
    "brief": ROOT / "src/videread/templates/brief-report.html",
    "outline": ROOT / "src/videread/templates/outline-report.html",
}
_H2 = re.compile(r"<h2[\s>]")
_IMG64 = "data:image/jpeg;base64,"


def check_transcript(run_dir: Path) -> list[str]:
    issues: list[str] = []
    path = run_dir / "transcript.jsonl"
    if not path.is_file():
        return ["transcript.jsonl 缺失"]
    try:
        units = load_units(path)
    except Exception as exc:  # noqa: BLE001
        return [f"transcript.jsonl 解析失败：{exc}"]
    if not units:
        return ["transcript.jsonl 为空"]
    prev_end = -1.0
    for i, u in enumerate(units, 1):
        if u.id != f"u{i:04d}":
            issues.append(f"转写 id 不连续：第 {i} 行是 {u.id}")
        if u.end < u.start:
            issues.append(f"{u.id} 时间倒挂（{u.start} > {u.end}）")
        if u.start < prev_end - 0.01:
            issues.append(f"{u.id} 起点早于上一单元终点（{u.start} < {prev_end:.2f}）")
        if not u.text.strip():
            issues.append(f"{u.id} 文本为空")
        prev_end = max(prev_end, u.end)
    return issues


def check_outline(run_dir: Path, unit_ids: set[str]) -> list[str]:
    issues: list[str] = []
    path = run_dir / "outline.json"
    if not path.is_file():
        return ["outline.json 缺失"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return [f"outline.json 解析失败：{exc}"]
    sections = data.get("sections") or []
    if not sections:
        return ["outline 无章节"]
    if not (1 <= len(sections) <= 12):
        issues.append(f"节数异常：{len(sections)}")
    for s in sections:
        sid = s.get("id", "?")
        if not str(s.get("heading", "")).strip():
            issues.append(f"{sid} 标题为空")
        if not str(s.get("intent", "")).strip():
            issues.append(f"{sid} intent 为空")
        ids = s.get("source_ids") or []
        if not ids:
            issues.append(f"{sid} source_ids 为空")
        bad = [i for i in ids if i not in unit_ids]
        if bad:
            issues.append(f"{sid} source_ids 越界：{','.join(bad[:5])}")
        if len(ids) > 40:
            issues.append(f"{sid} source_ids 超上限 40（{len(ids)} 个）")
    return issues


def check_sections(run_dir: Path, section_ids: list[str]) -> list[str]:
    issues: list[str] = []
    for sid in section_ids:
        p = run_dir / "sections" / f"{sid}.html"
        if not p.is_file() or p.stat().st_size == 0:
            issues.append(f"sections/{sid}.html 缺失或为空")
    return issues


def check_report(run_dir: Path, unit_ids: set[str], section_ids: list[str],
                 allowed_classes: set[str]) -> list[str]:
    issues: list[str] = []
    path = run_dir / "report.html"
    if not path.is_file() or path.stat().st_size == 0:
        return ["report.html 缺失"]
    html = path.read_text(encoding="utf-8")

    violations = render.check_self_contained(html)
    if violations:
        issues.append("自包含检查未通过：" + "；".join(violations[:3]))

    used_ids = {i.strip() for m in SOURCE_UNITS.finditer(html) for i in m.group(1).split(",") if i.strip()}
    bad = sorted(used_ids - unit_ids)
    if bad:
        issues.append(f"来源绑定越界 id：{','.join(bad[:8])}")
    # 核心判断都应有来源绑定：绑定数过少说明正文游离在转写之外
    if used_ids and len(used_ids) < max(1, len(section_ids) // 2):
        issues.append(f"来源绑定 id 覆盖过少：仅 {len(used_ids)} 个（{len(section_ids)} 节）")

    class_attr = re.compile(r'class\s*=\s*"([^"]*)"')
    used_classes = {c for m in class_attr.finditer(html) for c in m.group(1).split()}
    unknown = sorted(used_classes - allowed_classes)
    if unknown:
        issues.append(f"模板未定义的 class：{','.join(unknown[:8])}")

    h2_count = len(_H2.findall(html))
    if h2_count != len(section_ids):
        issues.append(f"h2 节数 {h2_count} 与大纲 {len(section_ids)} 节不一致")

    n_frames = len(list((run_dir / "frames").glob("*.jpg"))) if (run_dir / "frames").is_dir() else 0
    n_imgs = html.count(_IMG64)
    if n_frames and n_imgs < n_frames:
        issues.append(f"frames/ 有 {n_frames} 张截图但报告只内嵌 {n_imgs} 张")
    if not n_frames and n_imgs:
        issues.append(f"无 frames/ 目录但报告内嵌了 {n_imgs} 张截图")
    return issues


def check_qa(run_dir: Path, unit_ids: set[str]) -> list[str]:
    path = run_dir / "qa.jsonl"
    if not path.is_file():
        return []
    issues: list[str] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            issues.append(f"qa.jsonl 第 {lineno} 行解析失败：{exc}")
            continue
        answer = str(row.get("answer_html") or row.get("answer") or "")
        used_ids = {i.strip() for m in SOURCE_UNITS.finditer(answer) for i in m.group(1).split(",") if i.strip()}
        bad = sorted(used_ids - unit_ids)
        if bad:
            issues.append(f"qa 第 {lineno} 行引用越界 id：{','.join(bad[:5])}")
    return issues


def check_trace(run_dir: Path) -> list[str]:
    path = run_dir / "run.trace.jsonl"
    if not path.is_file():
        return ["run.trace.jsonl 缺失"]
    rows = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    except json.JSONDecodeError as exc:
        return [f"run.trace.jsonl 解析失败：{exc}"]
    ends = [r for r in rows if r.get("event") == "end"]
    stages_last_run = [r["stage"] for r in ends[-8:]]
    if len(ends) < 8 or len(stages_last_run) != 8:
        issues = [f"最近一次运行阶段不完整：仅 {len(stages_last_run)} 个 end"]
    else:
        issues = []
        last_render = next((r for r in reversed(ends) if r.get("stage") == "render"), None)
        if last_render and last_render.get("detail", {}).get("self_contained") is False:
            issues.append("最近一次渲染自包含检查失败")
    return issues


def check_meta(run_dir: Path) -> list[str]:
    path = run_dir / "meta.json"
    if not path.is_file():
        return ["meta.json 缺失"]
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"meta.json 解析失败：{exc}"]
    issues = []
    if not str(meta.get("title", "")).strip():
        issues.append("meta 标题为空")
    if not str(meta.get("url", "")).strip():
        issues.append("meta url 为空")
    if not (0 < float(meta.get("duration", 0)) <= 12 * 3600):
        issues.append(f"meta 时长异常：{meta.get('duration')}")
    return issues


def audit_run(run_dir: Path, allowed_classes: set[str]) -> list[str]:
    issues: list[str] = []
    issues += check_meta(run_dir)
    issues += check_transcript(run_dir)
    unit_ids = {u.id for u in load_units(run_dir / "transcript.jsonl")} if (run_dir / "transcript.jsonl").is_file() else set()
    section_ids = []
    outline_path = run_dir / "outline.json"
    if outline_path.is_file():
        with contextlib.suppress(json.JSONDecodeError):
            outline_data = json.loads(outline_path.read_text(encoding="utf-8"))
            section_ids = [s.get("id", "") for s in outline_data.get("sections", [])]
    issues += check_outline(run_dir, unit_ids)
    issues += check_sections(run_dir, section_ids)
    issues += check_report(run_dir, unit_ids, section_ids, allowed_classes)
    issues += check_qa(run_dir, unit_ids)
    issues += check_trace(run_dir)
    return issues


def main() -> int:
    allowed_classes: set[str] = set()
    for tpl in TEMPLATES.values():
        allowed_classes |= render.template_classes(tpl)

    run_dirs = sorted(d for d in RUNS.iterdir() if d.is_dir())
    report_lines = ["# 全库产物健全性审计\n",
                    f"- 范围：runs/ 全部 {len(run_dirs)} 个 run（离线检查，零成本）",
                    "- 检查：meta / 转写连续性 / 大纲合法性 / 片段完整性 / 报告自包含与来源回指 / 问答引用 / trace 完整性\n"]
    all_issues: dict[str, list[str]] = {}
    for run_dir in run_dirs:
        issues = audit_run(run_dir, allowed_classes)
        all_issues[run_dir.name] = issues
        mark = "OK" if not issues else f"{len(issues)} 项"
        print(f"{run_dir.name}  {mark}", flush=True)
        for issue in issues:
            print(f"    - {issue}", flush=True)

    bad = {k: v for k, v in all_issues.items() if v}
    report_lines.append(f"## 总览：{len(run_dirs)} 个 run，{len(bad)} 个存在问题\n")
    if bad:
        report_lines.append("| run | 问题 |")
        report_lines.append("|---|---|")
        for name, issues in bad.items():
            report_lines.append(f"| `{name}` | {'；'.join(issues[:4])}{'…' if len(issues) > 4 else ''} |")
        report_lines.append("")
        report_lines.append("## 明细\n")
        for name, issues in bad.items():
            report_lines.append(f"### {name}\n")
            for issue in issues:
                report_lines.append(f"- {issue}")
            report_lines.append("")
    else:
        report_lines.append("全部通过。")

    (HERE / "audit_report.md").write_text("\n".join(report_lines) + "\n", encoding="utf-8")
    print(f"\n{len(run_dirs)} 个 run，{len(bad)} 个有问题；报告已写入 audit_report.md", flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
