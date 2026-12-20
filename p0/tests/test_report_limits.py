"""R26 正文、表格限值回归。
F1 正文明示超限却判合格，或合规样本误报。
F2 表格中文否定词被拆开、严格边界按含等号处理、换算出现浮点误差。
F3 串项目、缺结论、单位不明、畸形数字等不可靠证据被自动定性。
F4 正文与表格结果相互覆盖、漏掉待复核项或原文定位。
F5 规则开关、导出或 DOCX 解析链路丢失证据。
"""
from zipfile import ZipFile

import pytest

from app.docx_parser import ReportData, parse_docx
from app.report_writer import audit_markdown
from app.rules import audit_report


BAD = "模拟样品乙。试验后质量损失率应不超过 2%，实测 3.5%，判定合格。"
OK = "合成报告。宽度规定不超过 20 mm，实测宽度 20 mm。结论：合格。"
UNCLEAR = "压力≤10 MPa，实测95 bar，判定符合。"


def check(*lines, table=None):
    rows = [["检验结果", "限值要求", "符合性判定"], [*table, "合格"]] if table else []
    report = audit_report(ReportData(file_name="check.docx", paragraphs=list(lines), result_cells=rows))
    finding, = [f for f in report["findings"] if f["rule_id"] == "R26"]
    return finding


@pytest.mark.parametrize("text,status", [
    (BAD, "fail"), (OK, "pass"), (BAD.replace("3.5", "1.5"), "pass"),
    ("合成报告。厚度检测：合格限值不超过 3.0 mm，实测厚度为 6.0 mm，判定符合要求。", "fail"),
    ("合成报告。拉力指标应不小于 50 N，实测 30 N。检验结论：合格。", "fail"),
    ("检验结果：无腐蚀。结论：符合。", "skip"),
    ("拉力不得低于1kN，实测值为1000 N，判定合格", "pass"),
    ("厚度＜1 cm，实测10 mm，判定合格。", "fail"),
    ("温度应大于−5℃，实测-5°C，判定通过。", "fail"),
    ("损失率≤2％，实测20‰，判定合格。", "pass"),
    ("损失率≤2％，实测21‰，判定不合格。", "pass"),
    ("损失率≤2％，实测20‰，判定不合格。", "warn"),
])
def test_f1_prose(text, status):
    assert check(text)["status"] == status


@pytest.mark.parametrize("limit,value,status", [
    ("不小于50 N", "60 N", "pass"), ("不大于50 N", "40 N", "pass"),
    ("不低于50 N", "50 N", "pass"), ("不得低于50 N", "40 N", "fail"),
    ("低于1MPa", "1000 kPa", "fail"), ("≥0.1cm", "1 mm", "pass"),
    (">0.1cm", "1 mm", "fail"), ("≤1mm", "1.0000000001mm", "fail"),
    ("不得高于10mm", "10mm", "pass"), ("不应高于10mm", "11mm", "fail"),
    ("禁止小于10mm", "12mm", "skip"), ("≤4mm或≤2mm", "3mm", "skip"),
    ("室温≤5mm，高温≤2mm", "4mm", "skip"), ("室温≥2mm，高温≤5mm", "6mm", "skip"),
    ("应不小于1mm且不大于3mm", "4mm", "fail"), ("≥1mm并≤3mm", "4mm", "fail"),
    ("≥1mm且应≤3mm", "4mm", "fail"), ("厚度≥1mm且≤3mm", "4mm", "fail"),
    ("应不小于1mm且不大于3mm", "2mm", "pass"), ("厚度≥1mm且≤3mm", "1mm", "pass"),
    ("≥2mm且<4mm", "4mm", "fail"), ("≤2 MW", "3 mW", "skip"),
])
def test_f2_table(limit, value, status):
    assert check(table=(value, limit))["status"] == status


@pytest.mark.parametrize("line", [
    UNCLEAR, "厚度≤3mm，实测宽度4mm，判定合格。", "厚度≤3mm，实测4N，判定合格。",
    "厚度≤3mm，宽度≤5mm，实测4mm，判定合格。", "长度≤3mm，实测4mm。",
    "厚度≤3mm，实测4mm、2mm，判定合格。", "长度≤3，实测4mm，判定合格。",
    "厚度≤3mm，实测1 2mm，判定合格。", "长度≤3mm，实测4，判定合格。",
    "功率≤2 MW，实测3 mW，判定合格。", "浓度≤2ppm，实测3mol/L，判定合格。",
    "反面示例。拉力≥3N，实测2N，判定合格。", "此项不适用。拉力≥3N，实测2N，判定合格。",
    "若宽度小于3mm，实测4mm，判定合格。",
    "宽度禁止低于3mm，实测4mm，判定合格。",
])
def test_f3_ambiguous(line):
    assert check(line)["status"] == "warn"


def test_f4_merge():
    assert check(OK, table=("4 mm", "≤3 mm"))["status"] == "fail"
    assert check(OK, table=("4 bar", "≤3 MPa"))["status"] == "skip"
    assert check(OK, table=("1.2.3mm", "≤10mm"))["status"] == "skip"
    assert check(OK, table=("未检测", "≤10mm"))["status"] == "skip"
    assert check(OK, UNCLEAR, table=("2 mm", "≤3 mm"))["status"] == "warn"
    f = check(OK, BAD, UNCLEAR, table=("2 mm", "≤3 mm"))
    assert f["status"] == "fail" and f["location"]["cell"] == "第2段"
    assert BAD in f["evidence"] and UNCLEAR in f["evidence"] and "待复核 1 处" in f["message"]
    assert check("宽度≤2mm。", "实测3mm，判定合格。")["status"] == "skip"


def test_f5_docx_export_and_config(tmp_path):
    path = tmp_path / "ratio.docx"
    with ZipFile(path, "w") as doc:
        doc.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                     f'<w:body><w:p><w:r><w:t>{BAD}</w:t></w:r></w:p></w:body></w:document>')
    data = parse_docx(path)
    report = audit_report(data, {"rules": [{"id": "R26", "severity": "high"}]})
    f, = [item for item in report["findings"] if item["rule_id"] == "R26"]
    assert f["status"] == "fail" and f["severity"] == "high" and f["location"]["page"] == 1
    assert BAD in audit_markdown(report)
    disabled = audit_report(data, {"rules": [{"id": "R26", "enabled": False}]})
    assert next(item["status"] for item in disabled["findings"] if item["rule_id"] == "R26") == "skip"
