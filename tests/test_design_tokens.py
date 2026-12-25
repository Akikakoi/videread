"""design.md 皮肤令牌表与 base.css 实际令牌块的一致性、级联顺序检查（离线）。

design.md §1.4 规定：皮肤只换同一组 11 个纸墨令牌，文档表格必须与 CSS 令牌块
一一对应；`html[data-theme="dark"]` 块必须写在所有 `html[data-skin="…"]` 之后，
否则深色下选皮肤会把深色覆盖掉。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS_PATH = ROOT / "src/videread/web/static/editorial/css/base.css"
DESIGN_PATH = ROOT / "design.md"

_SKIN_HEADER = re.compile(r"^\|\s*(.+?)\s*\|\s*`([a-z]+)`\s*\|(.+)\|\s*$")
_HEX = re.compile(r"`(#[0-9A-Fa-f]{6})`")
_VAR = re.compile(r"--([a-z-]+)\s*:\s*([^;}]+)")


def _css_blocks() -> dict[str, tuple[int, dict[str, str]]]:
    text = CSS_PATH.read_text(encoding="utf-8")
    blocks: dict[str, tuple[int, dict[str, str]]] = {}
    pattern = re.compile(
        r'^(?P<sel>:root, html\[data-skin="(?P<morning>[a-z]+)"\]|html\[data-skin="(?P<skin>[a-z]+)"\]|html\[data-theme="dark"\])'
        r'[^{]*\{(?P<body>.*?)\}',
        re.MULTILINE | re.DOTALL,
    )
    for m in pattern.finditer(text):
        key = m.group("morning") or m.group("skin") or "dark"
        tokens = {k: v.strip() for k, v in _VAR.findall(m.group("body"))}
        blocks[key] = (m.start(), tokens)
    return blocks


def expected_skin_tokens() -> dict[str, dict[str, str]]:
    """公开给浏览器 E2E 复用：{skin: {令牌名: hex}}，唯一来源为 design.md 表格。"""
    keys = (
        "paper", "paper-deep", "ink", "muted", "faint",
        "lead", "soft", "body", "hairline", "accent", "ok",
    )
    return {skin: dict(zip(keys, hexes, strict=True)) for skin, hexes in _design_doc_rows().items()}


def _design_doc_rows() -> dict[str, list[str]]:
    """返回 {skin_key: 11 个令牌值}，按表格列顺序对齐 11 个令牌名。"""
    keys = (
        "paper", "paper-deep", "ink", "muted", "faint",
        "lead", "soft", "body", "hairline", "accent", "ok",
    )
    result: dict[str, list[str]] = {}
    for line in DESIGN_PATH.read_text(encoding="utf-8").splitlines():
        m = _SKIN_HEADER.match(line)
        if not m:
            continue
        cols = [c.strip() for c in line.strip().strip("|").split("|")]
        ordered_hex: list[str] = []
        for c in cols[2:]:
            ordered_hex.extend(h.lower() for h in _HEX.findall(c))
        assert len(ordered_hex) == len(keys), f"皮肤 {m.group(2)} 的令牌列数不对：{ordered_hex}"
        result[m.group(2)] = ordered_hex
    return result


def test_design_doc_table_has_exactly_the_five_skins():
    rows = _design_doc_rows()
    assert set(rows) == {"morning", "cobalt", "moss", "kraft", "plum"}


def test_css_skin_tokens_match_design_doc_exactly():
    blocks = _css_blocks()
    expected_order = (
        "paper", "paper-deep", "ink", "muted", "faint",
        "lead", "soft", "body", "hairline", "accent", "ok",
    )
    for skin, hexes in _design_doc_rows().items():
        assert skin in blocks, f"base.css 缺少皮肤 {skin}"
        tokens = blocks[skin][1]
        assert tuple(k for k in expected_order if k in tokens) == expected_order
        assert set(tokens) == set(expected_order), f"{skin} 令牌集合与 11 令牌规范不符"
        assert [tokens[k].lower() for k in expected_order] == [h.lower() for h in hexes], (
            f"{skin} 的 base.css 与 design.md 色值不一致"
        )


def test_dark_tokens_match_design_doc_and_override_every_skin_in_cascade():
    blocks = _css_blocks()
    assert "dark" in blocks
    dark_pos, dark_tokens = blocks["dark"]
    for skin in ("morning", "cobalt", "moss", "kraft", "plum"):
        pos, tokens = blocks[skin]
        assert dark_pos > pos, f"深色令牌块必须排在 {skin} 之后才能靠源序覆盖"
        assert set(dark_tokens) == set(tokens), f"深色与 {skin} 令牌键集合不一致"

    # 对照 design.md §1.2 深色表（键名 -> 单个色值）
    text = DESIGN_PATH.read_text(encoding="utf-8")
    section = text.split("### 1.2 深色主题", 1)[1].split("### 1.3", 1)[0]
    doc_dark = {}
    for line in section.splitlines():
        if line.startswith("| `--"):
            key, val = line.split("|")[1:3]
            hex_match = _HEX.search(val)
            assert hex_match is not None, f"深色表行缺少色值：{line}"
            doc_dark[key.strip().strip("`").lstrip("-")] = hex_match.group(1).lower()
    assert {k: v.lower() for k, v in dark_tokens.items()} == doc_dark
