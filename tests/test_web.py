"""Web 控制台用例（全部离线）：报告库扫描、路由校验、任务流转与 SSE。

`pipeline.run` 一律 monkeypatch 掉，不联网、不调 ffmpeg / LLM。
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import MINIMAL_JPEG
from videread import download, failures, transcript
from videread.errors import DownloadError, UsageError
from videread.report import qa
from videread.transcript import TranscriptUnit
from videread.web import jobs, library, probe
from videread.web.app import create_app


@pytest.fixture(autouse=True)
def _no_paywall_network(monkeypatch: pytest.MonkeyPatch):
    """probe 的付费快照会请求 B 站接口，离线用例统一替换为「非付费」。"""
    monkeypatch.setattr(probe.download, "paywall_snapshot", lambda *_a, **_k: None)

URL = "https://www.bilibili.com/video/BV1xx411c7mD"
RUN_ID = "BV1xx411c7mD-aaaaaaaa"
OTHER_RUN_ID = "BV1xx411c7mD-cccccccc"
BAD_RUN_ID = "BV1xx411c7mD-bbbbbbbb"
REPORT_HTML = "<!DOCTYPE html><html><body><p>report</p></body></html>"


# --------------------------------------------------------------------- 工具


def make_run(root: Path, run_id: str, *, title: str = "示例视频", report: bool = True) -> Path:
    """构造一份最小可识别的 run 目录。"""
    run_dir = root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "meta.json").write_text(
        json.dumps(
            {
                "bvid": run_id.split("-")[0],
                "title": title,
                "uploader": "某UP主",
                "duration": 2137.0,
                "url": URL,
                "cover": "",
                "description": "",
                "subtitles": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (run_dir / "outline.json").write_text(
        json.dumps(
            {
                "title": title,
                "subtitle": "",
                "lead": "导语一段",
                "profile": "mechanism",
                "sections": [
                    {
                        "id": "s1",
                        "heading": "第一章",
                        "time_range": "00:00-01:00",
                        "intent": "讲清机制",
                        "source_ids": ["u0001", "u0002"],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    if report:
        (run_dir / "report.html").write_text(REPORT_HTML, encoding="utf-8")
    (run_dir / "run.trace.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"ts": "t", "stage": "download", "event": "start"}),
                json.dumps(
                    {
                        "ts": "t",
                        "stage": "download",
                        "event": "end",
                        "dur_ms": 4768,
                        "detail": {"cached": True},
                    }
                ),
                json.dumps(
                    {
                        "ts": "t",
                        "stage": "outline",
                        "event": "end",
                        "dur_ms": 1000,
                        "detail": {"tokens": 1234},
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return run_dir


def wait_terminal(job: jobs.Job, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if job.terminal:
            return
        time.sleep(0.01)
    raise AssertionError(f"任务未在 {timeout}s 内结束：state={job.state}")


def fake_pipeline(report_body: str = REPORT_HTML, run_id: str = RUN_ID):
    """替代 pipeline.run：走一遍 progress 回调并落一份 report.html。"""

    def _run(
        url: str,
        *,
        mode: str = "standard",
        out_root: Path,
        use_cache: bool = True,
        keep_audio: bool = False,
        asr_backend: str | None = None,
        open_report: bool = False,
        frames: bool | None = None,
        fresh_dir: bool = False,
        report_lang: str | None = None,
        llm_model_write: str | None = None,
        llm_base_url: str | None = None,
        cancel_check=None,
        progress=print,
    ) -> Path:
        progress("[1/8] 下载 ✓ meta.json  BV1xx411c7mD  时长 35:37")
        progress("[3/8] 转写 ✓ 412 段")
        run_dir = Path(out_root) / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        report = run_dir / "report.html"
        report.write_text(report_body, encoding="utf-8")
        progress("[8/8] 渲染 ✓ report.html  自包含检查通过")
        return report

    return _run


def test_config_reports_effective_asr_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """实时后端未显式配置 realtime 模型时，页脚要展示实际生效的默认模型。"""
    monkeypatch.setenv("ASR_BACKEND", "dashscope-realtime")
    monkeypatch.setenv("DASHSCOPE_MODEL", "paraformer-v2")
    app = create_app(tmp_path)
    with TestClient(app) as client:
        body = client.get("/api/config").json()
    assert body["asr_model"] == "paraformer-realtime-v2"
    assert body["frames"] is False


def test_settings_exposes_env_keyed_endpoint_without_leaking_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """写作模型菜单按端点过滤：.env 配好的小米端点可见，但 Key 不回传。"""
    from videread import usersettings

    monkeypatch.setattr(usersettings, "SETTINGS_FILE", tmp_path / ".llm-settings.json")
    base = "https://api.xiaomimimo.com/v1"
    monkeypatch.setenv("LLM_BASE_URL", base)
    monkeypatch.setenv("LLM_API_KEY", "sk-mimo-env-0000")

    with TestClient(create_app(tmp_path)) as client:
        body = client.get("/api/settings").json()

    assert base in body["available_endpoints"]
    assert "sk-mimo-env-0000" not in json.dumps(body, ensure_ascii=False)


# ----------------------------------------------------------------- 报告库


def test_list_runs_skips_malformed_meta(tmp_path: Path):
    make_run(tmp_path, RUN_ID)
    broken = tmp_path / BAD_RUN_ID
    broken.mkdir()
    (broken / "meta.json").write_text("{ not json", encoding="utf-8")

    runs = library.list_runs(tmp_path)

    assert [item["run_id"] for item in runs] == [RUN_ID]
    assert runs[0]["title"] == "示例视频"
    assert runs[0]["sections"] == 1
    assert runs[0]["profile"] == "mechanism"
    assert runs[0]["report_url"] == f"/report/{RUN_ID}"


def test_list_runs_skips_structurally_broken_meta_and_outline(tmp_path: Path):
    """JSON 合法但结构损坏的 meta / outline 不应让整份报告库列表 500。"""
    make_run(tmp_path, RUN_ID)

    broken_meta = tmp_path / BAD_RUN_ID
    broken_meta.mkdir()
    (broken_meta / "meta.json").write_text("[]", encoding="utf-8")

    broken_outline = tmp_path / OTHER_RUN_ID
    make_run(tmp_path, OTHER_RUN_ID)
    (broken_outline / "outline.json").write_text(
        json.dumps({"title": "t", "sections": ["坏条目"]}), encoding="utf-8"
    )

    runs = library.list_runs(tmp_path)
    by_id = {item["run_id"]: item for item in runs}

    assert BAD_RUN_ID not in by_id
    assert by_id[RUN_ID]["sections"] == 1
    # outline 损坏只让该条目的章节信息降级，不影响它和其它报告出现在列表里
    assert by_id[OTHER_RUN_ID]["sections"] == 0
    assert by_id[OTHER_RUN_ID]["profile"] == ""
    detail = library.run_detail(tmp_path, OTHER_RUN_ID)
    assert detail is not None
    assert detail["sections_detail"] == []


def test_list_runs_missing_root_returns_empty(tmp_path: Path):
    assert library.list_runs(tmp_path / "nope") == []


def test_list_runs_carries_outline_lang(tmp_path: Path):
    """列表带出 outline.json 的语言：非中文供前端标徽标，历史产物缺 lang 视为 zh。"""
    make_run(tmp_path, RUN_ID)
    outline_path = tmp_path / RUN_ID / "outline.json"
    data = json.loads(outline_path.read_text(encoding="utf-8"))
    data["lang"] = "en"
    outline_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    runs = library.list_runs(tmp_path)
    assert runs[0]["lang"] == "en"

    # make_run 写出的 outline 缺 lang 字段，按中文处理（Outline.from_dict 的默认值）
    make_run(tmp_path, OTHER_RUN_ID)
    runs = library.list_runs(tmp_path)
    langs = {item["run_id"]: item["lang"] for item in runs}
    assert langs[RUN_ID] == "en"
    assert langs[OTHER_RUN_ID] == "zh"


def test_list_runs_cache_invalidates_on_new_report(tmp_path: Path):
    """条目缓存按产物 mtime 失效：补生成 report 后列表要立即反映新状态。"""
    make_run(tmp_path, RUN_ID, report=False)
    runs = library.list_runs(tmp_path)
    assert runs[0]["has_report"] is False

    (tmp_path / RUN_ID / "report.html").write_text(REPORT_HTML, encoding="utf-8")
    runs = library.list_runs(tmp_path)
    assert runs[0]["has_report"] is True
    assert runs[0]["report_url"] == f"/report/{RUN_ID}"


def test_trace_summary_orders_stages_and_totals(tmp_path: Path):
    make_run(tmp_path, RUN_ID)

    summary = library.trace_summary(tmp_path / RUN_ID / "run.trace.jsonl")

    assert [stage["name"] for stage in summary["stages"]] == ["download", "outline"]
    assert summary["stages"][0]["cached"] is True
    assert summary["total_ms"] == 5768
    assert summary["tokens"] == 1234


def test_run_detail_includes_sections_and_files(tmp_path: Path):
    make_run(tmp_path, RUN_ID)

    detail = library.run_detail(tmp_path, RUN_ID)

    assert detail is not None
    assert detail["sections_detail"][0]["heading"] == "第一章"
    assert detail["sections_detail"][0]["units"] == 2
    assert detail["lead"] == "导语一段"


def test_run_detail_exposes_run_mode_for_resume(tmp_path: Path):
    """未完成的一期靠 run.mode 让前端把「继续解析」切回原阅读模式。"""
    run_dir = make_run(tmp_path, RUN_ID)
    (run_dir / "run.mode").write_text("brief\n", encoding="utf-8")

    detail = library.run_detail(tmp_path, RUN_ID)

    assert detail is not None
    assert detail["mode"] == "brief"


# ------------------------------------------------------------- 路径穿越防护


@pytest.mark.parametrize(
    "run_id",
    ["", ".", "..", "../etc", "a/b", "a\\b", "..\\..\\windows", "/abs", "sneaky/../.."],
)
def test_safe_run_dir_rejects_traversal(tmp_path: Path, run_id: str):
    assert library.safe_run_dir(tmp_path, run_id) is None


def test_safe_run_dir_accepts_direct_child(tmp_path: Path):
    make_run(tmp_path, RUN_ID)
    assert library.safe_run_dir(tmp_path, RUN_ID) == (tmp_path / RUN_ID).resolve()


# ------------------------------------------------------------------- 路由


def test_index_redirects_to_editorial(tmp_path: Path):
    """P4 退役：根路径 302 到 /editorial，编辑风主页正常渲染。"""
    with TestClient(create_app(tmp_path)) as client:
        index = client.get("/", follow_redirects=False)
        editorial = client.get("/editorial")

    assert index.status_code == 302
    assert index.headers["location"] == "/editorial"
    assert editorial.status_code == 200
    assert "VIDEREAD" in editorial.text


def test_host_guard_blocks_dns_rebinding(tmp_path: Path):
    """无鉴权的本机服务只接受白名单 Host，阻断 DNS rebinding 调用接口。"""
    app = create_app(tmp_path, allowed_hosts={"127.0.0.1", "localhost", "::1"})

    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/runs").status_code == 200
    with TestClient(app, base_url="http://[::1]") as client:
        assert client.get("/api/runs").status_code == 200
    with TestClient(app, base_url="http://evil.example") as client:
        assert client.get("/api/runs").status_code == 400


def test_api_runs_lists_existing_runs(tmp_path: Path):
    make_run(tmp_path, RUN_ID)
    with TestClient(create_app(tmp_path)) as client:
        response = client.get("/api/runs")

    assert response.status_code == 200
    body = response.json()
    assert body["out_root"] == str(tmp_path)
    assert [item["run_id"] for item in body["runs"]] == [RUN_ID]
    # 控制台「查看原视频」依赖列表里带出原视频链接
    assert body["runs"][0]["url"] == URL


def test_api_runs_paginates(tmp_path: Path):
    for index in range(12):
        make_run(tmp_path, f"BV1xx411c7mD-{index:08d}")

    with TestClient(create_app(tmp_path)) as client:
        first = client.get("/api/runs?page=1&page_size=10").json()
        second = client.get("/api/runs?page=2&page_size=10").json()

    assert first["total"] == 12
    assert first["pages"] == 2
    assert first["page"] == 1
    assert len(first["runs"]) == 10
    assert second["page"] == 2
    assert len(second["runs"]) == 2
    # 两页合起来不重不漏
    ids = {item["run_id"] for item in first["runs"]} | {item["run_id"] for item in second["runs"]}
    assert len(ids) == 12


def test_api_runs_pagination_stable_when_mtime_tied(tmp_path: Path):
    """mtime 并列时顺序由 run_id 兜底：翻页不重不漏，重复请求结果一致。"""
    stamp = 1_700_000_000
    for index in range(12):
        run_dir = make_run(tmp_path, f"BV1xx411c7mD-{index:08d}")
        for name in ("report.html", "meta.json", "outline.json"):
            os.utime(run_dir / name, (stamp, stamp))

    with TestClient(create_app(tmp_path)) as client:
        pages = [
            client.get("/api/runs", params={"page": page, "page_size": 5}).json()
            for page in (1, 2, 3)
        ]
        again = client.get("/api/runs", params={"page": 2, "page_size": 5}).json()

    seen = [item["run_id"] for page in pages for item in page["runs"]]
    assert len(seen) == len(set(seen)) == 12  # 三页合起来不重不漏
    assert [item["run_id"] for item in again["runs"]] == [
        item["run_id"] for item in pages[1]["runs"]
    ]  # 重复请求顺序稳定


def test_api_runs_favorites_pagination_stable_when_favorited_together(tmp_path: Path):
    """同一秒收藏多条：收藏视图翻页顺序稳定（favorited_at 并列按 run_id 兜底）。"""
    ids = [f"BV1xx411c7mD-{index:08d}" for index in range(11)]
    for run_id in ids:
        make_run(tmp_path, run_id)
    same_second = "2026-10-15 12:00:00"
    (tmp_path / library.FAVORITES_FILE).write_text(
        json.dumps({run_id: same_second for run_id in ids}, ensure_ascii=False),
        encoding="utf-8",
    )

    with TestClient(create_app(tmp_path)) as client:
        pages = [
            client.get(
                "/api/runs", params={"fav": 1, "page": page, "page_size": 5}
            ).json()
            for page in (1, 2, 3)
        ]
    seen = [item["run_id"] for page in pages for item in page["runs"]]
    assert len(seen) == len(set(seen)) == 11  # 三页合起来不重不漏


def test_api_runs_clamps_page_and_falls_back_page_size(tmp_path: Path):
    make_run(tmp_path, RUN_ID)
    with TestClient(create_app(tmp_path)) as client:
        body = client.get("/api/runs?page=99&page_size=7").json()

    # 页码越界夹到最后一页，非法每页条数回落到默认值
    assert body["page"] == 1
    assert body["pages"] == 1
    assert body["page_size"] == library.DEFAULT_PAGE_SIZE
    assert [item["run_id"] for item in body["runs"]] == [RUN_ID]


def test_api_runs_accepts_five_per_page(tmp_path: Path):
    for index in range(7):
        make_run(tmp_path, f"BV1xx411c7mD-{index:08d}")

    with TestClient(create_app(tmp_path)) as client:
        body = client.get("/api/runs?page_size=5").json()

    assert body["page_size"] == 5
    assert body["pages"] == 2
    assert len(body["runs"]) == 5


def test_api_runs_filters_by_keyword(tmp_path: Path):
    make_run(tmp_path, RUN_ID, title="量子力学导论")
    make_run(tmp_path, "BV1xx411c7mD-cccccccc", title="线性代数复习")

    with TestClient(create_app(tmp_path)) as client:
        hit = client.get("/api/runs?q=量子").json()
        miss = client.get("/api/runs?q=不存在的关键词").json()

    assert hit["total"] == 1
    assert hit["runs"][0]["title"] == "量子力学导论"
    assert miss["total"] == 0
    assert miss["runs"] == []


def test_api_favorite_toggle_marks_run(tmp_path: Path):
    make_run(tmp_path, RUN_ID)
    with TestClient(create_app(tmp_path)) as client:
        before = client.get("/api/runs").json()["runs"][0]["favorite"]
        added = client.post(f"/api/runs/{RUN_ID}/favorite").json()
        marked = client.get("/api/runs").json()["runs"][0]
        removed = client.delete(f"/api/runs/{RUN_ID}/favorite").json()
        after = client.get("/api/runs").json()["runs"][0]["favorite"]

    assert before is False
    assert added["favorite"] is True
    assert marked["favorite"] is True
    assert removed["favorite"] is False
    assert after is False


def test_api_runs_favorites_only_orders_by_favorite_time(tmp_path: Path):
    make_run(tmp_path, RUN_ID, title="先收藏")
    make_run(tmp_path, "BV1xx411c7mD-cccccccc", title="后收藏")
    # 直接写收藏表：秒级时间戳在同一次测试里区分不开，这里给两个确定的时间
    (tmp_path / library.FAVORITES_FILE).write_text(
        json.dumps(
            {RUN_ID: "2026-10-01 09:00:00", "BV1xx411c7mD-cccccccc": "2026-10-02 09:00:00"},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with TestClient(create_app(tmp_path)) as client:
        body = client.get("/api/runs?fav=1").json()
        all_runs = client.get("/api/runs").json()

    assert body["total"] == 2
    # 只看收藏时按收藏先后排列，而非生成时间倒序
    assert [item["title"] for item in body["runs"]] == ["先收藏", "后收藏"]
    # 未收藏的记录在普通列表里仍带 favorite=False
    assert all_runs["total"] == 2
    assert all(item["favorite"] is True for item in all_runs["runs"])


def test_favorite_dropped_when_run_deleted(tmp_path: Path):
    make_run(tmp_path, RUN_ID)
    with TestClient(create_app(tmp_path)) as client:
        client.post(f"/api/runs/{RUN_ID}/favorite")
        client.delete(f"/api/runs/{RUN_ID}")
        empty = client.get("/api/runs?fav=1").json()
        missing = client.post("/api/runs/BVnope-00000000/favorite")

    assert empty["total"] == 0
    assert library.load_favorites(tmp_path) == {}
    assert missing.status_code == 404


# ------------------------------------------------------------- 标题改名


def test_rename_title_updates_list_detail_and_search(tmp_path: Path):
    """改名后列表 / 详情 / 检索三处同源生效，原标题保留在 title_original。"""
    make_run(tmp_path, RUN_ID, title="原标题")
    with TestClient(create_app(tmp_path)) as client:
        renamed = client.post(
            f"/api/runs/{RUN_ID}/title", json={"title": "  我自己的总结标题  "}
        ).json()
        listed = client.get("/api/runs").json()["runs"][0]
        detail = client.get(f"/api/runs/{RUN_ID}").json()
        found = client.get("/api/runs?q=总结标题").json()

    assert renamed == {
        "run_id": RUN_ID,
        "title": "我自己的总结标题",
        "title_original": "原标题",
        "custom": True,
    }
    assert listed["title"] == "我自己的总结标题"
    assert listed["title_original"] == "原标题"
    assert detail["title"] == "我自己的总结标题"
    # 关键词检索按新标题命中（检索范围取自同一份列表数据）
    assert found["total"] == 1
    # meta.json 原样保留：改名只动展示层
    assert json.loads((tmp_path / RUN_ID / "meta.json").read_text(encoding="utf-8"))["title"] == "原标题"


def test_rename_blank_title_restores_original(tmp_path: Path):
    """空白标题 = 恢复原标题：覆盖条目被摘掉而不是存空串。"""
    make_run(tmp_path, RUN_ID, title="原标题")
    with TestClient(create_app(tmp_path)) as client:
        client.post(f"/api/runs/{RUN_ID}/title", json={"title": "改名了"})
        restored = client.post(f"/api/runs/{RUN_ID}/title", json={"title": "   "}).json()
        listed = client.get("/api/runs").json()["runs"][0]

    assert restored["title"] == "原标题"
    assert restored["custom"] is False
    assert listed["title"] == "原标题"
    assert "title_original" not in listed  # 未改名条目不带冗余字段
    assert library.load_titles(tmp_path) == {}


def test_rename_persists_across_reload(tmp_path: Path):
    """覆盖表落盘：重开一个 app 实例（模拟重启服务）后标题仍是改名后的。"""
    make_run(tmp_path, RUN_ID, title="原标题")
    with TestClient(create_app(tmp_path)) as client:
        client.post(f"/api/runs/{RUN_ID}/title", json={"title": "重启后仍在"})
    with TestClient(create_app(tmp_path)) as client:
        assert client.get("/api/runs").json()["runs"][0]["title"] == "重启后仍在"


def test_rename_rejects_overlong_title(tmp_path: Path):
    make_run(tmp_path, RUN_ID)
    with TestClient(create_app(tmp_path)) as client:
        long_title = "长" * (library.TITLE_MAX_CHARS + 1)
        response = client.post(f"/api/runs/{RUN_ID}/title", json={"title": long_title})
        ok = client.post(
            f"/api/runs/{RUN_ID}/title", json={"title": "长" * library.TITLE_MAX_CHARS}
        )

    assert response.status_code == 400
    assert "200" in response.json()["detail"]
    assert ok.status_code == 200


def test_rename_404s_unknown_run(tmp_path: Path):
    with TestClient(create_app(tmp_path)) as client:
        assert client.post("/api/runs/BV1xx411c7mD-ffffffff/title", json={"title": "x"}).status_code == 404


def test_rename_survives_traversal_attempt(tmp_path: Path):
    (tmp_path / ".titles.json").write_text("{}", encoding="utf-8")
    with TestClient(create_app(tmp_path)) as client:
        response = client.post("/api/runs/..%2f..%2fsecret/title", json={"title": "x"})

    assert response.status_code == 404


def test_title_dropped_when_run_deleted(tmp_path: Path):
    """删除记录连改名记录一起清：重新生成同名 run 不继承旧名字。"""
    make_run(tmp_path, RUN_ID, title="原标题")
    with TestClient(create_app(tmp_path)) as client:
        client.post(f"/api/runs/{RUN_ID}/title", json={"title": "改名了"})
        client.delete(f"/api/runs/{RUN_ID}")

    assert library.load_titles(tmp_path) == {}


def test_load_titles_ignores_corrupt_file(tmp_path: Path):
    make_run(tmp_path, RUN_ID, title="原标题")
    (tmp_path / library.TITLES_FILE).write_text("{ 损坏的 JSON", encoding="utf-8")

    with TestClient(create_app(tmp_path)) as client:
        runs = client.get("/api/runs").json()["runs"]

    assert library.load_titles(tmp_path) == {}
    assert runs[0]["title"] == "原标题"


def test_rename_updates_export_filename(tmp_path: Path):
    """导出文件名跟随展示标题：改名后导出的 md 用新名字（ASCII 可直接比对）。"""
    make_run(tmp_path, RUN_ID, title="original")
    with TestClient(create_app(tmp_path)) as client:
        client.post(f"/api/runs/{RUN_ID}/title", json={"title": "my summary"})
        disposition = client.get(f"/api/runs/{RUN_ID}/markdown").headers["content-disposition"]

    assert "my%20summary.md" in disposition


def test_report_route_serves_html_and_404s_unknown(tmp_path: Path):
    make_run(tmp_path, RUN_ID)
    with TestClient(create_app(tmp_path)) as client:
        hit = client.get(f"/report/{RUN_ID}")
        miss = client.get("/report/BV1xx411c7mD-ffffffff")

    assert hit.status_code == 200
    assert "report" in hit.text
    assert miss.status_code == 404


def test_markdown_export_downloads_report(tmp_path: Path):
    make_run(tmp_path, RUN_ID, title="示例视频")
    with TestClient(create_app(tmp_path)) as client:
        response = client.get(f"/api/runs/{RUN_ID}/markdown")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    # 下载文件名：ASCII 回退 + RFC 5987 的中文标题
    assert f'filename="{RUN_ID}.md"' in response.headers["content-disposition"]
    assert "filename*=UTF-8''" in response.headers["content-disposition"]
    assert "report" in response.text


def test_markdown_export_404s_without_report(tmp_path: Path):
    make_run(tmp_path, RUN_ID, report=False)
    with TestClient(create_app(tmp_path)) as client:
        no_report = client.get(f"/api/runs/{RUN_ID}/markdown")
        unknown = client.get("/api/runs/BV1xx411c7mD-ffffffff/markdown")

    assert no_report.status_code == 404
    assert unknown.status_code == 404


def test_report_route_rejects_traversal(tmp_path: Path):
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    with TestClient(create_app(tmp_path)) as client:
        response = client.get("/report/..%2f..%2fsecret.txt")

    assert response.status_code != 200


def test_run_detail_route_404s_unknown(tmp_path: Path):
    with TestClient(create_app(tmp_path)) as client:
        assert client.get("/api/runs/BV1xx411c7mD-ffffffff").status_code == 404


# ------------------------------------------------------------- 删除记录


def test_delete_run_removes_directory(tmp_path: Path):
    make_run(tmp_path, RUN_ID)
    with TestClient(create_app(tmp_path)) as client:
        response = client.delete(f"/api/runs/{RUN_ID}")

    assert response.status_code == 200
    assert response.json() == {"deleted": RUN_ID}
    assert not (tmp_path / RUN_ID).exists()
    # 删除后列表立即反映状态（条目缓存按 mtime 失效，不残留已删目录）
    assert client.get("/api/runs").json()["runs"] == []


def test_delete_run_404s_unknown(tmp_path: Path):
    with TestClient(create_app(tmp_path)) as client:
        assert client.delete("/api/runs/BV1xx411c7mD-ffffffff").status_code == 404


def test_delete_run_rejects_traversal(tmp_path: Path):
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    with TestClient(create_app(tmp_path)) as client:
        assert client.delete("/api/runs/..%2f..%2fsecret.txt").status_code != 200
    assert (tmp_path / "secret.txt").is_file()


# ------------------------------------------------------------------- 预检


def _fake_meta(duration: float, title: str = "示例视频"):
    def _fetch(url, settings=None, *, enforce_limit=True):
        return download.VideoMeta(
            bvid="BV1xx411c7mD",
            title=title,
            uploader="某UP主",
            duration=duration,
            url=url,
        )

    return _fetch


def _fake_pages(pages: list[download.VideoPage]):
    def _fetch(url, settings=None):
        return download.VideoInfo(title="系列课", uploader="某UP主", pages=pages)

    return _fetch


def _patch_pages_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """预检默认不打网络：概要探测一律短路为 None（按单P处理）。"""
    monkeypatch.setattr(probe.download, "fetch_video_info", lambda *_a, **_k: None)


def test_probe_reports_short_video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(probe.download, "fetch_meta", _fake_meta(1234.0))
    _patch_pages_off(monkeypatch)
    with TestClient(create_app(tmp_path)) as client:
        response = client.post("/api/probe", json={"url": URL})

    assert response.status_code == 200
    body = response.json()
    assert body["too_long"] is False
    assert body["duration_text"] == "20:34"
    assert body["limit_seconds"] == 7200
    assert body["source_kind"] == "remote"


def test_probe_flags_over_long_video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(probe.download, "fetch_meta", _fake_meta(2 * 3600 + 60))
    _patch_pages_off(monkeypatch)
    with TestClient(create_app(tmp_path)) as client:
        body = client.post("/api/probe", json={"url": URL}).json()

    assert body["too_long"] is True
    assert body["limit_text"] == "2 小时"


def test_probe_handles_local_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    local = tmp_path / "sample.m4a"
    local.write_bytes(b"fake")
    monkeypatch.setattr(probe.audio, "probe_duration", lambda _path, _settings: 2 * 3600 + 1)

    with TestClient(create_app(tmp_path)) as client:
        body = client.post("/api/probe", json={"url": str(local)}).json()

    assert body["source_kind"] == "local"
    assert body["too_long"] is True


def test_probe_reports_existing_run_for_local_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """本地文件重复投递也要提示「已解析过」，与远程视频同一套覆盖确认。"""
    local = tmp_path / "sample.m4a"
    local.write_bytes(b"fake")
    run_id = download.make_run_id(local.resolve().as_uri(), "local")
    run_dir = tmp_path / run_id
    run_dir.mkdir()
    (run_dir / "meta.json").write_text(
        json.dumps(
            {
                "bvid": "local",
                "title": "sample",
                "uploader": "",
                "duration": 120.0,
                "url": local.resolve().as_uri(),
                "description": "",
                "subtitles": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (run_dir / "report.html").write_text("<html>ok</html>", encoding="utf-8")
    monkeypatch.setattr(probe.audio, "probe_duration", lambda _path, _settings: 120.0)

    with TestClient(create_app(tmp_path)) as client:
        body = client.post("/api/probe", json={"url": str(local)}).json()

    assert body["existing_run"]["run_id"] == run_id


def test_probe_rejects_invalid_input(tmp_path: Path):
    with TestClient(create_app(tmp_path)) as client:
        empty = client.post("/api/probe", json={"url": "   "})
        missing = client.post("/api/probe", json={"url": str(tmp_path / "nope.m4a")})

    assert empty.status_code == 400
    assert missing.status_code == 400


def test_probe_maps_fetch_failure_to_400(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def boom(*args, **kwargs):
        raise DownloadError("获取视频元信息失败")

    monkeypatch.setattr(probe.download, "fetch_meta", boom)
    with TestClient(create_app(tmp_path)) as client:
        response = client.post("/api/probe", json={"url": URL})

    assert response.status_code == 400


# --------------------------------------------------------- 预检 · 分P 探测

PAGES = [
    download.VideoPage(page=1, title="第一集", duration=158.0),
    download.VideoPage(page=2, title="第二集", duration=154.6),
    download.VideoPage(page=3, title="第三集", duration=200.0),
]


def test_probe_returns_pages_for_multi_p(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(probe.download, "fetch_meta", _fake_meta(158.0))
    monkeypatch.setattr(probe.download, "fetch_video_info", _fake_pages(PAGES))
    with TestClient(create_app(tmp_path)) as client:
        body = client.post("/api/probe", json={"url": URL}).json()

    assert [item["page"] for item in body["pages"]] == [1, 2, 3]
    assert body["pages"][0]["title"] == "第一集"
    assert body["pages"][0]["duration_text"] == "02:38"
    assert body["current_page"] == 1
    # 概要探测成功时展示主标题与 UP主（主标题优先于 yt-dlp 的「xxx p01 xxx」）
    assert body["uploader"] == "某UP主"
    assert body["title"] == "系列课"


def test_probe_reads_current_page_from_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(probe.download, "fetch_meta", _fake_meta(154.6))
    monkeypatch.setattr(probe.download, "fetch_video_info", _fake_pages(PAGES))
    with TestClient(create_app(tmp_path)) as client:
        body = client.post("/api/probe", json={"url": URL + "?p=2"}).json()

    assert body["current_page"] == 2
    assert len(body["pages"]) == 3


def test_probe_omits_pages_for_single_p(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(probe.download, "fetch_meta", _fake_meta(158.0))
    monkeypatch.setattr(probe.download, "fetch_video_info", _fake_pages(PAGES[:1]))
    with TestClient(create_app(tmp_path)) as client:
        body = client.post("/api/probe", json={"url": URL}).json()

    assert "pages" not in body
    assert "current_page" not in body
    assert body["uploader"] == "某UP主"  # meta 兜底，概要探测不成功也有 UP主


def test_probe_survives_pages_probe_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """概要探测失败只降级为单P，不能拖垮预检本身。"""

    def boom(*args, **kwargs):
        raise DownloadError("网络不可用")

    monkeypatch.setattr(probe.download, "fetch_meta", _fake_meta(158.0))
    monkeypatch.setattr(probe.download, "fetch_video_info", boom)
    with TestClient(create_app(tmp_path)) as client:
        response = client.post("/api/probe", json={"url": URL})

    assert response.status_code == 200
    body = response.json()
    assert "pages" not in body
    assert body["uploader"] == "某UP主"  # 仍来自 fetch_meta


# ------------------------------------------------------------------- 任务


def test_create_job_rejects_bad_input(tmp_path: Path):
    with TestClient(create_app(tmp_path)) as client:
        empty = client.post("/api/jobs", json={"url": "   "})
        bad_mode = client.post("/api/jobs", json={"url": URL, "mode": "epic"})
        bad_base = client.post(
            "/api/jobs", json={"url": URL, "llm_base_url": "ftp://vendor.example"}
        )

    assert empty.status_code == 400
    assert bad_mode.status_code == 400
    assert bad_base.status_code == 400


def test_create_job_carries_writing_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """投印页选的写作模型与厂商端点随任务下发；留空则跟随设置。"""
    seen: list[tuple[str | None, str | None]] = []
    inner = fake_pipeline()

    def _pipeline(url, *, llm_model_write=None, llm_base_url=None, **kwargs):
        seen.append((llm_model_write, llm_base_url))
        return inner(url, **kwargs)

    monkeypatch.setattr(jobs, "pipeline_run", _pipeline)
    with TestClient(create_app(tmp_path)) as client:
        created = client.post(
            "/api/jobs",
            json={
                "url": URL,
                "model_write": "  model-x  ",
                "llm_base_url": " https://vendor.example/v1/ ",
            },
        )
        assert created.status_code == 200
        job_id = created.json()["job_id"]
        deadline = time.monotonic() + 5
        while client.get(f"/api/jobs/{job_id}").json()["state"] != "done":
            assert time.monotonic() < deadline
            time.sleep(0.01)
        default = client.post("/api/jobs", json={"url": URL + "?p=2"})
        assert default.status_code == 200
        deadline = time.monotonic() + 5
        while client.get(f"/api/jobs/{default.json()['job_id']}").json()["state"] != "done":
            assert time.monotonic() < deadline
            time.sleep(0.01)

    assert seen == [("model-x", "https://vendor.example/v1"), (None, None)]


def test_job_manager_runs_pipeline_and_emits_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(jobs, "pipeline_run", fake_pipeline())
    manager = jobs.JobManager(tmp_path)

    job = manager.submit(url=URL, mode="brief")
    wait_terminal(job)

    assert job.state == "done"
    assert job.exit_code == 0
    assert job.run_id == RUN_ID
    assert job.report_path is not None and job.report_path.is_file()
    assert job.snapshot()["report_url"] == f"/report/{RUN_ID}"

    kinds = [event["type"] for event in job._events]  # noqa: SLF001 - 用例内窥事件序列
    assert "stage" in kinds and "log" in kinds
    assert kinds[-1] == "done"
    assert job.stage_index == 8


def test_job_subscribe_after_snapshot_only_replays_new_events(tmp_path: Path):
    """SSE 带 after=快照 seq 时只回放增量：快照已渲染的日志不会再来一遍。"""
    job = jobs.Job(
        url=URL, mode="standard", no_cache=False, keep_audio=False, out_root=tmp_path
    )
    job.progress("[1/8] 下载 ✓ meta.json")
    snapshot = job.snapshot()
    assert snapshot["logs"] == ["[1/8] 下载 ✓ meta.json"]
    assert snapshot["seq"] > 0

    channel, backlog, was_terminal = job.subscribe(after=snapshot["seq"])
    assert was_terminal is False
    assert backlog == []

    job.progress("[2/8] 音频处理 ✓ wav")
    events = []
    while True:
        event = channel.get(timeout=2)
        events.append(event)
        if event.get("type") == "log":
            break
    assert any(str(e.get("line", "")).startswith("[2/8]") for e in events)
    assert all(e.get("seq", 0) > snapshot["seq"] for e in events)


def test_job_manager_maps_videread_error_to_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from videread.errors import AsrError

    def boom(*args, **kwargs):
        raise AsrError("转写失败：余额不足")

    monkeypatch.setattr(jobs, "pipeline_run", boom)
    manager = jobs.JobManager(tmp_path)

    job = manager.submit(url=URL)
    wait_terminal(job)

    assert job.state == "error"
    assert job.exit_code == 3
    assert "余额不足" in (job.error or "")
    assert job.hint == failures.hint(3)  # 文案统一来自 failures，前端不再自带码表
    assert job.snapshot()["error_hint"] == job.hint
    assert job.snapshot()["report_url"] is None


def test_job_manager_hint_for_unclassified_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """兜底分支不能复用退出码 1 的「参数错误」文案，否则会误导用户。"""

    def boom(*args, **kwargs):
        raise ValueError("内部炸了")

    monkeypatch.setattr(jobs, "pipeline_run", boom)
    manager = jobs.JobManager(tmp_path)

    job = manager.submit(url=URL)
    wait_terminal(job)

    assert job.state == "error"
    assert job.hint == "未归类异常，请查看运行日志"


def test_cancel_running_job_reaches_cancelled_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """取消是独立终态：状态 cancelled、退出码 130、不产生 report。"""

    def long_pipeline(*_args, cancel_check=None, progress=None, **_kwargs):
        progress("[1/8] 下载 ✓ meta.json")
        for _ in range(500):
            if cancel_check is not None:
                cancel_check()  # 在检查点抛 CancelledError
            time.sleep(0.01)
        raise AssertionError("取消检查点应在此之前终止流水线")

    monkeypatch.setattr(jobs, "pipeline_run", long_pipeline)
    manager = jobs.JobManager(tmp_path)

    job = manager.submit(url=URL)
    deadline = time.monotonic() + 5
    while job.state != "running" and time.monotonic() < deadline:
        time.sleep(0.01)

    assert manager.cancel(job.id) is True
    wait_terminal(job)

    assert job.state == "cancelled"
    assert job.cancel_requested is True
    assert job.exit_code == 130
    snapshot = job.snapshot()
    assert snapshot["state"] == "cancelled"
    assert snapshot["cancel_requested"] is True
    # cancelled 已是终态：不允许重复取消
    assert manager.cancel(job.id) is False
    # 任务结束后可再次提交（取消不占坑）
    monkeypatch.setattr(jobs, "pipeline_run", fake_pipeline())
    next_job = manager.submit(url=URL)
    wait_terminal(next_job)
    assert next_job.state == "done"


def test_cancel_unknown_job_returns_none(tmp_path: Path):
    manager = jobs.JobManager(tmp_path)
    assert manager.cancel("deadbeef") is None


def test_cancel_route_maps_unknown_and_terminal_to_http_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(jobs, "pipeline_run", fake_pipeline())
    with TestClient(create_app(tmp_path)) as client:
        assert client.post("/api/jobs/deadbeef/cancel").status_code == 404

        created = client.post("/api/jobs", json={"url": URL})
        job_id = created.json()["job_id"]
        # 等任务自然结束后再取消 → 409
        deadline = time.monotonic() + 5
        while client.get(f"/api/jobs/{job_id}").json()["state"] != "done":
            if time.monotonic() > deadline:
                break
            time.sleep(0.01)
        response = client.post(f"/api/jobs/{job_id}/cancel")

    assert response.status_code == 409


def test_job_manager_queues_concurrent_submits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """忙碌时新任务排队而非拒绝：第一个结束后第二个自动开跑。"""
    gate = threading.Event()
    order: list[str] = []
    inner = fake_pipeline()

    def gated(*args, progress=None, **kwargs):
        gate.wait(5)
        order.append(kwargs["url"] if "url" in kwargs else args[0] if args else "?")
        return inner(*args, **kwargs)

    monkeypatch.setattr(jobs, "pipeline_run", gated)
    manager = jobs.JobManager(tmp_path)

    first = manager.submit(url=URL)
    # 第一个还在跑：第二个任务应被受理（排队），不再抛 JobBusy
    second = manager.submit(url=URL + "?p=2")
    assert second.state == "queued"
    assert manager.queue_position(first.id) == 0
    assert manager.queue_position(second.id) == 1

    gate.set()
    wait_terminal(first)
    wait_terminal(second)

    assert first.state == "done" and second.state == "done"
    # FIFO：先提交的先执行
    assert order[0] == URL and order[1] == URL + "?p=2"


def test_cancel_queued_job_never_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """排队中的任务可直接取消：置为 cancelled 终态，轮到它时跳过。"""
    gate = threading.Event()
    inner = fake_pipeline()

    def gated(*args, **kwargs):
        gate.wait(5)
        return inner(*args, **kwargs)

    monkeypatch.setattr(jobs, "pipeline_run", gated)
    manager = jobs.JobManager(tmp_path)

    first = manager.submit(url=URL)
    second = manager.submit(url=URL + "?p=2")
    assert second.state == "queued"

    assert manager.cancel(second.id) is True
    assert second.state == "cancelled"
    assert second.exit_code == 130

    gate.set()
    wait_terminal(first)
    wait_terminal(second)
    # 第二个任务从未真正执行：没有 report 产物
    assert second.report_path is None


def test_queue_full_rejects_with_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """排队超出上限直接拒绝（JobBusy → 409），避免任务无限堆积。"""
    gate = threading.Event()
    inner = fake_pipeline()

    def gated(*args, **kwargs):
        gate.wait(5)
        return inner(*args, **kwargs)

    monkeypatch.setattr(jobs, "pipeline_run", gated)
    manager = jobs.JobManager(tmp_path)

    first = manager.submit(url=URL)
    try:
        for _ in range(jobs.JobManager.MAX_QUEUE):
            manager.submit(url=URL)
        with pytest.raises(jobs.JobBusy):
            manager.submit(url=URL)
    finally:
        gate.set()
        wait_terminal(first)


def test_search_runs_finds_transcript_text(tmp_path: Path):
    """全文检索：命中转写稿正文，返回带关键词的摘要。"""
    make_run(tmp_path, RUN_ID, title="示例视频")
    (tmp_path / RUN_ID / "transcript.md").write_text(
        "## u0001 [00:00-00:12]\n我们今天讲缓存预热的三种姿势。\n",
        encoding="utf-8",
    )

    hits = library.search_runs(tmp_path, "缓存预热")

    assert len(hits) == 1
    assert hits[0]["run_id"] == RUN_ID
    assert hits[0]["count"] == 1
    assert "缓存预热" in hits[0]["snippet"]


def test_search_runs_case_insensitive_and_miss(tmp_path: Path):
    make_run(tmp_path, RUN_ID, title="Redis Deep Dive")
    (tmp_path / RUN_ID / "transcript.md").write_text(
        "## u0001 [00:00-00:12]\nUse lazy loading to avoid cache stampsede.\n",
        encoding="utf-8",
    )

    assert [item["run_id"] for item in library.search_runs(tmp_path, "REDIS")] == [RUN_ID]
    assert library.search_runs(tmp_path, "kubernetes") == []
    # 过短的关键词不进检索（避免全库刷屏）
    assert library.search_runs(tmp_path, "R") == []


def test_usage_stats_aggregates_by_day(tmp_path: Path):
    """统计：同一天的两个 run 聚合成一行，耗时与 token 相加。"""
    make_run(tmp_path, RUN_ID)
    second = make_run(tmp_path, "BV1xx411c7mD-bbbbbbbb")
    # 追加第二个 stage 让 total 不同，验证聚合而非覆盖
    with (second / "run.trace.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": "t", "stage": "render", "event": "end", "dur_ms": 500}) + "\n")

    days = library.usage_stats(tmp_path)

    assert len(days) == 1
    assert days[0]["runs"] == 2
    # 两个 run 的 make_run 模板各 4768+1000，第二个再追加 render 500
    assert days[0]["total_ms"] == (4768 + 1000) * 2 + 500
    assert days[0]["tokens"] == 1234 * 2  # 每份 run 的 outline 阶段各记 1234


def test_usage_overview_counts_only_traced_runs(tmp_path: Path):
    """概览：期数与视频时长来自各期 meta，耗时/token 只结有 trace 的运行。"""
    make_run(tmp_path, RUN_ID)
    second = make_run(tmp_path, "BV1xx411c7mD-bbbbbbbb")
    (second / "run.trace.jsonl").unlink()  # 缺 trace 的老条目不该被当成 0 拉低均值

    ov = library.usage_overview(tmp_path)

    assert ov["runs"] == 2
    assert ov["duration_seconds"] == 2137.0 * 2
    assert ov["total_ms"] == 4768 + 1000
    assert ov["tokens"] == 1234
    assert ov["avg_ms"] == 4768 + 1000  # 只除以有 trace 的 1 期
    assert ov["subtitle_first_runs"] == 0
    assert ov["subtitle_share"] == 0.0


def test_usage_overview_counts_subtitle_first(tmp_path: Path):
    """字幕优先：download 阶段记了 subtitle_first 的运行被计入占比。"""
    run_dir = make_run(tmp_path, RUN_ID)
    with (run_dir / "run.trace.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                {
                    "ts": "t",
                    "stage": "download",
                    "event": "end",
                    "dur_ms": 5,
                    "detail": {"subtitle_first": "subtitle.ai-zh.srt"},
                }
            )
            + "\n"
        )

    ov = library.usage_overview(tmp_path)

    assert ov["subtitle_first_runs"] == 1
    assert ov["subtitle_share"] == 1.0


def test_job_status_and_events_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(jobs, "pipeline_run", fake_pipeline())
    app = create_app(tmp_path)

    with TestClient(app) as client:
        created = client.post("/api/jobs", json={"url": URL})
        assert created.status_code == 200
        job_id = created.json()["job_id"]

        stream = client.get(f"/api/jobs/{job_id}/events")
        snapshot = client.get(f"/api/jobs/{job_id}")
        replay = client.get(
            f"/api/jobs/{job_id}/events?after={snapshot.json()['seq']}"
        )
        missing = client.get("/api/jobs/deadbeef")

    assert stream.status_code == 200
    assert "event: stage" in stream.text
    assert "event: log" in stream.text
    assert "event: done" in stream.text
    # 客户端已有快照时，after=seq 的流不应再回放历史事件
    assert "event:" not in replay.text

    body = snapshot.json()
    assert body["state"] == "done"
    assert body["report_url"] == f"/report/{RUN_ID}"

    assert missing.status_code == 404


def test_event_stream_delivers_done_when_job_finishes_during_backlog_replay(tmp_path: Path):
    """回归：订阅后、回放 backlog 期间任务进入终态时，SSE 不能提前关闭漏掉 done。"""
    import asyncio

    from videread.web.app import _event_stream  # noqa: SLF001 - 直接验证 SSE 生成器

    job = jobs.Job(
        url=URL, mode="standard", no_cache=False, keep_audio=False, out_root=tmp_path
    )
    job.progress("[1/8] 下载 ✓ meta.json")
    orig_subscribe = job.subscribe

    def subscribe_then_finish(after: int = 0):
        channel, backlog, was_terminal = orig_subscribe(after)
        # 模拟订阅返回后、生成器回放 backlog 时 worker 刚好跑完（CI 偶发时序）
        job.run_id = RUN_ID
        job.exit_code = 0
        job.finish("done", "done", run_id=RUN_ID, report_url=f"/report/{RUN_ID}")
        assert was_terminal is False
        return channel, backlog, was_terminal

    job.subscribe = subscribe_then_finish  # type: ignore[method-assign]

    class _Request:
        @staticmethod
        async def is_disconnected() -> bool:
            return False

    async def _collect() -> str:
        return "".join([chunk async for chunk in _event_stream(job, _Request())])  # type: ignore[arg-type]

    text = asyncio.run(_collect())
    assert "event: log" in text
    assert "event: done" in text


def test_web_main_uses_default_out_root(monkeypatch: pytest.MonkeyPatch):
    """回归：移除 Settings.out_root 字段后，控制台默认目录仍能解析启动。

    曾因 `settings.out_root` 被删而在启动时抛 AttributeError。
    """

    class _StubUvicorn:
        @staticmethod
        def run(*_args: object, **_kwargs: object) -> None:
            return None

    from videread.web import __main__ as web_main

    monkeypatch.setitem(sys.modules, "uvicorn", _StubUvicorn)
    assert web_main.main([]) == 0


def test_markdown_endpoint_blocked_for_framed_runs(tmp_path: Path):
    """带截图的报告不提供 MD 导出：409 + 指路 PDF/PNG；纯文本报告不受影响。"""
    make_run(tmp_path, RUN_ID)
    frames = tmp_path / RUN_ID / "frames"
    frames.mkdir()
    (frames / "s1.jpg").write_bytes(MINIMAL_JPEG)

    with TestClient(create_app(tmp_path)) as client:
        blocked = client.get(f"/api/runs/{RUN_ID}/markdown")
        assert blocked.status_code == 409
        assert "PDF / PNG" in blocked.json()["detail"]

        (frames / "s1.jpg").unlink()  # 截图产物清空即视为纯文本，照常导出
        ok = client.get(f"/api/runs/{RUN_ID}/markdown")
        assert ok.status_code == 200


def test_probe_reports_existing_run(tmp_path: Path):
    """已解析过的视频：probe 带上 existing_run（含最新一份的报告入口）。"""
    from videread import download as dl

    run_dir = tmp_path / dl.make_run_id(URL, "BV1xx411c7mD")
    run_dir.mkdir(parents=True)
    (run_dir / "meta.json").write_text(
        json.dumps(
            {
                "bvid": "BV1xx411c7mD",
                "title": "示例视频",
                "uploader": "某UP主",
                "duration": 1234.0,
                "url": URL,
                "cover": "",
                "description": "",
                "subtitles": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (run_dir / "report.html").write_text("<html><body>r</body></html>", encoding="utf-8")

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(probe.download, "fetch_video_info", lambda *_a, **_k: None)
        with TestClient(create_app(tmp_path)) as client:
            response = client.post("/api/probe", json={"url": URL})
    finally:
        monkeypatch.undo()

    body = response.json()
    assert body["existing_run"]["run_id"] == run_dir.name
    assert body["existing_run"]["report_url"] == f"/report/{run_dir.name}"
    assert body["existing_run"]["generated_at"]

    # 没有报告产物（只跑了一半）不算已解析
    (run_dir / "report.html").unlink()
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(probe.download, "fetch_video_info", lambda *_a, **_k: None)
        with TestClient(create_app(tmp_path)) as client:
            response = client.post("/api/probe", json={"url": URL})
    finally:
        monkeypatch.undo()
    assert "existing_run" not in response.json()



# ----------------------------------------------------------------- 报告内问答


def add_transcript(run_dir: Path) -> None:
    """问答路由要求 run 目录里有转写稿，最小两段即可。"""
    transcript.write_jsonl(
        [
            TranscriptUnit(id="u0001", start=0.0, end=10.0, text="第一个前提。"),
            TranscriptUnit(id="u0002", start=12.0, end=20.0, text="第二个前提。"),
        ],
        run_dir / "transcript.jsonl",
    )


def fake_answer(question: str = "前提是什么") -> qa.Answer:
    return qa.Answer(
        answer_html='<div data-source-units="u0001"><p>结论</p></div>',
        citations=[
            qa.Citation(
                unit_id="u0001",
                seconds=0.0,
                time_text="00:00",
                snippet="第一个前提。",
                section_id="s1",
                section_index=1,
            )
        ],
        usage_total=12,
    )


def test_qa_route_answers_and_persists_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    make_run(tmp_path, RUN_ID)
    add_transcript(tmp_path / RUN_ID)
    seen: dict[str, str] = {}

    def stub(run_dir: Path, question: str, **kwargs) -> qa.Answer:
        seen["run_dir"] = str(run_dir)
        seen["question"] = question
        return fake_answer()

    monkeypatch.setattr("videread.report.qa.answer_question", stub)

    with TestClient(create_app(tmp_path)) as client:
        resp = client.post(f"/api/runs/{RUN_ID}/qa", json={"question": "  前提是什么  "})
        assert resp.status_code == 200
        body = resp.json()
        assert body["answer_html"] == fake_answer().answer_html
        assert body["citations"][0]["unit_id"] == "u0001"
        assert body["citations"][0]["time_text"] == "00:00"
        assert body["url"] == URL, "跳转原视频需要 run 的原链接"

        history = client.get(f"/api/runs/{RUN_ID}/qa").json()["history"]

    assert seen["question"] == "前提是什么", "问题两端空白应被裁掉"
    assert len(history) == 1
    assert history[0]["question"] == "前提是什么"
    assert history[0]["usage_total"] == 12
    assert (tmp_path / RUN_ID / "qa.jsonl").is_file()


def test_qa_route_404_on_unknown_run(tmp_path: Path):
    with TestClient(create_app(tmp_path)) as client:
        assert client.post("/api/runs/nope-00000000/qa", json={"question": "在吗"}).status_code == 404
        assert client.get("/api/runs/nope-00000000/qa").status_code == 404


def test_qa_route_409_without_transcript(tmp_path: Path):
    make_run(tmp_path, RUN_ID)  # 没有 transcript.jsonl

    with TestClient(create_app(tmp_path)) as client:
        resp = client.post(f"/api/runs/{RUN_ID}/qa", json={"question": "在吗"})

    assert resp.status_code == 409
    assert "转写稿" in resp.json()["detail"]


def test_qa_route_400_on_usage_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    make_run(tmp_path, RUN_ID)
    add_transcript(tmp_path / RUN_ID)

    def boom(run_dir: Path, question: str, **kwargs):
        raise UsageError("请输入问题")

    monkeypatch.setattr("videread.report.qa.answer_question", boom)

    with TestClient(create_app(tmp_path)) as client:
        resp = client.post(f"/api/runs/{RUN_ID}/qa", json={"question": ""})

    assert resp.status_code == 400
    assert "请输入问题" in resp.json()["detail"]


def test_qa_history_empty_without_file(tmp_path: Path):
    make_run(tmp_path, RUN_ID)

    with TestClient(create_app(tmp_path)) as client:
        body = client.get(f"/api/runs/{RUN_ID}/qa").json()

    assert body == {"run_id": RUN_ID, "history": []}


def test_qa_delete_removes_record_and_reindexes(tmp_path: Path):
    make_run(tmp_path, RUN_ID)
    with (tmp_path / RUN_ID / "qa.jsonl").open("w", encoding="utf-8") as handle:
        for question in ("第一问", "第二问"):
            handle.write(
                json.dumps(
                    {"ts": "t", "question": question, "answer_html": "<p>x</p>"},
                    ensure_ascii=False,
                )
                + "\n"
            )

    with TestClient(create_app(tmp_path)) as client:
        resp = client.delete(f"/api/runs/{RUN_ID}/qa/0")
        history = client.get(f"/api/runs/{RUN_ID}/qa").json()["history"]

    assert resp.status_code == 200
    assert resp.json() == {"run_id": RUN_ID, "deleted": 0}
    assert [item["question"] for item in history] == ["第二问"]


def test_qa_delete_404_on_missing_record_or_run(tmp_path: Path):
    make_run(tmp_path, RUN_ID)

    with TestClient(create_app(tmp_path)) as client:
        assert client.delete(f"/api/runs/{RUN_ID}/qa/0").status_code == 404, "没有 qa.jsonl"
        assert client.delete("/api/runs/nope-00000000/qa/0").status_code == 404
        (tmp_path / RUN_ID / "qa.jsonl").write_text(
            json.dumps({"ts": "t", "question": "唯一一问", "answer_html": "<p>x</p>"}, ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )
        assert client.delete(f"/api/runs/{RUN_ID}/qa/9").status_code == 404


def test_probe_surfaces_paywalled_video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """付费内容：probe 返回结构化信号（前端据此禁用投递按钮），且带中文提示。"""
    snapshot = {
        "paywalled": True,
        "kind": "cheese",
        "title": "剪辑课",
        "full_duration": 306,
    }
    monkeypatch.setattr(download, "paywall_snapshot", lambda *_a, **_k: snapshot)
    with TestClient(create_app(tmp_path)) as client:
        r = client.post("/api/probe", json={"url": "https://www.bilibili.com/cheese/play/ep2564130"})

    assert r.status_code == 200
    body = r.json()
    assert body["paywalled"] is True
    assert body["kind"] == "cheese"
    assert "暂不支持" in body["message"]
    assert "剪辑课" in body["message"]


def test_probe_paywalled_overrides_cached_meta(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """即使本地有旧缓存（meta.json），付费判定依然生效。"""
    make_run(tmp_path, RUN_ID)
    snapshot = {"paywalled": True, "kind": "charging", "title": "充电课", "full_duration": 3000}
    monkeypatch.setattr(download, "paywall_snapshot", lambda *_a, **_k: snapshot)
    with TestClient(create_app(tmp_path)) as client:
        r = client.post("/api/probe", json={"url": URL})

    assert r.status_code == 200
    body = r.json()
    assert body["paywalled"] is True and "暂不支持" in body["message"]
