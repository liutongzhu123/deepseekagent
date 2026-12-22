"""F1 同名样品与重复结论不能自动选行。F2 不截短近似名。F3 不引用示例。
F4 错序多表和跨段结论仍须核对。F5 不能覆盖已有数值失败。"""
from docx import Document
import pytest

from app.docx_parser import parse_docx
from app.format_rules import r26_value_range


def check(tmp_path, *blocks):
    doc = Document()
    for block in blocks:
        if isinstance(block, str):
            doc.add_paragraph(block)
        else:
            table = doc.add_table(rows=0, cols=4)
            for row in [("检验项目", "检验结果", "限值", "判定"), *block]:
                for c, value in zip(table.add_row().cells, row, strict=True):
                    c.text = value
    path = tmp_path / "linked.docx"
    doc.save(path)
    return r26_value_range(parse_docx(path))


A = ("位移", "2mm", "≤2mm", "合格")
B = ("拉力", "3N", "≥4N", "不合格")
PROSE = "绝缘电阻要求≥210MΩ，实测206MΩ，判定不合格。"


@pytest.mark.parametrize("line", [
    "检验结论：拉力合格；位移合格。",
    "检测结论: 拉力：合格; 位移: 合格。",
])
def test_f4_reordered_tables(tmp_path, line):
    f = check(tmp_path, [A], [B], line)
    assert f.status == "fail"
    assert "第2表第2行" in f.evidence and "拉力" in f.evidence and "第17段" in f.evidence
    assert "结论冲突" in f.message and "第2表" in f.location["cell"]


def test_f4_table_and_prose(tmp_path):
    f = check(tmp_path, PROSE, [A, B], "说明文字", "分项结论：位移合格；绝缘电阻合格；拉力不合格。")
    assert f.status == "fail" and "第1段" in f.evidence and "绝缘电阻" in f.evidence
    f = check(tmp_path, [B, A], PROSE, "结论：绝缘电阻不合格；拉力不合格；位移合格。")
    assert f.status == "pass" and "一致 3" in f.message


@pytest.mark.parametrize("blocks", [
    ([A], [A], "结论：位移不合格。"),
    ([A], "结论：位移不合格。", "结论：位移合格。"),
    ([A], "结论：总位移不合格。"),
    ([A], "示例", "结论：位移不合格。"),
    ("作废", [A], "结论：位移不合格。"),
    ([A], "结论：位移合格；拉力待定。"),
])
def test_f123_manual(tmp_path, blocks):
    f = check(tmp_path, *blocks)
    assert f.status == "warn" and "复核" in f.message


def test_f5_existing_failure(tmp_path):
    f = check(tmp_path, [("位移", "3mm", "≤2mm", "合格")], "结论：位移合格。")
    assert f.status == "fail" and "3mm" in f.message and "第1表第2行" in f.evidence


def test_generic_conclusion_unchanged(tmp_path):
    assert check(tmp_path, [A], "结论：合格。").status == "pass"
