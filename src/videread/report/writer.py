"""逐节写作：每节一次独立调用，产物落盘便于单节重试（对应开发文档 §6.8 / §7.2）。"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from html import escape, unescape
from pathlib import Path

from ..config import Settings, get_settings
from ..errors import CancelledError, LlmError
from ..fsutil import atomic_write_text
from ..transcript import TranscriptUnit, units_to_markdown
from . import prompts
from .llm import LlmClient
from .outline import Outline, OutlineSection

_SECTION_FILE = re.compile(r"^s\d+\.html$")
_SCRIPT_OR_STYLE = re.compile(
    r"<\s*(script|style)\b[^>]*>.*?(?:<\s*/\s*\1\s*>|$)", re.IGNORECASE | re.DOTALL
)
_STRUCTURAL_TAG = re.compile(
    r"<\s*/?\s*(html|head|body)\b[^>]*>|<\s*!doctype\b[^>]*>", re.IGNORECASE
)
#: 正文里绑定转写单元的属性；写作清洗与问答引用共用同一份解析规则
SOURCE_UNITS = re.compile(r'data-source-units\s*=\s*"([^"]*)"', re.IGNORECASE)
_CODE_FENCE = re.compile(r"^\s*```[a-zA-Z]*\s*|\s*```\s*$")
# 分节片段首行的语言标记：换语言重出时据此判定旧片段失效（§ 缓存与语言绑定）
# 语言代码原样透传时可能含下划线或数字（zh_Hans / es-419）；
# 标记写入前已按 _norm_lang 归一化，这里只负责把合法代码认回来。
_LANG_MARK = re.compile(r"^<!--videread:lang=([a-z0-9_-]+)-->$")
_ANY_TAG = re.compile(r"<[^>]+>")
# 模型偶发输出的 Markdown 强调标记：模板只认 HTML，字面 `**` 会原样显示给读者
_MD_BOLD = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_MD_BOLD_UNDERSCORE = re.compile(r"__(.+?)__", re.DOTALL)
_CLASS_ATTR = re.compile(r'(\s*)class\s*=\s*"([^"]*)"', re.IGNORECASE)
# 事件属性 / javascript: 链接 / 可交互标签：模型输出可能被转写内容诱导，
# 报告与问答都在本机 localhost 同源页面里渲染，必须在写盘前剥掉。
# 清洗必须按标签解析属性，不能只用「前导空白 + onxxx=」正则：
# `<img src="x"onerror=...>`（引号后直接跟属性）与 `<svg/onload=...>`（斜杠分隔）
# 在 HTML 里都是合法属性，单次正则替换还会被 `<scr<script></script>ipt>` 重组绕过。
_EVENT_ATTR_NAME = re.compile(r"^on[a-z]+$", re.IGNORECASE)
_DANGEROUS_TAG = re.compile(
    r"<\s*/?\s*(?:iframe|object|embed|form|input|button|textarea|select|meta|link"
    r"|base|foreignobject|set|animate|animatecolor|animatemotion|animatetransform)\b[^>]*>",
    re.IGNORECASE,
)
#: 带 src / href 的媒体标签：外部地址（含协议相对 //）删除属性，保持报告自包含
_MEDIA_TAGS = frozenset({"img", "source", "video", "audio", "track", "image", "use", "feimage"})
_URL_ATTRS = frozenset(
    {"href", "xlink:href", "src", "srcset", "action", "formaction", "poster", "background", "data"}
)
_SAFE_DATA_IMAGE = re.compile(r"^data:image/(?:png|jpe?g|gif|webp);", re.IGNORECASE)
_STYLE_DANGER = ("javascript:", "vbscript:", "expression(", "url(")
# 写作规则 7「不是/并非/不在于……而是/而在于」的拆句变体实测会出现「不在…而在」，
# 单独列出（2026-11-05 消融实验：摘除规则 7-9 后模型用该变体绕开窄匹配）
FORBIDDEN_STYLE = re.compile(
    r"不是[^。？！\n]{1,30}而是"
    r"|并非[^。？！\n]{1,30}而是"
    r"|不在于[^。？！\n]{1,30}而在于"
    r"|不在[^。？！\n]{1,30}而在"
)
# 写作规则 5-6 的旁观者引导语
NARRATION_VOICE = re.compile(r"作者认为|视频中提到|他据此判断|笔者认为|我认为")

BRIEF_TARGET_MIN = 1600
BRIEF_TARGET_MAX = 2200
BRIEF_HARD_MAX = 2400
BRIEF_SECTION_MAX = 350

# zh 之外语言按「词」计数：阈值约为中文字数 ÷ 2，同一信息量档位
BRIEF_TARGET_MIN_WORDS = 800
BRIEF_TARGET_MAX_WORDS = 1100
BRIEF_HARD_MAX_WORDS = 1200
BRIEF_SECTION_MAX_WORDS = 180


def _norm_lang(lang: str) -> str:
    """归一化语言代码：zh 变体折叠为 zh，其余小写透传（落标记用）。"""
    lang = (lang or "").strip().lower()
    return "zh" if lang in {"", "zh-cn", "zh-hans"} else lang


def _is_zh(lang: str) -> bool:
    return _norm_lang(lang) == "zh"


def _brief_limits(lang: str) -> tuple[int, int, int, int]:
    """(target_min, target_max, hard_max, section_max)，zh 按字、其他按词。"""
    if _is_zh(lang):
        return BRIEF_TARGET_MIN, BRIEF_TARGET_MAX, BRIEF_HARD_MAX, BRIEF_SECTION_MAX
    return (
        BRIEF_TARGET_MIN_WORDS,
        BRIEF_TARGET_MAX_WORDS,
        BRIEF_HARD_MAX_WORDS,
        BRIEF_SECTION_MAX_WORDS,
    )


@dataclass
class BriefLengthReport:
    chars: int
    issues: list[str] = field(default_factory=list)
    over_hard: bool = False
    unit: str = "字"


def extract_text(html: str) -> str:
    """提取 HTML 文本，用于实测字数（§7.4「不能凭估计声明达标」）。"""
    return _ANY_TAG.sub("", html)


def count_text_chars(html: str) -> int:
    """去掉全部空白与标签后的字符数。"""
    return len(re.sub(r"\s+", "", extract_text(html)))


def count_text_words(html: str) -> int:
    """去标签后的空白分词数（英文等按空格分词语言的篇幅计量）。

    标签替换成空格而不是直接删除：<br> / </p> 一类标签本身承担分词职责，
    删掉会把 `hello<br>world` 粘成 `helloworld` 而少计一词。
    """
    return len(re.sub(r"<[^>]+>", " ", html).split())


def check_brief_length(html_parts: list[str], lang: str = "zh") -> BriefLengthReport:
    if _is_zh(lang):
        total = count_text_chars("".join(html_parts))
        unit = "字"
    else:
        total = count_text_words("".join(html_parts))
        unit = "词"
    target_min, target_max, hard_max, _section = _brief_limits(lang)
    issues: list[str] = []
    if total > hard_max:
        issues.append(f"Brief 正文 {total} {unit}，超过硬上限 {hard_max} {unit}")
    elif total > target_max:
        issues.append(f"Brief 正文 {total} {unit}，超出目标区间上限 {target_max} {unit}")
    elif total < target_min:
        issues.append(f"Brief 正文 {total} {unit}，低于目标区间下限 {target_min} {unit}")
    return BriefLengthReport(chars=total, issues=issues, over_hard=total > hard_max, unit=unit)


def brief_hard_max(lang: str) -> int:
    """Brief 正文硬上限：zh 按字计数，其他语言按词计数。"""
    return _brief_limits(lang)[2]


def strip_markdown_markers(html: str) -> str:
    """去掉模型偶发输出的 Markdown 强调标记，只保留文字本身。"""
    return _MD_BOLD_UNDERSCORE.sub(r"\1", _MD_BOLD.sub(r"\1", html))


def strip_unknown_classes(html: str, allowed: set[str]) -> tuple[str, list[str]]:
    """剔除模板未定义的 class，保留元素与其余 class（§6.8 / §8.2）。

    未定义的 class 不会带来任何样式，留着只会让报告看起来"用了组件"却没生效。
    """
    dropped: list[str] = []

    def _fix(match: re.Match[str]) -> str:
        kept: list[str] = []
        for name in match.group(2).split():
            if name in allowed:
                kept.append(name)
            else:
                dropped.append(name)
        if not kept:
            # 连同属性前的空白一起吞掉，避免留下 `<p >` 之类的悬空空格；
            # 也因此不再需要全局 `\s+>` 清理——那会误改正文里的字面 `>`。
            return ""
        return f'{match.group(1)}class="{" ".join(kept)}"'

    cleaned = _CLASS_ATTR.sub(_fix, html)
    return cleaned, list(dict.fromkeys(dropped))


def _normalized_url(value: str) -> str:
    """属性值解码 + 去控制字符/空白后的小写形式，用于协议判定。

    `java&#x09;script:`、`&#106;avascript:`、`java\\nscript:` 在浏览器里都会
    被解码成 `javascript:`；只在原始字符串上做前缀匹配会全部漏掉。
    """
    decoded = unescape(value)
    return re.sub(r"[\x00-\x20\x7f]+", "", decoded).lower()


def _is_dangerous_url(norm: str) -> bool:
    """规范化后的 URL 是否属于可执行脚本 / 非安全 data 协议。"""
    if norm.startswith(("javascript:", "vbscript:")):
        return True
    if norm.startswith("data:"):
        return _SAFE_DATA_IMAGE.match(norm) is None
    return False


def _is_external_url(norm: str) -> bool:
    return norm.startswith(("http://", "https://", "//"))


def _tag_end(html: str, start: int) -> int:
    """从 `<` 起找标签结束的 `>`，跳过引号内的 `>`。"""
    quote = ""
    index = start + 1
    while index < len(html):
        char = html[index]
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == ">":
            return index
        index += 1
    return -1


def _rewrite_tag(tag: str) -> tuple[str, bool, bool, bool, bool]:
    """按属性解析单个开标签，删除事件属性 / 危险 URL / 外部媒体 / 危险 style。

    返回 `(新标签, 删了事件属性, 删了危险 URL, 删了外部媒体, 删了危险 style)`。
    属性值按 HTML 规则处理引号与无引号写法，保留未删除属性的原始格式。
    """
    body = tag[1:-1]
    match = re.match(r"([A-Za-z][A-Za-z0-9:-]*)(.*)", body, re.DOTALL)
    if match is None:
        return tag, False, False, False, False
    name, rest = match.group(1), match.group(2)
    tag_name = name.lower()

    attrs: list[tuple[int, int, str, str | None]] = []
    pos = 0
    size = len(rest)
    while pos < size:
        ws_start = pos
        # `/` 在 `<svg/onload=...>` 里也是属性分隔符；但末尾的 `/` 是自闭合斜杠，留给尾部原样保留
        while pos < size and (
            rest[pos].isspace() or (rest[pos] == "/" and pos + 1 < size)
        ):
            pos += 1
        if pos >= size:
            break
        if rest[pos] in "=>":
            pos += 1
            continue
        name_start = pos
        while pos < size and not rest[pos].isspace() and rest[pos] not in "=/>":
            pos += 1
        attr_name = rest[name_start:pos]
        if not attr_name:
            pos += 1
            continue
        probe = pos
        while probe < size and rest[probe].isspace():
            probe += 1
        value: str | None = None
        end = pos
        if probe < size and rest[probe] == "=":
            probe += 1
            while probe < size and rest[probe].isspace():
                probe += 1
            if probe < size and rest[probe] in "\"'":
                quote = rest[probe]
                probe += 1
                value_start = probe
                while probe < size and rest[probe] != quote:
                    probe += 1
                value = rest[value_start:probe]
                if probe < size:
                    probe += 1
            else:
                value_start = probe
                while probe < size and not rest[probe].isspace() and rest[probe] != ">":
                    probe += 1
                value = rest[value_start:probe]
            end = probe
            pos = probe
        attrs.append((ws_start, end, attr_name, value))

    kept: list[str] = []
    last = 0
    event_removed = js_removed = external_removed = style_removed = False
    for ws_start, end, attr_name, value in attrs:
        keep = True
        attr = attr_name.lower()
        if _EVENT_ATTR_NAME.match(attr):
            keep = False
            event_removed = True
        elif attr == "style" and value is not None:
            norm_style = _normalized_url(value)
            if any(token in norm_style for token in _STYLE_DANGER):
                keep = False
                style_removed = True
        elif attr in _URL_ATTRS and value is not None:
            norm = _normalized_url(value)
            if _is_dangerous_url(norm):
                keep = False
                js_removed = True
            elif attr == "srcset":
                if (
                    "http:" in norm
                    or "https:" in norm
                    or "//" in norm
                    or "data:" in norm
                    or "javascript:" in norm
                    or "vbscript:" in norm
                ):
                    keep = False
                    external_removed = True
            elif (
                (attr in ("src", "poster", "background") and tag_name in _MEDIA_TAGS)
                or (attr in ("href", "xlink:href") and tag_name in ("image", "use", "feimage"))
            ) and _is_external_url(norm):
                keep = False
                external_removed = True
        if keep:
            kept.append(rest[last:end])
            last = end
        else:
            # 连同属性前的空白 / 斜杠分隔符一起吞掉，避免留下悬空空格
            kept.append(rest[last:ws_start])
            last = end
    kept.append(rest[last:])
    return "<" + name + "".join(kept) + ">", event_removed, js_removed, external_removed, style_removed


def _rewrite_attributes(html: str) -> tuple[str, bool, bool, bool, bool]:
    """扫描 HTML 中的所有开标签并重写属性；注释 / 闭合标签原样保留。"""
    out: list[str] = []
    event = js = external = style = False
    index = 0
    size = len(html)
    while index < size:
        if html[index] != "<":
            out.append(html[index])
            index += 1
            continue
        if html.startswith("<!--", index):
            end = html.find("-->", index + 4)
            end = size if end < 0 else end + 3
            out.append(html[index:end])
            index = end
            continue
        if index + 1 >= size or not html[index + 1].isalpha():
            # 注释 / 声明 / 闭合标签 / 文本里的裸 `<` 不重写
            out.append(html[index])
            index += 1
            continue
        end = _tag_end(html, index)
        if end < 0:
            out.append(html[index:])
            break
        new_tag, e, j, x, s = _rewrite_tag(html[index : end + 1])
        out.append(new_tag)
        event |= e
        js |= j
        external |= x
        style |= s
        index = end + 1
    return "".join(out), event, js, external, style


def sanitize_section_html(
    html: str, allowed_ids: set[str], allowed_classes: set[str] | None = None
) -> tuple[str, list[str]]:
    """清洗单节片段：剥掉代码块与结构性标签，剔除越界的 source id 与自创 class。"""
    violations: list[str] = []
    cleaned = _CODE_FENCE.sub("", html.strip())

    without_md = strip_markdown_markers(cleaned)
    if without_md != cleaned:
        violations.append("包含 Markdown 强调标记，已去除")
    cleaned = without_md

    if allowed_classes is not None:
        without_classes, dropped = strip_unknown_classes(cleaned, allowed_classes)
        if dropped:
            violations.append(f"未定义的 class 已剔除：{','.join(dropped)}")
        cleaned = without_classes

    # 单次替换可能被嵌套写法重组（`<scr<script></script>ipt>` → `<script>`），
    # 每类清理都循环到稳定为止。
    without_blocks = cleaned
    while True:
        next_blocks = _SCRIPT_OR_STYLE.sub("", without_blocks)
        if next_blocks == without_blocks:
            break
        without_blocks = next_blocks
    if without_blocks != cleaned:
        violations.append("包含 <script> / <style>，已移除")
    cleaned = without_blocks

    without_structure = cleaned
    while True:
        next_structure = _STRUCTURAL_TAG.sub("", without_structure)
        if next_structure == without_structure:
            break
        without_structure = next_structure
    if without_structure != cleaned:
        violations.append("包含 <html> / <body> / <head>，已移除")
    cleaned = without_structure

    cleaned, event_removed, js_removed, external_removed, style_removed = _rewrite_attributes(cleaned)
    if event_removed:
        violations.append("包含事件属性（on*），已移除")
    if js_removed:
        violations.append("包含 javascript: / data:text/html 链接，已移除")
    if external_removed:
        violations.append("包含外部图片 / 媒体资源，已移除")
    if style_removed:
        violations.append("包含危险 style 属性，已移除")

    without_tags = cleaned
    while True:
        next_tags = _DANGEROUS_TAG.sub("", without_tags)
        if next_tags == without_tags:
            break
        without_tags = next_tags
    if without_tags != cleaned:
        violations.append("包含 iframe / form 等可交互标签，已移除")
    cleaned = without_tags

    def _fix_attr(match: re.Match[str]) -> str:
        ids = [item.strip() for item in match.group(1).split(",") if item.strip()]
        kept = [item for item in ids if item in allowed_ids]
        dropped = [item for item in ids if item not in allowed_ids]
        if dropped:
            violations.append(f"越界 source id 已剔除：{','.join(dropped)}")
        if not kept:
            return ""
        return f'data-source-units="{",".join(kept)}"'

    cleaned = SOURCE_UNITS.sub(_fix_attr, cleaned)
    cleaned = re.sub(r"\s+data-source-units=\"\"", "", cleaned)

    # 规则 5-9 的事后检测：只报警不改写（改写无法确定性判断原意，交给规则约束与复核）
    text = _ANY_TAG.sub("", cleaned)
    style_hits = list(dict.fromkeys(FORBIDDEN_STYLE.findall(text)))
    if style_hits:
        shown = "；".join(f"「{hit}」" for hit in style_hits[:3])
        violations.append(f"疑似禁用句式：{shown}{'等' if len(style_hits) > 3 else ''}")
    voice_hits = list(dict.fromkeys(NARRATION_VOICE.findall(text)))
    if voice_hits:
        violations.append(f"疑似旁观者引导语：{'、'.join(voice_hits[:5])}")

    return cleaned.strip(), violations


def assemble_section(
    section: OutlineSection, index: int, fragment: str, *, mode: str = "standard"
) -> str:
    """把 LLM 片段与本节 `<h2>` 节标题拼装为完整一节（§8.4）。

    节标题由程序确定性生成：模板样式与 `.report-nav` 脚本都依赖 `<h2>`，
    不能交给模型自由发挥。Standard/Deep 带手写编号与右侧时间戳；
    Brief/Outline 只给纯标题（编号交给模板 CSS 计数器，正文不显示时间戳）。
    """
    heading = escape(section.heading.strip())
    if mode in ("brief", "outline"):
        title = f"<h2>{heading}</h2>"
    else:
        time_html = (
            f'<span class="section-time">{section.time_range}</span>'
            if section.time_range
            else ""
        )
        title = f'<h2><span class="num">{index}</span>{heading}{time_html}</h2>'
    body = fragment.strip()
    return f"{title}\n{body}" if body else title


def section_dir(out_dir: Path) -> Path:
    return out_dir / "sections"


def existing_sections(out_dir: Path, lang: str = "zh") -> dict[str, str]:
    """读取已完成的分节产物（单节失败可单独重试，已成功的节不重跑）。

    片段与语言绑定：落盘文件首行带 `<!--videread:lang=xx-->` 标记，与请求
    语言不符的节视为不存在——换语言重出时正文必须重写，否则会拼出英文标题
    配中文正文的报告。历史产物没有标记，只按 zh 对待。
    """
    directory = section_dir(out_dir)
    if not directory.is_dir():
        return {}
    found: dict[str, str] = {}
    for path in sorted(directory.glob("s*.html")):
        if not (_SECTION_FILE.match(path.name) and path.stat().st_size > 0):
            continue
        text = path.read_text(encoding="utf-8")
        head, _sep, tail = text.partition("\n")
        mark = _LANG_MARK.match(head.strip())
        if mark is not None:
            if mark.group(1) != lang:
                continue  # 语言不同：这一节必须按新语言重写
            text = tail  # 返回给调用方的片段不含标记行
        elif not _is_zh(lang):
            continue  # 无标记的历史产物只可能是 zh
        found[path.stem] = text
    return found


def _store_section(directory: Path, section_id: str, html: str, lang: str) -> None:
    """片段落盘：首行带语言标记，供换语言重出时判定缓存失效。"""
    atomic_write_text(
        directory / f"{section_id}.html",
        f"<!--videread:lang={lang}-->\n{html}\n",
        encoding="utf-8",
        newline="\n",
    )


def _section_units(section: OutlineSection, unit_map: dict[str, TranscriptUnit]) -> list[TranscriptUnit]:
    return [unit_map[unit_id] for unit_id in section.source_ids if unit_id in unit_map]


class _Counter:
    """并发下的完成计数：只增不减，供「第 k/n 节」进度文案使用。"""

    def __init__(self, start: int = 0) -> None:
        self._value = start
        self._lock = threading.Lock()

    def next(self) -> int:
        with self._lock:
            self._value += 1
            return self._value


def write_sections(
    outline: Outline,
    units: list[TranscriptUnit],
    *,
    mode: str = "standard",
    lang: str = "zh",
    out_dir: Path,
    client: LlmClient | None = None,
    settings: Settings | None = None,
    progress: Callable[[str], None] | None = None,
    force: bool = False,
    allowed_classes: set[str] | None = None,
    cancel_check: Callable[[], None] | None = None,
) -> list[str]:
    """逐节生成正文片段，返回按大纲顺序排好的 HTML 列表。

    各节互相独立：只读自己那节的转写单元、只写自己的 `sections/sN.html`，
    因此除缓存命中的节先按序快速处理外，其余各节用有界线程池并发调用，
    把串行的 LLM 等待时间压到最短；返回顺序始终与大纲一致。

    `cancel_check` 在每节完成后的检查点被调用（Web 控制台取消任务用）：
    抛 `CancelledError` 即终止。已收到结果的节照常落盘——钱已经花了，
    产物不该丢；未开始的节全部撤销，重跑时从断点续写。

    返回值是**已完成标题拼装**的整节 HTML（标题由 `assemble_section` 注入）。
    落盘的 `sections/sN.html` 只存 LLM 片段（首行是语言标记），标题在拼装时
    确定性生成，因此重跑只重渲染也能补齐标题，不必重新调用模型。
    """
    if not outline.sections:
        raise LlmError("大纲为空，无法逐节写作")
    settings = settings or get_settings()
    progress = progress or (lambda _msg: None)

    def _checkpoint() -> None:
        if cancel_check is not None:
            cancel_check()

    directory = section_dir(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    lang = _norm_lang(lang or getattr(outline, "lang", "") or "")
    cached = {} if force else existing_sections(out_dir, lang)
    unit_map = {unit.id: unit for unit in units}
    system = prompts.writer_system(mode, lang)
    component_list = prompts.components_for(mode)
    total = len(outline.sections)

    parts: dict[str, str] = {}
    pending: list[tuple[int, OutlineSection]] = []
    done = 0

    # 先按大纲顺序处理缓存命中的节；全部命中时不应构造 LlmClient
    for index, section in enumerate(outline.sections, start=1):
        fragment = cached.get(section.id)
        if fragment is None:
            if not _section_units(section, unit_map):
                raise LlmError(f"第 {section.id} 节没有可用的转写单元")
            pending.append((index, section))
            continue
        fragment = strip_markdown_markers(fragment)
        if allowed_classes is not None:
            fragment, dropped = strip_unknown_classes(fragment, allowed_classes)
            if dropped:
                progress(f"第 {section.id} 节：未定义的 class 已剔除：{','.join(dropped)}")
        done += 1
        progress(f"第 {done}/{total} 节命中缓存，跳过")
        parts[section.id] = assemble_section(section, index, fragment, mode=mode)

    if not pending:
        return [parts[section.id] for section in outline.sections]

    _checkpoint()  # 缓存处理期间也可能已请求取消：不再提交新的 LLM 调用
    llm = client or LlmClient(settings)
    counter = _Counter(done)

    def _generate(section: OutlineSection) -> str:
        section_units = _section_units(section, unit_map)
        user = prompts.fill(
            prompts.WRITER_USER,
            heading=section.heading,
            intent=section.intent,
            time_range=section.time_range,
            section_units_md=units_to_markdown(section_units),
            component_list=component_list,
        )
        raw = llm.complete(system=system, user=user, model=settings.llm_model_write)
        html, violations = sanitize_section_html(
            raw, set(section.source_ids), allowed_classes
        )
        for violation in violations:
            progress(f"第 {section.id} 节：{violation}")
        if mode == "brief":
            words = not _is_zh(lang)
            count = count_text_words(html) if words else count_text_chars(html)
            unit = "词" if words else "字"
            _tmin, _tmax, _hard, section_max = _brief_limits(lang)
            if count > section_max * 1.2:
                progress(f"第 {section.id} 节 {count} {unit}，明显超出 Brief 单节建议上限")
        return html

    # 单节失败不打断其他节：已成功的节照常落盘，最后统一抛出最先失败的那一节
    failures: list[tuple[int, BaseException]] = []
    cancelled: CancelledError | None = None
    workers = max(1, min(settings.llm_write_concurrency, len(pending)))
    with ThreadPoolExecutor(
        max_workers=workers, thread_name_prefix="videread-writer"
    ) as pool:
        futures = {
            pool.submit(_generate, section): (index, section)
            for index, section in pending
        }
        for future in as_completed(futures):
            index, section = futures[future]
            try:
                _checkpoint()
                html = future.result()
            except CancelledError as exc:
                cancelled = exc
                break
            except Exception as exc:  # noqa: BLE001 - 收集后统一抛出；用户中断不在此列
                failures.append((index, exc))
                continue
            _store_section(directory, section.id, html, lang)
            done = counter.next()
            progress(f"第 {done}/{total} 节完成")
            parts[section.id] = assemble_section(section, index, html, mode=mode)

    if cancelled is not None:
        # 撤销未开始的节；已经拿到结果的节照常落盘（调用已付费，产物不丢）
        for future in futures:
            future.cancel()
        for future, (index, section) in futures.items():
            if not future.done() or future.cancelled():
                continue
            if future.exception() is not None:
                continue
            html = future.result()
            _store_section(directory, section.id, html, lang)
            parts[section.id] = assemble_section(section, index, html, mode=mode)
        saved = len(parts)
        progress(f"已取消：已完成的 {saved}/{total} 节已保留，重跑将从断点续写")
        raise cancelled

    if failures:
        _index, first = min(failures, key=lambda item: item[0])
        raise first
    return [parts[section.id] for section in outline.sections]
