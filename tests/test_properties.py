"""属性测试（Hypothesis）：时间戳解析、转写切分与 HTML 清洗的不变量。"""

from __future__ import annotations

import re
import tempfile
from html.parser import HTMLParser
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from videread.asr.base import AsrSegment
from videread.report import writer
from videread.transcript import (
    TranscriptUnit,
    _srt_time_to_seconds,
    build_units,
    load_units,
    parse_srt,
    write_jsonl,
)

_TEXT_ALPHABET = st.sampled_from(
    [*"正文内容测试一二三，。！？；：、", "Hello", "world", ", ", " ", "的", "a"]
)
_CUE_TEXT = (
    st.lists(st.sampled_from([*"正文内容HelloWorld，。", " ", "abc"]), min_size=1, max_size=12)
    .map(lambda parts: "".join(parts).strip() or "正文")
)


@settings(max_examples=80, deadline=None)
@given(
    hours=st.integers(0, 999),
    minutes=st.integers(0, 59),
    seconds=st.integers(0, 59),
    millis=st.integers(0, 999),
    sep=st.sampled_from([",", "."]),
)
def test_srt_timestamp_parses_to_exact_seconds(
    hours: int, minutes: int, seconds: int, millis: int, sep: str
) -> None:
    raw = f"{hours:02d}:{minutes:02d}:{seconds:02d}{sep}{millis:03d}"
    expected = hours * 3600 + minutes * 60 + seconds + millis / 1000
    assert abs(_srt_time_to_seconds(raw) - expected) < 1e-9


@settings(max_examples=30, deadline=None)
@given(
    cues=st.lists(
        st.tuples(
            st.integers(0, 99),
            st.integers(0, 59),
            st.integers(0, 59),
            st.integers(0, 999),
            st.integers(0, 99),
            st.integers(0, 59),
            st.integers(0, 59),
            st.integers(0, 999),
            st.sampled_from([",", "."]),
            _CUE_TEXT,
        ),
        min_size=1,
        max_size=5,
    )
)
def test_parse_srt_roundtrips_generated_subtitles(
    cues: list[tuple[int, int, int, int, int, int, int, int, str, str]],
) -> None:
    blocks: list[str] = []
    expected: list[tuple[float, float, str]] = []
    for index, (h1, m1, s1, ms1, h2, m2, s2, ms2, sep, text) in enumerate(cues, 1):
        start = h1 * 3600 + m1 * 60 + s1 + ms1 / 1000
        end = h2 * 3600 + m2 * 60 + s2 + ms2 / 1000
        blocks.append(
            f"{index}\n"
            f"{h1:02d}:{m1:02d}:{s1:02d}{sep}{ms1:03d} --> "
            f"{h2:02d}:{m2:02d}:{s2:02d}{sep}{ms2:03d}\n{text}"
        )
        expected.append((start, end, text.strip()))

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "generated.srt"
        path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
        parsed = parse_srt(path)

    assert len(parsed) == len(expected)
    for (got_start, got_end, got_text), (want_start, want_end, want_text) in zip(
        parsed, expected, strict=True
    ):
        assert abs(got_start - want_start) < 1e-9
        assert abs(got_end - want_end) < 1e-9
        assert got_text == want_text


@settings(max_examples=60, deadline=None)
@given(
    units=st.lists(
        st.builds(
            TranscriptUnit,
            id=st.from_regex(r"u[0-9]{4}\Z", fullmatch=True),
            start=st.floats(0, 10_000, allow_nan=False, allow_infinity=False),
            end=st.floats(0, 10_000, allow_nan=False, allow_infinity=False),
            text=st.text(max_size=120),
            source=st.sampled_from(["asr", "subtitle"]),
        ),
        max_size=8,
    )
)
def test_jsonl_roundtrip_preserves_units(units: list[TranscriptUnit]) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "transcript.jsonl"
        write_jsonl(units, path)
        loaded = load_units(path)
    assert len(loaded) == len(units)
    for original, restored in zip(units, loaded, strict=True):
        assert restored.id == original.id
        assert restored.text == original.text
        assert restored.source == original.source
        assert restored.start == round(original.start, 1)
        assert restored.end == round(original.end, 1)


@st.composite
def _segment_streams(draw: st.DrawFn) -> tuple[list[AsrSegment], int]:
    max_chars = draw(st.integers(16, 60))
    count = draw(st.integers(0, 6))
    clock = 0.0
    segments: list[AsrSegment] = []
    for _ in range(count):
        start = max(0.0, clock + draw(st.floats(-5, 20, allow_nan=False, allow_infinity=False)))
        end = start + draw(st.floats(0, 20, allow_nan=False, allow_infinity=False))
        text = draw(st.lists(_TEXT_ALPHABET, max_size=max_chars * 2).map("".join))
        segments.append(AsrSegment(start=start, end=end, text=text))
        clock = start
    return segments, max_chars


@settings(max_examples=80, deadline=None)
@given(_segment_streams())
def test_build_units_preserves_content_and_invariants(
    data: tuple[list[AsrSegment], int],
) -> None:
    segments, max_chars = data
    units = build_units(segments, max_chars=max_chars)

    assert [unit.id for unit in units] == [f"u{i:04d}" for i in range(1, len(units) + 1)]
    for index, unit in enumerate(units):
        assert unit.text
        assert len(unit.text) <= max_chars
        assert 0.0 <= unit.start <= unit.end
        if index:
            previous = units[index - 1]
            assert unit.start >= previous.end
            assert unit.end >= previous.end

    # 切分只允许插入空格或调整空白，不丢任何非空白字符
    source_chars = re.sub(r"\s+", "", "".join(segment.text for segment in segments))
    output_chars = re.sub(r"\s+", "", "".join(unit.text for unit in units))
    assert output_chars == source_chars


_DANGEROUS_FRAGMENTS = st.sampled_from(
    [
        "<script>alert(1)</script>",
        "<style>body{}</style>",
        "<iframe src=x></iframe>",
        "<form action=x></form>",
        "<object data=x></object>",
        "<embed src=x>",
        "<meta http-equiv=refresh>",
        "<input name=x>",
        '<img src=x onerror="alert(1)">',
        "<div onclick=alert(1)>x</div>",
        '<a href="javascript:alert(1)">link</a>',
        '<a href="data:text/html,<script>alert(1)</script>">x</a>',
        "<html><body>",
    ]
)
_BENIGN_TEXT = st.lists(
    st.sampled_from([*"正文内容，。", "callout", " ", "abc", "XYZ"]), max_size=12
).map("".join)


@st.composite
def _model_fragments(draw: st.DrawFn) -> tuple[str, set[str]]:
    ids = draw(
        st.lists(
            st.sampled_from(["u0001", "u0002", "u0003", "u9999"]),
            max_size=4,
            unique=True,
        )
    )
    allowed = {"u0001", "u0003"} if draw(st.booleans()) else {"u0001", "u0002"}
    pieces = [draw(_BENIGN_TEXT)]
    for _ in range(draw(st.integers(1, 4))):
        pieces.append(draw(_DANGEROUS_FRAGMENTS))
        if ids:
            attr_ids = draw(
                st.lists(st.sampled_from(ids), min_size=1, max_size=3)
            )
            klass = draw(st.sampled_from(["", ' class="callout"', ' class="callout bogus"']))
            pieces.append(
                f'<div{klass} data-source-units="{",".join(attr_ids)}">{draw(_BENIGN_TEXT)}</div>'
            )
    pieces.append(draw(_BENIGN_TEXT))
    draw(st.randoms()).shuffle(pieces)
    return "".join(pieces), allowed


@settings(max_examples=80, deadline=None)
@given(_model_fragments())
def test_sanitize_strips_dangerous_html_and_is_idempotent(
    data: tuple[str, set[str]],
) -> None:
    raw, allowed_ids = data
    cleaned, _violations = writer.sanitize_section_html(
        raw, allowed_ids, {"callout", "keyline"}
    )
    lowered = cleaned.lower()

    for marker in (
        "<script",
        "<style",
        "<iframe",
        "<form",
        "<object",
        "<embed",
        "<meta",
        "<input",
        "<link",
        "javascript:",
        "data:text/html",
    ):
        assert marker not in lowered
    assert not re.search(r"\son[a-z]+\s*=", lowered)

    for attr in writer.SOURCE_UNITS.findall(cleaned):
        assert all(token.strip() in allowed_ids for token in attr.split(","))

    for klass in re.findall(r'class\s*=\s*"([^"]*)"', cleaned, re.IGNORECASE):
        assert set(klass.split()) <= {"callout", "keyline"}

    again, _ = writer.sanitize_section_html(cleaned, allowed_ids, {"callout", "keyline"})
    assert again == cleaned


# ------------------------------------------------------------------ XSS 模糊测试

_FORBIDDEN_TAGS = frozenset({
    "script", "iframe", "object", "embed", "form", "input", "button",
    "textarea", "select", "meta", "link", "base", "foreignobject",
    "set", "animate", "animatecolor", "animatemotion", "animatetransform",
})

# 经典黑名单绕过 / 解析器差异 / 实体与控制字符混淆向量
_SEED_VECTORS = (
    '<img src=x onerror=alert(1)>',
    '<img src="x"onerror=alert(1)>',
    "<img src='x' onerror='alert(1)' />",
    "<img/src=x/onerror=alert(1)>",
    '<svg/onload=alert(1)>',
    '<svg onload="alert(1)"></svg>',
    '<a href="javascript:alert(1)">click</a>',
    '<a href="java&#x09;script:alert(1)">x</a>',
    '<a href="&#106;avascript:alert(1)">x</a>',
    '<a href="&#x6a;&#x61;&#x76;&#x61;&#x73;&#x63;&#x72;&#x69;&#x70;&#x74;&#x3a;alert(1)">x</a>',
    '<a href="\x01\x02javascript:alert(1)">x</a>',
    '<a href="data:text/html,<script>alert(1)</script>">x</a>',
    '<scr<script></script>ipt>alert(1)</script>',
    '<img src=x onerror="alert(1)" alt="ok">',
    '<div style="background-image:url(javascript:alert(1))">x</div>',
    '<div style="width:expression(alert(1))">x</div>',
    '<iframe src="https://evil.example/x"></iframe>',
    '<base href="//evil.example/">',
    '<form action="javascript:alert(1)"><button>go</button></form>',
    '<object data="https://evil.example/x.swf"></object>',
    '<svg><foreignObject><iframe srcdoc="<script>alert(1)</script>"></iframe></foreignObject></svg>',
    '<svg><set attributeName="onload" to="alert(1)"/></svg>',
    '<img src="https://evil.example/track.png" alt="cover">',
    '<img src="//evil.example/proto.png">',
)


def _mix_case(text: str, bits: list[bool]) -> str:
    it = iter(bits)
    return "".join(ch.upper() if next(it, False) else ch.lower() for ch in text)


def _entity_encode(value: str, indices: list[int]) -> str:
    if not value:
        return value
    chars = list(value)
    for pos in sorted({idx % len(chars) for idx in indices}, reverse=True):
        chars[pos] = f"&#{ord(chars[pos])};"
    return "".join(chars)


@st.composite
def _mutated_xss_fragments(draw: st.DrawFn) -> str:
    base = draw(st.sampled_from(_SEED_VECTORS))
    variant = draw(st.integers(0, 5))
    text = base
    if variant in (1, 3, 5):
        letters = [i for i, ch in enumerate(text) if ch.isalpha()]
        pick = draw(st.lists(st.integers(0, max(0, len(letters) - 1)), max_size=18))
        chosen = {letters[i % len(letters)] for i in pick} if letters else set()
        text = "".join(ch.upper() if i in chosen else ch for i, ch in enumerate(text))
    if variant in (2, 5):
        # 在 < 与标签名之间、或标签内部插入 HTML 允许的空白
        text = text.replace("<", draw(st.sampled_from(["<", "< ", "<\t", "<\n"])), 1)
        text = text.replace("=", draw(st.sampled_from(["=", " = ", "\t=\n", "=\r"])), 1)
    if variant in (3, 4):
        # 把标签名拆开重组（经典 parser differential 手法）
        tag_inject = draw(st.sampled_from(["</x>", "<script></script>", "<x>", "\x00"]))
        text = text.replace("script", "scr" + tag_inject + "ipt")
        text = text.replace("iframe", "ifr" + tag_inject + "ame")
        text = text.replace("img", "im" + tag_inject + "g")
    if variant in (4, 5):
        # 实体编码属性值里的任意位置字符
        m = re.search(r'="([^"]+)"', text)
        if m:
            val = m.group(1)
            idxs = draw(st.lists(st.integers(0, max(0, len(val) - 1)), min_size=1, max_size=6))
            encoded = _entity_encode(val, idxs)
            text = text[: m.start(1)] + encoded + text[m.end(1) :]
    wrapper = draw(st.sampled_from(["", "<p>", '<div class="callout">', "<span>"]))
    closer = {"": "", "<p>": "</p>", '<div class="callout">': "</div>", "<span>": "</span>"}[wrapper]
    return f"{wrapper}<div data-source-units=\"u0001\">前置正文</div>{text}{closer}"


class _HtmlSafetyAudit(HTMLParser):
    """独立于清洗器正则的浏览器语义审计器：解析最终 HTML 并查危险标签/属性。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.issues: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._check(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._check(tag, attrs)

    def _check(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = tag.lower()
        if name in _FORBIDDEN_TAGS:
            self.issues.append(f"残留危险标签 <{name}>")
        for key, value in attrs:
            kl = key.lower()
            if kl.startswith("on"):
                self.issues.append(f"残留事件属性 {kl}")
            # convert_charrefs=True 已完成一次 HTML 实体解码（与浏览器一致），不能重复 unescape
            norm = re.sub(r"[\s\x00-\x20]+", "", (value or "")).lower()
            if kl in {"href", "src", "action", "formaction", "xlink:href"} and norm.startswith(
                ("javascript:", "vbscript:", "data:text/html")
            ):
                self.issues.append(f"残留危险链接 {kl}={norm[:30]}")
            if kl == "style" and any(bad in norm for bad in ("javascript:", "vbscript:", "expression(")):
                self.issues.append(f"残留危险 style={norm[:40]}")
            raw_val = (value or "").strip().lower()
            if (
                name in {"img", "source", "video", "audio", "track", "image", "use", "feimage"}
                and kl in {"src", "srcset", "href"}
                and raw_val.startswith(("http://", "https://", "//"))
            ):
                self.issues.append(f"残留外链媒体 {name}[{kl}]={raw_val[:40]}")


@settings(max_examples=300, deadline=None)
@given(_mutated_xss_fragments(), st.randoms())
def test_fuzz_mutated_xss_vectors_neutralized_and_idempotent(raw: str, _rnd) -> None:
    cleaned, _ = writer.sanitize_section_html(raw, {"u0001"}, {"callout", "keyline"})

    audit = _HtmlSafetyAudit()
    audit.feed(cleaned)
    audit.close()
    assert not audit.issues, f"清洗后可执行内容未除净 {audit.issues}：\n原输入: {raw!r}\n清洗后: {cleaned!r}"

    # 幂等性：再清洗一次不应继续改变结果（防止「洗一次又拼出新危险结构」）
    again, _ = writer.sanitize_section_html(cleaned, {"u0001"}, {"callout", "keyline"})
    assert again == cleaned, f"清洗不幂等：\n一次: {cleaned!r}\n二次: {again!r}"
