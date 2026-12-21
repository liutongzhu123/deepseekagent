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


# Long reports F1 numbered context, F2 distinct tables, F3 conservative aggregation.
@pytest.mark.parametrize("prefix,expected", [
    ("试验记录第158组，", "fail"),
    ("检验记录第42组，橡胶垫片经过压缩后测量，", "fail"),
    ("检测记录第9组，若高温后复测，", "warn"),
    ("试验记录第2组，作废后复测，", "warn"),
    ("反面示例试验记录第1组，", "warn"),
])
def test_long_f1_record_prefix(prefix, expected):
    data = ReportData(file_name="record", paragraphs=[prefix + "厚度≤2mm，实测3mm，判定合格。"])
    assert r26_value_range(data).status == expected


def result_tables(tmp_path, values, primary=False):
    doc = Document()
    doc.add_table(rows=1, cols=1)
    for i, value in enumerate(values):
        extra = ["评价员"] if primary and i == 0 else []
        header = ["检验项目", "检验结果", "技术要求", "符合性判定"] + extra
        line = ["位移", value, "≤2mm", "合格"] + (["甲"] if extra else [])
        tbl = doc.add_table(rows=0, cols=len(header))
        for row in [header, line]:
            for cell, text in zip(tbl.add_row().cells, row, strict=True):
                cell.text = text
    path = tmp_path / "many.docx"
    doc.save(path)
    return parse_docx(path)


@pytest.mark.parametrize("primary", [False, True])
def test_long_f2_every_table_once(tmp_path, primary):
    data = result_tables(tmp_path, ["1mm", "1.0mm", "3mm"], primary)
    f = r26_value_range(data)
    assert f.status == "fail" and "第4表" in f.location["cell"]
    assert "检查 3 张" in f.message and "3mm" in f.evidence
    assert "小数位数不一致" not in f.message


@pytest.mark.parametrize("values,expected", [
    (["1mm", "1.0mm"], "pass"), (["1mm", "待测"], "warn"),
    (["3mm", "待测"], "fail"), (["待测", "待测"], "skip"),
    (["1mm"] * 8 + ["4mm"], "fail"),
])
def test_long_f3_aggregate(tmp_path, values, expected):
    f = r26_value_range(result_tables(tmp_path, values))
    assert f.status == expected
    if len(values) > 5:
        assert "第10表" in f.evidence and "4mm" in f.evidence and "前 5 张" in f.evidence


@pytest.mark.parametrize("heading,limit,value", [
    ("检验结果（mm）", "技术要求", "3"),
    ("检测结果(mm)", "技术要求", "3"),
    ("实测结果", "限值", "3mm"),
])
def test_f6_units_and_short_headers(tmp_path, heading, limit, value):
    from app.docx_parser import Cell
    data = result_tables(tmp_path, ["1mm"])
    data.tables.append([[Cell(s) for s in row] for row in [
        ["检验项目", heading, limit, "判定"], ["位移", value, "≤2mm", "合格"], ["位移", value, "≤2mm", "合格"]]])
    finding = r26_value_range(data)
    assert finding.status == "fail" and "第3表" in finding.location["cell"]


def test_f6_ambiguous_header_and_conditional_prefix():
    rows = [["检验结果", "下限值", "上限值"], ["3mm", "≥1mm", "≤2mm"]]
    assert r26_value_range(ReportData(file_name="demo", result_cells=rows)).status == "warn"
    text = "试验记录第3组，如有异常则在冷却后复测，位移≤2mm，实测3mm，判定合格。"
    assert r26_value_range(ReportData(file_name="demo", paragraphs=[text])).status == "warn"


@pytest.mark.parametrize("headers,values,expected", [
    (["下限", "上限"], ["≥1mm", "≤2mm"], "warn"),
    (["下限值", "上限（mm）"], ["≥1mm", "≤2"], "warn"),
    (["上限值"], ["2mm"], "warn"),
    (["判定限值"], ["≤2mm"], "pass"),
])
def test_f6_limit_column_cannot_supply_verdict(tmp_path, headers, values, expected):
    from app.docx_parser import Cell
    data = result_tables(tmp_path, ["1mm"])
    verdict = "不合格" if "判定限值" in headers else "合格"
    data.tables.append([[Cell(s) for s in row] for row in [
        ["检验结果", *headers, "判定"], ["3mm", *values, verdict]]])
    assert r26_value_range(data).status == expected


@pytest.mark.parametrize("process", ["必要时加热后测量", "数据已撤销后复测", "试样报废后复测"])
def test_f1_unsuitable_context(process):
    text = f"试验记录第3组，{process}，位移≤2mm，实测3mm，判定合格。"
    assert r26_value_range(ReportData(file_name="demo", paragraphs=[text])).status == "warn"
