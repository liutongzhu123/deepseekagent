"""R26 复杂版式失败场景。
F1 跨段错配项目或跨表格、分页、空行误关联。
F2 同段独立项目被吞掉，或共用结论被当成独立判定。
F3 分工况选错限值，重复、无标签或冲突时仍判通过。
F4 含歧义的表格行丢失定位，或遮住其他明确超限。
F5 链路丢失原文、段落范围或导出证据。
"""
from docx import Document
import pytest

from app.docx_parser import ReportData, parse_docx
from app.format_rules import r26_value_range
from app.report_writer import audit_markdown
from app.rules import audit_report


LIMIT = "位移要求≤2mm。"
CLOSE = "该项判定合格。"
CASES = "常温≤2mm，高温≤5mm"
HEADER = ["检验项目", "工况", "检验结果", "限值要求", "判定"]


def docx(tmp_path, lines, rows=None):
    doc = Document()
    for line in lines:
        if line == "PAGE":
            doc.add_page_break()
        elif line == "TABLE":
            doc.add_table(rows=1, cols=1)
        else:
            doc.add_paragraph(line)
    if rows:
        table = doc.add_table(rows=0, cols=len(HEADER))
        for row in [HEADER, *rows]:
            for cell, text in zip(table.add_row().cells, row, strict=True):
                cell.text = text
    path = tmp_path / "scope.docx"
    doc.save(path)
    return parse_docx(path)


@pytest.mark.parametrize("lines,status", [
    ([LIMIT, "实测3mm。", CLOSE], "fail"),
    (["反面示例", LIMIT, "实测3mm。", CLOSE], "warn"),
    ([LIMIT, "实测0.2cm。", CLOSE], "pass"),
    ([LIMIT, "实测3mm。", "本项判定不合格。"], "pass"),
    ([LIMIT, "实测宽度3mm。", CLOSE], "warn"),
    ([LIMIT, "实测3mm。", "结论合格。"], "warn"),
    *[([LIMIT, gap, "实测3mm。", CLOSE], "warn") for gap in ["", "PAGE", "TABLE"]],
])
def test_f1_boundaries(tmp_path, lines, status):
    assert r26_value_range(docx(tmp_path, lines)).status == status


@pytest.mark.parametrize("text,status", [
    ("位移≤2mm，实测3mm，判定合格。拉力≥2N，实测3N，判定合格。", "fail"),
    ("位移≤2mm，实测2mm，判定合格。拉力≥2N，实测3N，判定合格。", "pass"),
    ("位移≤2mm，实测3mm。判定合格。拉力≥2N，实测3N。判定合格。", "fail"),
    ("位移≤2mm，实测3mm。拉力≥2N，实测3N，判定合格。", "warn"),
    ("常温限值≤2mm，高温限值≤5mm，常温实测3mm，判定合格。", "fail"),
    ("常温限值≤2mm，高温限值≤5mm，高温实测3mm，判定合格。", "pass"),
    ("常温限值≤2mm，高温限值≤5mm，实测3mm，判定合格。", "warn"),
])
def test_f2_prose(text, status):
    assert r26_value_range(ReportData(file_name="synthetic", paragraphs=[text])).status == status


@pytest.mark.parametrize("name,condition,limit,status", [
    ("位移", "常温", CASES, "fail"), ("位移", "高温", CASES, "pass"),
    ("位移", "高温", "高温<0.3cm，常温≤2mm", "fail"),
    ("常温位移", "高温", CASES, "warn"), ("常温位移", "常温", CASES, "fail"),
    ("位移", "", CASES, "warn"), ("位移", "低温", CASES, "warn"),
    ("位移", "常温", "常温≤2mm，常温≤5mm", "warn"),
    ("位移", "常温", "常温≤2mm，高温≤5mm或6mm", "warn"),
])
def test_f3_table(tmp_path, name, condition, limit, status):
    data = docx(tmp_path, [], [[name, condition, "3mm", limit, "合格"]])
    finding = r26_value_range(data)
    assert finding.status == status
    assert "第2行" in finding.evidence and limit in finding.evidence


def test_f4_no_masking(tmp_path):
    rows = [["位移", "", "3mm", CASES, "合格"], ["拉力", "", "1N", "≥3N", "合格"]]
    f = r26_value_range(docx(tmp_path, [], rows))
    assert f.status == "fail" and "拉力" in f.message and "不明确" in f.evidence


def test_f5_export(tmp_path):
    lines = [LIMIT, "实测3mm。", CLOSE]
    result = audit_report(docx(tmp_path, ["合成记录", *lines]))
    f, = [item for item in result["findings"] if item["rule_id"] == "R26"]
    assert f["location"]["cell"] == "第2–4段"
    assert all(t in audit_markdown(result) for t in lines)


@pytest.mark.parametrize("style", ["Heading 1", "List Number", "List Bullet"])
def test_f1_no_join_on_style_boundary(tmp_path, style):
    doc = Document()
    for line in [LIMIT, "实测3mm。", CLOSE]:
        doc.add_paragraph(line, style=style)
    path = tmp_path / "styles.docx"
    doc.save(path)
    assert r26_value_range(parse_docx(path)).status == "warn"


@pytest.mark.parametrize("item,condition,verdict,expected", [
    ("位移", "高温", "不合格", "warn"), ("位移", "常温", "不通过", "pass"),
    ("高温位移", "常温", "合格", "warn"), ("常温位移", "高温", "合格", "warn"),
])
def test_f3_conflicts(item, condition, verdict, expected):
    rows = [[HEADER[0], "温度工况", *HEADER[2:]], [item, condition, "3mm", CASES, verdict]]
    assert r26_value_range(ReportData(file_name="case", result_cells=rows)).status == expected


@pytest.mark.parametrize("text", [
    "位移≤2mm，实测3mm。判定合格。拉力≥2N，实测3N。判定合格。",
    "常温限值≤2mm，高温限值≤5mm，高温实测3mm，判定合格。",
])
def test_f2_previous_example_excludes_single_paragraph(tmp_path, text):
    assert r26_value_range(docx(tmp_path, ["反面示例", text])).status == "warn"


def test_f4_counts_and_unique_evidence(tmp_path):
    rows = [["位移", "", "3mm", CASES, "合格"], ["位移", "高温", "3mm", CASES, "不合格"]]
    f = r26_value_range(docx(tmp_path, [], rows))
    assert "未覆盖：无" not in f.evidence and "分工况待复核=2行" in f.evidence
    assert f.evidence.count("第3行") == 1
    text = "位移≤2mm，实测3mm，判定合格。拉力≥2N，实测3N，判定合格。"
    assert r26_value_range(docx(tmp_path, [text])).evidence.count(text) == 1
    assert "数值检查未覆盖：无" in r26_value_range(docx(tmp_path, [], rows[1:])).evidence
    second = "厚度≤1mm，实测2mm，判定合格。"
    finding = r26_value_range(docx(tmp_path, [text.replace("≥2N", "≥4N"), second]))
    assert "超限判合格 3 处" in finding.message and second in finding.evidence
