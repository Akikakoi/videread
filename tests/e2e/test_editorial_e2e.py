"""编辑风前端浏览器端到端用例：真实服务进程 + 真实浏览器，覆盖核心页面与主链路。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.helpers import OTHER_RUN_ID, RUN_ID, VIDEO_URL, LiveServer

pytestmark = pytest.mark.e2e


def test_reader_renders_report_nav_and_evidence(page, live_server: LiveServer):
    from playwright.sync_api import expect

    page.goto(f"{live_server.base_url}/read/{RUN_ID}")
    expect(page.locator("#reader-page h1")).to_have_text("深读测试报告：机制与结论")
    expect(page).to_have_title("深读测试报告：机制与结论 — VIDEREAD 视读")
    expect(page.locator("#reader-run")).to_have_text(RUN_ID)
    expect(page.locator("#reader-page .subtitle")).to_have_text("副标题一行")
    expect(page.locator("#reader-page .lead")).to_have_text("导语段落。")
    expect(page.locator("#reader-page details.meta-fold")).to_contain_text("简介正文")

    nav = page.locator(".report-nav-link")
    expect(nav).to_have_count(2)
    expect(nav.nth(0)).to_have_text("第一章 机制")
    expect(nav.nth(1)).to_have_text("第二章 结论")

    jumps = page.locator("#reader-page .ts-jump")
    expect(jumps).to_have_count(2)
    expect(jumps.nth(0)).to_contain_text("▷ 00:13")
    expect(jumps.nth(0)).to_have_attribute("href", VIDEO_URL + "?t=13")
    expect(jumps.nth(0)).to_have_attribute("title", "00:13 这是第一句转写原话")
    expect(jumps.nth(1)).to_contain_text("▷ 01:35")

    evidence = jumps.nth(0).locator(".ts-evidence")
    expect(evidence).to_be_hidden()
    jumps.nth(0).hover()
    expect(evidence).to_be_visible()
    expect(evidence.locator(".ts-evidence-title")).to_have_text("转写原话")
    expect(evidence).to_contain_text("00:13")
    expect(evidence).to_contain_text("这是第一句转写原话")

    jumps.nth(1).hover()
    second = jumps.nth(1).locator(".ts-evidence")
    expect(second).to_be_visible()
    expect(second.locator(".ts-evidence-item")).to_have_count(2)
    expect(second).to_contain_text("第二句转写原话")
    expect(second).to_contain_text("第三句转写原话")


def test_reader_sec_navigation_scrolls_to_section(page, live_server: LiveServer):
    from playwright.sync_api import expect

    page.goto(f"{live_server.base_url}/read/{RUN_ID}")
    expect(page.locator("#reader-page h1")).to_be_visible()

    page.locator(".report-nav-link").nth(1).click()
    page.wait_for_function("location.hash === '#sec-2'")
    page.wait_for_function(
        "document.getElementById('sec-2').getBoundingClientRect().top < window.innerHeight * 0.5"
    )
    assert page.evaluate("window.scrollY") > 0

    page.goto(f"{live_server.base_url}/read/{RUN_ID}?sec=2")
    expect(page.locator("#reader-page h1")).to_be_visible()
    page.wait_for_function(
        "document.getElementById('sec-2').getBoundingClientRect().top < window.innerHeight * 0.5"
    )
    assert page.evaluate("window.scrollY") > 0


def test_theme_toggle_persists_across_reload(page, live_server: LiveServer):
    from playwright.sync_api import expect

    page.emulate_media(color_scheme="light")
    page.goto(f"{live_server.base_url}/read/{RUN_ID}")
    expect(page.locator("#reader-page h1")).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    expect(page.locator("#theme-toggle")).to_have_attribute("data-appearance", "light")

    page.locator("#theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    expect(page.locator("#theme-toggle .theme-label")).to_have_text("深色")
    assert page.evaluate("localStorage.getItem('videread.theme')") == "dark"

    page.reload()
    expect(page.locator("#reader-page h1")).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    expect(page.locator("#theme-toggle .theme-label")).to_have_text("深色")


def test_reader_unknown_run_shows_error(page, live_server: LiveServer):
    from playwright.sync_api import expect

    page.goto(f"{live_server.base_url}/read/does-not-exist")
    skeleton = page.locator("#reader-page .skeleton")
    expect(skeleton).to_contain_text("全文读取失败")
    expect(skeleton).to_contain_text("HTTP 404")


def test_editorial_index_renders_real_library_and_feature(page, live_server: LiveServer):
    from playwright.sync_api import expect

    page.goto(f"{live_server.base_url}/editorial")
    rows = page.locator("#toc-list a[data-run]")
    expect(rows).to_have_count(2)
    expect(page.locator("#offline")).to_be_hidden()
    expect(page.locator("#hl-total")).to_have_text("2 期")
    expect(page.locator("#toc-hint")).to_have_text("共 2 期")
    expect(page.locator("#toc-list")).to_contain_text("深读测试报告：机制与结论")
    expect(page.locator("#toc-list")).to_contain_text("第二期：离线编排验证")

    page.locator(f'#toc-list a[data-run="{OTHER_RUN_ID}"]').click()
    expect(page.locator("#feature-body .article h2")).to_contain_text("第二期：离线编排验证")
    expect(page.locator("#feature-body .lead")).to_contain_text("导语一段")


def test_submit_missing_local_file_reaches_failed_job_page(
    page, live_server: LiveServer, tmp_path: Path
):
    from playwright.sync_api import expect

    missing = tmp_path / "not-a-real-video.mp4"
    page.goto(f"{live_server.base_url}/editorial")
    expect(page.locator("#toc-list a[data-run]")).to_have_count(2)
    page.locator("#url").fill(str(missing))
    with page.context.expect_page() as popup_info:
        page.locator("#btn-submit").click()
    job_page = popup_info.value
    job_page.wait_for_url("**/editorial/job/*")

    expect(job_page.locator("#job-state")).to_contain_text("失败", timeout=15000)
    expect(job_page.locator("#job-err")).to_contain_text("失败：")
    expect(job_page.locator("#job-url")).to_contain_text("not-a-real-video.mp4")
    expect(job_page.locator("#log")).to_contain_text("[错误]")


def test_job_page_unknown_id_shows_not_found(page, live_server: LiveServer):
    from playwright.sync_api import expect

    page.goto(f"{live_server.base_url}/editorial/job/not-a-real-job")
    expect(page.locator("#job-state")).to_have_text("工单不存在")
    expect(page.locator("#job-url")).to_contain_text("not-a-real-job")
    expect(page.locator("#job-url")).to_contain_text("未找到该任务")
