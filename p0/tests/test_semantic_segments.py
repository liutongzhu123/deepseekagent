"""F1 default/cap, F2 rows and coverage, F3 interruptions, F4 stable review keys."""
import json

import pytest

from app.docx_parser import Cell, ReportData
from app.rules import audit_report, report_text
from app.semantic_audit import SemanticConfig, load_config, redact


def run(data, limit=8, size=80, stop=0):
    calls = []

    def post(url, body, headers, timeout):
        part = body["messages"][1]["content"].split("报告文本：\n")[1]
        calls.append(part)
        assert len(part) <= size
        if stop == len(calls):
            raise TimeoutError("secret")
        evidence = next((line for line in part.splitlines() if "异常" in line), "")
        items = [dict(rule_id="S03", evidence=evidence, message="判定冲突",
                      severity="high" if "末" in evidence else "low",
                      status="fail" if "末" in evidence else "warn")] if evidence else []
        return {"choices": [{"message": {"content": json.dumps({"findings": items})}}]}

    cfg = SemanticConfig(enabled=True, api_key="fixture", max_chars=size, max_segments=limit)
    result = audit_report(data, stage2=True, semantic_config=cfg, semantic_post=post)
    return calls, result["stage2"]["semantic"], {f["rule_id"]: f for f in result["findings"]}


@pytest.mark.parametrize("value,expected", [("", 1), ("bad", 1), ("0", 1), ("9", 1), ("8", 8)])
def test_f1_settings(monkeypatch, value, expected):
    monkeypatch.setenv("P0_SEMANTIC_SEGMENTS", value)
    assert load_config().max_segments == expected


def test_f2_table():
    table = [[Cell("项目"), Cell("限值"), Cell("判定")]]
    table += [[Cell(f"工序{i}"), Cell("≤2"), Cell("合格")] for i in range(14)]
    data = ReportData("t", tables=[table])
    calls, meta, checks = run(data)
    header = "项目 | 限值 | 判定"
    assert all(c.startswith(header) for c in calls)
    assert "".join([calls[0]] + [s[len(header)+1:] for s in calls[1:]]) == report_text(data)
    assert meta["segments"] == len(calls) > 2
    assert meta["submitted_chars"] == meta["total_chars"] == len(report_text(data))
    assert checks["SEM"]["status"] == "warn" and "跨段" in checks["SEM"]["message"]


def test_f2_wide_and_redacted():
    data = ReportData("t", paragraphs=["联系 13800138000 " + "甲" * 195])
    calls, meta, _ = run(data)
    assert "".join(calls) == redact(report_text(data))
    assert meta["segments"] == 3


@pytest.mark.parametrize("stop,limit,n", [(2, 8, 2), (0, 2, 2), (1, 8, 1)])
def test_f3_partial(stop, limit, n):
    calls, meta, checks = run(ReportData("t", paragraphs=["首异常", "甲" * 220]), limit, stop=stop)
    assert len(calls) == n
    assert meta["truncated"] and meta["submitted_chars"] == len("".join(calls[:n-bool(stop)]))
    assert ("S03" in checks) == (stop != 1)
    assert "secret" not in str(meta) and checks["SEM"]["status"] == "warn"
    assert ("失败" in checks["SEM"]["message"]) == bool(stop)


def test_f4_multi():
    data = ReportData("t", paragraphs=["首异常", "甲" * 88, "末异常"])
    calls, meta, checks = run(data)
    assert meta["findings"] == 1 and len(calls) == 3
    assert checks["S03"]["status"] == "fail" and checks["S03"]["severity"] == "high"
    assert all(s in checks["S03"]["evidence"] for s in ["首异常", "末异常"])


def test_f2_exact_row_and_header_fit():
    data = ReportData("t", tables=[[[Cell(s)] for s in ("表头", "1"*12, "2"*12)]])
    calls, meta, _ = run(data, limit=3, size=12)
    assert calls == ["表头\n", "1"*12, "2"*12]
    assert not meta["truncated"] and meta["skipped_delimiters"] == 1
    data = ReportData("t", tables=[[[Cell(s)] for s in ("表头", "1"*8, "2"*9)]])
    assert run(data, size=12)[0][-1] == "表头\n" + "2"*9


def test_f2_oversize_header_memory():
    import tracemalloc
    data = ReportData("t", tables=[[[Cell("表" * 4000)]] + [[Cell("甲")]] * 1500])
    tracemalloc.start()
    try:
        run(data, limit=2, size=2000)
        assert tracemalloc.get_traced_memory()[1] < 6_000_000
    finally:
        tracemalloc.stop()
