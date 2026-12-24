"""§13.1：转写规范化用例（离线）。"""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from videread.asr import load_raw_jsonl
from videread.asr.base import AsrSegment
from videread.errors import VidereadError
from videread.transcript import (
    TranscriptUnit,
    _is_cjk,
    _join_parts,
    _srt_time_to_seconds,
    build_units,
    format_time,
    load_units,
    merge_subtitles,
    parse_srt,
    subtitle_coverage,
    units_to_markdown,
    write_jsonl,
    write_markdown,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_build_units_merges_short_segments():
    segments = [
        AsrSegment(start=0.0, end=1.0, text="第一句。"),
        AsrSegment(start=1.0, end=2.0, text="第二句。"),
    ]
    units = build_units(segments, max_chars=160)
    assert len(units) == 1
    assert units[0].text == "第一句。第二句。"
    assert units[0].id == "u0001"


def test_build_units_keeps_latin_word_spacing():
    """英文分段之间不能粘成 Hello.World。"""
    units = build_units(
        [
            AsrSegment(start=0.0, end=1.0, text="Hello."),
            AsrSegment(start=1.0, end=2.0, text="World."),
        ],
        max_chars=160,
    )
    assert units[0].text == "Hello. World."


def test_merge_subtitles_keeps_latin_word_spacing(tmp_path: Path):
    srt = tmp_path / "en.srt"
    srt.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nHello.\n\n"
        "2\n00:00:01,000 --> 00:00:02,000\nWorld.\n",
        encoding="utf-8",
    )
    units = build_units([AsrSegment(start=0.0, end=2.0, text="x")])
    merged = merge_subtitles(units, srt)
    assert merged[0].text == "Hello. World."


def test_build_units_ids_are_continuous_and_unique():
    segments = [
        AsrSegment(start=i * 2.0, end=i * 2.0 + 2.0, text=f"这是第{i}段比较长的一句话。")
        for i in range(1, 12)
    ]
    units = build_units(segments, max_chars=30)
    assert len(units) > 1
    ids = [unit.id for unit in units]
    assert ids == [f"u{index:04d}" for index in range(1, len(units) + 1)]
    assert len(set(ids)) == len(ids)


def test_build_units_respects_max_chars():
    segments = [AsrSegment(start=0.0, end=300.0, text="很长的一段内容" * 12)]
    units = build_units(segments, max_chars=50)
    assert units
    assert max(len(unit.text) for unit in units) <= 50


def test_build_units_timestamps_are_monotonic():
    segments = [
        AsrSegment(start=0.0, end=60.0, text="第一段内容。" * 8),
        AsrSegment(start=60.0, end=120.0, text="第二段内容。" * 8),
        AsrSegment(start=120.0, end=180.0, text="第三段内容。" * 8),
    ]
    units = build_units(segments, max_chars=40)
    assert len(units) > 1
    for previous, current in itertools.pairwise(units):
        assert current.start >= previous.start
        assert current.end >= previous.end
    assert all(unit.end >= unit.start for unit in units)
    assert units[0].start >= 0.0 and units[-1].end <= 180.0


def test_build_units_clamps_overlapping_asr_segments():
    """ASR 分段互相重叠时，跨段钳制起点，单元时间轴不能交叠。"""
    segments = [
        AsrSegment(start=0.0, end=10.0, text="第一段内容。" * 6),
        AsrSegment(start=9.5, end=12.0, text="第二段内容。" * 3),
        AsrSegment(start=11.8, end=12.0, text="第三段内容。" * 2),
    ]

    units = build_units(segments, max_chars=20)

    for previous, current in itertools.pairwise(units):
        assert current.start >= previous.end
    assert all(unit.end >= unit.start for unit in units)


def test_parse_srt_joins_multiline_cues_with_language_aware_spacing(tmp_path: Path):
    srt = tmp_path / "multi.srt"
    srt.write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nHello\nworld\n\n"
        "2\n00:00:02,000 --> 00:00:04,000\n你好\n世界\n",
        encoding="utf-8",
    )

    cues = parse_srt(srt)

    assert cues[0][2] == "Hello world"
    assert cues[1][2] == "你好世界"


def test_load_raw_jsonl_and_merge_subtitles_keep_ids():
    segments = load_raw_jsonl(FIXTURES / "asr_sample.jsonl")
    assert len(segments) == 3

    units = build_units(segments)
    assert units

    cues = parse_srt(FIXTURES / "subtitle_sample.srt")
    assert len(cues) == 3

    merged = merge_subtitles(units, FIXTURES / "subtitle_sample.srt")
    assert [unit.id for unit in merged] == [unit.id for unit in units]
    assert all(unit.source == "subtitle" for unit in merged)


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (-5.0, "00:00"),
        (0.0, "00:00"),
        (59.4, "00:59"),
        (59.5, "01:00"),
        (3599.0, "59:59"),
        (3599.6, "1:00:00"),
        (3600.0, "1:00:00"),
        (3601.0, "1:00:01"),
        (3661.0, "1:01:01"),
        (7325.0, "2:02:05"),
    ],
)
def test_format_time_boundaries(seconds: float, expected: str):
    assert format_time(seconds) == expected


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (0x303F, False),
        (0x3040, True),
        (0x30FF, True),
        (0x3100, False),
        (0x33FF, False),
        (0x3400, True),
        (0x4DBF, True),
        (0x4DC0, False),
        (0x4DFF, False),
        (0x4E00, True),
        (0x9FFF, True),
        (0xA000, False),
        (0xABFF, False),
        (0xAC00, True),
        (0xD7AF, True),
        (0xD7B0, False),
        (0xF8FF, False),
        (0xF900, True),
        (0xFAFF, True),
        (0xFB00, False),
        (ord("A"), False),
        (ord("中"), True),
    ],
)
def test_is_cjk_range_boundaries(code: int, expected: bool):
    assert _is_cjk(chr(code)) is expected


def test_join_parts_handles_spacing_and_empty_parts():
    assert _join_parts(["Hello.", "World."]) == "Hello. World."
    assert _join_parts(["你好", "世界"]) == "你好世界"
    assert _join_parts(["你好", "world"]) == "你好world"
    assert _join_parts(["world", "你好"]) == "world你好"
    assert _join_parts(["Hello", " ", "world"]) == "Hello world"
    assert _join_parts(["", "正文", ""]) == "正文"


def test_build_units_splits_at_sentence_boundaries_and_hard_cuts():
    sentences = "这是一个很长的句子。" * 10
    units = build_units([AsrSegment(start=0.0, end=100.0, text=sentences)], max_chars=30)
    assert [len(unit.text) for unit in units] == [30, 30, 30, 10]
    assert "".join(unit.text for unit in units) == sentences

    plain_units = build_units([AsrSegment(start=0.0, end=80.0, text="甲" * 80)], max_chars=20)
    assert [len(unit.text) for unit in plain_units] == [20, 20, 20, 20]
    assert [unit.start for unit in plain_units] == [0.0, 20.0, 40.0, 60.0]
    assert plain_units[-1].end == 80.0


def test_build_units_rejects_too_small_max_chars():
    with pytest.raises(VidereadError, match="max_chars 过小"):
        build_units([], max_chars=15)


def test_build_units_capacity_spacing_and_sentence_edges():
    merged_cjk = build_units(
        [
            AsrSegment(start=0.0, end=1.0, text="甲" * 8),
            AsrSegment(start=1.0, end=2.0, text="乙" * 8),
        ],
        max_chars=16,
    )
    assert [unit.text for unit in merged_cjk] == ["甲" * 8 + "乙" * 8]

    after_flush = build_units(
        [
            AsrSegment(start=0.0, end=1.0, text="甲" * 16),
            AsrSegment(start=1.0, end=2.0, text="乙" * 8),
            AsrSegment(start=2.0, end=3.0, text="丙" * 8),
        ],
        max_chars=16,
    )
    assert [len(unit.text) for unit in after_flush] == [16, 16]

    exact_latin = build_units(
        [
            AsrSegment(start=0.0, end=1.0, text="abcdefgh"),
            AsrSegment(start=1.0, end=2.0, text="klmnopqr"),
        ],
        max_chars=17,
    )
    assert [unit.text for unit in exact_latin] == ["abcdefgh klmnopqr"]

    over_latin = build_units(
        [
            AsrSegment(start=0.0, end=1.0, text="abcdefgh"),
            AsrSegment(start=1.0, end=2.0, text="klmnopqr"),
        ],
        max_chars=16,
    )
    assert [unit.text for unit in over_latin] == ["abcdefgh", "klmnopqr"]

    reset_after_flush = build_units(
        [
            AsrSegment(start=0.0, end=1.0, text="a" * 11),
            AsrSegment(start=1.0, end=2.0, text="b" * 10),
            AsrSegment(start=2.0, end=3.0, text="c" * 10),
        ],
        max_chars=21,
    )
    assert [len(unit.text) for unit in reset_after_flush] == [11, 21]

    sentence_flush = build_units(
        [
            AsrSegment(start=0.0, end=1.0, text="一二三四五六七八九十甲。"),
            AsrSegment(start=1.0, end=2.0, text="乙"),
        ],
        max_chars=20,
    )
    assert [unit.text for unit in sentence_flush] == ["一二三四五六七八九十甲。", "乙"]

    normalized = build_units([AsrSegment(start=0.0, end=1.0, text="  Hello   \n  world  ")])
    assert normalized[0].text == "Hello world"


def test_srt_time_to_seconds_accepts_short_millis_and_rejects_malformed():
    assert _srt_time_to_seconds("00:00:01.5") == 1.5
    assert _srt_time_to_seconds("00:01:02,25") == 62.25
    assert _srt_time_to_seconds(" 01:02:03,004 ") == 3723.004
    with pytest.raises(VidereadError):
        _srt_time_to_seconds("00:00:01")


def test_parse_srt_skips_blocks_without_timestamps_or_text(tmp_path: Path):
    srt = tmp_path / "tricky.srt"
    srt.write_text(
        "no timestamp block\n\n"
        "1\n00:00:01.5 --> 00:00:02.25\n第一行\n第二行\n\n"
        "2\n00:01:02,003 --> 00:01:03,000\n\n"
        "3<br>\n01:02:03,004 --> 01:02:04,000\nHello\nWorld\n",
        encoding="utf-8",
    )

    cues = parse_srt(srt)

    assert cues == [
        (1.5, 2.25, "第一行第二行"),
        (3723.004, 3724.0, "Hello World"),
    ]


def test_subtitle_coverage_clamps_and_handles_empty(tmp_path: Path):
    srt = tmp_path / "ten.srt"
    srt.write_text(
        "1\n00:00:00,000 --> 00:00:05,000\nHi\n\n"
        "2\n00:00:05,000 --> 00:00:10,000\nThere\n",
        encoding="utf-8",
    )
    empty = tmp_path / "empty.srt"
    empty.write_text("", encoding="utf-8")

    assert subtitle_coverage(srt, 20.0) == 0.5
    assert subtitle_coverage(srt, 5.0) == 1.0
    assert subtitle_coverage(srt, 0.0) == 0.0
    assert subtitle_coverage(empty, 10.0) == 0.0


def test_merge_subtitles_threshold_and_fallback(tmp_path: Path):
    srt = tmp_path / "short.srt"
    srt.write_text(
        "1\n00:00:00,000 --> 00:00:04,000\n字幕  文本\n\n"
        "2\n00:00:04,000 --> 00:00:06,000\n后半\n",
        encoding="utf-8",
    )
    units = [
        TranscriptUnit(id="u0001", start=0.0, end=10.0, text="asr 高覆盖"),
        TranscriptUnit(id="u0002", start=0.0, end=13.0, text="asr 低覆盖"),
        TranscriptUnit(id="u0003", start=6.0, end=10.0, text="asr 无重叠"),
    ]

    merged = merge_subtitles(units, srt)

    assert merged[0] == TranscriptUnit(
        id="u0001", start=0.0, end=10.0, text="字幕 文本后半", source="subtitle"
    )
    assert merged[1] == units[1]
    assert merged[2] == units[2]
    assert all(a.id == b.id for a, b in zip(merged, units, strict=True))


def test_write_jsonl_and_load_units_roundtrip_and_error_line(tmp_path: Path):
    path = tmp_path / "nested" / "sub" / "transcript.jsonl"
    unit = TranscriptUnit(id="u0001", start=1.26, end=2.34, text="内容。", source="subtitle")
    write_jsonl([unit], path)
    expected_line = (
        '{"id": "u0001", "start": 1.3, "end": 2.3, "text": "内容。", "source": "subtitle"}\n'
    )
    raw_bytes = path.read_bytes()
    assert raw_bytes == expected_line.encode("utf-8")
    assert b"\r\n" not in raw_bytes
    assert load_units(path) == [
        TranscriptUnit(id="u0001", start=1.3, end=2.3, text="内容。", source="subtitle")
    ]

    default_source = tmp_path / "default_source.jsonl"
    default_source.write_text('\n{"id": "u0002", "start": 0, "end": 1, "text": "x"}\n\n', encoding="utf-8")
    assert load_units(default_source) == [
        TranscriptUnit(id="u0002", start=0.0, end=1.0, text="x", source="asr")
    ]

    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"id": "u0001"}\n', encoding="utf-8")
    with pytest.raises(VidereadError, match="第 1 行"):
        load_units(bad)


def test_units_to_markdown_renders_header_time_and_text():
    units = [
        TranscriptUnit(id="u0001", start=0.0, end=10.0, text="第一段"),
        TranscriptUnit(id="u0002", start=10.0, end=75.0, text="第二段", source="subtitle"),
    ]
    assert units_to_markdown(units) == (
        "## u0001 [00:00-00:10]\n第一段\n\n## u0002 [00:10-01:15]\n第二段"
    )


def test_write_markdown_creates_nested_parent_and_lf_bytes(tmp_path: Path):
    units = [TranscriptUnit(id="u0001", start=0.0, end=10.0, text="第一段")]
    path = tmp_path / "nested" / "dir" / "transcript.md"

    write_markdown(units, path)

    raw_bytes = path.read_bytes()
    assert raw_bytes == "## u0001 [00:00-00:10]\n第一段\n".encode()
    assert b"\r\n" not in raw_bytes


def test_parse_srt_handles_crlf_and_invalid_utf8(tmp_path: Path):
    crlf = tmp_path / "crlf.srt"
    crlf.write_bytes(
        b"1\r\n00:00:00,000 --> 00:00:01,000\r\nHello\r\n\r\n"
        b"2\r\n00:00:01,000 --> 00:00:02,000\r\nWorld\r\n"
    )
    assert parse_srt(crlf) == [(0.0, 1.0, "Hello"), (1.0, 2.0, "World")]

    broken = tmp_path / "broken.srt"
    broken.write_bytes(b"1\n00:00:00,000 --> 00:00:01,000\n\xffbad\n")
    cues = parse_srt(broken)
    assert len(cues) == 1
    assert cues[0][2] == "\ufffdbad"
