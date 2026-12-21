"""F1–F5 use synthetic paragraphs, actual table cells and a local response fixture."""
import json

import pytest

from app.docx_parser import Cell, ReportData
from app.rules import audit_report
from app.semantic_audit import SemanticConfig


def review(data, quote="", budget=160):
    calls = []

    def post(url, payload, headers, timeout):
        calls.append(payload["messages"][1]["content"])
        findings = [dict(rule_id="S03", status="fail", message="判定矛盾", evidence=quote)] if quote else []
        return {"choices": [{"message": {"content": json.dumps({"findings": findings})}}]}

    cfg = SemanticConfig(enabled=True, api_key="fixture", max_chars=budget, base_url="https://example.invalid")
    result = audit_report(data, stage2=True, semantic_config=cfg, semantic_post=post)
    prompt, = calls
    checks = {x["rule_id"]: x for x in result["findings"]}
    return prompt, result["stage2"]["semantic"], checks


BAD = "位移要求≤6mm，实测7mm，判定合格。"


def test_f1_negative_verdict_and_boundary_instructions():
    prompt, _, _ = review(ReportData("test", paragraphs=["要求转动阻力矩≤12 N·m，实测14 N·m，该项判定不合格。"]))
    assert "超限且判不合格" in prompt and "含等号" in prompt


def test_f2_late_paragraph_is_visible_but_partial_and_redacted():
    data = ReportData("test", paragraphs=["报告说明"] * 95 + ["联系 13800138000", BAD])
    prompt, meta, checks = review(data, BAD)
    submitted = prompt.split("报告文本：\n")[1]
    assert BAD in submitted and "13800138000" not in prompt and len(submitted) <= 160
    assert meta["truncated"] and meta["excerpted"] and meta["submitted_chars"] <= len(submitted)
    assert checks["SEM"]["status"] == "warn" and "摘录" in checks["SEM"]["message"]
    assert checks["S03"]["status"] == checks["R26"]["status"] == "fail"


def table(value):
    return [[Cell(s) for s in row] for row in (
        ["检验项目", "检验结果", "限值要求", "符合性判定"], ["位移", value, "≤6mm", "合格"])]


def test_f3_late_table_keeps_header_and_real_row():
    data = ReportData("test", tables=[table("5mm") for _ in range(12)] + [table("8mm")])
    row = "位移 | 8mm | ≤6mm | 合格"
    prompt, meta, checks = review(data, row)
    assert "检验项目 | 检验结果 | 限值要求 | 符合性判定\n" + row in prompt
    assert meta["excerpted"] and checks["S03"]["status"] == "fail"


@pytest.mark.parametrize("quote", ["", "位移 | 9mm | ≤6mm | 合格", "合格\n位移 | 8mm"])
def test_f4_invalid_or_spliced_quotes_need_review(quote):
    data = ReportData("test", tables=[table("5mm") for _ in range(12)] + [table("8mm")])
    # An empty citation is tested via whitespace, not the empty response fixture.
    _, meta, checks = review(data, quote or " ")
    assert meta["status"] == "error" and checks["SEM"]["status"] == "warn"
    assert "S03" not in checks and checks["R26"]["status"] == "fail"


def test_f5_too_small_for_table_keeps_prefix_and_warning():
    data = ReportData("test", paragraphs=["检查样品"] * 20, tables=[table("8mm")])
    prompt, meta, checks = review(data, budget=4)
    assert prompt.endswith("检查样品") and meta["truncated"] and not meta.get("excerpted")
    assert "前 4 字符" in checks["SEM"]["message"]
