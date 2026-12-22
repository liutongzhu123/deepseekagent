"""Deterministic report format/integrity checks (stage A).

Read-only; return ``skip`` with a reason when data is insufficient.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from fractions import Fraction

from .docx_parser import ReportData, _expand_table
from .format_checks._shared import (
    _NA_VALUES,
    _TOC_LEADER,
    _conclusion_text,
    _finding,
    _is_judgment_na,
    _norm_cell,
    _result_judgments,
    _toc_like,
)
from .format_checks.bookmarks import r13_bookmarks
from .format_checks.empty_cells import _REQUIRED_LABELS, _TODO_VALUES, _cell_issue, r14_empty_cells
from .format_checks.pages import (
    _BAD_CATEGORIES,
    _MOJIBAKE,
    _PAGE_TEXT_MIN,
    _garbled,
    _page_problems,
    r12_pages,
)
from .format_checks.numbering import (
    _JUDGMENT_WORDS,
    _PAREN_RE,
    _SECTION_RE,
    _SINGLE_RE,
    _heading_ok,
    _numbered_items,
    _sequence_problems,
    r15_numbering,
)
from .format_checks.units import _UNIT_CANONICAL, _UNIT_TOKEN, _UNIT_UNITS, _unit_issue, r16_units
from .format_checks.fonts import _COVER_LABELS, _NOTE_PREFIXES, _body_start, _cover_like, r17_fonts
from .format_checks.registry import FORMAT_CHECKS

FORMAT_RULES: tuple[tuple[str, str, str], ...] = (
    ("R12", "空白页/窜页/乱码", "页级文本密度+图片覆盖率判空白页；页脚页码断档判窜页；不可打印字符判乱码"),
    ("R13", "书签完整性", "书签开始/结束配对；目录超链接与 REF/PAGEREF 域指向的书签必须存在"),
    ("R14", "空缺项未填写", "表格必填项空值或占位符（___/XX）视为漏填；明确杠掉（/、—、不适用）视为合理留空"),
    ("R15", "章节/项目编号", "章节号（1、2；5.1、5.2）与项目编号序列检测断档与重复"),
    ("R16", "计量单位规范", "数值后的单位按白名单与大小写规则校验（MPa/kPa/℃/N·m 等）"),
    ("R17", "字体字号一致", "段落级字体/字号统计，找出偏离正文主体的段落并报出字体、字号与段落位置"),
    ("R18", "目录页码一致", "目录条目页码与正文标题所在页码比对，报出不一致的标题与两处页码"),
)

_TOC_PAGE_MARK = re.compile(r"第\s*(\d+)\s*页")
_TOC_TITLE_MAX = 60
_TOC_TRANSLATE = str.maketrans("：．（）", ".:()")


def _toc_norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "").translate(_TOC_TRANSLATE).strip(" .:：")


def _toc_page_mark(line: str) -> int | None:
    """Printed page number on a footer/header line; plain "详见第 3 页" is ignored."""
    match = _TOC_PAGE_MARK.search(line or "")
    if not match:
        return None
    compact = re.sub(r"\s+", "", line)
    return int(match.group(1)) if "共" in compact or re.fullmatch(r"第\d+页", compact) else None


def _toc_line_pages(data: ReportData) -> list[list[int | None]]:
    numbers = list(data.page_numbers or [])
    fallback = numbers if len(numbers) == len(data.pages) and all(
        later > earlier for earlier, later in zip(numbers, numbers[1:])
    ) else []
    pages: list[list[int | None]] = []
    for index, page in enumerate(data.pages):
        lines = page.get("lines") or []
        marks = {position: number for position, line in enumerate(lines) if (number := _toc_page_mark(line))}
        if not marks:
            pages.append([fallback[index] if fallback else None] * len(lines))
        elif len(set(marks.values())) == 1:
            pages.append([next(iter(marks.values()))] * len(lines))
        else:  # one rendered page holding several printed pages (real drafts)
            current: int | None = None
            row: list[int | None] = []
            for position in range(len(lines)):
                current = marks.get(position, current)
                row.append(current)
            pages.append(row)
    return pages


def _toc_candidates(data: ReportData) -> list[tuple[str, int | None]]:
    line_pages = _toc_line_pages(data)
    candidates: list[tuple[str, int | None]] = []
    for page_index, page in enumerate(data.pages):
        for position, line in enumerate(page.get("lines") or []):
            text = _toc_norm(line)
            if not text or len(text) > _TOC_TITLE_MAX or _toc_like(line) or _toc_page_mark(line):
                continue
            if "报告编号" in text or text in {"目录", "检验报告"} or text.startswith("----"):
                continue
            candidates.append((text, line_pages[page_index][position]))
    return candidates


def _toc_actual_page(title: str, candidates: list[tuple[str, int | None]]) -> int | None:
    if len(title) < 2:
        return None
    for text, page in candidates:
        if page is not None and text == title:
            return page
    if len(title) >= 4:
        for text, page in candidates:
            if page is not None and (text.startswith(title) or title in text):
                return page
    return None


def r18_toc_pages(data: ReportData):
    # F1 无目录 -> skip；F2 无分页/页码标记 -> skip；F3 标题未定位只降覆盖不误报；
    # F4 同名标题取首个；F5 页码不一致 -> fail 并给标题+两处页码；
    # F6 一页合并多个打印页按页内标记顺序归属；F7 单标记整页归属；
    # F8 全半角空格/冒号差异归一化后比对；F9 目录标题被合并/带引导线时未定位跳过。
    title = "目录页码一致"
    if not data.toc_entries:
        return _finding("R18", title, "skip", "info", "未识别到目录条目，无法比对目录页码")
    candidates = _toc_candidates(data)
    if not candidates or all(page is None for _, page in candidates):
        return _finding("R18", title, "skip", "info", "未识别到可用的正文页码（缺分页或“第 N 页”标记），无法定位目录条目")
    problems: list[str] = []
    missing: list[str] = []
    located = 0
    first_page = 1
    for entry in data.toc_entries:
        entry_title = str(entry.get("title") or "").strip()
        actual = _toc_actual_page(_toc_norm(entry_title), candidates)
        if actual is None:
            missing.append(entry_title)
            continue
        located += 1
        declared = int(entry.get("page") or 0)
        if actual != declared:
            if not problems:
                first_page = actual
            problems.append(f"「{entry_title}」目录第 {declared} 页、正文第 {actual} 页")
    evidence = f"目录={len(data.toc_entries)}; 可定位={located}; 不一致={len(problems)}; 未定位={len(missing)}"
    if problems:
        return _finding(
            "R18", title, "fail", "medium",
            f"目录页码与正文不一致 {len(problems)} 处：" + "；".join(problems[:6]),
            evidence,
            "在 Word 中更新目录域（只更新页码），或按正文实际页码修正目录",
            page=first_page, section="目录/正文页码",
            cell="、".join(item.split("」")[0].lstrip("「") for item in problems[:6])[:80],
        )
    if not located:
        return _finding("R18", title, "skip", "info", f"目录 {len(data.toc_entries)} 条在正文中均未定位到对应标题，无法比对目录页码")
    return _finding(
        "R18", title, "pass", "info",
        f"目录 {len(data.toc_entries)} 条中 {located} 条可定位，页码与正文一致",
        evidence, section="目录/正文页码", cell="页码",
    )


# --- R22: 检测依据标准年代号 ------------------------------------------------
# Failure branches (each covered in p0/tests/test_format_standard_years.py):
# F1 检验依据为空 -> skip, never pass.
# F2 检验依据里没有标准号 -> skip (nothing to judge), never fail.
# F3 标准号带具体年代号 -> pass.
# F4 标准号缺年代号 -> fail，逐条列出缺失的标准号。
# F5 年代号位数不是 4 位（ASTM 允许 2 位）-> fail 格式不合法。
# F6 年代号不在 1900–2099 -> fail 格式不合法。
# F7 标准号前缀后直接跟字母（如 GBT 1037）-> fail 格式不合法。
# F8 多个标准号混合（合法/缺年代号/格式错）-> 只报问题项，计数准确。
# F9 同一标准号重复出现 -> 只报一次。
# F10 只检查检验依据字段（含“检验依据：”行与标题下一行回退），不扫正文其他引用；F11 名称/方案号/限值数字不误识别为标准号。
# F12 企业标准 Q/ 组织代号后隔空格、编号以字母开头（Q/JLY J7110109C）-> 识别并判缺年代号，不能 skip。
# F13 冒号只在紧跟数字时并进标准号（2021:2015 保留；2021：说明文字 或 结尾冒号 断掉），
#     否则合法标准号后接冒号会被误判格式不合法；Q/ 企业标准编号末尾的 :YYYY 同理。
# F14 「Q/」与组织代号之间也可能隔空格（Q/ BYDQ-A1901.404），先归一，不能当成没有标准号。
#     NFKC 已把全角空格折成 ASCII 空格，多个空格/制表符在这里一并吸收。
_BASIS_LABELS = ("检验依据", "检测依据")
_STD_DASHES = str.maketrans({
    "–": "-", "—": "-", "−": "-", "－": "-", "―": "-",
    "‐": "-", "‑": "-", "‒": "-", "⁃": "-", "﹘": "-",
    "⸺": "-", "⸻": "-",
})
_STD_TOKEN_TAIL = r"(?:[A-Za-z0-9.\-]|:(?=\d))*"
_STD_QT_RE = re.compile(
    r"(?<![A-Za-z0-9/])(?P<kind>Q|T)/[ \t]*[A-Za-z][A-Za-z0-9]*(?:[.\-][A-Za-z0-9]+)*"
    r"(?:[ \t]*(?:[A-Z]+)?\d" + _STD_TOKEN_TAIL + r")?"
    r"(?:(?<!-\d{4})(?<=\d):\d{4})?"
)
_STD_GENERAL_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?P<prefix>GB/T|GB/Z|GBJ|GBZ|GJB|GB|DB\d{2}(?:/[TZ])?"
    r"|[A-Z]{2,3}/[TZ]"
    r"|(?:ISO|IEC|EN|DIN|JIS|ASTM|SAE|ANSI|UL|CSA|FMVSS|ECE|UN)(?![A-Za-z]))"
    r"[ \t]*(?P<body>[A-Za-z]{0,3}[ \t]?\d" + _STD_TOKEN_TAIL + r")"
)


def _norm_standard_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").translate(_STD_DASHES)


def _basis_text(data: ReportData) -> str:
    basis = (data.basis or "").strip()
    if basis:
        return basis
    paragraphs = [line.strip() for line in data.paragraphs if line and line.strip()]
    for index, line in enumerate(paragraphs):
        for label in _BASIS_LABELS:
            match = re.match(rf"^{label}\s*[:：]\s*(\S.*)$", line)
            if match:
                return match.group(1).strip()
        if line in _BASIS_LABELS and index + 1 < len(paragraphs):
            return paragraphs[index + 1]
    return ""


def _standard_tokens(text: str) -> list[tuple[str, str, str]]:
    """Return (token, prefix, body) for standard numbers found in ``text``."""
    normalised = _norm_standard_text(text)
    found: list[tuple[int, str, str, str]] = []
    for match in _STD_QT_RE.finditer(normalised):
        token = match.group(0).strip()
        prefix = match.group("kind") + "/"
        found.append((match.start(), token, prefix, token[2:]))
    for match in _STD_GENERAL_RE.finditer(normalised):
        token = match.group(0).strip()
        found.append((match.start(), token, match.group("prefix"), match.group("body")))
    found.sort(key=lambda item: item[0])
    tokens: list[tuple[str, str, str]] = []
    last_end = -1
    for start, token, prefix, body in found:
        if start < last_end or not re.search(r"\d", token):
            continue
        tokens.append((token, prefix, body))
        last_end = start + len(token)
    return tokens


def _is_chinese_standard(prefix: str) -> bool:
    return prefix.startswith(("GB", "GJB", "DB")) or bool(re.fullmatch(r"[A-Z]{2,3}/[TZ]", prefix))


def _standard_issue(prefix: str, body: str) -> str:
    """Return an empty string for a legal token, otherwise the problem text."""
    body = (body or "").strip()
    if (prefix in {"ISO", "IEC", "EN", "DIN"} or _is_chinese_standard(prefix)) and body[:1].isalpha():
        return "标准号格式不合法（前缀后应为数字）"
    if prefix == "ASTM":
        body = re.sub(r"e\d+$", "", body)
    if ":" in body:
        year_part = body.rsplit(":", 1)[1]
        if re.fullmatch(r"\d{4}", year_part):
            if 1900 <= int(year_part) <= 2099:
                return ""
            return f"年代号 {year_part} 超出 1900–2099"
        if re.fullmatch(r"\d+", year_part):
            return "年代号应为 4 位数字"
        return "标准号格式不合法（年代号应为数字）"
    match = re.search(r"-(\d{4})$", body)
    if match:
        year = int(match.group(1))
        if 1900 <= year <= 2099:
            return ""
        return f"年代号 {year} 超出 1900–2099"
    if prefix == "ASTM" and re.search(r"-\d{2}$", body):
        return ""
    last = body.rsplit("-", 1)[-1]
    if _is_chinese_standard(prefix) and last.isdigit() and len(last) != 4:
        return "年代号应为 4 位数字"
    return "缺年代号"


def r22_standard_years(data: ReportData):
    title = "检测依据标准年代号"
    basis = _basis_text(data)
    if not basis:
        return _finding("R22", title, "skip", "info", "未识别到检验依据（检测依据）字段，无法检查标准年代号")
    tokens = _standard_tokens(basis)
    seen: set[str] = set()
    unique: list[tuple[str, str, str]] = []
    for item in tokens:
        if item[0] not in seen:
            seen.add(item[0])
            unique.append(item)
    if not unique:
        return _finding(
            "R22", title, "skip", "info",
            f"检验依据中未识别到标准号，无法检查年代号：{basis[:60]}",
            f"检验依据={basis[:80]}",
            section="检验依据", cell="标准号",
        )
    missing: list[str] = []
    invalid: list[str] = []
    for token, prefix, body in unique:
        issue = _standard_issue(prefix, body)
        if issue == "缺年代号":
            missing.append(token)
        elif issue:
            invalid.append(f"{token} {issue}")
    if missing or invalid:
        details = [f"{token} 缺年代号" for token in missing] + invalid
        return _finding(
            "R22", title, "fail", "medium",
            f"检测依据标准问题 {len(details)} 处：" + "；".join(details[:6]),
            f"检验依据={basis[:80]}; 标准号={len(unique)}; 缺年代号={len(missing)}; 格式不合法={len(invalid)}",
            "在标准号后补具体年代号（如 GB/T 1037-2021）；年代号用 4 位数字、以“-”连接",
            section="检验依据",
            cell="、".join((missing + invalid))[:80],
        )
    return _finding(
        "R22", title, "pass", "info",
        f"检测依据含 {len(unique)} 个标准号，均带具体年代号且格式合法",
        "标准号=" + "、".join(token for token, _, _ in unique[:10]),
        section="检验依据", cell="标准号",
    )


# --- R24: 样品编号连续性与重复性 -------------------------------------------
# Failure branches (each covered in p0/tests/test_format_sample_numbers.py):
# F1 没有任何可判定编号 -> skip，不冒充 pass。
# F2 只有 1 个编号 -> skip（无断号/重复可判）。
# F3 同前缀 01、02、04 -> fail，报“编号断档 缺 03”。
# F4 同一清单内同一编号出现多次 -> fail，报“编号重复”。
# F5 检验项目表里同一编号被多个项目复用 -> 不算重复。
# F6 不同前缀（TS…/QA…）分组判定，不互相制造断档。
# F7 范围写法 01～03 -> 展开为 01、02、03。
# F8 样品数量可解析且与编号个数不一致 -> fail；XX/空/非数字 -> 不判数量。
# F9 不同表/字段各自独立判重，跨表引用不报重复。
# F10 纯数字长串（日期/流水号）不当编号序列，避免误报。
# F11 全角/长横/连字符写法：NFKC 只把「－」折成 ASCII "-"，「—/–/−」与 Word 常见的
#     U+2010/U+2011 等仍是自身；先 NFKC、再统一折成 ASCII "-"，范围才可识别，同一
#     编号的不同横线写法也不会被当成两个（TS24LXJ8A-01－03 展开 3 个；…-01、…‐01 判重）。
# F12 「－」同时可能是前缀分隔符（TS24LXJ8A－01）与范围符（01－03）。折成 "-" 后
#     只在“左侧已是完整编号”时展开：左侧是纯数字，或左侧已含前缀分隔符（如
#     TS24LXJ8A-01）；否则按前缀分隔符处理。这样 TS24－27 仍是 1 个编号
#     （前缀 TS24-、序号 27），不会被误展开成 24..27。
# F13 范围展开上限 9999，与样品数量可解析上限一致：01～52 这类超过 50 个的正常
#     批量编号也要展开；只有超长/倒序范围不展开，避免异常输入产生巨量 token。
_SAMPLE_LINE = re.compile(r"^\s*[*＊]?\s*样品编号\s*[:：]\s*(.*)$")
_SAMPLE_SPLIT = re.compile(r"[、,，;；\s]+")
_SAMPLE_RANGE = re.compile(r"^(.+?)\s*(?:~|至)\s*(.+)$")
_SAMPLE_RANGE_MAX = 9999
_SAMPLE_DASHES = str.maketrans({
    "－": "-", "—": "-", "–": "-", "−": "-", "―": "-", "‒": "-",
    "‐": "-", "‑": "-", "⸺": "-", "⸻": "-", "⁃": "-", "﹣": "-",
    "～": "~", "〜": "~",
})
_SAMPLE_NUMBER = re.compile(r"^(?P<prefix>.*[^0-9])?(?P<num>\d+)$")
_SAMPLE_QTY = re.compile(r"^\s*(\d+)\s*(?:件|个|份|支|块|只|套|根|片|颗|瓶|袋|组)?\s*$")
_SAMPLE_ITEM_LABELS = {"检验项目", "试验项目", "检测项目", "测试项目"}


def _sample_label(text: str) -> str:
    return re.sub(r"^[*\s]+|[\s:：]+$", "", unicodedata.normalize("NFKC", text or "").strip())


def _sample_parts(token: str) -> tuple[str, str] | None:
    match = _SAMPLE_NUMBER.match(token)
    if not match or len(token) > 40:
        return None
    prefix, number = match.group("prefix") or "", match.group("num")
    if prefix and not re.search(r"[A-Za-z]", prefix):
        return None
    if not prefix and len(number) > 4:  # F10: 日期/流水号不当作编号序列
        return None
    return prefix, number


def _expand_range_pair(left_text: str, right_text: str) -> list[str] | None:
    left, right = _sample_parts(left_text.strip()), _sample_parts(right_text.strip())
    if not left or not right or (right[0] and right[0] != left[0]):
        return None
    start, end = int(left[1]), int(right[1])
    if not 0 <= end - start <= _SAMPLE_RANGE_MAX:  # F13
        return None
    return [f"{left[0]}{str(value).zfill(len(left[1]))}" for value in range(start, end + 1)]


def _expand_sample_range(part: str) -> list[str] | None:
    match = _SAMPLE_RANGE.match(part)
    if match:  # 显式范围符 ～/~/至
        return _expand_range_pair(match.group(1), match.group(2))
    # F12: "-" 只有落在已成型编号之后才是范围符，否则是编号前缀分隔符。
    for index in range(len(part) - 1, 0, -1):
        if part[index] != "-":
            continue
        left = part[:index].strip()
        if not (left.isdigit() or "-" in left):
            continue
        expanded = _expand_range_pair(left, part[index + 1:])
        if expanded:
            return expanded
    return None


def _sample_norm(text: str) -> str:
    """先 NFKC 再统一横线：U+FE58 等要先归一成「—」才能被映射兜住。"""
    return unicodedata.normalize("NFKC", text or "").translate(_SAMPLE_DASHES)


def _sample_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for part in _SAMPLE_SPLIT.split(_sample_norm(text)):
        part = part.strip()
        if not part:
            continue
        expanded = _expand_sample_range(part)
        if expanded:
            tokens.extend(expanded)
        elif _sample_parts(part):
            tokens.append(part)
    return tokens


def _sample_scopes(data: ReportData) -> list[tuple[str, list[str], bool]]:
    scopes: list[tuple[str, list[str], bool]] = []
    if (data.sample_no or "").strip():
        scopes.append(("样品编号字段", [data.sample_no], False))
    for number, table in enumerate(data.tables, start=1):
        for row_index, row in enumerate(table):
            column = next((index for index, cell in enumerate(row) if _sample_label(cell.text) == "样品编号"), None)
            if column is None:
                continue
            value = row[column + 1].text if column + 1 < len(row) else ""
            if _sample_tokens(value):
                scopes.append((f"表{number}样品编号", [value], False))
            else:
                reuse = any(_sample_label(cell.text) in _SAMPLE_ITEM_LABELS for cell in row)
                below = [below[column].text for below in table[row_index + 1:] if column < len(below)]
                if any(cell.strip() for cell in below):
                    scopes.append((f"表{number}样品编号列", below, reuse))
            break
    for line in data.paragraphs:
        match = _SAMPLE_LINE.match(line)
        value = match.group(1).strip() if match else ""
        if value and _sample_tokens(value):
            scopes.append(("正文样品编号", [value], False))
    return scopes


def _sample_issues(scopes: list[tuple[str, list[str], bool]]):
    issues: list[str] = []
    all_tokens: set[str] = set()
    groups: set[str] = set()
    occurrences = 0
    for source, values, reuse in scopes:
        cells = [_sample_tokens(value) for value in values]
        tokens = [token for cell in cells for token in cell]
        if not tokens:
            continue
        occurrences += len(tokens)
        all_tokens.update(tokens)
        if reuse:  # F5: 检验项目表跨行复用同一编号是正常的，只查单元格内重复
            counts = Counter(token for cell in cells for token in cell if cell.count(token) > 1)
        else:
            counts = Counter(tokens)
        for token, count in counts.items():
            if count > 1:
                issues.append(f"编号重复：{token}（{source}，{count} 次）")
        by_prefix: dict[str, list[str]] = {}
        for token in tokens:
            parsed = _sample_parts(token)
            if parsed:
                by_prefix.setdefault(parsed[0], []).append(parsed[1])
        for prefix, numbers in by_prefix.items():
            groups.add(prefix)
            unique = sorted({int(number) for number in numbers})
            if len(unique) < 2:
                continue
            missing = [value for value in range(unique[0], unique[-1] + 1) if value not in unique]
            if missing:
                width = max(len(number) for number in numbers)
                labels = [f"{prefix}{str(value).zfill(width)}" for value in missing[:5]]
                issues.append(f"编号断档：{prefix or '无前缀'} 缺 {'、'.join(labels)}")
    return list(dict.fromkeys(issues)), all_tokens, groups, occurrences


def _sample_quantity(text: str) -> int | None:
    match = _SAMPLE_QTY.match(unicodedata.normalize("NFKC", text or ""))
    if not match:
        return None
    value = int(match.group(1))
    return value if 1 <= value <= 9999 else None


def r24_sample_numbers(data: ReportData):
    title = "样品编号连续性与重复性"
    issues, all_tokens, groups, occurrences = _sample_issues(_sample_scopes(data))
    if not all_tokens:
        return _finding("R24", title, "skip", "info", "未识别到可判定的样品编号，无法检查断号或重复", section="样品信息", cell="样品编号")
    quantity = _sample_quantity(data.sample_qty)
    evidence = f"样品编号={len(all_tokens)}; 编号出现={occurrences}; 前缀组={len(groups)}"
    if quantity is not None:
        evidence += f"; 样品数量={quantity}"
        if quantity != len(all_tokens):
            issues.append(f"样品数量 {quantity} 与样品编号 {len(all_tokens)} 个不对应")
    if issues:
        return _finding("R24", title, "fail", "medium", f"样品编号问题 {len(issues)} 处：" + "；".join(issues[:6]), evidence, "按样品编号顺序补齐缺号、删除重复；核对样品数量与编号个数", section="样品信息", cell="样品编号/样品数量")
    if len(all_tokens) <= 1:
        return _finding("R24", title, "skip", "info", f"仅识别到 {len(all_tokens)} 个样品编号，无法检查断号或重复", evidence, section="样品信息", cell="样品编号")
    return _finding("R24", title, "pass", "info", f"样品编号 {len(all_tokens)} 个（{len(groups)} 组前缀），未发现断号或重复", evidence, section="样品信息", cell="样品编号")


# --- R25: 结论页无判定时结果表不得判定 -------------------------------------
# RA-1.6. Failure branches (each covered in p0/tests/test_judge_consistency.py):
# F1 没有检验结果表 -> skip，不能把“看不到”当成“没有判定”。
# F2 结果表没有「符合性判定」列 -> skip，无法确认结果表判定表述。
# F3 判定单元格为空或是杠掉写法（/、—、不适用）-> 视为无判定。
# F4 判定单元格出现判定词（符合/不符合、合格/不合格、通过/不通过、满足）-> 有判定。
# F5 结论页识别不到「检验结论」字段/标题 -> skip，避免把解析失败当成“无判定”。
# F6 结论页为空或杠掉 -> 无判定。
# F7 结论页出现判定词 -> 有判定；「符合性判定」「合格证」「通过率」是名词，不算判定。
# F8 结论页与结果表都有判定 -> pass（验收：两边都有判定不报）。
# F9 结论页无判定、结果表有判定 -> fail（验收：结论页无判定时结果表有判定即报出）。
# F10 两边都无判定 -> pass（约束成立）。
# F11 多样本结果表收集所有出现的判定值，去重后写入证据；不要求各行判定相同（R06 管数值一致性）。
_JUDGMENT_RE = re.compile(r"不符合|符合(?!性)|不通过|通过(?!率)|不合格|合格(?!证)|不满足|满足")


def _has_judgment(text: str) -> bool:
    return bool(text) and not _is_judgment_na(text) and bool(_JUDGMENT_RE.search(text))


def r25_judge_consistency(data: ReportData):
    title = "结论页无判定时结果表不得判定"
    if not data.result_cells and not (data.judgment or "").strip():
        return _finding("R25", title, "skip", "info", "未识别到检验结果表，无法检查结果表判定表述", section="检验结果表", cell="符合性判定")
    values, column_found = _result_judgments(data)
    if not column_found:
        return _finding("R25", title, "skip", "info", "检验结果表无「符合性判定」列，无法检查结果表判定表述", section="检验结果表", cell="符合性判定")
    conclusion, conclusion_found = _conclusion_text(data)
    if not conclusion_found:
        return _finding("R25", title, "skip", "info", "未识别到结论页「检验结论」字段，无法判断结论页是否有判定表述", section="检验结论", cell="检验结论")
    conclusion_judged = _has_judgment(conclusion)
    table_judgments = list(dict.fromkeys(value for value in values if _has_judgment(value)))
    evidence = f"结论={conclusion[:80] or '空'}; 符合性判定={'、'.join(values[:3]) or '空'}"
    if table_judgments and not conclusion_judged:
        return _finding(
            "R25", title, "fail", "medium",
            f"结论页无判定表述，但结果表符合性判定为「{'、'.join(table_judgments[:3])}」",
            evidence,
            "在结论页补充明确判定（符合/不符合），或删除结果表的符合性判定，使结论页与结果表一致",
            section="检验结论/检验结果表", cell="、".join(table_judgments[:3])[:80],
        )
    if table_judgments:
        return _finding(
            "R25", title, "pass", "info",
            f"结论页与结果表均有判定表述（结论「{conclusion[:30]}」；符合性判定「{'、'.join(table_judgments[:3])}」）",
            evidence, section="检验结论/检验结果表", cell="检验结论/符合性判定",
        )
    if conclusion_judged:
        return _finding(
            "R25", title, "pass", "info",
            "结论页有判定表述、结果表无判定表述，未出现结论页无判定而结果表判定的情况",
            evidence, section="检验结论/检验结果表", cell="检验结论",
        )
    return _finding(
        "R25", title, "pass", "info",
        "结论页与结果表均无判定表述，未出现结论页无判定而结果表判定的情况",
        evidence, section="检验结论/检验结果表", cell="检验结论/符合性判定",
    )


# --- R26: 数值合理性、单位一致性与小数位数 --------------------------------
# RA-2.4 / RA-2.5；F1–F15 见 p0/tests/test_value_range.py 与 README A21。
# 保守判定：单位未知/缺失/无法可靠换算时 skip，不拿原始数值硬比；
# 先比量纲再找换算：两侧单位都识别且量纲不同 -> fail；量纲相同再看换算系数。
# 数值超限但已判「不符合」不报。
_NUM = r"[-+]?\d+(?:\.\d+)?"
_UNIT_PART = r"[A-Za-zµμΩ°℃%‰][A-Za-zµμΩ°℃0-9²³·/²]*"
_REQ_TRANS = str.maketrans({
    "≤": "<=", "≦": "<=", "≥": ">=", "≧": ">=", "＜": "<", "＞": ">",
    "～": "~", "－": "-", "−": "-", "–": "-", "—": "-", "％": "%", "，": ",",
})
_UNIT_ANY = re.compile(
    r"(?<![A-Za-z])(dB\(A\)|[A-Za-zµμΩ°℃%‰][A-Za-zµμΩ°℃0-9²³·/²]*)(?![A-Za-z])",
    re.IGNORECASE,
)
_PLAIN_NUM = re.compile(rf"^({_NUM})({_UNIT_PART}|dB\(A\))?$", re.IGNORECASE)
_NEG_JUDGMENT = re.compile(r"不符合|不合格|不通过|不满足")

# 可靠换算表：canonical 单位 -> (量纲, 换算到量纲基准单位的系数)。
# 系数为 None 表示同量纲但不做换算（如 dB 与 dB(A)）；不在表内的单位一律视为未知。
# 只收精确、无歧义的换算；bar、ppm、mol/L 等不在此表（或系数为 None），遇到即 skip。
_UNIT_CONVERSIONS: dict[str, tuple[str, float | None]] = {
    "Pa": ("pressure", 1.0),
    "hPa": ("pressure", 100.0),
    "kPa": ("pressure", 1_000.0),
    "MPa": ("pressure", 1_000_000.0),
    "GPa": ("pressure", 1_000_000_000.0),
    "℃": ("temperature", 1.0),
    "N": ("force", 1.0),
    "kN": ("force", 1_000.0),
    "N·m": ("torque", 1.0),
    "kN·m": ("torque", 1_000.0),
    "%": ("ratio", 1.0),
    "‰": ("ratio", 0.1),
    "nm": ("length", 1e-9),
    "μm": ("length", 1e-6),
    "mm": ("length", 1e-3),
    "cm": ("length", 1e-2),
    "m": ("length", 1.0),
    "km": ("length", 1e3),
    "mm²": ("area", 1e-6),
    "m²": ("area", 1.0),
    "m³": ("volume", 1.0),
    "cm³": ("volume", 1e-6),
    "L": ("volume", 1e-3),
    "mL": ("volume", 1e-6),
    "μL": ("volume", 1e-9),
    "mg": ("mass", 1e-6),
    "g": ("mass", 1e-3),
    "kg": ("mass", 1.0),
    "t": ("mass", 1e3),
    "s": ("time", 1.0),
    "min": ("time", 60.0),
    "h": ("time", 3600.0),
    "d": ("time", 86400.0),
    "Hz": ("frequency", 1.0),
    "kHz": ("frequency", 1e3),
    "MHz": ("frequency", 1e6),
    "V": ("voltage", 1.0),
    "kV": ("voltage", 1e3),
    "mV": ("voltage", 1e-3),
    "A": ("current", 1.0),
    "mA": ("current", 1e-3),
    "W": ("power", 1.0),
    "kW": ("power", 1e3),
    "MW": ("power", 1e6),
    "Ω": ("resistance", 1.0),
    "kΩ": ("resistance", 1e3),
    "MΩ": ("resistance", 1e6),  # F1 preserve SI prefix case, mΩ is different
    "r/min": ("speed", 1.0),
    "rpm": ("speed", 1.0),
    "J": ("energy", 1.0),
    "kJ": ("energy", 1e3),
    "dB": ("sound", None),
    "dB(A)": ("sound", None),
    "ppm": ("concentration", None),
    "mol/L": ("concentration", None),
    "mg/L": ("concentration", 1.0),
    "g/m³": ("concentration", 1.0),
    "mg/m³": ("concentration", 1e-3),
    "μg/m³": ("concentration", 1e-6),
}


def _canonical_unit(token: str) -> str:
    text = (token or "").strip().replace("°C", "℃").replace("°c", "℃").replace("µ", "μ")
    return text if text in _UNIT_CONVERSIONS else ""


def _unit_parts(text: str) -> tuple[set[str], list[str]]:
    """Return (known canonical units, unknown raw unit tokens) found in text."""
    norm = _norm_cell(text or "").replace("（", "(").replace("）", ")")
    if not norm or norm.lower() in _NA_VALUES:
        return set(), []
    known: set[str] = set()
    unknown: list[str] = []
    for match in _UNIT_ANY.finditer(norm):
        token = match.group(1)
        canonical = _canonical_unit(token)
        if canonical:
            known.add(canonical)
        elif token not in unknown:
            unknown.append(token)
    return known, unknown


def _unit_relation(from_unit: str, to_unit: str) -> str:
    """Return same / convertible / incompatible / unknown for two canonical units.

    Dimension is compared before conversion factors: two recognized units with
    different dimensions are incompatible even when one has no reliable factor
    (dB/ppm/mol/L). Only same-dimension pairs without a reliable factor are unknown.
    """
    if from_unit == to_unit:
        return "same"
    source = _UNIT_CONVERSIONS.get(from_unit)
    target = _UNIT_CONVERSIONS.get(to_unit)
    if not source or not target:
        return "unknown"
    if source[0] != target[0]:
        return "incompatible"
    if source[1] is None or target[1] is None:
        return "unknown"
    return "convertible"


def _convert_value(value: Fraction, from_unit: str, to_unit: str) -> Fraction | None:
    """Convert within one dimension only when both units have a reliable factor."""
    relation = _unit_relation(from_unit, to_unit)
    if relation == "same":
        return value
    if relation != "convertible":
        return None
    return value * Fraction(str(_UNIT_CONVERSIONS[from_unit][1])) / Fraction(str(_UNIT_CONVERSIONS[to_unit][1]))


# R26 F1–F5 见 tests/test_report_limits.py。整词取运算符，避免“不小于”同时命中“小于”。
_UPPER = {"<=", "不应超过", "不得超过", "不得大于", "不应大于", "不应高于", "不得高于",
          "不高于", "不大于", "不超过", "最多", "最高", "最大", "小于", "低于", "<"}
_LOWER = {">=", "不得小于", "不得低于", "不应低于", "不应小于", "不小于", "不低于",
          "最少", "最低", "最小", "大于", "高于", ">"}
_STRICT = {"<", ">", "小于", "低于", "大于", "高于"}
_BOUND_OP = "|".join(sorted(_UPPER | _LOWER, key=len, reverse=True))
_BOUND = re.compile(rf"({_BOUND_OP})({_NUM})")
_AMBIGUOUS = re.compile(r"不|未|禁止|或|任选|分别|除外|非|无需|严禁|无须|若|假如|如果|示例|举例|例如|假设|仅供|作废|取消|不得")


def _outside(number: Fraction, bounds: list[tuple[str, Fraction]]) -> bool:
    for op, limit in bounds:
        if number == limit:
            if op in _STRICT:
                return True
        elif (op in _UPPER and number > limit) or (op in _LOWER and number < limit):
            return True
    return False


def _parse_requirement(text: str) -> list[tuple[str, Fraction]] | None:
    norm = _norm_cell(text).translate(_REQ_TRANS)
    if len(norm) > 512 or _AMBIGUOUS.search(_BOUND.sub("", norm)):
        return None
    match = re.search(rf"({_NUM})\s*(?:{_UNIT_PART})?\s*±\s*({_NUM})", norm)
    if match:
        center, spread = Fraction(match.group(1)), abs(Fraction(match.group(2)))
        return [(">=", center - spread), ("<=", center + spread)]
    match = re.search(rf"({_NUM})\s*(?:{_UNIT_PART})?\s*(?:~|至|到)\s*({_NUM})", norm) or re.search(
        rf"({_NUM})\s*(?:{_UNIT_PART})?\s*-\s*({_NUM})", norm
    )
    if match:
        low, high = Fraction(match.group(1)), Fraction(match.group(2))
        return [(">=", min(low, high)), ("<=", max(low, high))]
    bounds = [(op, Fraction(raw)) for op, raw in _BOUND.findall(norm)]
    if len(bounds) > 1:
        pair = rf"(?:{_BOUND_OP}){_NUM}(?:{_UNIT_PART})?"
        if (len(bounds) != 2 or (bounds[0][0] in _UPPER) == (bounds[1][0] in _UPPER)
                or not re.fullmatch(rf"[\u4e00-\u9fff]{{0,16}}?{pair}(?:且|并且|并|,|；|;)?应?{pair}", norm)):
            return None
    if bounds:
        return bounds
    at_least = re.search(rf"({_NUM})\s*(?:{_UNIT_PART})?\s*(?:及)?以上", norm)
    at_most = re.search(rf"({_NUM})\s*(?:{_UNIT_PART})?\s*(?:及)?(?:以下|以内)", norm)
    return [(op, Fraction(m.group(1))) for op, m in ((">=", at_least), ("<=", at_most)) if m] or None


def _cell_number(text: str) -> tuple[Fraction, str, str, int] | None:
    """Return (value, raw unit token, canonical unit or "", decimal places)."""
    norm = _norm_cell(text).translate(_REQ_TRANS).replace("（", "(").replace("）", ")")
    match = _PLAIN_NUM.match(norm) if len(norm) <= 512 else None
    if not match:
        return None
    number = match.group(1)
    raw_unit = match.group(2) or ""
    return (
        Fraction(number),
        raw_unit,
        _canonical_unit(raw_unit),
        len(number.split(".", 1)[1]) if "." in number else 0,
    )


# 每次只比较一个项目的单侧限值、实测值和判定。复杂版式 F1–F5 见 test_limit_scope.py。
_PROSE_LIMIT = re.compile(
    rf"(?:[\u4e00-\u9fff]{{1,16}}。)?(?P<item>[\u4e00-\u9fff:：]{{1,36}}?)\s*"
    rf"(?P<op>{_BOUND_OP})\s*(?P<limit>{_NUM})\s*(?P<unit>{_UNIT_PART})\s*[,。；;]\s*"
    rf"实测(?P<name>[\u4e00-\u9fff]{{0,16}}?)(?:为|[:：])?\s*(?P<value>{_NUM})\s*(?P<actual>{_UNIT_PART})"
    r"\s*[,。；;]\s*(?:检验|检测)?(?:结论|判定)(?:为|[:：])?\s*(?P<result>不?(?:符合(?:要求)?|合格|通过))。?"
)


def _prose_status(text: str) -> str:
    match = _PROSE_LIMIT.fullmatch(text.replace("°C", "℃").replace("µ", "μ"))
    if not match:
        return "warn"
    item = match["item"]
    context = match.string[:match.start("op")]
    if _AMBIGUOUS.search(context) or re.search(r"且|以及|和|实测|大于|小于|低于|高于|超过", context):
        return "warn"
    subject = re.sub(r"(?:检测|指标|规定|合格|限值|要求|应|[:：])+$", "", item)
    if match["name"] not in {"", "值", "结果", subject, subject + "值"}:
        return "warn"
    unit, actual = match["unit"], match["actual"]
    if unit not in _UNIT_CONVERSIONS or actual not in _UNIT_CONVERSIONS:
        return "warn"
    value = _convert_value(Fraction(match["value"]), actual, unit)
    if value is None:
        return "warn"
    outside = _outside(value, [(match["op"], Fraction(match["limit"]))])
    if match["result"].startswith("不"):
        return "pass" if outside else "warn"
    return "fail" if outside else "pass"


_CONDITION = re.compile("常温|室温|高温|低温")
_CASE_LIMIT = re.compile(rf"({_CONDITION.pattern})(?:限值)?\s*[:：]?\s*"
                         rf"((?:{_BOUND_OP})\s*{_NUM}\s*{_UNIT_PART})")


def _select_case(text, target):
    """Only an exact, unique, explicit condition may select a bound."""
    parts = re.split(r"[,;；]", text.translate(_REQ_TRANS))
    choices = {}
    for part in parts:
        m = _CASE_LIMIT.fullmatch(part.strip())
        if not m or m[1] in choices:
            return ""
        choices[m[1]] = m[2]
    return choices.get(target, "")


# F1 A numbered trial may introduce a measurement with a neutral process description.
# Keep conditional, conflicting or example text in manual review.
_TRIAL = re.compile(r"^(?:试验|检验|检测)记录第[1-9]\d{0,5}组,\s*")
_PROCESS = re.compile(
    r"([\u4e00-\u9fff]{1,16})经过(?:装配|压缩|拉伸|弯折|冷却|静置|浸泡|振动)"
    r"(?:与(?:回弹|冷却|静置|恢复))?后(?:复测|测量|检测),\s*"
)


def _prose_cases(text):
    if len(text) > 256:
        return ["warn"]
    prefix = _TRIAL.match(text)
    if prefix:
        text = text[prefix.end():]
        process = _PROCESS.match(text)
        if process:
            subject = process[1]
            if (_AMBIGUOUS.search(subject) or _CONDITION.search(subject)
                    or re.search("如|则|当|需|才|可|仅|应|假|参考|模拟|反例|无效|撤销|失效|报废|必要|忽略|舍弃", subject)):
                return ["warn"]
            text = text[process.end():]
    if text.count("实测") > 1:
        # No splitting on decimals, or sharing the last verdict with another item.
        parts = re.split(r"(?<=合格|符合|通过|要求)[。；;]\s*", text.rstrip("。；;"))
        if len(parts) == text.count("实测") and all(_PROSE_LIMIT.fullmatch(p) for p in parts):
            return [_prose_status(p) for p in parts]
        return ["warn"]
    if len(_CONDITION.findall(text)) >= 2:
        m = re.fullmatch(rf"(.+)[,;；]\s*({_CONDITION.pattern})(实测.+)", text)
        bound = _select_case(m[1], m[2]) if m else ""
        if not bound or not re.match(r"实测(?:值|结果)?(?:为|[:：])?\s*[-+\d]", m[3]):
            return ["warn"]
        text = f"{m[2]}{bound},{m[3]}"
    return [_prose_status(text)]


def _paragraph_checks(data):
    for i, line in enumerate(data.paragraphs):
        text = line.strip().translate(_REQ_TRANS)
        if not re.search(r"\d", text):
            continue
        excluded = i > 0 and re.search(r"示例|举例|反例|不适用|作废|无需判定|仅供参考", data.paragraphs[i-1])
        if "实测" in text and re.search(rf"{_BOUND_OP}|限值|上限|下限|不得|超过", text):
            for status in (["warn"] if excluded else _prose_cases(text)):
                yield status, i, i, line
            continue
        if "实测" in text or not _BOUND.search(_norm_cell(text)):
            continue
        lines = data.paragraphs[i:i+3]
        if len(lines) < 3 or not lines[1].startswith("实测") or not re.match(r"^(?:该项|本项)?(?:判定|结论)", lines[2]):
            continue
        styles = data.paragraph_styles[i:i+3]
        pos = [s.get("body_position") for s in styles]
        verdict = re.fullmatch(r"(?:该项|本项)((?:判定|结论).+)", lines[2])
        status = "warn"
        if (not excluded and len(pos) == 3 and pos[0] is not None and pos == list(range(pos[0], pos[0]+3))
                and verdict and sum(map(len, lines)) <= 256):
            joined = ",".join([text.rstrip("。;；,"), lines[1].rstrip("。;；，,"), verdict[1]])
            if "。" not in text.rstrip("。") and joined.count(",") == 2:
                status = _prose_status(joined.translate(_REQ_TRANS))
        yield status, i, i+2, " / ".join(lines)


# F1–F5 in test_verdict_links. Compare explicit item verdicts only, never an
# overall conclusion. Duplicate names can belong to different samples.
_NAMED_CLOSE = re.compile(r"(?:分项|检验|检测)?结论\s*[:：]\s*(.+?)。?")
_ITEM_CLOSE = re.compile(r"([\u4e00-\u9fffA-Za-z0-9·()（）_-]{1,40}?)\s*[:：]?\s*(不?合格)")


def _named_sources(data):
    for n, table in enumerate(data.tables, 1):
        if not table:
            continue
        header, *rows = _expand_table(table)
        items = [i for i, h in enumerate(header) if h in ("检测项目", "检验项目", "项目")]
        if not items or not _header_indexes(header, _RESULT_HEADERS):
            continue
        judgments = [i for i, h in enumerate(header) if h in ("判定", "符合性判定", "结论", "单项判定")]
        unique = len(items) == len(judgments) == len(_header_indexes(header, _RESULT_HEADERS)) == 1
        for r, row in enumerate(rows, 2):
            for col in items:
                verdict = row[judgments[0]] if unique else ""
                yield row[col], verdict, f"第{n}表第{r}行"
    for i, text in enumerate(data.paragraphs):
        line = text.strip().translate(_REQ_TRANS)
        m = _PROSE_LIMIT.fullmatch(line)
        if m:
            name = re.sub(r"(?:限值|要求|[:：])+$", "", m["item"])
            body = i < len(data.paragraph_styles) and data.paragraph_styles[i].get("body_position") is not None
            yield name, m["result"] if body and _prose_status(line) != "warn" else "", f"第{i+1}段"


def r26_value_range(data: ReportData):
    base = _r26_values(data)
    claims = []
    for i, text in enumerate(data.paragraphs):
        m = _NAMED_CLOSE.fullmatch(text.strip())
        if not m:
            continue
        parts = [p.strip() for p in re.split("[;；]", m[1].rstrip("；;"))]
        matches = [_ITEM_CLOSE.fullmatch(p) for p in parts]
        if not any(matches) or m[1].rstrip("；;") in ("合格", "不合格"):
            continue
        body = i < len(data.paragraph_styles) and data.paragraph_styles[i].get("body_position") is not None
        for match, part in zip(matches, parts):
            if match:
                claims.append((match[1], match[2], f"第{i+1}段", body))
            else:
                claims.append((part[:40], "", f"第{i+1}段", False))
    if not claims:
        return base
    excluded = any(re.search(r"示例|举例|反例|不适用|作废|无需判定|仅供参考", p) for p in data.paragraphs)
    sources = {}
    for name, verdict, span in _named_sources(data):
        sources.setdefault(name, []).append((verdict, span))
    totals = Counter(name for name, *_ in claims)
    checks = {"fail": [], "warn": [], "pass": []}
    for name, result, span, body in claims:
        rows = sources.get(name, [])
        source = "、".join(f"{pos}「{val[:24]}」" for val, pos in rows[:3]) or "无唯一来源"
        status = "warn"
        if (body and not excluded and totals[name] == len(rows) == 1
                and rows[0][0] in ("合格", "不合格")):
            status = "pass" if result == rows[0][0] else "fail"
        checks[status].append((span, f"{span}「{name}{result}」对应{source}"))
    bad, manual, ok = checks.values()
    summary = f"分项结论冲突 {len(bad)}，待复核 {len(manual)}，一致 {len(ok)}"
    details = "；".join(detail for group in checks.values() for _, detail in group[:3])
    if base.status == "fail" or (not bad and (not manual or base.status == "warn")):
        base.message += "；" + summary
        base.evidence += "；" + details
        return base
    _, detail = (bad or manual)[0]
    linked = _finding("R26", base.title, "fail" if bad else "warn", "medium", summary,
                      f"{details}；{base.message}；{base.evidence}", "核对分项判定、样品及结论原文",
                      section="分项结论", cell=detail[:100])
    linked.location["page"] = 0
    return linked


def _r26_values(data: ReportData):
    table = _r26_table(data)
    results = {"fail": [], "warn": [], "pass": []}
    for status, start, end, line in _paragraph_checks(data):
        span = f"第{start+1}段" if start == end else f"第{start+1}–{end+1}段"
        reason = "项目、工况、单位或结论需复核：" if status == "warn" else ""
        results[status].append((start, span, f"{span}{reason}「{line[:260]}」"))
    bad, manual, ok = results["fail"], results["warn"], results["pass"]
    if not (bad or manual or ok):
        return table
    summary = f"正文超限判合格 {len(bad)} 处，待复核 {len(manual)} 处，一致 {len(ok)} 处"
    excerpts = (list(dict.fromkeys(entry for _, _, entry in group))[:2] for group in (bad, manual, ok))
    details = "；".join(dict.fromkeys(entry for group in excerpts for entry in group))
    if (table.status == "fail" or (not bad and table.status == "warn")
            or (not bad and not manual and table.status == "skip" and table.evidence)):
        table.message += "；" + summary
        table.evidence += "；" + details
        return table
    status = "fail" if bad else "warn" if manual else "pass"
    index, span, _ = (bad or manual or ok)[0]
    line = data.paragraphs[index]
    pages = [p.get("index", 0) for p in data.pages if line in p.get("lines", [])]
    page = pages[0] if len(pages) == 1 else 0
    if table.evidence:
        details += "；检验结果表 " + table.evidence
    finding = _finding("R26", table.title, status, "info" if status == "pass" else "medium", summary,
                       details, "按原文核对项目、限值、实测值、单位和判定" if status != "pass" else "",
                       section="报告正文", cell=span)
    finding.location["page"] = page
    return finding


# F6 Table discovery and column lookup must agree for unit-bearing and abbreviated headers.
_RESULT_HEADERS = ("检验结果", "检测结果", "实测结果")
_LIMIT_HEADERS = ("限值", "判定要求", "技术要求", "上限", "下限")


def _header_indexes(header, tokens):
    return [i for i, name in enumerate(header) if any(token in _norm_cell(name) for token in tokens)]


# F2 Check each result table separately. Do not concatenate rows or combine parallel samples.
# F3 Later failures take precedence. Preserve source table numbers and any gaps in coverage.
def _r26_table(data: ReportData):
    checks = []
    primary = data.result_cells
    for number, table in enumerate(data.tables, 1):
        if not table:
            continue
        names = [cell.text.strip() for cell in table[0]]
        if not _header_indexes(names, _RESULT_HEADERS) or not (
                "评价员" in names or _header_indexes(names, _LIMIT_HEADERS)):
            continue
        rows = _expand_table(table)
        if primary and rows == primary:
            primary = []
        checks.append((number, _r26_rows(rows)))
    if primary:
        checks.insert(0, (0, _r26_rows(primary)))
    if len(checks) <= 1:
        return checks[0][1] if checks else _r26_rows([])
    priority = {"fail": 0, "warn": 1, "skip": 2, "pass": 3}
    checks.sort(key=lambda pair: priority[pair[1].status])
    number, result = checks[0]
    labels = Counter(f.status for _, f in checks)
    label = f"第{number}表" if number else "主结果表"
    summary = (f"检查 {len(checks)} 张结果表，问题 {labels['fail']} 张、"
               f"提示 {labels['warn']} 张、未覆盖 {labels['skip']} 张")
    details = []
    for n, item in checks[:5]:
        source = f"第{n}表" if n else "主结果表"
        details.append(f"{source} {item.message[:240]} {item.evidence[:460]}")
    if len(checks) > 5:
        details.append("按问题优先列出前 5 张表，完整内容请查阅原件")
    if result.status == "skip" and labels["pass"]:
        result.status, result.severity = "warn", "medium"
        result.suggestion = "请人工核对未覆盖的结果表"
    result.message = f"{summary}。{label} · {result.message}"
    result.evidence = "；".join(details)
    result.location["cell"] = f"{label} · {result.location['cell']}"
    result.location["page"] = 0
    return result


def _r26_rows(rows):
    title = "数值合理性与单位/小数位"
    if not rows:
        return _finding("R26", title, "skip", "info", "未识别到检验结果表，无法检查数值合理性", section="检验结果表", cell="数值/单位/小数位")
    header = [cell.strip() for cell in rows[0]]

    def column(*names: str) -> int | None:
        return next((index for index, name in enumerate(header) if any(token in _norm_cell(name) for token in names)), None)

    results = _header_indexes(header, _RESULT_HEADERS)
    limits = _header_indexes(header, _LIMIT_HEADERS)
    judgments = [i for i in _header_indexes(header, ("判定", "结论")) if i not in limits + results
                 and "要求" not in header[i]]
    if any(len(cols) > 1 for cols in (results, limits, judgments)) or set(results).intersection(limits):
        return _finding("R26", title, "warn", "medium", "检验结果、限值或判定列不唯一，请人工核对",
                        "、".join(header)[:360], section="检验结果表", cell="表头")
    columns = {
        "result": results[0] if results else None,
        "mean": column("检验均值", "平均值", "均值"),
        "limit": limits[0] if limits else None,
        # 「判定要求」是限值列，不能被当成判定列；判定列名不能含「要求」。
        "judgment": judgments[0] if judgments else None,
        "unit": column("单位"),
        "item": column("检验项目", "检测项目"),
        "sample": column("样品编号"),
    }
    if columns["result"] is None:
        return _finding("R26", title, "skip", "info", "检验结果表没有「检验结果」列，无法检查数值", section="检验结果表", cell="检验结果")
    header_units = {
        key: _unit_parts(header[columns[key]]) if columns[key] is not None else (set(), [])
        for key in ("result", "mean", "limit")
    }
    problems: list[str] = []
    uncovered: list[str] = []
    case_notes, pending = [], []
    range_checked = unit_checked = converted = 0
    groups: dict[tuple[str, str], list[tuple[str, int]]] = {}
    for row_index, row in enumerate(rows[1:], start=2):
        if not any(cell.strip() for cell in row):
            continue

        def cell(key: str) -> str:
            index = columns[key]
            return row[index].strip() if index is not None and index < len(row) else ""

        label = next((cell(key) for key in ("item", "sample") if cell(key)), f"第{row_index}行")
        limit_text, judgment = cell("limit"), cell("judgment")
        multi_case = len(_CONDITION.findall(limit_text)) >= 2
        if multi_case:
            name = cell("item")
            conditions = [row[j].strip() for j, h in enumerate(header) if j < len(row)
                          and re.search(r"工况|条件|温度", h) and j != columns["item"]]
            tags = _CONDITION.findall(name)
            valid = (not _AMBIGUOUS.search(name) and len(tags) <= 1 and (not tags or name.startswith(tags[0]))
                     and all(_CONDITION.fullmatch(c) for c in conditions))
            choices = set(tags + conditions)
            target = next(iter(choices)) if valid and len(choices) == 1 else ""
            bound = _select_case(limit_text, target) if len(limit_text) <= 256 else ""
            labels = "、".join(conditions)[:32]
            note = (f"第{row_index}行 {name[:36]} {labels}「{limit_text[:256]}」"
                    f"实测「{cell('result')[:64]}」判定「{judgment[:16]}」")
            if (not bound or not re.fullmatch(r"不?(?:符合(?:要求)?|合格|通过)", judgment)
                    or re.search(r"\d\s+\d", cell("result")) or not _cell_number(cell("result"))):
                uncovered.append("工况、实测或判定不明确")
                pending.append(note + "，工况、实测或判定不明确")
                continue
            selected_note = note + f"，取{target}「{bound}」"
            case_notes.append(selected_note)
            limit_text = bound
        requirement = _parse_requirement(limit_text) if limit_text else None
        measurements = []
        for key in ("result", "mean"):
            index = columns[key]
            if index is None or index >= len(row):
                continue
            parsed = _cell_number(row[index])
            if parsed is not None:
                measurements.append((key, row[index].strip(), *parsed))
        if not measurements:
            if limit_text and re.search(r"\d", limit_text):
                uncovered.append("有限值但未识别到可比较的实测值")
            continue
        primary = next((item for item in measurements if item[0] == "result"), None)
        if primary is not None and (cell("item") or cell("sample")):
            groups.setdefault((cell("item"), cell("sample")), []).append((primary[1], primary[5]))

        unit_cell_known, unit_cell_unknown = _unit_parts(cell("unit"))
        value_known = set(unit_cell_known)
        value_unknown = list(unit_cell_unknown)
        for key, _raw, _number, raw_unit, canonical_unit, _decimals in measurements:
            if raw_unit and not canonical_unit and raw_unit not in value_unknown:
                value_unknown.append(raw_unit)
            if canonical_unit:
                value_known.add(canonical_unit)
            header_known, header_unknown = header_units[key]
            value_known |= header_known
            for token in header_unknown:
                if token not in value_unknown:
                    value_unknown.append(token)
        if value_unknown:
            uncovered.append("未知单位「" + "、".join(value_unknown[:3]) + "」")
            continue
        if len(value_known) > 1:
            problems.append(f"{label} 检验结果/单位列/表头单位不一致：{'、'.join(sorted(value_known))}")
            continue

        requirement_known, requirement_unknown = _unit_parts(limit_text)
        if not requirement_known and not requirement_unknown:
            requirement_known, requirement_unknown = header_units["limit"]
        if requirement_unknown:
            uncovered.append("判定要求单位未知「" + "、".join(requirement_unknown[:3]) + "」")
            continue
        if len(requirement_known) > 1:
            uncovered.append("判定要求含多个单位")
            continue
        requirement_unit = next(iter(requirement_known), "")
        if requirement_unit and len(value_known) == 1:
            value_unit = next(iter(value_known))
            relation = _unit_relation(value_unit, requirement_unit)
            if relation in {"same", "convertible"}:
                unit_checked += 1
            elif relation == "incompatible":
                unit_checked += 1
                problems.append(
                    f"{label} 单位与判定要求不一致：判定要求「{limit_text}」为「{requirement_unit}」，"
                    f"检验结果/单位列/表头为「{value_unit}」"
                )
            else:
                uncovered.append(f"单位「{value_unit}」与「{requirement_unit}」无法可靠换算")
        if requirement is None and re.search(rf"\d|{_BOUND_OP}|以上|以下|±|~", _norm_cell(limit_text).translate(_REQ_TRANS)):
            uncovered.append("判定要求存在歧义或格式不支持")
        if requirement is not None:
            limit_label = header[columns["limit"]] if columns["limit"] is not None else "判定要求"
            row_compared = False
            for key, raw, number, _raw_unit, canonical_unit, _decimals in measurements:
                if canonical_unit:
                    unit = canonical_unit
                elif len(unit_cell_known) == 1:
                    unit = next(iter(unit_cell_known))
                elif len(header_units[key][0]) == 1:
                    unit = next(iter(header_units[key][0]))
                else:
                    unit = ""
                if requirement_unit:
                    if not unit:
                        uncovered.append(f"缺少单位（{header[columns[key]]}）")
                        continue
                    if unit != requirement_unit:
                        converted_value = _convert_value(number, unit, requirement_unit)
                        if converted_value is None:
                            continue  # 单位不一致/无法换算已在上面计入问题或未覆盖
                        number = converted_value
                        converted += 1
                elif unit:
                    uncovered.append(f"判定要求缺少单位（{limit_label}）")
                    continue
                row_compared = True
                if _NEG_JUDGMENT.search(judgment):
                    if multi_case and not _outside(number, requirement) and case_notes[-1:] == [selected_note]:
                        pending.append(case_notes.pop() + "，数值符合所选工况但判定为否")
                    continue
                if _outside(number, requirement):
                    problems.append(f"{label} {header[columns[key]]}「{raw}」超出判定要求「{limit_text}」")
            if row_compared:
                range_checked += 1
    decimal_groups = 0
    for (item, sample), entries in groups.items():
        if len(entries) < 2:
            continue
        decimal_groups += 1
        if len({decimals for _raw, decimals in entries}) > 1:
            values = "、".join(f"{raw}（{decimals} 位）" for raw, decimals in entries[:4])
            problems.append(f"{item or sample} 平行样小数位数不一致：{values}")
    coverage = Counter(uncovered)
    coverage_text = "；".join(f"{reason}×{count}" for reason, count in coverage.items()) if coverage else "无"
    evidence = (
        f"数值范围={range_checked}行; 单位比对={unit_checked}行; 换算={converted}次; "
        f"小数位组={decimal_groups}; 数值检查未覆盖：{coverage_text}; 明确错误={len(problems)}"
    )
    if case_notes or pending:
        if pending:
            evidence += f"；分工况待复核={len(pending)}行"
        evidence += "；" + "；".join(pending[:3] + case_notes[:3])
    if not problems and (pending or (case_notes and uncovered)):
        return _finding("R26", title, "warn", "medium", "分工况限值需人工复核", evidence,
                        "核对工况、限值、实测单位和判定", section="检验结果表", cell="分工况限值")
    if problems:
        return _finding(
            "R26", title, "fail", "medium", f"数值/单位/小数位问题 {len(problems)} 处：" + "；".join(problems[:6]),
            evidence, "按判定要求核对数值范围、统一单位，并按平行样统一小数位数", section="检验结果表", cell="数值/单位/小数位",
        )
    if uncovered:
        return _finding(
            "R26", title, "skip", "info", f"存在无法可靠判定的数值/单位，未覆盖：{coverage_text}",
            evidence, "补齐单位或改用标准单位后复核；未知单位不做数值比较", section="检验结果表", cell="数值/单位/小数位",
        )
    if range_checked or unit_checked or decimal_groups:
        return _finding(
            "R26", title, "pass", "info",
            f"数值范围/单位/小数位检查通过（范围 {range_checked} 行、单位 {unit_checked} 行、小数位 {decimal_groups} 组）",
            evidence, section="检验结果表", cell="数值/单位/小数位",
        )
    return _finding("R26", title, "skip", "info", "未识别到判定要求、单位或可比较的平行样数值，无法检查", evidence, section="检验结果表", cell="数值/单位/小数位")


# --- R27: 原始记录版本有效性（RA-4.7） -------------------------------------
# 原始记录通过「检验依据」引用试验标准；引用过期版本号即“未使用最新有效版本”。
# Failure branches (each covered in p0/tests/test_raw_record_version.py):
# F1 未识别到检验依据字段 -> skip，不冒充 pass。
# F2 检验依据里没有标准号 -> skip。
# F3 引用的标准全部无年代号 -> skip（年代号缺失由 R22 负责，不重复判）。
# F4 引用的标准均不在最新有效版本表 -> skip，无依据不臆断。
# F5 引用版本早于已知最新版本 -> fail，逐条列出旧版本与最新版本。
# F6 引用版本等于或晚于最新版本 -> pass（最新版本不报；晚于表内版本按已升版处理）。
# F7 同一标准重复引用只报一次；旧、新版本同时出现时只报旧版本。
# F8 多个标准混合（过期/最新/未收录）-> 只报过期项，未收录项只计数。
# F9 全角/长横写法先按 R22 的归一化切分，同一版本不因横线写法重复或漏判。
# F10 企业标准编号里的 4 位数字（A1901）不当年份，只认末尾 -YYYY/:YYYY。
# F11 连字符变体（U+2010/U+2011/U+2012 等）先折成 ASCII "-"，版本号才能切出年份。
# F12 「Q/ 代号」后的空格与连字符视为同一写法（Q/BYDQ A1901.404 == Q/BYDQ-A1901.404），
#     「Q/」与代号之间的空格同样是分隔符（Q/ BYDQ-A1901.404 == Q/BYDQ-A1901.404），
#     版本键归一后再查表；同一标准的多种写法重复引用只报一次。
#
# 最新有效版本表来源：客户当前 12 份 BYD 草稿与 records.xlsx 的检验依据（2026-11-08 基线）。
# 只收录能从客户现行资料确认的版本；未收录标准不判，客户升版后在此更新一行即可。
_RAW_RECORD_LATEST_VERSIONS = {
    "Q/BYDQ-A1901.404": 2025,
    "Q/BYDQ-A1901.1373": 2018,
}


def _version_key(text: str) -> str:
    """Canonical key where dash and space separators are equivalent.

    Word writes the same enterprise standard as ``Q/BYDQ-A1901.404``,
    ``Q/BYDQ A1901.404`` or ``Q/ BYDQ-A1901.404`` and may use U+2010/U+2011
    hyphens.  The space right after the ``Q/``/``T/`` prefix separates the
    prefix from the code, so drop it instead of turning it into ``-``; fold
    every other run of whitespace/dash to one ASCII ``-`` before comparing
    with the registry.
    """
    normalised = re.sub(r"^([QT]/)\s+", r"\1", _norm_standard_text(text))
    return re.sub(r"[\s-]+", "-", normalised)


_RAW_RECORD_LATEST = {_version_key(key): year for key, year in _RAW_RECORD_LATEST_VERSIONS.items()}


def _standard_year(prefix: str, body: str) -> int | None:
    """Return the 4-digit year at the end of a standard number, if any."""
    body = (body or "").strip()
    if prefix == "ASTM":
        body = re.sub(r"e\d+$", "", body)
    match = re.search(r"[-:](\d{4})$", body)
    if match:
        year = int(match.group(1))
        return year if 1900 <= year <= 2099 else None
    if prefix == "ASTM" and (match := re.search(r"-(\d{2})$", body)):
        return 2000 + int(match.group(1))
    return None


def _standard_version_key(prefix: str, body: str) -> str:
    """Normalise a standard number to ``prefix + number`` without its year."""
    body = re.sub(r"e\d+$", "", (body or "").strip())
    body = re.sub(r"[-:]\d{4}$", "", body)
    if prefix == "ASTM":
        body = re.sub(r"-\d{2}$", "", body)
    return _version_key(f"{prefix}{body}")


def _unique_tokens(tokens: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """Deduplicate citations; dash/space spellings of one citation count once."""
    seen: set[str] = set()
    unique: list[tuple[str, str, str]] = []
    for token, prefix, body in tokens:
        key = _version_key(token)
        if key not in seen:
            seen.add(key)
            unique.append((token, prefix, body))
    return unique


def _display_token(token: str) -> str:
    """Show enterprise standards in the canonical ``Q/CODE-NUMBER`` form."""
    shown = re.sub(r"^([QT]/)[ \t]+", r"\1", token)
    return re.sub(r"^([QT]/[A-Za-z0-9]+)[ \t]+", r"\1-", shown)


def r27_raw_record_version(data: ReportData):
    title = "原始记录版本有效性"
    basis = _basis_text(data)
    if not basis:
        return _finding("R27", title, "skip", "info", "未识别到检验依据（检测依据）字段，无法检查引用版本")
    tokens = _unique_tokens(_standard_tokens(basis))
    if not tokens:
        return _finding(
            "R27", title, "skip", "info", f"检验依据中未识别到标准号，无法检查版本：{basis[:60]}",
            f"检验依据={basis[:80]}", section="检验依据", cell="版本号",
        )
    expired: list[str] = []
    judged = 0
    unknown: list[str] = []
    no_year: list[str] = []
    for token, prefix, body in tokens:
        year = _standard_year(prefix, body)
        if year is None:
            no_year.append(token)
            continue
        latest = _RAW_RECORD_LATEST.get(_standard_version_key(prefix, body))
        if latest is None:
            unknown.append(token)
            continue
        judged += 1
        if year < latest:
            expired.append(f"{_display_token(token)}（最新 {latest}）")
    evidence = (
        f"检验依据={basis[:80]}; 引用标准={len(tokens)}; 可判定={judged}; "
        f"过期={len(expired)}; 未收录={len(unknown)}; 无年代号={len(no_year)}"
    )
    if expired:
        return _finding(
            "R27", title, "fail", "medium",
            f"原始记录引用了 {len(expired)} 个过期版本号：" + "；".join(expired[:6]),
            evidence,
            "按最新有效版本更新检验依据与原始记录中的标准版本号；客户升版后同步更新",
            section="检验依据", cell="、".join(expired)[:80],
        )
    if judged:
        message = f"引用的 {judged} 个标准版本均为最新有效版本"
        if unknown:
            message += f"（另有 {len(unknown)} 个标准未收录最新版本表，未判）"
        return _finding("R27", title, "pass", "info", message, evidence, section="检验依据", cell="版本号")
    if unknown:
        return _finding(
            "R27", title, "skip", "info",
            f"引用的 {len(unknown)} 个标准均不在最新有效版本表，无法判断是否过期："
            + "、".join(_display_token(token) for token in unknown[:4]),
            evidence, section="检验依据", cell="版本号",
        )
    return _finding(
        "R27", title, "skip", "info",
        f"引用的 {len(no_year)} 个标准均无年代号，无法判断版本（缺年代号由 R22 报出）："
        + "、".join(_display_token(token) for token in no_year[:4]),
        evidence, section="检验依据", cell="版本号",
    )


# --- R29: 产品名称异常识别（RA-5.2） ---------------------------------------
# 判定输入只有「样品名称」(data.sample_name) 与「检验项目」(data.item) 两个
# 字段；不读正文、不做语义推理，避免把合法组合误报。
# Failure branches (each covered in p0/tests/test_product_name.py):
# F1 样品名称为空 -> skip（空缺项由 R14 报出，不重复）。
# F2 样品名称是占位符/不适用值（XXXXX、XX、___、待填、—/–/－ 等横线）-> skip（R14 负责）。
# F3 样品名称是纯编号/代号（001、A-001、SN2024、2024-01、第001号样品、一号样品）-> fail。
# F4 样品名称只由检测项目词构成（气味、拉伸强度、外观检查、门板尺寸）-> fail：
#    与检验项目相同 -> “与检验项目相同”；与检验项目不同 -> “明显不符”。
# F5 样品名称只是通用词（样品/产品/零部件/总成/材料）-> fail，无法判定种类。
# F6 名称里还有检测项目词以外的产品/描述词（后视镜、袋子-100L、PP材料、气味瓶）-> pass。
# F7 英文/字母名称没有编号特征（Seat、PP）-> pass，按可能的产品名处理，不误报。
# F8 真实产品名与检验项目是否适配（后视镜做气味试验）不在本规则判定，理由见 README。
_TEST_ITEM_TERMS = tuple(sorted((
    "断裂伸长率", "压缩永久变形", "熔体流动速率", "挥发性有机物", "尺寸稳定性",
    "拉伸强度", "拉伸性能", "弯曲强度", "弯曲模量", "冲击强度", "撕裂强度",
    "粘合强度", "剥离强度", "耐刮擦性", "耐刮擦", "耐磨性", "耐磨",
    "耐候性", "耐候", "耐化学性", "耐化学", "耐湿热", "耐低温", "耐高温",
    "绝缘电阻", "耐电压", "熔融指数", "门板尺寸", "光泽度", "附着力",
    "挥发性", "雾化值", "甲醛", "重金属", "色差", "硬度", "密度", "灰分",
    "水分", "挥发分", "酸值", "粘度", "电导率", "温升", "振动", "噪声",
    "疲劳", "腐蚀", "燃烧", "阻燃性", "阻燃", "雾化", "老化", "盐雾",
    "密封性", "密封", "气密性", "水密性", "外观", "尺寸", "气味", "成分",
    "含量", "迁移", "析出", "voc", "ph",
), key=len, reverse=True))
# 只去掉两端的通用词/字段后缀，避免把“气味瓶”“座椅气味”里的产品词一起吞掉。
_NAME_WRAPPERS = (
    "试验件", "样品", "试样", "样件", "检测", "测试", "试验", "检验",
    "项目", "方法", "等级", "结果", "要求", "报告", "记录", "名称",
    "检查", "编号", "第", "号", "样", "值",
)
_GENERIC_NAMES = {
    "样品", "产品", "试样", "样件", "试验件", "零部件", "零件", "部件",
    "总成", "材料", "物品", "东西", "其他",
}
# R14 已把以下值当“未填写/占位符”报出，R29 只 skip，不重复报。
_NAME_PLACEHOLDERS = {
    "待填", "待定", "未填", "未知", "无", "不适用", "不涉及",
    "n/a", "na", "null", "none", "—", "-", "/", "□", "☐",
}
_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_PURE_ID_RE = re.compile(r"^(?=.*\d)[a-z0-9]+$")
# 横线各写法（–/—/－/‒/―/−/‐/‑/⸺）都表示“不适用”，先归一，避免同一语义落进不同分支。
_DASH_RE = re.compile(r"[‐‑‒–—―−⸺－]")
_NAME_SEPARATORS_RE = re.compile(r"[^0-9a-z\u3400-\u9fff]+")


def _name_key(text: str) -> str:
    """Drop punctuation/symbols and case so ``A-001`` and ``Ａ００１`` compare equal."""
    return _NAME_SEPARATORS_RE.sub("", unicodedata.normalize("NFKC", str(text or "")).strip().lower())


def _product_name_residual(key: str) -> tuple[str, list[str]]:
    """Strip generic wrappers and test-item terms; return (residual, matched terms)."""
    residual = key
    matched: list[str] = []
    changed = True
    while changed and residual:
        changed = False
        for wrapper in _NAME_WRAPPERS:
            if residual.startswith(wrapper):
                residual = residual[len(wrapper):]
                changed = True
            elif residual.endswith(wrapper):
                residual = residual[:-len(wrapper)]
                changed = True
        for term in _TEST_ITEM_TERMS:
            if term in residual:
                matched.append(term)
                residual = residual.replace(term, "")
                changed = True
    return residual, matched


def r29_product_name(data: ReportData):
    title = "产品名称异常识别"
    name_text = str(data.sample_name or "").strip()
    item_text = str(data.item or "").strip()
    evidence = f"样品名称={name_text or '（空）'}; 检验项目={item_text or '（空）'}"
    compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", name_text).lower())
    if not compact:
        return _finding(
            "R29", title, "skip", "info", "未识别到样品名称字段，无法判定产品种类（空缺项由 R14 报出）",
            evidence, section="样品名称", cell="样品名称",
        )
    if (compact in _NAME_PLACEHOLDERS or _DASH_RE.sub("-", compact) in _NAME_PLACEHOLDERS
            or re.fullmatch(r"-+", _DASH_RE.sub("-", compact))
            or re.fullmatch(r"x+", compact) or re.fullmatch(r"[_＿.·…]+", compact)):
        return _finding(
            "R29", title, "skip", "info", "样品名称为占位符/不适用值，无法判定产品种类（占位符由 R14 报出）",
            evidence, section="样品名称", cell=name_text[:40],
        )
    key = _name_key(name_text)
    suggestion = "填写可识别的产品名称（产品类别+型号），不要只写编号、代号、检测项目或通用词"
    if key in _GENERIC_NAMES:
        return _finding(
            "R29", title, "fail", "medium",
            f"样品名称「{name_text}」仅含通用词，无法判定产品种类",
            evidence, suggestion, section="样品名称", cell=name_text[:40],
        )
    residual, matched = _product_name_residual(key)
    if not residual and matched:
        item_key = _name_key(item_text)
        if item_key and all(term in item_key for term in matched):
            message = f"产品名称与检验项目相同（「{name_text}」），无法判定产品种类"
        elif item_text:
            message = f"产品名称「{name_text}」是检测项目名，与检验项目「{item_text}」明显不符，无法判定产品种类"
        else:
            message = f"样品名称「{name_text}」是检测项目名，无法判定产品种类"
        return _finding("R29", title, "fail", "medium", message, evidence, suggestion,
                        section="样品名称", cell=name_text[:40])
    if not residual:
        return _finding(
            "R29", title, "fail", "medium",
            f"样品名称「{name_text}」仅含通用词，无法判定产品种类",
            evidence, suggestion, section="样品名称", cell=name_text[:40],
        )
    if ((not _CJK_RE.search(residual) and _PURE_ID_RE.match(residual)
            and not re.search(r"[a-z]{4,}", residual))
            or re.fullmatch(r"[一二三四五六七八九十百千万零〇两]+", residual)):
        return _finding(
            "R29", title, "fail", "medium",
            f"样品名称「{name_text}」为纯编号/代号，无法判定产品种类",
            evidence, suggestion, section="样品名称", cell=name_text[:40],
        )
    return _finding(
        "R29", title, "pass", "info", f"样品名称「{name_text}」可识别产品种类",
        evidence + "; 判定=可识别", section="样品名称", cell=name_text[:40],
    )


def evaluate_format_rules(data: ReportData):
    """Run every stage-A format rule; callers apply admin overrides."""
    return [rule(data) for rule in _RULE_FUNCTIONS.values()]


_RULE_FUNCTIONS = {
    **FORMAT_CHECKS,
    "R18": r18_toc_pages,
    "R22": r22_standard_years,
    "R24": r24_sample_numbers,
    "R25": r25_judge_consistency,
    "R26": r26_value_range,
    "R27": r27_raw_record_version,
    "R29": r29_product_name,
}
