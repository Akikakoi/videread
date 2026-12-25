"""皮肤令牌、WCAG 对比度、深色覆盖与移动端版式的真实浏览器检查（E2E）。

期望值直接取自 design.md §1.4 表格（经 tests.test_design_tokens 解析），
不在测试里另抄一份硬编码色板，避免文档与 CSS 同步漂移。
"""

from __future__ import annotations

import pytest

from tests.e2e.helpers import RUN_ID, LiveServer
from tests.test_design_tokens import expected_skin_tokens

pytestmark = pytest.mark.e2e

_TOKENS_JS = """() => {
    const cs = getComputedStyle(document.documentElement);
    const keys = ['paper','paper-deep','ink','muted','faint','lead','soft','body','hairline','accent','ok'];
    const out = {};
    for (const k of keys) out[k] = cs.getPropertyValue('--' + k).trim().toLowerCase();
    return out;
}"""


def _luminance(hex_color: str) -> float:
    rgb = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a: str, b: str) -> float:
    l1, l2 = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


def _pick_skin(page, skin: str) -> None:
    page.click("#skin-toggle")
    page.click(f'#skin-pick .skin-opt[data-skin="{skin}"]')


def _switch_theme_until(page, target: str) -> None:
    for _ in range(4):
        current = page.evaluate("document.documentElement.dataset.theme")
        if current == target:
            return
        page.click("#theme-toggle")
    raise AssertionError(f"切换主题未到达 {target}，当前为 {current}")


@pytest.mark.parametrize("skin", ["morning", "cobalt", "moss", "kraft", "plum"])
def test_skin_picker_applies_design_tokens_and_meets_aa_contrast(skin: str, page, live_server: LiveServer):
    expected = expected_skin_tokens()[skin]
    page.goto(live_server.base_url + "/editorial")

    _pick_skin(page, skin)
    assert page.evaluate("localStorage.getItem('videread.skin')") == skin
    assert page.evaluate("document.documentElement.dataset.skin") == skin

    tokens = page.evaluate(_TOKENS_JS)
    assert tokens == {k: v.lower() for k, v in expected.items()}

    # WCAG AA：正文/导语/次级文字/说明文字在纸色背景上对比度至少 4.5
    for fg_key in ("ink", "body", "soft", "muted"):
        ratio = _contrast(tokens[fg_key], tokens["paper"])
        assert ratio >= 4.5, f"皮肤 {skin} 的 --{fg_key} 对比度不足：{ratio:.2f}"


def test_dark_theme_overrides_selected_skin_and_restores_on_light(page, live_server: LiveServer):
    skins = expected_skin_tokens()
    # 阅读页同时具备 #theme-toggle 与 #skin-toggle（首页页头只有皮肤开关）
    page.goto(live_server.base_url + f"/read/{RUN_ID}")

    _pick_skin(page, "cobalt")
    _switch_theme_until(page, "dark")
    assert page.evaluate("document.documentElement.dataset.skin") == "cobalt"

    dark_tokens = page.evaluate(_TOKENS_JS)
    assert dark_tokens["paper"] == "#14120e"
    assert dark_tokens["ink"] == "#ede6d6"

    _switch_theme_until(page, "light")
    restored = page.evaluate(_TOKENS_JS)
    assert restored == {k: v.lower() for k, v in skins["cobalt"].items()}


def test_skin_persists_across_pages_and_mobile_has_no_horizontal_overflow(page, live_server: LiveServer):
    skins = expected_skin_tokens()
    page.set_viewport_size({"width": 375, "height": 812})
    page.goto(live_server.base_url + "/editorial")
    _pick_skin(page, "kraft")

    urls = [
        live_server.base_url + "/editorial",
        live_server.base_url + f"/read/{RUN_ID}",
        live_server.base_url + "/editorial/job/nonexistent",
    ]
    for url in urls:
        page.goto(url)
        page.wait_for_selector("#skin-toggle")
        # 首绘内联脚本已写入 data-skin，无需手动切换
        assert page.evaluate("document.documentElement.dataset.skin") == "kraft"
        assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--paper').trim().toLowerCase()") == skins["kraft"]["paper"].lower()
        metrics = page.evaluate(
            "() => ({sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth})"
        )
        assert metrics["sw"] <= metrics["cw"] + 1, f"375px 视口出现横向溢出：{url} {metrics}"
