"""F1 units, F2 scope, F3 evidence, F4 retain other issues, F5 exact boundary."""
import json

import pytest

from app.docx_parser import ReportData
from app.format_rules import r26_value_range
from app.rules import audit_report
from app.semantic_audit import SemanticConfig


INTRO = "送检样品名称为充电插座，本次实际被测产品名称为充电插座。"
BAD = "绝缘电阻要求≥210 MΩ，实测206 MΩ，判定不合格。"


def run(*lines, evidence=BAD, other=False, budget=12000):
    def post(*args):
        findings = [dict(rule_id="S03", status="fail", message="模型质疑", evidence=evidence)]
        if other:
            findings.append(dict(rule_id="S01", message="复核表述", evidence="绝缘电阻"))
        return {"choices": [{"message": {"content": json.dumps(dict(findings=findings))}}]}

    result = audit_report(ReportData("synthetic", paragraphs=list(lines)), stage2=True,
                          semantic_config=SemanticConfig(enabled=True, api_key="test", max_chars=budget),
                          semantic_post=post)
    return {x["rule_id"]: x for x in result["findings"]}, result["stage2"]["semantic"]


@pytest.mark.parametrize("actual,verdict,expected", [
    ("206 MΩ", "不合格", "pass"), ("206 MΩ", "合格", "fail"),
    ("210000 kΩ", "合格", "pass"), ("210 mΩ", "合格", "warn"),
    ("209999999 Ω", "合格", "fail"), ("210 MPa", "不合格", "warn"),
])
def test_f1_units(actual, verdict, expected):
    line = f"绝缘电阻要求≥210 MΩ，实测{actual}，判定{verdict}。"
    assert r26_value_range(ReportData("test", paragraphs=[line])).status == expected


def test_f4_keep_other_findings_and_explain():
    findings, meta = run(INTRO, BAD, other=True)
    assert "S03" not in findings and "S01" in findings and meta["findings"] == 1
    assert findings["SEM"]["status"] == "warn" and "不合格" in findings["SEM"]["message"]
    assert findings["SEM"]["evidence"] == BAD and meta["verified_negative"]


@pytest.mark.parametrize("extra", ["总体结论合格。", "该项不适用。", "示例", BAD, "产品实际名称为线束。"])
def test_f2_conflict_or_ambiguous_context(extra):
    checks, meta = run(extra, BAD)
    assert "S03" in checks and not meta.get("verified_negative")


def test_f3_invalid_or_partial():
    assert run(BAD, evidence="伪造")[1]["status"] == "error"
    assert "S03" in run(BAD, evidence="不合格")[0]
    checks, meta = run(BAD, "总体合格" * 50, budget=len(BAD))
    assert "S03" in checks and meta["truncated"]


@pytest.mark.parametrize("text,verified", [
    (BAD, True), ("位移要求≤6 mm，实测6.01 mm，判定不合格。", True),
    ("电流要求＜2A，实测2A，判定不合格。", True),
    ("扭矩要求不小于20 N·m，实测19.99 N·m，判定不符合。", True),
    ("电流要求≤2A，实测2A，判定不合格。", False),
    ("电流要求≤2A，实测3A，判定合格。", False),
    ("电流要求≥2A，实测1V，判定不合格。", False),
    ("示例电流要求≥2A，实测1A，判定不合格。", False),
])
def test_f5_exact_boundary(text, verified):
    findings, meta = run(text, evidence=text)
    assert ("S03" not in findings) == verified
    assert bool(meta.get("verified_negative")) == verified


@pytest.mark.parametrize("prefix", ["所有项目合格但", "原始数据已失效", "试样已报废", "整体验收通过但"])
def test_f2_extra_verdict_in_measurement(prefix):
    text = prefix + BAD
    assert "S03" in run(text, evidence=text)[0]


def test_f2_wrong_physical_dimension():
    text = BAD.replace("MΩ", "A")
    assert "S03" in run(text, evidence=text)[0]
