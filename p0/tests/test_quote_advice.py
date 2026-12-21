import json
import pytest

from app import quote_advice as qa, semantic_audit as sa


ROW = dict(item_name="振动", standard="标准甲", quantity=2, unit="次", unit_price=13579,
           source_row=11, sample_name="客户甲", note="不要上传")
FLAG = dict(line=1, issue="unit", item="振动")


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("P0_ENV", "test")
    monkeypatch.setenv("P0_LOCAL_MODEL_ONLY", "0")
    monkeypatch.setenv("P0_QUOTE_AI_REVIEW", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    monkeypatch.setenv("P0_SEMANTIC_ENABLED", "1")
    monkeypatch.setenv("P0_SEMANTIC_BASE_URL", "https://example.invalid")


def reply(flags, finish="stop"):
    return {"choices": [{"finish_reason": finish, "message": {"content": json.dumps({"flags": flags})}}]}


def test_f1_gate(enabled, monkeypatch):
    monkeypatch.setattr(sa, "_post_json", lambda *a: pytest.fail("must not call"))
    for key in ("P0_QUOTE_AI_REVIEW", "P0_SEMANTIC_ENABLED", "DEEPSEEK_API_KEY", "P0_ENV"):
        with monkeypatch.context() as patch:
            patch.setenv(key, "production" if key == "P0_ENV" else "")
            assert bool(qa.advise([ROW])) == (key != "P0_QUOTE_AI_REVIEW")


def test_f2_allowlist(enabled, monkeypatch):
    def post(url, payload, headers, timeout):
        body = json.dumps(payload, ensure_ascii=False)
        assert not any(s in body for s in ("客户甲", "13579", "不要上传", "13800138000", "fixture"))
        return reply([FLAG])
    monkeypatch.setattr(sa, "_post_json", post)
    row = dict(ROW, standard="联系 13800138000")
    assert "第 1 项" in qa.advise([row])[0]
    assert row["unit_price"] == 13579 and row["quantity"] == 2


@pytest.mark.parametrize("bad", [dict(line=True), dict(line=2), dict(item="错"), dict(price=3),
                                  dict(issue="price"), dict(issue="duplicate")])
def test_f3_reject_invalid(enabled, monkeypatch, bad):
    monkeypatch.setattr(sa, "_post_json", lambda *a: reply([{**FLAG, **bad}]))
    assert qa.advise([ROW]) == [qa.UNAVAILABLE]


def test_f4_transport_and_cap(enabled, monkeypatch):
    calls = []
    def post(*args):
        calls.append(1)
        raise TimeoutError("secret")
    monkeypatch.setattr(sa, "_post_json", post)
    assert qa.advise([ROW]) == [qa.UNAVAILABLE]
    assert qa.advise([ROW] * 41) == [qa.UNAVAILABLE]
    assert qa.advise([dict(ROW, item_name="甲" * 500)]) == [qa.UNAVAILABLE]
    assert len(calls) == 1


def test_f3_empty_refused_duplicate(enabled, monkeypatch):
    monkeypatch.setattr(sa, "_post_json", lambda *a: reply([], "length"))
    assert qa.advise([ROW]) == [qa.UNAVAILABLE]
    monkeypatch.setattr(sa, "_post_json", lambda *a: reply([]))
    assert qa.advise([ROW]) == []
    monkeypatch.setattr(sa, "_post_json", lambda *a: reply([dict(FLAG, line=2, issue="duplicate")]))
    assert "重复" in qa.advise([ROW, ROW])[0]
    assert qa.advise([ROW, dict(ROW, sample_name="另一件")]) == [qa.UNAVAILABLE]


def test_f2_dvp_does_not_forward_derived_sample_or_contacts(enabled, monkeypatch, tmp_path):
    from app.quote import parse_quote_bytes
    from openpyxl import Workbook

    book = Workbook()
    book.active.append(["序号", "样品名称", "检验标准", "检验项目", "单价（元）", "数量", "单位"])
    book.active.append([1, "客户甲秘密样品", "标准甲", "振动联系13800138000老师", 1327, 2, "件"])
    path = tmp_path / "AB1234DVP.xlsx"
    book.save(path)
    items = parse_quote_bytes(path.read_bytes(), path.name).to_dict()["items"]
    assert "秘密样品" in items[0]["standard"]
    seen = []

    def post(url, body, *args):
        seen.append(json.dumps(body, ensure_ascii=False))
        return reply([])
    monkeypatch.setattr(sa, "_post_json", post)
    assert qa.advise(items) == []
    assert not any(v in seen[0] for v in ("秘密样品", "AB1234", "13800138000", "1327"))


def test_f3_quantity_evidence(enabled, monkeypatch):
    monkeypatch.setattr(sa, "_post_json", lambda *a: reply([dict(FLAG, issue="quantity")]))
    assert qa.advise([dict(ROW, unit="件")]) == [qa.UNAVAILABLE]
    assert "数量" in qa.advise([dict(ROW, unit="件", quantity=1.5)])[0]


@pytest.mark.parametrize("field,value", [("unit", "13579"), ("unit", "客户公司甲"),
                                        ("item_name", "13579元"), ("quantity", 13579)])
def test_f2_misclassified_columns(enabled, monkeypatch, field, value):
    def post(url, body, *args):
        text = json.dumps(body, ensure_ascii=False)
        if str(value) in text:
            pytest.fail("unexpected free text or amount")
        return reply([])
    monkeypatch.setattr(sa, "_post_json", post)
    assert qa.advise([dict(ROW, **{field: value})]) == ([qa.UNAVAILABLE] if field == "unit" else [])


@pytest.mark.parametrize("qty,unit,issues", [(1.5, "件", ["数量"]), (2, "公里", ["单位"]),
                                            (2, "件", []), (1.5, "小时", []), (0, "米", ["数量", "单位"])])
def test_f5_empty_model_fallback(enabled, monkeypatch, qty, unit, issues):
    monkeypatch.setattr(sa, "_post_json", lambda *a: reply([]))
    hints = qa.advise([dict(ROW, item_name="绝缘电阻测试", unit=unit, quantity=qty)])
    assert len(hints) == len(issues)
    for hint, field in zip(hints, issues):
        assert "规则提示" in hint and field in hint


def test_f5_preserve_fallback_on_timeout(enabled, monkeypatch):
    def offline(*args):
        raise TimeoutError
    monkeypatch.setattr(sa, "_post_json", offline)
    hints = qa.advise([dict(ROW, unit="件", quantity=1.5)])
    assert hints == ["规则提示 · 第 1 项 · 请核对数量", qa.UNAVAILABLE]


def test_f5_matching_ai_not_duplicated(enabled, monkeypatch):
    monkeypatch.setattr(sa, "_post_json", lambda *a: reply([dict(FLAG, issue="quantity")]))
    assert qa.advise([dict(ROW, unit="件", quantity=1.5)]) == ["AI 提示 · 第 1 项 · 请核对数量"]
